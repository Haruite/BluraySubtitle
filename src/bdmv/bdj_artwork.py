"""Follow BD-J menu controls into their packed images without executing Java."""

from collections import defaultdict
from dataclasses import replace
from itertools import groupby, zip_longest
import re
import struct
from statistics import median
from xml.etree import ElementTree as ET

from src.core import disc_files
from src.core.media_language import normalize_track_language
from .auto_selection import compilation_parts
from .bdj_tracks import (
    _archives, button_id, button_images, button_label, compiled_programs, compiled_tiles, menu_layouts,
    read_tiles, track_images,
)
from .catalog import language
from .menu_ocr import _preview_png
from .project_resources import ResourceTitle, properties
from .scan_cache import jar_entries
from .track_names import TrackName


def _state_buttons(project, folder, files, chapters, ocr, check):
    """Read the actual selection commands and inclusive atlas coordinates."""
    mains = {r.name for r in project.resources if r.role == "Main feature" and not r.reason}
    if len(mains) != 1:
        return
    name, = mains
    if name not in chapters:
        return
    for source, data in files.items():
        directory, _, leaf = source.rpartition("/")
        if leaf.lower() != "images.txt" or not directory.isdecimal():
            continue
        boxes = {}
        for line in data.decode("utf-8", "replace").splitlines():
            row = [v.strip() for v in line.split(",")]
            if len(row) == 6 and all(v.isdecimal() and len(v) < 6 for v in row[2:]):
                x, y, right, bottom = map(int, row[2:])
                boxes[row[0]] = row[1], (x, y, right - x + 1, bottom - y + 1)
        tiles = {}
        for path, raw in files.items():
            if not (path.startswith(directory + "/") and path.endswith(".prop")):
                continue
            fields = properties(raw)
            for field, value in fields.items():
                if not field.endswith(".onenterpressed"):
                    continue
                control = field.rpartition(".")[0]
                command, _, args = value.partition(",")
                action = command.split(".")[-1].lower()
                ordinal = args.split(",")[0].strip()
                if not ordinal.isdecimal() or len(ordinal) > 5 or not int(ordinal):
                    continue
                image = fields.get(control + ".images", "").split(",")[0].strip()
                if image not in boxes:
                    continue
                if action == "jumpchapter" and int(ordinal) <= len(chapters[name].timeline.marks):
                    tiles[int(ordinal)] = boxes[image]
                elif action in ("selectaudio", "selectsubtitle") and ocr and ocr.enabled:
                    slot = ("A" if action == "selectaudio" else "PG") + ordinal
                    tiles[slot] = boxes[image]
        for key, image in read_tiles(folder / directory, tiles, check):
            if isinstance(key, int):
                project.scenes.setdefault(name, {})[key] = _preview_png(image)
            elif label := button_label(image, ocr, "BD-J menu"):
                project.add_track(name, key, label)


def _chapter_buttons(menu):
    # A graphic and a jump are properties of the same control. Its name and
    # the name of the target PNG need not contain the chapter number.
    buttons = defaultdict(dict)
    for key, value in properties(menu).items():
        control, _, field = key.rpartition(".")
        if field in ("source", "activate"):
            buttons[control][field] = value
    commands = defaultdict(set)
    for fields in buttons.values():
        action = fields.get("activate", "")
        if "chapter" in action.casefold() and (jump := re.search(r"(\d{1,4})\s*$", action)):
            commands[fields.get("source", "").casefold().removesuffix(".png")].add(int(jump[1]))
    return commands


