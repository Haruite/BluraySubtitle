"""Read BD-J menu artwork and constant layout tables. No JVM or disc application is run."""

from collections import Counter, defaultdict
from dataclasses import replace
import re
import struct
from zipfile import BadZipFile, ZipFile
import zlib

from src.core import disc_files
from .control_data import Reader
from .menu_ocr import caption_image, _preview_png
from .menu_text import menu_vocabulary, text_rows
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
    captions = set()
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
            # A text layer loads its caption and font before its dimensions.
            # The enclosing widget loads its ID and dimensions directly.
            if re.match(_LITERAL + rb"\xb8.." + _PUSH * 2 + rb"\xb7", body[after:after + 13], re.S):
                captions.add(" ".join(text.split()))
            elif re.match(_PUSH * 2, body[after:after + 6], re.S):
                # Normal, focused and activated states can repeat the same text.
                if refs or len(captions) == 1:
                    yield text, tuple(refs), next(iter(captions)) if len(captions) == 1 else ""
                captions.clear()
            refs.clear()


def menu_layouts(folder, images, groups, check):
    """Read only classes referring to this atlas, without running disc code."""
    menus, sliders, text_pages = [], {}, []
    if not (images or groups):
        return menus, sliders, text_pages
    for _, classes in _archives(folder, check):
        for raw in classes:
            try:
                if b"slider" in raw.lower():
                    for slot, value in _slider_rows(raw, images):
                        sliders.setdefault(slot, value)
                if b"\xb8" in raw and b"\xbb" in raw:
                    buttons = list(_button_layout(raw, images, groups))
                    if pictures := [(key, refs) for key, refs, _ in buttons if refs]:
                        menus.append(pictures)
                    if captions := [(key, text) for key, _, text in buttons if text]:
                        text_pages.append(captions)
            except (IndexError, ValueError, struct.error):
                continue
    return menus, sliders, text_pages


def button_id(value):
    return "".join(c for c in value.casefold() if c.isalnum())


def track_images(buttons, layout):
    """Resolve button actions to original STN slots, including reordered and partial lists."""
    aliases = defaultdict(set)
    for slot, (label, language) in layout.items():
        name = button_id(label)
        if not name:
            continue
        code = language.casefold()
        aliases[name].add(slot)
        aliases[code + name].add(slot)
        # A commentary toggle often puts the track title on a separate text
        # control. The ON and OFF graphics are not the track name.
        aliases[name + "containertext"].add(slot)
        if name.startswith(("audiostream", "pgstream")):
            aliases[code + ("audio" if slot.startswith("A") else "subtitle")].add(slot)
    for entries in buttons:
        yield from button_images(entries, aliases, tracks=True)


def button_images(entries, aliases, *, tracks=False):
    """Keep graphics specific to one control and discard shared menu decorations."""
    actions = [aliases.get(button_id(name), ()) for name, _ in entries]
    # Some projects reuse an identifier for both a dub and a subtitle.
    # Resolve that ambiguity only within a single-kind button list.
    kinds = {s.rstrip("0123456789") for slots in actions if len(slots) == 1 for s in slots}
    shared = Counter(key for _, keys in entries for key in set(keys))
    previous = set()
    for (_, refs), slots in zip(entries, actions):
        if tracks and len(slots) > 1 and len(kinds) == 1:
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
    # A renderer can concatenate the base name, an optional display suffix
    # and the extension. Only the actual unsuffixed sheet can match here.
    joined = _LITERAL + rb"\xb6..(?:[\x2a-\x2d]|\x19.)\xb6.." + _LITERAL + rb"\xb6..\xb6..\xb8..\xb5(..)"
    for match in re.finditer(joined, body, re.S):
        if _literal(pool, match[2]).lower() == ".png":
            sheets[match[3]] = _literal(pool, match[1]) + ".png"
    for match in _RECT.finditer(body):
        name = _literal(pool, match[2])
        image = sheets.get(match[1])
        if image and image.lower().endswith(".png"):
            yield _field(pool, match[7]), name, image, tuple(map(_number, match.groups()[2:6]))


