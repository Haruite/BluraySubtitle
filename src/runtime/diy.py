"""Read-only preflight of the selected disc and proposed track changes."""

from collections import Counter
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

from src.bdmv.auxiliary import auxiliary_type, check_auxiliary
from src.bdmv.disc import PMT_REPEAT, Disc, Finding
from src.core import disc_files
from src.core.ass_style import SrtStyle
from src.core.i18n import translate_text
from src.exports.utils import run_command
from src.runtime import TaskCancelled


@dataclass
class TrackTarget:
    # Original PID for edits, first output PID for additions. Per-clip mappings
    # can diverge where another version still needs the old stream.
    pid: int
    # Ordinals in each selected MPLS. Zero denotes an added or removed slot.
    original: tuple[int, ...]
    output: tuple[int, ...]
    clip_pids: dict[str, int] = field(default_factory=dict)
    source_pids: dict[str, int] = field(default_factory=dict)
    protected: dict[str, tuple[str, ...]] = field(default_factory=dict)
    reused: dict[str, tuple[str, ...]] = field(default_factory=dict)
    text_source: str = ""

    @property
    def output_pids(self):
        if not any(self.output):
            return ()
        return tuple(dict.fromkeys(self.clip_pids.values())) or (self.pid,)


@dataclass
class Preflight:
    disc: Disc
    playlists: tuple[str, ...]
    clips: tuple[str, ...]
    check_clips: tuple[str, ...]
    related: tuple[str, ...]
    findings: list[Finding] = field(default_factory=list)
    passed_clips: list[str] = field(default_factory=list)
    deep_reports: dict[str, dict] | None = None
    verified: int = 0
    reused_clips: list[str] = field(default_factory=list)
    removals: dict[str, set[int]] = field(default_factory=dict)
    written_pids: dict[str, set[int]] = field(default_factory=dict)
    removed_text: set[str] = field(default_factory=set)
    targets: tuple[TrackTarget, ...] = ()
    audio_targets: tuple[TrackTarget, ...] = ()
    audio_orders: dict[str, tuple[int, ...]] = field(default_factory=dict)
    # Output PG index -> one-based slot after replacements, removals and additions.
    pg_orders: dict[str, tuple[int, ...]] = field(default_factory=dict)
    menu_fields: tuple[str, ...] | None = None
    tool: str = ""
    tool_stamp: tuple[int, int] | None = None
    compatible: bool = True
    write_playlists: tuple[str, ...] = ()
    edits: tuple = ()
    audio_edits: tuple = ()
    input_stamps: dict[Path, tuple[int, int]] | None = None
    ffmpeg: str = ""
    font_directory: str = ""
    srt_style: SrtStyle = SrtStyle()
    verified_inputs: list[tuple[str, str]] = field(default_factory=list)

    @property
    def counts(self):
        return Counter(f.level for f in self.findings)

    @property
    def blocked(self):
        return any(f.blocking for f in self.findings)


@dataclass(frozen=True)
class DiyRequest:
    scope: Preflight
    tool: str


def free_pids(disc, clip, *, audio=False, assigned=(), released=()):
    # Some UHD titles also contain ordinary HD clips. Use a released source
    # PID only for an in-place replacement or when no unused PID remains.
    if audio:
        pool = range(0x1100, 0x1120)
    else:
        pool = range(0x1200, 0x1220)
        if clip in disc.clips and disc.clips[clip].uhd:
            pool = (*range(0x12A0, 0x12C0), *pool)
    reserved = disc.reserved.get(clip, ())
    free = [pid for pid in pool if pid not in assigned and pid not in reserved]
    free.extend(pid for pid in pool if pid in released and pid in reserved and pid not in assigned)
    return free


def video_timeline(playlist):
    return tuple((i.clip, i.stc, i.start, i.end, i.angles, i.angle_stcs) for i in playlist.items)


def continuous_clock(playlist):
    # A single preloaded TextST clip cannot follow a jump in the video STC.
    return all(a.end == b.start for a, b in zip(playlist.items, playlist.items[1:]))


