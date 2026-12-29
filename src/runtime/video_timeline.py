"""Preserve source presentation timestamps through frame-preserving Encode."""

from __future__ import annotations

import heapq
import os
import queue
import re
import subprocess
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from threading import Event, Thread

from src.bdmv.mpls import selectable_track
from src.core.i18n import translate_text
from src.core.tool_paths import tool_path
from src.exports.utils import run_command
from src.runtime import TaskCancelled


VPY_HARDSUB_CALL = (
    'res = core.assrender.TextSub('
    'res[:int(os.environ.get("BLURAYSUB_VPY_FRAMES", res.num_frames))], '
    'file=sub_file, vfr=os.environ.get("BLURAYSUB_VPY_TIMECODES"))'
)
VPY_LEGACY_HARDSUB_CALLS = (
    'res = core.assrender.TextSub(res, file=sub_file)',
    'res = core.assrender.TextSub(res, file=sub_file, '
    'vfr=os.environ.get("BLURAYSUB_VPY_TIMECODES"))',
)
VPY_HARDSUB_PATTERN = (
    r'^(\s*)(#\s*)?('
    + '|'.join(re.escape(call) for call in (VPY_HARDSUB_CALL, *VPY_LEGACY_HARDSUB_CALLS))
    + r'|res\s*=\s*core\.assrender\.TextSub\(\s*res\s*,\s*file\s*=\s*sub_file\s*\))'
    r'(\s*(#.*)?)$'
)


def main_video_track(streams):
    """Use the source's primary view as the clock, independent of track checkboxes."""
    videos = (s for s in streams if s.get('codec_type', s.get('type')) == 'video'
              and selectable_track(s)
              and 'enhancement_for' not in s and 'dv_base_pid' not in s
              and s.get('_mpls_bucket') != 'DVStreamEntries')
    return min(videos, key=lambda s: (
        bool(s.get('_whole_main_alternate_track')),
        s.get('_mpls_bucket') == 'SecondaryVideoStreamEntries',
        s.get('_mpls_slot_index', 0),
        not s.get('disposition', {}).get('default'),
    ), default=None)


def track_delay_ms(start: int | None, reference: int | None, units_per_ms: int) -> int | None:
    """Subtract on the source clock before rounding to the editor's millisecond precision."""
    if start is None or reference is None:
        return None
    return round((start - reference) / units_per_ms)


@dataclass(frozen=True)
class VideoTimeline:
    """Absolute frame starts followed by one end timestamp, in nanoseconds."""

    timestamps_ns: tuple[int, ...]

    @classmethod
    def read(cls, path: str) -> VideoTimeline:
        try:
            with open(path, encoding='utf-8-sig') as stream:
                timestamps = tuple(
                    int(Decimal(line.strip()) * 1_000_000)
                    for line in stream
                    if line.strip() and not line.lstrip().startswith('#')
                )
            # mkvextract appends the end of the last frame to timestamps_v2.
            if len(timestamps) < 2 or any(
                    end <= start for start, end in zip(timestamps, timestamps[1:])
            ):
                raise ValueError('Missing or non-increasing video timestamps')
        except (OSError, ValueError, OverflowError, InvalidOperation) as error:
            raise ValueError(translate_text(
                'Invalid video timestamps: {path}'
            ).format(path=path)) from error
        return cls(timestamps)

    def write_prefix(self, path: str, frame_count: int, *, shift_ms: int = 0) -> VideoTimeline:
        """Keep the first N frames and their end on the source clock plus the requested shift."""
        if not 0 < frame_count < len(self.timestamps_ns):
            raise ValueError(translate_text(
                'Video timestamps cover {source_frames} frames, but VPy outputs {output_frames}'
            ).format(
                source_frames=len(self.timestamps_ns) - 1,
                output_frames=frame_count,
            ))
        stamps = self.timestamps_ns[:frame_count + 1]
        if shift_ms:
            stamps = tuple(t + shift_ms * 1_000_000 for t in stamps)
        prefix = VideoTimeline(stamps)
        with open(path, 'x', encoding='utf-8', newline='\r\n') as stream:
            stream.write('# timecode format v2\n')
            for timestamp in prefix.timestamps_ns:
                stream.write(f'{Decimal(timestamp) / 1_000_000:f}\n')
        return prefix


