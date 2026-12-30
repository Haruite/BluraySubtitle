"""Plan track edits once per timeline and publish a verified Blu-ray folder."""

from collections import Counter, defaultdict
from contextlib import suppress
from dataclasses import dataclass, replace
from importlib.util import find_spec
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import time

from src.bdmv import bdj
from src.bdmv.auxiliary import auxiliary_type, check_auxiliary
from src.bdmv.disc import PMT_REPEAT, Disc, Finding, Stream, read_disc
from src.bdmv.mpls import MPLS
from src.bdmv.textst import make_textst
from src.core import disc_files
from src.core.ass_style import SrtStyle
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.domain.subtitles.disc_subtitles import clip_sup, pictures, srt_dialogues
from src.exports.utils import run_command_with_progress
from src.runtime import TaskCancelled
from .disc_errors import diy_finding
from .diy_menu import menu_impact
from .diy_output import compare, package_iso, require_space, space_estimate
from .diy_streams import plan_streams
from .diy_audio import AudioEdit, MuxInput, audio_windows, prepare_audio
from .diy_inputs import capture_inputs, inspect_inputs, video_geometry
from .diy import (
    DiyRequest, Preflight, TrackTarget, _read_position, _verify_snapshot, preflight, prepare_preflight,
    continuous_clock, free_pids, pgs_restriction, tool_signature, video_groups, video_timeline,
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


@dataclass(frozen=True)
class AuthorRequest:
    scope: Preflight
    edits: tuple[SubtitleEdit, ...]
    destination: Path
    tool: str
    font: bytes
    animation_step: int
    inputs: tuple[tuple[Path, tuple[int, int]], ...]
    audio_edits: tuple[AudioEdit, ...] = ()
    ffmpeg: str = ""
    output_mode: str = "folder"
    peak_bytes: int = 0
    retained_bytes: int = 0


def _text_source(disc, names):
    """Only detach a trailing preloaded path. Other SubPath IDs must stay intact."""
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
                or clip in playlist.clips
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
    """Match physical references across playlists and retain local STN ordinals."""
    prefix = "A" if audio else "PG"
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
            key = frozenset((clip, t.pid, t.stream.coding) for t in tracks for clip in t.sources)
            if name in disc.linked_subtitles and not audio:
                key = first.pid, first.stream.coding
            issue = ""
            if len(tracks) != len(items) or any(t.stream.coding != first.stream.coding for t in tracks):
                issue = ("The audio slot is missing or changes format between clips." if audio else
                         "The PG slot is missing or changes format between clips.")
            elif slot in aliases:
                issue = "Multiple slots use this PID."
            elif audio:
                if any(t.subpath is not None or not 0x1100 <= t.pid < 0x1120 for t in tracks):
                    issue = "Only in-mux primary audio can be edited."
                elif any(disc.clips[c].pcr_pid == t.pid for t in tracks for c in t.sources if c in disc.clips):
                    issue = "This PID carries the program clock."
            elif first.stream.coding == 0x92:
                if not text_source or any(t.sources != (text_source,) for t in tracks):
                    issue = "TextST requires an isolated clip on the last SubPath."
            elif first.stream.coding != 0x90 or any(t.subpath is not None for t in tracks):
                issue = "Only in-mux PGS and isolated TextST can be edited."
            elif any(not MPLS.valid_pgs_pid(t.pid) for t in tracks):
                issue = "Invalid PGS PID"
            elif any(disc.clips[c].pcr_pid == t.pid for t in tracks for c in t.sources if c in disc.clips):
                issue = "This PID carries the program clock."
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
        users = tuple(sorted(set().union(*(disc.track_references.get((clip, t.pid), ())
                                           for t in tracks for clip in t.sources)).difference(names)))
        yield SourceTrack(tuple(slots), pids, languages, formats, issues[0] if issues else "", users)


def replacement_slots(disc, names):
    """The first PID discriminates TextST. Each physical source PID is resolved during planning."""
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


def subtitle_limits(disc, names):
    """Describe constraints that can be shown before selecting input files."""
    base = prepare_preflight(disc, names)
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
    pgs = pgs_restriction(disc, names)
    text = ""
    if names[0] in disc.linked_subtitles or not continuous_clock(disc.playlists[names[0]]):
        text = "Video clock discontinuity. Use PGS for this playlist."
    room = 256 - max((max(s) for s in slots if s), default=256)
    return SubtitleLimits(blocker, issue.detail if issue else "", append, pgs, text, room,
                          0 if pgs else min((len(free_pids(disc, c)) for c in base.clips), default=0))


@dataclass(frozen=True)
class AudioLimits:
    blocker: str
    detail: str
    free: int
    counts: tuple[int, ...]


def audio_limits(disc, names):
    base = prepare_preflight(disc, names)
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
    free = min((len(free_pids(disc, c, audio=True)) for c in base.clips), default=0)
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
        for name, count, deleted in zip(names, limits.counts, removed):
            total = count + additions - len(deleted)
            if total < 1:
                raise ValueError(translate_text("Keep at least one primary audio track."))
            if total > 32 or (name in orders and sorted(orders[name]) != list(range(1, total + 1))):
                raise ValueError(translate_text("Invalid primary audio order or track count."))
            if name in orders:
                scope.findings.append(Finding("Audio order", " · ".join(f"A{i}" for i in orders[name]), name))
        added = 0
        for index, edit in sorted(changes, key=lambda pair: pair[1].append_position):
            slot = edit.replace_slot or edit.delete_slot
            if slot:
                pid = sources[slot].pids[0]
                original = sources[slot].slots
                output = tuple(0 if edit.delete_slot else s - sum(r < s for r in deleted)
                               for s, deleted in zip(original, removed))
            else:
                pid = 0
                added += 1
                original = (0,) * len(names)
                output = tuple(n - len(deleted) + added for n, deleted in zip(limits.counts, removed))
            output = tuple(orders[n].index(s) + 1 if s and n in orders else s for n, s in zip(names, output))
            assignments[index] = TrackTarget(pid, original, output)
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
    for group in groups:
        if len(video_groups(disc, group)) != 1:
            raise ValueError(translate_text("Only identical video timelines can share an assignment."))
    return groups, names


def authoring_scope(disc: Disc, edits: tuple[SubtitleEdit, ...], *, compatible=True,
                    pg_orders=None, audio_edits=(), audio_orders=None):
    """Plan both STN categories with one set of physical clips to inspect."""
    orders = {name: tuple(order) for name, order in (pg_orders or {}).items()}
    groups, names = _edit_groups(disc, edits, orders, audio=False)
    audio_orders = audio_orders or {}
    audio_groups, audio_names = _edit_groups(disc, audio_edits, audio_orders, audio=True)
    if not names and not audio_names:
        raise ValueError(translate_text("Check at least one available playlist."))
    slots, removed, deltas = {}, {}, {}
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
    result = prepare_preflight(disc, selected, slot_changes=deltas, compatible=compatible)
    result.write_playlists = selected
    result.edits = tuple(edits)
    result.audio_edits = tuple(audio_edits)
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
    added = Counter()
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
            pid = 0x1800 if edit.text else 0
        if pid != 0x1800 and (slot or any(part.path for part in edit.parts)):
            issue = pgs_restriction(disc, group)
            if issue:
                result.findings.append(Finding(issue, playlist=playlist.name, blocking=True))
        output = tuple(orders[n].index(s) + 1 if s and n in orders else s for n, s in zip(group, output))
        target = targets[index] = TrackTarget(pid, original, output)
        if slot and pid == 0x1800:
            target.text_source = _text_source(disc, group)
    result.targets = tuple(targets)
    plan_streams(result, edits, result.targets, audio=False)
    plan_streams(result, audio_edits, result.audio_targets, audio=True)
    menu_impact(result)
    return result


def _check_output_location(disc, target):
    if not target.parent.is_dir() or (not disc.image and target.resolve().is_relative_to(disc.root.parent.resolve())):
        raise ValueError(translate_text("Choose a new folder outside the source disc under an existing directory."))


def _check_blockers(scope):
    issues = [f for f in scope.findings if f.blocking]
    if issues:
        raise ValueError("\n".join(" · ".join(filter(None, (f.playlist, f.clip, translate_text(f.message), f.detail)))
                                   for f in issues))


def plan_authoring(disc, edits, destination, *, font="", font_directory="", animation_step=1, srt_style=SrtStyle(),
                   checked=None, compatible=True, pg_orders=None, audio_edits=(), audio_orders=None,
                   output_mode="folder"):
    if not destination or not str(destination).strip():
        raise ValueError(translate_text("Choose a new destination folder."))
    target = Path(destination).expanduser().absolute()
    if os.path.lexists(target):
        raise FileExistsError(translate_text("Output file already exists: {path}").format(path=target))
    _check_output_location(disc, target)
    if output_mode not in ("folder", "iso"):
        raise ValueError(translate_text("Invalid disc output mode."))
    if output_mode == "iso":
        require_tool_path("LIBUDFREAD_PATH")
    scope = authoring_scope(disc, edits, compatible=compatible, pg_orders=pg_orders,
                           audio_edits=audio_edits, audio_orders=audio_orders)
    _check_blockers(scope)
    if scope.menu_fields is not None and find_spec("cryptography") is None:
        raise ValueError(translate_text("Install cryptography to rebuild the BD-J subtitle table."))
    if not 1 <= animation_step <= 12:
        raise ValueError(translate_text("The ASS animation step must be between 1 and 12 frames."))
    if audio_edits or any(t.pid != 0x1800 for t in scope.targets):
        if any(c in str(target.parent) + str(disc.root) for c in '"\n\r'):
            raise ValueError(translate_text("Unsupported character in the source or output path."))
    capture_inputs(scope, font_directory, srt_style)
    inputs = dict(scope.input_stamps)
    font_data = b""
    if any(edit.text for edit in edits):
        if isinstance(font, bytes):
            font_data = font
        elif font and Path(font).is_file():
            inputs[Path(font)] = disc_files.signature(font)
            font_data = Path(font).read_bytes()
        if font_data[:4] not in (b'OTTO', b'\0\1\0\0', b'true'):
            raise ValueError(translate_text("Choose a scalable TextST font in Blu-ray DIY settings."))
    peak, kept = space_estimate(scope, output_mode, len(font_data))
    require_space(target.parent, peak)
    tool = require_tool_path("TS_MUXER_PATH")
    if (checked and checked.disc is disc and checked.tool == tool and checked.tool_stamp == tool_signature(tool)
            and checked.compatible == compatible
            and checked.verified == len(checked.check_clips)
            and checked.deep_reports and set(scope.check_clips) <= checked.deep_reports.keys()
            and not any(f.blocking and f.clip in scope.check_clips for f in checked.findings
                        if not f.playlist or f.playlist in scope.playlists)):
        for name in scope.written_pids.keys() | scope.removals.keys():
            pids = scope.written_pids.get(name, set()) | scope.removals.get(name, set())
            report = checked.deep_reports[name]
            if pids.intersection((report.get('pmtPid'), report.get('pcrPid'))):
                raise ValueError(translate_text("Requested PID already in use"))
        scope.deep_reports = {name: checked.deep_reports[name] for name in scope.check_clips}
        scope.verified = len(scope.check_clips)
        scope.reused_clips = list(scope.check_clips)
        scope.tool = tool
        scope.tool_stamp = checked.tool_stamp
    return AuthorRequest(scope, edits, target, tool, font_data, animation_step, tuple(inputs.items()),
                         audio_edits, scope.ffmpeg, output_mode, peak, kept)


def _map_parts(edit, geometry, work, request, cancel, report):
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
            path, *geometry, work, request.scope.font_directory, cancel, request.animation_step, rendering,
            request.scope.srt_style)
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
        origin, limit = disc.clips[item.clip].windows[item.stc]
        shift = 2 * (item.start - origin) - cursor
        # CLPI and MPLS may differ by a rounding tick at either boundary.
        begin, stop = max(cursor, -shift), min(end, 2 * (limit - origin) - shift)
        yield item.clip, [
            replace(pic, start=max(pic.start, begin) + shift, end=min(pic.end, stop) + shift)
            for pic in events if pic.start < stop and pic.end > begin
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
        if ("Insufficient bandwidth" in detail or "Not enough room for all data" in detail) and any(
                t.audio_format for t in additions.values()):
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
            or any(not tracks[pid].get("verified") or tracks[pid]["codingType"] != t.coding
                   or not tracks[pid]["pesCount"] or (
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
    return media, media.with_suffix(".clpi"), after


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
        raw = disc_files.read_bytes(disc.chapters[name].backup or disc.root / relative)
        # Descending original ordinals keep lower slots valid after removal.
        # Append in PID allocation order before applying the requested STN permutation.
        changes.sort(key=lambda c: (-c[0], c[1].append_position))
        for slot, edit, target, clip in changes:
            raw = MPLS.with_subtitle(raw, target.pid, edit.language, text_clip=clip if edit.text else "",
                                     clip_pids=target.clip_pids, source_pids=target.source_pids,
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
            or any(new.playlists[n].source_digest != old.source_digest
                   for n, old in disc.playlists.items() if n not in playlists)):
        raise ValueError(translate_text("The output disc failed structural verification."))
    for clip in scope.removed_text:
        if clip in new.clips or clip in new.media:
            raise ValueError(f"TextST {clip}")
    for clip, pids in scope.removals.items():
        if pids.intersection(new.clips[clip].streams) or pids.intersection(new.transport[clip]):
            raise ValueError(f"{clip} · CLPI/PMT")
    for target in (*scope.targets, *scope.audio_targets):
        for clip in target.protected:
            pid = target.source_pids[clip]
            if (disc.clips[clip].streams.get(pid) != new.clips[clip].streams.get(pid)
                    or disc.transport[clip].get(pid) != new.transport[clip].get(pid)):
                raise ValueError(f"{clip} · CLPI/PMT 0x{pid:04X}")
    checked = set()
    for name, changes in playlists.items():
        original = disc.playlists[name]
        updated = new.playlists[name]
        if video_timeline(updated) != video_timeline(original):
            raise ValueError(f"MPLS {name} IN/OUT")
        for old, item in zip(original.items, updated.items):
            expected = [(t.pid, t.stream, t.sources) for t in old.tracks if t.slot.startswith("PG")]
            for slot, edit, target, clip in changes:
                source = clip or item.clip
                if edit.delete_slot:
                    expected.pop(slot - 1)
                    continue
                pid = target.pid if clip else target.clip_pids[source]
                physical = new.clips[source].streams.get(pid)
                transport = new.transport.get(source, {}).get(pid)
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
            for slot, _, stream, clip_pids in audio.get(name, ()):
                if stream is None:
                    expected.pop(slot - 1)
                    continue
                pid = clip_pids[item.clip]
                physical = new.clips[item.clip].streams.get(pid)
                transport = new.transport.get(item.clip, {}).get(pid)
                if (physical != stream or (transport and transport.coding) != (stream and stream.coding)
                        or (transport and transport.language and transport.language != stream.language)):
                    raise ValueError(f"MPLS {name} · {item.clip} · CLPI/PMT 0x{pid:04X}")
                if slot:
                    expected[slot - 1] = pid, stream, (item.clip,)
                else:
                    expected.append((pid, stream, (item.clip,)))
            if name in scope.audio_orders:
                expected = [expected[slot - 1] for slot in scope.audio_orders[name]]
            if expected != [(t.pid, t.stream, t.sources) for t in item.tracks if t.slot.startswith("A")]:
                raise ValueError(f"MPLS {name} · {item.clip} · STN (A)")
    return new


def author_disc(request: AuthorRequest, cancel_event, progress, checked=None, *, error_log=None, compared=None):
    scope = request.scope
    context = dict(stage="preflight", playlists=scope.playlists, reusedCheck=bool(scope.deep_reports),
                   compatible=scope.compatible, sharedPlaylists=scope.related)
    try:
        return _publish_disc(request, cancel_event, progress, checked, context, compared, error_log)
    except (OSError, ValueError, RuntimeError, LookupError, OverflowError, struct.error) as error:
        if error_log:
            context["changes"] = [
                dict(category=category, playlists=edit.names, pid=target.pid, pidHex=f"0x{target.pid:04X}",
                     originalSlots=target.original, outputSlots=target.output, outputPids=target.clip_pids,
                     originalPids=target.source_pids, retainedFor=target.protected, sharedWith=target.reused)
                for category, edits, targets in (("PG", request.edits, scope.targets),
                                                 ("A", request.audio_edits, scope.audio_targets))
                for edit, target in zip(edits, targets)
            ]
            error_log.write("diyFailed", scope="diy", disc=str(scope.disc.root.parent), output=str(request.destination),
                            error=str(error) or type(error).__name__, **context)
        raise


def _publish_disc(request, cancel_event, progress, checked, context, compared, error_log):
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
    for finding in scope.findings:
        if finding.message in ("Audio order", "Add audio track", "Add subtitle", "Replace", "Delete",
                               "Original track retained for other playlists", "Output track shared with other playlists"):
            print(translate_text("MPLS {name} · {action} · {details}").format(
                name=finding.playlist, action=translate_text(finding.message), details=finding.detail), flush=True)
    if not scope.compatible:
        print(translate_text("Software playback · transport ceiling 256 Mbit/s"), flush=True)
    if scope.deep_reports and scope.tool_stamp != tool_signature(request.tool):
        scope = replace(scope, deep_reports=None, verified=0, reused_clips=[])
    if scope.deep_reports:
        scope = replace(scope, findings=list(scope.findings), verified_inputs=[])
        inspect_inputs(scope, cancel_event, lambda text: progress(0, 1000, text))
        print(translate_text("Reusing DIY deep check · {root} · {count} clips").format(
            root=disc.root, count=scope.verified), flush=True)
    else:
        scope = preflight(DiyRequest(scope, request.tool), cancel_event,
                          lambda n, total, name: progress(n * 350 // total, 1000, name))
    if checked:
        checked(scope)
    context.update(reusedCheck=bool(scope.reused_clips), reusedClips=scope.reused_clips)
    for finding in scope.findings:
        if error_log and finding.message in (PMT_REPEAT, "tsMuxeR warning", "Transport check failed"):
            error_log.write(**diy_finding(disc, finding))
        if finding.level == "Warning" and not finding.clip:
            print(translate_text(finding.message), finding.playlist, finding.detail, flush=True)
    if scope.blocked:
        context["failedClips"] = [f.clip for f in scope.findings if f.blocking and f.clip]
        _check_blockers(scope)
    if not scope.deep_reports or scope.verified != len(scope.check_clips):
        raise ValueError(translate_text("DIY preflight failed. Check the source report."))
    target = request.destination
    if os.path.lexists(target):
        raise FileExistsError(translate_text("Output file already exists: {path}").format(path=target))
    require_space(target.parent, request.peak_bytes)
    context["stage"] = "prepare"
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
        for stem, pids in scope.removals.items():
            jobs[stem] = dict.fromkeys(pids)
        audio = defaultdict(list)
        for name in scope.audio_orders:
            playlists[name] = []
        edit_count = len(request.edits) + len(request.audio_edits)
        removed_files = set()
        for clip in scope.removed_text:
            removed_files.update((disc.media[clip], disc.root / f"CLIPINF/{clip}.clpi",
                                  disc.root / f"BACKUP/CLIPINF/{clip}.clpi"))
        text_clips = {}
        # Keep rendered pictures only until the last edit with the same inputs.
        renders = Counter((e.parts, e.text, disc.playlists[e.names[0]].items[0].video_format)
                          for e in request.edits if not e.delete_slot)
        pictures_by_input = {}
        for number, (edit, assignment) in enumerate(zip(request.edits, scope.targets)):
            cancel()
            first = edit.names[0]
            playlist = disc.playlists[first]
            pid = assignment.pid
            context.update(stage="subtitle", playlist=first, pid=pid, operation=edit.operation)
            clip = ""
            if edit.text:
                version = playlist.version.encode("ascii")
                start = playlist.items[0].start
                text_key = start, playlist.duration, edit.language, version, edit.parts
                if text_key not in text_clips:
                    text_clips[text_key] = _free_id(used)
                clip = text_clips[text_key]
            for name, slot in zip(edit.names, assignment.original):
                playlists[name].append((slot, edit, assignment, clip))
            if edit.delete_slot:
                continue
            geometry = None if edit.text else video_geometry(playlist)

            def render_status(index, count, filename, fraction=0):
                value = 350 + int(100 * (number + (index - 1 + fraction) / count) / edit_count)
                label = f"MPLS {first} · {index}/{count} · {filename}"
                if fraction:
                    progress(value, 1000, f"{label} · PGS {fraction:.1%}")
                else:
                    stage(value, label)

            key = edit.parts, edit.text, playlist.items[0].video_format
            renders[key] -= 1
            ready = ((media / f"{clip}.m2ts").exists() if clip else
                     all(pid in jobs[stem] for stem, pid in assignment.clip_pids.items()))
            if ready:
                if not renders[key]:
                    pictures_by_input.pop(key, None)
                continue
            if key not in pictures_by_input:
                pictures_by_input[key] = list(_map_parts(edit, geometry, work, request, cancel, render_status))
            events = pictures_by_input[key]
            if not renders[key]:
                del pictures_by_input[key]
            if clip:
                data, clpi = make_textst(events, start, start + playlist.duration, edit.language, font_id, version)
                _put(folder, f"STREAM/{clip}.m2ts", data)
                _put(folder, f"CLIPINF/{clip}.clpi", clpi, True)
            else:
                for name in edit.names:
                    cut = disc.playlists[name]
                    if all(assignment.clip_pids[i.clip] in jobs[i.clip] for i in cut.items):
                        continue
                    for stem, frames in _split_pictures(disc, cut, events):
                        dest = assignment.clip_pids[stem]
                        if dest in jobs[stem]:
                            continue
                        sup = work / f"{stem}-{dest:04x}.sup"
                        with sup.open("xb") as f:
                            f.write(clip_sup(frames, *geometry))
                        jobs[stem][dest] = MuxInput(edit.language, sup)
            del events
        audio_inputs = {}
        # The visible order is a permutation applied after deletion and insertion.
        audio_rows = sorted(zip(request.audio_edits, scope.audio_targets),
                            key=lambda pair: pair[0].append_position)
        for number, (edit, assignment) in enumerate(audio_rows, len(request.edits)):
            playlist = disc.playlists[edit.names[0]]
            pid = assignment.pid
            context.update(stage="audio", playlist=playlist.name, pid=pid, operation=edit.operation)
            stream = None
            groups = audio_windows(playlist, edit.parts) if edit.parts else ()
            for i, (part, group) in enumerate(zip(edit.parts, groups)):
                cancel()
                row = number + i / len(edit.parts)
                first = group[0][0].clip
                label = f"MPLS {playlist.name} · {first} · 0x{assignment.clip_pids[first]:04X} · {Path(part.path).name} · #{part.track.index}"
                stage(350 + int(100 * row / edit_count), label)
                last_log = time.monotonic()

                def extraction_progress(fraction):
                    nonlocal last_log
                    value = 350 + int(100 * (row + fraction / len(edit.parts)) / edit_count)
                    message = f'{label} · {translate_text("Extracting external audio")} · {fraction:.1%}'
                    progress(value, 1000, message)
                    if time.monotonic() - last_log >= 1:
                        print(message, flush=True)
                        last_log = time.monotonic()

                # Convert the playlist position to a shift relative to CLPI's physical presentation start.
                windows = [(item.clip, end, start - 2 * (item.start - disc.clips[item.clip].windows[item.stc][0]))
                           for item, start, end in group]
                key = part, tuple((end, origin) for _, end, origin in windows)
                ready = [jobs[clip].get(assignment.clip_pids[clip]) for clip, _, _ in windows]
                if all(ready):
                    prepared_parts = ready
                elif key in audio_inputs:
                    prepared_parts = audio_inputs[key]
                else:
                    inputs = prepare_audio(part, edit.language, windows, work / f"audio-{number}-{i}",
                                           request.ffmpeg, cancel_event, cancel, extraction_progress)
                    prepared_parts = audio_inputs[key] = tuple(inputs[clip] for clip, _, _ in windows)
                for (clip, _, _), prepared in zip(windows, prepared_parts):
                    current = Stream(prepared.coding, edit.language, prepared.audio_format, 1)
                    if stream and stream != current:
                        raise ValueError(translate_text("All episodes of an audio track must use the same codec and channel layout."))
                    stream = current
                    dest = assignment.clip_pids[clip]
                    jobs[clip].setdefault(dest, replace(prepared, language=edit.language))
            for name, slot in zip(edit.names, assignment.original):
                playlists.setdefault(name, [])
                audio[name].append((slot, assignment.source_pids, stream, assignment.clip_pids))
        for key in ("playlist", "pid", "operation"):
            context.pop(key, None)
        context["stage"] = "playlist"
        _write_playlists(scope, folder, playlists, audio)
        total = max(disc.size, 1)
        done = 0
        reports = {}
        transfer_steps = 535 if request.output_mode == "folder" else 335
        payload = sum(t.path.stat().st_size for changes in jobs.values() for t in changes.values() if t)
        require_space(work, disc.size + payload * 11 // 10)

        def transfer(amount, label):
            cancel()
            progress(450 + min(transfer_steps, (done + amount) * transfer_steps // total), 1000, label)

        for stem, changes in jobs.items():
            def mux_progress(value, label):
                transfer(disc.sizes[stem] * value // 1000, label)

            context.update(stage="mux", clip=stem, source=str(disc.media[stem]),
                           tracks=[dict(pid=pid, pidHex=f"0x{pid:04X}", removed=track is None,
                                        frames=track.frames if track else 0, shiftMs=track.shift_ms if track else 0)
                                   for pid, track in changes.items()])
            m2ts, clpi, reports[stem] = _write_clip(
                request.tool, disc.media[stem], changes, work, scope.deep_reports[stem],
                cancel_event, mux_progress, scope.compatible)
            m2ts.rename(media / m2ts.name)
            _put(folder, f"CLIPINF/{stem}.clpi", clpi.read_bytes(), True)
            done += disc.sizes[stem]
        for key in ("clip", "source", "tracks"):
            context.pop(key, None)
        context["stage"] = "copy"
        label = translate_text("Copying unchanged disc files")
        stage(450 + done * transfer_steps // total, label)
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
        context["stage"] = "verification"
        stage(455 + transfer_steps, translate_text("Verifying output playlists and tracks"))
        new = _verify_disc(scope, folder, playlists, audio, cancel)
        if scope.menu_fields is not None:
            for root, relative, data in ((folder, bdj.JAR, jar),
                                         (folder.parent / "CERTIFICATE", "app.discroot.crt", cert)):
                if any((parent / relative).read_bytes() != data for parent in (root, root / "BACKUP")):
                    raise ValueError(translate_text("The output disc failed structural verification."))
        image_path = None
        publish = folder.parent
        if request.output_mode == "iso":
            context["stage"] = "iso"
            publish = work / "image"
            publish.mkdir()
            image_path = publish / (target.name + ".iso")
            package_iso(request, folder, image_path, cancel_event, cancel, progress)
        context["stage"] = "comparison"
        stage(993, translate_text("Comparing source and output"))
        result = compare(scope, new, reports, target, image_path, _track_format, cancel)
        with (publish / result.path.name).open("x", encoding="utf-8", newline="\r\n") as report:
            report.write(result.text())
        _check_inputs(request, cancel_event)
        cancel()
        context["stage"] = "publish"
        if os.path.lexists(target):
            raise FileExistsError(translate_text("Output file already exists: {path}").format(path=target))
        publish.rename(target)
    if compared:
        compared(result)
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
    peak = retained = 0
    for request in ready:
        peak = max(peak, retained + request.peak_bytes)
        retained += request.retained_bytes
    require_space(target.parent, peak)
    return DiscBatch(target, tuple(volumes))


def author_batch(batch, cancel_event, progress, checked=None, *, error_log=None, compared=None):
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
                if error_log:
                    error_log.write("diyFailed", scope="diy", stage="preflight", disc=str(request.disc.root.parent),
                                    output=str(target / name), error=reason)
            else:
                size = max(1, request.scope.disc.size)

                def report(value, count, label):
                    progress(done + size * value // count, total, prefix + label)

                try:
                    author_disc(replace(request, destination=target / name), cancel_event, report, checked,
                                error_log=error_log, compared=compared)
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