def pgs_restriction(disc, names):
    if any(disc.playlists[n].features.intersection({"Multi-angle", "Repeated clips"}) for n in names):
        return "PGS writing for multi-angle or repeated clips is unavailable."
    return ""


def video_groups(disc, playlists, independent=()):
    """Keep verified alternate cuts separate from ordinary identical timelines."""
    grouped = {}
    for name in playlists:
        if name in disc.linked_subtitles:
            key = disc.linked_subtitles
        else:
            key = name if name in independent else video_timeline(disc.playlists[name])
        grouped.setdefault(key, []).append(name)
    return tuple(tuple(names) for names in grouped.values())


def prepare_preflight(disc: Disc, playlists: tuple[str, ...], *, compatible=True, slot_changes=None) -> Preflight:
    if not disc or not playlists or not all(name in disc.playlists for name in playlists):
        raise ValueError("Check at least one available playlist.")
    clips = tuple(dict.fromkeys(clip for name in playlists for item in disc.playlists[name].items
                                for clip in (item.clip, *item.angles)))
    selected = set(playlists)
    dependencies = sorted(name for name, refs in disc.references.items() if not refs.isdisjoint(selected))
    check_clips = tuple(dict.fromkeys((*clips, *dependencies)))
    shared = set().union(*(disc.references.get(name, set()) for name in clips))
    result = Preflight(disc, playlists, clips, check_clips, tuple(sorted(shared - selected)), compatible=compatible)
    _inspect_scope(result, slot_changes or {})
    blocked = {issue.clip for issue in result.findings if issue.blocking}
    result.passed_clips = [name for name in check_clips if name in disc.transport and name not in blocked]
    return result


def checked_scope(plan: Preflight, selected: tuple[str, ...]) -> Preflight:
    """Inspect every checked list without assigning new tracks to unedited cuts."""
    if plan.playlists == selected:
        return plan
    full = prepare_preflight(plan.disc, selected, compatible=plan.compatible)
    findings = [f for f in plan.findings if f.message not in (
        "Other playlists reference the selected clips", "Shared clips have existing issues in other playlists")]
    known = set(findings)
    findings.extend(f for f in full.findings if f not in known)
    passed = full.passed_clips if plan.deep_reports is None else plan.passed_clips
    return replace(plan, playlists=selected, clips=full.clips, check_clips=full.check_clips,
                   related=full.related, passed_clips=passed, findings=findings)


