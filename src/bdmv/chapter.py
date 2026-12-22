import os
import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import cached_property
from typing import Optional

from src.core import disc_files
from .clpi import CLPI


def clip_file_range(bdmv_dir: str, clip_name: str) -> tuple[Optional[int], Optional[int]]:
    """Read the CLPI clock for one stream, in 45 kHz units."""
    file_start: Optional[int] = None
    file_end: Optional[int] = None
    clpi_path = os.path.join(bdmv_dir, 'CLIPINF', f'{clip_name}.clpi')
    try:
        sequence_info = CLPI(clpi_path).data.get('SequenceInfo') or {}
        atc_sequences = sequence_info.get('ATCSequences') or []
        stc_sequences = (atc_sequences[0].get('STCSequences') or []) if atc_sequences else []
        if stc_sequences:
            file_start = int(stc_sequences[0].get('PresentationStartTime'))
            file_end = int(stc_sequences[0].get('PresentationEndTime'))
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
    for clip_name, in_time, out_time in chapter.in_out_time:
        if clip_name not in bounds:
            bounds[clip_name] = clip_file_range(bdmv_dir, clip_name)
        file_start, file_end = bounds[clip_name]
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


class PlaylistTimeline:
    """Use 90 kHz ticks for both authored marks and frame-accurate PES timestamps."""

    def __init__(self, chapter: 'Chapter'):
        self.items: list[PlayInterval] = []
        self.marks: list[int] = []
        offset = 0
        for index, (stem, time_in, time_out) in enumerate(chapter.in_out_time):
            end = offset + 2 * (time_out - time_in)
            self.items.append(PlayInterval(stem, offset, end, time_in * 2))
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
            self.in_out_time = [(p["ClipInformationFileName"], p["INTime"], p["OUTTime"])
                                for p in header["PlayList"]["PlayItems"]]
            for mark in header["PlayListMark"]["PlayListMarks"]:
                self.mark_info.setdefault(mark["RefToPlayItemID"], []).append(mark["MarkTimeStamp"])
            return

        (self.in_out_time, self.mark_info), source = disc_files.read_control(file_path, self._timeline_data)
        if os.path.abspath(source) != os.path.abspath(file_path):
            self.backup = str(source)

    @staticmethod
    def _timeline_data(data):
        """Read timing even when an optional stream table cannot be decoded."""
        if data[:4] != b'MPLS':
            raise ValueError("Invalid MPLS header")
        start, marks = struct.unpack_from('>II', data, 8)
        items = []
        pos = start + 10
        for _ in range(struct.unpack_from('>H', data, start + 6)[0]):
            length, name, begin, end = struct.unpack_from('>H5s7xII', data, pos)
            if length < 20 or pos + length + 2 > len(data):
                raise ValueError("Invalid PlayItem length")
            items.append((name.decode('ascii'), begin, end))
            pos += length + 2
        table = {}
        for i in range(struct.unpack_from('>H', data, marks + 4)[0]):
            ref, pts = struct.unpack_from('>HI', data, marks + 8 + 14 * i)
            table.setdefault(ref, []).append(pts)
        return items, table

    @cached_property
    def timeline(self) -> PlaylistTimeline:
        return PlaylistTimeline(self)

    def loop_clip_count(self) -> int:
        """Keep one cycle of a repeated one- or two-clip menu."""
        items = self.in_out_time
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

    def get_total_time(self):
        return sum(map(lambda x: (x[2] - x[1]) / 45000, self.in_out_time))

    def get_total_time_no_repeat(self):
        # A clip can supply several different songs. Only overlapping source time repeats.
        total = 0
        covered = {}
        for clip, start, end in sorted(self.in_out_time):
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
    'PTS_HZ',
]
