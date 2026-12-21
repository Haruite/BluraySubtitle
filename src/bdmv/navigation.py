"""Read playlist choices from disc navigation without executing disc code."""

from bisect import bisect_left
from dataclasses import dataclass, field, replace
from pathlib import Path
import struct

import pycountry

from src.core import disc_files
from src.core.media_language import normalize_track_language
from .chapter import PTS_HZ
from .m2ts import M2TS
from .mpls import MPLS
from .menu_ocr import Line, caption_preview
from .menu_text import button_lines, button_preview, button_text, chapter_banner, episode_headings, episode_tiles
from .menu_versions import EpisodeVariant, credit_switch, replacement_episode


@dataclass(frozen=True)
class MenuTitle:
    """One-based chapter range with an exclusive end, or zeros for a whole playlist."""
    playlist: str
    text: str
    start: int = 0
    end: int = 0
    episode: int = 0
    usable: bool = True
    preview: str = field(default="", compare=False, repr=False)
    confidence_percent: float | None = field(default=None, compare=False)
    episode_label: str = field(default="", compare=False)

    @classmethod
    def from_ocr(cls, playlist, text, score, preview, start=0, end=0, episode=0, episode_label=""):
        # Disc selection and NC matching require stable evidence, independent of filename preferences.
        return cls(playlist, text, start, end, episode, score >= .92, preview,
                   round(score * 100, 2) if score else None, episode_label)

    @property
    def heading(self):
        return f"{self.episode_label} {self.text}" if self.episode_label and self.text else self.text

    def can_name(self, threshold):
        return self.usable if self.confidence_percent is None else self.confidence_percent >= threshold


@dataclass(frozen=True)
class Navigation:
    menu: str = ""
    # Prefer actual playback jumps to the order of buttons in an IG stream.
    sequences: tuple[tuple[str, ...], ...] = ()
    groups: tuple[tuple[str, ...], ...] = ()
    feature: str = ""
    picture_languages: tuple[tuple[str, str], ...] = ()
    audio_description: str = ""
    description_slot: str = ""
    menu_labels: tuple[tuple[str, str], ...] = ()
    menu_titles: tuple[MenuTitle, ...] = ()
    variant: EpisodeVariant | None = None
    alternate: str = ""

    def episode_sequence(self, name: str) -> tuple[str, ...]:
        for source in (self.sequences, self.groups):
            matches = [group for group in source if name in group]
            if matches:
                return max(matches, key=len)
        return ()


def index_objects(raw: bytes) -> tuple[int | str | None, ...]:
    """Return First Playback, Top Menu (title 0), then the numbered titles."""
    if raw[:4] != b"INDX":
        raise ValueError("INDX")
    start, = struct.unpack_from(">I", raw, 8)
    count, = struct.unpack_from(">H", raw, start + 28)
    objects = []
    for pos in (start + 4, start + 16, *range(start + 30, start + 30 + 12 * count, 12)):
        kind = raw[pos] >> 6
        if kind == 1:
            number, = struct.unpack_from(">H", raw, pos + 6)
            objects.append(number if number != 0xffff else None)
        elif kind == 2:
            objects.append(raw[pos + 6:pos + 11].decode("ascii"))
        else:
            objects.append(None)
    return tuple(objects)


def _route(commands, titles):
    """Resolve a linear playback sequence and its successor or a button jump."""
    playlists = []
    target = register = None
    branches = False
    # The common authoring pattern loads an immediate into a GPR just before
    # PlayPL or JumpTitle. Never guess player state or combine competing branches.
    for op, flags, _, action, dst, src in struct.iter_unpack(">BBBBII", commands):
        group = op & 0x1f
        option = flags & 15
        value = dst if flags & 0x80 else None
        if value is None and register and register[0] == dst:
            value = register[1]
        register = None
        if group == 8 or (group == 0 and option != 0):
            branches = True
        elif group == 16 and action == 1 and flags & 0xc0 == 0x40:
            register = dst, src
        elif group == 2 and option <= 2:  # PlayPL, PlayPLatPI, PlayPLatMK
            if value is None or target is not None:
                return (), None
            playlists.append(f"{value:05d}")
        elif group == 1 and option <= 3:  # Jump/Call Object or Title
            if value is None or target is not None:
                return (), None
            if option in (1, 3):
                target = titles[value] if value < len(titles) else None
                if not isinstance(target, int):
                    return (), None
            else:
                target = value
    if len(playlists) > 1 and branches:
        # PlayPL and PlayPLatMK branches can still identify a single playlist.
        if len(set(playlists)) != 1:
            return (), None
        playlists = playlists[:1]
    return tuple(playlists), target


