"""Read playlist choices from disc navigation without executing disc code."""

from bisect import bisect_left
from dataclasses import dataclass, field, replace
from pathlib import Path
import re
import struct
from unicodedata import normalize

import pycountry

from src.core import disc_files
from src.core.media_language import normalize_track_language
from .chapter import PTS_HZ
from .m2ts import M2TS
from .mpls import MPLS
from .menu_ocr import Line, caption_preview, numbered_preview
from .menu_text import (
    button_lines, button_preview, button_text, chapter_banner, chapter_button_text, check_ordinal, episode_headings,
    episode_tiles, item_heading,
    menu_vocabulary, ordinal_heading, panel_headings, program_caption, read_button_title, text_rows,
)
from .track_names import TrackName, commentary, menu_track_buttons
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
        return " ".join(filter(None, (self.episode_label, self.text)))

    @property
    def output_ordinal(self) -> str:
        """Keep fractional labels out of the integer episode IDs used by NC switches."""
        if self.episode:
            return str(self.episode)
        if self.episode_label and self.usable:
            match = re.search(r"([0-9]+)[.]([0-9]+)", normalize("NFKC", self.episode_label))
            if match and int(match[2]):
                return f"{int(match[1])}.{match[2].rstrip('0')}"
        return ""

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
    first_play: tuple[str, ...] = ()
    program: str = ""
    chapter_titles: tuple[MenuTitle, ...] = ()
    track_buttons: tuple[tuple[str, str, TrackName], ...] = ()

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


def _startup_prefix(commands):
    """Recover the first unconditional PlayPL before an unresolved title dispatch."""
    index = 0
    visited = set()
    while index < len(commands) // 12 and index not in visited:
        visited.add(index)
        op, dst, _ = struct.unpack_from(">III", commands, index * 12)
        if op == 0x22800000:
            return (f"{dst:05d}",)
        if op == 0x20810000:  # Goto a zero-based instruction after register initialization.
            index = dst
        elif op in (0, 0x50400001, 0x50000001):
            index += 1
        else:
            break
    return ()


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


def _mark_target(button, titles, objects, switch, chapters=None):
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
    # A chapter button may jump to the title when outside it, or link
    # directly to the same mark while playing that title.
    link = None
    if (len(commands) >= 3 and commands[-3][:2] == (0x48400300, 0x80000004)
            and commands[-2][0] == 0x21810000 and commands[-2][1] == commands[-3][2]
            and commands[-1][0] == 0x22050000):
        link = commands[-1][1]
        commands[-3:] = [commands[-2]]
    elif (len(commands) >= 3 and commands[-3][:2] == (0x48400200, 0x80000004)
          and commands[-2][0] == 0x22050000 and commands[-1][:2] == (0x21810000, commands[-3][2])):
        # The complementary layout links on equality, otherwise jumps to the title.
        link = commands[-2][1]
        commands[-3:] = [commands[-1]]
    registers = {}
    title = None
    # Conditional initialization has no known value. Discard the affected register.
    if len(commands) > 2 and commands[0][0] == 0x48400200 and commands[1][0] == 0x50400001:
        commands = commands[2:]
    for op, dst, src in commands:
        if op == 0x50400001:
            registers[dst] = src
        elif op == 0x50000001 and src == 0x8000000a:
            # PSR10 is the selected button id. Authoring tools often subtract the
            # first chapter button's id to obtain a zero-based playlist mark.
            registers[dst] = button["id"]
        elif op == 0x50000001 and src in registers:
            registers[dst] = registers[src]
        elif op in (0x50400003, 0x50400004) and dst in registers:
            registers[dst] += src if op == 0x50400003 else -src
        elif op == 0x21810000:
            title = dst
        elif op not in (0, 0x21010000, 0x21800000):
            return None
    if not registers or (link is not None and link not in registers):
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
        if op in (0x42820000, 0x42020000, 0x42810000) and src in values:
            playlist = values.get(dst) if op == 0x42020000 else dst
            if playlist is None or not 0 <= values[src] < 65535:
                continue
            name, mark = f"{playlist:05d}", values[src]
            if op == 0x42810000:
                # PlayPLatPI addresses a PlayItem, not an entry in the mark table.
                chapter = (chapters or {}).get(name)
                if not chapter or mark >= len(chapter.timeline.items):
                    continue
                start = chapter.timeline.items[mark].start
                if start not in chapter.timeline.marks:
                    continue
                mark = chapter.timeline.marks.index(start)
            if link is None or mark == registers[link]:
                targets.add((name, mark))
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


