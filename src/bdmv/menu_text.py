"""Read short, horizontal bitmap captions printed in HDMV interactive graphics."""

from dataclasses import replace
from difflib import SequenceMatcher
from functools import lru_cache
import json
import re
import struct
from unicodedata import category, normalize, numeric

import numpy as np

from src.core.app_config import application_support_directory
from .menu_ocr import Line, _preview_png, caption_image, caption_preview, numbered_preview, option_preview, vertical_option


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
    # Letter spacing on a tab can split a single navigation word.
    if re.fullmatch(r"[a-zA-Z](?:\s+[a-zA-Z]){2,}", text):
        text = "".join(text.split())
    return (not any(c.isalpha() for c in text)
            or text.strip("[] ").replace(" ", "").upper().endswith(tuple(menu_vocabulary().get("play_all", ())))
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
    # Several separately quoted stories on one line must keep their outer delimiters.
    if (len(text) > 2 and ord(text[0]) in (0x300c, 0x300e) and ord(text[-1]) == ord(text[0]) + 1
            and text[-1] not in text[1:-1]):
        return text[1:-1].strip()
    return text


def _correct_ordinal(text):
    # Katakana and kanji can share a glyph. Correct only the numeral in a
    # complete ordinal, never the spelling of the title that follows it.
    vocabulary = menu_vocabulary()
    fixed = text.translate(str.maketrans(vocabulary.get("ordinal_lookalikes", {})))
    if fixed != text and (pattern := vocabulary.get("episode")) and (prefix := re.match(pattern, fixed, re.I)):
        return fixed[:prefix.start(3)] + text[prefix.start(3):]
    return text


def numbered_caption(text):
    """Split an already matched menu caption without folding the spelling of its title."""
    text = text.lstrip(" \u25a0\u25b6\u25b8\u25ba")
    pattern = menu_vocabulary().get("episode")
    if not pattern:
        return None
    match = re.fullmatch(pattern, text, re.I)
    if not match:
        text = normalize("NFKC", text)
        # A circular leading zero is sometimes read as an ideographic zero.
        text = re.sub(r"^#\s*\u3007(?=\d)", "#0", text)
        match = re.fullmatch(pattern, text, re.I)
    if match and (number := _episode_number(match[1] or match[2])):
        label = text[:match.start(3)].strip()
        title = _unquote(match[3].strip())
        if match[2] and re.match(r"[.][^\d.]", title):
            label += "."
            title = title[1:].lstrip()
        elif match[2] and title.startswith("_") and (quoted := title[1:].strip()) != _unquote(quoted):
            title = _unquote(quoted)
        if not any(c in title for c in "\u300d\u300f"):
            title = title.lstrip("\u300c\u300e")
        return number, label, title


def quoted_item_captions(texts, *, minimum=3):
    """Recognize a shared local counter before a run of individually quoted titles."""
    readings = []
    units = set()
    for i, text in enumerate(texts):
        match = re.fullmatch(r"([^\W_]+)\s*([\u300c\u300e].+[\u300d\u300f])", text)
        if not match or (caption := _unquote(match[2])) == match[2]:
            return ()
        label = match[1]
        split = next((j for j, c in enumerate(label) if not c.isnumeric()), len(label))
        if (not split and i) or split == len(label):
            return ()
        units.add(label[split:])
        number = _episode_number(label[:split]) if split else 0
        # A clipped leading numeral need not hide the title. Do not invent it.
        readings.append((number, label if number else "", caption))
    numbers = [n for n, _, _ in readings if n]
    if len(units) == 1 and len(numbers) >= minimum and all(b == a + 1 for a, b in zip(numbers, numbers[1:])):
        return readings
    return ()


def quoted_program_captions(titles):
    """Match a shared ordinal around consecutive numbers and quoted titles."""
    readings = []
    units = set()
    for i, t in enumerate(titles):
        match = re.fullmatch(r"([^\W_]+)\s*([\u300c\u300e].+[\u300d\u300f])", t.text)
        if not match or (caption := _unquote(match[2])) == match[2]:
            return ()
        label = match[1]
        digits = [j for j, c in enumerate(label) if c.isnumeric()]
        if not digits:
            # A separately named finale has no printed number.
            if i != len(titles) - 1 or len(units) != 1 or not label.endswith(next(iter(units))[1]):
                return ()
            readings.append((0, label, caption))
            continue
        a, b = digits[0], digits[-1] + 1
        if not a or b == len(label) or not label[a:b].isnumeric():
            return ()
        units.add((label[:a], label[b:]))
        readings.append((_episode_number(label[a:b]), label, caption))
    numbers = [n for n, _, _ in readings if n]
    if len(units) == 1 and len(numbers) >= 3 and all(b == a + 1 for a, b in zip(numbers, numbers[1:])):
        return readings
    return ()


def item_counters(titles):
    """Read an unfamiliar local counting unit only in a complete item index."""
    parts = []
    units = set()
    for title in titles:
        words = title.text.split(maxsplit=1)
        if len(words) != 2 or not words[0].isalpha():
            return ()
        label, text = words
        digits = [i for i, c in enumerate(label) if c.isnumeric()]
        if not digits:
            return ()
        a, b = digits[0], digits[-1] + 1
        if not label[a:b].isnumeric() or not label[b:]:
            return ()
        units.add((label[:a], label[b:]))
        parts.append((_episode_number(label[a:b]), label, text))
    if (len(units) == 1 and len(parts) >= 3 and all(b[0] == a[0] + 1 for a, b in zip(parts, parts[1:]))
            and len({t for _, _, t in parts}) == len(parts)):
        return parts
    return ()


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


def numbered_cursor(button, stop, lines):
    """Read the number beside a row cursor and the centered caption below it."""
    w, h = button.get("size", (0, 0))
    x, y = button["x"] + w, button["y"] + h / 2
    if not w or not h:
        return
    numbers = [l for l in lines if l.top <= y <= l.bottom and abs(l.left - x) <= w
               and l.score >= .92 and 1 <= len(l.text) <= 3 and l.text.isdecimal()]
    if len(numbers) != 1 or not int(numbers[0].text):
        return
    label, = numbers
    center = (label.left + label.right) / 2
    below = [l for l in lines if label.bottom < (l.top + l.bottom) / 2 < stop and l.left < center < l.right]
    if len(below) == 1 and not _control(below[0].text):
        return counter_heading(label, int(label.text), below[0])
    return counter_heading(label, int(label.text))


def aligned_heading(lines, ocr):
    """Match a right-aligned episode counter and title on a chapter still."""
    if len(lines) == 3:
        a, b, title = sorted(lines, key=lambda t: t.top)
        label, number = sorted((a, b), key=lambda t: t.left)
        if not number.text.isdecimal() or min(label.bottom, number.bottom) <= max(label.top, number.top):
            return
        label = replace(label, text=label.text + " " + number.text, right=number.right,
                        score=min(label.score, number.score))
    elif len(lines) == 2:
        label, title = sorted(lines, key=lambda t: t.top)
    else:
        return
    height = label.bottom - label.top
    if (title.top < label.bottom - height / 3 or title.top - label.bottom > height
            or abs(title.right - label.right) > height * 2 or title.score < .75 or _control(title.text)):
        return
    heading = ordinal_heading(label)
    if not heading:
        # A detached last digit can lie just outside the detected text.
        retry = _read_strip(ocr, [label], 0, height)
        if retry and retry.score >= .92:
            heading = ordinal_heading(retry)
    if heading:
        return counter_heading(heading[0], heading[1], title)


def _repeated_tab(lines, top, left, right):
    """Match the active tab to its second appearance beside a chapter panel title."""
    tabs = [line for line in lines if line.right < left and line.bottom < top and line.score >= .92]
    row = sorted((line for line in lines if left <= line.left < line.right <= right and line.bottom < top),
                 key=lambda line: line.left)
    if len(tabs) != 1 or not 1 <= len(row) <= 2 or max(t.top for t in row) >= min(t.bottom for t in row):
        return
    label = tabs[0].text
    counter = re.fullmatch(r"[^\W\d_]+[. ]+(\d{1,4})", normalize("NFKC", label))
    if not counter and not (label.isalpha() and len(label) >= 2 and row[0].text == label):
        return
    if len(row) == 2 and row[0].text == label:
        text = row[1].text
    elif len(row) == 1 and row[0].text.startswith(label):
        text = row[0].text[len(label):].strip()
    else:
        return
    if text and not text[0].isdecimal() and not _control(text):
        line = replace(row[0], preview=caption_preview(row))
        return line, int(counter[1]) if counter else 0, text, min(t.score for t in [*tabs, *row]), label


def _counter_column(page, left, top, ocr):
    """Match the only non-link in a numbered tab column with its quoted banner."""
    tabs = sorted((b for group in page["bogs"] for b in group["buttons"]
                   if b.get("size") and b["x"] + b["size"][0] == left and b["commands"]), key=lambda b: b["y"])
    links = {b.get("page_link") for b in tabs}
    if (len(tabs) < 3 or len(links) != len(tabs) or None not in links
            or len({b["x"] for b in tabs}) != 1 or tabs[0]["y"] != top):
        return
    lines = page["lines"]
    labels = set()
    for i, button in enumerate(tabs):
        boxes = button_lines(button, lines)
        if len(boxes) != 1 or boxes[0].score < .75:
            return
        line, = boxes
        match = re.fullmatch(r"([^\W\d_]+)(\d{1,4})([^\W\d_]+)", normalize("NFKC", line.text))
        if not match:
            return
        labels.add((match[1], int(match[2]) - i, match[3]))
        if button.get("page_link") is None:
            active, number = line, int(match[2])
    if len(labels) != 1 or not number:
        return
    banners = [t for t in lines if left <= t.left and 0 <= top - t.bottom < t.bottom - t.top
               and t.score >= .75 and t.text.startswith(("\u300c", "\u300e"))]
    if len(banners) != 1:
        return
    banner, = banners
    if active.score < .92:
        pad = (active.bottom - active.top) // 3
        retry = _read_strip(ocr, [active], pad, pad)
        if retry and retry.text == active.text and retry.score > active.score:
            active = retry
    text = _unquote(banner.text)
    if text == banner.text:
        # Keep the counter alone unless a second crop confirms the full
        # reading and the missing closing delimiter.
        text = ""
        for scale in (1, 1.5):
            retry = _read_strip(ocr, [banner], 3, 3, scale=scale)
            if (retry and retry.score >= .92 and retry.text[:-1] == banner.text
                    and _unquote(retry.text) != retry.text):
                banner, text = retry, _unquote(retry.text)
                break
    return replace(banner, preview=caption_preview([banner])), number, text, min(active.score, banner.score), active.text


def _chapter_footer(label, title, left, right, ocr):
    """Read the two centered rows under a grid. The full page cycle must confirm the sequence."""
    center = (label.left + label.right) / 2
    height = label.bottom - label.top
    if (not left < center < right or not title.left < center < title.right or title.score < .75
            or abs(label.bottom - title.top) >= height / 2 or _control(title.text)):
        return
    ordinal = ordinal_heading(label)
    if not ordinal and label.text.isalpha() and label.score >= .92:
        # A detached final digit can be joined to the prefix as a letter.
        # Require two isolated readings and a valid complete counter.
        glyph = replace(label, left=label.right - height)
        digit = _read_strip(ocr, [glyph])
        if digit and digit.score >= .95 and len(digit.text) == 1 and digit.text.isdecimal():
            retry = _read_strip(ocr, [glyph], 3, 3, scale=1.25)
            if retry and retry.text == digit.text and retry.score >= .95:
                label = replace(label, text=label.text[:-1] + " " + digit.text,
                                score=min(label.score, digit.score, retry.score))
                ordinal = ordinal_heading(label)
    if not ordinal or label.score < .92:
        return
    # Keep the original artwork with the ordinal if the stylized name
    # cannot be confirmed independently from its own strip.
    check = _read_strip(ocr, [title], 3, 3)
    if check and check.score >= .92:
        other = title if check.text == title.text else _read_strip(ocr, [title], scale=1.25)
        if other and other.score >= .92 and other.text == check.text and not _control(check.text):
            return counter_heading(label, ordinal[1], replace(other, score=min(other.score, check.score)))
    return replace(label, preview=caption_preview([label, title])), ordinal[1], "", label.score, label.text


def still_button_caption(button, lines):
    """Match the origin of a transparent highlight to its printed line."""
    x, y = button["x"], button["y"]
    choices = [t for t in lines if t.score >= .75 and t.top <= y < t.bottom
               and abs(x - t.left) <= (t.bottom - t.top) / 2]
    if len(choices) == 1:
        return choices[0]


def submenu_heading(button, page):
    """Read an episode selector which opens a separate chapter menu."""
    lines = page.get("lines", ())
    if button.get("size"):
        captions = button_lines(button, lines)
        if len(captions) == 1 and captions[0].score >= .92:
            line, = captions
            match = re.fullmatch(r"(([0-9]{1,4})[.])\s*(\D\w.*)", normalize("NFKC", line.text))
            if match and int(match[2]):
                return line, int(match[2]), match[3], line.score, match[1]
        return
    line = still_button_caption(button, lines)
    if line and line.score >= .92 and (heading := ordinal_heading(line)):
        height = line.bottom - line.top
        titles = [t for t in lines if abs(t.top - line.bottom) < height / 3 and abs(t.left - line.left) < height / 2
                  and t.score >= .75 and not ordinal_heading(t) and not _control(t.text, chapter=True)]
        if len(titles) == 1:
            title, = titles
            # A common title can wrap onto a distinguishing part name.
            tail = [t for t in lines if abs(t.top - title.bottom) < height / 3 and abs(t.left - title.left) < height / 2
                    and t.score >= .85 and abs(t.bottom - t.top - height) < height / 4
                    and not ordinal_heading(t) and not _control(t.text, chapter=True)]
            if len(tail) > 1:
                return
            return (replace(line, preview=caption_preview([line, title, *tail])), heading[1],
                    " ".join(t.text for t in (title, *tail)), min(t.score for t in (line, title, *tail)), heading[4])


def side_panel_caption(page, keys, ocr):
    """Read the isolated title to the left of a chapter column or strip."""
    left = min(b["x"] for b in keys)
    top = min(b["y"] for b in keys)
    bottom = max(b["y"] + b["size"][1] for b in keys)
    source = page.get("source")
    if len({b["x"] for b in keys}) == 1:
        lines = [t for t in page.get("lines", ()) if t.right < left and top <= t.top < t.bottom <= bottom]
        rows = list(text_rows(lines))
        if not 1 <= len(rows) <= 2:
            return
        bands = []
        for row in rows:
            band = row[0] if len(row) == 1 else _read_strip(ocr, row, 4, 4)
            if not band or band.score < .85 or _control(band.text, chapter=True):
                return
            bands.append(band)
        if len(bands) == 2 and not bands[0].left <= bands[1].left < bands[0].right:
            return
        return " ".join(t.text for t in bands), min(t.score for t in bands), caption_preview(bands)
    if (source and len({b["y"] for b in keys}) == 1 and left - source[1] >= 3 * (bottom - top)
            and sum(chapter_label(t.text) for t in page.get("lines", ()) if t.left >= left
                    and top <= (t.top + t.bottom) / 2 <= bottom) >= 3):
        # Art behind the caption can suppress the full-page detector.
        box = Line("", 0, source[1], top, left - 5, bottom, source)
        line = _read_strip(ocr, [box])
        if line and line.score >= .75:
            match = re.fullmatch(r"([0-9]{1,4})([^\W\d_])\s*(\S.*)", line.text)
            if match and any(t.text.startswith(match[1]) and len(t.text) == len(match[1]) + 1
                             for t in page["lines"] if bottom <= t.top < bottom + bottom - top):
                return line.text, line.score, caption_preview([line])


def chapter_panel_heading(page, linked, controls, ocr=None):
    """Match the active static heading around one group of chapter controls."""
    lines = page.get("lines", ())
    if not lines or any(not b.get("size") for b in controls):
        return
    top = min(b["y"] for b in controls)
    left = min(b["x"] for b in controls)
    bottom = max(b["y"] + b["size"][1] for b in controls)
    # A two-row chapter grid can carry its own number and a quoted
    # title above the keys, even when sibling tabs run together.
    if len(controls) >= 4 and len({b["y"] for b in controls}) == 2:
        right = max(b["x"] + b["size"][0] for b in controls)
        above = [t for t in lines if 0 <= top - t.bottom <= t.bottom - t.top and left <= t.left < t.right <= right
                 and t.score >= .92 and _unquote(t.text) != t.text]
        if len(above) == 1:
            line, = above
            height = line.bottom - line.top
            numbers = [h for t in lines if t.top < line.top and abs(t.bottom - line.top) <= height / 3
                       and abs(t.left + t.right - line.left - line.right) <= height
                       and (h := ordinal_heading(t)) and t.score >= .92]
            if len(numbers) == 1 and (not linked or not linked[1] or numbers[0][1] == linked[1]):
                upper, number, _, score, label = numbers[0]
                return (replace(upper, preview=caption_preview([upper, line])), number, _unquote(line.text),
                        min(score, line.score), label)
    if (linked and linked[1] and not linked[2] and len(controls) >= 3
            and len({b["x"] for b in controls}) == 1 and (pattern := menu_vocabulary().get("short_ordinal"))):
        # The selected tab is painted into the panel. Match its number
        # to the link on a sibling page, where it is still actionable.
        right = max(b["x"] + b["size"][0] for b in controls)
        tabs = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b["y"] < top
                and b.get("page_link") is not None and left <= b["x"] < right]
        counters = [(t, _episode_number(m[2])) for t in lines if t.bottom <= top and t.score >= .75
                    and left < (t.left + t.right) / 2 < right and (m := re.fullmatch(pattern, t.text)) and not m[3]]
        if (tabs and len(counters) == len(tabs) + 1 and len({b["page_link"] for b in tabs}) == len(tabs)
                and len({b["y"] for b in tabs}) == 1):
            counters.sort(key=lambda t: t[0].left)
            active = [(t, n) for t, n in counters if not any(
                b["x"] <= (t.left + t.right) / 2 < b["x"] + b["size"][0]
                and b["y"] <= (t.top + t.bottom) / 2 < b["y"] + b["size"][1] for b in tabs)]
            limit = max(c.bottom for c, _ in counters)
            captions = sorted((t for t in lines if limit <= t.top < t.bottom <= top
                               and left <= (t.left + t.right) / 2 < right), key=lambda t: t.top)
            if (len(active) == 1 and active[0][1] == linked[1]
                    and len({n - i for i, (_, n) in enumerate(counters)}) == 1 and 1 <= len(captions) <= 2
                    and all(t.score >= .85 and not _control(t.text) for t in captions)
                    and all(a.top < b.top and b.bottom > a.bottom for a, b in zip(captions, captions[1:]))):
                preview = caption_preview([active[0][0], *captions])
                return (replace(active[0][0], preview=preview), linked[1], " ".join(t.text for t in captions),
                        min(linked[3], *(t.score for t in captions)), linked[4])
    if linked and linked[1] and not linked[2] and len(controls) >= 3:
        # A small two-line heading can sit immediately to the left
        # of the first key in a vertical chapter list. Require both
        # lines to share an axis and the ordinal to come from its tab.
        first = min(controls, key=lambda b: b["y"])
        if max(b["x"] for b in controls) < min(b["x"] + b["size"][0] for b in controls):
            height = max(b["size"][1] for b in controls)
            side = sorted((t for t in lines if top - 2 * height <= t.top <= top
                           and first["x"] - height <= t.right <= first["x"] + height / 2
                           and t.score >= .8 and not chapter_label(t.text)), key=lambda t: t.top)
            if len(side) == 2:
                upper, lower = side
                if min(upper.score, lower.score) < .88:
                    # A closing quotation mark beside the next button
                    # can depress confidence. Verify the entire line,
                    # allowing only the outer punctuation to disappear.
                    if _unquote(upper.text + lower.text) != upper.text + lower.text:
                        retry = _read_strip(ocr, [lower], 4, 4)
                        if retry and retry.text == lower.text[:-1] and retry.score > lower.score:
                            lower = replace(lower, score=retry.score)
                if (min(upper.score, lower.score) >= .88 and height / 2 <= lower.top - upper.top <= height * 1.25
                        and abs(upper.left + upper.right - lower.left - lower.right) < height):
                    text = (upper.text + lower.text).strip("\u300c\u300d")
                    return (replace(upper, preview=caption_preview(side)), linked[1], text,
                            min(linked[3], upper.score, lower.score), linked[4])
        # A bilingual banner may repeat the selected title above its
        # translation. Only use the larger, explicitly quoted line.
        above = [t for t in lines if t.bottom <= top and t.score >= .92 and _unquote(t.text) != t.text]
        if len(above) == 1:
            line, = above
            translations = [t for t in lines if line.bottom <= t.top < t.bottom <= top
                            and t.bottom - t.top < .7 * (line.bottom - line.top)
                            and line.left <= (t.left + t.right) / 2 <= line.right]
            if len(translations) == 1:
                return replace(line, preview=caption_preview([line])), linked[1], _unquote(line.text), line.score, linked[4]
    if len(controls) >= 3 and len({b["y"] for b in controls}) == 1:
        right = max(b["x"] + b["size"][0] for b in controls)
        # A horizontal tab bar can keep every episode number visible.
        # The linked tab selects the centered banner above that bar.
        if linked and linked[1] and not linked[2]:
            # A row of tabs below the chapter strip can select the
            # title beside it. Exclude small readings above the title.
            below = [o for t in lines if bottom <= t.top <= bottom + t.bottom - t.top and (o := ordinal_heading(t))]
            if (len(below) >= 2 and sum(t[1] == linked[1] for t in below) == 1
                    and max(t[0].top for t in below) < min(t[0].bottom for t in below)):
                side = [t for t in lines if t.right < left and left - t.right <= 2 * (bottom - top)
                        and t.top <= top < t.bottom and t.score >= .75 and not _control(t.text, chapter=True)]
                if len(side) == 1:
                    line, = side
                    # A panel can repeat the active tab's ordinal.
                    # Never prepend it twice or borrow a sibling title.
                    parts = numbered_caption(line.text)
                    if not parts or parts[0] == linked[1]:
                        return (replace(line, preview=caption_preview([line])), linked[1],
                                parts[2] if parts else line.text, min(linked[3], line.score), linked[4])
            tabs = [o for line in lines if line.bottom <= top and (o := ordinal_heading(line))]
            if len(tabs) >= 2 and sum(t[1] == linked[1] for t in tabs) == 1:
                bar = min(t[0].top for t in tabs)
                rows = list(text_rows([t for t in lines if 0 <= bar - t.bottom < t.bottom - t.top]))
                if len(rows) == 1:
                    row, = rows
                    height = max(t.bottom - t.top for t in row)
                    if (abs(row[0].left + row[-1].right - left - right) <= height
                            and all(b.left - a.right < height for a, b in zip(row, row[1:]))):
                        title = row[0] if len(row) == 1 else None
                        if not title or title.score < .92:
                            # A gap between boxes can be read as punctuation.
                            # Only accept a strip that reproduces every glyph.
                            pad = height // 6
                            retry = _read_strip(ocr, row, pad, pad, scale=1.25 if len(row) > 1 else 1)
                            printed = normalize("NFKC", "".join(t.text for t in row))
                            if retry and "".join(normalize("NFKC", retry.text).split()) == "".join(printed.split()):
                                title = retry
                        if title and title.score >= .92 and not _control(title.text):
                            return (replace(title, preview=caption_preview(row)), linked[1], _unquote(title.text),
                                    min(linked[3], title.score), linked[4])
        if heading := _repeated_tab(lines, top, left, right):
            return heading
    # A tall first chapter key can enclose a centered episode heading,
    # its wrapped title and the label of the first chapter itself.
    if len(controls) >= 3 and len({b["x"] for b in controls}) == 1:
        if not linked and (heading := _counter_column(page, left, top, ocr)):
            return heading
        first, *rest = sorted(controls, key=lambda b: b["y"])
        if first["size"][1] >= 3 * max(b["size"][1] for b in rest[:-1]):
            boxes = sorted(button_lines(first, lines), key=lambda t: t.top)
            if (3 <= len(boxes) <= 4 and chapter_label(boxes[-1].text)
                    and (ordinal := ordinal_heading(boxes[0], in_button=True))):
                label, *title, _ = boxes
                height = label.bottom - label.top
                center = (label.left + label.right) / 2
                if (0 <= title[0].top - label.bottom <= height and boxes[-1].top > title[-1].bottom + height
                        and all(t.left < center < t.right and not _control(t.text) for t in title)):
                    text = "".join(t.text for t in title)
                    score = min(t.score for t in boxes[:-1])
                    return replace(label, preview=caption_preview(boxes[:-1])), ordinal[1], text, score, ordinal[4]
    # The current episode tab may also be the only return key below
    # a row of chapter buttons. Require both lines inside that key.
    others = [b for g in page["bogs"] for b in g["buttons"] if b["commands"] and b not in controls]
    if len(others) == 1 and len(controls) >= 3 and len({b["y"] for b in controls}) == 1:
        key, = others
        if key.get("page_link") is not None and key.get("size") and key["y"] >= bottom:
            boxes = sorted(button_lines(key, lines), key=lambda line: line.top)
            if len(boxes) == 2:
                line, title = boxes
                ordinal = ordinal_heading(line, in_button=True)
                if not ordinal and ocr:
                    pad = round((line.bottom - line.top) / 3)
                    retry = _read_strip(ocr, [line], pad, pad)
                    if retry and retry.score >= .92:
                        ordinal = ordinal_heading(retry)
                if (ordinal and line.top < title.top and title.score >= .75 and not _control(title.text)
                        and max(line.left, title.left) < min(line.right, title.right)):
                    return counter_heading(ordinal[0], ordinal[1], title)
    if len(controls) >= 3 and len({b["y"] for b in controls}) > 1:
        footer = sorted((t for t in lines if t.top >= bottom), key=lambda t: t.top)
        if len(footer) == 2:
            right = max(b["x"] + b["size"][0] for b in controls)
            if heading := _chapter_footer(*footer, left, right, ocr):
                return heading
    captions = []
    for group in page["bogs"]:
        for button in group["buttons"]:
            if (button["commands"] or button["id"] != group.get("enabled") or not button.get("size")
                    or button["y"] + button["size"][1] > top and button["x"] + button["size"][0] > left):
                continue
            boxes = button_lines(button, lines)
            # A persistent tab list can put an inactive number on the same
            # baseline as the quoted title. Use the incoming tab for its
            # ordinal and only the enabled banner above the chapter column.
            if linked and linked[4] and not linked[2] and len(controls) >= 3:
                tab = linked[0]
                w, h = button["size"]
                if (tab.right < button["x"] <= left < button["x"] + w
                        and 0 <= top - button["y"] - h <= 2 * h
                        and max(b["x"] for b in controls) - left < min(b["size"][1] for b in controls)):
                    line = boxes[0] if len(boxes) == 1 else _read_strip(ocr, [_button_strip(button, page.get("source"))])
                    if line and line.score >= .75 and (title := _unquote(line.text)) and title != line.text:
                        captions.append((replace(line, preview=caption_preview([line])), linked[1], title,
                                         min(line.score, linked[3]), linked[4]))
                        continue
            if len(boxes) != 1:
                continue
            line, = boxes
            if _control(line.text):
                continue
            if linked and linked[1] and not linked[2] and len(group["buttons"]) > 1:
                # The ordinal is printed on the incoming tab. The selected
                # layer of this page supplies only the name.
                captions.append((line, linked[1], line.text, min(line.score, linked[3]), linked[4]))
                continue
            if line.score < .75:
                continue
            pattern = menu_vocabulary().get("short_ordinal")
            if pattern and (m := re.fullmatch(pattern, line.text)) and m[3].strip():
                captions.append((line, _episode_number(m[2]), m[3].strip(), line.score, m[1]))
                continue
            # Series with unnumbered titles can put a banner directly
            # over a vertical stack of chapter keys. Never accept it alone.
            width, height = button["size"]
            if (button["x"] == left and 0 <= top - button["y"] - height < height // 2
                    and all(b["x"] == left and b["size"][0] < width // 2 for b in controls)
                    and len({l.text for l in lines if l.score >= .92 and top <= l.top < bottom
                             and chapter_label(l.text)}) >= 3):
                captions.append((line, 0, line.text, line.score, ""))
                continue
            # A single active tab beside the list can supply the ordinal
            # for a static banner touching the top of the chapter grid.
            if (button["y"] + height == top and len(controls) >= 3
                    and all(button["x"] - height / 4 <= b["x"] and
                            b["x"] + b["size"][0] <= button["x"] + width + height / 4 for b in controls)):
                tabs = [o for b in lines if b.right < left and top - height <= b.top < bottom
                        and (o := ordinal_heading(b))]
                if len(tabs) == 1 and not chapter_label(line.text):
                    captions.append(counter_heading(tabs[0][0], tabs[0][1], line))
                    continue
            # A local counter is meaningful only if the matching ordinal
            # also occurs in the numbered tabs of this page.
            label, sep, title = normalize("NFKC", line.text).partition(":")
            if sep and title.strip():
                for tab, number, _ in chapter_counters(lines):
                    if normalize("NFKC", tab.text).replace(" ", "") == label.replace(" ", ""):
                        captions.append((line, number, title.strip(), min(line.score, tab.score), label))
    if len(captions) == 1:
        return captions[0]
    # A large footer may identify the current episode while the top
    # edge lists the other tabs. Ignore small pronunciation guides.
    tabs = {o[1] for l in lines if l.bottom <= top and (o := ordinal_heading(l))}
    if not captions and len(tabs) >= 2:
        below = [l for l in lines if l.top >= bottom]
        ordinals = [o for l in below if (o := ordinal_heading(l))]
        if len(ordinals) == 1 and ordinals[0][1] not in tabs:
            label, number, *_ = ordinals[0]
            numbers = tabs | {number}
            titles = [l for l in below if l.top >= label.bottom and l.bottom - l.top >=
                      (label.bottom - label.top) * .8 and l.left < (label.left + label.right) / 2 < l.right]
            if (max(numbers) - min(numbers) + 1 == len(numbers) and len(titles) == 1
                    and not _control(titles[0].text)):
                return counter_heading(label, number, titles[0])


def column_counters(lines, columns, ocr):
    """Confirm a row of aligned numbers above columns of chapter buttons."""
    known = []
    for i, button in enumerate(columns):
        x, y = button["x"], button["y"]
        width, height = button["size"]
        numbers = [line for line in lines if line.score >= .92 and re.fullmatch(r"\d{1,3}", line.text)
                   and x <= (line.left + line.right) / 2 < x + width and 0 < y - line.bottom <= 5 * height]
        if len(numbers) > 1:
            return []
        if numbers:
            known.append((i, numbers[0]))
    if len(known) < min(3, len(columns)):
        return []
    # The detector can drop the narrow leading digit. Retry only the
    # position indicated by an independently corroborated sequence.
    offsets = [int(line.text) - i for i, line in known]
    starts = {v for v in offsets if offsets.count(v) >= min(3, len(columns))}
    if len(starts) != 1 or min(starts) < 1:
        return []
    first = starts.pop()
    anchors = [(i, line) for i, line in known if int(line.text) == first + i]
    top = min(line.top for _, line in anchors)
    height = max(line.bottom - line.top for _, line in anchors)
    if any(line.top - top > height / 2 for _, line in anchors):
        return []
    left = min(line.left - columns[i]["x"] for i, line in anchors)
    width = max(line.right - line.left for _, line in anchors)
    result = dict(anchors)
    for i, button in enumerate(columns):
        if i not in result:
            x = button["x"] + max(0, left - height // 4)
            box = replace(anchors[0][1], left=x, right=x + width + height // 4, top=top, bottom=top + height)
            retry = _read_strip(ocr, [box])
            if (not retry or retry.score < .92 or not re.fullmatch(r"\d{1,3}", retry.text)
                    or int(retry.text) != first + i):
                return []
            result[i] = retry
    return [result[i] for i in range(len(columns))]


def _confirmed_ordinal(line, number, ocr):
    """Check a faint, detached ordinal without including the neighboring caption."""
    height = line.bottom - line.top
    best = line
    for pad in (height // 4, 2 * height // 3):
        if best.score >= .92:
            break
        retry = _read_strip(ocr, [line], pad, pad)
        if retry and retry.score > best.score and (label := ordinal_heading(retry)) and label[1] == number:
            best = retry
    return best


def centered_episode(lines, ocr):
    """Match one centered title row to the detached ordinal above it."""
    labels = [h for line in lines if (h := ordinal_heading(line))]
    if not labels:
        # The digit between the two printed delimiters can be absent
        # from both OCR boxes. Require an actual reading of the whole row.
        for row in text_rows(lines):
            if len(row) != 2 or row[0].text + row[1].text != menu_vocabulary().get("episode_frame"):
                continue
            height = row[0].bottom - row[0].top
            if 0 < row[1].left - row[0].right <= 3 * height:
                retry = _read_strip(ocr, row, height // 4, height // 4)
                if retry and retry.score >= .92 and (label := ordinal_heading(retry)):
                    labels.append(label)
    if len(labels) != 1:
        return
    upper, number, *_ = labels[0]
    height = upper.bottom - upper.top
    rows = []
    for row in text_rows([l for l in lines if 0 <= l.top - upper.bottom <= 2 * height]):
        # A detached final word may have dropped out of the detection.
        # Only extend a single box when the symmetric crop confirms its prefix.
        if (len(row) == 1 and row[0].left < upper.left and upper.right < row[0].right
                and (gap := upper.left + upper.right - row[0].left - row[0].right) > height):
            retry = _read_strip(ocr, row, 0, gap)
            if retry and retry.score >= .92 and len(retry.text) > len(row[0].text) and retry.text.startswith(row[0].text):
                row = [retry]
        if (row[0].left < upper.left and upper.right < row[-1].right
                and abs(row[0].left + row[-1].right - upper.left - upper.right) <= height
                and max(b.bottom - b.top for b in row) >= .75 * height
                and all(b.left - a.right <= height for a, b in zip(row, row[1:]))):
            rows.append(row)
    if len(rows) != 1:
        return
    row, = rows
    title = row[0] if len(row) == 1 else _read_strip(ocr, row)
    if not title or not title.text or chapter_label(title.text):
        return
    if title.score < .92:
        offset = upper.left + upper.right - title.left - title.right
        strip = replace(title, left=title.left + min(0, offset), right=title.right + max(0, offset))
        retry = _read_strip(ocr, [strip])
        if retry and retry.score >= .92 and retry.text and not chapter_label(retry.text):
            pad = (title.bottom - title.top) // 16
            check = _read_strip(ocr, [strip], pad, pad)
            if check and check.score >= .92 and check.text == retry.text:
                title = retry
    return counter_heading(_confirmed_ordinal(upper, number, ocr), number, title)


def stacked_column_headings(lines):
    """Match a row of episode labels with titles centered immediately below them."""
    rows = list(text_rows(lines))
    if len(rows) < 2:
        return []
    labels, titles = rows[-2:]
    if len(labels) < 2 or len(labels) != len(titles):
        return []
    headers = []
    for label, title in zip(labels, titles):
        height = label.bottom - label.top
        if (label.score < .92 or title.score < .75 or _control(title.text) or chapter_label(title.text)
                or abs(title.top - label.bottom) > height / 2
                or abs(title.left + title.right - label.left - label.right) > height
                or not title.left < (label.left + label.right) / 2 < title.right):
            return []
        if ordinal := ordinal_heading(label):
            number = ordinal[1]
        elif (headers and label is labels[-1] and label.text.isalpha() and label.text.endswith(labels[0].text[-1:])
              and _unquote(title.text) != title.text):
            # A finale can use a word in the same position as the other
            # episode numbers. Keep the printed label without inventing an ID.
            number = 0
        else:
            return []
        headers.append(counter_heading(label, number, title))
    return headers


def counter_heading(line, number, title=None):
    boxes = [line, title] if title else [line]
    return (replace(line, preview=caption_preview(boxes)), number, _unquote(title.text) if title else "",
            min(b.score for b in boxes), line.text)


def tab_counter(label, title, ocr):
    """Verify an isolated counter printed directly above a highlighted tab."""
    pattern = r"([^\W\d_]+)\s*(\d{1,4})"
    if match := re.fullmatch(pattern, normalize("NFKC", label.text)):
        return match[1], int(match[2]), label.text
    # The lower edge can include the colored strip behind the title.
    # Require two matching reads before using an otherwise unreadable number.
    height = label.bottom - label.top
    region = replace(label, bottom=min(label.bottom, title.top) - height // 6)
    retry = _read_strip(ocr, [region])
    if retry and retry.score >= .92 and (match := re.fullmatch(pattern, normalize("NFKC", retry.text))):
        check = _read_strip(ocr, [region], height // 4, height // 4)
        if check and check.score >= .92 and check.text == retry.text:
            return match[1], int(match[2]), retry.text


def stacked_tab(button, page, ocr):
    """Read a wrapped tab in isolation when OCR joins text across neighbouring tabs."""
    x, y = button["x"], button["y"]
    w, h = button["size"]
    crop = caption_image(page["source"], x, y, x + w, y + h)
    if crop is None:
        return
    lines = sorted(ocr.read(crop), key=lambda l: l.top)
    pattern = menu_vocabulary().get("chapter_counter")
    if not pattern or len(lines) not in (2, 3):
        return
    label = lines[0]
    counter = re.fullmatch(pattern, normalize("NFKC", label.text))
    title = lines[1:]
    boxes = button_lines(button, page.get("lines", ()))
    if not counter:
        # A clipped counter may be complete on the full page.
        above = [l for l in boxes if l.bottom <= y + h / 2 and re.fullmatch(pattern, normalize("NFKC", l.text))]
        if len(above) != 1:
            return
        if label.top >= h / 4:
            title = lines
        elif not above[0].text.startswith(label.text):
            return
        label = above[0]
        counter = re.fullmatch(pattern, normalize("NFKC", label.text))
    if not counter[1] or label.score < .75:
        return
    number = _episode_number(counter[1])
    preview = button_preview(button, page)
    # A missing lower line can be a single glyph. Retain the tab and
    # episode number rather than suggesting a clipped title as a filename.
    if len(title) != 2 or any(t.score < .75 or _control(t.text) for t in title):
        return number, label.text, "", label.score, preview
    words = []
    for line in title:
        center = max(y, page["source"][2]) + (line.top + line.bottom) / 2
        full = [v for v in boxes if v.top <= center < v.bottom and v.score >= .92 and v.text.startswith(line.text)]
        words.append(full[0] if len(full) == 1 and len(full[0].text) > len(line.text) else line)
    return number, label.text, "".join(t.text for t in words), min(t.score for t in [label, *words]), preview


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


def _read_strip(ocr, boxes, left_pad=0, right_pad=0, *, scale=1):
    """Recheck a split or clipped heading using its original page pixels."""
    if not ocr or not boxes[0].source:
        return None
    line = replace(boxes[0], left=min(b.left for b in boxes) - left_pad, top=min(b.top for b in boxes),
                   right=max(b.right for b in boxes) + right_pad, bottom=max(b.bottom for b in boxes))
    crop = caption_image(line.source, line.left, line.top, line.right, line.bottom)
    if crop is None:
        return None
    if scale != 1:
        crop = crop.resize((max(1, round(crop.width * scale)), crop.height))
    results = ocr.read(crop, single_line=True)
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


def _highlighted_title(line, label, ocr):
    """Read a selected banner whose ordinal, two-line title and status occupy separate cells."""
    if not ocr or not line.source or not label:
        return
    image, x, y = line.source
    height = line.bottom - line.top
    if image.mode != "RGBA" or abs(line.left - x) > height or height < 10:
        return
    # Find the solid band at the ordinal, then its columns below the first line.
    alpha = np.asarray(image.getchannel("A"))
    middle = (line.top + line.bottom) // 2 - y
    column = alpha[:, min(height, image.width - 1)] > 127
    if not 0 <= middle < len(column) or not column[middle]:
        return
    top = np.flatnonzero(~column[:middle])
    bottom = np.flatnonzero(~column[middle:])
    first = int(top[-1]) + 1 if len(top) else 0
    last = middle + int(bottom[0]) if len(bottom) else len(column)
    if not 1.5 * height < last - first < 2.5 * height:
        return
    cols = np.flatnonzero(alpha[(first + 3 * last) // 4] > 127)
    runs = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
    if len(runs) < 2 or not len(runs[0]) or runs[0][0] or len(runs[0]) > 4 * height or len(runs[1]) < 4 * height:
        return
    left, right = x + int(runs[1][0]), x + int(runs[1][-1]) + 1
    split = y + (first + last) // 2
    rows = []
    for start, end in ((first + y, split), (split, last + y)):
        region = replace(line, left=left, right=right, top=start, bottom=end)
        result = _read_strip(ocr, [region])
        if result and result.text:
            if result.score < .85 or numbered_caption(result.text):
                return
            rows.append(result)
    if rows:
        return rows


def printed_episode_line(line):
    """Check ambiguous digits and corner quotes against the printed episode header."""
    frame = menu_vocabulary().get("episode_frame")
    if not frame or not line.text.startswith(frame[0]) or frame[1] not in line.text[1:6]:
        return line
    digits, _, title = line.text[1:].partition(frame[1])
    if not digits.isalnum():
        return line
    quoted = title.lstrip().startswith(("[", "\u300c")) and title.endswith(("]", "J"))
    if not quoted and "7" not in digits and digits.isnumeric():
        return line
    crop = caption_image(line.source, line.left, line.top, line.right, line.bottom)
    if crop is None:
        return line
    import cv2
    _, mask = cv2.threshold(np.asarray(crop.convert("L")), 0, 255, cv2.THRESH_OTSU)
    ink = mask > 0 if mask.mean() < 128 else mask == 0
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8))
    glyphs = sorted((x, y, w, h, i) for i, (x, y, w, h, _) in enumerate(stats[1:], 1) if h >= crop.height / 2)
    if len(glyphs) < len(digits) + 2:
        return line
    chars = list(digits)
    for i, (x, y, w, h, component) in enumerate(glyphs[1:len(digits) + 1]):
        glyph = labels[y:y + h, x:x + w] == component
        # In a square font a one has a vertical stem, while a seven slopes away.
        if (chars[i] == "7" and h / 3 < w < h * .65 and glyph[:, -w // 3:].all(axis=0).any()
                and glyph[0].mean() > .75):
            chars[i] = "1"
        # An eight drawn as two stacked boxes can be read as a nonnumeric character.
        elif (not chars[i].isnumeric() and h / 2 < w < h and glyph[:, (0, -1)].all()
              and cv2.connectedComponents((~glyph).astype(np.uint8))[0] == 3):
            chars[i] = "8"
    if quoted:
        x, y, w, h, component = glyphs[-1]
        if w < h / 2 and _corner(labels[y:y + h, x:x + w][::-1, ::-1] == component):
            title = "\u300c" + title.lstrip()[1:-1] + "\u300d"
    return replace(line, text=frame[0] + "".join(chars) + frame[1] + title)


def _printed_counter(text):
    """Allow a local counter only in a verified series of matching chapter panels."""
    if parsed := numbered_caption(text):
        return parsed
    quoted = re.fullmatch(r"([a-zA-Z]*\s*(\d{1,4}))\s*[\u201c\u300c](.+?)[\u201d\u300d]?", text)
    if quoted:
        return int(quoted[2]), quoted[1], quoted[3]
    first, *rest = text.split(maxsplit=1) or [""]
    if (3 <= len(first) <= 6 and first[0].isalpha() and first[-1].isalpha()
            and all(c.isnumeric() for c in first[1:-1])):
        return _episode_number(first[1:-1]), first, _unquote(rest[0].strip()) if rest else ""


def selector_labels(buttons, page, ocr):
    """Read a complete series of numbered buttons whose counters span OCR boxes."""
    if not ocr or not ocr.enabled or not page.get("source"):
        return
    results = []
    for button in buttons:
        line = _read_strip(ocr, [_button_strip(button, page["source"])])
        if not line or line.score < .8 or not (parts := numbered_caption(line.text)) or not parts[0]:
            return
        results.append((*parts, line.score, caption_preview([line])))
    if len({v[0] - i for i, v in enumerate(results)}) == 1:
        return results


def _corner_inset(line, opening):
    """Measure a corner quote from the opaque strokes, including a leading counter."""
    if not line.source:
        return
    image, x, y = line.source
    if image.mode != "RGBA":
        return
    crop = image.crop((line.left - x, line.top - y, line.right - x, line.bottom - y))
    mask = np.asarray(crop.getchannel("A")) > 212
    if not opening:
        mask = mask[::-1, ::-1]
    columns = np.flatnonzero(mask.any(axis=0))
    if not len(columns):
        return
    left = columns[0]
    if opening:
        gaps = np.flatnonzero(np.diff(columns) > crop.height / 4)
        if not len(gaps):
            return
        left = columns[gaps[0] + 1]
    # The long vertical stroke and the shorter arm must be on the
    # outside and top edges after rotating the closing mark.
    height = int(mask[:, left:left + max(1, crop.height // 6)].sum(axis=0).max())
    width = round(height * .42)
    if height < .4 * crop.height or width < 3 or left + width >= crop.width:
        return
    corner = mask[:, left:left + width]
    top = np.flatnonzero(corner.any(axis=1))[0]
    if (corner[:top + height // 3].sum(axis=1).max() >= .75 * width
            and corner[:, width // 2:].sum(axis=0).min() < height / 3):
        return int(left + width)


def _wrapped_button_titles(buttons, lines, ocr):
    """Read centered numbered titles using both printed quote marks."""
    if len(buttons) < 3 or not ocr or not ocr.enabled:
        return
    rows = []
    for button in buttons:
        boxes = sorted(button_lines(button, lines), key=lambda t: t.top)
        center = 2 * button["x"] + button["size"][0]
        if (not 1 <= len(boxes) <= 5 or any(abs(t.left + t.right - center) > t.bottom - t.top for t in boxes)
                or any(b.top - a.top < (a.bottom - a.top) / 2 for a, b in zip(boxes, boxes[1:]))):
            return
        counter = re.match(r"^((\d{1,4})(?:-(\d{1,4}))?)\s+\S", boxes[0].text)
        if not counter or boxes[0].score < .85 or not int(counter[2]):
            return
        if counter[3] and int(counter[3]) != int(counter[2]) + 1:
            return
        if rows and int(counter[2]) != int(rows[-1][1].split("-")[-1]) + 1:
            return
        rows.append((int(counter[2]), counter[1], boxes))
    if sum(len(boxes) > 1 for _, _, boxes in rows) < 3:
        return
    readings = []
    for number, label, boxes in rows:
        first, last = boxes[0], boxes[-1]
        left, right = _corner_inset(first, True), _corner_inset(last, False)
        if not left or not right:
            return
        words = list(boxes)
        words[0] = replace(first, left=first.left + left)
        words[-1] = replace(words[-1], right=last.right - right)
        for i in {0, len(boxes) - 1}:
            word = _read_strip(ocr, [words[i]])
            if not word or word.score < .8 or not word.text:
                return
            words[i] = word
        text = " ".join(t.text.strip() for t in words)
        score = min(first.score, *(t.score for t in words))
        readings.append((number if label.isdecimal() else 0, label, text, score, caption_preview(boxes)))
    return readings


def paged_button_titles(buttons, lines, ocr=None):
    """Match printed counters and titles to a sequence of episode buttons."""
    if captions := _wrapped_button_titles(buttons, lines, ocr):
        return captions
    if len(buttons) >= 3 and len({b["x"] for b in buttons}) == 1:
        # Some lists print the same abbreviated counter above a longer
        # title inside each button. Require a consecutive run over the
        # item starts, independent of the language of the lower line.
        rows = []
        for button in buttons:
            bands = list(text_rows(button_lines(button, lines)))
            if not 2 <= len(bands) <= 3 or len(bands[0]) != 1:
                break
            label = bands[0][0]
            tag = re.fullmatch(r"([\w.]*?[^\W\d_]\.?\s*)([0-9O]{1,4})", label.text)
            # A bilingual line can be detected as two adjacent boxes.
            boxes = [t for band in bands for t in band]
            height = label.bottom - label.top
            if (not tag or not any(c.isdigit() for c in tag[2]) or min(t.score for t in boxes) < .85
                    or any(abs(b[0].left - label.left) > height or b[-1].right <= label.right
                           or any(abs(x.right - y.left) > height for x, y in zip(b, b[1:])) for b in bands[1:])
                    or any(not a[0].top < b[0].top < a[0].bottom + height / 2 for a, b in zip(bands, bands[1:]))
                    or any(_control(t.text, chapter=True) for t in boxes[1:])):
                break
            rows.append((tag[1].replace("0", "O"), int(tag[2].replace("O", "0")),
                         " ".join(t.text for t in boxes[1:]), boxes))
        else:
            if (rows[0][1] and len({(prefix, n - i) for i, (prefix, n, *_) in enumerate(rows)}) == 1
                    and len({text for _, _, text, _ in rows}) == len(rows)):
                return [(n, str(n), text, min(t.score for t in boxes), caption_preview(boxes))
                        for _, n, text, boxes in rows]
    results = []
    for button in buttons:
        w, h = button["size"]
        if not h or w < 3 * h:
            return
        words = button_lines(button, lines)
        if len(words) != 1 or words[0].score < .75 or _control(words[0].text):
            return
        title, = words
        x, y = button["x"], button["y"]
        counters = [line for line in lines if y - h <= (line.top + line.bottom) / 2 < y
                    and abs(line.left + line.right - 2 * x - w) < w / 3 and line.score >= .9]
        label = ordinal_heading(counters[0]) if len(counters) == 1 else None
        number, tag = (label[1], label[4]) if label else (0, "")
        preview = caption_preview([label[0], title] if label else [title])
        results.append((number, tag, title.text, title.score, preview))
    anchors = [n - i for i, (n, *_) in enumerate(results) if n]
    if len(anchors) >= 2 and len(set(anchors)) == 1:
        return results


def item_button_title(button, lines, ocr):
    """Read the printed episode number and title on a button or beside its cursor."""
    boxes = sorted(button_lines(button, lines), key=lambda t: t.top)
    x, y = button["x"], button["y"]
    w, h = button["size"]
    if not boxes and h / 2 <= w <= h * 1.5:
        # The hit area may only cover the cursor. Require the number
        # and adjacent title to share its baseline and occupy one row.
        row = sorted((t for t in lines if t.left >= x + w and t.top <= y + h / 2 < t.bottom),
                     key=lambda t: t.left)
        for i, (left, right) in enumerate(zip(row, row[1:]), 1):
            if right.left - left.right > h:
                row = row[:i]
                break
        if not 1 <= len(row) <= 2 or row[0].left > x + w + h or row[-1].score < .9 or row[0].score < .85:
            return
        text = " ".join(t.text.strip() for t in row)
        match = re.fullmatch(r"([0-9]{1,4}) +(.+)", text)
        if match and int(match[1]) and not _control(match[2], chapter=True):
            return int(match[1]), match[1], match[2], row[-1].score, caption_preview(row)
        return
    if not boxes or len(boxes) > 3:
        return
    label = boxes[0]
    counter = _printed_counter(label.text)
    if counter and not counter[2]:
        boxes.pop(0)
    elif label.top - y >= h / 5:
        # A page detector can merge the short ordinal into a longer title.
        strip = replace(label, left=x, right=x + w, top=y - 3, bottom=label.top + 1)
        label = _read_strip(ocr, [strip])
        counter = label and _printed_counter(label.text.strip())
    if not counter or counter[2] or label.score < .85:
        return
    if not boxes:
        strip = replace(label, left=x, right=x + w, top=label.bottom, bottom=y + h)
        if retry := _read_strip(ocr, [strip]):
            boxes = [retry]
    if not boxes or any(not b.text.strip() or b.score < .85 for b in boxes):
        return
    text = " ".join(b.text.strip() for b in boxes)
    return counter[0], counter[1], text, min(b.score for b in boxes), caption_preview([label, *boxes])


def angled_episode_cards(page, count, ocr):
    """Read tilted, two-line title cards beside complete rows of chapter buttons."""
    if not ocr or not ocr.enabled or not page.get("source"):
        return
    import cv2
    from PIL import Image

    image = page["source"][0]
    rgba = np.asarray(image.convert("RGBA"))
    flat = np.uint8(rgba.min(axis=2) > 190)
    contours, _ = cv2.findContours(flat, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cards = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w >= 150 and h >= 60 and w >= 1.5 * h and cv2.contourArea(contour) >= .35 * w * h:
            cards.append((y, x, w, h, contour))
    if len(cards) != count:
        return
    titles = []
    for y, x, w, h, contour in sorted(cards, key=lambda row: row[0]):
        # Measure the lettering inside the outline, excluding the tail of
        # the speech bubble and nearby controls from the rotation estimate.
        mask = np.zeros((h, w), np.uint8)
        cv2.drawContours(mask, [contour - (x, y)], 0, 255, -1)
        color = rgba[y:y + h, x:x + w]
        inside = cv2.erode(mask, np.ones((7, 7), np.uint8)) > 0
        ink = inside & (np.ptp(color[:, :, :3], axis=2) > 42) & (color[:, :, 3] > 150)
        if not .01 < ink.mean() < .2:
            return
        ys, xs = np.nonzero(ink)
        center, _, angle = cv2.minAreaRect(np.column_stack((xs, ys)).astype(np.float32))
        angle = (angle + 45) % 90 - 45
        if abs(angle) > 20:
            return
        pixels = cv2.warpAffine(np.uint8(ink) * 255, cv2.getRotationMatrix2D(center, angle, 1), (w, h))
        rows = np.flatnonzero((pixels > 96).sum(axis=1) > 2)
        bands = np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1)
        if len(bands) != 2 or min(map(len, bands)) < 12:
            return
        words = []
        for band in bands:
            region = pixels[band[0]:band[-1] + 1]
            cols = np.flatnonzero((region > 96).any(axis=0))
            crop = Image.fromarray(255 - np.pad(region[:, cols[0]:cols[-1] + 1], 4)).convert("RGB")
            lines = ocr.read(crop, single_line=True)
            if len(lines) != 1 or lines[0].score < .85:
                return
            words.append(lines[0])
        title, subtitle = words
        if not re.fullmatch(r"\(.+\)", normalize("NFKC", subtitle.text)):
            return
        parsed = numbered_caption(title.text)
        if parsed and parsed[2]:
            number, label, text = parsed
        elif len(titles) >= 2 and len(titles) + 1 == count and title.score >= .92:
            number, label, text = 0, "", title.text
        else:
            return
        preview = _preview_png(image.crop((x, y, x + w, y + h)))
        titles.append((number, label, text + " " + subtitle.text, min(title.score, subtitle.score), preview))
    return titles


def _active_program_tab(page, bottom, ocr):
    """Find a single highlighted caption among otherwise neutral numbered tabs."""
    tabs = []
    for group in page.get("bogs", ()):
        for b in group["buttons"]:
            if b["commands"] or not b.get("size") or not 0 <= b["y"] - bottom <= b["size"][1]:
                continue
            row = sorted(button_lines(b, page.get("lines", ())), key=lambda line: line.left)
            if (len(row) != 2 or min(t.score for t in row) < .9
                    or max(t.top for t in row) >= min(t.bottom for t in row)):
                continue
            if counter := tab_counter(*row, ocr):
                tabs.append((b["x"], b["y"], counter, row))
    if len(tabs) < 3 or len({y for x, y, _, _ in tabs}) != 1:
        return
    tabs.sort(key=lambda t: t[0])
    if len({(prefix, n - i) for i, (_, _, (prefix, n, _), _) in enumerate(tabs)}) != 1:
        return
    active = []
    for _, _, (_, number, label), row in tabs:
        title = row[1]
        image = caption_image(page["source"], title.left, title.top, title.right, title.bottom)
        if image is None:
            return
        if (np.ptp(np.asarray(image.convert("RGB")), axis=2) > 80).mean() > .04:
            active.append((number, label, title.text, min(t.score for t in row), caption_preview(row)))
    if len(active) == 1:
        return active[0]


def column_tab_title(page, buttons):
    """Match the heading inside the first chapter key to its centered tab below."""
    if len(buttons) < 3 or not all(b.get("size") for b in buttons):
        return
    first = buttons[0]
    if not first.get("ink"):
        return
    y, h = first["y"], first["size"][1]
    center = (first["ink"][0] + first["ink"][2]) / 2
    if any(abs(b["x"] + b["size"][0] / 2 - center) > h / 8 or b["size"][1] > .75 * h
           for b in buttons[1:]):
        return
    bottom = max(b["y"] + b["size"][1] for b in buttons)
    lines = page.get("lines", ())
    titles = [t for t in lines if t.left < center < t.right and t.score >= .9
              and y <= (t.top + t.bottom) / 2 < first["ink"][1] and t.bottom <= first["ink"][1] + 2]
    tabs = sorted((o for t in lines if bottom <= (t.top + t.bottom) / 2 <= bottom + h
                   and t.score >= .92 and (o := ordinal_heading(t))), key=lambda o: o[0].left)
    if len(titles) != 1 or len(tabs) < 3 or len({o[1] - i for i, o in enumerate(tabs)}) != 1:
        return
    for tab, number, *_ in tabs:
        if tab.left <= center <= tab.right:
            title, = titles
            return number, tab.text, title.text, title.score, caption_preview([title])


def _bilingual_tab(button, lines):
    """Match a counter beside a large title and its smaller translation."""
    boxes = sorted(button_lines(button, lines), key=lambda t: t.left)
    if len(boxes) == 3 and min(t.score for t in boxes) >= .9:
        count, *rest = boxes
        upper, lower = sorted(rest, key=lambda t: t.top)
        label = re.fullmatch(r"[^\W\d_]+\s+(\d{1,4})", normalize("NFKC", count.text))
        if (label and count.right < min(upper.left, lower.left) and upper.bottom < lower.bottom
                and upper.bottom - upper.top > lower.bottom - lower.top
                and abs(upper.left - lower.left) < upper.bottom - upper.top):
            line = replace(upper, preview=caption_preview(boxes))
            return line, int(label[1]), upper.text, min(upper.score, count.score), count.text


def _side_tab_banner(page, right, center, ocr):
    """Match the dominant title next to the active counter above a row of page shortcuts."""
    tabs = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b["x"] >= right
            and b.get("page_link") is not None and b["y"] <= center < b["y"] + b["size"][1]]
    if len({b["page_link"] for b in tabs}) < 2:
        return
    labels = [t for t in page.get("lines", ()) if t.left > right and t.bottom <= center and t.score >= .92
              and len(t.text) <= 4 and t.text.isdecimal() and int(t.text)
              and t.bottom - t.top > max(b["size"][1] for b in tabs)]
    if len(labels) != 1 or not labels[0].source:
        return
    label, = labels
    image, x, y = label.source
    height = label.bottom - label.top
    if image.mode != "RGBA" or center - label.bottom > height or label.left - right < height:
        return
    # Ignore the strip underneath the banner, then separate a smaller
    # pronunciation guide from the lettering above it by transparent rows.
    mask = np.asarray(image.getchannel("A"))[max(0, label.top - y):label.bottom - y - height // 6,
                                             max(0, right - x):label.left - x] > 100
    cols = np.flatnonzero(mask.any(axis=0))
    if not len(cols) or mask.shape[1] - cols[-1] > height // 2:
        return
    start = np.split(cols, np.flatnonzero(np.diff(cols) > height // 2) + 1)[-1][0]
    rows = np.flatnonzero(mask[:, start:].any(axis=1))
    parts = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)
    if len(parts) < 2 or not height / 5 <= len(parts[0]) < height / 2 or len(parts[0]) <= max(map(len, parts[1:])):
        return
    title = replace(label, left=max(right, x) + int(start) - 4, right=label.left,
                    top=label.top + int(parts[0][0]) - 3, bottom=label.top + int(parts[0][-1]) + 4)
    if (line := _read_strip(ocr, [title])) and line.score >= .8 and line.text and not _control(line.text):
        return int(label.text), label.text, line.text, min(line.score, label.score), caption_preview([label, line])


def cursor_chapter_panel(page, controls):
    """Match invisible focus positions to a printed column and its active tab."""
    if len(controls) < 2 or any(b.get("size") for b in controls) or len({b["x"] for b in controls}) != 1:
        return
    lines = page.get("lines", ())
    rows = []
    for button in controls:
        matches = [t for t in lines if t.top <= button["y"] <= t.bottom and t.score >= .8
                   and 0 <= t.left - button["x"] <= t.bottom - t.top]
        if len(matches) != 1 or rows and rows[-1].bottom >= matches[0].top:
            return
        rows.extend(matches)
    # The selected tab repeats its caption underneath the larger
    # episode title. Ignore decoration flanking that second copy.
    above = sorted((t for t in lines if t.bottom < rows[0].top), key=lambda t: t.left)
    if len(above) != 3 or min(t.score for t in above) < .75:
        return
    tab, *banner = above
    title, counter = sorted(banner, key=lambda t: t.top)
    label = "".join(tab.text.split())
    repeated = "".join(counter.text.split())
    if (len(label) < 2 or label != repeated[1:-1] or repeated[0] != repeated[-1]
            or tab.right >= min(t.left for t in banner) or not counter.top <= (tab.top + tab.bottom) / 2 <= counter.bottom
            or abs(title.left + title.right - counter.left - counter.right) > counter.bottom - counter.top
            or title.bottom - title.top <= 1.5 * (counter.bottom - counter.top)):
        return
    digits = re.fullmatch(r"[^\W\d_]+(\d{1,4})[^\W\d_]+", label)
    if not digits and any(c.isdigit() for c in label):
        return
    number = int(digits[1]) if digits else 0
    return rows, (number, label, title.text, title.score, caption_preview(banner))


def chapter_screen_title(page, controls, ocr):
    """Read the banner above a horizontal chapter bar or below a vertical one."""
    if len(controls) < 3 or not all(b.get("size") for b in controls):
        return
    lines = page.get("lines", ())
    left = min(b["x"] for b in controls)
    right = max(b["x"] + b["size"][0] for b in controls)
    if max(b["x"] for b in controls) < min(b["x"] + b["size"][0] for b in controls):
        top = min(b["y"] for b in controls)
        # The active chapter panel can have a single return tab in a
        # separate bilingual list, at the same position as its opening tab.
        tabs = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b.get("page_link") is not None
                and b["x"] + b["size"][0] <= left]
        if len(tabs) == 1:
            if heading := _bilingual_tab(tabs[0], lines):
                line, number, text, score, label = heading
                return number, label, text, score, line.preview
        # An active tab has no page link. The other tabs in the same
        # column open sibling chapter panels with the same layout.
        column = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b["commands"]
                  and b["x"] + b["size"][0] == left and not b.get("chapter")]
        active = [b for b in column if b.get("page_link") is None]
        if len(active) == 1 and len({b.get("page_link") for b in column}) == len(column) >= 3:
            boxes = sorted(button_lines(active[0], lines), key=lambda t: t.left)
            if 1 <= len(boxes) <= 2 and max(b.top for b in boxes) < min(b.bottom for b in boxes):
                text = " ".join(b.text for b in boxes)
                match = re.fullmatch(r"(\d{2,4})\s+([^\d\s].*)", text)
                if match and not _control(match[2]) and min(t.score for t in boxes) >= .9:
                    return int(match[1]), match[1], match[2], min(t.score for t in boxes), caption_preview(boxes)
        # A quoted title and its counter can straddle the edges of a
        # narrow chapter column. Verify their joint center on the panel.
        banner = sorted((t for t in lines if 0 <= top - t.bottom <= t.bottom - t.top), key=lambda t: t.left)
        if len(banner) == 2:
            badge, title = banner
            height = badge.bottom - badge.top
            if (abs(badge.left + title.right - left - right) <= height
                    and abs(badge.right - title.left) <= height and _unquote(title.text) != title.text
                    and (label := ordinal_heading(badge)) and label[1]):
                return label[1], label[4], _unquote(title.text), min(b.score for b in banner), caption_preview(banner)
        # A poster and credits can separate the heading from the controls.
        # The number and title must both be centered on the same column.
        aligned = [b for b in lines if b.bottom <= top and abs(b.left + b.right - left - right) <= b.bottom - b.top]
        if len(aligned) == 1 and aligned[0].score >= .9:
            line, = aligned
            match = re.fullmatch(r"([a-zA-Z]+[.](\d{1,4}))\s+(.+)", normalize("NFKC", line.text))
            if match and not _control(match[3]):
                return int(match[2]), match[1], match[3], line.score, caption_preview([line])
        # A separate number plaque can sit above a centered title with
        # a wider gap than the line spacing. Check all three centers.
        rows = list(text_rows(t for t in lines if t.bottom < top and left < (t.left + t.right) / 2 < right
                              and t.score >= .7))
        if (2 <= len(rows) <= 3 and len(rows[0]) <= 3 and all(len(r) == 1 for r in rows[1:])
                and all(abs(row[0].left + row[-1].right - left - right) <= row[0].bottom - row[0].top for row in rows)):
            title = [r[0] for r in rows[1:]]
            badge = rows[0][0] if len(rows[0]) == 1 else _read_strip(ocr, rows[0], 4, 4)
            if (badge and (order := ordinal_heading(badge)) and order[1] and not order[2]
                    and -(title[0].bottom - title[0].top) / 4 <= title[0].top - badge.bottom <= 3 * (badge.bottom - badge.top)
                    and all(abs(b.top - a.bottom) < a.bottom - a.top for a, b in zip(title, title[1:]))
                    and all(not _control(t.text, chapter=True) for t in title)):
                for i, t in enumerate(title):
                    if t.score < .92 and (retry := _read_strip(ocr, [t], 4, 4)) and retry.score > t.score:
                        title[i] = retry
                score = min(t.score for t in [badge, *title])
                if score >= .85:
                    return order[1], order[4], " ".join(t.text for t in title), score, caption_preview([badge, *title])
        counters = [o for b in aligned if (o := ordinal_heading(b)) and o[1] and o[3] >= .92]
        if len(counters) == 1:
            line, number, _, score, label = counters[0]
            below = [b for b in aligned if -5 <= b.top - line.bottom <= line.bottom - line.top
                     and b.score >= .9 and not _control(b.text) and not ordinal_heading(b)]
            if len(below) == 1 and below[0].bottom - below[0].top >= line.bottom - line.top:
                return number, label, below[0].text, min(score, below[0].score), caption_preview([line, below[0]])
        above = sorted((b for b in lines if 0 <= top - b.bottom <= right - left
                        and abs(b.left + b.right - left - right) <= b.bottom - b.top), key=lambda b: b.top)
        if (2 <= len(above) <= 3 and (label := ordinal_heading(above[0])) and label[1]
                and all(abs(b.top - a.bottom) < a.bottom - a.top for a, b in zip(above, above[1:]))
                and all(not _control(b.text) for b in above[1:])):
            title = " ".join(b.text.strip() for b in above[1:])
            return label[1], label[4], title, min(b.score for b in above), caption_preview(above)
        bottom = max(b["y"] + b["size"][1] for b in controls)
        candidates = [b for b in lines if 0 <= b.top - bottom <= right - left
                      and abs(b.left + b.right - left - right) <= b.bottom - b.top]
    else:
        # Transparent padding on the middle chapter buttons can cover the
        # title. Use their shared center line instead of the top edge.
        center = min(b["y"] + b["size"][1] / 2 for b in controls)
        top = min(b["y"] for b in controls)
        # A slanted chapter strip can have a separately typeset title
        # on its left. Read only the column below the printed ordinal.
        if len(controls) >= 4 and len({b["y"] + b["size"][1] for b in controls}) == 1:
            bottom = controls[0]["y"] + controls[0]["size"][1]
            side = sorted((t for t in lines if t.right < left and t.bottom < bottom
                           and t.top > top - 2 * (bottom - top)), key=lambda t: t.top)
            if 2 <= len(side) <= 3 and (ordinal := ordinal_heading(side[0])):
                badge = side[0]
                if (ordinal[1] and not ordinal[2] and min(t.score for t in side) >= .9
                        and side[-1].bottom > top and left - side[-1].right < bottom - top
                        and all(abs(t.left + t.right - badge.left - badge.right) <= badge.bottom - badge.top
                                and not _control(t.text) for t in side[1:])
                        and all(a.top < b.top <= a.bottom for a, b in zip(side, side[1:]))):
                    return (ordinal[1], ordinal[4], " ".join(t.text for t in side[1:]),
                            min(t.score for t in side), caption_preview(side))
        # A local counting word may be attached to a number at either
        # edge of a grid. Use the complete heading, including the last
        # short row, and validate the printed sequence in the index.
        edge = sorted((t for t in lines if 0 <= top - t.bottom <= 1.5 * (t.bottom - t.top) and t.score >= .85
                       and left < (t.left + t.right) / 2 < right + 2 * (t.bottom - t.top)), key=lambda t: t.left)
        if (1 <= len(edge) <= 2 and max(t.top for t in edge) < min(t.bottom for t in edge)
                and edge[0].left <= right and all(b.left - a.right <= a.bottom - a.top for a, b in zip(edge, edge[1:]))):
            text = " ".join(t.text for t in edge)
            match = re.fullmatch(r"([^\W\d_]{2,}\s*(\d{1,4}))\s*([^\d\s].*)", text)
            if match and int(match[2]) and not _printed_counter(text) and not _control(match[3], chapter=True):
                return int(match[2]), match[1], match[3], min(t.score for t in edge), caption_preview(edge)
        if any(b["y"] > center for b in controls):
            # A grid of two or more rows may have a centered, detached
            # counter above a single title and no heading on the lower rows.
            above = [t for t in lines if t.bottom <= top and left < (t.left + t.right) / 2 < right
                     and abs(t.left + t.right - left - right) <= t.bottom - t.top and t.score >= .9]
            if len(above) == 2:
                badge, title = sorted(above, key=lambda t: t.top)
                label = ordinal_heading(badge)
                if (label and label[1] and not label[2] and badge.bottom <= title.top
                        and not _control(title.text) and not ordinal_heading(title)):
                    return label[1], label[4], title.text, min(badge.score, title.score), caption_preview(above)
            return
        # A compact badge with a number and local counting unit can
        # sit immediately above a wider, centered line of title text.
        for badge in lines:
            if not (badge.score >= .8 and badge.bottom < top
                    and abs(badge.left + badge.right - left - right) < 2 * (badge.bottom - badge.top)):
                continue
            counter = re.fullmatch(r"(\d{1,4})[^\W\d_]{1,3}", badge.text)
            if not counter or not int(counter[1]):
                continue
            height = badge.bottom - badge.top
            row = sorted((t for t in lines if 0 <= t.top - badge.bottom <= height and t.bottom <= top
                          and left < (t.left + t.right) / 2 < right), key=lambda t: t.left)
            if (1 <= len(row) <= 3 and row[0].left < badge.left and badge.right < row[-1].right
                    and abs(row[0].left + row[-1].right - badge.left - badge.right) <= height
                    and all(b.left - a.right < 2 * height for a, b in zip(row, row[1:]))):
                if badge.score < .9:
                    retry = _read_strip(ocr, [badge], 4, 4, scale=1.25)
                    if (retry and retry.score > badge.score and len(retry.text) == len(badge.text)
                            and re.fullmatch(counter[1] + r"[^\W\d_]+", retry.text)):
                        badge = retry
                line = _read_strip(ocr, row, 4, 4) if len(row) > 1 else row[0]
                if line and line.score >= .85 and not _control(line.text):
                    return (int(counter[1]), counter[1], line.text, min(line.score, badge.score),
                            caption_preview([badge, *row]))
        if heading := _side_tab_banner(page, right, center, ocr):
            return heading
        # A horizontal bar may start with a printed counter and title
        # on the same baseline, outside all chapter hit areas.
        # Unequal transparent padding can displace the center of the button
        # from the printed row. Use the visible ink when every key has it.
        baseline = center
        if all(b.get("ink") for b in controls):
            low = max(b["ink"][1] for b in controls)
            high = min(b["ink"][3] for b in controls)
            if low < high:
                baseline = (low + high) / 2
        side = [t for t in lines if t.right <= left and t.top <= baseline <= t.bottom]
        if len(side) == 1 and side[0].score >= .9:
            line, = side
            if (parsed := _printed_counter(line.text)) and parsed[0] and parsed[2]:
                return *parsed, line.score, caption_preview([line])
            if (unquoted := _unquote(line.text)) != line.text and unquoted:
                return 0, "", unquoted, line.score, caption_preview([line])
        candidates = [b for b in lines if left - 3 * (b.bottom - b.top) <= b.left < b.right <= right + 3 * (b.bottom - b.top)
                      and -(b.bottom - b.top) / 8 < baseline - b.bottom <= 3 * (b.bottom - b.top)]
        if not candidates and page.get("source"):
            # A large still can separate the two-line banner from the
            # chapter bar. Both lines must center on the same row of keys.
            aligned = [t for t in lines if t.bottom < center and abs(t.left + t.right - left - right) <= t.bottom - t.top]
            labels = [t for t in aligned if t.score >= .92 and ordinal_heading(t)]
            if len(labels) == 1:
                badge, = labels
                height = badge.bottom - badge.top
                below = [t for t in aligned if t.score >= .85 and -.25 * height <= t.top - badge.bottom <= height
                         and t.bottom - t.top >= .75 * height and not _control(t.text) and not ordinal_heading(t)]
                if len(below) == 1:
                    title, = below
                    return (ordinal_heading(badge)[1], badge.text, title.text, min(badge.score, title.score),
                            caption_preview([badge, title]))
            return _active_program_tab(page, max(b["y"] + b["size"][1] for b in controls), ocr)
    rows = list(text_rows(candidates))
    if len(rows) != 1:
        return
    row, = rows
    if len(row) > 4:
        return
    if (len(row) == 2 and row[0].text.isalpha() and not _printed_counter(row[0].text)
            and _unquote(row[1].text) != row[1].text):
        # A finale or a special can have a printed label but no numeral.
        return 0, row[0].text, _unquote(row[1].text), min(b.score for b in row), caption_preview(row)
    # The OCR box may include both a local counter and its title.
    # Require the printed ordinal prefix and a single unit. The other
    # panels must agree on the same unit and consecutive numbers.
    frame = menu_vocabulary().get("episode_frame")
    if frame and row[0].text.startswith(frame[0]) and len(row) <= 2:
        text = " ".join(b.text.strip() for b in row)
        match = re.fullmatch(r"(.([0-9]{1,4})[^\W\d_])\s*(\S.*)", text)
        if (match and int(match[2]) and not numbered_caption(text) and not _control(match[3], chapter=True)
                and min(t.score for t in row) >= .9 and abs(row[0].left + row[-1].right - left - right)
                <= row[0].bottom - row[0].top):
            return int(match[2]), match[1], _unquote(match[3]), min(t.score for t in row), caption_preview(row)
    # Some banners put the episode counter and its name at opposite ends.
    if any(b.left - a.right > a.bottom - a.top for a, b in zip(row, row[1:])):
        if not (ordinal_heading(row[0]) and row[-1].right >= right - (row[0].bottom - row[0].top)
                and all(b.left - a.right <= a.bottom - a.top for a, b in zip(row[1:], row[2:]))):
            return
    score = min(b.score for b in row)
    text = " ".join(b.text.strip() for b in row)
    if len(row) > 1 and (score < .92 or any(a.right > b.left for a, b in zip(row, row[1:]))):
        retry = _read_strip(ocr, row, 5, 5)
        if retry and retry.score > score and (not ordinal_heading(row[0]) or numbered_caption(retry.text)):
            text, score = retry.text, retry.score
            row = [retry]
    if score < .9 and len(row) == 1 and len(controls) >= 3:
        retry = recheck_caption(row[0], ocr)
        if retry.score > score:
            text, score, row = retry.text, retry.score, [retry]
    if score < .9:
        return
    if parsed := _printed_counter(text):
        number, label, title = parsed
    elif m := re.fullmatch(r"((?:[a-zA-Z]+(?: +|[.]))?([0-9]{1,4})[.]?)\s+\|?\s*(.+)", text):
        number, label, title = int(m[2]), m[1], m[3]
    elif (len(row) == 2 and row[0].right >= row[1].left and score >= .92
          and abs(row[0].left + row[-1].right - left - right) <= row[0].bottom - row[0].top):
        # A change in lettering color can split a centered name into
        # overlapping boxes. Confirm the whole line on the original image.
        retry = _read_strip(ocr, row, 4, 4)
        if not retry or retry.score < .92 or not retry.text:
            return
        number, label, title, score, row = 0, "", retry.text, retry.score, [retry]
    elif (len(row) == 1 and len(controls) >= 4 and len(row[0].text) >= 4
          and (height := row[0].bottom - row[0].top) < (gap := row[0].left + row[0].right - left - right) <= 2 * height):
        retry = _read_strip(ocr, row, gap + 4, 4)
        if not retry or retry.score < .92 or not retry.text.endswith(text) or len(retry.text) <= len(text):
            return
        number, label, title, score, row = 0, "", retry.text, retry.score, [retry]
    elif (len(row) == 1 and abs(row[0].left + row[0].right - left - right) <= row[0].bottom - row[0].top
          and (len(text) >= 4 or len(text) >= 2 and score >= .92 and len(controls) >= 4)
          and not text.isdecimal()):
        # A detached first stroke can be outside an otherwise centered box.
        gap = row[0].left + row[0].right - left - right
        if gap > (row[0].bottom - row[0].top) / 2:
            retry = _read_strip(ocr, row, gap + 4, 4)
            if retry and retry.text.endswith(text) and retry.score >= score:
                text, score, row = retry.text, retry.score, [retry]
        number, label, title = 0, "", text
    else:
        return
    if title and not _control(title, chapter=True):
        return number, label, title, score, caption_preview(row)


def paired_panel_title(page, controls, ocr):
    """Read the common heading above both columns of chapter keys."""
    left = min(b["x"] for b in controls)
    right = max(b["x"] + b["size"][0] for b in controls)
    top = min(b["y"] for b in controls)
    banners = [t for t in page.get("lines", ()) if 0 < top - t.bottom <= 4 * (t.bottom - t.top)
               and abs(t.left + t.right - left - right) <= t.bottom - t.top and left <= t.left < t.right <= right]
    if len(banners) != 1:
        return
    line, = banners
    readings = [line]
    if not numbered_caption(line.text) or line.score < .92 or line.text.count("\u300c") != line.text.count("\u300d"):
        readings.extend(t for pad in (5, 12) if (t := _read_strip(ocr, [line], pad, pad)))
        if retry := _read_strip(ocr, [line], 8, 8, scale=.82):
            readings.append(retry)
    original = numbered_caption(line.text)
    for t in sorted(readings, key=lambda t: -t.score):
        parts = numbered_caption(t.text)
        if original and parts and original[0] and original[0] != parts[0]:
            continue
        if (parts and parts[0] and parts[2] and t.score >= .85
                and t.text.count("\u300c") == t.text.count("\u300d") and not _control(parts[2], chapter=True)):
            return *parts, t.score, caption_preview([t])
    # A missing numeral must not be reconstructed from adjacent pages.
    quoted = re.fullmatch(r"[^\w\s]\s*(\u300c.+\u300d)", line.text)
    if quoted and line.score >= .92:
        return 0, "", _unquote(quoted[1]), line.score, caption_preview([line])


def paired_row_headings(lines, rows, ocr):
    """Read matching local counters above or beside two complete chapter rows."""
    readings = []
    for row in rows:
        left, top = row[0]["x"], min(b["y"] for b in row)
        right = row[-1]["x"] + row[-1]["size"][0]
        bottom = max(b["y"] + b["size"][1] for b in row)
        side = [t for t in lines if top <= (t.top + t.bottom) / 2 <= bottom and t.left < left
                and -(bottom - top) <= left - t.right <= 2 * (bottom - top)]
        boxes = side or [t for t in lines if left <= t.left < t.right <= right
                         and t.top < top and abs(t.bottom - top) <= (bottom - top) / 3]
        groups = list(text_rows(boxes))
        if len(groups) != 1:
            return
        boxes, = groups
        score = min(t.score for t in boxes)
        if score < .92 and (retry := _read_strip(ocr, boxes, 4, 4)) and retry.score > score:
            boxes, score = [retry], retry.score
        text = " ".join(t.text for t in boxes).strip()
        if score < .85 or not text:
            return
        match = re.fullmatch(r"(([a-zA-Z]{2,12})\s*(\d{1,4}))\s*([^\d\s].*)", text)
        if match:
            label, unit, number, title = match.groups()
            number = int(number)
        elif side and len(text) >= 4 and text[0].isalpha() and text[1].isnumeric():
            end = next((i for i in range(2, len(text)) if not text[i].isnumeric()), len(text))
            if end >= len(text) - 1 or not text[end].isalpha():
                return
            unit, number = text[0] + text[end], _episode_number(text[1:end])
            label, title = text[:end + 1], text[end + 1:].strip()
        elif side and readings and len(text) >= 4 and text[:3].isalpha() and text[2] == readings[0][0][-1]:
            # A printed finale has a unit but no ordinal. Confirm the
            # complete caption on the separate program menu.
            unit, number, label, title = readings[0][0], 0, text[:3], text[3:].strip()
        else:
            return
        if not title or _control(title, chapter=True):
            return
        readings.append((unit, number, label, title, score, caption_preview(boxes)))
    a, b = readings
    if a[0] == b[0] and a[1] and b[1] in (0, a[1] + 1) and a[3] != b[3]:
        return a[1:], b[1:]


def bilingual_column_title(button, lines, ocr):
    """Match a large episode name between a counter and a smaller translation."""
    x, y = button["x"], button["y"]
    w, h = button["size"]
    boxes = sorted((t for t in lines if x <= (t.left + t.right) / 2 < x + w
                    and y <= (t.top + t.bottom) / 2 < y + h), key=lambda t: t.top)
    if len(boxes) != 3 or min(t.score for t in boxes) < .85:
        return
    counter, title, translation = boxes
    height = title.bottom - title.top
    if (counter.bottom > title.top or title.bottom > translation.top
            or height < 1.5 * max(counter.bottom - counter.top, translation.bottom - translation.top)
            or abs(counter.left - translation.left) > height / 2 or _control(title.text, chapter=True)):
        return
    label = normalize("NFKC", counter.text)
    match = re.fullmatch(r"(.+?)([IVXl]+)", label)
    if not match:
        return
    # Lowercase L is visually ambiguous only within the Roman numeral.
    numeral = match[2].replace("l", "I")
    if not re.fullmatch(r"X{0,3}(IX|IV|V?I{0,3})", numeral):
        return
    number = 10 * numeral.count("X") + 5 * numeral.count("V") + numeral.count("I")
    if numeral.endswith(("IX", "IV")):
        number -= 2
    if counter.left - title.left > height / 2:
        # A vertical edge outside the two aligned lines can appear as
        # an extra character. Require the cropped suffix to agree.
        retry = _read_strip(ocr, [replace(title, left=counter.left - height // 5)])
        if retry and retry.score >= .92 and title.text[1:] == retry.text:
            title = retry
    prefix = match[1].strip()
    if prefix and title.text:
        return prefix, number, prefix + " " + numeral, title.text, min(counter.score, title.score), caption_preview(boxes)


def chapter_grid_heading(lines, buttons, height, ocr):
    """Read the banner in the upper half of one horizontal chapter group."""
    top = buttons[0]["y"]
    left = buttons[0]["x"]
    right = buttons[-1]["x"] + buttons[-1]["size"][0]
    boxes = sorted((t for t in lines if left <= (t.left + t.right) / 2 < right
                    and top <= (t.top + t.bottom) / 2 < top + height * .55), key=lambda t: t.left)
    if (not 1 <= len(boxes) <= 4 or max(t.top for t in boxes) >= min(t.bottom for t in boxes)
            or any(b.left - a.right > height for a, b in zip(boxes, boxes[1:]))):
        return
    frame = menu_vocabulary().get("episode_frame")
    text = "".join(t.text for t in boxes)
    score = min(t.score for t in boxes)
    parts = numbered_caption(text)
    if not parts or score < .92:
        # A numeral printed on a colored badge can disappear between
        # two text boxes. Recheck the whole printed line, including it.
        pad = max(1, (boxes[0].bottom - boxes[0].top) // 7)
        strip = [replace(t, top=t.top - pad, bottom=t.bottom + pad) for t in boxes]
        retry = _read_strip(ocr, strip, 4, 4)
        if retry and retry.score >= .85:
            if parsed := numbered_caption(retry.text):
                parts = parsed
                score = retry.score
            elif not parts and len(boxes) == 2 and boxes[0].text.isascii() and boxes[0].text.isalpha():
                # A separately numbered bonus can occupy the last cell.
                tag = re.fullmatch(r"([a-zA-Z]+\s*\d{1,4})\s*(.+)", normalize("NFKC", retry.text))
                if tag and tag[1].startswith(boxes[0].text) and tag[2] == boxes[1].text:
                    parts = 0, tag[1], tag[2]
                    score = min(score, retry.score)
    if frame and text.startswith(frame) and len(boxes) > 1:
        # Preserve legible text even when the badge remains unreadable.
        number, label = parts[:2] if parts else (0, "")
        parts = number, label, text[len(frame):]
    if parts and parts[2] and not _control(parts[2], chapter=True):
        return *parts, score, caption_preview(boxes)


def chapter_row_heading(lines, button, ocr):
    """Match the title beside a printed episode number on the chapter row."""
    top = button["y"]
    height = button["size"][1]
    row = sorted((b for b in lines if top <= (b.top + b.bottom) / 2 < top + height
                  and b.right <= button["x"]), key=lambda b: b.left)
    for i, line in enumerate(row[:-1]):
        if not line.text.isalpha() or line.score < .92:
            continue
        label = line
        if row[i + 1].text.isdecimal() and row[i + 1].left - line.right <= height / 2:
            digit = row[i + 1]
            label = replace(line, text=line.text + " " + digit.text, right=digit.right,
                            top=min(line.top, digit.top), score=min(line.score, digit.score))
        elif row[i + 1].left - line.right > height:
            # Oversized numerals can extend above the baseline of the label.
            label = _read_strip(ocr, [replace(line, top=line.top - height // 4)], 2, height * 2 // 3)
        if not label or label.score < .92 or not (ordinal := ordinal_heading(label)):
            continue
        names = [b for b in row if b.left > label.right and b.top <= (line.top + line.bottom) / 2 < b.bottom]
        if len(names) == 1 and not _control(names[0].text, chapter=True):
            return counter_heading(label, ordinal[1], names[0])


def side_program_heading(lines, ocr):
    """Match a printed ordinal with the aligned title immediately below it."""
    rows = list(text_rows(lines))
    if len(rows) < 2 or len(rows[0]) > 2:
        return
    header = rows[0]
    line = header[0]
    height = line.bottom - line.top
    if len(header) > 1 and header[1].left - line.right > height:
        return
    label = " ".join(b.text.strip() for b in header)
    ordinal = numbered_caption(label)
    if not ordinal and len(header) == 1 and line.text.isalpha():
        # A detached last digit can be missed by the page detector.
        retry = _read_strip(ocr, header, 3, round(height * 1.5))
        if retry and retry.score >= .92 and retry.text.startswith(label):
            header = [retry]
            ordinal = numbered_caption(retry.text)
    if not ordinal or ordinal[2] or min(b.score for b in header) < .85:
        return
    captions = []
    for row in rows[1:]:
        if (abs(row[0].left - header[0].left) > height / 2 or row[0].top - line.bottom > height
                or any(b.left - a.right > height for a, b in zip(row, row[1:]))
                or _control(row[0].text, chapter=True)):
            break
        # A second language often follows the wrapped original in quotes.
        if captions and _unquote(row[0].text) != row[0].text:
            break
        line = row[0]
        captions.extend(row)
    if captions and len(captions) <= 3:
        text = " ".join(b.text for b in captions)
        return ordinal[0], ordinal[1], text, min(b.score for b in captions), caption_preview(header + captions)


def _chapter_row_headers(lines, marks, ocr):
    """An episode title can double as the first chapter button in each row."""
    if len(marks) < 6 or len({name for _, (name, _) in marks}) != 1:
        return
    left = min(b["x"] for b, _ in marks)
    headers = sorted(((b, n) for b, (_, n) in marks if b["x"] == left), key=lambda row: row[0]["y"])
    if len(headers) < 2:
        return
    results = []
    covered = []
    for button, first in headers:
        width, height = button.get("size", (0, 0))
        mid = button["y"] + height / 2
        row = sorted((b["x"], n) for b, (_, n) in marks if b.get("size") and b["y"] <= mid < b["y"] + b["size"][1])
        if (len(row) < 3 or width < 3 * height or row[1][0] < left + width
                or [n for x, n in row] != list(range(first, first + len(row)))):
            return
        boxes = sorted(button_lines(button, lines), key=lambda line: line.left)
        if len(boxes) != 2 or not (ordinal := ordinal_heading(boxes[0])) or _control(boxes[1].text):
            return
        label = _confirmed_ordinal(boxes[0], ordinal[1], ocr)
        results.append(counter_heading(label, ordinal[1], boxes[1]))
        covered.extend(n for x, n in row)
    if (covered == list(range(covered[0], covered[0] + len(marks)))
            and all(b[1] == a[1] + 1 for a, b in zip(results, results[1:]))):
        return results


def _cursor_headings(lines, marks, ocr):
    """Match small row cursors to adjacent counters and all parts of their titles."""
    if len(marks) < 3 or len({name for _, (name, _) in marks}) != 1:
        return
    results = []
    for button, _ in sorted(marks, key=lambda pair: pair[1]):
        w, h = button.get("size", (0, 0))
        if not h or not h / 2 <= w <= 1.5 * h:
            return
        x, y = button["x"], button["y"] + h / 2
        stop = min((b["x"] for b, _ in marks if b["x"] > x
                    and b["y"] <= y < b["y"] + b.get("size", (0, 0))[1]), default=float("inf"))
        row = sorted((t for t in lines if t.top <= y < t.bottom and x <= (t.left + t.right) / 2 < stop),
                     key=lambda t: t.left)
        if not 1 <= len(row) <= 5 or abs(row[0].left - x) > 2 * w:
            return
        first, *title = row
        # The detector can join the selection symbol to the ordinal.
        if first.left < x + w and first.text and category(first.text[0]) == "So":
            first = replace(first, text=first.text[1:].strip())
        parsed = numbered_caption(first.text)
        # A finale can carry a word instead of the number in the last
        # row. Require the same printed suffix and retain the original label.
        if (not parsed and len(results) >= 3 and len(results) + 1 == len(marks)
                and title and first.text.isalpha() and first.score >= .92 and results[-1][4]
                and first.text.endswith(results[-1][4][-1]) and not any(c.isnumeric() for c in first.text)):
            parsed = 0, first.text, ""
        if not parsed and title and title[0].left - first.right < 2 * w:
            # Thin digits can disappear between two boxes. Recheck the
            # original counter pixels without borrowing a neighbouring number.
            retry = _read_strip(ocr, [first, title[0]])
            if retry and retry.score >= .85 and (parsed := numbered_caption(retry.text)):
                first = retry
                title.pop(0)
        if not parsed or parsed[0] and results and parsed[0] != results[-1][1] + 1:
            return
        if (any(b.left - a.right > 3 * h for a, b in zip(row, row[1:]))
                or any(t.score < .75 or ordinal_heading(t) for t in title)):
            return
        if len(title) == 1 and title[0].score < .92:
            title[0] = recheck_caption(title[0], ocr)
        number, label, prefix = parsed
        text = " ".join(filter(None, (prefix, *(t.text.strip() for t in title))))
        if not text or _control(text, chapter=True):
            return
        score = min(t.score for t in title) if not prefix else min(t.score for t in [first, *title])
        results.append((replace(first, left=x, preview=caption_preview(row)), number, text, score, label))
    return results


def chapter_headings(page, marks, ocr):
    """Separate story headings from the chapter controls beside or below them."""
    lines = list(page.get("lines", ()))
    if headers := _cursor_headings(lines, marks, ocr) or _chapter_row_headers(lines, marks, ocr):
        return headers
    # On a grid of captioned stills, a number inside one caption cannot
    # name the whole panel. Confirm a repeated badge above the caption band.
    tiles = {}
    for button, (name, number) in marks:
        w, h = button.get("size", (0, 0))
        if not 100 <= h < w <= 2 * h:
            continue
        x, y = button["x"], button["y"]
        boxes = button_lines(button, lines)
        for tag in boxes:
            if tag.right > x + w / 3 or tag.bottom > y + h / 3:
                continue
            key = "".join(c for c in tag.text.casefold() if c.isalpha())
            captions = [b for b in boxes if b.top > y + .55 * h and not b.text.isdecimal()]
            if len(key) >= 2 and captions:
                tiles.setdefault((name, key), {})[number] = button, boxes, captions
    for group in tiles.values():
        if len(group) < 3:
            continue
        for button, boxes, captions in group.values():
            button["scene_labels"] = captions
            lines = [line for line in lines if line not in boxes]
    # A nearby event button can mention several episodes without naming
    # the chapter grid below it. Its lettering belongs to another playlist.
    destinations = {name for _, (name, _) in marks}
    for group in page.get("bogs", ()):
        for button in group["buttons"]:
            if button.get("destination") and destinations.isdisjoint(button["destination"]):
                occupied = button_lines(button, lines)
                if occupied:
                    lines = [line for line in lines if line not in occupied]
    edges = {}
    for i, line in enumerate(lines):
        if not numbered_caption(line.text):
            continue
        mid = (line.top + line.bottom) / 2
        controls = [b["x"] for b, _ in marks if b.get("size") and b["y"] <= mid < b["y"] + b["size"][1]
                    and line.left < b["x"]]
        if len(controls) < 2:
            continue
        edge = min(controls)
        if edge - line.left < 2 * (line.bottom - line.top):
            continue
        edges[line.left, line.top] = edge
        # A single OCR box can include an entire row of adjacent controls.
        if sum(x < line.right for x in controls) >= 2:
            title = _read_strip(ocr, [replace(line, right=edge)])
            if title and numbered_caption(title.text):
                lines[i] = title
    headings = list(episode_headings(lines, ocr=ocr))
    # The counter from one navigation tab and the complete caption of
    # its neighbour do not form an episode title, even on the same line.
    if headings:
        tabs = [b for g in page.get("bogs", ()) for b in g["buttons"]
                if b.get("page_link") is not None and b.get("size") and not b.get("chapter")]
        if len(tabs) >= 2:
            boxes = [button_lines(b, lines) for b in tabs]

            def crosses_tabs(counter, text):
                origin = [box for box in boxes if any(t.left == counter.left and t.top == counter.top for t in box)]
                return len(origin) == 1 and any(
                    t.text == text and t.left > counter.right and t.top < counter.bottom and counter.top < t.bottom
                    for box in boxes if box is not origin[0] for t in box)

            headings = [h for h in headings if not crosses_tabs(h[0], h[2])]
    if not ocr or not ocr.enabled or not page.get("source"):
        return headings
    import cv2
    from PIL import Image, ImageOps

    for i, (line, number, text, score, label) in enumerate(headings):
        # A patterned backdrop can leave a stray punctuation mark in the
        # gap after the ordinal. Confirm both pieces on the dark strokes.
        if text and category(text[0]).startswith("P") and line.text.endswith(text) and line.source:
            image = caption_image(line.source, line.left, line.top, line.right, line.bottom)
            if image is not None:
                mask = image.convert("L").point(lambda v: 255 if v >= 128 else 0)
                if bounds := ImageOps.invert(mask).getbbox():
                    strip = ImageOps.expand(mask.crop(bounds), (6, 3), fill=255).convert("RGB")
                    retry = ocr.read(strip, single_line=True)
                    if len(retry) == 1 and retry[0].score >= .92 and (parsed := numbered_caption(retry[0].text)):
                        if parsed[0] == number and parsed[2] == text[1:].strip() and parsed[2]:
                            headings[i] = line, number, parsed[2], retry[0].score, label
                            continue
        edge = edges.get((line.left, line.top))
        if not edge or not text or score >= .99:
            continue
        crop = caption_image(page["source"], line.left, line.top, edge, line.bottom)
        if crop is None:
            continue
        # A thick dark outline can make small kana appear full-sized. Remove
        # the connected background and read the fill after the ordinal gap.
        ink = np.pad(np.uint8(np.asarray(crop.convert("L")) > 150), 1, constant_values=1)
        cv2.floodFill(ink, None, (0, 0), 0)
        ink = ink[1:-1, 1:-1]
        cols = np.flatnonzero(ink.any(axis=0))
        gaps = np.diff(cols)
        if not len(gaps) or gaps.max() < crop.height / 3:
            continue
        start = cols[gaps.argmax() + 1]
        mask = Image.fromarray((1 - ink[:, start:]) * 255)
        retry = ocr.read(ImageOps.expand(mask, 4, fill=255).convert("RGB"), single_line=True)
        if len(retry) == 1 and retry[0].score > max(score, .92):
            candidate = retry[0].text.strip()
            if len(candidate) == len(text) and sum(a != b for a, b in zip(candidate, text)) == 1:
                headings[i] = line, number, candidate, retry[0].score, label
    if len({name for _, (name, _) in marks}) < 2:
        return headings
    # Outlined lettering can merge with its shadow. Read the colored strokes
    # of a static heading separately from the horizontal divider underneath.

    for button in (b for g in page["bogs"] for b in g["buttons"] if not b["commands"] and b.get("size")):
        boxes = button_lines(button, lines)
        matches = [i for i, (line, *_) in enumerate(headings) if line in boxes]
        if len(matches) != 1:
            continue
        x, y = button["x"], button["y"]
        w, h = button["size"]
        image = caption_image(page["source"], x, y, x + w, y + h)
        if image is None or w < h * 2:
            continue
        color = np.ptp(np.asarray(image.convert("RGB")), axis=2)
        ink = color > 50
        rule = ink.mean(axis=1) > .8
        if not rule.any():
            continue
        ink[rule] = False
        ys, xs = np.nonzero(ink)
        if not len(xs) or ys.max() >= np.flatnonzero(rule)[0]:
            continue
        strokes = color[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        # Suppress the pale outline while keeping the antialiased stroke edges.
        mask = np.clip((.8 - strokes / strokes.max()) * 255 / .3, 0, 255)
        image = ImageOps.expand(Image.fromarray(mask.astype("uint8")), (8, 4), fill=255)
        retry = ocr.read(image.convert("RGB"), single_line=True)
        index, = matches
        line, number, _, _, _ = headings[index]
        if len(retry) == 1 and retry[0].score >= .92 and (parsed := numbered_caption(retry[0].text)):
            if parsed[0] == number and parsed[2]:
                headings[index] = line, number, parsed[2], retry[0].score, parsed[1]
    return headings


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
            # A number framed by angle brackets can share a box with
            # the title. OCR sometimes reads the left bracket as a kana.
            framed = re.fullmatch(r"[<\u304f]\s*#\s*(\d{1,4})\s*>\s*(.+)", line.text)
            if framed and int(framed[1]) and not _control(framed[2], chapter=True):
                heading = replace(line, preview=caption_preview([line]))
                yield heading, int(framed[1]), framed[2], line.score, "#" + framed[1]
                continue
            if match := re.fullmatch(menu_vocabulary()["quoted_episode"], line.text):
                if not _control(match[2], chapter=True) or _punctuation(match[2]):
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
                    raw = _correct_ordinal(raw)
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
                if title_start and len(boxes) == title_start + 1 and boxes[-1].score < .92:
                    boxes[-1] = recheck_caption(boxes[-1], ocr)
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
                if not in_button and (banner := _highlighted_title(line, label, ocr)):
                    # Prefer the spacing of the page reading when the glyphs agree.
                    for k, strip in enumerate(banner):
                        for other in lines:
                            if (strip.left - 8 <= other.left < strip.right and other.right <= strip.right
                                    and strip.top <= (other.top + other.bottom) / 2 < strip.bottom
                                    and "".join(other.text.split()) == "".join(strip.text.split())):
                                banner[k] = other
                                break
                    text = " ".join(b.text for b in banner)
                    confidence = min(b.score for b in banner)
                    boxes = [line, *banner]
                elif (ocr and confidence < .92 and len(boxes) == 1 and text and text[0] in opening
                      and label and any(c.isdecimal() for c in label)):
                    # A numeral can merge with the opening quote. Read the printed
                    # number and the quoted title independently, never from position.
                    height = line.bottom - line.top
                    split = line.left + len(label) * height
                    pad = height // 3
                    band = replace(line, top=line.top - pad, bottom=line.bottom + pad)
                    if split < line.right - height:
                        number = _read_strip(ocr, [replace(band, right=split)], pad)
                        body = _read_strip(ocr, [replace(band, left=split)], 0, pad)
                        if (number and body and min(number.score, body.score) >= .92
                                and (verified := ordinal_heading(number)) and _unquote(body.text) != body.text):
                            heading = replace(line, preview=caption_preview([line]))
                            yield heading, verified[1], _unquote(body.text), min(number.score, body.score), verified[4]
                            break
                if (title_start and len(boxes) == title_start + 1 and text == boxes[-1].text
                        and text and ocr and boxes[-1].source and (verified := _check_final_glyph(boxes[-1], ocr))):
                    text, confidence = verified.text, verified.score
                if len(boxes) == 1 and not in_button and ocr and (strip := _outlined_strip(line)):
                    if corrected := _outlined_title(*strip, text, confidence, ocr):
                        text, confidence = corrected
                # A wrapped title may continue next to a separate Play
                # button. Only join an aligned line with the matching close.
                if text and text[0] in opening and not any(c in closing for c in text):
                    last = boxes[-1]
                    height = last.bottom - last.top
                    close = closing[opening.index(text[0])]
                    below = [b for b in lines if b.score >= .9 and b.text.endswith(close)
                             and not any(c in opening for c in b.text)
                             and abs(b.left - last.left) <= 1.5 * height
                             and abs(b.top - last.bottom) <= height / 2 and b.top > last.top]
                    if len(below) == 1:
                        boxes.extend(below)
                        text += below[0].text
                        confidence = min(confidence, below[0].score)
                # A quoted episode name can also be a chapter label. Preserve
                # that distinction before removing the printed delimiters.
                unquoted = _unquote(text)
                quoted = unquoted != text
                text = unquoted
                if not any(c in closing for c in text):
                    text = text.lstrip(opening)
                if not any(c in opening for c in text):
                    text = text.strip(closing)
                if ((_control(text, chapter=quoted) and not _punctuation(text))
                        or re.search(pattern, normalize("NFKC", text), re.I)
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
            label = _correct_ordinal(label)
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


def stacked_selector(button, page):
    """Read two centered title lines beside a counter, omitting small pronunciation guides."""
    width, height = button["size"]
    if not height or width < 3 * height:
        return
    boxes = button_lines(button, page.get("lines", ()))
    left = button["x"]
    edge = left + width / 6
    badges = [b for b in boxes if b.right <= edge]
    if len(badges) > 1 or badges and (not badges[0].text.isdecimal() or badges[0].score < .92):
        return
    titles = sorted((b for b in boxes if b.left >= edge and b.bottom - b.top >= height / 5
                     and (b.top + b.bottom) / 2 >= button["y"] + height / 3), key=lambda b: b.top)
    if len(titles) != 2 or any(_control(t.text) for t in titles):
        return
    upper, lower = titles
    if (abs(upper.left + upper.right - lower.left - lower.right) > height / 2
            or abs(upper.bottom - lower.top) > height / 6
            or not upper.top <= button["y"] + height / 2 <= upper.bottom):
        return
    label = badges[0].text if badges else ""
    caption = replace(upper, preview=button_preview(button, page))
    return caption, int(label or 0), upper.text + " " + lower.text, min(t.score for t in titles), label


def panel_footer(controls, lines, number, ocr):
    """Match the numbered caption below a horizontal chapter bar to its selector."""
    if len(controls) < 3 or max(b["y"] for b in controls) >= min(b["y"] + b["size"][1] for b in controls):
        return
    left = min(b["x"] for b in controls)
    right = max(b["x"] + b["size"][0] for b in controls)
    bottom = max(b["y"] + b["size"][1] for b in controls)
    below = [t for t in lines if 0 <= t.top - bottom <= 1.5 * (t.bottom - t.top)
             and left <= (t.left + t.right) / 2 <= right]
    rows = list(text_rows(below))
    if len(rows) != 1:
        return
    row, = rows
    if len(row) > 4 or any(b.left - a.right > 2 * (a.bottom - a.top) for a, b in zip(row, row[1:])):
        return
    parts = numbered_caption(" ".join(t.text for t in row))
    if not parts or parts[0] != number or not parts[2]:
        return
    score = min(t.score for t in row)
    if len(row) > 1 and (score < .92 or any(a.right > b.left for a, b in zip(row, row[1:]))):
        retry = _read_strip(ocr, row, 5, 5)
        if (retry and retry.score > score and (parsed := numbered_caption(retry.text))
                and parsed[0] == number and parsed[2]):
            row, parts, score = [retry], parsed, retry.score
    if score >= .92 and not _control(parts[2], chapter=True):
        return replace(row[0], preview=caption_preview(row)), number, parts[2], score, parts[1]


def selector_heading(button, lines):
    """Read an isolated counter and title on a button that opens a chapter panel."""
    if heading := _bilingual_tab(button, lines):
        return heading
    boxes = _caption_lines(button, lines, keep_numbers=True)
    if len(boxes) == 1:
        line, = boxes
        if parts := numbered_caption(line.text.lstrip("\u300c\u300e\u25cf")):
            number, label, title = parts
            return replace(line, preview=caption_preview(boxes)), number, title, line.score, label
        # A local counting unit may differ from the standard episode
        # suffix. Accept it only on a verified row of chapter selectors.
        frame = menu_vocabulary().get("episode_frame")
        if frame and line.text.startswith(frame[0]):
            digits = ""
            for char in line.text[1:]:
                if not char.isnumeric():
                    break
                digits += char
            end = len(digits) + 2
            if (1 <= len(digits) <= 4 and end < len(line.text) and line.text[end - 1].isalpha()
                    and (text := line.text[end:].strip()) and not _control(text)):
                heading = replace(line, preview=caption_preview(boxes))
                return heading, _episode_number(digits), _unquote(text), line.score, line.text[:end]
        # A follow-up can be printed as the preceding ordinal plus an
        # offset. Keep the printed form. The panel index must still
        # confirm consecutive numbers and every corresponding jump.
        addition = re.fullmatch(r"((\D*?)(\d{1,4})\s*[+\uff0b]\s*(\d{1,2})([^\W\d_]))\s*(.+)", line.text)
        if addition and line.score >= .92 and int(addition[4]):
            base = numbered_caption(addition[2] + addition[3] + addition[5])
            if base and not base[2]:
                number = base[0] + int(addition[4])
                heading = replace(line, preview=caption_preview(boxes))
                return heading, number, _unquote(addition[6]), line.score, addition[1]
    if len(boxes) == 3:
        first, number, title = sorted(boxes, key=lambda line: line.top)
        if (first.text.isalpha() and number.text.isdecimal() and first.left < number.left
                and first.top <= (number.top + number.bottom) / 2 <= first.bottom
                and number.bottom <= title.top + (title.bottom - title.top) / 3):
            label = replace(first, text=first.text + " " + number.text, right=number.right,
                            score=min(first.score, number.score))
            boxes = [label, title]
    if len(boxes) == 2:
        left, right = sorted(boxes, key=lambda line: line.left)
        if (left.right - right.left <= (left.bottom - left.top) / 4
                and left.top <= (right.top + right.bottom) / 2 <= left.bottom
                and not _control(right.text) and not numbered_caption(right.text)):
            if (counter := _printed_counter(left.text)) and counter[0] and not counter[2]:
                return counter_heading(left, counter[0], right)
            # A finale can carry a word instead of a number. The index
            # must independently confirm the position and counting unit.
            if (2 <= len(left.text) <= 4 and left.text.isalpha() and not any(c.isnumeric() for c in left.text)
                    and not _control(left.text) and min(left.score, right.score) >= .92):
                return counter_heading(left, 0, right)
        upper, lower = sorted(boxes, key=lambda line: line.top)
        label = upper.text.strip("-\u2010\u2013\u2014 ")
        match = re.fullmatch(r"[a-zA-Z]{2,12}[-\s]*(\d{1,3})", label)
        overlap = upper.bottom - lower.top
        if (match and 3 * overlap <= min(upper.bottom - upper.top, lower.bottom - lower.top)
                and not numbered_caption(lower.text) and not _control(lower.text)):
            return counter_heading(replace(upper, text=label), int(match[1]), lower)


def episode_button(button, lines, ocr):
    """The highlighted area can be narrower than the printed title."""
    x, y = button["x"], button["y"]
    w, h = button["size"]
    boxes = [b for b in lines if x <= (b.left + b.right) / 2 < x + w and y <= (b.top + b.bottom) / 2 < y + h]
    if len(boxes) == 2 and (ordinal := ordinal_heading(boxes[0])):
        label, number, *_ = ordinal
        line = boxes[1]
        height = line.bottom - line.top
        if label.top < line.top and abs(label.left - line.left) < height:
            for inset in (0, height // 8):
                inner = _framed_caption(replace(line, top=line.top + inset, bottom=line.bottom - inset), ocr)
                if inner:
                    return counter_heading(label, number, inner)
    return item_heading(boxes, index=True, ocr=ocr)


def _framed_caption(line, ocr):
    """Check a pair of opposed corner brackets that OCR read as letters."""
    if _unquote(line.text) != line.text:
        return line
    if not ocr or not line.source or len(line.text) < 3:
        return None
    image = caption_image(line.source, line.left, line.top, line.right, line.bottom)
    if image is None:
        return None
    gray = np.asarray(image.convert("L"))
    ink = gray > (int(gray.max()) + int(gray.min())) / 2
    if ink.mean() > .5:
        ink = ~ink
    columns = np.flatnonzero(ink.any(axis=0))
    runs = np.split(columns, np.flatnonzero(np.diff(columns) > 1) + 1)
    if len(runs) < 3:
        return None
    # The opening bracket has a top bar and a left stem. Rotating
    # the closing bracket half a turn must give the same shape.
    for pixels in (ink[:, runs[0]], ink[:, runs[-1]][::-1, ::-1]):
        active = np.flatnonzero(pixels.any(axis=1))
        glyph = pixels[active[0]:active[-1] + 1]
        h, w = glyph.shape
        if not (active[0] < image.height / 3 and 3 <= w < h
                and glyph[:h // 3].sum(axis=1).max() >= .8 * w
                and glyph[:, :w // 2].sum(axis=0).max() >= .8 * h
                and not glyph[h // 2:, w // 2:].any()):
            return None
    inner = _read_strip(ocr, [line], -int(runs[0][-1]) - 1, int(runs[-1][0]) - image.width)
    if inner and inner.score >= .92 and inner.text.casefold() == line.text[1:-1].strip().casefold():
        return replace(line, text=inner.text, score=inner.score)
    return None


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
            return line, _episode_number(ordinal[2]), title, min(b.score for b in boxes), ordinal[1]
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
        if (len(row) == 2 and (ordinal := ordinal_heading(row[0]))
                and (title := _framed_caption(row[1], ocr))):
            return counter_heading(row[0], ordinal[1], title)
        text = "".join(b.text for b in row)
        line = replace(row[0], text=text, right=row[-1].right, score=min(b.score for b in row))
        if heading := ordinal_heading(line):
            return replace(line, preview=caption_preview(row)), *heading[1:]
        if re.fullmatch(menu_vocabulary().get("bracket_heading", ""), text):
            return replace(line, preview=caption_preview(row)), 0, text, line.score, ""
        if not index and not linked and ocr and ocr.enabled and line.source:
            # Text on a colored banner may be fragmented or cut short by
            # a horizontal rule. Read up to its leading edge, keeping short
            # flat strokes inside the title (such as Japanese long vowels).
            top, bottom = min(b.top for b in row), max(b.bottom for b in row)
            height = bottom - top
            right = max(b.right for b in row)
            image = caption_image(line.source, line.left, top, right + 2 * height, bottom)
            if image and image.height > 5:
                pixels = np.asarray(image.convert("RGB"))
                ink = pixels[height // 5:4 * height // 5].min(axis=2) > 160
                cols = np.flatnonzero(ink[ink.shape[0] // 2])
                for run in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1):
                    if len(run) < height * .75 or line.left + run[0] < right - height / 2:
                        continue
                    if ink[:, run[:height // 2]].any(axis=1).sum() > height / 3:
                        continue
                    box = replace(line, top=top, bottom=bottom, right=line.left + int(run[0]) - 2)
                    if (retry := _read_strip(ocr, [box])) and retry.score >= .92 and not _control(retry.text):
                        return replace(box, preview=caption_preview([box])), 0, retry.text, retry.score, ""
                    break
        return None
    line = recheck_caption(boxes[0], ocr)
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
    if (label := button.get("cursor_label")) and label in lines:
        return [label]
    width, height = button.get("size", (0, 0))
    x, y = button["x"], button["y"]
    boxes = [b for b in lines if b.left >= x - 10 and b.right <= x + width + 10
             and y <= (b.bottom + b.top) / 2 < y + height]
    if len(boxes) == 1 and button.get("destination") and not button.get("ink"):
        # A wrapped line can overhang the highlight on the right. Only
        # extend a single open quote to its matching close on the next line.
        first, = boxes
        for start, end in (("\u300c", "\u300d"), ("\u300e", "\u300f")):
            if first.text.count(start) == 1 and end not in first.text:
                lower = [t for t in lines if t.text.endswith(end) and t.score >= .9
                         and first.top < t.top <= first.bottom + (first.bottom - first.top) / 2
                         and y <= (t.top + t.bottom) / 2 < y + height and x <= t.left < first.right
                         and t.right <= x + width + t.bottom - t.top]
                if len(lower) == 1:
                    boxes.extend(lower)
                break
    if len(boxes) > 1 and "caption_top" in button:
        # A screenshot may itself contain readable signs, dates or credits.
        labels = [b for b in boxes if (b.bottom + b.top) / 2 >= button["caption_top"]]
        if labels:
            boxes = labels
    if len(boxes) > 1 and button.get("ink") and not button.get("page_link"):
        left, top, right, bottom = button["ink"]
        focus = [b for b in boxes if left <= (b.left + b.right) / 2 <= right
                 and top <= (b.top + b.bottom) / 2 <= bottom]
        if focus:
            return focus
    return boxes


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


def _caption_lines(button, lines, *, keep_numbers=False):
    """Exclude reading aids, preserving small separate counters on selectors."""
    boxes = button_lines(button, lines)
    if len(boxes) < 2:
        return boxes
    return [b for b in boxes if (keep_numbers and b.text.isdecimal()) or not any(
        (b.bottom - b.top < (line.bottom - line.top) * .7
         or b.bottom - b.top < (line.bottom - line.top) * .8 and numbered_caption(line.text)) and b.top < line.top
        and line.top - (b.bottom - b.top) / 4 <= b.bottom < (line.top + line.bottom) / 2
        and line.left <= (b.left + b.right) / 2 <= line.right for line in boxes)]


def _verify_title_line(line, ocr, *, inset=False, narrow=False):
    """Use two agreeing single-line readings to correct a doubtful title glyph."""
    text = line.text
    if not ocr or not ocr.enabled or not line.source or len(text) < 4:
        return line
    if line.score >= .95 and all(text.count(a) == text.count(b) for a, b in
                                 (("\u300c", "\u300d"), ("\u300e", "\u300f"))):
        return line
    # Trim the adjacent counter on chapter cards. On a bilingual button
    # preserve small detached strokes at the outer edges of the caption.
    if narrow:
        crops = ((0, 0, .85), (0, 0, .75))
    elif inset:
        crops = ((0, -2, 1), (0, -2, 1.18))
    else:
        crops = ((3, 1, .83), (6, 3, .83 if text.isascii() else 1))
    readings = []
    for pad, dy, scale in crops:
        region = replace(line, top=line.top - dy, bottom=line.bottom + dy)
        result = _read_strip(ocr, [region], pad, pad, scale=scale)
        if not result or result.score < .92 or result.score <= line.score:
            return line
        if result.text == text:
            return replace(line, score=result.score)
        readings.append(result)
    first, second = readings
    compact = "".join(first.text.split())
    original = "".join(text.split())
    if compact != "".join(second.text.split()) or abs(len(original) - len(compact)) > 1:
        return line
    # A higher score cannot justify changing an ordinal or rewriting a phrase.
    if re.findall(r"\d+", compact) != re.findall(r"\d+", original):
        return line
    matches = SequenceMatcher(None, original, compact).get_matching_blocks()
    if sum(block.size for block in matches) < max(len(original), len(compact)) - 1:
        return line
    return replace(line, text=max(readings, key=lambda b: b.score).text, score=min(first.score, second.score))


def _button_spelling(text):
    # Widely spaced katakana can be recognized as individual words or as
    # lookalike kanji. Limit corrections to the adjacent kana run.
    text = re.sub(r"(?<=[\u30a1-\u30fa])\s+(?=[\u30e3\u30e5\u30e7])", "", text)
    text = re.sub(r"(?<=[\u30e3\u30e5\u30e7])\s*\u53e3\s*(?=\w)", "\u30ed", text)
    text = re.sub(r"(?<!\w)\u535c(?=[\u30a1-\u30fa])", "\u30c8", text)
    return _correct_ordinal(text)


def _arrow_icon(line):
    """Distinguish navigation arrows from one-character titles."""
    if len(line.text.strip()) != 1 or not line.source:
        return False
    import cv2

    crop = caption_image(line.source, line.left - 4, line.top - 3, line.right + 4, line.bottom + 3)
    if crop is None:
        return False
    _, mask = cv2.threshold(np.asarray(crop.convert("L")), 0, 255, cv2.THRESH_OTSU)
    if cv2.countNonZero(mask) * 2 > mask.size:
        mask = cv2.bitwise_not(mask)
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    if len(contours) != 1:
        return False
    contour = contours[0]
    x, y, w, h = cv2.boundingRect(contour)
    if min(w, h) < 10 or not .65 < w / h < 1.55:
        return False
    # A return arrow has a triangular tip at one edge. Both shoulders
    # turn back toward the shaft before it curves around the opposite side.
    perimeter = cv2.arcLength(contour, True)
    outline = cv2.approxPolyDP(contour, .02 * perimeter, True)[:, 0].tolist()
    if len(outline) >= 9:
        for i, (tx, ty) in enumerate(outline):
            if min(tx - x, x + w - 1 - tx) > 1 or abs(ty - y - h / 2) < .2 * h:
                continue
            (ax, ay), (bx, by) = outline[i - 1], outline[(i + 1) % len(outline)]
            if (abs(ax - bx) <= .08 * w and .2 * w < abs(ax - tx) < .5 * w
                    and .3 * h < abs(ay - by) < .6 * h and abs(ay + by - 2 * ty) <= .1 * h
                    and all(abs(px - ax) < .1 * w and abs(py - ty) < .13 * h
                            for px, py in (outline[i - 2], outline[(i + 2) % len(outline)]))):
                return True
    points = cv2.approxPolyDP(contour, .05 * perimeter, True)
    return (len(points) == 3
            and .4 < cv2.contourArea(contour) / (w * h) < .57
            and cv2.contourArea(contour) >= .9 * cv2.contourArea(cv2.convexHull(contour)))


def _play_caption(line, ocr):
    """Retry a label beside an outlined play icon, keeping the other text rows intact."""
    if not line.source or line.bottom - line.top < 16 or line.right - line.left < 80:
        return line
    import cv2

    # Text recognition can treat the circle as a letter. Require a second
    # contour with a vertical base and a centered point on the right.
    crop = caption_image(line.source, line.left, line.top, line.right, line.bottom)
    if crop is None:
        return line
    edges = cv2.Canny(np.asarray(crop.convert("L"))[:, :crop.width // 2], 50, 100)
    contours, tree = cv2.findContours(edges, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    for index, contour in enumerate(contours):
        x, y, w, h = cv2.boundingRect(contour)
        if (min(w, h) < 14 or abs(w - h) > w * .15 or x > crop.width / 3 or 4 * w > crop.width
                or not .63 < cv2.contourArea(contour) / (w * h) < .83):
            continue
        child = tree[0, index, 2]
        while child >= 0:
            shape = contours[child]
            child = tree[0, child, 2]
            points = cv2.approxPolyDP(shape, .08 * cv2.arcLength(shape, True), True)
            if len(points) != 3:
                continue
            (left, a), (base, b), (tip, c) = sorted(points.reshape(-1, 2).tolist())
            if (base - left > w / 6 or tip - base < w / 4 or abs(a - b) < h * .35
                    or abs(c - (a + b) / 2) > h / 6 or abs((a + b) / 2 - y - h / 2) > h / 6):
                continue
            region = replace(line, left=line.left + x + w + 4, top=line.top + max(0, y - h // 2),
                             bottom=min(line.bottom, line.top + y + h * 3 // 2))
            retry = _read_strip(ocr, [region])
            original = line.text.strip()
            if (retry and retry.score >= .92 and len(retry.text) >= .7 * len(original)
                    and (retry.score >= line.score or not original[:1].isalpha())):
                # A tighter crop can fuse words even when every letter agrees.
                if (len(retry.text.split()) < len(original.split())
                        and "".join(retry.text.split()) == "".join(original.split())):
                    return line
                return retry
            return line
    return line


def missing_play_line(button, page, ocr):
    """The detector can miss a highlighted first row and return just a footer or continuation."""
    if not button.get("ink") or not ocr or not ocr.enabled or not page.get("source"):
        return
    boxes = button_lines(button, page.get("lines", ()))
    if len(boxes) != 1:
        return
    left, top, right, bottom = button["ink"]
    row = boxes[0]
    if row.top - top < 20:
        return
    region = Line("", 0, left - 4, top - 4, right + 4, min(row.top, bottom + 4), page["source"])
    title = _play_caption(region, ocr)
    if not title.text:
        return
    if row.top >= bottom:
        return [title]
    if abs(row.left - title.left) < row.bottom - row.top and (row.top + row.bottom) / 2 < bottom:
        return [title, row]


def button_text(button, lines, mark=None, *, ocr=None):
    """Accept a caption only when the text boxes belong to this playback button."""
    boxes = _caption_lines(button, lines)
    if not boxes or len(boxes) > 5:
        return "", "", 0
    if len(boxes) == 1 and button.get("destination") and _arrow_icon(boxes[0]):
        return "", "", 0
    # A list bullet can have a separate, low-confidence OCR box. Identify
    # it by its position, even when the detector returned the text first.
    bullets = "\u00b7\u2022\u30fb\u25a0\u25aa"
    if len(boxes) > 1:
        first = min(boxes, key=lambda b: b.left)
        if (len(first.text.strip()) == 1 and first.text.strip() in bullets
                and all(first.left < b.left for b in boxes if b is not first)):
            boxes.remove(first)
    # A detached page heading can touch the top of a bilingual button.
    if len(boxes) >= 3:
        top, second, *rest = sorted(boxes, key=lambda b: b.top)
        if (top.top == button["y"] and second.top - top.bottom > (top.bottom - top.top) * .75
                and rest[0].top - second.bottom < (second.bottom - second.top) / 2):
            boxes.remove(top)
    if mark is None and len(boxes) > 1 and button.get("destination"):
        # A multi-line caption can include strokes from the neighbouring
        # row in its detection box. Retry inside the upper and lower edges.
        boxes = [_verify_title_line(b, ocr) for b in boxes]
        if len(next(text_rows(boxes))) < len(boxes):
            boxes = [_verify_title_line(b, ocr, inset=True) if b.score < .92 else b for b in boxes]
    if mark is None and ocr and ocr.enabled and button.get("destination"):
        boxes[0] = _play_caption(boxes[0], ocr)
    # OCR may return the right half first. Adjacent lines can overlap at their edges.
    if len(boxes) > 1:
        row = next(text_rows(boxes))
        # A detector can include the edge of the next word. Preserve the
        # reading order when only the margins of distinct words overlap.
        if len(row) == len(boxes) and all(
                4 * (a.right - b.left) <= min(a.right - a.left, b.right - b.left)
                for a, b in zip(row, row[1:])):
            boxes = row
    text = " ".join(b.text.strip() for b in boxes).lstrip(bullets + " ").strip("<> ")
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
        labels = [b for b in row if (pattern and re.fullmatch(pattern, b.text, re.I))
                  or content_label([b.text]) == "Audio commentary"]
        if len(labels) == 1 and all(b == labels[0] or ordinal_heading(b) for b in row):
            boxes = [labels[0], *boxes]
            text = labels[0].text + " " + text
    label = content_label([b.text for b in boxes if b.score >= .85])
    if len(boxes) > 1 and all(_control(b.text) for b in boxes):
        return "", "", 0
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
    return _button_spelling(text), label, score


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


def numbered_extras(page, buttons, ocr):
    """Keep a shared bonus heading with the numbered shortcuts below it."""
    if not ocr or not ocr.enabled:
        return
    lines = page.get("lines", ())
    vocab = menu_vocabulary()
    group = vocab.get("extra_group")
    episode = vocab.get("bonus_categories", {}).get("episode")
    links = sorted((b for b in buttons if b.get("size") and not b.get("chapter")
                    and len(b.get("destination", ())) == 1), key=lambda b: (b["y"], b["x"]))
    if len(links) < 2:
        return
    for panel in buttons:
        if panel["commands"] or not panel.get("size"):
            continue
        headings = [l for l in button_lines(panel, lines) if l.score >= .92 and
                    (group and re.fullmatch(group, l.text, re.I) or episode and re.search(episode, l.text, re.I))]
        if len(headings) != 1:
            continue
        heading, = headings
        if retry := _read_strip(ocr, [heading]):
            if retry.score > heading.score and len(retry.text) == len(heading.text):
                heading = retry
        entries = []
        play_all = None
        for button in links:
            x, y = button["x"], button["y"]
            width, height = button["size"]
            if y < heading.bottom or not panel["x"] <= x + width / 2 <= panel["x"] + panel["size"][0]:
                continue
            boxes = button_lines(button, lines)
            if len(boxes) != 1:
                break
            line, = boxes
            if not entries and not play_all and _control(line.text) and any(c.isalpha() for c in line.text):
                play_all = button
                continue
            ordinal = ordinal_heading(line)
            if not ordinal and any(c.isdigit() for c in line.text) and page.get("source"):
                # Read the entire focus rectangle if the detector clipped the first glyph.
                region = Line("", 0, x, y, x + width, y + height, page["source"])
                if retry := _read_strip(ocr, [region]):
                    ordinal = ordinal_heading(retry)
            if not ordinal or not ordinal[1] or entries and ordinal[1] != entries[-1][1][1] + 1:
                break
            entries.append((button, ordinal))
        if len(entries) >= 2:
            yield heading, play_all, entries


def _outlined_label(image, ocr, *, chapter=False):
    """Isolate warm lettering from a contrasting cool outline."""
    from PIL import Image, ImageOps

    pixels = np.asarray(image.convert("RGB"), dtype=np.int16)
    contrast = pixels[:, :, 0] - pixels[:, :, 2]
    if contrast.max() < 120 or contrast.min() > -120:
        return

    # Outlines can join a small voicing mark to another stroke.
    def plain(text):
        return "".join(c for c in normalize("NFD", text) if category(c) != "Mn")

    vocabulary = menu_vocabulary().get("chapter_labels" if chapter else "labels", ())
    # A hard edge can preserve the inner strokes of compact chapter labels.
    for hard in ((False, True) if chapter else (False,)):
        rows, cols = np.nonzero(contrast > (55 if hard else 105))
        fill = contrast[rows.min():rows.max() + 1, cols.min():cols.max() + 1]
        if fill.shape[1] <= fill.shape[0] or fill.shape[0] < 9:
            continue
        ink = (fill > 55) * 255 if hard else np.clip(fill * 1.5, 0, 255)
        tile = Image.fromarray(255 - np.uint8(ink))
        for scale in (1, .7):
            crop = tile.resize((int(tile.width * scale), tile.height), Image.Resampling.LANCZOS)
            strip = ImageOps.expand(crop, (5, 0 if hard else 3), fill=255)
            result = ocr.read(strip.convert("RGB"), single_line=True)
            if len(result) != 1 or result[0].score < .92:
                continue
            text = result[0].text.strip()
            if len(text) >= 6 and not text.isascii() and text not in vocabulary:
                # Only a chapter panel can resolve one additional ambiguous glyph.
                allowed = 1 if chapter else 0
                matches = [word for word in vocabulary if len(word) == len(text)
                           and sum(x != y for x, y in zip(plain(text), plain(word))) <= allowed]
                if len(matches) == 1:
                    text = matches[0]
            if (chapter and chapter_label(text)) or (not chapter and text and not _control(text)):
                return text, result[0].score


def _masked_label(source, x, y, w, h, ocr):
    """Recover full strokes from opacity, transparent cutouts or a light outline."""
    import cv2
    from PIL import Image, ImageOps

    image, left, top = source
    if image.mode != "RGBA":
        return
    cell = image.crop((x - left, y - top, x - left + w, y - top + h))
    alpha = cell.getchannel("A")
    low, high = alpha.getextrema()
    if high - low >= 80:
        ink = np.array(ImageOps.autocontrast(alpha))
    else:
        # Flood from the outside of the outline to leave the letter interiors.
        rgb = np.asarray(cell.convert("RGB"))
        outline = (rgb.min(axis=2) > 210) & (np.ptp(rgb, axis=2) < 30)
        if not outline.any() or outline.mean() > .5:
            return
        ink = np.uint8(outline) * 255
    if high - low < 80 or np.median(ink) > 128:
        # Ignore the transparent exterior of the button, keeping only
        # enclosed lettering. A fixed inset would also remove edge glyphs.
        ink = 255 - ink
        mask = np.pad(np.uint8(ink > 110), 1, constant_values=1)
        cv2.floodFill(mask, None, (0, 0), 2)
        ink[mask[1:-1, 1:-1] == 2] = 0
    l, t, width, height = cv2.boundingRect(np.uint8(ink > 145))
    if height < h / 3 or width < 2 * height:
        return
    tile = Image.fromarray(255 - ink[t:t + height, l:l + width])
    result = ocr.read(ImageOps.expand(tile, (7, 4), fill=255).convert("RGB"), single_line=True)
    if len(result) == 1 and result[0].score >= .92 and chapter_label(result[0].text):
        line = Line("", 0, x + l, y + t, x + l + width, y + t + height, source)
        return result[0].text, result[0].score, caption_preview([line])


def _color_lettering(button, page, ocr, *, chapter=False):
    """Read a single line of saturated text against a pale patterned background."""
    if not button.get("size") or not page.get("source"):
        return
    x, y = button["x"], button["y"]
    w, h = button["size"]
    if w < 2 * h or h > 80:
        return
    if chapter and (caption := _masked_label(page["source"], x, y, w, h, ocr)):
        return caption
    from PIL import Image, ImageOps

    crop = caption_image(page["source"], x, y, x + w, y + h)
    if crop is None:
        return
    if not chapter and (label := _outlined_label(crop, ocr)):
        return label[0], label[1], caption_preview([Line("", 0, x, y, x + w, y + h, page["source"])])
    # The bitmap may start inside the button. Map the ink bounds
    # back from the clipped crop's origin, as used by caption_image.
    _, left_edge, top_edge = page["source"]
    x, y = max(x, left_edge), max(y, top_edge)
    color = np.ptp(np.asarray(crop.convert("RGB")), axis=2)
    peak = color.max()
    if peak < 80 or (color < peak / 3).mean() < .55:
        return
    # A wider reading separates small detached marks from the main strokes.
    passes = ((.65, 1.4), (.52, 1.5), (.52, 4 / 3)) if chapter else ((.65, 1),)
    for level, scale in passes:
        ink = color > peak * level
        ys, xs = np.nonzero(ink)
        top, left = int(ys.min()), int(xs.min())
        height, width = int(ys.max()) + 1 - top, int(xs.max()) + 1 - left
        if not h / 3 < height < h - 2 or width < height * 2 or not top or not left:
            continue
        mask = np.uint8(~ink[top:top + height, left:left + width]) * 255
        strip = Image.fromarray(mask).resize((int(width * scale), height), Image.Resampling.LANCZOS)
        image = ImageOps.expand(strip, (7, 4), fill=255).convert("RGB")
        result = ocr.read(image, single_line=True)
        if len(result) == 1 and result[0].score >= .92:
            text = result[0].text.strip()
            if (chapter and chapter_label(text)) or (not chapter and text and not _control(text)):
                line = Line(text, result[0].score, x + left, y + top, x + left + width, y + top + height, page["source"])
                return text, line.score, caption_preview([line])


def recheck_caption(line, ocr):
    """Verify weak single-line readings and ambiguous digits against the original crop."""
    if not ocr or not ocr.enabled or not line.source:
        return line
    text = line.text
    # Rescaling a multi-glyph line can repeatedly produce the same lone
    # character in an unsupported script. Do not boost that fragment.
    if len(text.strip()) == 1 and (not text.isalnum() or line.right - line.left > 2 * (line.bottom - line.top)):
        return line
    if line.score >= .92 and not re.search(r"\s[A-Z](?:\.[01])?(?=\s|$)", text):
        return line
    from PIL import ImageOps
    image = caption_image(line.source, line.left - 4, line.top - 3, line.right + 4, line.bottom + 3)
    if image is None:
        return line
    if line.score < .92:
        pad = (line.bottom - line.top) // 7
        for dx, stretch in ((0, 1), (pad, 1.25)):
            region = caption_image(line.source, line.left - dx, line.top - 3, line.right + dx, line.bottom + 3)
            if region is None:
                continue
            result = ocr.read(region.resize((int(region.width * stretch), region.height)), single_line=True)
            if (len(result) == 1 and result[0].score >= .92
                    and normalize("NFKC", result[0].text) == normalize("NFKC", text)):
                return replace(line, score=result[0].score)
    gray = ImageOps.autocontrast(image.convert("L"))
    if np.median(np.asarray(gray)) < 128:
        gray = ImageOps.invert(gray)
    for scale in (.85, 1.2):
        strip = ImageOps.expand(gray.resize((max(1, int(gray.width * scale)), gray.height)), (4, 3), fill=255)
        result = ocr.read(strip.convert("RGB"), single_line=True)
        if len(result) != 1 or result[0].score < .92 or result[0].score <= line.score:
            continue
        candidate = result[0].text.strip()
        if len(candidate) == len(text):
            changes = [i for i, (a, b) in enumerate(zip(text, candidate)) if a != b]
            if not changes or (len(changes) == 1 and candidate[changes[0]].isdecimal()
                               and text[changes[0]].isupper() and text[changes[0] - 1:changes[0]] == " "):
                return replace(line, text=candidate, score=result[0].score)
    return line


def _whole_button(button, page, boxes, ocr):
    """Read one full text row when detection clipped, split or misread the lettering."""
    x, y = button["x"], button["y"]
    w, h = button["size"]
    if not boxes or not page.get("source") or w < 3 * h or h > 80:
        return
    weak = min(l.score for l in boxes) < .92
    left, right = min(l.left for l in boxes) - x, max(l.right for l in boxes) - x
    if not weak and max(left, w - right) < h / 2:
        return
    if len(boxes) > 1 and len(next(text_rows(boxes))) != len(boxes):
        return
    image = caption_image(page["source"], x, y, x + w, y + h)
    if image is None:
        return
    region = Line("", 0, x, y, x + w, y + h, page["source"])
    gray = image.convert("L")
    pixels = np.asarray(gray, dtype=np.int16)
    # A solid background and separated strokes distinguish a missing word
    # from a picture or the shared heading of a multi-row panel.
    ink = np.abs(pixels - pixels[0, 0]) > 20
    rows, cols = np.nonzero(ink)
    for box in boxes:
        ink[:, max(0, box.left - x):box.right - x] = False
    clipped = (len(cols) and len(cols) < pixels.size * .45 and rows.min() > 0 and rows.max() < h - 1
               and np.count_nonzero(ink.any(axis=0)) >= h / 3)
    if not clipped:
        if not weak:
            return
        from PIL import Image, ImageOps

        # Two agreeing readings of the whole control can recover a stylized
        # word that is incomplete even in the best individual detection box.
        gray = ImageOps.autocontrast(gray)
        if np.median(np.asarray(gray)) < 128:
            gray = ImageOps.invert(gray)
        readings = {}
        for tile in (gray.convert("RGB"), image):
            for scale in (.85, .65):
                resized = tile.resize((int(tile.width * scale), tile.height), Image.Resampling.LANCZOS)
                result = ocr.read(resized, single_line=True)
                if len(result) != 1 or result[0].score < .9 or _control(result[0].text):
                    continue
                line = result[0]
                key = "".join(normalize("NFKC", line.text).split())
                if key in readings:
                    best = max(line, readings[key], key=lambda value: value.score)
                    return replace(region, text=_button_spelling(best.text), score=best.score), caption_preview([region])
                readings[key] = line
        return
    line = _read_strip(ocr, [region])
    if not line or line.score < .92:
        # Remove just the outer margin, preserving the original preview.
        inset = min(int(rows.min()), h - 1 - int(rows.max()), h // 16)
        if inset:
            retry = _read_strip(ocr, [replace(region, top=y + inset, bottom=y + h - inset)], -1, -1)
            if retry and (not line or retry.score > line.score):
                line = retry
    if line and not _control(line.text):
        text = _button_spelling(line.text.strip())
        if (not weak
                and len("".join(text.split())) <= sum(len("".join(b.text.split())) for b in boxes)):
            return
        if len(boxes) > 1:
            suffix = max(boxes, key=lambda b: b.left)
            if text.endswith(suffix.text) and suffix.left - max(b.right for b in boxes if b is not suffix) > h / 2:
                text = f"{text.removesuffix(suffix.text).rstrip()} {suffix.text}".strip()
        return replace(line, text=text), caption_preview([region])


def audio_row_title(button, lines, ocr):
    """Read the printed caption to the left of a row of audio options."""
    x, y = button["x"], button["y"]
    height = button["size"][1]
    boxes = sorted((b for b in lines if b.left < x - height and y <= (b.top + b.bottom) / 2 < y + height),
                   key=lambda b: b.left)
    if not boxes or any(b.left - a.right > height for a, b in zip(boxes, boxes[1:])):
        return
    if boxes[-1].right > x + height / 2:
        # The detector joined the title and the audio choices. Rescan
        # only up to the first option's actual hit region.
        if not (line := _read_strip(ocr, [replace(boxes[-1], right=x)])):
            return
        boxes[-1] = line
    text = " ".join(b.text.strip() for b in boxes)
    if match := re.fullmatch(r"([^\d]+?)\s*(\d{1,4})\s*(\D.+)", text):
        return match[1], match[2], match[3].strip(), min(b.score for b in boxes), caption_preview(boxes)


def _audio_option_rows(groups, lines, playlists):
    """Attach the printed row heading to audio choices sharing the same video."""
    for row in groups:
        if len(row) != 2:
            continue
        a, b = sorted(row, key=lambda button: button["x"])
        programs = [playlists.get(button["destination"][0]) for button in (a, b)]
        if any(not p or len(p.items) != 1 for p in programs):
            continue
        first, second = (p.items[0] for p in programs)
        if (first.clip, first.stc, first.start, first.end) != (second.clip, second.stc, second.start, second.end):
            continue
        audio = [[t.pid for t in item.tracks if t.slot.startswith("A")] for item in (first, second)]
        if audio[0] == audio[1] or any(len(pids) != 1 for pids in audio):
            continue
        y = a["y"] + a["size"][1] / 2
        left = a["x"] + a["size"][0] / 2
        right = b["x"] + b["size"][0] / 2
        boxes = [t for t in lines if t.top < y < t.bottom and t.score >= .9]
        labels = [t for t in boxes if t.left < left < right < t.right]
        headers = [t for t in boxes if t.right < a["x"] and a["x"] - t.right < 4 * (t.bottom - t.top)]
        if len(labels) != 1 or len(headers) != 1:
            continue
        label, heading = labels[0], headers[0]
        parts = re.split(r"\s*[/\uff0f]\s*", label.text)
        if len(parts) != 2 or not all(parts) or parts[0] == parts[1]:
            continue
        for button, option in zip((a, b), parts):
            cell = replace(label, left=button["x"], right=button["x"] + button["size"][0])
            yield button["id"], (heading.text + " " + option, "", min(heading.score, label.score),
                                 numbered_preview(None, heading, cell))


def _audio_option_columns(page, buttons, playlists):
    """Match titles above thumbnails to repeated soundtrack choices below them."""
    lines = page.get("lines", ())
    columns = {}
    for button in buttons:
        targets = button.get("destination", ())
        if len(targets) != 1 or button.get("chapter") or not button.get("size"):
            continue
        program = playlists.get(targets[0])
        if not program or len(program.items) != 1:
            continue
        item = program.items[0]
        tracks = [t for t in item.tracks if t.slot.startswith("A")]
        boxes = button_lines(button, lines)
        if len(tracks) != 1 or len(boxes) != 1 or not boxes[0].source or boxes[0].score < .9:
            continue
        key = item.clip, item.stc, item.start, item.end
        columns.setdefault(key, []).append((button, boxes[0], tracks[0]))

    # Require the same pair of captions and audio formats on separate clips.
    # A single-option column must use one of these verified choices.
    pairs = {}
    for column in columns.values():
        if len(column) != 2:
            continue
        column.sort(key=lambda row: row[1].top)
        (_, upper, first), (_, lower, second) = column
        if (first.pid == second.pid or first.stream.audio_format == second.stream.audio_format
                or upper.text == lower.text or lower.top < upper.bottom - 4
                or abs(upper.left + upper.right - lower.left - lower.right) > upper.bottom - upper.top):
            continue
        pair = tuple((line.text, track.stream.audio_format) for _, line, track in column)
        pairs.setdefault(pair, []).append(column)
    repeated = [(pair, group) for pair, group in pairs.items() if len(group) >= 2]
    if len(repeated) != 1:
        return
    pair, group = repeated[0]
    group.extend(c for c in columns.values()
                 if len(c) == 1 and (c[0][1].text, c[0][2].stream.audio_format) in pair)
    top = min(c[0][1].top for c in group)
    headers = {}
    for column in group:
        _, line, _ = column[0]
        h = line.bottom - line.top
        if line.top - top > h / 2:
            continue
        labels = [b for b in lines if b.bottom <= top and top - b.top <= 7 * h
                  and abs(b.left + b.right - line.left - line.right) <= h
                  and b.score >= .9 and any(c.isalpha() for c in b.text)]
        if not 1 <= len(labels) <= 2 or any(b.get("commands") and button_lines(b, labels) for b in buttons):
            continue
        labels.sort(key=lambda b: b.top)
        text = " ".join(b.text.strip() for b in labels)
        headers.setdefault(text, []).append((column, labels))
    if len(headers) < 2:
        return
    for heading, choices in headers.items():
        if len(choices) != 1:
            continue
        column, labels = choices[0]
        for button, option, _ in column:
            boxes = [*labels, option]
            yield button["id"], (f"{heading} {option.text}", content_label([b.text for b in labels]),
                                 min(b.score for b in boxes), option_preview(labels, top, option))


def _numbered_row(page, buttons, row, ocr):
    """Read each number from its own button beside or beneath a shared bonus heading."""
    if len(row) < 2 or not page.get("source") or len({b["destination"] for b in row}) != len(row):
        return
    if any(w > 2 * h for w, h in (b["size"] for b in row)):
        return
    row = sorted(row, key=lambda b: b["x"])
    x, y = row[0]["x"], row[0]["y"]
    height = row[0]["size"][1]
    labels = [line for line in page.get("lines", ()) if 0 <= y - line.bottom <= height
              and x - height <= line.left and line.score >= .92 and not _control(line.text)]
    if labels:
        if abs(min(l.left for l in labels) - x) > height or len(list(text_rows(labels))) != 1:
            return
        if any(b["commands"] and button_lines(b, labels) for b in buttons):
            return
        labels.sort(key=lambda l: l.left)
        if any(b.left - a.right > height for a, b in zip(labels, labels[1:])):
            return
        text = " ".join(line.text.strip() for line in labels)
        heading = replace(labels[0], text=text, top=min(l.top for l in labels), bottom=max(l.bottom for l in labels),
                          right=labels[-1].right, score=min(l.score for l in labels))
    else:
        # The heading and every option can form one OCR line. Read the
        # prefix independently and require the complete numbered sequence.
        end = row[-1]["x"] + row[-1]["size"][0] / 2
        lines = [l for l in page.get("lines", ()) if l.score >= .92 and l.left < x - height
                 and l.right >= end and l.top <= y + height / 2 < l.bottom]
        if len(lines) != 1:
            return
        heading = _read_strip(ocr, [replace(lines[0], right=x)])
        if not heading or heading.score < .92 or not any(c.isalpha() for c in heading.text):
            return
        text = heading.text
        expected = text + "".join(str(i) for i in range(1, len(row) + 1))
        if ("".join(c for c in normalize("NFKC", lines[0].text) if c.isalnum())
                != "".join(c for c in normalize("NFKC", expected) if c.isalnum())):
            return
    numbers = []
    for index, button in enumerate(row, 1):
        number = _read_strip(ocr, [_button_strip(button, page["source"])])
        if not number or number.score < .92 or normalize("NFKC", number.text) != str(index):
            return
        numbers.append(number)
    for button, number in zip(row, numbers):
        yield button["id"], (f"{text} {number.text}", content_label([text]), min(heading.score, number.score),
                             numbered_preview(None, heading, number))


def _gallery_options(page, row, playlists, ocr):
    """Match adjacent mode buttons to the heading of a still gallery."""
    if len(row) != 2 or not playlists:
        return {}
    names = {b["destination"][0] for b in row}
    if len(names) != 2 or not names <= playlists.keys():
        return {}
    if not any(len(playlists[n].items) > 1 and all(p.still for p in playlists[n].items) for n in names):
        return {}
    left = min(b["x"] for b in row)
    right = max(b["x"] + b["size"][0] for b in row)
    y, h = row[0]["y"], row[0]["size"][1]
    headings = [line for line in page.get("lines", ()) if line.score >= .92 and 0 <= y - line.bottom <= h
                and abs(line.left - left) <= 2 * h and abs(line.right - right) <= 2 * h]
    if len(headings) != 1:
        return {}
    heading, = headings
    text = heading.text.strip()
    if text and category(text[0]).startswith("S"):
        text = text[1:].lstrip()
    if not re.fullmatch(menu_vocabulary().get("gallery_heading", "(?!)"), normalize("NFKC", text), re.I):
        return {}
    options = {}
    for button in row:
        option = read_button_title(button, page, ocr)
        if not option or option[1] or option[2] < .92 or not option[0]:
            return {}
        preview = caption_preview([heading, _button_strip(button, page["source"])])
        options[button["id"]] = f"{text} {option[0]}", "", min(heading.score, option[2]), preview
    return options if len({v[0] for v in options.values()}) == 2 else {}


def _alternating_labels(rows, lines):
    """Match a column of printed labels to pointers alternating on either side."""
    if len(rows) < 4 or any(len(row) != 1 for row in rows):
        return {}
    buttons = sorted((row[0] for row in rows), key=lambda b: b["y"])
    if len({b["destination"][0] for b in buttons}) != len(buttons):
        return {}
    sides = sorted((buttons[::2], buttons[1::2]), key=lambda side: side[0]["x"])
    left = max(b["x"] + b["size"][0] / 2 for b in sides[0])
    right = min(b["x"] + b["size"][0] / 2 for b in sides[1])
    if left >= right:
        return {}
    labels = {}
    for button in buttons:
        y, height = button["y"], button["size"][1]
        # Smaller pronunciation guides can overlap the lettering.
        matches = [t for t in lines if left < (t.left + t.right) / 2 < right
                   and abs(t.top + t.bottom - 2 * y - height) < height / 2
                   and t.bottom - t.top >= height / 3 and t.score >= .92 and not _control(t.text)]
        if len(matches) != 1:
            return {}
        labels[button["id"]] = matches[0]
    if max(t.left for t in labels.values()) >= min(t.right for t in labels.values()):
        return {}
    names = [t.text for t in labels.values()]
    return {i: (t.text, content_label([t.text]), t.score, caption_preview([t]))
            for i, t in labels.items() if names.count(t.text) == 1}


def _trailer_rows(buttons, lines):
    """Match duplicate counters to adjacent trailer headings and their following rows."""
    columns = {}
    pattern = menu_vocabulary().get("bonus_categories", {}).get("trailer")
    if not pattern:
        return
    for b in buttons:
        boxes = button_lines(b, lines)
        if len(boxes) != 1 or boxes[0].score < .92:
            continue
        line, = boxes
        counter = re.fullmatch(r"([^\W\d_]+)\s+(\d{1,3})", normalize("NFKC", line.text))
        if counter:
            columns.setdefault((b["x"], counter[1]), []).append((b, line, int(counter[2])))
    for rows in columns.values():
        rows.sort(key=lambda t: t[0]["y"])
        if len(rows) < 3:
            continue
        headers = []
        for b, line, _ in rows:
            matches = [t for t in lines if t.right < b["x"] and t.top < (line.top + line.bottom) / 2 < t.bottom
                       and t.score >= .92 and re.search(pattern, t.text, re.I)]
            headers.append(matches)
        if len(headers[0]) != 1 or any(headers[2:]):
            continue
        numbers = [n for _, _, n in rows]
        if not headers[1] and all(b == a + 1 for a, b in zip(numbers, numbers[1:])):
            # A single trailer heading can span a column of chapter
            # counters. Require one uninterrupted run of separate jumps.
            gaps = [b[0]["y"] - a[0]["y"] for a, b in zip(rows, rows[1:])]
            if (min(gaps) > 0 and max(gaps) <= 1.15 * min(gaps)
                    and len({b["destination"] for b, _, _ in rows}) == len(rows)):
                heading, = headers[0]
                for button, line, _ in rows:
                    yield button["id"], (heading.text + " " + line.text, "Promotional video",
                                         min(heading.score, line.score), numbered_preview(None, heading, line))
            continue
        if len(headers[1]) != 1 or numbers != [1, *range(1, len(rows))]:
            continue
        first, second = headers[0][0], headers[1][0]
        if first.text == second.text or abs(first.left - second.left) > first.bottom - first.top:
            continue
        for i, (button, line, _) in enumerate(rows):
            heading = second if i else first
            yield button["id"], (heading.text + " " + line.text, "Promotional video",
                                 min(heading.score, line.score), numbered_preview(None, heading, line))


def _loop_columns(buttons, page, ocr):
    """Confirm adjacent vertical captions against several independent menu jumps."""
    if not page.get("loop_background") or not page.get("source"):
        return {}
    keys = [b for b in buttons if b.get("size") and 16 <= b["size"][0] <= 90
            and b["size"][1] >= 3 * b["size"][0] and not button_lines(b, page.get("lines", ()))]
    if len(keys) < 3:
        return {}
    width = sorted(b["size"][0] for b in keys)[len(keys) // 2]
    top = sorted(b["y"] for b in keys)[len(keys) // 2]
    keys = sorted((b for b in keys if abs(b["y"] - top) <= 2 * width), key=lambda b: b["x"])
    if len(keys) < 3 or any(b["x"] + b["size"][0] > c["x"] for b, c in zip(keys, keys[1:])):
        return {}
    labels = {id(b): t for b in keys if (t := vertical_option(b, page, ocr, column_width=width))}
    if len({t[0] for t in labels.values()}) >= 3 and len(labels) * 2 > len(keys):
        return labels
    return {}


def extra_button_rows(page, buttons, ocr, playlists):
    """Split a shared line of bonus titles at its authored selection boundaries."""
    if not ocr or not ocr.enabled:
        return {}
    groups = {}
    for button in buttons:
        if button.get("size") and len(button.get("destination", ())) == 1 and not button.get("chapter"):
            groups.setdefault((button["y"], button["size"][1]), []).append(button)
    if aligned := _alternating_labels(groups.values(), page.get("lines", ())):
        return aligned
    readings = dict(_trailer_rows((b for row in groups.values() for b in row), page.get("lines", ())))
    choices = [b for row in groups.values() for b in row if b["destination"][0] in playlists]
    if len({b["destination"][0] for b in choices}) >= 3:
        columns = _loop_columns(choices, page, ocr)
        for b in choices:
            if reading := columns.get(id(b)):
                text, score, preview = reading
                if not _control(text):
                    readings[b["id"]] = text, content_label([text]), score, preview
    # A cursor may have no normal graphic. Accept only a column of
    # consecutive printed episodes aligned to distinct whole-title jumps.
    columns = {}
    for button in buttons:
        if (button.get("size") or button.get("auto") or button.get("chapter")
                or len(button.get("destination", ())) != 1):
            continue
        x, y = button["x"], button["y"]
        labels = [t for t in page.get("lines", ()) if t.top <= y + (t.bottom - t.top) / 2 <= t.bottom
                  and 0 <= t.left - x <= 2 * (t.bottom - t.top) and t.score >= .92]
        if len(labels) == 1 and (parts := numbered_caption(labels[0].text)) and parts[0] and parts[2]:
            columns.setdefault(x, []).append((button, labels[0], parts[0]))
    for column in columns.values():
        column.sort(key=lambda t: t[0]["y"])
        if (len(column) >= 3 and len({b["destination"] for b, _, _ in column}) == len(column)
                and len({n - i for i, (_, _, n) in enumerate(column)}) == 1):
            for button, line, _ in column:
                readings[button["id"]] = line.text, "", line.score, caption_preview([line])
    # Light text can disappear beside a high-contrast episode number.
    # Re-read the whole title band when the counter is a separate box.
    for button in buttons:
        if not button.get("size") or len(button.get("destination", ())) != 1:
            continue
        w, h = button["size"]
        if not h or w < 6 * h:
            continue
        boxes = sorted(button_lines(button, page.get("lines", ())), key=lambda t: t.left)
        if not boxes or boxes[0].score < .92 or not (counter := numbered_caption(boxes[0].text)):
            continue
        first = boxes[0]
        if (counter[2] or first.right - button["x"] > w / 2
                or any(t.top >= first.bottom or t.bottom <= first.top for t in boxes[1:])):
            continue
        band = replace(first, left=first.right + 2, right=button["x"] + w + 4,
                       top=button["y"] - 3, bottom=button["y"] + h + 4)
        title = _read_strip(ocr, [band])
        if (title and title.score >= .92 and not _control(title.text)
                and all(t.text in title.text for t in boxes[1:])):
            readings[button["id"]] = (counter[1] + " " + title.text, "", min(first.score, title.score),
                                       caption_preview([first, title]))
    # Some focus rectangles contain only a cursor. Match the caption
    # immediately to its right when the same layout repeats on the page.
    cursors = {}
    lines = page.get("lines", ())
    for button in buttons:
        w, h = button.get("size", (0, 0))
        if not h or not .75 * h <= w <= 1.25 * h or not button["commands"] or button_lines(button, lines):
            continue
        x, y = button["x"] + w, button["y"]
        labels = [t for t in lines if 0 <= t.left - x <= w / 2 and t.score >= .92
                  and t.bottom - t.top >= h / 3 and y < (t.top + t.bottom) / 2 < y + h]
        if len(labels) == 1:
            cursors.setdefault((w, h), []).append((button, labels[0]))
    for group in cursors.values():
        if len(group) < 3 or len({t for _, t in group}) != len(group):
            continue
        for button, line in group:
            if len(button.get("destination", ())) == 1 and not _control(line.text):
                readings[button["id"]] = line.text, content_label([line.text]), line.score, caption_preview([line])
    # A cursor at the far end of each title moves horizontally with
    # the text width. Require a complete column of consecutive episodes.
    rows = []
    for group in groups.values():
        if len(group) != 1:
            break
        button, = group
        w, h = button["size"]
        middle = button["y"] + h / 2
        adjacent = [t for t in lines if t.top <= middle <= t.bottom and abs(t.right - button["x"]) <= w / 2]
        if (not h or not .75 * h <= w <= 1.5 * h or len(adjacent) != 1 or adjacent[0].score < .8
                or not (parts := numbered_caption(adjacent[0].text)) or not parts[2]):
            break
        rows.append((button, adjacent[0], parts[0]))
    else:
        rows.sort(key=lambda t: t[1].top)
        if (len(rows) >= 3 and len({n - i for i, (_, _, n) in enumerate(rows)}) == 1
                and all(abs(t.left - rows[0][1].left) <= t.bottom - t.top for _, t, _ in rows)):
            for button, line, _ in rows:
                readings[button["id"]] = line.text, "", line.score, caption_preview([line])
    # A cropped kana can be confused in the shared qualifier on two credit buttons.
    # Only resolve a unique one-glyph discrepancy when both OP and ED agree.
    credits = {}
    vocabulary = menu_vocabulary().get("labels", {})
    for row in groups.values():
        if options := _gallery_options(page, row, playlists, ocr):
            readings.update(options)
            continue
        for button in row:
            boxes = button_lines(button, page.get("lines", ()))
            if recovered := _whole_button(button, page, boxes, ocr):
                line, preview = recovered
                text = line.text.strip()
                readings[button["id"]] = text, content_label([text]), line.score, preview
                continue
            if len(boxes) == 1 and (colored := _color_lettering(button, page, ocr)):
                text, score, preview = colored
                label = content_label([text])
                # Separators can disappear entirely in page OCR. Require the
                # digits and words to agree before restoring punctuation.
                plain = "".join(c for c in boxes[0].text if c.isalnum())
                if score > boxes[0].score or label or plain == "".join(c for c in text if c.isalnum()):
                    readings[button["id"]] = text, label, score, preview
                    continue
            if len(boxes) != 1:
                continue
            line = recheck_caption(boxes[0], ocr)
            if line.text[-2:-1] == " " and line.text[-1:].isalpha() and page.get("source"):
                # The detector may crop the corner that distinguishes a digit.
                x, y = button["x"], button["y"]
                w, h = button["size"]
                crop = Line("", 0, x, y, x + w, y + h, page["source"])
                retry = _read_strip(ocr, [crop])
                if (retry and retry.score > line.score and retry.text[:-1] == line.text[:-1]
                        and retry.text[-1:].isdecimal()):
                    line = retry
            if line.score < .9:
                continue
            if line is not boxes[0]:
                text = line.text.lstrip("\u00b7\u2022\u30fb ")
                readings[button["id"]] = text, content_label([text]), line.score, caption_preview([line])
                continue
            if "".join(normalize("NFKC", line.text).upper().split()) in menu_vocabulary().get("play_all", ()):
                links = [b for group in groups.values() for b in group]
                if heading := _extra_heading(page["lines"], links, line, gap=3):
                    heading = recheck_caption(heading, ocr)
                    readings[button["id"]] = heading.text, "", heading.score, caption_preview([heading])
                continue
            text = "".join(line.text.split())
            if len(text) < 7 or not text.endswith(("OP", "ED")):
                continue
            key = button["x"], button["size"], text[:-2]
            credits.setdefault(key, {})[text[-2:]] = button, line
    for (_, _, prefix), pair in credits.items():
        if len(pair) != 2:
            continue
        matches = [word[:-2] for word, label in vocabulary.items() if label == "Clean opening"
                   and word.endswith("OP") and vocabulary.get(word[:-2] + "ED") == "Clean ending"
                   and len(word) == len(prefix) + 2 and sum(x != y for x, y in zip(word, prefix)) == 1]
        if len(matches) == 1:
            for suffix, (button, line) in pair.items():
                text = matches[0] + suffix
                readings[button["id"]] = text, vocabulary[text], line.score, caption_preview([line])
    for (top, height), row in groups.items():
        readings.update(_numbered_row(page, buttons, row, ocr))
        if len(row) < 2:
            continue
        row.sort(key=lambda b: b["x"])
        boundaries = [b["x"] for b in row[1:]]
        if any(abs(b["x"] + b["size"][0] - edge) > height / 4 for b, edge in zip(row, boundaries)):
            continue
        lines = [l for l in page.get("lines", ()) if top <= (l.top + l.bottom) / 2 < top + height
                 and row[0]["x"] <= l.left < row[-1]["x"] + row[-1]["size"][0]]
        if len(lines) < 2:
            continue
        heading, titles = lines[-2:]
        if not (titles.left < boundaries[0] and boundaries[-1] < titles.right and heading.bottom <= titles.top + 6):
            continue
        label = _credit_heading(heading) if heading.score >= .92 else ""
        # A slash or divider can straddle both focus rectangles.
        inset = (titles.bottom - titles.top) // 2
        for button in row:
            x = button["x"]
            strip = replace(titles, left=max(titles.left, x + inset),
                            right=min(titles.right, x + button["size"][0] - inset))
            if strip.left >= strip.right or not (caption := _read_strip(ocr, [strip])) or not caption.text:
                continue
            text = caption.text
            if label == "Clean opening" and text.startswith("0P"):
                text = "O" + text[1:]
            readings[button["id"]] = text, label, caption.score, caption_preview([strip])
    # Several bonus grids can share a page. A full-width control after a
    # grid starts a new section even if the hit rectangles touch.
    lines = page.get("lines", ())
    heading = None
    bottom = columns = 0
    for (top, height), row in sorted(groups.items()):
        left = min(b["x"] for b in row)
        right = max(b["x"] + b["size"][0] for b in row)
        if top != bottom or len(row) != columns:
            heading = None
        if len(row) > 1:
            # A static heading can be split across the first row's button
            # images. Only the lettering below it changes on focus.
            ink_top = min(b["ink"][1] if b.get("ink") else top for b in row)
            headers = [l for l in lines if top - height / 2 <= l.bottom <= ink_top and l.score >= .92
                       and abs(l.left + l.right - left - right) < height and not _control(l.text)
                       and not any(b["commands"] and button_lines(b, [l]) for b in buttons)]
            if headers:
                heading = headers[0] if len(headers) == 1 else None
        bottom, columns = top + height, len(row)
        if not heading or abs(heading.left + heading.right - left - right) > height:
            continue
        for button in row:
            boxes = button_lines(button, lines)
            if len(boxes) != 1 or _control(boxes[0].text):
                continue
            line = boxes[0]
            text, label, score, _ = readings.get(button["id"], (line.text, "", line.score, ""))
            if text == heading.text or (_credit_heading(heading) and not ordinal_heading(line)):
                continue
            label = label or content_label([heading.text])
            readings[button["id"]] = (f"{heading.text} {text}", label, min(score, heading.score),
                                      numbered_preview(None, heading, line))
    # A slash-separated line can span several adjacent hit areas. Only
    # the highlighted ink, not the clickable padding, belongs to a title.
    for line in lines:
        parts = re.split(r"[/\uff0f]", line.text.strip(" /\uff0f"))
        if len(parts) < 2 or not all(part.strip() for part in parts):
            continue
        cells = [b for row in groups.values() for b in row if b.get("ink")
                 and line.left <= sum(b["ink"][::2]) / 2 <= line.right
                 and line.top <= sum(b["ink"][1::2]) / 2 <= line.bottom]
        if len(cells) != len(parts) or len({b["destination"] for b in cells}) != len(cells):
            continue
        for button in cells:
            left, top, right, bottom = button["ink"]
            pad = (bottom - top) // 6
            box = replace(line, left=left - pad, right=right + pad, top=top - pad, bottom=bottom + pad)
            caption = _read_strip(ocr, [box])
            if caption and caption.text and caption.score >= .75 and not _control(caption.text):
                readings[button["id"]] = (caption.text, content_label([caption.text]), caption.score,
                                          caption_preview([box]))
    if playlists and len(buttons) >= 4:
        readings.update(_audio_option_columns(page, buttons, playlists))
        readings.update(_audio_option_rows(groups.values(), lines, playlists))
        # A Play All entry independently verifies the left-to-right order
        # of the individual clips below it. Use the captions, not the art.
        for row in groups.values():
            if len(row) < 2:
                continue
            ordered = sorted(row, key=lambda b: b["x"])
            choices = [playlists.get(b["destination"][0]) for b in ordered]
            if any(not p or not p.items for p in choices):
                continue
            items = [p.items[0] for p in choices]
            if (len({(p.clip, p.stc, p.start, p.end) for p in items}) == len(items) and any(
                    len(p.items) >= len(items) and list(p.items[:len(items)]) == items for p in playlists.values())
                    and (labels := thumbnail_captions(ordered, lines, ocr, numbered=False))):
                for b, (_, text, score, preview) in zip(ordered, labels):
                    readings[b["id"]] = text, content_label([text]), score, preview
    # A partial reading can contain just the paired brackets around a missing word.
    return {key: value for key, value in readings.items()
            if any(not c.isspace() and category(c) not in ("Ps", "Pe") for c in value[0])}


def credit_grid_labels(page, buttons, playlists):
    """Confirm a shared credit label with the layout and identical playback lengths."""
    if not playlists:
        return
    lines = page.get("lines", ())
    headings = [(line, label) for line in lines if line.score >= .92 and (label := _credit_heading(line))
                and not any(b["commands"] and button_lines(b, [line]) for b in buttons)]
    rows = {}
    for button in buttons:
        targets = button.get("destination", ())
        if button.get("size") and not button.get("chapter") and len(targets) == 1 and targets[0] in playlists:
            rows.setdefault(button["y"], []).append((button, targets[0]))
    if not rows:
        return
    # OCR can merge adjacent OP and ED buttons into one line. A repeated
    # qualifier and equal playback lengths identify the pair, not its exact spelling.
    for line in lines:
        text = "".join(line.text.split()).upper()
        left, right = text[:len(text) // 2], text[len(text) // 2:]
        if len(left) <= 2 or left[:-2] != right[:-2] or {left[-2:], right[-2:]} != {"OP", "ED"}:
            continue
        mid = (line.top + line.bottom) / 2
        pair = sorted((b["x"], name) for y, row in rows.items() for b, name in row
                      if y <= mid < y + b["size"][1] and line.left <= b["x"] + b["size"][0] / 2 < line.right)
        if len(pair) != 2:
            continue
        (_, first), (_, second) = pair
        if first != second and playlists[first].duration == playlists[second].duration:
            for name, caption in ((first, left), (second, right)):
                yield name, "Clean opening" if caption.endswith("OP") else "Clean ending", None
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
    if button.get("ink"):
        left, top, _, bottom = button["ink"]
        # The first hit rectangle sometimes includes an otherwise static
        # group heading, printed beside the first numbered chapter.
        if left - x > height and button.get("chapter") and button["chapter"][1] == 0:
            labels = [l for l in page.get("lines", ()) if x <= l.left and l.right <= left
                      and top <= (l.top + l.bottom) / 2 <= bottom and l.score >= .92]
            if len(labels) == 1 and not _control(labels[0].text):
                return labels[0]
    left = [line for line in page.get("lines", ()) if 0 <= x - line.right <= height
            and y <= (line.top + line.bottom) / 2 < y + height]
    if len(left) != 1 or left[0].score < .92:
        return None
    heading = left[0]
    buttons = [b for group in page["bogs"] for b in group["buttons"] if b["commands"]]
    if any(button_lines(b, left) for b in buttons) or _control(heading.text):
        return None
    if _credit_heading(heading) or re.fullmatch(menu_vocabulary().get("extra_group", ""), heading.text.strip(), re.I):
        return heading
    # A static row heading can name a multi-part extra with arbitrary text.
    # Verify the neighbouring chapter jumps and the mixed-program menu.
    target = button.get("chapter")
    if (target and target[1] == 0 and not numbered_caption(heading.text)
            and any(b.get("destination") and b["destination"] != (target[0],) for b in buttons)
            and any(b.get("chapter") and b["chapter"][0] == target[0] and b["chapter"][1] > 0
                    and b["x"] > x and y <= b["y"] < y + height for b in buttons)):
        return heading


def _button_strip(button, source):
    """Include the same small margin as the menu preview around the button lettering."""
    x, y = button["x"], button["y"]
    width, height = button["size"]
    return Line("", 0, x - 4, y - 3, x + width + 4, y + height + 3, source)


def _extra_heading(lines, buttons, row, *, gap=1):
    """Find the centered static heading immediately above one or more numbered rows."""
    while row:
        height = row.bottom - row.top
        center = (row.left + row.right) / 2
        above = [b for b in lines if b.top < row.top and -height / 3 <= row.top - b.bottom <= height * gap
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


def numbered_pictures(page, buttons, *, captioned=False):
    """Match consecutive chapter jumps to individual opaque scene pictures."""
    source, left, top = page["source"]
    if source.mode != "RGBA":
        return False
    # Some discs print the same word followed by the chapter number
    # below every picture. Verify the whole row without assuming a language.
    captions = []
    if captioned:
        prefixes = set()
        for button in buttons:
            lines = button_lines(button, page.get("lines", ()))
            if len(lines) != 1 or lines[0].score < .92:
                return False
            match = re.fullmatch(r"(\D+?)[ .#-]*(\d{1,4})", normalize("NFKC", lines[0].text.strip()))
            if not match or int(match[2]) != button["chapter"][1] + 1:
                return False
            prefixes.add(match[1])
            captions.append(lines[0].top)
        if len(prefixes) != 1:
            return False
    import cv2

    alpha = np.asarray(source.getchannel("A"))
    boxes = []
    for shape in cv2.findContours(np.uint8(alpha >= 128), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(shape)
        if h >= 40 and 1.2 * h < w < 2.5 * h and cv2.contourArea(shape) >= .9 * w * h:
            boxes.append((left + x, top + y, w, h))
    tiles = []
    for index, button in enumerate(buttons):
        x, y = button["x"], button["y"]
        w, h = button["size"]
        if captioned:
            choices = [(a, b, width, height) for a, b, width, height in boxes
                       if x <= a and a + width <= x + w and y <= b and b + height <= captions[index] + 2
                       and height >= .65 * h and width >= .85 * w]
        else:
            # The selectable area can be just a corner of the picture.
            choices = [(a, b, width, height) for a, b, width, height in boxes
                       if a <= x and x + w <= a + width and b <= y and y + h <= b + height
                       and height >= 2 * h and width >= 3 * w]
        if len(choices) != 1:
            return False
        tiles.append(choices[0])
    _, _, widths, heights = zip(*tiles)
    if len(set(tiles)) != len(tiles) or any(max(axis) > 1.15 * min(axis) for axis in (widths, heights)):
        return False
    for button, (x, y, w, h) in zip(buttons, tiles):
        button["chapter_preview"] = Line("", 0, x, y, x + w, y + h, page["source"])
    return True


def counter_pictures(panels):
    """Locate stills above small chapter counters by comparing the same grid on successive pages."""
    import cv2

    # Ignore static artwork. The same picture bounds must explain every
    # counter with no shared cells and no competing labels inside the buttons.
    buttons = panels[0][1]
    height = max(b["size"][1] for b in buttons)
    centers = [b["x"] + b["size"][0] // 2 for b in buttons]
    if any(abs(b["x"] + b["size"][0] // 2 - x) > height // 2
           for _, row in panels[1:] for x, b in zip(centers, row)):
        return
    # Compact digits can be several times smaller than the picture above.
    step = min(b - a for a, b in zip(centers, centers[1:]))
    margin = max(2 * height, step // 2)
    left = min(b["x"] for b in buttons) - margin
    top = min(b["y"] for b in buttons) - max(3 * height, step)
    right = max(b["x"] + b["size"][0] for b in buttons) + margin
    bottom = max(b["y"] for b in buttons) + height
    for page, _ in panels:
        source, x, y = page["source"]
        left, top = max(x, left), max(y, top)
        right, bottom = min(x + source.width, right), min(y + source.height, bottom)
    low = high = None
    for page, _ in panels:
        crop = caption_image(page["source"], left, top, right, bottom)
        if crop is None:
            return
        pixels = np.asarray(crop.convert("L"))
        low = pixels if low is None else np.minimum(low, pixels)
        high = pixels if high is None else np.maximum(high, pixels)
    mask = cv2.morphologyEx((high - low >= 15).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    tiles = {}
    for shape in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(shape)
        if h < 40 or not 1.2 * h < w < 2.5 * h or cv2.contourArea(shape) < .65 * w * h:
            continue
        x += left
        y += top
        matches = [i for i, b in enumerate(buttons)
                   if abs(2 * x + w - 2 * b["x"] - b["size"][0]) < w / 3
                   and abs(y + h - b["y"]) <= b["size"][1]]
        if len(matches) == 1:
            if matches[0] in tiles:
                return
            tiles[matches[0]] = x, y, w, h
    if len(tiles) != len(buttons):
        return
    _, _, widths, heights = zip(*tiles.values())
    if any(max(axis) > 1.15 * min(axis) for axis in (widths, heights)):
        return
    for page, row in panels:
        for i, button in enumerate(row):
            x, y, w, h = tiles[i]
            button["chapter_preview"] = Line("", 0, x, y, x + w, y + h, page["source"])


def option_markers(page, lines):
    """Separate repeated graphic bullets from option names on one menu."""
    symbols = [t.text[0] for t in lines if t.text and category(t.text[0]).startswith("S")]
    if len(symbols) < 3 or not page.get("source"):
        return lines
    repeated = {c for c in set(symbols) if symbols.count(c) >= 3}
    if not repeated:
        return lines
    trimmed = {}
    for group in page["bogs"]:
        for button in group["buttons"]:
            if not button.get("size") or not button["commands"]:
                continue
            x, y = button["x"], button["y"]
            w, h = button["size"]
            if not 0 < 2 * h < w:
                continue
            boxes = button_lines(button, lines)
            if not boxes:
                continue
            line = min(boxes, key=lambda b: b.left)
            if (not line.text or abs(line.left - x) > h or line.text[0] not in repeated
                    and not (len(boxes) > 1 and len(line.text) == 1 and line.text.isdecimal())):
                continue
            # A wide marker may also be read as a single digit. Require a
            # clear gap and lettering taller than the mark in the same key.
            crop = caption_image(page["source"], x, y, x + w, y + h)
            if crop is None:
                continue
            pixels = np.asarray(crop.convert("L"))
            mid = (int(pixels.min()) + int(pixels.max())) / 2
            ink = pixels < mid if pixels.mean() > mid else pixels > mid
            cols = np.flatnonzero(ink.any(axis=0))
            gaps = np.flatnonzero(np.diff(cols) > 1)
            if not len(gaps):
                continue
            end, start = map(int, cols[gaps[0]:gaps[0] + 2])
            height = ink[:, :end + 1].any(axis=1).sum()
            if (end + 1 - cols[0] >= 1.5 * height and start - end > height / 2
                    and ink[:, start:].any(axis=1).sum() > 1.5 * height):
                trimmed[id(line)] = replace(line, text=line.text[1:].lstrip(), left=x + start)
    if sum(t.text[0] in repeated for t in lines if id(t) in trimmed) < 2:
        return lines
    return [v for t in lines if (v := trimmed.get(id(t), t)).text]


def _upright_label(button, page, ocr):
    """Read stacked upright lettering in the center of a narrow chapter key."""
    from PIL import Image

    x, y = button["x"], button["y"]
    w, h = button["size"]
    # Leave out the key border and the shadow below the lettering.
    crop = caption_image(page["source"], x + w // 4, y, x + w - w // 4, y + 7 * h // 8)
    if crop is None:
        return
    pixels = np.asarray(crop.convert("L"))
    ink = pixels < 140 if pixels.mean() >= 160 else pixels > 140
    rows = np.flatnonzero(ink.sum(axis=1) > 1)
    if not len(rows) or not .03 < ink.mean() < .4 or ink[:, (0, -1)].any():
        return
    size = h // 5
    glyphs = []
    for group in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):
        first, after = int(group[0]), int(group[-1]) + 1
        if glyphs and after - glyphs[-1][0] <= size:
            glyphs[-1] = glyphs[-1][0], after
        else:
            glyphs.append((first, after))
    if not 2 <= len(glyphs) <= 6:
        return
    tiles = []
    for first, after in glyphs:
        cols = np.flatnonzero(ink[first:after].any(axis=0))
        tile = pixels[first:after, cols[0]:cols[-1] + 1]
        if max(tile.shape) > size:
            return
        if tile.shape[1] < tile.shape[0] * .4:
            tile = np.rot90(tile)
        tiles.append(tile)
    cell = max(max(tile.shape) for tile in tiles)
    if cell < 10:
        return
    # Compare original lettering and a high-contrast rendering.
    candidates = []
    for pitch, contrast in ((cell, False), (cell + 2, False), (cell + 2, True)):
        strip = Image.new("L", (pitch * len(tiles) + 6, pitch + 7), 255)
        for i, tile in enumerate(tiles):
            values = tile if pixels.mean() >= 160 else 255 - tile
            if contrast:
                values = np.where(values < 140, 0, 255).astype("uint8")
            glyph = Image.fromarray(values)
            strip.paste(glyph, (i * pitch + (pitch - glyph.width) // 2 + 3, (strip.height - glyph.height) // 2))
        lines = ocr.read(strip.convert("RGB"), single_line=True)
        if len(lines) == 1 and chapter_label(lines[0].text):
            candidates.append(lines[0])
            if lines[0].score >= .98:
                break
    if candidates and len({line.text for line in candidates}) == 1:
        line = max(candidates, key=lambda t: t.score)
        return line.text, line.score, button_preview(button, page)


def _column_captions(marks, page, ocr):
    """Confirm vertical text with several independent chapter keys in one row."""
    if not ocr or not ocr.enabled or not page.get("source"):
        return {}
    if len({target for _, target in marks}) >= 3:
        if labels := _loop_columns((b for b, _ in marks), page, ocr):
            return labels
    rows = {}
    for button, (name, _) in marks:
        w, h = button.get("size", (0, 0))
        if 64 <= w < h < 2 * w and h <= 320 and not button.get("scene_tile"):
            rows.setdefault((name, button["y"], h), []).append(button)
    captions = {}
    for row in rows.values():
        if len(row) < 3 or len({b["x"] for b in row}) != len(row):
            continue
        found = {id(b): label for b in row if (label := _upright_label(b, page, ocr))}
        if len({text for text, score, _ in found.values() if score >= .92}) >= 2:
            captions.update(found)
    return captions


def _icon_labels(marks, page, ocr):
    """Match printed chapter names to a column of focus icons."""
    if len(marks) < 3:
        return {}
    # Some IG buttons paint just a cursor. The label starts beside its
    # right edge, outside the rectangle used to move the highlight.
    adjacent = {}
    for button, target in marks:
        w, h = button.get("size", (0, 0))
        x, y = button["x"] + w, button["y"] + h / 2
        if not 0 < h <= w or target in adjacent:
            break
        lines = [line for line in page.get("lines", ()) if line.top <= y <= line.bottom
                 and abs(line.left - x) <= w / 2 and line.right - line.left > w
                 and line.bottom - line.top >= h and line.score >= .75]
        if len(lines) != 1 or lines[0] in adjacent.values():
            break
        adjacent[target] = lines[0]
    else:
        if len({l.text for l in adjacent.values() if l.score >= .92 and chapter_label(l.text)}) >= 2:
            return adjacent
    if not page.get("loop_background"):
        return {}
    labels = {}
    for button, target in marks:
        w, h = button.get("size", (0, 0))
        x, y = button["x"], button["y"]
        if not 0 < w < h or target in labels:
            return {}
        # Ignore small phonetic guides above the lettering.
        boxes = [line for line in page["lines"] if x + w <= line.left < x + w + h
                 and y < (line.top + line.bottom) / 2 < y + h and line.bottom - line.top > h / 3
                 and chapter_label(line.text)]
        if len(boxes) > 1 or boxes and boxes[0] in labels.values():
            return {}
        labels[target] = boxes[0] if boxes else None
    # Require a majority of readable captions before retrying isolated rows.
    reliable = [line for line in labels.values() if line and line.score >= .92]
    if len(reliable) * 2 <= len(marks):
        return {}
    width = max(line.right - line.left for line in reliable)
    for button, target in marks:
        if not labels[target] or labels[target].score < .92:
            w, h = button["size"]
            x, y = button["x"] + w, button["y"]
            strip = Line("", 0, x + h // 8, y + 2 * h // 5, x + width + h // 2, y + h, page["source"])
            retry = _read_strip(ocr, [strip])
            if retry and chapter_label(retry.text) and (not labels[target] or retry.score > labels[target].score):
                labels[target] = retry
            elif not labels[target]:
                labels[target] = strip
    return labels


def chapter_label_areas(marks, page, headings=None, ocr=None):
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
    # Some pages place the counters below the active rectangles. Confirm
    # their column positions against the jumps before treating the buttons
    # as pictures. Text inside a film still is not its chapter caption.
    strips = set()
    for key, buttons in rows.items():
        _, y, h = key
        if len(buttons) < 3 or h < 32 or any(b["size"][0] <= h for b, _ in buttons):
            continue
        numbers = {n for b, n in buttons for line in lines
                   if y + h <= line.top < y + h * 1.5 and line.score >= .92 and line.text.isdecimal()
                   and len(line.text) <= 4 and int(line.text) == n + 1
                   and abs(line.left + line.right - 2 * b["x"] - b["size"][0]) < b["size"][0] / 4}
        if len(numbers) * 2 > len(buttons):
            strips.add(key)
    icons = _icon_labels(marks, page, ocr)
    columns = {} if icons else _column_captions(marks, page, ocr)
    label_rows = _chapter_label_rows(rows, lines, headings)
    # Some scene menus print the actual title between a thumbnail and
    # a generic chapter counter. Verify the counter against the jump.
    counters = {}
    for button, target in marks:
        boxes = button_lines(button, lines)
        if len(boxes) < 2:
            continue
        last = max(boxes, key=lambda b: b.bottom)
        counter = "".join(c for c in normalize("NFKD", last.text) if c.isalnum()).lower()
        if not counter.startswith("chapter") or not counter[7:] or len(counter[7:]) > 4:
            continue
        if counter[7:].isdecimal() and int(counter[7:]) != target[1] + 1:
            continue
        above = [b for b in boxes if b.top < last.top and abs(last.top - b.bottom) < last.bottom - last.top]
        if above:
            nearest = max(above, key=lambda b: b.bottom)
            counters[target] = nearest
    for button, target in marks:
        w, h = button.get("size", (0, 0))
        x, y = button["x"], button["y"]
        if id(button) in columns:
            yield dict(button, vertical_caption=columns[id(button)]), target
            continue
        if target in icons:
            line = icons[target]
            yield dict(button, x=line.left, y=line.top, size=(line.right - line.left, line.bottom - line.top),
                       scene_labels=[line]), target
            continue
        if (target[0], y, h) in strips and not button.get("thumbnail"):
            yield dict(button, thumbnail=Line("", 0, x, y, x + w, y + h, page["source"])), target
            continue
        row = label_rows.get((target[0], y, h, target[1]))
        if len(counters) >= 2 and target in counters:
            title = counters[target]
            yield dict(button, x=title.left, y=title.top, size=(title.right - title.left, title.bottom - title.top),
                       chapter_strip=title), target
            continue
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
    return bool(_chapter_pattern().fullmatch(text)) or all(
        _chapter_pattern().fullmatch(part.strip()) for part in re.split(r"[+\uff0b]", text))


def _chapter_contrast(image, fragmented):
    """Try the original strokes before isolating lettering from a textured background."""
    import cv2
    from PIL import Image, ImageOps

    gray = image.convert("L")
    yield ImageOps.autocontrast(gray)
    # A tightly cropped control can touch all four edges of the text.
    margin = max(2, round(image.height / 4))
    yield ImageOps.expand(image, (2 * margin, margin), fill=image.getpixel((0, 0)))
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


def chapter_card_labels(page, targets, marks, ocr):
    """Match interchangeable scene pictures to the jumps that select them."""
    from PIL import Image, ImageOps

    groups = [(palette, cards) for palette, cards in page["cards"] if len(cards) in (len(targets), len(targets) + 1)]
    if len(groups) != 1:
        return {}
    palette, cards = groups[0]
    # An automatic button enables a picture, then moves focus to the
    # chapter button. The initial picture need not be the first chapter.
    jumps = {b["id"]: mark + 1 for b, (_, mark) in marks}
    links = {}
    for group in page["bogs"]:
        own = {b["id"] for b in group["buttons"]}
        for button in group["buttons"]:
            commands = button["commands"]
            if not button.get("auto") or len(commands) < 24:
                continue
            enable, picture, _, focus, target, panel = struct.unpack_from(">6I", commands, len(commands) - 24)
            if enable != 0x31800004 or picture not in cards:
                continue
            if len(commands) == 24 and focus == 0x51c00003 and target & 0x80000000 and not panel:
                target &= 0xffff
            elif focus == 0x31800004 and target != button["id"] and target in own:
                # Enabling a replacement in the selected overlap group
                # moves focus to it. Earlier commands may save the focus
                # and reset other groups, but must not redirect this key.
                if any(not (op == 0x50000001 or op == 0x31800004 and dst not in own and dst not in cards)
                       for op, dst, _ in struct.iter_unpack(">III", commands[:-24])):
                    continue
            else:
                continue
            if target in jumps and links.setdefault(jumps[target], picture) != picture:
                return {}
    mapped = links.keys() == targets and len(set(links.values())) == len(targets)
    labeled = not any(b.get("size") for b, _ in marks)
    if not mapped and not labeled:
        return {}
    numbers = sorted(targets)
    pictures = [cards[links[n]] for n in numbers] if mapped else list(cards.values())[-len(targets):]
    previews = {}
    captions = {}
    confirmed = 0
    # The initial state may be a blank panel. Do not shift later captions
    # when OCR misses a number or an image has no printed title.
    for number, (width, height, data) in zip(numbers, pictures):
        image = Image.frombytes("P", (width, height), data)
        image.putpalette(palette, rawmode="RGBA")
        if mapped and min(width, height) >= 40:
            card = Line("", 0, 0, 0, width, height, (image.convert("RGBA"), 0, 0))
            if preview := caption_preview([card]):
                previews[number] = "", 0, preview
        if not labeled:
            continue
        image = image.convert("RGB")
        gray = np.asarray(image.convert("L"))
        ink = gray > 140 if np.median(gray[-1]) < 128 else gray < 115
        rows = np.flatnonzero(ink.any(axis=1))
        gaps = np.flatnonzero(np.diff(rows) > 2)
        if not len(gaps):
            continue
        top = int(rows[gaps[-1] + 1])
        if top <= height / 2 or rows[-1] - top < 7:
            continue
        cols = np.flatnonzero(ink[top:].any(axis=0))
        crop = image.crop((max(0, int(cols[0]) - 7), top - 4, min(width, int(cols[-1]) + 8), height))
        strip = ImageOps.expand(crop, (6, 3), fill=image.getpixel((0, height - 1)))
        lines = ocr.read(strip, single_line=True)
        original = Line("", 0, 0, 0, crop.width, crop.height, (crop, 0, 0))
        line = lines[0] if len(lines) == 1 else original
        # Read the printed counter independently of the title. Preserve the
        # preview if only the surrounding cards establish its position.
        match = re.match(r"(\w{1,4})(?:[.\uff0e\u3001):\uff1a-]\s*|\s+)(.+)", line.text)
        title = ""
        if match and match[1].isdecimal():
            if int(match[1]) != number:
                return {}
            confirmed += 1
            title = match[2].strip()
        elif match and len(match[1]) == len(str(number)) and not line.text[match.end(1)].isspace():
            title = match[2].strip()
        captions[number] = title, line.score if title else 0, caption_preview([original])
    return previews | captions if confirmed > len(targets) / 2 else previews


def chapter_strip_labels(choices, page, ocr):
    """Read short labels together when isolated strokes are ambiguous."""
    if (not ocr or not ocr.enabled or not 3 <= len(choices) <= 6
            or len({number for _, number, *_ in choices}) != len(choices)
            or sum(score < .92 for _, _, _, score, _ in choices) < 2
            or not choices[0][0].get("size") or len({b.get("size") for b, *_ in choices}) != 1):
        return {}
    from PIL import Image

    parts = []
    choices = sorted(choices, key=lambda row: row[1])
    for button, *_ in choices:
        x, y = button["x"], button["y"]
        w, h = button["size"]
        image = caption_image(page["source"], x, y, x + w, y + h)
        if image is None or min(image.size) < 24:
            return {}
        # Remove the rounded focus border before joining the original text.
        ink = np.ptp(np.asarray(image.convert("RGB")), axis=2) > 50
        ink[:h // 6] = ink[-(h // 6):] = False
        ink[:, :w // 10] = ink[:, -(w // 10):] = False
        ys, xs = np.nonzero(ink)
        if not len(xs) or xs.max() - xs.min() < h:
            return {}
        parts.append(image.crop((xs.min() - 2, ys.min() - 2, xs.max() + 3, ys.max() + 3)))
    height = max(p.height for p in parts)
    for gap in (height * 3 // 5, height * 2 // 3, height // 5):
        width = sum(p.width for p in parts) + (len(parts) + 1) * gap
        row = Image.new("RGB", (width, height + 8), parts[0].getpixel((0, 0)))
        x = gap
        for part in parts:
            row.paste(part, (x, 4 if gap >= height // 3 else 5))
            x += part.width + gap
        lines = ocr.read(row.resize((int(width * .8), row.height)), single_line=True)
        if len(lines) != 1 or lines[0].score < .92:
            continue
        text = "".join(lines[0].text.split())
        words = _chapter_pattern().findall(text)
        joined = "".join(words)
        # An independently confirmed first label can anchor a complete suffix.
        _, _, first, score, _ = choices[0]
        if len(words) == len(choices) - 1 and text.endswith(joined) and text != joined:
            if score < .92 or not chapter_label(first):
                continue
            words.insert(0, first)
        elif len(words) != len(choices) or joined != text:
            continue
        if all(score < .92 or word == label for word, (_, _, label, score, _) in zip(words, choices)):
            return {number: (word, lines[0].score) for word, (_, number, _, score, _) in zip(words, choices)
                    if score < .92}
    return {}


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
    if label := _outlined_label(image, ocr, chapter=True):
        return label[0], label[1], caption_preview(boxes or [strip])
    if partial or (text.isdecimal() and min(b.score for b in boxes) < .75):
        return "", 0, caption_preview([strip])


def _background_grid(marks, lines, ocr):
    """Match text on the loop video when the buttons have positions but no artwork."""
    xs = sorted({b["x"] for b, _ in marks})
    ys = sorted({b["y"] for b, _ in marks})
    if min(len(xs), len(ys)) < 2:
        return {}
    width, height = xs[1] - xs[0], ys[1] - ys[0]
    if (width <= height or any(abs(b - a - width) > 2 for a, b in zip(xs, xs[1:]))
            or any(abs(b - a - height) > 2 for a, b in zip(ys, ys[1:]))):
        return {}
    cells = {}
    centers = []
    for button, (_, mark) in marks:
        x, y = button["x"], button["y"]
        labels = [l for l in lines if x <= l.left < l.right <= x + width
                  and y <= (l.top + l.bottom) / 2 < y + height and l.score >= .75]
        if len(labels) != 1 or mark in cells:
            return {}
        line, = labels
        centers.append((line.left + line.right) / 2 - x)
        cells[mark] = line, x
    if (max(centers) - min(centers) > width / 6
            or len({l.text for l, _ in cells.values() if chapter_label(l.text)}) < 2):
        return {}
    readings = {}
    for mark, (line, x) in cells.items():
        # Keep room for a missed glyph without crossing into the next cell.
        pad = max(line.bottom - line.top, height // 2)
        region = replace(line, left=max(x, line.left - pad), right=min(x + width, line.right + pad))
        retry = _read_strip(ocr, [region])
        if retry and retry.score >= .92 and retry.text.startswith(line.text):
            line = retry
        readings[mark] = line.text, line.score, caption_preview([region])
    return readings


def quoted_panel_title(lines, buttons):
    """Match a quoted episode heading above one column of chapter controls."""
    if not buttons or any(not b.get("size") for b in buttons):
        return
    x = buttons[0]["x"]
    if any(b["x"] != x for b in buttons):
        return
    edge = max(x + b["size"][0] for b in buttons)
    top = min(b["y"] for b in buttons)
    labels = [t for t in lines if x <= (t.left + t.right) / 2 <= edge and t.bottom <= top
              and t.score >= .85 and _unquote(t.text) != t.text]
    if len(labels) == 1:
        line, = labels
        return _unquote(line.text), line.score, caption_preview([line])


def numbered_still_title(button, number, lines):
    """Match the printed number to the chapter jump under a thumbnail."""
    x, y = button["x"], button["y"]
    w, h = button["size"]
    bottom = y + h
    row = sorted((t for t in lines if abs(t.left + t.right - 2 * x - w) < w / 3
                  and bottom - h / 5 < t.top < bottom + h / 3 and t.score >= .8),
                 key=lambda t: t.top)
    if not 1 <= len(row) <= 2 or abs(row[0].top - bottom) > h / 5:
        return
    line = row[0]
    match = re.fullmatch(r"([0-9]{1,4})(?:\([^()]+\))?[.]\s*(.+)", normalize("NFKC", line.text))
    if not match or int(match[1]) != number:
        return
    text = match[2]
    if len(row) == 2:
        if abs(row[1].top - line.bottom) > (line.bottom - line.top) / 2:
            return
        text += row[1].text
    return text, min(t.score for t in row), caption_preview(row), match[1]


def short_program_labels(buttons, lines, ocr):
    """Match one independently numbered thumbnail and caption per short program."""
    # A numbered picture can have a separately quoted caption just
    # below its visible artwork, outside the selected layer.
    quoted = []
    for button in buttons:
        boxes = button_lines(button, lines)
        if len(boxes) != 1 or not button.get("ink") or not (counter := ordinal_heading(boxes[0])):
            break
        left, _, right, bottom = button["ink"]
        matches = [t for t in lines if 0 <= t.top - bottom <= t.bottom - t.top
                   and t.left < (left + right) / 2 < t.right and t.score >= .92 and _unquote(t.text) != t.text]
        if len(matches) != 1:
            break
        title, = matches
        quoted.append((counter[1], counter[4], _unquote(title.text), title.score, caption_preview([boxes[0], title])))
    else:
        if len({t[0] - i for i, t in enumerate(quoted)}) == 1 and len({t[2] for t in quoted}) == len(quoted):
            return quoted
    # A thumbnail can have its counter and caption on the same baseline.
    # Combine only the text inside each cell and verify the full grid.
    inline = []
    for button in buttons:
        boxes = sorted(button_lines(button, lines), key=lambda t: t.left)
        if not boxes or max(t.top for t in boxes) >= min(t.bottom for t in boxes):
            break
        reading = numbered_caption(" ".join(t.text for t in boxes))
        if not reading or not reading[0] or not reading[2] or min(t.score for t in boxes) < .9:
            break
        inline.append((*reading, min(t.score for t in boxes), caption_preview(boxes)))
    else:
        if len({v[0] - i for i, v in enumerate(inline)}) == 1 and len({v[2] for v in inline}) == len(inline):
            return inline

    cells = []
    for button in buttons:
        boxes = sorted(button_lines(button, lines), key=lambda t: t.top)
        if not boxes or boxes[0].score < .9:
            return
        label = boxes[0]
        counter = re.fullmatch(r"(#|[A-Za-z]{1,4})\s*([0-9]{1,4})", normalize("NFKC", label.text))
        if not counter or not int(counter[2]):
            return
        cells.append((counter[1], int(counter[2]), boxes))
    if len({(prefix, number - i) for i, (prefix, number, _) in enumerate(cells)}) != 1:
        return
    outside = all(len(boxes) == 1 for _, _, boxes in cells)
    readings = []
    for button, (_, number, boxes) in zip(buttons, cells):
        label, *titles = boxes
        if outside:
            # The counter is on the thumbnail and its title is printed
            # just below. Adjacent captions can share one OCR rectangle.
            x, y = button["x"], button["y"]
            w, h = button["size"]
            if label.top < y + h / 2:
                return
            titles = [t for t in lines if 0 <= t.top - label.bottom <= t.bottom - t.top
                      and min(t.right, x + w) - max(t.left, x) > min(w, t.right - t.left) / 2]
            if len(titles) != 1:
                return
            title, = titles
            if (title.left < x - 12 or title.right > x + w + 12) and title.right - title.left > 1.5 * w:
                pad = title.bottom - title.top
                region = replace(title, left=max(x - pad // 2, title.left), right=min(x + w + pad, title.right))
                retry = _read_strip(ocr, [region])
                if not retry or retry.text not in title.text or retry.score < .92:
                    return
                titles = [retry]
        if (not titles or any(t.top < label.bottom or not t.text or _control(t.text) for t in titles)
                or any(a.bottom - b.top > (a.bottom - a.top) / 3 for a, b in zip(titles, titles[1:]))):
            return
        text = " ".join(t.text for t in titles)
        readings.append((number, label.text, text, min(t.score for t in [label, *titles]),
                         caption_preview([label, *titles])))
    if len({v[2] for v in readings}) == len(readings):
        return readings


def cursor_captions(buttons, lines):
    """Match a column of cursors to adjacent counters with centered text below."""
    if len(buttons) < 2 or not lines or len({b["x"] for b in buttons}) != 1:
        return
    entries = []
    for button in buttons:
        w, h = button.get("size", (0, 0))
        if not h or not .75 * h <= w <= 1.25 * h:
            return
        right = button["x"] + w
        badges = [o for t in lines if right <= t.left < right + 2 * w and t.score >= .92
                  and button["y"] <= (t.top + t.bottom) / 2 < button["y"] + h and (o := ordinal_heading(t))]
        if len(badges) != 1:
            return
        line, number, *_ = badges[0]
        below = [t for t in lines if abs(t.top - line.bottom) < h / 4 and t.score >= .9
                 and abs(t.left + t.right - line.left - line.right) < w / 2 and not _control(t.text)]
        if len(below) != 1 or not number or entries and number != entries[-1][0] + 1:
            return
        title, = below
        entries.append((number, line.text + " " + title.text, min(line.score, title.score),
                        caption_preview([line, title])))
    return entries


def thumbnail_captions(buttons, lines, ocr, *, numbered=True):
    """Read captions below an ordered row of scene pictures."""
    if len(buttons) < (4 if numbered else 2) or not lines or any(not b.get("size") for b in buttons):
        return
    first = buttons[0]
    width, height = first["size"]
    step = buttons[1]["x"] - first["x"]
    if not height < width <= step or any(
            b["size"] != first["size"] or b["y"] != first["y"]
            or abs(b["x"] - first["x"] - i * step) > 2 for i, b in enumerate(buttons)):
        return
    top = first["y"] + height
    entries = []
    for button in buttons:
        center = button["x"] + width // 2
        left, right = center - step // 2, center + step // 2
        boxes = sorted((t for t in lines if top <= (t.top + t.bottom) / 2 < top + height
                        and t.left < center < t.right), key=lambda t: t.top)
        if not 1 <= len(boxes) <= 2:
            return
        # Page OCR can join several adjacent captions on one baseline.
        if boxes[0].right - boxes[0].left > step * 1.5:
            crop = replace(boxes[0], left=left, right=right)
            if not (line := _read_strip(ocr, [crop])):
                return
            boxes[0] = line
        text = " ".join(t.text.strip() for t in boxes)
        score = min(t.score for t in boxes)
        if not text or score < .9:
            return
        number = len(entries) + 1
        if numbered:
            parts = re.fullmatch(r"(\d{1,4})[:\uff1a]\s*(.+)", text)
            if not parts or not int(parts[1]):
                return
            number, text = int(parts[1]), parts[2]
        entries.append((number, text, score, caption_preview(boxes)))
    if len({n - i for i, (n, *_) in enumerate(entries)}) == 1 and len({t[1] for t in entries}) == len(entries):
        return entries


def chapter_grid_labels(marks, page, ocr):
    """Read each line under a verified local counter inside its own grid cell."""
    pattern = menu_vocabulary().get("local_counter")
    if len(marks) >= 4 and page.get("loop_background") and all(not b.get("size") for b, _ in marks):
        return _background_grid(marks, page["lines"], ocr)
    if not pattern or len(marks) < 4:
        return {}
    cells = {}
    for button, (_, mark) in marks:
        if not button.get("size"):
            return {}
        x, y = button["x"], button["y"]
        w, h = button["size"]
        boxes = [b for b in page["lines"] if y <= (b.top + b.bottom) / 2 < y + h and b.right > x and b.left < x + w]
        labels = [(b, m) for b in boxes if b.score >= .9 and x <= (b.left + b.right) / 2 < x + w
                  and (m := re.fullmatch(pattern, normalize("NFKC", b.text))) and not m[4]]
        if len(labels) != 1 or mark in cells:
            return {}
        line, match = labels[0]
        cells[mark] = (line, match, boxes, x, x + w)
    if len({(int(m[2]) - mark, m[3]) for mark, (_, m, *_) in cells.items()}) != 1:
        return {}
    readings = {}
    for mark, (label, _, boxes, left, right) in cells.items():
        lines = [label]
        for b in sorted(boxes, key=lambda line: line.top):
            if b.top < label.bottom or min(b.right, right) - max(b.left, left) < (b.right - b.left) / 5:
                continue
            # A detector can join the last line to the next cell's caption.
            if b.left < left - 8 or b.right > right + 8:
                b = _read_strip(ocr, [replace(b, left=left, right=right)])
                if not b or not b.text:
                    lines = [label]
                    break
            lines.append(b)
        readings[mark] = " ".join(b.text.strip() for b in lines), min(b.score for b in lines), caption_preview(lines)
    return readings


def chapter_button_text(button, page, ocr, *, panel=False):
    """Chapter buttons may legitimately say Opening, Ending or A-Part."""
    if labels := button.get("scene_labels"):
        text = " ".join(b.text.strip() for row in text_rows(labels) for b in row)
        return text, min(b.score for b in labels), button_preview(button, page)
    boxes = _caption_lines(button, page.get("lines", ()))
    if button.get("thumbnail") and all(b.text.isdecimal() for b in boxes):
        return "", 0, caption_preview([button["thumbnail"]])
    strip = button.get("chapter_strip")
    if not strip and button.get("chapter") and button.get("ink") and page.get("source"):
        # A numbered scene selector can highlight just the still above the counter.
        left, top, right, bottom = button["ink"]
        if (right - left > bottom - top >= 64 and
                (not boxes or len(boxes) == 1 and boxes[0].text.isdecimal() and boxes[0].top >= bottom)):
            picture = Line("", 0, left, top, right, bottom, page["source"])
            return "", 0, caption_preview([picture])
    # Small ornaments can flank the ordinal above an episode name.
    # Only remove detached symbols on that row, never inside the title.
    if len(boxes) >= 3 and button.get("chapter"):
        rows = list(text_rows(boxes))
        if len(rows) == 2 and len(rows[1]) == 1:
            upper = [b for b in rows[0] if any(c.isalnum() for c in b.text)]
            if len(upper) == 1 and (parts := numbered_caption(upper[0].text)) and not parts[2]:
                label, title = upper[0], rows[1][0]
                center = (label.left + label.right) / 2
                if (title.left < center < title.right and not _control(title.text)
                        and all(b == label or b.right < label.left or b.left > label.right for b in rows[0])):
                    return (f"{parts[1]} {title.text}", min(label.score, title.score),
                            caption_preview([label, title]))
    # A numbered episode shortcut may include a page heading or small
    # reading aids. Limit its caption to the row containing the ordinal.
    if len(boxes) >= 2 and ocr and ocr.enabled:
        rows = [row for row in text_rows(boxes) if len(row) >= 2 and ordinal_heading(row[0])]
        if len(rows) == 1:
            row = rows[0]
            if len(row) == len(boxes) and button["size"][0] > 3 * button["size"][1]:
                x, y = button["x"], button["y"]
                w, h = button["size"]
                region = Line("", 0, x, y, x + w, y + h, page["source"])
                retry = _read_strip(ocr, [region])
                if retry and retry.score >= .92 and (parsed := numbered_caption(retry.text)):
                    if parsed[0] == ordinal_heading(row[0])[1] and parsed[2].startswith(row[1].text.strip()):
                        return retry.text, retry.score, caption_preview([region])
            boxes = row
    if (ocr and ocr.enabled and button.get("chapter") and not strip
            and not (len(boxes) == 1 and boxes[0].score >= .92 and chapter_label(boxes[0].text))):
        if colored := _color_lettering(button, page, ocr, chapter=True):
            return colored
    if strip and strip.text and (not boxes or strip in boxes):
        boxes = [_verify_title_line(strip, ocr, inset=True)]
    if len(boxes) == 1 and boxes[0].score < .92:
        line = boxes[0]
        if (not strip and ocr and ocr.enabled and button.get("size") and page.get("source")
                and (cell := _caption_cell(button, page["source"]))):
            # Score the caption alone when the page detector also saw the cursor.
            line = _read_strip(ocr, [cell]) or line
        boxes = [recheck_caption(_verify_title_line(line, ocr, narrow=True), ocr)]
    if not boxes and ocr and ocr.enabled and button.get("size"):
        if line := _read_strip(ocr, [strip or _button_strip(button, page["source"])]):
            boxes = [line]
    if not boxes:
        return "", 0, caption_preview([strip]) if strip else button_preview(button, page)
    if len(boxes) == 3 and button.get("chapter") and ocr:
        # A vertically centered ordinal can merge into the middle line
        # of a wrapped title. Verify the number in its own left column.
        first, middle, last = sorted(boxes, key=lambda line: line.top)
        label = numbered_caption(middle.text)
        if (label and label[2] and min(first.left, last.left) - middle.left > middle.bottom - middle.top
                and first.bottom <= (middle.top + middle.bottom) / 2 < last.top
                and not numbered_caption(first.text) and not numbered_caption(last.text)):
            gutter = replace(middle, right=min(first.left, last.left))
            number = _read_strip(ocr, [gutter])
            if number and number.score >= .92 and (verified := ordinal_heading(number)) and verified[1] == label[0]:
                return verified[4], number.score, caption_preview(boxes)
    if len(boxes) > 1 and button.get("size"):
        # OCR may treat the pointer beside a chapter as an extra letter.
        first = min(boxes, key=lambda b: b.left)
        if len(first.text) == 1:
            band = dict(button, size=(button["size"][0], max(b.bottom for b in boxes) - button["y"]))
            if (cell := _caption_cell(band, page["source"])) and first.right <= cell.left:
                boxes.remove(first)
    if len(boxes) == 2:
        # A wide first button can include a separate row heading to its left.
        first, second = sorted(boxes, key=lambda b: b.left)
        if (first.text.casefold() in ("chapter", "chapters") and second.left - first.right > first.bottom - first.top
                and first.top <= (second.top + second.bottom) / 2 < first.bottom):
            boxes = [second]
    if panel and ocr and ocr.enabled and len(boxes) > 1:
        # A tight ordinal crop can lose strokes even when the title beside it is clear.
        for i, line in enumerate(boxes):
            if line.score >= .92 or not (number := numbered_caption(line.text)) or number[2]:
                continue
            pad = (line.bottom - line.top) // 3
            retry = _read_strip(ocr, [replace(line, top=line.top - pad, bottom=line.bottom + pad)], pad, pad)
            if (retry and retry.score >= .92 and (check := numbered_caption(retry.text))
                    and check[0] == number[0] and not check[2]):
                boxes[i] = replace(line, text=retry.text, score=retry.score)
    text = " ".join(b.text.strip() for row in text_rows(boxes) for b in row)
    score = min(b.score for b in boxes)
    if score < .92 and ocr and ocr.enabled and button.get("ink") and len(boxes) == 1:
        from PIL import ImageOps
        left, top, right, bottom = button["ink"]
        crop = caption_image(page["source"], left - 8, top - 5, right + 8, bottom + 5)
        if crop is not None:
            gray = ImageOps.autocontrast(crop.convert("L"))
            retry = ocr.read(gray.resize((int(gray.width * .82), gray.height)).convert("RGB"), single_line=True)
            if (len(retry) == 1 and retry[0].score > score
                    and "".join(retry[0].text.split()) == "".join(text.split())):
                text, score = retry[0].text, retry[0].score
    if (label := text.lstrip(" \u25b6\u25b8\u25ba\u2022\u30fb")) != text and chapter_label(label):
        text = label
    if (panel and ocr and ocr.enabled and button.get("size") and len(text) <= 12
            and (score < .92 or not chapter_label(text))):
        if retry := _retry_chapter_label(button, page, ocr, strip, boxes, text):
            return retry
    counter = re.fullmatch(r"(?:CHAPTER|CH|SCENE)\s*[.#-]?\s*(\d*)", text, re.I)
    if (counter and len(boxes) == 1 and score >= .92 and button.get("chapter") and button.get("size")
            and counter[1] == str(button["chapter"][1] + 1) and page.get("source")):
        x, y = button["x"], button["y"]
        w, h = button["size"]
        # A border can join the picture and caption on the same opaque layer.
        if w > h >= 100 and boxes[0].top >= y + h * .7:
            picture = Line("", 0, x, y, x + w, boxes[0].top, page["source"])
            if preview := caption_preview([picture]):
                return "", 0, preview
    if (not text.isdecimal() and _control(text, chapter=True) or counter or len(boxes) > 5):
        return None
    return text, score, caption_preview([strip] if strip else boxes)


def _corner(mask):
    mask = mask[mask.any(axis=1)]
    return (mask[:, :2].all(axis=0).any() and mask[:len(mask) // 2, -1].any()
            and not mask[len(mask) // 2:, -1].any())


def _caption_cell(button, source):
    """Exclude a solid cursor or list marker and a distant status column."""
    x, y = button["x"], button["y"]
    w, h = button["size"]
    image, left, top = source
    if image.mode != "RGBA" or w < 4 * h or h < 8:
        return
    crop = image.crop((x - left, y - top, x - left + w, y - top + h))
    alpha = crop.getchannel("A")
    ink = np.asarray(alpha) > 0
    if ink.all():
        # On an opaque background a small, isolated square can be the list marker.
        gray = np.asarray(crop.convert("L"), dtype=np.int16)
        ink = np.abs(gray - gray[0, 0]) > 32
        cols = np.flatnonzero(ink.any(axis=0))
        gaps = np.flatnonzero(np.diff(cols) > h / 2)
        if not len(gaps):
            return
        first = gaps[0]
        marker = ink[:, cols[0]:cols[first] + 1]
        rows = np.flatnonzero(marker.any(axis=1))
        if (marker.shape[1] > h / 2 or abs(len(rows) - marker.shape[1]) > 2
                or not rows[0] <= h / 2 <= rows[-1] or marker[rows].mean() < .8):
            return
        start = x + int(cols[first + 1])
        return Line("", 0, start - h // 6, y - h // 4, x + w + h // 6, y + h + h // 4, source)
    gaps = np.flatnonzero(~ink.any(axis=0))
    if not len(gaps) or not h // 2 <= gaps[0] <= h * 2 or ink[:, :gaps[0]].mean() < .8:
        return
    start = int(gaps[0])
    cols = np.flatnonzero(ink[:, start:].any(axis=0)) + start
    if not len(cols):
        return
    stop = int(cols[-1]) + 1
    for j in np.flatnonzero(np.diff(cols) > h):
        if cols[j + 1] >= w - 4 * h:
            stop = int(cols[j]) + 1
            break
    # Narrow, mirrored corner quotes can be read as Latin letters. Only
    # trim a pair with continuous outer strokes and opposing open corners.
    space = max(2, h // 8)
    left = max(start, int(cols[0]) - space)
    right = min(stop + space, w)
    cols = cols[cols < stop]
    glyphs = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
    if len(glyphs) > 2 and max(len(glyphs[0]), len(glyphs[-1])) < h / 2:
        if _corner(ink[:, glyphs[0]]) and _corner(ink[:, glyphs[-1]][::-1, ::-1]):
            left = max(int(glyphs[0][-1]) + 1, int(glyphs[1][0]) - space)
            right = int(glyphs[-1][0])
    # A nearly transparent normal state can still store the complete glyphs.
    peak = alpha.getextrema()[1]
    if 0 < peak < 128:
        crop.putalpha(alpha.point(lambda value: value * 255 // peak))
        source = crop, x, y
    return Line("", 0, x + left, y, x + right, y + h, source)


def read_button_title(button, page, ocr):
    """Retry an unmatched playlist button using its authored rectangle."""
    if not ocr or not ocr.enabled or not page.get("source") or not button.get("size"):
        return None
    boxes = button_lines(button, page.get("lines", ()))
    if len(boxes) == 1 and (group := _grouped_extra(button, page, boxes[0], ocr)):
        return group
    # A wider crop of a recognized playback control can return only its last glyph.
    if boxes and all(b.score >= .92 and (b.text.casefold() in menu_vocabulary().get("controls", ())
                     or "".join(normalize("NFKC", b.text).upper().split()) in menu_vocabulary().get("play_all", ()))
                     for b in boxes):
        return None
    cell = _caption_cell(button, page["source"]) if not boxes else None
    strip = _button_strip(button, page["source"])
    line = _read_strip(ocr, [cell or strip])
    if cell and (not line or line.score < .92):
        # A tight crop can lose the circle around a number. Keep the stronger
        # reading when both versions agree after compatibility folding.
        retry = _read_strip(ocr, [strip])
        if retry and (not line or (retry.score > line.score and
                                  normalize("NFKC", retry.text) == normalize("NFKC", line.text))):
            line, cell = retry, None
    if not line:
        return None
    # A generic chapter label can also identify an independent trailer.
    # Require the full-playlist target and matching page and button OCR.
    if (line.score >= .92 and button.get("whole_title") and not button.get("chapter")
            and (pattern := menu_vocabulary().get("bonus_categories", {}).get("trailer"))
            and re.fullmatch(pattern, line.text, re.I) and any(
                b.score >= .92 and b.text == line.text and b.left <= button["x"]
                and b.right >= button["x"] + button["size"][0] and b.top <= button["y"]
                and b.bottom >= button["y"] + button["size"][1] for b in page.get("lines", ()))):
        return line.text, "", line.score, button_preview(button, page)
    # A small hotspot inside a word can return a confident fragment of
    # the surrounding heading when read in isolation.
    if not boxes and not cell and line.text.isalpha() and any(
            b.score >= .92 and b.text.isalpha() and line.text.casefold() in b.text.casefold()[1:-1]
            and b.left < strip.left and b.right > strip.right and b.top <= strip.top and b.bottom >= strip.bottom
            for b in page.get("lines", ())):
        return None
    if not boxes and (group := _grouped_extra(button, page, line, ocr)):
        return group
    number = re.sub(r"\s+", "", normalize("NFKC", line.text))
    if re.fullmatch(r"#\d+", number):
        return _numbered_extra(button, page, replace(line, text=number), ocr)
    caption = _play_caption(line, ocr)
    text, label, score = button_text(button, [caption])
    if text:
        if caption is not line:
            return text, label, score, caption_preview([caption])
        preview = caption_preview([cell]) if cell else button_preview(button, page)
        return text, label, score, preview or caption_preview([caption])
    return None


def submenu_extras(pages, ocr):
    """Use the incoming button of a single-program submenu with a return link."""
    vocab = menu_vocabulary()
    links = {}
    programs = {}
    chapters = {}
    children = {}
    playback = {}
    unique_pages = len({p["id"] for p in pages}) == len(pages)
    for page in pages:
        buttons = [b for group in page["bogs"] for b in group["buttons"]]
        for button in buttons:
            if "page_link" in button:
                links.setdefault(button["page_link"], []).append((page, button))
        choices = [b for b in buttons if b.get("destination")]
        if unique_pages:
            index = page["id"]
            children[index] = {b["page_link"] for b in buttons if "page_link" in b}
            playback[index] = {name for b in choices for name in b["destination"]}
            if (len(playback[index]) == 1
                    and len({b["chapter"] for b in choices if b.get("chapter")}) > 1):
                chapters[index] = next(iter(playback[index]))
            # Play can run an intro before the feature. Its chapter link
            # still refers to a program accessible on the parent page.
            playback[index].update(b["following"] for b in choices if b.get("following"))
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

    # A bonus may open its own chapter list, or an index of chapter lists
    # sharing one playlist. Keep the title on the parent, never on each song.
    for index, entries in links.items():
        for page, button in entries:
            parent = page["id"]
            if not playback.get(parent) or parent not in children.get(index, ()):
                continue
            name = chapters.get(index)
            if not name and not playback[index]:
                panels = children[index] - {parent}
                targets = {chapters.get(p) for p in panels}
                if len(targets) == 1 and all(index in children.get(p, ()) for p in panels):
                    name = targets.pop()
            if not name or name in playback[parent] or not button.get("size") or not page.get("source"):
                continue
            text, label, score = button_text(button, page.get("lines", ()), ocr=ocr)
            if not text or numbered_caption(text):
                continue
            preview = button_preview(button, page)
            if len(button_lines(button, page["lines"])) == 1:
                x, y = button["x"], button["y"]
                w, h = button["size"]
                line = _read_strip(ocr, [Line("", 0, x, y, x + w, y + h, page["source"])])
                if line and line.score >= .92 and line.text.startswith(text):
                    text, score, preview = line.text, line.score, caption_preview([line])
            yield name, text, score, preview, label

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


def _part_row_title(button, page, ocr):
    """Read the ordinal and story names above one row of full and partial playback choices."""
    from PIL import ImageOps

    x, y = button["x"], button["y"]
    height = button["size"][1]
    row = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b.get("destination")
           and b["y"] == y and b["x"] >= x]
    if len(row) < 2:
        return
    right = max(b["x"] + b["size"][0] for b in row)
    above = [l for l in page["lines"] if l.bottom <= y and y - l.top < 4 * height
             and x <= (l.left + l.right) / 2 <= right and numbered_caption(l.text)]
    if len(above) != 1:
        return
    ordinal, = above
    center = (x + right) // 2
    region = caption_image(page["source"], center - (right - x), ordinal.top - 4, center + right - x, y - 2)
    if region is None:
        return
    pixels = np.asarray(region.convert("L"))
    rows = np.flatnonzero((pixels > 64).any(axis=1))
    bands = np.split(rows, np.flatnonzero(np.diff(rows) > 3) + 1)
    if len(bands) != 2:
        return
    lines = []
    for band in bands:
        cols = np.flatnonzero((pixels[band] > 64).any(axis=0))
        strip = region.crop((max(int(cols[0]) - 3, 0), int(band[0]), int(cols[-1]) + 4, int(band[-1]) + 1))
        result = ocr.read(ImageOps.expand(strip, (6, 4), fill="black"), single_line=True)
        if len(result) != 1:
            return
        lines.append(result[0])
    number = numbered_caption(lines[0].text)
    if number and number[0] == numbered_caption(ordinal.text)[0] and not number[2]:
        preview = caption_preview([Line("", 0, 0, 0, region.width, region.height, (region, 0, 0))])
        return lines[0].text + " " + lines[1].text, min(l.score for l in lines), preview


def switch_caption(line, ocr):
    """Separate an inline state indicator from its longer control name."""
    height = line.bottom - line.top
    if not ocr or not line.source or height <= 0 or line.right - line.left < height * 5:
        return
    image = caption_image(line.source, line.left, line.top, line.right, line.bottom)
    if image is None:
        return
    pixels = np.asarray(image.convert("RGB"), dtype=float)
    contrast = np.abs(pixels - np.median(pixels, axis=(0, 1))).max(axis=2)
    ink = np.flatnonzero((contrast > np.percentile(contrast, 95) / 2).sum(axis=0) >= height / 10)
    gaps = [(b - a, int(a), int(b)) for a, b in zip(ink, ink[1:])
            if height <= image.width - a <= height * 3 and b - a >= height / 4]
    for _, a, b in sorted(gaps, reverse=True):
        state = _read_strip(ocr, [replace(line, left=line.left + b)], 2, 2)
        if state and state.score >= .92 and state.text.upper() in ("ON", "OFF"):
            title = _read_strip(ocr, [replace(line, right=line.left + a + 1)], 4, 4)
            if title and title.score >= .92:
                return title, state.text.upper()


def program_badges(cards, ocr):
    """Read the isolated counter above each program picture."""
    badges = {}
    for i, (_, button, page) in enumerate(cards):
        w, h = button["size"]
        middle = button["x"] + w // 2
        top = button["y"]
        labels = [t for t in button_lines(button, page["lines"]) if t.score >= .92 and t.text.isdecimal()
                  and len(t.text) <= 4 and t.bottom <= top + h / 3 and abs(t.left + t.right - 2 * middle) <= w / 4]
        if len(labels) == 1:
            badges[i] = labels[0]
    if len(badges) >= 2 and len({int(t.text) - i for i, t in badges.items()}) == 1:
        # The detector can skip small numerals. Use the other cards to
        # locate the same strip, never to supply the missing digits.
        for i, (_, button, page) in enumerate(cards):
            if i in badges or not page.get("source"):
                continue
            w, h = button["size"]
            x, y = button["x"] + w // 2, button["y"]
            box = Line("", 0, x - w // 6, y + h // 20, x + w // 6, y + h // 4, page["source"])
            line = _read_strip(ocr, [box])
            if line and line.score >= .9 and re.fullmatch(r"\d{1,4}", line.text):
                badges[i] = line
    return badges


def program_counters(shortcuts, page, ocr):
    """Separate dark episode counters from light titles on the same row."""
    if not ocr or not ocr.enabled or not page.get("source"):
        return
    entries = []
    for index, (name, button) in enumerate(shortcuts):
        x, y = button["x"], button["y"]
        w, h = button["size"]
        image = caption_image(page["source"], x, y, x + w, y + h)
        if image is None or w < 3 * h:
            return
        pixels = np.asarray(image.convert("RGB"))
        base = np.median(pixels, axis=(0, 1))
        if np.ptp(base) < 60:
            return
        # Both sets of strokes must be separate, with the counter to
        # the right of every title line including wrapped continuations.
        dark_y, dark_x = np.nonzero(pixels.max(axis=2) < base.max() * .45)
        bright = np.flatnonzero((pixels.min(axis=2) > base.min() + .7 * (255 - base.min())).any(axis=0))
        if not len(dark_x) or not len(bright) or dark_x.min() <= max(.65 * w, bright[-1]):
            return
        edge = x + int(dark_x.min())
        boxes = [line for line in button_lines(button, page.get("lines", ())) if line.left < edge - h / 4]
        if not boxes:
            return
        box = Line("", 0, edge - 2, y + int(dark_y.min()) - 2, x + int(dark_x.max()) + 3,
                   y + int(dark_y.max()) + 3, page["source"])
        counter = _read_strip(ocr, [box])
        if not counter or counter.score < .92 or not re.fullmatch(r"\d{1,4}", counter.text):
            continue
        text, _, score = button_text(button, boxes, ocr=ocr)
        if text:
            entries.append((index, name, button, counter.text, text, min(score, counter.score),
                            caption_preview(boxes + [box])))
    offsets = {int(number) - i for i, _, _, number, *_ in entries}
    if len(entries) >= 3 and len(offsets) == 1 and min(offsets) > 0:
        for _, *entry in entries:
            yield entry


def program_caption(button, page, ocr, pages=()):
    """Read a whole program. A Play All control can take the name of its incoming page link."""
    if button.get("navigation_strip"):
        return "", 0, ""
    if colored := _colored_caption(button, page, ocr):
        return colored
    lines = page.get("lines", ())
    words = "".join(line.text for line in button_lines(button, lines))
    if ocr and ocr.enabled and words.strip().upper() == "ALL" and button.get("size") and page.get("source"):
        if caption := _part_row_title(button, page, ocr):
            return caption
    if "".join(normalize("NFKC", words).upper().split()) in menu_vocabulary().get("play_all", ()):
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