def _object_commands(raw, check_canceled):
    if raw[:4] != b"MOBJ":
        raise ValueError("MOBJ")
    count, = struct.unpack_from(">H", raw, 48)
    pos = 50
    for _ in range(count):
        if check_canceled:
            check_canceled()
        size, = struct.unpack_from(">H", raw, pos + 2)
        pos += 4
        end = pos + 12 * size
        if end > len(raw):
            raise ValueError("MOBJ")
        yield raw[pos:end]
        pos = end


def _mark_target(button, titles, objects, switch):
    """Resolve chapter buttons which use an immediate mark or pass it in a GPR."""
    commands = list(struct.iter_unpack(">III", button["commands"]))
    if len(commands) == 1 and commands[0][0] == 0x42c20000:
        _, name, mark = commands[0]
        return f"{name:05d}", mark
    if switch and len(commands) >= 3:
        (test, reg, value), yes, no = commands[-3:]
        if (test == 0x48400200 and reg == switch.register and value in (0, 1)
                and yes[0] == no[0] == 0x21810000 and yes[1] == switch.targets[value]
                and no[1] == switch.targets[1 - value]):
            commands[-3:] = [(0x21810000, switch.on_target, 0)]
    registers = {}
    title = None
    for op, dst, src in commands:
        if op == 0x50400001:
            registers[dst] = src
        elif op == 0x50000001 and src == 0x8000000a:
            # PSR10 is the selected button id. Authoring tools often subtract the
            # first chapter button's id to obtain a zero-based playlist mark.
            registers[dst] = button["id"]
        elif op in (0x50400003, 0x50400004) and dst in registers:
            registers[dst] += src if op == 0x50400003 else -src
        elif op == 0x21810000:
            title = dst
        elif op not in (0, 0x21010000, 0x21800000):
            return None
    if not registers:
        return None
    raw = b"".join(struct.pack(">III", *entry) for entry in commands)
    _, target = _route(raw, titles)
    if target is None or target >= len(objects):
        return None
    targets = set()
    body = list(struct.iter_unpack(">III", objects[target]))
    jumps = {dst for op, dst, _ in body if op == 0x20810000}
    values = registers.copy()
    for index, (op, dst, src) in enumerate(body):
        if index in jumps:
            # Do not carry assignments from just one conditional initialization path.
            values = registers.copy()
        if op in (0x42820000, 0x42020000) and src in values:
            playlist = dst if op == 0x42820000 else values.get(dst)
            if playlist is not None and 0 <= values[src] < 65535:
                targets.add((f"{playlist:05d}", values[src]))
        elif op == 0x50000001 and src == 0x80000004 and title is not None:
            values[dst] = title
        elif op == 0x50400001:
            values[dst] = src
        elif op == 0x50000001 and src in values:
            values[dst] = values[src]
        elif op >> 24 == 0x50:
            values.pop(dst, None)
    return targets.pop() if len(targets) == 1 else None


def _chapter_page(buttons, titles, objects, page=None):
    """A static caption belongs to the chapter buttons on its own page."""
    headings = {}
    targets = set()
    for button in buttons:
        text = button.get("text", "")
        if not button["commands"] and len(text) > 2 and (ord(text[0]), ord(text[-1])) in (
                (0x300c, 0x300d), (0x300e, 0x300f)):
            headings[text[1:-1].strip()] = button
        elif target := _mark_target(button, titles, objects, None):
            targets.add(target)
    if len(headings) == 1 and all(headings) and _contiguous(targets):
        text, button = headings.popitem()
        preview = button_preview(button, page) if page else ""
        return MenuTitle(min(targets)[0], text, min(targets)[1] + 1, max(targets)[1] + 2, preview=preview)
    return None


def _contiguous(targets):
    return (len(targets) >= 2 and min(targets)[0] == max(targets)[0]
            and max(targets)[1] - min(targets)[1] + 1 == len(targets))