def _extract_prefix_timeline(
        source_path: str,
        timestamps_path: str,
        frame_count: int,
        cancel_event: Event | None,
) -> VideoTimeline:
    """Read packets through the prefix boundary without decoding video frames."""
    command = [
        tool_path("FFPROBE_PATH"),
        '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'packet=pts_time,dts_time',
        '-of', 'compact=p=0:nk=0', source_path,
    ]
    lines: queue.Queue[str | None] = queue.Queue(maxsize=32)
    stop_reader = Event()
    # Keep the earliest N+1 presentation times while packets arrive in decode order.
    timestamps: list[int] = []
    boundary_reached = False
    stopped_at_boundary = False
    process_options = {}
    if os.name == 'nt':
        process_options['creationflags'] = subprocess.CREATE_NO_WINDOW
    with tempfile.TemporaryFile(mode='w+b') as errors:
        process = run_command(
            command, wait=False, stdout=subprocess.PIPE, stderr=errors,
            text=True, encoding='utf-8', errors='replace', **process_options,
        )

        def read_output() -> None:
            def enqueue(line: str | None) -> None:
                while not stop_reader.is_set():
                    try:
                        lines.put(line, timeout=0.1)
                        return
                    except queue.Full:
                        continue

            try:
                for line in process.stdout:
                    enqueue(line)
                    if stop_reader.is_set():
                        break
            finally:
                enqueue(None)

        reader = Thread(target=read_output, daemon=True)
        reader.start()
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise TaskCancelled()
                try:
                    line = lines.get(timeout=0.1)
                except queue.Empty:
                    continue
                if line is None:
                    process.wait()
                    break
                fields = dict(
                    item.split('=', 1) for item in line.strip().split('|')
                    if '=' in item
                )
                if 'pts_time' not in fields:
                    continue
                timestamp = int(Decimal(fields['pts_time']) * 1_000_000_000)
                heapq.heappush(timestamps, -timestamp)
                if len(timestamps) > frame_count + 1:
                    heapq.heappop(timestamps)
                dts = fields.get('dts_time', 'N/A')
                # Later packets cannot present before this decode timestamp.
                # Merely taking N+1 packets would miss reordered B frames.
                if (
                        len(timestamps) == frame_count + 1 and dts != 'N/A'
                        and int(Decimal(dts) * 1_000_000_000) >= -timestamps[0]
                ):
                    boundary_reached = True
                    break
        finally:
            stop_reader.set()
            if process.poll() is None:
                stopped_at_boundary = boundary_reached
                process.kill()
            process.wait()
            reader.join()
            process.stdout.close()
        errors.seek(0)
        error_text = errors.read().decode('utf-8', errors='replace').strip()
        if process.returncode != 0 and not stopped_at_boundary:
            raise RuntimeError(translate_text(
                'Video timestamp extraction failed: {path}. {error}'
            ).format(path=source_path, error=error_text))
    ordered = tuple(sorted(-value for value in timestamps))
    if len(ordered) != frame_count + 1 or any(
            end <= start for start, end in zip(ordered, ordered[1:])
    ):
        raise ValueError(translate_text(
            'Invalid video timestamps: {path}'
        ).format(path=source_path))
    return VideoTimeline(ordered).write_prefix(timestamps_path, frame_count)


def extract_video_timeline(
        source_path: str,
        track_id: int,
        timestamps_path: str,
        cancel_event: Event | None = None,
        *,
        frame_count: int | None = None,
        source_frame_count: int | None = None,
        check_paired_fields: bool = False,
) -> VideoTimeline:
    """Read the container timeline once without decoding the source video."""
    if os.path.exists(timestamps_path):
        raise FileExistsError(timestamps_path)
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelled()
    if (
            frame_count is not None and source_frame_count is not None
            and frame_count < source_frame_count and not check_paired_fields
    ):
        return _extract_prefix_timeline(
            source_path, timestamps_path, frame_count, cancel_event,
        )
    command = [
        tool_path("MKV_EXTRACT_PATH"),
        source_path, 'timestamps_v2', f'{track_id}:{timestamps_path}',
    ]
    process_options = {}
    if os.name == 'nt':
        process_options['creationflags'] = subprocess.CREATE_NO_WINDOW
    process = run_command(
        command, wait=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding='utf-8', errors='replace', **process_options,
    )
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise TaskCancelled()
            try:
                output, _ = process.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                continue
        # MKVToolNix exit code 1 is a completed operation with warnings.
        if process.returncode not in (0, 1):
            raise RuntimeError(translate_text(
                'Video timestamp extraction failed: {path}. {error}'
            ).format(path=source_path, error=output.strip()))
        if process.returncode == 1:
            print(output, flush=True)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    timeline = VideoTimeline.read(timestamps_path)
    # AVC PAFF has a timestamp per field. Confirm the decoded source count and field
    # order before pairing them, so trims and frame-coded interlacing stay unchanged.
    if check_paired_fields and source_frame_count and len(timeline.timestamps_ns) == 2 * source_frame_count + 1:
        probe = run_command(
            [tool_path("FFPROBE_PATH"), '-v', 'error', '-select_streams', 'v:0',
             '-show_entries', 'stream=field_order', '-of', 'csv=p=0', source_path],
            capture_output=True, text=True, encoding='utf-8', errors='replace', cancel_event=cancel_event,
        )
        if probe.returncode == 0 and probe.stdout.strip().partition(',')[0] in ('tt', 'bb', 'tb', 'bt'):
            timeline = VideoTimeline(timeline.timestamps_ns[::2])
            os.unlink(timestamps_path)
            return timeline.write_prefix(timestamps_path, frame_count or source_frame_count)
    if frame_count is not None:
        if not 0 < frame_count < len(timeline.timestamps_ns):
            raise ValueError(translate_text(
                'Video timestamps cover {source_frames} frames, but VPy outputs {output_frames}'
            ).format(
                source_frames=len(timeline.timestamps_ns) - 1,
                output_frames=frame_count,
            ))
        if frame_count < len(timeline.timestamps_ns) - 1:
            # Custom scripts without the source output still support prefix trims.
            timeline = VideoTimeline(timeline.timestamps_ns[:frame_count + 1])
            with open(timestamps_path, 'w', encoding='utf-8', newline='\r\n') as stream:
                stream.write('# timecode format v2\n')
                for timestamp in timeline.timestamps_ns:
                    stream.write(f'{Decimal(timestamp) / 1_000_000:f}\n')
            return timeline
    # assrender needs the original header. Preserve its byte length so the rest
    # of the timestamp file needs neither a second read nor a rewrite.
    with open(timestamps_path, 'r+b') as stream:
        header = stream.readline()
        normalized = header.replace(b'timestamp format v2', b'timecode format v2 ')
        if normalized != header:
            stream.seek(0)
            stream.write(normalized)
    return timeline
