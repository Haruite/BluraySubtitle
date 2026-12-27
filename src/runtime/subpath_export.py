"""Plan independent PiP, auxiliary STN streams and physical SubPath exports."""
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from src.bdmv.clpi import CLPI
from src.bdmv.mpls import MPLS, tracks_for_windows
from src.bdmv.track_names import OutputTrackName, formatted_track_name, slot_id
from src.core.filenames import FilenamePreferences
from src.core import disc_files
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command
from . import TaskCancelled
from .disc_demux import DiscDemuxer, Source
from .disc_pipeline import mux_disc


@dataclass(frozen=True)
class Choice:
    name: str
    label: str
    slots: tuple[str, ...]
    clips: tuple[str, ...]
    paths: tuple[int, ...]
    clock: int | None = None
    raw: bool = False
    span: tuple[int, int] | None = None

    def bounds(self, playlist, window):
        if self.raw:
            return None
        if self.clock is not None:
            return 0, sum((s.end - s.start) * 2 for s in playlist.sub_items[self.clock])
        start, end = window or (0, 2 * playlist.duration)
        if self.span:
            start, end = max(start, self.span[0]), min(end, self.span[1])
        return start, end

    def filename(self, playlist, chapter, window):
        stem = playlist.name + (f"-A{chapter.angle}" if chapter.angle_count > 1 else "")
        if window and not self.raw and self.clock is None:
            stem += f"-{window[0]}-{window[1]}"
        return stem + "-" + self.name


@dataclass(frozen=True)
class Export:
    output: Path
    source: Source | Path
    metadata: bytes = b""


def candidates(playlist, chapter=None):
    """Connect only explicitly associated audio and PG ordinals to secondary video."""
    tracks = {}
    primary = playlist.clips
    angles = {item.clip: span.stem for item, span in zip(playlist.items, chapter.timeline.items)
              if item.angles} if chapter else {}
    for item in playlist.items:
        for track in item.tracks:
            tracks.setdefault(track.slot, []).append(track)

    def choice(slots, label, suffix):
        refs = tuple(sorted({t.subpath for slot in slots for t in tracks[slot] if t.subpath is not None}))
        files = tuple(dict.fromkeys(angles.get(track.sources[0], f)
                                    for slot in slots for track in tracks[slot] for f in track.sources))
        clock = next((ref for ref in refs if ref < len(playlist.subpaths)
                      and playlist.subpaths[ref][0] in (2, 6)), None)
        return Choice("-".join(slots) + suffix, label, slots, files, refs, clock)

    def video_parts(option):
        # A declared gap between two appearances is not missing video. Emit one
        # continuous output per appearance and retain its original offset in JSON.
        if not chapter or option.clock is not None:
            yield option
            return
        spans = []
        for play, interval in zip(playlist.items, chapter.timeline.items):
            for track in play.tracks:
                if track.slot != option.slots[0]:
                    continue
                ref = track.subpath
                if ref is not None and ref < len(playlist.sub_items) and playlist.subpaths[ref][0] == 5:
                    spans.extend(s.interval(chapter.timeline) for s in playlist.sub_items[ref]
                                 if s.sync_item < len(playlist.items))
                else:
                    spans.append((interval.start, interval.end))
        merged = []
        for start, end in sorted(set(spans)):
            if merged and start <= merged[-1][1]:
                merged[-1] = merged[-1][0], max(end, merged[-1][1])
            else:
                merged.append((start, end))
        for i, span in enumerate(merged, 1):
            name = option.name if len(merged) == 1 else option.name.removesuffix(".mkv") + f"-{i:02}.mkv"
            yield replace(option, span=span, name=name)

    for slot, rows in tracks.items():
        if slot.startswith("SV"):
            related = []
            for row in rows:
                for prefix, indexes in zip(("SA", "SPG"), row.references):
                    for index in indexes:
                        name = prefix + str(index + 1)
                        if name in tracks and name not in related:
                            related.append(name)
            if related:
                combined = choice((slot, *related), "PiP with linked tracks", ".mkv")
                if combined.clock is None or combined.paths == (combined.clock,):
                    yield from video_parts(combined)
            yield from video_parts(choice((slot,), "PiP video", ".mkv"))
        elif slot.startswith("SA"):
            yield choice((slot,), "Secondary audio", ".mka")
        elif slot.startswith("SPG"):
            yield choice((slot,), "PiP subtitles", ".mks")
        elif any(t.subpath is not None for t in rows):
            if slot.startswith("A"):
                yield choice((slot,), "SubPath audio", ".mka")
            elif slot.startswith("PG"):
                yield choice((slot,), "SubPath subtitles", ".mks")
            elif slot.startswith("DV"):
                yield choice((slot,), "Dolby Vision enhancement layer", ".mkv")
    # Raw menu, slideshow, 3D and other out-of-mux clips may have no selectable STN slot.
    refs = {}
    for number, items in enumerate(playlist.sub_items):
        for item in items:
            for clip, _ in item.clips:
                if clip not in primary:
                    refs.setdefault(clip, set()).add(number)
    for clip, numbers in refs.items():
        yield Choice(clip + ".m2ts", "Whole source clip", (), (clip,), tuple(sorted(numbers)), raw=True)


