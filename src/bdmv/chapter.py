import os
import struct
from copy import copy
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import cached_property
from typing import Optional

from src.core import disc_files
from .clpi import CLPI


def clip_file_range(bdmv_dir: str, clip_name: str, stc_id: int = 0) -> tuple[Optional[int], Optional[int]]:
    """Read the CLPI clock for one stream, in 45 kHz units."""
    file_start: Optional[int] = None
    file_end: Optional[int] = None
    clpi_path = os.path.join(bdmv_dir, 'CLIPINF', f'{clip_name}.clpi')
    try:
        clock = CLPI(clpi_path).clock(stc_id)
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

    def chapter_range(self, first: int, after: int) -> tuple[int, int]:
        """Chapter numbers are one-based and the end selector is exclusive."""
        if not self.marks:
            return 0, self.duration
        start = 0 if first == 1 else self.marks[first - 1]
        return start, self.marks[after - 1] if after <= len(self.marks) else self.duration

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
    def __init__(self, file_path: str, *, header=None):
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
        self.angle = 1
        self.stc_ids = tuple(group[0][1] for group in self.sources)
        for kind, ref, pts in self.raw_marks:
            if (kind == 1 and ref < len(self.in_out_time)
                    and self.in_out_time[ref][1] <= pts <= self.in_out_time[ref][2]):
                self.mark_info.setdefault(ref, []).append(pts)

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
        if all(item == items[0] for item in items):
            return 1
        return 2 if all(item in items[:2] for item in items) else 0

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
                info = CLPI(os.path.join(folder, 'CLIPINF', stem + '.clpi'))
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
        return sum(map(lambda x: (x[2] - x[1]) / 45000, self.in_out_time))

    def get_total_time_no_repeat(self):
        # A clip can supply several different songs. Only overlapping source time repeats.
        total = 0
        covered = {}
        for clip, start, end in sorted(source_ranges(self)):
            stop = covered.get(clip, start)
            total += max(0, end - max(start, stop))
            covered[clip] = max(stop, end)
        return total / 45000

__all__ = [
    'Chapter',
    'chapter_play_item_file_ranges',
    'clip_file_range',
    'PlaylistTimeline',
    'PlayInterval',
    'source_ranges',
    'PTS_HZ',
]
