"""Plan peak space, package verified BDMV trees and compare source and output."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import shutil

from src.core import disc_files
from src.core.i18n import translate_text
from src.exports.utils import run_command_with_progress
from .diy_menu import slot_changes


MIB = 1024 * 1024
HEADERS = ("Category", "MPLS / M2TS", "Source", "Output", "Details")


def _image_space(size, sizes):
    # The default tsMuxeR layout uses a BD50 break. Besides its guard, a
    # straddling file can move wholly to layer two, leaving a gap on layer one.
    layer = 12219392 * 2048
    overhead = max(16 * MIB, len(sizes) * 65536, size // 100)
    required = size + overhead
    if size < 2 * layer and required >= layer - 18 * MIB:
        largest = max((n for n in sizes if n <= layer), default=0)
        required = min(2 * layer, size + 320 * MIB + largest) + overhead
    return required


def space_estimate(scope, mode, font_size):
    """Return peak working bytes and retained output bytes for one volume."""
    extra = 2 * font_size
    scratch = 0
    counted = set()
    for audio, edits, targets in ((True, scope.audio_edits, scope.audio_targets),
                                  (False, scope.edits, scope.targets)):
        for edit, target in zip(edits, targets):
            streams = set(target.clip_pids.items())
            if not audio and edit.text:
                playlist = scope.disc.playlists[edit.names[0]]
                streams.add((playlist.items[0].start, playlist.duration, playlist.version, edit.language, edit.parts))
            if streams <= counted:
                continue
            counted.update(streams)
            for part in edit.parts:
                if not part.path:
                    continue
                file = Path(part.path)
                size = scope.input_stamps[file][0]
                if audio:
                    track = part.track
                    # A movie container can be orders of magnitude larger than the chosen stream.
                    rate = track.bitrate or (640000 if track.codec == "ac3" else 1536000)
                    full = min(size, (track.duration or part.end - part.start) * rate // 720000 + MIB)
                    payload = min(full, (part.end - part.start) * rate // 720000 + MIB)
                    scratch += full + payload
                elif edit.text or file.suffix.lower() == ".sup":
                    payload = size * (3 if edit.text else 1)
                    scratch += payload
                else:
                    # Rendered PGS size varies with style and animation. Refine after rendering.
                    payload = max(size * 32, (part.end - part.start) * 8192 // 90000)
                    scratch += payload
                extra += payload * 11 // 10
    tree = scope.disc.size + extra + 2 * MIB
    if mode == "iso":
        image = _image_space(tree, scope.disc.sizes.values())
        return tree + scratch + image, image
    return tree + scratch, tree


def require_space(parent, size):
    free = shutil.disk_usage(parent).free
    if free < size:
        raise ValueError(translate_text("Estimated peak space {need:.1f} MiB exceeds {free:.1f} MiB available.").format(
            need=size / MIB, free=free / MIB))


def package_iso(request, folder, image, cancel_event, cancel, progress):
    """Build outside the input tree. Check the image without a second transport scan."""
    files = {}
    for path in folder.parent.rglob("*"):
        cancel()
        if path.is_file():
            files[path] = path.stat().st_size
    require_space(image.parent, _image_space(sum(files.values()), files.values()))
    label = translate_text("Building Blu-ray ISO")
    result = run_command_with_progress(
        [request.tool, "--bdmv-to-iso", str(folder), str(image)], cancel_event=cancel_event,
        log_template="tsMuxer command: {command}", progress_pattern=r'(\d{1,3}(?:\.\d+)?)% complete',
        progress=lambda value: progress(795 + value * 190 // 1000, 1000, label))
    if result.returncode or not image.is_file():
        raise RuntimeError(label + " · " + (result.stderr or result.stdout or str(result.returncode))[-1200:])
    progress(987, 1000, translate_text("Checking the ISO file tree"))
    with disc_files.session(image):
        for path, length in files.items():
            cancel()
            relative = path.relative_to(folder.parent)
            member = image / relative
            failed = translate_text("ISO verification failed for {path}.").format(path=relative)
            if disc_files.getsize(member) != length:
                raise ValueError(failed)
            # Verify all controls, including both copies. Sample the media boundaries.
            with path.open("rb") as original, disc_files.open_binary(member) as packed:
                if path.suffix.lower() in (".m2ts", ".ssif") and length > 131072:
                    for pos in (0, length - 65536):
                        original.seek(pos)
                        packed.seek(pos)
                        if packed.read(65536) != original.read(65536):
                            raise ValueError(failed)
                else:
                    while block := original.read(1024 * 1024):
                        cancel()
                        if packed.read(len(block)) != block:
                            raise ValueError(failed)


@dataclass(frozen=True)
class Comparison:
    source: Path
    destination: Path
    rows: tuple

    @property
    def path(self):
        return self.destination / "diy-report.txt"

    def text(self):
        lines = [str(self.source), str(self.destination), ""]
        for row in (tuple(translate_text(header) for header in HEADERS), *self.rows):
            lines.append("\t".join(str(cell).replace("\t", " ").replace("\n", " ") for cell in row))
        return "\n".join(lines) + "\n"


def _tracks(playlist, describe):
    tracks = defaultdict(lambda: defaultdict(list))
    for item in playlist.items:
        for t in item.tracks:
            if t.slot.startswith(("PG", "A")):
                codec = describe(t.stream).replace("Multichannel", translate_text("Multichannel"))
                text = f"0x{t.pid:04X} {codec} {t.stream.language}".rstrip()
                tracks[t.slot][text].extend(t.sources)
    return {slot: " / ".join(text if len(values) == 1 else text + " (" + ", ".join(dict.fromkeys(clips)) + ")"
                             for text, clips in values.items()) for slot, values in tracks.items()}


def compare(scope, new, reports, destination, image, describe, cancel):
    disc = scope.disc
    rows = []
    unchanged = translate_text("Unchanged")
    checked = translate_text("Verified")
    rows.append((translate_text("Disc size"), "BDMV", str(disc.size), str(new.size), f"{new.size - disc.size:+d} B"))
    if image:
        rows.append(("ISO", image.name, "", f"{image.stat().st_size} B", translate_text("File sizes, controls and media boundaries verified")))
    for name, original in disc.playlists.items():
        cancel()
        updated = new.playlists[name]
        changed = name in scope.write_playlists
        rows.append(("MPLS", name, original.source_digest.hex(), updated.source_digest.hex(),
                     translate_text("Updated") if changed else unchanged))
        if not changed:
            continue
        before, after = _tracks(original, describe), _tracks(updated, describe)
        for prefix in ("A", "PG"):
            mappings = slot_changes(scope, name, prefix) or (
                (slot, slot, "Unchanged", "") for slot in before if slot.startswith(prefix))
            for old, current, action, _ in mappings:
                rows.append((translate_text("Stream mapping"), name,
                             old + " · " + before[old] if old else "—",
                             current + " · " + after[current] if current else "—", translate_text(action)))
    for stem, report in reports.items():
        cancel()
        source = scope.deep_reports[stem]
        users = ", ".join(sorted(disc.references.get(stem, ())))
        rows.append(("M2TS", stem, f"{disc.sizes[stem]} B", f"{new.sizes[stem]} B", "MPLS " + users))
        for track in report["tracks"]:
            pid = track["pid"]
            if pid in scope.written_pids.get(stem, ()):
                rows.append((translate_text("Written track"), stem, "", f"0x{pid:04X} · {track['pesCount']} PES",
                             f"PTS {track['firstPts']} – {track['lastPts']} · SHA-256 {track['sha256']}"))
            elif track["codingType"] in (1, 2, 0x1b, 0x20, 0x24, 0xea):
                before = next(t for t in source["tracks"] if t["pid"] == pid)
                rows.append((translate_text("Video") + f" 0x{pid:04X}", stem, before["sha256"], track["sha256"],
                             f"{checked} · PTS {track['firstPts']} – {track['lastPts']} · PES / EP_map"))
        for pid in sorted(scope.removals.get(stem, ())):
            rows.append((translate_text("Delete"), stem, f"0x{pid:04X}", "—", checked))
        for warning in report.get("warnings", ()):
            rows.append((translate_text("Warning"), stem, "", "", str(warning)))
    for stem in sorted(scope.removed_text | (new.media.keys() - disc.media.keys())):
        rows.append(("TextST", stem, str(disc.sizes.get(stem, "—")), str(new.sizes.get(stem, "—")), checked))
    for relative in [*(f"PLAYLIST/{name}.mpls" for name in scope.write_playlists),
                     *(f"CLIPINF/{name}.clpi" for name in sorted(reports.keys() | (new.clips.keys() - disc.clips.keys())))]:
        cancel()
        if (new.root / relative).read_bytes() != (new.root / "BACKUP" / relative).read_bytes():
            raise ValueError(translate_text("BACKUP differs") + " · " + relative)
        rows.append(("BACKUP", relative, "", "", checked))
    for name, desc in scope.verified_inputs:
        rows.append((translate_text("Verified external track"), name, desc, "", checked))
    for finding in scope.findings:
        rows.append((translate_text(finding.level), finding.playlist or finding.clip, "", "",
                     translate_text(finding.message) + " · " + finding.detail))
    rows.append((translate_text("Deep check"), "M2TS",
                 translate_text("Verified source clips") + f" · {scope.verified}",
                 translate_text("Muxed clips") + f" · {len(reports)}",
                 translate_text("Reused checks {count}").format(count=len(scope.reused_clips))))
    return Comparison(disc.image or disc.root.parent, destination, tuple(rows))
