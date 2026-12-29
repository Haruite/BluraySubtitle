"""Group authored playlist windows. Only physical overlap on the same disc can be shared."""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING
import os

import soundfile

from src.bdmv.chapter import Chapter, PTS_HZ
from src.core.i18n import translate_text as tr
from src.core.tool_paths import require_tool_path
from src.runtime import TaskCancelled
from .chapter_files import chapter_document, chapter_entries
from .edition_subtitles import validate_subtitle
from .ordered_chapters import (
    NS, Edition, Span, apply_editions, concatenate, identify_layout, ordered_document, video_cues,
)

if TYPE_CHECKING:
    from .disc_pipeline import DiscJob


@dataclass(frozen=True)
class Version:
    path: str
    start: int
    end: int
    name: str
    angle: int = 1


@dataclass(frozen=True)
class DiscEditions:
    main: Version
    others: tuple[Version, ...]
    linked: bool = False


@dataclass(frozen=True)
class EditionPlan:
    jobs: tuple[DiscJob, ...]
    editions: tuple[Edition, ...]
    linked: bool


def companion(output):
    return str(Path(output).with_suffix('.segments.mkv'))


def validate_outputs(groups, outputs, *, occupied=(), disabled=False, tools=False, subtitles=None,
                     subtitle_mode='soft', gaps=False):
    if not groups:
        return ()
    if disabled or not groups.keys() <= outputs.keys():
        raise ValueError(tr('Check the main rows selected for multi-edition MKV.'))
    if gaps:
        raise ValueError(tr('Disable audio gap export for multi-edition MKV.'))
    paths = []
    for key, group in groups.items():
        path = outputs[key]
        if not group.others or Path(path).suffix.lower() != '.mkv':
            raise ValueError(tr('Check the main rows selected for multi-edition MKV.'))
        if subtitles and path in subtitles:
            validate_subtitle(subtitles[path], subtitle_mode, [_ns(v.end - v.start) for v in (group.main, *group.others)])
        if group.linked:
            target = companion(path)
            if os.path.lexists(target):
                raise FileExistsError(tr('Output file already exists: {path}').format(path=target))
            if os.path.normcase(target) in occupied or target in paths:
                raise ValueError(tr('Duplicate output path: {path}').format(path=target))
            paths.append(target)
    if tools:
        for tool in ('MKV_EXTRACT_PATH', 'MKV_PROP_EDIT_PATH', 'MKV_MERGE_PATH'):
            require_tool_path(tool)
    return paths


def _ns(ticks):
    return round(ticks * NS / PTS_HZ)


def windows(timeline, start, end):
    """Keep the original PlayItem index for matching STN slots on repeated clips."""
    if not 0 <= start < end <= timeline.duration:
        raise ValueError(tr('Check the main rows selected for multi-edition MKV.'))
    return tuple(((item.stem, item.stc), item.source_in + max(0, start - item.start),
                  item.source_in + min(end, item.end) - item.start, index)
                 for index, item in enumerate(timeline.items) if item.start < end and start < item.end)


def common_windows(first, second):
    return tuple((i, j, min(b, d) - max(a, c)) for clip, a, b, i in first for key, c, d, j in second
                 if clip == key and a < d and c < b)


def episode_track_windows(main, timeline, version, other):
    """For an authored whole-episode replacement, match STN slots on the unchanged neighbouring episodes."""
    if ((main.start, main.end) != (version.start, version.end) or timeline.duration != other.duration
            or len(timeline.items) != len(other.items)):
        return ()
    changed = [(a, b) for a, b in zip(timeline.items, other.items) if a != b]
    if len(changed) != 1 or any((item.start, item.end) != (main.start, main.end) for item in changed[0]):
        return ()
    return tuple((i, i, item.end - item.start) for i, item in enumerate(timeline.items)
                 if item.end - item.start >= 60 * PTS_HZ and item == other.items[i])