def _linked_headings(pages, ocr=None):
    """An episode button can open a page containing only its chapters."""
    targets = {}
    tabs = {}
    for page in pages:
        for bog in page["bogs"]:
            for button in bog["buttons"]:
                # A menu can select different focus buttons based on the current
                # chapter while every branch opens the same destination page.
                links = {dst & 255 for op, _, dst in struct.iter_unpack(">III", button["commands"])
                         if op == 0x51c00003 and dst & 0x80000000}
                if len(links) != 1 or page["id"] in links:
                    continue
                dst = links.pop()
                lines = button_lines(button, page.get("lines", ()))
                headings = list(episode_headings(lines, in_button=True, ocr=ocr))
                if not headings and len(lines) == 1 and (ordinal := ordinal_heading(lines[0])):
                    headings = [ordinal]
                if not headings and len(lines) == 1:
                    text, _, _ = button_text(button, lines)
                    if text and not text.upper().endswith(" PLAY"):
                        tabs[page["id"], dst, button["x"], button["y"], text] = lines[0]
                elif not lines and page.get("source") and button.get("size"):
                    x, y = button["x"], button["y"]
                    w, h = button["size"]
                    tabs[page["id"], dst, x, y, ""] = Line("", 0, x, y, x + w, y + h, page["source"])
                for heading in headings:
                    entries = targets.setdefault(dst, {})
                    key = heading[2] or heading[4]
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


def _chapter_panels(lines, marks):
    """Associate multiple rows of chapter jumps with the heading above each column."""
    headings = panel_headings(lines)
    if not headings or len({h[1] for h in headings}) != len(headings):
        return {}
    centers = [(h[0].left + h[0].right) / 2 for h in headings]
    groups = {heading: set() for heading in headings}
    for button, target in marks:
        x = button["x"] + button.get("size", (0, 0))[0] / 2
        distances = [abs(x - center) for center in centers]
        nearest = min(distances)
        heading = headings[distances.index(nearest)]
        if distances.count(nearest) > 1 or nearest > 320 or not 0 < button["y"] - heading[0].bottom <= 200:
            return {}
        groups[heading].add(target)
    if not all(_contiguous(targets) for targets in groups.values()):
        return {}
    return groups


def _episode_items(timeline):
    """Chapter spans for long PlayItems separated only by short transitions or logos."""
    parts = [p for p in timeline.items if p.end - p.start >= 600 * PTS_HZ]
    if (len(parts) < 2 or parts[0].start > 30 * PTS_HZ or timeline.duration - parts[-1].end > 30 * PTS_HZ
            or any(b.start - a.end > 30 * PTS_HZ for a, b in zip(parts, parts[1:]))):
        return []
    marks = timeline.marks
    spans = []
    for part in parts:
        # The first jump can include a short logo with no second mark at its end.
        first = bisect_left(marks, part.start) if spans else 0
        if first == len(marks) or (spans and marks[first] != part.start):
            return []
        after = bisect_left(marks, part.end)
        if after <= first:
            return []
        spans.append((first, after))
    return spans


def _item_chapters(lines, marks, chapters, assigned, linked, ocr):
    """Verify individual episode buttons and sparse chapter panels against the source items."""
    for name in {name for _, (name, _) in marks}:
        if name not in chapters:
            continue
        spans = _episode_items(chapters[name].timeline)
        groups = []
        for first, after in spans:
            buttons = [(b, mark) for b, (playlist, mark) in marks if playlist == name and b.get("size")
                       and first <= mark < after]
            if buttons and min(mark for _, mark in buttons) == first:
                groups.append((first, after, buttons))
        previous = []
        for first, after, buttons in groups:
            if any((name, mark) in assigned for _, mark in buttons):
                continue
            targets = {mark for _, mark in buttons}
            if len(targets) == 1:
                # An episode index has one jump per item, sometimes plus Play All.
                if len(groups) != len(spans) or any(len({m for _, m in group}) > 1 for _, _, group in groups):
                    continue
                choices = []
                for button, _ in buttons:
                    # The highlighted area can be narrower than the printed title.
                    x, y = button["x"], button["y"]
                    w, h = button["size"]
                    boxes = [b for b in lines if x <= (b.left + b.right) / 2 < x + w
                             and y <= (b.top + b.bottom) / 2 < y + h]
                    if entry := item_heading(boxes, index=True, ocr=ocr):
                        choices.append(entry)
                heading = choices[0] if len(choices) == 1 else None
            else:
                # Some chapter panels omit intermediate marks. The heading above
                # the controls still belongs to exactly one complete PlayItem.
                left = min(b["x"] for b, _ in buttons)
                right = max(b["x"] + b["size"][0] for b, _ in buttons)
                top = min(b["y"] for b, _ in buttons)
                height = min(b["size"][1] for b, _ in buttons)
                vertical = max(b["x"] for b, _ in buttons) - left < 100
                if not vertical and max(b["y"] for b, _ in buttons) - top > 20:
                    continue
                low, high = (top, top + height // 2) if height >= 80 else (top - (115 if vertical else 68), top)
                rows = list(text_rows([b for b in lines if low <= (b.top + b.bottom) / 2 < high
                                       and left - 32 <= (b.left + b.right) / 2 < right + 32]))
                heading = item_heading(rows[-1], linked=linked, ocr=ocr) if rows else None
            if heading:
                # Two adjacent items only trigger a second OCR pass. Never
                # assign a new episode number from position alone.
                if len(previous) >= 2:
                    (a, end), (b, stop) = previous[-2:]
                    if a and b == a + 1 and stop == first and (end, stop) in spans:
                        heading = check_ordinal(heading, b + 1, ocr)
                line, number, text, score, label = heading
                previous.append((number, after))
                assigned.update((name, mark) for mark in targets)
                yield MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label)