_DIRECT_IMAGE = rb"\xb2(..)" + _PUSH * 3 + rb"\xbc\x0a"


def _ordered_fields(classes, wanted):
    """Use the order of the normal-state array loads. Menus can expose only a subset."""
    orders = set()
    owner = next(iter(wanted))[0].encode("utf-8")
    for raw in classes:
        if owner not in raw:
            continue
        pool, body = _constants(raw)
        order = {}
        # A normal image is either state zero in a button array or a direct
        # constructor argument before its x/y coordinates and color table.
        for match in re.finditer(rb"\x03\xb2(..)\x53|" + _DIRECT_IMAGE, body, re.S):
            key = _field(pool, match[1] or match[2])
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
            rows = []
            values = []
            end = None
            for match in item.finditer(body):
                index = _number(match[1])
                if match.start() != end or index != len(values):
                    if len(values) >= 2:
                        rows.append(tuple(values))
                    values = []
                if index == len(values):
                    key = _field(pool, match[2])
                    values.append(fields.get(key))
                end = match.end()
            if len(values) >= 2:
                rows.append(tuple(values))
        except (KeyError, IndexError, TypeError, ValueError, struct.error):
            continue
        yield from rows
        # A page may build a separate normal/focused/activated array for
        # each button. Only use the ordered, distinct choices when all share
        # a normal image and repeat the focused image on activation.
        if len(rows) >= 4 and all(len(row) == 3 and row[0] and row[0] == rows[0][0]
                                  and row[1] and row[1] != row[0] and row[1] == row[2] for row in rows):
            choices = tuple(row[1] for row in rows)
            if len(set(choices)) == len(choices):
                yield choices