def aligned_episode(main, timeline, version, other):
    """Match one full episode by its internal marks and the exact clocks of every reused scene."""
    duration = main.end - main.start
    if version.start or version.end != other.duration or version.end != duration:
        return False

    def marks(t, start):
        return [v - start for v in t.marks if start < v < start + duration - 2 * PTS_HZ]

    expected = marks(timeline, main.start)
    if len(expected) < 2 or expected != marks(other, 0):
        return False
    original = windows(timeline, main.start, main.end)
    shared = common_windows(original, windows(other, 0, duration))
    if len(original) != 1 or not shared:
        return False
    for i, j, _ in shared:
        a, b = timeline.items[i], other.items[j]
        if a.source_in - a.start + main.start != b.source_in - b.start:
            return False
    return True


def match_tracks(slots, candidates, shared):
    """A language or STN ordinal alone cannot distinguish commentary or multiple dubs."""
    def pid(track, index):
        values = track.get('_mpls_pid_by_play_item', ())
        return values[index] if index < len(values) else None

    matches = []
    for slot in slots:
        options = [other for other in candidates
                   if other.get('_mpls_append_compatible', True)
                   and slot['_mpls_bucket'] == other['_mpls_bucket']
                   and slot['codec_name'] == other['codec_name']
                   and all(pid(slot, i) is not None and pid(slot, i) == pid(other, j)
                           for i, j, _ in shared)]
        matches.append(options[0] if len(options) == 1 and shared else None)
    return matches


def _map_slots(source, version, candidates, shared):
    result = []
    for slot, other in zip(source.slots, match_tracks(source.slots, candidates, shared), strict=True):
        if not other:
            raise ValueError(tr('Track {track} is not shared with {name}. Select common tracks.').format(
                track=slot.get('track_name') or slot['pid'], name=version.name))
        copied = {k: slot[k] for k in ('type', 'order', 'target', 'track_name', 'language', '_name_evidence',
                                       'delay_ms', 'dv_base_pid') if k in slot}
        result.append(dict(other, **copied))
    return tuple(result)


def _storage_key(source, clip, index):
    # Two alternates can share a clip absent from the default edition. Never reuse
    # its audio or captions if the authored slot maps to another PID on that clip.
    pids = tuple(s['_mpls_pid_by_play_item'][index] for s in source.slots if not s.get('_episode_commentary'))
    return (clip, pids) if None not in pids else (clip, source.path, index)


def _store_version(physical, coverage, jobs, alternate):
    """Reuse exact intersections, including subranges of long episode clips, across all versions."""
    runs = []
    cursor = alternate.start
    for clip, a, b, index in physical:
        known = coverage.setdefault(_storage_key(alternate, clip, index), [])
        bounds = sorted({a, b, *(x for left, right, _, _ in known for x in (left, right) if a < x < b)})
        for left, right in zip(bounds, bounds[1:]):
            size = right - left
            for x, y, block, offset in known:
                if x <= left and right <= y:
                    local = offset + left - x
                    break
            else:
                previous = jobs[-1].sources[0]
                if previous.path == alternate.path and previous.angle == alternate.angle and previous.end == cursor:
                    block, local = len(jobs) - 1, cursor - previous.start
                    jobs[block] = replace(jobs[block], sources=(replace(previous, end=cursor + size),))
                else:
                    block, local = len(jobs), 0
                    source = replace(alternate, start=cursor, end=cursor + size)
                    jobs.append(replace(jobs[0], sources=(source,), cover='', chapters=()))
                known.append((left, right, block, local))
            if runs and runs[-1][0] == block and runs[-1][1] + runs[-1][2] == local:
                runs[-1] = (block, runs[-1][1], runs[-1][2] + size)
            else:
                runs.append((block, local, size))
            cursor += size
    return tuple(Span(str(block), _ns(offset), _ns(offset + size)) for block, offset, size in runs)