def _inspect_scope(result, slot_changes):
    disc = result.disc
    main_clips = set(result.clips)
    check_clips = set(result.check_clips)
    findings = result.findings
    if disc.incomplete_references:
        findings.append(Finding("Unreadable playlists prevent a complete PID check", blocking=True))
    if "3D" in disc.features:
        findings.append(Finding("Writing interleaved 3D views is unsupported", blocking=True))
    if "BD-J" in disc.features:
        findings.append(Finding("BD-J menu behavior requires playback verification"))
    if result.related:
        findings.append(Finding("Other playlists reference the selected clips", ", ".join(result.related)))
        affected = {f.playlist for f in disc.findings if f.blocking and f.clip in main_clips}
        affected.intersection_update(result.related)
        if affected:
            findings.append(Finding("Shared clips have existing issues in other playlists", ", ".join(sorted(affected))))
    # A broken STN on another playlist is source evidence, not a failure of the target STN.
    for issue in disc.findings:
        if issue.playlist:
            relevant = issue.playlist in result.playlists
        elif issue.clip:
            relevant = issue.clip in check_clips
        else:
            relevant = True
        if relevant:
            findings.append(issue)
    for name in (*result.playlists, *result.related):
        for label, slot, source in disc.version_roles.get(name, ()):
            reference = "MPLS " + source if source and source != name else ""
            findings.append(Finding(label, " · ".join(filter(None, (slot, reference))), name))
    for name in result.playlists:
        playlist = disc.playlists[name]
        if "Multi-angle" in playlist.features:
            findings.append(Finding("Preserve subtitle timing across all angles", playlist=name))
        unsupported = playlist.features.intersection({"PiP", "SubPath", "Still"})
        if unsupported:
            findings.append(Finding("Additional timeline handling required", ", ".join(sorted(unsupported)),
                                    name, blocking=True))
        if "PG UO" in playlist.features:
            findings.append(Finding("UO mask restricts subtitle controls", playlist=name))
        if "Repeated clips" in playlist.features:
            findings.append(Finding("Repeated clips must reuse the same subtitle data", playlist=name))
        if restriction := pgs_restriction(disc, (name,)):
            findings.append(Finding(restriction, playlist=name))
            findings.append(Finding("Audio editing requires unique, single-angle clips.", playlist=name))
        if not continuous_clock(playlist):
            findings.append(Finding("TextST requires a continuous video clock.", playlist=name))
        if "DV" in playlist.features:
            findings.append(Finding("Preserve the Dolby Vision layer and SubPath", playlist=name))
        if any(disc.hidden(i) for i in playlist.items):
            findings.append(Finding("Preserve tracks hidden by this STN", playlist=name))
        if any((clip := disc.clips.get(i.clip)) and clip.windows.get(i.stc) != (i.start, i.end)
               for i in playlist.items):
            findings.append(Finding("Trim subtitles to PlayItem windows", playlist=name))
        # Logical numbers belong to an MPLS. Different playlists may expose different slots.
        slots = playlist.next_pg_slots
        if name not in slot_changes:
            continue
        if len(slots) > 1:
            findings.append(Finding("Appending would give different PG numbers", ", ".join(map(str, slots)),
                                    name, blocking=True))
        # TextST uses logical PG slots too, but does not consume a PGS PID.
        if slots and max(slots) - 1 + slot_changes[name] > 255:
            findings.append(Finding("No free primary PG slot", playlist=name, blocking=True))


def _read_position(process, source, *, prior_bytes=0):
    """Observe a sequential read, discounting earlier passes on platforms with process-wide counters."""
    try:
        if sys.platform.startswith("linux"):
            base = Path("/proc") / str(process.pid)
            if source is None:
                # ISO seeks visit unrelated UDF sectors. Use bytes read, not the image offset.
                for line in (base / "io").read_text().splitlines():
                    if line.startswith("rchar:"):
                        return int(line[6:])
                return None
            for fd in (base / "fd").iterdir():
                if os.readlink(fd) == source:
                    for line in (base / "fdinfo" / fd.name).read_text().splitlines():
                        if line.startswith("pos:"):
                            return int(line[4:])
        elif sys.platform == "win32":
            import ctypes
            # IO_COUNTERS.ReadTransferCount includes the short initial probe and CLPI.
            counters = (ctypes.c_ulonglong * 6)()
            if ctypes.windll.kernel32.GetProcessIoCounters(ctypes.c_void_p(int(process._handle)), counters):
                return max(0, counters[3] - prior_bytes)
    except (OSError, ValueError):
        pass
    return None


