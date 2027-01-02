"""Infer chapter-aligned episode boundaries from an authored playlist."""

from dataclasses import dataclass, replace
from statistics import median

from .chapter import PTS_HZ, PlaylistTimeline, transition_starts
from .navigation import MenuTitle


@dataclass(frozen=True)
class EpisodeWindow:
    first: int
    after: int
    offset: float
    seconds: float


@dataclass(frozen=True)
class EpisodePlan:
    """An estimate borrowed from another volume has a duration but no fixed cuts."""
    windows: tuple[EpisodeWindow, ...]
    seconds: float
    titles: tuple[MenuTitle, ...] = ()

    @property
    def starts(self) -> tuple[int, ...]:
        return tuple(w.first for w in self.windows)


def _menu_entries(timeline, titles):
    entries = sorted((t for t in titles if t.start and (t.heading or t.indexed)), key=lambda t: t.start)
    if not entries or len(entries) == 1 and not entries[0].episode:
        return ()
    if entries[0].start != 1:
        # An episode index may start immediately after a chaptered distributor logo.
        # Keep the original first chapter in the UI and trim it only once at output.
        left, _ = timeline.trim_edges(0, timeline.duration)
        if not (0 < left <= 30 * PTS_HZ and 1 < entries[0].start <= len(timeline.marks)
                and timeline.marks[entries[0].start - 1] == left):
            return ()
    # An incomplete page, conflicting jump or missing episode must not merge its neighbours.
    numbers = [t.episode for t in entries if t.episode]
    if len(set(numbers)) != len(numbers) or any(a.end != b.start for a, b in zip(entries, entries[1:])):
        return ()
    if any(not t.start < t.end <= len(timeline.marks) + 1 for t in entries):
        return ()
    _, end = timeline.chapter_range(entries[-1].start, entries[-1].end)
    if timeline.duration - end > 30 * PTS_HZ:
        return ()
    return entries


def _item_starts(timeline: PlaylistTimeline, left: int, right: int) -> tuple[int, ...]:
    """Require repeated episode-sized items with real chapter marks at the joins."""
    items = [p for p in timeline.items if left <= p.start and p.end <= right]
    chapters = {pts: i for i, pts in enumerate(timeline.marks, 1)}
    if starts := transition_starts(items, chapters):
        return starts
    if len(items) < 2 or len({p.stem for p in items}) != len(items):
        return ()
    lengths = [(p.end - p.start) / PTS_HZ for p in items]
    # Keep a short postroll in the last episode. A marked tail also
    # requires matching chapter counts and a recurring closing chapter.
    if (len(items) >= 3 and timeline.marks and min(lengths[:-1]) >= 600
            and lengths[-1] <= min(lengths[:-1]) * .1):
        if len(items) >= 4 and items[-1].start > timeline.marks[-1]:
            items = items[:-1]
            lengths[-2] += lengths[-1]
            lengths.pop()
        elif (items[-1].start == timeline.marks[-1]
              and all(p.start in chapters and p.end in chapters for p in items[:-1])):
            runs = [(chapters[p.start] - 1, chapters[p.end] - 1) for p in items[:-1]]
            counts = {end - first for first, end in runs}
            regular = max(lengths[:-1]) <= 1.05 * min(lengths[:-1])
            # A preview can follow the closing credits on every episode.
            # Confirm both recurring credit slots before treating the final
            # marked item as a postroll, even with an extended finale.
            marks = timeline.marks
            if len(counts) == 1 and min(counts) >= 3 and (
                    regular and all(87 <= (marks[b] - marks[b - 1]) / PTS_HZ <= 93 for _, b in runs)
                    or len(runs) >= 3 and min(counts) >= 4 and all(
                        87 <= (marks[a + 1] - marks[a]) / PTS_HZ <= 93
                        and 87 <= (marks[b - 1] - marks[b - 2]) / PTS_HZ <= 93
                        and 0 < marks[b] - marks[b - 1] <= 30 * PTS_HZ for a, b in runs)):
                items = items[:-1]
                lengths.pop()
    typical = median(lengths)
    if not 120 <= typical <= 3600 or max(lengths) > 2.25 * typical:
        return ()
    if any(chapters.get(p.start, 0) <= 1 for p in items[1:]):
        return ()
    # Two ordinary episodes can corroborate an extended premiere. For uneven
    # runtimes, require the same chapter clock to restart at every item join.
    if (min(lengths) < .85 * typical
            or sum(abs(d - typical) <= .12 * typical for d in lengths) < max(2, len(items) - 1)):
        if len(items) < 3 or min(lengths) < 600 or items[0].start not in chapters:
            return ()
        offsets = set()
        for item in items:
            first = chapters[item.start]
            marks = timeline.marks[first:first + 3]
            if len(marks) < 3 or marks[-1] >= item.end:
                return ()
            offsets.add(tuple(t - item.start for t in marks))
        if len(offsets) != 1:
            return ()
    return (1, *(chapters[p.start] for p in items[1:]))