def _chapter_sheets(project, folder, files, candidates, chapters, check):
    # Link source and action across pages. A chapter list may span multiple
    # images and a pop-up may use a second set of smaller thumbnails.
    commands = defaultdict(set)
    for path, raw in files.items():
        if path.lower().endswith(".properties") and b"activate" in raw.lower():
            for source, numbers in _chapter_buttons(raw).items():
                commands[source].update(numbers)
    if not commands:
        return
    pages = defaultdict(dict)
    for path, raw in files.items():
        directory, _, leaf = path.partition("/")
        if not directory.isdecimal() or "/" in leaf or not leaf.lower().endswith(".txt"):
            continue
        for part in raw.decode("utf-8", "replace").split(";"):
            fields = part.strip().rsplit(",", 4)
            if len(fields) != 5:
                continue
            image = fields[0].casefold().removesuffix(".png")
            source = image if image in commands else re.split(r"[._ -][^._ -]+$", image, 1)[0]
            if not source or len(commands.get(source, ())) != 1:
                continue
            try:
                box = tuple(map(int, fields[1:]))
            except ValueError:
                continue
            number = next(iter(commands[source]))
            normal = image == source or image[len(source) + 1:] in ("n", "normal")
            score = normal, box[2] * box[3]
            if number not in pages[directory] or score > pages[directory][number][0]:
                pages[directory][number] = score, (leaf[:-4] + ".png", box)
    for directory, entries in pages.items():
        start = int(0 in entries)
        targets = [n for n in candidates if _scene_count(chapters[n]) == max(entries) + start]
        if len(targets) == 1:
            tiles = {i + start: value for i, (_, value) in entries.items()}
            for number, image in read_tiles(folder / directory, tiles, check):
                project.scenes.setdefault(targets[0], {})[number] = _preview_png(image)


def atlas_index(data):
    """Preserve array positions, even when a member has no usable rectangle."""
    images = {}
    groups = defaultdict(list)
    for sheet in ET.fromstring(data).iter():
        if sheet.tag.rsplit("}", 1)[-1].casefold() != "composite":
            continue
        filename = sheet.get("name", "")
        if not filename.lower().endswith(".png"):
            filename += ".png"
        for node in sheet.iter():
            tag = node.tag.rsplit("}", 1)[-1].casefold()
            key = node.get("name", "")
            if len(key) != 1:
                key = key.casefold()
            if tag == "group" and key:
                groups[key].extend(im.get("name", "").casefold() for im in node.iter()
                                   if im.tag.rsplit("}", 1)[-1].casefold() == "image")
            elif tag == "image" and key:
                try:
                    rect = tuple(int(node.attrib[k]) for k in ("x", "y", "width", "height"))
                except (ValueError, KeyError):
                    continue
                if key not in images or len(key) == 1 and rect[2] > images[key][1][2]:
                    images[key] = filename, rect
    return images, groups


def _numbered(items, count):
    """Find an ordinal that varies across siblings. Packing order is arbitrary."""
    families = defaultdict(dict)
    for key, value in items:
        for number in re.finditer(r"\d+", key):
            if len(number[0]) <= 5:
                families[key[:number.start()], key[number.end():]][int(number[0])] = value
    for family in families.values():
        first = 0 if 0 in family else 1
        if len(family) == count and max(family) == first + count - 1:
            yield tuple(family[i] for i in range(first, first + count))


def _language_rank(name, preferred):
    # Prefer the configured menu language, then English as in the disc catalog.
    codes = {language(token) for token in re.findall("[a-z]+", name.casefold())}
    if preferred and preferred in codes:
        return 0
    if "eng" in codes:
        return 1
    return 2 if "shared" in codes else 3


