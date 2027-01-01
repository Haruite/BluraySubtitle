"""Combine independent control files into a read-only inventory for a disc scan."""
from dataclasses import dataclass, field
import re
import struct
from typing import NamedTuple

from src.core import disc_files
from src.core.disc_options import PlayerPreferences
from src.core.media_language import normalize_track_language
from .catalog import Catalog, read_catalog
from .clpi import clock_error, read_clip
from .control_data import JavaObject, extensions, parse_bdjo, sound_index
from .hdmv import HDMV, PSR, Playback, Route
from .m2ts import M2TS
from .project_resources import ResourceTitle
from .bdj_project import MenuProject, read_project


CONTROL_ERRORS = (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError)


def index_objects(raw: bytes) -> tuple[int | str | None, ...]:
    """Return First Playback, Top Menu (title 0), then the numbered titles."""
    if raw[:4] != b"INDX":
        raise ValueError("INDX")
    start, = struct.unpack_from(">I", raw, 8)
    count, = struct.unpack_from(">H", raw, start + 28)
    if start + 30 + 12 * count > len(raw):
        raise ValueError('Truncated title list')
    objects = []
    for pos in (start + 4, start + 16, *range(start + 30, start + 30 + 12 * count, 12)):
        kind = raw[pos] >> 6
        if kind == 1:
            number, = struct.unpack_from(">H", raw, pos + 6)
            objects.append(number if number != 0xffff else None)
        elif kind == 2:
            objects.append(raw[pos + 6:pos + 11].decode("ascii"))
        else:
            objects.append(None)
    return tuple(objects)


def _object_commands(raw, check_canceled):
    if raw[:4] != b"MOBJ":
        raise ValueError("MOBJ")
    count, = struct.unpack_from(">H", raw, 48)
    pos = 50
    for _ in range(count):
        if check_canceled:
            check_canceled()
        size, = struct.unpack_from(">H", raw, pos + 2)
        pos += 4
        end = pos + 12 * size
        if end > len(raw):
            raise ValueError("MOBJ")
        yield raw[pos:end]
        pos = end


@dataclass(frozen=True)
class Title:
    number: int
    target: int | str | None
    access: int
    playback: int
    label: str
    route: Route


@dataclass(frozen=True)
class MenuAction:
    playlist: str
    page: int
    button: int
    play: Playback | None
    slot: str
    target_page: int | None
    source_item: int | None = None
    following: str = ""

    @property
    def page_label(self):
        # Page and button IDs are local to each interactive graphics stream.
        return str(self.page) if self.source_item is None else f"PI {self.source_item + 1} · {self.page}"


@dataclass(frozen=True)
class NavigationIssue:
    playlist: str
    location: str
    message: str
    # Keep machine coordinates separate from the one-based display labels.
    details: dict = field(hash=False)
    warning: bool = False


class PresentationQuality(NamedTuple):
    video: bool
    audio: bool
    height: int
    codec: int
    lossless: bool
    surround: bool
    audio_tracks: int
    subtitles: int


@dataclass(frozen=True)
class DiscInfo:
    catalog: Catalog = Catalog()
    preferences: PlayerPreferences = PlayerPreferences()
    version: str = ""
    video: int = 0
    rate: int = 0
    flags: tuple[str, ...] = ()
    titles: tuple[Title, ...] = ()
    java: tuple[JavaObject, ...] = ()
    resources: tuple[ResourceTitle, ...] = ()
    sounds: tuple = ()
    backups: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()
    quality: dict[str, PresentationQuality] = field(default_factory=dict, compare=False, repr=False)
    missing: tuple[str, ...] = ()
    buttons: tuple[MenuAction, ...] = ()
    validation: tuple[NavigationIssue, ...] = ()
    project: MenuProject = field(default_factory=MenuProject, compare=False, repr=False)
    clip_properties: dict = field(default_factory=dict, compare=False, repr=False)
    provider: str = ""
    disc_type: int = 0
    missing_menu_files: tuple[str, ...] = ()
    presentations: dict[str, frozenset[str]] = field(default_factory=dict, compare=False, repr=False)


