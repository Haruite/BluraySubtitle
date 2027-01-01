"""Match episode presentations to their authored source intervals and menu controls."""

from collections import Counter
from dataclasses import dataclass, replace
import re
import struct
from unicodedata import normalize

from .chapter import PTS_HZ, source_ranges
from .hdmv import PSR
from .menu_text import _episode_number, credit_controls, menu_vocabulary
from .track_names import commentary


def _chapter_tables(registers, count):
    """Match a chapter total, an array of one-based starts and a parallel array of counts."""
    for base, total in registers.items():
        if base >= 4096 or total != count or registers.get(base + 1) != 1:
            continue
        starts = [1]
        while (value := registers.get(base + len(starts) + 1)) and starts[-1] < value <= total:
            starts.append(value)
        if len(starts) < 3 or value:
            continue
        counts = tuple(b - a for a, b in zip(starts, (*starts[1:], total + 1)))
        if any(base + len(starts) < k < 4096 and v == counts[0]
               and all(registers.get(k + i) == n for i, n in enumerate(counts))
               for k, v in registers.items()):
            yield base + 1, starts


def _chapter_choices(page, first, count):
    """Each visible choice must load a distinct table cell into the same GPR before branching."""
    buttons = {b["id"]: b for group in page["bogs"] for b in group["buttons"]}
    choices = {}
    for button in buttons.values():
        if not button.get("size") or button.get("destination"):
            continue
        commands = button["commands"]
        if len(commands) == 12:
            op, dst, src = struct.unpack(">III", commands)
            if op == 0x51c00003 and dst & PSR and not src:
                # SetButtonPage can dispatch the visible choice to a hidden button.
                hidden = buttons.get(dst & 0xffff)
                if hidden and not hidden.get("size"):
                    commands = hidden["commands"]
        for op, dst, src in struct.iter_unpack(">III", commands):
            if op in (0, 0x50400001) or op == 0x50000001 and src & PSR:
                continue
            if op == 0x50000001 and dst < 4096 and first <= src < first + count:
                choices.setdefault(dst, []).append((src, button))
            break
    for links in choices.values():
        if sorted(src for src, _ in links) == list(range(first, first + count)):
            yield tuple(button for _, button in sorted(links))


def chapter_table(pages, info, chapters):
    """Only trust a unique menu table covering an entire authored title at a regular cadence."""
    if len(info.titles) < 3 or not info.titles[1].route.registers:
        return None
    counts = Counter(len(ch.timeline.marks) for ch in chapters.values())
    targets = {}
    for t in info.titles[2:]:
        if len(t.route.names) == 1 and not t.route.uncertain:
            name, = t.route.names
            if name in chapters:
                targets.setdefault(len(chapters[name].timeline.marks), set()).add(name)
    evidence = []
    for count, names in targets.items():
        if len(names) != 1 or count < 3 or counts[count] != 1:
            continue
        name, = names
        timeline = chapters[name].timeline
        for first, starts in _chapter_tables(info.titles[1].route.registers, count):
            bounds = tuple(zip(starts, (*starts[1:], count + 1)))
            lengths = [end - start for start, end in (timeline.chapter_range(a, b) for a, b in bounds)]
            if min(lengths) < 120 * PTS_HZ or max(lengths) > min(lengths) * 1.12:
                continue
            for page in pages:
                for choices in _chapter_choices(page, first, len(starts)):
                    evidence.append((name, page, tuple(zip(bounds, choices))))
    if len(evidence) == 1:
        return evidence[0]