def _chapter_tiles(images, groups, menus, count, preferred):
    """Look for a repeated column in scene buttons or an authored array of chapter size."""
    if count < 2:
        return (), ()
    columns = {}

    def add(keys, source):
        # Preserve holes in an indexed list. A shared background or a state
        # indicator is not a chapter-specific image.
        usable = [k for k in keys if k in images]
        if len(usable) >= 2 and len(set(usable)) == len(usable) and len(usable) * 2 > len(keys):
            columns.setdefault(tuple(keys), source)

    for controls in menus:
        for rows in _numbered(controls, count):
            for column in zip_longest(*rows):
                add(column, 0)
        # Some buttons have opaque IDs. A contiguous run of equivalent
        # constructors specifies the order even if the PNGs were shuffled.
        for _, run in groupby(controls, key=lambda control: len(control[1])):
            rows = [refs for _, refs in run]
            if len(rows) == count:
                for column in zip(*rows):
                    add(column, 0)
    for keys in groups:
        if len(keys) == count:
            add(keys, 1)
    # A compiled atlas can lack arrays. Use the varying ordinal only when
    # the size and shape of the whole series also support this use.
    for column in _numbered(((key, key) for key in images), count):
        add(column, 2)
    pictures, captions = [], []
    for keys, source in columns.items():
        present = [k for k in keys if k in images]
        sizes = [images[k][1][2:] for k in present]
        w, h = map(median, zip(*sizes))
        rank = (source, -len(present), _tile_rank(present[0], images, preferred))
        # Trimming a border or a few transparent pixels can change a tile's
        # size. Distinguish picture rows from text with variable line widths.
        if w > h and h >= 60 and all(max(axis) <= min(axis) * 1.25 for axis in zip(*sizes)):
            pictures.append(((rank, -w * h), keys))
        elif w > 2 * h and h >= 12 and (source < 2 or len(set(sizes)) > 1):
            captions.append((rank, keys))

    def best(candidates):
        return min(candidates, key=lambda v: v[0])[1] if candidates else ()

    return best(pictures), best(captions)


def _tile_rank(key, images, preferred):
    language_rank = (_language_rank(images[key][0], preferred), _language_rank(key, preferred))
    normal = {"n", "normal", "nor", "default"} & set(re.findall("[a-z]+", key))
    return language_rank, not normal


def _menu_caption(image, ocr, number=None):
    from .menu_text import text_rows
    lines = ocr.read(image)
    if not lines:
        lines = ocr.read(image, single_line=True)
    text = " ".join(b.text.strip() for row in text_rows(lines) for b in row)
    # A printed counter is evidence for the order, not part of the title.
    if match := re.match(r"^\s*(\d{1,4})(?:[.,、):：-]|\s+)\s*", text):
        if int(match[1]) == number:
            text = text[match.end():].strip()
    if any(c.isalpha() for c in text):
        return TrackName(text, "BD-J menu", round(min(b.score for b in lines) * 100, 2), _preview_png(image))


def _onq_buttons(project, folder, files, ocr, check, preferred):
    """Match localized OnQ resource rectangles to the verified playlist table."""
    if not project.episodes or not ocr or not ocr.enabled:
        return
    # QCDF prefixes each image name and VFS URI with its rectangle and two offsets.
    pattern = rb"\x10\0\0(.{24})(img[^\0]{1,160})\0file:///vfs/BDMV/JAR/([0-9]{5})/([^/\0]{1,160}\.png)\0"
    for path in sorted(files, key=lambda p: _language_rank(p, preferred)):
        if not path.lower().endswith(".qcd") or not files[path].startswith(b"QCDF"):
            continue
        tiles = defaultdict(dict)
        episodes = defaultdict(dict)
        for record in re.finditer(pattern, files[path], re.I | re.S):
            parts = re.findall("[a-z]+|[0-9]+", record[2][3:].decode("ascii", "ignore").lower())
            if not {"nor", "normal"}.intersection(parts):
                continue
            directory = record[3].decode("ascii")
            tile = record[4].decode("utf-8", "replace"), struct.unpack_from(">4I", record[1])
            for key, index in zip(parts, parts[1:]):
                if key in ("aud", "audio", "sub", "subs", "subtitle") and index.isdecimal():
                    slot = ("A" if key.startswith("a") else "PG") + str(int(index))
                    tiles[directory][slot] = tile
            if parts[0] in ("ep", "episode"):
                numbers = [int(s) for s in parts if s.isdecimal()]
                if numbers:
                    episodes[directory, tuple(numbers[:-1])][numbers[-1]] = tile
        # Other volumes' assets sometimes ship in the same archive.
        choices = [(d, pages) for (d, _), pages in episodes.items()
                   if set(pages) == set(range(1, len(project.episodes) + 1))]
        if len(choices) == 1:
            directory, pages = choices[0]
            tiles[directory].update(pages)
        for directory, entries in tiles.items():
            for key, image in read_tiles(folder / directory, entries, check):
                if isinstance(key, int):
                    if title := _menu_caption(image, ocr, key):
                        project.playlist_titles[project.episodes[key - 1]] = title
                elif label := button_label(image, ocr, "BD-J menu"):
                    for name in project.episodes:
                        project.add_track(name, key, label)
        if tiles:
            return


