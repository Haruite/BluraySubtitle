"""Plan subtitle edits once per timeline and publish a verified Blu-ray folder."""

from contextlib import suppress
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import time

from src.bdmv.auxiliary import check_auxiliary
from src.bdmv.disc import Disc, Finding, read_disc
from src.bdmv.mpls import MPLS
from src.bdmv.textst import make_textst
from src.core import disc_files
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.domain.subtitles import SUBTITLE_EXTENSIONS
from src.domain.subtitles.disc_subtitles import clip_sup, pictures, srt_dialogues
from src.exports.utils import run_command_with_progress
from src.runtime import TaskCancelled
from .diy import (
    DiyRequest, Preflight, _read_position, _verify_snapshot, preflight, prepare_preflight, video_groups, video_timeline,
)


@dataclass(frozen=True)
class SubtitlePart:
    start: int
    end: int
    path: str | None  # None means an explicitly silent interval. A blank path is an error.
    delay_ms: int = 0


@dataclass(frozen=True)
class SubtitleEdit:
    names: tuple[str, ...]
    parts: tuple[SubtitlePart, ...]
    language: str = "zho"
    text: bool = False
    replace_slot: int = 0


@dataclass(frozen=True)
class AuthorRequest:
    scope: Preflight
    edits: tuple[SubtitleEdit, ...]
    destination: Path
    tool: str
    font: bytes
    font_directory: str
    animation_step: int
    inputs: tuple[tuple[Path, tuple[int, int]], ...]


def continuous_clock(playlist):
    # A single preloaded TextST clip cannot follow a jump in the video STC.
    return all(a.end == b.start for a, b in zip(playlist.items, playlist.items[1:]))


def replacement_slots(disc, names):
    """Only a stable, in-mux PGS slot unreferenced by other playlists is replaceable."""
    common = None
    for name in names:
        for item in disc.playlists[name].items:
            if not disc.references[item.clip].issubset(names):
                return {}
            slots = {(int(t.slot[2:]), t.pid) for t in item.tracks
                     if t.slot.startswith("PG") and t.subpath is None and t.stream.coding == 0x90
                     and sum(t.pid == other.pid and other.subpath is None for other in item.tracks) == 1}
            common = slots if common is None else common & slots
    return dict(sorted(common or ()))


def subtitle_scope(disc: Disc, edits: tuple[SubtitleEdit, ...], pid_text: str, compatible=True):
    names = tuple(n for edit in edits for n in edit.names)
    if not names or len(names) != len(set(names)) or any(n not in disc.playlists for n in names):
        raise ValueError(translate_text("Check at least one available playlist."))
    if tuple(e.names for e in edits) != video_groups(disc, names):
        raise ValueError(translate_text("Identical video timelines must share one subtitle assignment."))
    text = set()
    replacements = {}
    for edit in edits:
        if edit.text:
            if not continuous_clock(disc.playlists[edit.names[0]]):
                raise ValueError(translate_text("Video clock discontinuity. Use PGS for this playlist."))
            text.update(edit.names)
        if edit.replace_slot:
            pid = replacement_slots(disc, edit.names).get(edit.replace_slot)
            if edit.text or pid is None:
                raise ValueError(translate_text("This PGS slot cannot be replaced safely."))
            replacements.update(dict.fromkeys(edit.names, pid))
    result = prepare_preflight(disc, names, pid_text, text_lists=text, replacements=replacements, compatible=compatible)
    for edit in edits:
        playlist = disc.playlists[edit.names[0]]
        if (not edit.text and any(part.path for part in edit.parts)
                and playlist.features.intersection({"Multi-angle", "Repeated clips"})):
            result.findings.append(Finding("PGS writing for multi-angle or repeated clips is unavailable.",
                                           playlist=playlist.name, blocking=True))
            result.candidate = None
    return result


