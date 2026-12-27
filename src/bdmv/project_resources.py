"""Read playlist descriptors in BD-J resources without extracting or running any application."""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import math
import re
import struct
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
import zlib

from src.core import disc_files
from src.core.media_language import normalize_track_language
from .scan_cache import current_scan, jar_entries


@dataclass(frozen=True)
class ResourceTitle:
    name: str
    text: str
    source: str
    role: str
    reason: str = ""
    caption: str | None = None  # Empty for internal identifiers, None for ordinary titles.


def label_role(text):
    key = re.sub(r"^T\d+\s+|[_ -]", "", text, flags=re.I).casefold()
    if key in ("feature", "mainfeature", "mainmovie", "mainprogram"):
        return "Main feature"
    if key in ("topmenu", "mainmenu", "menuvid", "menuloop"):
        return "Top menu"
    if key in ("nocreditopening", "creditlessopening", "cleanopening", "ncop"):
        return "Clean opening"
    if key in ("nocreditending", "creditlessending", "cleanending", "nced"):
        return "Clean ending"
    if "copyright" in key and ("warning" in key or "notice" in key):
        return "Copyright notice"
    if key.endswith(("warning", "warnings", "disclaimer", "regionerror", "parentalnotice")):
        return "Playback notice"
    if key.endswith("logo") or key == "logofirstplay":
        return "Distributor logo"
    if key in ("testpattern", "testpatterns", "calibration", "calibrationpattern"):
        return "Test patterns"
    if key.startswith("dubcredit"):
        return "Dub credits"
    if key.startswith(("trailer", "forcedtrailer", "teaser")):
        return "Promotional video"
    if key in ("audiocommentary", "commentary", "directorcommentary"):
        return "Audio commentary"
    return ""


def menu_background(playlist):
    """A long, continuous loop with one soundtrack, optionally preceded by a menu intro."""
    if not playlist or len(playlist.items) < 20 or playlist.duration < 600 * 45000:
        return False
    loop = playlist.items[-1]
    if not 5 * 45000 <= loop.end - loop.start <= 180 * 45000:
        return False
    slots = {track.slot for track in loop.tracks}
    if not {"V1", "A1"} <= slots or slots - {"V1", "A1", "DV1", "MVC1"}:
        return False
    return all((item.clip, item.start, item.end, item.stc) == (loop.clip, loop.start, loop.end, loop.stc)
               and not item.angles for item in playlist.items[1:])


# The tag is a length-prefixed project name, followed by a reserved word,
# playlist number and a length-prefixed 2D/3D type.
_FEATURE = re.compile(
    rb"\x00(?:\x0fFPL_MainFeature|\x13FPL_MainFeature_([a-z]{3})|\x19FPL_MainFeature_(Narrative))"
    rb"\x00\x00(.{4})\x00\x02[23]D", re.DOTALL,
)


@dataclass(frozen=True)
class FeatureMarks:
    rate: float
    duration: float
    items: int
    marks: tuple[tuple[int, float], ...]


def _feature_marks(data, start, end):
    """Read a complete, indexed table on the project's floating-point clock."""
    if end - start < 22:
        return None
    rate, duration, items, first_item, _, origin = struct.unpack_from(">ffIIHf", data, start)
    if not (1 <= rate <= 120 and 0 < duration < math.inf and items and first_item == 0 and math.isfinite(origin)):
        return None
    pos = data.find(b"\x00\x00\x00\x00\x00\x0aentry-mark", start + 22, end)
    if pos < start + 26:
        return None
    marks = project_marks(data, pos, end, origin)
    return FeatureMarks(rate, duration, items, marks) if marks else None


def project_marks(data, pos, end, origin):
    count = struct.unpack_from(">I", data, pos - 4)[0]
    if not 0 < count <= 65535 or pos + count * 20 > end:
        return None
    marks = []
    for index in range(count):
        number, length, label, stamp = struct.unpack_from(">IH10sf", data, pos + index * 20)
        if number != index or length != 10 or label not in (b"entry-mark", b"link point") or not math.isfinite(stamp):
            return None
        marks.append((1 if label == b"entry-mark" else 2, stamp - origin))
    return tuple(marks)


@lru_cache(maxsize=4)
def _project_bytes(path, signature):
    # Chapter repair can request the same project before the menu inventory is built.
    return disc_files.read_bytes(path)