def _bonus_buttons(project, directory, images, menus, playlists, chapters, preferred):
    """Link menu controls to verified project IDs and compare their actual playback windows."""
    aliases = defaultdict(set)
    padding = set()
    segments = {}
    for index, entry in enumerate(project.resources):
        if entry.reason or entry.name not in playlists or entry.source.partition("/")[0] != directory:
            continue
        items = playlists[entry.name].items
        if entry.role in ("Bonus title card", "Copyright notice", "Black screen") and len(items) == 1:
            padding.add(items[0])
        if entry.role:
            continue
        key = button_id(entry.text)
        if key.startswith("seg"):
            segments[index] = key[3:]
        elif key:
            aliases[key].add(entry.name)

    choices = defaultdict(set)
    chapter_links = {}
    segment_links = {}
    for page in menus:
        controls = dict(button_images(page, aliases))
        if not controls:
            continue
        # The play-all can insert title cards between features. Individual
        # buttons can each add a common copyright tail. Keep all output cuts intact.
        bodies = {name: replace(playlists[name], items=tuple(
            item for item in playlists[name].items if item not in padding)) for name in controls}
        kinds = compilation_parts((tuple(controls),), bodies)
        project.bonus_kinds.update(kinds)
        for whole, kind in kinds.items():
            if kind != "compilation" or whole not in chapters:
                continue
            chapter = chapters[whole]
            parts = [n for n in controls if kinds.get(n) == "part"]
            # Link a chapter only when its actual program starts inside that
            # chapter. An intro or a slate can precede the first content frame.
            timeline = chapter.timeline
            starts = [span.start for item, span in zip(playlists[whole].items, timeline.items)
                      if item not in padding]
            if len(starts) == len(parts) == _scene_count(chapter) and all(
                    mark <= start < stop for mark, start, stop in
                    zip(timeline.marks, starts, (*timeline.marks[1:], timeline.duration))):
                chapter_links.update(((whole, i), n) for i, n in enumerate(parts, 1))
        for name, refs in controls.items():
            if kinds.get(name) == "compilation":
                # Use the page heading instead of a generic Play All button.
                refs = [key for _, keys in page for key in keys
                        if "header" in key and not {"bg", "background"}.intersection(re.findall("[a-z]+", key))]
            choices[name].update(key for key in refs if key in images)

        for index, key in segments.items():
            targets = aliases.get(key, ())
            if len(targets) != 1:
                continue
            target, = targets
            if target not in bodies:
                continue
            entry = project.resources[index]
            source = playlists[entry.name]
            if source.items == bodies[target].items and source.subpaths == bodies[target].subpaths:
                project.resources[index] = replace(entry, role="Bonus source clip")
                segment_links[entry.name] = target
    tiles = {name: min(keys, key=lambda k: (_tile_rank(k, images, preferred), k))
             for name, keys in choices.items() if keys}
    return tiles, chapter_links, segment_links