def parallel_chapters(chapters, groups, captions):
    """Match two numbered edits with the same fixed cut in each chapter."""
    pattern = menu_vocabulary().get("local_counter")
    if not pattern:
        return ()
    rows = {}
    for t in captions:
        if t.playlist not in chapters:
            continue
        if m := re.fullmatch(pattern, normalize("NFKC", t.text)):
            cell = replace(t, text=m[4] or "", episode=int(m[2]), episode_label=m[1], indexed=True)
        elif t.preview and not t.text:
            cell = replace(t, indexed=True, usable=False)
        else:
            continue
        rows.setdefault(t.playlist, {})[t.start] = cell
    matches = {}
    for group in groups:
        pair = rows.keys() & set(group)
        if len(pair) != 2:
            continue
        full, cut = sorted(pair, key=lambda n: chapters[n].timeline.duration, reverse=True)
        a, b = rows[full], rows[cut]
        if len(a) < 4 or a.keys() != b.keys() or sorted(a) != list(range(1, len(a) + 1)):
            continue
        entries = [a[i] for i in sorted(a)]
        counters = [t for t in (*entries, *b.values()) if t.episode]
        if (len({t.episode - t.start for t in counters}) != 1 or not entries[0].episode
                or len({t.episode_label[-1] for t in counters}) != 1
                or sum(t.usable and b[t.start].usable for t in entries) * 3 < 2 * len(entries)):
            continue
        lengths = []
        for name in (full, cut):
            clock = chapters[name].timeline
            times = clock.marks
            spans = [end - start for start, end in zip(times, (*times[1:], clock.duration))]
            if spans and spans[-1] <= 3 * PTS_HZ:
                spans.pop()
            if (not times or times[0] or not len(a) <= len(spans) <= len(a) + 2
                    or min(spans) < 60 * PTS_HZ or max(spans) > min(spans) * 1.25):
                break
            lengths.append(spans)
        if len(lengths) != 2 or len(lengths[0]) != len(lengths[1]):
            continue
        cuts = [long - short for long, short in zip(*lengths)]
        if min(cuts) < PTS_HZ or max(cuts) - min(cuts) > PTS_HZ:
            continue
        # A clipped multiline caption may expose only the same prefix
        # in several cells. Keep the ordinal and the original preview.
        repeated = Counter(t.text for t in entries)
        named = tuple(replace(t, text="" if repeated[t.text] > 1 else t.text) for t in entries)
        matches[full, cut] = named, len(cuts)
    return next(iter(matches.values())) if len(matches) == 1 else ()


def episode_edits(chapters, jumps, groups):
    """Match play-all cuts that skip portions of the same episodes in the same order."""
    versions = {}
    # A shortened play-all may have only one menu button beside the
    # regular version's episode index. Check its actual source joins.
    related = {n for group in groups if jumps.keys() & set(group) for n in group}
    for name in sorted(jumps.keys() | related):
        if name not in chapters:
            continue
        timeline = chapters[name].timeline
        items = source_ranges(chapters[name])
        if not items:
            continue
        # Ignore a short closing card after the last episode.
        _, end = timeline.trim_edges(0, timeline.duration)
        if end < timeline.duration:
            items = [item for item, interval in zip(items, timeline.items) if interval.start < end]
        # A cut may split an episode into several PlayItems on one clip clock.
        joins = [i for i, (clip, _, _) in enumerate(items) if not i or clip != items[i - 1][0]]
        clips = tuple(items[i][0] for i in joins)
        if len(set(clips)) != len(joins) or len(clips) < 2:
            continue
        starts = {timeline.items[i].start for i in joins}
        if name in jumps:
            if starts != {timeline.marks[i] for i in jumps[name] if 0 <= i < len(timeline.marks)}:
                continue
        elif not starts.issubset(timeline.marks):
            continue
        versions.setdefault(clips, {})[name] = items
    for clips, cuts in versions.items():
        if len(cuts) < 2:
            continue
        longest = max(chapters[n].timeline.duration for n in cuts)
        complete = [n for n in cuts if chapters[n].timeline.duration == longest and len(cuts[n]) == len(clips)]
        if len(complete) != 1:
            continue
        regular, = complete
        if regular not in jumps:
            continue
        full = {clip: (start, end) for clip, start, end in cuts[regular]}
        for other, parts in cuts.items():
            if other not in jumps and not any(regular in group and other in group for group in groups):
                continue
            if (chapters[other].timeline.duration < longest
                    and all(full[clip][0] <= start < end <= full[clip][1] for clip, start, end in parts)):
                yield regular, other