@lru_cache(maxsize=16)
def _read_features(path, signature):
    """Share parsed metadata across playlists, invalidating it with the file or ISO."""
    data = _project_bytes(path, signature)
    headers = list(_FEATURE.finditer(data))
    records = []
    for i, header in enumerate(headers):
        number = int.from_bytes(header[3], "big")
        if number > 99999:
            continue
        end = headers[i + 1].start() if i + 1 < len(headers) else len(data)
        tag = (header[1] or header[2] or b"").decode("ascii")
        records.append((f"{number:05d}", tag, _feature_marks(data, header.end(), end)))
    return tuple(records)


def bdj_features(folder, check=None):
    """Read the main, localized and narrative presentations without running BD-J."""
    scan = current_scan.get()
    if scan and folder in scan.branches:
        return scan.branches[folder]
    records = []
    for name in jar_entries(folder):
        if check:
            check()
        if len(name) != 5 or not name.isascii() or not name.isdigit():
            continue
        path = folder / name / "bluray_project.bin"
        if disc_files.isfile(path) and disc_files.getsize(path) <= 4 * 1024 * 1024:
            records.extend(_read_features(path, disc_files.signature(path)))
    result = tuple(records)
    if scan:
        scan.branches[folder] = result
    return result


def _binary_menu(source, raw, playlists):
    """The typed layout includes an extra reserved word and a length-prefixed 2D/3D field."""
    tag = b"\x00\x0eTMPL Main Menu"
    for match in re.finditer(tag, raw):
        tail = raw[match.end():match.end() + 18]
        if len(tail) < 12:
            continue
        typed = tail[:2] == bytes(2) and tail[6:10] in (b"\0\x022D", b"\0\x023D")
        value = int.from_bytes(tail[2:6] if typed else tail[:4], "big")
        offset = 10 if typed else 4
        if value > 99999 or len(tail) < offset + 8:
            continue
        rate, seconds = struct.unpack_from(">ff", tail, offset)
        if not (1 <= rate <= 120 and math.isfinite(seconds) and seconds > 0):
            continue
        name = f"{value:05d}"
        playlist = playlists.get(name)
        reason = "" if menu_background(playlist) else "Unverified reference" if playlist else "Missing playlist"
        yield ResourceTitle(name, "TMPL Main Menu", source, "Top menu", reason)


def _loose_descriptors(folder, check):
    """Visit resource directories, including in ISO images, without following disc-supplied paths."""
    pending = [(folder, 0)]
    for _ in range(256):
        if not pending:
            break
        path, depth = pending.pop()
        if check:
            check()
        for leaf in sorted(disc_files.listdir(path)):
            if leaf in (".", "..") or not re.fullmatch(r"[\w .-]+", leaf):
                continue
            child = path / leaf
            if not disc_files.image_path(child) and child.is_symlink():
                continue
            if (leaf.lower().endswith((".xml", ".properties")) or
                    leaf in ("bluray_project.bin", "thumbnails_tm.txt")) and disc_files.isfile(child):
                yield child
            elif depth < 3 and "." not in leaf and disc_files.isdir(child):
                pending.append((child, depth + 1))


def project_files(folder, objects, check):
    """Limit both packed and expanded data. Disc strings are never joined to host paths."""
    references = {ref + (".jar" if kind == 1 else "") for obj in objects for kind, ref, _ in obj.cache}
    remaining = 32 * 1024 * 1024
    limit = 2 * 1024 * 1024
    if not disc_files.isdir(folder):
        return
    files = [n for n in jar_entries(folder) if re.fullmatch(r"[0-9]{5}(?:\.jar)?", n, re.I)]
    for name in sorted(files, key=lambda n: (n not in references, n)):
        if check:
            check()
        path = folder / name
        try:
            if disc_files.isdir(path):
                for file in _loose_descriptors(path, check):
                    binary = file.name == "bluray_project.bin"
                    if 0 < disc_files.getsize(file) <= min(2 * limit if binary else limit, remaining):
                        raw = _project_bytes(file, disc_files.signature(file)) if binary else disc_files.read_bytes(file)
                        remaining -= len(raw)
                        yield file.relative_to(folder).as_posix(), raw
            elif name.lower().endswith(".jar") and disc_files.getsize(path) <= 32 * 1024 * 1024:
                with disc_files.open_binary(path) as stream, ZipFile(stream) as jar:
                    for entry in jar.infolist():
                        if entry.flag_bits & 1 or not (entry.filename.lower().endswith(
                                (".xml", ".properties", "bluray_project.bin")) or entry.filename in (
                                "eng/tblAudio_res.qct", "eng/tblSubtitles_res.qct", "eng/tblMoments_res.qct",
                                "eng/tblCastCrew_res.qct", "eng/tblMain_res.qct", "common/playlist_warns_res.qct")):
                            continue
                        if not 0 < entry.file_size <= min(limit, remaining):
                            continue
                        if check:
                            check()
                        raw = jar.read(entry)
                        remaining -= len(raw)
                        yield name + "/" + entry.filename, raw
        except (OSError, ValueError, BadZipFile, NotImplementedError, zlib.error, EOFError):
            continue