def _playlist_pages(pool, body, extras):
    """Match each menu field's action array to the factory that creates its page."""
    start = rb"\x59" + _PUSH + rb"\xbb..\x59\x2a"
    action = re.compile(start + rb"(.*?)\xb7..\x53", re.S)
    array = re.compile(start + _PUSH + rb"\xbd..", re.S)
    choice = re.compile(start + _PUSH + rb"\xb7..\x53", re.S)
    fields = {}
    for menu in re.finditer(rb"\xb4(..)\xc0.." + _PUSH + rb"\xbd..", body, re.S):
        count = _number(menu[2])
        pos = menu.end()
        targets = {}
        localized = {}
        # Back, submenu and playback actions can share one array. Keep their
        # positions, but only bind a constructor taking a single playlist ID.
        while len(targets) < count and (item := action.match(body, pos)):
            if _number(item[1]) != len(targets):
                break
            # A localized action holds one playlist per layout. Do not
            # mistake its first nested constructor for the end of the button.
            if group := array.match(body, pos):
                pos = group.end()
                names = []
                while part := choice.match(body, pos):
                    if _number(part[1]) != len(names):
                        break
                    names.append(f"{_number(part[2]):05d}")
                    pos = part.end()
                end = re.match(rb"[\x2a-\x2d]\xb7..\x53", body[pos:pos + 5], re.S)
                if not end or len(names) != _number(group[2]) or not names or not extras.issuperset(names):
                    break
                localized[len(targets)] = names
                targets[len(targets)] = None
                pos += end.end()
            else:
                value = re.fullmatch(_PUSH, item[2], re.S)
                if not value:
                    # An action may wrap a playlist lookup and its initial play item.
                    value = re.fullmatch(rb"\xbb..\x59\x2a\x2a\xb6.." + _PUSH +
                                         rb"\xb9..\x02\x00\xb6..\x03\xb7..", item[2], re.S)
                if not value:
                    # Slideshows cast the lookup result directly to the player type.
                    value = re.fullmatch(rb"\x2a\xb6.." + _PUSH + rb"\xb9..\x02\x00\xc0..", item[2], re.S)
                targets[len(targets)] = f"{_number(value[1]):05d}" if value else None
                pos = item.end()
        if targets and len(targets) == count and (localized or extras.intersection(targets.values())):
            fields[_field(pool, menu[1])] = targets, localized
    if not fields:
        return
    factories = {}
    # Some page constructors also receive one or more local objects
    # after the layout factory's result (aload_n or aload).
    for init in re.finditer(rb"\x2a\xb7(..)(?:[\x2a-\x2d]|\x19.)*\xb7..\xb5(..)", body, re.S):
        field = _field(pool, init[2])
        if field in fields:
            factories[_field(pool, init[1])[1]] = fields[field]

    # Skip interfaces and fields. Resolve each factory by its method name.
    # The page constructor takes the layout index and initial focus.
    reader = Reader(body, 6)
    reader.take(reader.number(2) * 2)
    for methods in (False, True):
        for _ in range(reader.number(2)):
            reader.take(2)
            name = pool[reader.number(2)]
            descriptor = pool[reader.number(2)]
            for _ in range(reader.number(2)):
                attribute = pool[reader.number(2)]
                data = reader.take(reader.number(4))
                if (not methods or name not in factories or attribute != "Code"
                        or not isinstance(descriptor, str) or not descriptor.startswith("()")):
                    continue
                code = data[8:8 + int.from_bytes(data[4:8], "big")]
                targets, localized = factories[name]
                # Each array element creates one page in the same locale order.
                page = rb"\x59" + _PUSH + rb"\xbb..\x59\x2a\x2a\xb6.." + _PUSH * 2 + rb"\xb7..\x53"
                header = re.fullmatch(_PUSH + rb"\xbd..(?:" + page + rb")+\xb0", code, re.S)
                if header:
                    size = _number(header[1])
                    pages = list(re.finditer(page, code, re.S))
                    if ([_number(p[1]) for p in pages] != list(range(size))
                            or any(len(names) != size for names in localized.values())):
                        continue
                    for i, layout in enumerate(pages):
                        row = targets.copy()
                        row.update((j, names[i]) for j, names in localized.items())
                        yield _number(layout[2]), row
                elif not localized:
                    ctor = re.search(rb"\xb6.." + _PUSH * 2 + rb"\xb7..\x53?\xb0$", code, re.S)
                    if ctor:
                        yield _number(ctor[1]), targets
                        continue
                    # Named pages pass parallel arrays of normal and highlighted controls.
                    literal = rb"\x59" + _PUSH + _LITERAL + rb"\x53"
                    layout = re.fullmatch(rb"\xbb..\x59\x2a\xb6.." + _PUSH * 2 +
                                          rb"(?:" + _PUSH + rb"\xbd..(?:" + literal + rb")+){2}(?:" +
                                          _LITERAL + rb")?\xb7..\xb0",
                                          code, re.S)
                    if not layout:
                        continue
                    labels = list(re.finditer(literal, code, re.S))
                    if [_number(m[1]) for m in labels] != list(range(len(targets))) * 2:
                        continue
                    keys = tuple(_literal(pool, m[2]) for m in labels[:len(targets)])
                    if len(set(keys)) == len(keys):
                        yield _number(layout[1]), dict(zip(keys, targets.values()))


