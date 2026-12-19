"""Plan track edits once per timeline and publish a verified Blu-ray folder."""

from collections import Counter, defaultdict
from contextlib import suppress
from dataclasses import dataclass, replace
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import time

from src.bdmv import bdj
from src.bdmv.auxiliary import auxiliary_type, check_auxiliary
from src.bdmv.disc import Disc, Finding, Stream, read_disc
from src.bdmv.mpls import MPLS
from src.bdmv.textst import make_textst
from src.core import disc_files
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.domain.subtitles import SUBTITLE_EXTENSIONS
from src.domain.subtitles.disc_subtitles import clip_sup, pictures, srt_dialogues
from src.exports.utils import run_command_with_progress
from src.runtime import TaskCancelled
from .diy_audio import CONTAINERS, AudioEdit, MuxInput, audio_error, prepare_audio
from .diy import (
    DiyRequest, Preflight, TrackTarget, _read_position, _verify_snapshot, preflight, prepare_preflight,
    free_pg_pids, video_groups, video_timeline,
)


@dataclass(frozen=True)
class SubtitlePart:
    start: int
    end: int
    path: str | None  # None means an explicitly silent interval. A blank path is an error.
    delay_ms: int = 0


@dataclass(frozen=True)
class SubtitleEdit:
    names: tuple[str, ...]
    parts: tuple[SubtitlePart, ...]
    language: str = "zho"
    text: bool = False
    replace_slot: int = 0
    delete_slot: int = 0
    operation: int = 0
    append_position: int = 0

    def describe(self, target):
        numbers = defaultdict(list)
        for name, old, new in zip(self.names, target.original, target.output):
            slot = f"PG{old}" if old else ""
            if new and new != old:
                slot += (" → " if old else "") + f"PG{new}"
            numbers[slot].append(name)
        mapping = " · ".join(f"{', '.join(names)} {slot}" for slot, names in numbers.items())
        action = translate_text("Delete") if self.delete_slot else (
            translate_text("Replace") if self.replace_slot else translate_text("Add subtitle"))
        kind = "TextST" if target.pid == 0x1800 else "PGS"
        pid = f"0x{target.pid:04X}" if target.pid else "—"
        language = "" if self.delete_slot else f" · {self.language}"
        prefix = f"#{self.operation} · " if self.operation else ""
        return f"{prefix}{action} · {mapping} · {kind} · {pid}{language}"


@dataclass(frozen=True)
class AuthorRequest:
    scope: Preflight
    edits: tuple[SubtitleEdit, ...]
    destination: Path
    tool: str
    font: bytes
    font_directory: str
    animation_step: int
    inputs: tuple[tuple[Path, tuple[int, int]], ...]
    audio_edits: tuple[AudioEdit, ...] = ()
    ffmpeg: str = ""


def continuous_clock(playlist):
    # A single preloaded TextST clip cannot follow a jump in the video STC.
    return all(a.end == b.start for a, b in zip(playlist.items, playlist.items[1:]))


def _text_source(disc, names):
    """Only remove an isolated, trailing preloaded path. Other SubPath IDs must stay intact."""
    source = None
    for name in names:
        playlist = disc.playlists[name]
        if not playlist.subpaths or playlist.subpaths[-1][0] != 4:
            return None
        windows = playlist.subpaths[-1][1]
        if len(windows) != 1:
            return None
        clip = windows[0][0]
        if (source and source != clip or auxiliary_type(disc.clips.get(clip)) != "TextST"
                or not disc.references[clip].issubset(names) or clip in playlist.clips
                or any(w[0] == clip for _, paths in playlist.subpaths[:-1] for w in paths)):
            return None
        for item in playlist.items:
            tracks = [t for t in item.tracks if t.subpath == len(playlist.subpaths) - 1]
            if (len(tracks) != 1 or tracks[0].sources != (clip,) or tracks[0].pid != 0x1800
                    or not tracks[0].slot.startswith("PG") or tracks[0].stream.coding != 0x92):
                return None
        source = clip
    return source


@dataclass(frozen=True)
class SourceTrack:
    # Ordinals are local to each MPLS. Zero means this STN omits the track.
    slots: tuple[int, ...]
    pids: tuple[int, ...]
    languages: tuple[str, ...]
    formats: tuple[str, ...]
    restriction: str = ""
    shared: tuple[str, ...] = ()


def _track_format(stream):
    labels = {0x80: "LPCM", 0x81: "AC-3", 0x82: "DTS", 0x83: "TrueHD + AC-3", 0x84: "E-AC-3",
              0x85: "DTS-HD HRA", 0x86: "DTS-HD MA", 0x90: "PGS", 0x92: "TextST"}
    codec = labels.get(stream.coding, f"0x{stream.coding:02X}")
    # STN distinguishes mono/stereo/multichannel, not 5.1 from 7.1.
    channels = {1: "1ch", 3: "2ch", 6: "Multichannel"}.get(stream.audio_format, "")
    rate = {1: "48", 4: "96", 5: "192", 12: "48/192", 14: "48/96"}.get(stream.sample_rate, "")
    return " · ".join(filter(None, (codec, channels, rate and f"{rate} kHz")))


