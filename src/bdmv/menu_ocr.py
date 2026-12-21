"""Recognize authored HDMV text offline, keeping original caption crops for review."""

from base64 import b64encode
from dataclasses import dataclass, field, replace
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess

from src.core.app_config import application_support_directory
from src.core.i18n import translate_text
from src.core.tool_paths import tool_path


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
        if not alpha.getbbox():
            return None
        light = ImageStat.Stat(crop.convert("L"), mask=alpha).mean[0] >= 128
        backdrop = Image.new("RGB", crop.size, (24, 24, 24) if light else (250, 250, 250))
        backdrop.paste(crop, mask=alpha)
        crop = backdrop
    return crop


def caption_preview(boxes):
    """Crop the input bitmap, including adjacent pieces of a split heading."""
    if not boxes or not boxes[0].source:
        return ""
    crop = caption_image(boxes[0].source, min(b.left for b in boxes) - 4, min(b.top for b in boxes) - 3,
                         max(b.right for b in boxes) + 4, max(b.bottom for b in boxes) + 3)
    if crop is None:
        return ""
    if all(low == high for low, high in crop.convert("RGB").getextrema()):
        return ""
    crop.thumbnail((700, 160))
    data = BytesIO()
    crop.save(data, format="PNG")
    return b64encode(data.getvalue()).decode("ascii")


class MenuOCR:
    """Reuse one pair of networks per scan. Only text and coordinates go to disk."""

    def __init__(self, check_canceled=None):
        self.check_canceled = check_canceled
        self.folder = application_support_directory() / "resource/menu-ocr"
        self.enabled = bool(find_spec("PIL") and find_spec("cv2") and (self.folder / "models.json").is_file())
        self.reader = self.db = None

    def __enter__(self):
        if self.enabled:
            cache = Path(os.getenv("LOCALAPPDATA") or os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
            try:
                self.version = b"opencv:1:" + (self.folder / "models.json").read_bytes()
                folder = cache / "BluraySubtitle"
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

    def background(self, bdmv, item):
        """Inspect a short menu still, including an ISO member, without copying a movie."""
        from PIL import Image
        from src.core import disc_files
        from src.exports.utils import run_command
        clip = item["ClipInformationFileName"]
        ffmpeg = tool_path("FFMPEG_PATH")
        if (not ffmpeg or len(clip) != 5 or not clip.isascii() or not clip.isdigit()
                or item["OUTTime"] - item["INTime"] > 2 * 45000):
            return None
        try:
            with disc_files.open_binary(bdmv / "STREAM" / (clip + ".m2ts")) as stream:
                packet = stream.read(4 * 1024 * 1024)
            frame = run_command([ffmpeg, "-v", "error", "-f", "mpegts", "-i", "pipe:0", "-map", "0:v:0",
                                 "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"],
                                input=packet, capture_output=True, check=True, timeout=12)
            with Image.open(BytesIO(frame.stdout)) as image:
                return image.convert("RGB")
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


def page_lines(page, pictures, palettes, ocr, size):
    """A heading can straddle several buttons. Preserve the authored page coordinates."""
    if find_spec("PIL") is None:
        return []
    from PIL import Image

    palette = palettes.get(page["palette"])
    if not palette:
        return []
    canvas = None
    seen = set()
    for bog in page["bogs"]:
        for button in bog["buttons"]:
            obj = pictures.get(button["states"]["normal"]["start"])
            if not obj:
                continue
            width, height, data = obj
            pos = button["x"], button["y"]
            rect = (*pos, width, height)
            if rect in seen:
                continue
            seen.add(rect)
            if canvas is None:
                canvas = Image.new("RGBA", size)
            bitmap = Image.frombytes("P", (width, height), data)
            bitmap.putpalette(palette, rawmode="RGBA")
            canvas.alpha_composite(bitmap.convert("RGBA"), pos)
    if canvas is None or not (box := canvas.getbbox()):
        return []
    crop = canvas.crop(box)
    page["source"] = (crop, *box[:2])
    if not ocr.enabled:
        return []
    image = Image.new("RGB", crop.size, (90, 90, 90))
    image.paste(crop, mask=crop.getchannel("A"))
    return [line.offset(*box[:2], crop) for line in ocr.read(image)]
