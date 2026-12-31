"""Read-only BDMV inventory and bounded PMT probes for referenced clips."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
import os
import struct

from . import bdj
from .chapter import Chapter
from .clpi import CLPI, ClipProperties, read_clip
from .mpls import MPLS
from .core import unpack_bytes
from .control_data import PiP, StaticHDR, extensions as _extensions, playlist_extensions
from .m2ts import M2TS
from .inspection import NavigationIssue, index_objects, playlist_checks
from .structures import MPLSHeader, STNTable, StreamEntry, SubPath
from .structures.sub_path import SubPlayItem
from src.core import disc_files
from src.core.i18n import translate_text


PMT_REPEAT = "Incomplete final PMT repeat"
PG_MASK = (1 << 37) | (1 << 36)
PLAYBACK_RESTRICTIONS = ((42, "Audio change"), (37, "PG on/off"), (36, "PG change"), (40, "Angle change"))
STN_GROUPS = ("V", "A", "PG", "IG", "SA", "SV", "SPG", "DV")


@dataclass(frozen=True)
class Finding:
    message: str
    detail: str = ""
    playlist: str = ""
    item: int | None = None
    clip: str = ""
    blocking: bool = False
    diagnostics: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def level(self):
        if self.blocking:
            return "Blocker"
        if self.message in (PMT_REPEAT, "tsMuxeR warning", "Audio ends early",
                            "SUP frame rate differs from video", "Missing ASS font",
                            "Menu selection may change", "Track mismatch"):
            return "Warning"
        return "Review"

    @classmethod
    def pmt_repeat(cls, clip, pid, received, total):
        return cls(PMT_REPEAT, f"PMT · PID 0x{pid:04X} · {received}/{total} B", clip=clip,
                   diagnostics=dict(pid=pid, receivedBytes=received, sectionBytes=total))


@dataclass(frozen=True)
class Stream:
    coding: int
    language: str = ""
    audio_format: int = 0
    sample_rate: int = 0


@dataclass(frozen=True)
class Track:
    slot: str
    pid: int
    stream: Stream
    sources: tuple[str, ...]
    subpath: int | None
    subclip: int = 0
    references: tuple[tuple[int, ...], ...] = ()


@dataclass(frozen=True)
class PlayItem:
    clip: str
    start: int
    end: int
    stc: int
    connection: int
    mask: int
    tracks: tuple[Track, ...]
    angles: tuple[str, ...]
    still: int
    angle_stcs: tuple[int, ...] = ()
    video_format: tuple[int, int] = ()

    @property
    def pg_count(self):
        return sum(track.slot.startswith("PG") for track in self.tracks)


@dataclass(frozen=True)
class Playlist:
    name: str
    items: tuple[PlayItem, ...]
    subpaths: tuple[tuple[int, tuple], ...]
    chapters: int
    features: frozenset[str]
    mask: int
    source_digest: bytes = field(default=b"", compare=False)
    hdr: tuple[StaticHDR, ...] = ()
    pip: tuple[PiP, ...] = ()
    sub_items: tuple[tuple[SubPlayItem, ...], ...] = ()
    version: str = ""

    @property
    def clips(self):
        return {clip for item in self.items for clip in (item.clip, *item.angles)}

    @property
    def duration(self):
        return sum(item.end - item.start for item in self.items)

    @property
    def next_pg_slots(self):
        return sorted({item.pg_count + 1 for item in self.items})

    @property
    def timeline(self):
        return tuple((i.clip, i.start, i.end) for i in self.items)

    def sort_key(self):
        # Discount replayed windows, including menu loops.
        windows = set(self.timeline)
        unique_duration = sum(end - start for _, start, end in windows)
        # Sub-second differences in authored endpoints should not favor a stripped STN.
        return (-round(unique_duration / 45000), -sum(len(i.tracks) for i in self.items), -self.chapters, self.name)


@dataclass(frozen=True)
class Clip:
    streams: dict[int, Stream]
    windows: dict[int, tuple[int, int]]
    packets: int
    uhd: bool
    mvc_index: bytes = b""
    text_only: bool = False
    pcr_pid: int = 0
    properties: ClipProperties | None = None


@dataclass
class Disc:
    root: Path
    image: Path | None = None
    playlists: dict[str, Playlist] = field(default_factory=dict)
    chapters: dict[str, Chapter] = field(default_factory=dict)
    clips: dict[str, Clip] = field(default_factory=dict)
    media: dict[str, Path] = field(default_factory=dict)
    transport: dict[str, dict[int, Stream]] = field(default_factory=dict)
    references: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    track_references: dict[tuple[str, int], set[str]] = field(default_factory=lambda: defaultdict(set))
    # Verified transport reports belong to this loaded source snapshot only.
    version_roles: dict[str, list] = field(default_factory=dict, repr=False)
    menu_references: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict, repr=False)
    input_checks: dict[tuple, object] = field(default_factory=dict, repr=False)
    deep_checks: dict[tuple, dict] = field(default_factory=dict, repr=False)
    reserved: dict[str, set[int]] = field(default_factory=lambda: defaultdict(set))
    features: set[str] = field(default_factory=set)
    findings: list[Finding] = field(default_factory=list)
    stamps: dict[Path, tuple[int, int]] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)
    ssif_sizes: dict[str, int] = field(default_factory=dict)
    size: int = 0
    titles: int = 0
    objects: int = 0
    backup_changes: int = 0
    incomplete_references: bool = False
    linked_subtitles: tuple[str, ...] = ()
    validation: tuple[NavigationIssue, ...] = ()
    navigation_files: dict[Path, bytes] = field(default_factory=dict, repr=False)

    @property
    def clip_names(self):
        return sorted(self.references.keys() | self.clips.keys() | self.media.keys())

    def hidden(self, item):
        clip = self.clips.get(item.clip)
        physical = set(clip.streams if clip else ())
        physical.update(self.transport.get(item.clip, ()))
        return physical - {t.pid for t in item.tracks if item.clip in t.sources}

    def size_of(self, clips):
        return sum(self.sizes.get(name, 0) for name in set(clips))


def _raise_walk_error(error):
    raise error


def disc_roots(folder: Path, check_cancel):
    if disc_files.is_image(folder):
        return (folder,)
    roots = []
    for base, dirs, files in os.walk(folder, onerror=_raise_walk_error):
        check_cancel()
        dirs[:] = [d for d in dirs if d.upper() != "BACKUP"]
        if ("PLAYLIST" in dirs and ("STREAM" in dirs or "CLIPINF" in dirs)
                or Path(base).name.upper() == "BDMV" and "index.bdmv" in files):
            roots.append(Path(base))
            dirs.clear()
        else:
            roots.extend(Path(base) / name for name in files if name.lower().endswith(".iso"))
    return tuple(sorted(roots))


def _directory_files(disc, root, check_cancel):
    for folder, _, names in os.walk(root, onerror=_raise_walk_error):
        check_cancel()
        directory = Path(folder)
        info = directory.stat()
        disc.stamps[directory] = info.st_size, info.st_mtime_ns
        for name in names:
            check_cancel()
            path = directory / name
            info = path.stat()
            disc.stamps[path] = info.st_size, info.st_mtime_ns
            yield path, info.st_size


def has_mgvc(root: Path) -> bool:
    """Recognize the disc-level MGVC control files without opening any enhancement data."""
    folder = root / "KDM"
    try:
        with disc_files.session(root) as image:
            if image:
                files = {p.name for p, directory in image.entries(image.path / "KDM") if not directory}
            else:
                with os.scandir(folder) as entries:
                    files = {entry.name for entry in entries if entry.is_file()}
    except OSError:
        # The optional sibling directory does not affect access to BDMV.
        return False
    return {"EDL.bin", "EKB.bin", "EKF.bin"} <= files


def _inventory(disc, check_cancel, image):
    files = {}
    roots = [disc.root]
    if has_mgvc(disc.root.parent):
        disc.features.add("MGVC")
    certificate = disc.root.parent / "CERTIFICATE"
    if image:
        directories = {path for path, is_dir in image.entries(image.path) if is_dir}
        if disc.root not in directories:
            raise ValueError("No BDMV directory found.")
        has_certificate = certificate in directories
    else:
        has_certificate = certificate.is_dir()
    if has_certificate:
        roots.append(certificate)
    for root in roots:
        entries = image.walk(root, check_cancel) if image else _directory_files(disc, root, check_cancel)
        for path, size in entries:
            disc.size += size
            if root != disc.root:
                continue
            relative = path.relative_to(root).as_posix()
            if relative == bdj.JAR and size == bdj.JAR_SIZE and bdj.recognized(disc_files.read_bytes(path)):
                disc.linked_subtitles = bdj.PLAYLISTS
            if relative.startswith("STREAM/SSIF/") and path.suffix.lower() == ".ssif":
                disc.features.add("3D")
                disc.ssif_sizes[path.stem] = size
            elif path.parent == root / "STREAM" and path.suffix.lower() == ".m2ts":
                disc.media[path.stem] = path
                disc.sizes[path.stem] = size
            elif (relative.removeprefix("BACKUP/") in ("index.bdmv", "MovieObject.bdmv")
                  or path.parent.name in ("PLAYLIST", "CLIPINF", "BDJO")
                  and path.suffix.lower() in (".mpls", ".clpi", ".bdjo")):
                files[relative] = path
    for folder in (disc.root, disc.root / "BACKUP"):
        for name in ("index.bdmv", "MovieObject.bdmv"):
            path = folder / name
            key = path.relative_to(disc.root).as_posix()
            if key not in files and (actual := disc_files.navigation_path(path)):
                files[key] = actual
    return files


def _parse_index(disc, raw, files):
    objects = index_objects(raw)
    if raw[4:8] == b"0300":
        disc.features.add("UHD")
    if raw[44] & 0x20:
        disc.features.add("3D")
    disc.titles = len(objects) - 2
    for target in objects:
        if isinstance(target, int):
            disc.features.add("HDMV")
        elif isinstance(target, str):
            disc.features.add("BD-J")
            if target != "65535" and f"BDJO/{target}.bdjo" not in files:
                disc.findings.append(Finding("Missing BD-J object", target))


def _features(attrs):
    if attrs.get("VideoFormat") == 8:
        yield "UHD"
    if attrs.get("DynamicRangeType") == 1:
        yield "HDR10"
    if attrs.get("DynamicRangeType") == 2:
        yield "DV"
    if attrs.get("HDRPlusFlag"):
        yield "HDR10+"
    if attrs["StreamCodingType"] == 0x20:
        yield "3D"
    if attrs["StreamCodingType"] == 0x92:
        yield "TextST"


def _clip(disc, name, raw):
    if raw[:4] != b"HDMV":
        raise ValueError("HDMV")
    uhd = raw[4:8] == b"0300"
    if uhd:
        disc.features.add("UHD")
    dependent = []
    mvc_index = b""
    offset = unpack_bytes(raw, 24, 4)
    for group, kind, data in _extensions(raw, offset) if offset else ():
        # Extent_Start_Point, ProgramInfo_SS and CPI_SS are normal on 3D discs.
        if group == 2 and kind in (4, 5, 6):
            disc.features.add("3D")
            if kind == 5:
                dependent = CLPI.parse_program_info(data)["Programs"]
            elif kind == 6:
                mvc_index = data[6:]
        elif (group, kind) != (1, 2):
            disc.findings.append(Finding("CLPI extension cannot be relocated", f"{group}.{kind}",
                                         clip=name, blocking=True))
    clpi = read_clip(disc.root / "CLIPINF" / (name + ".clpi"), raw=raw)
    atcs = clpi.data["SequenceInfo"]["ATCSequences"]
    programs = clpi.data["ProgramInfo"]["Programs"]
    if len(atcs) != 1 or len(atcs[0]["STCSequences"]) != 1 or len(programs) != 1:
        disc.findings.append(Finding("Expected one ATC, STC and program", clip=name, blocking=True))
    windows = {stc["STCID"]: (stc["PresentationStartTime"], stc["PresentationEndTime"])
               for atc in atcs for stc in atc["STCSequences"]}
    disc.reserved[name].update(stc["PCRPID"] for atc in atcs for stc in atc["STCSequences"])
    streams = {}
    for program in (*programs, *dependent):
        disc.reserved[name].add(program["ProgramMapPID"])
        for entry in program["StreamsInPS"]:
            attrs = entry["StreamCodingInfo"]
            disc.features.update(_features(attrs))
            streams[entry["StreamPID"]] = Stream(
                attrs["StreamCodingType"], attrs.get("Language", ""),
                attrs.get("AudioFormat", 0), attrs.get("SampleRate", 0))
    disc.reserved[name].update(streams)
    pcr = next((stc["PCRPID"] for atc in atcs for stc in atc["STCSequences"]), 0)
    return Clip(streams, windows, clpi.data["NumberOfSourcePackets"], uhd, mvc_index, clpi.data["ApplicationType"] == 6,
                pcr, clpi.properties())


def _stereo_paths(data):
    pos = 6
    for _ in range(unpack_bytes(data, 4, 2)):
        path = SubPath.from_bytes(data[pos:])
        pos += 4 + path["Length"]
        if pos > len(data):
            raise ValueError("SubPath_extension")
        yield path


def _stereo_tracks(data, items, paths):
    # Each STN_table_SS starts with a length and flags, then one dependent
    # stream entry per primary video. The remaining bytes describe 3D graphics.
    pos = 0
    for number, pi in enumerate(items):
        end = pos + 2 + unpack_bytes(data, pos, 2)
        if end > len(data):
            raise ValueError("STN_table_SS")
        pos += 4
        for index, _ in enumerate(pi["STNTable"].get("PrimaryVideoStreamEntries", ()), 1):
            entry = StreamEntry.from_bytes(data[pos:end])
            pos += 1 + entry["Length"]
            if not entry["Length"]:
                continue
            length = data[pos]
            coding = data[pos + 1]
            pos += 1 + length
            if not length or pos > end:
                raise ValueError("STN_table_SS")
            # A type 1 entry carries the dependent view in the main
            # transport stream. Only external views reference a SubPath.
            if entry["StreamType"] == 1:
                ref = None
                sources = (pi["ClipInformationFileName"], *(a["ClipInformationFileName"] for a in pi["Angles"]))
            else:
                ref = entry["RefToSubPathID"]
                sources = tuple(w[0] for w in paths[ref][1] if w[3] == number)
            yield number, Track(f"MVC{index}", entry["RefToStreamPID"], Stream(coding), sources, ref)
        pos = end


def playlist_metadata(path: str) -> tuple[Chapter, Playlist | None, MPLS | None]:
    """Read the header once. Optional STN or 3D data can fail on a readable chapter list."""
    mpls = structure = chapter = None
    try:
        mpls = MPLS(path, strict=False)
        chapter = Chapter(path, header=mpls.data)
        structure = playlist_structure(Path(path).stem, mpls.data, chapter)
    except (ValueError, TypeError, KeyError, IndexError, struct.error, AssertionError):
        pass
    return chapter or Chapter(path), structure, mpls


def playlist_structure(name: str, header: MPLSHeader, chapter: Chapter) -> Playlist:
    """Describe a parsed playlist without requiring a disc inventory or a transport probe."""
    main = header["PlayList"]
    mask = header["AppInfoPlayList"]["UOMaskTable"]["raw"]
    paths = list(main["SubPaths"])
    features = set()
    if header["VersionNumber"] == "0300":
        features.add("UHD")
    stereo = defaultdict(list)
    extensions = {}
    if "ExtensionData" in header:
        extensions = {(group, kind): data for group, kind, data in _extensions(header["ExtensionData"].to_bytes())}
    if (2, 2) in extensions:
        features.add("3D")
        paths.extend(_stereo_paths(extensions[2, 2]))
    sub_items = tuple(tuple(path.play_items()) for path in paths)
    subpaths = tuple((path["raw"][1], tuple(item.window() for item in items))
                     for path, items in zip(paths, sub_items))
    if (2, 1) in extensions:
        features.add("3D")
        for index, track in _stereo_tracks(extensions[2, 1], main["PlayItems"], subpaths):
            stereo[index].append(track)
    if any(kind not in (3, 4, 7, 8, 10) for kind, _ in subpaths):
        features.add("SubPath")
    items = []
    slots = defaultdict(list)
    for number, pi in enumerate(main["PlayItems"]):
        clip = pi["ClipInformationFileName"]
        angles = tuple(angle["ClipInformationFileName"] for angle in pi["Angles"])
        if pi["IsMultiAngle"]:
            features.add("Multi-angle")
        tracks = []
        for group, bucket in zip(STN_GROUPS, STNTable.stream_names):
            for ordinal, pair in enumerate(pi["STNTable"].get(bucket, ()), 1):
                entry, attrs = pair["StreamEntry"], pair["StreamAttributes"]
                features.update(_features(attrs))
                if group == "DV":
                    features.add("DV")
                if group in ("SA", "SV", "SPG"):
                    features.add("PiP")
                slot = f"{group}{ordinal}"
                pid = entry["RefToStreamPID"]
                subpath = entry.get("RefToSubPathID")
                sources = (clip, *angles)
                subclip = entry.get("RefToSubClipID", 0)
                if subpath is not None and subpath < len(subpaths):
                    kind = subpaths[subpath][0]
                    subs = sub_items[subpath]
                    sources = tuple(sub.clips[subclip][0] for sub in subs if subclip < len(sub.clips)
                                    and (sub.sync_item == number or len(subs) == 1))
                    if kind in (7, 10) and sources == (clip,):
                        sources += angles
                    if not sources:
                        features.add("SubPath")
                elif subpath is not None:
                    sources = ()
                    features.add("SubPath")
                stream = Stream(attrs["StreamCodingType"], attrs.get("LanguageCode", ""),
                                attrs.get("AudioFormat", 0), attrs.get("SampleRate", 0))
                tracks.append(Track(slot, pid, stream, sources, subpath, subclip, pair.get("StreamReferences", ())))
                slots[slot].append(pid)
        tracks.extend(stereo[number])
        video = pi["STNTable"]["PrimaryVideoStreamEntries"]
        attrs = video[0]["StreamAttributes"] if video else {}
        items.append(PlayItem(clip, pi["INTime"], pi["OUTTime"], pi["RefToSTCID"],
                              pi["ConnectionCondition"], mask | pi["UOMaskTable"]["raw"],
                              tuple(tracks), angles, pi["StillMode"],
                              tuple(angle["RefToSTCID"] for angle in pi["Angles"]),
                              (attrs.get("VideoFormat"), attrs.get("FrameRate")) if video else ()))
    if any(len(pids) != len(items) for pids in slots.values()):
        features.add("Partial STN")
    if any(len(set(pids)) > 1 for pids in slots.values()):
        features.add("PID changes")
    if len({i.clip for i in items}) < len(items):
        features.add("Repeated clips")
    if any(item.still for item in items):
        features.add("Still")
    if any(item.mask & PG_MASK for item in items):
        features.add("PG UO")
    try:
        hdr, pip = playlist_extensions(extensions)
    except (ValueError, struct.error):
        hdr, pip = (), ()
    if pip:
        features.add("PiP")
    return Playlist(name, tuple(items), subpaths, sum(map(len, chapter.mark_info.values())),
                    frozenset(features), mask, header.source_digest, hdr, pip, sub_items, header["VersionNumber"])


def mvc_files(playlists) -> set[str]:
    """Dependent views are referenced by STN_table_SS and the stereoscopic SubPath extension."""
    names = set()
    for playlist in playlists:
        for paths, (kind, _) in zip(playlist.sub_items, playlist.subpaths):
            if kind == 8:
                names.update(f"{name}.m2ts" for item in paths for name, _ in item.clips)
        for item in playlist.items:
            for track in item.tracks:
                if track.slot.startswith("MVC"):
                    names.update(f"{name}.m2ts" for name in track.sources)
    return names


def popup_free_copies(bdmv, playlists, chapters, check_canceled):
    """Only describe a missing pop-up when the other tracks and chapter marks match."""
    plain = defaultdict(list)
    interactive = []
    for playlist in playlists.values():
        ig = {t for item in playlist.items for t in item.tracks if t.slot.startswith("IG")}
        if ig:
            interactive.append((playlist, ig))
        elif playlist.items:
            plain[playlist.items].append(playlist)

    checked = {}
    copies = {}
    for playlist, ig in interactive:
        check_canceled()
        items = tuple(replace(item, tracks=tuple(t for t in item.tracks if t not in ig))
                      for item in playlist.items)
        if items not in plain:
            continue
        paths = {t.subpath for t in ig}
        other_paths = tuple(p for i, p in enumerate(playlist.subpaths) if i not in paths)
        for other in plain[items]:
            if (other.subpaths != other_paths or other.chapters != playlist.chapters
                    or other.mask != playlist.mask or chapters[other.name].mark_info != chapters[playlist.name].mark_info):
                continue
            # An IG stream can also be an always-on menu. Check the composition's UI model.
            sources = {(clip, t.pid) for t in ig for clip in t.sources}
            for clip, pid in sources:
                key = clip, pid
                if key in checked or len(clip) != 5 or not clip.isascii() or not clip.isdigit():
                    continue
                try:
                    with disc_files.open_binary(bdmv / "STREAM" / (clip + ".m2ts")) as stream:
                        segments = M2TS.iter_igs_segments(stream, {pid}, m2ts=True, max_bytes=2 * 1024 * 1024,
                                                          check_canceled=check_canceled)
                        checked[key] = next((bool(b[12] & 0x40) for _, k, b in segments
                                             if k == 0x18 and len(b) > 12), False)
                except (OSError, ValueError):
                    checked[key] = False
            if sources and all(checked.get(key) for key in sources):
                copies.setdefault(other.name, playlist.name)
    return copies


def _playlist(disc, path, raw, backup="", backup_data=None):
    name = path.stem
    if raw[:4] != b"MPLS":
        raise ValueError("MPLS")
    header = MPLSHeader.from_bytes(raw)
    header.backup = backup
    chapter = Chapter(str(path), header=header, backup_data=backup_data)
    playlist = playlist_structure(name, header, chapter)
    items = playlist.items
    if not items:
        disc.findings.append(Finding("Empty playlist", playlist=name, blocking=True))
    if header.to_bytes() != raw:
        disc.findings.append(Finding("MPLS cannot be reproduced byte for byte", playlist=name, blocking=True))
    return playlist, chapter


def _link(disc, playlist):
    name = playlist.name
    for path in playlist.sub_items:
        for sub in path:
            for clip, _ in sub.clips:
                disc.references[clip].add(name)
    for number, item in enumerate(playlist.items):
        for clip in (item.clip, *item.angles):
            disc.references[clip].add(name)
        for track in item.tracks:
            if track.stream.coding == 0x20 and track.subpath is not None:
                if len(track.sources) != 1:
                    disc.findings.append(Finding("Cannot resolve MVC view", track.slot, name, number, item.clip, True))
                elif disc.ssif_sizes:
                    dependent = track.sources[0]
                    size = disc.sizes.get(item.clip, 0) + disc.sizes.get(dependent, 0)
                    if disc.ssif_sizes.get(item.clip) != size:
                        disc.findings.append(Finding("SSIF size differs from the combined views",
                                                     f"{item.clip} + {dependent}", name, number, item.clip, True))
            for clip in track.sources:
                disc.reserved[clip].add(track.pid)
                disc.track_references[clip, track.pid].add(name)


def _read_pmt(disc, name):
    try:
        path = disc.media[name]
        with disc_files.open_binary(path) as stream:
            sections = {}
            rows = M2TS.read_pmt(stream, sections=sections)
            for pid, have, need in M2TS.incomplete_final_pmt(stream, disc.sizes[name], sections):
                disc.findings.append(Finding.pmt_repeat(name, pid, have, need))
    except (OSError, ValueError, struct.error) as exc:
        disc.findings.append(Finding("Cannot confirm PMT streams", str(exc), clip=name, blocking=True))
        return
    if not rows:
        disc.findings.append(Finding("Cannot confirm PMT streams", clip=name, blocking=True))
        return
    streams = {t["pid"]: Stream(t["stream_type_id"], t.get("language_from_pmt_descriptor") or "") for t in rows}
    disc.transport[name] = streams
    disc.reserved[name].update(streams)
    disc.reserved[name].update(pid for t in rows for pid in (t["pmt_pid"], t["pcr_pid"]))
    if name in disc.clips:
        expected = disc.clips[name].streams
        for pid in sorted(expected.keys() | streams.keys()):
            if pid not in expected or pid not in streams or streams[pid].coding != expected[pid].coding:
                disc.findings.append(Finding("PMT and CLPI disagree", f"0x{pid:04X}", clip=name, blocking=True))


def read_disc(root: Path, check_cancel, progress) -> Disc:
    if disc_files.is_image(root):
        root = root.absolute()
        disc = Disc(root / "BDMV", image=root)
        disc.stamps[root] = disc_files.signature(root)
        with disc_files.session(root) as image:
            return _read_inventory(disc, check_cancel, progress, image)
    return _read_inventory(Disc(root), check_cancel, progress, None)


def _read_inventory(disc, check_cancel, progress, image):
    files = _inventory(disc, check_cancel, image)
    for nav in ("index.bdmv", "MovieObject.bdmv"):
        if nav not in files:
            disc.findings.append(Finding("Missing navigation file", nav, blocking=True))
    primary = {k: v for k, v in files.items() if not k.startswith("BACKUP/")}
    for relative in sorted(files.keys() - primary.keys()):
        logical = relative[7:]
        if logical not in primary:
            disc.findings.append(Finding("Only present in BACKUP", relative))
            disc.backup_changes += 1
            # A menu may still play this list. Include its physical references in PID
            # reservation, shared-track protection and output verification.
            if logical.startswith("PLAYLIST/") and logical.lower().endswith(".mpls"):
                primary[logical] = files[relative]
    for index, (relative, path) in enumerate(sorted(primary.items())):
        check_cancel()
        progress(index, 2 * len(primary), relative)
        name = path.stem
        is_mpls = path.suffix.lower() == ".mpls"
        is_clpi = path.suffix.lower() == ".clpi"
        location = dict(playlist=name if is_mpls else "", clip=name if is_clpi else "")
        # The backup comparison and chapter-link repair need the same bytes.
        backup = files.get(f"BACKUP/{relative}")
        backup_data = None
        backup_error = ""
        message = "BACKUP differs" if backup else "Missing BACKUP copy"
        if backup and path != backup:
            try:
                backup_data = disc_files.read_bytes(backup)
            except OSError as exc:
                message = "Cannot read BACKUP"
                backup_error = str(exc)
        try:
            raw = disc_files.read_bytes(path)
            if not (is_mpls or is_clpi):
                disc.navigation_files[path] = raw
            if is_mpls:
                logical = disc.root / relative
                playlist, chapter = _playlist(disc, logical, raw, str(path) if path != logical else "", backup_data)
                disc.playlists[name] = playlist
                disc.chapters[name] = chapter
                disc.features.update(playlist.features & {"3D", "UHD", "HDR10", "HDR10+", "DV"})
            elif is_clpi:
                disc.clips[name] = _clip(disc, name, raw)
            elif relative == "index.bdmv":
                _parse_index(disc, raw, files)
            elif relative == "MovieObject.bdmv":
                if raw[:4] != b"MOBJ":
                    raise ValueError("MOBJ")
                disc.objects = unpack_bytes(raw, 48, 2)
        except (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError) as exc:
            disc.findings.append(Finding("Cannot read disc metadata", f"{relative} · {translate_text(str(exc))}",
                                         **location, blocking=True))
            disc.incomplete_references |= is_mpls
            continue
        if path == backup or raw == backup_data:
            continue
        if backup_error:
            relative = f"{relative} · {backup_error}"
        disc.backup_changes += 1
        disc.findings.append(Finding(message, relative, **location))
    for playlist in disc.playlists.values():
        check_cancel()
        _link(disc, playlist)
    disc.validation = tuple(playlist_checks(disc.root, disc.playlists, disc.chapters, check_cancel, inventory=disc))
    for issue in disc.validation:
        fields = issue.details
        if issue.message == "Missing or unreadable CLPI":
            continue  # The physical inventory below also covers unreferenced clips.
        detail = issue.location
        if "clipStart" in fields:
            start = (fields["playlistIn"] - fields["clipStart"]) // 2
            end = (fields["playlistOut"] - fields["clipEnd"]) // 2
            detail += f" · IN {start:+d} · OUT {end:+d} (45 kHz)"
        disc.findings.append(Finding(issue.message, detail, issue.playlist, fields.get("playItem"),
                                     fields.get("clip", ""), not issue.warning))
    for name in disc.clip_names:
        if name not in disc.clips:
            disc.findings.append(Finding("Missing or unreadable CLPI", clip=name, blocking=True))
        if name not in disc.media:
            disc.findings.append(Finding("Missing M2TS", clip=name, blocking=True))
        elif name in disc.clips:
            size = disc.size_of([name])
            if not size or size % 6144 or size != disc.clips[name].packets * 192:
                disc.findings.append(Finding("M2TS size or CLPI packet count mismatch", clip=name, blocking=True))
    # Probe each physical source once, including menu SubPaths and alternate angles.
    referenced = sorted(disc.references.keys() & disc.media.keys())
    for index, name in enumerate(referenced):
        check_cancel()
        progress(len(referenced) + index, 2 * len(referenced), f"PMT · {name}.m2ts")
        _read_pmt(disc, name)
    if not disc.playlists:
        disc.findings.append(Finding("No readable playlists", blocking=True))
    progress(1, 1, "BDMV")
    return disc
