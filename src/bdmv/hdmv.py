"""Bounded analysis of HDMV navigation instructions. No media or application is executed."""
from collections import Counter
from dataclasses import dataclass, field
from struct import iter_unpack
from typing import NamedTuple

from src.core.disc_options import PlayerPreferences


PSR = 1 << 31
UINT_MAX = (1 << 32) - 1


def _initial(preferences):
    # The initial interactive graphics stream and angle are both one-based.
    # A later SetStream can replace either value before a menu jump.
    registers = {PSR: 1, PSR + 3: 1}
    for number, code in enumerate((preferences.audio, preferences.subtitle, preferences.menu, preferences.country), 16):
        if code:
            registers[PSR + number] = int.from_bytes(code.encode("ascii"), "big")
    if preferences.region:
        registers[PSR + 20] = {"A": 1, "B": 2, "C": 4}[preferences.region]
    return registers


class Playback(NamedTuple):
    playlist: str
    item: int | None = None
    mark: int | None = None
    audio: int | None = None
    subtitle: int | None = None
    angle: int | None = None


@dataclass(frozen=True)
class Route:
    plays: tuple[Playback, ...] = ()
    registers: dict = field(default_factory=dict, compare=False, repr=False)
    uncertain: bool = False
    disabled: frozenset[int] = frozenset()
    continuation: tuple[int, int] | None = field(default=None, compare=False, repr=False)
    alternatives: frozenset[Playback] = field(default=frozenset(), compare=False, repr=False)

    @property
    def names(self):
        return tuple(dict.fromkeys(p.playlist for p in self.plays))


class _Bits(NamedTuple):
    """Masks of bits that must be set and bits that may be set in one GPR."""
    ones: int
    possible: int


def _bits(value):
    if isinstance(value, _Bits):
        return value
    return _Bits(0, UINT_MAX) if value is None else _Bits(value, value)


def _calculate(op, left, right):
    if op == 1:
        return right
    if op in (6, 7) and right == 0:
        return UINT_MAX
    if not isinstance(left, int) or not isinstance(right, int):
        # A menu can set one flag in an otherwise unknown GPR and test it
        # through a mask. AND, OR and fixed bit operations preserve bit inclusion.
        if op in (9, 10) or (op in (12, 13, 14, 15) and isinstance(right, int)):
            a, b = _bits(left), _bits(right)
            ones = _calculate(op, a.ones, b.ones)
            possible = _calculate(op, a.possible, b.possible)
            return ones if ones == possible else _Bits(ones, possible)
        return None
    if op == 3:
        return min(UINT_MAX, left + right)
    if op == 4:
        return max(0, left - right)
    if op == 5:
        return min(UINT_MAX, left * right)
    if op == 6:
        return left // right
    if op == 7:
        return left % right
    if op == 9:
        return left & right
    if op == 10:
        return left | right
    if op == 11:
        return left ^ right
    if op == 12:
        return left | (1 << right) if right < 32 else left
    if op == 13:
        return left & ~(1 << right) if right < 32 else left
    if op == 14:
        return (left << right) & UINT_MAX if right < 32 else 0
    if op == 15:
        return left >> right if right < 32 else 0
    return None  # Random numbers and unsupported operations cannot decide a playlist.