def _track_change(name, previous, index, item, track):
    """Report a change in a logical slot without treating PID remapping as damage."""
    old_index, old_clip, old = previous
    before, after = old.stream, track.stream
    changes = {}
    if before.coding != after.coding:
        changes["codingType"] = (before.coding, after.coding)
    if before.audio_format and after.audio_format and before.audio_format != after.audio_format:
        changes["audioFormat"] = (before.audio_format, after.audio_format)
    if before.sample_rate and after.sample_rate and before.sample_rate != after.sample_rate:
        changes["sampleRate"] = (before.sample_rate, after.sample_rate)
    languages = tuple(normalize_track_language(s.language) for s in (before, after))
    if languages[0] != languages[1] and "und" not in languages:
        changes["language"] = languages
    if not changes:
        return
    details = dict(playItem=index, clip=item.clip, slot=track.slot, pid=track.pid,
                   previousPlayItem=old_index, previousClip=old_clip, previousPid=old.pid, changes=changes)
    fields = []
    for field, (left, right) in changes.items():
        if field == "codingType":
            left, right = (M2TS._codec_from_stream_type(code)[1] for code in (left, right))
        fields.append(f"{field} {left} → {right}")
    where = (f"{track.slot} · PI {old_index + 1} {old_clip} 0x{old.pid:04X} → "
             f"PI {index + 1} {item.clip} 0x{track.pid:04X} · " + ", ".join(fields))
    return NavigationIssue(name, where, "Track mismatch", details, warning=True)


