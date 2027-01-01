"""Follow BD-J menu controls into their packed images without executing Java."""

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import replace
from itertools import groupby, zip_longest
from io import BytesIO
import re
import struct
from statistics import median
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
import zlib

from src.core import disc_files
from src.core.media_language import normalize_track_language
from .auto_selection import compilation_parts
from .bdj_project import scene_key
from .bdj_tracks import (
    _archives, button_id, button_images, button_label, compiled_episode_titles, compiled_menu, compiled_programs,
    compiled_tiles, interactive_pages, menu_layouts, read_tiles, setup_track, track_images,
)
from .catalog import language
from .chapter import PTS_HZ, scene_starts
from .menu_ocr import _preview_png
from .menu_text import menu_vocabulary, numbered_caption
from .project_resources import ResourceTitle, label_role, playback_key, properties, validate_playlist
from .scan_cache import jar_entries
from .track_names import TrackName, commentary


def _panel_buttons(fields, boxes):
    """Map focus-only controls onto lettering printed on a shared menu panel."""
    children = {key[:-9]: [v.strip().lower() for v in value.split(",")] for key, value in fields.items()
                if key.endswith(".children")}
    positions = {}
    for key, value in fields.items():
        if key.endswith(".position"):
            try:
                x, y = map(int, value.split(","))
            except ValueError:
                continue
            positions[key[:-9]] = x, y
    for controls in children.values():
        panels = []
        buttons = {}
        for group in controls:
            if group not in positions:
                continue
            x, y = positions[group]
            image = fields.get(group + ".image", "").split(",")[0].strip()
            if image in boxes and fields.get(group + ".type", "").lower() == "menu":
                panels.append((x, y, boxes[image]))
            for key in children.get(group, [group]):
                icons = fields.get(key + ".image", "").split(",")
                if icons[0] or len(icons) < 2 or icons[1] not in boxes:
                    continue
                dx, dy = positions.get(key, (0, 0)) if key != group else (0, 0)
                buttons[key] = x + dx, y + dy, *boxes[icons[1]][1][2:]
        if not buttons:
            continue
        # A radio glyph is already printed on the panel. Keep it out of track names.
        inset = min(h for _, _, _, h in buttons.values())
        for key, (x, y, w, h) in buttons.items():
            right, bottom = x + w, y + h
            if key + ".videostream" in fields:
                # A video control can draw only a bullet beside a multi-line title.
                right = min((a for a, _, _, _ in buttons.values() if a > x + w), default=None)
                bottom = min([y + 7 * h // 4, *(b for a, b, _, _ in buttons.values() if a == x and b > y)])
            elif w > 2 * inset:
                x += inset
            matches = []
            for left, top, (filename, (sx, sy, width, height)) in panels:
                if not (left <= x + w // 2 < left + width and top <= y + h // 2 < top + height):
                    continue
                x0, y0 = max(left, x), max(top, y)
                x1, y1 = min(left + width, right or left + width), min(top + height, bottom)
                matches.append((filename, (sx + x0 - left, sy + y0 - top, x1 - x0, y1 - y0)))
            if len(matches) == 1:
                yield key, matches[0]


def _state_clips(project, chapters, clips):
    """Associate timed bonus buttons with the same source chapters in a play-all cut."""
    def source(timeline, number):
        span = timeline.chapter_range(number, number + 1)
        return tuple((item.stem, item.stc, begin, end) for item, begin, end in timeline.m2ts_ranges(*span))

    for name, entries in clips.items():
        timeline = chapters[name].timeline
        labels = {}
        for start, end, caption in entries:
            # The menu timecode is frame-based and can exclude a short lead-in.
            # Use the middle of the selection to identify its chapter, never to cut it.
            point = (start + end) * PTS_HZ // 2
            number = bisect_right(timeline.marks, point)
            if not number or point >= timeline.duration or number in labels:
                continue
            labels[number] = caption
            project.scene_titles[name, number] = caption
        if len(labels) < 2:
            continue
        # A playback menu may insert the same pause between clips. Only mark
        # it redundant if the play-all chapters cover every other source window.
        ordered = sorted(labels)
        windows = [source(timeline, n) for n in ordered]
        gaps = {source(timeline, n) for n in range(1, len(scene_starts(chapters[name])) + 1) if n not in labels}
        for other in project.playlist_titles.keys() & chapters.keys():
            target = chapters[other].timeline
            if len(labels) != len(scene_starts(chapters[other])) or target.duration >= timeline.duration:
                continue
            numbers = range(1, len(labels) + 1)
            if windows != [source(target, n) for n in numbers]:
                continue
            if len(gaps) == 1:
                project.bonus_kinds[name] = "compilation"
            for n, original in zip(numbers, ordered):
                project.scene_titles[other, n] = labels[original]


def _state_episodes(project, chapters, buttons, titles):
    """Match printed episode counters to an ordered set of verified playback buttons."""
    if project.episodes or project.movies or len(buttons) < 2:
        return
    indices, order = zip(*sorted(buttons))
    if (len(set(order)) != len(order) or len(order) != len(project.episode_states)
            or any(b != a + 1 for a, b in zip(indices, indices[1:]))):
        return
    captions = {}
    numbers = {}
    for name in order:
        title = titles.get(name)
        if not title or not title.accepted(92):
            return
        match = re.fullmatch(r"(\d{1,4})\s+(.+)", title.text)
        if not match or not int(match[1]):
            return
        numbers[name] = int(match[1])
        captions[name] = replace(title, text=match[2])
    # A second page can offer the same episodes in a different presentation.
    # Require both the printed sequence and all chapter clocks to repeat.
    count = len(set(numbers.values()))
    if count < 2 or len(order) % count:
        return
    for i, name in enumerate(order):
        original = order[i % count]
        if numbers[name] != numbers[order[0]] + i % count:
            return
        if i >= count:
            chapter, first = chapters[name], chapters[original]
            if (chapter.timeline.duration != first.timeline.duration or len(scene_starts(first)) < 3
                    or scene_starts(chapter) != scene_starts(first)):
                return
    project.episodes = order[:count]
    project.printed_episodes.update(numbers)
    project.playlist_titles.update(captions)


def _without_play_icon(image):
    """Exclude a detached ring enclosing a right-pointing triangle from bonus OCR."""
    import cv2
    import numpy as np

    gray = np.asarray(image.convert("L"))
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    if ink[0, 0]:
        ink = cv2.bitwise_not(ink)
    columns = np.flatnonzero(ink.any(axis=0))
    gaps = np.flatnonzero(np.diff(columns) > 1)
    if not len(gaps):
        return image
    right = int(columns[gaps[0]]) + 1
    text = int(columns[gaps[0] + 1])
    width = right - int(columns[0])
    if width < 10 or text - right < 3 or image.width - text < width:
        return image
    contours, tree = cv2.findContours(ink[:, :right], cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    if len(contours) != 3 or tuple(tree[0, :, 3]) != (-1, 0, 1):
        return image
    height = cv2.boundingRect(contours[0])[3]
    triangle = cv2.approxPolyDP(contours[2], .06 * cv2.arcLength(contours[2], True), True)
    if not .9 * height <= width <= 1.1 * height or len(triangle) != 3:
        return image
    a, b, tip = sorted((int(x), int(y)) for x, y in triangle[:, 0])
    if b[0] - a[0] > width / 8 or not min(a[1], b[1]) < tip[1] < max(a[1], b[1]):
        return image
    return image.crop((max(right, text - 4), 0, image.width, image.height))


def _episode_badges(images, titles, ocr):
    """Retry a missed counter only inside the common box of other numbered buttons."""
    if all(t.text[:1].isdecimal() for t in titles.values()):
        return
    boxes = defaultdict(list)
    for image in images.values():
        lines = ocr.read(image)
        for line in lines:
            if (line.text.isdecimal() and line.score >= .92 and len(lines) > 1
                    and all(line.right < other.left for other in lines if other is not line)):
                boxes[image.height].append(line)
    for name, image in images.items():
        title = titles.get(name)
        peers = boxes[image.height]
        if not title or title.text[:1].isdecimal() or len({b.text for b in peers}) < 2:
            continue
        left, top = max(b.left for b in peers), max(b.top for b in peers)
        right, bottom = min(b.right for b in peers), min(b.bottom for b in peers)
        if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
            continue
        digits = ocr.read(image.crop((left, top, right, bottom)), single_line=True)
        if len(digits) == 1 and digits[0].text.isdecimal() and digits[0].score >= .92:
            titles[name] = replace(title, text=digits[0].text + " " + title.text,
                                   confidence=min(title.confidence, round(digits[0].score * 100, 2)))


def _state_buttons(project, folder, files, playlists, chapters, ocr, check, preferred):
    """Read the actual selection commands and inclusive atlas coordinates."""
    states = defaultdict(set)
    for entry in project.resources:
        if entry.role == "Main feature" and not entry.reason:
            states[entry.text.casefold()].add(entry.name)
    mains = set().union(*states.values())
    name = next(iter(mains)) if len(mains) == 1 else ""
    if not mains and not (ocr and ocr.enabled and (project.episode_states or project.bonus_states)):
        return

    def scene_target(names):
        if len(names) == 1:
            return next(iter(names))
        # One playback state may name several copies with different audio.
        # Resolve only the artwork, leaving stream choices tied to their own MPLS.
        if not names or not all(n in playlists and n in chapters for n in names):
            return ""
        keys = {scene_key(playlists[n], chapters[n]) for n in names}
        if len(keys) == 1 and None not in keys:
            return min(names)
        return ""

    scene_states = {state: scene_target(names) for state, names in states.items()}
    shared = scene_target(mains)
    # SceneSelectionButtonHelper counts every mark, including link marks.
    # Require the same index mapping on all copies before sharing its artwork.
    marks = chapters[shared].mark_chapters if shared in chapters else ()
    if marks and any(chapters[n].mark_chapters != marks for n in mains):
        marks = ()
    sheets = []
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
        rank = min((_language_rank(file, preferred) for file in {b[0] for b in boxes.values()}), default=3)
        sheets.append((rank, directory, boxes))
    for _, directory, boxes in sorted(sheets):
        tiles = {}
        episodes = set()
        bonus = defaultdict(set)
        for path, raw in files.items():
            if not (path.startswith(directory + "/") and path.endswith(".prop")):
                continue
            fields = properties(raw)
            panels = dict(_panel_buttons(fields, boxes))
            for field, value in fields.items():
                control, _, prop = field.rpartition(".")
                if prop not in ("onenterpressed", "class", "audiostream", "subtitlestream", "videostream"):
                    continue
                image = fields.get(control + ".images", fields.get(control + ".image", "")).split(",")[0].strip()
                tile = boxes.get(image) or panels.get(control)
                if not tile:
                    continue
                command, _, args = value.partition(",")
                action = command.split(".")[-1].lower()
                ordinal = args.split(",")[0].strip()
                if prop == "onenterpressed" and action == "playec" and ocr and ocr.enabled:
                    # Only the activation command supplies a playlist. Focus
                    # commands can point at a different preview or frame.
                    number = args.partition(",")[2].strip()
                    target = number.zfill(5)
                    state = project.bonus_states.get(ordinal.casefold())
                    if (number.isdecimal() and len(number) <= 5 and target in chapters and target != name
                            and state in ({"ecstate"}, {"stillgallerystate"})):
                        bonus[target].add(tile)
                        if state == {"stillgallerystate"}:
                            project.bonus_kinds.setdefault(target, "gallery")
                    continue
                if action == "jumpchapter" and ordinal.isdecimal() and len(ordinal) <= 5:
                    # Alternate cuts can reuse chapter numbers and have
                    # separate thumbnails. Follow the button's playback state.
                    state = args.partition(",")[2].strip().casefold()
                    target = scene_states.get(state) if state else shared
                    if target in chapters and 0 < int(ordinal) <= len(chapters[target].timeline.marks):
                        tiles[target, int(ordinal)] = tile
                    continue
                if action == "sceneselectionbuttonhelper":
                    if (ordinal.isdecimal() and len(ordinal) <= 5 and 0 < int(ordinal) <= len(marks)
                            and (index := marks[int(ordinal) - 1]) is not None):
                        tiles[shared, index + 1] = tile
                    continue
                if name not in chapters:
                    # Each episode button names the MPLS and invokes a playback
                    # state. Both must identify the same playlist on this disc.
                    if prop != "onenterpressed" or fields.get(control + ".type") != "EpisodeButton":
                        continue
                    number = fields.get(control + ".playlistnumber", "")
                    target = number.zfill(5)
                    index = fields.get(control + ".episodestringname", "")
                    if (number.isdecimal() and target in chapters and index.isdecimal() and len(index) <= 5
                            and project.episode_states.get(ordinal.casefold()) == {target}):
                        episodes.add((int(index), target))
                        tiles[target, 0, 0] = tile
                    continue
                if prop == "videostream":
                    helper = fields.get(control + ".class", "").split(",")[0].split(".")[-1]
                    # Title jumps and on/off toggles use the same field with different semantics.
                    if helper.lower() != "specialfeatureclipbuttonhelper" or not ocr or not ocr.enabled:
                        continue
                    playlist, *times = command.split("-")
                    target = playlist.strip().zfill(5)
                    if target not in chapters or target == name:
                        continue
                    if times:
                        try:
                            start, end = (sum(int(v) * scale for v, scale in zip(t.split(":"), (3600, 60, 1)))
                                          for t in times)
                        except ValueError:
                            continue
                        tiles[target, start, end] = tile
                    else:
                        tiles[target, 0, 0] = tile
                    continue
                if prop in ("audiostream", "subtitlestream"):
                    action = "selectaudio" if prop == "audiostream" else "selectsubtitle"
                    ordinal = command.strip()
                if not ordinal.isdecimal() or len(ordinal) > 5 or not int(ordinal):
                    continue
                if action in ("selectaudio", "selectsubtitle") and ocr and ocr.enabled:
                    slot = ("A" if action == "selectaudio" else "PG") + ordinal
                    tiles[slot] = tile
        for target, choices in bonus.items():
            if len(choices) == 1:
                tiles[target, 0, 0] = next(iter(choices))
        clips = defaultdict(list)
        titles = {}
        badges = {}
        loaded = False
        for key, image in read_tiles(folder / directory, tiles, check, project.backups):
            loaded = True
            if isinstance(key, tuple) and len(key) == 2:
                target, number = key
                project.scenes.setdefault(target, {})[number] = _preview_png(image)
            elif isinstance(key, tuple):
                target, start, end = key
                if episodes:
                    badges[target] = image
                if target in bonus:
                    image = _without_play_icon(image)
                if caption := _menu_caption(image, ocr):
                    if end:
                        clips[target].append((start, end, caption))
                    else:
                        titles[target] = caption
            elif label := button_label(image, ocr, "BD-J menu"):
                project.add_track(name, key, label)
        if loaded:
            if episodes:
                _episode_badges(badges, titles, ocr)
                _state_episodes(project, chapters, episodes, titles)
            else:
                project.playlist_titles.update(titles)
                _state_clips(project, chapters, clips)
            break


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


def _chapter_sheets(project, folder, files, candidates, chapters, check, documents):
    # Link source and action across pages. A chapter list may span multiple
    # images and a pop-up may use a second set of smaller thumbnails.
    commands = defaultdict(set)
    for path, raw in files.items():
        if path.lower().endswith(".properties") and b"activate" in raw.lower():
            for source, numbers in _chapter_buttons(raw).items():
                commands[source].update(numbers)
    # A dynamic scene menu indexes one texture array instead of giving each
    # chapter its own command. The rectangle file can be in any packing order.
    arrays = defaultdict(lambda: defaultdict(set))
    for path, root in documents.items():
        for texture in root.iter("texture"):
            if not any(word in texture.get("id", "").casefold() for word in ("preview", "scene", "chapter")):
                continue
            for number, item in enumerate(texture.findall("array/texture"), 1):
                ref = (item.findtext("ref") or "").strip().casefold().removesuffix(".png")
                if ref:
                    arrays[path.rpartition("/")[0]][ref].add(number)
    if not commands and not arrays:
        return
    pages = defaultdict(dict)
    for path, raw in files.items():
        directory, _, leaf = path.rpartition("/")
        if not directory.partition("/")[0].isdecimal() or not leaf.lower().endswith(".txt"):
            continue
        buttons = arrays.get(directory) or commands
        for part in raw.decode("utf-8-sig", "replace").replace(";", "\n").splitlines():
            fields = part.strip().rsplit(",", 4)
            if len(fields) != 5:
                continue
            image = fields[0].casefold().removesuffix(".png")
            source = image if image in buttons else re.split(r"[._ -][^._ -]+$", image, 1)[0]
            if not source or len(buttons.get(source, ())) != 1:
                continue
            try:
                box = tuple(map(int, fields[1:]))
            except ValueError:
                continue
            number = next(iter(buttons[source]))
            normal = image == source or image[len(source) + 1:] in ("n", "normal")
            score = normal, box[2] * box[3]
            if number not in pages[directory] or score > pages[directory][number][0]:
                pages[directory][number] = score, (leaf[:-4] + ".png", box)
    for directory, entries in pages.items():
        start = int(0 in entries)
        targets = [n for n in candidates if len(scene_starts(chapters[n])) == max(entries) + start]
        if len(targets) == 1:
            tiles = {i + start: entries[i][1] for i in sorted(entries)}
            for number, image in read_tiles(folder / directory, tiles, check, project.backups):
                project.scenes.setdefault(targets[0], {})[number] = _preview_png(image)


def _episode_rows(sheet, count, ocr):
    """Match three button states across every row of a transparent title sheet."""
    import numpy as np
    from PIL import Image

    if (sheet.format != "PNG" or sheet.width % 3 or sheet.height % count
            or not 32 <= sheet.height // count <= 256 or not 300 <= sheet.width // 3 <= 1920
            or sheet.width * sheet.height > 4096 * 4096):
        return
    alpha = sheet.convert("RGBA").getchannel("A")
    # Ignore faint reflections below the baseline and the glow on focused text.
    states = np.split(np.asarray(alpha) >= 165, 3, axis=1)
    normal = states[0]
    if not .005 <= normal.mean() <= .35 or any(
            (normal & state).sum() < .6 * (normal | state).sum() for state in states[1:]):
        return
    height = sheet.height // count
    width = sheet.width // 3
    rows = []
    for y in range(0, sheet.height, height):
        ys, xs = np.nonzero(normal[y:y + height])
        if not len(xs) or ys.min() == 0 or ys.max() == height - 1 or np.ptp(xs) < 2 * (ys.max() - ys.min()):
            return
        box = (max(0, int(xs.min()) - 8), y + max(0, int(ys.min()) - 4),
               min(width, int(xs.max()) + 9), y + min(height, int(ys.max()) + 5))
        image = alpha.crop(box).convert("RGB")
        words = ocr.read(image, single_line=True)
        if len(words) != 1 or words[0].score < .92:
            return
        line, = words
        parsed = numbered_caption(line.text)
        if not parsed or not parsed[2] or rows and parsed[0] != rows[-1][0] + 1:
            return
        rows.append((parsed[0], TrackName(line.text, "BD-J menu", round(line.score * 100, 2), _preview_png(image))))
    return [title for _, title in rows]


def packed_episode_titles(project, folder, objects, chapters, ocr, check):
    """Only one chapter-aligned program may correspond to the numbered rows in a BD-J archive."""
    if not ocr or not ocr.enabled or not objects or project.episodes or project.movies or project.scene_titles:
        return
    from PIL import Image
    from .episodes import structural_starts

    programs = {name: starts for name, chapter in chapters.items()
                if len(chapter.timeline.items) >= 3 and len(starts := structural_starts(chapter.timeline)) >= 3}
    if len(programs) != 1:
        return
    name, starts = next(iter(programs.items()))
    archives = {ref + ".jar" for obj in objects if not obj.playlists or name in obj.playlists
                for kind, ref, _ in obj.cache if kind == 1}
    remaining = 16 * 1024 * 1024
    match = None
    for leaf in jar_entries(folder):
        if leaf not in archives or not re.fullmatch(r"[0-9]{5}[.]jar", leaf):
            continue
        path = folder / leaf
        try:
            if disc_files.getsize(path) > 32 * 1024 * 1024:
                continue
            with disc_files.open_binary(path) as stream, ZipFile(stream) as jar:
                for entry in jar.infolist():
                    if (entry.flag_bits & 1 or not entry.filename.lower().endswith(".png")
                            or not 0 < entry.file_size <= min(remaining, 4 * 1024 * 1024)):
                        continue
                    if check:
                        check()
                    remaining -= entry.file_size
                    with Image.open(BytesIO(jar.read(entry))) as sheet:
                        if rows := _episode_rows(sheet, len(starts), ocr):
                            if match is not None and rows != match:
                                return
                            match = rows
        except (OSError, ValueError, EOFError, BadZipFile, NotImplementedError, zlib.error, Image.DecompressionBombError):
            continue
    if match:
        for index, title in zip(starts, match):
            project.scene_titles[name, index] = title


def _mapped_tiles(data):
    """Read a sheet table followed by six-line image, sheet and rectangle records."""
    lines = data.decode("utf-8-sig", "replace").splitlines()
    if not lines or not lines[0].isascii() or not lines[0].isdecimal() or len(lines[0]) > 3:
        return
    count = int(lines[0])
    if not 0 < count <= 64 or len(lines) < count + 2:
        return
    sheets = lines[1:count + 1]
    records = lines[count + 2:]
    if len(records) % 6 or lines[count + 1] != str(len(records) // 6):
        return
    groups = defaultdict(dict)
    for i in range(0, len(records), 6):
        leaf = records[i].rsplit("/", 1)[-1]
        match = re.fullmatch(r"([^0-9]{0,40})([0-9]{1,3})_normal[.]png", leaf, re.I)
        if not match:
            continue
        try:
            sheet, x, y, w, h = map(int, records[i + 1:i + 6])
        except ValueError:
            return
        if not 0 <= sheet < count or h < 60 or not h <= w <= 3 * h:
            continue
        tiles = groups[match[1]]
        number = int(match[2])
        if number in tiles:
            return
        tiles[number] = sheets[sheet], (x, y, w, h)
    for tiles in groups.values():
        if len(tiles) >= 5 and sorted(tiles) == list(range(1, len(tiles) + 1)):
            yield tiles


def _mapped_programs(order, count, playlists):
    """Confirm a row of individual titles against the cut with shared credits removed."""
    if len(order) <= count or len(set(order[:count + 1])) != count + 1:
        return
    if not all(name in playlists and playlists[name].items for name in order[:count + 1]):
        return
    parts = [playlists[name].items for name in order[:count]]
    whole = playlists[order[count]].items
    # The premiere can have a separate opening. Every later episode
    # shares one opening, retained only once in the continuous cut.
    def span(item):
        return item.clip, item.stc, item.start, item.end

    opening = parts[1][0]
    if (not 30 * 45000 <= opening.end - opening.start <= 120 * 45000
            or any(span(items[0]) != span(opening) for items in parts[1:])
            or len(parts[0]) != 2 or any(len(items) != 3 for items in parts[1:-1])
            or len(parts[-1]) < 2):
        return
    bodies = [parts[0][0], *(items[1] for items in parts[1:])]
    if (len({item.clip for item in bodies}) != count or min(i.end - i.start for i in bodies) < 300 * 45000
            or any(not 0 < items[-1].end - items[-1].start <= 120 * 45000 for items in parts[:-1])):
        return
    joined = [bodies[0], opening, *bodies[1:], *parts[-1][2:]]
    if list(map(span, whole)) == list(map(span, joined)):
        return order[:count]


def mapped_scenes(project, folder, files, objects, playlists, chapters, check):
    """Bind numbered menu thumbnails only to an unambiguous BD-J playback table."""
    for path, data in files.items():
        directory, _, leaf = path.partition("/")
        if not directory.isdecimal() or leaf.lower() != "map.txt":
            continue
        orders = {obj.playlists for obj in objects if obj.identifier == directory and obj.playlists}
        if len(orders) != 1:
            continue
        order, = orders
        groups = list(_mapped_tiles(data))
        if not groups or len({len(tiles) for tiles in groups}) != 1:
            continue
        count = len(groups[0])
        targets = [n for n in order if n in chapters and chapters[n].timeline.duration >= 600 * PTS_HZ
                   and len(scene_starts(chapters[n])) == count]
        episodes = _mapped_programs(order, count, playlists) if len(groups) == 2 else ()
        if not episodes and len(targets) != 1:
            continue
        tiles = {(i, j): tile for i, group in enumerate(groups) for j, tile in group.items()}
        images = {key: _preview_png(image) for key, image in read_tiles(folder / directory, tiles, check, project.backups)}
        if (len(images) != len(tiles) or len(set(images.values())) != count
                or any(images[i, j] != images[0, j] for i, j in images)):
            continue
        pictures = {j: images[0, j] for j in range(1, count + 1)}
        if len(targets) == 1 and not episodes:
            project.scenes.setdefault(targets[0], pictures)
        elif episodes and not (targets or project.episodes or project.movies or project.branches):
            project.episodes = episodes
            for number, name in enumerate(episodes, 1):
                project.printed_episodes[name] = number
                project.scenes.setdefault(name, {1: pictures[number]})
                project.playlist_titles.setdefault(name, TrackName("", "BD-J menu", preview=pictures[number]))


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
    # A sheet name can start with an uppercase language code joined to a CamelCase basename.
    name = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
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
            entries = list(run)
            if len(entries) == count:
                # A language selector can have exactly as many options as
                # the film has chapters. Its controls are keyed by locale.
                languages = {language(key) for key, _ in entries}
                if len(languages) > 1 and languages <= menu_vocabulary().get("track_languages", {}).keys():
                    continue
                for column in zip(*(refs for _, refs in entries)):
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


def _onq_scenes(project, folder, images, tables, check):
    # A single resource array can serve several editions with identical
    # chapter starts. Equal counts alone cannot resolve different cuts.
    by_count = defaultdict(dict)
    for name, starts in tables.items():
        by_count[len(starts)][name] = starts
    for count, titles in by_count.items():
        if count < 4 or len(set(titles.values())) != 1 or all(n in project.scenes for n in titles):
            continue
        choices = [(directory, rows) for directory, entries in images.items()
                   for rows in _numbered(entries.items(), count) if len(set(rows)) == count
                   and all(box is None or box[2] > box[3] >= 60 for _, box in rows)]
        if len(choices) != 1:
            continue
        directory, rows = choices[0]
        photos = {}
        sizes = []
        for number, image in read_tiles(folder / directory, dict(enumerate(rows, 1)), check, project.backups):
            if image.width <= image.height or image.height < 60:
                break
            sizes.append(image.size)
            photos[number] = _preview_png(image)
        if len(photos) == count and all(max(axis) <= min(axis) * 1.25 for axis in zip(*sizes)):
            for name in titles:
                project.scenes.setdefault(name, photos.copy())


def _onq_buttons(project, folder, files, scene_tables, ocr, check, preferred):
    """Match localized OnQ resource rectangles to the verified playlist table."""
    recognize = project.episodes and ocr and ocr.enabled
    if not recognize and not scene_tables:
        return
    # QCDF can store the last picture separately when it does not fit on a sheet.
    pattern = (rb"(?:\x10\0\0(.{24})|\x02\0\0)(img[^\0]{1,160})\0"
               rb"file:///vfs/BDMV/JAR/([0-9]{5})/([^/\0]{1,160}\.png)\0")
    for path in sorted(files, key=lambda p: _language_rank(p, preferred)):
        if not path.lower().endswith(".qcd") or not files[path].startswith(b"QCDF"):
            continue
        tiles = defaultdict(dict)
        episodes = defaultdict(dict)
        images = defaultdict(dict)
        tables = scene_tables.get(path.partition("/")[0].removesuffix(".jar"))
        for record in re.finditer(pattern, files[path], re.I | re.S):
            key = record[2][3:].decode("ascii", "ignore").lower()
            directory = record[3].decode("ascii")
            box = struct.unpack_from(">4I", record[1]) if record[1] else None
            tile = record[4].decode("utf-8", "replace"), box
            if tables or directory in scene_tables:
                images[directory][key] = tile
            if not recognize or box is None:
                continue
            parts = re.findall("[a-z]+|[0-9]+", key)
            if not {"nor", "normal"}.intersection(parts):
                continue
            for key, index in zip(parts, parts[1:]):
                if key in ("aud", "audio", "sub", "subs", "subtitle") and index.isdecimal():
                    slot = ("A" if key.startswith("a") else "PG") + str(int(index))
                    tiles[directory][slot] = tile
            if parts[0] in ("ep", "episode"):
                numbers = [int(s) for s in parts if s.isdecimal()]
                if numbers:
                    episodes[directory, tuple(numbers[:-1])][numbers[-1]] = tile
            elif parts[0] == "sf":
                tiles[directory][tuple(parts)] = tile
        # A shared resource archive can point at a localized directory
        # with its own verified playlist descriptor.
        if not tables and len(images) == 1:
            tables = scene_tables[next(iter(images))]
        if tables and images:
            _onq_scenes(project, folder, images, tables, check)
        if not recognize:
            continue
        # The image map may cover a whole season. Match the feature numbers
        # verified against this volume, including a disc that starts after 1.
        bindings = dict(zip(project.episode_numbers, project.episodes))
        choices = [(d, pages) for (d, _), pages in episodes.items() if pages.keys() == bindings.keys()]
        # A map can use the season's numbers while the playlist table starts
        # over on each volume. Keep the offset provisional until OCR confirms it.
        shift = 0
        if not choices and len(episodes) == 1:
            (directory, _), pages = next(iter(episodes.items()))
            shift = min(pages) - min(bindings)
            if {k + shift for k in bindings} == pages.keys():
                choices = [(directory, {k: pages[k + shift] for k in bindings})]
        if len(choices) == 1:
            directory, pages = choices[0]
            tiles[directory].update(pages)
        captions, extras = {}, []
        for directory, entries in tiles.items():
            for key, image in read_tiles(folder / directory, entries, check, project.backups):
                if isinstance(key, tuple):
                    if title := _menu_caption(image, ocr):
                        extras.append(title)
                elif isinstance(key, int):
                    if title := _menu_caption(image, ocr):
                        captions[key] = title
                elif label := button_label(image, ocr, "BD-J menu"):
                    for name in project.episodes:
                        project.add_track(name, key, label)
        # Some menus restart their button numbers on every disc while the
        # artwork prints season-wide numbers. Require consistent offsets.
        printed = {k: m for k, t in captions.items()
                   if (m := re.match(r"^(\d{1,4})(?:[.,、):：-]\s*|\s+|(?=[^\W\d_]))(.+)", t.text))}
        offsets = {int(m[1]) - k for k, m in printed.items()}
        # A disc-local button index is not an episode number. A consistent
        # offset across independent labels can recover a missed counter.
        if (len(offsets) == 1 and sum(captions[k].accepted(92) for k in printed) >= 2
                and max(bindings) - min(bindings) + 1 == len(bindings)):
            offset = next(iter(offsets))
            if min(bindings) + offset > 0 and (not shift or offset == shift):
                project.printed_episodes = {name: k + offset for k, name in bindings.items()}
        if shift and not project.printed_episodes:
            captions.clear()
        for key, title in captions.items():
            m = printed.get(key)
            if m and (int(m[1]) == key or len(offsets) == 1 and len(printed) > 1):
                title = replace(title, text=m[2].strip())
            project.playlist_titles[bindings[key]] = title
        project.match_bonus_buttons(extras)
        if tiles:
            return


def _episode_buttons(project, controls, playlists, chapters, numbered):
    """Recognize a numbered episode page whose first button plays the default feature."""
    if project.episodes or project.movies or len(controls) < 2:
        return
    order = tuple(controls)
    # Button numbers can span the season while resource IDs restart on
    # every disc. Use one numbering scheme for the entire page.
    buttons = [{value[0] for key in keys if (value := numbered_caption(key))}
               for keys in controls.values()]
    fallback = not any(buttons)
    numbers = []
    clips = set()
    for name, ids in zip(order, buttons):
        playlist = playlists[name]
        if (name not in chapters or len(scene_starts(chapters[name])) < 3
                or playlist.duration < 600 * 45000 or clips & playlist.clips):
            return
        # A feature-length episode needs an independently numbered source
        # with the same playback windows, stream table and scene boundaries.
        if fallback or playlist.duration > 3600 * 45000:
            key = playlist.items, playlist.subpaths, scene_starts(chapters[name])
            sources = {n for other, n in numbered.get(key, ()) if other != name}
            if len(sources) != 1:
                return
            if fallback:
                ids = sources
        if len(ids) != 1:
            return
        clips.update(playlist.clips)
        numbers.append(ids.pop())
    if any(b != a + 1 for a, b in zip(numbers, numbers[1:])):
        return
    features = {name for name, tag in project.branches if not tag and name in playlists}
    if len(features) == 1 and playlists[features.pop()].items == playlists[order[0]].items:
        project.episodes = order
        project.episode_numbers = tuple(numbers)
        project.printed_episodes = dict(zip(order, numbers))


def _bonus_group(names, playlists):
    """Match individual buttons that share the same short intro or outro with Play All."""
    names = tuple(names)
    kinds = compilation_parts((names,), playlists)
    if kinds or len(names) < 3 or any(len(playlists[n].items) < 2 for n in names):
        return kinds, set()
    # The same clip must play once at the same end of every program.
    # Require a full match of the remaining programs, in order, with their tracks.
    edges = set()
    for pos in (0, -1):
        item = playlists[names[0]].items[pos]
        if item.still or item.angles or not 0 < item.end - item.start <= 10 * 45000:
            continue
        key = playback_key(item)
        if all(playback_key(playlists[n].items[pos]) == key
               and sum(it.clip == item.clip for it in playlists[n].items) == 1 for n in names):
            edges.add(key)
    if not edges:
        return {}, set()
    bodies = {n: replace(playlists[n], items=tuple(
        i for i in playlists[n].items if playback_key(i) not in edges)) for n in names}
    kinds = compilation_parts((names,), bodies)
    return kinds, edges if kinds else set()


def _bonus_buttons(project, directory, images, menus, playlists, chapters, preferred):
    """Link menu controls to verified project IDs and compare their actual playback windows."""
    aliases = defaultdict(set)
    padding = set()
    galleries = defaultdict(set)
    candidates = {}
    numbered = defaultdict(set)
    for index, entry in enumerate(project.resources):
        if (entry.reason not in ("", "Duration mismatch") or entry.name not in playlists
                or entry.source.partition("/")[0] != directory):
            continue
        playlist = playlists[entry.name]
        items = playlist.items
        if entry.name in chapters and (number := numbered_caption(entry.text)):
            numbered[items, playlist.subpaths, scene_starts(chapters[entry.name])].add((entry.name, number[0]))
        if entry.role == "Image gallery" and not entry.reason and entry.name in chapters:
            group = button_id(entry.text.rpartition("_")[0])
            if group:
                galleries[group].add(entry.name)
        if entry.role in ("Bonus title card", "Copyright notice", "Black screen") and len(items) == 1:
            padding.add(playback_key(items[0]))
        if entry.role:
            continue
        key = button_id(entry.text)
        if key:
            # A stale duration does not invalidate a unique button ID. Never
            # suppress such a playlist as an unlisted source on this evidence.
            if not entry.reason:
                candidates[index] = entry.name
            if not key.startswith("seg"):
                aliases[key].add(entry.name)

    def body(name):
        playlist = playlists[name]
        return tuple(key for item in playlist.items if (key := playback_key(item)) not in padding), playlist.subpaths

    choices = defaultdict(set)
    chapter_links = {}
    segment_links = {}
    owners = defaultdict(set)
    # The parent button names the gallery. Its children select manual or
    # timed advance and must represent the same number of pictures.
    for group, names in galleries.items():
        if len(names) != 2 or len({"Still" in playlists[n].features for n in names}) != 2:
            continue
        timed, manual = sorted(names, key=lambda n: "Still" in playlists[n].features)
        if len(scene_starts(chapters[timed])) == len(scene_starts(chapters[manual])) > 1:
            aliases[group].add(timed)
            segment_links[manual] = timed
            for name in (timed, manual):
                project.bonus_kinds.setdefault(name, "gallery")
    for page in menus:
        controls = dict(button_images(page, aliases))
        if not controls:
            continue
        _episode_buttons(project, controls, playlists, chapters, numbered)
        # The play-all can insert title cards between features. Individual
        # buttons can each add a common copyright tail. Keep all output cuts intact.
        bodies = {name: replace(playlists[name], items=tuple(
            item for item in playlists[name].items if playback_key(item) not in padding)) for name in controls}
        kinds, edges = _bonus_group(controls, bodies)
        project.bonus_kinds.update(kinds)
        for whole, kind in kinds.items():
            if kind != "compilation" or whole not in chapters:
                continue
            chapter = chapters[whole]
            parts = [n for n in controls if kinds.get(n) == "part"]
            # Link a chapter only when its actual program starts inside that
            # chapter. An intro or a slate can precede the first content frame.
            timeline = chapter.timeline
            excluded = padding | edges
            starts = [span.start for item, span in zip(playlists[whole].items, timeline.items)
                      if playback_key(item) not in excluded]
            if len(starts) == len(parts) == len(scene_starts(chapter)) and all(
                    mark <= start < stop for mark, start, stop in
                    zip(timeline.marks, starts, (*timeline.marks[1:], timeline.duration))):
                chapter_links.update(((whole, i), n) for i, n in enumerate(parts, 1))
        for name, refs in controls.items():
            if kinds.get(name) == "compilation":
                # Use the page heading instead of a generic Play All button.
                refs = [key for _, keys in page for key in keys if key in images
                        and "header" in key and not {"bg", "background"}.intersection(re.findall("[a-z]+", key))] or refs
            elif bodies[name].items:
                keys, subpaths = body(name)
                owners[keys, subpaths].add(name)
                if edges:
                    owners[tuple(key for key in keys if key not in edges), subpaths].add(name)
            keys = tuple(dict.fromkeys(k for k in refs if k in images))
            if len(keys) > 1:
                # Distinguish repeated layers within the same widget states from
                # alternative normal/focused artwork.
                if not any(tuple(k for k in state if k in keys)[:2 * len(keys)] == keys * 2 for _, state in page):
                    keys = keys[:1]
            if keys:
                choices[name].add(keys)

    # Both a bare segment and a continuous-play variant may serve the same
    # button. Never suppress a second menu choice or a cut with distinct tracks.
    for index, name in candidates.items():
        if name in choices:
            continue
        targets = owners.get(body(name), ())
        if len(targets) == 1:
            project.resources[index] = replace(project.resources[index], role="Bonus source clip")
            segment_links[name], = targets
    tiles = {name: min(options, key=lambda keys: (_tile_rank(keys[0], images, preferred), keys))
             for name, options in choices.items()}
    return tiles, chapter_links, segment_links


def _text_extras(project, directory, pages, playlists, chapters, chapter_links):
    """Bind printed text by the widget's project ID, independently of the authored timing."""
    if not pages:
        return {}
    actions = defaultdict(set)
    for entry in project.resources:
        if (entry.source.partition("/")[0] == directory and entry.name in playlists
                and entry.role in ("", "Image gallery") and entry.text):
            # A re-authored stream can change duration or add credits to
            # Play All. Keep those findings, but the button still names the MPLS.
            actions[entry.text].add(entry.name)
    titles = defaultdict(set)
    targets = {key: next(iter(names)) for key, names in actions.items() if len(names) == 1}
    vocabulary = menu_vocabulary()
    featurettes = vocabulary.get("bonus_categories", {}).get("featurette")
    for page in pages:
        controls = [(targets[key], text) for key, text in page if key in targets]
        if not controls:
            continue
        headers = {text for key, text in page if key not in actions}
        heading = headers.pop() if len(headers) == 1 else ""
        behind_scenes = featurettes and re.search(featurettes, heading, re.I)
        for name, text in controls:
            if "".join(text.upper().split()) not in vocabulary.get("play_all", ()):
                titles[name].add(text)
                if behind_scenes:
                    project.bonus_kinds.setdefault(name, "featurette")
                continue
            if heading:
                titles[name].add(f"{heading} - {text}")
            if name not in chapters or len(controls) < 3:
                continue
            # A play-all with its own closing credits is not redundant.
            # Name each matching chapter without discarding unmatched content.
            group = tuple(n for n, _ in controls)
            kinds, _ = _bonus_group(group, playlists)
            project.bonus_kinds.update(kinds)
            parts = {playlists[n].items[0]: n for n in group if n != name and len(playlists[n].items) == 1}
            if len(parts) != len(group) - 1:
                continue
            timeline = chapters[name].timeline
            numbers = {tick: i for i, tick in enumerate(timeline.marks, 1)}
            for item, span in zip(playlists[name].items, timeline.items):
                if item in parts and span.start in numbers:
                    chapter_links[name, numbers[span.start]] = parts[item]
    return {name: next(iter(values)) for name, values in titles.items() if len(values) == 1}


def _bonus_caption(parts, ocr):
    """Keep consecutive text layers of a button together in the original drawing order."""
    from PIL import Image, ImageOps

    if len(parts) == 1:
        image, = parts
        title = _menu_caption(image, ocr)
        if (title and title.accepted(92)) or image.height < 32:
            return title
        # The detector can merge tightly set lines in a page header. Retry
        # whole rows only where the original lettering has a clear gap.
        gray = ImageOps.autocontrast(image.convert("L"))
        if gray.getpixel((0, 0)) > 127:
            gray = ImageOps.invert(gray)
        rows = gray.point(lambda v: 255 if v > 100 else 0).getprojection()[1]
        lines = []
        for visible, group in groupby(range(image.height), key=rows.__getitem__):
            if not visible:
                continue
            band = list(group)
            if len(band) < 8:
                return title
            crop = image.crop((0, band[0], image.width, band[-1] + 1))
            result = ocr.read(ImageOps.expand(crop, 4, fill=image.getpixel((0, 0))), single_line=True)
            if len(result) != 1 or result[0].score < .92:
                return title
            lines.append(result[0])
        if len(lines) < 2:
            return title
        text = " ".join(line.text.strip() for line in lines).replace("/ ", "/")
        return TrackName(text, "BD-J menu", round(100 * min(line.score for line in lines), 2), _preview_png(image))

    titles = [_menu_caption(part, ocr) for part in parts]
    if not all(titles):
        return titles[0]
    width = max(part.width for part in parts)
    height = sum(part.height + 4 for part in parts) - 4
    if width * height > 1048576:
        return titles[0]
    image = Image.new("RGB", (width, height), parts[0].getpixel((0, 0)))
    y = 0
    for part in parts:
        image.paste(part, (0, y))
        y += part.height + 4
    return TrackName(" ".join(t.text for t in titles), "BD-J menu", min(t.confidence for t in titles),
                     _preview_png(image))


def _populate(project, directory, images, groups, menus, features, layouts, chapters, ocr, check, preferred,
              buttons=(), sliders=None, extras=None, texts=None, compiled=False):
    scenes, captions, labels = defaultdict(list), defaultdict(list), defaultdict(list)
    by_count = defaultdict(list)
    for name in features:
        by_count[len(scene_starts(chapters[name]))].append(name)
    recognize = ocr and ocr.enabled
    # Separate stream controls before considering same-sized chapter lists.
    track_keys = {k for _, options in buttons for k in options}
    sliders = sliders or {}
    for name, layout in layouts.items():
        choices = defaultdict(list)
        for slot, states in track_images(menus, layout):
            available = [k for k in states if k in images]
            if available:
                # A selection dot can precede the actual text in the same control.
                wide = [k for k in available if images[k][1][2] > images[k][1][3]]
                choices[slot].append(wide or available)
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
        for (name, slot), options in buttons:
            key = min(options, key=lambda k: (_tile_rank(k, images, preferred), k))
            labels[key].append((name, slot, ""))
    extras = extras if recognize and extras else {}
    bonus = {k for keys in extras.values() for k in keys if k in images}
    pictures = {}
    chapter_images = {k: tile for k, tile in images.items()
                      if k not in track_keys and k not in bonus and not setup_track(k)}
    for count, names in by_count.items():
        # A pair of controls or the three states of one button are common
        # atlas groups. Their size alone cannot bind them to a short playlist.
        if count <= 3:
            continue
        photos, titles = _chapter_tiles(chapter_images, groups, menus, count, preferred)
        if not photos and not titles:
            # Menus may expose a short end stop, or omit a final credits mark.
            stops = [n for n in names if len(chapters[n].timeline.marks) > count
                     or getattr(chapters[n], "blank_end", None)]
            if stops:
                names = stops
                photos, titles = _chapter_tiles(chapter_images, groups, menus, count + 1, preferred)
            elif count > 4 and menus:
                photos, _ = _chapter_tiles(chapter_images, {}, menus, count - 1, preferred)
        # A disc can omit the credits button and also have a terminal stop.
        # An explicit picture array in the order of the numbered controls
        # is stronger evidence than a same-sized group of unrelated text.
        if not photos and count > 4 and menus and groups:
            strips = {tuple(keys) for keys in groups if len(keys) == count - 1}
            if strips:
                shorter, _ = _chapter_tiles(chapter_images, {}, menus, count - 1, preferred)
                if shorter in strips and any(
                        shorter in zip_longest(*rows) for controls in menus for rows in _numbered(controls, count - 1)):
                    photos, titles = shorter, ()
        # A compiled atlas can contain an unrelated setup or extras page
        # of exactly the chapter count. Require a matching scene strip too
        # when there is no menu action binding the text to this playlist.
        if compiled and not photos:
            continue
        for keys, target in ((photos, scenes), (titles if recognize else (), captions)):
            for i, key in enumerate(keys, 1):
                if key in chapter_images:
                    # A verified blank end may still have a menu tile. Do not
                    # create an empty caption group for that removed chapter.
                    for name in names:
                        if i <= len(chapters[name].timeline.marks):
                            target[key].append((name, i))
    # An unusually wide glyph can stand for an entire word in the menu font.
    # Read it once even when several captions use the same symbol.
    texts = texts or {}
    glyphs = {char for text in texts.values() for char in text
              if char in images and images[char][1][2] > images[char][1][3]}
    words = {}
    recognized = {}
    tiles = {k: images[k] for k in (*scenes, *captions, *labels, *bonus)}
    if recognize:
        tiles.update((k, images[k]) for k in glyphs)
    for key, image in read_tiles(directory, tiles, check, project.backups):
        if key in glyphs and recognize and (word := _menu_caption(image, ocr)):
            words[key] = word
        if key in bonus:
            pictures[key] = image
            continue
        if key in scenes and any(lo != hi for lo, hi in image.convert("RGB").getextrema()):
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
    for name, keys in extras.items():
        if all(k in pictures for k in keys):
            title = _bonus_caption([pictures[k] for k in keys], ocr)
            if title and "".join(title.text.upper().split()) not in menu_vocabulary().get("play_all", ()):
                project.playlist_titles[name] = title
    for name, text in texts.items():
        used = glyphs.intersection(text)
        if not used.issubset(words):
            continue
        caption = "".join(words[c].text if c in used else c for c in text)
        confidence = min((words[c].confidence for c in used), default=None)
        project.playlist_titles[name] = TrackName(caption, "BD-J menu", confidence)
    for (name, slot), label in recognized.items():
        if not name:
            project.global_tracks[slot] = label
        elif label.text:
            project.tracks[name, slot] = label
        else:
            project.tracks.setdefault((name, slot), label)


def _compiled_controls(project, folder, files, archive, classes, playlists, chapters, check):
    """Follow the same playlist IDs used by the application's playitem buttons."""
    records, buttons, images = compiled_menu(classes)
    labels, tracks, scenes = defaultdict(set), defaultdict(set), []
    for button in buttons:
        style = button.get("style", "").lower()
        if "scene" in style and button.get("texture") in images:
            scenes.append(images[button["texture"]])
        # Control characters in stream captions are icons in a custom font.
        text = " ".join(re.sub(r"[\x80-\x9f]", "", button.get("label", "")).split())
        if not text:
            continue
        if "playitem" in button and text.casefold() != "play all":
            labels[button["playitem"]].add(text)
        if (index := button.get("stream", "")).isdecimal():
            if "subtitle" in style:
                tracks["PG" + index].add(text)
            elif "audio" in style or commentary(text):
                tracks["A" + index].add(text)
    features = []
    for row in records:
        name, title = row.get("id", ""), row.get("name", "")
        if not name.isdecimal():
            continue
        name = name.zfill(5)
        if not title or name not in playlists or not row.get("duration_ms"):
            continue
        base = re.sub(r"_(?:HDR|SDR|DV)$", "", title, flags=re.I)
        role = label_role(base)
        if base.casefold() in ("menu intro", "menus") or role == "Top menu" and base != title:
            role = "Interactive menu"
        elif base.casefold().startswith("anti-piracy"):
            role = "Playback notice"
        elif role == "Main feature" and base != title:
            role = "Alternate feature version"
        try:
            reason = validate_playlist(row, playlists[name], (), role)
            if reason == "Duration mismatch" and name in chapters:
                # A changed end stop does not invalidate matching scene times.
                starts = scene_starts(chapters[name])
                stamps = [int(v) for v in row.get("chapters", "").split(",")]
                duration = playlists[name].duration / 45
                if (len(stamps) == len(starts) + 1 and len(starts) > 1
                        and abs(int(row["duration_ms"]) - duration) <= 2000
                        and abs(stamps[-1] - stamps[0] - duration) <= 2000
                        and all(abs(t / 90 - (s - stamps[0])) <= 2 for t, s in zip(starts, stamps))):
                    reason = ""
        except (ValueError, OverflowError):
            continue
        if reason:
            continue
        titles = labels.get(title, ())
        caption = next(iter(titles)) if len(titles) == 1 else ""
        project.resources.append(ResourceTitle(name, title, archive, role, caption=caption))
        if role in ("Main feature", "Alternate feature version") and name in chapters:
            if len(scene_starts(chapters[name])) == len(scenes):
                features.append(name)
            # MenuProject.reconcile checks the selected slots across all PlayItems.
            for slot, values in tracks.items():
                if len(values) == 1:
                    project.add_track(name, slot, TrackName(next(iter(values)), "BD-J menu"))
    directory = properties(files.get(archive + "/config.properties", b"")).get("resource.dir", "")
    if features and re.fullmatch(r"\d{5}", directory):
        for language, group in groupby(enumerate(scenes, 1), key=lambda pair: pair[1][0]):
            entries = {number: (filename, box) for number, (_, filename, box) in group}
            for number, image in read_tiles(folder / directory / language, entries, check, project.backups):
                preview = _preview_png(image)
                for name in features:
                    project.scenes.setdefault(name, {})[number] = preview


def _feature_caption(project, name, folder, menus, images, preferred, ocr, check):
    """Confirm a named Play button with a commentary caption for that same feature."""
    if name in project.playlist_titles:
        return
    works = {button_id(t.text.rsplit(":", 1)[1]) for (target, slot), t in project.tracks.items()
             if target == name and slot.startswith("A") and t.accepted(92) and ":" in t.text and commentary(t.text)}
    if len(works) != 1:
        return
    work, = works
    keys = {key for page in menus for control, states in page if button_id(control) == "play"
            for key in states if key in images and work and work in button_id(key)}
    if keys:
        key = min(keys, key=lambda k: (_tile_rank(k, images, preferred), k))
        for _, image in read_tiles(folder, {key: images[key]}, check, project.backups):
            title = _menu_caption(image, ocr)
            if title and title.accepted(92) and button_id(title.text) == work:
                project.playlist_titles[name] = title


def project_artwork(project, folder, files, bindings, playlists, chapters, ocr, check, preferred,
                    documents, scene_tables):
    """Use action tables, XML image maps or compiled rectangles from the disc."""
    if not disc_files.isdir(folder):
        return
    preferred = normalize_track_language(preferred) if preferred else ""
    candidates = [n for n, p in playlists.items() if n in chapters and "Repeated clips" not in p.features
                  and p.duration >= 600 * 45000 and len(chapters[n].timeline.marks) > 1]
    if candidates:
        _onq_buttons(project, folder, files, scene_tables, ocr, check, preferred)
    if candidates or project.bonus_states:
        _state_buttons(project, folder, files, playlists, chapters, ocr, check, preferred)
    if not candidates and not bindings:
        return
    if candidates:
        if any(b"SpecialFeatureTitleJumpButtonHelper" in data for path, data in files.items()
               if path.endswith(".prop")):
            known = {entry.name for entry in project.resources} | project.playlist_titles.keys()
            for archive, classes in _archives(folder, check):
                for name, pictures in interactive_pages(classes, playlists):
                    if name in known:
                        continue
                    known.add(name)
                    if pictures:
                        project.bonus_kinds[name] = "gallery"
                    else:
                        project.resources.append(ResourceTitle(name, "", archive, "Interactive menu", caption=""))
        _chapter_sheets(project, folder, files, candidates, chapters, check, documents)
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
        menus, sliders, text_pages = menu_layouts(folder, images, groups, check)
        bonus, chapter_links, segment_links = _bonus_buttons(
            project, directory, images, menus, playlists, chapters, preferred)
        # The default feature and the first episode can have separate
        # project IDs for the very same presentation.
        if project.episodes:
            first = project.episodes[0]
            for name in features:
                if (name in layouts and playlists[name].items == playlists[first].items
                        and playlists[name].subpaths == playlists[first].subpaths):
                    layouts.setdefault(first, layouts[name])
        texts = _text_extras(project, directory, text_pages, playlists, chapters, chapter_links)
        _populate(project, folder / directory, images, groups.values(), menus, features, layouts, chapters, ocr, check,
                  preferred, sliders=sliders, extras=bonus, texts=texts)
        if not project.episodes and len(features) == 1 and ocr and ocr.enabled:
            name, = features
            _feature_caption(project, name, folder / directory, menus, images, preferred, ocr, check)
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
    images, buttons = defaultdict(dict), defaultdict(lambda: defaultdict(set))
    arrays = set()
    audio_counts = {}
    bonus_programs = set()
    collections = set()
    galleries = set()
    extras = {}
    for archive, classes in _archives(folder, check):
        if any(b"playlist-metadata" in raw for raw in classes):
            _compiled_controls(project, folder, files, archive, classes, playlists, chapters, check)
        credits, programs, features, order, pages = compiled_programs(classes, playlists)
        galleries.update(pages)
        if order:
            collections.add(order)
        bonus_programs.update(programs)
        # Distinguish independent programs from localized pictures of one film.
        if features and features.keys() <= chapters.keys():
            primary = next(iter(features)) if len(features) == 1 else ""
            starts = {scene_starts(chapters[n]) for n in features}
            counts = Counter(features.values())
            if len(features) > 1 and len(starts) == 1 and len(next(iter(starts))) >= 2:
                # A repeated or unknown language does not invalidate the other branches.
                localized = {n: lang for n, lang in features.items() if lang and counts[lang] == 1}
                project.branches.extend(localized.items())
                first = next(iter(features))
                primary = next((n for n, lang in localized.items() if lang == preferred),
                               first if first in localized else "")
            elif len(counts) == 1 and not project.episodes:
                clips = [set(playlists[n].clips) for n in features]
                if sum(map(len, clips)) == len(set().union(*clips)):
                    titles = compiled_episode_titles(classes, len(features), preferred)
                    if titles or len(features) > 1:
                        project.episodes = tuple(features)
                        for name, (number, title) in zip(features, titles):
                            project.playlist_titles[name] = TrackName(title, "BD-J menu")
                            if number:
                                project.printed_episodes[name] = number
            if primary:
                project.resources.append(ResourceTitle(primary, "", archive, "Main feature", caption=""))
        for name in credits:
            project.resources.append(ResourceTitle(name, name + ".mpls", archive, "Dub credits", caption=""))
        if any(b"descriptive" in raw.lower() for raw in classes):
            project.description_menu = True
        if not sheets:
            continue
        for name in features:
            counts = {sum(t.slot.startswith("A") for t in item.tracks) for item in playlists[name].items}
            if len(counts) == 1:
                audio_counts[name] = counts.pop()
        tiles = compiled_tiles(classes, arrays, programs, extras, lambda key: _language_rank(key, preferred))
        for name, filename, box, slot in tiles:
            matches = sheets.get(filename.casefold(), ())
            if len(matches) != 1:
                continue
            directory, filename = matches[0]
            key = name.casefold()
            atlas = images[directory]
            if key not in atlas or _language_rank(filename, preferred) < _language_rank(atlas[key][0], preferred):
                atlas[key] = filename, box
            if slot:
                buttons[directory]["", slot].add(key)
    # A collection of short films can use the bonus role for every film.
    # Require independent chaptered programs, no competing feature, and a
    # matching menu grid before treating the returned order as a film chooser.
    order = collections.pop() if len(collections) == 1 else ()
    if (order and not project.movies and not project.episodes and not project.branches
            and not any(entry.role == "Main feature" and not entry.reason for entry in project.resources)
            and set(candidates).issubset(order)
            and all(n in chapters and len(scene_starts(chapters[n])) > 1 for n in order)
            and all(playlists[n].clips.isdisjoint(playlists[m].clips)
                    for i, n in enumerate(order) for m in order[:i])):
        for path, atlas in images.items():
            photos, labels = _chapter_tiles(atlas, (), (), len(order), preferred)
            if not photos or not labels or not all(k in atlas for k in (*photos, *labels)):
                continue
            project.movies = order
            if ocr and ocr.enabled:
                entries = {i: atlas[key] for i, key in enumerate(labels, 1)}
                for number, image in read_tiles(path, entries, check, project.backups):
                    title = _menu_caption(image, ocr)
                    if title and (match := re.match(rf"^0*{number}[.):、]\s*(.+)", title.text)):
                        project.playlist_titles[order[number - 1]] = replace(title, text=match[1])
            break
    for path, atlas in images.items():
        # A renderer can load the entire audio list from an array. A shorter
        # presentation may omit a commentary, so bind only an exact slot count.
        if ("", "A1") not in buttons[path]:
            for name, count in audio_counts.items():
                if count < 2:
                    continue
                orders = [row for row in arrays if len(row) == len(set(row)) == count
                          and all(k in atlas and setup_track(k) == "A" for k in row)]
                if len(orders) == 1:
                    for i, key in enumerate(orders[0], 1):
                        buttons[path][name, f"A{i}"].add(key)
        if len(galleries) == 1:
            pairs, = galleries
            # Gallery selectors have their own ordinal, independent of the
            # page number, playlist ID and the container's advance controls.
            buttons_by_number = _numbered(((k, k) for k in atlas if "gallery" in re.findall("[a-z]+", k)),
                                          len(pairs))
            keys = min(buttons_by_number, key=lambda row: _tile_rank(row[0], atlas, preferred), default=())
            for (timed, manual), key in zip(pairs, keys):
                if (timed in chapters and manual in chapters
                        and len(scene_starts(chapters[timed])) == len(scene_starts(chapters[manual])) > 1):
                    for name in (timed, manual):
                        extras.setdefault(name, (key,))
                        project.bonus_kinds.setdefault(name, "gallery")
        _populate(project, path, atlas, sorted(arrays, key=str), (), candidates, {}, chapters, ocr, check, preferred,
                  buttons[path].items(), extras=extras, compiled=True)
    return bonus_programs
