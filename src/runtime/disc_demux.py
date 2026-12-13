"""Plan Blu-ray intervals from STN slots and extract only their selected transport streams."""
from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event, Lock
from typing import Callable

from src.bdmv.chapter import Chapter, PTS_HZ, clip_file_range
from src.bdmv.m2ts import DISC_CODECS, M2TS
from src.bdmv.mpls import MPLS
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command, run_command_with_progress
from src.runtime import TaskCancelled

# PlayItem clocks are 45 kHz, while the editor and all intervals below use 90 kHz.
_RATES = {1: '24000/1001', 2: '24', 3: '25', 4: '30000/1001', 6: '50', 7: '60000/1001'}


@dataclass(frozen=True)
class Source:
    path: str
    slots: tuple[dict, ...]
    start: int = 0
    end: int = 0


@dataclass(frozen=True)
class Piece:
    path: str
    start: int
    end: int
    delay_ms: int = 0
    cue_bounds_ms: tuple[int, int] | None = None


@dataclass(frozen=True)
class Track:
    kind: str
    codec: str
    language: str
    pieces: tuple[Piece, ...]
    target: str = ''
    info: str = ''
    enhancement: bool = False
    audio_runs: tuple[tuple[float, float], ...] = ()
    order: int = 0


@dataclass(frozen=True)
class DiscMedia:
    tracks: tuple[Track, ...]
    duration: int
    chapters: tuple[int, ...] = ()
    cover: str = ''
    fps: str = ''
    enhancement: str = ''
    work_folder: str = ''
    warnings: tuple[str, ...] = ()
    video_clips: tuple[tuple[Clip, int], ...] = ()

    @property
    def video(self) -> str:
        return next((t.pieces[0].path for t in self.tracks if t.kind == 'video'), '')

    @property
    def shift_ms(self) -> int:
        return max(0, -min((round(t.pieces[0].start / 90) + t.pieces[0].delay_ms for t in self.tracks), default=0))


@dataclass(frozen=True)
class Clip:
    index: int
    path: Path
    start: int
    end: int
    source_in: int
    file_start: int | None
    file_end: int | None

    def offset(self) -> int:
        """Convert the authored IN time to a file-relative 90 kHz offset."""
        origin = self.file_start
        if origin is None:
            origin = M2TS(str(self.path)).get_first_pts(m2ts=True)
            if origin is None:
                raise DemuxError(translate_text('Missing clip information for {path}.').format(path=self.path))
        return max(0, self.source_in - origin)


@dataclass(frozen=True)
class Selection:
    slot: dict
    pid: int
    codec: str
    info: str
    delay_ms: int


class DemuxError(RuntimeError):
    """A source/track failure eligible for a narrower retry."""


def _no_data(path: str, pid: int) -> RuntimeError:
    return RuntimeError(translate_text('Unable to extract {clip} PID {pid}. {error}').format(
        clip=path, pid=pid, error=translate_text('No data for PID {pid}.').format(pid=pid)))


def _run(command, cancel_event: Event | None, *, probe=False, progress: Callable[[int], None] | None = None):
    if probe:
        # The JSON listing is input to the parser, not a human-readable log.
        result = run_command(
            command, capture_output=True, text=True, encoding='utf-8-sig', errors='replace',
            timeout=120, cancel_event=cancel_event,
        )
        if result.stderr:
            print(result.stderr, end='', flush=True)
    else:
        result = run_command_with_progress(
            command, progress_pattern=r'(\d{1,3}(?:\.\d+)?)% complete', progress=progress,
            cancel_event=cancel_event, log_template='tsMuxer command: {command}',
        )
    if result.returncode:
        error = (result.stderr or result.stdout or '').strip()
        if probe:
            try:
                error = json.loads(result.stdout)['error']['message']
            except (ValueError, KeyError, TypeError) as cause:
                raise RuntimeError(translate_text('Use the tsMuxer executable from teaching-droid/tsMuxer.')) from cause
        raise DemuxError(error[-1500:] or str(result.returncode))
    return result.stdout


def _link_directory(source: Path, destination: Path) -> None:
    # Windows junctions work across local volumes without developer mode. The directory
    # belongs to the task and TemporaryDirectory does not traverse incoming junctions.
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(source), str(destination))
    else:
        destination.symlink_to(source, target_is_directory=True)


