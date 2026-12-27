"""Read BD-J menu artwork and constant layout tables. No JVM or disc application is run."""

from collections import defaultdict
from dataclasses import replace
from io import BytesIO
import re
import struct
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
import zlib

from src.core import disc_files
from .menu_ocr import Line, caption_preview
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
# getfield image, ldc name, four integer dimensions, rectangle constructor, putstatic button.
_RECT = re.compile(rb"\xb4(..)" + _LITERAL + _PUSH * 4 + rb"\xb7..\xb3(..)", re.S)
_BUTTON = re.compile(r"(?:button_)?set(Audio|Subs|SubTitle)_?(\d+)_", re.I)


def _rectangles(raw):
    pool, body = _constants(raw)
    files = {_number(m[1]): _literal(pool, m[2]) for m in re.finditer(
        rb"\x59" + _PUSH + _LITERAL + rb"\x53", body, re.S)}
    # A single menu can span several different composite PNGs.
    sheets = {m[2]: files[_number(m[1])] for m in re.finditer(
        _PUSH + rb"\x32\xb8..\xb5(..)", body, re.S) if _number(m[1]) in files}
    for match in _RECT.finditer(body):
        name = _literal(pool, match[2])
        if not re.search(r"_n(?:_|$)", name, re.I):
            continue
        if not (_BUTTON.match(name) or name.startswith(("su_lang_", "su_aud_", "su_subs_"))):
            continue
        image = sheets.get(match[1])
        if image and image.lower().endswith(".png"):
            yield _field(pool, match[7]), name, image, tuple(map(_number, match.groups()[2:6]))


def _ordered_fields(classes, wanted):
    """Use complete, agreeing lists of normal-state images, not their packing order in the PNG."""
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
        if order.keys() == wanted.keys():
            orders.add(tuple(order))
    return next(iter(orders)) if len(orders) == 1 else ()


def _java_buttons(classes):
    for raw in classes:
        if b"Composite" not in raw or b".png" not in raw or b"Ljava/lang/String;IIII)V" not in raw:
            continue
        if not any(key in raw for key in (b"setAudio", b"su_lang_", b"su_aud_")):
            continue
        menus = defaultdict(dict)
        for key, name, image, box in _rectangles(raw):
            if match := _BUTTON.match(name):
                group = "A" if match[1].lower() == "audio" else "PG"
                yield group + str(int(match[2])), image, box, "Numbered menu button"
            else:
                group = "PG" if name.startswith("su_subs_") else "A"
                menus[group][key] = (image, box)
        for group, fields in menus.items():
            for index, key in enumerate(_ordered_fields(classes, fields), 1):
                yield f"{group}{index}", *fields[key], "Menu track order"


def _read_button(image, ocr):
    # Read each button independently. Neighboring languages often touch in an atlas.
    lines = ocr.read(image) if image.height > 45 else []
    if not lines:
        lines = ocr.read(image, single_line=True)
    text = " ".join(b.text.strip() for row in text_rows(lines) for b in row)
    return text, min((b.score for b in lines), default=0)


def _artwork(folder, entries, ocr):
    from PIL import Image, ImageOps
    groups = defaultdict(list)
    for slot, filename, box, evidence in entries:
        if re.fullmatch(r"[\w .-]+\.png", filename, re.I):
            groups[filename].append((slot, box, evidence))
    for filename, rectangles in groups.items():
        path = folder / filename
        if not disc_files.isfile(path) or disc_files.getsize(path) > 24 * 1024 * 1024:
            continue
        if ocr.check_canceled:
            ocr.check_canceled()
        with Image.open(BytesIO(disc_files.read_bytes(path))) as sheet:
            if sheet.width * sheet.height > 4096 * 4096:
                continue
            bitmap = sheet.convert("RGBA")
        for slot, (x, y, w, h), evidence in rectangles:
            if min(x, y) < 0 or not (0 < w <= 1500 and 0 < h <= 350 and
                                      x + w <= bitmap.width and y + h <= bitmap.height):
                continue
            crop = bitmap.crop((x, y, x + w, y + h))
            image = Image.new("RGB", crop.size, (30, 33, 38))
            image.paste(crop, mask=crop.getchannel("A"))
            text, score = _read_button(image, ocr)
            if score < .95:
                # Edge-to-edge lettering may need a little room for the first and last glyphs.
                padded = ImageOps.expand(image, border=6, fill=(30, 33, 38))
                other, confidence = _read_button(padded, ocr)
                if confidence > score:
                    text, score = other, confidence
            if not text or len(text) > 120:
                continue
            preview = caption_preview([Line(text, score, 0, 0, w, h, (image, 0, 0))])
            trusted = bool(_language(text) or commentary(text))
            yield slot, TrackName(text, evidence, round(score * 100, 2), preview, not trusted)