def _linked_headings(pages):
    """An episode button can open a page containing only its chapters."""
    targets = {}
    tabs = {}
    for page in pages:
        for bog in page["bogs"]:
            for button in bog["buttons"]:
                if len(button["commands"]) != 12:
                    continue
                op, _, dst = struct.unpack(">III", button["commands"])
                if op != 0x51c00003 or not dst & 0x80000000 or (dst & 255) == page["id"]:
                    continue
                lines = button_lines(button, page.get("lines", ()))
                headings = list(episode_headings(lines, in_button=True))
                if not headings and len(lines) == 1:
                    text, _, _ = button_text(button, lines)
                    if text and not text.upper().endswith(" PLAY"):
                        tabs[page["id"], dst & 255, button["x"], button["y"], text] = lines[0]
                elif not lines and page.get("source") and button.get("size"):
                    x, y = button["x"], button["y"]
                    w, h = button["size"]
                    tabs[page["id"], dst & 255, x, y, ""] = Line("", 0, x, y, x + w, y + h, page["source"])
                for heading in headings:
                    entries = targets.setdefault(dst & 255, {})
                    key = heading[2]
                    if key not in entries or entries[key][3] < heading[3]:
                        entries[key] = heading
    # A stylized number may be missing in every OCR pass. Accept the title
    # alone only when the same tab at the same position also links back.
    for (source, target, x, y, text), line in tabs.items():
        if (target, source, x, y, text) in tabs:
            entries = targets.setdefault(target, {})
            if text or not entries:
                entries.setdefault(text, (replace(line, preview=caption_preview([line])), 0, text, line.score, ""))
    return {page: next(iter(entries.values())) for page, entries in targets.items() if len(entries) == 1}


def _printed_chapters(page, buttons, titles, objects, switch, linked=None, *, ocr=None, chapters=None):
    """Match each heading with its row of chapter buttons, or the single chapter panel."""
    headings = list(episode_headings(page.get("lines", ())))
    if not headings and not linked and not page.get("source"):
        return
    marks = [(button, target) for button in buttons if (target := _mark_target(button, titles, objects, switch))]
    if not marks:
        return
    # A single readable heading does not necessarily describe the entire page.
    xs, ys = zip(*[(b["x"], b["y"]) for b, _ in marks])
    single_panel = max(xs) - min(xs) < 160 or max(ys) - min(ys) < 20
    if single_panel and linked and (linked[2] or not headings):
        # The inactive tabs can still display other episode names.
        headings = [linked]
    elif single_panel and len(headings) > 1:
        centered = [h for h in headings if min(xs) <= (h[0].left + h[0].right) / 2 <= max(xs)
                    and h[0].bottom <= min(ys)]
        if len(centered) == 1 and all(h in centered or h[0].right < min(xs) or h[0].left > max(xs)
                                      for h in headings):
            headings = centered
    by_heading = {}
    for button, target in marks:
        if len(headings) == 1 and single_panel:
            heading = headings[0]
        else:
            x, y = button["x"], button["y"]
            width, height = button.get("size", (0, 0))
            matches = [h for h in headings if y - 5 <= (h[0].top + h[0].bottom) / 2 < y + height]
            if not matches:
                gap = 52 if max(ys) - min(ys) < 20 else 48
                matches = [h for h in headings if y - gap <= (h[0].top + h[0].bottom) / 2 < y]
            if len(matches) > 1:
                if min(h[0].left for h in matches) > min(xs) + 96 and max(ys) - min(ys) < 20:
                    # A horizontal strip can have centered headings above groups of buttons.
                    matches = [min(matches, key=lambda h: abs(h[0].left + h[0].right - 2 * x - width))]
                else:
                    matches = [h for h in matches if h[0].left <= x + width / 2 + 8]
                    if matches:
                        matches = [max(matches, key=lambda h: h[0].left)]
            if len(matches) != 1:
                continue
            heading = matches[0]
        by_heading.setdefault(heading, set()).add(target)
    assigned = set()
    for (line, number, text, confidence, label), targets in by_heading.items():
        if _contiguous(targets) and not any(
                other is not targets and other.intersection(targets) for other in by_heading.values()):
            assigned.update(targets)
            yield MenuTitle.from_ocr(min(targets)[0], text, confidence, line.preview,
                                     min(targets)[1] + 1, max(targets)[1] + 2, number, label)

    if not page.get("source") or len(assigned) == len(marks):
        return
    # A missing OCR box must not offset later episodes. Use the authored
    # row of chapter jumps, independently of the recognized heading list.
    rows = {}
    for button, target in marks:
        if button.get("size"):
            rows.setdefault(button["y"], []).append((button, target))
    for y, row in rows.items():
        targets = {target for _, target in row}
        if not _contiguous(targets) or assigned.intersection(targets):
            continue
        name, first = min(targets)
        last = max(targets)[1]
        chapter = (chapters or {}).get(name)
        matches_item = False
        if chapter:
            timeline = chapter.timeline
            if last >= len(timeline.marks):
                continue
            # Do not show an entire chapter index as the artwork of one episode.
            parts = [p for p in timeline.items if p.end - p.start >= 60 * PTS_HZ]
            if len(parts) > 1:
                matches_item = any(p.start == timeline.marks[first] and timeline.marks[last] < p.end for p in parts)
                if not matches_item:
                    continue
        left = min(b["x"] for b, _ in row)
        right = max(b["x"] + b["size"][0] for b, _ in row)
        height = min(b["size"][1] for b, _ in row)
        # Large buttons include the heading in their top half. Compact
        # chapter strips put it on a separate panel immediately above.
        if height >= 80:
            bounds = left, y - 4, right, y + height // 2
        elif len(rows) == 1:
            bounds = left, y - 2 * height, right, y
        else:
            continue
        if banner := chapter_banner(page, bounds, ocr):
            line, number, text, confidence, label = banner
            if number or matches_item:
                yield MenuTitle.from_ocr(name, text, confidence, line.preview, first + 1, last + 2, number, label)