def _playlist(path: Path, clips: list[Clip], folder: Path, *, original: bool, dts_join: bool) -> Path:
    """Keep the original playlist unless timing or the selected range needs an edit."""
    if original and not dts_join:
        return path
    playlist = MPLS(str(path), strict=False)
    body = playlist.data['PlayList']
    items = [body['PlayItems'][c.index] for c in clips]
    if dts_join:
        # For a join of whole files tsMuxer already trims overlapping PES by PTS.
        # Condition 5 triggers a second, cumulative frame removal in its packetizer.
        # Keep the join seamless (6) without applying that extra correction.
        for item in items[1:]:
            if item['ConnectionCondition'] == 5:
                item['ConnectionCondition'] = 6
                original = False
    if original:
        return path
    bdmv = folder / 'BDMV'
    (bdmv / 'PLAYLIST').mkdir(parents=True)
    for name in ('STREAM', 'CLIPINF'):
        source = path.parent.parent / name
        if source.is_dir():
            _link_directory(source, bdmv / name)
    for item, clip in zip(items, clips):
        item['INTime'] = clip.source_in // 2
        item['OUTTime'] = (clip.source_in + clip.end - clip.start + 1) // 2
    body['PlayItems'] = items
    body['SubPaths'] = []
    playlist.data['PlayListMark']['PlayListMarks'] = []
    playlist.data['ExtensionDataStartAddress'] = 0
    playlist.data.pop('ExtensionData', None)
    result = bdmv / 'PLAYLIST' / path.name
    playlist.save(str(result))
    return result


def _source_clips(source: Source, duration: int) -> list[Clip]:
    path = Path(source.path)
    if path.suffix.lower() != '.mpls':
        return [Clip(0, path, 0, duration, 0, 0, duration)]
    chapter = Chapter(source.path)
    clips = []
    ranges = {}
    for index, item in enumerate(chapter.timeline.items):
        start, end = max(item.start, source.start), min(item.end, source.start + duration)
        if start < end:
            if item.stem not in ranges:
                ranges[item.stem] = clip_file_range(str(path.parent.parent), item.stem)
            begin, finish = ranges[item.stem]
            file_start = None if begin is None else begin * 2
            file_end = None if finish is None else finish * 2
            stream = path.parent.parent / 'STREAM' / (item.stem + '.m2ts')
            origin = item.source_in
            length = item.end - item.start
            # Some stand-alone playlists keep an earlier clock after reauthoring.
            # Only rebase disjoint, whole-clip references confirmed by the stream.
            if (file_start is not None and file_end is not None
                    and (origin + length <= file_start or origin >= file_end)
                    and abs(file_end - file_start - length) <= 2
                    and M2TS(str(stream)).get_first_pts(m2ts=True) == file_start):
                origin = file_start
            clips.append(Clip(index, stream, start - source.start, end - source.start,
                              origin + start - item.start, file_start, file_end))
    return clips


def _options(start: int, end: int | None) -> list[str]:
    flags = ['MUXOPT', '--no-chapters']
    if start > 0:
        flags.append(f'--cut-start={start / PTS_HZ:.9f}s')
    if end is not None:
        flags.append(f'--cut-end={end / PTS_HZ:.9f}s')
    return flags


def _read_files(directory: Path) -> dict[int, Piece]:
    files = {}
    for file in directory.iterdir():
        match = re.search(r'\.track_(\d+)(?:_\w+)?(?: DELAY ([+-]?\d+)ms)?\.[^.]+$', file.name, re.I)
        if not match or not file.is_file() or file.stat().st_size <= (104 if file.suffix.lower() == '.w64' else 0):
            continue
        pid = int(match[1])
        if pid in files:
            raise DemuxError(translate_text('Ambiguous tsMuxer output for PID {pid}.').format(pid=pid))
        files[pid] = Piece(str(file), 0, 0, int(match[2] or 0))
    return files


