"""Read short, horizontal bitmap captions printed in HDMV interactive graphics."""

from dataclasses import replace
from functools import lru_cache
import json
import re
from unicodedata import category, normalize, numeric

import numpy as np

from src.core.app_config import application_support_directory
from .menu_ocr import Line, caption_image, caption_preview


def _features(mask):
    """Measure ink coverage in a fixed grid and preserve the aspect ratio."""
    from PIL import Image

    rows = np.flatnonzero((mask >= 51).any(axis=1))
    cols = np.flatnonzero((mask >= 51).any(axis=0))
    if not len(rows) or not len(cols):
        return None
    crop = mask[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    reduced = Image.fromarray(crop).resize((10, 10), Image.Resampling.BILINEAR)
    grid = np.asarray(reduced, dtype=np.float32).flatten() / 255
    return np.r_[grid, min(4, crop.shape[1] / crop.shape[0])].astype(np.float32)


@lru_cache(maxsize=1)
def _vocabulary():
    path = application_support_directory() / "resource" / "menu-glyphs.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=1)
def _alphabet():
    # Glyphs include a few joined letter pairs where there is no blank pixel column.
    data = _vocabulary()
    if not data:
        return (), None
    chars, samples = [], []
    for char, examples in data["glyphs"].items():
        for example in examples:
            chars.append(char)
            samples.append(bytes.fromhex(example))
    # A sample stores the width/height ratio in 1/48 units, then 100 two-bit coverage values.
    packed = np.frombuffer(b"".join(samples), dtype=np.uint8).reshape(-1, 26)
    grid = (packed[:, 1:, None] >> np.array([6, 4, 2, 0], dtype=np.uint8)) & 3
    features = np.column_stack((grid.reshape(len(chars), -1) / 3, packed[:, 0] / 48))
    return chars, features.astype(np.float32)


def _line_text(mask):
    ink = mask >= 51
    columns = np.flatnonzero(ink.any(axis=0))
    if not len(columns):
        return ""
    spans = np.split(columns, np.flatnonzero(np.diff(columns) > 1) + 1)
    if len(spans) > 96:
        return ""
    rows = np.flatnonzero(ink.any(axis=1))
    height = rows[-1] - rows[0] + 1
    if height < 9:
        return ""
    chars, samples = _alphabet()
    if not chars:
        return ""
    text = ""
    i = 0
    while i < len(spans):
        left = spans[i][0]
        best = None
        # Disconnected strokes can occupy two runs, particularly in kana.
        for j in range(i, min(i + 2, len(spans))):
            right = spans[j][-1] + 1
            if j > i and (right - left > 1.15 * height or spans[j][0] - spans[i][-1] > 4):
                break
            shape = _features(mask[:, left:right])
            if shape is None:
                continue
            errors = np.mean((samples - shape) ** 2, axis=1)
            nearest = errors.argmin()
            if errors[nearest] > 0.024 or not 0.8 <= samples[nearest, -1] / shape[-1] <= 1.25:
                continue
            # Thin vertical strokes (I and l) can differ only in aspect ratio.
            close = np.flatnonzero(errors <= errors[nearest] + 0.002)
            if any(chars[k] != chars[nearest] for k in close):
                same_ratio = close[np.rint(samples[close, -1] * 48) == round(shape[-1] * 48)]
                if {chars[k] for k in same_ratio} != {chars[nearest]}:
                    continue
            candidate = errors[nearest], chars[nearest], j + 1
            if best is None or candidate[0] < best[0]:
                best = candidate
        if best is None:
            # Keep reading for an independent category such as a clean opening.
            text += "\ufffd"
            i += 1
            continue
        if (text and (text[-1].isalnum() or text[-1] in ",.!?") and best[1].isalnum()
                and (text[-1].isascii() or best[1].isascii())
                and left - spans[i - 1][-1] - 1 >= max(8, height * 0.26)):
            text += " "
        text += best[1]
        i = best[2]
    return text


def _caption(bands):
    lines = [_line_text(band) for band in bands]
    text = " ".join(lines) if all(line and "\ufffd" not in line for line in lines) else ""
    if (len(text) < 2 or not any(char.isalpha() for char in text)
            or text.casefold() in {"play", "play all", "episodes", "chapters", "main menu",
                                   "bonus", "special features", "extras"}):
        text = ""
    return text, content_label(lines)


def content_label(lines):
    labels = _vocabulary().get("labels", {})
    categories = set()
    for line in lines:
        compact = "".join(line.split()).replace(chr(0x30fb), "")
        for token, category in labels.items():
            if token.isascii() and len(token) <= 3:
                if "\ufffd" not in line and compact.endswith(token):
                    categories.add(category)
            elif token.casefold() in compact.casefold():
                categories.add(category)
    return categories.pop() if len(categories) == 1 else ""


def _control(text):
    return (not any(c.isalpha() for c in text)
            or text.replace(" ", "").casefold().endswith("playall")
            or text.casefold() in ("trailer", "avant", "next", "playback", "play movie")
            or any(text.casefold() == word.casefold() for word in _vocabulary().get("controls", ())))


def text_rows(lines):
    """Group nearby boxes on one baseline without mixing rows of chapter buttons."""
    rows = []
    for line in sorted(lines, key=lambda b: b.top + b.bottom):
        mid = (line.top + line.bottom) / 2
        if not rows or not rows[-1][0].top <= mid <= rows[-1][0].bottom:
            rows.append([])
        rows[-1].append(line)
    for row in rows:
        yield sorted(row, key=lambda b: b.left)


def credit_controls(lines):
    pattern = _vocabulary().get("credits")
    if not pattern:
        return
    for row in text_rows([b for b in lines if b.score >= .85]):
        text = normalize("NFKC", "".join("".join(b.text.split()) for b in row)).upper()
        if match := re.search(pattern, text):
            yield int(match[1]), row


def _episode_number(text):
    if "." in text:
        # A fractional recap has its own title but cannot identify a numbered NC switch.
        return 0
    if text.isdecimal():
        return int(text)
    total = digit = 0
    for char in text:
        value = int(numeric(char))
        if value < 10:
            digit = digit * 10 + value
        else:
            total += (digit or 1) * value
            digit = 0
    return total + digit


def _unquote(text):
    if len(text) > 2 and ord(text[0]) in (0x300c, 0x300e) and ord(text[-1]) in (0x300d, 0x300f):
        return text[1:-1].strip()
    return text


def _punctuation(text):
    # Only allow punctuation in a title slot. Arrows, digits and standalone
    # quotes elsewhere on the menu are frequently navigation controls.
    return bool(text.strip()) and all(c.isspace() or category(c) in ("Po", "Pd") for c in text)


def _short_caption(ocr, image, ink):
    """Recheck a compact caption that the full-page detector missed."""
    from PIL import ImageOps

    image = ImageOps.autocontrast(image)
    result = ocr.read(image, single_line=True)
    if not result:
        return "", 0
    raw = result[0].text.strip()
    text = _unquote(raw)
    if not _punctuation(text):
        return "", 0
    if text == raw:
        return text, result[0].score

    # Quotes may be taller than the title itself. Split at the outer two
    # gaps and require the isolated punctuation to agree with the whole line.
    cols = np.flatnonzero(ink.any(axis=0))
    gaps = np.flatnonzero(np.diff(cols) > 1)
    if len(gaps) < 2:
        return "", 0
    left, right = ((int(cols[i]) + int(cols[i + 1]) + 1) // 2 for i in (gaps[0], gaps[-1]))
    inner = ocr.read(image.crop((left, 0, right, image.height)), single_line=True)
    if not inner or normalize("NFKC", inner[0].text.strip()) != normalize("NFKC", text):
        return "", 0
    return text, inner[0].score


def chapter_banner(page, bounds, ocr):
    """Return the original heading strip even if the detector found no title boxes."""
    source = page["source"]
    left, top, right, bottom = bounds
    image, x, y = source
    left, top = max(left, x), max(top, y)
    right, bottom = min(right, x + image.width), min(bottom, y + image.height)
    if bottom - top < 10 or right <= left:
        return None
    lines = [b for b in page.get("lines", ()) if top <= (b.top + b.bottom) / 2 < bottom
             and left <= (b.left + b.right) / 2 < right]
    pattern = _vocabulary().get("episode")
    numbers = [(b, m) for b in lines if pattern and b.score >= .75
               and (m := re.fullmatch(pattern, normalize("NFKC", b.text), re.I)) and not m[3]]
    if len(numbers) > 1:
        return None
    text, number, confidence, label = "", 0, 0, ""
    if numbers:
        line, match = numbers[0]
        number = _episode_number(match[1] or match[2])
        label = line.text.strip()
        center = (line.left + line.right) // 2
        # A centered ordinal above the chapter controls can have a second
        # line on a plain background. Locate the ink independently of OCR.
        if abs(center - (left + right) // 2) < (right - left) // 6 and bottom - line.bottom >= 10:
            strip = caption_image(source, left, line.bottom, right, bottom)
            if strip is not None:
                gray = np.asarray(strip.convert("L"), dtype=np.int16)
                background = int(np.bincount(gray.ravel()).argmax())
                ink = np.abs(gray - background) > 32
                rows, cols = np.nonzero(ink)
                if len(cols) and ink.mean() < .35:
                    x0, x1 = int(cols.min()), int(cols.max()) + 1
                    y0, y1 = int(rows.min()), int(rows.max()) + 1
                    if left + x0 <= center <= left + x1 and x1 - x0 <= 12 * (y1 - y0):
                        if ocr and ocr.enabled:
                            text, confidence = _short_caption(
                                ocr, strip.crop((x0, y0, x1, y1)), ink[y0:y1, x0:x1])
                        left, right = min(line.left, left + x0), max(line.right, left + x1)
                        top, bottom = line.top, line.bottom + y1
    region = Line(text, confidence, left, top, right, bottom, source)
    preview = caption_preview([region])
    if preview:
        return replace(region, preview=preview), number, text, confidence, label


def episode_headings(lines, *, in_button=False):
    """Find a numbered heading and its title even when split across multiple objects."""
    pattern = _vocabulary().get("episode")
    if not pattern:
        return
    for row in text_rows(lines):
        numbers = [b for b in row if re.fullmatch(pattern, normalize("NFKC", b.text), re.I)]
        for i, line in enumerate(row):
            if line.score < .75:
                continue
            if match := re.fullmatch(_vocabulary()["quoted_episode"], line.text):
                if not _control(match[2]) or _punctuation(match[2]):
                    label = line.text[:match.start(2) - 1].strip() if match[1] else ""
                    heading = replace(line, preview=caption_preview([line]))
                    yield heading, _episode_number(match[1]), match[2], line.score, label
                continue
            # A stylized episode number may be missing between its two printed
            # delimiters. Keep the caption, but never infer a number for NC routing.
            if (i + 2 < len(row) and line.text + row[i + 1].text == _vocabulary()["episode_frame"]
                    and row[i + 1].left - line.right <= 72 and row[i + 2].left - row[i + 1].right <= 48
                    and not _control(row[i + 2].text)):
                boxes = row[i:i + 3]
                heading = replace(line, preview=caption_preview(boxes))
                yield heading, 0, row[i + 2].text.strip(), min(b.score for b in boxes), ""
                continue
            for stop in range(i + 1, min(len(row), i + 3) + 1):
                boxes = row[i:stop]
                if any(b.left - a.right > 36 for a, b in zip(boxes, boxes[1:])):
                    break
                # Prefer the original spelling. Compatibility folding turns an ellipsis into three dots.
                raw = "".join(b.text for b in boxes)
                match = re.match(pattern, raw, re.I) or re.match(pattern, normalize("NFKC", raw), re.I)
                if not match:
                    continue
                # Keep the printed ordinal independently of the integer used for NC matching.
                label = raw[:match.start(3)].strip()
                text = match[3].strip()
                title_start = 0
                overlap = False
                if not text and (i and row[i - 1] in numbers or stop < len(row) and row[stop] in numbers):
                    # A horizontal list of numbered bonus clips has no per-clip captions.
                    break
                opening, closing = chr(0x300c) + chr(0x300e), chr(0x300d) + chr(0x300f)
                if stop < len(row) and row[stop].left - boxes[-1].right <= 96:
                    if not text or text in opening:
                        title_start = len(boxes)
                        boxes.append(row[stop])
                        text += row[stop].text.strip()
                    elif text[0] in opening and not any(c in closing for c in text):
                        if row[stop].text.strip() in closing:
                            text += row[stop].text.strip()
                        else:
                            # The rest of a split title may be unreadable.
                            overlap = row[stop].left < boxes[-1].right
                            boxes.append(row[stop])
                            text += row[stop].text.strip()
                if not text:
                    # A centered title often sits below a separate episode number.
                    below = [b for b in lines if -12 <= b.top - line.bottom <= 22
                             and b.left <= (line.left + line.right) / 2 <= b.right]
                    if (len(below) == 1 and below[0].text
                            and (in_button or _punctuation(below[0].text) or match[1] and not match[1].isdecimal()
                                 or ord(below[0].text[0]) in (0x300c, 0x300e))):
                        title_start = len(boxes)
                        boxes.extend(below)
                        text = below[0].text.strip()
                text = _unquote(text)
                if not any(c in closing for c in text):
                    text = text.lstrip(opening)
                if not any(c in opening for c in text):
                    text = text.rstrip(closing)
                if ((_control(text) and not _punctuation(text)) or re.search(pattern, normalize("NFKC", text), re.I)
                        or _vocabulary()["credit_word"] in text
                        or re.fullmatch(r"[A-D][ -]?PART", text, re.I)):
                    break
                # A separate stylized number must not lower the title's confidence.
                confidence = min(b.score for b in boxes[title_start:])
                heading = replace(line, preview=caption_preview(boxes))
                yield heading, _episode_number(match[1] or match[2]), text, 0 if overlap else confidence, label
                break


def button_lines(button, lines):
    width, height = button.get("size", (0, 0))
    x, y = button["x"], button["y"]
    return [b for b in lines if b.left >= x - 10 and b.right <= x + width + 10
            and y <= (b.bottom + b.top) / 2 < y + height]


def button_preview(button, page):
    """Use the authored button bounds when even the text detector missed the caption."""
    boxes = button_lines(button, page.get("lines", ()))
    if not boxes and button.get("size") and page.get("source"):
        x, y = button["x"], button["y"]
        width, height = button["size"]
        boxes = [Line("", 0, x, y, x + width, y + height, page["source"])]
    return caption_preview(boxes)


def episode_tiles(buttons, lines):
    """Read an episode index in button order, which can differ from text row order."""
    if not any(b.text.upper() in ("EPISODE", "EPISODES") and b.score >= .92 for b in lines):
        return []
    tiles = []
    for button in sorted(buttons, key=lambda b: b["id"]):
        if not button["commands"]:
            continue
        boxes = button_lines(button, lines)
        if len(boxes) == 1 and (match := re.fullmatch(r"(\d{1,3})\.\s+(.+)", boxes[0].text)):
            tiles.append((button, int(match[1]), match[2], boxes[0].score, caption_preview(boxes), match[1] + "."))
        else:
            quotes = [b for b in boxes if _unquote(b.text) != b.text]
            if len(quotes) == 1:
                title = quotes[0]
                numbers = [(b, match) for b in boxes if b.score >= .75 and
                           (match := re.fullmatch(_vocabulary()["episode"], normalize("NFKC", b.text), re.I))]
                number, label = 0, ""
                if len(numbers) == 1:
                    line, match = numbers[0]
                    number = _episode_number(match[1] or match[2])
                    label = line.text[:match.start(3)].strip()
                    quotes.append(line)
                tiles.append((button, number, _unquote(title.text), title.score, caption_preview(quotes), label))
    if len(tiles) < 2 or any(score < .75 or (_control(text) and not _punctuation(text))
                             for _, _, text, score, *_ in tiles):
        return []
    if len({b["id"] - i for i, (b, *_) in enumerate(tiles)}) != 1:
        return []
    # An unreadable numeral can be left unknown. Reject repeated numbers, alternate
    # edits of an episode, and any disagreement between episode and button order.
    offsets = [number - i for i, (_, number, *_) in enumerate(tiles) if number]
    if len(offsets) < 2 or len(set(offsets)) != 1:
        return []
    return tiles


def button_text(button, lines, mark=None):
    """Accept a caption only when the text boxes belong to this playback button."""
    boxes = button_lines(button, lines)
    if not boxes or len(boxes) > 5:
        return "", "", 0
    text = " ".join(b.text.strip() for b in boxes)
    # A quoted Play button can launch the entire program at mark zero.
    program = text[4:].strip() if text.upper().startswith("PLAY") else ""
    if mark in (None, 0) and program and _unquote(program) != program:
        text = program
    elif mark is not None:
        return "", "", 0
    unquoted = _unquote(text)
    if unquoted != text and _punctuation(unquoted):
        return unquoted, "", min(b.score for b in boxes)
    if program:
        text = unquoted
    label = content_label([b.text for b in boxes if b.score >= .85])
    if (_control(text) or re.fullmatch(r"[A-D][ -]?PART", text, re.I)
            or text.upper().startswith("PLAY") and not label):
        return "", "", 0
    return text, label, min(b.score for b in boxes)


def read_badge_caption(ink):
    """Read one or two printed lines to the right of a square episode or bonus icon."""
    columns = np.flatnonzero(ink.any(axis=0))
    gaps = np.flatnonzero(np.diff(columns) > 1)
    if not len(gaps):
        return "", ""
    edge = gaps[0]
    width = columns[edge] - columns[0] + 1
    if width < 28 or columns[edge + 1] - columns[edge] < 8:
        return "", ""
    height = ink[:, :columns[edge] + 1].any(axis=1).sum()
    if not 0.9 * height <= width <= 1.1 * height:
        return "", ""
    body = ink[:, columns[edge + 1]:]
    rows = np.flatnonzero(body.any(axis=1))
    bands = np.split(rows, np.flatnonzero(np.diff(rows) > 3) + 1)
    if len(bands) > 2 or any(len(band) < 9 for band in bands):
        return "", ""
    return _caption([body[band[0]:band[-1] + 1].astype(np.uint8) * 255 for band in bands])


def read_caption(alpha, w, h):
    """Return the complete caption, if legible, and any independently readable category."""
    mask = np.frombuffer(alpha, dtype=np.uint8).reshape(h, w)
    if h < 12 or w < 25 or h > 160 or np.count_nonzero(mask) > mask.size * 0.75:
        return "", ""
    # A selection frame can surround a one- or two-line caption.
    if (mask[[0, -1]][:, [0, -1]] >= 51).all():
        edge = np.flatnonzero(mask[0] < 51)
        if len(edge) and 0 < edge[0] < w // 4:
            mask = mask[:, edge[0]:-edge[0]]
    bands = [mask]
    if h >= 40:
        # A descender can reach the space between two lines.
        mid = h // 2
        ink = (mask >= 51).sum(axis=1)
        if ink[mid - 2:mid + 3].min() <= 0.13 * ink.max():
            bands = [mask[:mid], mask[mid:]]
    return _caption(bands)