def _page_buttons(pool, body, images, targets):
    """Follow constructed buttons through local variables into the ordered page array."""
    local = {}
    layers = []
    # A caption can be a direct image or an image placed into a layer array.
    caption = rb"\xb2(..)" + _PUSH * 3 + rb"(?:\xbc\x0a|" + _PUSH + rb"\xb7..\x53)"
    named = all(isinstance(key, str) for key in targets)
    state = rb"|\x59\x03\xb2(?P<normal>..)\x53" if named or b"\xbc\x0a" not in body else b""
    for m in re.finditer(caption + state + rb"|\xb7..\x3a(?P<local>.)", body, re.S):
        if state and m["normal"]:
            if image := images.get(_field(pool, m["normal"])):
                layers.append((0, 0, image))
        elif m[1]:
            image = images.get(_field(pool, m[1]))
            if not m[5]:
                layers.clear()
            if image:
                layers.append((_number(m[3]), _number(m[2]), image))
        else:
            local[m["local"]] = tuple(dict.fromkeys(key for _, _, key in sorted(layers)))
            layers.clear()
    if not local:
        return
    if named:
        # The renderer pairs control names and widget references by array position.
        key = rb"\x59" + _PUSH + _LITERAL + rb"\x53"
        ref = rb"\x59" + _PUSH + rb"([\x2a-\x2d]|\x19.)\x53"
        table = (_PUSH + rb"\xbd..((?:" + key + rb")+)\xb5..\x2a" +
                 _PUSH + rb"\xbd..((?:" + ref + rb")+)\xb5..")
        for match in re.finditer(table, body, re.S):
            keys = {_number(m[1]): _literal(pool, m[2]) for m in re.finditer(key, match[2], re.S)}
            refs = {_number(m[1]): local.get(m[2][1:]) for m in re.finditer(ref, match[6], re.S)}
            if (len(set(keys.values())) == _number(match[1]) == _number(match[5])
                    and keys.keys() == refs.keys() == set(range(len(keys)))):
                yield {k: refs[i] for i, k in keys.items() if k in targets}
        return
    item = re.compile(rb"\x59" + _PUSH + rb"\x19(.)\x53", re.S)
    # Layouts may omit trailing navigation controls, never a playback button.
    required = max(i for i, name in targets.items() if name) + 1
    for array in re.finditer(_PUSH + rb"\xbd..", body, re.S):
        count = _number(array[1])
        if not required <= count <= len(targets):
            continue
        pos = array.end()
        buttons = {}
        while m := item.match(body, pos):
            buttons[_number(m[1])] = local.get(m[2])
            pos = m.end()
        if len(buttons) == count:
            yield buttons


def _extra_buttons(classes, images, extras, language_rank):
    """Join actions to image fields by page and button index within this archive."""
    actions = []
    layouts = defaultdict(set)
    pages = {}
    create = re.compile(rb"\x59" + _PUSH + rb"(\xbb..)\x59[\x2a-\x2d]+\xb7..\x53", re.S)
    # Pages use integer position arrays or per-button arrays of image states.
    markers = (b"\xbc\x0a", b"\x59\x03\xb2")
    for raw in classes:
        if not (any(m in raw for m in markers) or create.search(raw) or b"\x59\x2a" in raw and b"\xc0" in raw):
            continue
        try:
            pool, body = _constants(raw)
            if b"\xc0" in body:
                actions.extend(_playlist_pages(pool, body, extras))
            for m in create.finditer(body):
                layouts[_number(m[1])].add(_literal(pool, m[2]))
            if any(m in body for m in markers):
                pages[pool[pool[int.from_bytes(body[2:4], "big")]]] = pool, body
        except (KeyError, IndexError, TypeError, ValueError, struct.error):
            continue

    bindings = defaultdict(set)
    for index, targets in actions:
        for page in layouts[index].intersection(pages):
            try:
                for buttons in _page_buttons(*pages[page], images, targets):
                    for i, layers in buttons.items():
                        if layers and targets.get(i) in extras:
                            bindings[targets[i]].add(layers)
            except (KeyError, IndexError, ValueError, TypeError, struct.error):
                continue
    uses = Counter(key for keys in bindings.values() for key in keys)
    result = {}
    for name, choices in bindings.items():
        # Shared actions can have a caption per language. Never break a
        # tie between unrelated graphics within the same language.
        if len(choices) > 1:
            rank = min(language_rank(keys[0]) for keys in choices)
            choices = {keys for keys in choices if language_rank(keys[0]) == rank}
        if len(choices) == 1:
            keys, = choices
            if uses[keys] == 1:
                result[name] = keys
    return result


