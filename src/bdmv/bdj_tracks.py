"""Read BD-J menu artwork and constant layout tables. No JVM or disc application is run."""

from collections import Counter, defaultdict
import re
import struct
from zipfile import BadZipFile, ZipFile
import zlib

from src.core import disc_files
from .menu_ocr import caption_image, _preview_png
from .menu_text import text_rows
from .scan_cache import jar_entries
from .track_names import TrackName, _language, commentary


def _constants(raw):
    """Read strings and symbolic field references from a JVM constant pool."""
    if raw[:4] != b"\xca\xfe\xba\xbe":
        raise ValueError("Invalid class header")
    pool = {}
    pos = 10
    index = 1
    while index < int.from_bytes(raw[8:10], "big"):
        tag = raw[pos]
        pos += 1
        if tag == 1:
            length = int.from_bytes(raw[pos:pos + 2], "big")
            pos += 2
            pool[index] = raw[pos:pos + length].decode("utf-8", "replace")
            pos += length
        elif tag in (7, 8, 16, 19, 20):
            pool[index] = int.from_bytes(raw[pos:pos + 2], "big")
            pos += 2
        elif tag in (3, 4, 9, 10, 11, 12, 17, 18):
            pool[index] = struct.unpack_from(">HH", raw, pos)
            pos += 4
        elif tag in (5, 6):
            index += 1
            pos += 8
        elif tag == 15:
            pos += 3
        else:
            raise ValueError("Invalid constant pool tag")
        index += 1
    return pool, raw[pos:]


def _field(pool, ref):
    owner, pair = pool[int.from_bytes(ref, "big")]
    owner, name = pool[pool[owner]], pool[pool[pair][0]]
    if not isinstance(owner, str) or not isinstance(name, str):
        raise ValueError("Invalid menu field reference")
    return owner, name


def _literal(pool, operand):
    value = pool[pool[int.from_bytes(operand[1:], "big")]]
    if not isinstance(value, str):
        raise ValueError("Invalid menu string reference")
    return value


def _number(operand):
    return operand[0] - 3 if len(operand) == 1 else int.from_bytes(operand[1:], "big", signed=True)


_PUSH = rb"([\x03-\x08]|\x10.|\x11..)"
_LITERAL = rb"(\x12.|\x13..)"


def _button_layout(raw, images, groups):
    """Follow image loads and indexed group reads up to each widget constructor.

    Resource keys are local to the disc. Java constant pool order and the
    coordinates of packed images say nothing about where a button jumps.
    """
    pool, body = _constants(raw)
    refs = []
    for match in re.finditer(rb"(?=" + _LITERAL + rb")", body, re.S):
        operand = match[1]
        index = pool.get(int.from_bytes(operand[1:], "big"))
        text = pool.get(index) if isinstance(index, int) else None
        if not isinstance(text, str):
            continue
        pos = match.start()
        after = pos + len(operand)
        key = text.casefold()
        # ldc/ldc_w, invokestatic. An array load selects a member by index.
        if body[after:after + 1] == b"\xb8":
            if key in groups and (item := re.match(_PUSH + rb"\x32", body[after + 3:after + 7], re.S)):
                offset = _number(item[1])
                if 0 <= offset < len(groups[key]):
                    refs.append(groups[key][offset])
            elif key in images:
                refs.append(key)
        elif pos >= 4 and body[pos - 4] == 0xbb and body[pos - 1] == 0x59:
            # new, dup, button identifier and the authored width/height.
            if refs and re.match(_PUSH * 2, body[after:after + 6], re.S):
                yield text, tuple(refs)
            refs.clear()


def menu_layouts(folder, images, groups, check):
    """Read only classes referring to this atlas, without running disc code."""
    menus, sliders = [], {}
    if not (images or groups):
        return menus, sliders
    for classes in _archives(folder, check):
        for raw in classes:
            try:
                if b"slider" in raw.lower():
                    for slot, value in _slider_rows(raw, images):
                        sliders.setdefault(slot, value)
                if b"\xb8" in raw and b"\xbb" in raw:
                    buttons = list(_button_layout(raw, images, groups))
                    if buttons:
                        menus.append(buttons)
            except (IndexError, ValueError, struct.error):
                continue
    return menus, sliders


def _identifier(value):
    return "".join(c for c in value.casefold() if c.isalnum())


