"""Identify special audio presentations from disc menus and playlist references."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .chapter import PTS_HZ, PlaylistTimeline
from .disc import Playlist


@dataclass(frozen=True)
class AudioRole:
    label: str
    source: str
    play_item: int | None = None


def episode_commentary_window(main: PlaylistTimeline, alternate: PlaylistTimeline,
                              start: int, end: int) -> tuple[int, int] | None:
    """Translate a selected episode to the commentary clock using exact shared source intervals."""
    if not 0 <= start < end <= main.duration or end - start < 60 * PTS_HZ:
        return None
    first = next(main.m2ts_ranges(start, end), None)
    if not first:
        return None
    item, pts, _ = first
    # A short lead-in can be the end of the preceding episode's clip. Never
    # advance the main cut to include it or fill an absent copyright card.
    offsets = {p.start + pts - p.source_in for p in alternate.items
               if p.stem == item.stem and p.stc == item.stc and p.source_in <= pts < p.source_in + p.end - p.start
               and p.start + pts - p.source_in <= 2 * PTS_HZ}
    if len(offsets) != 1:
        return None
    left = offsets.pop()
    length = alternate.duration - left
    if abs(length - (end - start)) > 30 * PTS_HZ or start + length > main.duration:
        return None
    duration = min(end - start, length)

    def spans(timeline, origin):
        # A trimmed episode can stop just before the commentary. Verify that
        # remainder against the authored source too, so no alternate scene is lost.
        return [(p.stem, p.stc, a, b) for p, a, b in timeline.m2ts_ranges(origin, origin + length)]

    def marks(timeline, origin):
        # A terminal black chapter can be present in only one of the versions.
        return [t - origin for t in timeline.marks if origin < t < origin + duration - 2 * PTS_HZ]

    interior = marks(main, start)
    if (len(interior) >= 2 and interior == marks(alternate, left)
            and spans(main, start) == spans(alternate, left)):
        return left, left + duration
    return None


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