def track_sources(disc, names, *, audio=False):
    """Group stable physical tracks while preserving each playlist's own STN ordinals."""
    prefix = "A" if audio else "PG"
    clips = set().union(*(disc.playlists[name].clips for name in names))
    others = set().union(*(disc.references.get(c, ()) for c in clips)).difference(names)
    shared = defaultdict(set)
    for name in others:
        for item in disc.playlists[name].items:
            for track in item.tracks:
                if not clips.isdisjoint(track.sources):
                    shared[track.pid].add(name)

    text_source = None if audio else _text_source(disc, names)
    # Group by logical slot within a playlist, then by physical stream across
    # equivalent playlists. Never collapse two slots in one STN into one row.
    rows = {}
    for index, name in enumerate(names):
        items = disc.playlists[name].items
        occurrences = defaultdict(list)
        aliases = set()
        for item in items:
            counts = Counter(t.pid for t in item.tracks if item.clip in t.sources)
            for track in item.tracks:
                if track.slot.startswith(prefix):
                    slot = int(track.slot[len(prefix):])
                    occurrences[slot].append(track)
                    if counts[track.pid] > 1:
                        aliases.add(slot)
        for slot, tracks in sorted(occurrences.items()):
            first = tracks[0]
            key = first.pid, first.stream.coding, first.sources if first.subpath is not None else ()
            issue = ""
            if len(tracks) != len(items) or any(
                    t.pid != first.pid or t.stream.coding != first.stream.coding for t in tracks):
                key = frozenset((clip, t.pid, t.stream.coding) for t in tracks for clip in t.sources)
                issue = ("The audio slot is missing or changes PID or format between clips." if audio else
                         "The PG slot is missing or changes PID or format between clips.")
            elif slot in aliases:
                issue = "Multiple slots use this PID."
            elif audio:
                if any(t.subpath is not None for t in tracks) or not 0x1100 <= first.pid < 0x1120:
                    issue = "Only in-mux primary audio can be edited."
                elif any(disc.clips[c].pcr_pid == first.pid for c in clips if c in disc.clips):
                    issue = "This PID carries the program clock."
                elif shared[first.pid]:
                    issue = "Also used by unchecked playlists"
            elif first.stream.coding == 0x92:
                if not text_source or any(t.sources != (text_source,) for t in tracks):
                    issue = "TextST requires an isolated clip on the last SubPath."
            elif first.stream.coding != 0x90 or any(t.subpath is not None for t in tracks):
                issue = "Only in-mux PGS and isolated TextST can be edited."
            elif not MPLS.valid_pgs_pid(first.pid):
                issue = "Invalid PGS PID"
            elif shared[first.pid]:
                issue = "Also used by unchecked playlists"
            if key in rows and rows[key][0][index]:
                key = name, slot
            slots, entries, issues = rows.setdefault(key, ([0] * len(names), [], []))
            slots[index] = slot
            entries.extend(tracks)
            if issue:
                issues.append(issue)
    for slots, tracks, issues in sorted(rows.values(), key=lambda row: row[0][0] or 256):
        if not all(slots):
            issues.append("Not present in every selected playlist on this timeline.")
        pids = tuple(dict.fromkeys(t.pid for t in tracks))
        languages = tuple(dict.fromkeys(t.stream.language for t in tracks if t.stream.language))
        formats = tuple(dict.fromkeys(_track_format(t.stream) for t in tracks))
        users = tuple(sorted(set().union(*(shared[pid] for pid in pids))))
        yield SourceTrack(tuple(slots), pids, languages, formats, issues[0] if issues else "", users)


def replacement_slots(disc, names):
    """Only editable rows have a unique PID and a stable slot in every playlist."""
    return {track.slots[0]: (track.pids[0], track.slots) for track in track_sources(disc, names)
            if not track.restriction}


def _linked_menu(disc, names, changes, order=()):
    if set(names) != set(disc.linked_subtitles):
        raise ValueError(translate_text("Select all linked BD-J playlists together."))
    windows = {}
    expected = [(0x12a0 + i, lang) for i, lang in enumerate(("eng", "fra", "spa", "jpn"))]
    for name in names:
        cursor = 0
        for item in disc.playlists[name].items:
            window = cursor, item.stc, item.start, item.end
            pg = [(t.pid, t.stream.language) for t in item.tracks if t.slot.startswith("PG")]
            if pg != expected or windows.setdefault(item.clip, window) != window:
                raise ValueError(translate_text("Unexpected BD-J subtitle table."))
            cursor += item.end - item.start
    removed = {e.delete_slot for e in changes}
    fields = [field for i, field in enumerate(bdj.ORIGINAL, 1) if i not in removed]
    for edit in sorted(changes, key=lambda e: e.append_position):
        if edit.replace_slot or edit.delete_slot:
            continue
        if edit.language not in bdj.LANGUAGES:
            raise ValueError(translate_text("The BD-J subtitle table has no entry for {language}.").format(
                language=edit.language))
        fields.append(bdj.LANGUAGES[edit.language])
    if order:
        fields = [fields[i - 1] for i in order]
    if tuple(fields) != bdj.ORIGINAL:
        return tuple(fields)
    return None


@dataclass(frozen=True)
class SubtitleLimits:
    blocker: str
    detail: str
    append: str
    pgs: str
    text: str
    room: int
    free_pgs: int


def _pgs_restriction(disc, names):
    if any(disc.playlists[n].features.intersection({"Multi-angle", "Repeated clips"}) for n in names):
        return "PGS writing for multi-angle or repeated clips is unavailable."
    return ""


def subtitle_limits(disc, names):
    """Describe constraints that can be shown before selecting input files."""
    base = prepare_preflight(disc, names, "", additions={})
    issue = next((f for f in base.findings if f.blocking), None)
    blocker = issue.message if issue else ""
    if names[0] in disc.linked_subtitles:
        try:
            _linked_menu(disc, names, ())
        except ValueError as exc:
            blocker = str(exc)
    slots = [disc.playlists[n].next_pg_slots for n in names]
    append = blocker
    if not append and any(len(s) != 1 for s in slots):
        append = "Appending would give different PG numbers"
    pgs = _pgs_restriction(disc, names)
    text = ""
    if names[0] in disc.linked_subtitles or not continuous_clock(disc.playlists[names[0]]):
        text = "Video clock discontinuity. Use PGS for this playlist."
    room = 256 - max((max(s) for s in slots if s), default=256)
    return SubtitleLimits(blocker, issue.detail if issue else "", append, pgs, text, room,
                          0 if pgs else len(free_pg_pids(disc, base.clips)))


@dataclass(frozen=True)
class AudioLimits:
    blocker: str
    detail: str
    free: tuple[int, ...]
    counts: tuple[int, ...]


def audio_limits(disc, names):
    base = prepare_preflight(disc, names, "", additions={})
    issue = next((f for f in base.findings if f.blocking), None)
    reason = issue.message if issue else ""
    detail = issue.detail if issue else ""
    counts = []
    for name in names:
        playlist = disc.playlists[name]
        slots = {sum(t.slot.startswith("A") for t in item.tracks) for item in playlist.items}
        counts.append(max(slots, default=0))
        if reason:
            continue
        if name in disc.linked_subtitles:
            reason = "This BD-J menu links audio tracks to multiple playlist versions. Audio is read-only."
            detail = ", ".join(disc.linked_subtitles)
        elif any(i.mask & (1 << 42) for i in playlist.items):
            reason = "The disc restricts primary audio selection."
        elif playlist.features.intersection({"Multi-angle", "Repeated clips"}):
            reason = "Audio editing requires unique, single-angle clips."
        elif len(slots) != 1:
            reason = "The primary audio count changes between clips."
    used = set().union(*(disc.reserved.get(c, ()) for c in base.clips))
    free = tuple(pid for pid in range(0x1100, 0x1120) if pid not in used)
    return AudioLimits(reason, detail, free, tuple(counts))


