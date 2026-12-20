"""Read playlist choices from disc navigation without executing disc code."""

from dataclasses import dataclass
from pathlib import Path
import struct

import pycountry

from src.core import disc_files
from src.core.media_language import normalize_track_language
from .m2ts import M2TS
from .mpls import MPLS


@dataclass(frozen=True)
class Navigation:
    menu: str = ""
    # Prefer actual playback jumps to the order of buttons in an IG stream.
    sequences: tuple[tuple[str, ...], ...] = ()
    groups: tuple[tuple[str, ...], ...] = ()
    feature: str = ""
    picture_languages: tuple[tuple[str, str], ...] = ()
    audio_description: str = ""
    description_slot: str = ""

    def episode_sequence(self, name: str) -> tuple[str, ...]:
        for source in (self.sequences, self.groups):
            matches = [group for group in source if name in group]
            if matches:
                return max(matches, key=len)
        return ()


def index_objects(raw: bytes) -> tuple[int | str | None, ...]:
    """Return First Playback, Top Menu (title 0), then the numbered titles."""
    if raw[:4] != b"INDX":
        raise ValueError("INDX")
    start, = struct.unpack_from(">I", raw, 8)
    count, = struct.unpack_from(">H", raw, start + 28)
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


def _route(commands, titles):
    """Resolve a linear playback sequence and its successor or a button jump."""
    playlists = []
    target = register = None
    branches = False
    # The common authoring pattern loads an immediate into a GPR just before
    # PlayPL or JumpTitle. Never guess player state or combine competing branches.
    for op, flags, _, action, dst, src in struct.iter_unpack(">BBBBII", commands):
        group = op & 0x1f
        option = flags & 15
        value = dst if flags & 0x80 else None
        if value is None and register and register[0] == dst:
            value = register[1]
        register = None
        if group == 8 or (group == 0 and option != 0):
            branches = True
        elif group == 16 and action == 1 and flags & 0xc0 == 0x40:
            register = dst, src
        elif group == 2 and option <= 2:  # PlayPL, PlayPLatPI, PlayPLatMK
            if value is None or target is not None:
                return (), None
            playlists.append(f"{value:05d}")
        elif group == 1 and option <= 3:  # Jump/Call Object or Title
            if value is None or target is not None:
                return (), None
            if option in (1, 3):
                target = titles[value] if value < len(titles) else None
                if not isinstance(target, int):
                    return (), None
            else:
                target = value
    if len(playlists) > 1 and branches:
        return (), None
    return tuple(playlists), target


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


def _menu_pages(bdmv, menu, check_canceled):
    # IG can be multiplexed with the menu background or stored on a SubPath.
    main = MPLS(bdmv / "PLAYLIST" / (menu + ".mpls"), strict=False).data["PlayList"]
    item = main["PlayItems"][0]
    sources = {}
    for row in item["STNTable"]["PrimaryIGStreamEntries"]:
        entry = row["StreamEntry"]
        clip = item["ClipInformationFileName"]
        if "RefToSubPathID" in entry:
            path = main["SubPaths"][entry["RefToSubPathID"]]
            clip = next(path.clip_windows(), ("",))[0]
        if len(clip) == 5 and clip.isascii() and clip.isdigit():
            sources.setdefault(clip, set()).add(entry["RefToStreamPID"])
    for clip, pids in sources.items():
        with disc_files.open_binary(bdmv / "STREAM" / (clip + ".m2ts")) as stream:
            for _, kind, body in M2TS.iter_igs_segments(
                    stream, pids, m2ts=True, max_bytes=2 * 1024 * 1024, check_canceled=check_canceled):
                if kind == 0x18 and (model := M2TS.parse_igs_buttons(body)):
                    yield from model["pages"]
                    break


def _quick_start_description(bdmv, titles, check_canceled):
    # In this Quick Start template the accessibility button launches a dedicated
    # HDMV title. SetStream selects its audio slot, even when the disc was reauthored.
    objects = {title for title in titles if isinstance(title, int)}
    raw = disc_files.read_bytes(bdmv / "MovieObject.bdmv")
    choices = set()
    for number, commands in enumerate(_object_commands(raw, check_canceled)):
        if number not in objects or len(commands) != 36:
            continue
        select, play, jump = struct.iter_unpack(">III", commands)
        if (select[0] != 0x51c00001 or not select[1] & 0x80000000 or
                play[0] != 0x22800000 or jump != (0x20810000, 0, 0)):
            continue
        ordinal = (select[1] >> 16) & 0xfff
        if ordinal:
            choices.add((f"{play[1]:05d}", f"A{ordinal}"))
    if len(choices) == 1:
        name, slot = choices.pop()
        return Navigation(audio_description=name, description_slot=slot)
    return Navigation()