def _printed_chapters(page, buttons, titles, objects, switch, linked=None, *, ocr=None, chapters=None, marks=None):
    """Match each heading with its row of chapter buttons, or the single chapter panel."""
    lines = page.get("lines", ())
    headings = list(episode_headings(lines, ocr=ocr))
    if not lines and not linked and not page.get("source"):
        return
    # A single readable heading does not necessarily describe the entire page.
    if marks is None:
        marks, _ = _page_targets(buttons, titles, objects, switch, chapters)
    if not marks:
        return
    xs, ys = zip(*[(b["x"], b["y"]) for b, _ in marks])
    single_panel = max(xs) - min(xs) < 160 or max(ys) - min(ys) < 20
    if single_panel and linked and (linked[2] or not headings and not linked[4]):
        # The inactive tabs can still display other episode names.
        headings = [linked]
    elif single_panel and len(headings) > 1:
        centered = [h for h in headings if min(xs) <= (h[0].left + h[0].right) / 2 <= max(xs)
                    and h[0].bottom <= min(ys)]
        if len(centered) == 1 and all(h in centered or h[0].right < min(xs) or h[0].left > max(xs)
                                      for h in headings):
            headings = centered
    if not headings and not linked:
        # A chapter menu can print only the episode number above a column
        # or to the left of each row. Require an explicit, unique ordinal.
        ordinals = [h for line in lines if (h := ordinal_heading(line))]
        if (len({h[1] for h in ordinals}) == len(ordinals) and
                (len(ordinals) == 1 and single_panel or len(ordinals) > 1 and not single_panel)):
            headings = [h for h in ordinals if h[0].left < min(xs) and
                        (not single_panel or 0 < min(ys) - h[0].bottom < 160)]
    by_heading = _chapter_panels(lines, marks) if not headings and not linked else {}
    for button, target in (marks if headings else ()):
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

    if chapters and lines and len(assigned) < len(marks):
        yield from _item_chapters(lines, marks, chapters, assigned, linked, ocr)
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


def _shared_episode_titles(titles, chapters):
    """Project separate episode buttons onto an identical play-all sequence."""
    clips = {}
    for title in titles:
        if title.start or not title.text or title.playlist not in chapters:
            continue
        chapter = chapters[title.playlist]
        timeline = chapter.timeline
        start, end = timeline.trim_edges(0, timeline.duration)
        for clip, part in zip(chapter.in_out_time, timeline.items):
            if (part.start, part.end) == (start, end) and end - start >= 600 * PTS_HZ:
                clips.setdefault(clip, []).append(title)
    if len(clips) < 2:
        return
    for name, chapter in chapters.items():
        spans = _episode_items(chapter.timeline)
        if not spans or any(t.playlist == name and t.start for t in titles):
            continue
        episodes = [clip for clip in chapter.in_out_time if clip[2] - clip[1] >= 600 * 45000]
        if len(set(episodes)) != len(spans) or any(len(clips.get(clip, ())) != 1 for clip in episodes):
            continue
        for clip, (first, after) in zip(episodes, spans):
            yield replace(clips[clip][0], playlist=name, start=first + 1, end=after + 1)


