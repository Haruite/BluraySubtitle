"""Choose initial main playlists from navigation and distinct source intervals."""

from dataclasses import dataclass
from pathlib import Path

from .chapter import Chapter
from .navigation import Navigation


@dataclass(frozen=True)
class PlaylistCandidate:
    path: str
    duration: float
    intervals: dict[str, list[tuple[int, int]]]
    unique_ticks: int
    score: float

    @property
    def name(self) -> str:
        return Path(self.path).stem

    @classmethod
    def from_chapter(cls, path: str, chapter: Chapter, playlist_size: int, stream_size: int):
        intervals = {}
        items = chapter.in_out_time
        for clip, start, end in items:
            if end > start:
                intervals.setdefault(clip, []).append((start, end))
        for clip, spans in intervals.items():
            merged = []
            for start, end in sorted(spans):
                if merged and start <= merged[-1][1]:
                    merged[-1] = merged[-1][0], max(end, merged[-1][1])
                else:
                    merged.append((start, end))
            intervals[clip] = merged
        ticks = sum(end - start for spans in intervals.values() for start, end in spans)
        # Repeating the same PlayItem inflates both the mark table and the STN
        # byte count. Different windows in a shared clip still contribute.
        fraction = len(set(items)) / len(items) if items else 0
        marks = sum(map(len, chapter.mark_info.values())) * fraction
        score = ticks / 45000 * (1 + marks / 5) * playlist_size * fraction * stream_size
        return cls(path, chapter.get_total_time(), intervals, ticks, score)

    def overlap(self, other) -> float:
        """Fraction of the shorter distinct timeline shared by both playlists."""
        shared = sum(
            max(0, min(end, stop) - max(start, begin))
            for clip, spans in self.intervals.items()
            for start, end in spans
            for begin, stop in other.intervals.get(clip, ())
        )
        return shared / min(self.unique_ticks, other.unique_ticks)


def select_main_playlists(candidates: list[PlaylistCandidate], navigation: Navigation, movie_mode: bool,
                          episode_seconds: float, check_canceled=None) -> list[str]:
    ranked = sorted((c for c in candidates if c.score > 0), key=lambda c: (-c.score, c.path))
    if not ranked:
        return []
    # An extras page must not override a feature or a complete series playlist.
    longest = max(c.unique_ticks for c in ranked)
    buttons = {name for group in navigation.sequences + navigation.groups for name in group}
    # A known chapter target can fall below the threshold on a disc with a long
    # bonus event. In that case fall back to scoring, not another menu's bonus button.
    if navigation.feature:
        buttons = {navigation.feature}
    primary = next((c for c in ranked if c.name in buttons and c.unique_ticks >= longest * 0.75), ranked[0])
    selected = [primary]
    if movie_mode:
        for candidate in ranked:
            if check_canceled:
                check_canceled()
            if candidate.score < primary.score * 0.5:
                break
            # Localized video branches and alternate STNs can have identical runtimes.
            if any(abs(candidate.duration - previous.duration)
                   < max(60.0, max(candidate.duration, previous.duration) * 0.01) for previous in selected):
                continue
            if min(candidate.duration, primary.duration) < max(candidate.duration, primary.duration) * 0.75:
                continue
            if candidate.overlap(primary) >= 0.75:
                selected.append(candidate)
    else:
        # Follow a playback chain in its authored order. Without menu evidence,
        # only infer siblings when the primary itself fits the requested episode length.
        group = navigation.episode_sequence(primary.name)
        infer = not group and 0.8 * episode_seconds <= primary.duration <= 1.2 * episode_seconds
        if group or infer:
            order = {name: index for index, name in enumerate(group)}
            for candidate in ranked:
                if check_canceled:
                    check_canceled()
                if candidate is primary or (group and candidate.name not in order):
                    continue
                if abs(candidate.duration - primary.duration) > primary.duration * 0.1:
                    continue
                if any(candidate.overlap(previous) >= 0.5 for previous in selected):
                    continue
                selected.append(candidate)
            selected.sort(key=lambda c: order[c.name] if group else c.path)
    return [entry.path for entry in selected]
