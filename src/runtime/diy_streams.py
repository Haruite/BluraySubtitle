"""Resolve playlist-local edits into physical streams before rendering or muxing."""

from collections import Counter, defaultdict
import os

from src.bdmv.disc import Finding
from src.core.i18n import translate_text
from .diy import free_pids


def _windows(disc, names):
    # Equivalent cuts have the same windows. The supported linked BD-J menu
    # also permits different clips at the same validated presentation time.
    result = {}
    for name in names:
        cursor = 0
        for item in disc.playlists[name].items:
            result.setdefault(item.clip, (item, cursor))
            cursor += 2 * (item.end - item.start)
    return result


def _stream_key(edit, item, cursor, audio):
    # Compare the part of the input actually mapped to this physical clip.
    # Episode numbers and positions in a different cut need not be identical.
    end = cursor + 2 * (item.end - item.start)
    if not edit.parts or any(part.path == "" for part in edit.parts):
        return edit.names
    sources = tuple((os.path.normcase(os.path.abspath(part.path)), part.track if audio else None,
                     part.delay_ms, part.start - cursor, min(end, part.end) - cursor)
                    for part in edit.parts if part.path and part.start < end and part.end > cursor)
    return edit.language, item.stc, item.start, item.end, item.video_format, sources


def _detach(scope, rows, audio):
    disc = scope.disc
    detached = defaultdict(list)
    for edit, target, windows in rows:
        if edit.replace_slot or edit.delete_slot:
            if target.text_source:
                target.source_pids[target.text_source] = target.pid
            else:
                prefix = "A" if audio else "PG"
                for name, slot in zip(edit.names, target.original):
                    for item in disc.playlists[name].items:
                        pid = next(t.pid for t in item.tracks if t.slot == f"{prefix}{slot}")
                        if target.source_pids.setdefault(item.clip, pid) != pid:
                            raise ValueError(translate_text("Multiple slots use this PID."))
            for clip, pid in target.source_pids.items():
                detached[clip, pid].append((edit.names, target))

    for (clip, pid), changes in detached.items():
        text = pid == 0x1800
        users = disc.references[clip] if text else disc.track_references.get((clip, pid), set())
        remaining = users.difference(*(names for names, _ in changes))
        if remaining:
            for _, target in changes:
                target.protected[clip] = tuple(sorted(remaining))
        elif text:
            scope.removed_text.add(clip)
        else:
            scope.removals.setdefault(clip, set()).add(pid)


def _assign(scope, edit, target, windows, owners, audio):
    disc = scope.disc
    available, keys = {}, {}
    for clip, (item, cursor) in windows.items():
        key = clip, _stream_key(edit, item, cursor, audio)
        keys[clip] = key
        for pid, users in owners[key].items():
            if edit.names not in users:
                target.clip_pids[clip] = pid
                break
        else:
            free = free_pids(disc, clip, audio=audio, assigned=scope.written_pids.get(clip, ()),
                             released=scope.removals.get(clip, ()))
            if not free:
                reason = "No free audio PID in clip {clip}." if audio else "No free PGS PID in clip {clip}."
                raise ValueError(translate_text(reason).format(clip=clip) + " · MPLS " + ", ".join(edit.names))
            available[clip] = free

    # Prefer a stable PID over the entire cut. Reuse a shared stream even if
    # another clip in this cut needs a different PID.
    preferred = [pid for pid, _ in Counter(target.clip_pids.values()).most_common()]
    if edit.replace_slot:
        preferred.append(target.pid)
    if available:
        first = next(iter(available.values()))
        common = set(first).intersection(*available.values())
        if common:
            preferred = [pid for pid in (*preferred, *first) if pid in common]
    for clip in windows:
        if clip in available:
            free = available[clip]
            old = target.source_pids.get(clip)
            pid = next((p for p in preferred if p in free), old if old in free else free[0])
            target.clip_pids[clip] = pid
            scope.written_pids.setdefault(clip, set()).add(pid)
            if clip in scope.removals:
                scope.removals[clip].discard(pid)
                if not scope.removals[clip]:
                    del scope.removals[clip]
        pid = target.clip_pids[clip]
        users = owners[keys[clip]].setdefault(pid, {})
        for names, previous in users.items():
            target.reused[clip] = (*target.reused.get(clip, ()), *names)
            previous.reused[clip] = (*previous.reused.get(clip, ()), *edit.names)
        users[edit.names] = target
    if not target.pid and target.clip_pids:
        target.pid = next(iter(target.clip_pids.values()))


def plan_streams(scope, edits, targets, *, audio):
    """Release a source PID only after accounting for every edit and untouched STN."""
    windows = {names: _windows(scope.disc, names) for names in dict.fromkeys(e.names for e in edits)}
    rows = [(e, t, windows[e.names]) for e, t in zip(edits, targets)]
    _detach(scope, rows, audio)
    owners = defaultdict(dict)
    for edit, target, clips in sorted(rows, key=lambda r: (not r[0].replace_slot, r[0].append_position)):
        if not edit.delete_slot and target.pid != 0x1800:
            _assign(scope, edit, target, clips, owners, audio)
    for edit, target, _ in rows:
        action = "Delete" if edit.delete_slot else "Replace" if edit.replace_slot else (
            "Add audio track" if audio else "Add subtitle")
        prefix = "A" if audio else "PG"
        for name, old, new in zip(edit.names, target.original, target.output):
            source = ", ".join(f"0x{pid:04X}" for pid in dict.fromkeys(target.source_pids.values()))
            before = f"{prefix}{old} {source}" if old else ""
            after = f"{prefix}{new} " + ", ".join(f"0x{p:04X}" for p in target.output_pids) if new else ""
            detail = " → ".join(filter(None, (before, after)))
            if new:
                detail += " · " + edit.language
            scope.findings.append(Finding(action, detail, name))
        for message, mapping in (("Original track retained for other playlists", target.protected),
                                 ("Output track shared with other playlists", target.reused)):
            by_users = defaultdict(list)
            for clip, users in mapping.items():
                pid = target.source_pids[clip] if mapping is target.protected else target.clip_pids[clip]
                by_users[users, pid].append(clip)
            for (users, pid), clips in by_users.items():
                detail = f"0x{pid:04X} · MPLS " + ", ".join(users) + " · M2TS " + ", ".join(clips)
                scope.findings.append(Finding(message, detail, edit.names[0]))