def track_images(buttons, layout):
    """Resolve button actions to original STN slots, including reordered and partial lists."""
    aliases = defaultdict(set)
    for slot, (label, language) in layout.items():
        name = _identifier(label)
        if not name:
            continue
        code = language.casefold()
        aliases[name].add(slot)
        aliases[code + name].add(slot)
        if name.startswith(("audiostream", "pgstream")):
            aliases[code + ("audio" if slot.startswith("A") else "subtitle")].add(slot)
    for entries in buttons:
        actions = [aliases.get(_identifier(name), ()) for name, _ in entries]
        # Some projects reuse an identifier for both a dub and a subtitle.
        # Resolve that ambiguity only within a single-kind button list.
        kinds = {s.rstrip("0123456789") for slots in actions if len(slots) == 1 for s in slots}
        shared = Counter(key for _, keys in entries for key in set(keys))
        previous = set()
        for (_, refs), slots in zip(entries, actions):
            if len(slots) > 1 and len(kinds) == 1:
                slots = [s for s in slots if s.rstrip("0123456789") in kinds]
            # Keep alternate states of this button together. Arrows and
            # selection indicators are shared by many different controls.
            choices = dict.fromkeys(key for key in refs if key not in previous)
            previous = set(refs)
            if len(slots) == 1 and choices:
                uses = min(shared[key] for key in choices)
                yield next(iter(slots)), tuple(key for key in choices if shared[key] == uses)


# getfield image, ldc name, four integer dimensions, rectangle constructor, field store.
_RECT = re.compile(rb"\xb4(..)" + _LITERAL + _PUSH * 4 + rb"\xb7..[\xb3\xb5](..)", re.S)
_BUTTON = re.compile(r"set[\W_]*(audio|subtitles?|subs?)[\W_]*(\d{1,3})(?!\d)", re.I)


def _rectangles(raw):
    pool, body = _constants(raw)
    files = {_number(m[1]): _literal(pool, m[2]) for m in re.finditer(
        rb"\x59" + _PUSH + _LITERAL + rb"\x53", body, re.S)}
    # A single menu can span several different composite PNGs.
    sheets = {m[2]: files[_number(m[1])] for m in re.finditer(
        _PUSH + rb"\x32\xb8..\xb5(..)", body, re.S) if _number(m[1]) in files}
    # Some classes assign the loaded sheet directly instead of indexing an array.
    for match in re.finditer(_LITERAL + rb"\xb8..\xb5(..)", body, re.S):
        sheets[match[2]] = _literal(pool, match[1])
    for match in _RECT.finditer(body):
        name = _literal(pool, match[2])
        image = sheets.get(match[1])
        if image and image.lower().endswith(".png"):
            yield _field(pool, match[7]), name, image, tuple(map(_number, match.groups()[2:6]))


def _ordered_fields(classes, wanted):
    """Use the order of the normal-state array loads. Menus can expose only a subset."""
    orders = set()
    owner = next(iter(wanted))[0].encode("utf-8")
    for raw in classes:
        if owner not in raw:
            continue
        pool, body = _constants(raw)
        order = {}
        # Each normal state is entry zero in a normal/selected/activated array.
        for match in re.finditer(rb"\x03\xb2(..)\x53", body, re.S):
            key = _field(pool, match[1])
            if key in wanted:
                order.setdefault(key, None)
        if order:
            orders.add(tuple(order))
    if not orders:
        return ()
    longest = max(map(len, orders))
    for column in zip(*(order for order in orders if len(order) == longest)):
        yield column[0] if len(set(column)) == 1 else None


def _image_arrays(classes, fields):
    """Read Java array initializers in index order, including unnamed image fields."""
    if not fields:
        return
    item = re.compile(rb"\x59" + _PUSH + rb"\xb2(..)\x53", re.S)
    for raw in classes:
        if not item.search(raw):
            continue
        try:
            pool, body = _constants(raw)
            values = []
            end = None
            for match in item.finditer(body):
                index = _number(match[1])
                if match.start() != end or index != len(values):
                    if len(values) >= 2:
                        yield tuple(values)
                    values = []
                if index == len(values):
                    key = _field(pool, match[2])
                    values.append(fields.get(key))
                end = match.end()
            if len(values) >= 2:
                yield tuple(values)
        except (KeyError, IndexError, TypeError, ValueError, struct.error):
            continue


def compiled_tiles(classes, arrays):
    """Return image rectangles, with a slot only where a menu assigns one."""
    images = {}
    for raw in classes:
        if b".png" not in raw.lower() or not _RECT.search(raw):
            continue
        menus = defaultdict(dict)
        try:
            rectangles = list(_rectangles(raw))
        except (KeyError, IndexError, TypeError, ValueError, struct.error):
            continue
        for key, name, image, box in rectangles:
            images[key] = name.casefold()
            yield name, image, box, ""
            tokens = re.findall("[a-z0-9]+", name.casefold())
            if match := _BUTTON.search(name):
                group = "A" if match[1].lower() == "audio" else "PG"
                yield name, image, box, group + str(int(match[2]))
            elif "su" in tokens and not {"none", "off"} & set(tokens):
                for token in tokens:
                    if token in ("lang", "aud", "sub", "subs"):
                        menus["PG" if token.startswith("sub") else "A"][key] = (name, image, box)
                        break
        for group, fields in menus.items():
            try:
                ordered = tuple(_ordered_fields(classes, fields))
            except (KeyError, IndexError, TypeError, ValueError, struct.error):
                continue
            # A lone setup header in a localized class is not a stream list.
            if len(ordered) < 2:
                continue
            for index, key in enumerate(ordered, 1):
                if key:
                    yield *fields[key], f"{group}{index}"
    arrays.update(row for row in _image_arrays(classes, images) if any(row))