def _grid_chapters(tiles, chapters):
    """Match a complete episode index to a unique run of chapter-aligned PlayItems."""
    commands = [button["commands"] for button, *_ in tiles]
    offsets = None
    if all(len(raw) == 12 for raw in commands):
        # Each link selects a consecutive tab on the same destination page.
        links = [struct.unpack(">III", raw) for raw in commands]
        if (any(op != 0x51c00003 or not dst & src & 0x80000000 for op, dst, src in links)
                or len({(dst - i, src) for i, (_, dst, src) in enumerate(links)}) != 1):
            return
    elif len(set(commands)) == 1:
        if not any(op == 0x50000001 and src == 0x8000000a for op, _, src in struct.iter_unpack(">III", commands[0])):
            return
    else:
        # Some indexes copy a literal chapter number into a shared register.
        if len({raw[12:] for raw in commands}) != 1:
            return
        offsets = []
        for raw in commands:
            if len(raw) < 24:
                return
            op, reg, mark, copy, _, src = struct.unpack_from(">6I", raw)
            if op != 0x50400001 or copy != 0x50000001 or reg != src:
                return
            offsets.append(mark)
    matches = []
    for name, chapter in chapters.items():
        timeline = chapter.timeline
        # Short logos can precede or follow the episodes.
        parts = [p for p in timeline.items if p.end - p.start >= 10 * 60 * PTS_HZ]
        if (len(parts) != len(tiles) or not all(p.start in timeline.marks for p in parts)
                or not all(a.end == b.start for a, b in zip(parts, parts[1:]))):
            continue
        if offsets is None or offsets == [timeline.marks.index(p.start) for p in parts]:
            matches.append((name, timeline.marks, parts))
    if len(matches) == 1:
        name, marks, parts = matches[0]
        for (_, number, text, score, preview, label), part in zip(tiles, parts):
            yield MenuTitle.from_ocr(name, text, score, preview, marks.index(part.start) + 1,
                                     bisect_left(marks, part.end) + 1, number, label)


def _title_playlist(button, titles, objects):
    """Resolve a title button whose PlayPL reads a copy of PSR4 or a constant."""
    commands = list(struct.iter_unpack(">III", button["commands"]))
    if len(commands) == 1 and commands[0][0] == 0x21810000:
        title = commands[0][1]
    elif (len(commands) == 2 and commands[0][0] == 0x50000001 and commands[0][2] == 0x8000000a
          and commands[1][:2] == (0x21010000, commands[0][1])):
        title = button["id"]
    else:
        return ()
    if not 0 < title < len(titles):
        return ()
    obj = titles[title]
    if not isinstance(obj, int) or obj >= len(objects):
        return ()
    values = {0x80000004: title}
    body = list(struct.iter_unpack(">III", objects[obj]))
    if sum(op >> 24 & 31 == 2 for op, _, _ in body) != 1:
        return ()
    # Some titles set the initial audio stream before loading the title number.
    if (len(body) >= 4 and body[0][0] == 0x48400200 and body[1][:2] == (0x20810000, 4)
            and body[2][0] == 0x51c00001 and body[3][0] == 0x50400001):
        body = body[4:]
    for op, dst, src in body:
        if op == 0:
            continue
        if op == 0x50400001:
            values[dst] = src
        elif op == 0x50000001 and src in values:
            values[dst] = values[src]
        elif op == 0x22000000 and dst in values:
            return (f"{values[dst]:05d}",)
        else:
            break
    return ()