def _bdj_feature(bdmv, titles, check_canceled):
    # The menu names the default feature separately from localized picture
    # branches. Audio track order and the release market cannot identify them.
    folder = bdmv / "JAR"
    features = set()
    languages = {}
    descriptions = set()
    for name in disc_files.listdir(folder):
        if check_canceled:
            check_canceled()
        if len(name) != 5 or not name.isascii() or not name.isdigit():
            continue
        path = folder / name / "bluray_project.bin"
        if not disc_files.isfile(path) or disc_files.getsize(path) > 4 * 1024 * 1024:
            continue
        data = disc_files.read_bytes(path)
        # Require the complete length-prefixed name. The narrative presentation
        # uses its own audio selection and is not a localized picture branch.
        for prefix in (b"\x00\x0fFPL_MainFeature", b"\x00\x13FPL_MainFeature_",
                       b"\x00\x19FPL_MainFeature_Narrative"):
            offset = 0
            while (pos := data.find(prefix, offset)) >= 0:
                offset = pos + len(prefix)
                tag = data[offset:offset + 3] if prefix.endswith(b"_") else b""
                start = offset + len(tag)
                if start + 10 > len(data):
                    break
                reserved, number, length, mode = struct.unpack_from(">HIH2s", data, start)
                if reserved or length != 2 or mode not in (b"2D", b"3D"):
                    continue
                playlist = f"{number:05d}"
                if prefix.endswith(b"_Narrative"):
                    descriptions.add(playlist)
                elif not tag:
                    features.add(playlist)
                elif tag.isalpha() and tag.islower():
                    language = normalize_track_language(tag.decode("ascii"))
                    if language not in ("und", "mul", "mis", "zxx") and pycountry.languages.get(alpha_3=language):
                        languages.setdefault(playlist, set()).add(language)
    feature = next(iter(features)) if len(features) == 1 else ""
    pictures = tuple((name, next(iter(tags))) for name, tags in languages.items() if len(tags) == 1)
    descriptions.difference_update(features, languages)
    description = next(iter(descriptions)) if len(descriptions) == 1 else ""
    if not (features or languages or descriptions):
        menu = folder / "00001"
        if disc_files.isdir(menu) and any(name.endswith("_QuickStart_Composite1_bt2020_HDR.png")
                                        for name in disc_files.listdir(menu)):
            return _quick_start_description(bdmv, titles, check_canceled)
    return Navigation(feature=feature, picture_languages=pictures, audio_description=description)


def read_navigation(bdmv: Path, check_canceled=None) -> Navigation:
    """Missing or unsupported navigation leaves playlist estimation available."""
    try:
        titles = index_objects(disc_files.read_bytes(bdmv / "index.bdmv"))[1:]
        top = titles[0]
        if isinstance(top, str):
            return _bdj_feature(bdmv, titles, check_canceled)
        if top is None:
            return Navigation()
        raw = disc_files.read_bytes(bdmv / "MovieObject.bdmv")
        routes = [_route(commands, titles) for commands in _object_commands(raw, check_canceled)]

        def follow(route, seen):
            sequence = []
            while True:
                playlists, target = route
                sequence.extend(playlists)
                if target is None or target in seen:
                    return tuple(sequence)
                seen.add(target)
                route = routes[target]

        top_playlists = follow(routes[top], {top})
        if len(top_playlists) != 1:
            return Navigation()
        menu = top_playlists[0]
        sequences = []
        groups = []
        for page in _menu_pages(bdmv, menu, check_canceled):
            choices = []
            for bog in page["bogs"]:
                for button in bog["buttons"]:
                    if check_canceled:
                        check_canceled()
                    sequence = follow(_route(button["commands"], titles), {top})
                    if sequence:
                        choices.append((button["y"], button["x"], sequence[0]))
                        if len(sequence) > 1:
                            sequences.append(sequence)
            if choices:
                choices.sort(key=lambda choice: choice[:2])
                groups.append(tuple(dict.fromkeys(name for _, _, name in choices)))
        return Navigation(menu, tuple(dict.fromkeys(sequences)), tuple(dict.fromkeys(groups)))
    except (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError):
        return Navigation()
