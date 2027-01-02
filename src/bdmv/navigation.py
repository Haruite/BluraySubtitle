"""Read playlist choices from disc navigation without executing disc code."""

from bisect import bisect_left
from dataclasses import dataclass, field, replace
from pathlib import Path
import re
import struct
from unicodedata import combining, normalize

import pycountry

from src.core import disc_files
from src.core.disc_options import PlayerPreferences
from src.core.media_language import normalize_track_language
from .auto_selection import compilation_parts
from .chapter import PTS_HZ, interleaved_programs, scene_starts, source_ranges, transition_starts
from .hdmv import PSR
from .inspection import CONTROL_ERRORS, DiscInfo, MenuAction, inspect_disc, navigation_checks
from .project_resources import bdj_features, label_role, menu_background
from .m2ts import M2TS
from .mpls import MPLS
from .menu_ocr import (
    Line, band_preview, caption_image, caption_preview, numbered_preview, vertical_chapter, vertical_option,
)
from .menu_text import (
    audio_row_title, button_lines, button_ordinal, button_preview, button_text, chapter_banner, chapter_button_text,
    chapter_card_labels, chapter_counters, chapter_grid_labels, chapter_headings, chapter_label, chapter_label_areas,
    aligned_heading, bilingual_column_title, chapter_panel_heading, chapter_strip_labels, cursor_chapter_panel,
    centered_episode, check_ordinal, column_counters, column_tab_title, cursor_captions,
    content_label, counter_heading, counter_pictures, credit_grid_labels, numbered_cursor, numbered_pictures, numbered_still_title,
    episode_button, episode_headings, quoted_item_captions, quoted_panel_title, quoted_program_captions,
    selector_heading, selector_labels, still_button_caption, submenu_heading,
    stacked_column_headings, stacked_selector,
    episode_tiles, extra_button_rows, extra_row_heading, numbered_extras,
    item_button_title, item_counters, item_heading, menu_vocabulary, numbered_caption, ordinal_heading, paged_button_titles,
    paired_panel_title, paired_row_headings, panel_footer, panel_headings, program_badges, program_caption, program_counters,
    angled_episode_cards, chapter_grid_heading, chapter_row_heading, chapter_screen_title, read_button_title, recheck_caption,
    short_program_labels, side_panel_caption, side_program_heading, thumbnail_captions,
    missing_play_line, option_markers, stacked_tab, submenu_extras, tab_counter, tab_heading, text_rows,
)
from .scan_cache import current_scan
from .track_names import TrackName, audio_choice_heading, commentary, episode_commentary_switch, menu_track_buttons
from .menu_versions import (
    EpisodeVariant, chapter_table, clean_episode_versions, credit_switch, episode_edits, interleaved_episodes,
    parallel_chapters, replacement_episode, switched_playlist,
)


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
    audio_drama: bool = False
    # A verified menu range can survive missing artwork or repeated episode numbers.
    indexed: bool = False
    unnumbered_insert: bool = False

    @classmethod
    def from_ocr(cls, playlist, text, score, preview, start=0, end=0, episode=0, episode_label=""):
        # Several consecutive counters can share a single chapter range.
        # Keep the entire label without treating later numbers as a title.
        if episode and episode_label and text.startswith("/"):
            parts = normalize("NFKC", episode_label + text).split("/")
            counters = [re.fullmatch(r"([^\W\d_]+)\s*(\d{1,4})", part.strip()) for part in parts]
            if all(m and m[1] == counters[0][1] and int(m[2]) == episode + i for i, m in enumerate(counters)):
                episode_label, text = episode_label + text, ""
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
        if self.episode_label:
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

    info: DiscInfo = field(default_factory=DiscInfo, compare=False, repr=False)
    menu_basis: str = ""
    random_menus: tuple[str, ...] = ()
    # Numbered top-menu jumps corroborated by the complete pop-up chapter index.
    episode_index: str = ""
    # Interactive branches that browse individual pictures, pending media verification.
    paged_stills: frozenset[str] = frozenset()

    @property
    def menu_playlists(self):
        return {self.menu, *(name for name, label in self.menu_labels if label == "Interactive menu")}

    def episode_sequence(self, name: str) -> tuple[str, ...]:
        for source in (self.sequences, self.groups):
            matches = [group for group in source if name in group]
            if matches:
                return max(matches, key=len)
        return ()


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


def _regional_startup(vm, first, menu, playlists):
    """Distinguish a consistent startup path from a region-specific silent stop."""
    if not isinstance(first, int) or not 0 <= first < len(vm.objects) or vm.initial.get(PSR + 20):
        return (), ""
    if not any(op & 31 == 8 and dst == PSR + 20 for op, _, _, _, dst, _ in vm.objects[first]):
        return (), ""
    prefixes = set()
    rejected = set()
    for region in (1, 2, 4):
        route = vm.trace(first, title=65535, initial={PSR + 20: region}, stop_playlists={menu})
        if route.uncertain:
            return (), ""
        if route.names and route.names[-1] == menu:
            prefixes.add(route.names[:-1])
        else:
            rejected.add(route.names)
    if len(prefixes) != 1:
        return (), ""
    names, = prefixes
    if not all(n in playlists and playlists[n].duration <= 60 * 45000
               and all(t.slot in ("V1", "A1") for item in playlists[n].items for t in item.tracks)
               for n in names):
        return (), ""
    # A region check may send unsupported players directly to one
    # video-only warning instead of ever reaching the menu.
    if len(rejected) == 1:
        target, = rejected
        if len(target) == 1 and target[0] not in names and target[0] in playlists:
            card = playlists[target[0]]
            if (len(card.items) == 1 and card.chapters <= 1 and 0 < card.duration <= 90 * 45000
                    and [t.slot for t in card.items[0].tracks] == ["V1"]):
                return names, target[0]
    return names, ""


def _entry_index(chapter, mark):
    mapping = getattr(chapter, "mark_chapters", None)
    if mapping is None or mark is None:
        return mark
    return mapping[mark] if 0 <= mark < len(mapping) else None


def _mark_target(button, titles, objects, switch, chapters=None):
    """Resolve chapter buttons which use an immediate mark or pass it in a GPR."""
    commands = list(struct.iter_unpack(">III", button["commands"]))
    if len(commands) == 1 and commands[0][0] == 0x42c20000:
        _, name, mark = commands[0]
        name = f"{name:05d}"
        index = _entry_index((chapters or {}).get(name), mark)
        return (name, index) if index is not None else None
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
    # Conditional moves can save the current stream settings before
    # the unconditional mark and title. None of the saved values is known.
    offset = 0
    while (offset + 2 < len(commands) and commands[offset][0] in (0x48400200, 0x48400600)
           and commands[offset + 1][0] in (0x50400001, 0x50000001, 0x50400009)):
        offset += 2
    commands = commands[offset:]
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
            chapter = (chapters or {}).get(name)
            if op == 0x42810000:
                # PlayPLatPI addresses a PlayItem, not an entry in the mark table.
                if not chapter or mark >= len(chapter.timeline.items):
                    continue
                start = chapter.timeline.items[mark].start
                if start not in chapter.timeline.marks:
                    continue
                mark = chapter.timeline.marks.index(start)
                if link is not None and mark != _entry_index(chapter, registers[link]):
                    continue
            else:
                if link is not None and mark != registers[link]:
                    continue
                mark = _entry_index(chapter, mark)
            if mark is not None:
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


def _chapter_page(buttons, titles, objects, page=None, chapters=None):
    """A static caption belongs to the chapter buttons on its own page."""
    headings = {}
    targets = set()
    for button in buttons:
        text = button.get("text", "")
        if not button["commands"] and len(text) > 2 and (ord(text[0]), ord(text[-1])) in (
                (0x300c, 0x300d), (0x300e, 0x300f)):
            headings[text[1:-1].strip()] = button
        elif target := _mark_target(button, titles, objects, None, chapters):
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
        counters = chapter_counters(page.get("lines", ()))
        for bog in page["bogs"]:
            for button in bog["buttons"]:
                # A menu can select different focus buttons based on the current
                # chapter while every branch opens the same destination page.
                links = {dst & 255 for op, _, dst in struct.iter_unpack(">III", button["commands"])
                         if op == 0x51c00003 and dst & 0x80000000}
                # A focus command can activate a second button which
                # switches pages. Use only a traced target and the
                # explicit number printed on this button.
                if (not links and button.get("page_link") is not None and len(button["commands"]) == 12
                        and int.from_bytes(button["commands"][:4], "big") == 0x51c00003):
                    lines = button_lines(button, page.get("lines", ()))
                    if len(lines) == 1 and (ordinal := ordinal_heading(lines[0])) and ordinal[3] >= .92:
                        targets.setdefault(button["page_link"], {})[ordinal[4]] = ordinal
                    continue
                if len(links) != 1 or page["id"] in links:
                    continue
                # A transition page can automatically open the chapter panel.
                # Use its traced destination so an inactive tab cannot name the panel.
                dst = button.get("page_link", links.pop())
                lines = button_lines(button, page.get("lines", ()))
                headings = list(episode_headings(lines, in_button=True, ocr=ocr))
                if not headings and len(lines) == 2:
                    upper, lower = sorted(lines, key=lambda line: line.top)
                    ordinal = ordinal_heading(upper)
                    if ordinal and upper.bottom <= lower.top and not numbered_caption(lower.text):
                        headings = [counter_heading(upper, ordinal[1], lower)]
                    # An unnumbered special beside a numbered episode
                    # can have a smaller phonetic guide over its title.
                    if (not headings and lower.score >= .92 and upper.top < lower.top < upper.bottom < lower.bottom
                            and lower.left < upper.left < upper.right < lower.right
                            and re.fullmatch(r"[A-Z]{2,5}\s+\S.+", lower.text)
                            and any(other is not button and other.get("page_link") is not None
                                    and other.get("x") == button.get("x")
                                    and any(numbered_caption(l.text) for l in button_lines(other, page.get("lines", ())))
                                    for g in page["bogs"] for other in g["buttons"])):
                        headings = [(replace(lower, preview=caption_preview([lower])), 0, lower.text, lower.score, "")]
                if not headings and counters and (heading := tab_heading(button, page, lines, counters, ocr)):
                    headings = [heading]
                if not headings and len(lines) <= 1:
                    ordinal = ordinal_heading(lines[0]) if lines else button_ordinal(button, page, ocr)
                    if not ordinal and lines and (pattern := menu_vocabulary().get("short_ordinal")):
                        match = re.fullmatch(pattern, lines[0].text)
                        if match and not match[3] and lines[0].score >= .92:
                            # Keep the crop within the tab. A wider retry
                            # would read its neighbour as the title.
                            ordinal = item_heading(lines)
                    if ordinal:
                        headings = [ordinal]
                # A word in place of the last episode number can be a
                # separate box on one side of the same reciprocal tab.
                if not headings and len(lines) == 2:
                    left, right = sorted(lines, key=lambda line: line.left)
                    if (left.text.isalpha() and abs(left.right - right.left) < (left.bottom - left.top) / 2
                            and max(left.top, right.top) < min(left.bottom, right.bottom)
                            and min(left.score, right.score) >= .92):
                        lines = [replace(left, text=left.text + right.text, right=right.right,
                                         top=min(left.top, right.top), bottom=max(left.bottom, right.bottom),
                                         score=min(left.score, right.score))]
                if not headings and len(lines) == 1:
                    text, _, _ = button_text(button, lines)
                    if text and not text.upper().endswith(" PLAY"):
                        tabs[page["id"], dst, button["x"], button["y"], text] = lines[0]
                elif not headings and not lines and page.get("source") and button.get("size"):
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
    # Previous and next can both lead to the other page of a two-page menu.
    # Require one reciprocal position even when OCR reads one arrow as a letter.
    reciprocal = {}
    for (source, target, x, y, text), line in tabs.items():
        if (target, source, x, y, text) in tabs:
            reciprocal.setdefault(target, {})[x, y, text] = line
    for target, choices in reciprocal.items():
        if len(choices) != 1:
            continue
        (_, _, text), line = next(iter(choices.items()))
        preview = caption_preview([line])
        if text or (preview and target not in targets):
            entries = targets.setdefault(target, {})
            entries.setdefault(text, (replace(line, preview=preview), 0, text, line.score, ""))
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


def _side_by_side_panels(headings, marks, chapters):
    """Match adjacent episode headers to their multi-row chapter controls."""
    if len(headings) < 2 or not chapters or len({name for _, (name, _) in marks}) != 1:
        return {}
    name = marks[0][1][0]
    if name not in chapters:
        return {}
    ordered = sorted(headings, key=lambda h: h[0].left)
    if not ordered[0][1] or any(b[1] != a[1] + 1 for a, b in zip(ordered, ordered[1:])):
        return {}
    centers = [(h[0].top + h[0].bottom) / 2 for h in ordered]
    if max(centers) - min(centers) > min(h[0].bottom - h[0].top for h in ordered):
        return {}
    groups = {h: set() for h in ordered}
    for button, target in marks:
        if not button.get("size"):
            continue
        w, h = button["size"]
        # The heading sits to the left of the controls in its panel.
        # An All Play button below the panels can duplicate the first jump.
        x = button["x"] + w / 2
        owner = next((t for t in reversed(ordered) if t[0].left < x), None)
        if owner:
            line = owner[0]
            if (abs(button["y"] + h / 2 - (line.top + line.bottom) / 2) <= 2 * h
                    or x < line.right and 0 <= button["y"] - line.bottom <= 2 * h):
                groups[owner].add(target)
    timeline = chapters[name].timeline
    next_mark = 0
    lengths = []
    for group in groups.values():
        if len(group) < 2 or not _contiguous(group) or min(group)[1] != next_mark:
            return {}
        next_mark += len(group)
        if next_mark > len(timeline.marks):
            return {}
        first, after = timeline.chapter_range(min(group)[1] + 1, next_mark + 1)
        lengths.append(after - first)
    if (next_mark < len(scene_starts(chapters[name])) or min(lengths) < 120 * PTS_HZ
            or max(lengths) > min(lengths) * 1.25):
        return {}
    return groups


def _episode_columns(columns, marks, name, timeline):
    spans = _episode_items(timeline)
    if len(spans) != len(columns):
        return
    entries = []
    covered = []
    parts = (p for p in timeline.items if p.end - p.start >= 600 * PTS_HZ)
    for (line, number, text, score, label), (first, after), part in zip(columns, spans, parts):
        center = (line.left + line.right) / 2
        buttons = [(b, mark) for b, (_, mark) in marks if b["x"] <= center < b["x"] + b["size"][0]]
        buttons.sort(key=lambda item: item[0]["y"])
        if len(buttons) < 3 or len({b["x"] for b, _ in buttons}) != 1:
            return
        top = buttons[0][0]
        if not top["y"] <= (line.top + line.bottom) / 2 < top["y"] + top["size"][1]:
            return
        jumps = [mark for _, mark in buttons]
        stop = first + len(jumps)
        if jumps != list(range(first, stop)) or stop not in (after, after - 1):
            return
        if stop < after and part.end - timeline.marks[stop] > 30 * PTS_HZ:
            return
        covered.extend(jumps)
        entries.append(MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label))
    if len(set(covered)) == len(marks):
        return entries


def _stacked_panels(lines, headings, marks, chapters, ocr):
    """Match parallel or stacked chapter lists to printed episode headings."""
    if len({n for _, (n, _) in marks}) != 1 or any(not b.get("size") for b, _ in marks):
        return
    name = marks[0][1][0]
    if name not in chapters or any(not h[1] or not h[2] for h in headings):
        return
    # A separate column per episode can omit its last, short preview.
    # Require the heading and every chapter jump to occupy the same
    # column, in the order of the actual PlayItems.
    columns = sorted(headings, key=lambda h: h[0].left)
    if len(columns) >= 2 and len(columns) + 1 == len(_episode_items(chapters[name].timeline)):
        # A finale may print just the episode number over its column.
        last = columns[-1][0]
        counters = [h for line in lines if line.left > last.right
                    and last.top <= (line.top + line.bottom) / 2 < last.bottom and (h := ordinal_heading(line))]
        if len(counters) == 1:
            columns.extend(counters)
    if (len(columns) >= 2 and len({h[1] - i for i, h in enumerate(columns)}) == 1
            and all(a[0].right <= b[0].left for a, b in zip(columns, columns[1:]))):
        entries = _episode_columns(columns, marks, name, chapters[name].timeline)
        if entries:
            yield from entries
            return
    ordered = sorted(headings, key=lambda h: h[0].top)
    for i in range(len(ordered) - 1):
        upper, lower = ordered[i:i + 2]
        if upper[0].bottom >= lower[0].top:
            return
        if lower[1] != upper[1] + 1:
            # Retry a clipped digit in isolation. Keep the original text
            # unless the bitmap itself confirms the adjacent ordinal.
            ordered[i] = check_ordinal(upper, lower[1] - 1, ocr)
            ordered[i + 1] = check_ordinal(lower, ordered[i][1] + 1, ocr)
    if any(b[1] != a[1] + 1 for a, b in zip(ordered, ordered[1:])):
        return
    # Adjacent panels can meet on a chapter boundary even if one
    # episode changes PlayItems mid-scene. Require distinct scene labels
    # per panel and either complete coverage or a short unlisted transition.
    rows = sorted(marks, key=lambda row: row[0]["y"])
    if max(b["x"] for b, _ in rows) >= min(b["x"] + b["size"][0] for b, _ in rows):
        return
    numbers = [i for _, (_, i) in rows]
    timeline = chapters[name].timeline
    if numbers[0] or numbers != sorted(set(numbers)) or numbers[-1] >= len(timeline.marks):
        return
    entries = []
    lengths = []
    end = len(timeline.marks)
    right = timeline.trim_edges(0, timeline.duration)[1]
    complete = numbers == list(range(bisect_left(timeline.marks, right)))
    while ordered:
        line, number, text, score, label = ordered.pop()
        group = []
        while rows and rows[-1][0]["y"] >= line.bottom:
            group.append(rows.pop())
        if len(group) < 3 or len({l.text for b, _ in group for l in button_lines(b, lines)
                                 if l.score >= .92 and chapter_label(l.text)}) < 2:
            return
        start = group[-1][1][1]
        last = group[0][1][1]
        left, right = timeline.chapter_range(start + 1, end + 1)
        if not (complete and end == last + 1) and (
                end != last + 2 or right - timeline.marks[last + 1] > 30 * PTS_HZ):
            return
        lengths.append(right - left)
        title = MenuTitle.from_ocr(name, text, score, line.preview or caption_preview([line]),
                                   start + 1, end + 1, number, label)
        entries.append(replace(title, indexed=True))
        end = start
    if not rows and min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.15:
        yield from reversed(entries)


def _panel_breaks(page, headings, marks, chapters):
    """Complete wrapped chapter grids separated by unlisted transition marks."""
    by_name = {}
    for button, (name, mark) in marks:
        if name in chapters and button.get("size"):
            by_name.setdefault(name, {}).setdefault(mark, []).append(button)
    for name, controls in by_name.items():
        timeline = chapters[name].timeline
        jumps = sorted(controls)
        starts = [0, *(b for a, b in zip(jumps, jumps[1:]) if b > a + 1)]
        if jumps[0] or len(starts) < 2 or jumps[-1] >= len(timeline.marks):
            continue
        # The number can be separate from a title with very low contrast.
        # Keep its original strip even when only the ordinal is legible.
        choices = {h[1]: h for line in page["lines"] if (h := ordinal_heading(line))}
        choices.update((h[1], h) for h in headings if h[1])
        entries = []
        lengths = []
        for start, end in zip(starts, [*starts[1:], len(timeline.marks)]):
            last = max(n for n in jumps if start <= n < end)
            if last - start < 2 or not 1 <= end - last - 1 <= 2:
                break
            left, right = timeline.chapter_range(start + 1, end + 1)
            if right - timeline.marks[last + 1] > 30 * PTS_HZ:
                break
            lengths.append(right - left)
            button = max(controls[start], key=lambda b: b["y"])
            x, y = button["x"], button["y"]
            w, h = button["size"]
            above = [v for v in choices.values() if abs(v[0].left - x) <= w
                     and 0 <= y - v[0].bottom <= h * 2]
            if len(above) != 1:
                break
            line, number, text, score, label = above[0]
            if not number or entries and number != entries[-1].episode + 1:
                break
            preview = line.preview
            if not text:
                edge = max(b["x"] + b["size"][0] for n in range(start, last + 1) for b in controls[n])
                preview = caption_preview([replace(line, right=edge, bottom=y)])
            entries.append(MenuTitle.from_ocr(name, text, score, preview, start + 1, end + 1, number, label))
        if (len(entries) == len(starts) and any(t.text for t in entries) and min(lengths) >= 600 * PTS_HZ
                and max(lengths) <= min(lengths) * 1.15):
            yield from entries


def _episode_items(timeline, *, include_intro=True, postroll=30, panel_starts=()):
    """Chapter spans for long PlayItems separated only by short transitions or logos."""
    parts = [p for p in timeline.items if p.end - p.start >= 600 * PTS_HZ]
    if (len(parts) < 2 or parts[0].start > 30 * PTS_HZ or timeline.duration - parts[-1].end > postroll * PTS_HZ
            or any(b.start - a.end > 30 * PTS_HZ for a, b in zip(parts, parts[1:]))):
        return []
    marks = timeline.marks
    # Some buttons skip the black lead-in at a join. Require one
    # jump per item, with all nonzero offsets agreeing on its length.
    delayed = False
    if len(parts) >= 3 and len(panel_starts) == len(parts) and panel_starts[0] == 0 and panel_starts[-1] < len(marks):
        offsets = [marks[i] - p.start for i, p in zip(panel_starts[1:], parts[1:])]
        offsets = [d for d in offsets if d]
        delayed = bool(offsets) and (0 < min(offsets) <= max(offsets) <= 2 * PTS_HZ
                                     and max(offsets) - min(offsets) <= PTS_HZ // 5)
    spans = []
    for part in parts:
        # The first jump can include a short logo with no second mark at its end.
        include_logo = include_intro and not spans
        first = 0 if include_logo else bisect_left(marks, part.start)
        if first == len(marks) or (not include_logo and marks[first] != part.start
                                   and not (delayed and first == panel_starts[len(spans)])):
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
        starts = sorted({mark for b, (key, mark) in marks if key == name and b.get("size")})
        spans = _episode_items(chapters[name].timeline, panel_starts=starts)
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
                ordinal = menu_vocabulary().get("short_ordinal")
                for button, _ in buttons:
                    boxes = button_lines(button, lines)
                    if boxes and ordinal and re.fullmatch(ordinal, boxes[0].text):
                        entry = item_heading(boxes, ocr=ocr)
                    else:
                        entry = episode_button(button, lines, ocr)
                    if entry:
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
                wrapped = not vertical and max(b["y"] for b, _ in buttons) - top > 20
                # A chapter panel can wrap onto two rows beneath a single
                # heading. Require every mark in the authored item.
                if wrapped and (len(targets) != after - first or len(groups) != len(spans)):
                    continue
                if all(b["size"][1] >= 2 * b["size"][0] for b, _ in buttons):
                    continue
                low, high = (top, top + height // 2) if height >= 80 else (top - (115 if vertical else 68), top)
                # A tall first button may include a non-selectable heading
                # above its chapter label. Require the complete item and
                # keep the heading outside the button's highlighted text.
                if vertical and len(targets) == after - first >= 3:
                    first_button = min(buttons, key=lambda pair: pair[1])[0]
                    if first_button["y"] == top and first_button["size"][1] >= 2 * height:
                        labels = button_lines(first_button, lines)
                        if labels and min(b.top for b in labels) >= top + height:
                            low, high = top, min(b.top for b in labels)
                rows = list(text_rows([b for b in lines if low <= (b.top + b.bottom) / 2 < high
                                       and left - 32 <= (b.left + b.right) / 2 < right + 32]))
                # A single OCR box can span a row of chapter labels.
                # Tall buttons can place it inside the heading band of
                # the current row as well as that of the following row.
                if rows and any(sum(other["y"] <= (line.top + line.bottom) / 2 < other["y"] + other["size"][1]
                                    and line.left <= other["x"] + other["size"][0] / 2 < line.right
                                    for other, _ in marks if other.get("size") and other["y"] < top) >= 3
                                for line in rows[-1]):
                    continue
                if rows and len(rows[-1]) == 1 and not vertical:
                    words = rows[-1][0].text.split()
                    if len(words) == len(targets) >= 3 and all(chapter_label(word) for word in words):
                        continue
                if wrapped and (not rows or not ordinal_heading(rows[-1][0])):
                    continue
                heading = item_heading(rows[-1], linked=linked, ocr=ocr) if rows else None
                if vertical and heading and not heading[1] and len(rows[-1]) == 1 and len(groups) > 1:
                    # An ordinal can be centered on a separate line above
                    # the title of each independently matched column.
                    caption = rows[-1][0]
                    upper = [h for line in lines if 0 <= caption.top - line.bottom <= height
                             and abs(line.left + line.right - caption.left - caption.right) <= height
                             and (h := ordinal_heading(line))]
                    if len(upper) == 1:
                        heading = counter_heading(upper[0][0], upper[0][1], caption)
                if vertical and not heading and len(targets) == after - first:
                    # A vertical chapter list can share its top boundary
                    # with the episode heading over the adjacent picture.
                    above = [b for b in lines if b.left >= right and top - 2 * height <= b.top < b.bottom <= top
                             and b.bottom - b.top >= height / 2 and b.right - b.left > 2 * height]
                    if len(above) == 1:
                        heading = item_heading(above, ocr=ocr)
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


def _paired_rows(lines, marks, chapter, pages, ocr):
    """Match two printed rows to the feature items, allowing a short black lead-in."""
    timeline = chapter.timeline
    if (len(timeline.items) not in (2, 3) or len(marks) < 8 or len(marks) != len(timeline.marks) - 1
            or timeline.marks[0] or timeline.duration - timeline.items[1].end > 30 * PTS_HZ):
        return
    first, second = timeline.items[:2]
    lengths = [p.end - p.start for p in (first, second)]
    if min(lengths) < max(600 * PTS_HZ, max(lengths) * .9):
        return
    by_mark = {mark: b for b, (_, mark) in marks if b.get("size")}
    if set(by_mark) != set(range(len(marks))):
        return
    cut = bisect_left(timeline.marks, second.start)
    if (min(cut, len(marks) - cut) < 4 or timeline.marks[cut] - second.start > 2 * PTS_HZ
            or len(timeline.items) == 2 and timeline.marks[cut] == second.start
            or abs(timeline.marks[-1] - second.end) > 2 * PTS_HZ):
        return
    rows = [[by_mark[i] for i in range(a, b)] for a, b in ((0, cut), (cut, len(marks)))]
    for row in rows:
        if (max(b["y"] for b in row) >= min(b["y"] + b["size"][1] for b in row)
                or any(b["x"] <= a["x"] for a, b in zip(row, row[1:]))):
            return
    if max(b["y"] for b in rows[0]) >= min(b["y"] for b in rows[1]):
        return
    headings = paired_row_headings(lines, rows, ocr)
    if not headings:
        return
    if not headings[1][0]:
        captions = [label + text for _, label, text, *_ in headings]
        if not any(all(s in line.text for s in captions) for p in pages for line in p.get("lines", ())):
            return
    name = marks[0][1][0]
    for (number, label, text, score, preview), (a, b) in zip(headings, ((0, cut), (cut, len(timeline.marks)))):
        yield MenuTitle.from_ocr(name, text, score, preview, a + 1, b + 1, number, label)


def _chapter_row_titles(lines, marks, chapter, pages, ocr):
    """Match captions beside complete chapter rows with buttons on the main menu."""
    # The complete chapter rows also establish the end of the last
    # episode when several short transition clips follow it.
    if entries := tuple(_paired_rows(lines, marks, chapter, pages, ocr)):
        return entries
    clock = chapter.timeline
    # Short episodes can each have just one mark, followed by a
    # marked stop. Verify the number and title on every separate key.
    if (len(clock.items) == 1 and len(marks) >= 4 and len(marks) + 1 == len(clock.marks)
            and not clock.marks[0] and 0 < clock.duration - clock.marks[-1] <= 3 * PTS_HZ
            and sorted(i for _, (_, i) in marks) == list(range(len(marks)))):
        lengths = [b - a for a, b in zip(clock.marks, clock.marks[1:])]
        if 120 * PTS_HZ <= min(lengths) and max(lengths) <= 600 * PTS_HZ and max(lengths) <= 1.05 * min(lengths):
            entries = []
            for button, (name, i) in sorted(marks, key=lambda mark: mark[1][1]):
                pair = sorted(button_lines(button, lines), key=lambda t: t.top)
                if len(pair) != 2 or not (ordinal := ordinal_heading(pair[0])):
                    break
                upper, lower = pair
                if (not upper.top < lower.top < upper.bottom < lower.bottom or lower.score < .92
                        or abs(upper.left + upper.right - lower.left - lower.right) > upper.bottom - upper.top
                        or chapter_label(lower.text) or ordinal_heading(lower)):
                    break
                entries.append(MenuTitle.from_ocr(name, lower.text, lower.score, caption_preview(pair),
                                                  i + 1, i + 2, ordinal[1], ordinal[4]))
            else:
                if (len({t.episode - i for i, t in enumerate(entries)}) == 1 and entries[0].episode
                        and len({t.text for t in entries}) == len(entries)):
                    return entries
    # A two-column menu can have a separate Play All button and one
    # oversized title key per column. A jump just past the item join
    # is valid only if both complete columns confirm the same cut.
    if (len(clock.items) == 2 and len(marks) == len(clock.marks) + 1 and len(clock.marks) >= 6
            and all(b.get("size") for b, _ in marks) and clock.marks[0] == 0):
        join = clock.items[1].start
        cut = bisect_left(clock.marks, join)
        if (min(join, clock.duration - join) >= 600 * PTS_HZ and abs(2 * join - clock.duration) <= 2 * PTS_HZ
                and 3 <= cut <= len(clock.marks) - 3 and 0 <= clock.marks[cut] - join <= 2 * PTS_HZ):
            columns = []
            for first, after in ((0, cut), (cut, len(clock.marks))):
                keys = [(b, i) for b, (_, i) in marks if first < i < after]
                if len({b["x"] for b, _ in keys}) != 1 or len(keys) != after - first - 1:
                    break
                x = keys[0][0]["x"]
                heads = [b for b, (_, i) in marks if i == first and b["x"] == x
                         and all(b["y"] < key["y"] and b["size"][1] >= 2 * key["size"][1] for key, _ in keys)]
                if len(heads) != 1 or not (reading := bilingual_column_title(heads[0], lines, ocr)):
                    break
                prefix, number, label, title, score, preview = reading
                caption = MenuTitle.from_ocr(marks[0][1][0], title, score, preview, first + 1, after + 1, number, label)
                columns.append((heads[0], prefix, caption))
            if len(columns) == 2:
                (left, a, one), (right, b, two) = columns
                if (left["y"] == right["y"] and left["x"] + left["size"][0] <= right["x"]
                        and a == b and two.episode == one.episode + 1 and one.text != two.text):
                    return one, two
    spans = _episode_items(clock, postroll=60)
    # Adjacent groups can share a baseline without sharing a heading.
    # Split the grid at the actual source joins before associating text.
    if (len(spans) >= 4 and len(marks) == len(scene_starts(chapter))
            and all(b.get("size") for b, _ in marks) and len({b["y"] for b, _ in marks}) < len(spans)):
        by_mark = {mark: b for b, (_, mark) in marks}
        if sorted(by_mark) == list(range(len(marks))):
            entries = []
            name = marks[0][1][0]
            for first, after in spans:
                group = [by_mark[i] for i in range(first, min(after, len(marks)))]
                if (len(group) < 3 or len({b["y"] for b in group}) != 1
                        or any(a["x"] >= b["x"] for a, b in zip(group, group[1:]))):
                    break
                height = min(b["size"][1] for b, _ in marks if b["y"] == group[0]["y"])
                reading = chapter_grid_heading(lines, group, height, ocr)
                if not reading:
                    break
                number, label, text, score, preview = reading
                entries.append(MenuTitle.from_ocr(name, text, score, preview, first + 1, after + 1, number, label))
            else:
                anchors = [t.episode - i for i, t in enumerate(entries) if t.episode]
                if (len(anchors) >= 3 and len(set(anchors)) == 1 and len(anchors) * 2 >= len(entries)
                        and len({t.text for t in entries}) == len(entries)):
                    return entries
    if not spans or len(marks) != sum(stop - start for start, stop in spans):
        return ()
    name = marks[0][1][0]
    by_mark = {mark: b for b, (_, mark) in marks if b.get("size")}
    entries = []
    for first, after in spans:
        if after - first < 3 or not all(i in by_mark for i in range(first, after)):
            return ()
        group = [by_mark[i] for i in range(first, after)]
        top = group[0]["y"]
        if any(b["y"] != top for b in group) or any(b["x"] <= a["x"] for a, b in zip(group, group[1:])):
            return ()
        left, right = group[0]["x"], group[-1]["x"] + group[-1]["size"][0]
        bottom = top + min(b["size"][1] for b in group)
        outside = [b for b in lines if top <= (b.top + b.bottom) / 2 < bottom
                   and (b.right <= left or b.left >= right)]
        if len(outside) != 1:
            return ()
        heading = item_heading(outside, ocr=ocr)
        if not heading:
            line, = outside
            if line.score < .85 or not re.fullmatch(r".{2,}?[IVXLCDM]+", normalize("NFKC", line.text)):
                return ()
            heading = replace(line, preview=caption_preview(outside)), 0, line.text, line.score, ""
        line, number, text, score, label = heading
        entries.append(MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label))
    # A row can have navigation controls on either side. Require all
    # distinct headings to recur together on another screen.
    def key(text):
        return "".join(normalize("NFKC", text).split())

    names = {key(t.heading) for t in entries if t.usable and t.text and not chapter_label(t.text)}
    if len(names) == len(entries):
        # A series of Roman-numbered headings can be printed only here.
        # Require a common name and one distinct suffix per complete row.
        labels = [re.fullmatch(r"(.{2,}?)([IVXLCDM]+)", key(t.heading)) for t in entries]
        if (all(labels) and len({m[1] for m in labels}) == 1
                and all(re.fullmatch(r"X*(?:IX|IV|V?I{0,3})", m[2]) for m in labels)
                and all(b - a >= 4 for a, b in spans)):
            return entries
        for page in pages:
            choices = {key("".join(line.text for line in row)) for g in page["bogs"]
                       for b in g["buttons"] if b.get("commands")
                       for row in text_rows(button_lines(b, page.get("lines", ())))
                       if all(line.score >= .92 for line in row)}
            if names <= choices:
                # The last window includes all short exit clips. A
                # longer unindexed program must never be folded into it.
                end = chapter.timeline.chapter_range(entries[-1].start, entries[-1].end)[1]
                if chapter.timeline.duration - end > 30 * PTS_HZ:
                    tail = [p for p in chapter.timeline.items if p.start >= end]
                    if not tail or any(p.end - p.start > 30 * PTS_HZ for p in tail):
                        return ()
                    entries[-1] = replace(entries[-1], end=len(chapter.timeline.marks) + 1)
                return entries
    return ()


def _still_rows(bdmv, page, marks, chapters, ocr):
    """Find repeated blocks of chapter keys next to numbered titles in a still."""
    if not page.get("still_item") or not ocr or not ocr.enabled or len(marks) < 9:
        return
    name = marks[0][1][0]
    timeline = chapters[name].timeline
    rows = []
    previous_x = None
    for button, (_, index) in sorted(marks, key=lambda pair: pair[1]):
        if not button.get("size"):
            return
        x, y = button["x"], button["y"]
        # Reading order runs down each column before returning to the
        # left edge for the next block. Button heights can vary.
        if (previous_x is None or x + button["size"][1] < previous_x
                or index - rows[-1][3] >= 3 and y > rows[-1][1] + button["size"][1]):
            if rows and y < rows[-1][1]:
                return
            rows.append([y, y, x, index, index])
        previous_x = x
        row = rows[-1]
        if y < row[0] - button["size"][1] / 2:
            return
        row[1] = max(row[1], y + button["size"][1])
        row[2] = min(row[2], x)
        row[4] = index + 1
    if len(rows) < 3 or any(stop - start < 3 for _, _, _, start, stop in rows):
        return
    # Ignore a short, separately authored stop, never an unlisted scene.
    after = rows[-1][4]
    if after < len(timeline.marks) and timeline.marks[after] < timeline.trim_edges(0, timeline.duration)[1]:
        return
    image = ocr.background(bdmv, page["still_item"])
    if image is None:
        return
    lines = ocr.read(image)
    panels = {}
    for top, bottom, left, first, after in rows:
        boxes = [t for t in lines if t.right < left and top <= (t.top + t.bottom) / 2 <= bottom]
        heading = aligned_heading(boxes, ocr)
        if not heading:
            return
        line, number, text, score, label = heading
        if after == rows[-1][4]:
            after = len(timeline.marks)
        panels[first, after] = {MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label)}
    yield from _loop_index({name: panels}, chapters)


def _still_heading(bdmv, page, marks, buttons, ocr):
    """A still can carry the episode title between two columns of chapter controls."""
    if not ocr or not ocr.enabled or len(marks) < 3 or any(not b.get("size") for b, _ in marks):
        return
    source = page.get("source")
    full_panel = "menu_item" in page and source and source[1:] == (0, 0)
    if not full_panel and not page.get("still_item"):
        return
    controls = [b for b, _ in marks]
    top = min(b["y"] for b in controls)
    bottom = max(b["y"] + b["size"][1] for b in controls)
    tabs = [b for b in buttons if b["commands"] and b not in controls and b.get("size")]
    if len(tabs) < 2:
        return
    above = all(b["y"] + b["size"][1] <= top for b in tabs)
    if not above and not all(b["y"] >= bottom for b in tabs):
        return
    # A changing IG stream can carry the whole chapter page, even when
    # several independently numbered panels share a single PlayItem.
    if "menu_item" in page and page.get("lines") and (heading := _loop_heading(page, marks, marks[0][1][0], ocr)):
        return heading
    image = source[0] if full_panel else ocr.background(bdmv, page["still_item"])
    if image is None:
        return
    w, h = image.size
    left = [b for b in controls if b["x"] + b["size"][0] < w / 2]
    right = [b for b in controls if b["x"] > w / 2]
    # A single left column can face a large episode still. Its heading
    # spans the top of the picture, with the episode tabs underneath.
    side = (not above and len(left) == len(controls) and len({b["x"] for b in left}) == 1
            and "menu_item" in page and len(tabs) >= 3)
    if not side and (not left or not right or len(left) + len(right) != len(controls)):
        return
    # An unreadable episode heading does not invalidate the chapter artwork.
    # Require the still to supply distinct labels inside actual jump buttons.
    if not full_panel and "menu_item" in page:
        labels = ocr.read(image)
        matched = {line.text for b in controls for line in button_lines(b, labels)
                   if line.score >= .92 and chapter_label(line.text)}
        if len(matched) >= 3:
            page["chapter_still"] = image
    if above and full_panel:
        # The full IG image can preserve the thin headline strokes lost
        # on a smaller crop. Ignore the reading aids above the caption.
        lower = [t for t in page.get("lines", ()) if t.top >= bottom and t.left < w / 2 < t.right]
        counters = [o for t in lower if (o := ordinal_heading(t)) and o[1] and t.score >= .92]
        if len(counters) == 1:
            line, number, _, score, label = counters[0]
            text = [t for t in lower if t.top >= line.bottom and t.right - t.left > w / 8
                    and t.bottom - t.top >= (line.bottom - line.top) * .75 and t.score >= .9]
            if len(text) == 1:
                name, first = min(t for _, t in marks)
                after = max(t[1] for _, t in marks) + 1
                return MenuTitle.from_ocr(name, text[0].text, min(score, text[0].score),
                                          caption_preview([line, text[0]]), first + 1, after + 1, number, label)
    # Page selectors occupy the opposite edge. Ignore pronunciation
    # guides and the smaller episode number above the main line.
    start, stop = (2 * h // 3, h) if above else (0, min(top, h // 3))
    if stop <= start:
        return
    x = max(b["x"] + b["size"][0] for b in left) if side else w // 6
    end = w if side else w - w // 6
    lines = ocr.read(image.crop((x, start, end, stop)))
    candidates = [b for b in lines if b.left < (end - x) / 2 < b.right and b.right - b.left > w / 8
                  and b.score >= .75 and not chapter_label(b.text) and not ordinal_heading(b)]
    if len(candidates) > 1:
        candidates = [b for b in candidates if not any(
            t.left <= b.left < b.right <= t.right and t.bottom - t.top > 1.5 * (b.bottom - b.top)
            and 0 <= t.top - b.top <= t.bottom - t.top for t in candidates)]
    if len(candidates) == 1 and (entry := item_heading(candidates, ocr=ocr)):
        line, number, text, score, label = entry
        if not full_panel and "menu_item" in page:
            # Transparent focus artwork may have no lettering. Preserve
            # the background of this PlayItem for the chapter crops too.
            page["chapter_still"] = image
        name, first = min(t for _, t in marks)
        after = max(t[1] for _, t in marks) + 1
        return replace(MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label),
                       indexed=True)


def _program_panel(name, page, marks):
    """Read the centered counter and caption above a full two-column chapter menu."""
    if not all(b.get("size") for b, _ in marks) or len({b["x"] for b, _ in marks}) != 2:
        return
    top = min(b["y"] for b, _ in marks)
    center = (min(b["x"] for b, _ in marks) + max(b["x"] + b["size"][0] for b, _ in marks)) / 2
    lines = [t for t in page.get("lines", ()) if t.bottom < top and t.left < center < t.right]
    headings = [h for t in lines if (h := ordinal_heading(replace(t, text=t.text.strip("[]")), in_button=True))]
    if len(headings) != 1:
        return
    line, number, _, score, label = headings[0]
    height = line.bottom - line.top
    titles = [t for t in lines if -height / 3 <= t.top - line.bottom <= height and t.bottom - t.top >= .8 * height
              and abs(t.left + t.right - 2 * center) <= height and not chapter_label(t.text)]
    if len(titles) == 1 and number:
        title, = titles
        return MenuTitle.from_ocr(name, title.text, min(score, title.score), caption_preview([line, title]),
                                  episode=number, episode_label=label)


def _column_heading(page, marks, buttons, ocr):
    """Match a detached heading to a complete chapter panel."""
    if not ocr or not ocr.enabled or not page.get("source") or len(marks) < 3:
        return
    if not all(b.get("size") for b, _ in marks):
        return
    right = max(b["x"] + b["size"][0] for b, _ in marks)
    top = min(b["y"] for b, _ in marks)
    if len({b["x"] for b, _ in marks}) == 1:
        if page.get("active_background"):
            left = min(b["x"] for b, _ in marks)
            side = [line for line in page["lines"] if line.right < left]
            headings = [o for line in side if (o := ordinal_heading(line)) and o[1] and o[3] >= .9]
            if len(headings) == 1:
                line, number, _, score, label = headings[0]
                height = line.bottom - line.top
                titles = [t for t in side if 0 <= t.top - line.bottom < height
                          and abs(t.left - line.left) < height and t.bottom - t.top >= height and t.score >= .9]
                if len(titles) == 1:
                    name, first = min(t for _, t in marks)
                    after = max(t[1] for _, t in marks) + 1
                    return MenuTitle.from_ocr(name, titles[0].text, min(score, titles[0].score),
                                              caption_preview([line, titles[0]]), first + 1, after + 1, number, label)
        # A separate, right-aligned episode number and title can sit
        # beside the first chapter. Exclude small pronunciation guides.
        side = [line for line in page.get("lines", ()) if line.left >= right]
        headings = [h for line in side if line.bottom <= top and (h := ordinal_heading(line))]
        if len(headings) == 1:
            line, number, *_ = headings[0]
            height = line.bottom - line.top
            titles = [t for t in side if 0 <= t.top - line.bottom <= height and t.bottom - t.top >= .75 * height
                      and abs(t.right - line.right) <= height / 2 and t.left < line.left]
            if len(titles) == 1 and not chapter_label(titles[0].text):
                line, number, text, score, label = counter_heading(line, number, titles[0])
                name, first = min(t for _, t in marks)
                after = max(t[1] for _, t in marks) + 1
                return MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label)
    if not all(b["size"][1] > b["size"][0] for b, _ in marks):
        return
    labels = [b for b in buttons if not b["commands"] and b.get("size") and b["size"][1] >= 3 * b["size"][0]
              and 0 <= b["x"] - right <= b["size"][0] and abs(b["y"] - top) < b["size"][0]]
    if page.get("column_source"):
        page = dict(page, source=page["column_source"])
    if len(labels) != 1 or not (title := vertical_option(labels[0], page, ocr, quoted=True)):
        return
    for button, _ in marks:
        if caption := vertical_option(button, page, ocr):
            button["vertical_caption"] = caption
    name, first = min(t for _, t in marks)
    after = max(t[1] for _, t in marks) + 1
    return replace(MenuTitle.from_ocr(name, *title, first + 1, after + 1), indexed=True)


def _loop_index(panels, chapters):
    """Match one chapter screen per episode, including continuous video."""
    for name, ranges in panels.items():
        timeline = chapters[name].timeline
        spans = sorted(ranges)
        marks = timeline.marks
        if (len(spans) < 2 or spans[0][0] != 0 or any(not 0 <= a < b <= len(marks) for a, b in spans)
                or any(len(v) > 1 for v in ranges.values())):
            continue
        entries = [next(iter(ranges[span]), None) for span in spans]
        if any(a[1] != b[0] for a, b in zip(spans, spans[1:])):
            # A menu can omit one short card after every preview. Confirm
            # the full sequence from item joins or a recurring preview clock.
            if not all(entries):
                continue
            numbered = entries if entries[-1].episode else entries[:-1]
            gaps = [(end, start) for (_, end), (start, _) in zip(spans, spans[1:])]
            if (not numbered[0].episode or len({t.episode - i for i, t in enumerate(numbered)}) != 1
                    or not entries[-1].episode and not entries[-1].episode_label.isalpha()
                    or any(end + 1 != start for end, start in gaps)
                    or spans[-1][1] < len(marks) and timeline.duration - marks[spans[-1][1]] > 30 * PTS_HZ):
                continue
            starts = [p.start for p in timeline.items if p.end - p.start >= 600 * PTS_HZ]
            cards = [marks[b] - marks[a] for a, b in gaps]
            regular = (len(cards) >= 2 and max(cards) - min(cards) <= PTS_HZ and max(cards) <= 10 * PTS_HZ
                       and all(t.episode and t.episode_label for t in entries))
            joined = (all(t.text and t.usable for t in entries) and [marks[a] for a, _ in spans] == starts
                      and (max(cards) <= 5 * PTS_HZ or regular))
            if not joined:
                previews = [marks[b] - marks[b - 1] for b, _ in gaps]
                if (len(numbered) < 3 or any(b - a < 4 for a, b in spans)
                        or len({t.text for t in entries if t.text}) < len(entries) - 1
                        or not 10 * PTS_HZ <= min(previews) <= max(previews) <= 30 * PTS_HZ
                        or max(previews) - min(previews) > PTS_HZ
                        or any(marks[start] - marks[end] > 10 * PTS_HZ for end, start in gaps)):
                    continue
            # A separately labelled finale can lack a sequence number.
            # Keep its printed title without manufacturing an ordinal.
            ends = [a for a, _ in spans[1:]] + [len(marks)]
            entries = [replace(t, end=end + 1) for t, end in zip(entries, ends)]
        elif None in entries:
            # One illegible caption need not discard its verified chapter
            # panel. Require matching ordinals on both sides of the gap.
            known = [(i, t) for i, t in enumerate(entries) if t]
            if (len(known) < 3 or len(known) != len(entries) - 1 or not entries[0] or not entries[-1]
                    or spans[-1][1] != len(timeline.marks) or len({t.episode - i for i, t in known}) != 1
                    or any(not t.episode or t.episode_label.isdecimal() for i, t in known)):
                continue
            entries = [t or MenuTitle(name, "", a + 1, b + 1, usable=False, indexed=True)
                       for t, (a, b) in zip(entries, spans)]
        elif all(t.indexed for t in entries):
            # Unnumbered panels need a complete series of distinct
            # captions, with at most a short stop after the final jump.
            _, end = timeline.chapter_range(entries[-1].start, entries[-1].end)
            if (len(entries) < 3 or len({t.text for t in entries}) != len(entries)
                    or timeline.duration - end > 30 * PTS_HZ):
                continue
        elif any(b.episode != a.episode + 1 for a, b in zip(entries, entries[1:])):
            continue
        elif spans[-1][1] < len(scene_starts(chapters[name])):
            # All indexed chapters may belong to one continuous item,
            # followed by separately marked trailers or credits.
            stop = marks[spans[-1][1]]
            # A numbered tab may omit the last short, chaptered logo.
            postroll = (len(entries) >= 3 and timeline.duration - stop <= 30 * PTS_HZ
                        and all(t.episode and t.episode_label and t.usable for t in entries))
            if not postroll and (not timeline.items or stop != timeline.items[0].end
                                 or not all(t.text and t.usable and t.episode_label for t in entries)
                                 or timeline.duration - stop > stop / len(entries) * .1):
                continue
            entries[-1] = replace(entries[-1], end=len(marks) + 1)
        # A plain numeric heading needs independent PlayItem boundaries.
        if spans != _episode_items(timeline) and any(t.episode_label.isdecimal() for t in entries):
            continue
        lengths = [end - start for start, end in (timeline.chapter_range(t.start, t.end) for t in entries)]
        if (min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.25
                and sum(t.usable for t in entries) >= 2):
            yield from entries


def _column_programs(lines, marks, chapter):
    """Match right-aligned video headings to separate groups of IG chapter keys."""
    clock = chapter.timeline
    points = clock.marks
    if (len(marks) < 8 or len(points) != len(marks) + 1 or points[0]
            or not 0 < clock.duration - points[-1] <= 3 * PTS_HZ
            or sorted(i for _, (_, i) in marks) != list(range(len(marks)))):
        return ()
    keys = [b for b, _ in sorted(marks, key=lambda pair: pair[1])]
    left = min(b["x"] for b in keys)
    if (any(not b.get("size") or b["x"] - left > b["size"][1] / 2 for b in keys)
            or any(a["y"] >= b["y"] for a, b in zip(keys, keys[1:]))):
        return ()
    heads = [h for t in lines if t.right < left and (h := ordinal_heading(t)) and h[1]]
    heads.sort(key=lambda h: h[0].top)
    # A damaged prefix need not discard the entire column. Only
    # retain a number actually printed between both adjacent keys.
    if len(heads) >= 3 and heads[-1][1] - heads[0][1] == len(heads):
        for i, (a, b) in enumerate(zip(heads, heads[1:]), 1):
            if b[1] != a[1] + 2:
                continue
            height = a[0].bottom - a[0].top
            middle = (a[0].top + b[0].top) / 2
            choices = [(t, m[1]) for t in lines if abs(t.top - middle) < height / 2 and t.score >= .92
                       and abs(t.left - a[0].left) < height and abs(t.right - a[0].right) < height
                       and (m := re.fullmatch(r"[A-Za-z]+\s+([0-9]{1,4})", t.text)) and int(m[1]) == a[1] + 1]
            if len(choices) == 1:
                line, label = choices[0]
                heads.insert(i, (line, int(label), "", line.score, label))
            break
    if len(heads) < 2 or len({h[1] - i for i, h in enumerate(heads)}) != 1:
        return ()
    # Each title must have its own printed number and a common right
    # edge. Use the whitespace between groups to confirm every join.
    rows = []
    for line, number, _, score, label in heads:
        height = line.bottom - line.top
        titles = [t for t in lines if abs(t.top - line.bottom) <= height / 2 and abs(t.right - line.right) <= height / 2
                  and t.bottom - t.top >= height and t.score >= .75 and not chapter_label(t.text)]
        if len(titles) != 1:
            return ()
        rows.append((line, titles[0], number, score, label))
    if len({t.text for _, t, *_ in rows}) != len(rows):
        return ()
    bounds = [0]
    for (previous, *_), (line, *_) in zip(rows, rows[1:]):
        middle = (previous.top + line.top) / 2
        cut = next((i for i, b in enumerate(keys) if b["y"] + b["size"][1] / 2 >= middle), 0)
        if not cut or keys[cut]["y"] - keys[cut - 1]["y"] < 2 * keys[cut - 1]["size"][1]:
            return ()
        bounds.append(cut)
    bounds.append(len(keys))
    durations = [points[b] - points[a] for a, b in zip(bounds, bounds[1:])]
    if (min(durations) < 600 * PTS_HZ or max(durations) > min(durations) * 1.05
            or len(clock.items) > 1 and [p.start for p in clock.items] != [points[a] for a in bounds[:-1]]):
        return ()
    entries = []
    for (line, title, number, score, label), a, b in zip(rows, bounds, bounds[1:]):
        if (b - a < 3 or not keys[a]["y"] <= line.top < keys[b - 1]["y"] + keys[b - 1]["size"][1]
                or not any(85 * PTS_HZ <= points[i + 1] - points[i] <= 100 * PTS_HZ for i in range(a, b))):
            return ()
        entries.append(MenuTitle.from_ocr(marks[0][1][0], title.text, min(score, title.score),
                                          caption_preview([line, title]), a + 1, b + 1, number, label))
    return entries


def _loop_heading(page, marks, name, ocr):
    """Find an isolated episode heading outside a panel of contiguous chapters."""
    top = min(b["y"] for b, _ in marks)
    lines = [line for line in page["lines"] if line.bottom <= top and line.score >= .75]
    choices = list(episode_headings(lines, ocr=ocr))
    # A row of page selectors can frame a title strip below the last
    # chapter. On busy video backgrounds the full-frame detector misses
    # even clear lettering. Use the actual space between the controls.
    image = page.get("loop_image")
    if not choices and image is not None and all(b.get("size") for b, _ in marks):
        bottom = max(b["y"] + b["size"][1] for b, _ in marks)
        footer = [b["y"] for g in page["bogs"] for b in g["buttons"]
                  if b.get("size") and b["commands"] and b["y"] > bottom]
        if len(footer) >= 2 and bottom < min(footer) <= image.height:
            strip = image.crop((0, bottom, image.width, min(footer)))
            choices = [h for h in episode_headings(ocr.read(strip), ocr=ocr) if h[1] and h[2]]

    if not choices and page.get("loop_background") and (heading := centered_episode(lines, ocr)):
        choices = [heading]
    if not choices and len(lines) == 2:
        upper, lower = sorted(lines, key=lambda line: line.top)
        label = upper.text.strip()
        if (label.isdecimal() and len(label) <= 3 and 0 < int(label) and upper.bottom <= lower.top
                and abs(upper.left - lower.left) < upper.bottom - upper.top and not numbered_caption(lower.text)):
            choices = [counter_heading(upper, int(label), lower)]
    if len(choices) == 1:
        line, number, text, score, label = choices[0]
        if number and text and not commentary(text):
            indices = [mark for _, (_, mark) in marks]
            return MenuTitle.from_ocr(name, text, score, line.preview, min(indices) + 1, max(indices) + 2,
                                      number, label)


def _cursor_chapter_columns(page, marks, chapters):
    """Match complete columns of scene pointers whose first rows name episodes."""
    if len(marks) < 6 or not chapters or not page.get("lines") or page.get("popup"):
        return
    name = marks[0][1][0]
    if name not in chapters or any(not b.get("size") or n != name for b, (n, _) in marks):
        return
    timeline = chapters[name].timeline
    _, right = timeline.trim_edges(0, timeline.duration)
    ordered = sorted(marks, key=lambda pair: (pair[0]["x"], pair[0]["y"]))
    # A scene selector may omit interior chapter marks. Its destinations
    # still have to run forward from the first to the last program scene.
    jumps = [mark for _, (_, mark) in ordered]
    if jumps != sorted(set(jumps)) or jumps[0] or jumps[-1] + 1 != bisect_left(timeline.marks, right):
        return
    columns = {}
    for button, (_, mark) in ordered:
        w, h = button["size"]
        if not h / 2 <= w <= 1.5 * h:
            return
        x, y = button["x"], button["y"] + h / 2
        lines = [t for t in page["lines"] if t.top <= y < t.bottom and 0 <= t.left - x - w <= 2 * h]
        if len(lines) != 1:
            return
        row, = lines
        column = columns.setdefault(x, [])
        if column and row.top <= column[-1][1].bottom:
            return
        column.append((mark, row))
    if len(columns) < 2 or min(map(len, columns.values())) < 3:
        return
    # Numbered film scenes also form grids. Require consecutive quoted
    # headings, recurring scene labels and comparable playback intervals.
    groups = list(columns.values())
    headers = [column[0][1] for column in groups]
    if max(t.top for t in headers) >= min(t.bottom for t in headers):
        return
    parsed = quoted_item_captions((line.text.strip() for line in headers), minimum=2)
    if not parsed or not parsed[0][0]:
        return
    labels = [{t.text for _, t in column[1:] if chapter_label(t.text)} for column in groups]
    starts = [column[0][0] for column in groups]
    bounds = [timeline.marks[i] for i in starts] + [right]
    lengths = [b - a for a, b in zip(bounds, bounds[1:])]
    if not set.intersection(*labels) or min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.15:
        return
    entries = []
    captions = []
    for column, (number, label, title), after in zip(groups, parsed, starts[1:] + [len(timeline.marks)]):
        first, line = column[0]
        preview = caption_preview([line])
        entries.append(MenuTitle.from_ocr(name, title, line.score, preview, first + 1, after + 1, number, label))
        # The heading is also a jump. Retain its artwork without assigning
        # the episode name a second time as a chapter name.
        captions.append(MenuTitle.from_ocr(name, "", 0, preview, first + 1, first + 2))
        for mark, row in column[1:]:
            captions.append(MenuTitle.from_ocr(name, row.text, row.score, caption_preview([row]), mark + 1, mark + 2))
    return entries, captions


def _ordinal_columns(lines, marks, name, chapter, *, still=False):
    """Match controls of varying widths centered under consecutive episode numbers."""
    timeline = chapter.timeline
    top = min(b["y"] for b, _ in marks)
    above = [line for line in lines if line.bottom <= top]
    if still:
        headers = [h for h in episode_headings(above) if h[2] and h[3] >= .92]
        if not headers:
            headers = stacked_column_headings(above)
    else:
        headers = [h for line in above if (h := ordinal_heading(line))]
    headers.sort(key=lambda h: h[0].left)
    numbered = headers[:-1] if still and headers and not headers[-1][1] and headers[-1][4].isalpha() else headers
    if (len(headers) < 2 or not headers[0][1] or len({h[1] - i for i, h in enumerate(numbered)}) != 1
            or max(h[0].top for h in headers) >= min(h[0].bottom for h in headers)):
        return
    groups = []
    for line, *_ in headers:
        center = (line.left + line.right) / 2
        column = sorted((b["y"], mark) for b, (_, mark) in marks
                        if b["x"] <= center < b["x"] + b["size"][0])
        if len(column) < 3 or len({y for y, _ in column}) != len(column):
            return
        groups.append([mark for _, mark in column])
    jumps = [mark for group in groups for mark in group]
    if len(jumps) != len(marks) or jumps != sorted(set(jumps)) or jumps[0]:
        return
    if still:
        # A video still can carry the full episode headings while the
        # interactive plane carries only chapter keys. Cover every jump
        # up to a separately authored stop, including continuous video.
        right = timeline.trim_edges(0, timeline.duration)[1]
        if jumps != list(range(bisect_left(timeline.marks, right))):
            return
    elif jumps[-1] != len(scene_starts(chapter)) - 1:
        return
    starts = [group[0] for group in groups]
    joins = {item.start for item in timeline.items}
    lengths = []
    entries = []
    for (line, number, text, score, label), group, after in zip(headers, groups, starts[1:] + [len(timeline.marks)]):
        first = group[0]
        if (not still and timeline.marks[first] not in joins or group[-1] + 1 - first > len(group) + 1
                or any(timeline.marks[i] not in joins for i in range(first, group[-1]) if i not in group)):
            return
        start, end = timeline.chapter_range(first + 1, after + 1)
        lengths.append(end - start)
        entries.append(MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label))
    if min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.15:
        return entries


def _numbered_columns(page, marks, chapters, ocr):
    """Match repeated chapter columns even when a PlayItem spans multiple episodes."""
    name = marks[0][1][0]
    if name not in chapters or any(other != name or not b.get("size") for b, (other, _) in marks):
        return
    if entries := _ordinal_columns(page["lines"], marks, name, chapters[name]):
        yield from entries
        return
    columns = {}
    for button, (_, mark) in marks:
        columns.setdefault(button["x"], []).append((button, mark))
    if len(columns) < 2 or min(map(len, columns.values())) < 3:
        return
    timeline = chapters[name].timeline
    lines = page["lines"]
    labels = None
    headers = []
    lengths = []
    first = 0
    for x, column in sorted(columns.items()):
        column.sort(key=lambda pair: pair[0]["y"])
        after = first + len(column)
        if after > len(timeline.marks) or [mark for _, mark in column] != list(range(first, after)):
            return
        start, end = timeline.chapter_range(first + 1, after + 1)
        lengths.append(end - start)
        words = {line.text for b, _ in column for line in button_lines(b, lines) if chapter_label(line.text)}
        labels = words if labels is None else labels & words
        headers.append((column[0][0], first, after))
        first = after
    # Numbered scene grids also occur on films. Require the same chapter
    # labels in each column, aligned ordinals and complete, comparable runs.
    # A two-second stop at 23.976 fps may run slightly over two seconds.
    if (len(labels) < 2 or first < len(timeline.marks) - 1
            or timeline.duration - end > 2 * PTS_HZ + PTS_HZ // 24
            or min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.15):
        return
    numbers = column_counters(lines, [b for b, _, _ in headers], ocr)
    for line, (button, first, after) in zip(numbers, headers):
        x = button["x"]
        box = replace(line, left=x, right=x + button["size"][0], bottom=button["y"])
        yield MenuTitle.from_ocr(name, "", line.score, caption_preview([box]), first + 1, after + 1,
                                 int(line.text), line.text)


def _captioned_rows(lines, marks, chapters):
    """Match aligned local counters above chapter strips on a continuous stream."""
    if len(marks) < 6 or not chapters or any(not b.get("size") for b, _ in marks):
        return
    name = marks[0][1][0]
    if name not in chapters or any(n != name for _, (n, _) in marks):
        return
    timeline = chapters[name].timeline
    if len(timeline.items) != 1:
        return
    rows = []
    for button, (_, mark) in sorted(marks, key=lambda pair: pair[0]["y"]):
        if not rows or rows[-1][0][0]["y"] + rows[-1][0][0]["size"][1] <= button["y"]:
            rows.append([])
        rows[-1].append((button, mark))
    # A separate Play All control can duplicate the first chapter.
    rows = [r for r in rows if len(r) != 1 or r[0][1]]
    if len(rows) < 2 or min(map(len, rows)) < 3:
        return
    entries = []
    common = None
    prefix = None
    first = 0
    lengths = []
    for row in rows:
        row.sort(key=lambda pair: pair[0]["x"])
        after = first + len(row)
        if after > len(timeline.marks) or [mark for _, mark in row] != list(range(first, after)):
            return
        left = row[0][0]["x"]
        right = row[-1][0]["x"] + row[-1][0]["size"][0]
        top = min(b["y"] for b, _ in row)
        bottom = max(b["y"] + b["size"][1] for b, _ in row)
        height = bottom - top
        above = [l for l in lines if l.score >= .92 and abs(l.left - left) < height / 2
                 and abs(l.bottom - top) < height / 3 and l.right <= right]
        if len(above) != 1:
            return
        line, = above
        match = re.fullmatch(r"([^\W\d_]+)[. ]+(\d{1,4})", normalize("NFKC", line.text))
        if not match or prefix and prefix != match[1]:
            return
        prefix = match[1]
        words = {word for l in lines if top <= (l.top + l.bottom) / 2 < bottom and left <= l.left < l.right <= right
                 for word in l.text.split() if chapter_label(word)}
        common = words if common is None else common & words
        start, end = timeline.chapter_range(first + 1, after + 1)
        lengths.append(end - start)
        entries.append(MenuTitle.from_ocr(name, "", line.score, caption_preview([line]),
                                          first + 1, after + 1, int(match[2]), line.text))
        first = after
    if (len(common) >= 2 and first >= len(timeline.marks) - 1 and timeline.duration - end <= 3 * PTS_HZ
            and min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.15
            and all(b.episode == a.episode + 1 for a, b in zip(entries, entries[1:]))):
        return entries


def _counter_rows(lines, marks, chapters):
    """Local counters must align with complete, consecutive chapter rows on one timeline."""
    counters = sorted(chapter_counters(lines), key=lambda entry: entry[0].top)
    if not marks or len({name for _, (name, _) in marks}) != 1:
        return []
    stacked = not counters
    if stacked:
        # A local counting unit may follow the digits on a separate line
        # above each quoted title. Require the same unit on a complete grid.
        labels = [(line, match) for line in lines if line.score >= .92
                  and (match := re.fullmatch(r"(\d{1,3})([^\W\d_]{1,6})", normalize("NFKC", line.text.strip())))]
        if len(labels) < 3 or len({m[2] for _, m in labels}) != 1:
            return []
        counters = sorted(((line, int(m[1]), "") for line, m in labels), key=lambda entry: entry[0].top)
    name = marks[0][1][0]
    if name not in chapters:
        return []
    timeline = chapters[name].timeline
    rows = {}
    for button, (_, mark) in marks:
        rows.setdefault(button["y"], set()).add(mark)
    # A separate Play All footer can repeat the first mark.
    if len(rows) == len(counters) + 1 and rows[max(rows)] == {0} and 0 in rows[min(rows)]:
        rows.pop(max(rows))
    if len(rows) != len(counters):
        return []
    groups = [rows[y] for y in sorted(rows)]
    spans = [(min(group), max(group) + 1) for group in groups]
    if (any(len(g) < 2 for g in groups)
            or [mark for group in groups for mark in sorted(group)] != list(range(len(timeline.marks)))
            or any(b[1] != a[1] + 1 for a, b in zip(counters, counters[1:]))):
        return []
    if counters[0][2]:
        if (max(line.right for line, _, _ in counters) < min(b["x"] for b, _ in marks)
                and spans == _episode_items(timeline)):
            return [counter_heading(line, number) for line, number, _ in counters]
        return []
    # A film can also have numbered acts. Require quoted titles and
    # independently repeated program lengths before using them as episodes.
    lengths = [end - start for start, end in (timeline.chapter_range(a + 1, b + 1) for a, b in spans)]
    if min(lengths) < 120 * PTS_HZ or max(lengths) > min(lengths) * 1.25:
        return []
    headings = []
    for y, (line, number, _) in zip(sorted(rows), counters):
        if stacked:
            center = (line.left + line.right) / 2
            quoted = [b for b in lines if line.bottom < (b.top + b.bottom) / 2 < y
                      and b.left <= center <= b.right and b.text.startswith(("\u300c", "\u300e"))
                      and b.text.endswith(("\u300d", "\u300f"))]
            if len(quoted) != 1:
                return []
            caption, = quoted
            source, *heading = counter_heading(line, number, caption)
            headings.append((replace(caption, preview=source.preview), *heading))
            continue
        quoted = [b for b in lines if 0 <= b.left - line.right <= 64
                  and line.top <= (b.top + b.bottom) / 2 < line.bottom and b.text.startswith(("\u300c", "\u300e"))]
        if len(quoted) != 1:
            return []
        headings.append(counter_heading(line, number, quoted[0]))
    return headings


def _chapter_grid_rows(marks, chapters):
    """Recognize one row per program even if every scene uses a different clip."""
    rows = {}
    for button, (name, mark) in marks:
        if name not in chapters or not button.get("size"):
            return ()
        rows.setdefault(button["y"], []).append((button["x"], name, mark))
    if len(rows) < 3 or min(map(len, rows.values())) < 4:
        return ()
    # Common chapter columns and individual clip joins must agree with
    # every row. Do not divide a film's ordinary numbered chapter grid.
    columns = set.intersection(*({x for x, _, _ in row} for row in rows.values()))
    if len(columns) < 3:
        return ()
    spans = {}
    times = []
    order = []
    credits = 0
    for _, row in sorted(rows.items()):
        row.sort()
        _, name, first = row[0]
        timeline = chapters[name].timeline
        after = first + len(row)
        if (first != spans.get(name, 0) or after > len(timeline.marks)
                or any(n != name or mark != first + i for i, (_, n, mark) in enumerate(row))):
            return ()
        if not order or order[-1] != name:
            if name in order:
                return ()
            order.append(name)
        start, stop = timeline.chapter_range(first + 1, after + 1)
        if start not in {p.start for p in timeline.items}:
            return ()
        points = [*timeline.marks[first:after], stop]
        lengths = [(b - a) / PTS_HZ for a, b in zip(points, points[1:])]
        if not 0 < lengths[-1] <= 60 or max(lengths) < 180:
            return ()
        credits += sum(87 <= d <= 93 for d in lengths) >= 2
        times.append(stop - start)
        spans[name] = after
    if credits < len(rows) - 1 or min(times) < 600 * PTS_HZ or max(times) > min(times) * 1.05:
        return ()
    for name, after in spans.items():
        timeline = chapters[name].timeline
        if (after < len(scene_starts(chapters[name]))
                and timeline.marks[after] < timeline.trim_edges(0, timeline.duration)[1]):
            return ()
    return tuple(MenuTitle(row[0][1], "", row[0][2] + 1, row[-1][2] + 2, usable=False, indexed=True)
                 for _, row in sorted(rows.items()))


def _thumbnail_titles(marks, lines):
    """Match the two lines below each picture to its authored chapter jump."""
    if len(marks) < 2 or not lines or len({b["y"] for b, _ in marks}) != 1:
        return
    for button, target in marks:
        width, height = button.get("size", (0, 0))
        if not width > height >= 64:
            return
        left = button["x"]
        bottom = button["y"] + height
        boxes = sorted((t for t in lines if left < (t.left + t.right) / 2 < left + width
                        and bottom <= (t.top + t.bottom) / 2 < bottom + height / 2), key=lambda t: t.top)
        if len(boxes) != 2 or not (number := ordinal_heading(boxes[0], in_button=True)):
            continue
        label, title = boxes
        center = left + width / 2
        if label.left < center < label.right and title.left < center < title.right and title.score >= .75:
            yield target, counter_heading(number[0], number[1], title)


def _episode_rows(timeline, rows):
    """Match numbered rows to item joins, including episodes spanning multiple clips."""
    items = timeline.items
    if len(items) == len(rows) + 1 and items[-1].end - items[-1].start <= 30 * PTS_HZ:
        items = items[:-1]
    if (len(rows) < 3 or len(items) < len(rows) or any(len(group) != 1 for group in rows.values())
            or len({p.stem for p in items}) != len(items)):
        return
    ordered = sorted(((next(iter(group)), heading) for heading, group in rows.items()), key=lambda row: row[0])
    starts = [target[1] for target, _ in ordered]
    numbers = [h[1] for _, h in ordered]
    if not numbers[-1] and ordered[-1][1][4] and ordered[-1][1][2] and len(numbers) >= 4:
        numbers.pop()
    if (not numbers[0] or any(b != a + 1 for a, b in zip(numbers, numbers[1:]))
            or starts[0] or len(set(starts)) != len(starts)
            or sum(h[3] >= .92 for _, h in ordered) < 2):
        return
    # Some discs place the entry mark just after the join. Keep the
    # authored jump, and require the same delay on every subsequent item.
    marks = timeline.marks
    if max(starts) >= len(marks):
        return
    if len(items) > len(rows):
        # Branches can split one episode into several clips. In that case
        # require exact jumps and a full set of consecutive counters.
        if len(numbers) != len(rows) or starts != sorted(starts):
            return
        bounds = [marks[i] for i in starts] + [timeline.duration]
        targets = set(bounds[:-1])
        items = [p for p in items if p.start in targets]
        if len(items) != len(starts):
            return
        lengths = [b - a for a, b in zip(bounds, bounds[1:])]
    else:
        lengths = [p.end - p.start for p in items]
    if (min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.25
            or any(start != bisect_left(marks, p.start) for p, start in zip(items, starts))):
        return
    delays = [marks[i] - p.start for p, i in zip(items[1:], starts[1:])]
    if marks[0] or max(delays) > 2 * PTS_HZ or max(delays) - min(delays) > PTS_HZ // 24:
        return
    for ((name, start), (line, number, text, score, label)), after in zip(ordered, (*starts[1:], len(marks))):
        yield MenuTitle.from_ocr(name, text, score, line.preview, start + 1, after + 1, number, label)


def _paired_chapters(lines, marks, chapters):
    """Read short episode cards above adjoining chapter buttons in a grid."""
    if not lines or len(marks) < 6 or len(marks) % 2 or len({n for _, (n, _) in marks}) != 1:
        return
    name = marks[0][1][0]
    if name not in chapters:
        return
    timeline = chapters[name].timeline
    items = timeline.items
    lengths = [p.end - p.start for p in items]
    if (len(items) < 3 or not 120 * PTS_HZ <= min(lengths) < 600 * PTS_HZ
            or max(lengths) > min(lengths) * 1.25 or len({p.stem for p in items}) != len(items)):
        return
    starts = [bisect_left(timeline.marks, p.start) for p in items]
    if any(n >= len(timeline.marks) or timeline.marks[n] != p.start for n, p in zip(starts, items)):
        return
    rows = []
    ordered = sorted(marks, key=lambda pair: pair[1])
    for (a, (_, first)), (b, (_, second)) in zip(ordered[::2], ordered[1::2]):
        if first not in starts or second != first + 1 or not all(v.get("ink") and v.get("size") for v in (a, b)):
            return
        index = starts.index(first)
        after = starts[index + 1] if index + 1 < len(starts) else len(timeline.marks)
        if (second >= after or a["x"] + a["size"][0] != b["x"]
                or a["y"] + a["size"][1] != b["y"] + b["size"][1]):
            return
        # A long caption can cross the button boundary and wrap several
        # times. Stop above the actual highlighted chapter text.
        bottom = min(a["ink"][1], b["ink"][1])
        boxes = sorted((l for l in lines if a["x"] < (l.left + l.right) / 2 < b["x"] + b["size"][0]
                        and a["y"] <= (l.top + l.bottom) / 2 < bottom and l.score >= .75), key=lambda l: l.top)
        if len(boxes) < 2 or any(u.bottom > v.top + (v.bottom - v.top) / 2 for u, v in zip(boxes, boxes[1:])):
            return
        match = re.fullmatch(r"(\D+?)(\d{1,4})", normalize("NFKC", boxes[0].text))
        if not match or any(chapter_label(l.text) for l in boxes[1:]):
            return
        rows.append((index, first, after, match[1], int(match[2]), boxes))
    # A leading icon can be detected as a different initial glyph.
    prefix = min((row[3] for row in rows), key=len)
    if not all(row[3].endswith(prefix) for row in rows):
        prefix = prefix[1:]
    if (len(prefix) < 2 or any(not p.endswith(prefix) or len(p) > len(prefix) + 1 for _, _, _, p, _, _ in rows)
            or len({number - index for index, _, _, _, number, _ in rows}) != 1):
        return
    for _, first, after, _, number, boxes in rows:
        separator = " " if all(l.text.isascii() for l in boxes[1:]) else ""
        text = separator.join(l.text for l in boxes[1:])
        yield MenuTitle.from_ocr(name, text, min(l.score for l in boxes[1:]), caption_preview(boxes),
                                 first + 1, after + 1, number, prefix + str(number))


def _column_episodes(page, marks, chapters):
    """Match adjacent blocks of chapter buttons to a single static title column."""
    if len(marks) < 6 or not chapters or any(not b.get("size") for b, _ in marks):
        return ()
    rows = sorted(marks, key=lambda row: row[0]["y"])
    name = rows[0][1][0]
    x = rows[0][0]["x"]
    if name not in chapters or any(b["x"] != x or target != (name, i) for i, (b, target) in enumerate(rows)):
        return ()
    starts = [0]
    for i, ((a, _), (b, _)) in enumerate(zip(rows, rows[1:]), 1):
        gap = b["y"] - a["y"] - a["size"][1]
        if gap < 0:
            return ()
        if gap:
            starts.append(i)
    if len(starts) < 2:
        return ()
    top = rows[0][0]["y"]
    bottom = rows[-1][0]["y"] + rows[-1][0]["size"][1]
    panels = [b for g in page["bogs"] for b in g["buttons"] if not b["commands"] and b.get("size")
              and b["x"] + b["size"][0] <= x]
    timeline = chapters[name].timeline
    if len(rows) > len(timeline.marks):
        return ()
    entries = {}
    for first, after in zip(starts, (*starts[1:], len(rows))):
        if after - first < 3:
            return ()
        y = rows[first][0]["y"]
        stop = rows[after - 1][0]["y"] + rows[after - 1][0]["size"][1]
        # One static object may cover all the blocks, or each block
        # can have its own object with matching upper and lower edges.
        aligned = [b for b in panels if (b["y"], b["y"] + b["size"][1]) in ((top, bottom), (y, stop))]
        if len(aligned) != 1:
            return ()
        lines = button_lines(aligned[0], page.get("lines", ()))
        boxes = sorted((b for b in lines if y <= (b.top + b.bottom) / 2 < stop and b.score >= .75),
                       key=lambda b: b.top)
        numbers = []
        for box in boxes:
            # Compression artifacts can add accents to printed Latin counters.
            plain = "".join(c for c in normalize("NFKD", box.text) if not combining(c))
            heading = ordinal_heading(box)
            if not heading and plain.isascii() and plain != box.text:
                heading = ordinal_heading(replace(box, text=plain))
            if heading:
                numbers.append((box, heading[1]))
        if len(numbers) != 1 or len(boxes) < 2 or numbers[0][0] not in (boxes[0], boxes[-1]):
            return ()
        label, number = numbers[0]
        text = " ".join(b.text.strip() for b in boxes if b != label)
        if not text or chapter_label(text):
            return ()
        if after == len(rows) == len(timeline.marks) - 1 and timeline.duration - timeline.marks[-1] <= 3 * PTS_HZ:
            after += 1
        caption = MenuTitle.from_ocr(name, text, min(b.score for b in boxes), caption_preview(boxes),
                                     first + 1, after + 1, number, label.text)
        entries[first, after] = {caption}
    return tuple(_loop_index({name: entries}, chapters))


def _side_chapter_column(marks, linked, headings):
    """Match a linked chapter column beside a persistent episode list and Play All button."""
    if len(marks) < 4 or any(not b.get("size") for b, _ in marks):
        return
    play, (name, mark) = min(marks, key=lambda pair: pair[0]["y"])
    column = sorted(((b, t) for b, t in marks if b is not play), key=lambda pair: pair[0]["y"])
    top, (_, first) = column[0]
    right = max(b["x"] + b["size"][0] for b, _ in column)
    if (mark or play["y"] + play["size"][1] > top["y"] or play["x"] < right
            or len({b["x"] for b, _ in column}) != 1
            or any(t != (name, first + i) for i, (_, t) in enumerate(column))):
        return
    if linked and linked[1] and linked[2]:
        line, number, text, score, label = linked
    else:
        # Inactive tabs can disagree on a glyph. Retain the ordinal and
        # preview only when the first chapter aligns with a unique row.
        rows = sorted(headings, key=lambda h: h[0].top)
        if (len(rows) < 2 or any(h[0].left < right for h in rows)
                or len({h[1] - i for i, h in enumerate(rows)}) != 1):
            return
        matches = [h for h in rows if top["y"] <= (h[0].top + h[0].bottom) / 2 < top["y"] + top["size"][1]]
        if len(matches) != 1:
            return
        line, number, _, score, label = matches[0]
        text = ""
    return MenuTitle.from_ocr(name, text, score, line.preview, first + 1, first + len(column) + 1, number, label)


def _toggle_title(page, pages, controls):
    """A numbered tab can toggle between a title banner and its chapter bar."""
    if len(controls) < 3 or len({b["y"] for b in controls}) != 1:
        return
    y = controls[0]["y"]
    left = min(b["x"] for b in controls)
    buttons = [b for group in page["bogs"] for b in group["buttons"] if b.get("size")]
    static = [b for b in buttons if not b["commands"] and b["y"] == y and b["x"] + b["size"][0] == left]
    if len(static) != 1:
        return
    lines = button_lines(static[0], page.get("lines", ()))
    if len(lines) != 1 or lines[0].score < .85 or chapter_label(lines[0].text):
        return
    title, = lines
    matches = []
    for button in buttons:
        other = pages.get((page.get("ig_clip"), button.get("page_link")))
        if not other or other is page:
            continue
        boxes = button_lines(button, page.get("lines", ()))
        if not 1 <= len(boxes) <= 2:
            continue
        ordinal = ordinal_heading(boxes[0]) if len(boxes) == 1 else None
        repeated = any(t.text == title.text for t in other.get("lines", ()))
        for group in other["bogs"]:
            for back in group["buttons"]:
                if back.get("page_link") != page["id"] or not back.get("size"):
                    continue
                names = button_lines(back, other.get("lines", ()))
                if len(names) != 1:
                    continue
                # A highlighted tab may spell out its number. Match its
                # unhighlighted counter at the identical position on the index.
                if ordinal and repeated and names[0].text == ordinal[4]:
                    label = ordinal
                    preview = caption_preview([boxes[0], title])
                elif ((button["x"], button["y"], button["size"]) == (back["x"], back["y"], back["size"])
                      and button["y"] > y and not ordinal and (label := ordinal_heading(names[0]))):
                    preview = caption_preview([title])
                else:
                    continue
                if label[3] >= .92 and label[1]:
                    matches.append((label[1], label[4], title.text, min(label[3], title.score), preview))
    if len(matches) == 1:
        return matches[0]


def _interlude_index(chapter, panels):
    """Allow a separately numbered short story between regular episodes."""
    timeline = chapter.timeline
    items = timeline.items
    if len(items) < 4 or len(panels) != len(items) or any(len(v) != 1 for v in panels.values()):
        return ()
    entries = [next(iter(v)) for _, v in sorted(panels.items())]
    short = False
    regular_count = 0
    base = None
    for i, (item, title) in enumerate(zip(items, entries)):
        if (not 1 <= title.start <= len(timeline.marks) or timeline.marks[title.start - 1] != item.start
                or title.end - 1 != bisect_left(timeline.marks, item.end)):
            return ()
        if item.end - item.start < 600 * PTS_HZ:
            # Do not let a logo or a trailer advance the episode count.
            if (base is None or i == len(items) - 1 or title.episode or not title.output_ordinal
                    or int(title.output_ordinal.split(".")[0]) != base + regular_count - 1):
                return ()
            short = True
        else:
            if title.episode:
                if base is None:
                    base = title.episode - regular_count
                if title.episode != base + regular_count:
                    return ()
            regular_count += 1
    if short and regular_count >= 3 and sum(bool(t.episode) for t in entries) >= max(2, regular_count - 2):
        return tuple(entries)
    return ()


def _linked_interlude(name, chapters, titles):
    """Match a gap in the episode panels to a separately selectable fractional episode."""
    episodes = sorted((t for t in titles if t.playlist == name and t.start), key=lambda t: t.start)
    if (len(episodes) < 2 or not all(t.episode and t.text and t.usable for t in episodes)
            or any(b.episode != a.episode + 1 for a, b in zip(episodes, episodes[1:]))):
        return ()
    chapter = chapters[name]
    clock = chapter.timeline
    scenes = scene_starts(chapter)
    last = len(scenes) + 1
    gaps = [(i, a, b) for i, (a, b) in enumerate(zip([1, *(t.end for t in episodes)],
                                                     [*(t.start for t in episodes), last])) if a != b]
    if len(gaps) != 1:
        return ()
    pos, first, after = gaps[0]
    if not 1 <= first < after <= last:
        return ()
    # Require one entire PlayItem with the same clip, STC and source times.
    matches = [source for source, item in zip(source_ranges(chapter), clock.items)
               if item.start == scenes[first - 1] and bisect_left(scenes, item.end) == after - 1
               and 30 * PTS_HZ < item.end - item.start < 600 * PTS_HZ]
    if len(matches) != 1:
        return ()
    options = [t for t in titles if not t.start and t.playlist != name and t.playlist in chapters
               and t.usable and source_ranges(chapters[t.playlist]) == matches]
    if len(options) != 1:
        return ()
    extra, = options
    label = re.fullmatch(r"((\d+)[.]\d*[1-9]\d*([^\W\d_]))\s*\u300c(.+)\u300d", normalize("NFKC", extra.text))
    if (not label or int(label[2]) != episodes[0].episode + pos - 1
            or any(not t.episode_label.endswith(label[3]) for t in episodes)):
        return ()
    episodes.insert(pos, replace(extra, playlist=name, start=first, end=after, text=label[4], episode_label=label[1]))
    return tuple(episodes)


def _screen_items(timeline, starts):
    """Match a complete single-stream selector to independent chapter clocks."""
    if len(timeline.items) == 1 and len(starts) >= 3 and not starts[0]:
        from .episodes import structural_starts
        if tuple(i + 1 for i in starts) == structural_starts(timeline):
            return list(zip(starts, (*starts[1:], len(timeline.marks))))
    return _episode_items(timeline, postroll=60, panel_starts=starts)


def _chapter_screens(bdmv, page, marks, chapter, ocr, screens):
    """Collect complete chapter rows or one numbered button per episode-sized item."""
    if marks and _contiguous({t for _, t in marks}):
        ordered = sorted(marks, key=lambda pair: pair[1][1])
        if panel := cursor_chapter_panel(page, [b for b, _ in ordered]):
            yield (ordered[0][1][1], ordered[-1][1][1] + 1), panel[1]
            return
    # A shorter row can keep invisible placeholders for the longer
    # panels. Only visible controls can identify the banner's owner.
    marks = [(b, mark) for b, mark in marks if b.get("size")]
    if len(marks) < 3:
        return
    # A persistent Play All may point to mark zero from outside the
    # chapter column. The full tab sequence must still pass _screen_index.
    ordered = sorted(marks, key=lambda pair: pair[1][1])
    if not ordered[0][1][1] and ordered[1][1][1] != 1:
        column = ordered[-1][0]
        center = column["x"] + column["size"][0] / 2
        ordered = [(b, t) for b, t in ordered if t[1] or b["x"] <= center < b["x"] + b["size"][0]]
    if _contiguous({t for _, t in ordered}) and (reading := column_tab_title(page, [b for b, _ in ordered])):
        yield (ordered[0][1][1], ordered[-1][1][1] + 1), reading
        return
    spans = _screen_items(chapter.timeline, [mark[1] for _, mark in ordered])
    if not spans:
        # A numbered heading can confirm a delayed cut together with
        # the other panels. _screen_index validates the complete set.
        if _contiguous({t for _, t in ordered}) and len(ordered) >= 4:
            reading = chapter_screen_title(page, [b for b, _ in ordered], ocr)
            if reading:
                yield (ordered[0][1][1], ordered[-1][1][1] + 1), reading
        return
    controls = {}
    for button, (_, index) in marks:
        controls.setdefault(index, []).append(button)
    # Long collections can spread one complete episode index across
    # several pages. Each button must target the start of a different item.
    rows = [(a, b) for a, b in spans if a in controls]
    if (len(rows) == len(marks) and len(rows) >= 3
            and (titles := paged_button_titles([controls[a][0] for a, _ in rows], page.get("lines", ()), ocr))):
        yield from zip(rows, titles)
        return
    if len(spans) >= 3 and controls.keys() == {a for a, _ in spans}:
        lines = page.get("lines", ())
        if (page.get("still_item") and ocr and ocr.enabled and not any(t.score >= .75 for t in lines)
                and len({b["x"] for b, _ in marks}) == 1
                and (image := ocr.background(bdmv, page["still_item"])) is not None):
            lines = ocr.read(image)
        for first, after in spans:
            for button in controls[first]:
                if reading := item_button_title(button, lines, ocr):
                    yield (first, after), reading
        return
    first, after = min(controls), max(controls) + 1
    if ((first, after) in spans and len(controls[first]) == 2 and len(controls) == after - first
            and all(len(controls[i]) == 1 for i in range(first + 1, after))):
        # The active episode itself can be a second shortcut to chapter one.
        # The other entries in its column select the sibling chapter pages.
        left = min(controls[first], key=lambda b: b["x"])
        column = [b for g in page["bogs"] for b in g["buttons"]
                  if b.get("page_link") is not None and b["x"] == left["x"]]
        titles = button_lines(left, page.get("lines", ()))
        if (len(column) >= len(spans) - 1 and len(spans) >= 3 and len(titles) == 1
                and titles[0].score >= .85 and not chapter_label(titles[0].text)
                and left["x"] + left["size"][0] <= min(b["x"] for b, _ in marks if b is not left)):
            title = recheck_caption(titles[0], ocr)
            yield (first, after), (0, "", title.text, title.score, caption_preview([title]))
            return
    # A panel can skip an interior cue. Both edges must still agree
    # with a complete PlayItem before accepting a sparse panel.
    if len(controls) != after - first and not (
            len(controls) >= 4 and len(controls) + 1 == after - first and (first, after) in spans):
        return
    if after > len(chapter.timeline.marks):
        return
    rows = [a for a, _ in spans if first <= a < after]
    if not rows or rows[0] != first:
        rows = [first]
    bounds = list(zip(rows, [*rows[1:], after]))
    found = False
    for start, stop in bounds:
        keys = [controls[i][0] for i in range(start, stop) if i in controls]
        if reading := chapter_screen_title(page, keys, ocr) or _toggle_title(page, screens, keys):
            found = True
            yield (start, stop), reading
    if (not found and len(bounds) >= 3 and bounds == spans and min(b - a for a, b in bounds) >= 3
            and all(controls[a][0]["y"] < controls[b][0]["y"] for a, b in zip(rows, rows[1:]))
            and (cards := angled_episode_cards(page, len(bounds), ocr))):
        yield from zip(bounds, cards)


def _screen_index(name, chapter, panels):
    """Require consecutive chapter panels and independent confirmation of episode cuts."""
    if len(panels) < 2 or any(len(v) != 1 for v in panels.values()):
        return ()
    entries = [next(iter(choices)) for _, choices in sorted(panels.items())]
    if (entries[0].start != 1 or any(a.end != b.start for a, b in zip(entries, entries[1:]))
            or len({t.text for t in entries}) != len(entries) or sum(not t.usable for t in entries) > len(entries) // 3):
        return ()
    timeline = chapter.timeline
    _, stop = timeline.chapter_range(entries[-1].start, entries[-1].end)
    # The final episode may have a short insert before the trailing logos.
    _, right = timeline.trim_edges(0, timeline.duration)
    starts = [t.start - 1 for t in entries]
    items = _screen_items(timeline, starts)
    if not items:
        return ()
    if right - stop > 30 * PTS_HZ:
        # A final chapter can start a short trailer after the last
        # named panel. Confirm every cut and the trailer boundary.
        if (len(items) < 3 or [(t.start - 1, t.end - 1) for t in entries] != items
                or not all(t.text and t.can_name(90) for t in entries)
                or not any(p.start == stop for p in timeline.items)):
            return ()
    # A printed range may share a single, double-length item. Preserve
    # the whole label and never create a cut inside that item.
    if len(entries) >= 4 and starts == [a for a, _ in items] and any("-" in t.episode_label for t in entries):
        counters = [re.fullmatch(r"(\d+)(?:-(\d+))?", t.episode_label) for t in entries]
        if (all(counters) and all(t.text for t in entries)
                and all(not m[2] or int(m[2]) == int(m[1]) + 1 for m in counters)
                and all(int(b[1]) == int(a[2] or a[1]) + 1 for a, b in zip(counters, counters[1:]))):
            lengths = []
            for t, counter in zip(entries, counters):
                a, b = timeline.chapter_range(t.start, t.end)
                lengths.append((b - a) / (2 if counter[2] else 1))
            if min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.15:
                entries[-1] = replace(entries[-1], end=len(timeline.marks) + 1)
                return tuple(entries)
    # If only some of the tiny counters were readable, keep the others
    # blank. Their cuts must be proved directly by the PlayItem table.
    anchors = [t.episode - i for i, t in enumerate(entries) if t.episode]
    if (len(entries) > len(anchors) >= 3 and len(set(anchors)) == 1
            and starts == [a for a, _ in items] and all(t.text for t in entries)):
        entries[-1] = replace(entries[-1], end=len(timeline.marks) + 1)
        return tuple(entries)
    # A single PlayItem can contain two episodes. Accept subdivisions
    # only if the page counters and all actual item joins agree.
    numbered = entries if entries[-1].episode else entries[:-1]
    if any(t.episode for t in entries):
        labels = {"".join(c for c in normalize("NFKC", t.episode_label) if not c.isnumeric() and not c.isspace())
                  for t in numbered}
        if (len(labels) == 2 and "" in labels and len(numbered) >= 3 and starts == [a for a, _ in items]
                and all(t.text and t.usable for t in numbered) and sum(t.episode_label.isdecimal() for t in numbered) == 1):
            labels.remove("")
        if (len(numbered) < 2 or not numbered[0].episode or len(labels) != 1
                or any(b.episode != a.episode + 1 for a, b in zip(numbered, numbered[1:]))
                or not {a for a, _ in items} <= set(starts)):
            return ()
    elif len(entries) < 3 and not all(t.episode_label for t in entries):
        return ()
    if not entries[-1].episode and starts != [a for a, _ in items]:
        return ()
    lengths = [b - a for a, b in (timeline.chapter_range(t.start, t.end) for t in entries)]
    # A longer finale need not resemble the other running times if
    # every printed episode number maps to a separate PlayItem.
    aligned = entries[-1].episode and starts == [a for a, _ in items]
    # A double-length premiere can share the same menu layout. Require
    # every page to match its own item and at least three regular clocks.
    if (not numbered[0].episode and len(entries) >= 4 and starts == [a for a, _ in items]
            and all(t.usable and t.text for t in entries) and max(lengths[1:]) <= min(lengths[1:]) * 1.03
            and 1.9 * min(lengths[1:]) <= lengths[0] <= 2.1 * min(lengths[1:])):
        aligned = True
    if min(lengths) >= 600 * PTS_HZ and (aligned or max(lengths) <= min(lengths) * 1.1):
        entries[-1] = replace(entries[-1], end=len(timeline.marks) + 1)
        return tuple(entries)
    return ()


def _side_programs(page, marks, chapters, ocr):
    """Each adjacent panel must contain all scene jumps for one numbered program."""
    panels = {}
    for button, (name, mark) in marks:
        if name not in chapters or not button.get("size"):
            return ()
        panels.setdefault(name, {})[mark] = button
    result = []
    if len(panels) == 1:
        # A combined title can instead show one horizontal row for each
        # complete PlayItem. Require the exact mark range on every row.
        name, controls = next(iter(panels.items()))
        spans = _episode_items(chapters[name].timeline)
        if not spans or set(controls) != set(range(spans[-1][1])):
            return ()
        for first, after in spans:
            row = [controls[i] for i in range(first, after)]
            if (len(row) < 3 or any(a["y"] != b["y"] or a["x"] >= b["x"] for a, b in zip(row, row[1:]))
                    or first and controls[first - 1]["y"] >= row[0]["y"]):
                return ()
            heading = chapter_row_heading(page.get("lines", ()), row[0], ocr)
            if not heading or result and heading[1] != result[-1].episode + 1:
                return ()
            line, number, text, score, label = heading
            result.append(MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label))
        return result
    edge = 0
    for name in sorted(panels, key=lambda n: min(b["x"] for b in panels[n].values())):
        controls = panels[name]
        chapter = chapters[name]
        if (len(controls) < 3 or set(controls) != set(range(len(scene_starts(chapter))))
                or not 600 <= chapter.get_total_time() <= 3600):
            return ()
        left = min(b["x"] for b in controls.values())
        top = min(b["y"] for b in controls.values())
        bottom = max(b["y"] + b["size"][1] for b in controls.values())
        lines = [b for b in page.get("lines", ()) if edge <= b.left and b.right <= left
                 and top <= (b.top + b.bottom) / 2 < bottom]
        heading = side_program_heading(lines, ocr)
        if not heading:
            return ()
        number, label, text, score, preview = heading
        if result and number != result[-1].episode + 1:
            return ()
        result.append(MenuTitle.from_ocr(name, text, score, preview, episode=number, episode_label=label))
        edge = max(b["x"] + b["size"][0] for b in controls.values())
    return result


def _still_program_grid(bdmv, page, marks, chapters, ocr):
    """Require one numbered thumbnail per short, regularly spaced chapter."""
    if (not ocr or not ocr.enabled or len(marks) < 3
            or not _contiguous({t for _, t in marks}) or marks[0][1][0] not in chapters
            or any(not b.get("size") or not b["size"][0] > b["size"][1] >= 60 for b, _ in marks)):
        return
    name = marks[0][1][0]
    timeline = chapters[name].timeline
    starts = scene_starts(chapters[name])
    if not timeline.items or len(starts) < 5 or starts[0]:
        return
    end = timeline.items[0].end
    if timeline.duration - end > 30 * PTS_HZ:
        return
    lengths = [b - a for a, b in zip(starts, (*starts[1:], end))]
    if not 120 * PTS_HZ <= min(lengths) <= max(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.1:
        return
    ordered = sorted(marks, key=lambda pair: pair[1])
    if (len(marks) == len(starts) and ordered[0][1][1] == 0 and ordered[-1][1][1] == len(starts) - 1
            and (labels := short_program_labels([b for b, _ in ordered], page.get("lines", ()), ocr))):
        for i, (number, label, text, score, preview) in enumerate(labels, 1):
            yield MenuTitle.from_ocr(name, text, score, preview, i, i + 1, number, label)
        return
    if not page.get("still_item"):
        return
    image = ocr.background(bdmv, page["still_item"])
    if image is None:
        return
    lines = ocr.read(image)
    for button, (_, mark) in marks:
        if reading := numbered_still_title(button, mark + 1, lines):
            text, score, preview, label = reading
            yield MenuTitle.from_ocr(name, text, score, preview, mark + 1, mark + 2, mark + 1, label)


def _selector_runs(page, marks, chapters, ocr):
    """Verify numbered shortcuts against clip boundaries or a separate Play All."""
    if (len(marks) < 6 or any(not b.get("size") for b, _ in marks)
            or len({name for _, (name, _) in marks}) != 1):
        return
    name = marks[0][1][0]
    if name not in chapters:
        return
    timeline = chapters[name].timeline
    ordered = sorted(marks, key=lambda pair: (pair[1], pair[0]["y"]))
    duplicate = ordered[0][1] == ordered[1][1]
    if duplicate:
        # Play All and the first episode both jump to mark zero.
        if (len({b["x"] for b, _ in ordered}) != 1
                or any(a["y"] + a["size"][1] > b["y"] for (a, _), (b, _) in zip(ordered, ordered[1:]))):
            return
        ordered = ordered[1:]
    starts = [i for _, (_, i) in ordered]
    ends = starts[1:] + [len(timeline.marks)]
    if starts[0] or any(b - a < 3 for a, b in zip(starts, ends)):
        return
    if not duplicate:
        joins = _episode_items(timeline)
        if not joins or len(starts) < 2 * len(joins) or not {a for a, _ in joins} <= set(starts):
            return
    lengths = [stop - start for start, stop in (timeline.chapter_range(a + 1, b + 1) for a, b in zip(starts, ends))]
    if min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.15:
        return
    labels = selector_labels([b for b, _ in ordered], page, ocr)
    if labels and (not duplicate or all(t[2] and t[3] >= .92 for t in labels)):
        for a, b, (number, label, title, score, preview) in zip(starts, ends, labels):
            yield MenuTitle.from_ocr(name, title, score, preview, a + 1, b + 1, number, label)


def _short_program_grid(page, marks, chapters, ocr):
    """Require one menu jump per independent item and a complete set of printed counters."""
    if len(marks) < 5 or any(not b.get("size") for b, _ in marks):
        return
    names = {name for _, (name, _) in marks}
    if len(names) != 1 or not names <= chapters.keys():
        return
    name, = names
    timeline = chapters[name].timeline
    items = timeline.items[:len(marks)]
    if (len(items) != len(marks) or len({p.stem for p in items}) != len(items)
            or items[0].start or timeline.duration - items[-1].end > 30 * PTS_HZ):
        return
    lengths = [p.end - p.start for p in items]
    if (not 120 * PTS_HZ <= min(lengths) <= max(lengths) < 600 * PTS_HZ
            or max(lengths) > 1.4 * min(lengths) and not (
                max(lengths[:-1]) <= 1.05 * min(lengths[:-1]) and lengths[-1] <= 2 * min(lengths[:-1]))):
        return
    ordered = sorted(marks, key=lambda pair: pair[1])
    starts = [i for _, (_, i) in ordered]
    if any(not 0 <= i < len(timeline.marks) or timeline.marks[i] != p.start for i, p in zip(starts, items)):
        return
    labels = short_program_labels([b for b, _ in ordered], page.get("lines", ()), ocr)
    if labels:
        ends = starts[1:] + [len(timeline.marks)]
        for a, b, (number, label, title, score, preview) in zip(starts, ends, labels):
            yield MenuTitle.from_ocr(name, title, score, preview, a + 1, b + 1, number, label)


def _printed_chapters(page, buttons, titles, objects, switch, linked=None, *, ocr=None, chapters=None, marks=None,
                      headings=None):
    """Match each heading with its row of chapter buttons, or the single chapter panel."""
    lines = page.get("lines", ())
    if not lines and not linked and not page.get("source"):
        return
    # A single readable heading does not necessarily describe the entire page.
    if marks is None:
        marks, _ = _page_targets(buttons, titles, objects, switch, chapters)
    if not marks:
        return
    if headings is None:
        headings = chapter_headings(page, marks, ocr)
    if linked and linked[1] and chapters and len(marks) >= 4:
        # A hidden shortcut to the next episode is not part of this
        # chapter panel. Require the visible buttons to span one PlayItem.
        visible = [(b, target) for b, target in marks if b.get("size")]
        hidden = [target for b, target in marks if not b.get("size")]
        if len(hidden) == 1 and _contiguous({t for _, t in visible}):
            name, first = min(t for _, t in visible)
            after = max(t[1] for _, t in visible) + 1
            if (hidden[0] == (name, after) and name in chapters
                    and (first, after) in _episode_items(chapters[name].timeline)):
                marks = visible
    if linked or len(headings) >= 2:
        if entry := _side_chapter_column(marks, linked, headings):
            yield entry
            return
    if not headings and lines and (entries := _column_episodes(page, marks, chapters)):
        yield from entries
        return
    if headings and chapters and lines and (entries := tuple(_stacked_panels(lines, headings, marks, chapters, ocr))):
        yield from entries
        return
    if headings and chapters and lines and (entries := tuple(_panel_breaks(page, headings, marks, chapters))):
        yield from entries
        matched = {t.playlist for t in entries}
        marks = [(b, target) for b, target in marks if target[0] not in matched]
        if not marks:
            return
        headings = chapter_headings(page, marks, ocr)
    xs, ys = zip(*[(b["x"], b["y"]) for b, _ in marks])
    single_panel = max(xs) - min(xs) < 160 or max(ys) - min(ys) < 20
    if len(headings) == 1 and not linked and len(set(xs)) == 1 and len(set(ys)) >= 3:
        # A numbered scene aligned with its own jump is not the heading
        # of the entire column, even if the other labels were unreadable.
        line, number, *_ = headings[0]
        if number and any(mark + 1 == number and b["y"] <= (line.top + line.bottom) / 2 < b["y"] + b["size"][1]
                          for b, (_, mark) in marks if b.get("size")):
            headings = []
    if not single_panel and not headings and not linked and chapters:
        if lines and (strips := _captioned_rows(lines, marks, chapters)):
            yield from strips
            return
        if lines and (columns := tuple(_numbered_columns(page, marks, chapters, ocr))):
            yield from columns
            return
        headings = _counter_rows(lines, marks, chapters)
    if single_panel and linked and (linked[2] or not headings and not linked[4]):
        # The inactive tabs can still display other episode names.
        headings = [linked]
    elif (single_panel and linked and len(headings) >= 2 and len(set(xs)) == 1
          and _contiguous({t for _, t in marks}) and all(b.get("size") for b, _ in marks)
          and all(h[0].bottom <= min(ys) for h in headings)):
        # Opening a tab can expand a single indented chapter column.
        # The earlier episode tabs remain visible above the current one.
        ordered = sorted(headings, key=lambda h: h[0].top)
        line = ordered[-1][0]
        if (len({h[1] - i for i, h in enumerate(ordered)}) == 1
                and all(abs(h[0].left - line.left) < line.bottom - line.top for h in ordered)
                and line.left < min(xs) < line.right and min(ys) - line.bottom <= line.bottom - line.top):
            headings = ordered[-1:]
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
    by_heading = (_side_by_side_panels(headings, marks, chapters) if headings else
                  _chapter_panels(lines, marks) if not linked else {})
    # A page can stack several chapter panels, each opening a different episode
    # playlist. Associate a heading with its panel, not just the first button row.
    names = {name for _, (name, _) in marks}
    if len(headings) == len(names) > 1 and all(h[1] for h in headings):
        panels = {}
        for name in names:
            controls = [b for b, (target, _) in marks if target == name]
            left = min(b["x"] for b in controls)
            right = max(b["x"] + b.get("size", (0, 0))[0] for b in controls)
            top = min(b["y"] for b in controls)
            above = [h for h in headings if h[0].bottom <= top and left <= (h[0].left + h[0].right) / 2 <= right]
            if above:
                heading = max(above, key=lambda h: h[0].bottom)
                panels[heading] = {target for _, target in marks if target[0] == name}
        if len(panels) == len(headings) and all(_contiguous(group) for group in panels.values()):
            by_heading = panels
    for button, target in (marks if headings and not by_heading else ()):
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
    # A single episode's buttons may wrap across rows. Complete a partial
    # row only when the menu contains every mark of that authored episode.
    if chapters and len(names) == 1 and len(by_heading) > 1:
        name = next(iter(names))
        if name in chapters:
            available = {target for _, target in marks}
            if len(available) == len(by_heading):
                entries = tuple(_episode_rows(chapters[name].timeline, by_heading))
                if entries:
                    yield from entries
                    return
            for first, after in _episode_items(chapters[name].timeline):
                span = {(name, n) for n in range(first, after)}
                owners = [group for group in by_heading.values() if group & span]
                if len(owners) == 1 and owners[0] < span <= available:
                    owners[0].update(span)
    assigned = set()
    for (line, number, text, confidence, label), targets in by_heading.items():
        if _contiguous(targets) and not any(
                other is not targets and other.intersection(targets) for other in by_heading.values()):
            # Do not let a missed ordinal extend a numbered heading
            # through the next independently chaptered episode.
            owner, first = min(targets)
            if number and len(by_heading) >= 2 and chapters and owner in chapters:
                spans = _episode_items(chapters[owner].timeline)
                if len(spans) >= 3 and all(b - a >= 4 for a, b in spans):
                    after = dict(spans).get(first)
                    if after and (owner, after) in targets:
                        targets = {t for t in targets if t[1] < after}
            # A chapter key immediately below a counter can be mistaken
            # for the episode title. Keep the ordinal and its own crop.
            if number and text and chapter_label(text) and any(
                    b.text == text and any(target in targets and control.get("size")
                                           and control["y"] <= (b.top + b.bottom) / 2 < control["y"] + control["size"][1]
                                           for control, target in marks) for b in lines):
                text = ""
                line = replace(line, preview=caption_preview([line]))
            assigned.update(targets)
            preview = line.preview or caption_preview([line])
            yield MenuTitle.from_ocr(min(targets)[0], text, confidence, preview,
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
            # Tall vertical keys have their own lettering in the upper
            # half. It is not a shared heading across the chapter row.
            if all(b["size"][1] >= 2 * b["size"][0] for b, _ in row):
                continue
            bounds = left, y - 4, right, y + height // 2
        elif len(rows) == 1:
            bounds = left, y - 2 * height, right, y
        else:
            continue
        if banner := chapter_banner(page, bounds, ocr):
            line, number, text, confidence, label = banner
            if number or matches_item:
                yield MenuTitle.from_ocr(name, text, confidence, line.preview, first + 1, last + 2, number, label)


def _table_episodes(name, page, choices):
    """The register table establishes the cuts even when no lettering can be read."""
    captions = []
    for (first, after), button in choices:
        lines = button_lines(button, page.get("lines", ()))
        text = " ".join(line.text for row in text_rows(lines) for line in row)
        if parsed := numbered_caption(text):
            number, label, title = parsed
            captions.append(MenuTitle.from_ocr(name, title, min(line.score for line in lines),
                                               caption_preview(lines), first, after, number, label))
    if len(captions) == len(choices) and all(b.episode == a.episode + 1 for a, b in zip(captions, captions[1:])):
        return tuple(replace(t, indexed=True) for t in captions)
    return tuple(MenuTitle(name, "", first, after, usable=False, indexed=True) for (first, after), _ in choices)


def _program_badges(buttons, page, ocr):
    """Isolate a detached counter column from wrapped program titles."""
    badges = {}
    for b in buttons:
        if "program_index" not in b or not b.get("chapter"):
            continue
        boxes = sorted(button_lines(b, page.get("lines", ())), key=lambda line: line.left)
        if (len(boxes) < 2 or not re.fullmatch(r"[0-9]{1,4}", boxes[0].text)
                or boxes[0].right >= boxes[1].left):
            continue
        badges[b["id"]] = b, boxes[0], boxes[1:]
    # Repeated layers of the same button count only once.
    offsets = {}
    for b, badge, _ in badges.values():
        delta = int(badge.text) - b["program_index"]
        if delta > 0 and badge.score >= .92:
            offsets.setdefault(delta, set()).add(b["program_index"])
    agreed = [delta for delta, indexes in offsets.items() if len(indexes) >= 3]
    if len(agreed) != 1:
        return
    for key, (b, badge, boxes) in badges.items():
        text, label, score = button_text(b, sorted(boxes, key=lambda line: line.top), ocr=ocr)
        if text and not label:
            number = int(badge.text) if int(badge.text) == agreed[0] + b["program_index"] else 0
            yield key, MenuTitle.from_ocr(b["chapter"][0], text, score, button_preview(b, page),
                                          episode=number, episode_label=badge.text if number else "")


def _playlist_ordinals(buttons, page):
    """Split lettering and oversized digits may arrive in the opposite OCR order."""
    captions = []
    for button in buttons:
        targets = button.get("destination", ())
        if len(targets) != 1 or button.get("chapter"):
            continue
        boxes = button_lines(button, page.get("lines", ()))
        if len(boxes) < 2:
            continue
        text = " ".join(b.text.strip() for b in sorted(boxes, key=lambda b: b.left))
        # Ignore a single detached list marker only before an explicit ordinal.
        parsed = numbered_caption(text) or numbered_caption(re.sub(r"^.\s+", "", text))
        if parsed and not parsed[2] and max(b.top for b in boxes) < min(b.bottom for b in boxes):
            title = MenuTitle.from_ocr(targets[0], "", min(b.score for b in boxes), caption_preview(boxes),
                                       episode=parsed[0], episode_label=parsed[1])
            captions.append((button["y"], button["x"], button["id"], title))
    ordered = [t for _, _, _, t in sorted(captions, key=lambda item: item[:2])]
    if (len(ordered) >= 2 and len({t.playlist for t in ordered}) == len(ordered)
            and all(b.episode == a.episode + 1 for a, b in zip(ordered, ordered[1:]))):
        return {key: title for _, _, key, title in captions}
    return {}


def _sidebar_tabs(page, buttons, panels, pages, chapters, name):
    """Match a persistent two-line episode index to its returning chapter pages."""
    tabs = sorted(((b, panels[key]) for b in buttons
                   if (key := (page.get("ig_clip"), b.get("page_link"))) in panels), key=lambda v: v[0]["y"])
    if (len(tabs) < 3 or len({b["x"] for b, _ in tabs}) != 1
            or any(t[0] != name for _, (t, _) in tabs)
            or any(a["y"] + a["size"][1] > b["y"] for (a, _), (b, _) in zip(tabs, tabs[1:]))):
        return
    left = tabs[0][0]["x"]
    top = tabs[0][0]["y"]
    bottom = tabs[-1][0]["y"] + tabs[-1][0]["size"][1]
    # The entire index becomes a single return button on a chapter page.
    # Read each row across those pages to discard focus and cursor artifacts.
    copies = [p for p in pages if p.get("ig_clip") == page.get("ig_clip")
              and any(b.get("page_link") == page["id"] and b.get("size") and b["x"] == left
                      and b["y"] <= top and b["y"] + b["size"][1] >= bottom
                      for g in p["bogs"] for b in g["buttons"])]
    if not {b["page_link"] for b, _ in tabs} <= {p["id"] for p in copies}:
        return
    ranges = {}
    offsets = []
    for i, (button, ((_, first), after)) in enumerate(tabs):
        titles = []
        labels = {}
        for panel in [page, *copies]:
            lines = sorted(button_lines(button, panel.get("lines", ())), key=lambda line: line.top)
            if len(lines) != 2 or lines[1].top - lines[0].top < button["size"][1] / 3:
                continue
            if lines[1].score >= .92:
                titles.append(lines[1])
            if counter := ordinal_heading(lines[0]):
                labels[counter[1]] = counter[4]
        if len(titles) < 2 or len({t.text for t in titles}) != 1 or len(labels) > 1:
            return
        title = max(titles, key=lambda t: t.score)
        number, label = next(iter(labels.items()), (0, ""))
        # Check the ordinals as a sequence, independently of the repeated
        # title text. Leave an unreadable ordinal blank even inside a run.
        if number:
            offsets.append(number - i)
        entry = MenuTitle.from_ocr(name, title.text, title.score, button_preview(button, page),
                                   first + 1, after + 1, number, label)
        ranges[first, after] = {replace(entry, indexed=True)}
    if (len(ranges) == len(tabs) and len(offsets) >= max(3, len(tabs) - 1) and len(set(offsets)) == 1
            and list(ranges) == sorted(ranges)):
        yield from _loop_index({name: ranges}, chapters)


def _chapter_tabs(page, buttons, panels, pages, chapters, name, ocr):
    """Match named links to chapter pages with a return button in the same position."""
    rows = []
    for button in buttons:
        panel = page.get("ig_clip"), button.get("page_link")
        if panel not in panels:
            continue
        (playlist, first), after = panels[panel]
        target = [p for p in pages if (p.get("ig_clip"), p["id"]) == panel]
        if len(target) != 1 or playlist != name:
            return
        x, y = button["x"], button["y"]
        w, h = button["size"]
        if not any(b.get("page_link") == page["id"] and b.get("size") and b["y"] == y
                   and abs(b["x"] - x) + abs(b["size"][0] - w) < h
                   for g in target[0]["bogs"] for b in g["buttons"]):
            return
        # The highlight may end just inside the last glyph. Match
        # using the center and baseline of the printed title.
        lines = [l for l in page.get("lines", ()) if l.score >= .75 and x < (l.left + l.right) / 2 < x + w]
        titles = [l for l in lines if y + h / 4 < (l.top + l.bottom) / 2 < y + h]
        if len(titles) != 1 or chapter_label(titles[0].text):
            return
        title, = titles
        labels = [l for l in lines if y - h < l.top < y and abs(l.bottom - title.top) < h / 3]
        if len(labels) != 1:
            return
        rows.append((y, first, after, labels[0], title))
    if len(rows) < 3 or len({row[0] for row in rows}) != len(rows):
        return
    rows.sort()
    if [(a, b) for _, a, b, _, _ in rows] != _episode_items(chapters[name].timeline):
        return
    # The same counter must advance with the actual PlayItems. An
    # unreadable number leaves only the independently verified title.
    numbers = {}
    prefixes = set()
    for i, (_, _, _, label, title) in enumerate(rows):
        if counter := tab_counter(label, title, ocr):
            prefixes.add(counter[0])
            numbers[i] = counter[1:]
    if len(prefixes) != 1 or len(numbers) < len(rows) - 1 or len({n - i for i, (n, _) in numbers.items()}) != 1:
        return
    ranges = {}
    for i, (_, first, after, label, title) in enumerate(rows):
        number, text = numbers.get(i, (0, ""))
        preview = band_preview([label, title], ((label.top - 3, title.top), (title.top, title.bottom + 3)))
        entry = MenuTitle.from_ocr(name, title.text, title.score, preview, first + 1, after + 1, number, text)
        ranges[first, after] = {replace(entry, indexed=True)}
    yield from _loop_index({name: ranges}, chapters)


def _wrapped_tabs(page, buttons, panels, chapters, ocr):
    """A row of tabs can open a separate complete chapter strip for each episode."""
    if not ocr or not page.get("source"):
        return
    tabs = sorted(((b, panels[key]) for b in buttons
                   if (key := (page.get("ig_clip"), b.get("page_link"))) in panels), key=lambda v: v[0]["x"])
    if (len(tabs) < 3 or any(a["x"] + a["size"][0] > b["x"] for (a, _), (b, _) in zip(tabs, tabs[1:]))
            or max(b["y"] for b, _ in tabs) >= min(b["y"] + b["size"][1] for b, _ in tabs)):
        return
    name = tabs[0][1][0][0]
    if name not in chapters or any(target[0] != name for _, (target, _) in tabs):
        return
    spans = [(target[1], end) for _, (target, end) in tabs]
    if spans[0][0] or spans[-1][1] != len(chapters[name].timeline.marks) or any(
            a[1] != b[0] for a, b in zip(spans, spans[1:])):
        return
    # Require independent chapter grids and similar program lengths.
    # OCR confidence governs naming, never the positions of these jumps.
    timeline = chapters[name].timeline
    lengths = [end - start for start, end in (timeline.chapter_range(a + 1, b + 1) for a, b in spans)]
    if min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.15:
        return
    entries = []
    for (button, _), (first, after) in zip(tabs, spans):
        entry = stacked_tab(button, page, ocr)
        if not entry:
            return
        number, label, title, score, preview = entry
        caption = MenuTitle.from_ocr(name, title, score, preview, first + 1, after + 1, number, label)
        entries.append(replace(caption, indexed=True))
    if (sum(bool(t.text) for t in entries) >= 2
            and all(b.episode == a.episode + 1 for a, b in zip(entries, entries[1:]))):
        yield from entries


def _split_story_index(pages, chapters):
    """Match adjacent A/B story headings to a single regular episode clock."""
    columns = {}
    for page in pages:
        controls = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b.get("chapter")]
        if not controls:
            continue
        top = min(b["y"] for b in controls)
        for line in page.get("lines", ()):
            if line.score < .9 or not 0 <= top - line.bottom <= line.bottom - line.top:
                continue
            hits = [b for b in controls if b["y"] == top and b["x"] <= (line.left + line.right) / 2
                    < b["x"] + b["size"][0]]
            if len(hits) != 1:
                continue
            part = ""
            text = line.text
            parts = numbered_caption(text)
            if not parts:
                # Remove the part letter only from a recognized ordinal.
                suffix = re.match(r"\D*\d{1,4}([AB])(?=[^\W\d_])", text)
                if not suffix:
                    continue
                part = suffix[1]
                parts = numbered_caption(text[:suffix.start(1)] + text[suffix.end(1):])
            if parts and parts[2]:
                name, mark = hits[0]["chapter"]
                columns.setdefault(name, {}).setdefault(mark, set()).add((*parts, part, line))
    for name, headings in columns.items():
        if name not in chapters or len(headings) < 4 or any(len(v) != 1 for v in headings.values()):
            continue
        clock = chapters[name].timeline
        rows = [(mark, *next(iter(values))) for mark, values in sorted(headings.items())]
        if rows[0][0] or rows[-1][0] >= len(clock.marks) or not any(row[4] for row in rows):
            continue
        entries = []
        pending = iter(rows)
        for start, number, label, title, part, line in pending:
            if part == "B":
                break
            score = line.score
            preview = caption_preview([line])
            if part == "A":
                following = next(pending, None)
                if not following or following[1:3] != (number, label) or following[4] != "B":
                    break
                _, _, _, second, _, other = following
                title += " / " + second
                score = min(score, other.score)
                preview = numbered_preview(None, line, other)
            if entries and entries[-1].episode + 1 != number:
                break
            entries.append(MenuTitle.from_ocr(name, title, score, preview, start=start + 1,
                                              episode=number, episode_label=label))
        else:
            ends = [t.start for t in entries[1:]] + [len(clock.marks) + 1]
            lengths = [y - x for x, y in (clock.chapter_range(t.start, b) for t, b in zip(entries, ends))]
            if (len(entries) >= 3 and min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.05
                    and all(b - t.start >= 3 for t, b in zip(entries, ends))):
                yield from (replace(t, end=b) for t, b in zip(entries, ends))


def _tiled_chapter_index(pages, chapters):
    """Match adjacent episode tiles with a wide first key and a split row underneath."""
    tables = {}
    for page in pages:
        controls = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b.get("chapter")]
        if len(controls) < 6 or len({b["chapter"][0] for b in controls}) != 1:
            continue
        name = controls[0]["chapter"][0]
        top = min(b["y"] for b in controls)
        tiles = sorted((b for b in controls if b["y"] == top), key=lambda b: b["x"])
        if name not in chapters or len(tiles) < 2:
            continue
        columns = []
        for tile in tiles:
            left = tile["x"]
            right = left + tile["size"][0]
            keys = [b for b in controls if left <= b["x"] < b["x"] + b["size"][0] <= right]
            row = sorted((b for b in keys if b["y"] == top + tile["size"][1]), key=lambda b: b["x"])
            if (len(row) != 2 or row[0]["x"] != left or row[1]["x"] + row[1]["size"][0] != right
                    or row[0]["x"] + row[0]["size"][0] != row[1]["x"]):
                break
            jumps = [b["chapter"][1] for b in (tile, *row)]
            if jumps != list(range(jumps[0], jumps[0] + 3)):
                break
            lines = sorted((t for t in page.get("lines", ()) if 0 <= top - t.bottom <= t.bottom - t.top
                            and left < (t.left + t.right) / 2 < right), key=lambda t: (t.left, t.top))
            if not lines or min(t.score for t in lines) < .85:
                break
            parts = numbered_caption(lines[0].text) if len(lines) == 1 else None
            if (not parts and len(lines) == 3 and lines[0].right < lines[2].left
                    and lines[1].right < lines[2].left and lines[0].top < lines[1].top):
                parts = 0, lines[0].text + " " + lines[1].text, lines[2].text
            if not parts or not parts[2]:
                break
            columns.append((jumps[0], sorted(b["chapter"][1] for b in keys), parts, lines))
        else:
            if sum(len(c[1]) for c in columns) == len(controls):
                tables.setdefault((page.get("ig_clip"), name), []).extend(columns)
    for (_, name), columns in tables.items():
        columns.sort(key=lambda c: c[0])
        timeline = chapters[name].timeline
        starts = [c[0] for c in columns]
        ends = starts[1:] + [len(timeline.marks)]
        if starts[0] or len(set(starts)) != len(starts):
            continue
        ranges = [timeline.chapter_range(a + 1, b + 1) for a, b in zip(starts, ends)]
        lengths = [end - start for start, end in ranges]
        numbered = columns if columns[-1][2][0] else columns[:-1]
        joins = {p.start for p in timeline.items if p.end - p.start >= 600 * PTS_HZ}
        if (len(numbered) < 2 or not numbered[0][2][0] or len({c[2][0] - i for i, c in enumerate(numbered)}) != 1
                or min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.05
                or any(not end - 2 <= c[1][-1] < end for c, end in zip(columns, ends))
                or not joins <= {a for a, _ in ranges}):
            continue
        for (first, _, (number, label, title), lines), after in zip(columns, ends):
            yield MenuTitle.from_ocr(name, title, min(t.score for t in lines), caption_preview(lines),
                                     first + 1, after + 1, number, label)


def _paired_panel_index(pages, chapters, ocr):
    """Two parallel chapter columns can address consecutive cuts of the same episode."""
    tables = {}
    for page in pages:
        controls = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b.get("chapter")]
        names = {b["chapter"][0] for b in controls}
        columns = {b["x"] for b in controls}
        if len(columns) != 2 or len(names) != 1 or len(controls) < 4:
            continue
        name, = names
        if name not in chapters or len(chapters[name].timeline.items) != 1:
            continue
        groups = [sorted((b["y"], b["chapter"][1]) for b in controls if b["x"] == x) for x in columns]
        a, b = sorted(groups, key=lambda group: group[0][1])
        if (min(len(a), len(b)) < 2 or a[-1][1] >= b[0][1]
                or any(y != z for (y, _), (z, _) in zip(a, b))
                or any(j <= i for (_, i), (_, j) in zip(a + b, (a + b)[1:]))):
            continue
        marks = chapters[name].timeline.marks
        offsets = [marks[j] - marks[i] for (_, i), (_, j) in zip(a, b)]
        if min(offsets) < 180 * PTS_HZ or max(offsets) - min(offsets) > 2 * PTS_HZ:
            continue
        tables.setdefault((page.get("ig_clip"), name), []).append(
            (a[0][1], b[0][1], b[-1][1], page, controls))
    for (_, name), panels in tables.items():
        if len(panels) < 3:
            continue
        panels.sort(key=lambda t: t[0])
        timeline = chapters[name].timeline
        marks = [*timeline.marks, timeline.duration]
        ends = [a for a, *_ in panels[1:]] + [len(marks) - 1]
        lengths = [marks[end] - marks[a] for (a, *_), end in zip(panels, ends)]
        if (panels[0][0] or marks[0] or max(lengths) - min(lengths) > 3 * PTS_HZ
                or any(last + 1 != end or abs(2 * marks[mid] - marks[a] - marks[end]) > 3 * PTS_HZ
                       for (a, mid, last, *_), end in zip(panels, ends))):
            continue
        headings = [paired_panel_title(page, controls, ocr) for *_, page, controls in panels]
        anchors = [h[0] - i for i, h in enumerate(headings) if h and h[0]]
        if len(anchors) < 2 or len(set(anchors)) != 1 or min(anchors) < 1:
            continue
        for (start, *_), end, heading in zip(panels, ends, headings):
            if heading:
                number, label, title, score, preview = heading
                yield MenuTitle.from_ocr(name, title, score, preview, start + 1, end + 1, number, label)
            else:
                yield MenuTitle(name, "", start + 1, end + 1, usable=False, indexed=True)


def _side_panel_index(pages, chapters, ocr):
    """Verify one caption per linked panel against a complete run of item starts."""
    tables = {}
    for page in pages:
        controls = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b.get("chapter")]
        later = [b for b in controls if b["chapter"][1]]
        if len(later) < 3:
            continue
        if len({b["x"] for b in later}) == 1:
            controls = [b for b in controls if b["x"] == later[0]["x"]]
        targets = {b["chapter"] for b in controls}
        if len(targets) != len(controls) or not _contiguous(targets):
            continue
        name, start = min(targets)
        if name in chapters:
            tables.setdefault((page.get("ig_clip"), name), []).append((start, len(targets), page, controls))
    for (_, name), panels in tables.items():
        if len(panels) < 4:
            continue
        panels.sort(key=lambda t: t[0])
        clock = chapters[name].timeline
        starts = [a for a, *_ in panels]
        ends = starts[1:] + [len(clock.marks)]
        if (starts[0] or any(a + n != b for (a, n, *_), b in zip(panels, ends))
                or not clock.marks or clock.marks[0] or any(n < 4 for _, n, *_ in panels)):
            continue
        # A separate ending can lie between the episode and a longer
        # unnumbered special. Only the long items define episode starts.
        items = [p for p in clock.items if p.end - p.start >= 600 * PTS_HZ]
        if (len(items) != len(starts) or any(not 0 <= clock.marks[i] - p.start <= 2 * PTS_HZ
                                            for i, p in zip(starts, items))):
            continue
        captions = [side_panel_caption(page, keys, ocr) for _, _, page, keys in panels]
        if not all(captions):
            continue
        parts = [re.fullmatch(r"([^\W\d_]+[.])([0-9]{1,4})\s*(\S.*)", t) for t, _, _ in captions]
        if not any(parts):
            parts = [re.fullmatch(r"()([0-9]{1,4})[^\W\d_]\s*(\S.*)", t) for t, _, _ in captions]
        regular = parts if parts[-1] else parts[:-1]
        if (not all(regular) or len({m[1] for m in regular}) != 1
                or len({int(m[2]) - i for i, m in enumerate(regular)}) != 1 or not int(regular[0][2])
                or len({m[3] for m in regular}) != len(regular)):
            continue
        if not parts[-1] and (not regular[0][1] or not re.match(r"[A-Z]{2,5}\W*[^\x00-\x7f]", captions[-1][0])):
            continue
        for start, end, part, (text, score, preview) in zip(starts, ends, parts, captions):
            number, label = 0, ""
            if part:
                number, label, text = int(part[2]), text[:part.start(3)].strip(), part[3]
            yield MenuTitle.from_ocr(name, text, score, preview, start + 1, end + 1, number, label)


def _sparse_panel_index(pages, chapters, ocr):
    """Check episode panels that omit credit jumps and the short final card."""
    tables = {}
    for page in pages:
        buttons = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b["commands"]]
        controls = [b for b in buttons if b.get("chapter")]
        targets = {b["chapter"] for b in controls}
        if len(targets) < 4 or len(targets) != len(controls) or min(targets)[0] != max(targets)[0]:
            continue
        name, start = min(targets)
        if name in chapters:
            key = page.get("ig_clip"), name
            tables.setdefault(key, []).append((start, max(targets)[1], page, controls, buttons))
    for (_, name), panels in tables.items():
        if len(panels) < 4:
            continue
        panels.sort(key=lambda t: t[0])
        timeline = chapters[name].timeline
        marks = [*timeline.marks, timeline.duration]
        starts = [a for a, *_ in panels]
        ends = starts[1:] + [len(marks) - 1]
        if (starts[0] and not (starts[0] == 2 and timeline.items[0].end == marks[starts[0]] < 600 * PTS_HZ)
                or any(last != end - 2 for (_, last, *_), end in zip(panels[:-1], ends))
                or panels[-1][1] not in (ends[-1] - 1, ends[-1] - 2)):
            continue
        # The omitted card, long episode clock and both credit positions
        # must recur together. The finale can drop a credit or the card.
        lengths = [marks[b] - marks[a] for a, b in zip(starts, ends)]
        if (min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.03
                or any(not 5 * PTS_HZ <= marks[b] - marks[b - 1] <= 25 * PTS_HZ
                       or not any(87 * PTS_HZ <= marks[i + 1] - marks[i] <= 93 * PTS_HZ for i in (a, a + 1))
                       or not 87 * PTS_HZ <= marks[b - 2] - marks[b - 3] <= 93 * PTS_HZ
                       for a, b in zip(starts[:-1], ends[:-1]))):
            continue
        entries = []
        for (start, _, page, controls, buttons), end in zip(panels, ends):
            title = MenuTitle(name, "", start + 1, end + 1, usable=False, indexed=True)
            if reading := chapter_screen_title(page, controls, ocr):
                number, label, text, score, preview = reading
                if number and text:
                    title = MenuTitle.from_ocr(name, text, score, preview, start + 1, end + 1, number, label)
            else:
                # The only active tab to the left can focus the first
                # chapter button, with every other tab non-interactive.
                left = min(b["x"] for b in controls)
                tabs = [b for b in buttons if b["x"] + b["size"][0] <= left
                        and len(b["commands"]) == 12 and b["commands"][:4] == struct.pack(">I", 0x51c00003)
                        and struct.unpack_from(">I", b["commands"], 4)[0] == PSR + controls[0]["id"]]
                if len(tabs) == 1 and len(lines := button_lines(tabs[0], page.get("lines", ()))) == 1:
                    line, = lines
                    if line.score >= .92 and not chapter_label(line.text):
                        title = MenuTitle.from_ocr(name, line.text, line.score, caption_preview(lines),
                                                   start + 1, end + 1)
            entries.append(title)
        anchors = [t.episode - i for i, t in enumerate(entries) if t.episode]
        if (len({t.text for t in entries if t.text}) >= len(entries) - 1
                and (not anchors or len(anchors) >= len(entries) - 1 and len(set(anchors)) == 1)):
            yield from entries


def _numbered_tab_index(pages, linked, chapters):
    """Match recurring title tabs to a complete sequence of chapter panels."""
    if len(linked) < 3 or len({p["id"] for p in pages}) != len(pages):
        return
    panels = {}
    for page in pages:
        tab = linked.get(page["id"])
        if not tab or tab[1] or tab[3] < .9:
            continue
        label = re.fullmatch(r"(([A-Za-z]{2,12})\s*(\d{1,4}))\s*([^\d\s].*)", tab[2])
        if not label:
            continue
        targets = {b["chapter"] for g in page["bogs"] for b in g["buttons"] if b.get("chapter")}
        if len(targets) < 3 or len({name for name, _ in targets}) != 1:
            continue
        name = min(targets)[0]
        if name in chapters:
            panels.setdefault((name, label[2]), []).append((int(label[3]), label, tab, targets))
    for (name, _), group in panels.items():
        group.sort(key=lambda t: t[0])
        if len(group) < 3 or len({n - i for i, (n, *_) in enumerate(group)}) != 1:
            continue
        # The same dormant button can be present at the same mark on
        # every page. Require each panel to cover its full disjoint range.
        common = set.intersection(*(row[3] for row in group))
        if len(common) > 1:
            continue
        first = 0
        spans = {}
        for number, label, tab, targets in group:
            active = {t for t in targets if t[1] >= first}
            if (not (targets - active) <= common or not _contiguous(active) or min(active)[1] != first
                    or len(active) < 3):
                break
            after = first + len(active)
            line = tab[0]
            spans[first, after] = {MenuTitle.from_ocr(name, label[4], tab[3], line.preview or caption_preview([line]),
                                                       first + 1, after + 1, number, label[1])}
            first = after
        else:
            yield from _loop_index({name: spans}, chapters)


def _chapter_row_index(pages, chapters, ocr):
    """Cross-check a play index against its separate chapter panels."""
    panels = {}
    for page in pages:
        jumps = {b["chapter"] for g in page["bogs"] for b in g["buttons"] if b.get("chapter")}
        if len(jumps) >= 3 and _contiguous(jumps):
            panels[page.get("ig_clip"), page["id"]] = min(jumps), max(jumps)[1] + 1
    if len(panels) < 3:
        return
    for page in pages:
        buttons = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and not b.get("auto")]
        play = sorted((b for b in buttons if b.get("chapter")), key=lambda b: b["y"])
        if not play:
            yield from _wrapped_tabs(page, buttons, panels, chapters, ocr)
            continue
        name, start = play[0]["chapter"]
        if start or name not in chapters:
            continue
        if len(play) == 1:
            yield from _sidebar_tabs(page, buttons, panels, pages, chapters, name)
            yield from _chapter_tabs(page, buttons, panels, pages, chapters, name, ocr)
        if len(play) < 3 or len({b["x"] for b in play}) != 1:
            continue
        clock = chapters[name].timeline
        rows = []
        for i, button in enumerate(play):
            mark = button["chapter"]
            # The next link opens a panel whose first chapter must be
            # this exact play target, up to the following episode's jump.
            links = [b for b in buttons if button["y"] < b["y"] and b.get("page_link") is not None
                     and (page.get("ig_clip"), b["page_link"]) in panels
                     and (i + 1 == len(play) or b["y"] < play[i + 1]["y"])]
            if len(links) != 1:
                break
            link, = links
            first, after = panels.get((page.get("ig_clip"), link["page_link"]), (None, None))
            if first != mark or mark[0] != name or mark[1] != start or after > len(clock.marks):
                break
            entry = numbered_cursor(button, link["y"], page.get("lines", ()))
            if entry:
                line, number, text, score, label = entry
                rows.append(MenuTitle.from_ocr(name, text, score, line.preview, start + 1, after + 1, number, label))
            else:
                rows.append(MenuTitle(name, "", start + 1, after + 1, usable=False, indexed=True))
            start = after
        else:
            offsets = {t.episode - i for i, t in enumerate(rows) if t.episode}
            lengths = [b - a for a, b in (clock.chapter_range(t.start, t.end) for t in rows)]
            if (start >= len(scene_starts(chapters[name])) and len(offsets) == 1
                    and sum(t.usable for t in rows) * 2 > len(rows)
                    and min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.15):
                yield from rows


def _episode_cards(pages, actions, chapters):
    """Match one numbered preview card and one playback command per page."""
    if len(pages) < 4 or len({p["id"] for p in pages}) != len(pages):
        return
    plays = {}
    for action in actions:
        if action.play and not action.slot:
            plays.setdefault(action.page, set()).add(action.play)
    cards = {}
    for page in pages:
        choices = plays.get(page["id"], ())
        if len(choices) != 1 or not page.get("cards"):
            continue
        play, = choices
        if play.playlist not in chapters or play.mark is None:
            continue
        mark = _entry_index(chapters[play.playlist], play.mark)
        headings = [h for h in episode_headings(page.get("lines", ())) if h[1] and h[2]]
        if mark is not None and len(headings) == 1:
            cards.setdefault(play.playlist, []).append((mark, headings[0]))
    for name, entries in cards.items():
        spans = _episode_items(chapters[name].timeline)
        entries.sort(key=lambda t: t[0])
        if (len(entries) < 3 or [i for i, _ in entries] != [first for first, _ in spans]
                or len({h[1] - i for i, (_, h) in enumerate(entries)}) != 1
                or max(h[0].top for _, h in entries) >= min(h[0].bottom for _, h in entries)):
            continue
        for (_, (line, number, text, score, label)), (first, after) in zip(entries, spans):
            yield MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label)


def _episode_tabs(pages, linked, actions, chapters):
    """Match the ordinal on a tab to the play command on its active page."""
    if len(linked) < 2 or len({p["id"] for p in pages}) != len(pages):
        return
    by_id = {p["id"]: p for p in pages}
    rows = {}
    for action in actions:
        play = action.play
        tab = linked.get(action.page)
        if (not play or action.slot or not tab or not tab[1] or tab[2] or tab[3] < .92
                or play.playlist not in chapters or play.item not in (None, 0) or action.page not in by_id):
            continue
        page = by_id[action.page]
        button = next((b for g in page["bogs"] for b in g["buttons"] if b["id"] == action.button), None)
        boxes = button_lines(button, page.get("lines", ())) if button else ()
        if len(boxes) != 1 or not (label := ordinal_heading(boxes[0])) or label[1] != tab[1] or label[3] < .92:
            continue
        mark = _entry_index(chapters[play.playlist], play.mark) if play.mark is not None else 0
        if mark is not None:
            rows.setdefault(play.playlist, []).append((mark, action.page, label))
    for name, entries in rows.items():
        timeline = chapters[name].timeline
        entries.sort(key=lambda t: t[0])
        if (len(entries) < 2 or entries[0][0] != 0 or len({p for _, p, _ in entries}) != len(entries)
                or any(b[2][1] != a[2][1] + 1 for a, b in zip(entries, entries[1:]))):
            continue
        panels = {}
        for (start, _, label), stop in zip(entries, [e[0] for e in entries[1:]] + [len(timeline.marks)]):
            if stop - start < 3 or timeline.marks[start] not in {p.start for p in timeline.items}:
                break
            line, number, _, score, text = label
            panels[start, stop] = {MenuTitle.from_ocr(name, "", score, line.preview, start + 1, stop + 1,
                                                       number, text)}
        else:
            yield from _loop_index({name: panels}, chapters)


def _numbered_item_index(buttons, chapters, groups):
    """Match paged episode selectors to individually chaptered PlayItems."""
    readings = {}
    for title, targets in buttons:
        if len(targets) < 2 or title.playlist not in chapters:
            continue
        row = readings.setdefault(title.playlist, {})
        row.setdefault(title.start, set()).add(title)
    choices = {}
    for name, rows in readings.items():
        # Menus and pop-ups can disagree on the space between the counter
        # and a quoted title. Reuse the normal same-jump reconciliation.
        for start, choices_at_mark in rows.items():
            if len(choices_at_mark) > 1 and (caption := _unique_caption(choices_at_mark)) and caption.usable:
                rows[start] = {caption}
        timeline = chapters[name].timeline
        items = timeline.items
        if len(rows) >= 4 and 1 in rows and all(len(values) == 1 for values in rows.values()):
            entries = [next(iter(rows[start])) for start in sorted(rows)]
            if all(t.episode and t.text and t.usable for t in entries) and all(
                    b.episode == a.episode + 1 for a, b in zip(entries, entries[1:])):
                starts = tuple(t.start for t in entries)
                ends = (*starts[1:], len(timeline.marks) + 1)
                lengths = [y - x for x, y in (timeline.chapter_range(a, b) for a, b in zip(starts, ends))]
                choices[name] = tuple(replace(t, end=b, indexed=True) for t, b in zip(entries, ends)), starts, lengths
                continue
        # A short postroll may have no selector. For short programs also
        # require a complete index of individually quoted titles.
        if items and (items[-1].end - items[-1].start <= 2 * PTS_HZ
                      or len(items) == len(rows) + 1 and len(rows) >= 3
                      and items[-1].end - items[-1].start <= 10 * PTS_HZ
                      and (all(p.end - p.start >= 600 * PTS_HZ for p in items[:-1])
                           or len(rows) >= 5 and all(p.end - p.start >= 120 * PTS_HZ for p in items[:-1])
                           and all(len(c) == 1 for c in rows.values())
                           and quoted_item_captions(next(iter(rows[i])).text.strip() for i in sorted(rows)))):
            items = items[:-1]
        if len(rows) < 3 or len({i.stem for i in items}) != len(items):
            continue
        marks = {pts: n for n, pts in enumerate(timeline.marks, 1)}
        starts = tuple(marks.get(i.start) for i in items)
        if not all(starts) or starts[0] != 1 or sorted(rows) != list(starts[:len(rows)]):
            continue
        lengths = [i.end - i.start for i in items]
        if max(lengths) > min(lengths) * 1.25 or any(len(values) != 1 for values in rows.values()):
            continue
        readings = [next(iter(rows[start])) for start in sorted(rows)]
        if sum(t.usable for t in readings) < 2:
            continue
        parsed = []
        for title in readings:
            text = title.text.strip()
            # A decorative bullet can frame the counter separately from the title.
            prefix = re.match(r"[^\w#]+", text)
            decoration = prefix[0] if prefix else ""
            if not (parts := numbered_caption(text[len(decoration):])):
                break
            number, label, caption = parts
            parsed.append((number, label, caption.removeprefix(decoration).strip()))
        if not parsed and len(rows) == len(starts) and all(t.usable for t in readings):
            parsed = quoted_item_captions(t.text.strip() for t in readings)
            if not parsed and min(lengths) >= 600 * PTS_HZ:
                parsed = item_counters(readings)
            # A bare list number needs independent item joins and a
            # complete set of chaptered programs, not just a page of text.
            if (not parsed and len(rows) >= 4 and 600 * PTS_HZ <= min(lengths) and max(lengths) <= 3600 * PTS_HZ
                    and all(b - a >= 3 for a, b in zip(starts, (*starts[1:], len(timeline.marks) + 1)))):
                counters = [re.fullmatch(r"(([0-9]{1,4})[.])\s+(\S.*)", t.text.strip()) for t in readings]
                if all(counters) and int(counters[0][2]) and len({m[3] for m in counters}) == len(counters):
                    parsed = [(int(m[2]), m[1], m[3]) for m in counters]
        if len(parsed) != len(rows) or any(a[0] and b[0] != a[0] + 1 for a, b in zip(parsed, parsed[1:])):
            continue
        ends = (*starts[1:], len(timeline.marks) + 1)
        entries = tuple(replace(t, text=text, end=end, episode=number, episode_label=label, indexed=True)
                        for t, end, (number, label, text) in zip(readings, ends, parsed))
        choices[name] = entries, starts, lengths
    if len(choices) == 1:
        (entries, starts, _), = choices.values()
        return entries if len(entries) == len(starts) else ()
    # An extras submenu can repeat the episode numbers of the main
    # program. Only prefer a complete, named index with a direct Play
    # button when the other index has the same numbers but no names.
    direct = choices.keys() & {n for group in groups for n in group}
    if len(choices) == 2 and len(direct) == 1:
        name, = direct
        other, = choices.keys() - direct
        entries, starts, _ = choices[name]
        alternate, positions, _ = choices[other]
        if (len(entries) == len(starts) == len(positions) and all(t.episode and t.text for t in entries)
                and not any(t.text for t in alternate)
                and [t.episode for t in entries] == [t.episode for t in alternate]):
            return entries
    if len(choices) != 2 or not any(choices.keys() <= set(group) for group in groups):
        return ()
    # Two edits can have the same menu index, with a fixed cut in each
    # episode. Prefer the full edit only when both clocks corroborate it.
    full, cut = sorted(choices, key=lambda n: chapters[n].timeline.duration, reverse=True)
    entries, starts, lengths = choices[full]
    other, offsets, shorter = choices[cut]
    if (starts != offsets or len(entries) != len(other) or len(entries) * 2 <= len(starts)
            or any(a.episode != b.episode for a, b in zip(entries, other))
            or sum(a.text == b.text and bool(a.text) for a, b in zip(entries, other)) * 2 <= len(entries)):
        return ()
    differences = [a - b for a, b in zip(lengths, shorter)]
    if min(differences) <= PTS_HZ or max(differences) - min(differences) > PTS_HZ:
        return ()
    # The menu can omit the last items. Keep their verified boundaries,
    # but never extrapolate a printed number or name.
    ends = (*starts[1:], len(chapters[full].timeline.marks) + 1)
    return entries + tuple(MenuTitle(full, "", start, end, usable=False, indexed=True)
                           for start, end in zip(starts[len(entries):], ends[len(entries):]))


def _repeated_chapters(panels, name, starts, ends):
    """A separate chapter menu can corroborate sparse numbered jumps."""
    for (playlist, targets), panel in panels.items():
        if playlist != name or len(targets) < 3 * len(starts) or any(b - a < 3 for a, b in zip(starts, ends)):
            continue
        # Require distinct, unambiguous chapter labels at the same
        # relative positions, including the first chapter of every group.
        captions = {i: t.text for i, entries in panel.items() if len(entries) == 1
                    and (t := next(iter(entries))).usable and chapter_label(t.text)}
        pattern = tuple(captions.get(i) for i in range(1, 4))
        if (all(pattern) and len(set(pattern)) == len(pattern)
                and all(captions.get(start + j) == text for start in starts for j, text in enumerate(pattern))):
            return True
    return False


def _episode_shortcuts(buttons, chapters, titles):
    """A numbered menu can jump to each episode even when clip joins group several episodes."""
    panels = {}
    for title, targets in buttons:
        if len(targets) >= 2 and 1 in targets:
            panel = panels.setdefault((title.playlist, tuple(sorted(targets))), {})
            panel.setdefault(title.start, set()).add(title)
    verified = {}
    for (name, starts), panel in panels.items():
        if panel.keys() != set(starts):
            continue
        timeline = chapters[name].timeline
        ends = (*starts[1:], len(timeline.marks) + 1)
        if any(b - a < 2 for a, b in zip(starts, ends)):
            continue
        lengths = [end - start for start, end in (timeline.chapter_range(a, b) for a, b in zip(starts, ends))]
        # A separately titled final item can have additional part
        # buttons. Keep that item intact and check all earlier selectors
        # against their independent PlayItem boundaries.
        spans = _episode_items(timeline)
        if len(starts) >= 5 and len(spans) >= 4 and len(starts) > len(spans):
            firsts = tuple(a + 1 for a, _ in spans)
            tail = [t for t in titles if t.playlist == name and t.start == firsts[-1] and t.usable
                    and t.text and t.end == len(timeline.marks) + 1]
            if len(tail) == 1 and starts[:len(spans)] == firsts:
                regular = [_unique_caption(panel[a]) for a in firsts[:-1]]
                if all(t and t.usable and t.text for t in regular):
                    parts = [numbered_caption(t.text) for t in regular]
                    if (all(p and p[2] for p in parts[:-1])
                            and len({p[0] - i for i, p in enumerate(parts) if p}) == 1):
                        entries = [replace(t, episode=p[0], episode_label=p[1], text=p[2], end=b)
                                   if p else replace(t, end=b, indexed=True)
                                   for t, p, b in zip(regular, parts, firsts[1:])]
                        verified.setdefault(name, []).append((*entries, tail[0]))
                        continue
        if min(lengths) < 120 * PTS_HZ or max(lengths) > min(lengths) * 1.5:
            continue
        readings = [_unique_caption(panel[first]) for first in starts]
        if any(not t or commentary(t.text) for t in readings):
            continue
        parsed = [numbered_caption(t.text) for t in readings]
        # A local series label may use its own abbreviated unit. Require
        # matching counters, distinct names and repeated chapter structure.
        if (not any(parsed) and min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.05
                and all(b - a >= 4 for a, b in zip(starts, ends)) and all(t.usable for t in readings)):
            # A bracketed local unit must repeat around every ordinal.
            # Keep the original label even when a clip contains several entries.
            framed = [re.fullmatch(r"(([^\w\s][^\W\d_])(\d{1,4})([^\W\d_][^\w\s]))\s*(.+)", t.text)
                      for t in readings]
            if (len(starts) >= 3 and all(framed) and len({m[5] for m in framed}) == len(starts)
                    and len({(m[2], m[4], int(m[3]) - i) for i, m in enumerate(framed)}) == 1):
                parsed = [(int(m[3]), m[1], m[5]) for m in framed]
            units = [re.fullmatch(r"(([A-Za-z]{2,12}[.])\s*(\d{1,4}))\s*([^\d\s].*)", t.text) for t in readings]
            if (all(units) and len({(m[2], int(m[3]) - i) for i, m in enumerate(units)}) == 1
                    and len({m[4] for m in units}) == len(starts)
                    and (len(starts) >= 3 or all(t.can_name(95) for t in readings))):
                parsed = [(int(m[3]), m[1], m[4]) for m in units]
        # A fully numbered index can divide one feature-length clip.
        # Require a full chapter group and a distinct title at every jump.
        if (not any(parsed) and len(starts) >= 4 and min(lengths) >= 600 * PTS_HZ
                and all(b - a >= 3 for a, b in zip(starts, ends)) and all(t.usable for t in readings)):
            dotted = [re.fullmatch(r"((\d{1,4})[.\uff0e])\s*([^\d\s.\uff0e].*)", t.text) for t in readings]
            if (all(dotted) and len({m[3] for m in dotted}) == len(dotted)
                    and len({int(m[2]) - i for i, m in enumerate(dotted)}) == 1):
                verified.setdefault(name, []).append(tuple(
                    replace(t, text=m[3], episode=int(m[2]), episode_label=m[1], end=end)
                    for t, m, end in zip(readings, dotted, ends)))
                continue
        if max(lengths) > min(lengths) * 1.25:
            continue
        # A local counting unit may be drawn outside the selectable
        # title. Confirm a complete run of short programs independently:
        # each jump starts an item, with a matching credit chapter and an
        # equal-length story block. Keep names without inventing numbers.
        if (len(starts) >= 4 and not any(parsed) and min(lengths) >= 180 * PTS_HZ
                and max(lengths) <= min(lengths) * 1.05 and all(b - a >= 3 for a, b in zip(starts, ends))
                and len({t.text for t in readings if t.usable and t.text and not chapter_label(t.text)})
                >= max(4, len(starts) - 2)):
            joins = {item.start for item in timeline.items}
            credits = [timeline.marks[a + 1] - timeline.marks[a] for a in starts]
            # An alternate audio edition may repeat the same story and
            # opening chapters. Require independent short transition items
            # at the joins, allowing one episode to embed its transition.
            stops = [timeline.marks[b - 1] - timeline.marks[b - 2] for b in starts[1:]
                     if timeline.marks[b - 2] in joins]
            credits = [d for d in credits if 60 * PTS_HZ <= d <= 120 * PTS_HZ]
            if (all(timeline.marks[a - 1] in joins for a in starts) and len(stops) >= len(starts) - 2
                    and max(stops) <= 10 * PTS_HZ and max(stops) - min(stops) <= PTS_HZ // 24
                    and len(credits) >= max(4, len(starts) - 1) and max(credits) - min(credits) <= PTS_HZ):
                verified.setdefault(name, []).append(tuple(replace(t, end=end, indexed=True)
                                                           for t, end in zip(readings, ends)))
                continue
        if any(len(values) != 1 for values in panel.values()):
            continue
        # Bare numbers need independent confirmation from item joins
        # or a repeated chapter menu on the same timeline.
        repeated = False
        if not any(parsed) and min(lengths) >= 600 * PTS_HZ:
            joins = {item.start for item in timeline.items}
            repeated = max(lengths) <= min(lengths) * 1.05 and _repeated_chapters(panels, name, starts, ends)
            if repeated or len(starts) >= 3 and all(timeline.marks[n - 1] in joins for n in starts):
                rows = [re.fullmatch(r"[-\u2010-\u2015\u30fc]?(\d{1,3})(\D.*)", t.text.strip()) for t in readings]
                if (all(rows) and all(t.usable or repeated and t.can_name(90) for t in readings)
                        and len({m[2].strip() for m in rows}) == len(rows)
                        and all(int(b[1]) == int(a[1]) + 1 for a, b in zip(rows, rows[1:]))):
                    parsed = [(int(m[1]), m[1] + ".", m[2][1:].strip()) if m[2].startswith(".") and not m[2].startswith("..")
                              else (int(m[1]), m[1], m[2].strip()) for m in rows]
        required = 1 if repeated else 2
        if (sum(t.usable for t, p in zip(readings, parsed) if p) < required
                or any(p and numbered_caption(p[2]) for p in parsed)):
            continue
        if not all(parsed):
            # Only keep partial artwork when independent PlayItem boundaries
            # establish every jump. An unreadable button never shifts its neighbours.
            # A finale can carry a word instead of a number. Keep its
            # artwork without guessing an ordinal or copying another title.
            joins = {item.start for item in timeline.items}
            finale = (len(starts) >= 4 and not parsed[-1] and all(parsed[:-1])
                      and all(t.usable for t in readings[:-1]) and min(lengths) >= 600 * PTS_HZ
                      and max(lengths) <= min(lengths) * 1.05
                      and all(timeline.marks[n - 1] in joins for n in starts))
            if not finale and tuple(a + 1 for a, _ in _episode_items(timeline)) != starts:
                continue
            if sum(bool(p) for p in parsed) < 2 or len({p[0] - i for i, p in enumerate(parsed) if p}) != 1:
                continue
        elif any(b[0] != a[0] + 1 for a, b in zip(parsed, parsed[1:])):
            # Two programs may restart their numbering on a single grid. Do
            # not reuse a row of ordinals as the filename of every episode.
            if any(p[2] for p in parsed) or any(b[0] not in (1, a[0] + 1) for a, b in zip(parsed, parsed[1:])):
                continue
            restart = next(i for i, p in enumerate(parsed[1:], 1) if p[0] == 1)
            if restart < 2 or len(parsed) - restart < 2 or any(p[0] == 1 for p in parsed[restart + 1:]):
                continue
            ranges = tuple(replace(t, text="", episode=p[0], episode_label=p[1], end=end) if i < restart
                           else MenuTitle(name, "", t.start, end, usable=False, preview=t.preview, indexed=True)
                           for i, (t, p, end) in enumerate(zip(readings, parsed, ends)))
            verified.setdefault(name, []).append(ranges)
            continue
        entries = tuple(replace(t, text=p[2], episode=p[0], episode_label=p[1], end=end) if p
                        else MenuTitle(name, "", t.start, end, usable=False, preview=t.preview, indexed=True)
                        for t, p, end in zip(readings, parsed, ends))
        verified.setdefault(name, []).append(entries)
    existing = {t.playlist for t in titles if t.start and t.usable}
    for name, candidates in verified.items():
        if len(candidates) != 1:
            continue
        # A second, short version on the extras page must not displace
        # a separately identified episode playlist.
        if len(verified) > 1 and len(existing) == 1 and name not in existing:
            continue
        # A heading guessed for a whole PlayItem may span several actual
        # episode buttons. A complete existing index already has priority.
        prior = [t for t in titles if t.playlist == name and t.start]
        if len(prior) >= len(candidates[0]) and any(t.episode and t.text for t in prior):
            continue
        titles = tuple(t for t in titles if t.playlist != name) + candidates[0]
    return titles


def _wrapped_episodes(routes, chapters):
    """Identify program buttons by a playback chain or a shared Play All item."""
    if not chapters or len(routes) < 3:
        return
    # In continuous playback each shortcut can play its episode followed
    # by exactly the remaining episodes, including the same last program.
    ordered = sorted(routes, key=lambda route: -len(route[0]))
    names = tuple(path[0] for path, _ in ordered)
    if (len(set(names)) == len(names) and all(tuple(path) == names[i:] for i, (path, _) in enumerate(ordered))
            and all(name in chapters for name in names)):
        lengths = [chapters[name].timeline.duration for name in names]
        if min(lengths) >= 600 * PTS_HZ and min(lengths) >= .9 * max(lengths):
            for path, button in ordered:
                yield path[0], button
            return
    if len(routes) < 4:
        return
    for sequence, _ in routes:
        if len(sequence) != 3 or sequence[1] not in chapters:
            continue
        intro, name, outro = sequence
        chapter = chapters[name]
        clips = chapter.in_out_time
        if (len(clips) < 3 or len(set(clips)) != len(clips)
                or len(_episode_items(chapter.timeline)) != len(clips)):
            continue
        choices = {}
        for path, button in routes:
            if len(path) == 1:
                part = path[0]
            elif len(path) == 2 and path[0] == intro:
                part = path[1]
            elif len(path) == 2 and path[1] == outro:
                part = path[0]
            else:
                continue
            if part not in chapters or len(chapters[part].in_out_time) != 1:
                continue
            clip, = chapters[part].in_out_time
            expected = (intro, part) if clip == clips[0] else (part, outro) if clip == clips[-1] else (part,)
            if path == expected:
                choices.setdefault(clip, []).append((part, button))
        if all(len(choices.get(clip, ())) == 1 for clip in clips):
            yield choices[clips[0]][0]
            yield choices[clips[-1]][0]


def _shortcuts_with_exit(titles, chapters, groups):
    """Match episode shortcuts that replace a fixed gap with the same exit card."""
    labeled = {}
    for t in titles:
        if not t.start and t.playlist in chapters and (parts := numbered_caption(t.text)) and parts[2]:
            labeled.setdefault(t.playlist, []).append((t, parts))
    for group in dict.fromkeys(groups):
        if (len(group) < 3 or any(len(labeled.get(n, ())) != 1 or chapters[n].angle_count != 1
                                  or len(chapters[n].in_out_time) != 2 for n in group)):
            continue
        readings = [labeled[n][0] for n in group]
        if (len({parts[0] - i for i, (_, parts) in enumerate(readings)}) != 1
                or sum(t.usable for t, _ in readings) * 2 <= len(group)):
            continue
        sources, tails = zip(*(source_ranges(chapters[n]) for n in group))
        if len(set(tails)) != 1 or len({clip for clip, _, _ in sources}) != 1:
            continue
        gap = tails[0][2] - tails[0][1]
        if (not 0 < gap <= 2 * 45000 or any(b[1] - a[2] != gap for a, b in zip(sources, sources[1:]))
                or any(not 60 * 45000 <= b - a < 600 * 45000 for _, a, b in sources)):
            continue
        # Both the leading pad and every inter-episode gap must have
        # exactly the card's duration, with a mark at every return.
        whole = sources[0][0], sources[0][1] - gap, sources[-1][2] + gap
        for name, chapter in chapters.items():
            if ((name,) not in groups or chapter.angle_count != 1 or not chapter.in_out_time
                    or source_ranges(chapter)[0] != whole or any(t.playlist == name and t.start for t in titles)):
                continue
            clock = chapter.timeline
            if clock.duration - clock.items[0].end > 30 * PTS_HZ:
                continue
            marks = {pts: i for i, pts in enumerate(clock.marks, 1)}
            starts = [1, *(marks.get((a - whole[1]) * 2) for _, a, _ in sources[1:])]
            if not all(starts):
                continue
            ends = (*starts[1:], len(clock.marks) + 1)
            for (t, (number, label, text)), a, b in zip(readings, starts, ends):
                yield replace(t, playlist=name, start=a, end=b, episode=number, episode_label=label, text=text)


def _short_item_titles(titles, chapters, groups):
    """Match a numbered short-form index to an exact play-all source sequence."""
    singles = {}
    for title in titles:
        if title.start or title.playlist not in chapters or not title.text:
            continue
        episode = chapters[title.playlist]
        if (episode.angle_count != 1 or len(episode.in_out_time) != 1
                or not 60 * PTS_HZ <= episode.timeline.duration < 600 * PTS_HZ):
            continue
        parts = numbered_caption(title.text)
        if not parts:
            # Some paged indexes start with a numbered prologue at zero.
            counter = re.fullmatch(r"((\d{1,4})[^\W\d_])\s+(.+)", title.text)
            if not counter:
                continue
            parts = int(counter[2]), counter[1], counter[3]
        source, = source_ranges(episode)
        singles.setdefault(source, []).append((title, parts))
    if len(singles) < 3:
        return
    for name, chapter in chapters.items():
        timeline = chapter.timeline
        if (chapter.angle_count != 1 or not 1 <= len(timeline.items) <= len(singles)
                or any(t.playlist == name and t.start for t in titles)):
            continue
        sources = source_ranges(chapter)
        if len(sources) == 1:
            # Individual playlists may be slices of one continuous clip.
            # Compare every source interval on the 45 kHz MPLS clock,
            # excluding only the combined program's terminal stop mark.
            scenes = scene_starts(chapter)
            if not 3 <= len(scenes) <= len(singles) or scenes[0] or any(t % 2 for t in scenes):
                continue
            (clip, start, end), = sources
            points = [start + t // 2 for t in scenes]
            # A shortcut can finish partway through the authored stop.
            if len(scenes) < len(timeline.marks):
                stop = start + timeline.marks[-1] // 2
                tails = [b for c, a, b in singles if c == clip and a == points[-1] and stop <= b <= end]
                if len(tails) != 1:
                    continue
                end, = tails
            sources = [(clip, a, b) for a, b in zip(points, (*points[1:], end))]
            starts = list(range(1, len(points) + 1))
        elif len(sources) >= 3:
            marks = {pts: i for i, pts in enumerate(timeline.marks, 1)}
            starts = [marks.get(item.start) for item in timeline.items]
        else:
            continue
        if len(set(sources)) != len(sources) or any(len(singles.get(s, ())) != 1 for s in sources):
            continue
        readings = [singles[s][0] for s in sources]
        if (not all(starts) or starts[0] != 1 or sum(t.usable for t, _ in readings) * 2 <= len(readings)
                or len({number - i for i, (_, (number, _, _)) in enumerate(readings)}) != 1):
            continue
        if tuple(t.playlist for t, _ in readings) not in groups:
            # Across pages there may be no single menu group. Require
            # one consistent ordinal unit and a complete set of captions.
            if (len(timeline.items) != 1 or len(readings) < 4
                    or len({label[-1:] for _, (_, label, _) in readings}) != 1
                    or any(not text or not t.preview for t, (_, _, text) in readings)):
                continue
        ends = (*starts[1:], len(timeline.marks) + 1)
        for (title, (number, label, text)), first, after in zip(readings, starts, ends):
            yield replace(title, playlist=name, start=first, end=after, episode=number, episode_label=label, text=text)


def _exit_card_index(name, chapter, items, sequences, groups):
    """Match separate episodes that all end on the same unmarked return clip."""
    timeline = chapter.timeline
    last = timeline.items[-1]
    if items[-1][1] or last.end - last.start > 2 * PTS_HZ:
        return ()
    parts = []
    pos = 0
    while pos < len(items) - 1:
        choices = [(key, title) for key, title in sequences.get(items[pos], ())
                   if title.playlist != name and pos + len(key) <= len(items) and key[-1] == items[-1]
                   and items[pos:pos + len(key) - 1] == key[:-1]]
        if len(choices) != 1:
            break
        key, title = choices[0]
        if timeline.items[pos].start not in timeline.marks or not title.text:
            return ()
        parts.append((title, timeline.marks.index(timeline.items[pos].start) + 1))
        pos += len(key) - 1
    # The combined program can add a short postroll before the return.
    # Require the menu's exact ordering and a repeated printed counter.
    if (len(parts) < 3 or timeline.duration - timeline.items[pos].start > 30 * PTS_HZ
            or (name, *(t.playlist for t, _ in parts)) not in groups
            or sum(t.usable for t, _ in parts) * 2 <= len(parts)):
        return ()
    counters = [re.fullmatch(r"(\D+?)(\d{1,4})([^\d\s])(.+)", t.text) for t, _ in parts]
    if not all(counters) or len({(m[1], int(m[2]) - i, m[3]) for i, m in enumerate(counters)}) != 1:
        return ()
    ends = [start for _, start in parts[1:]] + [len(timeline.marks) + 1]
    return tuple(replace(t, playlist=name, start=start, end=end, episode=int(m[2]),
                         episode_label=m[1] + m[2] + m[3], text=m[4].strip())
                 for (t, start), end, m in zip(parts, ends, counters))


def _paged_episode_ranges(name, chapter, groups, chapters):
    """Match a Play All button to an ordered series of separate episode pages."""
    if chapter.angle_count != 1:
        return
    pages = [group for group in groups if len(group) >= 2]
    if len(pages) < 2:
        return
    names = [n for group in pages for n in group]
    if (len(set(names)) != len(names) or name in names
            or any(n not in chapters or chapters[n].angle_count != 1 for n in names)):
        return
    parts = [chapters[n] for n in names]
    lengths = [part.timeline.duration for part in parts]
    if (min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.25
            or [w for part in parts for w in source_ranges(part)] != list(source_ranges(chapter))):
        return
    # Compare exact source intervals, including a postroll belonging to
    # the last shortcut. Use the combined list's own marks for all cuts.
    marks = chapter.timeline.marks
    starts = []
    offset = 0
    for duration in lengths:
        index = bisect_left(marks, offset)
        if index == len(marks) or marks[index] != offset:
            return
        starts.append(index + 1)
        offset += duration
    ranges = list(zip(starts, starts[1:] + [len(marks) + 1]))
    if all(after - first >= 3 for first, after in ranges):
        for first, after in ranges:
            yield MenuTitle(name, "", first, after, usable=False, indexed=True)


def _single_episode(titles, actions, labels, chapters):
    """Confirm a single numbered episode against a second presentation on the same menu."""
    versions = {}
    for title in titles:
        if (not title.start and title.usable and title.playlist in chapters
                and (parsed := numbered_caption(title.text)) and parsed[0] and parsed[2]):
            versions[title.playlist] = title, parsed
    if len(versions) < 2:
        return
    choices = {}
    for action in actions:
        if action.play and not action.slot and action.play.playlist in versions and action.play.item in (None, 0):
            key = action.playlist, action.source_item, action.page
            choices.setdefault(key, {})[action.play.playlist] = action.play.mark
    matches = set()
    for buttons in choices.values():
        for name, mark in buttons.items():
            title, (number, label, text) = versions[name]
            if mark != 0 or name in labels or commentary(title.text):
                continue
            chapter = chapters[name]
            if not 600 <= chapter.get_total_time() <= 3600 or len(scene_starts(chapter)) < 3:
                continue
            # A clean-credit edit can omit the preview. Require the exact
            # numbered title and a common source covering most of the story.
            for other in buttons.keys() - {name}:
                alternate, parsed = versions[other]
                if (labels.get(other) not in ({"Clean opening"}, {"Clean ending"})
                        or parsed[0] != number or not alternate.text.startswith(title.text)):
                    continue
                common = set(source_ranges(chapter)) & set(source_ranges(chapters[other]))
                if sum(end - start for _, start, end in common) * 2 >= .75 * max(
                        chapter.timeline.duration, chapters[other].timeline.duration):
                    matches.add(replace(title, text=text, start=1, end=len(chapter.timeline.marks) + 1,
                                        episode=number, episode_label=label))
    if len(matches) == 1:
        return matches.pop()


def _overlapping_episodes(group, titles, chapters):
    """Verify separate cuts that overlap briefly at each Play All join."""
    choices = [t for t in titles if t.playlist in group and not t.start and t.usable and t.text]
    if len(choices) < 3 or len({t.playlist for t in choices}) != len(choices):
        return ()
    for name in group - {t.playlist for t in choices}:
        chapter = chapters.get(name)
        if (not chapter or chapter.angle_count != 1 or any(t.playlist == name and t.start for t in titles)
                or not 0 < len(chapter.timeline.items) < len(choices)):
            continue
        clock = chapter.timeline
        sources = list(_source_marks(chapter))
        if len(sources) != len(clock.marks) or len(sources) < 4 * len(choices):
            continue
        # The first mark can skip the overlap. Every later mark must
        # match the same source timestamp and STC on both presentations.
        entries = []
        first = 0
        while first < len(sources):
            clip, start = sources[first][1]
            hits = []
            for t in choices:
                part = chapters.get(t.playlist)
                if not part or part.angle_count != 1 or not 1 <= len(part.timeline.items) <= 2:
                    continue
                item = part.timeline.items[0]
                if (not 600 * PTS_HZ <= item.end <= 3600 * PTS_HZ
                        or part.timeline.duration - item.end > 2 * PTS_HZ):
                    continue
                marks = list(_source_marks(part))
                after = first + len(marks)
                if len(marks) < 4 or after > len(sources) or len(marks) != len(part.timeline.marks):
                    continue
                stop = clock.marks[after] if after < len(sources) else clock.duration
                if (marks[0][1] == (clip, item.source_in) and 0 <= start - item.source_in <= 2 * PTS_HZ
                        and abs(stop - clock.marks[first] - item.end) <= 2 * PTS_HZ
                        and all(x == y for (_, x), (_, y) in zip(marks[1:], sources[first + 1:after]))):
                    hits.append(replace(t, playlist=name, start=first + 1, end=after + 1))
            if len(hits) != 1:
                break
            entries.extend(hits)
            first = hits[0].end - 1
        if (first == len(sources) and len(entries) == len(choices)
                and len({t.text for t in entries}) == len(choices) and (readings := quoted_program_captions(entries))):
            return tuple(replace(t, episode=i, episode_label=label, text=text, indexed=True)
                         for t, (i, label, text) in zip(entries, readings))
    return ()


def _subclip_episodes(titles, chapters, buttons):
    """Match several individually selectable episodes inside one PlayItem."""
    pages = {}
    for button in buttons:
        if button.play and not button.slot and button.play.mark in (None, 0):
            key = button.playlist, button.source_item, button.page
            pages.setdefault(key, set()).add(button.play.playlist)
    for group in pages.values():
        if len(group) < 4:
            continue
        parts = {}
        for title in titles:
            if title.playlist not in group or title.start or not title.usable:
                continue
            if (caption := numbered_caption(title.text)) and caption[2]:
                number, label, text = caption
                if number in parts:
                    parts.clear()
                    break
                parts[number] = replace(title, episode=number, episode_label=label, text=text)
        if not parts and (entries := _overlapping_episodes(group, titles, chapters)):
            yield from entries
            return
        combined = group - {t.playlist for t in parts.values()}
        if (len(combined) != 1 or len(parts) != len(group) - 1 or max(parts) - min(parts) + 1 != len(parts)):
            continue
        name, = combined
        chapter = chapters.get(name)
        if (not chapter or chapter.angle_count != 1 or not 0 < len(chapter.timeline.items) < len(parts)
                or any(t.playlist == name and t.start for t in titles)):
            continue
        ranges = source_ranges(chapter)
        # The printed order must tile every source interval on the same
        # STC, and reproduce every mark on the combined presentation clock.
        entries = []
        item = first = elapsed = 0
        pos = ranges[0][1]
        marks = chapter.timeline.marks
        for number in sorted(parts):
            title = parts[number]
            part = chapters.get(title.playlist)
            if not part or part.angle_count != 1 or len(part.timeline.items) != 1 or item == len(ranges):
                break
            (clip, start, end), = source_ranges(part)
            points = part.timeline.marks
            after = first + len(points)
            if (clip != ranges[item][0] or start != pos or not start < end <= ranges[item][2]
                    or len(points) < 2 or points[0] or marks[first:after] != [elapsed + p for p in points]):
                break
            entries.append(replace(title, playlist=name, start=first + 1, end=after + 1))
            first, pos = after, end
            elapsed += part.timeline.duration
            if end == ranges[item][2]:
                item += 1
                if item < len(ranges):
                    pos = ranges[item][1]
        if len(entries) == len(parts) and item == len(ranges) and first == len(marks):
            yield from entries
            return


def _shared_episode_titles(titles, chapters, program_groups=(), groups=(), playlists=None):
    """Project separate episode buttons onto an identical play-all sequence."""
    clips = {}
    stops = {}
    sequences = {}

    def signature(chapter):
        return tuple((span, tuple(chapter.mark_info.get(i, ()))) for i, span in enumerate(source_ranges(chapter)))

    # Even an unreadable menu can prove the cuts: the same page must
    # offer the full list and all its multi-clip episodes as separate jumps.
    named = {t.playlist for t in titles if not t.start and t.text}
    unnamed = {n for group in program_groups for n in group if n not in named}
    for title in (*titles, *(MenuTitle(n, "", usable=False, indexed=True) for n in unnamed)):
        if title.start or not (title.text or title.indexed) or title.playlist not in chapters:
            continue
        chapter = chapters[title.playlist]
        timeline = chapter.timeline
        if (len(timeline.items) > 1 and timeline.duration >= 600 * PTS_HZ
                and len(timeline.marks) >= 2 and timeline.marks[0] == 0 and chapter.angle_count == 1):
            key = signature(chapter)
            sequences.setdefault(key[0], []).append((key, title))
        if not title.text:
            continue
        start, end = timeline.trim_edges(0, timeline.duration)
        for clip, part in zip(chapter.in_out_time, timeline.items):
            if (part.start, part.end) == (start, end) and end - start >= 600 * PTS_HZ:
                clips.setdefault(clip, []).append(title)
                # A standalone episode can run into a short stop after
                # its final mark. Only match the shorter Play All item if
                # every earlier chapter is on the same source clock.
                if (len(timeline.items) == 1 and len(timeline.marks) >= 4
                        and 0 < end - timeline.marks[-1] <= 2 * PTS_HZ):
                    stops.setdefault(clip[:2], []).append((timeline.marks, title))
    yield from _short_item_titles(titles, chapters, groups)
    yield from _shortcuts_with_exit(titles, chapters, groups)
    if len(clips) < 2 and len(sequences) < 2:
        return
    for name, chapter in chapters.items():
        if any(t.playlist == name and t.start for t in titles):
            continue
        # A separate episode may itself span several clips. Require a unique
        # partition of the entire list, including source clocks and chapter marks.
        if len(sequences) >= 2 and len(chapter.in_out_time) >= 4 and chapter.angle_count == 1:
            items = signature(chapter)
            if entries := _exit_card_index(name, chapter, items, sequences, groups):
                yield from entries
                continue
            parts = []
            sources = {name}
            pos, first = 0, 1
            while pos < len(items):
                matches = [(key, title) for key, title in sequences.get(items[pos], ())
                           if title.playlist != name and items[pos:pos + len(key)] == key]
                if len(matches) != 1:
                    break
                key, title = matches[0]
                sources.add(title.playlist)
                after = first + sum(len(marks) for _, marks in key)
                parts.append(replace(title, playlist=name, start=first, end=after))
                pos += len(key)
                first = after
            # A play-all button can append an unmarked exit clip. Only ignore
            # that final item if every chapter is in a separate episode on
            # the same menu and the exit fits the normal edge trim window.
            if (pos == len(items) - 1 and not items[-1][1] and first == len(chapter.timeline.marks) + 1
                    and chapter.timeline.duration - chapter.timeline.items[-1].start <= 30 * PTS_HZ
                    and len(sources) == len(parts) + 1 and any(sources.issubset(g) for g in (*program_groups, *groups))):
                pos += 1
            if pos == len(items) and len(parts) >= 2:
                if len({t.heading for t in parts}) != len(parts) or not all(t.text for t in parts):
                    if len(sources) == len(parts) + 1 and any(sources <= group for group in program_groups):
                        lengths = [chapters[n].timeline.duration for n in sources if n != name]
                        if max(lengths) <= min(lengths) * 1.25:
                            yield from (replace(t, indexed=True) for t in parts)
                    continue
                # Keep specials in place without inventing a regular episode number for them.
                readings = [numbered_caption(t.text) for t in parts]
                # A plain list number is ambiguous on its own. Require
                # every independent title to match the combined chapters
                # and the full sequence to have consecutive printed numbers.
                if (not any(readings) and len(parts) >= 3 and len(sources) == len(parts) + 1
                        and all(t.usable and t.end - t.start >= 3 for t in parts)
                        and any(sources <= set(group) for group in (*groups, *program_groups))):
                    counters = [re.fullmatch(r"(([0-9]{1,4})[.])\s*([^\d\s].*)", t.text) for t in parts]
                    if all(counters) and len({int(m[2]) - i for i, m in enumerate(counters)}) == 1:
                        readings = [(int(m[2]), m[1], m[3]) for m in counters]
                numbered = [r[0] for r in readings if r]
                if len(numbered) < 2:
                    continue
                # Only a gapless run on both sides proves an unnumbered insert.
                if (readings[0] and readings[-1] and len(numbered) >= len(parts) - 1
                        and all(b == a + 1 for a, b in zip(numbered, numbered[1:]))):
                    for part, reading in zip(parts, readings):
                        if reading:
                            number, label, text = reading
                            yield replace(part, episode=number, episode_label=label, text=text)
                        else:
                            yield replace(part, unnumbered_insert=True)
                else:
                    yield from parts
                continue
        spans = _episode_items(chapter.timeline)
        if not spans and (groups or program_groups):
            # A separate episode can have a leading black frame and
            # a marked exit. Play All skips that lead-in at the join and
            # omits the exit mark. Check the same clip, STC, and every
            # interior mark against the individual buttons on this menu.
            timeline = chapter.timeline
            offsets = []
            linked = {name}
            for item, clip, source in zip(timeline.items, chapter.in_out_time, source_ranges(chapter)):
                if item.end - item.start < 600 * PTS_HZ:
                    break
                candidates = clips.get(clip, ())
                if len(candidates) != 1:
                    break
                part = chapters[candidates[0].playlist]
                if source_ranges(part) != [source] or part.angle_count != 1:
                    break
                first = bisect_left(timeline.marks, item.start)
                after = bisect_left(timeline.marks, item.end)
                points = part.timeline.marks
                if (after - first < 4 or len(points) != after - first + 1 or points[0]
                        or not 0 < part.timeline.duration - points[-1] <= 2 * PTS_HZ
                        or any(t - item.start != p for t, p in zip(timeline.marks[first + 1:after], points[1:]))):
                    break
                offsets.append(timeline.marks[first] - item.start)
                linked.add(candidates[0].playlist)
                spans.append((first, after))
            if (len(spans) < 2 or len(linked) != len(spans) + 1 or offsets[0]
                    or not 0 < offsets[1] <= 2 * PTS_HZ or len(set(offsets[1:])) != 1
                    or timeline.duration - timeline.items[len(spans) - 1].end > 30 * PTS_HZ
                    or not any(linked.issubset(g) for g in (*groups, *program_groups))):
                continue
            # Keep the short stop inside the last output range.
            spans[-1] = spans[-1][0], len(timeline.marks)
        if not spans:
            continue
        episodes = [clip for clip in chapter.in_out_time if clip[2] - clip[1] >= 600 * 45000]
        if len(set(episodes)) != len(spans) or len(episodes) != len(spans):
            continue
        parts = []
        for clip, (first, after) in zip(episodes, spans):
            matches = clips.get(clip)
            if not matches and clip[:2] in stops:
                timeline = chapter.timeline
                marks = [t - timeline.marks[first] for t in timeline.marks[first:after]]
                duration = (clip[2] - clip[1]) * 2
                # Allow one frame of rounding at chapter boundaries.
                matches = [t for points, t in stops[clip[:2]]
                           if len(points) == len(marks) + 1 and 0 <= points[-1] - duration <= PTS_HZ // 10
                           and all(abs(x - y) <= PTS_HZ // 24 for x, y in zip(points, marks))]
            if matches and len(matches) > 1 and playlists and name in playlists:
                # A commentary button can play the same video with a different
                # STN audio table. Require the exact Play All stream assignment.
                def audio(item):
                    return tuple((t.slot, t.pid, t.stream) for t in item.tracks if t.slot.startswith("A"))

                combined = [i for i in playlists[name].items if (i.clip, i.start, i.end) == clip]
                if len(combined) == 1 and (tracks := audio(combined[0])):
                    matches = [t for t in matches if t.playlist in playlists
                               and len(playlists[t.playlist].items) == 1
                               and playlists[t.playlist].items[0].stc == combined[0].stc
                               and audio(playlists[t.playlist].items[0]) == tracks]
            if not matches or len(matches) != 1:
                break
            parts.append(matches[0])
        if len(parts) != len(spans):
            continue
        parsed = [numbered_caption(t.text) for t in parts]
        if (all(parsed) and all(b[0] == a[0] + 1 for a, b in zip(parsed, parsed[1:]))
                and not any(t.episode for t in parts)):
            parts = [replace(t, episode=number, episode_label=label, text=text)
                     for t, (number, label, text) in zip(parts, parsed)]
        # A plain leading number is ambiguous on its own. Require every
        # independently linked button to agree with the play-all order.
        ordinals = [re.fullmatch(r"(\d{1,4})([.、:：)])\s+(.+)", re.sub(r"^(\d) (?=\d[.、:：)])", r"\1", t.text))
                    for t in parts]
        if (all(ordinals) and all(t.usable and not t.episode for t in parts)
                and len({m[2] for m in ordinals}) == 1 and int(ordinals[0][1]) > 0
                and all(int(b[1]) == int(a[1]) + 1 for a, b in zip(ordinals, ordinals[1:]))):
            parts = [replace(t, episode=int(m[1]), episode_label=m[1] + m[2], text=m[3])
                     for t, m in zip(parts, ordinals)]
        counts = [re.fullmatch(r"(\D+?)(\d+)\s*(\D.+)", t.text) for t in parts]
        if (all(counts) and not any(t.episode for t in parts) and len({m[1] for m in counts}) == 1
                and all(int(b[2]) == int(a[2]) + 1 for a, b in zip(counts, counts[1:]))):
            parts = [replace(t, episode=int(m[2]), episode_label=m[1] + m[2], text=m[3].strip())
                     for t, m in zip(parts, counts)]
        for title, (first, after) in zip(parts, spans):
            yield replace(title, playlist=name, start=first + 1, end=after + 1)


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
        if offsets is None or ([_entry_index(chapter, m) for m in offsets]
                               == [timeline.marks.index(p.start) for p in parts]):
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


# High-bitrate menu video can precede its first multiplexed IG composition.
# Keep the longer scan limited to a single menu clip.
EMBEDDED_MENU_BYTES = 128 * 1024 * 1024


def _read_menu_buttons(stream, pids, check_canceled, ocr=None, *, max_bytes=32 * 1024 * 1024):
    # Later chapter pages can follow several MiB of focus and animation
    # objects. Limit transport bytes separately from decoded pixels.
    model = None
    wanted = {}
    state = "normal"
    pending = {}
    palettes = {}
    pictures = {}
    selected = set()
    pixels_left = selection_pixels = 12 * 1024 * 1024
    for pid, kind, body in M2TS.iter_igs_segments(
            stream, pids, m2ts=True, max_bytes=max_bytes, check_canceled=check_canceled):
        if model is None:
            if kind != 0x18 or not (model := M2TS.parse_igs_buttons(body)):
                continue
            menu_pid = pid
            controls = [(b, page["palette"]) for page in model["pages"] for g in page["bogs"] for b in g["buttons"]]
            # A menu with text on the video may repaint the complete label
            # on focus. Read that layer before trying a background frame.
            if ocr and ocr.enabled and all(b["states"]["normal"]["start"] == 0xffff for b, _ in controls):
                state = "selected"
            for button, palette in controls:
                obj_id = button["states"][state]["start"]
                if obj_id == 0xffff:
                    continue
                wanted.setdefault(obj_id, []).append((button, palette))
                if ocr and ocr.enabled and button["commands"]:
                    focus = button["states"]["selected"]["start"]
                    if focus not in (obj_id, 0xffff):
                        selected.add(focus)
            if not wanted:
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
            if state == "selected" and len(body) >= 11 and body[3] & 128:
                for button, _ in wanted.get(obj_id, ()):
                    button["size"] = struct.unpack_from(">HH", body, 7)
            if obj_id not in wanted and obj_id not in selected:
                continue
            picture = M2TS.collect_igs_picture(pending, body)
            if not picture:
                continue
            obj_id, width, height, rle = picture
            buttons = wanted.pop(obj_id, ())
            selected.discard(obj_id)
            if check_canceled:
                check_canceled()
            # Only keep small focus graphics already encountered while reading
            # the normal page. They must not displace the page's own bitmaps.
            budget = pixels_left if buttons else selection_pixels
            if 0 < width <= 2048 and 0 < height <= (1080 if buttons else 320) and width * height <= budget:
                if buttons:
                    pixels_left -= width * height
                else:
                    selection_pixels -= width * height
                try:
                    from .menu_labels import button_caption
                    from .menu_text import read_caption
                    bitmap = M2TS._decode_pgs_rle(rle, width, height)
                    if not bitmap or len(bitmap) != width * height:
                        continue
                    pictures[obj_id] = width, height, bitmap
                    if not buttons:
                        continue
                    for button, _ in buttons:
                        button["size"] = width, height
                    if width < 12 or height < 9 or height > 320:
                        continue
                    captions = {}
                    fallback = None
                    for button, palette in buttons:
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
            lines = page_lines(page, pictures, palettes, ocr, size, state=state)
            page["lines"] = option_markers(page, lines)
            if state == "selected" and not page["lines"]:
                # A focus rectangle by itself is not a title preview.
                page.pop("source", None)
    return model["pages"]


def _menu_items(bdmv, name, playlists):
    """Reuse resolved IG tracks, including their SubPath sources and selected SubClip."""
    playlist = playlists.get(name)
    if playlist:
        return [dict(ClipInformationFileName=item.clip, INTime=item.start, OUTTime=item.end,
                     graphics=[(track.sources[0], track.pid, track.stream.language) for track in item.tracks
                               if track.slot.startswith("IG") and track.sources])
                for item in playlist.items]
    # Lightweight callers may only have a file name, or an incomplete STN.
    main = MPLS(bdmv / "PLAYLIST" / (name + ".mpls"), strict=False).data["PlayList"]
    result = []
    for item in main["PlayItems"]:
        graphics = []
        for row in item["STNTable"]["PrimaryIGStreamEntries"]:
            entry = row["StreamEntry"]
            clip = item["ClipInformationFileName"]
            if "RefToSubPathID" in entry:
                path = main["SubPaths"][entry["RefToSubPathID"]]
                clip = next(path.clip_windows(), ("",))[0]
            graphics.append((clip, entry["RefToStreamPID"], row["StreamAttributes"].get("LanguageCode", "")))
        result.append(dict(ClipInformationFileName=item["ClipInformationFileName"], INTime=item["INTime"],
                           OUTTime=item["OUTTime"], graphics=graphics))
    return result


def _menu_state(entry, menu, page):
    # PSR6 and PSR7 identify the playlist and the active PlayItem.
    state = entry.registers | {PSR + 6: int(menu)}
    if "menu_item" in page:
        state[PSR + 7] = page["menu_item"]
        if "item_register" in page:
            state[page["item_register"]] = page["menu_item"]
    return state


def _menu_links(vm, menu, pages, entry, *, calls=False, branches=(), playlists=None):
    """Follow explicit menu jumps or calls with the invoking button's state."""
    jumps = {0x21800000, 0x21810000}
    if calls:
        jumps.update((0x21820000, 0x21830000))
    for page in pages:
        initial = _menu_state(entry, menu, page)
        for group in page["bogs"]:
            for button in group["buttons"]:
                commands = button["commands"]
                if button["id"] in entry.disabled or len(commands) < 12:
                    continue
                last = int.from_bytes(commands[-12:-8], "big")
                if last == 0x02030000 and entry.continuation and branches:
                    # TerminatePL resumes the suspended MovieObject. A
                    # transition can play before the actual chapter menu.
                    route = vm.trace(commands, title=0, initial=initial, page=page["id"], button=button["id"],
                                     resume=entry.continuation, stop_playlists=branches)
                    if not route.uncertain and route.plays and route.plays[-1].playlist in branches:
                        yield route.plays[-1].playlist, route, button
                    continue
                if last not in jumps:
                    continue
                route = vm.trace(commands, title=0, initial=initial, page=page["id"],
                                 button=button["id"], first=True)
                if route.uncertain or len(route.plays) != 1:
                    continue
                name, = route.names
                if branches and name not in branches:
                    # A JumpObject may return to the menu dispatcher via a
                    # short transition. Never skip a selectable page or a
                    # program, and require a verified always-on IG target.
                    clip = playlists.get(name) if playlists else None
                    if (last != 0x21800000 or not clip or len(clip.items) != 1 or clip.items[0].still
                            or clip.chapters > 1 or not 0 < clip.duration <= 5 * PTS_HZ
                            or any(t.slot.startswith("IG") for t in clip.items[0].tracks)):
                        continue
                    route = vm.trace(commands, title=0, initial=initial, page=page["id"],
                                     button=button["id"], stop_playlists=branches)
                    if route.uncertain or len(route.plays) != 2 or route.plays[-1].playlist not in branches:
                        continue
                    name = route.plays[-1].playlist
                    route = replace(route, plays=route.plays[-1:])
                yield name, route, button


def _episode_panel(vm, route, panels):
    """Follow a second menu's automatic page switch with this button's registers."""
    play, = route.plays
    screens = [p for p in panels if p.get("menu_item") == play.item]
    # The same IG stream can span a short intro and all repeated
    # background items. Such a stream has one shared set of pages.
    if (not screens and play.item == 0 and panels and all("menu_item" not in p for p in panels)
            and len({p.get("ig_clip") for p in panels}) == 1):
        selectable = [p for p in panels if sum(bool(b.get("chapter")) for g in p["bogs"] for b in g["buttons"]) >= 3]
        if len(selectable) == 1:
            return selectable[0], route
    if len(screens) < 2:
        return None
    initial = screens[0]
    controls = [b for group in initial["bogs"] for b in group["buttons"]]
    if len(controls) != 1 or not controls[0].get("auto"):
        return None
    init, = controls
    switch = vm.trace(init["commands"], initial=_menu_state(route, play.playlist, initial),
                      page=initial["id"], button=init["id"])
    active = [p for p in screens[1:] if p["id"] == switch.registers.get(PSR + 11)]
    if not switch.uncertain and not switch.plays and len(active) == 1:
        return active[0], switch


def _shared_chapter_strip(vm, source, page, state, actions, chapters, chapter_buttons, ocr):
    """Trace episode selectors that change the meaning of one shared row of chapter keys."""
    keys = {a.button: a.play.playlist for a in actions if a.playlist == source and a.page == page["id"]
            and a.source_item == page.get("menu_item") and a.play and not a.slot and a.play.mark is None}
    if len(keys) < 4 or len(set(keys.values())) != 1:
        return
    name = next(iter(keys.values()))
    if name not in chapters:
        return
    buttons = [b for g in page["bogs"] for b in g["buttons"] if b.get("size") and b["commands"]]
    controls = [b for b in buttons if b["id"] in keys]
    # Several states in a button overlap group can render the same key.
    # Their playback commands must agree before the key can be counted once.
    count = len({(b["x"], b["y"], b["size"]) for b in controls})
    scenes = len(scene_starts(chapters[name]))
    if count < 4 or scenes < 2 * count or scenes % count:
        return
    rows = {}
    for button in buttons:
        if button["id"] in keys or button["id"] in state.disabled:
            continue
        heading = selector_heading(button, page.get("lines", ()))
        if not heading or not heading[1] or not heading[2]:
            continue
        route = vm.trace(button["commands"], title=0, initial=_menu_state(state, source, page),
                         page=page["id"], button=button["id"], first=True)
        focus = route.registers.get(PSR + 10)
        if route.uncertain or route.plays or focus not in keys or route.registers.get(PSR + 11) != page["id"]:
            continue
        positions = {}
        for key in controls:
            jump = vm.trace(key["commands"], title=0, initial=route.registers,
                            page=page["id"], button=key["id"], first=True)
            if (jump.uncertain or key["id"] in route.disabled or len(jump.plays) != 1
                    or jump.plays[0].playlist != name or jump.plays[0].mark is None):
                break
            mark = _entry_index(chapters[name], jump.plays[0].mark)
            if mark is None:
                break
            pos = key["x"], key["y"], key["size"]
            if pos in positions and positions[pos][1] != (name, mark):
                break
            positions.setdefault(pos, (key, (name, mark)))
        else:
            marks = list(positions.values())
            if len({t for _, t in marks}) != count or not _contiguous({t for _, t in marks}):
                continue
            marks.sort(key=lambda pair: pair[1])
            first = marks[0][1][1]
            if marks[0][0]["id"] != focus or first in rows:
                return
            rows[first] = heading, marks
    if sorted(rows) != list(range(0, scenes, count)):
        return
    entries = []
    timeline = chapters[name].timeline
    for first in sorted(rows):
        (line, number, text, score, label), _ = rows[first]
        entries.append(MenuTitle.from_ocr(name, text, score, line.preview, first + 1, first + count + 1, number, label))
    lengths = [b - a for a, b in (timeline.chapter_range(t.start, t.end) for t in entries)]
    if (min(lengths) >= 600 * PTS_HZ and max(lengths) <= min(lengths) * 1.1
            and all(b.episode == a.episode + 1 for a, b in zip(entries, entries[1:]))):
        for _, marks in rows.values():
            chapter_buttons.extend(_chapter_buttons(page, marks, chapters, ocr))
        yield from entries


def _episode_selectors(vm, source, screens, state, links, chapters, ocr, objects):
    """Validate a whole row of selectors against the PlayItems they actually open."""
    selectors = {}
    for page in screens:
        for group in page["bogs"]:
            for button in group["buttons"]:
                if not button.get("size") or button["id"] in state.disabled:
                    continue
                panel = links.get(id(button))
                if not panel and button.get("page_link") is None:
                    continue
                heading = episode_button(button, page.get("lines", ()), ocr)
                if not heading or not heading[1]:
                    heading = selector_heading(button, page.get("lines", ()))
                if panel and not heading and panel[0].get("ig_clip") != page.get("ig_clip"):
                    # A chapter submenu can repeat a clipped selector in
                    # full. Require a single numbered title above the keys.
                    keys = [b for g in panel[0]["bogs"] for b in g["buttons"] if b.get("chapter")]
                    if keys:
                        top = min(b["y"] for b in keys)
                        captions = [(t, parts) for t in panel[0].get("lines", ()) if t.top < top
                                    and t.score >= .9 and (parts := numbered_caption(t.text)) and parts[2]]
                        if len(captions) == 1:
                            line, (number, label, text) = captions[0]
                            line = replace(line, preview=caption_preview([line]))
                            heading = line, number, text, line.score, label
                stacked = not heading
                if stacked:
                    heading = stacked_selector(button, page)
                if not heading:
                    continue
                if not panel:
                    switch = vm.trace(button["commands"], title=0, initial=_menu_state(state, source, page),
                                      page=page["id"], button=button["id"], first=True)
                    active = [p for p in screens if p["id"] == switch.registers.get(PSR + 11)
                              and p.get("ig_clip") == page.get("ig_clip") and p is not page]
                    if switch.uncertain or switch.plays or len(active) != 1:
                        continue
                    panel = active[0], switch
                marks = _panel_marks(vm, *panel, chapters)
                if len(marks) == 1 and not min(marks)[1]:
                    # The initial register state may collapse all entries
                    # to zero. Require explicit contiguous jump operands
                    # on the very same playlist before checking the clocks.
                    direct = {t for g in panel[0]["bogs"] for b in g["buttons"] if b.get("size")
                              and b["id"] not in panel[1].disabled
                              and (t := _mark_target(b, vm.titles, objects, None, chapters))}
                    if len(direct) >= 4 and min(direct)[0] == min(marks)[0]:
                        marks = direct
                if not _contiguous(marks):
                    continue
                name, first = min(marks)
                if heading[1] and not heading[2]:
                    controls = [b for g in panel[0]["bogs"] for b in g["buttons"]
                                if b.get("size") and b.get("chapter") in marks and b["id"] not in panel[1].disabled]
                    heading = panel_footer(controls, panel[0].get("lines", ()), heading[1], ocr) or heading
                selectors.setdefault((id(page), name, stacked), []).append((first, max(marks)[1], heading))
    # An expanded tab can lose its own page link. Require every other
    # page to agree on the same jumps, counters and title lettering.
    panels = {}
    for (page_id, name, stacked), entries in selectors.items():
        if not stacked and len(entries) >= 3 and all(h[1] and h[2] for _, _, h in entries):
            panels.setdefault(name, []).append(entries)
    for name, rows in panels.items():
        if len(rows) < 4 or any(len(row) != len(rows) - 1 for row in rows):
            continue
        choices = {}
        for row in rows:
            for a, b, heading in row:
                choices.setdefault((a, b), []).append(heading)
        if (len(choices) != len(rows) or len({frozenset(a for a, _, _ in row) for row in rows}) != len(rows)
                or any(len(options) != len(rows) - 1 or len({(h[1], h[2].strip(" \u00b7")) for h in options}) != 1
                       for options in choices.values())):
            continue
        selectors[None, name, False] = [(a, b, max(options, key=lambda h: h[3])) for (a, b), options in choices.items()]
    for (page_id, name, stacked), entries in selectors.items():
        entries.sort(key=lambda t: t[0])
        timeline = chapters[name].timeline
        starts = [a for a, _, _ in entries]
        spans = _episode_items(timeline, include_intro=not starts[0], postroll=60, panel_starts=starts)
        # A separately encoded preview can still be the final selectable
        # chapter of the last episode. Disregard only the terminal stop.
        if spans and entries[-1][1] == spans[-1][1] == len(scene_starts(chapters[name])) - 1:
            spans[-1] = spans[-1][0], len(timeline.marks)
        if not spans and len(timeline.items) == len(entries) == 2 and not starts[0]:
            # Two complete numbered panels can also prove a delayed
            # second jump when only a terminal stop is unselectable.
            cut = starts[1]
            marks = timeline.marks
            if (4 <= cut <= len(marks) - 5 and entries[0][1] == cut - 1 and entries[1][1] == len(marks) - 2
                    and 0 < marks[cut] - timeline.items[1].start <= 2 * PTS_HZ
                    and 0 < timeline.duration - marks[-1] <= 2 * PTS_HZ
                    and marks[cut] >= 600 * PTS_HZ and abs(2 * marks[cut] - timeline.duration) <= 5 * PTS_HZ):
                spans = [(0, cut), (cut, len(marks))]
        if len(timeline.items) == 1 and len(entries) >= 3 and not starts[0]:
            # A continuous encode may retain a short stop after each
            # chapter panel. Verify the omitted marks and every clock.
            marks = timeline.marks
            ends = [*starts[1:], len(marks)]
            durations = [(marks[b] if b < len(marks) else timeline.duration) - marks[a]
                         for a, b in zip(starts, ends)]
            if (min(durations) >= 600 * PTS_HZ and max(durations) - min(durations) <= 2 * PTS_HZ
                    and all(b - a >= 5 and last == b - 2 and h[2] and h[3] >= .92
                            and 0 < marks[a] + length - marks[last + 1] <= 2 * PTS_HZ
                            for (a, last, h), b, length in zip(entries, ends, durations))):
                spans = list(zip(starts, ends))
        if len(entries) != len(spans) or sum(h[3] >= .92 for _, _, h in entries) < 2:
            continue
        if any(start != first or not after - 2 <= last < after
               for (start, last, _), (first, after) in zip(entries, spans)):
            continue
        numbers = [h[1] for _, _, h in entries]
        if stacked:
            # Small counters may be unreadable. The complete sequence of
            # independent PlayItems fixes the positions, never the spelling.
            anchors = [n - i for i, n in enumerate(numbers) if n]
            if (len(entries) < 4 or len(anchors) < 2 or len(set(anchors)) != 1
                    or len({h[2] for _, _, h in entries}) != len(entries)
                    or any(b - a < 4 for a, b in spans)):
                continue
        else:
            if not numbers[-1] and len(numbers) >= 3:
                labels = [h[4] for _, _, h in entries]
                if (not labels[-1] or not all(h[2] and h[3] >= .92 for _, _, h in entries)
                        or not all(len(s) >= 3 and s[-1] == labels[-1][-1] and s[1:-1].isnumeric()
                                   for s in labels[:-1])):
                    continue
                numbers = numbers[:-1]
            if not numbers[0] or any(b != a + 1 for a, b in zip(numbers, numbers[1:])):
                continue
        for (_, _, heading), (first, after) in zip(entries, spans):
            line, number, text, score, label = heading
            title = MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label)
            yield replace(title, indexed=True) if page_id is None else title


def _panel_marks(vm, panel, switch, chapters):
    # A shared panel can use a different mark offset for every entry button.
    marks = set()
    for group in panel["bogs"]:
        for control in group["buttons"]:
            if not control["commands"] or control["id"] in switch.disabled:
                continue
            jump = vm.trace(control["commands"], title=0, initial=switch.registers,
                            page=panel["id"], button=control["id"], first=True)
            if jump.uncertain or not jump.plays:
                continue
            target = jump.plays[0]
            if target.mark is not None and target.playlist in chapters:
                mark = _entry_index(chapters[target.playlist], target.mark)
                if mark is not None:
                    marks.add((target.playlist, mark))
    return marks


def _menu_copies(bdmv, menu, pages, playlists, check_canceled, entry):
    """An alternate top menu can be absent from the title table."""
    if menu not in playlists or len(playlists[menu].items) != 1 or playlists[menu].chapters > 1:
        return

    def controls(page):
        return tuple((b["id"], b["commands"]) for g in page["bogs"] for b in g["buttons"] if b["commands"])

    panels = {controls(p) for p in pages if not p["popup"]}
    panels = {commands for commands in panels if len({raw for _, raw in commands}) >= 3}
    if not panels:
        return
    for name, program in playlists.items():
        if (name == menu or len(program.items) != 1 or program.chapters > 1
                or program.duration != playlists[menu].duration and entry != name):
            continue
        item, = program.items
        pids = {t.pid for t in item.tracks if t.slot.startswith("IG") and item.clip in t.sources}
        if not pids:
            continue
        try:
            with disc_files.open_binary(bdmv / "STREAM" / (item.clip + ".m2ts")) as stream:
                # The actual Top Menu may prepend a video intro before
                # multiplexing the same controls as the return menu.
                limit = 64 if name == entry else 32
                other = _read_menu_buttons(stream, pids, check_canceled, max_bytes=limit * 1024 * 1024)
        except CONTROL_ERRORS:
            continue
        if any(not p["popup"] and controls(p) in panels for p in other):
            yield name


def _interactive_menus(bdmv, info, playlists, linked, titles, check_canceled):
    """Match alternate always-on panels that jump to the same set of MovieObjects."""
    candidates = {}
    for title in info.titles[2:]:
        route = title.route
        if route.uncertain or len(route.names) != 1:
            continue
        name, = route.names
        program = playlists.get(name)
        if not program or len(program.items) != 1 or program.chapters > 1 or program.duration > 90 * 45000:
            continue
        item, = program.items
        pids = {t.pid for t in item.tracks if t.slot.startswith("IG") and item.clip in t.sources}
        if pids and item.clip + ".m2ts" not in info.missing:
            candidates[name] = item.clip, pids
    if len(candidates) < 2 or linked.isdisjoint(candidates):
        return
    panels = {}
    for name, (clip, pids) in candidates.items():
        try:
            with disc_files.open_binary(bdmv / "STREAM" / (clip + ".m2ts")) as stream:
                segments = M2TS.iter_igs_segments(stream, pids, m2ts=True, max_bytes=32 * 1024 * 1024,
                                                 check_canceled=check_canceled)
                body = next((data for _, kind, data in segments if kind == 0x18), None)
            if not body or not (model := M2TS.parse_igs_buttons(body)):
                continue
        except CONTROL_ERRORS:
            continue
        for page in model["pages"]:
            if page["popup"]:
                continue
            targets = {_route(button["commands"], titles)[1] for group in page["bogs"] for button in group["buttons"]}
            targets.discard(None)
            if len(targets) >= 3:
                panels.setdefault(frozenset(targets), set()).add(name)
    for names in panels.values():
        if len(names) >= 2 and not names.isdisjoint(linked):
            yield from sorted(names)


def _startup_selector(bdmv, info, menu, vm, playlists, check_canceled):
    """Recognize a separate first-play panel whose choices all return to Top Menu."""
    boot = info.titles[0].route
    if boot.uncertain or len(boot.names) != 1 or menu in boot.names:
        return None
    name, = boot.names
    if name not in playlists or not any(t.slot.startswith("IG") for i in playlists[name].items for t in i.tracks):
        return None
    items = _menu_items(bdmv, name, playlists)
    reels = set()
    for page in _menu_screens(bdmv, items, check_canceled, None, "", set(info.missing), vm, boot):
        if page["popup"]:
            continue
        state = _menu_state(boot, name, page)
        for group in page["bogs"]:
            for button in group["buttons"]:
                if not button["commands"] or button["id"] in boot.disabled:
                    continue
                route = vm.trace(button["commands"], initial=state, page=page["id"], button=button["id"])
                if route.uncertain:
                    return None
                if not route.plays:
                    continue
                if (len(route.names) < 2 or route.names[-1] != menu
                        or any(n in (name, menu) or n not in playlists or playlists[n].duration > 60 * 45000
                               for n in route.names[:-1])):
                    return None
                reels.add(route.names[:-1])
    if len(reels) >= 2:
        return name, tuple(dict.fromkeys(n for reel in sorted(reels) for n in reel))


def _startup_menus(vm, menu, pages, entry, top, branches, playlists):
    """Trace a first-play selector through its short reels into distinct Top Menu branches."""
    if len(branches) < 3 or menu not in branches:
        return {}
    routes = {}
    for page in pages:
        initial = _menu_state(entry, menu, page)
        for group in page["bogs"]:
            for button in group["buttons"]:
                if not button.get("destination"):
                    continue
                route = vm.trace(button["commands"], title=0, initial=initial, page=page["id"],
                                 button=button["id"], stop=top)
                if (route.uncertain or route.registers.get(PSR + 4) != 0 or len(route.plays) < 2
                        or any(name in branches or name not in playlists or playlists[name].duration > 60 * 45000
                               for name in route.names)):
                    return {}
                target = vm.trace(top, title=0, initial=route.registers, first=True)
                if target.uncertain or len(target.names) != 1 or target.names[0] not in branches or menu in target.names:
                    return {}
                full = vm.trace(button["commands"], title=0, initial=initial, page=page["id"], button=button["id"])
                if full.uncertain or full.plays != route.plays + target.plays:
                    return {}
                routes.setdefault(target.names[0], []).append((button, route.names, target))
    return routes if len(routes) >= 2 else {}


def _menu_screens(bdmv, items, check_canceled, ocr, language, missing, vm, entry, *, gallery_top=None):
    """Read each distinct IG source once, including menus that page by PlayItem."""
    seen = set()
    changing = len({tuple(item["graphics"]) for item in items if item["graphics"]}) > 1
    for index, item in enumerate(items):
        graphics = tuple(row for row in item["graphics"] if row[0] + ".m2ts" not in missing)
        if not graphics or graphics in seen:
            continue
        seen.add(graphics)
        try:
            screens = list(_menu_pages(bdmv, items, dict(item, graphics=graphics), check_canceled, ocr, language,
                                       gallery_top=gallery_top))
        except OSError:
            continue
        if changing and len(screens) > 1:
            # Several streams may share all commands but paint different
            # episodes. The startup button selects the page via PSR7.
            init = [b for group in screens[0]["bogs"] for b in group["buttons"]]
            if len(init) == 1 and any(dst == PSR + 7 for _, dst, _ in struct.iter_unpack(">III", init[0]["commands"])):
                route = vm.trace(init[0]["commands"], initial=entry.registers | {PSR + 7: index},
                                 page=screens[0]["id"], button=init[0]["id"])
                active = [p for p in screens if p["id"] == route.registers.get(PSR + 11)]
                if not route.uncertain and active:
                    screens = active
        for page in screens:
            if changing:
                page["menu_item"] = index
                if not page["popup"] and 0 < item["OUTTime"] - item["INTime"] <= 2 * 45000:
                    page["still_item"] = item
            yield page


def _still_column(page):
    """Find a column on a transparent still even when mode switches sit above it."""
    if page["popup"] or page.get("source"):
        return False
    columns = {}
    for group in page["bogs"]:
        for button in group["buttons"]:
            if button.get("size") and button["commands"] and not button.get("auto"):
                y = button["y"]
                columns.setdefault(button["x"], set()).add((y, y + button["size"][1]))
    for rows in columns.values():
        ordered = sorted(rows)
        if len(ordered) >= 4 and all(a[1] <= b[0] for a, b in zip(ordered, ordered[1:])):
            return True
    return False


def _choice_column(page):
    choices = sorted((b["y"], b["x"], *b["size"]) for g in page["bogs"] for b in g["buttons"]
                     if b.get("size") and b["commands"] and not b.get("auto"))
    centers = [x + w // 2 for _, x, w, _ in choices]
    return (len(choices) >= 3 and not page["popup"]
            and (len({x for _, x, _, _ in choices}) == 1 or max(centers) - min(centers) <= 1)
            and all(a[0] + a[3] <= b[0] for a, b in zip(choices, choices[1:])))


def _menu_pages(bdmv, items, item, check_canceled, ocr, language="", *, gallery_top=None):
    sources = {}
    rows = item["graphics"]
    if language:
        rows = [r for r in rows if normalize_track_language(r[2]) == language] or rows
    for clip, pid, _ in rows:
        if len(clip) == 5 and clip.isascii() and clip.isdigit():
            sources.setdefault(clip, set()).add(pid)
    for clip, pids in sources.items():
        with disc_files.open_binary(bdmv / "STREAM" / (clip + ".m2ts")) as stream:
            limit = EMBEDDED_MENU_BYTES if len(items) == 1 and clip == item["ClipInformationFileName"] else 32 * 1024 * 1024
            pages = _read_menu_buttons(stream, pids, check_canceled, ocr, max_bytes=limit)
        # The fallback MPLS reader can recover a menu absent from the parsed inventory.
        if pages and (scan := current_scan.get()):
            scan.navigation_files.add(clip + ".m2ts")
        frames = [b for page in pages for g in page["bogs"] for b in g["buttons"] if b.get("frame")]
        if len(frames) > 1 and (background := ocr.background(bdmv, item)) is not None:
            for button in frames:
                x, y = button["x"], button["y"]
                left, top, right, bottom = button["frame"]
                button["thumbnail"] = Line("", 0, x + left, y + top, x + right, y + bottom, (background, 0, 0))
        # On a gallery page with only local paging and return actions
        # the background is the picture itself, not button lettering.
        read_background = (pages and ocr and ocr.enabled and not any(page.get("lines") for page in pages)
                           and not (gallery_top is not None and _picture_controls(pages, gallery_top, allow_return=True)))
        # Decorative artwork can be misread as isolated letters on
        # an otherwise transparent set of controls. Only use the video
        # if no active origin matches any of those readings.
        if (len(pages) == len(items) == 1 and ocr and ocr.enabled and gallery_top is None
                and not pages[0]["popup"] and 0 < item["OUTTime"] - item["INTime"] <= 2 * 45000):
            active = [b for g in pages[0]["bogs"] for b in g["buttons"] if b["commands"]]
            lines = pages[0].get("lines", ())
            if (len(active) >= 4 and len(lines) < len(active) and all(not b.get("size") for b in active)
                    and not any(still_button_caption(b, lines) for b in active)):
                read_background = True
        # A persistent IG plane can contain just focus icons. Require a
        # repeated video interval carrying this same plane before looking
        # behind those icons for the button lettering.
        loop = (len(items) > 2 and items[-1] == items[-2]
                and any(source == clip and pid in pids for source, pid, _ in items[-1]["graphics"])
                and all(not page["popup"] for page in pages))
        if (not loop and ocr and ocr.enabled and gallery_top is None
                and 0 < item["OUTTime"] - item["INTime"] <= 2 * 45000):
            for page in pages:
                if not page["popup"] and page.get("lines"):
                    page["still_item"] = item
        if loop and ocr and ocr.enabled and gallery_top is None:
            delayed = None
            for page in pages:
                lines = page.get("lines", ())
                # A transparent selector can share its IG stream with an
                # opaque extras panel. Only that selector uses video lettering.
                if (not read_background and not lines and not page.get("source") and _choice_column(page)
                        and (background := ocr.background(bdmv, items[-1], loop=True)) is not None):
                    page["source"] = (background, 0, 0)
                    page["lines"] = lines = ocr.read(background)
                    page["loop_background"] = True
                if lines:
                    page["loop_item"] = items[-1]
                # Identical single glyphs can be focus dots, with all text
                # on the video layer. Require a majority of matching adjacent
                # labels and at least two distinct chapter names.
                if (len(lines) < 3 or len(lines[0].text) != 1 or lines[0].text.isnumeric()
                        or any(line.text != lines[0].text for line in lines)):
                    continue
                controls = [b for g in page["bogs"] for b in g["buttons"] if b["commands"] and b.get("size")]
                sizes = (button["size"] for button in controls)
                if len(controls) != len(lines) or any(not h or not .8 * h <= w <= 1.25 * h for w, h in sizes):
                    continue
                if delayed is None:
                    image = ocr.background(bdmv, items[-1], loop=True, delay=8)
                    delayed = ocr.read(image) if image is not None else []
                matches = {}
                for button in controls:
                    w, h = button["size"]
                    x, y = button["x"] + w, button["y"] + h / 2
                    adjacent = [l for l in delayed if abs(l.left - x) <= w / 2 and l.top <= y <= l.bottom
                                and l.right - l.left > w and l.score >= .75]
                    if len(adjacent) == 1:
                        matches[button["id"]] = adjacent[0]
                if (len(set(matches.values())) * 2 > len(controls)
                        and len({l.text for l in matches.values() if l.score >= .92 and chapter_label(l.text)}) >= 2):
                    page["lines"] = list(matches.values())
                    for button in controls:
                        if button["id"] in matches:
                            button["cursor_label"] = matches[button["id"]]
        # A transparent bitmap can also give a still-menu highlight
        # real dimensions. Require a column of disjoint choice areas.
        still = (read_background and len(items) == 1 and item["OUTTime"] - item["INTime"] <= 2 * 45000
                 and any(_choice_column(page) or _still_column(page) for page in pages))
        # A long, single menu clip can carry the lettering for two
        # playback modes. Require both modes to share the same grid of
        # active controls on a separate, otherwise textless IG plane.
        shared = False
        if (read_background and gallery_top is None and len(items) == 1 and not still
                and clip != item["ClipInformationFileName"] and all(not p["popup"] for p in pages)):
            layouts = [{(b["x"], b["y"]) for g in p["bogs"] for b in g["buttons"]
                        if b.get("size") and b["commands"] and not b.get("auto")} for p in pages]
            layouts = [keys for keys in layouts if keys]
            if len(layouts) == 2:
                keys = layouts[0] & layouts[1]
                shared = (len(keys) >= 6 and len(keys) >= .75 * max(map(len, layouts))
                          and len({y for x, y in keys}) >= 3)
        # A still may carry decorative graphics without commands.
        # Inspect the selectable buttons for a transparent normal state.
        if (read_background and not loop and len(items) == 1 and 0 < item["OUTTime"] - item["INTime"] <= 2 * 45000
                and all(not p["popup"] for p in pages)):
            active = [b for page in pages for g in page["bogs"] for b in g["buttons"] if b["commands"]]
            still = still or len(active) >= 4 and all(b["states"]["normal"]["start"] == 0xffff for b in active)
        if (read_background and (loop or still or shared or all(b["states"]["normal"]["start"] == 0xffff
                                                                 for page in pages for g in page["bogs"] for b in g["buttons"]))):
            background = ocr.background(bdmv, items[-1], loop=True) if loop or shared else ocr.background(bdmv, item)
            if background is not None:
                lines = ocr.read(background)
                if shared and not lines:
                    # A title wipe can leave the first frame blank.
                    delayed = ocr.background(bdmv, item, loop=True, delay=5)
                    if delayed is not None and (captions := ocr.read(delayed)):
                        background, lines = delayed, captions
                for page in pages:
                    # A static vertical title and its chapter keys can be
                    # legible even when the horizontal detector found nothing.
                    if page.get("source") and sum(1 for g in page["bogs"] for b in g["buttons"]
                                                  if b.get("size") and b["size"][1] > b["size"][0]) >= 3:
                        page["column_source"] = page["source"]
                    if loop and page.get("source"):
                        page["graphics_source"] = page["source"]
                    page["source"] = (background, 0, 0)
                    page["lines"] = lines
                    if loop:
                        page["loop_background"] = True
        if read_background and not any(page.get("lines") for page in pages):
            # A transparent normal state may supply bounds only. The chapter names
            # are printed on the still or on the loop following a brief intro.
            for page in pages:
                columns = [b for group in page["bogs"] for b in group["buttons"]
                           if b.get("size") and 16 <= b["size"][0] <= 90 and b["size"][1] >= 3 * b["size"][0]]
                if len(columns) < 2:
                    continue
                loop = len(items) > 2 and items[-1]["ClipInformationFileName"] == items[-2]["ClipInformationFileName"]
                background = ocr.background(bdmv, items[-1] if loop else item, loop=loop)
                if background is not None:
                    page["source"] = (background, 0, 0)
                    for button in columns:
                        button["vertical_caption"] = vertical_chapter(button, background, ocr)
        languages = {normalize_track_language(code) for source, _, code in rows if source == clip}
        for page in pages:
            if len(sources) > 1 and len(languages) == 1 and "und" not in languages:
                page["ig_language"] = next(iter(languages))
            page["ig_clip"] = clip
            yield page


def _menu_program_title(bdmv, items, pages, ocr):
    """Read the event heading printed on a single-program menu loop."""
    if not ocr or not ocr.enabled or len(items) < 2:
        return
    if items[0]["ClipInformationFileName"] != items[1]["ClipInformationFileName"]:
        return
    controls = [b for page in pages if not page["popup"] for g in page["bogs"] for b in g["buttons"]
                if b.get("destination") and b.get("size")]
    names = {name for b in controls for name in b["destination"]}
    if len(names) != 1 or not any(b.get("whole_title") for b in controls):
        return
    top = min(b["y"] for b in controls)
    image = ocr.background(bdmv, items[0], loop=True)
    if image is None:
        return
    lines = [line for line in ocr.read(image) if line.bottom <= top]
    categories = menu_vocabulary().get("bonus_categories", {})
    headings = [line for line in lines if line.score >= .92 and any(
        re.search(categories[key], line.text, re.I) for key in ("music", "featurette") if key in categories)]
    if len(headings) != 1:
        return
    title, = headings
    # A separate centered line can supply the event date and venue. Keep
    # stylized logos in the preview without using their OCR as a filename.
    height = title.bottom - title.top
    dates = [line for line in lines if 0 <= title.top - line.bottom <= height and line.score >= .92
             and abs(line.left + line.right - title.left - title.right) <= height and re.search(r"\d{4}", line.text)]
    rows = [*dates, title] if len(dates) == 1 else [title]
    return MenuTitle.from_ocr(names.pop(), " ".join(line.text for line in rows),
                              min(line.score for line in rows), caption_preview(lines))


def _localized_track_targets(pages, playlists, primary_audio):
    """Match localized setup screens to the feature variant played by that menu."""
    if len(primary_audio) < 2:
        return {}
    groups = {}
    for page in pages:
        if page.get("ig_clip") and page.get("ig_language"):
            key = page["ig_clip"], page["ig_language"]
            groups.setdefault(key, []).extend(b for g in page["bogs"] for b in g["buttons"])
    targets = {}
    for key, buttons in groups.items():
        starts = {b["whole_title"] for b in buttons if b.get("navigation_strip") and b.get("whole_title")}
        scenes = {t[0] for b in buttons if (t := b.get("chapter")) and t[1]}
        if len(starts) == 1 and starts == scenes and starts <= primary_audio:
            targets[key] = starts.pop()
    # The same slot can carry different languages on the same video.
    # Require identical clip ranges before scoping shared stream commands.
    names = set(targets.values())
    if len(names) < 2 or len({tuple((i.clip, i.stc, i.start, i.end) for i in playlists[n].items)
                              for n in names}) != 1:
        return {}
    return {id(b): name for key, name in targets.items() for b in groups[key]}


def _audio_episode_rows(page, marks, chapters, playlists, ocr):
    """Two audio editions can expose different chapter numbers for the same episode starts."""
    if len(marks) < 4 or not chapters or not playlists:
        return ()
    columns = {}
    for button, (name, mark) in marks:
        if name in chapters and name in playlists and button.get("size"):
            columns.setdefault(name, []).append((button, mark))
    columns = {n: sorted(v, key=lambda row: row[0]["y"]) for n, v in columns.items() if len(v) >= 2}
    if len(columns) != 2:
        return ()
    left, right = sorted(columns, key=lambda n: columns[n][0][0]["x"])
    if source_ranges(chapters[left]) != source_ranges(chapters[right]):
        return ()
    spans = {}
    audio = set()
    for name, rows in columns.items():
        spans[name] = _episode_items(chapters[name].timeline)
        if ([mark for _, mark in rows] != [first for first, _ in spans[name]]
                or len({b["x"] for b, _ in rows}) != 1):
            return ()
        tracks = {t.pid for item in playlists[name].items for t in item.tracks if t.slot.startswith("A")}
        if len(tracks) != 1:
            return ()
        audio.update(tracks)
    if len(audio) != 2 or len(columns[left]) != len(columns[right]):
        return ()
    captions = []
    for (a, _), (b, _) in zip(columns[left], columns[right]):
        if a["x"] + a["size"][0] > b["x"] or a["y"] != b["y"]:
            return ()
        caption = audio_row_title(a, page.get("lines", ()), ocr)
        if not caption:
            return ()
        captions.append(caption)
    if (len({int(c[1]) - i for i, c in enumerate(captions)}) != 1
            or sum(c[3] >= .92 for c in captions) * 2 <= len(captions)):
        return ()
    return tuple(MenuTitle.from_ocr(name, text, score, preview, first + 1, after + 1, int(number), prefix + number)
                 for name in columns
                 for (first, after), (prefix, number, text, score, preview) in zip(spans[name], captions))


def _audio_shortcuts(page, buttons, playlists, ocr, extra_rows, primary_audio):
    """Separate an extra's title from the audio choices that start it."""
    choices = {}
    for button in buttons:
        name = button.get("whole_title")
        if name and button.get("size") and not button.get("chapter"):
            choices.setdefault(name, []).append(button)
    lines = page.get("lines", ())
    for name, pair in choices.items():
        program = playlists.get(name)
        if not program or not program.items:
            continue
        if len(pair) == 1 and len([t for t in program.items[0].tracks if t.slot.startswith("A")]) > 1:
            # A checkbox can occupy the same image as the heading above
            # a generic playback control. Keep the heading, not the switch.
            play, = pair
            boxes = button_lines(play, lines)
            if len(boxes) != 1 or boxes[0].score < .92 or button_text(play, lines)[0]:
                continue
            toggles = [b for b in buttons if b["commands"] and not b.get("destination") and b.get("size")
                       and b["x"] == play["x"] and b["size"][0] == play["size"][0]
                       and b["y"] + b["size"][1] == play["y"]]
            if len(toggles) == 2 and toggles[0]["size"] == toggles[1]["size"]:
                words = sorted(button_lines(toggles[0], lines), key=lambda l: l.top)
                if (len(words) >= 2 and min(words[0].score, words[1].score) >= .92 and commentary(words[1].text)
                        and not commentary(words[0].text) and words[0].bottom <= words[1].top):
                    heading = words[0]
                    extra_rows[play["id"]] = heading.text, "", heading.score, caption_preview([heading])
            continue
        if len(pair) != 2 or not all(b.get("play_audio") for b in pair):
            continue
        # A separate Play control starts the chaptered feature with A1.
        # Two other full-length starts selecting distinct streams name
        # those tracks, even when the captions use a different language.
        if name in primary_audio and all(b["play_audio"] > 1 for b in pair):
            slots = {f'A{b["play_audio"]}' for b in pair}
            if len(slots) == 2 and slots <= {t.slot for t in program.items[0].tracks}:
                for button in pair:
                    button["playback_slot"] = True
                    yield button, f'A{button["play_audio"]}'
                continue
        if pair[0]["y"] == pair[1]["y"]:
            if heading := audio_choice_heading(page, pair, program, ocr):
                for button in pair:
                    extra_rows[button["id"]] = heading
            continue
        title, option = sorted(pair, key=lambda b: b["y"])
        if (title["play_audio"] != 1 or option["play_audio"] <= 1
                or abs(title["x"] - option["x"]) > 10
                or abs(title["y"] + title["size"][1] - option["y"]) > 4):
            continue
        slot = f'A{option["play_audio"]}'
        if not {"A1", slot} <= {t.slot for t in program.items[0].tracks}:
            continue
        text, _, score = button_text(option, lines)
        heading, _, confidence = button_text(title, lines)
        if (heading and min(confidence, score) >= .92 and commentary(text) and not commentary(heading)):
            yield option, slot


def _commentary_versions(page, links):
    """Two side-by-side commentary states can launch two different bonus playlists."""
    lines = page.get("lines", ())
    headings = [b for b in lines if b.score >= .92 and commentary(b.text)]
    if len(headings) != 1:
        return
    heading, = headings
    height = heading.bottom - heading.top
    options = {}
    for button, sequence in links:
        if len(sequence) != 1 or not button.get("size") or button.get("chapter"):
            continue
        x, y = button["x"], button["y"]
        w, h = button["size"]
        if not (heading.left < x < heading.right and heading.top < y < heading.bottom + height):
            continue
        boxes = [b for b in lines if x <= (b.left + b.right) / 2 < x + w and y <= (b.top + b.bottom) / 2 < y + h]
        if len(boxes) != 1:
            continue
        # A check box or focus icon can be included in the OCR rectangle.
        state = "".join(c for c in boxes[0].text.upper() if c.isalpha())
        if state in ("ON", "OFF"):
            options.setdefault((state, sequence[0], x, y), []).append(button)
    if len(options) != 2 or {state for state, *_ in options} != {"ON", "OFF"}:
        return
    (_, first, left, y), (_, second, _, other) = sorted(options, key=lambda key: key[2])
    if first == second or y != other:
        return
    # Require a separate static title above the credit, never the
    # preceding playable feature in a list of independent shortcuts.
    titles = [b for b in lines if abs(b.left - heading.left) <= height
              and -height / 3 <= heading.top - b.bottom <= height]
    if (len(titles) != 1 or titles[0].score < .92 or commentary(titles[0].text)
            or any(button_lines(b, titles) for b, _ in links)):
        return
    continuation = [b for b in lines if abs(b.left - heading.left) < height / 2
                    and y <= (b.top + b.bottom) / 2 < y + height * 2 and b.right <= left + height / 2]
    if len(continuation) > 1:
        return
    for (state, *_), buttons in options.items():
        boxes = [*titles, heading, *continuation] if state == "ON" else titles
        text = " ".join(b.text for b in boxes)
        label = "Audio commentary" if state == "ON" else content_label([text])
        for button in buttons:
            yield button["id"], (text, label, min(b.score for b in boxes), caption_preview(boxes))


def _commentary_group(page, buttons, ocr, background=None):
    """A heading may be printed once above several stacked episode shortcuts."""
    pattern = menu_vocabulary().get("episode")
    if not pattern or not ocr or not ocr.enabled:
        return
    lines = page.get("lines", ())
    # A dedicated page may have one static heading and a cast list inside
    # each episode button. All playback choices must belong to that column.
    links = sorted((b for b in buttons if b.get("destination") and b.get("size")), key=lambda b: b["y"])
    headers = [line for line in lines if line.score >= .92 and commentary(line.text)]
    if len(links) >= 2 and len(headers) == 1 and len({b["destination"] for b in links}) == len(links):
        heading = headers[0]
        height = heading.bottom - heading.top
        if (0 <= links[0]["y"] - heading.bottom <= 2 * height
                and not any(b["commands"] and button_lines(b, [heading]) for b in buttons)):
            entries = []
            for b in links:
                boxes = button_lines(b, lines)
                if (b.get("chapter") or len(b["destination"]) != 1 or len(boxes) < 2
                        or abs(b["x"] * 2 + b["size"][0] - heading.left - heading.right) > height
                        or not ordinal_heading(boxes[0]) or boxes[0].score < .92):
                    break
                text, _, score = button_text(b, lines)
                if not text:
                    break
                entries.append((b, f"{heading.text} {text}", min(heading.score, score), caption_preview(boxes)))
            else:
                yield from entries
                return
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
        if button.get("ink"):
            # The first shortcut can own the shared title in its bitmap,
            # while only the episode number changes color on focus.
            embedded = [h for h in headers if h.bottom <= button["ink"][1] and button_lines(button, [h])]
            if len(embedded) == 1:
                header = embedded[0]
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
    for index, item in enumerate(main):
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
    marks = []
    traced = {target[0] for b in buttons if (target := b.get("chapter")) and target[1]}
    for button in buttons:
        target = _mark_target(button, titles, objects, switch, chapters)
        # A title shortcut can enter the first chapter without being a chapter selector.
        if not target and button.get("chapter") and button["chapter"][0] in traced:
            target = button["chapter"]
        if target:
            marks.append((button, target))
    # A default mark register in a shared playback object can mask the
    # individual jumps. Use the VM only for a complete, distinct run on
    # the very same playlist, never to resolve conflicting destinations.
    if not switch and len(marks) >= 3 and len({t for _, t in marks}) == 1:
        traced_marks = [(b, b["chapter"]) for b, t in marks if b.get("chapter") and b["chapter"][0] == t[0]]
        targets = {t for _, t in traced_marks}
        if len(targets) == len(marks) and _contiguous(targets):
            return traced_marks, {}
    starts = {}
    if not switch and len(marks) > 1 and all(mark == 0 for _, (_, mark) in marks):
        for button, (name, _) in marks:
            # The mark register alone cannot disambiguate two PlayPL branches.
            route, obj = _route(button["commands"], titles)
            if obj is not None and obj < len(objects):
                route, _ = _route(objects[obj], titles)
            if (route or button.get("destination")) == (name,):
                starts[button["id"]] = name
    return marks, starts if len(set(starts.values())) > 1 else {}


def _chapter_grid_marks(page, marks, chapters, vm, top):
    """Resolve shared chapter controls after selecting an episode on the same page."""
    if not marks or not all("selector" in b for b, _ in marks) or len({n for _, (n, _) in marks}) != 1:
        return marks
    # A group of controls runs the same activation command with different register values.
    groups = {}
    for button, _ in marks:
        groups.setdefault(button["commands"], []).append(button)
    shared = [buttons for buttons in groups.values() if len(buttons) > 1]
    if len(shared) != 1:
        return marks
    controls = shared[0]
    name = marks[0][1][0]
    chapter = chapters[name]
    spans = dict(_episode_items(chapter.timeline, include_intro=False))
    resolved = []
    for episode, (_, first) in marks:
        if episode in controls or spans.get(first) != first + len(controls):
            continue
        row = {}
        for button in controls:
            trigger, _ = button["selector"]
            selected = vm.trace(trigger["commands"], title=0, initial=episode["selector"][1],
                                page=page["id"], button=trigger["id"], stop=top, first=True)
            if (selected.uncertain or selected.plays or selected.registers.get(PSR + 11) != page["id"]
                    or selected.registers.get(PSR + 10) != button["id"]):
                break
            route = vm.trace(button["commands"], title=0, initial=selected.registers,
                             page=page["id"], button=button["id"], stop=top, first=True)
            if route.uncertain or route.names != (name,):
                break
            row[_entry_index(chapter, route.plays[0].mark)] = button
        # Never fill in a missing or ambiguous jump by its position.
        if row.keys() == set(range(first, spans[first])):
            resolved.extend((button, (name, number)) for number, button in row.items())
    return resolved or marks


def _navigation_strips(pages, top_pages, playlists):
    """A top-menu bar can reappear as one control on a submenu or pop-up."""
    def key(line):
        return line.left, line.top, line.right, line.bottom, line.text

    bars = set()
    playback = {}
    localized = {}
    scenes = {t[0] for p in top_pages for g in p["bogs"] for b in g["buttons"]
              if (t := b.get("chapter")) and t[1]}
    longest = max((p.duration for p in playlists.values() if "Repeated clips" not in p.features), default=0)
    rows = set()
    shared = {}
    for page in top_pages:
        controls = [b for g in page["bogs"] for b in g["buttons"] if b["commands"] and b.get("size")
                    and (max(b["size"]) >= 12 or b.get("destination") or b.get("page_link") is not None)]
        links = [b for b in controls if b.get("page_link") is not None]
        jumps = [b for b in controls if b.get("destination")]
        # A rotating menu draws the entire control on each page. The
        # highlighted sector changes the action, but not the hit area.
        for button in links + jumps:
            if len(controls) > 2 or not page.get("ig_clip"):
                continue
            words = {line.text.casefold() for line in button_lines(button, page.get("lines", ()))}
            if len(words) >= 3:
                area = page["ig_clip"], button["x"], button["y"], button["size"]
                shared.setdefault(area, []).append((button, words))
        # In a row or column of page links the lone playback shortcut
        # occupies the same bar as the chapter, setup and extras controls.
        if len({b["page_link"] for b in links}) >= 2:
            # A short trailer can share the bar with a single feature.
            # Its own caption must stay attached to the trailer.
            main = [b for b in jumps if not b.get("slot") and (
                (n := b.get("whole_title")) in playlists and (n in scenes or playlists[n].duration == longest)
                or len(jumps) == 1 and (b.get("following") in scenes or
                    not b.get("chapter") and len(b["destination"]) == 1 and b["destination"][0] in playlists
                    and playlists[b["destination"][0]].duration == longest))]
            if len(main) == 1:
                button, = main
                # Translated controls can align by center or right edge.
                axes = [[b["x"] + b["size"][0] * scale for b in controls] for scale in (0, .5, 1)]
                ys = {b["y"] for b in controls}
                aligned = max(ys) - min(ys) <= 4 or any(max(xs) - min(xs) <= 4 for xs in axes)
                grid = False
                if len(controls) == 4 and len(links) == 3 and len(jumps) == 1 and len(ys) == 2:
                    for xs in axes:
                        columns = [sorted(x for x, b in zip(xs, controls) if b["y"] == y) for y in ys]
                        if all(len(row) == 2 and row[1] > row[0] for row in columns):
                            grid |= all(abs(a - b) <= 4 for a, b in zip(*columns))
                complete = len(controls) == len(links) + len(jumps)
                feature = button.get("whole_title") in scenes
                # A tilted bar can put a translated Play label beside
                # its original while the adjacent trailer stays independent.
                if feature and complete and not aligned:
                    words = button_lines(button, page.get("lines", ()))
                    play = menu_vocabulary().get("single_play")
                    aligned = bool(play and len(words) == 2 and any(
                        w.score >= .92 and re.fullmatch(play, w.text.strip(), re.I) for w in words))
                if (aligned or grid) and (feature or complete and len(jumps) == 1):
                    button["navigation_strip"] = True
        # An extras panel may switch its full-width footer from Play to
        # Resume without changing any of the individual bonus shortcuts.
        for button in jumps:
            x, y = button["x"], button["y"]
            w, h = button["size"]
            dest = button["destination"]
            if (page.get("ig_language") and len(dest) == 1 and dest[0] in playlists
                    and playlists[dest[0]].duration == longest and not button.get("slot")
                    and button.get("chapter") in (None, (dest[0], 0))):
                control = page["id"], button["id"], dest, y, h, bytes(button["commands"])
                localized.setdefault(control, []).append((button, page))
            if w <= 5 * h or button.get("chapter") or len(jumps) < 4:
                continue
            above = {b["destination"] for b in jumps if b["y"] + b["size"][1] <= y
                     and x <= b["x"] and b["x"] + b["size"][0] <= x + w and b["size"][0] < w / 2}
            if len(above) >= 3:
                footer = page.get("ig_clip"), button["destination"], x, y, w, h
                playback.setdefault(footer, []).append((button, page))
        if len(links) < 3:
            continue
        for line in page.get("lines", ()):
            covered = {b["page_link"] for b in links
                       if line.left <= b["x"] + b["size"][0] / 2 <= line.right
                       and line.top <= b["y"] + b["size"][1] / 2 <= line.bottom}
            if len(covered) >= 3:
                bars.add(key(line))
        # Separate text boxes can be painted again as one wide button.
        # Require distinct page links and the same words at the same height.
        for row in text_rows(page.get("lines", ())):
            if len(row) < 3:
                continue
            targets = {b["page_link"] for b in links if button_lines(b, row)}
            if len(targets) == len(row):
                rows.add(tuple((line.text, line.top, line.bottom) for line in row))
    # Localized graphics can change the width of Play. Require identical
    # commands and one readable control caption in another menu language.
    for states in localized.values():
        if len({p["ig_language"] for _, p in states}) < 2:
            continue
        for button, page in states:
            text = button_lines(button, page.get("lines", ()))
            if (len(text) == 1 and text[0].score >= .92 and sum(c.isalpha() for c in text[0].text) >= 4
                    and not button_text(button, text)[0]):
                for other, _ in states:
                    other["navigation_strip"] = True
                break
    for states in shared.values():
        links = {b["page_link"] for b, _ in states if b.get("page_link") is not None}
        if len(links) >= 2 and len(set.intersection(*(words for _, words in states))) >= 2:
            for button, _ in states:
                if any(name in scenes for name in button.get("destination", ())):
                    button["navigation_strip"] = True
    for states in playback.values():
        if (len({b["commands"] for b, _ in states}) > 1 and any(
                button_lines(b, p.get("lines", ())) and not button_text(b, p["lines"])[0] for b, p in states)):
            for button, _ in states:
                button["navigation_strip"] = True
    if not bars and not rows:
        return
    for page in pages:
        if rows:
            for group in page["bogs"]:
                for button in group["buttons"]:
                    if button["commands"] and button.get("size"):
                        lines = button_lines(button, page.get("lines", ()))
                        if tuple((line.text, line.top, line.bottom) for line in lines) in rows:
                            button["navigation_strip"] = True
        for line in page.get("lines", ()):
            if key(line) not in bars:
                continue
            for group in page["bogs"]:
                for button in group["buttons"]:
                    w, h = button.get("size", (0, 0))
                    # An entire row may become a single activation region.
                    # Its icon at the end can also be mistaken for a letter.
                    if (w and h and (w >= line.right - line.left - 10 or w <= 1.5 * h)
                            and line.left <= button["x"] + w / 2 <= line.right
                            and line.top <= button["y"] + h / 2 <= line.bottom):
                        button["navigation_strip"] = True


def _menu_bar(pages, name):
    """Find a persistent row of controls shared by track and chapter pages."""
    setup, scenes = {}, {}
    for page in pages:
        buttons = [b for group in page["bogs"] for b in group["buttons"]]
        marks = {c[1] for b in buttons if (c := b.get("chapter")) and c[0] == name}
        if len(marks) > 1:
            target = scenes
        elif not marks and any(b.get("slot") for b in buttons):
            target = setup
        else:
            continue
        for line in page.get("lines", ()):
            if line.score >= .92 and any(c.isalpha() for c in line.text):
                key = page.get("ig_clip"), "".join(line.text.casefold().split())
                target.setdefault(key, []).append(line)
    matches = []
    for key in scenes.keys() & setup.keys():
        for line in scenes[key]:
            if any(other.left <= (line.left + line.right) / 2 < other.right
                   and other.top <= (line.top + line.bottom) / 2 < other.bottom for other in setup[key]):
                matches.append((key, line))
    # A single repeated heading could be the actual program title.
    return {text for (clip, text), line in matches
            if any(other == clip and value != text and line.top <= (b.top + b.bottom) / 2 < line.bottom
                   for (other, value), b in matches)}


def _paged_programs(pages, chapters, ocr):
    """Match independently playable numbered cards across reciprocal page links."""
    rows = {}
    links = {}
    for page in pages:
        buttons = [b for g in page["bogs"] for b in g["buttons"] if b["commands"] and b.get("size")]
        cards = [b for b in buttons if b.get("destination") and not b.get("chapter") and not b.get("slot")]
        if not cards or not page.get("lines") or any(len(b["destination"]) != 1 for b in cards):
            continue
        cards.sort(key=lambda b: b["x"])
        if any(a["x"] + a["size"][0] > b["x"] for a, b in zip(cards, cards[1:])):
            continue
        key = page.get("ig_clip"), page["id"]
        links[key] = {b["page_link"] for b in buttons if b.get("page_link") is not None}
        rows[key] = [(b["destination"][0], b, page) for b in cards]
    for (clip, first), row in rows.items():
        if first + 1 not in links[clip, first] or first - 1 in links[clip, first]:
            continue
        cards = list(row)
        current = first
        while current + 1 in links[clip, current] and current in links.get((clip, current + 1), ()):
            current += 1
            cards.extend(rows[clip, current])
        names = {name for name, _, _ in cards}
        if (current == first or current + 1 in links[clip, current] or len(names) != len(cards)
                or len(names) < 4 or not names <= chapters.keys()):
            continue
        # The return from a title can be unresolved. Confirm independent
        # sources, matching program clocks and a common short exit card.
        parts = [source_ranges(chapters[name]) for name in names]
        if (any(len(p) != 2 or p[1][2] - p[1][1] > 2 * 45000 for p in parts)
                or len({p[1] for p in parts}) != 1 or len({p[0][0] for p in parts}) != len(parts)):
            continue
        lengths = [p[0][2] - p[0][1] for p in parts]
        if min(lengths) < max(600 * 45000, .91 * max(lengths)):
            continue
        badges = program_badges(cards, ocr)
        offsets = {int(t.text) - i for i, t in badges.items()}
        if len(badges) * 3 >= 2 * len(cards) and len(offsets) == 1 and min(offsets) > 0:
            yield cards, badges


def _numbered_thumbnails(pages):
    """Match repeated counters beside or below scene pictures across pages of the same menu."""
    rows = {}
    grids = {}
    for page in pages:
        if not page.get("source"):
            continue
        counters = {}
        for group in page["bogs"]:
            for button in group["buttons"]:
                target = button.get("chapter")
                w, h = button.get("size", (0, 0))
                if not target or button.get("slot"):
                    continue
                key = page.get("ig_clip"), page.get("ig_language"), target[0]
                if 100 <= h <= w * 1.1:
                    rows.setdefault((*key, button["y"], h), []).append((button, target[1], page))
                elif 24 <= h < 100 and 0 < w < 2 * h:
                    counters.setdefault(key, []).append(button)
        for key, buttons in counters.items():
            buttons.sort(key=lambda b: b["chapter"][1])
            marks = [b["chapter"][1] for b in buttons]
            if len(marks) < 3 or marks != list(range(marks[0], marks[0] + len(marks))):
                continue
            labels = [(line, b["chapter"][1]) for b in buttons for line in button_lines(b, page.get("lines", ()))
                      if line.score >= .9]
            if any(not t.text.isdecimal() or len(t.text) > 4 or int(t.text) != m + 1 for t, m in labels):
                continue
            if (not labels or len(labels) >= 2) and numbered_pictures(page, buttons):
                continue
            if labels:
                # Proportional digits change the width of the hit area, even
                # though the pictures stay on the same grid.
                layout = tuple(b["y"] for b in buttons)
                grids.setdefault((key, layout), {})[marks[0]] = page, buttons
    for pages_by_start in grids.values():
        starts = sorted(pages_by_start)
        count = len(pages_by_start[starts[0]][1])
        if len(starts) >= 2 and all(b - a == count for a, b in zip(starts, starts[1:])):
            counter_pictures(list(pages_by_start.values()))
    for row in rows.values():
        anchors = {}
        corners = {}
        widths = {}
        for button, mark, page in row:
            x, y = button["x"], button["y"]
            w, h = button["size"]
            if w > 2 * h:
                continue
            widths.setdefault(x, set()).add(w)
            lines = page.get("lines", ())
            # The counter can sit just below the hit rectangle on a separate
            # layer. Check its center against the picture and the row baseline.
            below = [line for line in lines if y + h <= (line.top + line.bottom) / 2 < y + h * 1.25
                     and abs(line.left + line.right - 2 * x - w) < w / 4]
            for line in (*button_lines(button, lines), *below):
                if (line.score < .92 or not line.text.isdecimal() or len(line.text) > 4
                        or int(line.text) != mark + 1):
                    continue
                if line.top - y > h / 2 and abs(line.left + line.right - 2 * x - w) < w / 4:
                    anchors[mark] = line
                elif w > h and line.right - x < w / 6 and line.bottom - y < h / 3:
                    corners[mark] = line.top - y
        # A printed number in the upper left identifies a row of thumbnails.
        # Text embedded in an isolated frame can be a film credit. Preserve
        # separate labels when multiple cells carry their own text.
        if (len(corners) >= 2 and any(mark + 1 in corners for mark in corners)
                and max(corners.values()) - min(corners.values()) <= 8):
            captions = {mark for button, mark, page in row
                        if any(not line.text.isdecimal() for line in button_lines(button, page.get("lines", ())))}
            if len(captions) <= 1:
                for button, mark, page in row:
                    x, y = button["x"], button["y"]
                    w, h = button["size"]
                    if h < w <= 2 * h:
                        # Keep this evidence local to the row. Other pages can
                        # start the same playlist at mark zero with commentary.
                        button["chapter_preview"] = Line("", 0, x, y, x + w, y + h, page["source"])
                continue
        if len(anchors) < 2:
            continue
        top = min(line.top for line in anchors.values())
        if max(line.top for line in anchors.values()) - top > 8:
            # Thin and wide digits can have different OCR box heights.
            # Confirm a common center line before rejecting the entire grid.
            centers = [(line.top + line.bottom) / 2 for line in anchors.values()]
            if len(centers) < 3 or max(centers) - min(centers) > 8:
                continue
        bottom = max(line.bottom for line in anchors.values()) + 4
        # The picture can contain signage or opening credits. Keep the whole
        # tile as a preview, without taking text inside it as a chapter name.
        for button, mark, page in row:
            x, y = button["x"], button["y"]
            w, h = button["size"]
            lines = button_lines(button, page.get("lines", ()))
            if any(line.bottom > top - 4 and not line.text.isdecimal() for line in lines):
                continue
            if w > 2 * h:
                # A lone final scene may span all the unused columns. Verify
                # its counter against the same column on preceding pages.
                if len(widths.get(x, ())) != 1:
                    continue
                w, = widths[x]
                if not any(t.text.isdecimal() and len(t.text) <= 4 and int(t.text) == mark + 1
                           and t.score >= .92 and abs(t.left + t.right - 2 * x - w) < w / 4 for t in lines):
                    continue
            button["scene_tile"] = Line("", 0, x, y, x + w, min(y + h, bottom), page["source"])


def _chapter_buttons(page, marks, chapters, ocr, headings=None):
    """A set of different mark numbers on one playlist identifies chapter buttons."""
    if not marks or not chapters or not page.get("source"):
        return
    # A looping background can be flat behind vertical lettering.
    # Retain the interactive plane when it contains the column artwork.
    if page.get("column_source") and len(marks) >= 3 and all(
            b.get("size") and b["size"][1] >= 2 * b["size"][0] for b, _ in marks):
        def contrast(source, button):
            x, y = button["x"], button["y"]
            w, h = button["size"]
            crop = caption_image(source, x, y, x + w, y + h)
            low, high = crop.convert("L").getextrema() if crop else (0, 0)
            return high - low

        if all(contrast(page["source"], b) < 16 and contrast(page["column_source"], b) >= 80 for b, _ in marks):
            page = dict(page, source=page["column_source"], lines=())
    # Upright chapter strips can be transparent IG text, even when a
    # separate video plane provides the menu background.
    if (ocr and ocr.enabled and len(marks) >= 3 and not page.get("lines")
            and all(b.get("size") and b["size"][1] >= 2 * b["size"][0] for b, _ in marks)
            and _contiguous({t for _, t in marks})):
        for b, _ in marks:
            if not b.get("vertical_caption") and (reading := vertical_option(b, page, ocr)):
                b["vertical_caption"] = reading
    targets = {}
    # A separate audio selector can start playback at the first mark too.
    # Only buttons selecting the same stream form a chapter list.
    for button, (name, number) in marks:
        targets.setdefault((name, button.get("slot")), set()).add(number + 1)
    if len(targets) == 1 and len(marks) >= 2:
        ((name, _), numbers), = targets.items()
        # Play All may share mark zero with the first title. Only the
        # latter belongs to the uniform column of episode buttons.
        if (len(numbers) >= 4 and len(marks) == len(numbers) + 1 and 1 in numbers
                and all(b.get("size") for b, _ in marks)):
            column = {(b["x"], b["size"]) for b, (_, i) in marks if i}
            if len(column) == 1:
                rows = [(b, t) for b, t in marks if (b["x"], b["size"]) in column]
                rows.sort(key=lambda pair: pair[0]["y"])
                if ([i + 1 for _, (_, i) in rows] == sorted(numbers)
                        and all(b - a >= 3 for a, b in zip(sorted(numbers), sorted(numbers)[1:]))):
                    marks = rows
        starts = sorted(numbers)
        if name in chapters and starts[0] == 1 and len(starts) == len(marks):
            clock = chapters[name].timeline
            ends = starts[1:] + [len(clock.marks) + 1]
            # One source clip can be reused by an alternate cut. Require
            # every numbered jump to span a full, multi-chapter program.
            if (all(b - a >= 2 for a, b in zip(starts, ends))
                    and all(600 * PTS_HZ <= y - x <= 3600 * PTS_HZ for x, y in (
                        clock.chapter_range(a, b) for a, b in zip(starts, ends)))):
                buttons = [b for b, _ in sorted(marks, key=lambda pair: pair[1])]
                if labels := cursor_captions(buttons, page.get("lines", ())):
                    for first, (_, text, score, preview) in zip(starts, labels):
                        yield MenuTitle.from_ocr(name, text, score, preview, first, first + 1), numbers
                    return
                if labels := thumbnail_captions(buttons, page.get("lines", ()), ocr):
                    for first, (number, text, score, preview) in zip(starts, labels):
                        yield MenuTitle.from_ocr(name, text, score, preview, first, first + 1,
                                                 number, str(number) + ":"), numbers
                    return
    if len(targets) == 1 and _contiguous({t for _, t in marks}):
        ((name, _), numbers), = targets.items()
        if (name in chapters and max(numbers) <= len(chapters[name].timeline.marks)
                and (cells := chapter_grid_labels(marks, page, ocr))):
            for mark, (text, score, preview) in cells.items():
                yield MenuTitle.from_ocr(name, text, score, preview, mark + 1, mark + 2), numbers
            return
        ordered = sorted(marks, key=lambda pair: pair[1][1])
        if (name in chapters and max(numbers) <= len(chapters[name].timeline.marks)
                and len(numbers) == len(ordered) >= 4 and all(not b.get("size") for b, _ in ordered)
                and page.get("source") and page["source"][1:] == (0, 0) and not page["popup"]):
            # An invisible normal state can have no rectangle. Match
            # every origin against a distinct chapter caption on the
            # video plane, excluding unrelated navigation controls.
            lines = [still_button_caption(b, page.get("lines", ())) for b, _ in ordered]
            matched = [t for t in lines if t]
            if (len(matched) >= len(lines) - 1 and len(set(matched)) == len(matched)
                    and sum(chapter_label(t.text) for t in matched) >= 3):
                for line, mark in zip(lines, sorted(numbers)):
                    if line:
                        yield MenuTitle.from_ocr(name, line.text, line.score, caption_preview([line]), mark, mark + 1), numbers
                return
        if (name in chapters and max(numbers) <= len(chapters[name].timeline.marks)
                and (panel := cursor_chapter_panel(page, [b for b, _ in ordered]))):
            for line, mark in zip(panel[0], sorted(numbers)):
                yield MenuTitle.from_ocr(name, line.text, line.score, caption_preview([line]), mark, mark + 1), numbers
            return
    if page.get("cards") and len(targets) == 1:
        ((name, _), numbers), = targets.items()
        if name in chapters and len(numbers) >= 3 and max(numbers) <= len(chapters[name].timeline.marks):
            if cards := chapter_card_labels(page, numbers, marks, ocr):
                for n, (text, score, preview) in cards.items():
                    yield MenuTitle.from_ocr(name, text, score, preview, n, n + 1), numbers
                return
    # A pop-up can reuse the same pictures as the top menu. Use the
    # resolved marks here because pop-up targets depend on the current title.
    if (len(targets) == 1 and len(marks) >= 3 and _contiguous({t for _, t in marks})
            and all(100 <= h < w for w, h in (b.get("size", (0, 0)) for b, _ in marks))):
        buttons = [dict(b, chapter=t) for b, t in marks]
        if numbered_pictures(page, buttons, captioned=True):
            marks = [(b, b["chapter"]) for b in buttons]
    panel = page.get("popup") or any(line.score >= .92 and any(chapter_label(word) for word in line.text.split())
                                    for line in page.get("lines", ()))
    panels = {}
    for button, (name, number) in chapter_label_areas(marks, page, headings, ocr):
        key = name, button.get("slot")
        if name not in chapters or not 0 <= number < len(chapters[name].timeline.marks):
            continue
        tile = button.get("scene_tile") or button.get("chapter_preview")
        if tile and button.get("chapter") == (name, number):
            # A fixed grid can include an empty cell at the terminal stop.
            if number >= len(scene_starts(chapters[name])):
                continue
            preview = caption_preview([tile])
            if preview:
                yield MenuTitle.from_ocr(name, "", 0, preview, number + 1, number + 2), targets[key]
            continue
        if len(targets[key]) < 2:
            continue
        reading = button.get("vertical_caption") or chapter_button_text(button, page, ocr, panel=panel)
        if reading is None:
            continue
        text, score, preview = reading
        if text or preview:
            panels.setdefault(key, []).append((button, number, text, score, preview))
    for key, choices in panels.items():
        name, _ = key
        numbers = targets[key]
        named = {n + 1 for _, n, text, _, _ in choices if text and not text.isdecimal()}
        labels = chapter_strip_labels(choices, page, ocr)
        counters = {n + 1 for _, n, text, _, _ in choices if text.isdecimal() and len(text) <= 4
                    and int(text) == n + 1}
        for button, number, text, score, preview in choices:
            text, score = labels.get(number, (text, score))
            # Thin digits can be read as letters in a panel of bare counters.
            w, h = button.get("size", (0, 0))
            if (0 < w < h < 48 and score < .9 and len(counters) >= 3
                    and numbers - counters == {number + 1}):
                continue
            # A lone number among named songs can itself be the song title.
            if text.isdecimal() and (int(text) == number + 1 or len(named) < 2 or numbers - named != {number + 1}):
                # The ordinal may be above or beside the still inside a
                # single button. Discard the counter but keep the picture.
                if not w > h >= 48 or int(text) != number + 1:
                    continue
                x, y = button["x"], button["y"]
                preview = caption_preview([Line("", 0, x, y, x + w, y + h, page["source"])])
                if not preview:
                    continue
                text, score = "", 0
            yield MenuTitle.from_ocr(name, text, score, preview, number + 1, number + 2), numbers


def _episode_editions(sequences, chapters, playlists, titles):
    """Keep Play All order when a menu edition hides part of the track table."""
    if not any(len(seq) >= 3 for seq in sequences):
        return
    versions = {}
    for name, playlist in playlists.items():
        if name not in chapters or len(playlist.items) != 1 or playlist.pip:
            continue
        item, = playlist.items
        if item.angles or item.still or item.end - item.start < 600 * 45000:
            continue
        marks = scene_starts(chapters[name])
        if len(marks) < 3:
            continue
        tracks = frozenset(t for t in item.tracks if not t.slot.startswith("IG"))
        key = replace(item, tracks=(), mask=0), marks
        versions.setdefault(key, {})[name] = tracks
    richer = {}
    for copies in versions.values():
        for name, tracks in copies.items():
            alternatives = [other for other, offered in copies.items()
                            if tracks < offered and all(t.slot.startswith(("A", "PG")) for t in offered - tracks)]
            if len(alternatives) == 1:
                richer[name] = alternatives[0]
    named = {t.playlist for t in titles}
    for seq in dict.fromkeys(sequences):
        if len(seq) < 3 or any(len(s) > len(seq) and s[-len(seq):] == seq for s in sequences):
            continue
        edition = tuple(richer.get(n, n) for n in seq)
        if (len(set(edition)) != len(seq) or edition == seq or edition in sequences
                or any(n in named for n in set(edition) - set(seq))):
            continue
        mapped = tuple(replace(t, playlist=richer[t.playlist]) for t in titles if t.playlist in seq
                       and t.playlist in richer and not t.start and t.heading and not commentary(t.heading))
        yield edition, mapped


def _indexed_short_titles(chapters, captions, titles, buttons):
    """Match a numbered Play All chapter index to individual short programs."""
    known = {t.playlist for t in titles if t.text or t.start}
    jumps = {}
    for button in buttons:
        play = button.play
        if play and play.playlist in chapters and not button.slot and play.mark is not None:
            jumps.setdefault(play.playlist, set()).add(_entry_index(chapters[play.playlist], play.mark))
    tables = {}
    for t in captions:
        if t.usable and t.preview and t.start - 1 in jumps.get(t.playlist, ()):
            tables.setdefault(t.playlist, {})[t.start] = t
    matches = {}
    for parent, rows in tables.items():
        chapter = chapters[parent]
        items = chapter.timeline.items
        if (len(rows) < 3 or len(items) - len(rows) not in (0, 1) or chapter.angle_count != 1
                or len(rows) > len(chapter.timeline.marks)
                or sorted(rows) != list(range(1, len(rows) + 1))):
            continue
        # Each printed ordinal and chapter jump must agree with the
        # corresponding item start. A final unindexed return clip is allowed.
        windows = source_ranges(chapter)
        if len(set(windows)) != len(windows):
            continue
        for number, t in rows.items():
            label = re.match(r"(\d+)[.\s]+\S", normalize("NFKC", t.text))
            if (not label or int(label[1]) != number or items[number - 1].start != chapter.timeline.marks[number - 1]
                    or items[number - 1].end - items[number - 1].start >= 600 * PTS_HZ):
                break
        else:
            for number, t in rows.items():
                matches.setdefault(windows[number - 1], []).append(t)
    if matches:
        for name, chapter in chapters.items():
            if name in known or name in tables or chapter.angle_count != 1 or len(chapter.in_out_time) != 1:
                continue
            window, = source_ranges(chapter)
            choices = matches.get(window, ())
            if len(choices) == 1:
                yield replace(choices[0], playlist=name, start=0, end=0)


def _source_marks(chapter):
    """Identify a chapter by clip, STC sequence and source timestamp across edits."""
    clock = chapter.timeline
    for item, (clip, _, _) in zip(clock.items, source_ranges(chapter)):
        first = bisect_left(clock.marks, item.start)
        for i in range(first, bisect_left(clock.marks, item.end)):
            yield i + 1, (clip, item.source_in + clock.marks[i] - item.start)


def _short_program_index(chapters, startup, buttons):
    """Match a complete menu and its startup playlist to a cut with repeated omissions."""
    for name in reversed(startup):
        if name not in chapters or chapters[name].angle_count != 1:
            continue
        chapter = chapters[name]
        clock = chapter.timeline
        count = len(clock.marks)
        if (count < 6 or not count <= len(clock.items) <= count + 1
                or len(_chapter_pages(name, chapter, buttons)) < 3):
            continue
        parts = clock.items[:count]
        if (clock.duration - parts[-1].end > 30 * PTS_HZ or len({p.stem for p in parts}) != count
                or any(p.start != t or not 60 * PTS_HZ <= p.end - t < 600 * PTS_HZ
                       for p, t in zip(parts, clock.marks))):
            continue
        # The alternate version can skip a brief lead-in and a later
        # credit sequence in each short. Check every source interval.
        windows = {clip: (a, b) for clip, a, b in source_ranges(chapter)}
        original = list(_source_marks(chapter))
        if len(windows) != len(clock.items) or len(original) != count:
            continue
        for other in chapters.values():
            edit = other.timeline
            if (other.angle_count != 1 or len(edit.marks) != count or len(edit.items) < 2 * count - 1
                    or edit.duration >= clock.duration):
                continue
            if not all(clip in windows and windows[clip][0] <= a < b <= windows[clip][1]
                       for clip, a, b in source_ranges(other)):
                continue
            starts = list(_source_marks(other))
            if len(starts) == count and all(
                    i == j and clip == cut and 0 <= t - start <= 2 * PTS_HZ
                    for (i, (clip, start)), (j, (cut, t)) in zip(original, starts)):
                return tuple(MenuTitle(name, "", i, i + 1, usable=False, indexed=True) for i in range(1, count + 1))
    return ()


def _shared_short_index(chapters, groups, captions):
    """Verify a play-all index against a separately selectable edit of the same episodes."""
    candidates = {}
    for group in groups:
        if len(group) < 2:
            continue
        indexes = {}
        for name in set(group).intersection(chapters):
            chapter = chapters[name]
            titles = sorted((t for t in captions if t.playlist == name), key=lambda t: t.start)
            if (chapter.angle_count != 1 or len(titles) < 4 or titles[0].start != 1
                    or any(not t.preview or not t.can_name(80) for t in titles)):
                continue
            numbers = [numbered_caption(t.text) for t in titles]
            if (not all(m and m[0] and m[2] for m in numbers)
                    or any(b[0] != a[0] + 1 for a, b in zip(numbers, numbers[1:]))):
                continue
            positions = dict(_source_marks(chapter))
            signature = tuple((positions.get(t.start), label) for t, label in zip(titles, numbers))
            points = {p for p, _ in signature}
            if None in points or len(points) != len(titles):
                continue
            indexes.setdefault(signature, []).append((name, titles))
        for signature, matches in indexes.items():
            if len(matches) != 2:
                continue
            (name, titles), (other, _) = sorted(matches, key=lambda x: -chapters[x[0]].timeline.duration)
            full, edit = chapters[name].timeline, chapters[other].timeline
            if (full.duration <= edit.duration or len(full.items) >= len(edit.items)
                    or len(edit.items) < len(titles) // 2):
                continue
            # The shorter edit may omit inserts but must not introduce
            # different source footage or move any of the indexed cuts.
            windows = source_ranges(chapters[name])
            if not all(any(c == clip and x <= a < b <= y for c, x, y in windows)
                       for clip, a, b in source_ranges(chapters[other])):
                continue
            ends = [t.start for t in titles[1:]] + [len(full.marks) + 1]
            candidates[name] = tuple(replace(t, end=end, episode=n, episode_label=label, text=text, indexed=True)
                                     for t, end, (_, (n, label, text)) in zip(titles, ends, signature))
    return next(iter(candidates.values())) if len(candidates) == 1 else ()


def _startup_chapter_art(chapters, startup, groups, titles):
    """Match chapter pages that each insert their own short introduction."""
    choices = {group[0] for group in groups if len(group) == 1 and group[0] in chapters}
    initial = choices.intersection(startup)
    if len(initial) != 1:
        return ()
    name, = initial
    if chapters[name].angle_count != 1 or any(t.playlist == name for t in titles):
        return ()

    def program(key):
        return [r for r in source_ranges(chapters[key]) if r[2] - r[1] > 60 * 45000]

    reels = program(name)
    if len(reels) < 3 or len(set(reels)) != len(reels):
        return ()
    positions_main = dict(_source_marks(chapters[name]))
    targets = {point: index for index, point in positions_main.items()}
    if not targets or len(targets) != len(positions_main):
        return ()
    panels = {}
    owners = set()
    for other in choices - {name}:
        if program(other) != reels or chapters[other].angle_count != 1:
            continue
        jumps = dict(_source_marks(chapters[other]))
        for title in titles:
            if title.playlist != other or not title.preview:
                continue
            index = targets.get(jumps.get(title.start))
            if index:
                if index in panels:
                    return ()
                owners.add(other)
                panels[index] = replace(title, playlist=name, start=index, end=index + 1)
    # A single better-labelled edition is not a chapter chooser.
    if len(owners) >= 3 and len(panels) * 4 >= 3 * len(targets):
        return tuple(panels[i] for i in sorted(panels))
    return ()


def _combined_chapter_art(chapters, actions, titles):
    """Project complete chapter panels onto the exact same Play All source and scene clocks."""
    by_name = {}
    for title in titles:
        if title.preview and title.playlist in chapters:
            by_name.setdefault(title.playlist, {})[title.start] = title
    panels = {}
    for name, row in by_name.items():
        chapter = chapters[name]
        scenes = scene_starts(chapter)
        if (chapter.angle_count == len(chapter.in_out_time) == 1 and len(scenes) >= 3
                and row.keys() == set(range(1, len(scenes) + 1))):
            panels.setdefault((source_ranges(chapter)[0], scenes), []).append(row)
    if len(panels) < 2:
        return
    played = {a.play.playlist for a in actions if a.play and not a.slot}
    for name in sorted(played.intersection(chapters) - by_name.keys()):
        chapter = chapters[name]
        spans = _episode_items(chapter.timeline)
        if chapter.angle_count != 1 or not spans or len(spans) != len(chapter.timeline.items):
            continue
        scenes = scene_starts(chapter)
        mapped = []
        for source, item, (first, after) in zip(source_ranges(chapter), chapter.timeline.items, spans):
            clocks = tuple(t - item.start for t in scenes[first:after])
            choices = panels.get((source, clocks), ())
            if len(choices) != 1:
                break
            for i, t in sorted(choices[0].items()):
                mapped.append(replace(t, playlist=name, start=first + i, end=first + i + 1))
        else:
            yield from mapped


def _separate_chapter_art(chapters, groups, titles):
    """Keep chapter previews at the same source boundaries when Play All inserts extras."""
    known = {t.playlist for t in titles}
    results = {}
    for group in groups:
        if len(group) < 3 or not known.intersection(group):
            continue
        for parent in known.intersection(group):
            if parent not in chapters or len(chapters[parent].in_out_time) < 4:
                continue
            windows = tuple(source_ranges(chapters[parent]))
            parts = interleaved_programs(windows, group, chapters)
            if not parts:
                continue
            timeline = chapters[parent].timeline
            starts = dict(zip(timeline.marks, range(1, len(timeline.marks) + 1)))
            labels = {t.start: t for t in titles if t.playlist == parent and t.preview}
            by_source = {w: labels.get(starts.get(item.start)) for w, item in zip(windows, timeline.items)}
            for name in group:
                if name in known or name not in chapters:
                    continue
                clips = tuple(source_ranges(chapters[name]))
                if clips not in parts or not all(by_source.get(w) for w in clips):
                    continue
                clock = chapters[name].timeline
                marks = {t: i for i, t in enumerate(clock.marks, 1)}
                if all(item.start in marks for item in clock.items):
                    for w, item in zip(clips, clock.items):
                        n = marks[item.start]
                        title = replace(by_source[w], playlist=name, start=n, end=n + 1)
                        results.setdefault((name, n), set()).add(title)
    for choices in results.values():
        if len(choices) == 1:
            yield next(iter(choices))


def _chapter_captions(chapters, buttons, headings, *, index_art=None):
    """Keep mark labels separate from program names and episode selection evidence."""
    # An episode selector also jumps to a chapter. OCR can split its number into
    # several boxes, so compare the complete label without spacing at that jump.
    def compact(text):
        return "".join(normalize("NFKC", text).split()).casefold()

    episodes = {}
    for title in headings:
        if title.start and (title.heading or title.indexed):
            episodes.setdefault(title.playlist, {})[title.start] = compact(title.episode_label)
    # A complete episode selector may supply the only chapter artwork.
    # At item boundaries require an identical crop for the jump and title.
    artwork = {(t.playlist, t.start): t.preview for t in headings if t.start and t.preview}
    split = {name for name, row in episodes.items() if name in chapters and len(row) >= 3
             and row.keys() != {a + 1 for a, _ in _episode_items(chapters[name].timeline)}}
    candidates = {}
    shortcuts = {}
    for title, targets in buttons:
        key = title.playlist, title.start
        # A complete episode selector can be the only artwork at a
        # chapter start. Keep its crop, never the episode name as a
        # scene label. A separate chapter panel still takes priority.
        if index_art and index_art.get(title.playlist) == targets:
            if title.preview:
                shortcuts.setdefault(key, set()).add(replace(title, text="", usable=False, confidence_percent=None))
            continue
        # A page that only jumps to episode starts is an index, even when two starts are adjacent.
        starts = episodes.get(title.playlist, {})
        ordinal = starts.get(title.start)
        if targets.issubset(starts) or (ordinal and compact(title.heading) == ordinal):
            if (title.preview and targets == starts.keys() and ordinal
                    and (title.playlist in split or len(starts) >= 3 and artwork.get(key) == title.preview)):
                shortcuts.setdefault(key, set()).add(replace(title, text="", usable=False, confidence_percent=None))
            continue
        adjacent = title.start - 1 in targets or title.start + 1 in targets
        mapping = candidates if adjacent else shortcuts
        mapping.setdefault(key, set()).add(title)
    for key, values in shortcuts.items():
        candidates.setdefault(key, values)

    segments = {}
    for title in headings:
        if title.start or title.playlist not in chapters:
            continue
        chapter = chapters[title.playlist]
        timeline = chapter.timeline
        # A verified blank final PlayItem does not belong to the named
        # scene. Its source interval is absent between parts of a play-all.
        single = len(timeline.items) == 1 or (
            len(timeline.items) == 2 and chapter.blank_end == (timeline.items[0].end, timeline.duration))
        if single and len(timeline.marks) == 1 and timeline.marks[0] == 0:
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


def _popup_targets(page, buttons, name, chapter, vm, top, state=None):
    """Resolve pop-up links with the playlist that is actually playing in PSR6."""
    marks, programs = [], []
    initial = state if state is not None else {PSR + 6: int(name)}
    for button in buttons:
        if not button["commands"] or not button.get("size"):
            continue
        route = vm.trace(button["commands"], initial=initial, stop=top,
                         page=page["id"], button=button["id"], first=state is not None)
        if not route.plays:
            continue
        play = route.plays[0]
        # Stream choices may vary. The VM only keeps the mark shared by all branches.
        if play.playlist == name:
            mark = _entry_index(chapter, play.mark)
            if mark is not None:
                marks.append((button, (name, mark)))
        elif not route.uncertain and play.item is None and play.mark is None:
            programs.append((button, play.playlist))
    return marks, programs


def _popup_episode_index(bdmv, playlists, pages, vm, top, check_canceled, ocr, chapters, chapter_buttons,
                         *, labels_only=False):
    """Match one shortcut per episode to a dedicated page of chapter jumps, independent of clip joins."""
    # Count authored destinations before reading labels. A missed title must
    # never turn a multi-playlist menu into a complete single-playlist index.
    shortcuts = [(button, page) for page in pages for group in page["bogs"]
                 for button in group["buttons"] if button.get("chapter")]
    destinations = {button["chapter"][0] for button, _ in shortcuts}
    if len(destinations) != 1:
        return ()
    name = destinations.pop()
    if name not in chapters or name not in playlists or not any(kind == 3 for kind, _ in playlists[name].subpaths):
        return ()

    entries = {}
    for button, page in shortcuts:
        readings = entries.setdefault(button["chapter"][1], set())
        if not button.get("size"):
            continue
        heading = episode_button(button, page.get("lines", ()), ocr)
        if not heading or not heading[1] or heading[3] < .92 or not heading[4]:
            continue
        if not commentary(heading[2]) and not content_label([heading[2]]):
            readings.add(heading)
    if 0 not in entries:
        return ()
    starts = sorted(entries)
    ends = starts[1:] + [len(chapters[name].timeline.marks)]
    if any(end - first < 2 for first, end in zip(starts, ends)):
        return ()
    headings = [next(iter(entries[first])) for first in starts if len(entries[first]) == 1]
    if len(headings) != len(starts) or any(b[1] != a[1] + 1 for a, b in zip(headings, headings[1:])):
        labels_only = True
    if labels_only:
        # A separate numbered index can verify the cuts without granting
        # this playlist the priority of a complete pop-up chapter index.
        shortcuts = _episode_shortcuts(chapter_buttons, chapters, ())
        if sorted(t.start - 1 for t in shortcuts if t.playlist == name) != starts:
            return ()
    try:
        items = _menu_items(bdmv, name, playlists)
        item = next((i for i in items if i["graphics"]), None)
        if not item:
            return ()
        panels = []
        for page in _menu_pages(bdmv, items, item, check_canceled, ocr):
            if not page["popup"]:
                continue
            buttons = (b for group in page["bogs"] for b in group["buttons"])
            marks, _ = _popup_targets(page, buttons, name, chapters[name], vm, top)
            if marks:
                panels.append((page, marks))
        targets = {frozenset(mark for _, (_, mark) in marks) for _, marks in panels}
        intervals = [frozenset(range(a, b)) for a, b in zip(starts, ends)]
        if (len(targets) != len(intervals) or not all(
                len(group) >= 2 and group <= interval and min(group) == min(interval)
                for group, interval in zip(sorted(targets, key=min), intervals))):
            return ()
        labels = [entry for page, marks in panels for entry in _chapter_buttons(page, marks, chapters, ocr)]
        if not any(t.usable and chapter_label(t.text) for t, _ in labels):
            return ()
    except CONTROL_ERRORS:
        return ()
    chapter_buttons.extend(labels)
    if labels_only or targets != set(intervals):
        return ()
    return tuple(MenuTitle.from_ocr(name, text, score, line.preview, a + 1, b + 1, number, label)
                 for a, b, (line, number, text, score, label) in zip(starts, ends, headings))


def _popup_state(vm, menu, entry, pages, name):
    """Capture the state at PlayPL, before the movie object's return commands reset it."""
    for page in pages:
        for group in page["bogs"]:
            for button in group["buttons"]:
                if button.get("whole_title") != name:
                    continue
                route = vm.trace(button["commands"], title=0, initial=_menu_state(entry, menu, page),
                                 page=page["id"], button=button["id"], stop=vm.titles[0], first=True)
                if not route.uncertain and route.names == (name,):
                    return route.registers


def _popup_titles(bdmv, playlists, known, vm, objects, check_canceled, ocr, chapters, chapter_buttons,
                  jumps, follow, *, menu, entry, top_pages, via_menu):
    """Recover missing program names from shared pop-ups or a matching episode index."""
    titles = vm.titles
    missing_menu = not top_pages
    groups = {}
    for name, playlist in playlists.items():
        for kind, windows in playlist.subpaths:
            if kind == 3 and windows:
                groups.setdefault(windows[0][0], set()).add(name)
    candidates = set().union(*groups.values()) - known
    # One playlist can reference several localized IG streams. _menu_pages
    # reads all of them at once, so identical owner sets need only one pass.
    for names in dict.fromkeys(map(frozenset, groups.values())):
        dedicated = len(names) == 1
        missing = names - known
        # A Play All button can already name the program while the
        # chapter grid supplies only transparent focus rectangles.
        if not missing and dedicated and not missing_menu:
            owner, = names
            targets = jumps.get(owner, set())
            if (owner in chapters and len(targets) >= 3 and _episode_items(chapters[owner].timeline)
                    and not any(t.playlist == owner and len(group) >= 3 for t, group in chapter_buttons)):
                missing = names
        if not missing:
            continue
        owner = min(missing)
        targets = jumps.get(owner)
        panels = ()
        pictures = False
        if dedicated and not missing_menu:
            if not targets and owner not in via_menu:
                continue
            if targets and any(mark + 1 in targets for mark in targets):
                # A separate pop-up can name each episode above a page
                # of jumps that exactly repeats the top menu.
                panels = _episode_items(chapters[owner].timeline)
                timeline = chapters[owner].timeline
                if targets != set(range(len(timeline.marks))):
                    # An exit card may have its own mark outside the
                    # chapter range exposed on both menus.
                    end = timeline.trim_edges(0, timeline.duration)[1]
                    if not panels or targets != set(range(bisect_left(timeline.marks, end))):
                        continue
                    pictures = True
                elif owner in known:
                    pictures = True
                elif not panels:
                    if any(t.playlist == owner for t, _ in chapter_buttons):
                        continue
                    pictures = True
        if check_canceled:
            check_canceled()
        try:
            main = _menu_items(bdmv, owner, playlists)
            pages = list(_menu_pages(bdmv, main, main[0], check_canceled, ocr))
            _navigation_strips(pages, top_pages, playlists)
            if pictures:
                # A highlight-only top menu can expose every jump without
                # any pictures. The pop-up must repeat the same index, even
                # when it distributes those buttons across several pages.
                panels_by_page = []
                hits = set()
                for page in pages:
                    if not page["popup"] or not page.get("source"):
                        continue
                    buttons = [b for g in page["bogs"] for b in g["buttons"]]
                    marks, _ = _page_targets(buttons, titles, objects, chapters=chapters)
                    if not marks:
                        marks, _ = _popup_targets(page, buttons, owner, chapters[owner], vm, titles[0])
                    if {name for _, (name, _) in marks} == {owner}:
                        hits.update(mark for _, (_, mark) in marks)
                        panels_by_page.append((page, marks))
                if hits == targets:
                    for page, marks in panels_by_page:
                        chapter_buttons.extend(_chapter_buttons(page, marks, chapters, ocr))
                continue
            linked = _linked_headings(pages, ocr) if panels else {}
            # A shared concert pop-up can use a saved register to choose
            # between the combined program and individual performances.
            states = {}
            if not dedicated:
                for name in sorted(missing & jumps.keys() & chapters.keys()):
                    if not any(t.playlist == name and t.text for t, _ in chapter_buttons):
                        state = _popup_state(vm, menu, entry, top_pages, name)
                        if state:
                            states[name] = state
            for page in pages:
                buttons = [b for g in page["bogs"] for b in g["buttons"]]
                marks, starts = _page_targets(buttons, titles, objects, chapters=chapters)
                if page["popup"] and page.get("lines"):
                    for name, state in states.items():
                        local, programs = _popup_targets(page, buttons, name, chapters[name], vm, titles[0], state)
                        if {mark for _, (_, mark) in local} == jumps[name]:
                            chapter_buttons.extend(_chapter_buttons(page, local, chapters, ocr))
                            for button, target in programs:
                                if target not in missing:
                                    continue
                                text, score, preview = program_caption(button, page, ocr)
                                if text:
                                    yield MenuTitle.from_ocr(target, text, score, preview)
                if not marks and page["popup"] and page.get("source"):
                    # LinkMK has no playlist operand. The same pop-up can serve
                    # both Play All and a presentation with additional audio.
                    links = [b for b in buttons if any(
                        op & 0x1f0f0000 == 0x02050000 for op, _, _ in struct.iter_unpack(">III", b["commands"]))]
                    if len(links) > 1:
                        for name in sorted(missing & chapters.keys()):
                            local, _ = _popup_targets(page, links, name, chapters[name], vm, titles[0])
                            chapter_buttons.extend(_chapter_buttons(page, local, chapters, ocr))
                if panels:
                    heading = linked.get(page["id"])
                    if not page["popup"] or not heading or not heading[2] or not marks:
                        continue
                    hits = {target for _, target in marks}
                    first, after = min(hits)[1], max(hits)[1] + 1
                    if (first, after) in panels and hits == {(owner, n) for n in range(first, after)}:
                        line, number, text, score, label = heading
                        chapter_buttons.extend(_chapter_buttons(page, marks, chapters, ocr))
                        yield MenuTitle.from_ocr(owner, text, score, line.preview, first + 1, after + 1, number, label)
                    continue
                if dedicated and (missing_menu or not targets):
                    # A film chooser can lead through another menu without
                    # exposing chapter buttons on the top page. Only use
                    # direct jumps to this pop-up's own playlist.
                    if not page["popup"] or owner not in chapters or {n for _, (n, _) in marks} != {owner}:
                        continue
                    chapter_buttons.extend(_chapter_buttons(page, marks, chapters, ocr))
                    if not missing_menu:
                        continue
                    spans = _episode_items(chapters[owner].timeline)
                    if spans:
                        for title in _printed_chapters(page, buttons, titles, objects, None, ocr=ocr,
                                                       chapters=chapters, marks=marks):
                            if (title.start - 1, title.end - 1) in spans:
                                yield title
                    elif min(n for _, (_, n) in marks) == 0 and len({n for _, (_, n) in marks}) > 1:
                        # On a single-program chapter panel, a static heading can
                        # sit above a second row of column labels.
                        top = min(b["y"] for b, _ in marks)
                        lines = [l for b in buttons if not b["commands"] for l in button_lines(b, page.get("lines", ()))
                                 if (l.bottom + l.top) / 2 < top]
                        row = next(text_rows(lines), [])
                        if len(row) == 1 and row[0].score >= .92:
                            yield MenuTitle.from_ocr(owner, row[0].text, row[0].score, caption_preview(row))
                    continue
                if dedicated:
                    # A dedicated index repeats the same episode jumps as the top menu.
                    # Read it separately so blank highlights cannot conflict with its lettering.
                    shortcuts = [(button, target) for button, target in marks if target[0] == owner]
                    if {mark for _, (_, mark) in shortcuts} != targets:
                        continue
                    entries = _chapter_buttons(page, shortcuts, chapters, ocr)
                    index = _episode_shortcuts(entries, chapters, ())
                    if not index:
                        continue
                    yield from index
                else:
                    chapter_buttons.extend(_chapter_buttons(page, marks, chapters, ocr))
                for button in buttons:
                    if dedicated:
                        route = follow(_route(button["commands"], titles), {titles[0]})
                        if len(route) != 1 or route[0] not in playlists or route[0] in known or route[0] in jumps:
                            continue
                        name = route[0]
                    else:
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


def _bdj_feature(bdmv, check_canceled, info, playlists):
    # The menu names the default feature separately from localized picture
    # branches. Audio track order and the release market cannot identify them.
    folder = bdmv / "JAR"
    features = set()
    languages = {}
    descriptions = set()
    branches = info.project.branches
    # The header-only fallback is needed for projects without a supported PlayItem table.
    if not branches and not any(r.source.lower().endswith("/bluray_project.bin") for r in info.resources):
        branches = [(name, tag) for name, tag, _ in bdj_features(folder, check_canceled)]
    # A cut identifier may itself spell a language code. When both cuts
    # have the same localized suffix, only that suffix names the language.
    tags = {tag for _, tag in branches if tag and tag not in ("dv", "hdr", "sdr", "ext", "Narrative")}
    variants = {tag: tag[-3:] for tag in tags if tag[:-3] in tags and tag[-3:] in tags
                and pycountry.languages.get(alpha_3=tag[-3:])}
    cuts = {tag[:-3] for tag in variants}
    # Binary project names can combine a cut and a variant. Removing
    # their separators must not manufacture a language code.
    authored = {r.name: r.text.casefold() for r in info.resources
                if r.source.lower().endswith("/bluray_project.bin") and not r.reason}
    for playlist, tag in branches:
        if tag == "Narrative":
            descriptions.add(playlist)
        elif not tag:
            features.add(playlist)
        elif tag in tags and tag not in cuts:
            suffix = variants.get(tag, tag)
            language = normalize_track_language(suffix)
            code = pycountry.languages.get(alpha_3=language)
            if not code or language in ("und", "mul", "mis", "zxx"):
                continue
            if playlist in authored:
                if not authored[playlist].endswith(suffix):
                    continue
                # A three-letter edit identifier may itself be an ISO 639-3
                # name. Require corroboration for ambiguous project tags.
                if (not getattr(code, "alpha_2", None) and playlist in playlists
                        and not any(normalize_track_language(t.stream.language) == language
                                    for item in playlists[playlist].items for t in item.tracks)):
                    continue
            languages.setdefault(playlist, set()).add(language)
    feature = next(iter(features)) if len(features) == 1 else ""
    pictures = tuple((name, next(iter(tags))) for name, tags in languages.items() if len(tags) == 1)
    descriptions.difference_update(features, languages)
    description = next(iter(descriptions)) if len(descriptions) == 1 else ""
    # A BD-J accessibility control can launch an HDMV title. Use the
    # resolved selection even if it passes through registers or extra commands.
    if info.project.description_menu and not descriptions:
        routes = {(play.playlist, play.audio) for title in info.titles
                  if title.number > 0 and not title.route.uncertain and len(title.route.plays) == 1
                  for play in title.route.plays if play.audio}
        if len(routes) == 1:
            name, slot = routes.pop()
            return Navigation(feature=feature, picture_languages=pictures,
                              audio_description=name, description_slot=f"A{slot}")
    return Navigation(feature=feature, picture_languages=pictures, audio_description=description)


def _branch_menus(bdmv, commands, playlists, check_canceled, titles, objects, info):
    """Check alternate PlayPL/PlayPLatPI targets for an unambiguous always-on IG stream."""
    names = set()
    assignments = {}
    for op, dst, src in struct.iter_unpack(">III", commands):
        if op == 0x50400001:
            assignments.setdefault(dst, set()).add(src)
        if op >> 24 & 31 == 2:
            values = {dst} if op & 0x800000 else assignments.get(dst, ())
            names.update(f"{value:05d}" for value in values)
    # A computed destination can depend entirely on the player's current state.
    # Its always-on IG streams still identify menus, but not a unique top menu.
    candidates = names.intersection(playlists)
    # A conditional JumpTitle can open the real menu through another
    # object while the only direct PlayPL is a fallback. Verify its IG too.
    entry = info.titles[1].route
    # An immediate JumpObject at the entry point transfers control
    # unconditionally. A PlayPL after it can be a dormant fallback.
    # Require the resolved destination to have an actual menu stream.
    if (commands[:4] == struct.pack(">I", 0x21800000) and not entry.uncertain
            and len(entry.names) == 1 and entry.names[0] in playlists and entry.names[0] not in candidates):
        selected = _menu_models(bdmv, playlists, set(entry.names), check_canceled)
        if selected:
            return entry.names[0], selected
    if candidates and not entry.uncertain and len(entry.names) == 1 and entry.names[0] not in candidates:
        jumps = {dst for op, dst, _ in struct.iter_unpack(">III", commands) if op == 0x21810000}
        for title in info.titles:
            route = title.route
            if (title.number == 0 or title.number in jumps) and not route.uncertain and len(route.names) == 1:
                target = playlists.get(route.names[0])
                if target and len(target.items) == 1 and target.items[0].still == 2:
                    candidates.add(target.name)
    verified = _menu_models(bdmv, playlists, candidates, check_canceled)
    if candidates and not verified and not entry.uncertain and len(entry.names) == 1 and entry.names[0] not in candidates:
        # A dispatcher can play only a transition locally and jump to a
        # different MovieObject for each looping menu. Require both the
        # VM's resolved entry and always-on graphics on the indirect path.
        indirect = set()
        for op, dst, _ in struct.iter_unpack(">III", commands):
            if op == 0x21800000 and dst < len(objects):
                plays, _ = _route(objects[dst], titles)
                if len(plays) == 1 and plays[0] in playlists and "Repeated clips" in playlists[plays[0]].features:
                    indirect.add(plays[0])
        if entry.names[0] in indirect:
            models = _menu_models(bdmv, playlists, indirect, check_canceled)
            if entry.names[0] in models:
                return entry.names[0], models
    menu = _choose_menu_branch(verified, titles, objects) if candidates else ""
    return menu, verified


def _menu_models(bdmv, playlists, candidates, check_canceled):
    """Check that the candidate actually contains always-on interactive graphics."""
    verified = {}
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
                    # A multiplexed menu may show an intro before its first
                    # interactive composition. Use the same bounded window
                    # as the page reader for explicit Top Menu targets.
                    limit = 1024 * 1024
                    if name in candidates and clip in playlist.clips:
                        limit = EMBEDDED_MENU_BYTES if len(playlist.items) == 1 else 32 * 1024 * 1024
                    for _, kind, data in M2TS.iter_igs_segments(
                            stream, {pid}, m2ts=True, max_bytes=limit, check_canceled=check_canceled):
                        if kind == 0x18:
                            if len(data) > 12 and not data[12] & 64 and (model := M2TS.parse_igs_buttons(data)):
                                verified[name] = model["pages"]
                            break
            except (OSError, ValueError):
                continue
            if name in verified:
                break
    return verified


def _picture_controls(pages, top, *, allow_return=False):
    """Allow local picture links and a return to the menu, not program selectors."""
    paging = False
    returning = False
    for page in pages:
        for group in page["bogs"]:
            for button in group["buttons"]:
                for op, dst, _ in struct.iter_unpack(">III", button["commands"]):
                    branch = op >> 24 & 31
                    if branch == 2:
                        # LinkPI and LinkMK address the current playlist. PlayPL starts another program.
                        if op >> 16 & 15 not in (4, 5):
                            return False
                        paging = True
                    elif branch == 1:
                        if (op, dst) not in ((0x21800000, top), (0x21810000, 0)):
                            return False
                        returning = True
                    elif allow_return and op >> 24 == 0x51 and op & 255 != 3:
                        # Keep possible stream choices available to track OCR.
                        return False
    return paging or allow_return and returning


def _random_menu_targets(commands, branches, alternatives=()):
    """Match RND / conditional register assignments / PlayPL to verified menu clips."""
    randoms, choices, guarded = set(), {}, False
    code = list(struct.iter_unpack(">III", commands))
    for pos, (op, dst, src) in enumerate(code):
        if op == 0x50400008:
            randoms.add(dst)
            # Some authors dispatch each RND result through an immediate
            # Goto, with a retry after the last comparison. The retry is
            # unreachable when every result in 1..limit is accounted for.
            if (isinstance(branches, dict) and src == len(branches) > 1
                    and all(p == next(iter(branches.values())) for p in branches.values())):
                targets = {}
                for i in range(pos + 1, len(code) - 1, 2):
                    test, jump = code[i:i + 2]
                    if (test[:2] != (0x48400200, dst) or jump[0] != 0x20810000
                            or jump[1] >= len(code) or code[jump[1]][0] != 0x22800000):
                        break
                    targets.setdefault(test[2], f"{code[jump[1]][1]:05d}")
                if {targets.get(i) for i in range(1, src + 1)} == branches.keys():
                    return tuple(branches)
        elif op == 0x48400200 and dst in randoms:
            guarded = True
            continue
        elif op == 0x50400001 and guarded:
            choices.setdefault(dst, set()).add(f"{src:05d}")
        elif op == 0x22000000 and len(branches) > 1 and choices.get(dst) == set(branches):
            return tuple(branches)
        guarded = False
    # Random conditional jumps can select different backgrounds by
    # PlayPLatPI. Read the common controls without preferring a background.
    # An additional mode register can restrict the current random draw
    # to a subset. Compare the controls of every reachable choice.
    # The dispatcher may also contain unrelated chapter submenus.
    if randoms and alternatives and isinstance(branches, dict):
        targets = {p.playlist for p in alternatives}
        if (len(targets) > 1 and targets <= branches.keys()
                and len({(p.item, p.mark) for p in alternatives}) == 1):
            first = branches[next(iter(targets))]
            if all(branches[name] == first for name in targets):
                return tuple(name for name in branches if name in targets)
    return ()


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


def _menu_program(pages, startup=()):
    """Only the landing page can identify the disc as a whole."""
    page = next((p for p in pages if len(p.get("lines", ())) >= 3), None)
    if not page:
        return ""
    lines = [normalize("NFKC", l.text).strip().upper() for l in page["lines"] if l.score >= .92]
    if any(re.search(r"\(\s*BONUS DISC\s*\)$", s) for s in lines) or "AR/DB RUSH VIDEO" in lines:
        return "bonus"
    # A numbered track list can look like an episode index. Require positive
    # concert/music controls, not just a short or regularly divided timeline.
    songs = [s for s in lines if re.match(r"^\d{1,2}[.]\D", s)]
    if ("SET LIST" in lines or sum("MUSIC VIDEO" in s for s in lines) >= 3
            or len(songs) >= 6 and ("TOTAL PLAY ALL" in lines or any(re.search(r"\bLIVE 20\d\d\b", s) for s in lines))):
        return "music"
    if startup and not page.get("popup") and (film := menu_vocabulary().get("movie_disc")):
        plays = [b for group in page["bogs"] for b in group["buttons"] if b.get("chapter")]
        if len(plays) == 1 and plays[0]["chapter"] == (startup[-1], 0):
            boxes = button_lines(plays[0], page["lines"])
            if len(boxes) == 1 and boxes[0].score >= .92 and re.search(film, boxes[0].text, re.I):
                return "movie"
    return ""


def _unique_caption(values):
    """Reconcile repeated readings only when their navigation spans agree."""
    if len(values) == 1:
        return next(iter(values))
    if len({(t.end, t.episode) for t in values}) != 1:
        return None
    # A matched disc glyph is exact. An empty highlight has no confidence
    # either, but it must not displace a readable pop-up for the same jump.
    exact = [t for t in values if t.confidence_percent is None and t.heading]
    if len(exact) == 1:
        return exact[0]
    reliable = [t for t in values if t.usable]
    # The collapsed tab may show just an ordinal. A panel for the same
    # range and number can supply the full caption without a conflict.
    if (reliable and reliable[0].episode
            and len({"".join(normalize("NFKC", t.episode_label).split()) for t in reliable}) == 1):
        named = [t for t in reliable if t.text]
        if len(named) == 1:
            return named[0]
    if len(reliable) == 1:
        return reliable[0]
    if reliable and not exact:
        # An unnumbered finale can be read as one quoted caption or as
        # two fields. Keep the split only when both spellings agree.
        split = [t for t in reliable if not t.episode and t.episode_label and t.text]
        if len(split) == 1:
            title, = split
            if all(t is title or t.text.startswith(title.episode_label)
                   and t.text[len(title.episode_label):].strip() in (
                       f"\u300c{title.text}\u300d", f"\u300e{title.text}\u300f") for t in reliable):
                return title
        # Different menu renderings can change punctuation width and spacing around symbols.
        def spelling(title):
            text = normalize("NFKC", title.heading).replace(chr(0x301c), "~")
            return re.sub(r"(?<=\W)\s+|\s+(?=\W)", "", text)

        if len({spelling(t) for t in reliable}) == 1:
            return max(reliable, key=lambda t: (t.confidence_percent, t.heading))
    # No safe filename, but the user can still inspect the actual button.
    best = max(values, key=lambda t: (bool(t.preview), t.confidence_percent or 0, t.heading))
    if best.preview:
        return MenuTitle(best.playlist, "", best.start, best.end, usable=False, preview=best.preview)


def _intro_programs(dispatches, controls, routes, chapters):
    """Match Play All and a first-episode shortcut that both start with a short intro."""
    targets = {key: r.plays[0].playlist for key, r in routes.items() if not r.uncertain and r.plays
               and r.plays[0].mark == 0 and controls[key[0]][key[1]].get("size")}
    for origin, plays in dispatches.items():
        # A common playback prefix can end in an unresolved menu return.
        # Require the entire run to end at an explicit short interstitial.
        end = next((i for i, p in enumerate(plays[1:], 1) if p.mark != 0), len(plays))
        if (end < 5 or end == len(plays) or plays[end].playlist not in chapters
                or chapters[plays[end].playlist].get_total_time() > 60):
            continue
        names = tuple(p.playlist for p in plays[1:end])
        if (len(set(names)) != len(names) or not set(names) <= chapters.keys()
                or not set(names[1:]) <= set(targets.values())):
            continue
        lengths = [chapters[n].get_total_time() for n in names]
        if min(lengths) < max(600, .8 * max(lengths)) or any(len(scene_starts(chapters[n])) < 3 for n in names):
            continue
        pages = {page for (page, _), n in targets.items() if n in names}
        same = [key for key, seq in dispatches.items() if seq[:end] == plays[:end] and key in routes]
        # A persistent Play All button can also be present on the episode pages.
        shared = {(i, controls[p][i]["x"], controls[p][i]["y"]) for p, i in same if p not in pages}
        shortcuts = {(p, i) for p, i in same if p in pages
                     and (i, controls[p][i]["x"], controls[p][i]["y"]) not in shared}
        if not shared or not shortcuts:
            continue
        page, button = origin
        for key, name in targets.items():
            if name in names:
                controls[key[0]][key[1]]["program_index"] = names.index(name)
        for p, i in shortcuts:
            controls[p][i]["program_index"] = 0
        if origin in shortcuts:
            routes[origin] = replace(routes[origin], plays=(plays[1],))
        else:
            controls[page][button]["sequence"] = names


def _saved_audio_rows(vm, controls, routes, top, menu):
    """Trace language settings applied only when the parent menu starts playback."""
    launches, parents, rows = {}, {}, {}
    for (page, number), route in routes.items():
        button = controls[page][number]
        if button.get("auto") or not button.get("size"):
            continue
        code = button["commands"]
        if route.uncertain or route.plays:
            # The initial JumpTitle can be unresolved until a language is selected.
            if int.from_bytes(code[-12:-8], "big") in (0x21800000, 0x21810000):
                launches.setdefault(page, []).append(button)
            continue
        target = route.registers.get(PSR + 11)
        if target is not None and target != page:
            parents.setdefault(target, set()).add(page)
        op, key, value = struct.unpack_from(">III", code)
        if op == 0x50400001 and key < 4096 and route.registers.get(key) == value:
            row = page, key, button["y"], button["size"][1]
            rows.setdefault(row, []).append((button, value, route.registers))

    for (page, _, _, _), row in rows.items():
        if (len(row) < 3 or len({v for _, v, _ in row}) != len(row)
                or len({b["x"] for b, _, _ in row}) != len(row)):
            continue
        choices = [(p, b) for p in parents.get(page, ()) for b in launches.get(p, ())]
        if len(choices) != 1:
            continue
        (parent, launch), = choices
        targets, slots = set(), {}
        for button, _, state in row:
            result = vm.trace(launch["commands"], title=0, initial=state, page=parent,
                              button=launch["id"], stop=top, first=True)
            # Subtitle choices may diverge. The first play and audio must
            # be shared by every branch, with a different slot for each cell.
            if not result.plays or not (play := result.plays[0]).audio or play.playlist == menu:
                break
            targets.add((play.playlist, play.item, play.mark, play.angle))
            slots[play.audio] = button
        else:
            if len(targets) == 1 and slots.keys() == set(range(1, len(row) + 1)):
                for number, button in slots.items():
                    button["slot"] = f"A{number}"
                    button["audio_row"] = play.playlist


def _automatic_buttons(vm, pages, top, entry, menu, notices, chapters):
    """Follow selection-triggered IG commands using the state that opened each panel."""
    controls = {p["id"]: {b["id"]: b for g in p["bogs"] for b in g["buttons"]} for p in pages}
    if len(controls) != len(pages) or not any(b.get("auto") for row in controls.values() for b in row.values()):
        return {}
    # Enabling a different button in the selected overlap group
    # transfers focus to it. Only follow unconditional final enables.
    replacements = {}
    for panel in pages:
        for group in panel["bogs"]:
            automatic = {b["id"] for b in group["buttons"] if b.get("auto")}
            for button in group["buttons"]:
                code = button["commands"]
                if not automatic or len(code) < 12:
                    continue
                op, target, _ = struct.unpack_from(">III", code, len(code) - 12)
                if (op == 0x31800004 and target in automatic and target != button["id"]
                        and all(cmd == 0x50400001 for cmd, _, _ in struct.iter_unpack(">III", code[:-12]))):
                    replacements[panel["id"], button["id"]] = target
    # A page with no explicit focus can initialize its chapter registers
    # through the first enabled button. Retain PSR10 if it is still valid.
    enabled = {p["id"]: [g["enabled"] for g in p["bogs"] if g.get("enabled") not in entry.disabled
                         and any(b["id"] == g.get("enabled") for b in g["buttons"])] for p in pages}
    defaults = {p["id"]: p["default_button"] for p in pages if p.get("default_button") in controls[p["id"]]
                and p["default_button"] not in entry.disabled
                and (not enabled[p["id"]] or p["default_button"] in enabled[p["id"]])}

    def focus_on(page, current):
        if page in defaults or not enabled.get(page):
            return defaults.get(page, current)
        return current if current in enabled[page] else enabled[page][0]

    states = {}
    routes = {}
    settings = {}
    playback = {}
    resume = entry.continuation if entry.names == (menu,) else None

    dispatches = {}

    def activate(page, button, state):
        origin = page, button["id"]
        visited = set()
        stream = False
        while True:
            key = page, button["id"]
            if key in visited:
                return None, False
            visited.add(key)
            code = button["commands"]
            if len(visited) > 1:
                stream |= any(op & 0xff00001f == 0x51000001 for op, _, _ in struct.iter_unpack(">III", code))
            route = vm.trace(code, title=0, initial=state, page=page, button=key[1], stop=top,
                             first=len(visited) > 1, resume=resume, page_focus=focus_on)
            if (chapters and len(visited) > 1 and route.plays and not route.uncertain
                    and controls[origin[0]][origin[1]].get("size") and origin not in dispatches
                    and (clip := route.plays[0].playlist) in chapters and clip != menu
                    and 0 < chapters[clip].get_total_time() <= 30):
                full = vm.trace(code, title=0, initial=state, page=page, button=key[1], stop=top,
                                reset=True, resume=resume, page_focus=focus_on)
                if full.plays[:1] == route.plays:
                    dispatches[origin] = full.plays
            # A menu can dispatch the same choice to a program or an
            # identified notice card. Preserve the uncertainty of the route.
            if notices and route.alternatives:
                programs = [p for p in route.alternatives if p.playlist not in notices]
                if len(programs) == 1:
                    route = replace(route, plays=tuple(programs))
            if route.uncertain or route.plays:
                return route, stream
            state = route.registers
            page, focus = state.get(PSR + 11), state.get(PSR + 10)
            if key == (page, focus) and key in replacements:
                focus = replacements[key]
            button = controls.get(page, {}).get(focus)
            if not button or not button.get("auto") or key == (page, focus):
                return route, stream

    pending = {p["id"]: p for p in pages}
    while pending:
        page = next((key for key in states if key in pending), next(iter(pending)))
        panel = pending.pop(page)
        state = states.get(page) or _menu_state(entry, menu, panel)
        # A page reached without a traced incoming link can still initialize
        # the title registers through its automatically selected button.
        default = controls[page].get(focus_on(page, state.get(PSR + 10)))
        if page not in states and default and default.get("auto"):
            initial, _ = activate(page, default, state)
            if (initial and not initial.uncertain and not initial.plays
                    and initial.registers.get(PSR + 11) == page):
                state = initial.registers
        counters = {}
        for button in controls[page].values():
            if not button["commands"] or button["id"] in entry.disabled:
                continue
            route, stream = activate(page, button, state)
            if not route:
                continue
            # A cursor key may move the highlight several times before turning
            # the page. Only repeat focus changes, never a playback command.
            if button.get("auto") and not button.get("size"):
                seen = set()
                while not (route.uncertain or route.plays or stream) and route.registers.get(PSR + 11) == page:
                    focus = route.registers.get(PSR + 10)
                    if focus in seen or focus not in controls[page] or controls[page][focus].get("auto"):
                        break
                    seen.add(focus)
                    moved, changed = activate(page, button, route.registers)
                    if not moved or moved.plays or changed or moved.uncertain:
                        break
                    route = moved
            routes[page, button["id"]] = route
            if route.uncertain:
                continue
            if route.plays:
                if not button.get("auto") and route.names[0] != menu:
                    playback.setdefault(page, []).append(button)
                continue
            target = route.registers.get(PSR + 11)
            if target in pending:
                states.setdefault(target, route.registers)
            if stream and page in states and not button.get("auto") and target != page:
                settings.setdefault((page, target), []).append((button, route.registers))
            # Some panels calculate the subtitle number from the focused button
            # while copying the active audio back into SetStream.
            subtitle = route.registers.get(PSR + 2)
            if (page in states and button.get("size") and not button.get("auto") and target != page
                    and subtitle and subtitle & PSR and 0 < subtitle & 4095 < 255
                    and state.get(PSR + 1) and state[PSR + 1] == route.registers.get(PSR + 1)):
                counters.setdefault(bytes(button["commands"]), []).append((button, subtitle & 4095))
        for code, choices in counters.items():
            if (len(choices) < 2 or len({(b["x"], b["y"]) for b, _ in choices}) != len(choices)
                    or len({number - b["id"] for b, number in choices}) != 1
                    or not any(op & 0xff00001f == 0x51000001 and dst & 0xc000 == 0xc000
                               for op, dst, _ in struct.iter_unpack(">III", code))):
                continue
            for button, number in choices:
                button["slot"] = f"PG{number}"

    # An audio choice can advance the focus to a subtitle control.
    # Replay the same confirmation and the focused Play button for each
    # choice. Only the audio stream may vary on the same program and mark.
    pending_audio = {}
    for (page, number), route in routes.items():
        button = controls[page][number]
        if (page not in states or not button.get("size") or button.get("auto") or button.get("slot")
                or route.uncertain or route.plays or route.registers.get(PSR + 11) != page):
            continue
        focus = route.registers.get(PSR + 10)
        confirm = controls[page].get(focus)
        if confirm and focus != number and confirm.get("size") and not confirm.get("auto"):
            pending_audio.setdefault((page, focus), []).append((button, route.registers))
    for (page, focus), choices in pending_audio.items():
        if len({(b["x"], b["y"]) for b, _ in choices}) < 2:
            continue
        targets = set()
        audio = {}
        for button, state in choices:
            back, _ = activate(page, controls[page][focus], state)
            if not back or back.uncertain or back.plays:
                break
            target, play = back.registers.get(PSR + 11), back.registers.get(PSR + 10)
            start = controls.get(target, {}).get(play)
            if target == page or not start or not start.get("size") or start.get("auto"):
                break
            result, _ = activate(target, start, back.registers)
            if not result or len(result.plays) != 1:
                break
            program, = result.plays
            if not program.audio or not 0 < program.audio < 255:
                break
            targets.add((target, play, program.playlist, program.item, program.mark, program.subtitle, program.angle))
            audio.setdefault((button["x"], button["y"]), set()).add(program.audio)
        else:
            if len(targets) == 1 and all(len(v) == 1 for v in audio.values()) and len(set.union(*audio.values())) > 1:
                for button, _ in choices:
                    number, = audio[button["x"], button["y"]]
                    button["slot"] = f"A{number}"
                    button["playback_slot"] = True

    _saved_audio_rows(vm, controls, routes, top, menu)

    # A settings panel may save the selected dub until Play and immediately
    # switch only its forced subtitles. Compare the actual playback choices.
    for (_, target), choices in settings.items():
        if len(playback.get(target, ())) != 1:
            continue
        play, = playback[target]
        selected = []
        for button, state in choices:
            route, _ = activate(target, play, state)
            if route and not route.uncertain and route.plays:
                selected.append((button, route.plays[0]))
        if len({p.playlist for _, p in selected}) != 1:
            continue
        audio = len({p.audio for _, p in selected if p.audio}) > 1
        if not audio and len({p.subtitle for _, p in selected if p.subtitle}) < 2:
            continue
        for button, p in selected:
            number = p.audio if audio else p.subtitle
            if number and number < 255:
                button["slot"] = ("A" if audio else "PG") + str(number)
                button["playback_slot"] = True
    if dispatches:
        _intro_programs(dispatches, controls, routes, chapters)
    return routes


def _play_item_titles(buttons, page, chapters, ocr):
    """Match a whole-title shortcut and later chapter buttons to one printed index."""
    entries = {}
    for button in buttons:
        target = button.get("chapter")
        if not target and button.get("whole_title"):
            target = button["whole_title"], 0
        if not target or target[0] not in chapters or not button.get("size"):
            continue
        boxes = button_lines(button, page.get("lines", ()))
        if len(boxes) != 1 or not (heading := episode_button(button, boxes, ocr)):
            continue
        if heading[1] and heading[2]:
            entries.setdefault(target[0], {}).setdefault(target[1], set()).add(heading)
    for name, rows in entries.items():
        spans = _episode_items(chapters[name].timeline)
        if (len(rows) < 2 or sorted(rows) != [a for a, _ in spans]
                or any(len(values) != 1 for values in rows.values())):
            continue
        ordered = [next(iter(rows[a])) for a, _ in spans]
        if (len({h[1] - i for i, h in enumerate(ordered)}) != 1
                or any(a[0].bottom > b[0].top for a, b in zip(ordered, ordered[1:]))):
            continue
        for (line, number, text, score, label), (first, after) in zip(ordered, spans):
            yield MenuTitle.from_ocr(name, text, score, line.preview, first + 1, after + 1, number, label)


def _cursor_episodes(buttons, lines, chapters):
    """Match small cursor marks with adjacent counters and titles in play-all order."""
    choices = [b for b in buttons if b.get("size") and b.get("destination") and not b.get("auto")]
    if len(choices) < 3 or not lines:
        return
    choices.sort(key=lambda b: b["y"])
    if any(a["y"] + a["size"][1] > b["y"] for a, b in zip(choices, choices[1:])):
        return
    sources = []
    entries = []
    for button in choices:
        width, height = button["size"]
        if not height or width > 2 * height or len(button["destination"]) != 1 or button.get("chapter"):
            return
        name, = button["destination"]
        if name not in chapters or chapters[name].angle_count != 1:
            return
        parts = chapters[name].timeline.items
        if (len(parts) not in (1, 2) or parts[0].end - parts[0].start < 600 * PTS_HZ
                or len(parts) == 2 and parts[1].end - parts[1].start > 2 * PTS_HZ):
            return
        mid = button["y"] + height / 2
        right = button["x"] + width
        row = sorted((l for l in lines if l.score >= .75 and l.top <= mid <= l.bottom and l.left >= right - height / 2),
                     key=lambda l: l.left)
        # Wider counters can overlap the title box or merge with it.
        if (not 1 <= len(row) <= 2 or row[0].left - right > 4 * height
                or len(row) == 2 and (not row[0].text.isdecimal() or row[1].left - row[0].right > 4 * height)):
            return
        match = re.fullmatch(r"(\d{1,4})(\.?)\s+(.+)", " ".join(l.text.strip() for l in row))
        if not match or chapter_label(match[3]):
            return
        sources.extend(source_ranges(chapters[name]))
        entries.append(MenuTitle.from_ocr(name, match[3], min(t.score for t in row), caption_preview(row),
                                          episode=int(match[1]), episode_label=match[1] + match[2]))
    if len({t.playlist for t in entries}) != len(entries) or len({t.episode - i for i, t in enumerate(entries)}) != 1:
        return
    matches = [(name, c.timeline) for name, c in chapters.items() if c.angle_count == 1
               and len(c.in_out_time) == len(sources) and source_ranges(c) == sources]
    if not matches:
        return
    if len(sources) == len(entries):
        if len(set(sources)) == len(entries) and any(len(_episode_items(t)) == len(entries) for _, t in matches):
            yield from entries
        return
    # A single-episode shortcut may include the very same exit card
    # that separates the programs on the combined timeline.
    for name, timeline in matches:
        left, right = timeline.trim_edges(0, timeline.duration)
        items = [p for p in timeline.items if left <= p.start and p.end <= right]
        starts = transition_starts(items, {t: i for i, t in enumerate(timeline.marks, 1)})
        if len(starts) == len(entries):
            for entry, first, after in zip(entries, starts, (*starts[1:], len(timeline.marks) + 1)):
                yield replace(entry, playlist=name, start=first, end=after)
            yield from entries
            return


def _continuous_shortcuts(vm, page, buttons, top, entry, menu, playlists, chapters):
    """Confirm a complete program index when the audio choice can stop continuous playback."""
    if not playlists or not chapters:
        return ()
    keys = [b for b in buttons if b.get("size") and not b.get("auto") and b.get("destination")]
    if (len(keys) < 3 or any(len(b["destination"]) != 1 or b.get("chapter") or b.get("audio_shortcut")
                             for b in keys)):
        return ()
    keys.sort(key=lambda b: (b["y"], b["x"]))
    names = tuple(b["destination"][0] for b in keys)
    if len(set(names)) != len(names) or any(n not in chapters or n not in playlists for n in names):
        return ()
    lengths = [chapters[n].timeline.duration for n in names]
    if min(lengths) < 600 * PTS_HZ or min(lengths) < .9 * max(lengths):
        return ()
    if (not any(b.get("sequence") for b in keys)
            and not all(b["commands"][-12:-8] == struct.pack(">I", 0x21810000) for b in keys)):
        return ()
    # Each visible jump must enter its own program. An alternate audio
    # track may end the run early, but cannot change the playback order.
    state = _menu_state(entry, menu, page)
    tracks = [{int(t.slot[1:]) for t in playlists[n].items[0].tracks if t.slot.startswith("A")
               and t.slot[1:].isdecimal()} for n in names if playlists[n].items]
    if len(tracks) != len(names):
        return ()
    full = False
    for audio in sorted(set.intersection(*tracks)):
        route = vm.trace(keys[0]["commands"], title=0, initial=state | {PSR + 1: audio},
                         page=page["id"], button=keys[0]["id"], stop=top)
        if route.uncertain or not route.names or route.names != names[:len(route.names)]:
            return ()
        full |= route.names == names
    return tuple(zip(names, keys)) if full else ()


def _subtitle_play_all(vm, screens, top, entry, menu, chapters):
    """Match a subtitle-dependent Play All between two cards to its individual shortcuts."""
    buttons = [(page, b) for page in screens for group in page["bogs"] for b in group["buttons"]
               if b.get("size") and not b.get("auto") and b["id"] not in entry.disabled]
    choices = [(b["destination"][0], b) for _, b in buttons if b.get("destination")
               and not b.get("chapter") and not b.get("slot")]
    if len(choices) < 4:
        return
    for page, button in buttons:
        if (button.get("destination") or not any(op == 0x50000001 and src == PSR + 2
                                                for op, _, src in struct.iter_unpack(">III", button["commands"]))):
            continue
        state = _menu_state(entry, menu, page)
        if state.get(PSR + 2) is not None:
            continue
        # The subtitle register can be unset, hidden or enabled. Never
        # transfer the simulated stream choice to a real playback action.
        routes = [vm.trace(button["commands"], title=0, initial=state | {PSR + 2: value},
                           page=page["id"], button=button["id"], stop=top) for value in (0xfff, 1, PSR | 1)]
        names = routes[0].names
        if (len(names) < 6 or menu in names or not set(names) <= chapters.keys()
                or any(r.uncertain or r.names != names or len(r.plays) != len(names)
                       or any(p.item not in (None, 0) or p.mark not in (None, 0) for p in r.plays) for r in routes)):
            continue
        programs = names[1:-1]
        links = [(name, b) for name, b in choices if name in names]
        if (tuple(name for name, _ in links) != programs or links[-1][1].get("following") != names[-1]
                or any(b.get("following") for _, b in links[:-1])):
            continue
        times = [chapters[n].get_total_time() for n in names]
        if (0 < times[0] <= 30 and 0 < times[-1] <= 30
                and min(times[1:-1]) >= max(180, .8 * max(times[1:-1]))):
            button["framed_programs"] = programs
            links[-1][1]["program_exit"] = names[-1]


def _trace_buttons(vm, pages, top, entry, menu, chapters, notices=()):
    """Each button starts in the same menu state. Never carry its choices over to another button."""
    actions = []
    exit_sequences = []
    # Localized graphics streams can reuse all page and button numbers.
    # Trace their incoming register assignments separately.
    streams = {}
    for page in pages:
        streams.setdefault(page.get("ig_clip"), []).append(page)
    # LinkPI can select a chapter panel through a GPR which the panel
    # then reads back to calculate its mark offset. Keep only the operand
    # proven by an unconditional assignment and the actual menu jump.
    incoming = {}
    for page in pages:
        if "menu_item" not in page:
            continue
        for group in page["bogs"]:
            for button in group["buttons"]:
                raw = button["commands"]
                if len(raw) < 24 or button["id"] in entry.disabled:
                    continue
                op, reg, item, link, operand, _ = struct.unpack_from(">6I", raw, len(raw) - 24)
                if op != 0x50400001 or link != 0x22040000 or operand != reg or reg >= 4096:
                    continue
                route = vm.trace(raw, title=0, initial=_menu_state(entry, menu, page),
                                 page=page["id"], button=button["id"], first=True)
                if (not route.uncertain and route.names == (menu,) and route.plays[0].item == item
                        and route.registers.get(reg) == item):
                    incoming.setdefault(item, set()).add(reg)
    for page in pages:
        registers = incoming.get(page.get("menu_item"))
        if registers and len(registers) == 1:
            page["item_register"] = next(iter(registers))
    automatic = {clip: _automatic_buttons(vm, screens, top, entry, menu, notices, chapters) for clip, screens in streams.items()}
    # Some menus save the audio choice for the playback object and update
    # only subtitles while the menu is open. Locate its SetStream operand.
    audio_registers = set()
    for commands in vm.objects:
        for opcode, flags, _, action, dst, _ in commands:
            if opcode & 31 == 2:
                break
            if opcode == 0x51 and action == 1 and not flags & 128 and dst & PSR:
                audio_registers.add(dst >> 16 & 4095)
    for page in pages:
        routes = automatic[page.get("ig_clip")]
        state = _menu_state(entry, menu, page)
        for group in page["bogs"]:
            focused = {}
            for button in group["buttons"]:
                if not button["commands"] or button["id"] in entry.disabled:
                    continue
                # Invisible dispatchers only have meaningful operands when called
                # from another button. Their results belong to that visible control.
                if routes and button.get("auto") and not button.get("size"):
                    continue
                route = routes.get((page["id"], button["id"]))
                # A failed automatic transition can lose a common playback
                # prefix that the button itself still identifies.
                if route is None or (route.uncertain and not route.plays):
                    route = vm.trace(button["commands"], title=0, initial=state, page=page["id"],
                                     button=button["id"], stop=top)
                # A switch of playback mode can pass through a short
                # transition card. Only skip it if the fully traced
                # program ends with that very same clip, STC and range.
                if (chapters and not route.uncertain and len(route.plays) == 2
                        and (card := chapters.get(route.names[0])) and len(card.timeline.items) == 1
                        and 0 < card.timeline.duration <= 2 * PTS_HZ
                        and (program := chapters.get(route.names[1])) and len(program.timeline.items) >= 2
                        and program.timeline.duration >= 30 * PTS_HZ
                        and all(p.item in (None, 0) and p.mark in (None, 0) for p in route.plays)
                        and source_ranges(program)[-1:] == source_ranges(card)):
                    route = replace(route, plays=route.plays[1:])
                following = ""
                names = route.names
                # A stale final title can be absent from a shortened volume.
                # Only the preceding, independently selectable run is usable.
                if (chapters and len(names) >= 5 and names[-2] not in chapters and names[-1] in chapters
                        and chapters[names[-1]].get_total_time() <= 30):
                    names = names[:-2] + names[-1:]
                if (not route.uncertain and len(names) > 1 and menu not in names
                        and all(name in chapters for name in names)):
                    # Play All can continue from the feature into a separate reel of extras.
                    if len(route.plays) == 2 and route.plays[1].item is None and route.plays[1].mark is None:
                        following = route.plays[1].playlist
                        button["following"] = following
                    # A song, feature or extra often returns via a brief copyright card.
                    durations = [chapters[name].get_total_time() for name in names]
                    if min(durations) >= 180 and min(durations) >= .9 * max(durations):
                        button["sequence"] = names
                    elif (len(durations) >= 4 and 0 < durations[-1] <= 30
                          and min(durations[:-1]) >= max(600, .85 * max(durations[:-1]))
                          and len(set(names)) == len(durations)
                          and all(p.item in (None, 0) and p.mark in (None, 0) for p in route.plays)):
                        exit_sequences.append((button, names[:-1], names[-1]))
                if route.plays and route.plays[0].playlist != menu:
                    play = route.plays[0]
                    name = play.playlist
                    button["destination"] = (name,)
                    chapter = chapters.get(name)
                    mark = _entry_index(chapter, play.mark)
                    if chapter and play.item is not None and 0 <= play.item < len(chapter.timeline.items):
                        start = chapter.timeline.items[play.item].start
                        if start in chapter.timeline.marks:
                            mark = chapter.timeline.marks.index(start)
                    if chapter and mark is not None and 0 <= mark < len(chapter.timeline.marks):
                        button["chapter"] = name, mark
                slots = set()
                saved_audio = set()
                assigned = {}
                audio_choices = set()
                subtitle_choices = set()
                audio_operands = set()
                for op, dst, src in struct.iter_unpack(">III", button["commands"]):
                    if op == 0x50400001:
                        assigned[dst] = src
                        if dst in audio_registers:
                            saved_audio.add((dst, src))
                    elif op == 0x50000001:
                        # Some menus copy a saved audio or subtitle choice
                        # back into a temporary register before SetStream.
                        assigned[dst] = assigned.get(src)
                    elif op >> 24 == 0x50:
                        assigned.pop(dst, None)
                    if op & 0xff00001f != 0x51000001:
                        continue
                    if dst & PSR:
                        slots.add(("A", PSR + 1))
                        audio = dst >> 16 & 4095
                        audio_choices.add(audio if op & 0x800000 else assigned.get(audio))
                        audio_operands.add(PSR + 1 if op & 0x800000 else audio)
                    if dst & 0xc000 == 0xc000:
                        slots.add(("PG", PSR + 2))
                        subtitle = dst & 4095
                        subtitle_choices.add(subtitle if op & 0x800000 else assigned.get(subtitle))
                # A button can set one stream and restore the other. The
                # fixed operand must agree with the simulated player state.
                if len(slots) > 1 and audio_choices == {None} and len(subtitle_choices) == 1:
                    pg = route.registers.get(PSR + 2)
                    if pg and pg & PSR and pg & 4095 in subtitle_choices:
                        slots = {("PG", PSR + 2)}
                elif len(slots) > 1 and len(audio_choices) == 1 and None not in audio_choices:
                    if route.registers.get(PSR + 1) in audio_choices:
                        slots = {("A", PSR + 1)}
                    elif len(audio_operands) == 1 and route.registers.get(key := audio_operands.pop()) in audio_choices:
                        slots = {("A", key)}
                if (len(saved_audio) == 1 and len(audio_registers) == 1 and not route.uncertain
                        and not route.plays and slots == {("PG", PSR + 2)}):
                    key, number = saved_audio.pop()
                    if 0 < number < 255 and route.registers.get(key) == number:
                        slots = {("A", key)}
                if len(slots) == 1 and not route.uncertain:
                    prefix, key = slots.pop()
                    value = route.registers.get(key)
                    if value and 0 < value & 4095 < 255:
                        button["slot"] = prefix + str(value & 4095)
                target = route.registers.get(PSR + 11)
                play = route.plays[0] if button.get("destination") else None
                if target == page["id"]:
                    focus = route.registers.get(PSR + 10)
                    if not route.plays and not route.uncertain and focus != button["id"]:
                        focused.setdefault(focus, (button, route.registers))
                    target = None
                if not route.uncertain:
                    if not route.plays and target is not None:
                        button["page_link"] = target
                    if play and len(route.names) == 1 and play.item in (None, 0) and play.mark in (None, 0):
                        button["whole_title"] = play.playlist
                        if play.audio:
                            button["play_audio"] = play.audio
                    # LinkPI can change the entire IG screen within one menu
                    # playlist. Keep the jump out of the feature and SP choices.
                    if (not play and "menu_item" in page and route.plays
                            and route.plays[0].item is not None and route.plays[0].item != page["menu_item"]):
                        play = route.plays[0]
                if play or target is not None or button.get("slot"):
                    actions.append(MenuAction(menu, page["id"], button["id"], play, button.get("slot", ""),
                                              target, page.get("menu_item"), following))
            for button in group["buttons"]:
                if button.get("chapter") and button["id"] in focused:
                    button["selector"] = focused[button["id"]]
    if chapters:
        for screens in streams.values():
            _subtitle_play_all(vm, screens, top, entry, menu, chapters)
    # A shared exit card is neither an episode nor a reason to discard
    # Play All. Require an independent jump through that exact card for
    # every program, even when the episode list spans several pages.
    for button, programs, exit_card in exit_sequences:
        linked = {a.play.playlist for a in actions if a.play and a.following == exit_card
                  and a.play.item in (None, 0) and a.play.mark in (None, 0)}
        if set(programs) <= linked:
            button["sequence"] = programs
            for page in pages:
                for group in page["bogs"]:
                    for choice in group["buttons"]:
                        if (choice.get("following") == exit_card and choice.get("destination")
                                and choice["destination"][0] in programs):
                            choice["program_exit"] = exit_card
    return tuple(actions)


def _dv_copy(base, choices, playlists, chapters):
    """Find an equivalent presentation with the authored Dolby Vision layer."""
    plain = playlists.get(base)
    if not plain or "DV" in plain.features or base not in chapters:
        return ""
    matches = []
    for name in choices:
        other = playlists.get(name)
        if not other or "DV" not in other.features or name not in chapters:
            continue
        # SubPath type 10 carries the enhancement layer. Different button masks
        # do not change playback, but edits, angles and other tracks must agree.
        if (plain.subpaths != tuple(path for path in other.subpaths if path[0] != 10)
                or chapters[base].timeline.marks != chapters[name].timeline.marks
                or len(plain.items) != len(other.items)):
            continue
        if (any(t.slot.startswith("DV") for item in other.items for t in item.tracks)
                and all(a == replace(b, mask=a.mask, tracks=tuple(t for t in b.tracks if not t.slot.startswith("DV")))
                        for a, b in zip(plain.items, other.items))):
            matches.append(name)
    return matches[0] if len(matches) == 1 else ""


def _language_reels(nav, info, playlists, chapters):
    """Recognize the localized notice reels of an HDMV language chooser before BD-J playback."""
    if not info.java or not nav.menu or not info.buttons:
        return ()
    names = {b.play.playlist for b in info.buttons if b.play}
    if len(names) < 3 or any(b.playlist != nav.menu or b.slot or not b.play
                             or b.play.item is not None or b.play.mark is not None for b in info.buttons):
        return ()
    # The entire menu must lead to the same sequence of silent cards in
    # separate clips. A language word alone could also name a real extra.
    seen = set()
    clocks = set()
    for name in names:
        program = playlists.get(name)
        if not program or name not in chapters or len(program.clips) != 1 or len(program.items) < 3:
            return ()
        items = program.items
        lengths = tuple(item.end - item.start for item in items)
        if (min(lengths) <= 0 or max(lengths) > 15 * 45000 or lengths[-1] >= 45000 / 2
                or any(item.angles or item.still or {t.slot for t in item.tracks} != {"V1"} for item in items)
                or any((a.stc, a.end) != (b.stc, b.start) for a, b in zip(items, items[1:]))):
            return ()
        timeline = chapters[name].timeline
        if tuple(timeline.marks) != tuple(item.start for item in timeline.items):
            return ()
        seen.add(items[0].clip)
        clocks.add(lengths)
    if len(seen) != len(names) or len(clocks) != 1:
        return ()
    languages = {code for t in nav.menu_titles if t.playlist in names and t.usable and not t.start
                 for code, pattern in menu_vocabulary().get("track_languages", {}).items()
                 if re.fullmatch(pattern, t.text.strip(), re.I)}
    return sorted(names) if len(languages) >= 3 and len(languages) * 2 > len(names) else ()


def _chapter_pages(name, chapter, buttons, count=None):
    """Match a complete partition of consecutive jumps, ignoring a persistent Play All button."""
    if count is None:
        count = len(chapter.timeline.marks)
    menus = {}
    for action in buttons:
        if action.play and action.play.playlist == name and not action.slot:
            mark = _entry_index(chapter, action.play.mark)
            if mark:
                pages = menus.setdefault((action.playlist, action.source_item), {})
                pages.setdefault(action.page, set()).add(mark)
                # Several menu items can reuse a page ID. Keep their jump
                # sets separate and require a complete ordered partition.
                if action.source_item is not None:
                    items = menus.setdefault((action.playlist, "items"), {})
                    items.setdefault((action.source_item, action.page), set()).add(mark)
    layouts = set()
    for pages in menus.values():
        if len(pages) < 2:
            continue
        rows = sorted(sorted(row) for row in pages.values())
        if [mark for row in rows for mark in row] == list(range(1, count)):
            layouts.add((0, *(row[0] for row in rows[1:]), count))
    return layouts.pop() if len(layouts) == 1 else ()


def _page_episodes(bounds, page, lengths):
    """Use repeated chapter keys on independent pages even when some labels are unfamiliar."""
    rows = [range(a, b) for a, b in zip(bounds, bounds[1:])]
    if not rows or min(map(len, rows)) < 4:
        return False
    spans = [sum(lengths[i] for i in row) for row in rows]
    if min(spans) < 600 * PTS_HZ or max(spans) > min(spans) * 1.15:
        return False
    # Titles on a background plane can be unreadable. A repeated pair
    # of credit slots and equal program clocks corroborate the page cuts.
    if (len(rows) >= 4 and len(set(map(len, rows))) == 1 and len(rows[0]) >= 5
            and max(spans) - min(spans) <= 2 * PTS_HZ
            and all(87 * PTS_HZ <= lengths[row[i]] <= 93 * PTS_HZ for row in rows for i in (1, -2))):
        return True
    if len(rows) >= 3:
        # A prologue, recap or epilogue may change the number of keys.
        # Require the same ordered set of at least four distinct chapter
        # labels on every page, even when other keys are inserted.
        keys = [[page[i + 1].text for i in row if page[i + 1].usable and chapter_label(page[i + 1].text)]
                for row in rows]
        common = set.intersection(*(set(row) for row in keys))
        if len(common) >= 4:
            order = [text for text in keys[0] if text in common]
            return len(order) == len(common) and all([t for t in row if t in common] == order for row in keys[1:])
    if max(spans) > min(spans) * 1.05:
        return False
    if len(rows) == 2:
        # Two pages need matching opening and closing clocks as well as
        # several recognized keys. A premiere can have an extra lead-in.
        a, b = rows
        if len(a) - len(b) not in (0, 1):
            return False
        a = a[-len(b):]
        if not all(87 * PTS_HZ <= lengths[row[i]] <= 93 * PTS_HZ for row in (a, b) for i in (0, -2)):
            return False
        return sum(page[i + 1].usable and page[j + 1].usable and page[i + 1].text == page[j + 1].text
                   and chapter_label(page[i + 1].text) for i, j in zip(a, b)) >= max(4, len(b) - 1)
    # A finale can drop some chapters. Require at least three identical
    # pages before accepting a shorter layout starting with the same key.
    labels = [tuple(page[i + 1].text for i in row) for row in rows]
    first = labels[0]
    if (len(set(first)) != len(first) or not all(first)
            or sum(page[i + 1].usable and chapter_label(first[i]) for i in rows[0]) < 2):
        return False
    return (all(row == first for row in labels[1:-1])
            and (labels[-1] == first or len(rows) >= 4 and len(labels[-1]) < len(first)
                 and labels[-1][0] == first[0]))


def _joined_episodes(name, chapter, page, titles):
    """Match complete printed indexes, keeping double-length entries intact."""
    spans = _episode_items(chapter.timeline)
    if len(spans) < 3 or len(page) != len(spans):
        return
    known = {t.start: t for t in titles if t.playlist == name and t.start}
    if len(known) >= len(spans) or not known.keys() <= {a + 1 for a, _ in spans}:
        return
    additions = []
    lengths = []
    expected = None
    joined = False
    for first, after in spans:
        caption = page.get(first + 1)
        if not caption or not caption.preview or not caption.can_name(90):
            return
        text = caption.text.strip()
        border = re.match(r"[^\w#]+", text)
        decoration = border[0] if border else ""
        text = text[len(decoration):]
        pair = re.search(r"([0-9]{1,4})[·・/–-]([0-9]{1,4})", text)
        single = text[:pair.end(1)] + text[pair.end():] if pair else text
        if not (parsed := numbered_caption(single)):
            return
        number, label, title = parsed
        if not number or expected is not None and number != expected:
            return
        if pair:
            if pair.end(1) > len(label) or int(pair[1]) != number or int(pair[2]) != number + 1:
                return
            label = text[:len(label) + pair.end() - pair.end(1)]
            joined = True
        title = title.removeprefix(decoration).strip()
        if not title:
            return
        count = 2 if pair else 1
        expected = number + count
        left, right = chapter.timeline.chapter_range(first + 1, after + 1)
        lengths.append((right - left) / count)
        old = known.get(first + 1)
        if old:
            if old.episode != number or old.end != after + 1:
                return
        else:
            additions.append(replace(caption, text=title, episode=number, episode_label=label, end=after + 1))
    # One weaker caption can inherit its verified position, but retains
    # its own confidence for filename selection.
    if ((joined or not known) and sum(not t.usable for t in additions) <= 1
            and max(lengths) <= min(lengths) * 1.15):
        yield from additions


def _short_item_index(name, chapter, page, buttons):
    """Match short, uneven episodes by their selectors and repeated opening and closing clocks."""
    timeline = chapter.timeline
    marks = timeline.marks
    items = [p for p in timeline.items if p.end - p.start >= 180 * PTS_HZ]
    if (len(items) < 5 or items != list(timeline.items[:len(items)]) or items[0].start
            or timeline.duration - items[-1].end > 30 * PTS_HZ
            or max(p.end - p.start for p in items) >= 600 * PTS_HZ
            or len({p.stem for p in items}) != len(items)):
        return
    starts = [bisect_left(marks, p.start) for p in items]
    if (starts[-1] >= len(marks) or sorted(page) != [a + 1 for a in starts]
            or any(marks[a] != p.start for a, p in zip(starts, items))):
        return
    targets = {_entry_index(chapter, a.play.mark) for a in buttons if a.play and not a.slot
               and a.play.playlist == name and a.play.mark is not None}
    if targets != set(starts):
        return
    ends = [*starts[1:], bisect_left(marks, items[-1].end)]
    sizes = {b - a for a, b in zip(starts, ends)}
    if len(sizes) != 1 or min(sizes) < 4:
        return
    openings = {marks[a + 1] - marks[a] for a in starts}
    closings = [p.end - marks[b - 1] for p, b in zip(items, ends)]
    if (len(openings) != 1 or not 10 * PTS_HZ <= min(openings) <= 90 * PTS_HZ
            or not 5 * PTS_HZ <= min(closings) <= max(closings) <= 90 * PTS_HZ
            or max(closings) - min(closings) > PTS_HZ):
        return
    # Stylized captions can confirm the numbering without being usable
    # as filenames. Never reconstruct unreadable ordinals or titles.
    counters = [(i, parsed[0]) for i, a in enumerate(starts) if (parsed := numbered_caption(page[a + 1].text))]
    if len(counters) * 3 >= 2 * len(items) and len({n - i for i, n in counters}) == 1:
        for a, b in zip(starts, ends):
            yield MenuTitle(name, "", a + 1, b + 1, usable=False, indexed=True)


def _timed_panels(name, chapters, page, buttons):
    """Match the complete set of menu pages against independently timed cuts."""
    chapter = chapters[name]
    clock = chapter.timeline
    marks = clock.marks
    if not marks or marks[0] or len(page) < len(marks) - 2:
        return ()
    # A continuous encode can end each half with a short, unlisted
    # separator. Verify both omissions in the actual chapter jumps.
    if len(clock.items) == 1 and len(page) == len(marks) - 2 and len(marks) not in page:
        skipped = [i for i in range(len(marks)) if i + 1 not in page]
        if len(skipped) == 2:
            cut = skipped[0] + 1
            lengths = [b - a for a, b in zip(marks, (*marks[1:], clock.duration))]
            difference = 2 * marks[cut] - clock.duration
            # A finale can drop the preview following the first ending.
            preview = (cut >= 6 and 10 * PTS_HZ <= lengths[cut - 2] <= 30 * PTS_HZ
                       and 87 * PTS_HZ <= lengths[cut - 3] <= 93 * PTS_HZ
                       and abs(difference - lengths[cut - 2]) <= 2 * PTS_HZ)
            if (min(cut, len(marks) - cut) >= 5 and 600 * PTS_HZ <= marks[cut] <= 3600 * PTS_HZ
                    and (abs(difference) <= 2 * PTS_HZ or preview)
                    and 0 < min(lengths[i] for i in skipped) and max(lengths[i] for i in skipped) <= 10 * PTS_HZ
                    and abs(lengths[skipped[0]] - lengths[-1]) <= PTS_HZ
                    and all(any(87 * PTS_HZ <= d <= 93 * PTS_HZ for d in row)
                            for row in (lengths[:cut - 1], lengths[cut:-1]))):
                pages = {}
                for action in buttons:
                    if action.play and action.play.playlist == name and not action.slot and action.play.mark is not None:
                        jump = _entry_index(chapter, action.play.mark)
                        if jump is not None:
                            pages.setdefault((action.playlist, action.source_item, action.page), set()).add(jump + 1)
                if set(page) in pages.values():
                    return 0, cut, len(marks)
    # A missing picture does not invalidate a traced jump. A sparse
    # panel still needs its first key and all but one of its previews.
    bounds = _chapter_pages(name, chapter, buttons)
    complete = bounds and all(a + 1 in page and sum(i + 1 not in page for i in range(a, b)) <= 1
                              for a, b in zip(bounds, bounds[1:]))
    if not complete:
        if len(page) != len(marks) - 1 or sorted(page) != list(range(1, len(marks))):
            return ()
        bounds = _chapter_pages(name, chapter, buttons, len(page))
    if not bounds or min(b - a for a, b in zip(bounds, bounds[1:])) < 4:
        return ()
    # Two chapter pages may cover a continuous encode. Verify the
    # closing credits and short preview, allowing the last preview to
    # disappear only if it accounts for the difference between halves.
    if complete and len(clock.items) == 1 and len(bounds) == 3:
        cut = bounds[1]
        lengths = [b - a for a, b in zip(marks, (*marks[1:], clock.duration))]
        trailer = lengths[cut - 1]
        difference = 2 * marks[cut] - clock.duration
        if (600 * PTS_HZ <= marks[cut] <= 3600 * PTS_HZ and 10 * PTS_HZ <= trailer <= 30 * PTS_HZ
                and 87 * PTS_HZ <= lengths[cut - 2] <= 93 * PTS_HZ
                and 87 * PTS_HZ <= lengths[cut] <= 93 * PTS_HZ
                and (abs(difference) <= 2 * PTS_HZ and abs(lengths[-1] - trailer) <= PTS_HZ
                     and any(87 * PTS_HZ <= d <= 93 * PTS_HZ for d in lengths[cut + 1:-1])
                     or abs(difference - trailer) <= 2 * PTS_HZ and 87 * PTS_HZ <= lengths[-1] <= 93 * PTS_HZ)):
            return bounds
    spans = _episode_items(clock, postroll=60, panel_starts=bounds[:-1])
    lengths = [b - a for a, b in zip(marks, marks[1:])]
    # One page per long item, including short transitions or an
    # unmarked postroll. A shifted jump must also pass _episode_items.
    if len(spans) >= 2 and tuple(a for a, _ in spans) == bounds[:-1]:
        items = [p.end - p.start for p in clock.items if p.end - p.start >= 600 * PTS_HZ]
        if (complete and max(items) - min(items) <= 3 * PTS_HZ
                and all(b == end for (_, b), end in zip(spans, bounds[1:]))):
            return bounds
        if not complete and len(page) == len(scene_starts(chapter)) and len(spans) >= 3:
            # A separate short preview may be the final key of a panel.
            times = [marks[b] - marks[a] for a, b in zip(bounds, bounds[1:])]
            if (_page_episodes(bounds, page, lengths)
                    or len(spans) >= 4 and max(times) <= 1.15 * min(times)
                    and all(any(87 * PTS_HZ <= d <= 93 * PTS_HZ for d in lengths[a:b])
                            for a, b in zip(bounds, bounds[1:]))):
                return bounds
    # Two panels can share a continuous stream before a marked exit
    # clip. Require two equal clocks and either both pairs of credits
    # or an independent playlist matching the complete second panel.
    if (len(bounds) != 3 or len(clock.items) != 2 or bounds[-1] != len(marks) - 1
            or clock.items[1].start != marks[-1] or clock.duration - marks[-1] > 30 * PTS_HZ
            or not 600 * PTS_HZ <= marks[bounds[1]] <= 3600 * PTS_HZ
            or abs(2 * marks[bounds[1]] - marks[-1]) > 2 * PTS_HZ):
        return ()
    if all(87 * PTS_HZ <= lengths[b - 1] <= 93 * PTS_HZ and any(
            87 * PTS_HZ <= d <= 93 * PTS_HZ for d in lengths[a:a + 2]) for a, b in zip(bounds, bounds[1:])):
        return bounds
    cut = bounds[1]
    source = tuple(point for _, point in _source_marks(chapter))[cut:bounds[-1]]
    if len(source) != bounds[-1] - cut:
        return ()
    for other in chapters.values():
        if len(other.timeline.items) != 1 or len(other.timeline.marks) != len(source):
            continue
        points = tuple(point for _, point in _source_marks(other))
        if (points and points[1:] == source[1:] and points[0][0] == source[0][0]
                and 0 <= source[0][1] - points[0][1] <= 2 * PTS_HZ
                and source_ranges(other)[0][2] == source_ranges(chapter)[0][2]):
            return bounds
    return ()


def _numbered_shorts(name, chapter, page, buttons):
    """Match one printed short per chapter, allowing an unlisted stop frame."""
    timeline = chapter.timeline
    marks = timeline.marks
    count = len(page)
    if (count < 8 or len(timeline.items) != 1 or len(marks) not in (count, count + 1)
            or marks[0] or sorted(page) != list(range(1, count + 1))
            or not all(t.usable and t.preview for t in page.values())
            or not _chapter_pages(name, chapter, buttons, count)):
        return
    end = marks[count] if count < len(marks) else timeline.duration
    lengths = [b - a for a, b in zip(marks, [*marks[1:count], end])]
    if (timeline.duration - end > 2 * PTS_HZ + PTS_HZ // 24
            or not 120 * PTS_HZ <= min(lengths) < 600 * PTS_HZ or max(lengths) > min(lengths) * 1.03):
        return
    parts = [numbered_caption(page[i].text) for i in sorted(page)]
    if not any(parts):
        # A plain ordinal is ambiguous on a single scene. Require the same
        # notation on every tile. Ruby can precede the number in OCR order.
        for i in sorted(page):
            match = re.fullmatch(r"(?:[\u3041-\u3096]+\s+)?((\d{1,4})[.\uff0e])\s*(\D.*)", page[i].text.strip())
            if not match:
                return
            parts[i - 1] = int(match[2]), match[1], match[3]
    if (all(p and p[0] and p[2] for p in parts) and len({p[2] for p in parts}) == count
            and all(b[0] == a[0] + 1 for a, b in zip(parts, parts[1:]))):
        for i, (number, label, title) in enumerate(parts, 1):
            yield replace(page[i], text=title, episode=number, episode_label=label, end=i + 1)


def _chapter_cycles(captions, chapters, titles, buttons):
    """Match complete repeated chapter menus to independently timed episode joins."""
    known = {t.playlist for t in titles if t.start and (t.indexed or t.episode or t.episode_label)}
    unnamed = {t.playlist for t in titles if t.start and t.heading}
    pages = {}
    for t in captions:
        if t.playlist not in known and t.playlist in chapters:
            pages.setdefault(t.playlist, {})[t.start] = t
    for name, page in pages.items():
        if len(page) < 5 or not (timeline := getattr(chapters[name], "timeline", None)):
            continue
        marks = timeline.marks
        if name in unnamed:
            # One long item can contain several chapter panels. A fragment
            # above a key must not hide a full series of distinct credit cycles.
            bounds = _chapter_pages(name, chapters[name], buttons)
            lengths = [b - a for a, b in zip(marks, (*marks[1:], timeline.duration))]
            if (len(bounds) >= 5 and set(page) == set(range(1, len(marks) + 1))
                    and any(t.playlist == name and t.start and any(t.start <= cut < t.end - 1 for cut in bounds)
                            for t in titles)
                    and all(not t.start or t.playlist != name or t.start - 1 in bounds and t.end - 1 in bounds
                            for t in titles)
                    and all(b - a >= 5 and all(87 * PTS_HZ <= lengths[i] <= 93 * PTS_HZ for i in (a + 1, b - 2))
                            for a, b in zip(bounds, bounds[1:]))
                    and _page_episodes(bounds, page, lengths)):
                for a, b in zip(bounds, bounds[1:]):
                    yield MenuTitle(name, "", a + 1, b + 1, usable=False, indexed=True)
            continue
        if bounds := _timed_panels(name, chapters, page, buttons):
            for a, b in zip(bounds, bounds[1:]):
                yield MenuTitle(name, "", a + 1, b + 1, usable=False, indexed=True)
            continue
        if shorts := tuple(_numbered_shorts(name, chapters[name], page, buttons)):
            yield from shorts
            continue
        if len(page) < len(marks):
            yield from _short_item_index(name, chapters[name], page, buttons)
            # One episode can change streams at the commercial break.
            # Both chapter panels must cover every scene except the stop.
            if (len(timeline.items) == 3 and len(page) >= 8 and len(page) % 2 == 0
                    and len(page) == len(marks) - 1 == len(scene_starts(chapters[name]))
                    and sorted(page) == list(range(1, len(marks))) and not marks[0]):
                middle = len(page) // 2
                cut = marks[middle]
                lengths = [p.end - p.start for p in timeline.items]
                if (cut in {p.start for p in timeline.items} and min(lengths) >= 600 * PTS_HZ
                        and abs(2 * cut - timeline.duration) <= .02 * cut
                        and max(lengths) >= 1.8 * min(lengths)
                        and _chapter_pages(name, chapters[name], buttons, len(page)) == (0, middle, len(page))):
                    yield MenuTitle(name, "", 1, middle + 1, usable=False, indexed=True)
                    yield MenuTitle(name, "", middle + 1, len(marks) + 1, usable=False, indexed=True)
            continue
        if len(page) < 8 or not marks or marks[0] or sorted(page) != list(range(1, len(marks) + 1)):
            continue
        lengths = [b - a for a, b in zip(marks, (*marks[1:], timeline.duration))]
        bounds = _chapter_pages(name, chapters[name], buttons)
        if _page_episodes(bounds, page, lengths):
            for start, end in zip(bounds, bounds[1:]):
                yield MenuTitle(name, "", start + 1, end + 1, usable=False, indexed=True)
            continue
        labels = [page[i].text for i in sorted(page)]
        if not all(t.usable and chapter_label(t.text) for t in page.values()):
            continue
        # A film can have similar chapter labels in several acts.
        # Require independent confirmation of every restart.
        stride = len(set(labels))
        if stride < 4 or len(labels) % stride or len(labels) < 2 * stride:
            continue
        if len(set(labels[:stride])) != stride or labels[stride:] != labels[:-stride]:
            continue
        spans = [sum(lengths[i:i + stride]) for i in range(0, len(lengths), stride)]
        if min(spans) < 600 * PTS_HZ or max(spans) > min(spans) * 1.05:
            continue
        if len(timeline.items) == 1:
            if len(marks) < 3 * stride or bounds != tuple(range(0, len(marks) + 1, stride)):
                continue
        else:
            joins = {p.start for p in timeline.items}
            credits = [i for i in range(stride) if all(87 * PTS_HZ <= v <= 93 * PTS_HZ
                                                       for v in lengths[i::stride])]
            if (not joins.issuperset(marks[::stride]) or len(credits) != 2
                    or credits[0] > 1 or credits[1] < stride - 2):
                continue
        for start in range(1, len(marks) + 1, stride):
            yield MenuTitle(name, "", start, start + stride, usable=False, indexed=True)


def _slide_show(playlist, chapter, properties):
    """Verify one picture per PlayItem, allowing a final stop frame."""
    items = playlist.items
    manual = all(i.still == 2 for i in items[:-1])
    if (len(items) < (5 if manual else 10)
            or not all((clip := properties.get(stem)) and clip.application in (2, 3) for stem in playlist.clips)
            or any(a.clip == b.clip and a.end != b.start for a, b in zip(items, items[1:]))):
        return False
    # Some manual galleries start on a longer cover and play sound
    # independently of the picture using an audio-only subpath.
    for i, item in enumerate(items):
        if not 0 < item.end - item.start <= (31 if manual and not i else 15) * 45000:
            return False
        if not item.tracks or item.tracks[0].slot != "V1":
            return False
        for track in item.tracks[1:]:
            if (not manual or not track.slot.startswith("A") or track.subpath is None
                    or not 0 <= track.subpath < len(playlist.subpaths) or playlist.subpaths[track.subpath][0] != 2):
                return False
    timeline = chapter.timeline
    starts = [p.start for p in timeline.items]
    marks = list(timeline.marks)
    if manual and len(marks) == len(starts) + 1 and 0 < marks[1] <= min(2 * PTS_HZ, starts[1] // 2):
        # A second cue inside the held cover is not a new picture.
        del marks[1]
    return starts == marks or starts[:-1] == marks and timeline.duration - starts[-1] <= PTS_HZ


def _merge_metadata(nav, info, chapters, playlists):
    """Require a single title-to-playlist binding before using metadata for names or selection."""
    available = set(playlists) | set(chapters)
    labels = dict(nav.menu_labels)
    features = set()
    menus = set()
    aliases = {}
    published = set()
    for entry in info.titles:
        if entry.number > 0 and entry.label and len(entry.route.names) == 1:
            name = entry.route.names[0]
            if name in available:
                aliases.setdefault(name, set()).add(entry.label)
    for resource in info.resources:
        if not resource.reason:
            if resource.role == "Top menu":
                menus.add(resource.name)
            elif resource.caption is not None:
                if resource.role == "Main feature":
                    features.add(resource.name)
                elif resource.role and resource.role != "Image gallery":
                    # A BD-J gallery can draw every picture over a black M2TS.
                    # Only the existing still check can establish exportable images.
                    labels.setdefault(resource.name, resource.role)
                if resource.caption:
                    published.add(resource.name)
                    aliases.setdefault(resource.name, set()).add(resource.caption)
            else:
                aliases.setdefault(resource.name, set()).add(resource.text)
    # A single notice can have a terminal stop one frame before OUT.
    # Require two scene starts before protecting a slide show as a gallery.
    for name, playlist in playlists.items():
        if len(playlist.items) == 1 and playlist.chapters >= 2:
            clip = info.clip_properties.get(playlist.items[0].clip)
            if (clip and clip.application in (2, 3)
                    and (name not in chapters or len(scene_starts(chapters[name])) >= 2)):
                labels.setdefault(name, "Image gallery")
        elif name in chapters and _slide_show(playlist, chapters[name], info.clip_properties):
            labels.setdefault(name, "Image gallery")
    # Keep broken jumps in the navigation diagnostics, but do not
    # publish their captions as playable programs.
    missing = {issue.playlist for issue in info.validation if issue.message == "Missing playlist"}
    titles = [t for t in nav.menu_titles if t.playlist not in missing]
    # An unlabeled whole-program button may contribute only an image.
    # Keep it when the disc supplies one unambiguous title for that path.
    known = {t.playlist for t in titles if t.start or t.heading or t.indexed}
    for name, values in aliases.items():
        if len(values) != 1:
            continue
        text = next(iter(values))
        role = label_role(text)
        if role == "Main feature":
            features.add(name)
        elif role == "Top menu":
            menus.add(name)
        elif role:
            labels.setdefault(name, role)
        # Internal production IDs can be inspected but make poor filenames.
        if (name not in known and name != nav.menu and role not in ("Main feature", "Top menu")
                and (name in published or not re.fullmatch(r"[A-Z_0-9.-]+", text)) and not text.startswith(("_", "MT_"))
                and (name in published or role or (name in playlists and playlists[name].duration >= 30 * PTS_HZ
                              and (" " in text or not text.isascii())))):
            images = {t.preview for t in titles if t.playlist == name and t.preview}
            if len(images) <= 1:
                titles = [t for t in titles if t.playlist != name]
                titles.append(MenuTitle(name, text, preview=next(iter(images), "")))
    names = {(t.playlist, t.start): t for t in nav.chapter_titles}
    preferred = info.preferences.menu
    tables = {}
    for key, lang, texts in info.catalog.chapters:
        if key in chapters:
            tables.setdefault(key, []).append((lang, texts))
    for key, choices in tables.items():
        # Prefer a complete translation. An omitted terminal stop is harmless.
        # libbluray uses the original chapter index even with a short META/TN.
        marks = list(chapters[key].visible_marks())
        required = marks[-1][0] if marks else 0
        timeline = getattr(chapters[key], "timeline", None)
        if marks and timeline and timeline.duration - marks[-1][1] <= 2 * PTS_HZ:
            required -= 1
        _, texts = min(choices, key=lambda t: (len(t[1]) < required, t[0] != preferred, t[0] != "eng"))
        for number, _, _ in marks:
            if number > len(texts):
                continue
            text = texts[number - 1]
            if text:
                previous = names.get((key, number))
                if previous is None or previous.confidence_percent is not None or not previous.text:
                    names[key, number] = MenuTitle(key, text, number, number + 1,
                                                   preview=previous.preview if previous else "")

    def project_title(name, caption, start=0, end=0):
        # Literal menu text has no OCR confidence. A title using a bitmap
        # glyph inherits the confidence of its weakest recognized word.
        return MenuTitle(name, caption.text, start, end, usable=caption.accepted(92),
                         preview=caption.preview, confidence_percent=caption.confidence)

    for (name, number), caption in info.project.scene_titles.items():
        key = name, number
        prior = names.get(key)
        if prior is None or not prior.text:
            names[key] = project_title(name, caption, number, number + 1)
    for name, images in info.project.scenes.items():
        for number, image in images.items():
            key = name, number
            prior = names.get(key)
            if not prior or not prior.preview:
                names[key] = replace(prior, preview=image) if prior else MenuTitle(
                    name, "", number, number + 1, usable=False, preview=image)
    feature = nav.feature or (features.pop() if len(features) == 1 else "")
    # A project can label the unchaptered master as the feature. Use only
    # verified feature presentations of that same cut, not trivia chapters.
    if (not nav.feature and "Alternate feature version" in labels.values()
            and feature in playlists and feature in chapters
            and len(scene_starts(chapters[feature])) <= 1):
        windows = source_ranges(chapters[feature])
        editions = [n for n, role in labels.items() if role == "Alternate feature version"
                    and n in playlists and n in chapters and len(scene_starts(chapters[n])) > 1]
        choices = [n for n in editions if source_ranges(chapters[n]) == windows]
        if len({scene_starts(chapters[n]) for n in choices}) > 1:
            # Distinguish the chapter menu from trivia cues on the same video.
            # Keep the original stream table and require a complete picture index.
            master = playlists[feature]
            choices = [n for n in choices if playlists[n].items == master.items
                       and playlists[n].subpaths == master.subpaths
                       and len(info.project.scenes.get(n, ())) == len(scene_starts(chapters[n]))]
        if choices and len({scene_starts(chapters[n]) for n in choices}) == 1:
            labels[feature] = "Alternate feature version"
            feature = min(choices, key=lambda n: ("DV" not in playlists[n].features, n))
            labels.pop(feature, None)
        elif (chapters[feature].timeline.duration <= 90 * PTS_HZ
              and not any(t.slot.startswith("A") for item in playlists[feature].items for t in item.tracks)
              and any(chapters[n].timeline.duration >= 600 * PTS_HZ for n in editions)):
            # A short silent placeholder cannot identify the preferred cut.
            feature = ""
    alternatives = {name for name, tag in info.project.branches if tag and tag != "Narrative"}
    if enhanced := _dv_copy(feature, alternatives, playlists, chapters):
        labels[feature] = "Alternate feature version"
        labels.pop(enhanced, None)
        feature = enhanced
    menu, basis = nav.menu, nav.menu_basis
    if not menu and len(menus) == 2 and feature in playlists:
        # Bind the menu matching the selected presentation, leaving the other
        # accessible as menu material rather than an independent program.
        for name in menus:
            if enhanced := _dv_copy(name, menus - {name}, playlists, chapters):
                other = name if "DV" in playlists[feature].features else enhanced
                labels[other] = "Interactive menu"
                menus = menus - {other}
                break
    if not menu and len(menus) == 1 and feature not in menus:
        menu = next(iter(menus))
        basis = "Menu identified by disc metadata"
    if not menu and not menus and len(info.titles) > 1 and isinstance(info.titles[1].target, str) and info.java:
        # A static BD-J menu can hold one picture while a separate
        # audio subpath loops. Exclude multi-page slide shows.
        held = [name for name, p in playlists.items() if name != feature and name not in labels
                and name in chapters and len(scene_starts(chapters[name])) == 1
                and len(p.clips) == 1 and p.duration >= 600 * 45000 and all(i.still == 2 for i in p.items)
                and any(kind == 2 for kind, _ in p.subpaths)]
        # Localized menu audio can share the same held canvas.
        if held and len({tuple(source_ranges(chapters[n])) for n in held}) == 1:
            for name in held:
                labels[name] = "Interactive menu"
        choices = [name for name, p in playlists.items() if name not in (feature, nav.audio_description)
                   and name not in labels and menu_background(p)]
        if len(choices) == 1:
            menu = choices[0]
            basis = "Only one repeated video background with a soundtrack was found for the BD-J menu."
            labels[menu] = "Likely top menu"
    for name in _language_reels(nav, info, playlists, chapters):
        labels.setdefault(name, "Playback notice")
    # A chain of distributor cards may exceed the usual one-minute
    # startup limit. Require the exact First Play route, a separate menu,
    # no independent buttons and no scene marks inside any of its clips.
    if menu and len(nav.first_play) == 1 and info.titles and info.buttons:
        name, = nav.first_play
        route = info.titles[0].route
        if (name in chapters and name not in (menu, feature) and not route.uncertain and route.names == (name,)
                and not any(b.play and b.play.playlist == name for b in info.buttons)
                and not any(t.playlist == name and t.heading for t in nav.menu_titles)):
            clock = chapters[name].timeline
            if (60 * PTS_HZ < clock.duration <= 120 * PTS_HZ and len(clock.items) >= 2
                    and clock.items[0].end <= 30 * PTS_HZ
                    and set(scene_starts(chapters[name])) <= {p.start for p in clock.items}):
                labels.setdefault(name, "First play")
    first = nav.first_play or tuple(name for name, role in labels.items() if role == "First play")
    if not first and info.titles and len(info.titles[0].route.names) == 1:
        start = info.titles[0].route.names[0]
        if start not in (menu, feature) and start in playlists and playlists[start].duration <= 90 * PTS_HZ:
            first = (start,)
    sequences = nav.sequences
    season = menu_vocabulary().get("season_label")
    # The final volume of a season may contain only one episode and
    # a longer documentary. A verified BD-J feature binding can identify
    # the episode even when the project has no separate title string.
    if (season and not sequences and not info.project.episodes and not info.project.movies
            and feature in chapters and any(re.search(season, label.name, re.I) for label in info.catalog.labels)):
        caption = info.project.playlist_titles.get(feature)
        if (caption and caption.accepted(92) or info.java and len(scene_starts(chapters[feature])) >= 3
                and any(r.name == feature and r.role == "Main feature" and not r.reason for r in info.resources)):
            info = replace(info, project=replace(info.project, episodes=(feature,)))
    if info.project.episodes and not sequences:
        # Numbered features alone may describe a collection of movies.
        if (any(name in info.project.playlist_titles for name in info.project.episodes)
                or season and any(re.search(season, label.name, re.I) for label in info.catalog.labels)
                or any("episode" in r.text.casefold() for r in info.resources if not r.reason)):
            sequences = (info.project.episodes,)
    if info.project.episodes and info.project.episodes in sequences:
        # The default feature may be a separate copy of the first episode
        # without the chapter table and title attached to its menu button.
        first_episode = info.project.episodes[0]
        if (feature not in info.project.episodes and feature in chapters and first_episode in chapters
                and source_ranges(chapters[feature]) == source_ranges(chapters[first_episode])):
            feature = first_episode
    for name, caption in info.project.playlist_titles.items():
        if name not in known:
            title = project_title(name, caption)
            if info.project.episodes in sequences and name in info.project.printed_episodes:
                title = replace(title, episode=info.project.printed_episodes[name])
            titles.append(title)
    if not nav.episode_index and not nav.variant and not info.project.movies:
        for group in nav.groups:
            if len(group) == 1 and group[0] in chapters and not any(
                    t.playlist == group[0] and t.start for t in titles):
                titles.extend(_paged_episode_ranges(group[0], chapters[group[0]], nav.groups, chapters))
        panels = {}
        for (name, position), caption in names.items():
            if name in chapters and caption.text and caption.preview:
                panels.setdefault(name, {})[position] = caption
        for name, page in panels.items():
            if len(page) >= 3 and getattr(chapters[name], "timeline", None):
                titles.extend(_joined_episodes(name, chapters[name], page, titles))
        cycles = list(_chapter_cycles(names.values(), chapters, titles, info.buttons))
        if cycles:
            # Drop partial, untitled item placeholders superseded by a complete index.
            indexed = {t.playlist for t in cycles}
            # A separately linked extras page can outweigh the whole
            # collection. Confirm a direct top-menu jump to its first short.
            if (len(indexed) == 1 and not feature and not sequences and all(t.episode for t in cycles)
                    and any(a.playlist == menu and not a.slot and a.play and a.play.playlist in indexed
                            and a.play.mark == 0 for a in info.buttons)):
                nav = replace(nav, episode_index=cycles[0].playlist)
            titles = [t for t in titles if not t.start or t.playlist not in indexed] + cycles
    buttons = tuple((name, slot, label) for (name, slot), label in info.project.tracks.items())
    buttons += tuple(("", slot, label) for slot, label in info.project.global_tracks.items())
    return replace(nav, menu=menu, feature=feature, first_play=first, info=info, menu_basis=basis, sequences=sequences,
                   track_buttons=nav.track_buttons + buttons, menu_labels=tuple(labels.items()),
                   menu_titles=tuple(titles), chapter_titles=tuple(names.values()))


def read_navigation(bdmv: Path, check_canceled=None, *, ocr=None, playlists=None, chapters=None,
                    preferences=PlayerPreferences(), inventory=None) -> Navigation:
    """Parse both title types, even on discs with a BD-J top menu and HDMV playback."""
    playlists = playlists or {}
    chapters = chapters or {}
    info, first, titles, objects, vm = inspect_disc(bdmv, playlists, chapters, preferences, check_canceled,
                                                     inventory=inventory, ocr=ocr)
    nav = Navigation()
    if isinstance(titles[0], int) and titles[0] < len(objects):
        nav = _read_hdmv(bdmv, check_canceled, ocr, playlists, chapters, first, titles, objects, vm, info)
        if nav.info.buttons or nav.menu_basis:
            info = nav.info
    if any(isinstance(target, str) for target in (first, *titles)):
        try:
            java = _bdj_feature(bdmv, check_canceled, info, playlists)
            available = set(chapters) | set(playlists)
            nav = replace(nav, feature=nav.feature or (java.feature if not available or java.feature in available else ""),
                          picture_languages=tuple((k, lang) for k, lang in java.picture_languages
                                                  if not available or k in available),
                          audio_description=java.audio_description if not available or java.audio_description in available else "",
                          description_slot=java.description_slot)
        except CONTROL_ERRORS:
            pass
    if chapters and playlists:
        backups = list(info.backups)
        validation = navigation_checks(bdmv, info, playlists, chapters, check_canceled,
                                       inventory=inventory, backups=backups)
        info = replace(info, validation=tuple(dict.fromkeys(validation)), backups=tuple(backups))
    if (scan := current_scan.get()) and scan.navigation_files:
        info = replace(info, menu_files=info.menu_files | scan.navigation_files)
    return _merge_metadata(nav, info, chapters, playlists)


def _read_hdmv(bdmv, check_canceled, ocr, playlists, chapters, first, titles, objects, vm, info):
    try:
        top = titles[0]
        entry = info.titles[1].route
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
        basis = ""
        branches = {}
        random_menus = ()
        missing = set(info.missing)
        top_playlists = follow(routes[top], {top})
        if len(top_playlists) == 1:
            menu = top_playlists[0]
        else:
            menu, branches = _branch_menus(bdmv, objects[top], playlists or {}, check_canceled, titles, objects, info)
            if len(entry.names) == 1 and entry.names[0] in branches and (
                    not menu or any(vars(info.preferences).values())):
                menu = entry.names[0]
            # A reduced copy can omit the video containing the always-on IG.
            # Keep the resolved Top Menu jump when it leads to a looping menu.
            if not menu and not entry.uncertain and len(entry.names) == 1:
                target = playlists.get(entry.names[0])
                if target and "Repeated clips" in target.features and any(
                        t.slot.startswith("IG") and item.clip in t.sources and item.clip + ".m2ts" in missing
                        for item in target.items for t in item.tracks):
                    menu = target.name
            if not menu and isinstance(first, int) and first != top:
                # A title can initialize GPRs *after* the first splash has finished.
                # Stop as soon as it enters Top Menu, then resolve that entry only.
                boot = vm.trace(first, title=65535, reset=True, stop=top)
                if not boot.uncertain and boot.registers.get(PSR + 4) == 0:
                    reached = vm.trace(top, title=0, initial=boot.registers, first=True)
                    if (not reached.plays and reached.alternatives and PSR + 36 not in boot.registers
                            and all(p.playlist in branches for p in reached.alternatives)
                            and any(PSR + 36 in cmd[4:] for cmd in vm.objects[top])):
                        # Before the first menu there is no title to resume.
                        # PSR36 (backup PSR4) starts at 0xffff. Keep the
                        # general route ambiguous for later menu calls.
                        cold = vm.trace(top, title=0, initial=boot.registers | {PSR + 36: 0xffff}, first=True)
                        if not cold.uncertain and len(cold.plays) == 1 and cold.plays[0] in reached.alternatives:
                            reached = cold
                    if len(reached.names) == 1 and reached.names[0] in branches:
                        menu = reached.names[0]
                        entry = reached
                        basis = "Top menu reached after first playback"
                        top_entry = replace(info.titles[1], route=entry)
                        info = replace(info, titles=(info.titles[0], top_entry, *info.titles[2:]))
                if (not branches and not boot.uncertain and boot.names and boot.names[-1] in playlists
                        and not any(t.slot.startswith("IG") for p in playlists.values() for x in p.items for t in x.tracks)):
                    feature = boot.names[-1]
                    if playlists[feature].duration > 60 * 45000 and all(
                            p.duration <= 60 * 45000 for k, p in playlists.items() if k != feature):
                        return Navigation(first_play=boot.names[:-1], feature=feature, program="direct")
            if not menu:
                random_menus = _random_menu_targets(objects[top], branches, entry.alternatives)
                if not random_menus:
                    return Navigation(first_play=startup, menu_labels=tuple((k, "Interactive menu") for k in branches))
                # Use a representative only to parse buttons. No single choice is the default.
                menu = random_menus[0]
        region_card = ""
        if not startup and not random_menus and playlists and first != top:
            startup, region_card = _regional_startup(vm, first, menu, playlists)
        main = _menu_items(bdmv, menu, playlists)
        pages = list(_menu_screens(bdmv, main, check_canceled, ocr, info.preferences.menu, missing, vm, entry))
        notices = {name for t in info.titles if t.number > 0 and len(t.route.names) == 1
                   and t.label and label_role(t.label) == "Playback notice" for name in t.route.names
                   if "Still" in info.presentations.get(name, ()) and name in chapters
                   and chapters[name].timeline.duration <= PTS_HZ}
        actions = _trace_buttons(vm, pages, top, entry, menu, chapters, notices)
        _numbered_thumbnails(pages)
        _navigation_strips(pages, pages, playlists)
        scene_menus = {b["chapter"][0] for page in pages for group in page["bogs"]
                       for b in group["buttons"] if b.get("scene_tile")}
        direct = False
        # A menu-less disc can forward Top Menu and First Playback to the very
        # same title. Its pop-up track selects chapters while the feature plays.
        if (menu in startup and len(objects[top]) == 12 and objects[top][:4] == struct.pack(">I", 0x21810000)
                and routes[top][1] == routes[first][1]):
            if pages:
                direct = all(page["popup"] for page in pages)
            else:
                # A damaged menu stream is not evidence of direct playback.
                direct = not any(i["graphics"] for i in main)
        linked = {} if direct else _linked_headings(pages, ocr)
        switch = credit_switch(pages, first, titles, objects)
        sequences = []
        groups = []
        labels = {region_card: {"Playback notice"}} if region_card else {}
        captions = {}
        artwork = {}
        grids = []
        programs = []
        program_groups = []
        chapter_buttons = []
        jumps = {}
        # A picture browser can share the top-menu object. Require one short
        # PlayItem per entry mark before examining its already parsed controls.
        stills = {name: len(p.items) for name, p in (playlists or {}).items()
                  if chapters and name in chapters and len(p.items) > 1
                  and p.chapters == len(p.items) and all(0 < i.end - i.start <= 4500 for i in p.items)
                  and chapters[name].timeline.marks == [i.start for i in chapters[name].timeline.items]}
        linked_panels = []
        submenu_programs = set()
        launchers = {}
        indexed = []
        if not (direct or switch):
            if selector := _startup_selector(bdmv, info, menu, vm, playlists, check_canceled):
                landing, reels = selector
                labels[landing] = {"Interactive menu"}
                startup += tuple(n for n in reels if n not in startup)
                for page in pages:
                    for group in page["bogs"]:
                        for button in group["buttons"]:
                            if button.get("destination") == (landing,):
                                button["navigation_strip"] = True

            def branch_pages(branch, route):
                try:
                    items = _menu_items(bdmv, branch, playlists)
                    gallery = (branch in stills and len(playlists[branch].clips) == stills[branch]
                               and all(i.still and not i.angles for i in playlists[branch].items))
                    panels = list(_menu_screens(bdmv, items, check_canceled, ocr, info.preferences.menu, missing,
                                                vm, route, gallery_top=top if gallery else None))
                    if len(items) == 1 and playlists[branch].items[0].still == 2:
                        for panel in panels:
                            if not panel["popup"]:
                                panel["still_item"] = items[0]
                    return panels
                except CONTROL_ERRORS:
                    return []

            # A JumpObject back to the dispatcher may supply both
            # operands of PlayPLatPI. These playlist numbers exist only
            # in the button commands, not in the top object's table.
            if branches and any(op == 0x42010000 for op, _, _ in struct.iter_unpack(">III", objects[top])):
                jump = struct.pack(">II", 0x21800000, top)
                targets = {name for name, route, button in _menu_links(vm, menu, pages, entry)
                           if name in playlists and name not in branches and route.plays[0].item is not None
                           and button["commands"][-12:-4] == jump}
                if targets:
                    branches.update(_menu_models(bdmv, playlists, targets, check_canceled))
            pending = [(menu, pages, entry)] if branches else []
            if not branches and chapters:
                indexed.extend(_episode_selectors(vm, menu, pages, entry, {}, chapters, ocr, objects))
                for page in pages:
                    indexed.extend(_shared_chapter_strip(vm, menu, page, entry, actions, chapters, chapter_buttons, ocr))
            seen = {menu}
            if info.titles[0].route.names == (menu,):
                selectors = _startup_menus(vm, menu, pages, entry, top, branches, playlists)
                for branch, choices in selectors.items():
                    for button, reels, _ in choices:
                        button["navigation_strip"] = True
                        startup += tuple(name for name in reels if name not in startup)
                    route = choices[0][2]
                    seen.add(branch)
                    panels = branch_pages(branch, route)
                    actions += _trace_buttons(vm, panels, top, route, branch, chapters)
                    _numbered_thumbnails(panels)
                    pending.append((branch, panels, route))
                    linked_panels.extend(panels)
            submenus = {}
            for source, screens, state in pending:
                links = {}
                for branch, route, button in _menu_links(vm, source, screens, state, branches=branches,
                                                         playlists=playlists):
                    if branch not in branches:
                        continue
                    if branch not in seen:
                        seen.add(branch)
                        panels = branch_pages(branch, route)
                        actions += _trace_buttons(vm, panels, top, route, branch, chapters)
                        pending.append((branch, panels, route))
                        # A shared IG stream can switch backgrounds at entry.
                        # Only bind the background heading to the selected page.
                        # Other pages still carry their own chapter and track buttons.
                        active = None
                        if (len(route.plays) == 1 and route.plays[0].item is None and len(panels) > 1
                                and all(p.get("loop_background") for p in panels)
                                and len({p.get("ig_clip") for p in panels}) == 1):
                            active = _episode_panel(vm, route, panels)
                        for panel in panels:
                            if active and panel is active[0]:
                                # Keep the same page in the lookup and
                                # scan lists so the selector can still
                                # attach its heading after tracing.
                                panel["active_background"] = True
                            linked_panels.append(panel)
                        submenus[branch] = panels
                    # A transition clip can precede a single chapter
                    # page. Use the actual destination of this selector,
                    # not a playlist number inferred from button order.
                    if source == menu and branch in submenus and not route.uncertain:
                        destinations = [p for p in submenus[branch] if any(
                            b.get("chapter") for g in p["bogs"] for b in g["buttons"])]
                        if len(destinations) == 1:
                            parent = next((p for p in screens if any(
                                button is b for g in p["bogs"] for b in g["buttons"])), None)
                            if parent and (heading := submenu_heading(button, parent)):
                                destinations[0].setdefault("selector_headings", []).append(heading)
                    if branch in submenus and len(route.plays) == 1 and route.plays[0].item is not None:
                        links[id(button)] = _episode_panel(vm, route, submenus[branch])
                if chapters:
                    indexed.extend(_episode_selectors(vm, source, screens, state, links, chapters, ocr, objects))
            if basis or random_menus:
                # Alternate startup branches may have the only chapter captions.
                for branch in sorted(branches.keys() - seen):
                    panels = branch_pages(branch, entry)
                    actions += _trace_buttons(vm, panels, top, entry, branch, chapters)
                    for panel in panels:
                        buttons = [b for bog in panel["bogs"] for b in bog["buttons"]]
                        marks, _ = _page_targets(buttons, titles, objects, switch, chapters)
                        chapter_buttons.extend(_chapter_buttons(panel, marks, chapters, ocr))

            # A submenu can be a separate HDMV title: a single held picture
            # with IG buttons that launch distinct programs. Keep galleries
            # and simple return buttons out of this path.
            landing = entry.names[0] if not entry.uncertain and len(entry.names) == 1 else ""
            for name in _menu_copies(bdmv, menu, pages, playlists, check_canceled, landing):
                labels[name] = {"Interactive menu"}
            linked_titles = {a.play.playlist for a in actions if a.play and not a.slot}
            for name in _interactive_menus(bdmv, info, playlists, linked_titles, titles, check_canceled):
                labels[name] = {"Interactive menu"}
            # A held submenu may be called directly, and the calling
            # button can supply registers absent from the title table.
            held = {name for name in linked_titles if name in playlists and name != menu and name not in branches
                    and len(playlists[name].items) == 1 and playlists[name].items[0].still == 2}
            held_routes = {}
            if held:
                for branch, route, _ in _menu_links(vm, menu, pages, entry, calls=True):
                    if branch in held:
                        held_routes.setdefault(branch, route)
                for title in info.titles[2:]:
                    route = title.route
                    if not route.uncertain and len(route.names) == 1 and route.names[0] in held:
                        held_routes.setdefault(route.names[0], route)
            for branch, route in held_routes.items():
                item, = playlists[branch].items
                slots = {t.slot for t in item.tracks}
                if (item.clip + ".m2ts" in missing or slots != {"V1", "IG1"} and not (
                        slots == {"V1", "A1", "IG1"} and 0 < item.end - item.start <= 2 * 45000)):
                    continue
                panels = [p for p in branch_pages(branch, route) if not p["popup"]]
                if not panels:
                    continue
                controls = _trace_buttons(vm, panels, top, route, branch, chapters)
                choices = {a.play.playlist for a in controls if a.play and not a.slot
                           and a.play.playlist in playlists and a.play.playlist not in (menu, branch)}
                if len(choices) == len(controls) == 1:
                    # An introduction can have a single Start button leading
                    # to a multi-page interactive feature. Its title is on
                    # the parent menu, not on the Start button.
                    target, = choices
                    play = controls[0].play
                    items = playlists[target].items
                    if (target not in linked_titles and play.item is None and play.mark is None
                            and len(items) > 1 and all(i.still == 2 and any(
                                t.slot.startswith("IG") for t in i.tracks) for i in items)):
                        launchers.setdefault(target, set()).add(branch)
                if len(choices) < 2:
                    # A separate still may be a chapter list for one program.
                    # Require multiple adjacent jumps, not just a Play button.
                    marks = {(a.play.playlist, a.play.mark) for a in controls
                             if a.play and a.play.playlist in choices and a.play.mark is not None}
                    settings = {a.slot for a in controls if a.slot and not a.play}
                    if not (len(marks) >= 3 and _contiguous(marks) or not choices and len(settings) >= 2):
                        continue
                # A jump to mark zero often starts the entire program. Do
                # not borrow that caption if this screen also selects chapters.
                partial = {a.play.playlist for a in controls if a.play
                           and (a.play.mark not in (0, None) or a.play.item not in (0, None))}
                for panel in panels:
                    panel["program_choices"] = choices - partial
                labels[branch] = {"Interactive menu"}
                submenu_programs.update(choices)
                actions += controls
                if ocr and ocr.enabled and not any(p.get("lines") for p in panels):
                    # Some normal-state objects are transparent. The lettering
                    # is in the still, inside the same authored hit regions.
                    image = ocr.background(bdmv, _menu_items(bdmv, branch, playlists)[0])
                    if image is not None:
                        lines = ocr.read(image)
                        for panel in panels:
                            panel["lines"] = lines
                            panel["source"] = image, 0, 0
                linked_panels.extend(panels)

        localized = {}

        def remember(caption, page=None):
            key = caption.playlist, caption.start
            if caption.text or (caption.episode_label and caption.confidence_percent):
                if page and not caption.start and (language := page.get("ig_language")):
                    # Parallel IG streams can repeat the same language code
                    # even when the lettering is localized independently.
                    alternatives = {b["destination"] for g in page["bogs"] for b in g["buttons"]
                                    if b.get("destination") and not b.get("chapter")}
                    source = language, page["ig_clip"] if len(alternatives) > 1 else None
                    localized.setdefault(key, {}).setdefault(source, set()).add(caption)
                else:
                    captions.setdefault(key, set()).add(caption)
            elif caption.preview:
                artwork.setdefault(key, {})[caption.preview] = caption

        loop_panels = {}
        selector_runs = {}
        still_indexes = {}
        for page in linked_panels:
            # Page identifiers are local to the menu stream.
            buttons = [b for group in page["bogs"] for b in group["buttons"]]
            marks, _ = _page_targets(buttons, titles, objects, chapters=chapters)
            marks = [(b, m) for b, m in marks if m[0] not in branches]
            if marks and marks[0][1][0] in chapters and _contiguous({m for _, m in marks}):
                name = marks[0][1][0]
                scenes = scene_starts(chapters[name])
                selectors = page.get("selector_headings", ())
                if len(selectors) == 1 and len(marks) >= 4 and len(marks) == len({t for _, t in marks}):
                    first, after = min(t[1] for _, t in marks), max(t[1] for _, t in marks) + 1
                    line, number, text, score, label = selectors[0]
                    title = MenuTitle.from_ocr(name, text, score, line.preview or caption_preview([line]),
                                               first + 1, after + 1, number, label)
                    loop_panels.setdefault(name, {}).setdefault((first, after), set()).add(title)
                if (len(scenes) >= 3 and {m[1] for _, m in marks} == set(range(len(scenes)))
                        and chapters[name].timeline.duration >= 600 * PTS_HZ
                        and (title := _program_panel(name, page, marks))):
                    remember(title)
                heading = _column_heading(page, marks, buttons, ocr) or _still_heading(bdmv, page, marks, buttons, ocr)
                if heading:
                    span = heading.start - 1, heading.end - 1
                    if not page.get("active_background") or span in _episode_items(chapters[heading.playlist].timeline):
                        loop_panels.setdefault(heading.playlist, {}).setdefault(span, set()).add(heading)
                elif "menu_item" in page and len(marks) >= 4 and all(b.get("size") for b, _ in marks):
                    # Retain the proven jump range, so one unreadable
                    # still need not suppress both neighbouring headings.
                    targets = {m for _, m in marks}
                    name, start = min(targets)
                    loop_panels.setdefault(name, {}).setdefault((start, max(targets)[1] + 1), set())
            if entries := tuple(_selector_runs(page, marks, chapters, ocr)):
                selector_runs.setdefault(entries[0].playlist, set()).add(entries)
            for title in _still_program_grid(bdmv, page, marks, chapters, ocr):
                still_indexes.setdefault(title.playlist, {}).setdefault(title.start, set()).add(title)
            button_page = page
            if (page.get("still_item") and len(marks) >= 6 and ocr and ocr.enabled
                    and all(not b.get("size") for b, _ in marks) and _contiguous({t for _, t in marks})
                    and len({b["x"] for b, _ in marks}) >= 3 and page.get("source") and page["source"][1:] != (0, 0)):
                # A pop-up toggle may be drawn over a static chapter
                # list. Read the still behind the invisible chapter keys.
                image = ocr.background(bdmv, page["still_item"])
                if image is not None:
                    button_page = dict(page, source=(image, 0, 0), lines=ocr.read(image))
                    name = marks[0][1][0]
                    if name in chapters:
                        clock = chapters[name].timeline
                        spans = _episode_items(clock, postroll=60)
                        # Ignore a separate Play All key below the two
                        # rows, but never drop a unique chapter jump.
                        rows = [(b, t) for b, t in marks if t[1] or b["y"] <= min(
                            q["y"] for q, target in marks if target[1])]
                        if (len(spans) >= 2 and spans[-1][1] == len(rows)
                                and {t[1] for _, t in rows} == set(range(len(rows)))):
                            heads = [h for h in episode_headings(button_page["lines"], ocr=ocr) if h[1] and h[2]]
                            heads.sort(key=lambda h: h[0].top)
                            if (len(heads) == len(spans) and len({h[1] - i for i, h in enumerate(heads)}) == 1
                                    and all(h[3] >= .92 and end - start >= 3 and all(
                                        0 < b["y"] - h[0].top < 2 * (h[0].bottom - h[0].top)
                                        for b, (_, i) in rows if start <= i < end)
                                            for (start, end), h in zip(spans, heads))):
                                spans[-1] = spans[-1][0], len(clock.marks)
                                for (start, end), (line, number, text, score, label) in zip(spans, heads):
                                    remember(MenuTitle.from_ocr(name, text, score, line.preview or caption_preview([line]),
                                                                start + 1, end + 1, number, label))
            if (image := page.get("chapter_still")) is not None:
                button_page = dict(page, source=(image, 0, 0), lines=ocr.read(image))
            for caption in _paired_chapters(page.get("lines", ()), marks, chapters):
                remember(caption)
            if len(marks) > 1 and len({m[0] for _, m in marks}) == 1:
                name = marks[0][1][0]
                # One complete chapter panel can identify one PlayItem.
                if name in chapters and _contiguous({m for _, m in marks}):
                    for caption in _still_rows(bdmv, page, marks, chapters, ocr):
                        remember(caption)
                    if entries := _chapter_row_titles(page.get("lines", ()), marks, chapters[name], pages, ocr):
                        for caption in entries:
                            remember(caption)
                    # A chapter panel can put the buttons in IG and the
                    # heading alone in video. Keep the original chapter art.
                    panel = page
                    if (page.get("loop_item") and len(marks) >= 3 and not any(
                            (ordinal_heading(t) or numbered_caption(t.text)) for t in page["lines"]
                            if t.bottom <= min(b["y"] for b, _ in marks))):
                        image = ocr.background(bdmv, page["loop_item"], loop=True)
                        if image is not None:
                            panel = dict(page, lines=ocr.read(image), loop_background=True, loop_image=image)
                            # A focus layer may contain unrelated text even
                            # when all chapter lettering is on the loop.
                            if all(not b.get("size") for b, _ in marks):
                                button_page = dict(panel, source=(image, 0, 0))
                    if panel.get("loop_background"):
                        if columns := _column_programs(panel["lines"], marks, chapters[name]):
                            for caption in columns:
                                remember(caption)
                            # The video supplies the episode headings,
                            # while small chapter labels may only exist
                            # on the graphics plane at the button origins.
                            if page.get("graphics_source") and not any(
                                    button_lines(b, panel["lines"]) for b, _ in marks):
                                button_page = dict(page, source=page["graphics_source"], lines=())
                        # One layer may display multiple episode rows. The
                        # first heading must not span the following items.
                        starts = {mark for _, (_, mark) in marks}
                        spans = _episode_items(chapters[name].timeline)
                        multiple = sum(first in starts for first, _ in spans) > 1
                        heading = None if multiple else _loop_heading(panel, marks, name, ocr)
                        if heading:
                            span = heading.start - 1, heading.end - 1
                            if span in spans and not heading.episode_label.isdecimal():
                                remember(heading)
                            else:
                                loop_panels.setdefault(name, {}).setdefault(span, set()).add(heading)
                        else:
                            if not multiple and len(starts) >= 3:
                                span = min(starts), max(starts) + 1
                                loop_panels.setdefault(name, {}).setdefault(span, set())
                            for caption in _item_chapters(panel["lines"], marks, chapters, set(), None, ocr):
                                if caption.episode and caption.text:
                                    remember(caption)
                    elif len({b["x"] for b, _ in marks}) == 1:
                        for caption in _item_chapters(page.get("lines", ()), marks, chapters, set(), None, ocr):
                            remember(caption)
            chapter_buttons.extend(_chapter_buttons(button_page, marks, chapters, ocr))
            extra_rows = extra_button_rows(page, buttons, ocr, playlists)
            # A submenu can use PlayPLatMK(0) for every independent
            # extra. A mark-zero key beside later scenes is different.
            programs_at_zero = {name for b in buttons if (name := b.get("whole_title"))
                                and b.get("chapter") == (name, 0) and not b.get("slot") and b.get("size")}
            programs_at_zero.difference_update(t[0] for b in buttons if (t := b.get("chapter")) and t[1])
            for button in buttons:
                targets = button.get("destination", ())
                if len(targets) != 1 or targets[0] in branches:
                    continue
                if (button.get("chapter") and targets[0] not in page.get("program_choices", ())
                        and not (len(programs_at_zero) >= 3 and button.get("whole_title") in programs_at_zero)):
                    continue
                if button["id"] in extra_rows:
                    text, label, score, preview = extra_rows[button["id"]]
                else:
                    text, label, score = button_text(button, page.get("lines", ()), ocr=ocr)
                    preview = button_preview(button, page) if text else ""
                if label:
                    labels.setdefault(targets[0], set()).add(label)
                if text:
                    remember(MenuTitle.from_ocr(targets[0], text, score, preview), page)
        for caption in _loop_index(loop_panels, chapters):
            key = caption.playlist, caption.start
            current = captions.get(key)
            if current and caption.episode and all(t.episode == caption.episode and t.end > caption.end for t in current):
                # A complete panel index supersedes an estimate ending at the next clip.
                captions[key] = {caption}
            elif caption.indexed and not caption.heading:
                captions.setdefault(key, set()).add(caption)
            else:
                remember(caption)
        chapter_pages = {}
        linked_pages = {}
        thumbnail_rows = {}
        short_grids = {}
        for name, grid in still_indexes.items():
            count = len(scene_starts(chapters[name]))
            if set(grid) != set(range(1, count + 1)) or any(len(row) != 1 for row in grid.values()):
                continue
            entries = tuple(next(iter(grid[i])) for i in sorted(grid))
            if len({t.text for t in entries}) == count and all(t.usable for t in entries):
                last = replace(entries[-1], end=len(chapters[name].timeline.marks) + 1)
                short_grids[name] = (*entries[:-1], last)
        panel_programs = set()
        screen_titles = {}
        interludes = {}
        screens = {(p.get("ig_clip"), p["id"]): p for p in pages}
        chapter_grids = set()
        continuous = set()
        primary_audio = {b["whole_title"] for p in pages for g in p["bogs"] for b in g["buttons"]
                         if b.get("navigation_strip") and b.get("play_audio") == 1 and b.get("whole_title") in playlists}
        for page in pages:
            choices = []
            buttons = [button for bog in page["bogs"] for button in bog["buttons"]]
            marks, starts = _page_targets(buttons, titles, objects, switch, chapters)
            if len(starts) >= 3:
                program_groups.append(set(starts.values()))
            headings = chapter_headings(page, marks, ocr) if marks and not direct else None
            for _, (name, mark) in marks:
                jumps.setdefault(name, set()).add(mark)
            chapter_marks = _chapter_grid_marks(page, marks, chapters, vm, top)
            columns = _cursor_chapter_columns(page, chapter_marks, chapters)
            if columns:
                numbers = frozenset(t.start for t in columns[1])
                chapter_buttons.extend((t, numbers) for t in columns[1])
                for caption in columns[0]:
                    remember(caption)
            else:
                chapter_buttons.extend(_chapter_buttons(page, chapter_marks, chapters, ocr, headings))
            if not switch and chapters and len(marks) >= 6:
                if entries := tuple(_selector_runs(page, marks, chapters, ocr)):
                    selector_runs.setdefault(entries[0].playlist, set()).add(entries)
                for caption in _side_programs(page, marks, chapters, ocr):
                    if not caption.start:
                        panel_programs.add(caption.playlist)
                    remember(caption, page)
            if not switch and chapters and (grid := tuple(_short_program_grid(page, marks, chapters, ocr))):
                short_grids.setdefault(grid[0].playlist, grid)
            if direct:
                continue
            targets = {target for _, target in marks}
            if not switch and not headings and len(marks) >= 12 and (grid := _chapter_grid_rows(marks, chapters)):
                chapter_grids.add(grid)
            paired = set()
            resolved_rows = set()
            if not switch:
                for caption in _audio_episode_rows(page, marks, chapters, playlists, ocr):
                    remember(caption)
                    paired.add(caption.playlist)
                # A separate extras grid can share the episode page.
                # Match chapter rows only within their own playlist.
                for name in {name for name, _ in targets if chapters and name in chapters}:
                    group = [(b, mark) for b, mark in marks if mark[0] == name]
                    if (len(group) >= 6 and _contiguous({t for _, t in group})
                            and (rows := _chapter_row_titles(page.get("lines", ()), group, chapters[name], pages, ocr))):
                        # A single detected counter can otherwise be
                        # assigned to several episodes on the same row.
                        resolved_rows.add(name)
                        for title in rows:
                            remember(title)
                        continue
                    for bounds, reading in _chapter_screens(bdmv, page, group, chapters[name], ocr, screens):
                        number, label, text, score, preview = reading
                        title = MenuTitle.from_ocr(name, text, score, preview, bounds[0] + 1, bounds[1] + 1, number, label)
                        screen_titles.setdefault(name, {}).setdefault(bounds, set()).add(title)
            panel_link = linked.get(page["id"])
            if (not switch and (len(targets) == 1 and panel_link or _contiguous(targets))
                    and min(targets)[0] in chapters
                    and (reading := quoted_panel_title(page.get("lines", ()), [b for b, _ in marks]))):
                name, first = min(targets)
                number, label = (panel_link[1], panel_link[4]) if panel_link else (0, "")
                title = MenuTitle.from_ocr(name, *reading, first + 1, max(targets)[1] + 2, number, label)
                interludes.setdefault(name, {}).setdefault(first, set()).add(title)
            if not switch and len(targets) >= 3 and min(targets)[0] == max(targets)[0] in chapters:
                name, first_mark = min(targets)
                span = first_mark, max(targets)[1] + 1
                # A non-selectable scene can sit between two shortcuts.
                # Only a numbered panel may skip a mark. The complete set
                # must still cover the timeline without gaps or overlaps.
                skipped = span[1] - first_mark - len(targets)
                header = chapter_panel_heading(page, panel_link, [b for b, _ in marks], ocr)
                # A link can supply a missing heading. Keep it separate:
                # a partial set must not suppress a complete chapter index.
                panels = chapter_pages
                if (not header and panel_link and panel_link[1] and panel_link[3] >= .92
                        and (panel_link[2] or not skipped and len(targets) >= 4
                             and len(linked) >= 3 and not panel_link[4].isdecimal())):
                    header = panel_link
                    panels = linked_pages
                if (not header and not skipped and "menu_item" in page
                        and (title := _still_heading(bdmv, page, marks, buttons, ocr))):
                    panels.setdefault(name, {}).setdefault(span, set()).add(title)
                if header and (not skipped or skipped == 1 and len(targets) >= 4 and header[1]):
                    line, number, text, score, label = header
                    if panel_link and label and label == panel_link[4] and text and not panel_link[2]:
                        panel_link = header
                    caption = MenuTitle.from_ocr(name, text, score, line.preview or caption_preview([line]),
                                                 first_mark + 1, span[1] + 1, number, label)
                    panels.setdefault(name, {}).setdefault(span, set()).add(
                        caption if number else replace(caption, indexed=True))
            ordinals = _playlist_ordinals(buttons, page)
            ordinals.update(_program_badges(buttons, page, ocr))
            commentaries = {b["id"]: (text, score, preview)
                            for b, text, score, preview in _commentary_group(page, buttons, ocr)}
            targets = {button["id"]: target for button, target in marks}
            extra_rows = extra_button_rows(page, buttons, ocr, playlists)
            for option, slot in _audio_shortcuts(page, buttons, playlists, ocr, extra_rows, primary_audio):
                option["slot"] = slot
                option["audio_shortcut"] = True
            for heading, play_all, entries in numbered_extras(page, buttons, ocr):
                for button, (line, _, _, score, ordinal) in entries:
                    extra_rows[button["id"]] = (f"{heading.text} {ordinal}", "", min(score, heading.score),
                                                numbered_preview(None, heading, line))
                if play_all:
                    # A mixed extras page may contain a play-all for this grid alone.
                    group = (play_all["destination"][0], *(b["destination"][0] for b, _ in entries))
                    if compilation_parts((group,), playlists).get(group[0]) == "compilation":
                        groups.append(group)
                        extra_rows[play_all["id"]] = heading.text, "", heading.score, caption_preview([heading])
            grouped_credits = {}
            for name, label, heading in credit_grid_labels(page, buttons, playlists):
                labels.setdefault(name, set()).add(label)
                grouped_credits[name] = heading
            for target, heading in _thumbnail_titles(marks, page.get("lines", ())):
                thumbnail_rows.setdefault(target[0], {}).setdefault(heading, set()).add(target)
            if chapters and (tiles := episode_tiles(buttons, page.get("lines", ()))):
                grids.extend(_grid_chapters(tiles, chapters))
            if (not switch and not headings and page.get("still_item") and ocr and ocr.enabled
                    and len(marks) >= 6 and all(b.get("size") for b, _ in marks)
                    and _contiguous({t for _, t in marks}) and marks[0][1][0] in chapters):
                name = marks[0][1][0]
                controls = sorted(marks, key=lambda pair: pair[1])
                if any(b["y"] < a["y"] and b["x"] >= a["x"] + a["size"][0]
                       for (a, _), (b, _) in zip(controls, controls[1:])):
                    image = ocr.background(bdmv, page["still_item"])
                    if image is not None:
                        columns = _ordinal_columns(ocr.read(image), marks, name, chapters[name], still=True)
                        for caption in columns or ():
                            remember(caption)
            for caption in _printed_chapters(page, buttons, titles, objects, switch, panel_link,
                                             ocr=ocr, chapters=chapters, marks=marks, headings=headings):
                if caption.playlist not in resolved_rows:
                    remember(caption)
            if any(not b["commands"] and b.get("text") for b in buttons):
                chapter_title = _chapter_page(buttons, titles, objects, page, chapters)
                if chapter_title:
                    remember(chapter_title)
            if headings and len(headings) >= 2 and any(b.get("whole_title") for b in buttons):
                for caption in _play_item_titles(buttons, page, chapters, ocr):
                    remember(caption)
            for caption in _cursor_episodes(buttons, page.get("lines", ()), chapters):
                remember(caption)
            shortcuts = _continuous_shortcuts(vm, page, buttons, top, entry, menu, playlists, chapters)
            if shortcuts:
                sequences.append(tuple(name for name, _ in shortcuts))
                continuous.update(name for name, _ in shortcuts)
                programs.extend((name, button, page) for name, button in shortcuts)
                for name, button, number, text, score, preview in program_counters(shortcuts, page, ocr):
                    ordinals[button["id"]] = MenuTitle.from_ocr(name, text, score, preview,
                                                                episode=int(number), episode_label=number)
            routes_on_page = []
            links = []
            for button in buttons:
                if check_canceled:
                    check_canceled()
                sequence = button.get("framed_programs")
                if sequence:
                    groups.append(sequence)
                else:
                    sequence = follow(_route(button["commands"], titles), {top}) or button.get("sequence")
                if sequence and len(sequence) == 2 and button.get("program_exit") == sequence[-1]:
                    sequence = sequence[:1]
                if sequence:
                    routes_on_page.append((sequence, button))
                    choices.append((button["y"], button["x"], sequence[0]))
                else:
                    # Resolved bonus buttons provide captions, never a new episode group.
                    sequence = _title_playlist(button, titles, objects) or button.get("destination")
                if sequence:
                    links.append((button, sequence))
            if len(links) >= 2:
                extra_rows.update(_commentary_versions(page, links))
            # An automatic dispatcher can reuse a single graphic for
            # different routes. Its text does not label any one target.
            shared = set()
            for group in page["bogs"]:
                layers = {}
                for control in group["buttons"]:
                    if control.get("auto") and control.get("size") and control.get("states"):
                        picture = control["states"]["normal"]["start"]
                        if picture != 0xffff:
                            layers.setdefault((control["x"], control["y"], picture), []).append(control)
                for layer in layers.values():
                    if len({c.get("destination") for c in layer if c.get("destination")}) > 1:
                        shared.update(c["id"] for c in layer)
            for button, sequence in links:
                if check_canceled:
                    check_canceled()
                name = sequence[0]
                if button.get("audio_shortcut") or len(sequence) == 1 and button["id"] in shared:
                    continue
                if len(sequence) == 1 and button.get("navigation_strip") and not button.get("text"):
                    continue
                if len(sequence) == 1 and starts.get(button["id"]) == name and page.get("source"):
                    programs.append((name, button, page))
                mark = targets.get(button["id"])
                # An auto-activating layer in the same position can
                # supply the mark for a visible first-chapter shortcut.
                if (not mark and button.get("size") and button.get("whole_title") == name
                        and any(n == name and m for n, m in targets.values()) and any(
                            b.get("auto") and target == (name, 0) and b.get("size") == button["size"]
                            and (b["x"], b["y"]) == (button["x"], button["y"]) for b, target in marks)):
                    mark = name, 0
                # A separate Play shortcut can set mark zero through the
                # menu VM. A translated control is not a feature title.
                if (not mark and name in scene_menus and button.get("chapter") == (name, 0)
                        and not any(b.get("destination") and b["destination"] != (name,) for b in buttons)):
                    mark = name, 0
                # Keep the original SP button preview on mixed pages. A dedicated
                # chapter page supplies chapter images only.
                if mark == (name, 0) and button.get("chapter") == mark and any(
                        b.get("destination") and b["destination"] != (name,) for b in buttons):
                    remember(MenuTitle(name, "", usable=False, preview=button_preview(button, page)))
                if (mark and mark[1] == 0 and button["commands"][-12:-8] == struct.pack(">I", 0x22050000)
                        and chapters and name in chapters and not _episode_items(chapters[name].timeline)):
                    mark = None
                if (mark == (name, 0) and len(sequence) == 1
                        and not any(n == name and m for n, m in targets.values())
                        and any(b.get("destination") and b["destination"] != (name,) for b in buttons)):
                    # A whole episode or bonus feature can start at mark zero on a mixed page.
                    text, _, score = button_text(button, page.get("lines", ()))
                    categories = menu_vocabulary().get("bonus_categories", {})
                    episode = button.get("whole_title") == name and numbered_caption(text)
                    if score >= .92 and (episode or content_label([text]) or any(
                            re.search(pattern, text, re.I) for pattern in categories.values())):
                        mark = None
                rows = missing_play_line(button, page, ocr) if not mark and len(sequence) == 1 else None
                text, label, score = button_text(
                    button, rows or page.get("lines", ()), mark[1] if mark else None, ocr=ocr)
                preview = caption_preview(rows) if rows else ""
                if not mark and len(sequence) == 1 and button["id"] in extra_rows:
                    text, label, score, preview = extra_rows[button["id"]]
                elif not mark and len(sequence) == 1 and button["id"] in commentaries:
                    text, score, preview = commentaries[button["id"]]
                    label = "Audio commentary" if score >= .92 else ""
                elif not mark and len(sequence) == 1 and not (text or button.get("text")):
                    if recovered := read_button_title(button, page, ocr):
                        text, label, score, preview = recovered
                if (len(sequence) == 1 and (not mark or mark == (name, 0)) and not label
                        and not button.get("text")
                        and (heading := grouped_credits[name] if name in grouped_credits
                             else extra_row_heading(button, page))):
                    # The shared heading names the playlist. Individual mark names stay on their chapters.
                    if mark:
                        text, score, preview = heading.text, heading.score, caption_preview([heading])
                        label = content_label([text])
                    elif text and not text.startswith(heading.text):
                        text = f"{heading.text} {text}"
                        score = min(score, heading.score)
                        preview = caption_preview([heading, *button_lines(button, page["lines"])])
                # A dedicated commentary entry can start the same
                # feature without resolving its audio register.
                if name in primary_audio and not mark and commentary(text):
                    continue
                label = button.get("label") or label
                if label:
                    labels.setdefault(name, set()).add(label)
                # Chapter controls and generic navigation labels are not feature names.
                if button["id"] in ordinals and not mark and ordinals[button["id"]].playlist == name:
                    remember(ordinals[button["id"]], page if "program_index" in button else None)
                elif button.get("text") and not mark:
                    remember(MenuTitle(name, button["text"], preview=button_preview(button, page)), page)
                elif text and (label or button.get("text") or len(sequence) == 1):
                    remember(MenuTitle.from_ocr(name, text, score, preview or button_preview(button, page)), page)
                elif not mark and len(sequence) == 1 and not button_lines(button, page.get("lines", ())):
                    remember(MenuTitle(name, "", usable=False, preview=button_preview(button, page)))
                if len(sequence) > 1:
                    sequences.append(sequence)
            if page.get("source"):
                programs.extend((name, button, page) for name, button in _wrapped_episodes(routes_on_page, chapters))
            if choices:
                choices.sort(key=lambda choice: choice[:2])
                names = tuple(dict.fromkeys(name for _, _, name in choices))
                if paired and paired < set(names):
                    # Keep the indexed editions separate from unrelated
                    # feature-length extras offered on the same screen.
                    groups.append(tuple(n for n in names if n in paired))
                    names = tuple(n for n in names if n not in paired)
                groups.append(names)
        panel_index = tuple(_loop_index(chapter_pages or linked_pages, chapters))
        if not panel_index and not switch and chapters:
            panel_index = tuple(_numbered_tab_index(pages, linked, chapters))
            if not panel_index:
                panel_index = tuple(_side_panel_index(pages, chapters, ocr))
            if not panel_index:
                panel_index = tuple(_sparse_panel_index(pages, chapters, ocr))
            if not panel_index:
                panel_index = tuple(_paired_panel_index(pages, chapters, ocr))
            if not panel_index:
                panel_index = tuple(_tiled_chapter_index(pages, chapters))
        if not switch and not chapter_pages and not panel_index and chapters and not any(first for _, first in captions):
            for caption in _episode_tabs(pages, linked, actions, chapters):
                remember(caption)
            if not any(first for _, first in captions):
                for caption in _episode_cards(pages, actions, chapters):
                    remember(caption)
        if not switch and not chapter_pages and not panel_index and chapters:
            for caption in _chapter_row_index(pages, chapters, ocr):
                key = caption.playlist, caption.start
                prior = captions.get(key, ())
                if not prior or caption.indexed and all(not t.usable or t.episode == caption.episode
                                                        and caption.text.startswith(t.text) for t in prior):
                    captions[key] = {caption}
        # A PlayItem can hold several episodes. Prefer a complete set
        # of numbered chapter pages to a heading extended to the next clip.
        for caption in panel_index:
            key = caption.playlist, caption.start
            if all(not t.episode or t.episode == caption.episode or (not t.usable and caption.usable and caption.episode)
                   for t in captions.get(key, ())):
                captions[key] = {caption}
        # Localized graphics can name the same playback in several languages.
        # Prefer the first stream with an unambiguous reading. Keep all
        # candidates for preview if every stream has conflicting captions.
        for key, sources in localized.items():
            selected = next((values for (_, clip), values in sources.items() if any(t.usable for t in values)
                             and (not clip or (title := _unique_caption(values)) and title.usable)), None)
            captions.setdefault(key, set()).update(selected or set().union(*sources.values()))
        # A SetStream followed by JumpTitle addresses that playlist, not necessarily the main one.
        selections = []
        languages = {id(b): p["ig_language"] for p in (*pages, *linked_panels) if p.get("ig_language")
                     for g in p["bogs"] for b in g["buttons"]}
        localized_audio = {}
        track_targets = _localized_track_targets(pages, playlists, primary_audio)
        for button, slot, label in menu_track_buttons((*pages, *linked_panels), ocr):
            route = follow(_route(button["commands"], titles), {top}) or button.get("destination", ())
            if button.get("audio_row"):
                name = button["audio_row"]
            elif len(route) == 1:
                name, = route
            elif not any(op >> 24 & 31 in (1, 2) for op, _, _ in struct.iter_unpack(">III", button["commands"])):
                name = track_targets.get(id(button), "")
            else:
                continue
            if (language := languages.get(id(button))) and commentary(label.text) and label.accepted(92):
                # Multiple states in a single language must still agree.
                if localized_audio.setdefault((name, slot), language) != language:
                    continue
            selections.append((name, slot, label))
        track_buttons = tuple(selections)
        if direct:
            return Navigation(feature=menu, program="direct", track_buttons=track_buttons,
                              info=replace(info, buttons=actions),
                              first_play=tuple(n for n in startup if n != menu),
                              chapter_titles=tuple(_chapter_captions(chapters, chapter_buttons, ())))
        paged_stills = frozenset(
            name for name in stills if name in branches and name != menu and name not in random_menus
            and all(i.still and not i.angles for i in playlists[name].items)
            and len(playlists[name].clips) == stills[name] and _picture_controls(branches[name], top))
        jumps = {name: marks for name, marks in jumps.items() if len(marks) > 1 and 0 in marks}
        index = ()
        if ocr and ocr.enabled and playlists:
            if not switch:
                index = _popup_episode_index(bdmv, playlists, pages, vm, top, check_canceled, ocr,
                                             chapters, chapter_buttons, labels_only=any(start for _, start in captions))
                for title in index:
                    captions.pop((title.playlist, 0), None)
                    remember(title)
            known = {name for name, start in captions if not start} | {menu}
            for name, text, score, preview, category in submenu_extras(pages, ocr):
                if name in playlists and name not in known:
                    remember(MenuTitle.from_ocr(name, text, score, preview))
                    if category:
                        labels.setdefault(name, set()).add(category)
            known.update(name for name, _ in captions)
            stills = {name: count for name, count in stills.items() if name not in known}
            if stills:
                for caption in _still_gallery_titles(bdmv, main, pages, stills, titles, objects, chapters,
                                                     chapter_buttons, check_canceled, ocr):
                    remember(caption)
                    known.add(caption.playlist)
            # An ordinal by itself is still eligible for a matching pop-up title.
            unnamed = {name for name in jumps if name != menu and not any(
                t.text for (k, _), values in captions.items() if k == name for t in values)}
            via_menu = {name for seq in sequences if any(n in branches for n in seq)
                        for name in seq if name not in branches}
            for caption in _popup_titles(bdmv, playlists, known - unnamed, vm, objects, check_canceled, ocr,
                                         chapters, chapter_buttons, jumps, follow, menu=menu, entry=entry,
                                         top_pages=pages, via_menu=via_menu):
                if caption.start and caption.text:
                    key = caption.playlist, caption.start
                    if key in captions and all(t.episode == caption.episode and not t.text for t in captions[key]):
                        captions.pop(key)
                remember(caption)
        # Shared pop-ups can contain clean lettering where the top menu shows
        # only selection highlights or an artist credit over a video background.
        named = {name for name, _ in captions}
        for name, button, page in programs:
            if name not in named:
                text, score, preview = program_caption(button, page, ocr, pages)
                remember(MenuTitle.from_ocr(name, text, score, preview))
        # A commentary shortcut can open the same episode with another
        # audio stream. Keep its track name without losing the episode title.
        for name in continuous:
            options = captions.get((name, 0), ())
            named = {t for t in options if t.text and not commentary(t.text)}
            if len(named) == 1 and any(commentary(t.text) for t in options):
                captions[name, 0] = named
        menu_titles = tuple(t for _, values in sorted(captions.items()) if (t := _unique_caption(values)))
        if len(jumps) == 1 and not index:
            name, = jumps
            if any(t.playlist == name and not t.start and t.preview for t in menu_titles):
                controls = _menu_bar(pages, name)
                menu_titles = tuple(replace(t, text="", usable=False, confidence_percent=None)
                                    if t.playlist == name and not t.start and t.preview
                                    and "".join(t.heading.casefold().split()) in controls else t for t in menu_titles)
        if not switch and not index and chapters:
            menu_titles = _episode_shortcuts(chapter_buttons, chapters, menu_titles)
            if not any(t.start and t.text for t in menu_titles):
                stories = tuple(_split_story_index(pages, chapters))
                if stories:
                    names = {t.playlist for t in stories}
                    menu_titles = tuple(t for t in menu_titles if t.playlist not in names or not t.start) + stories
            if not any(t.start for t in menu_titles) and (table := chapter_table(pages, info, chapters)):
                menu_titles += _table_episodes(*table)
            # A clip can contain several regular episodes. Apply a complete
            # index as a unit so a guessed clip heading cannot erase a jump.
            for name, candidates in selector_runs.items():
                if len(candidates) != 1 or any(t.playlist == name and t.start and t.text and t.usable for t in menu_titles):
                    continue
                entries, = candidates
                menu_titles = tuple(t for t in menu_titles if t.playlist != name or not t.start) + entries
            for name in {t.playlist for t in menu_titles if t.start and t.playlist in chapters}:
                if entries := _linked_interlude(name, chapters, menu_titles):
                    menu_titles = tuple(t for t in menu_titles if t.playlist != name or not t.start) + entries
        for name, panels in interludes.items():
            if not index and (entries := _interlude_index(chapters[name], panels)):
                index = entries
                menu_titles = tuple(t for t in menu_titles if t.playlist != name or not t.start) + entries
        index_art = {}
        for name, panels in screen_titles.items():
            previous = [t for t in menu_titles if t.playlist == name and t.start]
            tabs = [t for t in indexed if t.playlist == name]
            if (len(previous) == len(panels) and all(t.usable and t.text for t in previous) and not tabs
                    and {t.start - 1 for t in previous} == {a for a, _ in panels}):
                # Prefer the inner reading when the full-button OCR
                # retained the printed frame on a run of numbered keys.
                if sum(t.episode_label.isdecimal() and t.text.startswith(("\u300c", "[")) for t in previous) < 3:
                    continue
            if entries := _screen_index(name, chapters[name], panels):
                numbers = {t.start: t.episode for t in entries}
                single_jumps = {t.start for t, _ in chapter_buttons if t.playlist == name} == numbers.keys()
                if single_jumps and len(entries) >= 3 and all(t.episode_label and t.text and t.preview for t in entries):
                    index_art[name] = frozenset(numbers)
                if single_jumps and not previous and not index and not any(t.start for t in menu_titles):
                    # These single-jump buttons also supply chapter artwork.
                    short_grids[name] = entries
                    continue
                # A complete set of tab jumps can independently confirm
                # every number and cut even if the active tab changes text.
                if (tabs and all(t.episode and not t.text for t in tabs)
                        and {(t.start, t.end, t.episode) for t in tabs}
                        == {(t.start, t.end, t.episode) for t in entries}):
                    indexed = [t for t in indexed if t.playlist != name]
                elif previous and not any(numbers.values()):
                    prior = {t.start: t for t in previous if t.episode}
                    if any(t.start in prior and prior[t.start].usable and prior[t.start].text
                           and not (t.usable and t.text.endswith(prior[t.start].text)) for t in entries):
                        continue
                    entries = tuple(replace(t, episode=prior[t.start].episode, episode_label=prior[t.start].episode_label)
                                    if t.start in prior else t for t in entries)
                elif any(t.episode and numbers.get(t.start) != t.episode
                         and (t.usable or not all(v.episode and v.usable for v in entries)) for t in previous):
                    continue
                menu_titles = tuple(t for t in menu_titles if t.playlist != name or not t.start) + entries
            elif tabs and all(t.episode and not t.text for t in tabs):
                # A partially readable screen index may fill an already
                # proven tab only at the identical cut and printed number.
                confirmed = {(t.start, t.end, t.episode): t for choices in panels.values() if len(choices) == 1
                             for t in choices if t.usable and t.text and t.episode}
                indexed = [confirmed.get((t.start, t.end, t.episode), t) if t.playlist == name else t for t in indexed]
        if not index and len(chapter_grids) == 1 and not any(t.start for t in menu_titles):
            grid, = chapter_grids
            order = tuple(dict.fromkeys(t.playlist for t in grid))
            if len(order) > 1:
                sequences.append(order)
            menu_titles += grid
        # A page may show only two programs from a longer run. Keep one
        # group across all pages when every scene panel has a unique ordinal.
        if panel_programs and not sequences and not index and panel_programs == jumps.keys():
            ordered = sorted((t.episode, t.playlist) for t in menu_titles
                             if t.playlist in panel_programs and t.episode and not t.start)
            if (len(ordered) == len(panel_programs)
                    and all(b == a + 1 for (a, _), (b, _) in zip(ordered, ordered[1:]))):
                groups.append(tuple(name for _, name in ordered))
        if (not switch and not index and not sequences and not any(t.start for t in menu_titles)
                and (single := _single_episode(menu_titles, actions, labels, chapters))):
            index = (single,)
            menu_titles = tuple(t for t in menu_titles if t.playlist != single.playlist) + index
        if index:
            versions = dict(clean_episode_versions(index, menu_titles, chapters))
            for title in versions:
                labels[title.playlist] = {"Alternate menu version"}
            menu_titles = tuple(versions.get(title, title) for title in menu_titles)
        # An extras page may be the only group of unconditional playlist jumps.
        # Prefer the unique target of the episode headings in that case.
        authored = {c.playlist for c in menu_titles if c.start and (c.usable or c.indexed)}
        if not switch and not index and jumps:
            for regular, cut in episode_edits(chapters, jumps, groups):
                authored.discard(cut)
                authored.add(regular)
                labels.setdefault(cut, {"Alternate feature version"})
        # A playlist containing only the repeated menu background can
        # omit the IG track. Preserve any independently selectable program.
        if playlists and branches:
            protected = {t.playlist for t in menu_titles if t.heading} | set(startup) | set(branches)
            protected.update(b.play.playlist for b in actions if b.play)
            loops = []
            for branch in branches:
                items = playlists[branch].items
                if len(items) >= 20 and all(item == items[-1] for item in items[-10:]):
                    loop = items[-1]
                    tracks = tuple(t for t in loop.tracks if not t.slot.startswith("IG"))
                    if len(tracks) < len(loop.tracks) and {t.slot for t in tracks} == {"V1", "A1"}:
                        loops.append(replace(loop, tracks=tracks))
            for name, playlist in playlists.items():
                if (name not in protected and len(playlist.items) == 1 and not playlist.subpaths
                        and playlist.items[0] in loops):
                    labels.setdefault(name, {"Bonus source clip"})
        for target, sources in launchers.items():
            titles_on_menu = [t for t in menu_titles if t.playlist in sources and not t.start and t.usable and t.text]
            if len(sources) == len(titles_on_menu) == 1 and not any(t.playlist == target for t in menu_titles):
                labels[titles_on_menu[0].playlist] = {"Interactive menu"}
                menu_titles += (replace(titles_on_menu[0], playlist=target),)
        menu_labels = tuple((name, next(iter(values))) for name, values in labels.items() if len(values) == 1)
        menu_labels += tuple((k, "Interactive menu") for k in branches if (random_menus or k != menu) and k not in labels)
        feature = switch.regular if switch else (authored.pop() if len(authored) == 1 else "")
        if indexed and not switch and not index:
            # Edition choice must not depend on which edition has clearer
            # lettering. Only merge the selectors after resolving the feature.
            positions = {(t.playlist, t.episode, t.text) for t in indexed}
            complete = {t.playlist for t in indexed if t.indexed}
            entries = {}
            for title in indexed:
                entries.setdefault((title.playlist, title.start), set()).add(title)
            for title in menu_titles:
                # The default registers of a shared panel can put the
                # lettering for a different episode at mark zero.
                if title.start and title.playlist in complete:
                    continue
                key = title.playlist, title.start
                # A collapsed ordinal may extend past the last scene into
                # a separate exit card. Keep the matching selector's cut.
                if (title.episode and not title.text and title.playlist in chapters
                        and title.end == len(chapters[title.playlist].timeline.marks) + 1
                        and any(t.episode == title.episode and t.text and t.usable and t.end < title.end
                                for t in entries.get(key, ()))):
                    continue
                if (title.playlist, title.episode, title.text) not in positions:
                    entries.setdefault(key, set()).add(title)
            menu_titles = tuple(t for values in entries.values() if (t := _unique_caption(values)))
        # In a long selector grid OCR can join a counter to a title
        # beginning with another digit. Require the exact printed prefix
        # on every item, including all already separated counters.
        if chapters and not switch and not index:
            for name in {t.playlist for t in menu_titles if t.start and t.text and not t.episode}:
                rows = sorted((t for t in menu_titles if t.playlist == name and t.start), key=lambda t: t.start)
                if (len(rows) < 6 or name not in chapters or any(not t.text or not t.preview for t in rows)
                        or [(t.start - 1, t.end - 1) for t in rows] != _episode_items(chapters[name].timeline)):
                    continue
                prefixes = [re.match(r"[0-9]{1,4}", normalize("NFKC", t.heading)) for t in rows]
                if not all(prefixes):
                    continue
                bases = {int(m[0]) - i for i, m in enumerate(prefixes)}
                if len(bases) > 2:
                    continue
                first = min(bases)
                if (first > 0 and sum(int(m[0]) == first + i for i, m in enumerate(prefixes)) >= len(rows) - 1
                        and all(m[0].startswith(str(first + i)) and (not t.episode or t.episode == first + i)
                                and len(t.heading) > len(m[0]) for i, (m, t) in enumerate(zip(prefixes, rows)))):
                    by_start = {t.start: first + i for i, t in enumerate(rows)}
                    menu_titles = tuple(replace(t, episode=number, episode_label=t.text[:len(str(number))],
                                                text=t.text[len(str(number)):].lstrip())
                                        if t.playlist == name and not t.episode and (number := by_start.get(t.start))
                                        else t for t in menu_titles)
        # Two versions of the first episode can share the printed
        # ordinal. Preserve both captions and cuts, but do not assign
        # the same integer twice to the clean-credit switches.
        if chapters and not switch and not index:
            for name in {t.playlist for t in menu_titles if t.start and t.episode}:
                rows = sorted((t for t in menu_titles if t.playlist == name and t.start), key=lambda t: t.start)
                if (len(rows) >= 4 and name in chapters and rows[0].episode == rows[1].episode
                        and rows[0].episode_label == rows[1].episode_label and rows[0].episode_label
                        and len({t.episode - i for i, t in enumerate(rows[1:])}) == 1
                        and len({t.text for t in rows}) == len(rows) and all(t.episode and t.usable and t.text for t in rows)
                        and all(a.end == b.start for a, b in zip(rows, rows[1:]))
                        and (*[t.start - 1 for t in rows], rows[-1].end - 1) == _chapter_pages(name, chapters[name], actions)):
                    lengths = [b - a for a, b in (chapters[name].timeline.chapter_range(t.start, t.end) for t in rows)]
                    if 600 * PTS_HZ <= min(lengths) and max(lengths[1:]) < lengths[0] <= 2 * min(lengths[1:]):
                        menu_titles = tuple(replace(t, episode=0, indexed=True) if t is rows[0] else t for t in menu_titles)
        # A grid can supply missing names but must never drive selection or NC extraction.
        if grids and not switch and not any(t.start for t in menu_titles):
            choices = tuple(dict.fromkeys(grids))
            if len({(t.playlist, t.start) for t in choices}) == len(choices):
                menu_titles += choices
        if chapters:
            shared = tuple(_shared_episode_titles(menu_titles, chapters, program_groups, groups, playlists))
            if not shared:
                shared = tuple(_subclip_episodes(menu_titles, chapters, actions))
            menu_titles += shared
            # The combined list can lack a chapter-menu button of its own.
            # Separate, numbered shortcuts identify it by exact source spans.
            if (not feature and not index and not switch and not sequences and len(shared) >= 2
                    and len({t.playlist for t in shared}) == 1 and shared[0].start == 1
                    and shared[-1].end == len(chapters[shared[0].playlist].timeline.marks) + 1
                    and all(t.episode and t.text and t.usable for t in shared)
                    and all(a.end == b.start and b.episode == a.episode + 1 for a, b in zip(shared, shared[1:]))):
                index = shared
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
        chapter_titles = tuple(_chapter_captions(chapters or {}, chapter_buttons, menu_titles, index_art=index_art))
        if linked_panels and chapters:
            chapter_titles += tuple(_combined_chapter_art(chapters, actions, chapter_titles))
        chapter_titles += tuple(_separate_chapter_art(chapters or {}, groups, chapter_titles))
        if not feature and not switch and not index and not sequences and startup and chapters:
            if mapped := _startup_chapter_art(chapters, startup, groups, chapter_titles):
                chapter_titles += mapped
                feature = mapped[0].playlist
        # These selectors double as chapter artwork. Keep the chapter
        # previews even when the complete index supplies episode boundaries.
        if chapters and not switch and not index:
            numbered = ()
            if not any(t.start for t in menu_titles):
                if len(thumbnail_rows) == 1:
                    name, rows = next(iter(thumbnail_rows.items()))
                    if name in chapters:
                        numbered = tuple(_episode_rows(chapters[name].timeline, rows))
                if not numbered:
                    numbered = _numbered_item_index(chapter_buttons, chapters, groups)
                if not numbered and len(short_grids) == 1:
                    numbered, = short_grids.values()
                if not numbered:
                    numbered = _shared_short_index(chapters, groups, chapter_titles)
                if not numbered and not feature and not sequences:
                    numbered = _short_program_index(chapters, startup, actions)
            elif feature:
                # A misread suffix inside one numbered button can look like
                # a heading for its entire row. Prefer a complete, aligned
                # item index when it contradicts that lone range.
                spans = [t for t in menu_titles if t.start]
                if len(spans) == 1 and spans[0].playlist == feature and spans[0].start > 1:
                    items = _numbered_item_index(chapter_buttons, chapters, groups)
                    if (items and items[0].playlist == feature and all(not t.text for t in items)
                            and any(t.start == spans[0].start and t.episode != spans[0].episode for t in items)):
                        numbered = items
            pair = None
            if not numbered and not any(t.start and (t.episode or t.indexed) for t in menu_titles):
                pair = parallel_chapters(chapters, groups, chapter_titles)
            if pair:
                numbered, count = pair
                name = numbered[0].playlist
                numbered += tuple(MenuTitle(name, "", i, i + 1, usable=False, indexed=True)
                                  for i in range(len(numbered) + 1, count + 1))
            if numbered and (pair or not feature or feature == numbered[0].playlist):
                index = numbered
                feature = index[0].playlist
                menu_titles = tuple(t for t in menu_titles if t.playlist != feature) + index
        # A much longer bonus program can be reachable only from a
        # secondary menu. First Play and a complete chapter-aligned index
        # on the top menu independently identify the shorter feature.
        if (not index and not switch and feature in startup and feature in jumps and feature in chapters
                and any(n in chapters and chapters[n].timeline.duration > chapters[feature].timeline.duration
                        for n in submenu_programs)):
            entries = sorted((t for t in menu_titles if t.playlist == feature and t.start), key=lambda t: t.start)
            spans = _episode_items(chapters[feature].timeline)
            if (len(entries) >= 2 and len(spans) == len(entries) and all(
                    t.usable and t.episode and t.start - 1 == start and t.end - 1 >= end and start in jumps[feature]
                    for t, (start, end) in zip(entries, spans))
                    and all(b.episode == a.episode + 1 and a.end == b.start for a, b in zip(entries, entries[1:]))):
                index = tuple(entries)
        if not menu_titles and not random_menus and (event := _menu_program_title(bdmv, main, pages, ocr)):
            menu_titles = (event,)
            if event.playlist in jumps:
                other = switched_playlist(pages, vm, top, entry.registers | {PSR + 6: int(menu)}, chapters, event.playlist)
                if other:
                    menu_titles += (replace(event, playlist=other),)
        if not switch and not index and playlists and chapters:
            pairs = interleaved_episodes(playlists, chapters, menu_titles, chapter_titles)
            if pairs and feature in ("", pairs[0][1].playlist):
                feature = pairs[0][1].playlist
                menu_titles = tuple(t for t in menu_titles if t.playlist != feature)
                menu_titles += tuple(t for _, regular, extra in pairs for t in (regular, extra))
                initial = entry.registers | {PSR + 6: int(menu)}
                track_buttons += episode_commentary_switch(pages, vm, top, initial, pairs, playlists)
        if not switch and feature in chapters and feature in jumps:
            alternate = switched_playlist(pages, vm, top, entry.registers | {PSR + 6: int(menu)}, chapters, feature)
            if alternate and not any(t.playlist == alternate for t in menu_titles + chapter_titles):
                menu_titles += tuple(replace(t, playlist=alternate) for t in menu_titles
                                     if t.playlist == feature and t.start)
                chapter_titles += tuple(replace(t, playlist=alternate) for t in chapter_titles if t.playlist == feature)
                if alternate not in labels:
                    menu_labels += ((alternate, "Alternate feature version"),)
        if playlists and chapters and not switch:
            if not sequences and not feature and not index:
                for cards, badges in _paged_programs(pages, chapters, ocr):
                    groups.append(tuple(name for name, _, _ in cards))
                    # Preserve only the counters actually printed on the cards.
                    counters = {cards[i][0]: line for i, line in badges.items()}
                    mapped = []
                    for title in menu_titles:
                        badge = counters.pop(title.playlist, None)
                        if badge and not title.start and not title.episode:
                            text = title.text.removeprefix(badge.text + " ")
                            title = replace(title, text=text, episode=int(badge.text), episode_label=badge.text)
                        mapped.append(title)
                    for name, badge in counters.items():
                        mapped.append(MenuTitle.from_ocr(name, "", badge.score, caption_preview([badge]),
                                                         episode=int(badge.text), episode_label=badge.text))
                    menu_titles = tuple(mapped)
            menu_titles += tuple(_indexed_short_titles(chapters, chapter_titles, menu_titles, actions))
            for edition, mapped in _episode_editions(tuple(sequences), chapters, playlists, menu_titles):
                sequences.append(edition)
                menu_titles = tuple(dict.fromkeys(menu_titles + mapped))
        # Only enrich a verified tab index. A partial set of readable
        # banners must never change its boundaries or remove a counter.
        if screen_titles:
            def with_banner(title):
                if not title.start or not title.episode or title.text or not title.usable:
                    return title
                span = title.start - 1, title.end - 1
                readings = screen_titles.get(title.playlist, {}).get(span, ())
                if len(readings) == 1:
                    banner, = readings
                    if (banner.usable and banner.text and banner.episode in (0, title.episode)
                            and not chapter_label(banner.text)):
                        return replace(title, text=banner.text, preview=banner.preview,
                                       confidence_percent=min(title.confidence_percent or 100, banner.confidence_percent))
                return title

            menu_titles = tuple(map(with_banner, menu_titles))
        return Navigation("" if random_menus else menu, tuple(dict.fromkeys(sequences)), tuple(dict.fromkeys(groups)),
                          feature=feature, random_menus=random_menus, episode_index=index[0].playlist if index else "",
                          first_play=startup, program=_menu_program(pages, startup), info=replace(info, buttons=actions),
                          menu_basis=basis, paged_stills=paged_stills,
                          chapter_titles=chapter_titles,
                          menu_labels=menu_labels, menu_titles=menu_titles, variant=variant,
                          track_buttons=track_buttons,
                          alternate=switch.alternate if switch else "")
    except (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError):
        return Navigation()
