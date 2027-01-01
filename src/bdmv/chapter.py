import os
import struct
from copy import copy
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import cached_property
from math import ceil
from pathlib import Path
from typing import Optional

from src.core import disc_files
from src.core.i18n import translate_text
from .clpi import read_clip
from .project_resources import bdj_features


def clip_file_range(bdmv_dir: str, clip_name: str, stc_id: int = 0) -> tuple[Optional[int], Optional[int]]:
    """Read the CLPI clock for one stream, in 45 kHz units."""
    file_start: Optional[int] = None
    file_end: Optional[int] = None
    clpi_path = os.path.join(bdmv_dir, 'CLIPINF', f'{clip_name}.clpi')
    try:
        clock = read_clip(clpi_path).clock(stc_id)
        file_start = clock["PresentationStartTime"]
        file_end = clock["PresentationEndTime"]
    except (AttributeError, OSError, IndexError, KeyError, TypeError, ValueError, struct.error):
        file_start = None
        file_end = None
    return file_start, file_end


def chapter_play_item_file_ranges(
        chapter: 'Chapter',
) -> list[tuple[str, int, int, Optional[int], Optional[int]]]:
    """Return MPLS play-item timing with the corresponding CLPI file range."""
    cached = getattr(chapter, '_play_item_file_ranges_cache', None)
    if cached is not None:
        return list(cached)
    bdmv_dir = os.path.dirname(os.path.dirname(os.path.normpath(chapter.file_path)))
    ranges: list[tuple[str, int, int, Optional[int], Optional[int]]] = []
    bounds = {}
    for item, (clip_name, in_time, out_time) in zip(chapter.timeline.items, chapter.in_out_time):
        key = clip_name, item.stc
        if key not in bounds:
            bounds[key] = clip_file_range(bdmv_dir, *key)
        file_start, file_end = bounds[key]
        ranges.append((str(clip_name), int(in_time), int(out_time), file_start, file_end))
    chapter._play_item_file_ranges_cache = tuple(ranges)
    return ranges


PTS_HZ = 90000


@dataclass(frozen=True)
class PlayInterval:
    """Half-open playlist interval, with the original clip clock at its start."""

    stem: str
    start: int
    end: int
    source_in: int
    stc: int = 0


def source_ranges(chapter):
    """An STC reset can reuse the same clip name and presentation timestamps."""
    clocks = getattr(chapter, 'stc_ids', ())
    return [((stem, clocks[i] if clocks else 0), start, end)
            for i, (stem, start, end) in enumerate(chapter.in_out_time)]


def source_coverage(items):
    """Merge overlaps on each clip clock for ranking and SP duration selection."""
    intervals = {}
    for clip, start, end in sorted(items):
        if end <= start:
            continue
        spans = intervals.setdefault(clip, [])
        if spans and start <= spans[-1][1]:
            spans[-1] = spans[-1][0], max(end, spans[-1][1])
        else:
            spans.append((start, end))
    return intervals, sum(end - start for spans in intervals.values() for start, end in spans)


def interleaved_programs(windows, group, chapters):
    """Match both partitions of a combined playlist to separate menu choices in exact source order."""
    long = tuple(w for w in windows if w[2] - w[1] >= 600 * 45000)
    short = tuple(w for w in windows if w[2] - w[1] <= 180 * 45000)
    if (len(long) < 2 or len(short) < 2 or len(long) + len(short) != len(windows)
            or windows[0] != long[0] or windows[-len(short):] == short or len(set(windows)) != len(windows)):
        return
    choices = {tuple(source_ranges(chapters[name])) for name in group if name in chapters}
    if long in choices and short in choices:
        return long, short