def playlist_checks(bdmv, playlists, chapters, check, *, inventory=None, backups=None, properties=None):
    """Validate raw references and 45 kHz boundaries once per scan. Report times at 90 kHz."""
    clocks, codecs = {}, {}
    if inventory is not None:
        for clip, source in inventory.clips.items():
            clocks[clip] = source.windows
            codecs[clip] = {pid: stream.coding for pid, stream in source.streams.items()}
    for name, chapter in chapters.items():
        if check:
            check()
        for n, (_, ref, pts) in enumerate(getattr(chapter, 'raw_marks', ()), 1):
            if (ref >= len(chapter.in_out_time)
                    or not chapter.in_out_time[ref][1] <= pts <= chapter.in_out_time[ref][2]):
                details = dict(mark=n - 1, playItem=ref, markPts=pts * 2)
                if ref < len(chapter.in_out_time):
                    clip, start, end = chapter.in_out_time[ref]
                    details.update(clip=clip, playlistIn=start * 2, playlistOut=end * 2)
                yield NavigationIssue(name, f"Mark {n} → PI {ref + 1}", "Mark outside PlayItem", details)
        playlist = playlists.get(name)
        if not playlist:
            continue
        previous = {}
        for i, item in enumerate(playlist.items):
            where = f"PI {i + 1}"
            if item.end <= item.start:
                yield NavigationIssue(name, where, "Invalid PlayItem duration",
                                      dict(playItem=i, playlistIn=item.start * 2, playlistOut=item.end * 2))
            for angle, (clip, stc) in enumerate(zip((item.clip, *item.angles), (item.stc, *item.angle_stcs)), 1):
                if clip not in clocks and inventory is not None:
                    clocks[clip] = None
                    yield NavigationIssue(name, clip + ".clpi", "Missing or unreadable CLPI", dict(clip=clip))
                elif clip not in clocks:
                    if check:
                        check()
                    try:
                        clpi = read_clip(bdmv / "CLIPINF" / (clip + ".clpi"))
                        if clpi.backup and backups is not None:
                            backups.append(clpi.backup)
                        if properties is not None:
                            properties[clip] = clpi.properties()
                        data = clpi.data
                        programs = data["ProgramInfo"]["Programs"]
                        # A PID can have a different definition in another program.
                        if len(programs) == 1:
                            codecs[clip] = {s["StreamPID"]: s["StreamCodingInfo"]["StreamCodingType"]
                                            for s in programs[0]["StreamsInPS"]}
                        clocks[clip] = {s["STCID"]: (s["PresentationStartTime"], s["PresentationEndTime"])
                                        for atc in data["SequenceInfo"]["ATCSequences"] for s in atc["STCSequences"]}
                    except CONTROL_ERRORS:
                        clocks[clip] = None
                        yield NavigationIssue(name, clip + ".clpi", "Missing or unreadable CLPI", dict(clip=clip))
                if clocks[clip] is not None:
                    bounds = clocks[clip].get(stc)
                    base = dict(playItem=i, clip=clip, angle=angle, stc=stc)
                    error = clock_error(item.start, item.end, bounds)
                    if error and item.end > item.start:
                        times = dict(playlistIn=item.start * 2, playlistOut=item.end * 2)
                        if bounds:
                            times.update(clipStart=bounds[0] * 2, clipEnd=bounds[1] * 2)
                        yield NavigationIssue(name, f"{where} · {clip} · STC {stc}", error, base | times)
            slots = {track.slot for track in item.tracks}
            for track in item.tracks:
                if track.slot.startswith(("V", "A", "PG")):
                    prior = previous.get(track.slot)
                    if prior and prior[2].stream != track.stream:
                        if change := _track_change(name, prior, i, item, track):
                            yield change
                    previous[track.slot] = i, item.clip, track
                for clip in track.sources:
                    if clip not in codecs:
                        continue
                    # The ordinary scan reads only main/angle clocks, without the MVC program extension.
                    if inventory is None and (track.stream.coding == 0x20 or clip not in (item.clip, *item.angles)):
                        continue
                    actual = codecs[clip].get(track.pid)
                    if actual != track.stream.coding:
                        message = "STN PID absent from CLPI" if actual is None else "STN and CLPI codecs differ"
                        details = dict(playItem=i, slot=track.slot, clip=clip, pid=track.pid,
                                       expectedType=track.stream.coding, actualType=actual)
                        if clip == item.clip:
                            details['angle'] = 1
                        elif clip in item.angles:
                            details['angle'] = item.angles.index(clip) + 2
                        yield NavigationIssue(name, f"{where} · {clip} · {track.slot} · 0x{track.pid:04X}", message, details)
                ref = track.subpath
                if ref is not None and (ref >= len(playlist.sub_items) or not playlist.sub_items[ref]
                                        or any(track.subclip >= len(sub.clips) for sub in playlist.sub_items[ref])):
                    yield NavigationIssue(name, f"{where} · {track.slot} → {ref}", "Invalid SubPath reference",
                                          dict(playItem=i, slot=track.slot, pid=track.pid, subPath=ref, subClip=track.subclip))
                kinds = ("SA", "SPG") if track.slot.startswith("SV") else ("A",)
                for kind, refs in zip(kinds, track.references):
                    for number in refs:
                        if kind + str(number + 1) not in slots:
                            target = kind + str(number + 1)
                            yield NavigationIssue(name, f"{where} · {track.slot} → {target}", "Invalid stream reference",
                                                  dict(playItem=i, slot=track.slot, target=target, pid=track.pid))
        for idx, items in enumerate(playlist.sub_items):
            for n, sub in enumerate(items):
                if sub.end <= sub.start or (playlist.subpaths[idx][0] not in (2, 3, 6)
                                            and sub.sync_item >= len(playlist.items)):
                    yield NavigationIssue(name, f"SubPath {idx} · {n + 1}", "Invalid MPLS SubPlayItem",
                                          dict(subPath=idx, subPlayItem=n, playItem=sub.sync_item,
                                               subIn=sub.start * 2, subOut=sub.end * 2))
        for pip in playlist.pip:
            if pip.item >= len(playlist.items) or not any(
                    s.slot == f"SV{pip.video + 1}" for s in playlist.items[pip.item].tracks):
                yield NavigationIssue(name, f"PI {pip.item + 1} → SV{pip.video + 1}", "Invalid stream reference",
                                      dict(playItem=pip.item, target=f"SV{pip.video + 1}"))


