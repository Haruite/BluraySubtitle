"""Conservative content hints for short, otherwise anonymous Blu-ray extras."""

from dataclasses import dataclass
from io import BytesIO
import re
import subprocess
from unicodedata import normalize

import numpy as np

from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.tool_paths import tool_path
from src.exports.utils import run_command
from .chapter import PTS_HZ, clip_file_range
from .menu_ocr import _preview_png, caption_preview
from .menu_text import menu_vocabulary


@dataclass(frozen=True)
class ExtraContent:
    label: str = ""
    omit: bool = False
    preview: str = ""
    title: str = ""
    confidence: float = 0
    missing: tuple[str, ...] = ()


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
            if re.fullmatch(vocabulary.get("legal_notice_header", r"(?!)"), title):
                return "Legal notice"
        if matches("rights_card"):
            return "Copyright notice"
        if matches("equipment_card"):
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
        result = run_command([
            tool_path("FFMPEG_PATH"), "-nostdin", "-v", "error", "-threads", "2", *seek, "-i", url,
            "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=768:-2", "-threads", "1",
            "-c:v", "png", "-f", "image2pipe", "-",
        ], capture_output=True, check=True, timeout=10, cancel_event=cancel)
    with Image.open(BytesIO(result.stdout)) as image:
        return image.convert("RGB")


def _black_and_silent(path, audio_count, cancel):
    # Check every decoded frame and every audio stream. A fade to black, an
    # audio presentation, or an incomplete probe must not suppress an extra.
    with media_input(path) as url:
        result = run_command([
            tool_path("FFMPEG_PATH"), "-nostdin", "-hide_banner", "-nostats", "-xerror", "-threads", "2",
            "-i", url, "-map", "0:v:0", "-map", "0:a?", "-vf", "format=yuv420p,blackframe=amount=0:threshold=24",
            "-af", "volumedetect", "-f", "null", "-",
        ], capture_output=True, check=True, timeout=15, cancel_event=cancel)
    black = re.findall(rb"\bpblack:(\d+)", result.stderr)
    volumes = re.findall(rb"max_volume: (-?[\d.]+) dB", result.stderr)
    return (bool(black) and all(value == b"100" for value in black)
            and len(volumes) == audio_count and all(float(value) <= -90 for value in volumes))


# A verified prefix belongs only to this clip, STC, source timestamp and duration.
EdgeCards = dict[str | tuple[str, int, int, int], ExtraContent]


def _card_label(frame, ocr):
    lines = ocr.read(frame)
    label = notice_label(lines)
    text = "".join("".join(normalize("NFKC", line.text).split()).casefold()
                   for line in lines if line.score >= .85)
    if not label and len(lines) <= 4:
        vocabulary = menu_vocabulary()
        if re.search(vocabulary.get("copyright_card", r"(?!)"), text):
            label = "Copyright notice"
        elif re.search(vocabulary.get("publisher_card", r"(?!)"), text):
            label = "Distributor logo"
    return label if label not in ("Rating notice", "Playback notice") else ""