def _read_button(image, ocr):
    # Read each button independently. Neighboring languages often touch in an atlas.
    lines = ocr.read(image) if image.height > 45 else []
    if not lines:
        lines = ocr.read(image, single_line=True)
    text = " ".join(b.text.strip() for row in text_rows(lines) for b in row)
    return text, min((b.score for b in lines), default=0)


def read_tiles(folder, entries, check):
    """Read each requested sheet once and isolate damaged or missing artwork."""
    from PIL import Image
    groups = defaultdict(list)
    for key, (filename, box) in entries.items():
        if filename.lower().endswith(".png") and not any(c in filename for c in "/\\:\0"):
            groups[filename].append((key, box))
    remaining = 64 * 1024 * 1024
    for filename, rectangles in groups.items():
        if check:
            check()
        path = folder / filename
        if not disc_files.image_path(path) and path.is_symlink():
            continue
        try:
            size = disc_files.getsize(path)
            if not 0 < size <= remaining:
                continue
            remaining -= size
            with disc_files.open_binary(path) as stream, Image.open(stream) as sheet:
                if sheet.format != "PNG" or sheet.width * sheet.height > 4096 * 4096:
                    continue
                bitmap = sheet.convert("RGBA")
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
        for key, (x, y, w, h) in rectangles:
            if check:
                check()
            if not (0 <= x < x + w <= bitmap.width and 0 <= y < y + h <= bitmap.height and w * h <= 1048576):
                continue
            image = caption_image((bitmap, 0, 0), x, y, x + w, y + h)
            if image is not None:
                yield key, image


def button_label(image, ocr, evidence):
    from PIL import ImageOps

    text, score = _read_button(image, ocr)
    if score < .95:
        padded = ImageOps.expand(image, border=6, fill=image.getpixel((0, 0)))
        other, confidence = _read_button(padded, ocr)
        if confidence > score:
            text, score = other, confidence
    if len(text) <= 120 and sum(c.isalpha() for c in text) >= 2:
        trusted = bool(_language(text) or commentary(text))
        return TrackName(text, evidence, round(score * 100, 2), _preview_png(image), not trusted)
    if image.width > image.height:
        # A menu can use a script absent from the OCR model. Keep the
        # original lettering for review without inventing a track name.
        return TrackName("", evidence, preview=_preview_png(image), uncertain=True)


def _slider_rows(raw, images):
    """Follow the text or font glyph loaded for each item in a stream slider."""
    pool, body = _constants(raw)
    kind = ""
    label = ""
    ordinal = 0
    for match in re.finditer(_LITERAL + rb"(?=[\x11\x12\x13\xb8])", body, re.S):
        index = pool.get(int.from_bytes(match[1][1:], "big"))
        value = pool.get(index) if isinstance(index, int) else None
        if not isinstance(value, str) or not value:
            continue
        key = _identifier(value)
        if "list" in key:
            kind = {"audiolist": "A", "subslist": "PG", "subtitlelist": "PG"}.get(key, "")
            ordinal = 0
            label = ""
        elif kind and key.endswith("slider"):
            if key not in ("noneslider", "offslider"):
                ordinal += 1
                if label:
                    yield f"{kind}{ordinal}", label
            label = ""
        elif kind:
            # One glyph can represent an entire language, with plain text
            # channel/codec details following it. Preserve case in glyph IDs.
            if value[0] in images and images[value[0]][1][2] > images[value[0]][1][3]:
                label = value
            elif _language(value) or commentary(value):
                label = value


def _archives(folder, check):
    for name in jar_entries(folder):
        if not re.fullmatch(r"\d{5}\.jar", name, re.I):
            continue
        path = folder / name
        try:
            if disc_files.getsize(path) > 32 * 1024 * 1024:
                continue
            with disc_files.open_binary(path) as stream, ZipFile(stream) as archive:
                classes = []
                size = 0
                for info in archive.infolist():
                    if not info.filename.endswith(".class") or info.file_size > 256 * 1024 or info.flag_bits & 1:
                        continue
                    size += info.file_size
                    if size > 24 * 1024 * 1024:
                        break
                    if check:
                        check()
                    classes.append(archive.read(info))
        except (OSError, ValueError, EOFError, NotImplementedError, BadZipFile, zlib.error):
            continue
        if classes:
            yield classes