def transition_starts(items, chapters):
    """Match marked episodes separated by repeated short transition clips."""
    if len(items) < 5 or not len(items) % 2:
        return ()
    programs, gaps = items[::2], items[1::2]
    durations = [p.end - p.start for p in programs]
    if (len({p.stem for p in programs}) != len(programs)
            or {p.stem for p in gaps}.intersection(p.stem for p in programs)
            or len({p.end - p.start for p in gaps}) != 1 or not 0 < gaps[0].end - gaps[0].start <= 30 * PTS_HZ
            or min(durations) < 600 * PTS_HZ or max(durations) > min(3600 * PTS_HZ, 1.15 * min(durations))
            or programs[0].start not in chapters):
        return ()
    sources = {(p.stem, p.stc, p.source_in) for p in gaps}
    # A repeated unmarked spacer can precede every chaptered episode.
    # Require the same source interval and a marked return every time.
    if any(p.start not in chapters for p in gaps):
        if (len(sources) != 1 or any(p.start in chapters or p.end not in chapters for p in gaps)
                or gaps[0].end - gaps[0].start > 2 * PTS_HZ):
            return ()
    if len(sources) == len(gaps):
        # Distinct exit clips can share the same clock. In that case every
        # join must be marked and each episode must restart the same layout.
        if (max(durations) > min(durations) * 1.01 or any(p.end not in chapters for p in gaps)
                or any(p.end not in chapters for p in programs)):
            return ()
        counts = {chapters[p.end] - chapters[p.start] for p in programs}
        if len(counts) != 1 or min(counts) < 4:
            return ()
    # The boundary can be marked just before the transition instead of
    # after it. Use the same convention throughout, then trim the edges.
    if len({p.end in chapters for p in gaps}) != 1:
        return ()
    starts = [chapters[programs[0].start], *(chapters[p.end if p.end in chapters else p.start] for p in gaps)]
    if any(b - a < 3 for a, b in zip(starts, [*starts[1:], len(chapters) + 1])):
        return ()
    return (1, *starts[1:])


def scene_starts(chapter):
    """Exclude the short terminal stop when comparing authored scene menus."""
    timeline = chapter.timeline
    marks = timeline.marks
    if marks and 0 < timeline.duration - marks[-1] <= 2 * PTS_HZ:
        marks = marks[:-1]
    return tuple(marks)


class PlaylistTimeline:
    """Use 90 kHz ticks for both authored marks and frame-accurate PES timestamps."""

    def __init__(self, chapter: 'Chapter'):
        self.items: list[PlayInterval] = []
        self.marks: list[int] = []
        offset = 0
        for index, ((stem, stc), time_in, time_out) in enumerate(source_ranges(chapter)):
            end = offset + 2 * (time_out - time_in)
            self.items.append(PlayInterval(stem, offset, end, time_in * 2, stc))
            self.marks.extend(offset + 2 * (mark - time_in) for mark in chapter.mark_info.get(index, ()))
            offset = end
        self.duration = offset
        # Edge trimming must use the same evidence whether blank chapters are shown or hidden.
        blank_end = getattr(chapter, "blank_end", None)
        self.trim_marks = (*self.marks, blank_end[0]) if blank_end else tuple(self.marks)

    def chapter_range(self, first: int, after: int) -> tuple[int, int]:
        """Chapter numbers are one-based and the end selector is exclusive."""
        if not self.marks:
            return 0, self.duration
        start = 0 if first == 1 else self.marks[first - 1]
        return start, self.marks[after - 1] if after <= len(self.marks) else self.duration

    def m2ts_ranges(self, start: int, end: int):
        """Intersect [start, end) with each PlayItem and map it to its 90 kHz source clock."""
        if start >= end:
            return
        first = bisect_right(self.items, start, key=lambda item: item.end)
        after = bisect_left(self.items, end, lo=first, key=lambda item: item.start)
        for item in self.items[first:after]:
            if item.start < item.end:
                offset = item.source_in - item.start
                yield item, max(start, item.start) + offset, min(end, item.end) + offset

    def m2ts_files(self, start: int, end: int) -> list[str]:
        """List files in playback order, counting each clip once within [start, end)."""
        return list(dict.fromkeys(f'{item.stem}.m2ts' for item, _, _ in self.m2ts_ranges(start, end)))

    def covered_chapters(self, start: int, end: int) -> tuple[int, int]:
        """Return the one-based chapter range intersecting the half-open output window."""
        # The first chapter includes any lead-in before mark 1. A cut ending exactly
        # on a later mark excludes the chapter that begins there.
        first = max(1, bisect_right(self.marks, start))
        return first, bisect_left(self.marks, end, lo=first) + 1

    def trim_edges(self, start: int, end: int) -> tuple[int, int]:
        """Only discard play-item intersections wholly covered by each 30-second edge."""
        limit = 30 * PTS_HZ
        left, right = start, end
        for item in self.items:
            boundary = item.end
            if start < boundary < end:
                if boundary - start <= limit:
                    left = boundary
                if end - boundary <= limit:
                    right = min(right, boundary)
        # Short selections can have overlapping trim windows. Keep the original selection in that case.
        return (left, right) if left < right else (start, end)

    def chapter_offsets(self, start: int, end: int) -> list[int]:
        """Rebase retained marks and create a chapter at a newly selected start."""
        return [0, *(mark - start for mark in self.marks if start < mark < end)]