def _edge_card(path, seconds, ocr, cancel, *, prefix=False):
    """Only remove silent black padding or a sequence of verified, stationary notices."""
    if not prefix and disc_files.getsize(path) > 128 * 1024 * 1024:
        return None
    label = ""
    if not prefix:
        frame = _frame(path, seconds, cancel)
        if max(hi for _, hi in frame.getextrema()) > 12:
            label = _card_label(frame, ocr)
            if not label:
                return None
    with media_input(path) as url:
        result = run_command([
            tool_path("FFMPEG_PATH"), "-nostdin", "-hide_banner", "-nostats", "-xerror", "-threads", "2",
            "-t", f"{seconds:.6f}" if prefix else "33", "-i", url, "-map", "0:v:0", "-vf",
            "format=yuv420p,blackframe=amount=0:threshold=24,fps=3,scale=192:108:flags=area,format=gray",
            "-threads", "1", "-f", "rawvideo", "-", "-map", "0:a?", "-af", "volumedetect", "-f", "null", "-",
        ], capture_output=True, check=True, timeout=15, cancel_event=cancel)
    volumes = re.findall(rb"max_volume: (-?[\d.]+) dB", result.stderr)
    # AC-3 dither can peak near -70 dB in an otherwise silent stream.
    means = re.findall(rb"mean_volume: (-?[\d.]+) dB", result.stderr)
    if (not volumes or len(means) != len(volumes) or any(float(value) > -68 for value in volumes)
            or any(float(value) > -82 for value in means)):
        return None
    black = re.findall(rb"\bpblack:(\d+)", result.stderr)
    if not black or not result.stdout or len(result.stdout) > 32 * 3 * 192 * 108:
        return None
    if all(value == b"100" for value in black):
        if prefix:
            from PIL import Image
            # At 23.976 fps a frame lasts just under 42 ms. Require coverage
            # from the start through the chapter, even on a damaged stream.
            times = [float(t) for t in re.findall(rb"\bpblack:100 .*?\bt:([\d.]+)", result.stderr)]
            if (len(times) != len(black) or times[0] > .001 or not 0 < seconds - times[-1] <= .042
                    or any(not 0 < b - a <= .042 for a, b in zip(times, times[1:]))):
                return None
            frame = Image.frombytes("L", (192, 108), result.stdout[:192 * 108])
        return ExtraContent("Black screen", True, _preview_png(frame))
    if prefix:
        return None

    # Fades can separate distributor and rights cards. Verify every visible group,
    # including when the initial sample landed on the black gap between them.
    images = np.frombuffer(result.stdout, np.uint8).reshape(-1, 192 * 108)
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
        masks = images[group] > (levels[group, None] * .45)
        ref = masks[levels[group].argmax()]
        # Faint edges near black are more sensitive to quantization.
        tolerance = np.where(levels[group] < peak * .25, .30, .14)
        if not ref.any() or ref.mean() > .40 or np.any((masks ^ ref).sum(axis=1) > ref.sum() * tolerance):
            return None
        if len(groups) == 1 and label:
            labels.add(label)
            continue
        middle = group[len(group) // 2]
        frame = _frame(path, seconds, cancel, (middle + .5) / len(images))
        current = _card_label(frame, ocr)
        if not current:
            return None
        labels.add(current)
    if len(labels) == 1:
        label = labels.pop()
    elif labels == {"Distributor logo", "Copyright notice"}:
        label = "Distributor logo and copyright notice"
    else:
        return None
    return ExtraContent(label, True, _preview_png(frame))


def inspect_edges(bdmv, playlists, chapters, ocr, cancel, check_cancel, *, main_names, menu):
    """Inspect each candidate clip or leading gap once, outside the GUI thread."""
    cards = {}
    seen = set()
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
        if playlist.name not in main_names:
            if not shortest or timeline.duration < shortest // 2 or len(playlist.clips) < len(playlist.items):
                continue
        for index, (item, interval) in enumerate(zip(playlist.items, timeline.items)):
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
                gap = next((m - interval.start for m in timeline.marks if m >= interval.start), 0)
                if not PTS_HZ // 4 <= gap <= 2 * PTS_HZ:
                    continue
                key = (item.clip, interval.stc, interval.source_in, gap)
                seconds = gap / PTS_HZ
            if key in seen:
                continue
            # Internal seamless branches are not candidates unless a chapter can start or end there.
            if (not prefix and interval.end > 30 * PTS_HZ and interval.start < timeline.duration - 30 * PTS_HZ
                    and not any(0 <= interval.end - mark <= 30 * PTS_HZ
                                or 0 <= mark - interval.start <= 30 * PTS_HZ for mark in timeline.marks)):
                continue
            seen.add(key)
            check_cancel()
            path = bdmv / "STREAM" / (item.clip + ".m2ts")
            try:
                if prefix and clip_file_range(str(bdmv), item.clip, interval.stc)[0] != item.start:
                    continue
                card = _edge_card(str(path), seconds, ocr, cancel, prefix=prefix)
            except (OSError, ValueError, subprocess.SubprocessError, ImportError):
                continue
            if card:
                cards[key] = card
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
                if not head and start < item.start and edge - item.start <= 30 * PTS_HZ and end in timeline.marks:
                    prefix = cards.get((item.stem, item.stc, item.source_in, end - item.start))
                    if prefix:
                        side.append((item.stem, prefix))
                        end = item.start
                break
            card = cards.get(item.stem)
            if (not card or abs(cut - edge) > 30 * PTS_HZ
                    or (head and not trim_logos and card.label.startswith("Distributor logo"))
                    or any(item.start < mark < item.end - 11 * PTS_HZ // 10 for mark in timeline.marks)):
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


async def inspect_extra(path, seconds, streams, ocr, *, still, startup, cancel, sample, initial, decode):
    """Use the prefetched first picture, decoding later positions only when needed."""
    try:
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
            if label := notice_label(lines, card=still or 0 < seconds <= 15):
                return ExtraContent(label, True, _preview_png(image))
            if visible is None:
                visible = image
        # A failed timestamp may contain the only warning. Retry on the next scan.
        if incomplete:
            return ExtraContent()
        if visible is None:
            if any(s.get("codec_type") == "subtitle" for s in streams):
                return ExtraContent()
            audio = sum(s.get("codec_type") == "audio" for s in streams)
            if (still and not audio) or await decode(_black_and_silent, path, audio, cancel):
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