def switched_playlist(pages, vm, top, initial, chapters, feature):
    """A menu setting can redirect every chapter button to a different video cut."""
    choices = {}
    jumps = []
    for page in pages:
        for group in page["bogs"]:
            for button in group["buttons"]:
                chapter = button.get("chapter")
                if chapter and chapter[0] == feature:
                    jumps.append((page["id"], button, chapter[1]))
                elif not button.get("destination") and button.get("size"):
                    for op, register, value in struct.iter_unpack(">III", button["commands"]):
                        if op == 0x50400001 and register < PSR:
                            choices.setdefault(register, set()).add(value)
    if len({mark for _, _, mark in jumps}) < 2:
        return ""
    # Only try settings tested by the jump itself, with values supplied by the disc.
    registers = {reg for op, reg, _ in struct.iter_unpack(">III", jumps[0][1]["commands"])
                 if op >> 24 & 31 == 8 and reg in choices and len(choices[reg]) == 2}
    targets = set()
    timeline = chapters[feature].timeline
    for reg in registers:
        for value in choices[reg]:
            other = ""
            for page, button, mark in jumps:
                route = vm.trace(button["commands"], title=0, initial=initial | {reg: value},
                                 page=page, button=button["id"], stop=top, first=True)
                if route.uncertain or len(route.plays) != 1:
                    break
                play, = route.plays
                if play.playlist == feature or play.playlist not in chapters or other and other != play.playlist:
                    break
                other = play.playlist
                mapping = chapters[other].mark_chapters
                if play.mark is None or not 0 <= play.mark < len(mapping) or mapping[play.mark] != mark:
                    break
            else:
                alternate = chapters[other].timeline
                if alternate.duration == timeline.duration and alternate.marks == timeline.marks:
                    targets.add(other)
    return targets.pop() if len(targets) == 1 else ""


def interleaved_episodes(playlists, chapters, titles, captions):
    """Verify a play-all list alternating numbered episodes and named audio dramas."""
    vocab = menu_vocabulary()
    drama, episode = vocab.get("audio_drama"), vocab.get("episode")
    if not drama or not episode:
        return ()
    extras = [t for t in captions if t.usable and re.match(drama, normalize("NFKC", t.text), re.I)]
    if len(extras) < 2 or len({t.playlist for t in extras}) != 1:
        return ()
    name = extras[0].playlist
    main = playlists.get(name)
    if not main or name not in chapters or chapters[name].angle_count != 1:
        return ()
    chapter = chapters[name]
    count = len(extras) * 2
    tail = main.items[count:]
    # A final unmarked notice belongs to the last chapter until the edge probe verifies it.
    if (len(main.items) < count or sum(p.end - p.start for p in tail) > 30 * 45000
            or any(i >= count for i in chapter.mark_info)):
        return ()

    def identity(item):
        # The pop-up graphics can differ even when the program streams are identical.
        return (item.clip, item.stc, item.start, item.end,
                tuple(t for t in item.tracks if not t.slot.startswith("IG")))

    singles = {}
    for title in titles:
        pl = playlists.get(title.playlist)
        if (title.start or not title.usable or not pl or len(pl.items) != 1
                or pl.name not in chapters or chapters[pl.name].angle_count != 1):
            continue
        match = re.fullmatch(episode, title.text, re.I)
        if not match or not match[3] or commentary(title.text):
            continue
        number = _episode_number(match[1] or match[2])
        if number:
            singles.setdefault(identity(pl.items[0]), []).append(replace(
                title, text=match[3], episode=number, episode_label=title.text[:match.start(3)].strip()))

    pairs = []
    first = 1
    for i, extra in enumerate(sorted(extras, key=lambda t: t.start)):
        regular, bonus = main.items[2 * i:2 * i + 2]
        matches = singles.get(identity(regular), ())
        if len(matches) != 1:
            return ()
        single = matches[0]
        marks = chapter.mark_info.get(2 * i, [])
        if (len(marks) < 2 or marks[0] != regular.start or marks != chapters[single.playlist].mark_info.get(0)
                or chapter.mark_info.get(2 * i + 1) != [bonus.start] or extra.start != first + len(marks)
                or extra.end != extra.start + 1):
            return ()
        if pairs and single.episode != pairs[-1][1].episode + 1:
            return ()
        # Match the printed parent number without converting the fractional suffix to a float.
        label = re.sub(drama, "", normalize("NFKC", extra.text), flags=re.I)
        match = re.fullmatch(episode, label, re.I)
        if not match or _episode_number((match[1] or match[2]).partition(".")[0]) != single.episode:
            return ()
        original = [t for t in titles if t.playlist == name and t.start == first and t.usable and t.episode]
        if any(t.episode != single.episode or t.end != extra.start for t in original):
            return ()
        projected = replace(single, playlist=name, start=first, end=extra.start)
        pairs.append((single.playlist, projected, replace(extra, audio_drama=True)))
        first = extra.end
    return tuple(pairs)


