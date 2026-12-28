"""Read short, horizontal bitmap captions printed in HDMV interactive graphics."""

from dataclasses import replace
from functools import lru_cache
import json
import re
import struct
from unicodedata import category, normalize, numeric

import numpy as np

from src.core.app_config import application_support_directory
from .menu_ocr import Line, caption_image, caption_preview, numbered_preview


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
def menu_vocabulary():
    path = application_support_directory() / "resource" / "menu-glyphs.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=2)
def _alphabet(key):
    # Glyphs include a few joined letter pairs where there is no blank pixel column.
    data = menu_vocabulary()
    if not data.get(key):
        return (), None
    chars, samples = [], []
    for char, examples in data[key].items():
        for example in examples:
            chars.append(char)
            samples.append(bytes.fromhex(example))
    # A sample stores the width/height ratio in 1/48 units, then 100 two-bit coverage values.
    packed = np.frombuffer(b"".join(samples), dtype=np.uint8).reshape(-1, 26)
    grid = (packed[:, 1:, None] >> np.array([6, 4, 2, 0], dtype=np.uint8)) & 3
    features = np.column_stack((grid.reshape(len(chars), -1) / 3, packed[:, 0] / 48))
    return chars, features.astype(np.float32)


def _line_text(mask, alphabet="glyphs"):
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
    chars, samples = _alphabet(alphabet)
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
    vocabulary = menu_vocabulary()
    labels = vocabulary.get("labels", {})
    event = vocabulary.get("bonus_categories", {}).get("featurette")
    categories = set()
    for line in lines:
        compact = "".join(line.split()).replace(chr(0x30fb), "")
        # A quoted film name may contain a category of its own. Prefer the
        # explicitly named stage event after the closing quote.
        suffix = re.split(r"[\u300d\u300f]", compact)[-1]
        if event and suffix != compact and re.search(event, suffix, re.I):
            categories.add("Interviews and behind the scenes")
            continue
        for token, category in labels.items():
            if token.isascii() and len(token) <= 3:
                if "\ufffd" not in line and compact.endswith(token):
                    categories.add(category)
            elif token.casefold() in compact.casefold():
                categories.add(category)
    return categories.pop() if len(categories) == 1 else ""


def _control(text, *, chapter=False):
    text = normalize("NFKC", text)
    return (not any(c.isalpha() for c in text)
            or text.strip("[] ").replace(" ", "").casefold().endswith(("playall", "allplay"))
            or text.casefold() in ("playback", "play movie")
            or not chapter and any(text.casefold() == word.casefold() for word in menu_vocabulary().get("chapter_labels", ()))
            or any(text.casefold() == word.casefold() for word in menu_vocabulary().get("controls", ())))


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
    pattern = menu_vocabulary().get("credits")
    if not pattern:
        return
    for row in text_rows([b for b in lines if b.score >= .85]):
        text = normalize("NFKC", "".join("".join(b.text.split()) for b in row)).upper()
        if match := re.search(pattern, text):
            yield int(match[1] or match[2]), row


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


def numbered_caption(text):
    """Split an already matched menu caption without folding the spelling of its title."""
    text = text.lstrip(" \u25b6\u25b8\u25ba")
    pattern = menu_vocabulary().get("episode")
    if not pattern:
        return None
    match = re.fullmatch(pattern, text, re.I)
    if not match:
        text = normalize("NFKC", text)
        match = re.fullmatch(pattern, text, re.I)
    if match and (number := _episode_number(match[1] or match[2])):
        title = _unquote(match[3].strip())
        if not any(c in title for c in "\u300d\u300f"):
            title = title.lstrip("\u300c\u300e")
        return number, text[:match.start(3)].strip(), title


def chapter_counters(lines):
    """Keep local numbering such as acts out of general episode and movie title detection."""
    pattern = menu_vocabulary().get("chapter_counter")
    labels = []
    for line in lines:
        if pattern and line.score >= .92 and (m := re.fullmatch(pattern, normalize("NFKC", line.text))):
            labels.append((line, _episode_number(m[1] or m[3]), m[2]))
    numbers = sorted(n for _, n, _ in labels)
    if (len(labels) < 2 or len({prefix for _, _, prefix in labels}) != 1
            or any(b != a + 1 for a, b in zip(numbers, numbers[1:]))):
        return []
    return labels


def counter_heading(line, number, title=None):
    boxes = [line, title] if title else [line]
    return (replace(line, preview=caption_preview(boxes)), number, _unquote(title.text) if title else "",
            min(b.score for b in boxes), line.text)


def tab_heading(button, page, lines, counters, ocr):
    """A title beneath an ordinal may share an OCR box with the next tab."""
    if not button.get("size"):
        return None
    labels = [(line, n) for line, n, prefix in counters if not prefix and line in lines]
    if len(labels) != 1:
        return None
    line, number = labels[0]
    x, y = button["x"], button["y"]
    width, height = button["size"]
    below = [b for b in page["lines"] if line.bottom - 8 <= b.top and (b.top + b.bottom) / 2 < y + height
             and b.left < x + width and b.right > x]
    if len(below) == 1:
        title = below[0]
        if title not in lines:
            title = _read_strip(ocr, [replace(title, left=x, right=x + width)])
        if title and title.text and not _control(title.text):
            return counter_heading(line, number, title)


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
    pattern = menu_vocabulary().get("episode")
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


def _read_strip(ocr, boxes, left_pad=0, right_pad=0):
    """Recheck a split or clipped heading using its original page pixels."""
    if not ocr or not boxes[0].source:
        return None
    line = replace(boxes[0], left=min(b.left for b in boxes) - left_pad, top=min(b.top for b in boxes),
                   right=max(b.right for b in boxes) + right_pad, bottom=max(b.bottom for b in boxes))
    crop = caption_image(line.source, line.left, line.top, line.right, line.bottom)
    results = ocr.read(crop, single_line=True) if crop is not None else []
    if len(results) == 1:
        return replace(line, text=results[0].text.strip(), score=results[0].score)


def _check_final_glyph(line, ocr):
    """Confirm a disconnected final glyph against both its strokes and the full caption."""
    from PIL import Image

    crop = caption_image(line.source, line.left - 3, line.top, line.right + 3, line.bottom)
    if crop is None:
        return None
    ink = np.asarray(crop.convert("RGB")).mean(axis=2) > 100
    cols = np.flatnonzero(ink.any(axis=0))
    runs = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
    if len(runs) <= max(1, len(line.text)):
        return None
    char = _line_text(ink[:, runs[-2][0]:].astype(np.uint8) * 255, "isolated_glyphs")
    if len(char) != 1 or char in (line.text[-1], "\ufffd"):
        return None
    rows = np.flatnonzero(ink.any(axis=1))
    trimmed = ink[max(0, rows[0] - 1):rows[-1] + 2]
    image = Image.fromarray(np.where(trimmed, 0, 255).astype(np.uint8)).convert("RGB")
    retry = ocr.read(image, single_line=True)
    if len(retry) == 1 and retry[0].text == line.text[:-1] + char and retry[0].score >= .92:
        return retry[0]


