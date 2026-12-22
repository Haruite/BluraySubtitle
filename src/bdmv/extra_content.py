"""Conservative content hints for short, otherwise anonymous Blu-ray extras."""

from dataclasses import dataclass
from io import BytesIO
import re
import subprocess
from unicodedata import normalize

from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.tool_paths import tool_path
from src.exports.utils import run_command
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


def notice_label(lines):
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


def inspect_extra(path, seconds, streams, ocr, *, still=False, startup=False, cancel=None, sample=None):
    """Probe only bounded sources. Leave the existing selection intact on any uncertainty."""
    videos = [s for s in streams if s.get("codec_type") == "video"]
    if len(videos) != 1 or not tool_path("FFMPEG_PATH"):
        return ExtraContent()
    try:
        if disc_files.getsize(path) > 192 * 1024 * 1024:
            return ExtraContent()
        # Rights cards and logos can share a clip even when the startup route is unknown.
        fractions = (.12, .4, .72) if startup else (.4, .12, .72)
        if sample:
            fractions = (None, *fractions)
        if still or seconds < 10 or not ocr.enabled:
            fractions = fractions[:1]
        visible = None
        incomplete = False
        for fraction in fractions:
            if fraction is None:
                from PIL import Image
                image = Image.frombytes("RGB", (768, 432), sample)
            else:
                try:
                    image = _frame(path, 0 if still else seconds, cancel, fraction)
                except (OSError, ValueError, subprocess.SubprocessError):
                    incomplete = True
                    continue
            if max(hi for _, hi in image.getextrema()) <= 12:
                continue
            lines = ocr.read(image)
            if label := notice_label(lines):
                return ExtraContent(label, True, _preview_png(image))
            if visible is None:
                visible = image
        if visible is None:
            if incomplete:
                return ExtraContent()
            audio = sum(s.get("codec_type") == "audio" for s in streams)
            if (still and not audio) or _black_and_silent(path, audio, cancel):
                return ExtraContent("Black screen", True)
            return ExtraContent()
        if still and (line := _still_heading(lines, *visible.size)):
            return ExtraContent("Still image", False, caption_preview([line]), line.text.strip(), line.score)
        return ExtraContent(preview=_preview_png(visible))
    except (OSError, ValueError, subprocess.SubprocessError, ImportError):
        return ExtraContent()


def extra_content(paths, seconds, streams, ocr, *, still=False, startup=False, durations=None, cancel=None,
                  cache=None, sample=None):
    """Keep galleries intact. A startup reel can combine logos and warnings."""
    if not paths or not (still or sample or 0 < seconds <= 75):
        return ExtraContent()
    fallback = ExtraContent("First play", True) if startup else ExtraContent()
    if len(paths) > 1 and (not startup or len(paths) > 4):
        return fallback
    durations = durations or {}
    for path in sorted(paths, key=lambda p: -durations.get(p, 0)):
        duration = durations.get(path, seconds)
        key = (path, still, duration, startup)
        if cache is not None and key in cache:
            content = cache[key]
        else:
            content = inspect_extra(path, duration, streams(path), ocr, still=still, startup=startup,
                                    cancel=cancel, sample=sample)
            if cache is not None:
                cache[key] = content
        if len(paths) == 1 and (not startup or content.omit):
            return content
        if content.omit and content.label != "Black screen":
            return content
        if content.preview and not fallback.preview:
            fallback = ExtraContent(fallback.label, fallback.omit, content.preview)
    return fallback