def plan_group(job, group, streams, titles=None):
    main = group.main
    if (len(job.sources) != 1 or job.sources[0].angle != main.angle or not group.others
            or sum(s['type'] == 'video' and s.get('_mpls_bucket') != 'DVStreamEntries'
                   for s in job.sources[0].slots) != 1):
        raise ValueError(tr('Multi-edition MKV requires one main playlist with its own video and tracks.'))
    source = replace(job.sources[0], edition_part=True)
    job = replace(job, sources=(source,))
    native = replace(source, slots=tuple(s for s in source.slots if not s.get('_episode_commentary')))
    chapter = Chapter(source.path)
    if (Path(source.path), source.start, source.end) != (Path(main.path), main.start, main.end):
        raise ValueError(tr('Check the main rows selected for multi-edition MKV.'))
    main_timeline = chapter.for_angle(main.angle).timeline if main.angle != 1 else chapter.timeline
    base = windows(main_timeline, main.start, main.end)
    coverage = {}
    elapsed = 0
    for clip, a, b, index in base:
        coverage.setdefault(_storage_key(source, clip, index), []).append((a, b, 0, elapsed))
        elapsed += b - a
    jobs = [job]
    editions = [Edition(0, main.name, True, (Span('0', 0, _ns(elapsed)),), chapter_document(job.chapters, 'xml'))]
    seen = {tuple(w[:3] for w in base)}
    for version in group.others:
        path = Path(version.path)
        angle = path == Path(main.path)
        if path.parent != Path(main.path).parent or path.suffix.lower() != '.mpls':
            raise ValueError(tr('Check the main rows selected for multi-edition MKV.'))
        if angle:
            if version.angle == main.angle or (version.start, version.end) != (main.start, main.end):
                raise ValueError(tr('Check the main rows selected for multi-edition MKV.'))
            timeline = chapter.for_angle(version.angle).timeline
        else:
            other = Chapter(version.path)
            if other.angle_count != 1 or version.angle != 1:
                raise ValueError(tr('Check the main rows selected for multi-edition MKV.'))
            timeline = other.timeline
        physical = windows(timeline, version.start, version.end)
        signature = tuple(w[:3] for w in physical)
        shared = common_windows(base, physical)
        if not angle and not shared:
            shared = episode_track_windows(main, main_timeline, version, timeline)
        if ((not angle and not shared) or signature in seen
                or all(any(c == clip and x <= a and b <= y for c, x, y, _ in base)
                       for clip, a, b, _ in physical)):
            raise ValueError(tr('No distinct shared video version found in {name}.').format(name=version.name))
        seen.add(signature)
        # Angles are different clip choices for the very same STN slots and PlayItem indexes.
        if native.slots != source.slots and (angle or not aligned_episode(main, main_timeline, version, timeline)):
            raise ValueError(tr('Cannot align commentary with {name}.').format(name=version.name))
        slots = native.slots if angle else _map_slots(native, version, streams(version.path), shared)
        alternate = replace(source, path=version.path, slots=slots, start=version.start, end=version.end,
                            angle=version.angle)
        spans = _store_version(physical, coverage, jobs, alternate)
        names = (titles or {}).get(os.path.normcase(os.path.normpath(version.path)))
        marks = chapter_entries(timeline, version.start, version.end, names)
        editions.append(Edition(len(editions), version.name, False, spans, chapter_document(marks, 'xml')))
    return EditionPlan(tuple(jobs), tuple(editions), group.linked)


def plan_editions(request, jobs, outputs, streams):
    groups = request.editions
    if not groups:
        return {}
    validate_outputs(groups, outputs, occupied={os.path.normcase(p) for p in jobs},
                     gaps=getattr(request, 'save_audio_gaps', False), disabled=getattr(request, 'demux', False),
                     tools=True)
    from .disc_pipeline import selected_sources
    keep = getattr(request, 'keep_dolby_vision', request.mux_dolby_vision)
    plans = {}
    for key, group in groups.items():
        path = outputs[key]
        job = jobs[path]
        plan = plan_group(replace(job, sources=selected_sources(job, keep)), group, streams, request.chapter_titles)
        if hasattr(request, 'settings') and request.settings.check_corrupted_frames:
            from .frame_check import frame_check_report_path
            for number in range(1, len(plan.jobs)):
                report = frame_check_report_path(path, number)
                if os.path.lexists(report):
                    raise FileExistsError(tr('Frame check report already exists: {path}').format(path=report))
        jobs[path] = plan.jobs[0]
        plans[path] = plan
    return plans


