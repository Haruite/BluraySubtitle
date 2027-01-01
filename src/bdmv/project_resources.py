"""Read playlist descriptors in BD-J resources without extracting or running any application."""
from collections import defaultdict
from dataclasses import dataclass, replace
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
    base = text.casefold().removesuffix("_blo")
    key = re.sub(r"^t\d+\s+|[_ -]", "", base)
    if key.startswith(("menubackplate", "langselectbg")):
        return "Interactive menu"
    if base.lstrip("_").startswith("wrn_") or ("player" in key and "display" in key and key.startswith("dw")):
        return "Playback notice"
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
    # Equipment errors often carry a language and territory after the purpose.
    if (key.endswith(("warning", "warnings", "disclaimer", "parentalnotice"))
            or "error" in key and any(context in key for context in ("3d", "region", "player", "playback"))):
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


def playback_key(item):
    """Match the same playback window even if a source MPLS reorders its STN."""
    tracks = frozenset((t.slot.rstrip("0123456789"), t.pid, t.sources, t.stream, t.subpath, t.subclip, t.references)
                       for t in item.tracks)
    return replace(item, tracks=()), tracks


def timed_cards(playlist):
    """Recognize a silent sequence of equal-length video cards with an optional stop frame."""
    items = playlist.items
    if not items or any(item.angles or item.still or not any(t.slot == "V1" for t in item.tracks)
                        or any(not t.slot.startswith(("V", "MVC", "DV")) for t in item.tracks) for item in items):
        return False
    if 0 < items[-1].end - items[-1].start < 45000 / 2:
        items = items[:-1]
    if len(items) < 2 or playlist.chapters < len(items):
        return False
    length = items[0].end - items[0].start
    return (45000 <= length <= 15 * 45000 and all(i.end - i.start == length for i in items)
            and len({(i.clip, i.stc, i.start) for i in items}) == len(items))


def menu_background(playlist):
    """A long loop with one soundtrack, optionally preceded by a splash and intro."""
    if not playlist or len(playlist.items) < 20 or playlist.duration < 600 * 45000:
        return False
    loop = playlist.items[-1]
    if loop.end - loop.start < 5 * 45000:
        return False
    slots = {track.slot for track in loop.tracks}
    if not {"V1", "A1"} <= slots or slots - {"V1", "A1", "DV1", "MVC1"}:
        return False
    # For long backgrounds require an exact repetition of the entire
    # presentation, including its soundtrack, without an intro or angles.
    if loop.end - loop.start > 180 * 45000:
        # Only the first item lacks an incoming seamless connection.
        first, *repeats = playlist.items
        return (not loop.angles and replace(first, connection=loop.connection) == loop
                and all(item == loop for item in repeats))
    for repeats, item in enumerate(reversed(playlist.items)):
        if item.angles or (item.clip, item.start, item.end, item.stc) != (loop.clip, loop.start, loop.end, loop.stc):
            intro = playlist.duration - repeats * (loop.end - loop.start)
            return repeats >= len(playlist.items) - 1 or (repeats >= 19 and intro <= 180 * 45000)
    return True


def feature_tag(title):
    """Separate a project branch from the localized title and artwork identifiers."""
    key = re.sub(r"[^a-z0-9]", "", title.casefold())
    for prefix in ("fplmainfeature", "mainfeature", "mainmovie"):
        if key.startswith(prefix):
            suffix = key[len(prefix):]
            if suffix == "narrative":
                return "Narrative"
            return suffix
    return None


def project_records(data):
    """Read typed and legacy headers, including references with no PlayItem table."""
    for match in re.finditer(rb"\x00([^\x00])(?=[^\x00-\x1f])", data):
        start = match.end()
        end = start + match[1][0]
        if end + 4 > len(data):
            continue
        # Typed projects store a length-prefixed asset ID before the
        # four-byte playlist number. An empty ID takes only its length.
        size = int.from_bytes(data[end:end + 2], "big")
        pos = end + 2 + size
        typed = data[pos + 4:pos + 8] in (b"\x00\x022D", b"\x00\x023D")
        try:
            title = data[start:end].decode("utf-8")
            if typed and size and not data[end + 2:pos].decode("utf-8").isprintable():
                continue
        except UnicodeDecodeError:
            continue
        if not title.isprintable():
            continue
        # The wider playlist number predates the 2D/3D tag. Its PlayItems
        # still use the legacy layout. Locate the clock before choosing a width.
        if typed:
            end = pos
        for width in ((4,) if typed else (4, 6)):
            number = int.from_bytes(data[end:end + width], "big")
            if number > 99999 or end + width > len(data):
                continue
            pos = end + width + (4 if typed else 0)
            rate, seconds = struct.unpack_from(">ff", data, pos) if pos + 8 <= len(data) else (0, 0)
            count, first = struct.unpack_from(">II", data, pos + 8) if pos + 16 <= len(data) else (0, 0)
            timed = 1 <= rate <= 120 and 0 < seconds < math.inf
            if timed and 1 <= count <= 65535 and not first:
                break
            # A branch reference can stand alone. It carries no usable clock.
            if (typed and feature_tag(title) is not None or
                    timed and label_role(re.sub(r"^tmpl[\W_]*", "", title, flags=re.I)) == "Top menu"):
                count = 0
                break
        else:
            continue
        yield f"{number:05d}", title, seconds, count, typed, pos + 12


@dataclass(frozen=True)
class FeatureMarks:
    rate: float
    duration: float
    items: int
    marks: tuple[tuple[int, float], ...]