def episode_headings(lines, *, in_button=False, ocr=None):
    """Find a numbered heading and its title even when split across multiple objects."""
    pattern = menu_vocabulary().get("episode")
    if not pattern:
        return
    for row in text_rows(lines):
        # The page detector sometimes splits the first kana across overlapping boxes.
        if (len(row) >= 3 and re.fullmatch(pattern, normalize("NFKC", row[0].text), re.I)
                and any(b.left < a.right and min(a.score, b.score) < .75 for a, b in zip(row, row[1:]))):
            pad = row[0].bottom - row[0].top
            retry = _read_strip(ocr, row, pad, pad)
            if retry and retry.score >= .92 and retry.text.startswith(row[0].text):
                row = [retry]
        numbers = [b for b in row if re.fullmatch(pattern, normalize("NFKC", b.text), re.I)]
        for i, line in enumerate(row):
            if line.score < .75:
                continue
            if match := re.fullmatch(menu_vocabulary()["quoted_episode"], line.text):
                if not _control(match[2]) or _punctuation(match[2]):
                    label = line.text[:match.start(2) - 1].strip() if match[1] else ""
                    heading = replace(line, preview=caption_preview([line]))
                    yield heading, _episode_number(match[1]), match[2], line.score, label
                continue
            # A stylized episode number may be missing between its two printed
            # delimiters. Keep the caption, but never infer a number for NC routing.
            if (i + 2 < len(row) and line.text + row[i + 1].text == menu_vocabulary()["episode_frame"]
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
                if not match and in_button:
                    # Katakana and kanji can share a glyph. Correct only the
                    # numeral in a complete ordinal, never the episode's title.
                    fixed = raw.translate(str.maketrans(menu_vocabulary().get("ordinal_lookalikes", {})))
                    if fixed != raw and (prefix := re.match(pattern, fixed, re.I)):
                        raw = fixed[:prefix.start(3)] + raw[prefix.start(3):]
                        match = re.match(pattern, raw, re.I)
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
                # Overlapping boxes can duplicate part of a glyph or turn the closing
                # quote into a letter. Re-read the complete line once, preserving the ordinal.
                confidence = 0 if overlap else min(b.score for b in boxes[title_start:])
                part = menu_vocabulary().get("episode_part")
                suffix = next((b for b in row[len(boxes) + i:] if part and re.fullmatch(part, b.text)
                               and 0 <= b.left - boxes[-1].right < 32), None)
                if suffix:
                    boxes.append(suffix)
                    text += suffix.text
                    confidence = min(confidence, suffix.score)
                partial = part and re.search(part, text)
                if overlap or partial or confidence < .92:
                    pad = line.bottom - line.top if partial else 0
                    retry = _read_strip(ocr, boxes, pad, pad)
                    if retry and retry.text.startswith(label):
                        candidate = retry.text[len(label):].strip()
                        if ((overlap and _unquote(candidate) != candidate)
                                or (pad and candidate.replace(" ", "").startswith(text)
                                    and len(candidate.replace(" ", "")) > len(text))):
                            text, confidence, boxes = candidate, retry.score, [retry]
                        elif candidate == text:
                            confidence = max(confidence, retry.score)
                    elif retry and "".join(retry.text.split()) == "".join((label + text).split()):
                        confidence = max(confidence, retry.score)
                if partial:
                    base, tail = text[:-1], text[-1:]
                    if re.search(part, base):
                        text = base + menu_vocabulary().get("ordinal_lookalikes", {}).get(tail, tail)
                if (title_start and len(boxes) == title_start + 1 and text == boxes[-1].text
                        and text and ocr and boxes[-1].source and (verified := _check_final_glyph(boxes[-1], ocr))):
                    text, confidence = verified.text, verified.score
                if len(boxes) == 1 and not in_button and ocr and (strip := _outlined_strip(line)):
                    if corrected := _outlined_title(*strip, text, confidence, ocr):
                        text, confidence = corrected
                text = _unquote(text)
                if not any(c in closing for c in text):
                    text = text.lstrip(opening)
                if not any(c in opening for c in text):
                    text = text.strip(closing)
                if ((_control(text) and not _punctuation(text)) or re.search(pattern, normalize("NFKC", text), re.I)
                        or menu_vocabulary()["credit_word"] in text
                        or re.fullmatch(r"[A-D][ -]?PART", text, re.I)):
                    break
                if in_button:
                    # A second, smaller line can distinguish the two parts of a story.
                    continuation = menu_vocabulary().get("episode_continuation")
                    for b in lines:
                        if (continuation and b.top > line.top and b not in boxes
                                and (part_match := re.fullmatch(continuation, b.text))):
                            boxes.append(b)
                            # Read inside the ornamental delimiters. A wave dash
                            # can otherwise be mistaken for a numeral.
                            inset = (b.right - b.left) // (len(b.text) + 1)
                            inner = _read_strip(ocr, [b], -inset, -inset)
                            if inner and inner.text == part_match[1]:
                                text += " " + inner.text
                                confidence = min(confidence, inner.score)
                            break
                heading = replace(line, preview=caption_preview(boxes))
                yield heading, _episode_number(match[1] or match[2]), text, confidence, label
                break


def ordinal_heading(line, *, in_button=False):
    """Only an explicit printed episode number can stand in for a missing title."""
    pattern = menu_vocabulary().get("episode")
    if pattern and line.score >= .75:
        label = line.text.strip()
        match = re.fullmatch(pattern, normalize("NFKC", label), re.I)
        if not match and in_button:
            label = label.translate(str.maketrans(menu_vocabulary().get("ordinal_lookalikes", {})))
            match = re.fullmatch(pattern, normalize("NFKC", label), re.I)
        if match and not match[3].strip():
            return (replace(line, preview=caption_preview([line])), _episode_number(match[1] or match[2]),
                    "", line.score, label)


def button_ordinal(button, page, ocr):
    """Verify a clipped or joined ordinal against both the page and the button crop."""
    if not ocr or not page.get("source") or not button.get("size"):
        return None
    x, y = button["x"], button["y"]
    width, height = button["size"]
    covering = [line for line in page.get("lines", ()) if line.score >= .75
                and line.left <= x + width / 2 <= line.right and y <= (line.top + line.bottom) / 2 < y + height]
    if len(covering) != 1:
        return None
    retry = _read_strip(ocr, [_button_strip(button, page["source"])])
    if retry and (heading := ordinal_heading(retry)):
        text = "".join(normalize("NFKC", retry.text).split())
        if text in "".join(normalize("NFKC", covering[0].text).split()):
            return heading


def check_ordinal(heading, expected, ocr):
    """A narrow numeral in a long title can look different when read in isolation."""
    line, number, text, score, label = heading
    if not (ocr and number and number != expected and len(label) >= 3 and line.text.startswith(label)
            and any(c.isdecimal() for c in label)):
        return heading
    width = (line.bottom - line.top) * len(label)
    if line.right - line.left < width * 2:
        return heading
    retry = _read_strip(ocr, [replace(line, right=line.left + width)])
    if retry and retry.score >= .92 and (verified := ordinal_heading(retry)) and verified[1] == expected:
        return line, expected, text, min(score, retry.score), verified[4]
    return heading


def _outlined_title(crop, ink, split, text, score, ocr):
    """Check isolated, box-shaped glyphs and re-read the words between them."""
    cols = np.flatnonzero(ink[:, split:].any(axis=0)) + split
    if not len(cols):
        return None
    spans = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
    letters = list(text)
    positions = [i for i, c in enumerate(text) if not c.isspace()]
    matched = []
    for i, span in enumerate(spans):
        left, right = int(span[0]), int(span[-1]) + 1
        char = _line_text(ink[:, left:right].astype(np.uint8) * 255, "isolated_glyphs")
        if len(char) != 1 or char == "\ufffd":
            continue
        # Disconnected strokes inflate the span count. Only align from
        # the nearest edge, then check the intervening text independently.
        pos = i if i < len(spans) / 2 else len(positions) - len(spans) + i
        if not 0 <= pos < len(positions) or matched and pos <= matched[-1][0]:
            return None
        matched.append((pos, left, right))
        letters[positions[pos]] = char
    if not matched and score >= .92:
        return None
    corrected = "".join(letters)
    if score >= .92 and len(spans) == len(positions):
        return corrected, score

    from PIL import Image
    binary = Image.fromarray(np.where(ink, 0, 255).astype(np.uint8)).convert("RGB")
    scores = []
    start, x = 0, int(cols[0])
    for pos, left, right in [*matched, (len(positions), int(cols[-1]) + 3, 0)]:
        if pos > start:
            expected = normalize("NFKC", "".join(letters[j] for j in positions[start:pos]))
            rect = (max(0, x - 2), 0, min(left, crop.width), crop.height)
            readings = [b.score for image in (binary, crop) for b in ocr.read(image.crop(rect), single_line=True)
                        if normalize("NFKC", "".join(b.text.split())) == expected]
            if not readings:
                return (corrected, score) if len(spans) == len(positions) else None
            scores.append(max(readings))
        start, x = pos + 1, right
    return corrected, min(scores) if scores else score


def _outlined_strip(line):
    """Separate bright lettering from a coloured outline at the ordinal/title gap."""
    frame = menu_vocabulary().get("episode_frame")
    if not (line.source and frame and line.text.startswith(frame[0]) and frame[1] in line.text[1:6]):
        return None
    crop = caption_image(line.source, line.left - 6, line.top, line.right + 6, line.bottom)
    if crop is None:
        return None
    pixels = np.asarray(crop.convert("RGB"))
    if (np.ptp(pixels, axis=2) > 60).mean() < .15:
        return None
    ink = pixels.min(axis=2) > 196
    # A thin strip of the neighbouring chapter row can bridge the gap.
    ink[:3] = ink[-3:] = False
    if not .05 < ink.mean() < .55:
        return None
    columns = np.flatnonzero(ink.any(axis=0))
    # Only split at a visible gap between a short ordinal and its caption.
    gaps = np.flatnonzero(np.diff(columns) > crop.height / 4)
    if not len(gaps):
        return None
    start = gaps[0]
    x = (int(columns[start]) + int(columns[start + 1])) // 2
    if not 2 * crop.height <= x <= 4 * crop.height:
        return None
    return crop, ink, x


def _outlined_heading(line, ocr):
    """Recover an unreadable ordinal by recognizing the two regions separately."""
    if not ocr or not (strip := _outlined_strip(line)):
        return None
    from PIL import Image

    crop, ink, x = strip
    mask = Image.fromarray(np.where(ink, 0, 255).astype(np.uint8)).convert("RGB")
    labels = ocr.read(mask.crop((0, 0, x, crop.height)), single_line=True)
    if len(labels) != 1 or not (ordinal := ordinal_heading(labels[0])) or labels[0].score < .92:
        return None
    title = ocr.read(mask.crop((x, 0, crop.width, crop.height)), single_line=True)
    if len(title) == 1 and not _control(title[0].text):
        return replace(line, preview=caption_preview([line])), ordinal[1], title[0].text, title[0].score, ordinal[4]


def episode_button(button, lines, ocr):
    """The highlighted area can be narrower than the printed title."""
    x, y = button["x"], button["y"]
    w, h = button["size"]
    boxes = [b for b in lines if x <= (b.left + b.right) / 2 < x + w and y <= (b.top + b.bottom) / 2 < y + h]
    return item_heading(boxes, index=True, ocr=ocr)


def item_heading(boxes, *, index=False, linked=None, ocr=None):
    """Read one isolated heading after its chapter controls have been matched to a PlayItem."""
    if not boxes:
        return None
    # Some chapter panels omit the leading ordinal marker. Restrict this
    # shorter form to an isolated row already matched to one source item.
    pattern = menu_vocabulary().get("short_ordinal")
    if not index and pattern and (ordinal := re.fullmatch(pattern, boxes[0].text)):
        if any(re.fullmatch(pattern, b.text) for b in boxes[1:]):
            return None
        height = boxes[0].bottom - boxes[0].top
        if any(b.left - a.right > height for a, b in zip(boxes, boxes[1:])):
            return None
        # A very short title or a trailing punctuation mark can fall outside
        # the detector box. Confirm the printed ordinal before accepting it.
        raw = "".join(b.text for b in boxes)
        pad = height * 4 if raw == ordinal[1] else height
        retry = _read_strip(ocr, boxes, height, pad)
        if (retry and retry.score >= .92 and len(retry.text) > len(ordinal[1]) and
                normalize("NFKC", retry.text).startswith(normalize("NFKC", ordinal[1]))):
            boxes, raw = [retry], retry.text
        title = raw[len(ordinal[1]):].strip()
        if not title or not _control(title):
            line = replace(boxes[0], preview=caption_preview(boxes))
            return line, int(ordinal[2]), title, min(b.score for b in boxes), ordinal[1]
    headings = list(episode_headings(boxes, in_button=True, ocr=ocr))
    if len(headings) == 1:
        return headings[0]
    if len(boxes) != 1:
        # The ordinal may be printed with very wide spacing. Only combine
        # boxes inside this single, already verified item or chapter strip.
        rows = list(text_rows(boxes))
        if len(rows) != 1:
            return None
        row = rows[0]
        text = "".join(b.text for b in row)
        line = replace(row[0], text=text, right=row[-1].right, score=min(b.score for b in row))
        if heading := ordinal_heading(line):
            return replace(line, preview=caption_preview(row)), *heading[1:]
        if re.fullmatch(menu_vocabulary().get("bracket_heading", ""), text):
            return replace(line, preview=caption_preview(row)), 0, text, line.score, ""
        return None
    line = boxes[0]
    if heading := ordinal_heading(line) or _outlined_heading(line, ocr):
        return heading
    text = line.text.strip()
    if line.score < .5 or _control(text) or content_label([text]) or re.fullmatch(r"[A-D][ -]?PART", text, re.I):
        return None
    number, label = 0, ""
    if index and (match := re.fullmatch(r"(\d{1,3})[. ]+(.+)", text)):
        label, text = match.groups()
        number = int(label)
    elif index:
        # The first character of a standalone button can fall outside the detection.
        retry = _read_strip(ocr, boxes, line.bottom - line.top, 0)
        if retry and retry.score >= .92 and ((retry.text != text and retry.text.endswith(text)) or
                                             (retry.score > line.score and len(retry.text) == len(text))):
            line, text = retry, retry.text
            boxes = [line]
    elif not linked:
        # A faint ordinal to the left may be missing from the detector.
        retry = _read_strip(ocr, boxes, 3 * (line.bottom - line.top), 8)
        if retry and retry.score >= .92 and retry.text.endswith(text):
            recovered = next(episode_headings([retry]), None)
            if recovered and recovered[2] == text:
                return recovered
    elif linked and linked[4] and not linked[2]:
        # A separate episode tab supplies the number. Keep the title's own image.
        number, label = linked[1], linked[4]
    return replace(line, preview=caption_preview(boxes)), number, _unquote(text), line.score, label


def panel_headings(lines):
    """Read centered ordinal/title pairs above independent chapter panels."""
    pattern = menu_vocabulary().get("episode")
    if not pattern:
        return []
    headings = []
    for line in lines:
        match = re.fullmatch(pattern, normalize("NFKC", line.text), re.I)
        if not match or match[3].strip():
            continue
        # Isolate each column before reading the text. Adjacent ordinals
        # would otherwise be treated as a horizontal list of numbered clips.
        below = [b for b in lines if 0 <= b.top - line.bottom <= 22
                 and abs(b.left + b.right - line.left - line.right) <= 96]
        if len(below) != 1:
            return []
        heading = next(episode_headings([line, below[0]], in_button=True), None)
        if not heading or not heading[1]:
            return []
        headings.append(heading)
    return headings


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


def _version_tiles(buttons, lines):
    """Require adjacent, explicitly paired broadcast and video cuts of the same title."""
    tiles = []
    pairs = 0
    pending = ""
    for button in sorted(buttons, key=lambda b: b["id"]):
        boxes = button_lines(button, lines)
        quotes = [b for b in boxes if len(b.text) > 2 and ord(b.text[0]) in (0x300c, 0x300e)]
        if len(quotes) != 1 or not button["commands"]:
            continue
        line = quotes[0]
        if line.score < .75:
            return []
        match = re.fullmatch(r"(.+?)\s*[-\u2013]\s*(OA|VIDEO)", line.text, re.I)
        title = _unquote(match[1] if match else line.text)
        if match and match[2].upper() == "OA" and not pending:
            pending = title
        elif match and match[2].upper() == "VIDEO" and pending and pending == title:
            pending = ""
            pairs += 1
        elif match or pending:
            return []
        labels = [b for b in boxes if b != line and b.text.upper() != "EPISODE" and len(b.text) > 1]
        label = labels[0] if len(labels) == 1 else None
        # Stylized numerals are often misread. Keep the original for review.
        ordinal = ordinal_heading(label, in_button=True) if label else None
        preview = caption_preview([label, line] if label else [line])
        text = title + (" - " + match[2] if match else "")
        tiles.append((button, 0, text, line.score, preview, ordinal[4] if ordinal else ""))
    if not pairs or pending or any(b["id"] != i for i, (b, *_) in enumerate(tiles)):
        return []
    return tiles


def episode_tiles(buttons, lines):
    """Read an episode index in button order, which can differ from text row order."""
    if not any(b.text.upper() in ("EPISODE", "EPISODES") and b.score >= .92 for b in lines):
        return []
    if paired := _version_tiles(buttons, lines):
        return paired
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
                numbers = [h for b in boxes if (h := ordinal_heading(b, in_button=True))]
                number, label = 0, ""
                if len(numbers) == 1:
                    line, number, _, _, label = numbers[0]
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


def button_text(button, lines, mark=None, *, ocr=None):
    """Accept a caption only when the text boxes belong to this playback button."""
    boxes = button_lines(button, lines)
    if not boxes or len(boxes) > 5:
        return "", "", 0
    # OCR may return the right half first. Adjacent lines can overlap at their edges.
    if len(boxes) > 1:
        row = next(text_rows(boxes))
        if len(row) == len(boxes) and all(a.right <= b.left for a, b in zip(row, row[1:])):
            boxes = row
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
    if len(boxes) == 1 and ordinal_heading(boxes[0]):
        # A single static group label can precede several episode buttons on
        # the same baseline. Keep it only for explicitly labelled extras.
        pattern = menu_vocabulary().get("extra_group")
        row = [b for b in lines if b.right < boxes[0].left and b.top <= (boxes[0].top + boxes[0].bottom) / 2 < b.bottom]
        labels = [b for b in row if pattern and re.fullmatch(pattern, b.text, re.I)]
        if len(labels) == 1 and all(b == labels[0] or ordinal_heading(b) for b in row):
            boxes = [labels[0], *boxes]
            text = labels[0].text + " " + text
    label = content_label([b.text for b in boxes if b.score >= .85])
    if (_control(text) or re.fullmatch(r"[A-D][ -]?PART|(?:CI LOGO |MENU )?CHAPTER(?:[ .#-]*\d+)?", text, re.I)
            or text.upper().startswith("PLAY") and not label):
        return "", "", 0
    score = min(b.score for b in boxes)
    if separator := menu_vocabulary().get("episode_range_separator"):
        if re.search(separator, text):
            # A printed range between two episode ordinals has a wave dash.
            if score < .92 and (retry := _read_strip(ocr, boxes)):
                if normalize("NFKC", retry.text) == normalize("NFKC", text):
                    score = max(score, retry.score)
            text = re.sub(separator, chr(0xff5e), text)
    return text, label, score


def _credit_heading(line):
    text = "".join(line.text.split()).replace(chr(0x30fb), "")
    label = menu_vocabulary().get("labels", {}).get(re.sub(r"\d+$", "", text))
    return label if label in ("Clean opening", "Clean ending") else ""


def _credit_column(rows, first, line, lines):
    """A centered credit heading can start a column below unrelated bonus buttons."""
    height = line.bottom - line.top
    if not 0 <= first - line.bottom <= height:
        return []
    group = []
    previous = first
    number = 0
    for top in sorted(y for y in rows if y >= first):
        if len(rows[top]) != 1 or top - previous > 2 * height:
            break
        button, name = rows[top][0]
        if abs(2 * button["x"] + button["size"][0] - line.left - line.right) > height:
            break
        boxes = button_lines(button, lines)
        if len(boxes) != 1 or boxes[0].score < .92 or not (ordinal := ordinal_heading(boxes[0])):
            break
        if group and ordinal[1] != number + 1:
            return []
        number = ordinal[1]
        group.append((button, name))
        previous = top
    return group


def credit_grid_labels(page, buttons, playlists):
    """Confirm a shared credit label with the layout and identical playback lengths."""
    if not playlists:
        return
    lines = page.get("lines", ())
    headings = [(line, label) for line in lines if line.score >= .92 and (label := _credit_heading(line))
                and not any(b["commands"] and button_lines(b, [line]) for b in buttons)]
    if not headings:
        return
    rows = {}
    for button in buttons:
        targets = button.get("destination", ())
        if button.get("size") and not button.get("chapter") and len(targets) == 1 and targets[0] in playlists:
            rows.setdefault(button["y"], []).append((button, targets[0]))
    if not rows:
        return
    for line, label in headings:
        mid = (line.top + line.bottom) / 2
        height = line.bottom - line.top
        # Two headings on the same baseline cannot label a whole row.
        if any(h != line and h.top <= mid < h.bottom for h, _ in headings):
            continue
        first = min((y for y in rows if y >= line.top - height), default=None)
        if first is None:
            continue
        row = rows[first]
        left = min(b["x"] for b, _ in row)
        heading = None
        if first <= mid:
            if not (0 < left - line.right <= 2 * height and all(mid < first + b["size"][1] for b, _ in row)):
                continue
            # Wrapped rows must align with the first column and have no new heading.
            group = list(row)
            previous = first
            for top in sorted(y for y in rows if y > first):
                if (top - previous > 2 * height or min(b["x"] for b, _ in rows[top]) != left
                        or any(box.right < left and top <= (box.top + box.bottom) / 2 < top + height for box in lines)):
                    break
                group.extend(rows[top])
                previous = top
        elif len(column := _credit_column(rows, first, line, lines)) >= 2:
            group = column
            heading = line
        else:
            # A single centered heading can cover a whole grid of version buttons.
            group = [link for row in rows.values() for link in row]
            left = min(b["x"] for b, _ in group)
            right = max(b["x"] + b["size"][0] for b, _ in group)
            if (len(headings) != 1 or min(rows) != first or not 0 <= first - line.bottom <= 3 * height
                    or abs(left + right - line.left - line.right) > 4 * height):
                continue
        names = dict.fromkeys(name for _, name in group)
        if len(names) >= 2 and len({playlists[name].duration for name in names}) == 1:
            for name in names:
                yield name, label, heading


def extra_row_heading(button, page):
    """A static label immediately to the left can name a playlist of chapter buttons."""
    if not button.get("size"):
        return None
    x, y = button["x"], button["y"]
    height = button["size"][1]
    left = [line for line in page.get("lines", ()) if 0 <= x - line.right <= height
            and y <= (line.top + line.bottom) / 2 < y + height]
    if len(left) != 1 or left[0].score < .92:
        return None
    heading = left[0]
    if not _credit_heading(heading) and not re.fullmatch(
            menu_vocabulary().get("extra_group", ""), heading.text.strip(), re.I):
        return None
    if not any(b["commands"] and button_lines(b, left) for group in page["bogs"] for b in group["buttons"]):
        return heading


def _button_strip(button, source):
    """Include the same small margin as the menu preview around the button lettering."""
    x, y = button["x"], button["y"]
    width, height = button["size"]
    return Line("", 0, x - 4, y - 3, x + width + 4, y + height + 3, source)


def _extra_heading(lines, buttons, row):
    """Find the centered static heading immediately above one or more numbered rows."""
    while row:
        height = row.bottom - row.top
        center = (row.left + row.right) / 2
        above = [b for b in lines if b.top < row.top and -height / 3 <= row.top - b.bottom <= height
                 and abs((b.left + b.right) / 2 - center) <= height]
        bands = list(text_rows(above))
        if not bands or len(bands[-1]) != 1:
            break
        row = bands[-1][0]
        if re.search(r"#\s*\d+", normalize("NFKC", row.text)):
            continue
        if (not _control(row.text) and not content_label([row.text])
                and not any(b["y"] <= (row.top + row.bottom) / 2 < b["y"] + b["size"][1] for b in buttons)):
            return row
        break
    return None


def _grouped_extra(button, page, number, ocr):
    """Associate a numbered playback button with the static heading above its column."""
    marker = "".join(normalize("NFKC", number.text).split())
    if not re.fullmatch(r"#\d{1,3}(?:[~-](?:#?\d{1,3})?)?", marker):
        return None
    width, height = button["size"]
    center = (number.left + number.right) / 2
    above = [line for line in page.get("lines", ())
             if 0 <= number.top - line.bottom <= height and any(c.isalpha() for c in line.text)]
    if not above:
        return None
    # The button must lie unambiguously on one side of the boundary between
    # headings. A short heading can be centered over several wider buttons.
    def distance(line):
        return abs((line.left + line.right) / 2 - center)

    above.sort(key=distance)
    heading = above[0]
    if (distance(heading) > max((heading.right - heading.left) / 2, 1.5 * width)
            or len(above) > 1 and distance(above[1]) - distance(heading) < width):
        return None
    label = content_label([heading.text])
    pattern = menu_vocabulary().get("extra_group")
    if label not in ("Clean opening", "Clean ending") and not (
            pattern and re.fullmatch(pattern, heading.text.strip(), re.I)):
        return None
    if any(b["commands"] and button_lines(b, [heading]) for group in page["bogs"] for b in group["buttons"]):
        return None
    # Verify a faint range suffix independently before using its filename.
    if number.score < .92:
        retry = _read_strip(ocr, [_button_strip(button, page["source"])])
        if retry and "".join(normalize("NFKC", retry.text).split()) == marker:
            number = replace(number, score=max(number.score, retry.score))
    score = min(heading.score, number.score)
    return (f"{heading.text.strip()} {marker}", label if score >= .85 else "", score,
            numbered_preview(None, heading, number))


def _numbered_extra(button, page, number, ocr):
    """A series of short extras can have only the numbers as interactive buttons."""
    lines = page.get("lines", ())
    buttons = [b for g in page["bogs"] for b in g["buttons"] if b["commands"] and b.get("size")]
    x, y = button["x"], button["y"]
    w, h = button["size"]
    middle = y + h / 2
    neighbors = sorted((b for b in buttons if b["x"] < x and b["y"] <= middle < b["y"] + b["size"][1]),
                       key=lambda b: b["x"], reverse=True)
    rows = [b for b in lines if b.top <= middle < b.bottom and b.left <= x + w / 2 < b.right]
    row = rows[0] if len(rows) == 1 else None
    # A previous button normally ends the preceding title. Only walk past
    # it when both numbers and their separator are visible together.
    first, marker = button, number.text
    for previous in neighbors:
        left = previous["x"] + previous["size"][0]
        if first["x"] - left > 2 * h:
            break
        link = _read_strip(ocr, [_button_strip(b, page["source"]) for b in (previous, first)])
        if not link:
            break
        match = re.fullmatch(r"(#\d+)/(#\d+)", "".join(normalize("NFKC", link.text).split()))
        if not match or match[2] != marker:
            break
        first, marker = previous, match[1]
        number = replace(number, score=min(number.score, link.score))
    else:
        left = page["source"][1]
    right = first["x"]
    if row and row.left < right - h / 2:
        left = max(left, row.left)
    if right - left < h:
        return None
    strip = Line("", 0, left, y - 3, right, y + h + 3, page["source"])
    title = _read_strip(ocr, [strip])
    if not title or _control(title.text) or re.search(r"#\s*\d+", normalize("NFKC", title.text)):
        return None
    heading = _extra_heading(lines, buttons, row)
    parts = [heading, title, number] if heading else [title, number]
    return (" ".join(b.text for b in parts), "", min(b.score for b in parts),
            numbered_preview(heading, title, number))


def _chapter_label_rows(rows, lines, headings):
    """Separate shared episode headings and chapter labels spanning several buttons."""
    result = {}
    for key, buttons in rows.items():
        if len(buttons) < 2:
            continue
        _, y, height = key
        left = min(b["x"] for b, _ in buttons)
        right = max(b["x"] + b["size"][0] for b, _ in buttons)
        bands = list(text_rows([b for b in lines if y <= (b.top + b.bottom) / 2 < y + height
                                and left <= (b.left + b.right) / 2 < right]))
        if len(bands) not in (1, 2):
            continue
        labels = bands[-1]
        top = min(b.top for b in labels)
        # Ignore small detector overhangs at button edges.
        ordered = sorted(buttons, key=lambda pair: pair[0]["x"])
        hits = [[number for button, number in ordered
                 if min(box.right, button["x"] + button["size"][0]) - max(box.left, button["x"]) > 10]
                for box in labels]
        if len(bands) == 1:
            if not any(len(targets) > 1 for targets in hits):
                continue
        else:
            header = bands[0]
            if max(b.bottom for b in header) - top > height // 10 or len({n for group in hits for n in group}) < 2:
                continue
            # A centered episode heading can fit entirely inside a single button.
            centered = len(header) == 1 and abs(header[0].left + header[0].right - left - right) <= height
            if not centered and not re.fullmatch(menu_vocabulary().get("short_ordinal", ""), header[0].text):
                if headings is None:
                    headings = list(episode_headings(lines))
                if sum(line in header for line, *_ in headings) != 1:
                    continue
        # A merged line can be clearer than its individual crops. Require one complete
        # chapter label per distinct jump, in screen order, with no unrecognized text.
        readings = {}
        for box, numbers in zip(labels, hits):
            if box.score < .90 or len(numbers) < 2 or len(set(numbers)) != len(numbers):
                continue
            parts = _chapter_pattern().findall(box.text)
            if len(parts) == len(numbers) and "".join("".join(parts).split()) == "".join(box.text.split()):
                for number, part in zip(numbers, parts):
                    readings[number] = part, box.score
        row = Line("", 0, labels[0].left, top, max(b.right for b in labels),
                   max(b.bottom for b in labels), labels[0].source)
        for _, number in buttons:
            # Without a shared heading, leave unmatched buttons at their authored size.
            if len(bands) == 2 or number in readings:
                text, score = readings.get(number, ("", 0))
                result[(*key, number)] = replace(row, text=text, score=score)
    return result


def chapter_label_areas(marks, page, headings=None):
    """Exclude shared episode headings and text inside numbered chapter thumbnails."""
    anchors = {}
    rows = {}
    lines = page.get("lines", ())
    for button, (name, number) in marks:
        w, h = button.get("size", (0, 0))
        if lines and w and h:
            rows.setdefault((name, button["y"], h), []).append((button, number))
        if h < 100 or w > 2 * h:
            continue
        for line in button_lines(button, lines):
            offset = line.top - button["y"]
            if (offset > .55 * h and line.left < button["x"] + .2 * w
                    and line.score >= .9 and re.fullmatch(r"[0-9]{1,3}", line.text)
                    and int(line.text) == number + 1):
                anchors.setdefault((name, h), {})[number] = offset
    verified = {key: min(offsets.values()) - 4 for key, offsets in anchors.items()
                if len(offsets) >= 2 and max(offsets.values()) - min(offsets.values()) <= 8}
    label_rows = _chapter_label_rows(rows, lines, headings)
    for button, target in marks:
        w, h = button.get("size", (0, 0))
        x, y = button["x"], button["y"]
        row = label_rows.get((target[0], y, h, target[1]))
        top = max(y, row.top) if row else y
        if w <= 2 * h and (offset := verified.get((target[0], h))):
            top = max(top, y + offset)
        if row or top > y:
            button = dict(button, y=top, size=(w, y + h - top))
            if row:
                # Intersect the text band with the hit area, including the wider first and last buttons.
                left, right = max(x, row.left), min(x + w, row.right)
                bottom = min(y + h, row.bottom)
                if right > left and bottom > top:
                    button["chapter_strip"] = replace(row, left=left, top=top, right=right, bottom=bottom)
        yield button, target


@lru_cache(maxsize=1)
def _chapter_pattern():
    vocabulary = menu_vocabulary()
    labels = sorted(vocabulary.get("chapter_labels", ()), key=len, reverse=True)
    return re.compile("|".join([vocabulary.get("chapter_parts", "(?!)"), *map(re.escape, labels)]), re.I)


def chapter_label(text):
    # One chapter can cover both a story part and the ending.
    return all(_chapter_pattern().fullmatch(part.strip()) for part in re.split(r"[+\uff0b]", text))


def _chapter_contrast(image, fragmented):
    """Try the original strokes before isolating lettering from a textured background."""
    import cv2
    from PIL import Image, ImageOps

    gray = image.convert("L")
    yield ImageOps.autocontrast(gray)
    # Separate small voicing marks from adjacent strokes in compact lettering.
    yield image.resize((round(image.width * 1.5), image.height), Image.Resampling.LANCZOS)
    _, mask = cv2.threshold(np.asarray(gray), 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    if mask.mean() < 128:
        mask = 255 - mask
    yield ImageOps.expand(Image.fromarray(mask), (7, 4), fill=255)
    if min(gray.size) > 16:
        # Borders and inverse lettering can hide thin strokes in the full-button reading.
        yield ImageOps.invert(ImageOps.autocontrast(ImageOps.crop(gray, 3)))
    if fragmented:
        # Sparse strokes can disappear when the detector resizes a wide button.
        x, y, w, h = cv2.boundingRect(255 - mask)
        if w and h:
            ink = cv2.erode(mask[y:y + h, x:x + w], np.ones((2, 2), np.uint8))
            yield ImageOps.expand(Image.fromarray(ink), (h // 2, 0), fill=255)


def _retry_chapter_label(button, page, ocr, strip, boxes, text):
    """Only accept a confident chapter label. Always preview the original bitmap."""
    if not strip:
        x, y = button["x"], button["y"]
        w, h = button["size"]
        strip = Line("", 0, x, y, x + w, y + h, page["source"])
    image = caption_image(strip.source, strip.left, strip.top, strip.right, strip.bottom)
    if image is None:
        return None
    if len(boxes) == 1 and len(_chapter_pattern().findall(text)) > 1:
        # Verify a possible separator between two labels at the original text bounds.
        box = boxes[0]
        retry = _read_strip(ocr, [replace(box, top=box.top - 3, bottom=box.bottom + 3)], 4, 4)
        if retry and retry.score >= .92 and chapter_label(retry.text):
            return retry.text, retry.score, caption_preview(boxes)
    partial = len(boxes) == 1 and len(text) <= 2 and 2 * (boxes[0].right - boxes[0].left) < image.width
    for crop in _chapter_contrast(image, partial or len(boxes) > 1):
        result = ocr.read(crop.convert("RGB"), single_line=True)
        if len(result) != 1 or result[0].score < .92:
            continue
        label = result[0].text.strip()
        if chapter_label(label) or (partial and label == text and text.isalpha()):
            return label, result[0].score, caption_preview([strip])
    if partial or (text.isdecimal() and min(b.score for b in boxes) < .75):
        return "", 0, caption_preview([strip])


def chapter_button_text(button, page, ocr, *, panel=False):
    """Chapter buttons may legitimately say Opening, Ending or A-Part."""
    boxes = button_lines(button, page.get("lines", ()))
    strip = button.get("chapter_strip")
    if not boxes and strip and strip.text:
        boxes = [strip]
    if not boxes and ocr and ocr.enabled and button.get("size"):
        if line := _read_strip(ocr, [strip or _button_strip(button, page["source"])]):
            boxes = [line]
    if not boxes:
        return "", 0, caption_preview([strip]) if strip else button_preview(button, page)
    if len(boxes) == 2:
        # A wide first button can include a separate row heading to its left.
        first, second = sorted(boxes, key=lambda b: b.left)
        if (first.text.casefold() in ("chapter", "chapters") and second.left - first.right > first.bottom - first.top
                and first.top <= (second.top + second.bottom) / 2 < first.bottom):
            boxes = [second]
    text = " ".join(b.text.strip() for row in text_rows(boxes) for b in row)
    score = min(b.score for b in boxes)
    if panel and (label := text.lstrip(" \u25b6\u25b8\u25ba")) != text and chapter_label(label):
        text = label
    if (panel and ocr and ocr.enabled and button.get("size") and len(text) <= 12
            and (score < .92 or not chapter_label(text))):
        if retry := _retry_chapter_label(button, page, ocr, strip, boxes, text):
            return retry
    if (_control(text, chapter=True) or re.fullmatch(r"(?:CHAPTER|CH|SCENE)\s*[.#-]?\s*\d*", text, re.I)
            or len(boxes) > 5):
        return None
    return text, score, caption_preview([strip] if strip else boxes)


def read_button_title(button, page, ocr):
    """Retry an unmatched playlist button using its authored rectangle."""
    if not ocr or not ocr.enabled or not page.get("source") or not button.get("size"):
        return None
    boxes = button_lines(button, page.get("lines", ()))
    if len(boxes) == 1 and (group := _grouped_extra(button, page, boxes[0], ocr)):
        return group
    line = _read_strip(ocr, [_button_strip(button, page["source"])])
    if not line:
        return None
    if not boxes and (group := _grouped_extra(button, page, line, ocr)):
        return group
    number = re.sub(r"\s+", "", normalize("NFKC", line.text))
    if re.fullmatch(r"#\d+", number):
        return _numbered_extra(button, page, replace(line, text=number), ocr)
    text, label, score = button_text(button, [line])
    if text:
        return text, label, score, button_preview(button, page)
    return None


def submenu_extras(pages, ocr):
    """Use the parent title of a single-program Play page with a return link."""
    vocab = menu_vocabulary()
    links = {}
    programs = {}
    for page in pages:
        buttons = [b for group in page["bogs"] for b in group["buttons"]]
        for button in buttons:
            if "page_link" in button:
                links.setdefault(button["page_link"], []).append((page, button))
        choices = [b for b in buttons if b.get("destination")]
        targets = {b.get("whole_title") for b in choices}
        if len(targets) != 1 or None in targets or not page.get("source"):
            continue
        lines = page.get("lines", ())
        # Do not infer titles from a chapter jump, a setup page or a Play All button.
        if not any(line.score >= .92 and re.fullmatch(vocab.get("single_play", "play"), line.text.strip(), re.I)
                   and abs(line.left - b["x"]) <= 16 and abs(line.top - b["y"]) <= 16
                   for line in lines for b in choices):
            continue
        parents = {b["page_link"] for b in buttons if "page_link" in b}
        if len(parents) == 1:
            programs[page["id"]] = parents.pop(), targets.pop(), lines

    for index, (parent, name, lines) in programs.items():
        entries = links.get(index, ())
        if len(entries) != 1 or entries[0][0]["id"] != parent:
            continue
        if len({target for p, target, _ in programs.values() if p == parent}) < 2:
            continue
        page, button = entries[0]
        text, label, score = button_text(button, page.get("lines", ()))
        if not text or score < .92 or not page.get("source") or not button.get("size"):
            continue
        preview = button_preview(button, page)
        if score < .99 and (retry := read_button_title(button, page, ocr)) and retry[2] > score:
            text, label, score, preview = retry
        matches = {category for category, pattern in vocab.get("bonus_categories", {}).items()
                   if any(line.score >= .92 and re.search(pattern, line.text, re.I) for line in lines)}
        if not label and len(matches) == 1:
            label = {"featurette": "Interviews and behind the scenes", "music": "Music video"}.get(matches.pop(), "")
        yield name, text, score, preview, label


def _colored_caption(button, page, ocr):
    """Separate saturated lettering from a tilted pastel card and its white outline."""
    if not page.get("popup") or not page.get("source") or not button.get("size") or not ocr.enabled:
        return None
    x, y = button["x"], button["y"]
    w, h = button["size"]
    if not 30 <= h <= 160 or w < 2 * h:
        return None
    crop = caption_image(page["source"], x, y, x + w, y + h)
    if crop is None:
        return None
    saturation = np.ptp(np.asarray(crop), axis=2)
    counts = np.bincount(saturation.ravel())
    background = int(counts.argmax())
    if background < 15 or counts[background] < saturation.size / 3:
        return None
    contrast = int(saturation.max()) - background
    ink = saturation > background + min(15, max(5, contrast // 3))
    if not .005 < ink.mean() < .2:
        return None
    import cv2
    from PIL import Image

    rows, cols = np.nonzero(ink)
    center, _, angle = cv2.minAreaRect(np.column_stack((cols, rows)).astype(np.float32))
    angle = (angle + 45) % 90 - 45
    if abs(angle) > 10:
        return None
    pixels = cv2.warpAffine(ink.astype(np.uint8) * 255, cv2.getRotationMatrix2D(center, angle, 1), crop.size)
    bands = np.flatnonzero((pixels > 90).sum(axis=1) > 2)
    if not len(bands):
        return None
    # A track title can be followed by a smaller credit. Keep the complete
    # button for visual verification, including the credit and venue.
    parts = np.split(bands, np.flatnonzero(np.diff(bands) > 2) + 1)
    if len(parts) > 2 or not 12 <= len(parts[0]) < h * .7:
        return None
    lines = []
    for part in parts:
        top, bottom = int(part[0]), int(part[-1]) + 1
        cols = np.flatnonzero((pixels[top:bottom] > 80).any(axis=0))
        row = pixels[top:bottom, int(cols[0]):int(cols[-1]) + 1]
        strip = np.pad(row, 4)
        image = Image.fromarray(255 - strip).convert("RGB")
        result = ocr.read(image, single_line=True)
        if not result or not result[0].text.strip():
            break
        line = result[0]
        if lines and not re.fullmatch(r"\(.+\)", normalize("NFKC", line.text.strip())):
            break
        if not line.text.isascii():
            # Check stylized kana against the isolated glyphs. A tighter
            # crop can separate adjacent strokes lost to anti-aliasing.
            corrected = _outlined_title(image, strip >= 100, 0, line.text, line.score, ocr)
            if not corrected or corrected[1] < .92:
                tight = np.pad(row, 1)
                retry = _outlined_title(image.crop((3, 3, image.width - 3, image.height - 3)),
                                        tight >= 51, 0, line.text, line.score, ocr)
                if retry and (not corrected or retry[0] == corrected[0] and retry[1] > corrected[1]):
                    corrected = retry
            if corrected:
                line = replace(line, text=corrected[0], score=corrected[1])
        lines.append(line)
    text = " ".join(line.text.strip() for line in lines)
    if lines and not _control(text):
        return text, min(line.score for line in lines), caption_preview([_button_strip(button, page["source"])])


def program_caption(button, page, ocr, pages=()):
    """Read a whole program. A Play All control can take the name of its incoming page link."""
    if colored := _colored_caption(button, page, ocr):
        return colored
    lines = page.get("lines", ())
    words = "".join(line.text for line in button_lines(button, lines))
    if "".join(normalize("NFKC", words).upper().split()) in ("ALLPLAY", "PLAYALL"):
        links = {}
        for source in pages:
            if source["id"] == page["id"]:
                continue
            for group in source["bogs"]:
                for link in group["buttons"]:
                    destinations = {dst for op, _, dst in struct.iter_unpack(">III", link["commands"])
                                    if op == 0x51c00003}
                    if destinations == {0x80000000 | page["id"]}:
                        text, score, preview = program_caption(link, source, ocr)
                        if text:
                            links[text] = text, score, preview
        return next(iter(links.values())) if len(links) == 1 else ("", 0, "")
    text, _, score = button_text(button, lines, ocr=ocr)
    if not text and (retry := read_button_title(button, page, ocr)):
        text, _, score, preview = retry
        return text, score, preview
    return text, score, button_preview(button, page)


def igs_page_names(pages, threshold):
    """Name authored pages by their incoming buttons or an unambiguous page heading."""
    links = {}
    names = {}
    for page in pages:
        lines = [b for b in page.get("lines", ()) if b.score * 100 >= threshold]
        if not lines:
            continue
        for group in page["bogs"]:
            for button in group["buttons"]:
                commands = button["commands"]
                if len(commands) != 12 or int.from_bytes(commands[:4], "big") != 0x51c00003:
                    continue
                dst = int.from_bytes(commands[8:], "big")
                if not dst & 0x80000000 or dst & 0x7fffffff == page["id"]:
                    continue
                x, y = button["x"], button["y"]
                width, height = button.get("size", (0, 0))
                boxes = [b for b in lines if x <= (b.left + b.right) / 2 < x + width
                         and y <= (b.top + b.bottom) / 2 < y + height]
                if len(boxes) == 1 and any(c.isalpha() for c in boxes[0].text):
                    links.setdefault(dst & 0x7fffffff, set()).add(boxes[0].text)
        # The selected tab can open one page per episode, all labelled "Chapter".
        # Use that page's own heading before the common link name.
        if len(lines) > 6 and any(b.text.upper() in ("EPISODES", "EPISODE") for b in lines):
            # Several tabs can jump to the same chapter screen. A lone
            # readable tab must not name the whole collection.
            names[page["id"]] = next(b.text for b in lines if b.text.upper() in ("EPISODES", "EPISODE"))
            if any(b.text.upper() == "CHAPTER" for b in lines) and any(
                    b.text.upper() in ("OPENING", "ENDING") for b in lines):
                names[page["id"]] = "CHAPTER"
            continue
        headings = list(episode_headings(lines, in_button=True))
        quoted = [b.text for b in lines if _unquote(b.text) != b.text]
        ordinals = [h[4] for b in lines if (h := ordinal_heading(b))]
        if len(headings) == 1 and len(ordinals) <= 1:
            _, _, text, _, label = headings[0]
            names[page["id"]] = " ".join(filter(None, (label, text)))
        elif len(quoted) == 1:
            names[page["id"]] = _unquote(quoted[0])
        elif len(ordinals) == 1:
            names[page["id"]] = ordinals[0]
        elif len(lines) == 1 and len(lines[0].text) > 1 and not _control(lines[0].text):
            names[page["id"]] = lines[0].text
    for page_id, labels in links.items():
        if len(labels) == 1:
            text = next(iter(labels))
            if text.casefold() in ("special", "extra", "extras", "bonus", "setup", "script", "trailer 30sec"):
                names[page_id] = text
            elif not _control(text) or text.casefold() in ("chapter", "chapters"):
                names.setdefault(page_id, text)
    return names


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