def _read_menu_buttons(stream, pids, check_canceled, ocr=None):
    # Some menus use over 2 MiB for the first display set. Stop at its end.
    model = None
    wanted = {}
    highlights = {}
    pending = {}
    palettes = {}
    pictures = {}
    pixels_left = 12 * 1024 * 1024
    for pid, kind, body in M2TS.iter_igs_segments(
            stream, pids, m2ts=True, max_bytes=8 * 1024 * 1024, check_canceled=check_canceled):
        if model is None:
            if kind != 0x18 or not (model := M2TS.parse_igs_buttons(body)):
                continue
            menu_pid = pid
            for page in model["pages"]:
                for bog in page["bogs"]:
                    for button in bog["buttons"]:
                        obj_id = button["states"]["normal"]["start"]
                        if obj_id != 0xffff:
                            wanted.setdefault(obj_id, []).append((button, page["palette"]))
            if not wanted and ocr and ocr.enabled:
                # A background-only menu stores the button bounds in its selected state.
                for page in model["pages"]:
                    for bog in page["bogs"]:
                        for button in bog["buttons"]:
                            obj_id = button["states"]["selected"]["start"]
                            if obj_id != 0xffff:
                                highlights.setdefault(obj_id, []).append(button)
            if not wanted and not highlights:
                break
        elif pid == menu_pid:
            if kind in (0x18, 0x80):
                break
            if kind == 0x14 and len(body) >= 2:
                palette = bytearray(256 * 4)
                for pos in range(2, len(body) - 4, 5):
                    index, y, cr, cb, alpha = body[pos:pos + 5]
                    palette[4 * index:4 * index + 4] = bytes(M2TS._ycbcr_to_rgba(y, cb, cr, alpha))
                palettes[body[0]] = bytes(palette)
                continue
            if kind != 0x15:
                continue
            obj_id = int.from_bytes(body[:2], "big")
            if highlights and len(body) >= 11 and body[3] & 128:
                for button in highlights.pop(obj_id, ()):
                    button["size"] = struct.unpack_from(">HH", body, 7)
                if not highlights:
                    break
                continue
            if obj_id not in wanted:
                continue
            picture = M2TS.collect_igs_picture(pending, body)
            if not picture:
                continue
            obj_id, width, height, rle = picture
            buttons = wanted.pop(obj_id)
            if check_canceled:
                check_canceled()
            if 0 < width <= 2048 and 0 < height <= 1080 and width * height <= pixels_left:
                pixels_left -= width * height
                try:
                    from .menu_labels import button_caption
                    from .menu_text import read_caption
                    bitmap = M2TS._decode_pgs_rle(rle, width, height)
                    if not bitmap or len(bitmap) != width * height:
                        continue
                    pictures[obj_id] = width, height, bitmap
                    if width < 12 or height < 9 or height > 320:
                        continue
                    captions = {}
                    fallback = None
                    for button, palette in buttons:
                        button["size"] = width, height
                        if palette in palettes and palette not in captions:
                            captions[palette] = read_caption(bitmap.translate(palettes[palette][3::4]), width, height)
                        text, label = captions.get(palette, ("", ""))
                        if not label and button["commands"]:
                            if fallback is None:
                                fallback = button_caption(bitmap, width, height)
                            text = text or fallback[0]
                            label = fallback[1]
                        if text:
                            button["text"] = text
                        if label:
                            button["label"] = label
                except (ImportError, OSError, ValueError, TypeError):
                    # A missing font renderer must not discard working navigation commands.
                    break
            if not wanted:
                break
    if not model:
        return ()
    if ocr:
        from .menu_ocr import page_lines
        size = min(1920, model["width"]), min(1080, model["height"])
        for page in model["pages"]:
            page["lines"] = page_lines(page, pictures, palettes, ocr, size)
    return model["pages"]


