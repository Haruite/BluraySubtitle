"""Extract STN selections on the original playlist clock, or physical tracks from a standalone SP."""
from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Callable

from src.bdmv.chapter import Chapter, PTS_HZ, clip_file_range
from src.bdmv.m2ts import DISC_CODECS, M2TS
from src.bdmv.mpls import parameter_boundaries, tracks_for_windows
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path, tool_path
from src.exports.utils import run_command_with_progress
from src.runtime.chapter_files import ChapterEntries
from src.runtime.disc_errors import DiscErrorLog
from src.runtime.video_timeline import main_video_track, track_delay_ms

_RATES = {1: '24000/1001', 2: '24', 3: '25', 4: '30000/1001', 6: '50', 7: '60000/1001'}
_CATEGORIES = {
    'PrimaryVideoStreamEntries': 'video', 'PrimaryAudioStreamEntries': 'audio',
    'PrimaryPGStreamEntries': 'pg', 'SecondaryPGStreamEntries': 'pip-pg',
    'SecondaryAudioStreamEntries': 'secondary-audio', 'SecondaryVideoStreamEntries': 'secondary-video',
    'DVStreamEntries': 'dv',
}


def disc_delays_ms(starts: dict, reference: int | None) -> dict:
    """Keep signed differences from the base video, even when audio precedes it."""
    if reference is None:
        reference = min(0, min(starts.values(), default=0))
    return {key: track_delay_ms(pts, reference, 90) for key, pts in starts.items()}


def standalone_starts(path: Path, streams) -> dict[str, int]:
    """Reuse the probed stream timestamps on the standalone clip's presentation clock."""
    starts = {}
    for row in streams:
        if row['codec_type'] not in ('audio', 'video') or 'dv_base_pid' in row:
            continue
        samples = [s for s in row['_detail_streams'] if s.get('start_time') not in (None, 'N/A')]
        if samples:
            # TrueHD and its AC-3 compatibility stream can share a transport PID.
            sample = next((s for s in samples if s.get('codec_name') == row['codec_name']), samples[0])
            starts[row['index']] = round(float(sample['start_time']) * PTS_HZ)
    start, _ = clip_file_range(str(path.parents[1]), path.stem)
    if start is not None:
        origin = 2 * start
    else:
        video = main_video_track(streams)
        origin = starts[video['index']] if video and video['index'] in starts else min(starts.values(), default=0)
    return {tid: pts - origin for tid, pts in starts.items()}


def _selector(slot: dict) -> str:
    bucket = slot.get('_mpls_bucket')
    if bucket and not slot.get('_physical_pid'):
        return f"{_CATEGORIES[bucket]}:{slot['_mpls_slot_index'] + 1}"
    return str(slot['pid'])


@dataclass(frozen=True)
class Source:
    path: str
    slots: tuple[dict, ...]
    start: int = 0
    end: int = 0
    angle: int = 1
    subpath_clock: int | None = None
    output: str = ''
    edition_part: bool = False

    @property
    def physical_path(self):
        return next((s['_mpls_backup_path'] for s in self.slots if s.get('_mpls_backup_path')
                     and Path(s['_mpls_source_path']) == Path(self.path)), self.path)

    def error_context(self):
        result = dict(scope='extraction', input=self.path, actualInput=self.physical_path, angle=self.angle)
        if self.subpath_clock is not None:
            result['subPathClock'] = self.subpath_clock
        if self.output:
            result['output'] = self.output
        return result

    def selection(self) -> tuple:
        return (self.path, self.physical_path, self.angle, self.subpath_clock,
                tuple((_selector(s), s['codec_name']) for s in self.slots))


@dataclass(frozen=True)
class Piece:
    path: str
    start: int
    end: int
    delay: int = 0
    cue_bounds_ms: tuple[int, int] | None = None
    samples: int = 0
    sample_rate: int = 0
    text_style: str = ''
    frames: int = 0

    @property
    def sample_duration(self) -> int:
        return round(self.samples * PTS_HZ / self.sample_rate) if self.sample_rate else 0

    @property
    def timeline_start(self) -> int:
        return self.start + self.delay