def _grid_chapters(tiles, chapters):
    """Match a complete episode index to a unique run of chapter-aligned PlayItems."""
    commands = [button["commands"] for button, *_ in tiles]
    offsets = None
    if all(len(raw) == 12 for raw in commands):
        # Each link selects a consecutive tab on the same destination page.
        links = [struct.unpack(">III", raw) for raw in commands]
        if any(op != 0x51c00003 or not dst & src & 0x80000000 for op, dst, src in links):
            return
        if len({(dst - i, src) for i, (_, dst, src) in enumerate(links)}) != 1:
            # Paired edits can open different chapter pages. Each tile must
            # still point to a distinct page/button and a full source item.
            if any(number for _, number, *_ in tiles) or len(set(links)) != len(links):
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
    plays = [(op, dst) for op, dst, _ in body if op >> 24 & 31 == 2]
    if len(plays) != 1:
        # PlayPL and PlayPLatMK may differ only in where the same title begins.
        if ({op for op, _ in plays} == {0x22800000, 0x42820000}
                and len({dst for _, dst in plays}) == 1 and plays[0][1] <= 99999):
            return (f"{plays[0][1]:05d}",)
        return ()
    # A setup script may branch around language/subtitle initialization, but
    # the sole immediate PlayPL still identifies the only possible destination.
    for op, dst, _ in body:
        if op == 0x22800000 and dst <= 99999:
            return (f"{dst:05d}",)
    # Some titles set the initial audio stream before loading the title number.
    if (len(body) >= 4 and body[0][0] == 0x48400200 and body[1][0] == 0x20810000
            and body[2][0] == 0x51c00001 and 4 <= body[1][1] < len(body)
            and all(op in (0, 0x50400001) for op, _, _ in body[3:body[1][1]])):
        # Ignore the entire optional initialization block. Only registers
        # written after the join have a known value on both paths.
        body = body[body[1][1]:]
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


def _menu_pages(bdmv, main, item, check_canceled, ocr):
    # IG can be multiplexed with the menu background or stored on a SubPath.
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