def _plan_audio(scope, groups, edits, orders):
    disc = scope.disc
    scope.audio_orders = {name: tuple(order) for name, order in orders.items()}
    assignments = [None] * len(edits)
    for names, changes in groups.items():
        limits = audio_limits(disc, names)
        if limits.blocker:
            raise ValueError(translate_text(limits.blocker) + " · " + (limits.detail or names[0]))
        sources = {t.slots[0]: t for t in track_sources(disc, names, audio=True) if not t.restriction}
        originals = set()
        removed = [set() for _ in names]
        for _, edit in changes:
            slot = edit.replace_slot or edit.delete_slot
            if not slot:
                continue
            if slot not in sources or slot in originals or (edit.delete_slot and (edit.parts or edit.replace_slot)):
                raise ValueError(translate_text("This audio slot cannot be edited safely.") + f" · A{slot}")
            originals.add(slot)
            if edit.delete_slot:
                for deleted, number in zip(removed, sources[slot].slots):
                    deleted.add(number)
        additions = len(changes) - len(originals)
        if additions > len(limits.free):
            raise ValueError(translate_text("No common free audio PID."))
        for name, count, deleted in zip(names, limits.counts, removed):
            total = count + additions - len(deleted)
            if total < 1:
                raise ValueError(translate_text("Keep at least one primary audio track."))
            if total > 32 or (name in orders and sorted(orders[name]) != list(range(1, total + 1))):
                raise ValueError(translate_text("Invalid primary audio order or track count."))
            if name in orders:
                scope.findings.append(Finding("Audio order", " · ".join(f"A{i}" for i in orders[name]), name))
        added = 0
        pids = []
        for index, edit in sorted(changes, key=lambda pair: pair[1].append_position):
            slot = edit.replace_slot or edit.delete_slot
            if slot:
                pid = sources[slot].pids[0]
                original = sources[slot].slots
                output = tuple(0 if edit.delete_slot else s - sum(r < s for r in deleted)
                               for s, deleted in zip(original, removed))
            else:
                pid = limits.free[added]
                added += 1
                original = (0,) * len(names)
                output = tuple(n - len(deleted) + added for n, deleted in zip(limits.counts, removed))
            output = tuple(orders[n].index(s) + 1 if s and n in orders else s for n, s in zip(names, output))
            assignments[index] = TrackTarget(pid, original, output)
            pids.append(pid)
            for name, old, new in zip(names, original, output):
                labels = " → ".join(f"A{s}" for s in (old, new) if s)
                action = "Delete" if edit.delete_slot else "Replace" if old else "Add audio track"
                scope.findings.append(Finding(action, f"{labels} · 0x{pid:04X}", name))
        if pids:
            scope.audio_pids.update(dict.fromkeys(disc.playlists[names[0]].clips, tuple(pids)))
    scope.audio_targets = tuple(assignments)


def _edit_groups(disc, edits, orders, *, audio):
    groups = defaultdict(list)
    for index, edit in enumerate(edits):
        groups[edit.names].append((index, edit) if audio else edit)
    edited = tuple(n for group in groups for n in group)
    remaining = tuple(n for n in orders if n not in edited)
    names = edited + remaining
    if () in groups or len(names) != len(set(names)) or any(n not in disc.playlists for n in names):
        raise ValueError(translate_text("Check at least one available playlist."))
    for group in video_groups(disc, remaining):
        groups[group] = []
    if tuple(groups) != video_groups(disc, names):
        message = ("Identical video timelines must share one audio assignment." if audio else
                   "Identical video timelines must share one subtitle assignment.")
        raise ValueError(translate_text(message))
    return groups, names


def authoring_scope(disc: Disc, edits: tuple[SubtitleEdit, ...], pid_text: str, compatible=True, *,
                    pg_orders=None, audio_edits=(), audio_orders=None):
    """Plan both STN categories with one set of physical clips to inspect."""
    orders = {name: tuple(order) for name, order in (pg_orders or {}).items()}
    groups, names = _edit_groups(disc, edits, orders, audio=False)
    audio_orders = audio_orders or {}
    audio_groups, audio_names = _edit_groups(disc, audio_edits, audio_orders, audio=True)
    if not names and not audio_names:
        raise ValueError(translate_text("Check at least one available playlist."))
    slots, removed, additions, deltas = {}, {}, {}, {}
    menu = None
    for group, changes in groups.items():
        first = group[0]
        existing = [e.replace_slot or e.delete_slot for e in changes if e.replace_slot or e.delete_slot]
        if len(existing) != len(set(existing)):
            raise ValueError(translate_text("Each original subtitle can be replaced or deleted only once."))
        slots[group] = replacement_slots(disc, group) if existing else {}
        if (any(s not in slots[group] for s in existing)
                or any(e.delete_slot and (e.parts or e.replace_slot or e.text) for e in changes)
                or any(e.replace_slot and e.text != (slots[group][e.replace_slot][0] == 0x1800) for e in changes)):
            raise ValueError(translate_text("This subtitle slot cannot be edited safely."))
        texts = sum(e.text for e in changes)
        if texts:
            if first in disc.linked_subtitles or not continuous_clock(disc.playlists[first]):
                raise ValueError(translate_text("Video clock discontinuity. Use PGS for this playlist."))
            keeps_text = (not any(slots[group][s][0] == 0x1800 for s in existing)
                          and any(t.stream.coding == 0x92 for n in group for i in disc.playlists[n].items for t in i.tracks))
            if texts > 1 or keeps_text:
                raise ValueError(translate_text("Only one TextST track per playlist is supported. Use PGS for other tracks."))
        count = len(changes) - len(existing)
        additions[first] = count - sum(e.text and not e.replace_slot for e in changes)
        for i, name in enumerate(group):
            removed[name] = {slots[group][e.delete_slot][1][i] for e in changes if e.delete_slot}
            if count:
                deltas[name] = count - len(removed[name])
            if name in orders:
                numbers = disc.playlists[name].next_pg_slots
                if len(numbers) != 1 or sorted(orders[name]) != list(range(1, numbers[0] + count - len(removed[name]))):
                    raise ValueError(translate_text("Invalid subtitle order."))
        if first in disc.linked_subtitles:
            if len({orders.get(n, ()) for n in group}) != 1:
                raise ValueError(translate_text("Linked BD-J playlists must use the same subtitle order."))
            menu = _linked_menu(disc, group, changes, orders.get(first, ()))
    selected = tuple(dict.fromkeys((*names, *audio_names)))
    result = prepare_preflight(disc, selected, pid_text, additions=additions, slot_changes=deltas, compatible=compatible)
    if audio_groups:
        _plan_audio(result, audio_groups, audio_edits, audio_orders)
    result.pg_orders = orders
    for name, order in orders.items():
        if order != tuple(sorted(order)):
            result.findings.append(Finding("Subtitle order", " · ".join(f"PG{i}" for i in order), playlist=name))
    result.menu_fields = menu
    if menu is not None:
        result.findings.append(Finding("Rebuild the BD-J subtitle table and sign the output application",
                                       ", ".join(disc.linked_subtitles)))
    added, graphics = Counter(), Counter()
    # Allocate PIDs in insertion order. A drag only changes the final STN.
    targets = [None] * len(edits)
    for index, edit in sorted(enumerate(edits), key=lambda pair: pair[1].append_position):
        group = edit.names
        playlist = disc.playlists[group[0]]
        slot = edit.replace_slot or edit.delete_slot
        if slot:
            pid, original = slots[group][slot]
            output = tuple(0 if edit.delete_slot else s - sum(r < s for r in removed[n])
                           for n, s in zip(group, original))
        else:
            original = (0,) * len(group)
            output = tuple((disc.playlists[n].next_pg_slots or [0])[0] - len(removed[n]) + added[group] for n in group)
            added[group] += 1
            pid = 0x1800
            if not edit.text:
                pids = result.clip_pids.get(playlist.items[0].clip, ()) if playlist.items else ()
                pid = pids[graphics[group]] if len(pids) > graphics[group] else 0
                graphics[group] += 1
        if pid != 0x1800 and (slot or any(part.path for part in edit.parts)):
            issue = _pgs_restriction(disc, group)
            if issue:
                result.findings.append(Finding(issue, playlist=playlist.name, blocking=True))
        output = tuple(orders[n].index(s) + 1 if s and n in orders else s for n, s in zip(group, output))
        targets[index] = TrackTarget(pid, original, output)
    result.targets = tuple(targets)
    if result.blocked:
        result.candidate = None
    return result