def _records(name, raw):
    if name.lower().endswith(".properties"):
        grouped = defaultdict(dict)
        for line in raw.decode("utf-8", "replace").splitlines():
            match = re.fullmatch(r"\s*(?:playlist|mpls)[._](\d{1,5})[._](\w+)\s*[:=]\s*(.+)", line, re.I)
            if match:
                grouped[match[1]][match[2].lower()] = match[3].strip()
        for key, values in grouped.items():
            yield dict(values, id=key), ()
        return
    root = ET.fromstring(raw)
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1].lower() not in ("playlist", "mpls"):
            continue
        attrs = {k.lower(): v.strip() for k, v in element.attrib.items()}
        for node in element:
            if node.text and not len(node):
                attrs.setdefault(node.tag.rsplit("}", 1)[-1].lower(), node.text.strip())
        items = [x for x in element if x.tag.rsplit("}", 1)[-1].lower() == "playitem"]
        clips = []
        for item in items:
            source = next((s for s in item if s.tag.rsplit("}", 1)[-1].lower() == "angle"), item)
            ref = source.get("clip") or source.get("clip_id") or source.get("clipId") or source.get("file")
            if ref:
                clips.append(Path(ref).stem)
        yield attrs, tuple(clips)


def _validate(record, playlist, clips, role):
    if not playlist or not playlist.items:
        return "Missing playlist"
    count = len(playlist.items)
    declared = int(record["playitems"]) if record.get("playitems") else count
    seconds = playlist.duration / 45000
    time = record.get("duration_ms") or record.get("duration")
    if declared != count:
        # A menu manifest can omit the final loop. Verify the declared count
        # and exact duration of the remaining items before accepting it.
        if not (time and role == "Top menu" and declared == count - 1 and menu_background(playlist)):
            return "Clip mismatch"
        last = playlist.items[-1]
        seconds -= (last.end - last.start) / 45000
    if time:
        duration = 0
        for part in time.split(":"):
            duration = duration * 60 + float(part)
        if record.get("duration_ms"):
            duration /= 1000
        if not math.isfinite(duration) or abs(seconds - duration) > .1:
            return "Duration mismatch"
    if clips and tuple(item.clip for item in playlist.items) != clips:
        return "Clip mismatch"
    if record.get("angles"):
        expected = [int(value) for value in record["angles"].split(",")]
        actual = [1 + len(i.angles) for i in playlist.items]
        if expected != actual and expected != [max(actual)]:
            return "Angle mismatch"
    for field, prefix in (("aud", "A"), ("sub", "PG")):
        if not record.get(field):
            continue
        expected = [normalize_track_language(v) for v in record[field].split(",")]
        for item in playlist.items:
            actual = [normalize_track_language(t.stream.language) for t in item.tracks if t.slot.startswith(prefix)]
            if actual != expected:
                return "Track mismatch"
    if role == "Top menu" and record.get("loop", "").lower() == "true" and "Repeated clips" in playlist.features:
        return ""
    if not time and not clips:
        return "Unverified reference"
    return ""


def playlist_resources(files, playlists):
    """Keep the original properties of validated XML entries for matching button tables."""
    result = []
    seen = set()
    for source, raw in files.items():
        if not source.lower().endswith((".xml", ".properties")) or raw in seen:
            continue
        seen.add(raw)
        try:
            for record, clips in _records(source, raw):
                number = (record.get("id") or record.get("value") or record.get("number")
                          or record.get("playlistid") or record.get("file", ""))
                text = record.get("name") or record.get("key") or record.get("title", "")
                if not text or not re.fullmatch(r"[0-9]{1,5}(?:\.mpls)?", number, re.I):
                    continue
                name = number.split(".")[0].zfill(5)
                role = label_role(text)
                try:
                    reason = _validate(record, playlists.get(name), clips, role)
                except (ValueError, OverflowError):
                    reason = "Invalid metadata"
                result.append((ResourceTitle(name, text[:256], source, role, reason), record))
                if len(result) >= 4096:
                    return tuple(result)
        except (ValueError, LookupError, ET.ParseError):
            continue
    return tuple(result)