def _menu_pages(bdmv, menu, check_canceled, ocr=None):
    # IG can be multiplexed with the menu background or stored on a SubPath.
    main = MPLS(bdmv / "PLAYLIST" / (menu + ".mpls"), strict=False).data["PlayList"]
    item = main["PlayItems"][0]
    sources = {}
    for row in item["STNTable"]["PrimaryIGStreamEntries"]:
        entry = row["StreamEntry"]
        clip = item["ClipInformationFileName"]
        if "RefToSubPathID" in entry:
            path = main["SubPaths"][entry["RefToSubPathID"]]
            clip = next(path.clip_windows(), ("",))[0]
        if len(clip) == 5 and clip.isascii() and clip.isdigit():
            sources.setdefault(clip, set()).add(entry["RefToStreamPID"])
    for clip, pids in sources.items():
        with disc_files.open_binary(bdmv / "STREAM" / (clip + ".m2ts")) as stream:
            pages = _read_menu_buttons(stream, pids, check_canceled, ocr)
        if (pages and ocr and ocr.enabled and not any(page.get("lines") for page in pages)
                and all(b["states"]["normal"]["start"] == 0xffff
                        for page in pages for g in page["bogs"] for b in g["buttons"])):
            # Some always-on menus put only the selection highlights in the IG stream.
            background = ocr.background(bdmv, item)
            if background is not None:
                lines = ocr.read(background)
                for page in pages:
                    page["source"] = (background, 0, 0)
                    page["lines"] = lines
        yield from pages


def _quick_start_description(bdmv, titles, check_canceled):
    # In this Quick Start template the accessibility button launches a dedicated
    # HDMV title. SetStream selects its audio slot, even when the disc was reauthored.
    objects = {title for title in titles if isinstance(title, int)}
    raw = disc_files.read_bytes(bdmv / "MovieObject.bdmv")
    choices = set()
    for number, commands in enumerate(_object_commands(raw, check_canceled)):
        if number not in objects or len(commands) != 36:
            continue
        select, play, jump = struct.iter_unpack(">III", commands)
        if (select[0] != 0x51c00001 or not select[1] & 0x80000000 or
                play[0] != 0x22800000 or jump != (0x20810000, 0, 0)):
            continue
        ordinal = (select[1] >> 16) & 0xfff
        if ordinal:
            choices.add((f"{play[1]:05d}", f"A{ordinal}"))
    if len(choices) == 1:
        name, slot = choices.pop()
        return Navigation(audio_description=name, description_slot=slot)
    return Navigation()


def _bdj_feature(bdmv, titles, check_canceled):
    # The menu names the default feature separately from localized picture
    # branches. Audio track order and the release market cannot identify them.
    folder = bdmv / "JAR"
    features = set()
    languages = {}
    descriptions = set()
    for name in disc_files.listdir(folder):
        if check_canceled:
            check_canceled()
        if len(name) != 5 or not name.isascii() or not name.isdigit():
            continue
        path = folder / name / "bluray_project.bin"
        if not disc_files.isfile(path) or disc_files.getsize(path) > 4 * 1024 * 1024:
            continue
        data = disc_files.read_bytes(path)
        # Require the complete length-prefixed name. The narrative presentation
        # uses its own audio selection and is not a localized picture branch.
        for prefix in (b"\x00\x0fFPL_MainFeature", b"\x00\x13FPL_MainFeature_",
                       b"\x00\x19FPL_MainFeature_Narrative"):
            offset = 0
            while (pos := data.find(prefix, offset)) >= 0:
                offset = pos + len(prefix)
                tag = data[offset:offset + 3] if prefix.endswith(b"_") else b""
                start = offset + len(tag)
                if start + 10 > len(data):
                    break
                reserved, number, length, mode = struct.unpack_from(">HIH2s", data, start)
                if reserved or length != 2 or mode not in (b"2D", b"3D"):
                    continue
                playlist = f"{number:05d}"
                if prefix.endswith(b"_Narrative"):
                    descriptions.add(playlist)
                elif not tag:
                    features.add(playlist)
                elif tag.isalpha() and tag.islower():
                    language = normalize_track_language(tag.decode("ascii"))
                    if language not in ("und", "mul", "mis", "zxx") and pycountry.languages.get(alpha_3=language):
                        languages.setdefault(playlist, set()).add(language)
    feature = next(iter(features)) if len(features) == 1 else ""
    pictures = tuple((name, next(iter(tags))) for name, tags in languages.items() if len(tags) == 1)
    descriptions.difference_update(features, languages)
    description = next(iter(descriptions)) if len(descriptions) == 1 else ""
    if not (features or languages or descriptions):
        menu = folder / "00001"
        if disc_files.isdir(menu) and any(name.endswith("_QuickStart_Composite1_bt2020_HDR.png")
                                        for name in disc_files.listdir(menu)):
            return _quick_start_description(bdmv, titles, check_canceled)
    return Navigation(feature=feature, picture_languages=pictures, audio_description=description)


