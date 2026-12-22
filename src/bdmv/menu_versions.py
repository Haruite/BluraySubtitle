"""Match a disc's credit selector to the exact replacement episode on its playlist clock."""

from dataclasses import dataclass, replace
import struct

from .chapter import PTS_HZ
from .menu_text import credit_controls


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
