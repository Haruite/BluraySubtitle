"""Recognize authored HDMV text offline, keeping original caption crops for review."""

from base64 import b64encode
from dataclasses import dataclass, field, replace
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess

from src.core.app_config import application_support_directory
from src.core.i18n import translate_text
from src.core.tool_paths import tool_path
from .scan_cache import current_scan


@dataclass(frozen=True)
class Line:
    text: str
    score: float
    left: int
    top: int
    right: int
    bottom: int
    source: tuple = field(default=(), compare=False, repr=False)
    preview: str = field(default="", compare=False, repr=False)

    def offset(self, x, y, image):
        return replace(self, left=self.left + x, top=self.top + y, right=self.right + x, bottom=self.bottom + y,
                       source=(image, x, y))


def caption_image(source, left, top, right, bottom):
    """Read a rectangle in authored page coordinates, independent of OCR boxes."""
    image, x, y = source
    box = max(0, left - x), max(0, top - y), min(image.width, right - x), min(image.height, bottom - y)
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    crop = image.crop(box)
    if crop.mode == "RGBA":
        from PIL import Image, ImageStat
        # Keep the original ink. Transparent buttons can be intended for
        # either a dark or a light menu background.
        alpha = crop.getchannel("A")
        # Some invisible hotspots only paint two opposite corners to
        # define their bounds. They contain no lettering or thumbnail.
        counts = alpha.histogram()
        if alpha.width * alpha.height - counts[0] <= 2:
            return None
        peak = next(value for value in range(255, 0, -1) if counts[value])
        # ImageStat counts every nonzero mask pixel equally. A broad translucent
        # shadow must not outweigh the opaque lettering when choosing contrast.
        ink = alpha.point(lambda value: 255 if value * 2 >= peak else 0)
        light = ImageStat.Stat(crop.convert("L"), mask=ink).mean[0] >= 128
        backdrop = Image.new("RGB", crop.size, (24, 24, 24) if light else (250, 250, 250))
        backdrop.paste(crop, mask=alpha)
        crop = backdrop
    return crop