def _branch_menu(bdmv, commands, playlists, check_canceled, titles, objects):
    """Check alternate PlayPL/PlayPLatPI targets for an unambiguous always-on IG stream."""
    names = set()
    assignments = {}
    for op, dst, src in struct.iter_unpack(">III", commands):
        if op == 0x50400001:
            assignments.setdefault(dst, set()).add(src)
        if op >> 24 & 31 == 2:
            values = {dst} if op & 0x800000 else assignments.get(dst, ())
            names.update(f"{value:05d}" for value in values)
    verified = {}
    for name in names:
        if check_canceled:
            check_canceled()
        playlist = playlists.get(name)
        if not playlist:
            continue
        sources = {(clip, t.pid) for i in playlist.items for t in i.tracks if t.slot.startswith("IG")
                   for clip in t.sources if len(clip) == 5 and clip.isascii() and clip.isdigit()}
        for clip, pid in sorted(sources):
            try:
                with disc_files.open_binary(bdmv / "STREAM" / (clip + ".m2ts")) as stream:
                    for _, kind, data in M2TS.iter_igs_segments(
                            stream, {pid}, m2ts=True, max_bytes=1024 * 1024, check_canceled=check_canceled):
                        if kind == 0x18:
                            if len(data) > 12 and not data[12] & 64 and (model := M2TS.parse_igs_buttons(data)):
                                verified[name] = model["pages"]
                            break
            except (OSError, ValueError):
                continue
            if name in verified:
                break
    return _choose_menu_branch(verified, titles, objects)


def _choose_menu_branch(verified, titles, objects):
    if len(verified) == 1:
        return next(iter(verified))

    # Script galleries and transition screens can share the top-menu object.
    # Only disambiguate when exactly one branch has both a content title
    # jump and page navigation. Ignore commands that just return to title 0.
    menus = []
    for name, pages in verified.items():
        playback = page_link = False
        buttons = (b for page in pages for group in page["bogs"] for b in group["buttons"])
        for button in buttons:
            for op, dst, _ in struct.iter_unpack(">III", button["commands"]):
                if op == 0x51c00003:
                    page_link = True
                if op not in (0x21810000, 0x21830000) or not 0 < dst < len(titles):
                    continue
                obj = titles[dst]
                if isinstance(obj, int) and obj < len(objects):
                    playback |= any(cmd >> 24 & 31 == 2 and (cmd >> 16 & 15) <= 2
                                    for cmd, _, _ in struct.iter_unpack(">III", objects[obj]))
            if playback and page_link:
                menus.append(name)
                break
    return menus[0] if len(menus) == 1 else ""


