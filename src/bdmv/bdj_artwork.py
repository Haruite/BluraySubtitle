"""Bounded BD-J scene and subtitle artwork, addressed in the original menu atlas."""

from collections import defaultdict
import re
from xml.etree import ElementTree as ET

from src.core import disc_files
from .menu_ocr import caption_image, _preview_png
from .track_names import TrackName


def _chapter_buttons(text, menu):
    # The chapter XML on some discs describes a different feature. Require the
    # graphic, activation command and actual chapter number to agree.
    buttons = {}
    for line in menu.decode("utf-8", "replace").splitlines():
        match = re.fullmatch(r"menu\.id\.ChaptersMenuTM\.GraphicButtonProperties\.(button_\d+)\.(source|activate)=(.*)", line)
        if match:
            buttons.setdefault(match[1], {})[match[2]] = match[3]
    commands = {}
    for fields in buttons.values():
        jump = re.fullmatch(r"goto_Chapter_(\d{1,4})", fields.get("activate", ""))
        if jump and fields.get("source"):
            commands[fields["source"]] = int(jump[1])
    for part in text.decode("utf-8", "replace").split(";"):
        match = re.fullmatch(r"(TM_CH(\d{1,4}))_N\.png,(\d+),(\d+),(\d+),(\d+)", part.strip())
        if match and commands.get(match[1]) == int(match[2]):
            yield "thumbnails_tm", int(match[2]), tuple(map(int, match.groups()[2:]))


def _atlas_entries(data):
    for atlas in ET.fromstring(data).findall("composite"):
        name = atlas.get("name", "")
        if not re.fullmatch(r"[\w-]+", name):
            continue
        for image in atlas.iter("image"):
            key = image.get("name", "")
            if match := re.fullmatch(r"(?:ss(?:_thumb)?|[\w-]+_search_ch)(\d{1,4})(?:_BT2020_HDR)?", key, re.I):
                slot = int(match[1])
            elif match := re.fullmatch(r"[\w-]+_su_sub_(yue|man-t|engSDH)_s", key, re.I):
                slot = match[1].lower()
            else:
                continue
            yield name, slot, tuple(int(image.attrib[k]) for k in ("x", "y", "width", "height"))


def _scene_targets(choices, playlists, chapters, count):
    for name in sorted(choices):
        chapter = chapters.get(name)
        if not chapter or name not in playlists:
            continue
        marks = chapter.timeline.marks
        # A short end stop often has no thumbnail. Never shift later images.
        if len(marks) == count or (len(marks) == count + 1 and
                                   0 < chapter.timeline.duration - marks[-1] <= 2 * 90000):
            yield name


def _read_atlases(folder, boxes, ocr, check):
    from PIL import Image

    scenes, labels = {}, {}
    remaining = 32 * 1024 * 1024
    for atlas, entries in boxes.items():
        if check:
            check()
        path = folder / (atlas + ".png")
        if not disc_files.image_path(path) and path.is_symlink():
            continue
        try:
            size = disc_files.getsize(path)
            if not 0 < size <= remaining:
                continue
            remaining -= size
            with disc_files.open_binary(path) as stream, Image.open(stream) as image:
                if image.format != "PNG" or image.width * image.height > 16777216:
                    continue
                source = (image.convert("RGBA"), 0, 0)
                for slot, (x, y, w, h) in entries:
                    if check:
                        check()
                    if not (0 <= x < x + w <= image.width and 0 <= y < y + h <= image.height and w * h <= 1048576):
                        continue
                    crop = caption_image(source, x, y, x + w, y + h)
                    if crop is None:
                        continue
                    if isinstance(slot, int):
                        scenes[slot] = _preview_png(crop)
                    elif ocr.enabled:
                        lines = ocr.read(crop)
                        if lines:
                            text = " ".join(line.text for line in lines)
                            labels[slot] = TrackName(text, "BD-J menu", round(min(b.score for b in lines) * 100, 2),
                                                     _preview_png(crop))
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    return scenes, labels


def project_artwork(project, folder, files, source, validated, layouts, playlists, chapters, ocr, check):
    directory = source.split("/")[0]
    if not re.fullmatch(r"[0-9]{5}", directory):
        return
    choices = validated
    entries = ()
    try:
        if source.endswith("/thumbnails_tm.txt"):
            menus = {v for path, v in files.items() if path.endswith("/menu.properties")}
            if len(menus) != 1:
                return
            entries = list(_chapter_buttons(files[source], menus.pop()))
            choices = {name for name, p in playlists.items() if p.duration >= 600 * 45000}
        elif data := files.get(directory + "/resources.xml"):
            entries = list(_atlas_entries(data))
    except (ET.ParseError, ValueError, KeyError, LookupError):
        return
    numbers = sorted(k for _, k, _ in entries if isinstance(k, int))
    targets = []
    if numbers and len(numbers) <= 256 and numbers == list(range(1, len(numbers) + 1)):
        targets = list(_scene_targets(choices, playlists, chapters, len(numbers)))
        if source.endswith("/thumbnails_tm.txt") and len(targets) != 1:
            targets.clear()

    boxes = defaultdict(list)
    for atlas, slot, box in entries:
        if (isinstance(slot, int) and targets) or (isinstance(slot, str) and layouts and ocr and ocr.enabled):
            boxes[atlas].append((slot, box))
    if not boxes or len(entries) > 512:
        return
    try:
        scenes, labels = _read_atlases(folder / directory, boxes, ocr, check)
    except ImportError:
        return
    if len(scenes) == len(numbers) and scenes:
        for name in targets:
            project.scenes[name] = scenes
    for name in layouts:
        subtitles = [t for t in playlists[name].items[0].tracks if t.slot.startswith("PG")]
        for track in subtitles:
            token = layouts[name].get(track.slot, "").rstrip("_").casefold()
            button = {"zho_can": "yue", "zho_tm": "man-t"}.get(token)
            if track.stream.language == "eng" and sum(t.stream.language == "eng" for t in subtitles) == 1:
                button = "engsdh"
            if button in labels:
                project.add_track(name, track.slot, labels[button])
