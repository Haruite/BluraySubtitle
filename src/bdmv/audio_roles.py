"""Identify special audio presentations from disc menus and playlist references."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .disc import Playlist


@dataclass(frozen=True)
class AudioRole:
    label: str
    source: str
    play_item: int | None = None


def _primary_audio(item):
    return {track.slot: track for track in item.tracks if track.slot.startswith("A") and track.subpath is None}


def _complete_audio(playlist):
    """Keep every physical clip/PID pair, including alternate angles and changes between items."""
    slots = defaultdict(list)
    for item in playlist.items:
        for slot, track in _primary_audio(item).items():
            slots[slot].append((track.sources, item.stc, item.angle_stcs, track.pid, track.stream))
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
    sources = dict(navigation.info.project.descriptions)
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