def _check_output_location(disc, target):
    if not target.parent.is_dir() or (not disc.image and target.resolve().is_relative_to(disc.root.parent.resolve())):
        raise ValueError(translate_text("Choose a new folder outside the source disc under an existing directory."))


def _check_blockers(scope):
    issues = [f for f in scope.findings if f.blocking]
    if issues:
        raise ValueError("\n".join(" · ".join(filter(None, (f.playlist, f.clip, translate_text(f.message), f.detail)))
                                   for f in issues))


def plan_authoring(disc, edits, destination, *, pid_text="", font="", font_directory="", animation_step=1,
                   checked=None, compatible=True, pg_orders=None, audio_edits=(), audio_orders=None):
    if not destination or not str(destination).strip():
        raise ValueError(translate_text("Choose a new destination folder."))
    target = Path(destination).expanduser().absolute()
    if os.path.lexists(target):
        raise FileExistsError(translate_text("Output file already exists: {path}").format(path=target))
    _check_output_location(disc, target)
    if shutil.disk_usage(target.parent).free < disc.size:
        raise ValueError(translate_text("Not enough space for a full disc copy."))
    scope = authoring_scope(disc, edits, pid_text, compatible, pg_orders=pg_orders,
                           audio_edits=audio_edits, audio_orders=audio_orders)
    _check_blockers(scope)
    if scope.menu_fields is not None and find_spec("cryptography") is None:
        raise ValueError(translate_text("Install cryptography to rebuild the BD-J subtitle table."))
    if not 1 <= animation_step <= 12:
        raise ValueError(translate_text("The ASS animation step must be between 1 and 12 frames."))
    inputs = {}
    if audio_edits or any(t.pid != 0x1800 for t in scope.targets):
        if any(c in str(target.parent) + str(disc.root) for c in '"\n\r'):
            raise ValueError(translate_text("Unsupported character in the source or output path."))
    for edit in edits:
        p = disc.playlists[edit.names[0]]
        if edit.delete_slot:
            continue
        if not edit.language.isascii() or len(edit.language) != 3 or not edit.language.isalpha():
            raise ValueError(translate_text("Use a three-letter subtitle language code."))
        if not edit.parts or not any(part.path for part in edit.parts):
            raise ValueError(translate_text("Subtitle file is not selected"))
        end = 0
        for part in edit.parts:
            if not end <= part.start < part.end <= p.duration * 2:
                raise ValueError(translate_text("Invalid or overlapping episode intervals in {name}.").format(name=p.name))
            end = part.end
            if part.path is None:
                continue
            file = Path(part.path)
            if not file.is_file() or file.suffix.lower() not in (('.srt',) if edit.text else SUBTITLE_EXTENSIONS):
                raise ValueError(translate_text("Missing or incompatible subtitle file: {path}").format(path=file))
            if file.suffix.lower() != '.sup' and not edit.text:
                require_tool_path("LIBASS_PATH")
                if font_directory and not Path(font_directory).is_dir():
                    raise NotADirectoryError(font_directory)
            inputs[file] = disc_files.signature(file)
    ffmpeg = ""
    for edit in audio_edits:
        if error := audio_error(edit, disc.playlists[edit.names[0]]):
            raise ValueError(f"MPLS {edit.names[0]} · A #{edit.operation} · {error}")
        for part in edit.parts:
            file = Path(part.path)
            if not file.is_file() or disc_files.signature(file) != part.track.stamp:
                raise ValueError(translate_text("Input changed during DIY: {path}").format(path=file))
            if not ffmpeg and file.suffix.lower() in CONTAINERS:
                ffmpeg = require_tool_path("FFMPEG_PATH")
            inputs[file] = part.track.stamp
    font_data = b""
    if any(edit.text for edit in edits):
        if isinstance(font, bytes):
            font_data = font
        elif font and Path(font).is_file():
            inputs[Path(font)] = disc_files.signature(font)
            font_data = Path(font).read_bytes()
        if font_data[:4] not in (b'OTTO', b'\0\1\0\0', b'true'):
            raise ValueError(translate_text("Choose a scalable TextST font in Blu-ray DIY settings."))
    tool = require_tool_path("TS_MUXER_PATH")
    if (checked and checked.disc is disc and not checked.blocked and checked.tool == tool
            and checked.compatible == compatible
            and checked.verified == len(scope.check_clips)
            and checked.deep_reports and set(checked.deep_reports) == set(scope.check_clips)):
        for name, pids in (*scope.clip_pids.items(), *scope.audio_pids.items()):
            report = checked.deep_reports[name]
            if set(pids).intersection((report.get('pmtPid'), report.get('pcrPid'))):
                raise ValueError(translate_text("Requested PID already in use"))
        scope.deep_reports = checked.deep_reports
        scope.verified = checked.verified
        scope.tool = tool
    return AuthorRequest(scope, edits, target, tool, font_data, font_directory, animation_step, tuple(inputs.items()),
                         audio_edits, ffmpeg)