def clean_episode_versions(index, titles, chapters):
    """Distinguish a full episode with uncredited sequences from a standalone OP or ED."""
    vocabulary = menu_vocabulary()
    pattern = vocabulary.get("episode")
    credits = [v for k, v in vocabulary.get("bonus_categories", {}).items() if k in ("opening", "ending")]
    if not pattern or not credits:
        return
    timeline = chapters[index[0].playlist].timeline
    episodes = {}
    for entry in index:
        start, end = timeline.chapter_range(entry.start, entry.end)
        episodes[entry.episode] = entry.text, end - start
    for title in titles:
        if title.start or not title.usable or title.playlist not in chapters:
            continue
        text = normalize("NFKC", title.text)
        match = re.fullmatch(pattern, text, re.I)
        if not match or commentary(text) or not any(re.search(p, text, re.I) for p in credits):
            continue
        name, length = episodes.get(_episode_number(match[1] or match[2]), ("", 0))
        if not length or abs(chapters[title.playlist].timeline.duration - length) > length * .1:
            continue
        # OCR can confuse single and double closing quotes. Repair only a
        # quoted title confirmed independently by the numbered episode menu.
        caption = title.text
        if name:
            caption = caption.replace(f"\u300c{name}\u300f", f"\u300c{name}\u300d")
            caption = caption.replace(f"\u300e{name}\u300d", f"\u300e{name}\u300f")
        yield title, replace(title, text=caption)


@dataclass(frozen=True)
class CreditSwitch:
    register: int
    # Each entry is the title number selected by register value zero or one.
    targets: tuple[int, int]
    on_target: int
    regular: str
    alternate: str
    episode: int


@dataclass(frozen=True)
class EpisodeVariant:
    regular: str
    alternate: str
    number: int
    chapter: int
    clips: tuple[str, str]
    window: tuple[int, int]
    title: str

    def default_selection(self, chapter):
        start, end = self.window
        return tuple(start <= tick < end for _, tick, _ in chapter.visible_marks())

    def selected_windows(self, chapter, selection):
        """Keep one SP per contiguous selection, using the exact replacement clip boundary."""
        if selection is None:
            return (self.window,)
        marks = list(chapter.visible_marks())
        windows = []
        first = None
        for index, (_, tick, _) in enumerate(marks):
            if not selection[index]:
                continue
            if first is None:
                first = tick if index else 0
            if index + 1 < len(marks) and selection[index + 1]:
                continue
            end = marks[index + 1][1] if index + 1 < len(marks) else chapter.timeline.duration
            # The next mark may fall several seconds into a shared end card.
            if tick < self.window[1] < end:
                end = self.window[1]
            if first < end:
                windows.append((first, end))
            first = None
        return tuple(windows)