def interactive_pages(classes, playlists):
    """Find page transitions that switch a BD-J application's background playlist."""
    if not any(b"org/bluray/media/PlayListChangeControl" in raw for raw in classes):
        return
    # A transition constructs (destination page, playlist, item, return control[, flag]).
    # Several localized applications can share a page while using different playlists.
    row = rb"\xbb(..)\x59\xb2.." + _PUSH * 2 + _LITERAL + rb"[\x03\x04]?\xb7(..)\xb6"
    targets = defaultdict(set)
    for raw in classes:
        if b"PlaybackMarkEvent" not in raw:
            continue
        try:
            pool, body = _constants(raw)
            for match in re.finditer(row, body, re.S):
                owner, method = _field(pool, match[5])
                if method != "<init>" or owner != pool[pool[int.from_bytes(match[1], "big")]]:
                    continue
                name = f"{_number(match[2]):05d}"
                if name in playlists:
                    targets[name].add(_literal(pool, match[4]).casefold())
        except (IndexError, KeyError, TypeError, ValueError, struct.error):
            continue
    if len(targets) < 2:
        return
    galleries = {name for name, links in targets.items() if any("gallery" in key for key in links)}
    for name in targets:
        items = playlists[name].items
        # The return screen itself is a control page, not one of the picture collections.
        pictures = (galleries and name not in galleries and len(items) > 1
                    and all(t.slot.startswith("V") for item in items for t in item.tracks))
        yield name, bool(pictures)


def _picture_languages(classes, fields):
    """Resolve language objects assigned to the feature table's static fields."""
    owners = {owner for owner, _ in fields.values()}
    labels = {}
    initializer = re.compile(rb"\xbb..\x59" + _LITERAL + rb"\xb7..\xb3(..)", re.S)
    for raw in classes:
        if not initializer.search(raw):
            continue
        try:
            pool, body = _constants(raw)
            if pool[pool[int.from_bytes(body[2:4], "big")]] not in owners:
                continue
            for match in initializer.finditer(body):
                field = _field(pool, match[2])
                if field in fields.values():
                    labels[field] = _language(_literal(pool, match[1]))
        except (KeyError, IndexError, TypeError, ValueError, struct.error):
            continue
    return {name: labels.get(field, "") for name, field in fields.items()}


def compiled_menu(classes):
    """Read named elements, their attributes and VFS textures compiled into constructors."""
    element = rb"\xbb..\x59" + _LITERAL + rb"[\x01\x2a-\x2d]\xb7..[\x4b-\x4e]"
    attr = rb"[\x2a-\x2d]" + _LITERAL * 2 + rb"\xb6.."
    # astore_n for a loaded sheet, then a series of named rectangles using aload_n.
    sheet = _LITERAL + rb"\xb8..([\x4b-\x4e])"
    tile = _LITERAL + rb"\xbb..\x59([\x2a-\x2d])" + _PUSH * 4 + rb"\xb7..\xb8.."
    records, buttons, images = [], [], {}
    for raw in classes:
        if not any(tag in raw for tag in (b"playlist-metadata", b"button", b"vfs://")):
            continue
        try:
            pool, body = _constants(raw)
            for m in re.finditer(element + rb"((?:" + attr + rb")+)", body, re.S):
                kind = _literal(pool, m[1])
                if kind in ("playlist", "button"):
                    fields = {_literal(pool, a[1]): _literal(pool, a[2]) for a in re.finditer(attr, m[2], re.S)}
                    (records if kind == "playlist" else buttons).append(fields)
            sheets = {}
            for m in re.finditer(sheet + b"|" + tile, body, re.S):
                if m[1]:
                    sheets[m[2][0] - 0x4b] = _literal(pool, m[1])
                elif path := sheets.get(m[4][0] - 0x2a):
                    if uri := re.fullmatch(r"vfs://([\w-]+)/([^/]+\.png)", path, re.I):
                        images[_literal(pool, m[3])] = uri[1], uri[2], tuple(map(_number, m.groups()[4:]))
        except (KeyError, IndexError, TypeError, ValueError, struct.error):
            continue
    return records, buttons, images