def _recurring_credits(lengths):
    """Match a fixed opening-to-ending clock with variable internal cuts."""
    # A variable cold open can move every interior cut, while the
    # closing credits still end on the same clock in every episode.
    # Require three complete pairs before allowing an unmarked finale.
    if len(lengths) >= 15 and 87 <= lengths[1] <= 93:
        for stride in range(5, len(lengths) // 3 + 1):
            if len(lengths) % stride not in (0, stride - 2) or not 87 <= lengths[stride - 1] <= 93:
                continue
            elapsed = sum(lengths[:stride])
            if not 600 <= elapsed <= 3600:
                continue
            for offset in range(0, len(lengths), stride):
                group = lengths[offset:offset + stride]
                if (abs(sum(group) - elapsed) > 1 or max(group) < 180
                        or len(group) == stride and not (87 <= group[1] <= 93 and 87 <= group[-1] <= 93)
                        or len(group) < stride and any(87 <= d <= 93 for d in group)):
                    break
            else:
                return tuple(range(1, len(lengths) + 1, stride))
    if not lengths or not 87 <= lengths[0] <= 93:
        return ()
    for stride in range(4, len(lengths) // 3 + 1):
        # A finale can drop its opening mark. Its ending must still
        # begin at the same elapsed time and precede a short postroll.
        if len(lengths) % stride not in (0, stride - 1) or not 87 <= lengths[stride - 2] <= 93:
            continue
        elapsed = sum(lengths[:stride - 2])
        if not 600 <= elapsed <= 3600:
            continue
        for offset in range(0, len(lengths), stride):
            group = lengths[offset:offset + stride]
            if (len(group) == stride and not 87 <= group[0] <= 93
                    or not 87 <= group[-2] <= 93 or not 0 < group[-1] <= 120
                    or abs(sum(group[:-2]) - elapsed) > 5 or max(group[:-2]) < 180):
                break
        else:
            return tuple(range(1, len(lengths) + 1, stride))
    return ()


def structural_starts(timeline: PlaylistTimeline) -> tuple[int, ...]:
    """Use item joins or a recurring chapter pattern on one continuous stream."""
    if len(timeline.marks) < 2:
        return ()
    left, right = timeline.trim_edges(0, timeline.duration)
    if starts := _item_starts(timeline, left, right):
        return starts
    if sum(left <= p.start < right for p in timeline.items) != 1:
        return ()
    # Equal spacing alone also occurs on films. Require a recurring opening
    # or ending and a similar sequence of chapter lengths in every group.
    marks = [t for t in timeline.marks if t < right]
    if not marks or abs(marks[0] - left) > PTS_HZ:
        return ()
    lengths = [(b - a) / PTS_HZ for a, b in zip(marks, [*marks[1:], right])]
    for stride in range(3, len(marks) // 2 + 1):
        if len(marks) % stride or not 180 <= sum(lengths[:stride]) <= 3600:
            continue
        if not any(87 <= d <= 93 for d in lengths[:stride]) or max(lengths[:stride]) < 180:
            continue
        if all(abs(d - ref) <= max(5, ref * .12) for d, ref in zip(lengths[stride:], lengths)):
            return tuple(range(1, len(marks) + 1, stride))
    return _recurring_credits(lengths)


def episode_plan(timeline: PlaylistTimeline, titles: tuple[MenuTitle, ...], *, standalone=False) -> EpisodePlan | None:
    """Use complete menu coverage first. OCR filename confidence is independent of chapter jumps."""
    if not timeline.marks:
        return None
    entries = _menu_entries(timeline, titles)
    if entries and entries[0].start != 1:
        # Only the output range includes the verified logo. Keep navigation jumps unchanged.
        titles = tuple(replace(t, start=1) if t is entries[0] else t for t in titles)
    starts = (1, *(t.start for t in entries[1:])) if entries else structural_starts(timeline)
    if not starts:
        if not standalone:
            return None
        starts = (1,)
    windows = []
    for i, (first, after) in enumerate(zip(starts, (*starts[1:], len(timeline.marks) + 1))):
        if entries and entries[i].audio_drama:
            continue
        offset, stop = timeline.chapter_range(first, after)
        start, end = timeline.trim_edges(offset, stop)
        if start >= end:
            return None
        windows.append(EpisodeWindow(first, after, offset / PTS_HZ, (end - start) / PTS_HZ))
    return EpisodePlan(tuple(windows), median(w.seconds for w in windows), titles)