@dataclass(frozen=True)
class Track:
    kind: str
    codec: str
    language: str
    pieces: tuple[Piece, ...]
    target: str = ''
    profile: str = ''
    channels: int = 0
    bits: int = 0
    enhancement: bool = False
    audio_runs: tuple[tuple[float, float], ...] = ()
    order: int = 0
    early_end_ticks: int = 0
    name: str = ""
    forced: bool = False
    default: bool = False
    fps: str = ''
    video_clips: tuple[tuple[Clip, int], ...] = ()
    layer_path: str = ''
    stereo_mode: int = 0
    mvc_path: str = ''
    mvc_right: bool = False
    delay_ms: int = 0
    first_cue_ticks: int = 0


@dataclass(frozen=True)
class DiscMedia:
    tracks: tuple[Track, ...]
    duration: int
    chapters: ChapterEntries = ()
    cover: str = ''
    fps: str = ''
    enhancement: str = ''
    work_folder: str = ''
    warnings: tuple[str, ...] = ()
    video_clips: tuple[tuple[Clip, int], ...] = ()
    chapter_file: str = ''
    cover_name: str = 'Cover'
    mp4_issue: str = ''
    edition_part: bool = False

    @property
    def timestamp_scale(self) -> int:
        # Edition FLAC packets are intentionally written two fine ticks after their video cues.
        return 10_000 if self.edition_part and any(t.codec == 'flac' for t in self.tracks) else 1_000_000

    @property
    def video(self) -> str:
        return next((t.pieces[0].path for t in self.tracks if t.kind == 'video'), '')

    @property
    def shift(self) -> int:
        # Keep the source origin. Extend it only for tracks advanced across zero.
        earliest = min((t.pieces[0].timeline_start + min(0, t.delay_ms * 90 + t.first_cue_ticks)
                        for t in self.tracks), default=0)
        return max(0, -earliest)


@dataclass(frozen=True)
class Clip:
    path: Path
    start: int
    end: int
    source_in: int
    clip_start: int
    play_item: int = 0
    first_pts: int | None = None
    last_pts: int | None = None
    pes_count: int = 0

    def offset(self) -> int:
        origin = self.clip_start if self.clip_start >= 0 else M2TS(str(self.path)).get_first_pts(m2ts=True)
        if origin is None:
            raise RuntimeError(translate_text('Missing clip information for {path}.').format(path=self.path))
        return max(0, self.source_in - origin)


class DemuxError(RuntimeError):
    """A failed extraction or invalid extraction report."""


def _no_data(path: str, pid: int, detail: str = '') -> DemuxError:
    return DemuxError(translate_text('Unable to extract {clip} PID {pid}. {error}').format(
        clip=path, pid=pid, error=detail or translate_text('No data for PID {pid}.').format(pid=pid)))


def _part_error(track: dict, part: dict) -> str:
    for occ in part.get('occurrences', ()):
        if occ.get('pmtMissing') and not occ['pesCount'] and occ['playItem'] == part['failedPlayItem']:
            return translate_text(
                'PlayItem {item}, {track}, {clip} PID 0x{pid:04X} is absent from the PMT '
                'and has no usable packets.'
            ).format(item=occ['playItem'], track=track['selector'], clip=Path(occ['source']).name, pid=occ['pid'])
    return part['error']


def _repair_message(source: Source, slot: dict, counts: tuple[int, ...]) -> str:
    repaired, recovered, padded, unfilled = counts
    return translate_text(
        'Audio repair for {source} ({track}): {repaired} repaired, {recovered} recovered, '
        '{padded} padded with silence, {unfilled} unfilled.'
    ).format(source=Path(source.path).name, track=_selector(slot), repaired=repaired,
             recovered=recovered, padded=padded, unfilled=unfilled)