def credit_switch(pages, first, titles, objects):
    """Follow only an explicit ON/OFF pair and its corresponding two-way JumpTitle."""
    if not isinstance(first, int) or first >= len(objects):
        return None
    initial = {}
    for op, dst, src in struct.iter_unpack(">III", objects[first]):
        if op != 0x50400001:
            break
        initial[dst] = src
    switches = set()
    for page in pages:
        # Without legible text the startup state still resolves the default
        # branch. An unnumbered choice is never sufficient to crop an SP.
        for episode, row in list(credit_controls(page.get("lines", ()))) or [(0, ())]:
            # Credit text and the ON and OFF buttons may be parts of the same OCR box.
            assignments = {}
            routes = set()
            for group in page["bogs"]:
                for b in group["buttons"]:
                    commands = list(struct.iter_unpack(">III", b["commands"]))
                    if not commands or not b.get("size"):
                        continue
                    op, register, value = commands[0]
                    width, height = b["size"]
                    if (op == 0x50400001 and value in (0, 1)
                            and any(c[0] == 0x31800004 for c in commands)
                            and (not row or any(b["y"] <= (l.top + l.bottom) / 2 < b["y"] + height
                                                and l.left < b["x"] + width and l.right > b["x"] for l in row))):
                        assignments.setdefault((register, value), set()).add(b["x"])
                    if len(commands) < 3:
                        continue
                    (test, reg, equal), (jump, yes, _), (other, no, _) = commands[-3:]
                    if (test == 0x48400200 and equal in (0, 1) and jump == other == 0x21810000
                            and all(c[0] == 0x50400001 and c[1] != reg for c in commands[:-3])):
                        routes.add((reg, (no, yes) if equal else (yes, no)))
            for reg, targets in routes:
                positions = sorted((next(iter(xs)), val) for (key, val), xs in assignments.items()
                                   if key == reg and len(xs) == 1)
                if len(positions) != 2 or positions[0][0] == positions[1][0]:
                    continue
                on, off = positions[0][1], positions[1][1]
                if not episode:
                    on = initial.get(reg)
                    if on not in (0, 1):
                        continue
                    off = 1 - on
                elif initial.get(reg) != on:
                    continue
                names = []
                for target in (targets[on], targets[off]):
                    obj = titles[target] if target < len(titles) else None
                    if not isinstance(obj, int) or obj >= len(objects):
                        break
                    playlists = {dst for op, dst, _ in struct.iter_unpack(">III", objects[obj])
                                 if op in (0x22800000, 0x42820000)}
                    if len(playlists) != 1:
                        break
                    names.append(f"{playlists.pop():05d}")
                if len(set(names)) == 2:
                    switches.add(CreditSwitch(reg, targets, targets[on], *names, episode))
    confirmed = {s for s in switches if s.episode}
    choices = confirmed or switches
    return choices.pop() if len(choices) == 1 else None


def replacement_episode(switch, captions, chapters, playlists):
    """Do not crop on OCR alone. Require matching chapters, timing and shared material."""
    a, b = switch.regular, switch.alternate
    if not all(name in chapters and name in playlists for name in (a, b)):
        return None
    regular, alternate = playlists[a], playlists[b]
    left, right = chapters[a].timeline, chapters[b].timeline
    if (left.marks != right.marks or len(regular.items) != len(alternate.items)
            or left.duration != right.duration or not left.marks):
        return None
    # The connection flag can change at a splice without changing any source samples.
    differences = [i for i, (x, y) in enumerate(zip(regular.items, alternate.items))
                   if x != replace(y, connection=x.connection)]
    if len(differences) != 1:
        return None
    index = differences[0]
    before, after = regular.items[index], alternate.items[index]
    part = right.items[index]
    if (before.clip == after.clip or before.angles or after.angles or part.start not in right.marks
            or part.end - part.start < 60 * PTS_HZ
            or not any(i != index and p.end - p.start >= 60 * PTS_HZ for i, p in enumerate(right.items))):
        return None
    first = right.marks.index(part.start) + 1
    match = [c for c in captions if c.playlist == a and c.start == first and c.episode == switch.episode]
    if len(match) != 1 or any(c.playlist == a and first < c.start <= len(left.marks)
                              and left.marks[c.start - 1] < part.end for c in captions):
        return None
    title = match[0]
    if not title.usable or title.end > len(right.marks) + 1 or right.marks[title.end - 2] >= part.end:
        return None
    return EpisodeVariant(a, b, switch.episode, first, (before.clip, after.clip),
                          (part.start, part.end), title.text)