def _metadata(playlist, chapter, choice, source):
    paths = {str(i): {"type": playlist.subpaths[i][0],
                      "items": [asdict(s) for s in playlist.sub_items[i]]} for i in choice.paths}
    data = {
        "playlist": playlist.name, "angle": chapter.angle, "slots": choice.slots,
        "subPathClock": source.subpath_clock, "range90kHz": [source.start, source.end],
        "subPaths45kHz": paths, "pip45kHz": [asdict(p) for p in playlist.pip
                                           if f"SV{p.video + 1}" in choice.slots],
        "playItems45kHz": [{"clip": name, "in": start, "out": end, "stc": stc}
                           for (name, start, end), stc in zip(chapter.in_out_time, chapter.stc_ids)],
    }
    return (json.dumps(data, indent=2) + "\n").encode("utf-8")


def _whole_audio_source(mpls, playlist, item, slots):
    """Legacy CLI fallback only when one physical PID exactly covers the independent clock."""
    items = playlist.sub_items[item.clock]
    if (len(slots) != 1 or slots[0]["type"] != "audio" or len(items) != 1 or len(items[0].clips) != 1
            or len(set(slots[0]["_mpls_m2ts_pid_pairs"])) != 1):
        return None
    clip, stc = items[0].clips[0]
    try:
        info = CLPI(mpls.parents[1] / "CLIPINF" / (clip + ".clpi"))
        if sum(len(a["STCSequences"]) for a in info.data["SequenceInfo"]["ATCSequences"]) != 1:
            return None
        clock = info.clock(stc)
    except (OSError, IndexError, KeyError, ValueError):
        return None
    if (clock["PresentationStartTime"], clock["PresentationEndTime"]) != (items[0].start, items[0].end):
        return None
    path = mpls.parents[1] / "STREAM" / (clip + ".m2ts")
    return Source(str(path), (dict(slots[0], _physical_pid=True),))