def _publish(files, cancel):
    created = []
    try:
        for source, output in files:
            if cancel and cancel.is_set():
                raise TaskCancelled()
            # Staging is inside the destination directory. Never replace a racing output.
            os.link(source, output)
            created.append((source, output))
    except (OSError, TaskCancelled):
        for source, output in reversed(created):
            if os.path.exists(output) and os.path.samefile(output, source):
                os.unlink(output)
        raise


def _commentary_part(source, original, raw, selected, folder, cancel):
    """Check decoded program audio and cut the already extracted PCM commentary by sample number."""
    path = source.path
    error = tr('Cannot align commentary with {name}.').format(name=path)
    primary = {t.order: t for t in original.tracks}
    program = next((t for t in raw.tracks if t.codec == 'pcm_bluray' and t.order in primary), None)
    if not program or len(program.pieces) != 1 or len(primary[program.order].pieces) != 1:
        raise ValueError(error)
    ref = primary[program.order].pieces[0]
    part = program.pieces[0]
    with soundfile.SoundFile(ref.path) as full, soundfile.SoundFile(part.path) as clip:
        if (full.samplerate, full.channels) != (clip.samplerate, clip.channels):
            raise ValueError(error)
        offset = round((source.start + part.timeline_start - ref.timeline_start) * full.samplerate / PTS_HZ)
        if offset < 0 or offset >= full.frames:
            raise ValueError(error)
        full.seek(offset)
        # LPCM packets can extend past a frame boundary. Only compare the authored overlap.
        count = min(full.frames - offset, clip.frames, round((raw.duration - part.timeline_start)
                                                             * full.samplerate / PTS_HZ))
        if count <= 0 or count < (raw.duration / PTS_HZ - 0.01) * full.samplerate:
            raise ValueError(error)
        while count:
            if cancel and cancel.is_set():
                raise TaskCancelled()
            size = min(count, 65536)
            if full.buffer_read(size, dtype='int32') != clip.buffer_read(size, dtype='int32'):
                raise ValueError(error)
            count -= size

    tracks = list(raw.tracks)
    for slot in selected:
        track = primary[slot['order']]
        if len(track.pieces) != 1 or track.codec != 'pcm_bluray':
            raise ValueError(error)
        piece, = track.pieces
        target = folder / f'commentary-{track.order}.w64'
        with soundfile.SoundFile(piece.path) as pcm:
            rate = pcm.samplerate
            start = round((source.start - piece.timeline_start) * rate / PTS_HZ)
            end = round((source.end - piece.timeline_start) * rate / PTS_HZ)
            if not 0 <= start < end <= pcm.frames:
                raise ValueError(error)
            pcm.seek(start)
            with soundfile.SoundFile(target, 'x', rate, pcm.channels, subtype=pcm.subtype, format='W64') as out:
                remaining = end - start
                while remaining:
                    if cancel and cancel.is_set():
                        raise TaskCancelled()
                    size = min(remaining, 65536)
                    out.buffer_write(pcm.buffer_read(size, dtype='int32'), dtype='int32')
                    remaining -= size
                if out.frames != end - start:
                    raise ValueError(error)
        part = replace(piece, path=str(target), start=0, end=raw.duration, delay=0, samples=end - start,
                       sample_rate=rate)
        tracks.append(replace(track, pieces=(part,)))
    return replace(raw, tracks=tuple(tracks))