def _geometry(mpls):
    videos = [i["STNTable"]["PrimaryVideoStreamEntries"] for i in mpls.data["PlayList"]["PlayItems"]]
    if not all(videos):
        raise ValueError(translate_text("No video in {file}").format(file=mpls.filename))
    formats = {(v[0]["StreamAttributes"]["VideoFormat"], v[0]["StreamAttributes"]["FrameRate"]) for v in videos}
    if len(formats) != 1:
        raise ValueError(translate_text("Video format changes within the playlist."))
    fmt, rate = formats.pop()
    canvas = {1: (720, 480), 2: (720, 576), 3: (720, 480), 4: (1920, 1080),
              5: (1280, 720), 6: (1920, 1080), 7: (720, 576), 8: (1920, 1080)}
    fps = {1: (24000, 1001), 2: (24, 1), 3: (25, 1), 4: (30000, 1001), 6: (50, 1), 7: (60000, 1001)}
    if fmt not in canvas or rate not in fps:
        raise ValueError(f"VideoFormat {fmt}, FrameRate {rate}")
    return *canvas[fmt], fps[rate]


def _map_parts(edit, geometry, work, font_dir, animation_step, cancel, report):
    for index, part in enumerate(edit.parts, 1):
        cancel()
        if part.path is None:
            continue
        path = Path(part.path)
        report(index, len(edit.parts), path.name)
        offset = part.start + part.delay_ms * 90
        last_update = time.monotonic()

        def rendering(done, total, jobs):
            nonlocal last_update
            if not done:
                print(translate_text("Rendering PGS with {jobs} workers").format(jobs=jobs), flush=True)
            elif done == total or time.monotonic() - last_update >= 0.1:
                report(index, len(edit.parts), path.name, done / total)
                last_update = time.monotonic()

        data = srt_dialogues(path) if edit.text else pictures(
            path, *geometry, work, font_dir, cancel, animation_step, rendering)
        kept = 0
        clipped = 0
        try:
            for event in data:
                cancel()
                a, b = event[:2] if edit.text else (event.start, event.end)
                start, end = max(part.start, offset + a), min(part.end, offset + b)
                if start != offset + a or end != offset + b:
                    clipped += 1
                if start < end:
                    kept += 1
                    yield (start, end, event[2]) if edit.text else replace(event, start=start, end=end)
        except (ValueError, OSError, RuntimeError) as error:
            raise ValueError(f"MPLS {edit.names[0]} · {path.name} · {error}") from error
        if not kept:
            raise ValueError(translate_text("No subtitles within the assigned interval: {path}").format(path=path))
        if clipped:
            print(translate_text("{path} · {count} subtitle events clipped to the selected range.").format(
                path=path, count=clipped), flush=True)


def _split_pictures(disc, playlist, events):
    # SUP times are relative to CLPI start. tsMuxeR adds that origin exactly once.
    cursor = 0
    for item in playlist.items:
        end = cursor + 2 * (item.end - item.start)
        origin = disc.clips[item.clip].windows[item.stc][0]
        shift = 2 * (item.start - origin) - cursor
        yield item.clip, [
            replace(pic, start=max(pic.start, cursor) + shift, end=min(pic.end, end) + shift)
            for pic in events if pic.start < end and pic.end > cursor
        ]
        cursor = end