def navigation_checks(bdmv, info, playlists, chapters, check, *, inventory=None, backups=None):
    """DIY has already checked all playlist references while reserving the physical streams."""
    if inventory is None:
        issues = tuple(playlist_checks(bdmv, playlists, chapters, check, backups=backups, properties=info.clip_properties))
    else:
        info.clip_properties.update((name, clip.properties) for name, clip in inventory.clips.items() if clip.properties)
        issues = inventory.validation
    yield from issues
    info.project.reconcile(playlists, info.clip_properties, issues, inventory.transport if inventory else {})
    for name, source, reason, detail in info.project.conflicts:
        yield NavigationIssue(name, f"{source} · {detail}", reason, dict(project=source, detail=detail))

    def destinations():
        for title in info.titles:
            for play in title.route.plays:
                yield f"#{title.number}", play, dict(title=title.number)
        for action in info.buttons:
            if action.play:
                origin = dict(menu=action.playlist, page=action.page, button=action.button)
                if action.source_item is not None:
                    origin["menuPlayItem"] = action.source_item
                yield f"{action.playlist} · {action.page_label}/{action.button}", action.play, origin

    for label, play, origin in destinations():
        name = play.playlist
        chapter = chapters.get(name)
        if not chapter:
            yield NavigationIssue(name, label, "Missing playlist", origin)
        elif play.item is not None and play.item >= len(chapter.in_out_time):
            yield NavigationIssue(name, f"{label} → PI {play.item + 1}", "Invalid PlayItem reference",
                                  dict(origin, playItem=play.item))
        elif play.mark is not None and play.mark >= len(chapter.raw_marks):
            yield NavigationIssue(name, f"{label} → Mark {play.mark + 1}", "Invalid mark reference",
                                  dict(origin, mark=play.mark))
        elif play.angle and play.angle > getattr(chapter, "angle_count", 1):
            yield NavigationIssue(name, f"{label} → {play.angle}", "Angle mismatch", dict(origin, angle=play.angle))
    for obj in info.java:
        # With unrestricted access the player enumerates PLAYLIST instead.
        # An actual auto-start target is checked above through its title route.
        if obj.access_all:
            continue
        for name in obj.playlists:
            if name not in chapters:
                yield NavigationIssue(name, obj.identifier + ".bdjo", "Missing playlist", dict(bdjo=obj.identifier))


def _index(data):
    targets = index_objects(data)
    start, extra = struct.unpack_from(">II", data, 8)
    layout = []
    for n, target in enumerate(targets, -1):
        pos = start + (16 + 12 * n if n <= 0 else 30 + 12 * (n - 1))
        layout.append((n, target, data[pos] >> 4 & 3 if n > 0 else 0, data[pos + 4] >> 6))
    flags = []
    disc_type = 0
    provider = ""
    if len(data) >= 78 and start >= 78:
        text = data[46:78].rstrip(b"\0 ")
        if text.isascii() and text.decode().isprintable():
            provider = re.sub(r"\s*\(Fab\d+\)$", "", text.decode()).strip()
            if provider == "Provider Name":
                provider = ""
    if len(data) >= 46 and start >= 46 and data[44] & 32:
        flags.append("3D")
    if extra:
        try:
            for group, kind, block in extensions(data, extra):
                if (group, kind) == (3, 1) and len(block) >= 8:
                    disc_type = block[4] >> 4
                    for bit, tag in ((block[4] & 1, "4K"), (block[6] & 3, "HDR"),
                                     (block[6] & 16, "HDR10+"), (block[6] & 4, "Dolby Vision")):
                        if bit:
                            flags.append(tag)
        except CONTROL_ERRORS:
            pass  # Optional UHD flags must not invalidate a usable title table.
    return layout, data[4:8].decode("ascii", "replace"), data[45] if start >= 46 else 0, tuple(flags), provider, disc_type