def compiled_episode_titles(classes, count, preferred):
    """Match paired heading and caption fields to actual episode panels."""
    tables = []
    cardinals = menu_vocabulary().get("episode_cardinals", {})
    for raw in classes:
        if b"pisode" not in raw.lower():
            continue
        try:
            pool, body = _constants(raw)
            fields = [(_field(pool, m[2]), _literal(pool, m[1]).strip())
                      for m in re.finditer(_LITERAL + rb"\xb3(..)", body, re.S)]
        except (KeyError, IndexError, TypeError, ValueError, struct.error):
            continue
        pairs = defaultdict(dict)
        for (heading, text), (caption, value) in zip(fields, fields[1:]):
            if not text.endswith(":") or not value or heading[0] != caption[0]:
                continue
            word, _, label = text[:-1].casefold().partition(" ")
            if word in ("episode", "\u00e9pisode"):
                language = "eng" if word == "episode" else "fra"
                label = label.strip()
                words = cardinals.get(language, ())
                number = int(label) if label.isdecimal() and len(label) <= 4 else 0
                if label in words:
                    number = words.index(label) + 1
                title = " ".join(value.split()).strip('"\u201c\u201d')
                pairs[language][heading, caption] = number, title
        tables.extend(pairs.items())
    if not tables:
        return ()
    # Localized initializers share fields. Unused panels from other volumes
    # can remain in those initializers, so ignore fields no layout reads.
    wanted = {key for _, pairs in tables for pair in pairs for key in pair}
    used = set()
    for raw in classes:
        if b"\xb2" not in raw:
            continue
        try:
            pool, body = _constants(raw)
            refs = [field for m in re.finditer(rb"\xb2(..)", body, re.S)
                    if (field := _field(pool, m[1])) in wanted]
            used.update(zip(refs, refs[1:]))
        except (KeyError, IndexError, TypeError, ValueError, struct.error):
            continue
    for language in dict.fromkeys((preferred, "eng")):
        titles = {tuple(value for pair, value in pairs.items() if pair in used)
                  for lang, pairs in tables if lang == language}
        matches = [row for row in titles if len(row) == count and all(title for _, title in row)]
        if len(matches) == 1:
            row = matches[0]
            # Retain only a complete sequence of printed numbers from active panels.
            if row and row[0][0] and all(n == row[0][0] + i for i, (n, _) in enumerate(row)):
                return row
            return tuple((0, title) for _, title in row)
    return ()


def _collection_order(classes, programs):
    """Cross-check a returned playlist array with the ordered playback calls."""
    arrays = set()
    calls = set()
    item = re.compile(rb"\x59" + _PUSH * 2 + rb"\x4f", re.S)
    invoke = rb"\xb6.." + _PUSH * 2 + rb"\xb9(..)\x03\x00"
    for raw in classes:
        if b"\xbc\x0a" not in raw and b"\xb9" not in raw:
            continue
        try:
            _, body = _constants(raw)
        except (IndexError, ValueError, struct.error):
            continue
        # A localized presentation can be a field holding an array of
        # playlist IDs. Confirm the same program role at the field's use.
        fields = {m[1] for m in re.finditer(rb"\xbb..\x59\xb2(..)\x06\xb2..\xb8..", body, re.S)}
        for match in re.finditer(_PUSH + rb"\xbc\x0a", body, re.S):
            pos = match.end()
            names = []
            while (entry := item.match(body, pos)) and _number(entry[1]) == len(names):
                names.append(f"{_number(entry[2]):05d}")
                pos = entry.end()
            if len(set(names)) != len(names) or len(names) != _number(match[1]):
                continue
            if body[pos:pos + 1] == b"\xb0" and len(names) >= 4:
                arrays.add(tuple(names))
            elif body[pos:pos + 1] == b"\xb3" and body[pos + 1:pos + 3] in fields:
                programs.update(names)
        groups = defaultdict(list)
        for match in re.finditer(invoke, body, re.S):
            groups[match[3], match[2]].append(f"{_number(match[1]):05d}")
        calls.update(tuple(group) for group in groups.values())
    orders = {order for order in arrays & calls if programs.issuperset(order)}
    return orders.pop() if len(orders) == 1 else ()


