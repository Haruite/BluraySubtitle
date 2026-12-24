"""Read a short strip of adjacent frames across playlist clip boundaries."""
import re
from threading import Event

from src.bdmv.access_points import clip_video
from src.bdmv.chapter import Chapter, PTS_HZ
from src.bdmv.m2ts import M2TS
from src.core.disc_stream import media_input
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command

WIDTH = 384
HEIGHT = 216
FRAME_BYTES = WIDTH * HEIGHT * 3
STRIP_RADIUS = 10


def preview_strip(
        chapter: Chapter, edge: int, end: bool, offset: int, cancel: Event,
) -> tuple[int, list[tuple[int, bytes] | None]]:
    """Return the clamped frame offset and a buffer around it for local scrubbing."""
    timeline = chapter.timeline
    target = edge - 1 if end else edge
    anchor = next(item for item in timeline.items if item.start <= target < item.end)
    video = clip_video(chapter.file_path, anchor.stem, anchor.stc)
    step = PTS_HZ / video.fps
    center = edge + round((offset - int(end)) * step)
    center = max(0, min(timeline.duration - round(step), center))
    times = [center + round(i * step) for i in range(-STRIP_RADIUS, STRIP_RADIUS + 1)]
    frames = [None] * len(times)
    ffmpeg = require_tool_path("FFMPEG_PATH")
    for item in timeline.items:
        if cancel.is_set():
            break
        positions = [i for i, t in enumerate(times) if item.start <= t < item.end]
        if not positions:
            continue
        if (item.stem, item.stc) != (anchor.stem, anchor.stc):
            source = clip_video(chapter.file_path, item.stem, item.stc)
        else:
            source = video
        # Seek before the GOP and let the decoder discard preroll. Include a small tolerance
        # for 45 kHz chapter marks, which can fall a tick either side of the video PTS.
        start = (item.source_in - source.origin + times[positions[0]] - item.start) / PTS_HZ
        seek = max(0, start - 2)
        after = source.after_packet * M2TS.frame_size if source.after_packet is not None else None
        with media_input(source.path, offset=source.first_packet * M2TS.frame_size, end=after) as media_url:
            command = [
                ffmpeg, '-nostdin', '-v', 'error', '-ss', f'{seek:.6f}', '-i', media_url,
                '-ss', f'{max(0, start - seek - 0.001):.6f}', '-map', f'0:i:{source.pid}',
                '-frames:v', str(len(positions)), '-fps_mode', 'passthrough',
                '-vf', f'scale={WIDTH}:{HEIGHT}:flags=fast_bilinear', '-pix_fmt', 'rgb24',
                '-f', 'rawvideo', 'pipe:1',
            ]
            result = run_command(command, capture_output=True, cancel_event=cancel)
        if result.returncode or len(result.stdout) != len(positions) * FRAME_BYTES:
            reason = result.stderr.decode('utf-8', 'replace').strip()[-250:]
            raise RuntimeError(translate_text("Could not preview {file}").format(file=source.path) + ' ' + reason)
        for i, pos in enumerate(positions):
            frames[pos] = (times[pos], result.stdout[i * FRAME_BYTES:(i + 1) * FRAME_BYTES])
    return round((center - edge) / step) + int(end), frames


def _decoded_frames(url, stream, origin, start, end, cancel):
    """Pair RGB pictures with their decoded presentation timestamps, including VFR sources."""
    seek = max(0, (start - origin) / PTS_HZ - 2)
    filters = (f'settb=1/{PTS_HZ},trim=start_pts={start}:end_pts={end},'
               f'scale={WIDTH}:{HEIGHT}:flags=fast_bilinear,format=rgb24,showinfo=checksum=0')
    command = [
        require_tool_path('FFMPEG_PATH'), '-nostdin', '-hide_banner', '-nostats', '-loglevel', 'info',
        '-copyts', '-ss', f'{seek:.6f}', '-i', url, '-map', stream, '-vf', filters,
        '-fps_mode', 'passthrough', '-f', 'rawvideo', 'pipe:1',
    ]
    result = run_command(command, capture_output=True, cancel_event=cancel)
    stamps = re.findall(rb'\bn:\s*\d+\s+pts:\s*(-?\d+)', result.stderr)
    if result.returncode or len(stamps) * FRAME_BYTES != len(result.stdout):
        raise RuntimeError(translate_text('Cannot decode frame timestamps.') + ' ' +
                           result.stderr.decode('utf-8', 'replace').strip()[-300:])
    for i, stamp in enumerate(stamps):
        yield int(stamp), result.stdout[i * FRAME_BYTES:(i + 1) * FRAME_BYTES]


def chapter_frames(source: Chapter | str, duration: int, tick: int, delta: int, offset: int, cancel: Event):
    """Seek near a chapter, then step by actual decoded pictures on either side of the anchor."""
    # Re-anchor long drags in the most recently decoded buffer, keeping reads bounded.
    span = PTS_HZ * (2 if abs(delta) >= STRIP_RADIUS else 1)
    lo, hi = max(0, tick - span), min(duration, tick + span)
    frames = []
    if isinstance(source, str):
        frames.extend(_decoded_frames(source, '0:v:0', 0, lo, hi, cancel))
    else:
        for item in source.timeline.items:
            if cancel.is_set() or item.start >= hi:
                break
            if item.end <= lo:
                continue
            video = clip_video(source.file_path, item.stem, item.stc)
            displacement = item.source_in - item.start
            start = max(item.start, lo) + displacement
            end = min(item.end, hi) + displacement
            after = video.after_packet * M2TS.frame_size if video.after_packet is not None else None
            with media_input(video.path, offset=video.first_packet * M2TS.frame_size, end=after) as url:
                for stamp, pixels in _decoded_frames(url, f'0:i:{video.pid}', video.origin, start, end, cancel):
                    frames.append((stamp - displacement, pixels))
    if not frames:
        raise ValueError(translate_text('No video frames near this time.'))
    anchor = min(range(len(frames)), key=lambda i: abs(frames[i][0] - tick))
    center = max(0, min(len(frames) - 1, anchor + delta))
    return offset, [frames[i] if 0 <= i < len(frames) else None
                    for i in range(center - STRIP_RADIUS, center + STRIP_RADIUS + 1)]
