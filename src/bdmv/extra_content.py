"""Conservative content hints for short, otherwise anonymous Blu-ray extras."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass, replace
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
import struct
import subprocess
from unicodedata import combining, normalize

import numpy as np

from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.tool_paths import tool_path
from src.exports.utils import run_command
from .access_points import clip_video
from .chapter import PTS_HZ, clip_file_range
from .m2ts import M2TS
from .menu_ocr import _preview_png, caption_preview
from .menu_text import menu_vocabulary


MAX_SP_PROBE_BYTES = 192 * 1024 * 1024
EDGE_SAMPLE_SIZE = (192, 108)


@dataclass(frozen=True)
class ExtraContent:
    label: str = ""
    omit: bool = False
    preview: str = ""
    title: str = ""
    confidence: float = 0
    missing: tuple[str, ...] = ()
    # Verified black intervals between or after notices, in 90 kHz ticks.
    notice_gaps: tuple[tuple[int, int], ...] = ()


def calibration_patch(frame, channel, ocr):
    """Verify a solid color patch against the printed RGB measurements on the same frame."""
    w, h = frame.size
    center = frame.crop((w * 9 // 20, h * 9 // 20, w * 11 // 20, h * 11 // 20))
    for index, (low, high) in enumerate(center.getextrema()):
        if high - low > 8 or (low < 48 if index == channel else high > 16):
            return ExtraContent()
    if any(max(frame.getpixel((x, h // 2))) > 16 for x in (w // 4, w * 3 // 4)):
        return ExtraContent()
    # Dim measurement text on an HDR card can be much darker than
    # the patch. Stretch only the margin, preserving the original preview.
    lines = ocr.read(frame)
    if not any(line.score >= .92 and "(" in line.text for line in lines):
        from PIL import ImageOps
        margin = frame.crop((0, h * 3 // 4, w, h))
        lines = ocr.read(ImageOps.autocontrast(margin.convert("L")).convert("RGB"))
    for line in lines:
        if line.score < .92:
            continue
        if match := re.search(r"\((\d{1,5}),\s*(\d{1,5}),\s*(\d{1,5})\)", line.text):
            if all(bool(int(value)) == (i == channel) for i, value in enumerate(match.groups())):
                return ExtraContent("Test patterns", True, _preview_png(frame))
    return ExtraContent()


def notice_label(lines, *, card=False):
    """A copyright date or a studio credit on its own is not a warning."""
    text = "".join(normalize("NFKC", line.text) for line in lines if line.score >= .75)
    compact = "".join(text.split()).casefold()
    vocabulary = menu_vocabulary()

    def matches(key):
        pattern = vocabulary.get(key)
        return pattern and re.search(pattern, compact)

    if matches("copyright_notice") or matches("video_license"):
        return "Copyright notice"
    if matches("rating_notice"):
        return "Rating notice"
    if matches("playback_notice") or matches("disc_instructions"):
        return "Playback notice"
    if len(compact) >= 60 and (matches("legal_notice_header") or matches("disclaimer")):
        return "Legal notice"
    if card:
        # Some translations leave only the heading readable. Require a standalone
        # heading above other text so a film called "Warning" is not excluded.
        heading = next((line for line in sorted(lines, key=lambda x: x.top) if line.text.strip()), None)
        if heading and heading.score >= .92 and any(b.top >= heading.bottom for b in lines if b is not heading):
            title = "".join(normalize("NFKC", heading.text).casefold().split()).strip("[]!:.-")
            # Small capitals on localized cards often lose or change their accents.
            def plain(value):
                return "".join(c for c in normalize("NFD", value) if not combining(c))

            if re.fullmatch(plain(vocabulary.get("legal_notice_header", r"(?!)")), plain(title)):
                return "Legal notice"
        if matches("rights_card"):
            return "Copyright notice"
        if matches("equipment_card") or ("3d" in compact and "2d" in compact and matches("stereo_equipment")):
            return "Playback notice"
        if matches("classification_card"):
            return "Rating notice"
        if matches("opinion_card"):
            return "Legal notice"
    if re.fullmatch(r"distributedby[a-z0-9.&]{2,32}", compact):
        return "Distributor logo"
    return ""


def _frame(path, seconds, cancel, fraction=.4):
    """Seek past a possible fade. One sample can suggest text, never prove a black clip."""
    from PIL import Image
    seek = ["-ss", f"{seconds * fraction:.3f}"] if seconds >= 2 else []
    with media_input(path) as url:
        for accurate in (False, True):
            position = ["-i", url, *seek] if accurate else [*seek, "-i", url]
            result = run_command([
                tool_path("FFMPEG_PATH"), "-nostdin", "-v", "error", "-threads", "2", *position,
                "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=768:-2", "-threads", "1",
                "-c:v", "png", "-f", "image2pipe", "-",
            ], capture_output=True, check=True, timeout=10, cancel_event=cancel)
            with Image.open(BytesIO(result.stdout)) as image:
                frame = image.convert("RGB")
            # A seek into a long GOP can miss the only reference picture
            # and decode a solid frame. Retry the same timestamp from the
            # start only on a small clip with a decoder diagnostic.
            if (accurate or not seek or not result.stderr or any(lo != hi for lo, hi in frame.getextrema())
                    or disc_files.getsize(path) > MAX_SP_PROBE_BYTES):
                return frame


def _empty_pgs(path, subtitles, check_canceled):
    """A black video can carry dubbing credits entirely in PG objects."""
    if any(s.get("codec_name") != "pgs" or not s.get("pid") for s in subtitles):
        return False
    size = disc_files.getsize(path)
    if size > 10 * 1024 * 1024:
        return False
    pids = {s["pid"] for s in subtitles}
    empty = set()

    with disc_files.open_binary(path) as stream:
        for pid, kind, body in M2TS.iter_igs_segments(
                stream, pids, m2ts=True, max_bytes=size, check_canceled=check_canceled):
            if kind == 0x16:
                if len(body) != 11 or body[10]:
                    return False
                empty.add(pid)
            elif kind not in (0x14, 0x17, 0x80):
                return False
    return empty == pids


def _audio_maps(pids):
    # Require every known PID. A TrueHD stream and its AC-3 core can share
    # one PID and must not mask a missing second track.
    return [arg for pid in pids for arg in ("-map", f"0:i:{pid}")] or ["-map", "0:a?"]


def _black_and_silent(path, audio_pids, cancel, overlay=None):
    # Check every decoded frame and every audio stream. A fade to black, an
    # audio presentation, or an incomplete probe must not suppress an extra.
    video = "format=yuv420p,blackframe=amount=0:threshold=24"
    if overlay:
        # Count the original pixels as well as the frame outside the verified
        # timecode. A title card or moving picture must fail either check.
        x, y, w, h = overlay
        video += f",drawbox=x=iw*{x}:y=ih*{y}:w=iw*{w}:h=ih*{h}:color=black:t=fill,blackframe=amount=0:threshold=24"
    # Small UHD placeholders can take longer than real time to decode.
    with media_input(path) as url:
        result = run_command([
            tool_path("FFMPEG_PATH"), "-nostdin", "-hide_banner", "-nostats", "-xerror", "-threads", "2",
            "-i", url, "-map", "0:v:0", *_audio_maps(audio_pids),
            "-vf", video, "-af", "volumedetect", "-f", "null", "-",
        ], capture_output=True, check=True, timeout=60, cancel_event=cancel)
    black = re.findall(rb"\bpblack:(\d+)", result.stderr)
    volumes = re.findall(rb"max_volume: (-?[\d.]+) dB", result.stderr)
    if overlay:
        if len(black) % 2 or any(value not in (b"99", b"100") for value in black[::2]):
            return False
        black = black[1::2]
    return (bool(black) and all(value == b"100" for value in black)
            and len(volumes) >= len(audio_pids) and all(float(value) <= -90 for value in volumes))


# A verified prefix belongs only to this clip, STC, source timestamp and duration.
EdgeCards = dict[str | tuple[str, int, int, int], ExtraContent]


def _card_label(frame, ocr):
    lines = ocr.read(frame)
    label = notice_label(lines)
    if label in ("Rating notice", "Playback notice"):
        return "", ()
    # Only an explicit warning can establish a text overlay. Keep logo and
    # copyright-symbol matches restricted to stationary cards.
    if label:
        return label, lines if label in ("Copyright notice", "Legal notice") else ()
    if len(lines) <= 4:
        text = "".join("".join(normalize("NFKC", line.text).split()).casefold()
                       for line in lines if line.score >= .85)
        vocabulary = menu_vocabulary()
        if re.search(vocabulary.get("copyright_card", r"(?!)"), text):
            label = "Copyright notice"
        elif re.search(vocabulary.get("publisher_card", r"(?!)"), text):
            label = "Distributor logo"
    return label, ()


def _notice_fade(images, peak_index, frame, lines):
    """Verify a notice fading in over a fixed background, then fading out as a whole."""
    if not lines or peak_index < 2 or peak_index + 1 >= len(images):
        return False
    # Only the printed notice may appear over the initial picture. The OCR
    # boxes and the low-resolution luma samples use different coordinates.
    width, height = EDGE_SAMPLE_SIZE
    text = np.zeros((height, width), dtype=bool)
    for line in lines:
        if line.score >= .75:
            left = max(0, line.left * width // frame.width - 1)
            top = max(0, line.top * height // frame.height - 1)
            text[top:line.bottom * height // frame.height + 2, left:line.right * width // frame.width + 2] = True
    changes = images[:peak_index + 1].astype(np.float32) - images[0]
    overlay = changes[-1]
    if not overlay.any() or np.any((np.abs(overlay) > 8) & ~text.ravel()):
        return False
    # Every pixel must follow the same opacity curve. A cut between stills,
    # scrolling credits or independent motion must not pass as a fade.
    opacity = (changes * overlay).sum(axis=1) / (overlay * overlay).sum()
    if (not np.any((opacity > .1) & (opacity < .9)) or np.any(np.diff(opacity) < -.02)
            or np.max(np.abs(changes - opacity[:, None] * overlay)) > 8):
        return False
    tail = images[peak_index:].astype(np.float32)
    panel = tail[0]
    gain = (tail * panel).sum(axis=1) / (panel * panel).sum()
    return np.all(np.diff(gain) <= .02) and np.max(np.abs(tail - gain[:, None] * panel)) <= 8


def _silent_streams(log, count=None):
    # AC-3 dither can peak near -70 dB in an otherwise silent stream.
    peaks = re.findall(rb"max_volume: (-?[\d.]+) dB", log)
    means = re.findall(rb"mean_volume: (-?[\d.]+) dB", log)
    return ((bool(peaks) if count is None else len(peaks) == count) and len(peaks) == len(means)
            and all(float(v) <= -68 for v in peaks) and all(float(v) <= -82 for v in means))


def _edge_card(path, seconds, ocr, cancel, *, prefix=False):
    """Only remove silent black padding or a sequence of verified, stationary notices."""
    if not prefix and disc_files.getsize(path) > 128 * 1024 * 1024:
        return None
    width, height = EDGE_SAMPLE_SIZE
    pixels = width * height
    label, lines = "", ()
    if not prefix:
        frame = _frame(path, seconds, cancel)
        if max(hi for _, hi in frame.getextrema()) > 12:
            label, lines = _card_label(frame, ocr)
            if not label:
                return None
    with media_input(path) as url:
        result = run_command([
            tool_path("FFMPEG_PATH"), "-nostdin", "-hide_banner", "-nostats", "-xerror", "-threads", "2",
            "-t", f"{seconds:.6f}" if prefix else "33", "-i", url, "-map", "0:v:0", "-vf",
            f"format=yuv420p,blackframe=amount=0:threshold=24,fps=3,scale={width}:{height}:flags=area,format=gray",
            "-threads", "1", "-f", "rawvideo", "-", "-map", "0:a?", "-af", "volumedetect", "-f", "null", "-",
        ], capture_output=True, check=True, timeout=15, cancel_event=cancel)
    if not _silent_streams(result.stderr):
        return None
    black = re.findall(rb"\bpblack:(\d+)", result.stderr)
    if not black or not result.stdout or len(result.stdout) > 32 * 3 * pixels:
        return None
    # A stop mark may point to the first black frame after the copyright text.
    # Verify full-rate coverage to the end instead of extending a sampled fade.
    times = [round(float(t) * PTS_HZ) for t in re.findall(rb"\bpblack:100 .*?\bt:([\d.]+)", result.stderr)]
    gaps = []
    if times and 0 < round(seconds * PTS_HZ) - times[-1] <= .042 * PTS_HZ:
        trailing = next((i for i, value in enumerate(reversed(black)) if value != b"100"), len(black))
        if 1 < trailing <= len(times) and all(0 < b - a <= .042 * PTS_HZ
                                             for a, b in zip(times[-trailing:], times[1 - trailing:])):
            gaps.append((times[-trailing], times[-1]))
    if all(value == b"100" for value in black):
        if prefix:
            from PIL import Image
            if len(times) != len(black) or not gaps or gaps[0][0] > .001 * PTS_HZ:
                return None
            frame = Image.frombytes("L", EDGE_SAMPLE_SIZE, result.stdout[:pixels])
        return ExtraContent("Black screen", True, _preview_png(frame), notice_gaps=tuple(gaps))
    if prefix:
        return None

    # Fades can separate distributor and rights cards. Verify every visible group,
    # including when the initial sample landed on the black gap between them.
    images = np.frombuffer(result.stdout, np.uint8).reshape(-1, pixels)
    levels = images.max(axis=1)
    visible = np.flatnonzero(levels > 18)
    groups = np.split(visible, np.flatnonzero(np.diff(visible) > 1) + 1)
    if len(groups) > 4 or any(len(group) < 2 for group in groups):
        return None
    labels = set()
    for group in groups:
        peak = levels[group].max()
        if peak < 24:
            return None
        samples = images[group]
        masks = samples > (levels[group, None] * .45)
        peak_index = levels[group].argmax()
        ref = masks[peak_index]
        if not ref.any() or ref.mean() > .40:
            return None
        if len(groups) == 1 and label:
            current = label
        else:
            middle = group[len(group) // 2]
            frame = _frame(path, seconds, cancel, (middle + .5) / len(images))
            current, lines = _card_label(frame, ocr)
            if not current:
                return None
        # Faint edges near black are more sensitive to quantization.
        tolerance = np.where(levels[group] < peak * .25, .30, .14)
        if (np.any((masks ^ ref).sum(axis=1) > ref.sum() * tolerance)
                and not _notice_fade(samples, peak_index, frame, lines)):
            return None
        labels.add(current)
    if len(labels) == 1:
        label, = labels
    elif labels == {"Distributor logo", "Copyright notice"}:
        label = "Distributor logo and copyright notice"
    else:
        return None
    if len(groups) > 1 and "Copyright notice" in labels:
        # A fade within a single card is not a chapter separator. Use the
        # full-rate black-frame timestamps inside each gap in the 3 fps samples.
        for left, right in zip(groups, groups[1:]):
            first = (int(left[-1]) + 1) * PTS_HZ // 3
            after = int(right[0]) * PTS_HZ // 3
            gap = [t for t in times if first <= t < after]
            if len(gap) >= 2 and all(0 < b - a <= .042 * PTS_HZ for a, b in zip(gap, gap[1:])):
                gaps.append((gap[0], gap[-1]))
    return ExtraContent(label, True, _preview_png(frame), notice_gaps=tuple(gaps))


@lru_cache(maxsize=512)
def _end_checks(clip, signature, clocks, decoder):
    """Reuse interval results across disc tabs until the media, CLPI or FFmpeg changes."""
    return {}


def _blank_interval(path, stem, stc, start, end, audio_pids, cancel):
    """Verify every picture and all active audio streams on this exact M2TS clock."""
    video = clip_video(path, stem, stc)
    earliest = start - 2 * PTS_HZ
    points = [pts for pts, spn in video.info.access_points(video.pid)
              if earliest < pts <= end - 512 and spn >= video.first_packet
              and (video.after_packet is None or spn < video.after_packet)]

    def seek_range(limit):
        # CLPI access point timestamps are rounded down to multiples of 512 ticks.
        target = max((pts for pts in points if pts <= limit - 512), default=earliest)
        seek = max(0, (target - video.origin) / PTS_HZ - .1)
        length = (end - video.origin) / PTS_HZ - seek + .25
        return ["-ss", f"{seek:.6f}", "-t", f"{length:.6f}"]

    if end + PTS_HZ // 4 <= video.origin:
        return False
    after = video.after_packet * M2TS.frame_size if video.after_packet is not None else None
    # MPLS timestamps have half the resolution of video PTS. Allow one 45 kHz tick.
    lo, hi = start - 2, end - 2
    window = f"settb=1/{PTS_HZ},trim=start_pts={lo}:end_pts={hi},format=yuv420p"
    vf = (window + ",blackframe=amount=100:threshold=25,metadata=mode=select:key=lavfi.blackframe.pblack,"
          "signalstats,metadata=print")
    af = f"atrim=start={start / PTS_HZ:.9f}:end={end / PTS_HZ:.9f},volumedetect"
    selection = ["-map", f"0:i:{video.pid}", *_audio_maps(audio_pids)]
    ffmpeg = [tool_path("FFMPEG_PATH"), "-nostdin", "-hide_banner", "-nostats", "-copyts"]
    with media_input(video.path, offset=video.first_packet * M2TS.frame_size, end=after) as url:
        # Many video-only notices end on a visible card. One non-black picture inside
        # the chapter rules it out. A dark or missing sample never proves a blank end.
        if not audio_pids and start > video.origin + 2:
            skip = "nokey" if any(pts >= start for pts in points) else "noref"
            try:
                sample = run_command([
                    *ffmpeg, "-threads", "1", "-filter_threads", "1", "-skip_frame", skip,
                    "-f", "mpegts", "-analyzeduration", "100000", "-probesize", "512k", *seek_range(end),
                    "-i", url, "-map", f"0:i:{video.pid}", "-vf", window + ",blackframe=amount=0:threshold=25",
                    "-frames:v", "1", "-fps_mode", "passthrough", "-f", "null", "-",
                ], capture_output=True, check=True, timeout=15, cancel_event=cancel)
            except subprocess.CalledProcessError:
                pass  # The reduced probe may not find the video PID. Retry with full probing below.
            else:
                if any(int(p) < 100 for p in re.findall(rb"\bpblack:(\d+)", sample.stderr)):
                    return False
        # A seek can start in the middle of a GOP or a DTS-HD packet. Compare the
        # original packets with the decoded data after preroll, including audio gaps.
        result = run_command([
            *ffmpeg, "-threads", "2", "-filter_threads", "2", *seek_range(start), "-i", url,
            *selection, "-c", "copy", "-f", "framecrc", "pipe:1",
            *selection, "-vf", vf, "-af", af, "-fps_mode", "passthrough", "-f", "null", "-",
        ], capture_output=True, check=True, timeout=15, cancel_event=cancel)
    log = result.stderr
    frames = [int(t) for t in re.findall(rb"\bframe:\s*\d+\s+pts:\s*(-?\d+)", log)]
    step = PTS_HZ / video.fps
    if (not frames or abs(frames[0] - start) > 2 or abs(frames[-1] + step - end) > 2
            or any(abs(b - a - step) > 2 for a, b in zip(frames, frames[1:]))):
        return False
    # Check peak as well as average luma so small bright titles survive.
    for channel, low, high in ((b"YMAX", 0, 24), (b"YAVG", 0, 18), (b"UMIN", 120, 136),
                               (b"UMAX", 120, 136), (b"VMIN", 120, 136), (b"VMAX", 120, 136)):
        values = re.findall(rb"lavfi\.signalstats\." + channel + rb"=([\d.]+)", log)
        if len(values) != len(frames) or not all(low <= float(v) <= high for v in values):
            return False

    packets = result.stdout
    clocks = re.findall(rb"#tb \d+: (\S+)", packets)
    if len(clocks) < len(audio_pids) + 1 or set(clocks) != {b"1/90000"}:
        return False
    pictures = []
    active = set()
    for line in packets.splitlines():
        if not line or line.startswith(b"#"):
            continue
        stream, _, pts, duration, _ = line.split(b",", 4)
        pts = int(pts)
        if int(stream) == 0:
            if lo <= pts < hi:
                pictures.append(pts)
        elif pts < end and pts + max(1, int(duration)) > start:
            active.add(stream)
    return sorted(pictures) == frames and _silent_streams(log, len(active))


def _end_intervals(chapter, playlist):
    """Require continuous coverage by known PlayItems and verify every authored angle."""
    timeline = chapter.timeline
    if (chapter.blank_end or len(timeline.marks) < 2 or timeline.marks[-1] <= max(0, timeline.marks[-2])
            or not 0 < timeline.duration - timeline.marks[-1] <= 2 * PTS_HZ):
        return ()
    start = timeline.marks[-1]
    intervals = []
    for index in reversed(range(len(timeline.items))):
        item = timeline.items[index]
        if item.end <= start:
            break
        play = playlist.items[index]
        if item.start >= item.end or play.still or sum(t.slot.startswith("V") for t in play.tracks) > 1:
            return ()
        if any(t.slot.startswith(("SA", "SV")) or (t.slot.startswith("A") and t.subpath is not None)
               for t in play.tracks):
            return ()
        audio_pids = tuple(t.pid for t in play.tracks if t.slot.startswith("A"))
        left = item.source_in + max(0, start - item.start)
        right = item.source_in + item.end - item.start
        intervals.extend((stem, stc, left, right, audio_pids) for stem, stc in chapter.sources[index])
    return intervals


def filter_blank_end_chapters(chapters, playlists, cancel, check_cancel, progress=None):
    """Filter one verified end mark per playlist. Never trim media or change a PlayItem."""
    ffmpeg = tool_path("FFMPEG_PATH")
    if not ffmpeg:
        return
    try:
        decoder = ffmpeg, disc_files.signature(ffmpeg)
    except OSError:
        return
    candidates = {}
    sources = {}
    for name, chapter in chapters.items():
        check_cancel()
        if name in playlists and (intervals := _end_intervals(chapter, playlists[name])):
            candidates[name] = intervals
            for key in intervals:
                sources.setdefault(key, chapter.file_path)
    if not sources:
        return

    def probe(path, key):
        check_cancel()
        try:
            bdmv = Path(path).parent.parent
            clip = bdmv / "STREAM" / (key[0] + ".m2ts")
            info = Path("CLIPINF") / (key[0] + ".clpi")
            clocks = tuple(disc_files.signature(f) if disc_files.isfile(f) else None
                           for f in (bdmv / info, bdmv / "BACKUP" / info))
            results = _end_checks(clip, disc_files.signature(clip), clocks, decoder)
            if key not in results:
                results[key] = _blank_interval(path, *key, cancel)
            return results[key]
        except (OSError, ValueError, TypeError, KeyError, IndexError, struct.error, AssertionError,
                subprocess.SubprocessError):
            return False

    # Count shared intervals once and report them in finish order, even if the first clip is slow.
    if progress:
        progress(0, len(sources))
    blank = set()
    with ThreadPoolExecutor(max_workers=4) as pool:
        probes = {pool.submit(copy_context().run, probe, path, key): key for key, path in sources.items()}
        for done, future in enumerate(as_completed(probes), 1):
            check_cancel()
            if future.result():
                blank.add(probes[future])
            if progress:
                progress(done, len(probes))
    for name, intervals in candidates.items():
        if blank.issuperset(intervals):
            chapter = chapters[name]
            timeline = chapter.timeline
            chapter.omit_blank_end((timeline.marks[-1], timeline.duration))
            playlists[name] = replace(playlists[name], chapters=len(timeline.marks))


def inspect_edges(bdmv, playlists, chapters, ocr, cancel, check_cancel, *, main_names, menu, following=(), progress=None):
    """Inspect each candidate clip or leading gap once, outside the GUI thread."""
    cards = {}
    candidates = {}
    short_tails = set()
    if not tool_path("FFMPEG_PATH"):
        return cards
    # Also cover alternate cuts of the same program without decoding a disc's short SP catalogue.
    shortest = min((chapters[name].timeline.duration for name in main_names if name in chapters), default=0)
    for playlist in playlists:
        check_cancel()
        if playlist.name == menu or len(playlist.items) < 2 or playlist.duration <= 60 * 45000:
            continue
        # Include switchable cuts, but avoid sampling repeated menu loops as alternate features.
        timeline = chapters[playlist.name].timeline
        intervals = zip(playlist.items, timeline.items)
        if playlist.name not in main_names and playlist.name not in following:
            if not shortest or timeline.duration < shortest // 2 or len(playlist.clips) < len(playlist.items):
                # Individual extras and their play-all can share a short
                # closing clip with a silent soundtrack. Probe it only once.
                tail = playlist.items[-1]
                if tail.end - tail.start > 2 * 45000 or not any(t.slot.startswith("A") for t in tail.tracks):
                    continue
                if tail.clip not in short_tails:
                    short_tails.add(tail.clip)
                    continue
                intervals = ((tail, timeline.items[-1]),)
        for index, (item, interval) in enumerate(intervals):
            seconds = (item.end - item.start) / 45000
            if seconds < .25 or item.angles or item.still:
                continue
            key = item.clip
            prefix = seconds > 30
            if prefix:
                # A chapter just inside the next episode can append its black lead-in
                # to the preceding output. Only inspect that prefix on the first clock.
                if (not index or seconds <= 60 or interval.stc
                        or interval.start - timeline.items[index - 1].start <= 60 * PTS_HZ):
                    continue
                gap = next((m - interval.start for m in timeline.trim_marks if m >= interval.start), 0)
                if not PTS_HZ // 4 <= gap <= 2 * PTS_HZ:
                    continue
                key = (item.clip, interval.stc, interval.source_in, gap)
                seconds = gap / PTS_HZ
            if key in candidates:
                continue
            # Internal seamless branches are not candidates unless a chapter can start or end there.
            if (not prefix and interval.end > 30 * PTS_HZ and interval.start < timeline.duration - 30 * PTS_HZ
                    and not any(0 <= interval.end - mark <= 30 * PTS_HZ
                                or 0 <= mark - interval.start <= 30 * PTS_HZ for mark in timeline.trim_marks)):
                continue
            candidates[key] = item, interval, seconds, prefix

    if progress and candidates:
        progress(0, len(candidates))
    for done, (key, (item, interval, seconds, prefix)) in enumerate(candidates.items(), 1):
        check_cancel()
        path = bdmv / "STREAM" / (item.clip + ".m2ts")
        try:
            if not prefix or clip_file_range(str(bdmv), item.clip, interval.stc)[0] == item.start:
                card = _edge_card(str(path), seconds, ocr, cancel, prefix=prefix)
                if card:
                    cards[key] = card
                    if card.notice_gaps and clip_file_range(str(bdmv), item.clip, interval.stc) == (item.start, item.end):
                        # Do not transfer a chapter exception to a different cut of the same clip.
                        cards[item.clip, interval.stc, interval.source_in, interval.end - interval.start] = card
        except (OSError, ValueError, subprocess.SubprocessError, ImportError):
            pass  # Unverified clips must remain in the output.
        if progress:
            progress(done, len(candidates))
    return cards


def confirmed_trim(timeline, bounds, cards, trim_logos=False):
    """Stop at uncertain content. A long clip needs proof for the exact prefix being removed."""
    start, end = bounds
    if not cards or end - start <= 60 * PTS_HZ:
        return bounds, ()
    removed = []
    for head in (True, False):
        edge = start if head else end
        side = []
        for item in timeline.items if head else reversed(timeline.items):
            if item.end <= start or item.start >= end:
                continue
            cut = item.end if head else item.start
            if item.end - item.start > 30 * PTS_HZ:
                if not head and start < item.start and edge - item.start <= 30 * PTS_HZ and end in timeline.trim_marks:
                    prefix = cards.get((item.stem, item.stc, item.source_in, end - item.start))
                    if prefix and prefix.label == "Black screen":
                        side.append((item.stem, prefix))
                        end = item.start
                break
            card = cards.get(item.stem)
            if (not card or abs(cut - edge) > 30 * PTS_HZ
                    or (head and not trim_logos and card.label.startswith("Distributor logo"))):
                break
            marks = [m - item.start for m in timeline.trim_marks if item.start < m < item.end - 11 * PTS_HZ // 10]
            if marks:
                # Preserve chaptered material unless every internal mark falls
                # in verified black padding in the complete final PlayItem.
                key = item.stem, item.stc, item.source_in, item.end - item.start
                if (head or item.end != timeline.duration or end != item.end or item.start <= start
                        or cards.get(key) is not card
                        or not all(any(a <= mark <= b for a, b in card.notice_gaps) for mark in marks)):
                    break
            side.append((item.stem, card))
            if head:
                start = cut
            else:
                end = cut
        removed.extend(side if head else reversed(side))
    return (start, end), tuple(removed)


def _still_heading(lines, width, height):
    """A title card, or the larger centered heading above a column of menu options."""
    if not lines:
        return None
    line = min(lines, key=lambda b: b.top)
    if not (2 <= len(line.text.strip()) <= 48 and line.bottom - line.top >= height * .045
            and any(c.isalpha() for c in line.text)):
        return None
    if len(lines) == 1:
        return line
    options = [b for b in lines if b != line and len(b.text.strip()) > 1]
    if (3 <= len(options) <= 8 and line.top < height * .35
            and min(b.top for b in options) > line.bottom + .03 * height
            and all(abs(b.left + b.right - width) < width * .13 for b in [line, *options])
            and sum(b.bottom - b.top for b in options) / len(options) < .9 * (line.bottom - line.top)):
        return line


async def _timecode_slate(path, seconds, streams, ocr, initial, cancel, decode):
    """Verify a running production clock over an otherwise empty, silent clip."""
    if not ocr.enabled or any(s.get("codec_type") not in ("video", "audio") for s in streams):
        return None
    stamps = []
    for fraction in (.4, .12, .72):
        image = initial if not stamps else await decode(_frame, path, seconds, cancel, fraction)
        w, h = image.size
        rows, cols = np.nonzero(np.asarray(image.convert("L")) > 12)
        if not len(rows) or len(rows) > w * h / 100:
            return None
        bounds = int(cols.min()), int(rows.min()), int(cols.max()), int(rows.max())
        left, top, right, bottom = bounds
        if (right - left > w / 3 or bottom - top > h / 10 or top < h * .8 and bottom > h * .2):
            return None
        if stamps and any(abs(a - b) > 4 for a, b in zip(bounds, previous)):
            return None
        previous = bounds
        clocks = [m for line in ocr.read(image) if line.score >= .92
                  and (m := re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d):([0-5]\d)[:;][0-5]\d", line.text.strip()))]
        if len(clocks) != 1:
            return None
        hours, minutes, ticks = map(int, clocks[0].groups())
        stamps.append(hours * 3600 + minutes * 60 + ticks - seconds * fraction)
    if max(stamps) - min(stamps) > 2:
        return None
    overlay = max(0, left - 6) / w, max(0, top - 6) / h, (right - left + 13) / w, (bottom - top + 13) / h
    audio = [s["pid"] for s in streams if s["codec_type"] == "audio"]
    if await decode(_black_and_silent, path, audio, cancel, overlay):
        return ExtraContent("Test patterns", True, _preview_png(initial))


async def inspect_extra(path, seconds, streams, ocr, *, still, startup, cancel, sample, initial, decode, check_canceled):
    """Use the prefetched first picture, decoding later positions only when needed."""
    try:
        # Long compact clips can be timed placeholders. Never apply the
        # short notice heuristics to an ordinary long video.
        if not still and not sample and initial is not None and not startup and seconds >= 10:
            if disc_files.getsize(path) <= MAX_SP_PROBE_BYTES:
                slate = await _timecode_slate(path, seconds, streams, ocr, initial, cancel, decode)
                if slate:
                    return slate
            if seconds > 75:
                return ExtraContent(preview=_preview_png(initial))
        # Rights cards and logos can share a clip even when the startup route is unknown.
        fractions = (.12, .4, .72) if startup else (.4, .12, .72)
        if sample:
            fractions = (None, *fractions)
        if still or seconds < 10 or not ocr.enabled:
            fractions = fractions[:1]
        if not still and not sample and 2 <= seconds < 10 and ocr.enabled:
            # Seeking can land on a black tail when a single frame is held for seconds.
            fractions += (0,)
        visible = None
        incomplete = False
        video_only = all(s.get("codec_type") == "video" for s in streams)
        interactive = any(s.get("codec_name") == "igs" for s in streams)
        logos = []
        for index, fraction in enumerate(fractions):
            if fraction == 0 and visible is not None:
                break
            if fraction is None:
                from PIL import Image
                image = Image.frombytes("RGB", (768, 432), sample)
            elif index == 0:
                if initial is None:
                    incomplete = True
                    continue
                image = initial
            else:
                try:
                    image = await decode(_frame, path, seconds, cancel, fraction)
                except (OSError, ValueError, subprocess.SubprocessError):
                    incomplete = True
                    continue
            if max(hi for _, hi in image.getextrema()) <= 12:
                continue
            lines = ocr.read(image)
            if not lines and index == 0 and ocr.enabled and (interactive or video_only):
                # Dim lettering over a picture can disappear after HDR decoding.
                # Retry only for explicit notices and keep the original preview.
                from PIL import ImageOps

                contrast = ImageOps.autocontrast(image.convert("L"), cutoff=1)
                if label := notice_label(ocr.read(contrast.convert("RGB"))):
                    return ExtraContent(label, True, _preview_png(image))
            if label := notice_label(lines, card=still or 0 < seconds <= 15):
                return ExtraContent(label, True, _preview_png(image))
            if video_only and len(lines) == 2:
                # A moving studio logo can repeat with the same smaller
                # company credit. A single credit frame is not enough.
                name, credit = sorted(lines, key=lambda line: line.top)
                if (min(name.score, credit.score) >= .9 and name.bottom < credit.top
                        and name.bottom - name.top > 2 * (credit.bottom - credit.top)):
                    words = "".join(credit.text.casefold().split())
                    if words.startswith("a") and words.endswith("company"):
                        logos.append((name.text.casefold(), words))
            if visible is None:
                visible = image
        # A seek on a compact video-only clip may time out before the
        # next keyframe. Only a complete decode can clear that uncertainty.
        if incomplete and (visible is not None or still or not streams or not video_only or not 0 < seconds <= 75):
            return ExtraContent()
        if len(logos) >= 2 and len(set(logos)) == 1:
            return ExtraContent("Distributor logo", True, _preview_png(visible))
        if visible is None:
            # Three dark samples never justify a full decode of a large clip.
            if disc_files.getsize(path) > MAX_SP_PROBE_BYTES:
                return ExtraContent()
            subtitles = [s for s in streams if s.get("codec_type") == "subtitle"]
            if subtitles and not await decode(_empty_pgs, path, subtitles, check_canceled):
                return ExtraContent()
            audio_pids = [s["pid"] for s in streams if s.get("codec_type") == "audio"]
            if (still and not audio_pids and not subtitles) or await decode(_black_and_silent, path, audio_pids, cancel):
                return ExtraContent("Black screen", True)
            return ExtraContent()
        if still and (line := _still_heading(lines, *visible.size)):
            return ExtraContent("Still image", False, caption_preview([line]), line.text.strip(), line.score)
        return ExtraContent(preview=_preview_png(visible))
    except (OSError, ValueError, subprocess.SubprocessError, ImportError):
        return ExtraContent()


def extra_content(cards, *, startup, count):
    """A mixed reel is a notice only when all clips are confirmed notices or black padding."""
    if startup:
        for card in cards:
            if card.omit and (count == 1 or card.label != "Black screen"):
                return card
        preview = next((card.preview for card in cards if card.preview), "")
        return ExtraContent("First play", True, preview)
    if count == 1:
        return cards[0]
    if len(cards) == count and all(card.omit for card in cards):
        return next((card for card in cards if card.label != "Black screen"), cards[0])
    return ExtraContent()