def plan_exports(folder, playlist, chapter, selected, window=None, *, formats=FilenamePreferences()):
    """Use validated playlist IDs for all generated filenames. Do all collision checks up front."""
    if not selected:
        raise ValueError(translate_text("Select at least one track or clip."))
    if not folder or not Path(folder).is_dir():
        raise ValueError(translate_text("Output folder is not selected"))
    mpls = Path(chapter.file_path)
    if not mpls.stem.isascii() or not mpls.stem.isdigit() or mpls.stem != playlist.name:
        raise ValueError(str(mpls))
    root = mpls.parents[2]
    destination = Path(folder).absolute() / (root.stem if disc_files.is_image(root) else root.name) / "SubPaths"
    if destination.resolve().is_relative_to(root.resolve()):
        raise ValueError(translate_text("Choose an output folder outside the source disc."))
    stream = mpls.parents[1] / "STREAM"
    rows = []
    if any(item.slots for item in selected):
        require_tool_path("TS_MUXER_PATH")
        require_tool_path("MKV_MERGE_PATH")
        rows = MPLS(str(mpls), strict=False).get_tracks_info()
    native_clock = True
    if any(item.clock is not None for item in selected):
        help_result = run_command([require_tool_path("TS_MUXER_PATH"), "--help"], capture_output=True, timeout=5)
        if help_result.returncode:
            raise RuntimeError(translate_text("Use the tsMuxer executable from Haruite/tsMuxer."))
        native_clock = b"--subpath-clock" in help_result.stdout + help_result.stderr
    jobs = []
    occupied = set()
    for item in selected:
        if window and (item.raw or item.clock is not None):
            raise ValueError(translate_text("An independent SubPath requires its full clock."))
        if item.raw:
            source = stream / item.name
            files = (source,)
            metadata = b""
        else:
            bounds = item.bounds(playlist, window)
            if not 0 <= bounds[0] < bounds[1] or (item.clock is None and bounds[1] > chapter.timeline.duration):
                raise ValueError(translate_text("Invalid SubPath interval for {name}.").format(name=item.name))
            available = {slot_id(row): row for row in tracks_for_windows(rows, chapter.timeline, [bounds])}
            slots = []
            for name in item.slots:
                row = available.get(name)
                if not row or not row["_mpls_append_compatible"]:
                    raise ValueError(translate_text("Selected tracks are unavailable in {path}. {tracks}").format(
                        path=mpls, tracks=name))
                kind = row["codec_type"]
                title = OutputTrackName(formats.label("SubPath track", slot=name))
                text = formatted_track_name(row, mpls, row.get("language"), title, formats)
                slots.append(dict(row, type="subtitles" if kind == "subtitle" else kind, track_name=text))
            source = Source(str(mpls), tuple(slots), *bounds, chapter.angle, item.clock)
            if item.clock is not None and not native_clock:
                source = _whole_audio_source(mpls, playlist, item, slots)
                if not source:
                    raise ValueError(translate_text("Update tsMuxer to a version that supports --subpath-clock."))
            files = [stream / (clip + ".m2ts") for clip in item.clips]
            if not files:
                raise ValueError(translate_text("Invalid SubPath reference"))
            metadata = _metadata(playlist, chapter, item, source) if item.slots[0].startswith("SV") else b""
        for path in files:
            if not disc_files.isfile(path) or not disc_files.getsize(path):
                raise FileNotFoundError(str(path))
        output = destination / item.filename(playlist, chapter, window)
        for path in (output, output.with_suffix(".json")) if metadata else (output,):
            if os.path.lexists(path) or path in occupied:
                raise FileExistsError(str(path))
            occupied.add(path)
        jobs.append(Export(output, source, metadata))
    return tuple(jobs)


def export_subpaths(jobs, cancel, progress):
    """Use the same extraction reports and final track verification as a disc remux."""
    reader = None
    for index, job in enumerate(jobs):
        if cancel.is_set():
            raise TaskCancelled()
        output = job.output
        output.parent.mkdir(parents=True, exist_ok=True)

        def step(value):
            progress((index * 1000 + value) // len(jobs))

        if isinstance(job.source, Path):
            size = disc_files.getsize(job.source)
            with disc_files.open_binary(job.source) as src, output.open("xb") as dst:
                try:
                    remaining = size
                    while remaining:
                        if cancel.is_set():
                            raise TaskCancelled()
                        block = src.read(min(1024 * 1024, remaining))
                        if not block:
                            raise OSError(str(job.source))
                        dst.write(block)
                        remaining -= len(block)
                        step(1000 - 1000 * remaining // size)
                    dst.flush()
                except (OSError, TaskCancelled):
                    dst.close()
                    output.unlink(missing_ok=True)
                    raise
        else:
            if reader is None:
                reader = DiscDemuxer(None, cancel)
            with TemporaryDirectory(prefix=".subpath-", dir=output.parent) as tmp:
                work = Path(tmp)
                media, = reader.extract_ranges((job.source,), work / "tracks", lambda v: step(3 * v // 4))
                if cancel.is_set():
                    raise TaskCancelled()
                mux_disc(media, str(output), work, cancel_event=cancel, mux_progress=lambda v: step(750 + v // 4))
                if job.metadata:
                    with output.with_suffix(".json").open("xb") as file:
                        file.write(job.metadata)
        step(1000)
        yield output