def _check_output_location(disc, target):
    if not target.parent.is_dir() or (not disc.image and target.resolve().is_relative_to(disc.root.parent.resolve())):
        raise ValueError(translate_text("Choose a new folder outside the source disc under an existing directory."))


def _check_blockers(scope):
    issues = [f for f in scope.findings if f.blocking]
    if issues:
        raise ValueError("\n".join(" · ".join(filter(None, (f.playlist, f.clip, translate_text(f.message), f.detail)))
                                   for f in issues))


def plan_authoring(disc, edits, destination, *, pid_text="", font="", font_directory="", animation_step=1,
                   checked=None, compatible=True):
    if not destination or not str(destination).strip():
        raise ValueError(translate_text("Choose a new destination folder."))
    target = Path(destination).expanduser().absolute()
    if os.path.lexists(target):
        raise FileExistsError(translate_text("Output file already exists: {path}").format(path=target))
    _check_output_location(disc, target)
    if shutil.disk_usage(target.parent).free < disc.size:
        raise ValueError(translate_text("Not enough space for a full disc copy."))
    scope = subtitle_scope(disc, edits, pid_text, compatible)
    _check_blockers(scope)
    if not 1 <= animation_step <= 12:
        raise ValueError(translate_text("The ASS animation step must be between 1 and 12 frames."))
    inputs = {}
    for edit in edits:
        p = disc.playlists[edit.names[0]]
        if not edit.language.isascii() or len(edit.language) != 3 or not edit.language.isalpha():
            raise ValueError(translate_text("Use a three-letter subtitle language code."))
        if not edit.parts or not any(part.path for part in edit.parts):
            raise ValueError(translate_text("Subtitle file is not selected"))
        if not edit.text and any(c in str(target.parent) for c in '"\n\r'):
            raise ValueError(translate_text("Unsupported character in the source or output path."))
        end = 0
        for part in edit.parts:
            if not end <= part.start < part.end <= p.duration * 2:
                raise ValueError(translate_text("Invalid or overlapping episode intervals in {name}.").format(name=p.name))
            end = part.end
            if part.path is None:
                continue
            file = Path(part.path)
            if not file.is_file() or file.suffix.lower() not in (('.srt',) if edit.text else SUBTITLE_EXTENSIONS):
                raise ValueError(translate_text("Missing or incompatible subtitle file: {path}").format(path=file))
            if file.suffix.lower() != '.sup' and not edit.text:
                require_tool_path("LIBASS_PATH")
                if font_directory and not Path(font_directory).is_dir():
                    raise NotADirectoryError(font_directory)
            inputs[file] = disc_files.signature(file)
    font_data = b""
    if any(edit.text for edit in edits):
        if isinstance(font, bytes):
            font_data = font
        elif font and Path(font).is_file():
            inputs[Path(font)] = disc_files.signature(font)
            font_data = Path(font).read_bytes()
        if font_data[:4] not in (b'OTTO', b'\0\1\0\0', b'true'):
            raise ValueError(translate_text("Choose a scalable TextST font in Blu-ray DIY settings."))
    tool = require_tool_path("TS_MUXER_PATH")
    if (checked and checked.disc is disc and not checked.blocked and checked.tool == tool
            and checked.compatible == compatible
            and checked.verified == len(scope.check_clips)
            and checked.deep_reports and set(checked.deep_reports) == set(scope.check_clips)):
        for name, pid in scope.clip_pids.items():
            report = checked.deep_reports[name]
            if pid in (report.get('pmtPid'), report.get('pcrPid')):
                raise ValueError(translate_text("Requested PID already in use"))
        scope.deep_reports = checked.deep_reports
        scope.verified = checked.verified
        scope.tool = tool
    return AuthorRequest(scope, edits, target, tool, font_data, font_directory, animation_step, tuple(inputs.items()))


