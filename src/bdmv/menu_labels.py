"""Recognize a small vocabulary of printed HDMV button labels without an OCR service."""

from functools import lru_cache

import numpy as np
from PIL import Image, ImageFont

from .menu_text import read_badge_caption


def _silhouette(mask):
    rows = np.flatnonzero(mask.any(axis=1))
    cols = np.flatnonzero(mask.any(axis=0))
    if len(rows) < 9 or len(cols) < 12:
        return None
    area = mask[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    image = Image.fromarray(area.astype(np.uint8) * 255)
    reduced = image.resize((64, 24), Image.Resampling.BOX)
    return image.width / image.height, np.asarray(reduced, dtype=np.float32) / 255


@lru_cache(maxsize=48)
def _template(word, stroke):
    # Compare words with a locally rendered reference at several stroke weights.
    font = ImageFont.load_default(size=48)
    glyphs = font.getmask(word, mode="L", stroke_width=stroke)
    return _silhouette(np.asarray(glyphs).reshape(glyphs.size[::-1]) == 255)


def _error(shape, word):
    if not shape:
        return 1.0
    aspect, pixels = shape
    # Normalize the error by ink coverage so sparse backgrounds cannot look like text.
    score = 1.0
    for stroke in (2, 3, 1, 0):
        expected, template = _template(word, stroke)
        if 0.78 <= aspect / expected <= 1.25:
            score = min(score, float(np.sum(abs(pixels - template)) / (pixels.sum() + template.sum())))
    return score


def _words(mask):
    columns = np.flatnonzero(mask.any(axis=0))
    if not len(columns):
        return
    gaps = np.flatnonzero(np.diff(columns) > max(4, min(10, round(mask.shape[0] * 0.3)))) + 1
    for part in np.split(columns, gaps):
        if len(part) < 12:
            continue
        word = mask[:, part[0]:part[-1] + 1]
        rows = np.flatnonzero(word.any(axis=1))
        if len(rows) >= 9:
            yield word[rows[0]:rows[-1] + 1]


def button_caption(pixels, width, height):
    """Match individual words and the central text of an episode-number badge."""
    bitmap = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width)
    # Antialiasing creates many rare colors. The printed text uses a solid palette entry.
    colors = np.bincount(bitmap.ravel(), minlength=256)
    text = ""
    for index in np.argsort(colors)[-6:][::-1]:
        if colors[index] < 48:
            break
        ink = bitmap == index
        if not text:
            text, label = read_badge_caption(ink)
            if label:
                return text, label
        clean = False
        for word in _words(ink):
            h, w = word.shape
            if 0.9 <= w / h <= 1.1 and h >= 28:
                # A circular episode badge can enclose OVA in place of a number.
                center = word[round(h * .27):round(h * .73), round(w * .1):round(w * .9)]
                if _error(_silhouette(center), "OVA") < 0.22:
                    return text, "OVA"
            if text:
                # The lettering inside the badge can use another palette entry.
                break
            shape = _silhouette(word)
            if clean:
                opening = _error(shape, "Opening")
                ending = min(_error(shape, "Closing"), _error(shape, "Ending"))
                if min(opening, ending) < 0.27 and abs(opening - ending) > 0.04:
                    return "", "Clean opening" if opening < ending else "Clean ending"
            clean = any(_error(shape, key) < 0.27 for key in ("Clean", "Textless", "Creditless"))
            for token, label in (("OVA", "OVA"), ("NCOP", "Clean opening"), ("NCED", "Clean ending")):
                if _error(shape, token) < 0.18:
                    return "", label
    return text, ""