def _quality(playlist):
    """Compare the sustained presentation of each cut, ignoring short inserts and logos."""
    counts = {}
    for item in playlist.items:
        audio = [t.stream for t in item.tracks if t.slot.startswith("A")]
        pg = sum(t.slot.startswith("PG") for t in item.tracks)
        lossless = any(s.coding in (0x80, 0x83, 0x86) for s in audio)
        surround = any(s.audio_format in (6, 12) for s in audio)
        video = max(({0x24: 3, 0x1b: 2, 0xea: 2, 2: 1}.get(t.stream.coding, 0)
                     for t in item.tracks if t.slot.startswith("V")), default=0)
        # The MPLS version identifies the disc format. An HD or UHD disc can still contain SD extras.
        height = {1: 480, 2: 576, 3: 480, 4: 1080, 5: 720, 6: 1080, 7: 576, 8: 2160}.get(
            item.video_format[0], 0) if item.video_format else 0
        rank = PresentationQuality(bool(video), bool(audio), height, video, lossless, surround, len(audio), pg)
        counts[rank] = counts.get(rank, 0) + item.end - item.start
    return max(counts, key=counts.get)


def _object_suffix(bdmv):
    """Some copies append one extension to the disc's object and metadata files."""
    try:
        names = disc_files.listdir(bdmv / "BDJO")
    except OSError:
        return ""
    suffixes = {m[1] or "" for name in names if (m := re.fullmatch(r"[0-9]{5}\.bdjo(\.[a-z0-9]+)?", name, re.I))}
    return suffixes.pop() if len(suffixes) == 1 else ""


