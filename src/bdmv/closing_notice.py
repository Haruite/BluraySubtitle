"""Verify an audible copyright card embedded in the final episode's video clip."""

from dataclasses import dataclass
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from src.core.disc_stream import media_input
from src.core.tool_paths import tool_path
from src.exports.utils import run_command
from .access_points import VIDEO_FRAME_RATES, search_access_points
from .chapter import PTS_HZ, clip_file_range
from .extra_content import ExtraContent, _frame, notice_label
from .menu_ocr import _preview_png


SAMPLE_RATE = 8000
PROBE_SECONDS = 31


@dataclass(frozen=True)
class ClosingNotice:
    playlist: str
    window: tuple[int, int]
    card: ExtraContent
    recording: int


def _card_interval(pictures, timestamps, end, rate, audio, idrs):
    """Require one stationary text panel with a silent, black random access point before its fade."""
    step = PTS_HZ / rate
    if (len(timestamps) != len(pictures) or not timestamps or len(audio) != PROBE_SECONDS * SAMPLE_RATE
            or not np.isfinite(audio).all()
            or not 0 <= timestamps[0] - (end - PROBE_SECONDS * PTS_HZ) <= step + 2
            or abs(timestamps[-1] + step - end) > 2
            or any(abs(b - a - step) > 2 for a, b in zip(timestamps, timestamps[1:]))):
        return None
    levels = pictures.max(axis=1)
    visible = np.flatnonzero(levels > 18)
    if not len(visible):
        return None
    # The OCR sample ten seconds from the end must belong to this same panel.
    group = np.split(visible, np.flatnonzero(np.diff(visible) > 1) + 1)[-1]
    start, stop = timestamps[group[0]], timestamps[group[-1]]
    if not start <= end - 10 * PTS_HZ <= stop or stop - start < 2 * PTS_HZ:
        return None
    masks = pictures[group] > levels[group, None] * .45
    ref = masks[len(group) // 2]
    if not ref.any() or ref.mean() > .4 or np.any((masks ^ ref).sum(axis=1) > ref.sum() * .15):
        return None

    def sample_at(tick):
        return len(audio) - round((end - tick) * SAMPLE_RATE / PTS_HZ)

    # A click or audio over trailing black frames does not establish an audible card.
    block = SAMPLE_RATE // 10
    sound = audio[sample_at(start):sample_at(stop)]
    peaks = np.abs(sound[:len(sound) // block * block]).reshape(-1, block).max(axis=1)
    if np.count_nonzero(peaks > .01) < 5:
        return None
    # The first black frame may already be an IDR. Never rewind into the preceding scene.
    first = int(group[0])
    while first and levels[first - 1] <= 18:
        first -= 1
    for i in range(first, int(group[0])):
        cut = timestamps[i]
        if cut not in idrs or levels[i] > 8 or start - cut < PTS_HZ // 4:
            continue
        sample = sample_at(cut)
        if sample >= block and np.max(np.abs(audio[sample - block:sample + SAMPLE_RATE // 4])) < .0004:
            return cut, np.packbits(ref).tobytes(), audio[sample:]
    return None


def _recording_group(recordings, mask, audio):
    """Group only like pictures and highly correlated waveforms for initial SP selection."""
    # Align to the clip end. Allow packet rounding but not a different spoken message.
    audio = audio / np.linalg.norm(audio)
    margin = round(.012 * SAMPLE_RATE)
    for i, (other, samples) in enumerate(recordings):
        if other != mask or abs(len(samples) - len(audio)) > SAMPLE_RATE:
            continue
        size = min(len(samples), len(audio))
        if np.max(np.correlate(audio[-size:], samples[-size + margin:-margin], "valid")) >= .97:
            return i
    recordings.append((mask, audio))
    return len(recordings) - 1


def closing_notice(chapter, playlist, ocr, cancel, recordings):
    """Probe only the final 31 seconds after an explicit notice is found in a thumbnail."""
    decoder = tool_path("FFMPEG_PATH")
    if not decoder or not ocr or not ocr.enabled or not playlist.items or chapter.angle_count != 1:
        return None
    timeline = chapter.timeline
    last = timeline.items[-1]
    item = playlist.items[-1]
    audio = [t for t in item.tracks if t.slot.startswith("A") and t.subpath is None]
    video = [t for t in item.tracks if t.slot == "V1"]
    if (len(audio) != 1 or len(video) != 1 or len(item.video_format) != 2 or last.stc
            or last.end - last.start < 35 * PTS_HZ
            or not timeline.marks or timeline.duration - timeline.marks[-1] < 10 * PTS_HZ):
        return None
    rate = VIDEO_FRAME_RATES.get(item.video_format[1])
    if not rate:
        return None
    bdmv = Path(chapter.file_path).parent.parent
    path = bdmv / "STREAM" / (last.stem + ".m2ts")
    try:
        origin, stop = clip_file_range(str(bdmv), last.stem)
        if origin is None or stop != item.end:
            return None
        seconds = (stop - origin) / 45000
        frame = _frame(str(path), seconds - 10, cancel, 1)
        if notice_label(ocr.read(frame), card=True) != "Copyright notice":
            return None
        low = max(timeline.marks[-1] + 1, timeline.duration - 30 * PTS_HZ)
        idrs, _ = search_access_points(chapter, (low, timeline.duration - 10 * PTS_HZ), cancel, lambda _: None)
        if not idrs:
            return None
        end = stop * 2
        begin = end - PROBE_SECONDS * PTS_HZ
        vf = (f"settb=1/{PTS_HZ},trim=start_pts={begin}:end_pts={end - 2},"
              "scale=96:54:flags=area,format=gray,showinfo=checksum=0")
        af = f"atrim=start={begin / PTS_HZ:.9f}:end={end / PTS_HZ:.9f},aresample={SAMPLE_RATE}"
        with media_input(str(path)) as url, TemporaryDirectory(prefix="notice-") as work:
            sound = Path(work) / "audio.f32"
            # Seeking into a GOP can yield incomplete pictures during preroll.
            # Discard those three seconds and verify every timestamp in the probe.
            result = run_command([
                decoder, "-nostdin", "-hide_banner", "-nostats", "-copyts", "-threads", "4", "-filter_threads", "1",
                "-ss", f"{seconds - 34:.6f}", "-t", "35", "-i", url, "-map", f"0:i:{video[0].pid}",
                "-vf", vf, "-fps_mode", "passthrough", "-threads", "1", "-f", "rawvideo", "-",
                "-map", f"0:i:{audio[0].pid}", "-af", af, "-ac", "1", "-f", "f32le", str(sound),
            ], capture_output=True, check=True, timeout=30, cancel_event=cancel)
            samples = np.fromfile(sound, dtype="<f4")
        times = [int(t) - end + timeline.duration for t in re.findall(rb"\bn:\s*\d+\s+pts:\s*(-?\d+)", result.stderr)]
        pictures = np.frombuffer(result.stdout, np.uint8).reshape(-1, 96 * 54)
        interval = _card_interval(pictures, times, timeline.duration, rate, samples, set(idrs))
        if interval:
            cut, mask, waveform = interval
            return ClosingNotice(playlist.name, (cut, timeline.duration),
                                 ExtraContent("Copyright notice with audio", preview=_preview_png(frame)),
                                 _recording_group(recordings, mask, waveform))
    except (OSError, ValueError, IndexError, KeyError, struct.error, subprocess.SubprocessError):
        # Optional evidence never justifies shortening playback when a probe fails.
        return None
    return None