def _system(op, flags, dst, src, registers, disabled, read):
    if op in (1, 6):
        # Each stream operand packs two independent immediates or GPR numbers.
        def part(word, immediate, shift, mask=4095):
            field = (word >> shift) & 4095
            value = field if immediate else read(field)
            return None if value is None else value & mask

        if op == 6:
            previous = registers.get(PSR + 14)
            video = part(dst, flags & 128, 0, 255) if dst & PSR else None
            audio = part(src, flags & 64, 16, 255) if src & PSR else None
            size = part(dst, flags & 128, 16, 15) if dst & 0x800000 else None
            if previous is not None:
                if not dst & PSR:
                    video = previous >> 8 & 255
                if not src & PSR:
                    audio = previous & 255
                if not dst & 0x800000:
                    size = previous >> 24 & 15
            registers[PSR + 14] = None if None in (video, audio, size) else (
                (dst & 0x40000000) << 1 | (src & 0x40000000) | size << 24 | video << 8 | audio)
            pg = registers.get(PSR + 2)
            if pg is not None:
                secondary = part(src, flags & 64, 0) if src & 0x8000 else pg >> 16 & 4095
                registers[PSR + 2] = None if secondary is None else (
                    (src & 0x6000) << 17 | secondary << 16 | pg & 4095)
            return
        if dst & PSR:
            registers[PSR + 1] = part(dst, flags & 128, 16)
        if src & PSR:
            registers[PSR] = part(src, flags & 64, 16, 255)
        if src & 0x8000:
            registers[PSR + 3] = part(src, flags & 64, 0, 255)
        current = registers.get(PSR + 2)
        number = part(dst, flags & 128, 0) if dst & 0x8000 else current
        registers[PSR + 2] = None if number is None else (
            (dst & 0x4000) << 17 | ((current or 0) & 0x7ffff000) | (number & 4095))
    elif op == 3:
        for number, word, flag, mask in ((10, dst, 128, 65535), (11, src, 64, 255)):
            if word & PSR:
                value = word if flags & flag else read(word & 4095)
                registers[PSR + number] = None if value is None else value & mask
    elif op in (4, 5):
        button = dst if flags & 128 else read(dst)
        if button is not None:
            if op == 5:
                disabled.add(button)
            else:
                disabled.discard(button)
    elif op == 2:
        registers[PSR + 9] = None


def _random_retries(code, pc, register, limit):
    """Skip side-effect-free redraws without choosing a random result."""
    # RND writes a value in 1..limit. A comparison followed by a jump
    # back to the draw can only reject that value. Keep the result unknown.
    first = pc
    excluded = set()
    while pc + 1 < len(code):
        check, jump = code[pc:pc + 2]
        if (check[:5] != (0x48, 0x40, 2, 0, register) or jump[:4] != (0x20, 0x81, 0, 0)
                or jump[4] >= first or any(op != (0, 0, 0, 0, 0, 0) for op in code[jump[4]:first - 1])):
            break
        if 1 <= check[5] <= limit:
            excluded.add(check[5])
        pc += 2
    return pc if len(excluded) < limit else first


def _conditional_moves(code, pc, source):
    """Combine a run of comparisons that only overwrite one independent GPR."""
    # Chapter ranges can be decoded by a series of tests on the same
    # unknown PSR. Only the last executed Move survives. Preserve each
    # possible result and the path where no assignment executes.
    target = None
    values = set()
    start = pc
    while pc + 1 < len(code) and pc - start < 62:
        test, move = code[pc:pc + 2]
        if (test[:2] != (0x48, 0x40) or not 1 <= test[2] <= 7 or test[4] != source
                or move[:4] != (0x50, 0x40, 0, 1) or move[4] >= 4096 or move[4] == source
                or target is not None and move[4] != target):
            break
        target = move[4]
        values.add(move[5])
        pc += 2
    if pc - start >= 4:
        return pc, target, values


def _optional_stream(code, pc, registers, read):
    """Merge a conditional SetStream that rejoins the next instruction."""
    if pc >= len(code) or code[pc][:4] != (0x20, 0x81, 0, 0):
        return False
    target = code[pc][4]
    if target + 1 >= len(code) or code[target + 1][:5] != (0x20, 0x81, 0, 0, pc + 1):
        return False
    op, flags, _, action, dst, src = code[target]
    if op != 0x51 or action != 1:
        return False
    # Neither branch can affect the chapter register. Discard only
    # the stream preferences that differ between the two paths.
    changed = registers.copy()
    _system(action, flags, dst, src, changed, set(), read)
    for key in (PSR, PSR + 1, PSR + 2, PSR + 3):
        if changed.get(key) != registers.get(key):
            registers[key] = None
    return True