def _geometry(mpls):
    videos = [i["STNTable"]["PrimaryVideoStreamEntries"] for i in mpls.data["PlayList"]["PlayItems"]]
    if not all(videos):
        raise ValueError(translate_text("No video in {file}").format(file=mpls.filename))
    formats = {(v[0]["StreamAttributes"]["VideoFormat"], v[0]["StreamAttributes"]["FrameRate"]) for v in videos}
    if len(formats) != 1:
        raise ValueError(translate_text("Video format changes within the playlist."))
    fmt, rate = formats.pop()
    canvas = {1: (720, 480), 2: (720, 576), 3: (720, 480), 4: (1920, 1080),
              5: (1280, 720), 6: (1920, 1080), 7: (720, 576), 8: (1920, 1080)}
    fps = {1: (24000, 1001), 2: (24, 1), 3: (25, 1), 4: (30000, 1001), 6: (50, 1), 7: (60000, 1001)}
    if fmt not in canvas or rate not in fps:
        raise ValueError(f"VideoFormat {fmt}, FrameRate {rate}")
    return *canvas[fmt], fps[rate]


def _map_parts(edit, geometry, work, font_dir, animation_step, cancel, report):
    for index, part in enumerate(edit.parts, 1):
        cancel()
        if part.path is None:
            continue
        path = Path(part.path)
        report(index, len(edit.parts), path.name)
        offset = part.start + part.delay_ms * 90
        last_update = time.monotonic()

        def rendering(done, total, jobs):
            nonlocal last_update
            if not done:
                print(translate_text("Rendering PGS with {jobs} workers").format(jobs=jobs), flush=True)
            elif done == total or time.monotonic() - last_update >= 0.1:
                report(index, len(edit.parts), path.name, done / total)
                last_update = time.monotonic()

        data = srt_dialogues(path) if edit.text else pictures(
            path, *geometry, work, font_dir, cancel, animation_step, rendering)
        kept = 0
        clipped = 0
        try:
            for event in data:
                cancel()
                a, b = event[:2] if edit.text else (event.start, event.end)
                start, end = max(part.start, offset + a), min(part.end, offset + b)
                if start != offset + a or end != offset + b:
                    clipped += 1
                if start < end:
                    kept += 1
                    yield (start, end, event[2]) if edit.text else replace(event, start=start, end=end)
        except (ValueError, OSError, RuntimeError) as error:
            raise ValueError(f"MPLS {edit.names[0]} · {path.name} · {error}") from error
        if not kept:
            raise ValueError(translate_text("No subtitles within the assigned interval: {path}").format(path=path))
        if clipped:
            print(translate_text("{path} · {count} subtitle events clipped to the selected range.").format(
                path=path, count=clipped), flush=True)


def _split_pictures(disc, playlist, events):
    # SUP times are relative to CLPI start. tsMuxeR adds that origin exactly once.
    cursor = 0
    for item in playlist.items:
        end = cursor + 2 * (item.end - item.start)
        origin = disc.clips[item.clip].windows[item.stc][0]
        shift = 2 * (item.start - origin) - cursor
        yield item.clip, [
            replace(pic, start=max(pic.start, cursor) + shift, end=min(pic.end, end) + shift)
            for pic in events if pic.start < end and pic.end > cursor
        ]
        cursor = end