def read_navigation(bdmv: Path, check_canceled=None, *, ocr=None, playlists=None, chapters=None) -> Navigation:
    """Missing or unsupported navigation leaves playlist estimation available."""
    try:
        first, *titles = index_objects(disc_files.read_bytes(bdmv / "index.bdmv"))
        top = titles[0]
        if isinstance(top, str):
            return _bdj_feature(bdmv, titles, check_canceled)
        if top is None:
            return Navigation()
        raw = disc_files.read_bytes(bdmv / "MovieObject.bdmv")
        objects = list(_object_commands(raw, check_canceled))
        routes = [_route(commands, titles) for commands in objects]

        def follow(route, seen):
            sequence = []
            while True:
                playlists, target = route
                sequence.extend(playlists)
                if target is None or target in seen:
                    return tuple(sequence)
                seen.add(target)
                route = routes[target]

        top_playlists = follow(routes[top], {top})
        menu = (top_playlists[0] if len(top_playlists) == 1 else
                _branch_menu(bdmv, objects[top], playlists or {}, check_canceled, titles, objects))
        if not menu:
            return Navigation()
        pages = list(_menu_pages(bdmv, menu, check_canceled, ocr))
        linked = _linked_headings(pages)
        switch = credit_switch(pages, first, titles, objects)
        sequences = []
        groups = []
        labels = {}
        captions = {}
        artwork = {}
        grids = []

        def remember(caption):
            key = caption.playlist, caption.start
            if caption.text:
                captions.setdefault(key, set()).add(caption)
            elif caption.preview:
                artwork.setdefault(key, {})[caption.preview] = caption

        for page in pages:
            choices = []
            buttons = [button for bog in page["bogs"] for button in bog["buttons"]]
            if chapters and (tiles := episode_tiles(buttons, page.get("lines", ()))):
                grids.extend(_grid_chapters(tiles, chapters))
            for caption in _printed_chapters(page, buttons, titles, objects, switch, linked.get(page["id"]),
                                             ocr=ocr, chapters=chapters):
                remember(caption)
            if any(not b["commands"] and b.get("text") for b in buttons):
                chapter_title = _chapter_page(buttons, titles, objects, page)
                if chapter_title:
                    remember(chapter_title)
            for button in buttons:
                if check_canceled:
                    check_canceled()
                sequence = follow(_route(button["commands"], titles), {top})
                if sequence:
                    choices.append((button["y"], button["x"], sequence[0]))
                else:
                    # Resolved bonus buttons provide captions, never a new episode group.
                    sequence = _title_playlist(button, titles, objects)
                if sequence:
                    name = sequence[0]
                    mark = _mark_target(button, titles, objects, switch)
                    text, label, score = button_text(button, page.get("lines", ()), mark[1] if mark else None)
                    label = button.get("label") or label
                    if label:
                        labels.setdefault(name, set()).add(label)
                    # Chapter controls and generic navigation labels are not feature names.
                    if button.get("text") and not mark:
                        remember(MenuTitle(name, button["text"], preview=button_preview(button, page)))
                    elif text and (label or button.get("text") or len(sequence) == 1):
                        remember(MenuTitle.from_ocr(name, text, score, button_preview(button, page)))
                    elif not mark and len(sequence) == 1 and not button_lines(button, page.get("lines", ())):
                        remember(MenuTitle(name, "", usable=False, preview=button_preview(button, page)))
                    if len(sequence) > 1:
                        sequences.append(sequence)
            if choices:
                choices.sort(key=lambda choice: choice[:2])
                groups.append(tuple(dict.fromkeys(name for _, _, name in choices)))
        menu_labels = tuple((name, next(iter(values))) for name, values in labels.items() if len(values) == 1)
        menu_titles = tuple(next(iter(values)) for _, values in sorted(captions.items()) if len(values) == 1)
        # An extras page may be the only group of unconditional playlist jumps.
        # Prefer the unique target of the episode headings in that case.
        authored = {c.playlist for c in menu_titles if c.start and c.usable}
        feature = switch.regular if switch else (authored.pop() if len(authored) == 1 else "")
        # A grid can supply missing names but must never drive selection or NC extraction.
        if grids and not switch and not any(t.start for t in menu_titles):
            choices = tuple(dict.fromkeys(grids))
            if len({(t.playlist, t.start) for t in choices}) == len(choices):
                menu_titles += choices
        variant = (replacement_episode(switch, menu_titles, chapters or {}, playlists or {})
                   if switch and switch.episode else None)
        # A preview without text must never drive selection, NC extraction or naming.
        for key, images in sorted(artwork.items(), reverse=True):
            if key in captions or len(images) != 1:
                continue
            image = next(iter(images.values()))
            if not any(t.playlist == image.playlist and (
                    not image.start or not t.start or t.start < image.end and image.start < t.end)
                       for t in menu_titles):
                menu_titles += (image,)
        return Navigation(menu, tuple(dict.fromkeys(sequences)), tuple(dict.fromkeys(groups)), feature=feature,
                          menu_labels=menu_labels, menu_titles=menu_titles, variant=variant,
                          alternate=switch.alternate if switch else "")
    except (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError):
        return Navigation()