class DiscDemuxer:
    def __init__(self, service, cancel_event: Event | None, *, log_folder: str = '', disc_errors=()):
        self.service = service
        self.cancel = cancel_event
        self.exe = require_tool_path('TS_MUXER_PATH')
        self.ffmpeg = tool_path('FFMPEG_PATH')
        self.error_log = DiscErrorLog(log_folder, disc_errors) if log_folder else None

    def _request(self, source, slots, windows, work, progress=None, *, outputs=(), retry=False):
        work.mkdir()
        target = work / 'tracks'
        target.mkdir()
        meta = work / 'input.meta'
        flags = ['MUXOPT', '--demux', '--no-chapters', '--check-pmt', '--demux-result=result.json']
        if source.subpath_clock is not None:
            flags.append(f'--subpath-clock={source.subpath_clock}')
        if windows:
            flags.append('--playlist-ranges=' + ','.join(f'{a}:{b}' for a, b in windows))
        if self.ffmpeg and any(s['type'] == 'audio' for s in slots):
            flags.append(f'--ffmpeg="{self.ffmpeg}"')
        lines = [' '.join(flags)]
        # All slots share one physical playlist. Keep the logical path for job identity.
        playlist = source.physical_path
        for slot in slots:
            codec = DISC_CODECS.get(slot['codec_name'])
            if not codec or slot.get('_mpls_append_compatible') is False:
                raise ValueError(translate_text('tsMuxer cannot extract this Blu-ray stream type.'))
            selector = _selector(slot)
            key = 'stn' if ':' in selector else 'track'
            fields = [codec, f'"{playlist}"', f'{key}={selector}']
            if source.angle != 1:
                fields.append(f'angle={source.angle}')
            if codec == 'A_LPCM':
                fields.append('w64')
            if codec == 'S_HDMV/PGS':
                fields.append('no-forced-track')
            lines.append(', '.join(fields))
        meta.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        result = run_command_with_progress(
            [self.exe, str(meta), str(target)], progress_pattern=r'(\d{1,3}(?:\.\d+)?)% complete',
            progress=progress, cancel_event=self.cancel, log_template='tsMuxer command: {command}',
        )
        report = target / 'result.json'
        # Exit 2 can carry usable tracks and a failure attributed to a specific part.
        if result.returncode not in (0, 2) or not report.is_file():
            detail = (result.stderr or result.stdout or str(result.returncode))[-1500:]
            if self.error_log:
                self.error_log.write('demuxFailed', **source.error_context(), returncode=result.returncode, error=detail)
            if source.subpath_clock is not None and '--subpath-clock' in detail:
                detail = translate_text('Update tsMuxer to a version that supports --subpath-clock.')
            elif not report.is_file() and (not result.returncode or '--playlist-ranges' in detail or '--check-pmt' in detail):
                detail = translate_text('Use the tsMuxer executable from Haruite/tsMuxer.')
            raise DemuxError(f"{source.path}: {detail}")
        try:
            doc = json.loads(report.read_text(encoding='utf-8-sig'))
            if not isinstance(doc, dict):
                raise ValueError
            if self.error_log:
                self.error_log.extraction(source.path, doc, angle=source.angle, subpath_clock=source.subpath_clock,
                                          outputs=outputs, retry=retry)
            if 'ranges' not in doc and doc.get('sourceErrors'):
                raise DemuxError(str(doc['sourceErrors']))
            rows = doc['ranges']
            windows = windows or [(0, doc['duration'])]
            if (doc['format'] != 1 or doc['timeBase'] != PTS_HZ or Path(doc['source']) != Path(playlist)
                    or doc.get('subPathClock') != source.subpath_clock
                    or [(r['start'], r['end']) for r in rows] != windows):
                raise ValueError
            failed = False
            errors = []
            for row in rows:
                if [t['selector'] for t in row['tracks']] != [_selector(s) for s in slots]:
                    raise ValueError
                for track in row['tracks']:
                    if conflict := track.get('conflict'):
                        errors.append(translate_text(
                            'PlayItem {item}, {track}, {clip} PID 0x{pid:04X} requires {expected}, '
                            'but {table} lists {actual}.'
                        ).format(item=conflict['playItem'], track=track['selector'], clip=Path(conflict['source']).name,
                                 pid=conflict['pid'], expected=conflict['expected'], table=conflict['table'],
                                 actual=conflict['actual']))
                    elif track.get('error'):
                        errors.append(f"{track['selector']} — {track['error']}")
                    failed |= any(p['status'] == 'failed' for p in track['parts'])
            if errors:
                # Show other failed selections with the fatal conflicts in the same request.
                errors.extend(_part_error(t, p) for r in rows for t in r['tracks']
                              for p in t['parts'] if p['status'] == 'failed')
                raise DemuxError('\n'.join([source.path, *dict.fromkeys(errors)]))
            if result.returncode and not failed:
                raise DemuxError(str(doc.get('sourceErrors') or result.stdout or result.returncode))
        except (KeyError, TypeError, ValueError) as error:
            if self.error_log:
                self.error_log.write('invalidReport', **source.error_context(), error=str(error))
            raise DemuxError(translate_text('Invalid tsMuxer extraction report for {path}.').format(
                path=source.path)) from error
        return target, rows, doc.get('durationEstimated', False)

    def opening_times(self, sources: tuple[Source, ...], windows: tuple[tuple[int, int], ...], timeline):
        """Measure opening packets at each cut using the same decoder preroll as extraction."""
        starts = [{} for _ in windows]
        with tempfile.TemporaryDirectory(prefix='track-timing-') as tmp:
            for i, source in enumerate(sources):
                # A logical audio slot may first appear after one or more PlayItems.
                # Seek to its first authored interval without reading the gap.
                groups = {}
                for slot in source.slots:
                    entries = slot.get('_mpls_occurrences')
                    if entries and None in entries:
                        active = [item for item, entry in zip(timeline.items, entries) if entry]
                        positions = tuple(next((max(a, item.start) for item in active
                                                if item.end > a and item.start < b), None) for a, b in windows)
                    else:
                        positions = tuple(a for a, _ in windows)
                    groups.setdefault(positions, []).append(slot)
                for j, (positions, slots) in enumerate(groups.items()):
                    probes = [(index, pos, windows[index][1]) for index, pos in enumerate(positions) if pos is not None]
                    if not probes:
                        continue
                    # A short probe can start in a later format or straddle
                    # the change itself. Request only the initial format.
                    changes = any(slot.get('_mpls_incompatible_fields') for slot in slots)
                    batches = ([p] for p in probes) if changes else (probes,)
                    for part, batch in enumerate(batches):
                        ranges = [(pos, min(end, pos + PTS_HZ // 4)) for _, pos, end in batch]
                        selected = slots
                        if changes:
                            a, b = ranges[0]
                            ranges = [(a, min(parameter_boundaries(slots, timeline, a, b), default=b))]
                            selected = tracks_for_windows(slots, timeline, ranges)
                        _, rows, _ = self._request(source, selected, ranges, Path(tmp) / f'{i}-{j}-{part}')
                        for row, (index, _, _) in zip(rows, batch, strict=True):
                            for slot, track in zip(selected, row['tracks'], strict=True):
                                offset = next((p['fileOffset'] for p in track['parts'] if 'fileOffset' in p), None)
                                if offset is not None:
                                    starts[index][str(slot['index'])] = row['outputStart'] + offset - windows[index][0]
        video = main_video_track(slot for source in sources for slot in source.slots)
        reference = str(video['index']) if video else None
        return tuple(disc_delays_ms(times, times.get(reference)) if not video or reference in times else {}
                     for times in starts)

    def omitted_video_start(self, source: Source, work: Path) -> int | None:
        """An audio-only output still uses the original video's clock at this cut."""
        path = Path(source.path)
        if path.suffix.lower() == '.mpls':
            video = main_video_track(self.service._mpls_track_streams(source.path))
            if video is None:
                return None
            end = min(source.end, source.start + PTS_HZ // 4)
            if video.get('_mpls_incompatible_fields'):
                timeline = Chapter(source.path).timeline
                end = min(parameter_boundaries([video], timeline, source.start, end), default=end)
                video, = tracks_for_windows([video], timeline, [(source.start, end)])
            _, (row,), _ = self._request(source, [dict(video, type='video')], [(source.start, end)], work)
            return row['outputStart'] - source.start

        video = main_video_track(self.service._m2ts_track_streams(source.path))
        if video is None:
            return None
        streams = self.service._read_media_streams(source.path, cancel_event=self.cancel)
        samples = [s for s in streams if self.service._stream_service_id(s) == video['pid']]
        starts = standalone_starts(path, [dict(video, _detail_streams=samples)])
        if video['index'] not in starts:
            raise _no_data(source.path, video['pid'])
        return starts[video['index']]

    def _parts(self, source, slot, track, row, folder, retry, warnings):
        """Reuse good files and isolate only the failed PlayItems of a non-video track."""
        video = slot['type'] == 'video'
        if video and (track['gaps'] or track['status'] != 'success' or len(track['parts']) != 1):
            error = next((_part_error(track, p) for p in track['parts'] if p.get('error')), '')
            if error:
                raise DemuxError(f"{source.path} ({track['selector']}): {error}")
            raise _no_data(source.path, slot['pid'])
        for n, part in enumerate(track['parts']):
            if part['status'] == 'failed':
                error = _part_error(track, part)
                if video or not self.service or not self.service.allow_partial_missing_non_video_tracks or not source.end:
                    raise _no_data(source.path, part['failedPid'], error)
                if retry is None:
                    occ = part['occurrences'][0]
                    warnings.append(translate_text('Leaving a gap for {clip} PID {pid}. {error}').format(
                        clip=occ['source'], pid=occ['pid'], error=error))
                    continue
                windows = [(o['start'], o['end']) for o in part['occurrences']]
                if not windows:
                    raise DemuxError(f"{source.path}: {part['error']}")
                directory, rows, _ = self._request(source, [slot], windows, folder.parent / f'{retry}-{n}',
                                                   outputs=(source.output,) * len(windows), retry=True)
                for interval in rows:
                    yield from self._parts(source, slot, interval['tracks'][0], interval, directory, None, warnings)
                continue
            if part['status'] == 'empty':
                continue
            if part['status'] not in ('success', 'partial') or (video and part['status'] != 'success'):
                raise ValueError
            path = Path(part['path'])
            if (path.absolute().parent != folder.absolute() or not path.is_file() or not part['bytes']
                    or path.stat().st_size != part['bytes'] or part['codec'] != DISC_CODECS[slot['codec_name']]):
                raise _no_data(source.path, slot['pid'])
            cues = None
            if slot['codec_name'] == 'textst':
                cues = round(part['cueStart'] / 90), round(part['cueEnd'] / 90)
            # SUP/MKS already carry local cue times. fileOffset positions the file, not the first cue.
            yield Piece(str(path), part['start'] - source.start, part['end'] - source.start,
                        row['outputStart'] + part['fileOffset'] - part['start'], cues,
                        part['samples'], part['sampleRate'], part.get('styleHash', ''), part.get('frames', 0)), part

    def _media(self, source, row, folder, estimated, index):
        tracks, warnings, video = [], [], []
        fps = ''
        for i, (slot, track) in enumerate(zip(source.slots, row['tracks'], strict=True)):
            results = list(self._parts(source, slot, track, row, folder, f'retry-{index}-{i}', warnings))
            if (not results and source.edition_part and slot['codec_name'] == 'pgs' and track['parts']
                    and all(p['status'] == 'empty' and not p.get('error') for p in track['parts'])):
                # A cut can contain no caption events. Reset the composition without displaying an object.
                from src.domain.subtitles.ass2sup import pgs_packet
                import struct

                clear = folder / f'clear-{index}-{i}.sup'
                payload = struct.pack('>HHBHBBBB', 1920, 1080, 0x10, 0, 0x80, 0, 0, 0)
                clear.write_bytes(pgs_packet(0x16, 0, 0, payload) + pgs_packet(0x80, 0, 0, b''))
                results = [(Piece(str(clear), 0, source.end - source.start), track['parts'][0])]
            if not results:
                failures = [_part_error(track, p) for p in track['parts'] if p.get('error')]
                if self.error_log and not failures:
                    self.error_log.write('trackError', **source.error_context(), selector=track['selector'],
                                         rangeStart=row['start'], rangeEnd=row['end'], pid=slot['pid'],
                                         error=translate_text('No data for PID {pid}.').format(pid=slot['pid']))
                raise _no_data(source.path, slot['pid'], '\n'.join(dict.fromkeys(failures)))
            pieces, parts = zip(*results)
            first = parts[0]
            recovered = dict.fromkeys((o['source'], o['pid']) for p in parts
                                      for o in p.get('occurrences', ()) if o.get('pmtMissing'))
            for clip, pid in recovered:
                warnings.append(translate_text(
                    'Recovered {track} from {clip} PID 0x{pid:04X} despite its absence from the PMT.'
                ).format(track=track['selector'], clip=Path(clip).name, pid=pid))
            enhancement = slot.get('_mpls_bucket') == 'DVStreamEntries'
            clips, rate = [], ''
            if slot['type'] == 'video' and not enhancement:
                for occ in first['occurrences']:
                    rate = rate or _RATES.get(occ['frameRateIndex'], '')
                    clips.append((Clip(Path(occ['source']), occ['start'] - source.start, occ['end'] - source.start,
                                       occ['in'], occ['clipStart'], occ.get('playItem', -1), occ.get('firstSourcePts'),
                                       occ.get('lastSourcePts'), occ.get('pesCount', 0)), occ['pid']))
                if not video:
                    video, fps = clips, rate
            if len({p.text_style for p in pieces if p.text_style}) > 1:
                warnings.append(translate_text(
                    'TextST styles differ in {source} ({track}). The merged subtitle track uses the first style.'
                ).format(source=Path(source.path).name, track=track['selector']))
            counts = tuple(sum(p[key] for p in parts) for key in (
                'repairedUnits', 'recoveredUnits', 'paddedUnits', 'unfilledUnits'))
            if any(counts):
                warnings.append(_repair_message(source, slot, counts))
            elif any(p.get('resyncs') for p in parts):
                warnings.append(translate_text('Damaged packets in {source} ({track}).').format(
                    source=source.path, track=track['selector']))
            if slot['type'] == 'audio' and not estimated:
                for part in parts:
                    if part.get('earlyEndTicks'):
                        warnings.append(translate_text(
                            '{source} ({track}) ended early in {clip}. The last {seconds:.3f} seconds were left unpadded.'
                        ).format(source=Path(source.path).name, track=track['selector'],
                                 clip=Path(part['occurrences'][-1]['source']).name,
                                 seconds=part['earlyEndTicks'] / PTS_HZ))
                # Leading offsets and gaps between files carry no expected samples.
                loss = max((p.end - max(p.start, p.timeline_start) - p.sample_duration
                            for p in pieces if p.sample_rate), default=0)
                if loss > PTS_HZ // 10:
                    if self.error_log:
                        self.error_log.write('extractionShortfall', **source.error_context(), selector=track['selector'],
                                             rangeStart=row['start'], rangeEnd=row['end'], seconds=loss / PTS_HZ)
                    warnings.append(translate_text(
                        'Extraction shortfall for {source} ({track}): up to {loss:.3f} seconds per interval.'
                    ).format(source=Path(source.path).name, track=track['selector'], loss=loss / PTS_HZ))
            # A subtitle file may start long before its first cue. Advancing a late
            # cue within that gap should not move the video or the chapter clock.
            delay_ms = (slot.get('delay_ms') or 0) if slot['type'] == 'subtitles' else 0
            first_cue = 0
            if delay_ms < 0 and slot['codec_name'] == 'pgs':
                with open(pieces[0].path, 'rb') as stream:
                    header = stream.read(6)
                if len(header) == 6 and header[:2] == b'PG':
                    first_cue = int.from_bytes(header[2:], 'big')
            elif delay_ms < 0 and pieces[0].cue_bounds_ms:
                first_cue = pieces[0].cue_bounds_ms[0] * 90
            tracks.append(Track(slot['type'], slot['codec_name'], slot.get('language') or 'und', pieces,
                                target=slot.get('target', ''), profile=' '.join(dict.fromkeys(p.get('profile', '') for p in parts)),
                                channels=first.get('channels', 0), bits=first.get('bitsPerSample', 0),
                                enhancement=enhancement, order=slot.get('order', i), delay_ms=delay_ms,
                                first_cue_ticks=first_cue,
                                fps=rate, video_clips=tuple(clips),
                                early_end_ticks=parts[-1].get('earlyEndTicks', 0), name=slot.get('track_name', '')))
        return DiscMedia(tuple(tracks), row['end'] - row['start'], fps=fps, warnings=tuple(warnings),
                         video_clips=tuple(video))

    def extract_ranges(self, sources: tuple[Source, ...], work: Path,
                       progress: Callable[[int], None] | None = None) -> list[DiscMedia]:
        first = sources[0]
        if any(source.selection() != first.selection() for source in sources[1:]):
            raise ValueError(translate_text('Cannot batch different playlist angles or tracks.'))
        windows = [(s.start, s.end) for s in sources] if first.end else []
        folder, rows, estimated = self._request(first, first.slots, windows, work, progress,
                                                outputs=tuple(s.output for s in sources))
        try:
            return [self._media(source, row, folder, estimated, i)
                    for i, (source, row) in enumerate(zip(sources, rows, strict=True))]
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise DemuxError(translate_text('Invalid tsMuxer extraction report for {path}.').format(
                path=first.path)) from error