def _populate(project, directory, images, groups, menus, features, layouts, chapters, ocr, check, preferred,
              buttons=(), sliders=None, extras=None):
    scenes, captions, labels = defaultdict(list), defaultdict(list), defaultdict(list)
    by_count = defaultdict(list)
    for name in features:
        by_count[_scene_count(chapters[name])].append(name)
    recognize = ocr and ocr.enabled
    # Separate stream controls before considering same-sized chapter lists.
    track_keys = {k for _, options in buttons for k in options}
    sliders = sliders or {}
    for name, layout in layouts.items():
        choices = defaultdict(list)
        for slot, states in track_images(menus, layout):
            available = [k for k in states if k in images]
            if available:
                choices[slot].append(available)
                track_keys.update(available)
        if not recognize:
            continue
        for slot in layout:
            text = sliders.get(slot, "")
            if text and text[0] in images and images[text[0]][1][2] > images[text[0]][1][3]:
                labels[text[0]].append((name, slot, text[1:]))
            elif text:
                project.tracks[name, slot] = TrackName(text, "Menu text table")
            elif slot in choices:
                states = min(choices[slot], key=lambda keys: _tile_rank(keys[0], images, preferred))
                # Text may have much better contrast in the focused state.
                # Only compare layers of the same control with the same bounds.
                size = images[states[0]][1][2:]
                for key in states:
                    if images[key][1][2:] == size:
                        labels[key].append((name, slot, ""))
    if recognize:
        for slot, options in buttons:
            key = min(options, key=lambda k: (_tile_rank(k, images, preferred), k))
            labels[key].append(("", slot, ""))
    bonus = {key: name for name, key in (extras or {}).items() if recognize and key in images}
    chapter_images = {k: tile for k, tile in images.items() if k not in track_keys and k not in bonus}
    for count, names in by_count.items():
        photos, titles = _chapter_tiles(chapter_images, groups, menus, count, preferred)
        if not photos and not titles:
            # Menus may expose a short end stop, or omit a final credits mark.
            stops = [n for n in names if len(chapters[n].timeline.marks) > count
                     or getattr(chapters[n], "blank_end", None)]
            if stops:
                names = stops
                photos, titles = _chapter_tiles(chapter_images, groups, menus, count + 1, preferred)
            elif count > 2 and menus:
                photos, _ = _chapter_tiles(chapter_images, {}, menus, count - 1, preferred)
        for keys, target in ((photos, scenes), (titles if recognize else (), captions)):
            for i, key in enumerate(keys, 1):
                if key in chapter_images:
                    target[key].extend((name, i) for name in names if i <= len(chapters[name].timeline.marks))
    recognized = {}
    tiles = {k: images[k] for k in (*scenes, *captions, *labels, *bonus)}
    for key, image in read_tiles(directory, tiles, check):
        if key in bonus:
            if title := _menu_caption(image, ocr):
                project.playlist_titles[bonus[key]] = title
            continue
        if key in scenes:
            preview = _preview_png(image)
            for name, number in scenes[key]:
                project.scenes.setdefault(name, {})[number] = preview
        if key in captions:
            number = captions[key][0][1]
            if title := _menu_caption(image, ocr, number):
                for name, index in captions[key]:
                    if index == number:
                        project.scene_titles[name, number] = title
        if key not in labels:
            continue
        if all((previous := recognized.get((name, slot))) and previous.accepted(99)
               for name, slot, _ in labels[key]):
            continue
        if label := button_label(image, ocr, "BD-J menu"):
            for name, slot, suffix in labels[key]:
                previous = recognized.get((name, slot))
                if previous and (not previous.uncertain, previous.confidence or 0) >= (
                        not label.uncertain, label.confidence or 0):
                    continue
                recognized[name, slot] = replace(label, text=label.text + suffix) if label.text else label
    for (name, slot), label in recognized.items():
        if not name:
            project.global_tracks[slot] = label
        elif label.text:
            project.tracks[name, slot] = label
        else:
            project.tracks.setdefault((name, slot), label)