class DiscDemuxer:
    """One request shares only immutable reports, never extracted files, between rows."""

    def __init__(self, service, cancel_event: Event | None):
        self.service = service
        self.cancel = cancel_event
        self.progress: Callable[[int], None] | None = None
        self.exe = require_tool_path('TS_MUXER_PATH')
        self.reports = {}
        self.lock = Lock()

    def for_part(self, index: int, count: int, progress: Callable[[int], None] | None = None) -> DiscDemuxer:
        """Give a provider or track group its own progress range, sharing the probe cache."""
        report = progress or self.progress
        if report is None or (count == 1 and progress is None):
            return self
        reader = copy.copy(self)
        reader.progress = lambda value: report((index * 1000 + value) // count)
        return reader

    def probe(self, path: Path, *, cache=True) -> dict:
        with self.lock:
            if path in self.reports:
                return self.reports[path]
            try:
                report = json.loads(_run([self.exe, '--json', str(path)], self.cancel, probe=True))
            except json.JSONDecodeError as error:
                raise RuntimeError(translate_text('Use the tsMuxer executable from teaching-droid/tsMuxer.')) from error
            if not isinstance(report, dict) or report.get('listing') != 'tracks' or not isinstance(report.get('tracks'), list):
                raise RuntimeError(translate_text('Invalid tsMuxer JSON track listing.'))
            if 'error' in report:
                raise DemuxError(str(report['error']))
            if cache:
                self.reports[path] = report
            return report

    def _input(self, source: Source, clips: list[Clip], folder: Path, single: bool):
        path = Path(source.path)
        first, last = clips[0], clips[-1]
        if single or path.suffix.lower() != '.mpls':
            start = first.offset()
            length = first.end - first.start
            cut_end = first.file_end is None or first.source_in + length < first.file_end
            return first.path, _options(start, start + length if cut_end else None)
        timeline = Chapter(source.path).timeline
        original = (first.start + source.start == 0 and last.end + source.start == timeline.duration
                    and all(c.source_in == timeline.items[c.index].source_in for c in clips))
        whole = all(c.file_start == c.source_in and c.file_end is not None
                    and abs(c.file_end - c.source_in - (c.end - c.start)) <= 2 for c in clips)
        dts_join = whole and len(clips) > 1 and any(
            DISC_CODECS.get(s['codec_name']) == 'A_DTS' for s in source.slots
        )
        playlist = _playlist(path, clips, folder, original=original, dts_join=dts_join)
        # Entire clips have no widened keyframe edges. Do not probe their files again.
        if whole or (original and all(c.file_start is None or c.file_end is None for c in clips)):
            return playlist, _options(0, None)
        # played can widen a PlayItem to surrounding key pictures. Trim the residual
        # at the two outer boundaries, including authored partial PlayItems.
        listing = self.probe(playlist, cache=playlist == path)
        parts = listing.get('clips') or []
        if len(parts) != len(clips):
            raise DemuxError(translate_text('Invalid tsMuxer JSON track listing.'))
        start = first.source_in - round(parts[0]['inSeconds'] * PTS_HZ)
        end = start + last.end - first.start
        if not original and not all((c.path.parent.parent / 'CLIPINF' / (c.path.stem + '.clpi')).is_file() for c in clips):
            raise DemuxError(translate_text('Missing clip information for {path}.').format(path=source.path))
        return playlist, _options(start, end if end < round(listing['durationSeconds'] * PTS_HZ) else None)

    def _extract(self, source: Source, clips: list[Clip], selections: list[Selection],
                 work: Path, fps: str, *, single=False) -> dict[int, Piece]:
        work.mkdir()
        path, options = self._input(source, clips, work, single)
        options += ['--demux', '--playlist-clips=played']
        rows = [' '.join(options)]
        for selection in selections:
            fields = [selection.codec, f'"{path}"', f'track={selection.pid}']
            if selection.delay_ms:
                fields.append(f'timeshift={selection.delay_ms}ms')
            if selection.codec == 'A_LPCM':
                fields.append('w64')
            elif selection.codec == 'S_HDMV/PGS':
                fields.append('no-forced-track')
                if fps:
                    fields.append('fps=' + fps)
            rows.append(', '.join(fields))
        meta = work / 'input.meta'
        meta.write_text('\n'.join(rows) + '\n', encoding='utf-8')
        target = work / 'tracks'
        target.mkdir()
        print(translate_text('Extracting {source} with tsMuxer. PIDs {pids}').format(
            source=path, pids=', '.join(str(t.pid) for t in selections)))
        log = _run([self.exe, str(meta), str(target)], self.cancel, progress=self.progress)
        files = _read_files(target)
        # At a cut, the final packet-aligned offset may be reported only in the log.
        for number, delay in re.findall(r'The sound of track (\d+) starts (\d+) ms after the first picture', log):
            if 1 <= int(number) <= len(selections):
                pid = selections[int(number) - 1].pid
                if pid in files:
                    files[pid] = replace(files[pid], delay_ms=int(delay))
        return {
            s.pid: replace(files[s.pid], start=clips[0].start, end=clips[-1].end)
            for s in selections if s.pid in files and (
                s.slot['codec_name'] != 'truehd' or files[s.pid].path.lower().endswith('.thd')
            )
        }

    def _textst(self, path: Path, pid: int, folder: Path, start: int, end: int,
                cut: int = 0) -> Piece:
        # --demux would render text as pictures. Native TextST needs a Matroska destination.
        folder.mkdir()
        target = folder / 'text.mks'
        flags = _options(cut, cut + end - start if end > start else None)
        line = f'S_TEXT/UTF8, "{path}", track={pid}, keep-text, keep-textst'
        meta = folder / 'text.meta'
        meta.write_text(' '.join(flags) + '\n' + line + '\n', encoding='utf-8')
        _run([self.exe, str(meta), str(target)], self.cancel, progress=self.progress)
        if not target.is_file() or not target.stat().st_size:
            raise DemuxError(translate_text('No data for PID {pid}.').format(pid=pid))
        info = self.service._mkvmerge_identify_json(str(target))
        tracks = info.get('tracks', [])
        if len(tracks) != 1 or tracks[0].get('properties', {}).get('codec_id') != 'S_HDMV/TEXTST':
            raise DemuxError(translate_text('TextST could not be preserved in {path}.').format(path=path))
        first = tracks[0]['properties'].get('minimum_timestamp')
        last = info.get('container', {}).get('properties', {}).get('duration')
        if first is None or last is None or first >= last:
            raise DemuxError(translate_text('No data for PID {pid}.').format(pid=pid))
        return Piece(str(target), start, end, cue_bounds_ms=(round(first / 1e6), round(last / 1e6)))

    @staticmethod
    def _text_clips(source: Source, slot: dict, clips: list[Clip]):
        """Resolve TextST SubPlayItems directly. tsMuxer lists only the first external clip."""
        occurrences = slot.get('_mpls_occurrences')
        seen = set()
        for clip in clips:
            occ = occurrences[clip.index] if occurrences is not None else slot
            if not occ:
                continue
            pid = int(occ['pid'])
            subpath = occ.get('subclips')
            if subpath is None:
                origin = clip.file_start if clip.file_start is not None else clip.source_in
                yield clip.path, pid, clip.start, clip.end, clip.source_in - origin
                continue
            if (subpath, pid) in seen:
                continue
            seen.add((subpath, pid))
            timeline = Chapter(source.path).timeline
            for name, begin, finish, sync_item, sync_start in subpath:
                reference = timeline.items[sync_item]
                position = reference.start + 2 * sync_start - reference.source_in - source.start
                start = max(0, position)
                end = min(clips[-1].end, position + 2 * (finish - begin))
                if start < end:
                    yield clip.path.with_name(name + '.m2ts'), pid, start, end, begin * 2 + start - position

    def _missing(self, slot, path, pid, error, *, entire_track=False) -> str:
        if entire_track or slot['type'] == 'video' or not self.service.allow_partial_missing_non_video_tracks:
            raise RuntimeError(translate_text('Unable to extract {clip} PID {pid}. {error}').format(
                clip=path, pid=pid, error=error)) from error
        warning = translate_text('Leaving a gap for {clip} PID {pid}. {error}').format(
            clip=path, pid=pid, error=error)
        self.service._progress(text=warning)
        return warning

    def _plans(self, source: Source, clips: list[Clip]):
        """Index by selected slot, never by the representative PID of a playlist."""
        details = {}
        for clip in clips:
            if clip.path in details:
                continue
            if not clip.path.is_file():
                raise FileNotFoundError(clip.path)
            physical = {int(t['pid']): t for t in self.service._m2ts_track_streams(str(clip.path))}
            try:
                report = self.probe(clip.path)
            except DemuxError as error:
                print(translate_text('[remux-fallback] tsMuxer JSON probe failed for {clip}. {error}').format(
                    clip=clip.path, error=error))
                report = {}
            details[clip.path] = physical, {t['id']: t for t in report.get('tracks', []) if 'id' in t}
        plans = []
        fps = ''
        for slot in source.slots:
            expected_codec = DISC_CODECS.get(slot['codec_name'])
            if not expected_codec or slot.get('_mpls_append_compatible') is False:
                raise ValueError(translate_text('tsMuxer cannot extract this Blu-ray stream type.'))
            by_clip = []
            if slot['codec_name'] == 'textst':
                plans.append(by_clip)
                continue
            occurrences = slot.get('_mpls_occurrences')
            for c in clips:
                occ = occurrences[c.index] if occurrences is not None else slot
                if not occ:
                    by_clip.append(None)
                    continue
                pid = int(occ['pid'])
                if slot['type'] == 'video' and not fps:
                    fps = _RATES.get(occ.get('FrameRate'), '')
                physical, offered = details[c.path]
                row = physical.get(pid)
                # PAT/PMT rows also have a human-readable stream_type label.
                expected = occ.get('stream_type_id', occ.get('stream_type'))
                if row and expected is not None and row.get('stream_type_id') != expected:
                    raise RuntimeError(translate_text(
                        '{clip}.m2ts PID 0x{pid:04X} has {actual}, expected {expected}'
                    ).format(clip=c.path.stem, pid=pid, actual=row['codec_name'], expected=slot['codec_name']))
                probe = offered.get(pid, {})
                actual = probe.get('codec')
                # The disc pair is often listed as A_AC3. Read it as A_MLP so a
                # resync cannot leave AC-3 frames inside the lossless output.
                if actual == 'A_AC3' and slot['codec_name'] == 'truehd':
                    actual = 'A_MLP'
                if actual and actual != expected_codec:
                    raise RuntimeError(translate_text(
                        '{clip}.m2ts PID 0x{pid:04X} has {actual}, expected {expected}'
                    ).format(clip=c.path.stem, pid=pid, actual=actual, expected=expected_codec))
                if not row and physical and (slot['type'] == 'video' or not self.service.allow_partial_missing_non_video_tracks):
                    raise RuntimeError(translate_text(
                        '{clip}.m2ts does not expose PID 0x{pid:04X} in PAT/PMT'
                    ).format(clip=c.path.stem, pid=pid))
                selection = Selection(slot, pid, expected_codec, probe.get('info', ''), int(probe.get('delayMs', 0)))
                by_clip.append((selection, bool(row and actual)))
            if not any(by_clip) or (slot['type'] == 'video' and not all(by_clip)):
                raise _no_data(source.path, slot['pid'])
            plans.append(by_clip)
        known_pids = {path: physical.keys() | offered.keys() for path, (physical, offered) in details.items()
                      if physical and offered}
        return plans, fps, known_pids

    def _batch(self, source, clips, selections, folder, fps):
        """Isolate a failed PID without rereading the playlist for every healthy track."""
        files = {}
        pending = [selections]
        attempt = 0
        while pending:
            batch = pending.pop()
            target = folder if not attempt else folder.with_name(f'{folder.name}-retry-{attempt}')
            attempt += 1
            try:
                outputs = self._extract(source, clips, batch, target, fps)
            except DemuxError as error:
                print(translate_text('[remux-fallback] tsMuxer demux failed for {clip}. {error}').format(
                    clip=source.path, error=error))
                outputs = {}
            files.update(outputs)
            if len(batch) == 1:
                continue
            missing = [s for s in batch if s.pid not in outputs]
            if not missing:
                continue
            if len(missing) < len(batch):
                # A successful single-clip pass already identified the missing
                # PIDs. Go straight to the M2TS retry instead of replaying the MPLS.
                if len(clips) > 1 or not source.path.lower().endswith('.mpls'):
                    pending.append(missing)
            else:
                # With a shared buffer overflow tsMuxer may not identify a PID.
                # Separate high-bitrate video first, then audio from subtitles.
                kind = next((k for k in ('video', 'audio') if any(s.slot['type'] == k for s in batch)), '')
                first = [s for s in batch if s.slot['type'] == kind]
                rest = [s for s in batch if s.slot['type'] != kind]
                if not first or not rest:
                    middle = len(batch) // 2
                    first, rest = batch[:middle], batch[middle:]
                pending.extend((rest, first))
        return files

    def extract(self, source: Source, work: Path) -> DiscMedia:
        work.mkdir()
        duration = source.end - source.start
        if not source.end:
            path = Path(source.path)
            if path.suffix.lower() == '.mpls':
                duration = Chapter(source.path).timeline.duration - source.start
            else:
                # A standalone SP can have a CLPI even when no playlist refers to it.
                # The transport duration in a JSON listing may omit the final frames.
                begin, finish = clip_file_range(str(path.parent.parent), path.stem)
                if begin is not None and finish is not None and finish > begin:
                    duration = (finish - begin) * 2
                else:
                    duration = round(self.probe(path).get('durationSeconds', 0) * PTS_HZ)
        clips = _source_clips(source, duration)
        if not clips or clips[-1].end != duration:
            raise ValueError(translate_text('No usable PlayItems in {path}.').format(path=source.path))
        plans, fps, known_pids = self._plans(source, clips)
        # A stable PID across adjacent PlayItems can be read in one pass. Group equal
        # windows so a changing commentary track never splits the main video.
        groups = {}
        text_jobs = []
        warnings = []
        pieces = [[] for _ in source.slots]
        for index, plan in enumerate(plans):
            slot = source.slots[index]
            if slot['codec_name'] == 'textst':
                text_jobs.extend((index, clip) for clip in self._text_clips(source, slot, clips))
                continue
            i = 0
            while i < len(plan):
                if not plan[i]:
                    i += 1
                    continue
                selection, recognised = plan[i]
                end = i + 1
                if recognised:
                    while end < len(plan) and plan[end] and plan[end][1]:
                        following = plan[end][0]
                        if (following.pid, following.codec) != (selection.pid, selection.codec):
                            break
                        end += 1
                key = (i, end, recognised)
                # A video-only tail need not make us read the whole prefix twice.
                # Reuse a longer pass only if both probes rule out this PID in
                # every remaining clip. The track's own end still defines its gap.
                longer = (i, len(plan), True)
                if (recognised and end < len(plan) and longer in groups and not any(plan[end:])
                        and all(c.path in known_pids and selection.pid not in known_pids[c.path] for c in clips[end:])):
                    key = longer
                groups.setdefault(key, []).append((index, selection, end))
                i = end

        # A completed pass only finishes its own group. Retries reuse the same range.
        passes = len(text_jobs) + len(groups)
        for number, (index, (path, pid, start, end, cut)) in enumerate(text_jobs):
            try:
                self.probe(path)
                pieces[index].append(self.for_part(number, passes)._textst(
                    path, pid, work / f'text-{index}-{number}', start, end, cut=cut,
                ))
            except DemuxError as error:
                warnings.append(self._missing(source.slots[index], path, pid, error))

        for number, ((first, end, recognised), members) in enumerate(groups.items()):
            reader = self.for_part(len(text_jobs) + number, passes)
            window = clips[first:end]
            files = {}
            if recognised:
                # Multiple logical slots can use one physical PID in this interval.
                selected = {s.pid: s for _, s, _ in members}
                files = reader._batch(source, window, list(selected.values()), work / f'group-{number}', fps)
            for index, selection, track_end in members:
                if selection.pid in files:
                    pieces[index].append(replace(files[selection.pid], end=clips[track_end - 1].end))
                    continue
                if recognised and not source.path.lower().endswith('.mpls'):
                    raise _no_data(source.path, selection.pid)
                for pos in range(first, track_end):
                    clip = clips[pos]
                    sel = plans[index][pos][0]
                    folder = work / f'clip-{index}-{pos}'
                    try:
                        piece = reader._extract(source, [clip], [sel], folder, fps, single=True).get(sel.pid)
                        if piece is None:
                            raise DemuxError(translate_text('No data for PID {pid}.').format(pid=sel.pid))
                        pieces[index].append(piece)
                    except DemuxError as error:
                        warnings.append(self._missing(sel.slot, clip.path, sel.pid, error,
                                                      entire_track=len(clips) == 1))

        tracks = []
        for index, (slot, parts) in enumerate(zip(source.slots, pieces)):
            parts.sort(key=lambda p: p.start)
            if not parts:
                raise _no_data(source.path, slot['pid'])
            if slot['type'] == 'video' and len(parts) > 1:
                dest = work / f'video-{index}{Path(parts[0].path).suffix}'
                with dest.open('xb') as stream:
                    for piece in parts:
                        with open(piece.path, 'rb') as src:
                            while block := src.read(4 << 20):
                                if self.cancel and self.cancel.is_set():
                                    raise TaskCancelled()
                                stream.write(block)
                parts = [Piece(str(dest), 0, duration)]
            info = next((x[0].info for x in plans[index] if x and x[0].info), '')
            tracks.append(Track(slot['type'], slot['codec_name'], slot.get('language') or 'und',
                                tuple(parts), slot.get('target', ''), info,
                                slot.get('_mpls_bucket') == 'DVStreamEntries', order=slot.get('order', index)))
        # Raw video carries no seekable container clock. Keep the selected base
        # video PID and original time window for sparse crop samples.
        video = next((plan for slot, plan in zip(source.slots, plans)
                      if slot['type'] == 'video' and slot.get('_mpls_bucket') != 'DVStreamEntries'), ())
        video_clips = tuple((clip, occurrence[0].pid) for clip, occurrence in zip(clips, video))
        return DiscMedia(tuple(tracks), duration, fps=fps, warnings=tuple(warnings), video_clips=video_clips)