def inspect_disc(bdmv, playlists, chapters, preferences, check, *, inventory=None, ocr=None):
    backups = [chapter.backup for chapter in chapters.values() if getattr(chapter, "backup", "")]
    issues = []

    def control(name, parse, default):
        path = bdmv / name
        if path.parent == bdmv:
            path = disc_files.navigation_path(path) or path
        try:
            if inventory is not None and path in inventory.navigation_files:
                try:
                    return parse(inventory.navigation_files[path])
                except CONTROL_ERRORS:
                    pass  # Let read_control try the backup of a damaged primary.
            result, actual = disc_files.read_control(path, parse)
            if actual != path:
                backups.append(str(actual))
            return result
        except CONTROL_ERRORS:
            issues.append(name)
            return default

    layout, version, video, flags, provider, disc_type = control("index.bdmv", _index, ([], "", 0, (), "", 0))
    first, *titles = [entry[1] for entry in layout] or [None, None]
    objects = control("MovieObject.bdmv", lambda raw: list(_object_commands(raw, check)), []) if any(
        isinstance(target, int) for target in (first, *titles)) else []
    java = {}
    object_suffix = None
    suffix = ""
    for target in dict.fromkeys((first, *titles)):
        if not isinstance(target, str) or not re.fullmatch("[0-9]{5}", target):
            continue
        if check:
            check()
        name = "BDJO/" + target + ".bdjo"
        extra = ""
        if ((inventory is None or bdmv / name not in inventory.navigation_files)
                and not disc_files.control_exists(bdmv / name)):
            if object_suffix is None:
                object_suffix = _object_suffix(bdmv)
            if object_suffix:
                path = bdmv / (name + object_suffix)
                try:
                    if ((disc_files.image_path(path) or not path.is_symlink()) and disc_files.isfile(path)
                            and disc_files.getsize(path) <= 2 * 1024 * 1024):
                        extra = object_suffix
                except OSError:
                    pass  # Report the missing control under its original name.
        obj = control(name + extra, lambda raw: parse_bdjo(raw, target), None)
        if obj:
            java[target] = obj
            # A standard backup cannot validate renamed metadata.
            if extra:
                suffix = extra
    try:
        catalog = read_catalog(bdmv, suffix)
    except CONTROL_ERRORS:
        catalog = Catalog()
        issues.append("META")
    sound = "AUXDATA/sound.bdmv"
    sounds = control(sound, sound_index, ()) if disc_files.control_exists(bdmv / sound) else ()
    vm = HDMV(titles, objects, preferences, check)
    startup = vm.trace(first, title=65535, first=True)
    if isinstance(first, int) and startup.uncertain and not startup.registers:
        # A language dispatch table can exhaust the branch budget before initializing
        # the menu. Retry with the player's unset language codes and backup title.
        defaults = {PSR + 16: 0xffffff, PSR + 17: 0xffffff, PSR + 18: 0xffffff, PSR + 36: 0xffff}
        startup = vm.trace(first, title=65535, initial=defaults | vm.initial, first=True)
    toc = catalog.titles(preferences.menu)
    entries = []
    for number, target, access, playback in layout:
        if check:
            check()
        if isinstance(target, str):
            obj = java.get(target)
            route = (Route((Playback(obj.playlists[0]),)) if obj and obj.auto_start and obj.playlists
                     else Route(uncertain=True))
        elif number < 0:
            route = startup
        else:
            stop = titles[0] if number else None
            route = vm.trace(target, title=number, initial=startup.registers, first=True, stop=stop)
            if (not number and route.uncertain and route.continuation and PSR + 36 not in startup.registers
                    and any(PSR + 36 in cmd[4:] for cmd in vm.objects[target])):
                # On initial entry there is no title to resume. A backup
                # title comparison can otherwise merge several chapter bases.
                cold = vm.trace(target, title=number, initial=startup.registers | {PSR + 36: 0xffff}, first=True)
                if cold.names == route.names and cold.continuation == route.continuation:
                    route = cold
            if access & 2 and route.continuation and route.names == ("00000",) and "00000" not in playlists:
                # A hidden dispatcher may require a playlist number supplied by
                # its caller. A literal PlayPL 0 must still be checked normally.
                obj, pc = route.continuation
                if not vm.objects[obj][pc - 1][1] & 128:
                    initial = {k: None if k < 4096 and v == 0 else v for k, v in startup.registers.items()}
                    probe = vm.trace(target, title=number, initial=initial, first=True, stop=stop)
                    if probe.uncertain and not probe.plays:
                        route = probe
        # Only the top-menu state is needed after resolving the title list.
        if number != 0:
            route = Route(route.plays, uncertain=route.uncertain)
        entries.append(Title(number, target, access, playback, toc.get(number, ""), route))
    try:
        project = read_project(bdmv, java.values(), playlists, chapters, ocr, check, preferences.menu, suffix)
        backups.extend(project.backups)
    except CONTROL_ERRORS:
        issues.append("JAR")
        project = MenuProject()
    quality = {name: _quality(p) for name, p in playlists.items() if p.items}
    missing = ()
    missing_menu_files = ()
    streams = bdmv / "STREAM"
    if playlists:
        try:
            present = ({name + ".m2ts" for name in inventory.media} if inventory is not None
                       else {name.lower() for name in disc_files.listdir(streams)})
        except OSError:
            present = set()
        referenced = {clip + ".m2ts" for p in playlists.values() for clip in p.clips}
        referenced.update(clip + ".m2ts" for p in playlists.values() for path in p.sub_items
                          for item in path for clip, _ in item.clips)
        missing = tuple(sorted(referenced - present))
        if missing:
            # IG may share a video clip or use a separate presentation
            # SubPath (type 3). A missing background alone is not a missing menu.
            menu_clips = {clip for p in playlists.values() for item in p.items
                          for track in item.tracks if track.slot.startswith("IG") for clip in track.sources}
            menu_clips.update(clip for p in playlists.values() for (kind, _), path in zip(p.subpaths, p.sub_items)
                              if kind == 3 for item in path for clip, _ in item.clips)
            missing_menu_files = tuple(name for name in missing if name.removesuffix(".m2ts") in menu_clips)
    info = DiscInfo(catalog, preferences, version, video >> 4, video & 15, flags, tuple(entries),
                    tuple(java.values()), tuple(project.resources), sounds, tuple(backups), tuple(issues), quality,
                    missing, project=project, provider=provider, disc_type=disc_type,
                    missing_menu_files=missing_menu_files,
                    presentations={name: p.features for name, p in playlists.items()})
    return info, first, titles, objects, vm