class Chapter:
    def __init__(self, file_path: str, *, header=None, backup_data=None):
        # Reference: https://github.com/lw/BluRay/wiki/PlayItem
        self.in_out_time: list[tuple[str, int, int]] = []
        self.mark_info: dict[int, list[int]] = {}
        self.file_path: str = file_path
        self._play_item_file_ranges_cache: Optional[
            tuple[tuple[str, int, int, Optional[int], Optional[int]], ...]
        ] = None

        self.backup = getattr(header, 'backup', '')
        if header is not None:
            items = header["PlayList"]["PlayItems"]
            self.in_out_time = [(p["ClipInformationFileName"], p["INTime"], p["OUTTime"]) for p in items]
            self.sources = tuple(tuple((a["ClipInformationFileName"], a["RefToSTCID"])
                                       for a in (p, *p["Angles"])) for p in items)
            self.raw_marks = tuple((m["MarkType"], m["RefToPlayItemID"], m["MarkTimeStamp"])
                                   for m in header["PlayListMark"]["PlayListMarks"])
        else:
            (self.in_out_time, self.sources, self.raw_marks), source = disc_files.read_control(
                file_path, self._timeline_data)
            if os.path.abspath(source) != os.path.abspath(file_path):
                self.backup = str(source)
        self.blank_end: tuple[int, int] | None = None
        self.angle = 1
        self.stc_ids = tuple(group[0][1] for group in self.sources)
        self.link_marks = {i for i, (kind, _, _) in enumerate(self.raw_marks) if kind == 2}
        self.link_marks.update(self._mislabelled_links(backup_data))
        for i, (kind, ref, pts) in enumerate(self.raw_marks):
            if (kind == 1 and i not in self.link_marks and ref < len(self.in_out_time)
                    and self.in_out_time[ref][1] <= pts <= self.in_out_time[ref][2]):
                self.mark_info.setdefault(ref, []).append(pts)

    def limit_clip_end(self, index: int, end: int) -> None:
        """Apply a verified physical end without changing the authored chapter numbers."""
        stem, start, stop = self.in_out_time[index]
        if not start < end < stop or any(mark >= end for mark in self.mark_info.get(index, ())):
            return
        self.in_out_time[index] = stem, start, end
        self._play_item_file_ranges_cache = None
        self.__dict__.pop("mark_chapters", None)
        self.__dict__.pop("timeline", None)
        if self.blank_end:
            # The hidden mark is relative to the playlist, not its source clip.
            shift = (stop - end) * 2
            self.blank_end = self.blank_end[0] - shift, self.blank_end[1] - shift

    def omit_blank_end(self, interval: tuple[int, int]) -> None:
        """Remove only a verified final entry. Keep the original playback extent and navigation indices."""
        timeline = self.timeline
        if len(timeline.marks) < 2 or (timeline.marks[-1], timeline.duration) != interval:
            raise ValueError(translate_text('Invalid chapter times for {path}.').format(path=self.file_path))
        last = max(self.mark_info)
        self.mark_info[last].pop()
        if not self.mark_info[last]:
            del self.mark_info[last]
        timeline.marks.pop()
        self.blank_end = interval
        self.__dict__.pop("mark_chapters", None)

    def _mislabelled_links(self, backup_data) -> set[int]:
        """Keep raw mark indices for navigation. Exclude only corroborated link/entry pairs."""
        if self.backup:
            return set()
        candidates = [i for i, (a, b) in enumerate(zip(self.raw_marks, self.raw_marks[1:]))
                      if a[0] == b[0] == 1 and a[1] == b[1] and a[2] < b[2]]
        if not candidates:
            return set()
        path = Path(self.file_path)
        backup = disc_files.backup_path(path)
        if not backup:
            return set()
        folder = path.parent.parent / 'JAR'
        try:
            if not disc_files.isdir(folder) or not disc_files.isfile(backup):
                return set()
            projects = {table for name, _, table in bdj_features(folder) if name == path.stem}
            if len(projects) != 1 or None in projects:
                return set()
            project = projects.pop()
            items, sources, marks = self._timeline_data(backup_data if backup_data is not None else disc_files.read_bytes(backup))
        except (OSError, ValueError, IndexError, struct.error):
            return set()

        # A remux can change the transport clock origin. Compare the same ordered
        # clips, angles and STCs, allowing one 45 kHz tick of rounding per item.
        if (sources != self.sources or len(items) != project.items or len(marks) != len(project.marks)
                or len(items) != len(self.in_out_time)):
            return set()
        offsets = []
        elapsed = 0
        for (_, begin, end), (_, new_begin, new_end) in zip(items, self.in_out_time):
            if end <= begin or new_end <= new_begin or abs((end - begin) - (new_end - new_begin)) > 1:
                return set()
            offsets.append(elapsed - begin)
            elapsed += end - begin

        # The BD-J table stores seconds as float32, on the project clock.
        if abs(elapsed / 45000 - project.duration) > .002:
            return set()
        for (kind, ref, stamp), (expected, seconds) in zip(marks, project.marks):
            if (kind != expected or ref >= len(items) or not items[ref][1] <= stamp <= items[ref][2]
                    or abs((offsets[ref] + stamp) / 45000 - seconds) > .002):
                return set()

        links = set()
        frame = ceil(45000 / project.rate)
        for i in candidates:
            if i + 1 >= len(marks):
                continue
            _, ref, stamp = self.raw_marks[i]
            following = self.raw_marks[i + 1][2]
            link, entry = marks[i:i + 2]
            if (link[:2] != (2, ref) or entry[:2] != (1, ref) or link[2] >= entry[2]
                    or not self.in_out_time[ref][1] <= stamp < following <= self.in_out_time[ref][2]):
                continue
            # Both ends must have moved together. Never discard an isolated
            # endpoint even if it is within one frame of a former link.
            shift = stamp - self.in_out_time[ref][1] - (link[2] - items[ref][1])
            if abs(shift) <= frame and abs((following - stamp) - (entry[2] - link[2])) <= 1:
                links.add(i)
        return links

    @property
    def angle_count(self):
        return max((len(group) for group in self.sources), default=1)

    def for_angle(self, angle: int) -> 'Chapter':
        """Project an authored angle without changing the original playlist or its clock."""
        if angle == self.angle:
            return self
        if not 1 <= angle <= self.angle_count:
            raise ValueError(angle)
        selected = [group[angle - 1] if angle <= len(group) else group[0] for group in self.sources]
        result = copy(self)
        result.angle = angle
        result.in_out_time = [(name, start, end) for (name, _), (_, start, end) in zip(selected, self.in_out_time)]
        result.stc_ids = tuple(stc for _, stc in selected)
        result._play_item_file_ranges_cache = None
        result.__dict__.pop("timeline", None)
        result.__dict__.pop("clock_origins", None)
        return result

    def angle_windows(self, angle: int):
        """Combine adjacent differences, keeping shared footage out of each excerpt."""
        start = None
        for item, other in zip(self.timeline.items, self.for_angle(angle).timeline.items):
            if item != other:
                if start is None:
                    start = item.start
            elif start is not None:
                yield start, item.start
                start = None
        if start is not None:
            yield start, self.timeline.duration

    @cached_property
    def mark_chapters(self):
        """HDMV uses raw mark indices. A link only names a chapter at an exact entry boundary."""
        timeline = self.timeline
        indices = {tick: i for i, tick in enumerate(timeline.marks)}
        return tuple(indices.get(timeline.items[ref].start + 2 * pts - timeline.items[ref].source_in)
                     if kind in (1, 2) and ref < len(timeline.items)
                     and self.in_out_time[ref][1] <= pts <= self.in_out_time[ref][2] else None
                     for kind, ref, pts in self.raw_marks)

    @staticmethod
    def _timeline_data(data):
        """Read timing even when an optional stream table cannot be decoded."""
        if data[:4] != b'MPLS':
            raise ValueError("Invalid MPLS header")
        start, marks = struct.unpack_from('>II', data, 8)
        items = []
        sources = []
        pos = start + 10
        for _ in range(struct.unpack_from('>H', data, start + 6)[0]):
            length, name, begin, end = struct.unpack_from('>H5s7xII', data, pos)
            if length < 20 or pos + length + 2 > len(data):
                raise ValueError("Invalid PlayItem length")
            items.append((name.decode('ascii'), begin, end))
            group = [(items[-1][0], data[pos + 13])]
            if data[pos + 12] & 16:
                if length < 34 or 34 + 10 * (data[pos + 34] - 1) > length:
                    raise ValueError("Invalid angle table")
                for index in range(data[pos + 34] - 1):
                    name, stc = struct.unpack_from('>5s4xB', data, pos + 36 + index * 10)
                    group.append((name.decode('ascii'), stc))
            sources.append(tuple(group))
            pos += length + 2
        raw = tuple(struct.unpack_from('>BHI', data, marks + 7 + 14 * i)
                    for i in range(struct.unpack_from('>H', data, marks + 4)[0]))
        return items, tuple(sources), raw

    @cached_property
    def timeline(self) -> PlaylistTimeline:
        return PlaylistTimeline(self)

    def loop_clip_count(self) -> int:
        """Keep one cycle of a repeated one- or two-clip menu."""
        items = source_ranges(self)
        if len(items) < 2:
            return 0
        if all(item == items[0] for item in items[1:]):
            return 1
        # An intro followed by a repeated background.
        if len(items) > 2 and all(item == items[1] for item in items[2:]):
            return 2
        # A closing clip can reuse the intro. Require two actual cycles before truncating.
        return 2 if len(items) >= 4 and items[2:] == items[:-2] else 0

    def visible_marks(self):
        """Yield original one-based chapter numbers, playlist ticks and the referenced clip."""
        number = 0
        for index, item in enumerate(self.timeline.items):
            for _ in self.mark_info.get(index, ()):
                start = self.timeline.marks[number]
                number += 1
                if self.timeline.duration - start >= PTS_HZ // 1000:
                    yield number, start, item.stem + ".m2ts"

    @cached_property
    def clock_origins(self):
        """Extend reset STC clocks onto a continuous clip axis for file-relative detail rows."""
        origins = {}
        folder = os.path.dirname(os.path.dirname(self.file_path))
        for stem in {name for (name, _, _), stc in zip(self.in_out_time, self.stc_ids) if stc}:
            try:
                info = read_clip(os.path.join(folder, 'CLIPINF', stem + '.clpi'))
                elapsed = 0
                for atc in info.data["SequenceInfo"]["ATCSequences"]:
                    for clock in atc["STCSequences"]:
                        start = clock["PresentationStartTime"]
                        origins[stem, clock["STCID"]] = 2 * (start - elapsed)
                        elapsed += max(0, clock["PresentationEndTime"] - start)
            except (OSError, IndexError, KeyError, TypeError, ValueError, struct.error):
                continue
        return origins

    def get_total_time(self):
        return sum(end - start for _, start, end in self.in_out_time) / 45000

    def get_total_time_no_repeat(self):
        _, ticks = source_coverage(source_ranges(self))
        return ticks / 45000


__all__ = [
    'Chapter',
    'chapter_play_item_file_ranges',
    'clip_file_range',
    'PlaylistTimeline',
    'PlayInterval',
    'source_ranges',
    'source_coverage',
    'scene_starts',
    'PTS_HZ',
]