def _commentary_group(page, buttons, ocr, background=None):
    """A heading may be printed once above several stacked episode shortcuts."""
    pattern = menu_vocabulary().get("episode")
    if not pattern or not ocr or not ocr.enabled:
        return
    lines = page.get("lines", ())
    header = previous = None
    for button in sorted(buttons, key=lambda b: (b["y"], b["x"])):
        if not button.get("size") or not button["commands"]:
            continue
        boxes = button_lines(button, lines)
        number = "".join(line.text.strip() for line in sorted(boxes, key=lambda line: line.left))
        if header:
            gap = button["y"] - previous["y"] - previous["size"][1]
            if (abs(button["x"] - previous["x"]) > 8 or abs(button["size"][0] - previous["size"][0]) > 8
                    or not -4 <= gap <= button["size"][1]):
                header = None
        if len(boxes) == 2 and commentary(boxes[0].text) and boxes[0].bottom <= boxes[1].top + 4:
            header, previous = boxes[0], button
            continue
        match = re.fullmatch(pattern, normalize("NFKC", number), re.I)
        if not match or match[3] or len(boxes) > 3:
            header = None
            continue
        if not header and background is not None:
            w, h = button["size"]
            mid, y = button["x"] + w // 2, button["y"]
            pad = background.width // 5
            if not h or y < 2 * h:
                continue
            region = background.crop((mid - pad, y - round(h * 2.6), mid + pad, y - h // 4))
            titles = [l for l in ocr.read(region) if commentary(l.text)]
            if len(titles) == 1:
                header = titles[0]
        if header:
            line = replace(boxes[0], left=min(b.left for b in boxes), right=max(b.right for b in boxes))
            preview = numbered_preview(None, header, line)
            yield button, f"{header.text} {number}", min(header.score, *(l.score for l in boxes)), preview
            previous = button


def _still_gallery_titles(bdmv, main, pages, galleries, titles, objects, chapters, chapter_buttons, check_canceled, ocr):
    """Resolve a gallery heading above category buttons that all jump into the same slideshow."""
    for index, item in enumerate(main["PlayItems"]):
        if item["OUTTime"] - item["INTime"] > 2 * 45000:
            continue
        try:
            # Different menu stills may reuse page and button IDs. Keep their targets local.
            panels = pages if not index else _menu_pages(bdmv, main, item, check_canceled, ocr)
            background = None
            for page in panels:
                buttons = [b for group in page["bogs"] for b in group["buttons"]]
                marks, _ = _page_targets(buttons, titles, objects, chapters=chapters)
                for name in galleries:
                    group = [(b, t) for b, t in marks if t[0] == name and 0 <= t[1] < galleries[name]]
                    if len({target[1] for _, target in group}) < 2:
                        continue
                    first, target = min(group, key=lambda pair: pair[0]["y"])
                    width, height = first.get("size", (0, 0))
                    if target[1] or not height or not width:
                        continue
                    if index:
                        chapter_buttons.extend(_chapter_buttons(page, group, chapters, ocr))
                    if background is None:
                        background = ocr.background(bdmv, item)
                        if background is None:
                            break
                        # This still can also contain commentary links above the gallery selector.
                        for b, text, score, preview in _commentary_group(page, buttons, ocr, background):
                            target = _title_playlist(b, titles, objects)
                            if len(target) == 1 and target[0] in chapters:
                                yield MenuTitle.from_ocr(target[0], text, score, preview)
                    # The heading can be painted into the video instead of the IG overlay.
                    center, y = first["x"] + width // 2, first["y"]
                    pad = background.width // 5
                    region = background.crop((center - pad, y - round(height * 2.6), center + pad, y - height // 4))
                    matches = [line for line in ocr.read(region) if re.fullmatch(
                        menu_vocabulary().get("gallery_heading", ""), normalize("NFKC", line.text), re.I)]
                    if len(matches) == 1:
                        line = matches[0]
                        yield MenuTitle.from_ocr(name, line.text, line.score, caption_preview(matches))
        except (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError):
            # A broken extras page must leave the first menu and its playback choices intact.
            continue


def _gallery_titles(pages, playlists, objects, menu_titles):
    """Resolve a gallery selector that adds the chosen episode index to a base playlist."""
    scripts = set()
    for page in pages:
        for group in page["bogs"]:
            for b in group["buttons"]:
                if len(b["commands"]) != 12:
                    continue
                op, _, target = struct.unpack(">III", b["commands"])
                if op == 0x51c00003 and target & 0x80000000 and any(
                        line.text.upper() == "SCRIPT" and line.score >= .92
                        for line in button_lines(b, page.get("lines", ()))):
                    scripts.add(target & 0x7fffffff)
    titles = sorted((t for t in menu_titles if t.start), key=lambda t: t.start)
    if len({t.playlist for t in titles}) != 1:
        titles = []
    for page in pages:
        if page["id"] not in scripts:
            continue
        choices = {}
        for group in page["bogs"]:
            # The visible button sets the index. A second button in the same
            # group computes the target and jumps to the shared movie object.
            buttons = group["buttons"]
            if len(buttons) != 2 or len(buttons[0]["commands"]) < 12:
                continue
            op, index_reg, index = struct.unpack_from(">III", buttons[0]["commands"])
            commands = list(struct.iter_unpack(">III", buttons[1]["commands"]))
            if op != 0x50400001 or len(commands) < 3:
                continue
            assign, reg, base = commands[0]
            jump, obj, _ = commands[-1]
            if (assign != 0x50400001 or commands[1] != (0x50000003, reg, index_reg)
                    or any(o != 0x50400001 or r == reg for o, r, _ in commands[2:-1])
                    or jump != 0x21800000 or obj >= len(objects)):
                continue
            players = [(o, r) for o, r, _ in struct.iter_unpack(">III", objects[obj]) if o >> 24 & 31 == 2]
            name = f"{base + index:05d}"
            playlist = playlists.get(name)
            if (players != [(0x42010000, reg)] or not playlist or len(playlist.items) < 2
                    or any(i.end - i.start > 45000 for i in playlist.items)):
                continue
            lines = [line for line in button_lines(buttons[1], page.get("lines", ()))
                     if line.text.upper() not in ("TITLE", "EPISODE") and any(c.isalpha() for c in line.text)]
            if index in choices:
                return
            choices[index] = name, lines
        if len(choices) < 2 or sorted(choices) != list(range(len(choices))):
            continue
        if len({name for name, _ in choices.values()}) != len(choices):
            continue
        for index, (name, lines) in choices.items():
            if len(lines) == 1:
                line = lines[0]
                yield MenuTitle.from_ocr(name, line.text, line.score, caption_preview(lines), episode_label="Script")
            elif len(choices) == len(titles):
                title = titles[index]
                yield replace(title, playlist=name, start=0, end=0, episode=0,
                              episode_label=" ".join(filter(None, ("Script", title.episode_label))))


def _page_targets(buttons, titles, objects, switch=None, chapters=None):
    """Resolve each mark once. Distinguish a track list from a chapter selector."""
    marks = [(b, target) for b in buttons if (target := _mark_target(b, titles, objects, switch, chapters))]
    starts = {}
    if not switch and len(marks) > 1 and all(mark == 0 for _, (_, mark) in marks):
        for button, (name, _) in marks:
            # The mark register alone cannot disambiguate two PlayPL branches.
            route, obj = _route(button["commands"], titles)
            if obj is not None and obj < len(objects):
                route, _ = _route(objects[obj], titles)
            if route == (name,):
                starts[button["id"]] = name
    return marks, starts if len(set(starts.values())) > 1 else {}


def _chapter_buttons(page, marks, chapters, ocr):
    """A set of different mark numbers on one playlist identifies chapter buttons."""
    if not chapters or not page.get("source"):
        return
    targets = {}
    for _, (name, number) in marks:
        targets.setdefault(name, set()).add(number)
    for button, (name, number) in marks:
        if len(targets[name]) < 2 or name not in chapters or not 0 <= number < len(chapters[name].timeline.marks):
            continue
        reading = chapter_button_text(button, page, ocr)
        if reading is None:
            continue
        text, score, preview = reading
        if text or preview:
            # Prefer a chapter panel over an episode shortcut to the same mark.
            adjacent = number - 1 in targets[name] or number + 1 in targets[name]
            yield MenuTitle.from_ocr(name, text, score, preview, number + 1, number + 2), adjacent


def _chapter_captions(chapters, buttons, headings):
    """Keep mark labels separate from program names and episode selection evidence."""
    candidates = {}
    shortcuts = {}
    for title, adjacent in buttons:
        mapping = candidates if adjacent else shortcuts
        mapping.setdefault((title.playlist, title.start), set()).add(title)
    for key, values in shortcuts.items():
        candidates.setdefault(key, values)
    segments = {}
    for title in headings:
        if title.playlist not in chapters:
            continue
        timeline = chapters[title.playlist].timeline
        if title.start:
            # An episode heading names only its opening chapter.
            key = title.playlist, title.start
            if not any(value.heading for value in candidates.get(key, ())):
                candidates[key] = {title}
        elif len(timeline.items) == 1 and len(timeline.marks) == 1 and timeline.marks[0] == 0:
            clip = timeline.items[0]
            segments.setdefault((clip.stem, clip.source_in), []).append((clip.end, title))
            candidates.setdefault((title.playlist, 1), {title})

    if segments:
        for name, chapter in chapters.items():
            timeline = chapter.timeline
            if len(timeline.marks) < 2:
                continue
            _, trimmed_end = timeline.trim_edges(0, timeline.duration)
            item = 0
            for index, start in enumerate(timeline.marks):
                while item < len(timeline.items) and timeline.items[item].end <= start:
                    item += 1
                if item == len(timeline.items):
                    break
                clip = timeline.items[item]
                end = timeline.marks[index + 1] if index + 1 < len(timeline.marks) else trimmed_end
                # Separate track playlists sometimes stop a frame or two before the
                # next track. Require the exact same source and start, and never cross it.
                matches = {t for length, t in segments.get((clip.stem, clip.source_in + start - clip.start), ())
                           if start + length <= clip.end and 0 <= end - start - length <= PTS_HZ // 10}
                if matches:
                    candidates.setdefault((name, index + 1), matches)
    for (name, start), values in sorted(candidates.items()):
        title = _unique_caption(values)
        if title:
            yield replace(title, playlist=name, start=start, end=start + 1)


def _popup_titles(bdmv, playlists, known, titles, objects, check_canceled, ocr, chapters, chapter_buttons):
    """Read otherwise unnamed extras from their shared pop-up menu, without changing playback order."""
    groups = {}
    for name, playlist in playlists.items():
        for kind, windows in playlist.subpaths:
            if kind == 3 and windows:
                groups.setdefault(windows[0][0], set()).add(name)
    candidates = set().union(*groups.values()) - known
    for names in groups.values():
        missing = names - known
        if len(names) < 2 or not missing:
            continue
        if check_canceled:
            check_canceled()
        try:
            main = MPLS(bdmv / "PLAYLIST" / (min(missing) + ".mpls"), strict=False).data["PlayList"]
            pages = list(_menu_pages(bdmv, main, main["PlayItems"][0], check_canceled, ocr))
            for page in pages:
                buttons = [b for g in page["bogs"] for b in g["buttons"]]
                marks, starts = _page_targets(buttons, titles, objects, chapters=chapters)
                chapter_buttons.extend(_chapter_buttons(page, marks, chapters, ocr))
                for button in buttons:
                    name = starts.get(button["id"])
                    if not name:
                        route = _title_playlist(button, titles, objects)
                        if not route:
                            continue
                        name = route[0]
                    if name not in candidates:
                        continue
                    text, score, preview = program_caption(button, page, ocr, pages if starts else ())
                    if text or preview:
                        yield MenuTitle.from_ocr(name, text, score, preview)
        except (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError):
            # An optional pop-up stream must not invalidate the top menu.
            continue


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


def _branch_menus(bdmv, commands, playlists, check_canceled, titles, objects):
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
    # A computed destination can depend entirely on the player's current state.
    # Its always-on IG streams still identify menus, but not a unique top menu.
    candidates = names.intersection(playlists)
    for name in sorted(candidates or playlists):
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
    menu = _choose_menu_branch(verified, titles, objects) if candidates else ""
    return menu, tuple(verified)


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


def _menu_program(pages):
    """Only the landing page can identify the disc as a whole."""
    lines = next(([normalize("NFKC", l.text).strip().upper() for l in page["lines"] if l.score >= .92]
                  for page in pages if len(page.get("lines", ())) >= 3), [])
    if any(re.search(r"\(\s*BONUS DISC\s*\)$", s) for s in lines) or "AR/DB RUSH VIDEO" in lines:
        return "bonus"
    # A numbered track list can look like an episode index. Require positive
    # concert/music controls, not just a short or regularly divided timeline.
    songs = [s for s in lines if re.match(r"^\d{1,2}[.]\D", s)]
    if ("SET LIST" in lines or sum("MUSIC VIDEO" in s for s in lines) >= 3
            or len(songs) >= 6 and ("TOTAL PLAY ALL" in lines or any(re.search(r"\bLIVE 20\d\d\b", s) for s in lines))):
        return "music"
    return ""


def _unique_caption(values):
    """Reconcile repeated readings only when their navigation spans agree."""
    if len(values) == 1:
        return next(iter(values))
    if len({(t.end, t.episode) for t in values}) != 1:
        return None
    # A matched disc glyph is exact. OCR can vary in punctuation or kana size.
    exact = [t for t in values if t.confidence_percent is None]
    if len(exact) == 1:
        return exact[0]
    reliable = [t for t in values if t.usable]
    if len(reliable) == 1:
        return reliable[0]
    # No safe filename, but the user can still inspect the actual button.
    best = max(values, key=lambda t: (bool(t.preview), t.confidence_percent or 0, t.heading))
    if best.preview:
        return MenuTitle(best.playlist, "", best.start, best.end, usable=False, preview=best.preview)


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

        # Stop at the top menu so its own playback is not marked as startup material.
        startup = ()
        if isinstance(first, int) and first < len(routes) and first != top:
            startup = follow(routes[first], {first, top}) or _startup_prefix(objects[first])
        top_playlists = follow(routes[top], {top})
        if len(top_playlists) == 1:
            menu = top_playlists[0]
        else:
            menu, branches = _branch_menus(bdmv, objects[top], playlists or {}, check_canceled, titles, objects)
            if not menu:
                return Navigation(first_play=startup, menu_labels=tuple((k, "Interactive menu") for k in branches))
        main = MPLS(bdmv / "PLAYLIST" / (menu + ".mpls"), strict=False).data["PlayList"]
        pages = list(_menu_pages(bdmv, main, main["PlayItems"][0], check_canceled, ocr))
        direct = False
        # A menu-less disc can forward Top Menu and First Playback to the very
        # same title. Its pop-up track selects chapters while the feature plays.
        if (menu in startup and len(objects[top]) == 12 and objects[top][:4] == struct.pack(">I", 0x21810000)
                and routes[top][1] == routes[first][1]):
            if pages:
                direct = all(page["popup"] for page in pages)
            else:
                # A damaged menu stream is not evidence of direct playback.
                items = main["PlayItems"]
                direct = not any(i["STNTable"]["PrimaryIGStreamEntries"] for i in items)
        linked = {} if direct else _linked_headings(pages, ocr)
        switch = credit_switch(pages, first, titles, objects)
        sequences = []
        groups = []
        labels = {}
        captions = {}
        artwork = {}
        grids = []
        programs = []
        chapter_buttons = []

        def remember(caption):
            key = caption.playlist, caption.start
            if caption.text or (caption.episode_label and caption.confidence_percent):
                captions.setdefault(key, set()).add(caption)
            elif caption.preview:
                artwork.setdefault(key, {})[caption.preview] = caption

        for page in pages:
            choices = []
            buttons = [button for bog in page["bogs"] for button in bog["buttons"]]
            marks, starts = _page_targets(buttons, titles, objects, switch, chapters)
            chapter_buttons.extend(_chapter_buttons(page, marks, chapters, ocr))
            if direct:
                continue
            commentaries = {b["id"]: (text, score, preview)
                            for b, text, score, preview in _commentary_group(page, buttons, ocr)}
            targets = {button["id"]: target for button, target in marks}
            if chapters and (tiles := episode_tiles(buttons, page.get("lines", ()))):
                grids.extend(_grid_chapters(tiles, chapters))
            for caption in _printed_chapters(page, buttons, titles, objects, switch, linked.get(page["id"]),
                                             ocr=ocr, chapters=chapters, marks=marks):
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
                    if len(sequence) == 1 and starts.get(button["id"]) == name and page.get("source"):
                        programs.append((name, button, page))
                    mark = targets.get(button["id"])
                    if (mark and mark[1] == 0 and button["commands"][-12:-8] == struct.pack(">I", 0x22050000)
                            and chapters and name in chapters and not _episode_items(chapters[name].timeline)):
                        mark = None
                    text, label, score = button_text(
                        button, page.get("lines", ()), mark[1] if mark else None, ocr=ocr)
                    preview = ""
                    if not mark and len(sequence) == 1 and button["id"] in commentaries:
                        text, score, preview = commentaries[button["id"]]
                        label = "Audio commentary" if score >= .92 else ""
                    elif not mark and len(sequence) == 1 and not (text or button.get("text")):
                        if recovered := read_button_title(button, page, ocr):
                            text, label, score, preview = recovered
                    label = button.get("label") or label
                    if label:
                        labels.setdefault(name, set()).add(label)
                    # Chapter controls and generic navigation labels are not feature names.
                    if button.get("text") and not mark:
                        remember(MenuTitle(name, button["text"], preview=button_preview(button, page)))
                    elif text and (label or button.get("text") or len(sequence) == 1):
                        remember(MenuTitle.from_ocr(name, text, score, preview or button_preview(button, page)))
                    elif not mark and len(sequence) == 1 and not button_lines(button, page.get("lines", ())):
                        remember(MenuTitle(name, "", usable=False, preview=button_preview(button, page)))
                    if len(sequence) > 1:
                        sequences.append(sequence)
            if choices:
                choices.sort(key=lambda choice: choice[:2])
                groups.append(tuple(dict.fromkeys(name for _, _, name in choices)))
        # A SetStream followed by JumpTitle addresses that playlist, not necessarily the main one.
        selections = []
        for button, slot, label in menu_track_buttons(pages, ocr):
            route = follow(_route(button["commands"], titles), {top})
            if len(route) == 1:
                selections.append((route[0], slot, label))
            elif not any(op >> 24 & 31 in (1, 2) for op, _, _ in struct.iter_unpack(">III", button["commands"])):
                selections.append(("", slot, label))
        track_buttons = tuple(selections)
        if direct:
            return Navigation(feature=menu, program="direct", track_buttons=track_buttons,
                              first_play=tuple(n for n in startup if n != menu),
                              chapter_titles=tuple(_chapter_captions(chapters, chapter_buttons, ())))
        if ocr and ocr.enabled and playlists:
            known = {name for name, _ in captions} | {menu}
            # Still galleries have a separate entry mark for each one-frame item.
            stills = {name: len(p.items) for name, p in playlists.items()
                      if name not in known and chapters and name in chapters and len(p.items) > 1
                      and p.chapters == len(p.items) and all(0 < i.end - i.start <= 4500 for i in p.items)
                      and chapters[name].timeline.marks == [i.start for i in chapters[name].timeline.items]}
            if stills:
                for caption in _still_gallery_titles(bdmv, main, pages, stills, titles, objects, chapters,
                                                     chapter_buttons, check_canceled, ocr):
                    remember(caption)
                    known.add(caption.playlist)
            for caption in _popup_titles(bdmv, playlists, known, titles, objects, check_canceled, ocr, chapters,
                                         chapter_buttons):
                remember(caption)
        # Shared pop-ups can contain clean lettering where the top menu shows
        # only selection highlights or an artist credit over a video background.
        named = {name for name, _ in captions}
        for name, button, page in programs:
            if name not in named:
                text, score, preview = program_caption(button, page, ocr, pages)
                remember(MenuTitle.from_ocr(name, text, score, preview))
        menu_labels = tuple((name, next(iter(values))) for name, values in labels.items() if len(values) == 1)
        menu_titles = tuple(t for _, values in sorted(captions.items()) if (t := _unique_caption(values)))
        # An extras page may be the only group of unconditional playlist jumps.
        # Prefer the unique target of the episode headings in that case.
        authored = {c.playlist for c in menu_titles if c.start and c.usable}
        feature = switch.regular if switch else (authored.pop() if len(authored) == 1 else "")
        # A grid can supply missing names but must never drive selection or NC extraction.
        if grids and not switch and not any(t.start for t in menu_titles):
            choices = tuple(dict.fromkeys(grids))
            if len({(t.playlist, t.start) for t in choices}) == len(choices):
                menu_titles += choices
        if chapters:
            menu_titles += tuple(_shared_episode_titles(menu_titles, chapters))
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
        if playlists:
            named = {t.playlist for t in menu_titles}
            galleries = tuple(t for t in _gallery_titles(pages, playlists, objects, menu_titles)
                              if t.playlist not in named)
            menu_titles += galleries
            menu_labels += tuple((t.playlist, "Script gallery") for t in galleries)
        return Navigation(menu, tuple(dict.fromkeys(sequences)), tuple(dict.fromkeys(groups)), feature=feature,
                          first_play=startup, program=_menu_program(pages),
                          chapter_titles=tuple(_chapter_captions(chapters or {}, chapter_buttons, menu_titles)),
                          menu_labels=menu_labels, menu_titles=menu_titles, variant=variant,
                          track_buttons=track_buttons,
                          alternate=switch.alternate if switch else "")
    except (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError):
        return Navigation()