def _slide_pages(groups, playlists):
    """Match the manual and timed variants by page counts at each menu index."""
    slides = set()
    variants = defaultdict(list)
    for role, group in groups.items():
        if role in (1, 2, 3, 9):
            continue
        indices, names = zip(*sorted(group))
        rows = [playlists[n] for n in names]
        if not all(len(p.items) >= 3 and p.chapters >= len(p.items) - 1
                   and len(set(p.items)) == len(p.items)
                   and all({t.slot for t in item.tracks} == {"V1"} for item in p.items) for p in rows):
            continue
        # A non-indexed slideshow still needs an explicit button action.
        slides.update(names)
        if len(names) < 2 or indices != tuple(range(len(names))) or len(set(names)) != len(names):
            continue
        modes = {"Still" in p.features for p in rows}
        if len(modes) == 1:
            variants[tuple(len(p.items) for p in rows), modes.pop()].append(names)
    pairs = set()
    for (sizes, held), manuals in variants.items():
        timed = variants.get((sizes, False), ())
        if held and len(manuals) == len(timed) == 1:
            pairs.add(tuple(zip(timed[0], manuals[0])))
    return slides, pairs


def _held_menu(playlist):
    """Match a menu that holds its last frame, including a repeated silent intro."""
    if not playlist.items or playlist.items[-1].still != 2:
        return False
    last = playlist.items[-1]
    # An enhancement layer or dependent view belongs to the same picture.
    slots = {t.slot for t in last.tracks} - {"DV1", "MVC1"}
    if slots != {"V1", "A1"} and not (len(playlist.items) > 1 and slots == {"V1"}):
        return False
    return all(not item.still and replace(item, connection=last.connection, still=2) == last
               for item in playlist.items[:-1])


def compiled_programs(classes, playlists):
    """Read typed playlist tables in compiled menus with no exported project XML."""
    from .project_resources import label_role, menu_background, timed_cards

    credits, extras, features = set(), set(), {}
    collection_programs = set()
    galleries = set()
    # Each row constructs a record from the playlist number, role, optional
    # variant index, format, time and language. The numeric roles are application-local.
    # A long constant can use lconst_0 / lconst_1 instead of ldc2_w.
    row = (rb"\xbb(..)\x59" + _PUSH + rb"(?:" + _PUSH + rb"|" + _LITERAL +
           rb")" + _PUSH + rb"?\xb2..(?:\x14..|[\x09\x0a])\xb2(..)")
    for raw in classes:
        if b"org/bluray/ti/CodingType" not in raw:
            continue
        try:
            pool, body = _constants(raw)
        except (IndexError, ValueError, struct.error):
            continue
        tables = defaultdict(lambda: defaultdict(dict))
        pages = defaultdict(lambda: defaultdict(list))
        for match in re.finditer(row, body, re.S):
            name = f"{_number(match[2]):05d}"
            if name not in playlists:
                continue
            if match[3]:
                role = _number(match[3])
            else:
                # Earlier tables store symbolic roles. VAM denotes value-added material.
                try:
                    value = _literal(pool, match[4])
                except (KeyError, TypeError, ValueError):
                    continue
                role = 3 if value.casefold().startswith("vam") else {
                    "Main feature": 1, "Top menu": 2}.get(label_role(value))
            # Indexed variants are not additional features. A slide menu can
            # declare parallel tables of timed and manually advanced pages.
            if match[5] and role is not None:
                index = _number(match[5])
                pages[match[1]][role].append((index, name))
                if index:
                    continue
            tables[match[1]][role][name] = match[6]
        for table, roles in tables.items():
            if not roles[1] and any("Repeated clips" in playlists[n].features for n in roles[2]):
                collection_programs.update(roles[3])
                continue
            # Confirm this table's feature and menu against the disc itself
            # before using the bonus program (3) and localized dub-card (9) roles.
            if not any(menu_background(playlists[n]) or _held_menu(playlists[n]) for n in roles[2]):
                continue
            if not any(playlists[n].duration >= 600 * 45000 for n in roles[1]):
                continue
            extras.update(roles[3])
            slides, pairs = _slide_pages(pages[table], playlists)
            extras.update(slides)
            galleries.update(pairs)
            try:
                fields = {n: _field(pool, ref) for n, ref in roles[1].items()}
                features.update(_picture_languages(classes, fields) if len(fields) > 1 else dict.fromkeys(fields, ""))
            except (KeyError, IndexError, TypeError, ValueError, struct.error):
                pass
            for name in roles[9]:
                pl = playlists[name]
                # Long localized credits can span many individually marked cards.
                if pl.duration > 90 * 45000:
                    if timed_cards(pl):
                        credits.add(name)
                elif pl.items and all(t.slot.startswith(("V", "MVC", "DV"))
                                      for item in pl.items for t in item.tracks):
                    credits.add(name)
    order = _collection_order(classes, collection_programs) if not features and len(collection_programs) >= 4 else ()
    return sorted(credits), extras, features, order, galleries