def _extract_group(plan, reader, work, primary, progress, extraction_share):
    # tsMuxer reads all non-overlapping ranges on a playlist in one pass.
    sources = [job.sources[0] for job in plan.jobs]
    total = sum(s.end - s.start for s in sources)
    done = 0
    for index, (_, group) in enumerate(groupby(sources, key=lambda source: source.selection())):
        batch = tuple(group)
        duration = sum(s.end - s.start for s in batch)
        phase = progress.section(done / total, (done + duration) / total)
        if index == 0 and primary is not None:
            results = (primary,)
        else:
            scan = phase.section(0, extraction_share)
            scan.stage(tr('Extracting MKV edition segments'))
            results = reader.extract_ranges(batch, work / f'ranges-{index}', scan.tool)
            phase = phase.section(extraction_share, 1)
        offset = 0
        for source, raw in zip(batch, results, strict=True):
            end = offset + source.end - source.start
            yield raw, phase.section(offset / duration, end / duration)
            offset = end
        done += duration


def render_group(plan, work, settings, reader, render, progress, primary=None, *, encode=False):
    """Materialize the default version once, then only runs missing from all previous versions."""
    cancel = reader.cancel
    parts, shifts, clocks = [], [], {}
    settings = replace(settings, remove_silent_tracks=False, remove_duplicate_tracks=False)
    commentary = tuple(s for s in plan.jobs[0].sources[0].slots if s.get('_episode_commentary'))
    first = int(plan.linked)
    # Only the non-linked layout has to remux the whole default version again.
    verify_start = 0.98
    join_start = verify_start
    if len(plan.jobs) - first > 1:
        join_start = 0.94 if encode else (0.85 if plan.linked else 0.65)
    extracted = _extract_group(plan, reader, work, primary, progress.section(0, join_start), 0.05 if encode else 0.5)
    for i, (job, (raw, phase)) in enumerate(zip(plan.jobs, extracted, strict=True)):
        if cancel and cancel.is_set():
            raise TaskCancelled()
        if i == 0:
            primary = raw
        phase = replace(phase, name=tr('Segment {current}/{total} · {name}').format(
            current=i + 1, total=len(plan.jobs), name=progress.name))
        folder = work / f'version-{i}'
        folder.mkdir()
        target = folder / 'part.mkv'
        if i and commentary:
            phase.stage(tr('Processing tracks'))
            source, = job.sources
            raw = _commentary_part(source, primary, raw, commentary, folder, cancel)
            job = replace(job, sources=(replace(source, slots=source.slots + commentary),))
        shift, scale = render(i, replace(job, output=str(target)), folder, settings, raw, phase)
        parts.append(target)
        shifts.append(_ns(shift))
        clocks[str(i)] = shifts[-1], scale
    output = plan.jobs[0].output
    files = []
    main = parts[0] if plan.linked else work / 'complete.mkv'
    body = work / 'segments.mkv' if plan.linked else main
    if len(parts[first:]) == 1:
        body, starts = parts[first], (0,)
    else:
        starts = concatenate(parts[first:], body, cancel, progress.section(join_start, verify_start), markers=True)
    progress.section(verify_start, 1).stage(tr('Writing and verifying MKV editions'))
    uid = ''
    paths = (main, body) if plan.linked else (body,)
    info = identify_layout(paths, cancel, linked=plan.linked)
    properties = info[-1]['container']['properties']
    bounds = (*starts[1:], properties['duration'])
    if plan.linked:
        bounds = (info[0]['container']['properties']['duration'], *bounds)
        uid = properties['segment_uid']
        files.append((body, companion(output)))
    layout = {'0': (shifts[0], '')}
    for i, start in enumerate(starts, first):
        layout[str(i)] = (start + shifts[i], uid)
    for edition in plan.editions:
        for span in edition.spans:
            if layout[span.path][0] + span.end > bounds[int(span.path)] + 1_000_000:
                raise ValueError(tr('Invalid chapter time range in edition {name} · {path}').format(
                    name=edition.name, path=output))
    cues = {}
    if any(len(e.spans) > 1 for e in plan.editions):
        for path, metadata in zip(paths, info):
            cues['' if path == main else uid] = video_cues(path, metadata, work, cancel)
    document = ordered_document(plan.editions, layout, clocks=clocks, cues=cues)
    apply_editions(main, document, work, cancel)
    files.append((main, output))
    _publish(files, cancel)