def _deep_check(tool, path, cancel_event, result, on_poll):
    command = [tool, "--check-bdmv-clip=deep"]
    if not result.compatible:
        command.append("--clip-profile=software")
    completed = run_command([*command, str(path)], log_template="tsMuxer command: {command}",
                            cancel_event=cancel_event, on_poll=on_poll, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError:
        raise ValueError((completed.stderr or completed.stdout or str(completed.returncode))[:1000]) from None
    if not isinstance(report, dict):
        raise ValueError("tsMuxeR JSON")
    result.deep_reports[path.stem] = report
    if (completed.returncode or report.get("status") not in ("success", "warning") or report.get("error")
            or report.get("deep") is not True or report.get("format") != 1):
        if "Unknown clip profile" in (report.get("error") or "") and not result.compatible:
            raise ValueError("Update tsMuxeR to use the software playback profile.")
        if report.get("error") == "Incomplete program table at end of clip":
            # Older checkers stopped before validating final PES and EP_map data.
            raise ValueError("tsMuxeR stopped at the final program table. Update tsMuxeR and repeat the deep check.")
        raise ValueError(report.get("error") or completed.stderr or f"tsMuxeR ({completed.returncode})")
    if completed.stderr:
        print(completed.stderr.strip(), flush=True)


def _validate_transport(report, path, result):
    streams = {track["pid"]: track for track in report["tracks"]}
    warnings = report.get("warnings") or (["warning"] if report["status"] == "warning" else [])
    for warning in warnings:
        if warning == PMT_REPEAT:
            repeat = report["incompletePmtRepeat"]
            result.findings.append(Finding.pmt_repeat(path.stem, report["pmtPid"], repeat["receivedBytes"],
                                                      repeat["sectionBytes"]))
        else:
            # Keep the checker's original diagnostic even for unknown warning types.
            detail = str(warning)
            prefix, _, number = detail.rpartition(" PID ")
            track = streams.get(int(number)) if prefix and number.isdecimal() else None
            data = {}
            if track:
                data = {k: track[k] for k in ("pid", "codingType", "packets") if k in track}
                detail = f"{prefix} PID 0x{track['pid']:04X}"
                if track.get("latePackets") and prefix == "Late payload on":
                    data["latePackets"] = track["latePackets"]
                    detail += f" · {track['latePackets']}"
                    if "packets" in track:
                        detail += f"/{track['packets']}"
                    if "maxLateness27MHz" in track:
                        data["maxLateness27MHz"] = track["maxLateness27MHz"]
                        detail += f" · max {track['maxLateness27MHz'] / 27000:.3f} ms"
                elif track.get("shortAudioFrames") and prefix == "Short audio frame on":
                    data["shortAudioFrames"] = track["shortAudioFrames"]
                    detail += f" · {track['shortAudioFrames']}"
                elif track.get("peakQueuedBytes") and prefix.startswith("Queued payload"):
                    data["peakQueuedBytes"] = track["peakQueuedBytes"]
                    detail += f" · {track['peakQueuedBytes']} B"
            result.findings.append(Finding("tsMuxeR warning", detail, clip=path.stem, diagnostics=data))
    tracks = {pid: track["codingType"] for pid, track in streams.items()}
    expected = result.disc.transport.get(path.stem, {})
    if not tracks or tracks != {pid: stream.coding for pid, stream in expected.items()}:
        raise ValueError("Deep check and initial PMT disagree")
    pids = result.written_pids.get(path.stem, set()) | result.removals.get(path.stem, set())
    if pids.intersection((report["pmtPid"], report["pcrPid"])):
        raise ValueError("Requested PID already in use")


def tool_signature(tool):
    # An updated checker at the same path must not inherit the previous verdict.
    try:
        info = os.stat(tool)
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def _verify_snapshot(disc, cancel_event):
    for path, stamp in disc.stamps.items():
        if cancel_event.is_set():
            raise TaskCancelled()
        info = path.stat()
        if (info.st_size, info.st_mtime_ns) != stamp:
            raise ValueError("Disc contents changed. Reload the folder before checking again.")


def preflight(request: DiyRequest, cancel_event, progress) -> Preflight:
    """Check only new physical clips. Reapply PID constraints and warnings to each plan."""
    from .diy_inputs import inspect_inputs

    # Replace the bounded PMT tail probe with the full checker's verdict.
    findings = [f for f in request.scope.findings if f.message != PMT_REPEAT]
    result = replace(request.scope, findings=findings, passed_clips=[], deep_reports={}, verified=0,
                     verified_inputs=[], reused_clips=[], tool=request.tool, tool_stamp=tool_signature(request.tool))
    disc = result.disc
    count = len(result.check_clips)
    total = max(1, disc.size_of(result.check_clips))
    print(translate_text("DIY deep check · {root} · MPLS {lists} · {count} clips").format(
        root=disc.root, lists=", ".join(result.playlists), count=count), flush=True)
    _verify_snapshot(disc, cancel_event)
    if not inspect_inputs(result, cancel_event, lambda label: progress(0, total, label)):
        return result
    auxiliary = {name: auxiliary_type(disc.clips.get(name)) for name in result.check_clips}
    cache_key = request.tool, result.tool_stamp, result.compatible
    # Save only fully verified reports. A retry validates the entire source
    # snapshot and checker signature before consulting even a partial cache.
    cached = disc.deep_checks.setdefault(cache_key, {})
    need_image = any(method and name not in cached for name, method in auxiliary.items())
    with disc_files.session(disc.image if need_image else None):
        _check_clips(request, result, auxiliary, cancel_event, progress, total, cached)
    _verify_snapshot(disc, cancel_event)
    if tool_signature(request.tool) != result.tool_stamp:
        disc.deep_checks.pop(cache_key, None)
        raise ValueError(translate_text("tsMuxeR changed during preflight. Check the disc again."))
    if result.reused_clips:
        print(translate_text("Reusing DIY deep check · {root} · {count} clips").format(
            root=disc.root, count=len(result.reused_clips)), flush=True)
    counts = result.counts
    print(translate_text(
        "DIY finished · {verified}/{count} clips verified · Blockers {errors} · Warnings {warnings} · For review {notes}"
    ).format(verified=result.verified, count=count, errors=counts["Blocker"], warnings=counts["Warning"],
             notes=counts["Review"]), flush=True)
    return result


def _check_clips(request, result, auxiliary, cancel_event, progress, total, cached):
    disc = result.disc
    count = len(result.check_clips)
    done = 0
    for number, name in enumerate(result.check_clips, 1):
        if cancel_event.is_set():
            raise TaskCancelled()
        path = disc.media.get(name)
        if path is None:
            # The missing source is already a blocker in the inventory.
            print(translate_text("Missing M2TS"), name, flush=True)
            continue
        size = disc.sizes[name]
        reused = name in cached
        source = None if disc.image or reused else os.path.realpath(path)
        method = translate_text("Reused deep check") if reused else auxiliary[name] or "tsMuxeR"
        label = f"{method} · {number}/{count} · {path.name}"
        progress(done, total, label)
        print(label, flush=True)
        start = last_log = time.monotonic()
        position = 0

        def update(offset):
            nonlocal position, last_log
            if auxiliary[name] and cancel_event.is_set():
                raise TaskCancelled()
            now = time.monotonic()
            if size and (offset is not None or position):
                # The header probe can reopen the file. Wait for validation before reporting completion.
                position = max(position, min(offset or 0, size - 1))
                detail = translate_text("Clip {percent:.1f}%").format(percent=min(99.9, 100 * position / size))
            else:
                detail = f"{now - start:.1f} s"
            progress(done + position, total, f"{label} · {detail}")
            if now - last_log >= 1:
                print(f"\r{label} · {detail}", end="", flush=True)
                last_log = now

        previous = len(result.findings)
        verified = False
        try:
            if reused:
                result.deep_reports[name] = cached[name]
                result.reused_clips.append(name)
            elif auxiliary[name]:
                with disc_files.open_binary(path) as stream:
                    result.deep_reports[name] = check_auxiliary(stream, disc.clips[name], update)
            else:
                _deep_check(request.tool, path, cancel_event, result,
                            lambda process: update(_read_position(process, source)))
            if not auxiliary[name]:
                _validate_transport(result.deep_reports[name], path, result)
        except (OSError, KeyError, TypeError, ValueError, struct.error) as exc:
            result.findings.append(Finding("Transport check failed", translate_text(str(exc)),
                                           clip=name, blocking=True))
        else:
            if not reused:
                cached[name] = result.deep_reports[name]
            verified = True
            result.verified += 1
            if len(result.findings) == previous and not any(
                    issue.blocking and issue.clip == name for issue in result.findings):
                result.passed_clips.append(name)
        finally:
            if last_log != start:
                print(flush=True)
        for issue in result.findings[previous:]:
            print(path.name, translate_text(issue.message), issue.detail, flush=True)
        if verified and not reused:
            print(translate_text("Verified {clip} in {seconds:.1f} s").format(
                clip=path.name, seconds=time.monotonic() - start), flush=True)
        done += size
        progress(done, total, label)