def _scene_count(chapter):
    timeline = chapter.timeline
    marks = timeline.marks
    return len(marks) - int(bool(marks) and 0 < timeline.duration - marks[-1] <= 2 * 90000)


def project_artwork(project, folder, files, bindings, playlists, chapters, ocr, check, preferred):
    """Use action tables, XML image maps or compiled rectangles from the disc."""
    if not disc_files.isdir(folder):
        return
    preferred = normalize_track_language(preferred) if preferred else ""
    candidates = [n for n, p in playlists.items() if n in chapters and "Repeated clips" not in p.features
                  and p.duration >= 600 * 45000 and len(chapters[n].timeline.marks) > 1]
    if not candidates and not bindings:
        return
    if candidates:
        _onq_buttons(project, folder, files, ocr, check, preferred)
        _state_buttons(project, folder, files, chapters, ocr, check)
        _chapter_sheets(project, folder, files, candidates, chapters, check)
    atlases = defaultdict(list)
    for path, data in files.items():
        directory = path.partition("/")[0]
        if not directory.isdecimal() or not path.lower().endswith(".xml") or b"composite" not in data.lower():
            continue
        try:
            images, groups = atlas_index(data)
        except (ET.ParseError, ValueError, LookupError):
            continue
        if images:
            atlases[directory].append((_language_rank(path, preferred), images, groups))
    for directory, maps in atlases.items():
        # Localized fragments may repeat stale coordinates from the studio
        # project. Prefer the complete map and fill its gaps from fragments.
        images, groups = {}, {}
        for _, tiles, arrays in sorted(maps, key=lambda m: (len(m[1]), -m[0])):
            images.update(tiles)
            groups.update(arrays)
        features, layouts = bindings.get(directory, (candidates, {}))
        menus, sliders = menu_layouts(folder, images, groups, check)
        bonus, chapter_links, segment_links = _bonus_buttons(
            project, directory, images, menus, playlists, chapters, preferred)
        _populate(project, folder / directory, images, groups.values(), menus, features, layouts, chapters, ocr, check,
                  preferred, sliders=sliders, extras=bonus)
        for key, name in chapter_links.items():
            if name in project.playlist_titles:
                project.scene_titles.setdefault(key, project.playlist_titles[name])
        for key, name in segment_links.items():
            if name in project.playlist_titles:
                project.playlist_titles.setdefault(key, project.playlist_titles[name])
    if not candidates or atlases or project.scenes:
        return
    # Some applications compile all the rectangles directly into class fields.
    sheets = defaultdict(list)
    for entry in jar_entries(folder):
        path = folder / entry
        if not entry.isdecimal() or not disc_files.isdir(path):
            continue
        for filename in disc_files.listdir(path):
            if filename.lower().endswith(".png"):
                sheets[filename.casefold()].append((path, filename))
    if not sheets:
        return
    images, buttons = defaultdict(dict), defaultdict(lambda: defaultdict(set))
    arrays = set()
    extras = {}
    for archive, classes in _archives(folder, check):
        credits, programs = compiled_programs(classes, playlists)
        for name in credits:
            project.resources.append(ResourceTitle(name, name + ".mpls", archive, "Dub credits", caption=""))
        if any(b"descriptive" in raw.lower() for raw in classes):
            project.description_menu = True
        for name, filename, box, slot in compiled_tiles(classes, arrays, programs, extras):
            matches = sheets.get(filename.casefold(), ())
            if len(matches) != 1:
                continue
            directory, filename = matches[0]
            key = name.casefold()
            atlas = images[directory]
            if key not in atlas or _language_rank(filename, preferred) < _language_rank(atlas[key][0], preferred):
                atlas[key] = filename, box
            if slot:
                buttons[directory][slot].add(key)
    for path, atlas in images.items():
        _populate(project, path, atlas, sorted(arrays, key=str), (), candidates, {}, chapters, ocr, check, preferred,
                  buttons[path].items(), extras=extras)
