"""Identify special audio presentations from disc menus and playlist references."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import struct
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
import zlib

import pycountry

from src.core import disc_files
from src.core.media_language import normalize_track_language
from .disc import Playlist


@dataclass(frozen=True)
class AudioRole:
    label: str
    source: str
    play_item: int | None = None


def _onq_descriptions(bdmv, playlists):
    """Read the OnQ English audio button table without executing the disc application."""
    assets = bdmv / "JAR" / "00002"
    xml = assets / "playlists.xml"
    jar = assets.with_suffix(".jar")
    try:
        if not (disc_files.isfile(xml) and disc_files.isfile(jar)):
            return {}
        if disc_files.getsize(xml) > 1024 * 1024 or disc_files.getsize(jar) > 8 * 1024 * 1024:
            return {}
        with disc_files.open_binary(jar) as stream, ZipFile(stream) as archive:
            entry = archive.getinfo("eng/tblAudio_res.qct")
            if entry.file_size > 65535 or entry.flag_bits & 1:
                return {}
            data = archive.read(entry)
        magic, version, rows, columns, types, offsets, start, width = struct.unpack_from(">4s6IH", data)
        if (magic != b"QCTF" or version != 1 or columns != 4 or width != 8 or
                data[types:types + 4] != b"\x16\x16\x12\x16" or
                data[offsets:offsets + 8] != struct.pack(">4H", 0, 2, 4, 6) or start + rows * width > len(data)):
            return {}
        buttons = {}
        for row in range(1, rows):
            key, label, remap, _ = struct.unpack_from(">HHhH", data, start + row * width)
            if data[key:data.index(b"\0", key)] != f"BUTTON_{row - 1:02d}".encode() or remap != -1:
                return {}
            text = data[label:data.index(b"\0", label)]
            if text.endswith(b" Audio Descriptive Service"):
                lang = pycountry.languages.get(name=text.removesuffix(b" Audio Descriptive Service").decode("utf-8"))
                if lang:
                    buttons[f"A{row}"] = lang.alpha_3
        if not buttons:
            return {}
        # Only named feature variants matching the button layout can use those ordinals.
        root = ElementTree.fromstring(disc_files.read_bytes(xml))
        result = {}
        for item in root.findall("playlist"):
            playlist = playlists.get(item.get("id"))
            languages = item.get("aud", "").split(",")
            if not playlist or item.get("name", "").split("_")[0] != "Feature" or len(languages) != rows - 1:
                continue
            # Reauthored discs can retain the menu but change the order of the actual STN.
            expected = [normalize_track_language(lang) for lang in languages]
            if all([normalize_track_language(t.stream.language) for t in _primary_audio(pi).values()] == expected
                   for pi in playlist.items):
                result[playlist.name] = {slot for slot, lang in buttons.items() if expected[int(slot[1:]) - 1] == lang}
        return result
    except (OSError, BadZipFile, EOFError, LookupError, ValueError, struct.error, ElementTree.ParseError,
            NotImplementedError, zlib.error):
        return {}


def _primary_audio(item):
    return {track.slot: track for track in item.tracks if track.slot.startswith("A") and track.subpath is None}


def _complete_audio(playlist):
    """Keep every physical clip/PID pair, including alternate angles and changes between items."""
    slots = defaultdict(list)
    for item in playlist.items:
        for slot, track in _primary_audio(item).items():
            slots[slot].append((track.sources, item.stc, item.angle_stcs, track.pid, track.stream.coding))
    return {slot: tuple(key) for slot, key in slots.items() if len(key) == len(playlist.items)}


def _commentaries(playlists, mains, chapters):
    # A single episode may be offered as a separate presentation with its own
    # same-language audio. Require the actual episode window and its chapter marks.
    episodes = defaultdict(list)
    for name in mains:
        main = playlists.get(name)
        if not main or len(main.items) < 2 or "Repeated clips" in main.features:
            continue
        for i, item in enumerate(main.items):
            episodes[item.clip, item.stc, item.start, item.end, item.angles, item.angle_stcs].append((main, i))
    for name, playlist in playlists.items():
        if name in mains or len(playlist.items) != 1:
            continue
        item = playlist.items[0]
        matches = episodes.get((item.clip, item.stc, item.start, item.end, item.angles, item.angle_stcs))
        if not matches or len(matches) != 1:
            continue
        main, i = matches[0]
        original = _primary_audio(main.items[i])
        alternate = _primary_audio(item)
        if set(original) != {"A1"} or set(alternate) != {"A1"}:
            continue
        first, second = original["A1"], alternate["A1"]
        if (first.pid == second.pid or first.stream.language in ("", "und") or
                first.stream.language != second.stream.language):
            continue
        marks = chapters[main.name].mark_info.get(i, [])
        if len(marks) >= 2 and chapters[name].mark_info.get(0, [])[:len(marks)] == marks:
            yield name, AudioRole("Likely audio commentary", main.name, i + 1)


def playlist_audio_roles(bdmv: Path, navigation, playlists: dict[str, Playlist], main_names, chapters,
                         check_canceled) -> dict[str, dict[str, AudioRole]]:
    """Return display hints by playlist name and STN slot, scoped to one disc."""
    roles = defaultdict(dict)
    sources = _onq_descriptions(bdmv, playlists)
    dedicated = playlists.get(navigation.audio_description)
    if dedicated and dedicated.items:
        slot = navigation.description_slot
        if not slot and all(set(_primary_audio(item)) == {"A1"} for item in dedicated.items):
            slot = "A1"
        if slot:
            sources[dedicated.name] = {slot}
    signatures = {}
    for name, slots in sources.items():
        if name not in playlists:
            continue
        for slot, key in _complete_audio(playlists[name]).items():
            if slot in slots:
                role = AudioRole("Audio description", name)
                roles[name][slot] = role
                signatures.setdefault(key, role)
    if signatures:
        for name, playlist in playlists.items():
            check_canceled()
            for slot, key in _complete_audio(playlist).items():
                role = signatures.get(key)
                if role is None:
                    continue
                # A single 45 kHz tick of endpoint rounding occurs on otherwise identical branches.
                reference = playlists[role.source]
                if all(abs(a.start - b.start) <= 1 and abs(a.end - b.end) <= 1
                       for a, b in zip(playlist.items, reference.items)):
                    roles[name].setdefault(slot, role)
    for name, role in _commentaries(playlists, main_names, chapters):
        roles[name].setdefault("A1", role)
    return dict(roles)