def _xml_buttons(folder, classes, main, descriptions, ocr):
    """Some authoring systems store rectangles in XML and menu lists in class constants."""
    path = folder / "resources.xml"
    if not disc_files.isfile(path) or disc_files.getsize(path) > 2 * 1024 * 1024:
        return
    root = ElementTree.fromstring(disc_files.read_bytes(path))
    images = {}
    for atlas in root.findall("composite"):
        filename = atlas.get("name", "") + ".png"
        for image in atlas.iter("image"):
            name = image.get("name", "")
            if (len(name) == 1 and not name.isascii()) or re.search(r"_n(?:_bt\d+_hdr)?$", name, re.I):
                box = tuple(int(image.attrib[k]) for k in ("x", "y", "width", "height"))
                if len(name) == 1 and box[2] <= box[3]:
                    continue
                images.setdefault(name.lower() if len(name) > 1 else name, (filename, box))

    slots = {kind: [t.slot for t in main.items[0].tracks if t.slot.startswith(kind)]
             for kind in ("A", "PG")}
    entries = set()
    for raw in classes:
        if not any(k in raw for k in (b"audiolist", b"subtitle_List", b"subtitleList")):
            continue
        pool, body = _constants(raw)
        # A constant pool is unordered. Only count actual string loads in the
        # layouts for text, image lookups and slider entries, in display order.
        literals = {}
        for match in re.finditer(_LITERAL + rb"(?=[\x11\x12\x13\xb8])", body, re.S):
            ref = pool.get(int.from_bytes(match[1][1:], "big"))
            value = pool.get(ref) if isinstance(ref, int) else None
            if isinstance(value, str):
                literals.setdefault(value, None)
        strings = list(literals)
        if b"_Slider_" in raw:
            # The lettering may itself be a custom font: a whole label is drawn by
            # one glyph, followed by the channel count and format as plain text.
            for kind, pattern in (("A", r"[a-z]{3}_(?:DTS|AC3)__Slider_"),
                                  ("PG", r"[a-z]{3}_(?:SDLG.*|DUB|SDH|TXT)_Slider")):
                ends = [i for i, v in enumerate(strings) if re.fullmatch(pattern, v)]
                if not ends or len(ends) != len(slots[kind]):
                    continue
                for slot, start, end in zip(slots[kind], [0, *(e + 1 for e in ends)], ends):
                    labels = [s for s in strings[start:end] if s and
                              (s[0] in images or re.fullmatch(r"English(?: SDH| Dolby Atmos| 2.0 Dolby Digital)?", s))]
                    if not labels:
                        continue
                    label = labels[-1]
                    if label[0] in images:
                        entries.add(((slot, label[1:]), *images[label[0]], "Menu track order"))
                    else:
                        yield slot, TrackName(label, "Menu text table")
            continue

        for kind, prefix in (("A", "su_aud_"), ("PG", "su_subs_")):
            # Require one continuous list with a recognizable audio or subtitle header.
            names = [s.lower() for s in strings if s.lower() in images and len(s) > 1 and
                     (s.lower().startswith(prefix) or re.fullmatch(r"[a-z]{2,3}\d*_n", s))]
            if not names or not names[0].startswith(prefix):
                continue
            targets = slots[kind]
            if kind == "A" and descriptions and len(targets) == len(names) + len(descriptions):
                targets = [s for s in targets if s not in descriptions]
                # A separate descriptive presentation can have its own quick-start artwork.
                accessible = [key for key in images if re.match(r"su_aud_[a-z]{3}\d*da_n(?:_|$)", key)]
                if len(descriptions) == len(accessible) == 1:
                    entries.add(((next(iter(descriptions)), ""), *images[accessible[0]], "Audio description playlist"))
            if len(names) != len(targets):
                continue
            for slot, name in zip(targets, names):
                entries.add(((slot, ""), *images[name], "Menu track order"))
    for (slot, suffix), result in _artwork(folder, sorted(entries), ocr):
        yield slot, replace(result, text=result.text + suffix)


def _archives(folder, ocr):
    for name in jar_entries(folder):
        if not re.fullmatch(r"\d{5}\.jar", name, re.I):
            continue
        path = folder / name
        if disc_files.getsize(path) > 32 * 1024 * 1024:
            continue
        with ZipFile(BytesIO(disc_files.read_bytes(path))) as archive:
            classes = []
            size = 0
            for info in archive.infolist():
                if not info.filename.endswith(".class") or info.file_size > 256 * 1024 or info.flag_bits & 1:
                    continue
                size += info.file_size
                if size > 24 * 1024 * 1024:
                    break
                if ocr.check_canceled:
                    ocr.check_canceled()
                classes.append(archive.read(info))
            else:
                yield classes


def bdj_track_buttons(bdmv, main, descriptions, ocr):
    folder = bdmv / "JAR"
    if not disc_files.isdir(folder):
        return
    # Optional artwork must never make the disc unreadable. Never unpack paths from a JAR.
    try:
        folders = [folder / name for name in jar_entries(folder)
                   if re.fullmatch(r"\d{5}", name) and disc_files.isdir(folder / name)]
        for classes in _archives(folder, ocr):
            entries = list(_java_buttons(classes))
            # Prefer one complete language layout over conflicting localized copies.
            english = [entry for entry in entries if "_english_" in entry[1].lower()]
            for path in folders:
                if entries:
                    yield from _artwork(path, english or entries, ocr)
                elif any(b"_Slider_" in raw or b"su_aud_" in raw for raw in classes):
                    yield from _xml_buttons(path, classes, main, descriptions, ocr)
    except (OSError, ValueError, KeyError, TypeError, IndexError, EOFError, NotImplementedError,
            struct.error, BadZipFile, zlib.error, ElementTree.ParseError):
        return