def _run_clip_mux(tool, meta, media, pids, size, extra_size, cancel_event, progress):
    # --bdmv-clip writes the M2TS, closes it, writes its CLPI, then reads the entire M2TS back.
    # It only prints a percentage at the end, so count each pass as half the clip's work.
    label = f"tsMuxeR · {media.name} · " + ", ".join(f"0x{pid:04X}" for pid in pids)
    clpi = media.with_suffix(".clpi")
    source = os.path.realpath(media)
    phase = f"{label} · " + translate_text("Muxing")
    print(phase, flush=True)
    progress(0, phase)
    started = last_log = time.monotonic()
    verifying = False
    value = 0

    def poll(process):
        nonlocal verifying, phase, value, last_log
        now = time.monotonic()
        if not verifying and clpi.is_file():
            verifying = True
            phase = f"{label} · " + translate_text("Verifying written clip")
            value = 500
            last_log = 0
        try:
            written = media.stat().st_size
        except OSError:
            # The child may still be opening the file or removing it after an error.
            written = None
        if verifying:
            offset = _read_position(process, source, prior_bytes=size + extra_size)
            base, length = 500, written
        else:
            offset, base, length = written, 0, size
        if offset is not None and length:
            value = max(value, base + min(499, offset * 500 // length))
            detail = translate_text("Clip {percent:.1f}%").format(percent=value / 10)
        else:
            detail = f"{now - started:.1f} s"
        message = f"{phase} · {detail}"
        progress(value, message)
        if now - last_log >= 1:
            print(message, flush=True)
            last_log = now

    return run_command_with_progress(
        [tool, str(meta), str(media.parent)], progress_pattern=r'(\d{1,3}(?:\.\d+)?)% complete',
        progress=None, cancel_event=cancel_event, on_poll=poll, log_template='tsMuxer command: {command}',
    )


def _write_clip(tool, path, changes, work, before, cancel_event, progress, compatible=True):
    out = work / path.stem
    options = "MUXOPT --bdmv-clip --preserve-es --keep-source-pids"
    if not compatible:
        options += " --clip-profile=software"
    retained = [t for t in before["tracks"] if t["pid"] not in changes]
    lines = [options] + [f'auto, "{path}", track={t["pid"]}' for t in retained]
    additions = {pid: data for pid, data in changes.items() if data is not None}
    extra_size = 0
    for pid, track in additions.items():
        codec = {0x90: "S_HDMV/PGS", 0x81: "A_AC3", 0x82: "A_DTS"}[track.coding]
        shift = f", timeshift={track.shift_ms}ms" if track.shift_ms else ""
        lines.append(f'{codec}, "{track.path}", lang={track.language}, output-pid=0x{pid:04x}{shift}')
        extra_size += track.path.stat().st_size
    # An existing destination makes tsMuxeR write to a hidden subdirectory until it commits.
    # Keep the meta file beside the fresh destination so the actual output is visible while writing.
    meta = work / (path.stem + ".meta")
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    media = out / (path.stem + ".m2ts")
    result = _run_clip_mux(tool, meta, media, changes, before["packetCount"] * 192, extra_size,
                           cancel_event, progress)
    if result.returncode:
        detail = result.stderr or result.stdout or str(result.returncode)
        if not compatible and "Unknown clip profile" in detail:
            raise ValueError(translate_text("Update tsMuxeR to use the software playback profile."))
        if "Insufficient bandwidth" in detail and any(t.audio_format for t in additions.values()):
            raise RuntimeError(translate_text(
                "Insufficient transport capacity for the selected tracks in {clip}."
            ).format(clip=path.name) + " · " + detail.strip())
        if "Insufficient bandwidth" in detail:
            raise RuntimeError(translate_text(
                "Insufficient subtitle bandwidth in {clip}. For animated ASS, increase the animation step in DIY settings."
            ).format(clip=path.name))
        raise RuntimeError(f"{path.name} · {detail.strip()}")
    after = json.loads(media.with_suffix('.json').read_text(encoding='utf-8-sig'))
    tracks = {t["pid"]: t for t in after["tracks"]}
    if (after["status"] not in ("success", "warning") or not after["deep"] or after.get("error")
            or any(before[k] != after[k] for k in ("startPts", "endPts", "entryPoints"))
            or set(tracks) != {t["pid"] for t in retained} | set(additions)
            or any(tracks[pid]["codingType"] != t.coding or not tracks[pid]["pesCount"] or (
                t.audio_format and (tracks[pid]["pesCount"] != t.frames
                                    or tracks[pid]["firstPts"] != before["startPts"] + t.shift_ms * 90
                                    or tracks[pid]["latePackets"]))
                   for pid, t in additions.items())):
        raise ValueError(translate_text("Clip verification failed: {path}").format(path=path))
    for t in retained:
        if any(t[k] != tracks[t["pid"]][k] for k in (
                "sha256", "pesHeadersSha256", "firstPts", "lastPts", "pesCount", "codingType")):
            raise ValueError(translate_text("Clip verification failed: {path}").format(path=path))
    if after.get("warnings"):
        print(path.name, after["warnings"], flush=True)
    return media, media.with_suffix(".clpi")


def _files(disc, image, cancel):
    """Keep the navigation tree, including empty directories and certificate files."""
    def visit(folder):
        cancel()
        if image:
            children = image.entries(folder)
        else:
            children = ((path, path.is_dir()) for path in folder.iterdir())
        for path, directory in children:
            cancel()
            if not image and (path.is_symlink() or not (directory or path.is_file())):
                raise ValueError(translate_text("Unsupported disc entry: {path}").format(path=path))
            yield path, directory
            if directory:
                yield from visit(path)

    for folder in (disc.root, disc.root.parent / 'CERTIFICATE'):
        if disc_files.isdir(folder):
            yield folder, True
            yield from visit(folder)


def _free_id(used):
    for index in range(100000):
        name = f"{index:05}"
        if name not in used:
            used.add(name)
            return name
    raise ValueError(translate_text("No unused disc file number remains."))


def _put(folder, name, data, backup=False):
    paths = [folder / name]
    if backup:
        paths.append(folder / 'BACKUP' / name)
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as f:
            f.write(data)


def _check_inputs(request, cancel_event):
    _verify_snapshot(request.scope.disc, cancel_event)
    for path, stamp in request.inputs:
        if disc_files.signature(path) != stamp:
            raise ValueError(translate_text("Input changed during DIY: {path}").format(path=path))
    if os.path.lexists(request.destination):
        raise FileExistsError(translate_text("Output file already exists: {path}").format(path=request.destination))


def _write_playlists(scope, folder, playlists, audio):
    disc = scope.disc
    for name, changes in playlists.items():
        relative = f"PLAYLIST/{name}.mpls"
        raw = disc_files.read_bytes(disc.root / relative)
        # Descending original ordinals keep lower slots valid after removal.
        # Append in PID allocation order before applying the requested STN permutation.
        changes.sort(key=lambda c: (-c[0], c[1].append_position))
        for slot, edit, pid, clip in changes:
            raw = MPLS.with_subtitle(raw, pid, edit.language, text_clip=clip if edit.text else "",
                                     replace_slot=slot if edit.replace_slot else 0,
                                     delete_slot=slot if edit.delete_slot else 0)
        if name in scope.pg_orders:
            raw = MPLS.with_subtitle_order(raw, scope.pg_orders[name])
        if name in audio or name in scope.audio_orders:
            changes = audio[name]
            changes.sort(key=lambda c: -c[0])
            raw = MPLS.with_audio(raw, changes, scope.audio_orders.get(name, ()))
        _put(folder, relative, raw, True)


def _verify_disc(scope, output, playlists, audio, cancel):
    new = read_disc(output, cancel, lambda *_: None)
    disc = scope.disc
    if (new.playlists.keys() != disc.playlists.keys()
            or any(f.blocking and f not in disc.findings for f in new.findings)
            or any(new.playlists[n] != disc.playlists[n] for n in scope.related)):
        raise ValueError(translate_text("The output disc failed structural verification."))
    checked = set()
    for name, changes in playlists.items():
        original = disc.playlists[name]
        updated = new.playlists[name]
        if video_timeline(updated) != video_timeline(original):
            raise ValueError(f"MPLS {name} IN/OUT")
        for old, item in zip(original.items, updated.items):
            expected = [(t.pid, t.stream, t.sources) for t in old.tracks if t.slot.startswith("PG")]
            for slot, edit, pid, clip in changes:
                source = clip or item.clip
                if edit.delete_slot and clip:
                    expected.pop(slot - 1)
                    if clip in new.clips or clip in new.media:
                        raise ValueError(f"MPLS {name} · TextST {clip}")
                    continue
                physical = new.clips[source].streams.get(pid)
                transport = new.transport.get(source, {}).get(pid)
                if edit.delete_slot:
                    expected.pop(slot - 1)
                    if physical or transport:
                        raise ValueError(f"MPLS {name} · {source} · CLPI/PMT 0x{pid:04X}")
                    continue
                stream = Stream(0x92 if clip else 0x90, edit.language)
                if physical != stream or not transport or transport.coding != stream.coding:
                    raise ValueError(f"MPLS {name} · {source} · CLPI/PMT 0x{pid:04X}")
                if slot:
                    expected[slot - 1] = pid, stream, (source,)
                else:
                    expected.append((pid, stream, (source,)))
                if clip and clip not in checked:
                    with new.media[clip].open("rb") as f:
                        check_auxiliary(f, new.clips[clip], lambda _: cancel())
                    checked.add(clip)
            if name in scope.pg_orders:
                expected = [expected[slot - 1] for slot in scope.pg_orders[name]]
            if expected != [(t.pid, t.stream, t.sources) for t in item.tracks if t.slot.startswith("PG")]:
                raise ValueError(f"MPLS {name} · {item.clip} · STN")

            expected = [(t.pid, t.stream, t.sources) for t in old.tracks if t.slot.startswith("A")]
            for slot, pid, stream in audio.get(name, ()):
                physical = new.clips[item.clip].streams.get(pid)
                transport = new.transport.get(item.clip, {}).get(pid)
                if (physical != stream or (transport and transport.coding) != (stream and stream.coding)
                        or (transport and transport.language and transport.language != stream.language)):
                    raise ValueError(f"MPLS {name} · {item.clip} · CLPI/PMT 0x{pid:04X}")
                if stream is None:
                    expected.pop(slot - 1)
                elif slot:
                    expected[slot - 1] = pid, stream, (item.clip,)
                else:
                    expected.append((pid, stream, (item.clip,)))
            if name in scope.audio_orders:
                expected = [expected[slot - 1] for slot in scope.audio_orders[name]]
            if expected != [(t.pid, t.stream, t.sources) for t in item.tracks if t.slot.startswith("A")]:
                raise ValueError(f"MPLS {name} · {item.clip} · STN (A)")


def author_disc(request: AuthorRequest, cancel_event, progress, checked=None):
    """Only publish the sibling work tree after successful read-back and snapshot checks."""
    scope = request.scope
    disc = scope.disc

    def cancel():
        if cancel_event.is_set():
            raise TaskCancelled()

    def stage(value, name):
        cancel()
        print(name, flush=True)
        progress(value, 1000, name)

    _check_inputs(request, cancel_event)
    for edit, assignment in zip(request.edits, scope.targets):
        print(edit.describe(assignment), flush=True)
    for finding in scope.findings:
        if finding.message in ("Audio order", "Add audio track", "Replace", "Delete"):
            print(translate_text("MPLS {name} · {action} · {details}").format(
                name=finding.playlist, action=translate_text(finding.message), details=finding.detail), flush=True)
    if not scope.compatible:
        print(translate_text("Software playback · transport ceiling 256 Mbit/s"), flush=True)
    if scope.deep_reports:
        print(translate_text("Reusing DIY deep check · {root} · {count} clips").format(
            root=disc.root, count=scope.verified), flush=True)
    else:
        scope = preflight(DiyRequest(scope, request.tool), cancel_event,
                          lambda n, total, name: progress(n * 350 // total, 1000, name))
        if checked:
            checked(scope)
    _check_blockers(scope)
    if not scope.deep_reports or scope.verified != len(scope.check_clips):
        raise ValueError(translate_text("DIY preflight failed. Check the source report."))
    target = request.destination
    with TemporaryDirectory(dir=target.parent, prefix=".bluraysub-diy-") as scratch, \
            disc_files.session(disc.image) as image:
        work = Path(scratch)
        folder = work / "output" / "BDMV"
        media = folder / "STREAM"
        media.mkdir(parents=True)
        inventory = list(_files(disc, image, cancel))
        used = {p.stem for p, _ in inventory if p.suffix.lower() in ('.clpi', '.m2ts')}
        font_ids = {path.stem for path, _ in inventory if path.suffix.lower() == '.otf'}
        font_id = _free_id(font_ids) if any(edit.text for edit in request.edits) else ""
        if font_id:
            _put(folder, f"AUXDATA/{font_id}.otf", request.font, True)
        if scope.menu_fields is not None:
            stage(350, translate_text("Rebuild the BD-J subtitle table and sign the output application"))
            jar, cert = bdj.update_menu(disc_files.read_bytes(disc.root / bdj.JAR), scope.menu_fields)
            _put(folder, bdj.JAR, jar, True)
            _put(folder.parent / "CERTIFICATE", "app.discroot.crt", cert, True)
        playlists = defaultdict(list)
        for name, order in scope.pg_orders.items():
            playlists[name] = []
            print(translate_text("MPLS {name} · Subtitle order · {order}").format(
                name=name, order=", ".join(f"PG{i}" for i in order)), flush=True)
        jobs = defaultdict(dict)
        audio = defaultdict(list)
        for name in scope.audio_orders:
            playlists[name] = []
        edit_count = len(request.edits) + len(request.audio_edits)
        removed_files = set()
        for number, (edit, assignment) in enumerate(zip(request.edits, scope.targets)):
            cancel()
            first = edit.names[0]
            playlist = disc.playlists[first]
            mpls = disc.root / 'PLAYLIST' / (first + '.mpls')
            pid = assignment.pid
            clip = ""
            if pid == 0x1800:
                clip = _text_source(disc, edit.names) if edit.replace_slot or edit.delete_slot else _free_id(used)
            for name, slot in zip(edit.names, assignment.original):
                playlists[name].append((slot, edit, pid, clip))
            if edit.delete_slot:
                if clip:
                    removed_files.update((disc.media[clip], disc.root / f"CLIPINF/{clip}.clpi",
                                          disc.root / f"BACKUP/CLIPINF/{clip}.clpi"))
                    continue
                for name in edit.names:
                    for item in disc.playlists[name].items:
                        jobs[item.clip][pid] = None
                continue
            geometry = None if edit.text else _geometry(MPLS(mpls))

            def render_status(index, count, filename, fraction=0):
                value = 350 + int(100 * (number + (index - 1 + fraction) / count) / edit_count)
                label = f"MPLS {first} · {index}/{count} · {filename}"
                if fraction:
                    progress(value, 1000, f"{label} · PGS {fraction:.1%}")
                else:
                    stage(value, label)

            events = list(_map_parts(edit, geometry, work, request.font_directory, request.animation_step, cancel, render_status))
            if clip:
                original = disc_files.read_bytes(mpls)
                start = playlist.items[0].start
                data, clpi = make_textst(events, start, start + playlist.duration, edit.language, font_id, original[4:8])
                _put(folder, f"STREAM/{clip}.m2ts", data)
                _put(folder, f"CLIPINF/{clip}.clpi", clpi, True)
            else:
                for name in edit.names:
                    for stem, frames in _split_pictures(disc, disc.playlists[name], events):
                        if pid in jobs[stem]:
                            continue
                        sup = work / f"{stem}-{pid:04x}.sup"
                        with sup.open("xb") as f:
                            f.write(clip_sup(frames, *geometry))
                        jobs[stem][pid] = MuxInput(edit.language, sup)
            del events
        # The visible order is a permutation applied after deletion and insertion.
        audio_rows = sorted(zip(request.audio_edits, scope.audio_targets),
                            key=lambda pair: pair[0].append_position)
        for number, (edit, assignment) in enumerate(audio_rows, len(request.edits)):
            playlist = disc.playlists[edit.names[0]]
            pid = assignment.pid
            stream = None
            cursor = 0
            for i, item in enumerate(playlist.items):
                cancel()
                if edit.delete_slot:
                    jobs[item.clip][pid] = None
                    continue
                part = edit.parts[i]
                row = number + i / len(playlist.items)
                label = f"MPLS {playlist.name} · {item.clip} · 0x{pid:04X} · {Path(part.path).name} · #{part.track.index}"
                stage(350 + int(100 * row / edit_count), label)
                last_log = time.monotonic()

                def extraction_progress(fraction):
                    nonlocal last_log
                    value = 350 + int(100 * (row + fraction / len(playlist.items)) / edit_count)
                    message = f'{label} · {translate_text("Extracting external audio")} · {fraction:.1%}'
                    progress(value, 1000, message)
                    if time.monotonic() - last_log >= 1:
                        print(message, flush=True)
                        last_log = time.monotonic()

                # Convert the playlist position to a shift relative to CLPI's physical presentation start.
                window = disc.clips[item.clip].windows[item.stc]
                origin = cursor - 2 * (item.start - window[0])
                prepared = prepare_audio(part, edit.language, origin, work / f"{item.clip}-{pid:04x}",
                                         request.ffmpeg, cancel_event, cancel, extraction_progress)
                current = Stream(prepared.coding, edit.language, prepared.audio_format, 1)
                if stream and stream != current:
                    raise ValueError(translate_text("All episodes of an audio track must use the same codec and channel layout."))
                stream = current
                jobs[item.clip][pid] = prepared
                cursor += 2 * (item.end - item.start)
            for name, slot in zip(edit.names, assignment.original):
                playlists.setdefault(name, [])
                audio[name].append((slot, pid, stream))
        _write_playlists(scope, folder, playlists, audio)
        total = max(disc.size, 1)
        done = 0

        def transfer(amount, label):
            cancel()
            progress(450 + min(535, (done + amount) * 535 // total), 1000, label)

        for stem, changes in jobs.items():
            def mux_progress(value, label):
                transfer(disc.sizes[stem] * value // 1000, label)

            m2ts, clpi = _write_clip(request.tool, disc.media[stem], changes, work, scope.deep_reports[stem],
                                     cancel_event, mux_progress, scope.compatible)
            m2ts.rename(media / m2ts.name)
            _put(folder, f"CLIPINF/{stem}.clpi", clpi.read_bytes(), True)
            done += disc.sizes[stem]
        label = translate_text("Copying unchanged disc files")
        stage(450 + done * 535 // total, label)
        changed = {p for p in folder.parent.rglob('*') if p.is_file()}
        for path, directory in inventory:
            cancel()
            out = folder.parent / path.relative_to(disc.root.parent)
            if directory:
                out.mkdir(exist_ok=True)
            elif out not in changed and path not in removed_files:
                size = disc_files.getsize(path)
                with disc_files.open_binary(path) as src, out.open('xb') as dst:
                    while block := src.read(4 * 1024 * 1024):
                        cancel()
                        dst.write(block)
                        done += len(block)
                        transfer(0, label)
                    if dst.tell() != size:
                        raise OSError(str(path))
        stage(990, translate_text("Verifying output playlists and tracks"))
        _verify_disc(scope, folder, playlists, audio, cancel)
        if scope.menu_fields is not None:
            for root, relative, data in ((folder, bdj.JAR, jar),
                                         (folder.parent / "CERTIFICATE", "app.discroot.crt", cert)):
                if any((parent / relative).read_bytes() != data for parent in (root, root / "BACKUP")):
                    raise ValueError(translate_text("The output disc failed structural verification."))
        _check_inputs(request, cancel_event)
        cancel()
        folder.parent.rename(target)
    message = translate_text("Blu-ray DIY completed: {path}").format(path=target)
    print(message, flush=True)
    progress(1000, 1000, message)
    return target


@dataclass(frozen=True)
class RejectedDisc:
    disc: Disc
    reason: str


@dataclass(frozen=True)
class DiscBatch:
    destination: Path
    volumes: tuple[tuple[str, AuthorRequest | RejectedDisc], ...]


@dataclass(frozen=True)
class DiscBatchResult:
    destination: Path | None
    completed: int
    failures: tuple[str, ...]

    def summary(self):
        message = translate_text("Blu-ray DIY finished. {completed} discs completed, {failed} failed.").format(
            completed=self.completed, failed=len(self.failures))
        return f"{message}\n{self.destination}" if self.destination else message

    def report(self):
        return "\n\n".join((self.summary(), *self.failures))


def plan_batch(requests):
    """Keep input order and disc numbers, including discs rejected before the worker starts."""
    if not requests:
        raise ValueError(translate_text("Check at least one available playlist."))
    ready = [r for r in requests if isinstance(r, AuthorRequest)]
    if len(requests) == 1 and ready:
        return ready[0]
    volumes = []
    for index, request in enumerate(requests, 1):
        disc = request.disc if isinstance(request, RejectedDisc) else request.scope.disc
        root = disc.image or disc.root.parent
        name = root.stem if disc.image else root.parent.name if root.name.upper() == "BDROM" else root.name
        volumes.append((f"{index:02d} - {name}", request))
    if not ready:
        failures = tuple(f"{name} · {r.reason}" for name, r in volumes)
        raise ValueError(DiscBatchResult(None, 0, failures).report())
    target = ready[0].destination
    if any(r.destination != target for r in ready):
        raise ValueError(translate_text("Choose a new destination folder."))
    for request in requests:
        if isinstance(request, RejectedDisc):
            _check_output_location(request.disc, target)
    if shutil.disk_usage(target.parent).free < sum(r.scope.disc.size for r in ready):
        raise ValueError(translate_text("Not enough space for a full disc copy."))
    return DiscBatch(target, tuple(volumes))


def author_batch(batch, cancel_event, progress, checked=None):
    """Publish verified volumes independently. Only the current volume owns temporary files."""
    target = batch.destination
    total = sum(max(1, r.scope.disc.size) for _, r in batch.volumes if isinstance(r, AuthorRequest))
    done = completed = 0
    failures = []
    if cancel_event.is_set():
        raise TaskCancelled()
    target.mkdir()
    try:
        for index, (name, request) in enumerate(batch.volumes, 1):
            if cancel_event.is_set():
                raise TaskCancelled()
            prefix = f"{index}/{len(batch.volumes)} · "
            print(prefix + name, flush=True)
            if isinstance(request, RejectedDisc):
                reason = request.reason
            else:
                size = max(1, request.scope.disc.size)

                def report(value, count, label):
                    progress(done + size * value // count, total, prefix + label)

                try:
                    author_disc(replace(request, destination=target / name), cancel_event, report, checked)
                except (OSError, ValueError, RuntimeError, LookupError, OverflowError, struct.error) as error:
                    reason = str(error) or type(error).__name__
                else:
                    completed += 1
                    reason = ""
                done += size
            if reason:
                failure = f"{name} · {reason}"
                failures.append(failure)
                print(failure, flush=True)
                progress(done, total, prefix + translate_text("Disc failed"))
        if cancel_event.is_set():
            raise TaskCancelled()
    finally:
        if not completed:
            # Never remove files added by another process.
            with suppress(OSError):
                target.rmdir()

    result = DiscBatchResult(target if completed else None, completed, tuple(failures))
    print(result.report(), flush=True)
    progress(total, total, result.summary())
    return result
