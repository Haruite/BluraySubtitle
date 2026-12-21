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
    labels = menu_vocabulary().get("labels", {})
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
                    text = text.rstrip(closing)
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


def ordinal_heading(line):
    """Only an explicit printed episode number can stand in for a missing title."""
    pattern = menu_vocabulary().get("episode")
    if pattern and line.score >= .75:
        match = re.fullmatch(pattern, normalize("NFKC", line.text), re.I)
        if match and not match[3].strip():
            return (replace(line, preview=caption_preview([line])), _episode_number(match[1] or match[2]),
                    "", line.score, line.text.strip())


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


def item_heading(boxes, *, index=False, linked=None, ocr=None):
    """Read one isolated heading after its chapter controls have been matched to a PlayItem."""
    if not boxes:
        return None
    headings = list(episode_headings(boxes, in_button=True, ocr=ocr))
    if len(headings) == 1:
        return headings[0]
    if len(boxes) != 1:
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
                           (match := re.fullmatch(menu_vocabulary()["episode"], normalize("NFKC", b.text), re.I))]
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


def button_text(button, lines, mark=None, *, ocr=None):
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
    score = min(b.score for b in boxes)
    if separator := menu_vocabulary().get("episode_range_separator"):
        if re.search(separator, text):
            # A printed range between two episode ordinals has a wave dash.
            if score < .92 and (retry := _read_strip(ocr, boxes)):
                if normalize("NFKC", retry.text) == normalize("NFKC", text):
                    score = max(score, retry.score)
            text = re.sub(separator, chr(0xff5e), text)
    return text, label, score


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