def _feature_marks(data, start, end, typed):
    """Read a complete, indexed table on the project's floating-point clock."""
    if end - start < 22:
        return None
    rate, duration, items, first_item = struct.unpack_from(">ffII", data, start)
    origin = struct.unpack_from(">f", data, start + (18 if typed else 16))[0]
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
    headers = list(project_records(data))
    records = []
    for i, (name, title, _, count, typed, pos) in enumerate(headers):
        tag = feature_tag(title)
        if tag is not None:
            end = headers[i + 1][-1] - 12 if i + 1 < len(headers) else len(data)
            records.append((name, tag, _feature_marks(data, pos - 12, end, typed) if count else None))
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


def _loose_descriptors(folder, check, suffix):
    """Visit resource directories, including in ISO images, without following disc-supplied paths."""
    pending = [(folder, 0)]
    for _ in range(256):
        if not pending:
            break
        path, depth = pending.pop()
        if check:
            check()
        entries = sorted(disc_files.listdir(path))
        pictures = {name[:-4].casefold() for name in entries if name.lower().endswith(".png")}
        for leaf in entries:
            if leaf in (".", "..") or any(c in leaf for c in "/\\:\0"):
                continue
            child = path / leaf
            if not disc_files.image_path(child) and child.is_symlink():
                continue
            logical = leaf.removesuffix(suffix)
            if logical != leaf and (logical in entries or not logical.lower().endswith((".xml", ".properties"))):
                logical = leaf
            if (logical.lower().endswith((".xml", ".properties", ".prop", ".qct", ".qcd"))
                    or leaf.lower() in ("bluray_project.bin", "images.txt", "language_streams.txt", "dictionary.txt", "map.txt")
                    or leaf.lower().endswith(".txt") and leaf[:-4].casefold() in pictures) and disc_files.isfile(child):
                yield child, path / logical
            elif depth < 3 and disc_files.isdir(child):
                pending.append((child, depth + 1))


def project_files(folder, objects, check, suffix=""):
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
                for file, logical in _loose_descriptors(path, check, suffix):
                    binary = file.name.lower() == "bluray_project.bin"
                    if 0 < disc_files.getsize(file) <= min(2 * limit if binary else limit, remaining):
                        raw = _project_bytes(file, disc_files.signature(file)) if binary else disc_files.read_bytes(file)
                        remaining -= len(raw)
                        yield logical.relative_to(folder).as_posix(), raw
            elif name.lower().endswith(".jar") and disc_files.getsize(path) <= 32 * 1024 * 1024:
                with disc_files.open_binary(path) as stream, ZipFile(stream) as jar:
                    for entry in jar.infolist():
                        if entry.flag_bits & 1 or not entry.filename.lower().endswith(
                                (".xml", ".properties", "bluray_project.bin", ".qct", ".qcd", "dictionary.txt")):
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


def properties(raw):
    fields = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        field, sep, value = line.strip().partition("=")
        if sep and not field.startswith(("#", "!")):
            fields[field.strip().casefold()] = value.strip()
    return fields


def project_documents(files):
    """Share parsed XML between playlist, track and scene-button readers."""
    for path, data in files.items():
        if not path.lower().endswith(".xml"):
            continue
        # Some authoring tools put a comment block before the XML declaration.
        # Keep the declaration's encoding and let the parser ignore commented-out data.
        start = data.find(b"<?xml ")
        if start > 0 and data[:start].rstrip().endswith(b"-->"):
            data = data[start:]
        try:
            yield path, ET.fromstring(data)
        except (ET.ParseError, ValueError, LookupError):
            continue


def _records(document):
    if isinstance(document, bytes):
        grouped = defaultdict(dict)
        for line in document.decode("utf-8", "replace").splitlines():
            match = re.fullmatch(r"\s*(?:playlist|mpls)[._](\d{1,5})[._](\w+)\s*[:=]\s*(.+)", line, re.I)
            if match:
                grouped[match[1]][match[2].lower()] = match[3].strip()
        for key, values in grouped.items():
            yield dict(values, id=key), ()
        return
    for element in document.iter():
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


def validate_playlist(record, playlist, clips, role):
    if not playlist or not playlist.items:
        return "Missing playlist"
    count = len(playlist.items)
    declared = int(record["playitems"]) if record.get("playitems") else count
    seconds = playlist.duration / 45000
    time = record.get("duration_ms") or record.get("duration")
    if declared != count:
        # A menu manifest can omit the final loop. Verify the declared count
        # and exact duration of the remaining items before accepting it.
        if not (time and declared == count - 1 and (
                role == "Top menu" and menu_background(playlist) or
                role == "Interactive menu" and count > 1 and playlist.items[-1] == playlist.items[-2])):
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
        # Menu descriptors can list angles once per authored item, before loop expansion.
        if (expected != actual and expected != [max(actual)]
                and not (role == "Interactive menu" and set(expected) == set(actual) == {1})):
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


def playlist_resources(files, playlists, documents):
    """Keep the original properties of validated XML entries for matching button tables."""
    result = []
    seen = set()
    for source, raw in files.items():
        if (source not in documents and not source.lower().endswith(".properties")) or raw in seen:
            continue
        seen.add(raw)
        try:
            for record, clips in _records(documents.get(source, raw)):
                number = (record.get("id") or record.get("value") or record.get("number")
                          or record.get("playlistid") or record.get("file", ""))
                text = record.get("name") or record.get("key") or record.get("title", "")
                if not text or not re.fullmatch(r"[0-9]{1,5}(?:\.mpls)?", number, re.I):
                    continue
                name = number.split(".")[0].zfill(5)
                role = label_role(text)
                try:
                    reason = validate_playlist(record, playlists.get(name), clips, role)
                except (ValueError, OverflowError):
                    reason = "Invalid metadata"
                result.append((ResourceTitle(name, text[:256], source, role, reason), record))
                if len(result) >= 4096:
                    return tuple(result)
        except (ValueError, LookupError, ET.ParseError):
            continue
    return tuple(result)