def _run_clip_mux(tool, meta, media, pid, size, sup_size, cancel_event, progress):
    # --bdmv-clip writes the M2TS, closes it, writes its CLPI, then reads the entire M2TS back.
    # It only prints a percentage at the end, so count each pass as half the clip's work.
    label = f"tsMuxeR · {media.name} · 0x{pid:04X}"
    clpi = media.with_suffix(".clpi")
    source = os.path.realpath(media)
    phase = f"{label} · " + translate_text("Muxing")
    print(phase, flush=True)
    progress(0, phase)
    started = last_log = time.monotonic()
    verifying = False
    value = 0

    def poll(process):
        nonlocal verifying, phase, value, last_log
        now = time.monotonic()
        if not verifying and clpi.is_file():
            verifying = True
            phase = f"{label} · " + translate_text("Verifying written clip")
            value = 500
            last_log = 0
        try:
            written = media.stat().st_size
        except OSError:
            # The child may still be opening the file or removing it after an error.
            written = None
        if verifying:
            offset = _read_position(process, source, prior_bytes=size + sup_size)
            base, length = 500, written
        else:
            offset, base, length = written, 0, size
        if offset is not None and length:
            value = max(value, base + min(499, offset * 500 // length))
            detail = translate_text("Clip {percent:.1f}%").format(percent=value / 10)
        else:
            detail = f"{now - started:.1f} s"
        message = f"{phase} · {detail}"
        progress(value, message)
        if now - last_log >= 1:
            print(message, flush=True)
            last_log = now

    return run_command_with_progress(
        [tool, str(meta), str(media.parent)], progress_pattern=r'(\d{1,3}(?:\.\d+)?)% complete',
        progress=None, cancel_event=cancel_event, on_poll=poll, log_template='tsMuxer command: {command}',
    )


def _write_clip(tool, path, pid, language, replacing, sup, work, before, cancel_event, progress, compatible=True):
    out = work / path.stem
    options = "MUXOPT --bdmv-clip --preserve-es --keep-source-pids"
    if not compatible:
        options += " --clip-profile=software"
    if any(c in str(path) + str(sup) for c in '"\n\r'):
        raise ValueError(translate_text("Unsupported character in the source or output path."))
    if replacing:
        lines = [options] + [f'auto, "{path}", track={t["pid"]}' for t in before["tracks"] if t["pid"] != pid]
    else:
        lines = [f'{options} --source-clip="{path}"']
    lines.append(f'S_HDMV/PGS, "{sup}", lang={language}, output-pid=0x{pid:04x}')
    # An existing destination makes tsMuxeR write to a hidden subdirectory until it commits.
    # Keep the meta file beside the fresh destination so the actual output is visible while writing.
    meta = work / (path.stem + ".meta")
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    media = out / (path.stem + ".m2ts")
    result = _run_clip_mux(tool, meta, media, pid, before["packetCount"] * 192, sup.stat().st_size,
                           cancel_event, progress)
    if result.returncode:
        detail = result.stderr or result.stdout or str(result.returncode)
        if not compatible and "Unknown clip profile" in detail:
            raise ValueError(translate_text("Update tsMuxeR to use the software playback profile."))
        if "Insufficient bandwidth" in detail:
            raise RuntimeError(translate_text(
                "Insufficient subtitle bandwidth in {clip}. For animated ASS, increase the animation step in DIY settings."
            ).format(clip=path.name))
        raise RuntimeError(f"{path.name} · {detail.strip()}")
    after = json.loads(media.with_suffix('.json').read_text(encoding='utf-8-sig'))
    tracks = {t["pid"]: t for t in after["tracks"]}
    if (after["status"] not in ("success", "warning") or not after["deep"] or after.get("error")
            or any(before[k] != after[k] for k in ("startPts", "endPts", "entryPoints"))
            or tracks.get(pid, {}).get('codingType') != 0x90 or not tracks[pid]['pesCount']
            or set(tracks) != {t["pid"] for t in before["tracks"]} | {pid}):
        raise ValueError(translate_text("Clip verification failed: {path}").format(path=path))
    for t in before["tracks"]:
        if replacing and t["pid"] == pid:
            continue
        if any(t[k] != tracks[t["pid"]][k] for k in (
                "sha256", "pesHeadersSha256", "firstPts", "lastPts", "pesCount", "codingType")):
            raise ValueError(translate_text("Clip verification failed: {path}").format(path=path))
    if after.get("warnings"):
        print(path.name, after["warnings"], flush=True)
    return media, media.with_suffix(".clpi")


def _files(disc, image, cancel):
    """Keep the navigation tree, including empty directories and certificate files."""
    def visit(folder):
        cancel()
        if image:
            children = image.entries(folder)
        else:
            children = ((path, path.is_dir()) for path in folder.iterdir())
        for path, directory in children:
            cancel()
            if not image and (path.is_symlink() or not (directory or path.is_file())):
                raise ValueError(translate_text("Unsupported disc entry: {path}").format(path=path))
            yield path, directory
            if directory:
                yield from visit(path)

    for folder in (disc.root, disc.root.parent / 'CERTIFICATE'):
        if disc_files.isdir(folder):
            yield folder, True
            yield from visit(folder)


def _free_id(used):
    for index in range(100000):
        name = f"{index:05}"
        if name not in used:
            used.add(name)
            return name
    raise ValueError(translate_text("No unused disc file number remains."))


def _put(folder, name, data, backup=False):
    paths = [folder / name]
    if backup:
        paths.append(folder / 'BACKUP' / name)
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as f:
            f.write(data)


def _check_inputs(request, cancel_event):
    _verify_snapshot(request.scope.disc, cancel_event)
    for path, stamp in request.inputs:
        if disc_files.signature(path) != stamp:
            raise ValueError(translate_text("Input changed during DIY: {path}").format(path=path))
    if os.path.lexists(request.destination):
        raise FileExistsError(translate_text("Output file already exists: {path}").format(path=request.destination))


def _verify_disc(scope, edits, output, assignments, cancel):
    new = read_disc(output, cancel, lambda *_: None)
    disc = scope.disc
    if (new.playlists.keys() != disc.playlists.keys()
            or any(f.blocking and f not in disc.findings for f in new.findings)):
        raise ValueError(translate_text("The output disc failed structural verification."))
    for edit in edits:
        pid, clip = assignments[edit.names]
        for name in edit.names:
            original = disc.playlists[name]
            updated = new.playlists[name]
            if video_timeline(updated) != video_timeline(original):
                raise ValueError(f"MPLS {name} IN/OUT")
            slot = edit.replace_slot or original.next_pg_slots[0]
            for item in updated.items:
                source = clip or item.clip
                track = next((t for t in item.tracks if t.slot == f"PG{slot}"), None)
                coding = 0x92 if clip else 0x90
                if (not track or track.pid != pid or track.stream.coding != coding
                        or source not in track.sources or track.stream.language != edit.language
                        or new.clips[source].streams.get(pid) != track.stream
                        or pid not in new.transport.get(source, {}) or new.transport[source][pid].coding != coding):
                    raise ValueError(f"MPLS {name} · PG{slot} · CLPI/PMT 0x{pid:04X}")
        if clip:
            with new.media[clip].open("rb") as stream:
                check_auxiliary(stream, new.clips[clip], lambda _: cancel())


def author_disc(request: AuthorRequest, cancel_event, progress, checked=None):
    """Only publish the sibling work tree after successful read-back and snapshot checks."""
    scope = request.scope
    disc = scope.disc

    def cancel():
        if cancel_event.is_set():
            raise TaskCancelled()

    def stage(value, name):
        cancel()
        print(name, flush=True)
        progress(value, 1000, name)

    _check_inputs(request, cancel_event)
    if not scope.compatible:
        print(translate_text("Software playback · transport ceiling 256 Mbit/s"), flush=True)
    if scope.deep_reports:
        print(translate_text("Reusing DIY deep check · {root} · {count} clips").format(
            root=disc.root, count=scope.verified), flush=True)
    else:
        scope = preflight(DiyRequest(scope, request.tool), cancel_event,
                          lambda n, total, name: progress(n * 350 // total, 1000, name))
        if checked:
            checked(scope)
    _check_blockers(scope)
    if not scope.deep_reports or scope.verified != len(scope.check_clips):
        raise ValueError(translate_text("DIY preflight failed. Check the source report."))
    target = request.destination
    with TemporaryDirectory(dir=target.parent, prefix=".bluraysub-diy-") as scratch, \
            disc_files.session(disc.image) as image:
        work = Path(scratch)
        folder = work / "output" / "BDMV"
        media = folder / "STREAM"
        media.mkdir(parents=True)
        inventory = list(_files(disc, image, cancel))
        used = {p.stem for p, _ in inventory if p.suffix.lower() in ('.clpi', '.m2ts')}
        font_ids = {path.stem for path, _ in inventory if path.suffix.lower() == '.otf'}
        font_id = _free_id(font_ids) if any(edit.text for edit in request.edits) else ""
        if font_id:
            _put(folder, f"AUXDATA/{font_id}.otf", request.font, True)
        assignments = {}
        jobs = []
        for number, edit in enumerate(request.edits):
            cancel()
            first = edit.names[0]
            playlist = disc.playlists[first]
            mpls = disc.root / 'PLAYLIST' / (first + '.mpls')
            original = disc_files.read_bytes(mpls)
            clip = _free_id(used) if edit.text else ""
            pid = 0x1800 if clip else scope.clip_pids[playlist.items[0].clip]
            assignments[edit.names] = pid, clip
            geometry = None if edit.text else _geometry(MPLS(mpls))

            def render_status(index, count, filename, fraction=0):
                value = 350 + int(100 * (number + (index - 1 + fraction) / count) / len(request.edits))
                label = f"MPLS {first} · {index}/{count} · {filename}"
                if fraction:
                    progress(value, 1000, f"{label} · PGS {fraction:.1%}")
                else:
                    stage(value, label)

            for name in edit.names:
                src = disc.root / 'PLAYLIST' / (name + '.mpls')
                raw = MPLS.with_subtitle(original if name == first else disc_files.read_bytes(src), pid,
                                         edit.language, text_clip=clip, replace_slot=edit.replace_slot)
                _put(folder, f"PLAYLIST/{name}.mpls", raw, True)
            events = list(_map_parts(edit, geometry, work, request.font_directory, request.animation_step, cancel, render_status))
            if clip:
                start = playlist.items[0].start
                data, clpi = make_textst(events, start, start + playlist.duration, edit.language, font_id, original[4:8])
                _put(folder, f"STREAM/{clip}.m2ts", data)
                _put(folder, f"CLIPINF/{clip}.clpi", clpi, True)
            else:
                for stem, frames in _split_pictures(disc, playlist, events):
                    sup = work / (stem + ".sup")
                    with sup.open('xb') as f:
                        f.write(clip_sup(frames, *geometry))
                    jobs.append((stem, pid, edit, sup))
            del events
        total = max(disc.size, 1)
        done = 0

        def transfer(amount, label):
            cancel()
            progress(450 + min(535, (done + amount) * 535 // total), 1000, label)

        for stem, pid, edit, sup in jobs:
            def mux_progress(value, label):
                transfer(disc.sizes[stem] * value // 1000, label)

            m2ts, clpi = _write_clip(request.tool, disc.media[stem], pid, edit.language, edit.replace_slot,
                                     sup, work, scope.deep_reports[stem], cancel_event, mux_progress, scope.compatible)
            m2ts.rename(media / m2ts.name)
            _put(folder, f"CLIPINF/{stem}.clpi", clpi.read_bytes(), True)
            done += disc.sizes[stem]
        label = translate_text("Copying unchanged disc files")
        stage(450 + done * 535 // total, label)
        changed = {p for p in folder.rglob('*') if p.is_file()}
        for path, directory in inventory:
            cancel()
            out = folder.parent / path.relative_to(disc.root.parent)
            if directory:
                out.mkdir(exist_ok=True)
            elif out not in changed:
                size = disc_files.getsize(path)
                with disc_files.open_binary(path) as src, out.open('xb') as dst:
                    while block := src.read(4 * 1024 * 1024):
                        cancel()
                        dst.write(block)
                        done += len(block)
                        transfer(0, label)
                    if dst.tell() != size:
                        raise OSError(str(path))
        stage(990, translate_text("Verifying output playlists, stream maps and subtitles"))
        _verify_disc(scope, request.edits, folder, assignments, cancel)
        _check_inputs(request, cancel_event)
        cancel()
        folder.parent.rename(target)
    message = translate_text("Blu-ray DIY completed: {path}").format(path=target)
    print(message, flush=True)
    progress(1000, 1000, message)
    return target


@dataclass(frozen=True)
class RejectedDisc:
    disc: Disc
    reason: str


@dataclass(frozen=True)
class DiscBatch:
    destination: Path
    volumes: tuple[tuple[str, AuthorRequest | RejectedDisc], ...]


@dataclass(frozen=True)
class DiscBatchResult:
    destination: Path | None
    completed: int
    failures: tuple[str, ...]

    def summary(self):
        message = translate_text("Blu-ray DIY finished. {completed} discs completed, {failed} failed.").format(
            completed=self.completed, failed=len(self.failures))
        return f"{message}\n{self.destination}" if self.destination else message

    def report(self):
        return "\n\n".join((self.summary(), *self.failures))


def plan_batch(requests):
    """Keep input order and disc numbers, including discs rejected before the worker starts."""
    if not requests:
        raise ValueError(translate_text("Check at least one available playlist."))
    ready = [r for r in requests if isinstance(r, AuthorRequest)]
    if len(requests) == 1 and ready:
        return ready[0]
    volumes = []
    for index, request in enumerate(requests, 1):
        disc = request.disc if isinstance(request, RejectedDisc) else request.scope.disc
        root = disc.image or disc.root.parent
        name = root.stem if disc.image else root.parent.name if root.name.upper() == "BDROM" else root.name
        volumes.append((f"{index:02d} - {name}", request))
    if not ready:
        failures = tuple(f"{name} · {r.reason}" for name, r in volumes)
        raise ValueError(DiscBatchResult(None, 0, failures).report())
    target = ready[0].destination
    if any(r.destination != target for r in ready):
        raise ValueError(translate_text("Choose a new destination folder."))
    for request in requests:
        if isinstance(request, RejectedDisc):
            _check_output_location(request.disc, target)
    if shutil.disk_usage(target.parent).free < sum(r.scope.disc.size for r in ready):
        raise ValueError(translate_text("Not enough space for a full disc copy."))
    return DiscBatch(target, tuple(volumes))


def author_batch(batch, cancel_event, progress, checked=None):
    """Publish verified volumes independently. Only the current volume owns temporary files."""
    target = batch.destination
    total = sum(max(1, r.scope.disc.size) for _, r in batch.volumes if isinstance(r, AuthorRequest))
    done = completed = 0
    failures = []
    if cancel_event.is_set():
        raise TaskCancelled()
    target.mkdir()
    try:
        for index, (name, request) in enumerate(batch.volumes, 1):
            if cancel_event.is_set():
                raise TaskCancelled()
            prefix = f"{index}/{len(batch.volumes)} · "
            print(prefix + name, flush=True)
            if isinstance(request, RejectedDisc):
                reason = request.reason
            else:
                size = max(1, request.scope.disc.size)

                def report(value, count, label):
                    progress(done + size * value // count, total, prefix + label)

                try:
                    author_disc(replace(request, destination=target / name), cancel_event, report, checked)
                except (OSError, ValueError, RuntimeError, LookupError, OverflowError, struct.error) as error:
                    reason = str(error) or type(error).__name__
                else:
                    completed += 1
                    reason = ""
                done += size
            if reason:
                failure = f"{name} · {reason}"
                failures.append(failure)
                print(failure, flush=True)
                progress(done, total, prefix + translate_text("Disc failed"))
        if cancel_event.is_set():
            raise TaskCancelled()
    finally:
        if not completed:
            # Never remove files added by another process.
            with suppress(OSError):
                target.rmdir()

    result = DiscBatchResult(target if completed else None, completed, tuple(failures))
    print(result.report(), flush=True)
    progress(total, total, result.summary())
    return result