def vertical_chapter(button, background, ocr):
    """Read an upright, numbered column printed on a menu background."""
    from PIL import Image
    import numpy as np

    x, y = button["x"], button["y"]
    width, height = button["size"]
    if x + width > background.width or y + height > background.height:
        return None
    crop = background.crop((x, y, x + width, y + height))
    pixels = np.asarray(crop.convert("L"))
    dark = pixels.mean() < 127
    ink = pixels > 110 if dark else pixels < 140
    if not .025 < ink.mean() < .45:
        return None
    active = np.flatnonzero(ink.any(axis=1))
    glyphs = []
    for run in np.split(active, np.flatnonzero(np.diff(active) > 1) + 1):
        start, end = int(run[0]), int(run[-1]) + 1
        if glyphs and end - glyphs[-1][0] <= .85 * width and start - glyphs[-1][1] < .25 * width:
            glyphs[-1] = (glyphs[-1][0], end)
        else:
            glyphs.append((start, end))
    # The number is separated from the first glyph by a larger gap.
    if not 2 <= len(glyphs) <= 32 or glyphs[1][0] - glyphs[0][1] < .45 * width:
        return None
    color = "black" if dark else "white"
    strip = Image.new("RGB", (width * len(glyphs) + 8, width + 5), color)
    for index, (start, end) in enumerate(glyphs):
        tile = crop.crop((0, start, width, end))
        span = ink[start:end].any(axis=0).sum()
        # Long vowel marks and quotation marks change orientation in vertical text.
        if index and tile.height > .45 * width and span < width * .25:
            tile = tile.transpose(Image.Transpose.ROTATE_90)
        elif index and tile.height < .43 * width and span > width * .45:
            square = Image.new("RGB", (width, width), color)
            square.paste(tile, (0, (width - tile.height) // 2))
            tile = square.transpose(Image.Transpose.ROTATE_90)
        strip.paste(tile, (index * width + 4, (strip.height - tile.height) // 2))
    result = ocr.read(strip, single_line=True)
    if len(result) == 1 and any(c.isalpha() for c in result[0].text):
        return result[0].text, result[0].score, _preview_png(crop)
    return "", 0, _preview_png(crop)


def vertical_option(button, page, ocr, *, quoted=False, column_width=0):
    """Read an upright column on an IG panel or a row of tall video labels."""
    from PIL import Image, ImageOps
    import numpy as np

    x, y = button["x"], button["y"]
    w, h = button["size"]
    crop = caption_image(page["source"], x, y, x + w, y + h)
    if crop is None:
        return
    gray = crop.convert("L")
    pixels = np.asarray(gray)
    if column_width:
        # Bright outlined letters on a photographic loop can reach both
        # edges of the key. Use the other columns to exclude ruby text.
        left, right = 0, min(w, column_width)
        ink = pixels[:, :right] >= 185
        rows = np.flatnonzero(ink.sum(axis=1) > 1)
        if not .05 <= ink.mean() <= .5 or len(rows) < h / 3:
            return
    else:
        background = int(np.median(pixels))
        ink = pixels > background + 48 if background < 160 else pixels < background - 72
        rows = np.flatnonzero(ink.sum(axis=1) > 1)
        cols = np.flatnonzero(ink.any(axis=0))
        if not len(rows) or not w / 4 <= len(cols) <= .85 * w:
            return
        left, right = int(cols[0]), int(cols[-1]) + 1
    cell = right - left
    runs = [(int(r[0]), int(r[-1]) + 1) for r in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)]
    if quoted:
        # Vertical corner brackets have facing horizontal bars with
        # their short stems on opposite sides of the column.
        if len(runs) < 3:
            return
        for (start, end), opening in ((runs[0], True), (runs[-1], False)):
            bracket = ink[start:end, left:right]
            if not opening:
                bracket = bracket[::-1, ::-1]
            if (not 2 <= len(bracket) < cell / 2 or bracket.sum(axis=1).max() < .7 * cell
                    or not bracket[-1, cell // 2:].any() or bracket[-1, :cell // 2].any()):
                return
        runs = runs[1:-1]
    # Tightly cropped keys can include the first stroke of the next
    # character exactly one cell below the current one.
    limit = cell - 1 if column_width else cell
    glyphs = []
    for start, end in runs:
        if glyphs and end - glyphs[-1][0] <= limit:
            glyphs[-1] = glyphs[-1][0], end
        else:
            glyphs.append((start, end))
    if not 2 <= len(glyphs) <= 24 or any(b - a > cell * 1.4 for a, b in glyphs):
        return
    pitch = cell + 2 if column_width else cell
    readings = []
    for mode in (("contrast", "binary") if column_width else ("original",)):
        strip = Image.new("L", (pitch * len(glyphs) + 8, pitch + 8), 255)
        for i, (start, end) in enumerate(glyphs):
            mask = ink[start:end]
            if mode == "original":
                tile = ImageOps.autocontrast(gray.crop((left, start, right, end)))
                if background < 160:
                    tile = ImageOps.invert(tile)
            else:
                values = np.where(mask, 0, 255) if mode == "binary" else np.clip(
                    (235.0 - pixels[start:end, :cell]) * 2, 0, 255)
                tile = Image.fromarray(values.astype("uint8"))
            if mask.any(axis=0).sum() < cell / 3 and (not column_width or tile.height > cell / 2):
                tile = tile.transpose(Image.Transpose.ROTATE_90)
            strip.paste(tile, (4 + pitch * i + (pitch - tile.width) // 2, (strip.height - tile.height) // 2))
        result = ocr.read(strip.convert("RGB"), single_line=True)
        if column_width:
            if len(result) != 1 or result[0].score < .94:
                return
            readings.append(result[0])
    if column_width:
        # A pair of horizontal digits can occupy a single vertical cell.
        first, second = readings
        if (first.text == second.text and any(c.isalpha() for c in first.text)
                and len(re.sub(r"[0-9]{2}", "0", first.text)) == len(glyphs)):
            return first.text, min(first.score, second.score), _preview_png(crop)
        return
    if len(result) == 1 and len(result[0].text.strip()) == len(glyphs) and result[0].score >= .92:
        preview = crop.crop((0, max(0, int(rows[0]) - 5), crop.width, int(rows[-1]) + 6))
        return result[0].text.strip(), result[0].score, _preview_png(preview)


def caption_preview(boxes):
    """Crop the input bitmap, including adjacent pieces of a split heading."""
    if not boxes or not boxes[0].source:
        return ""
    crop = caption_image(boxes[0].source, min(b.left for b in boxes) - 4, min(b.top for b in boxes) - 3,
                         max(b.right for b in boxes) + 4, max(b.bottom for b in boxes) + 3)
    if crop is None:
        return ""
    # Nearly transparent navigation hotspots can leave a few levels of
    # rounding noise after compositing, without any readable artwork.
    if all(high - low < 8 for low, high in crop.convert("RGB").getextrema()):
        # A low-opacity label can still be legible to the single-line
        # reader. Only stretch it when the same crop yielded reliable text.
        if not any(b.text.strip() and b.score >= .92 for b in boxes):
            return ""
        from PIL import ImageOps
        gray = crop.convert("L")
        low, high = gray.getextrema()
        if high - low < 2:
            return ""
        crop = ImageOps.autocontrast(gray).convert("RGB")
    return _preview_png(crop)


def option_preview(labels, top, option):
    """Keep the original column heading, thumbnail and only the chosen soundtrack row."""
    end = max(b.bottom for b in labels) + 3
    bands = ((labels[0].top - 3, end), (end, top - 3), (option.top - 3, option.bottom + 3))
    return band_preview([*labels, option], bands)


def band_preview(boxes, bands):
    """Choose contrast for transparent lettering independently of an adjacent opaque banner."""
    from PIL import Image

    source = boxes[-1].source
    if not source:
        return ""
    left = min(b.left for b in boxes) - 4
    right = max(b.right for b in boxes) + 4
    parts = [crop for y, stop in bands if (crop := caption_image(source, left, y, right, stop))]
    if not parts:
        return ""
    image = Image.new("RGB", (parts[0].width, sum(p.height for p in parts)))
    offset = 0
    for part in parts:
        image.paste(part, (0, offset))
        offset += part.height
    return _preview_png(image)


def numbered_preview(heading, title, number):
    """Include the original title and only the selected number in a shared row."""
    from PIL import Image

    def region(line):
        return caption_image(line.source, line.left, line.top, line.right, line.bottom)

    body, index = region(title), region(number)
    if body is None or index is None:
        return caption_preview([number])
    header = region(heading) if heading else None
    width = max(body.width + index.width, header.width if header else 0)
    top = header.height + 4 if header else 0
    image = Image.new("RGB", (width, top + max(body.height, index.height)), body.getpixel((0, 0)))
    if header:
        image.paste(header, ((width - header.width) // 2, 0))
    left = (width - body.width - index.width) // 2
    image.paste(body, (left, top))
    image.paste(index, (left + body.width, top))
    return _preview_png(image)


def _preview_png(crop):
    crop.thumbnail((700, 420 if crop.height >= 3 * crop.width else 160))
    data = BytesIO()
    crop.save(data, format="PNG")
    return b64encode(data.getvalue()).decode("ascii")


def recognition_cache_directory():
    base = os.getenv("LOCALAPPDATA") or os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "BluraySubtitle"


class MenuOCR:
    """Reuse one pair of networks per scan. Only text and coordinates go to the OCR database."""

    def __init__(self, check_canceled=None):
        self.check_canceled = check_canceled
        self.folder = application_support_directory() / "resource/menu-ocr"
        self.enabled = bool(find_spec("PIL") and find_spec("cv2") and (self.folder / "models.json").is_file())
        self.reader = self.db = None

    def __enter__(self):
        if self.enabled:
            try:
                self.version = b"opencv:1:" + (self.folder / "models.json").read_bytes()
                folder = recognition_cache_directory()
                folder.mkdir(parents=True, exist_ok=True)
                self.db = sqlite3.connect(folder / "menu-ocr.sqlite", timeout=1)
                self.db.execute("CREATE TABLE IF NOT EXISTS pages (key BLOB PRIMARY KEY, lines TEXT NOT NULL)")
            except (OSError, sqlite3.Error):
                if self.db:
                    self.db.close()
                self.db = None
        return self

    def __exit__(self, *_):
        self.reader = None
        if self.db:
            self.db.close()

    def background(self, bdmv, item, *, loop=False, delay=0):
        """Read a bounded prefix of a still or verified menu background."""
        from PIL import Image
        from src.core import disc_files
        from src.exports.utils import run_command
        clip = item["ClipInformationFileName"]
        ffmpeg = tool_path("FFMPEG_PATH")
        if (not ffmpeg or len(clip) != 5 or not clip.isascii() or not clip.isdigit()
                or not loop and item["OUTTime"] - item["INTime"] > 2 * 45000):
            return None
        try:
            with disc_files.open_binary(bdmv / "STREAM" / (clip + ".m2ts")) as stream:
                # A loop can start with an animated logo while the cursor
                # is already active. Limit both the prefix and decode time.
                delayed = loop and delay > 0
                packet = stream.read((16 if delayed else 4) * 1024 * 1024)
            offset = min(delay, (item["OUTTime"] - item["INTime"]) / (3 * 45000)) if delayed else 0
            seek = ["-ss", str(offset)] if offset > 0 else []
            frame = run_command([ffmpeg, "-v", "error", "-threads", "2", "-f", "mpegts", "-i", "pipe:0",
                                 *seek, "-map", "0:v:0",
                                 "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"],
                                input=packet, capture_output=True, check=True, timeout=12)
            with Image.open(BytesIO(frame.stdout)) as image:
                background = image.convert("RGB")
            # Captions can be on a separate video plane, outside the IG SubPath.
            if scan := current_scan.get():
                scan.navigation_files.add(clip + ".m2ts")
            return background
        except (OSError, subprocess.SubprocessError):
            return None

    def read(self, image, *, single_line=False):
        if not self.enabled:
            return []
        if self.check_canceled:
            self.check_canceled()
        if self.db:
            prefix = self.version + (b":line" if single_line else b"")
            key = sha256(prefix + str(image.size).encode("ascii") + image.tobytes()).digest()
            try:
                row = self.db.execute("SELECT lines FROM pages WHERE key=?", (key,)).fetchone()
                if row:
                    return [Line(*line, source=(image, 0, 0)) for line in json.loads(row[0])]
            except (sqlite3.Error, ValueError, TypeError):
                self.db.close()
                self.db = None
        try:
            import cv2
            import numpy as np
            from .ocr_engine import MenuReader
            try:
                if self.reader is None:
                    self.reader = MenuReader(self.folder)
                response = self.reader.read(cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR), self.check_canceled,
                                            single_line=single_line)
            except cv2.error as error:
                raise ValueError(str(error)) from error
        except (ImportError, OSError, ValueError) as exc:
            self.enabled = False
            print(translate_text("Menu OCR unavailable. Using graphic labels and navigation only. {error}").format(
                error=exc), flush=True)
            return []
        if self.db:
            try:
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO pages VALUES (?, ?)", (key, json.dumps(response)))
            except sqlite3.Error:
                self.db.close()
                self.db = None
        return [Line(*line, source=(image, 0, 0)) for line in response]


def _banner_heading(band, height, ocr, threshold) -> str | None:
    """Isolate light lettering on a colored strip, even over a horizontal gradient."""
    import cv2
    import numpy as np

    pixels = np.asarray(band)
    colored = (np.ptp(pixels, axis=2) > 20).mean(axis=1) > .55
    rows = np.flatnonzero(colored)
    strips = [run for run in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)
              if height * .022 < len(run) < height * .08]
    if len(strips) != 1 or not strips[0][0] or strips[0][-1] == band.height - 1:
        return None
    top = int(strips[0][0]) + 2
    bottom = int(strips[0][-1]) - 1
    if bottom <= top:
        return None
    light = pixels[top:bottom].min(axis=2).astype(np.float32)
    base = np.median(light, axis=0)
    contrast = (light - base) / np.maximum(255 - base, 10)
    ink = (contrast > .38) & (light > 206) & (base < 210)
    ys = np.flatnonzero(ink.sum(axis=1) > 2)
    xs = np.flatnonzero(ink.any(axis=0))
    if not len(ys) or not len(xs):
        return None
    size = int(ys[-1] - ys[0] + 1)
    if not max(4, height * .016) <= size < len(light) or xs[-1] - xs[0] < size:
        return None

    # A pair of small, diagonally separated ornaments before the line can be
    # misread as its first character. Keep anything touching the lettering.
    gaps = np.flatnonzero(np.diff(xs) > size * .32)
    first = xs[:gaps[0] + 1] if len(gaps) else xs
    if len(first) < len(xs) and first[-1] - first[0] < size:
        symbol = ink[:, first[0]:first[-1] + 1].astype(np.uint8)
        count, _, stats, _ = cv2.connectedComponentsWithStats(symbol)
        if (count == 3 and stats[1, 2] <= stats[2, 0] and stats[1, 1] + stats[1, 3] <= stats[2, 1]
                and stats[1, 4] > stats[2, 4]):
            xs = xs[len(first):]

    # Separate the category, caption and issue number by actual gaps in the
    # ink. Recognition of one long line otherwise tends to omit whole words.
    spans = np.split(xs, np.flatnonzero(np.diff(xs) > size * .9) + 1)
    parts = []
    for span in spans:
        lines = []
        # A little more space helps with fine strokes. Retry uncertain words
        # with a tighter margin so the strip edges do not get read as text.
        for pad in (round(size * .375), round(size * .2)):
            box = (int(span[0]) - pad, top + int(ys[0]) - pad,
                   int(span[-1]) + 1 + pad, top + int(ys[-1]) + 1 + pad)
            lines.extend(ocr.read(band.crop(box), single_line=True))
            if lines and lines[0].score >= max(.97, threshold / 100):
                break
        best = max(lines, key=lambda line: line.score, default=None)
        if not best or best.score * 100 < threshold:
            return ""
        parts.append(best.text.strip())
    title = " ".join(parts)
    return title if 2 <= len(title) <= 64 and any(c.isalpha() for c in title) else ""


def gallery_heading(source, ocr, threshold):
    """Read a single heading above the artwork, ignoring page counters and body text."""
    if not ocr.enabled:
        return ""
    from PIL import Image
    from .menu_text import text_rows
    try:
        with Image.open(source) as image:
            width, height = image.size
            band = image.crop((0, 0, width, round(height * .13))).convert("RGB")
        # Only fall back if no title strip was found. A low-confidence word
        # must not turn the rest of a multi-part heading into a partial name.
        title = _banner_heading(band, height, ocr, threshold)
        if title is not None:
            return title
        rows = list(text_rows(line for line in ocr.read(band) if any(c.isalpha() for c in line.text)))
        if len(rows) == 1:
            row = rows[0]
            title = " ".join(line.text.strip() for line in row)
            if (2 <= len(title) <= 64 and all(line.score * 100 >= threshold and
                    line.bottom - line.top >= height * .022 and line.bottom < band.height for line in row)
                    and all(0 <= b.left - a.right <= (a.bottom - a.top) * 3 for a, b in zip(row, row[1:]))):
                return title
    except (ImportError, OSError, ValueError):
        pass
    return ""


def _thumbnail(image):
    """Locate a picture or its outline above a separate caption."""
    mask = image.getchannel("A").point(lambda v: 255 if v >= 128 else 0)
    rows = mask.getprojection()[1]
    if 1 not in rows:
        return
    top = rows.index(1)
    if 0 not in rows[top:]:
        return
    end = rows.index(0, top)
    if end - top < image.height / 3 or 1 not in rows[end:]:
        return
    band = mask.crop((0, top, image.width, end))
    bounds = band.getbbox()
    tile = band.crop(bounds)
    if tile.width <= tile.height:
        return
    fill = tile.histogram()[255] / (tile.width * tile.height)
    if fill > .9:
        return end, None
    # Some discs put the stills in the video and draw only their selection frames in IG.
    if fill < .2 and tile.height >= 64:
        w, h = tile.size
        edges = ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h))
        if all(tile.crop(box).histogram()[255] >= .8 * max(box[2] - box[0], box[3] - box[1]) for box in edges):
            return end, (bounds[0], top, bounds[2], end)


def track_button_page(button, page, ocr):
    """Read the selected member of a stack in the original page coordinate system."""
    if "alternate_image" not in button:
        return page
    from PIL import Image

    palette, (width, height, data) = button["alternate_image"]
    bitmap = Image.frombytes("P", (width, height), data)
    bitmap.putpalette(palette, rawmode="RGBA")
    x, y = button["x"], button["y"]
    source = bitmap.convert("RGBA"), x, y
    image = caption_image(source, x, y, x + width, y + height)
    lines = [line.offset(x, y, source[0]) for line in ocr.read(image)] if image is not None and ocr else []
    return dict(page, source=source, lines=lines)


def _mixed_caption(line, ocr):
    """Check a short Latin suffix independently when two scripts share a baseline."""
    text = line.text
    start = next((i for i, c in enumerate(text) if c.isascii() and c.isupper()), 0)
    if start < 2 or len(text) - start < 2 or any(c.isascii() for c in text[:start]):
        return line
    import cv2
    import numpy as np
    from .menu_text import _read_strip

    crop = caption_image(line.source, line.left, line.top, line.right, line.bottom)
    if crop is None:
        return line
    _, mask = cv2.threshold(np.asarray(crop.convert("L")), 0, 255, cv2.THRESH_OTSU)
    ink = mask > 0 if mask.mean() < 128 else mask == 0
    cols = np.flatnonzero(ink.any(axis=0))
    gaps = np.flatnonzero(np.diff(cols) > 1)
    if len(gaps) != len(text) - 1:
        return line
    # Require one isolated glyph per recognized character and a visible
    # gap before the Latin run. Never substitute a lookalike from a list.
    i = gaps[start - 1]
    gap = int(cols[i + 1] - cols[i])
    if gap < max(4, crop.height / 8):
        return line
    tail = replace(line, left=line.left + int(cols[i + 1]))
    readings = [_read_strip(ocr, [tail], pad, pad) for pad in (gap // 4, gap // 2)]
    if (not all(t and t.score >= .92 and t.text[:2].isascii() and t.text[:2].isalpha()
                and t.text[:2].isupper() for t in readings)
            or readings[0].text != readings[1].text or len(readings[0].text) != len(text) - start
            or readings[0].text[0] != text[start] or readings[0].text[2:] != text[start + 2:]):
        return line
    head = replace(line, right=line.left + int(cols[i]) + 1)
    prefix = _read_strip(ocr, [head], gap // 2, gap // 2)
    if not prefix or prefix.text != text[:start]:
        return line
    return replace(line, text=prefix.text + readings[0].text,
                   score=min(max(line.score, prefix.score), *(t.score for t in readings)))


def _slanted_rows(page, image, alpha, ocr):
    """Align parallel menu strips on a shared column of cursor buttons."""
    controls = [b for g in page["bogs"] for b in g["buttons"] if b["commands"] and b.get("size")]
    if len(controls) < 2 or any(w > h for w, h in (b["size"] for b in controls)):
        return []
    centers = {b["x"] + b["size"][0] // 2 for b in controls}
    if len(centers) != 1:
        return []
    import cv2
    import numpy as np
    from PIL import Image

    _, x, y = page["source"]
    anchor = centers.pop() - x
    mask = np.uint8(np.asarray(alpha) >= 64)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    angles = []
    for shape in contours:
        left, _, width, _ = cv2.boundingRect(shape)
        if left <= anchor < left + width and width >= image.width / 5:
            _, sides, angle = cv2.minAreaRect(shape)
            if max(sides) >= 4 * min(sides):
                angles.append((angle + 45) % 90 - 45)
    if len(angles) < len(controls) or max(angles) - min(angles) > 1:
        return []
    angle = float(np.median(angles))
    if not 5 <= abs(angle) <= 25:
        return []
    # Keep every cursor center fixed. Only the text adjacent to this
    # column has a reliable mapping back to authored button coordinates.
    slope = np.tan(np.deg2rad(angle))
    matrix = np.float32([[1, 0, 0], [-slope, 1, slope * anchor]])
    aligned = Image.fromarray(cv2.warpAffine(np.asarray(image), matrix, image.size, borderValue=(90, 90, 90)))
    lines = [t.offset(x, y, aligned) for t in ocr.read(aligned)]
    matched = []
    for button in controls:
        w, h = button["size"]
        left, top = button["x"], button["y"]
        row = [t for t in lines if top <= (t.top + t.bottom) / 2 < top + h
               and min(abs(left - t.right), abs(left + w - t.left)) <= w and t.score >= .7]
        if len(row) == 1:
            matched.append((button, _mixed_caption(row[0], ocr)))
    if len(matched) < 2 or len(matched) * 2 < len(controls) or len({t for _, t in matched}) != len(matched):
        return []
    for button, line in matched:
        button["cursor_label"] = line
    return [t for _, t in matched]


def _inset_cards(buttons):
    """Inactive pictures in one overlap group can differ by a one-pixel border."""
    if len(buttons) < 3 or not all(b.get("size") and not b["commands"] for b in buttons):
        return False
    edges = [(b["x"], b["y"], b["x"] + b["size"][0], b["y"] + b["size"][1]) for b in buttons]
    return all(max(side) - min(side) <= 1 for side in zip(*edges))


def page_lines(page, pictures, palettes, ocr, size, *, state="normal"):
    """A heading can straddle several buttons. Preserve the authored page coordinates."""
    if find_spec("PIL") is None:
        return []
    from PIL import Image, ImageChops

    palette = palettes.get(page["palette"])
    if not palette:
        return []
    canvas = None
    seen = set()
    for bog in page["bogs"]:
        buttons = bog["buttons"]
        # A scene selector can swap an entire stack of thumbnails in one
        # position. Keep the alternatives until the chapter jumps are known.
        if (ocr.enabled and len(buttons) >= 2
                and (len({(b["x"], b["y"], b.get("size")) for b in buttons}) == 1 or _inset_cards(buttons))):
            # A static status overlay can hide the actual program name.
            # Several actionable layers may instead select distinct tracks
            # at the same position. Keep their original order for track OCR.
            actions = sum(bool(b["commands"]) for b in buttons)
            if actions <= 1:
                buttons = sorted(buttons, key=lambda b: b["id"] != bog.get("enabled"))
            if len(buttons) >= 3 and not actions:
                cards = [pictures.get(b["states"]["normal"]["start"]) for b in buttons]
                if all(cards):
                    page.setdefault("cards", []).append((palette, {b["id"]: obj for b, obj in zip(buttons, cards)}))
        elif (ocr.enabled and len(buttons) >= 2 and all(b.get("size") and not b["commands"] for b in buttons)
              and len({(b["y"], b["size"][1]) for b in buttons}) == 1
              and max(b["x"] for b in buttons) < min(b["x"] + b["size"][0] for b in buttons)
              and any(b["id"] == bog.get("enabled") for b in buttons)):
            # An overlapping group can switch between titles of different
            # widths. Only the enabled graphic is visible on this page.
            buttons = [b for b in buttons if b["id"] == bog.get("enabled")]
        for button in buttons:
            obj = pictures.get(button["states"][state]["start"])
            if not obj:
                continue
            width, height, data = obj
            # Keep the original layer until playback commands identify the stream.
            if len(buttons) > 1 and button["commands"]:
                button["alternate_image"] = palette, obj
            pos = button["x"], button["y"]
            rect = (*pos, width, height)
            if rect in seen:
                continue
            seen.add(rect)
            if canvas is None:
                canvas = Image.new("RGBA", size)
            bitmap = Image.frombytes("P", (width, height), data)
            bitmap.putpalette(palette, rawmode="RGBA")
            normal = bitmap.convert("RGBA")
            canvas.alpha_composite(normal, pos)
            if ocr.enabled and button["commands"] and (thumbnail := _thumbnail(normal)):
                end, frame = thumbnail
                button["caption_top"] = pos[1] + end
                if frame:
                    button["frame"] = frame
            # A button can paint part of the shared header as well as its
            # own caption. A text-only color change isolates the actual label.
            focus = pictures.get(button["states"]["selected"]["start"])
            if focus and focus is not obj and focus[:2] == obj[:2] and button["commands"]:
                active = Image.frombytes("P", (width, height), focus[2])
                active.putpalette(palette, rawmode="RGBA")
                delta = ImageChops.difference(normal.convert("RGB"), active.convert("RGB"))
                bounds = delta.convert("L").point(lambda v: 255 if v > 32 else 0).getbbox()
                if bounds:
                    left, top, right, bottom = bounds
                    if 8 <= bottom - top < height * .75 and right - left > bottom - top:
                        button["ink"] = left + pos[0], top + pos[1], right + pos[0], bottom + pos[1]
    if canvas is None or not (box := canvas.getbbox()):
        return []
    crop = canvas.crop(box)
    page["source"] = (crop, *box[:2])
    if not ocr.enabled:
        return []
    image = Image.new("RGB", crop.size, (90, 90, 90))
    alpha = crop.getchannel("A")
    image.paste(crop, mask=alpha)
    # Opaque lettering can match the neutral OCR backdrop. A faint focus
    # overlay must still defer to the underlying menu video.
    if alpha.getextrema()[1] >= 128 and all(high - low < 8 for low, high in image.getextrema()):
        contrast = caption_image(page["source"], *box)
        if contrast is not None:
            image = contrast
    from .menu_text import printed_episode_line
    lines = [printed_episode_line(line.offset(*box[:2], crop)) for line in ocr.read(image)]
    return lines if lines or not ocr.enabled else _slanted_rows(page, image, alpha, ocr)