class HDMV:
    """Follow calls, branches and player state, keeping only facts shared by possible paths."""

    def __init__(self, titles, objects, preferences=PlayerPreferences(), check=None):
        self.titles = titles
        self.objects = [tuple(iter_unpack(">BBBBII", obj)) for obj in objects]
        self.initial = _initial(preferences)
        self.check = check
        self.budget = 500_000

    def trace(self, entry, *, title=None, initial=None, button=None, page=None, stop=None, first=False, reset=False,
              resume=None, page_focus=None, stop_playlists=()):
        if isinstance(entry, bytes):
            commands = tuple(iter_unpack(">BBBBII", entry))
            entry = -1
        else:
            commands = ()
        if not isinstance(entry, int) or not self.budget:
            return Route(uncertain=True)
        values = self.initial | (initial or {})
        for key, value in ((4, title), (10, button), (11, page)):
            if value is not None:
                values[PSR + key] = value
        # Unknown comparisons fork. Each branch has its own register file, call stack and history.
        pending = [(entry, 0, values, (), (), set(), Counter())]
        results = []
        steps = 0
        while pending:
            obj, pc, regs, stack, plays, disabled, visits = pending.pop()

            def read(key, partial=False):
                value = regs.get(key, 0 if (first or reset) and key < 4096 else None)
                return None if not partial and isinstance(value, _Bits) else value

            uncertain = False
            continuation = None
            while True:
                if not -1 <= obj < len(self.objects):
                    uncertain = True
                    break
                code = self.objects[obj] if obj >= 0 else commands
                if pc >= len(code):
                    break
                if self.check and steps % 256 == 0:
                    self.check()
                if not self.budget or steps >= 8192 or len(stack) >= 16:
                    return Route(uncertain=True)
                self.budget -= 1
                steps += 1
                visits[obj, pc] += 1
                if visits[obj, pc] > 12 or len(plays) >= 64:
                    uncertain = True
                    break
                opcode, flags, compare, action, dst, src = code[pc]
                pc += 1
                group, branch = opcode & 31, flags & 15
                left = dst if flags & 128 else read(dst, group == 16)
                right = src if flags & 64 else read(src, group == 16)
                if group == 8:
                    test = compare & 15
                    if not 1 <= test <= 7:
                        uncertain = True
                        break
                    # A register compared with itself has a known result,
                    # even when its value is unknown. Authoring tools use
                    # this for unconditional jumps and disabled branches.
                    if not flags & 0xc0 and dst == src:
                        left = right = 0
                    if left is None or right is None:
                        if _optional_stream(code, pc, regs, read):
                            pc += 1
                            continue
                        if left is None and (moves := _conditional_moves(code, pc - 1, dst)):
                            pc, target, values = moves
                            if len(pending) + len(results) + len(values) > 31:
                                return Route(uncertain=True)
                            for value in values:
                                pending.append((obj, pc, regs | {target: value}, stack, plays,
                                                disabled.copy(), visits.copy()))
                            continue
                        if len(pending) + len(results) >= 31:
                            return Route(uncertain=True)
                        pending.append((obj, pc + 1, regs.copy(), stack, plays, disabled.copy(), visits.copy()))
                    elif not (False, right & ~left == 0, left == right, left != right, left >= right,
                              left > right, left <= right, left < right)[test]:
                        pc += 1
                elif group == 16 and not flags & 128 and dst < 4096:
                    if action == 2 and not flags & 64 and src < 4096:
                        regs[dst], regs[src] = right, left
                    else:
                        regs[dst] = _calculate(action & 31, left, right)
                        if action == 8 and flags & 64 and right:
                            pc = _random_retries(code, pc, dst, right)
                elif group == 17:
                    if action not in range(1, 12):
                        uncertain = True
                        break
                    _system(action, flags, dst, src, regs, disabled, read)
                    if action == 3 and obj == -1:
                        # SetButtonPage without an explicit focus selects the
                        # destination page's default, not the previous button.
                        target = regs.get(PSR + 11)
                        if page_focus and src & PSR and not dst & PSR and target != page:
                            regs[PSR + 10] = page_focus(target, regs.get(PSR + 10))
                        break
                elif group == 0:
                    if branch == 1 and left is not None:
                        pc = left
                    elif branch:
                        uncertain = branch != 2
                        break
                elif group == 1 and branch == 4:
                    if not stack:
                        break
                    obj, pc, saved = stack[-1]
                    stack = stack[:-1]
                    regs.update(saved)
                elif group == 1 and branch <= 3 and left is not None:
                    if branch in (2, 3):
                        stack += ((obj, pc, {PSR + k: read(PSR + k) for k in (4, 5, 6, 7, 8, 10, 11)}),)
                    if branch in (1, 3):
                        target = self.titles[left] if left < len(self.titles) else None
                        regs[PSR + 4] = left
                    else:
                        target = left
                    if not isinstance(target, int):
                        uncertain = True
                        break
                    if target == stop:
                        break
                    obj, pc = target, 0
                elif group == 2:
                    if branch == 3:
                        # TerminatePL in a menu returns control to the suspended MovieObject.
                        if obj == -1 and resume is not None:
                            obj, pc = resume
                            continue
                        break
                    if branch in (4, 5):
                        left, right, branch = read(PSR + 6), left, branch - 3
                    if left is None or left > 99999 or branch > 2:
                        uncertain = True
                        break
                    pg = read(PSR + 2)
                    play = Playback(f"{left:05d}", right if branch == 1 else None, right if branch == 2 else None,
                                    read(PSR + 1), pg & 4095 if pg is not None and pg & PSR else None, read(PSR + 3))
                    if play in plays:
                        break
                    # A chaptered Play All can revisit the same dispatcher
                    # for every episode. Limit loops between playback steps,
                    # while the overall play and instruction limits still apply.
                    visits.clear()
                    plays += (play,)
                    regs[PSR + 6] = left
                    regs[PSR + 7] = play.item if branch else 0
                    regs[PSR + 5] = regs[PSR + 8] = None
                    if first or obj == -1 or play.playlist in stop_playlists:
                        if obj >= 0 and not stack:
                            continuation = obj, pc
                        break
                else:
                    uncertain = True
                    break
            # Only resolved integers may leave the instruction trace.
            for key, value in regs.items():
                if isinstance(value, _Bits):
                    regs[key] = None
            results.append(Route(plays, regs, uncertain, frozenset(disabled), continuation))
        if len(results) == 1:
            return results[0]
        prefix = []
        for choices in zip(*(r.plays for r in results)):
            if len({p.playlist for p in choices}) != 1:
                break
            prefix.append(Playback(*(v[0] if len(set(v)) == 1 else None for v in zip(*choices))))
        shared = {}
        for key in set().union(*(r.registers for r in results)):
            options = {r.registers.get(key, 0 if (first or reset) and key < 4096 else None) for r in results}
            shared[key] = options.pop() if len(options) == 1 else None
        uncertain = any(r.uncertain or r.plays != tuple(prefix) for r in results)
        positions = {r.continuation for r in results}
        # A menu can lead to either its program or a notice. Preserve
        # complete single-play alternatives without assuming a player setting.
        alternatives = frozenset()
        if not prefix and all(not r.uncertain and len(r.plays) == 1 for r in results):
            alternatives = frozenset(r.plays[0] for r in results)
        return Route(tuple(prefix), shared, uncertain, frozenset.intersection(*(r.disabled for r in results)),
                     positions.pop() if len(positions) == 1 else None, alternatives)