def setup_track(name):
    """A language panel may contain both audio and subtitle controls."""
    tokens = set(re.findall("[a-z0-9]+", name.casefold()))
    if not tokens & {"su", "nor"} or tokens & {"none", "off"}:
        return ""
    if tokens & {"sub", "subs"}:
        return "PG"
    return "A" if tokens & {"aud", "lang"} else ""


def compiled_tiles(classes, arrays, extras, titles, language_rank):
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
            if match := _BUTTON.search(name):
                group = "A" if match[1].lower() == "audio" else "PG"
                yield name, image, box, group + str(int(match[2]))
            elif group := setup_track(name):
                menus[group][key] = (name, image, box)
        for group, fields in menus.items():
            try:
                ordered = tuple(_ordered_fields(classes, fields))
            except (KeyError, IndexError, TypeError, ValueError, struct.error):
                continue
            # A constructor may load several states of the same control.
            ids = [re.sub(r"_(?:a|s|n|sel|nor)$", "", fields[key][0].casefold()) for key in ordered if key]
            if len(set(ids)) < 2 or len(set(ids)) != len(ids):
                continue
            for index, key in enumerate(ordered, 1):
                if key:
                    yield *fields[key], f"{group}{index}"
    arrays.update(row for row in _image_arrays(classes, images) if any(row))
    if extras:
        titles.update(_extra_buttons(classes, images, extras, language_rank))


def _read_button(image, ocr):
    # Read each button independently. Neighboring languages often touch in an atlas.
    lines = ocr.read(image) if image.height > 45 else []
    if not lines:
        lines = ocr.read(image, single_line=True)
    text = " ".join(b.text.strip() for row in text_rows(lines) for b in row)
    return text, min((b.score for b in lines), default=0)


def read_tiles(folder, entries, check, backups):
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
        primary = folder / filename
        for path in (primary, disc_files.backup_path(primary)):
            if path is None or not disc_files.image_path(path) and path.is_symlink():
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
            if path != primary:
                backups.append(str(path))
            break
        else:
            continue
        for key, box in rectangles:
            x, y, w, h = box if box is not None else (0, 0, *bitmap.size)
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
    off = re.compile(menu_vocabulary().get("track_none", r"(?!)"), re.I)
    for match in re.finditer(_LITERAL + rb"(?=[\x11\x12\x13\xb8])", body, re.S):
        index = pool.get(int.from_bytes(match[1][1:], "big"))
        value = pool.get(index) if isinstance(index, int) else None
        if not isinstance(value, str) or not value:
            continue
        key = button_id(value).rstrip("0123456789")
        if "list" in key:
            kind = {"audiolist": "A", "subslist": "PG", "subtitlelist": "PG"}.get(key, "")
            ordinal = 0
            label = ""
        elif kind and key.endswith("slider"):
            # Numbered widget IDs can retain the original authoring order after
            # a dub is inserted. The list order, excluding Off, is the STN order.
            if key not in ("noneslider", "offslider") and not off.fullmatch(label):
                ordinal += 1
                if label:
                    yield f"{kind}{ordinal}", label
            label = ""
        elif kind:
            # One glyph can represent an entire language, with plain text
            # channel/codec details following it. Preserve case in glyph IDs.
            if value[0] in images and images[value[0]][1][2] > images[value[0]][1][3]:
                label = value
            elif _language(value) or commentary(value) or off.fullmatch(value):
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
            yield name, classes
