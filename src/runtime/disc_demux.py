"""Extract STN selections on the original playlist clock, or physical tracks from a standalone SP."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Callable

from src.bdmv.chapter import PTS_HZ
from src.bdmv.m2ts import DISC_CODECS, M2TS
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path, tool_path
from src.exports.utils import run_command_with_progress
from src.runtime.chapter_files import ChapterEntries
from src.runtime.disc_errors import DiscErrorLog

_RATES = {1: '24000/1001', 2: '24', 3: '25', 4: '30000/1001', 6: '50', 7: '60000/1001'}
_CATEGORIES = {
    'PrimaryVideoStreamEntries': 'video', 'PrimaryAudioStreamEntries': 'audio',
    'PrimaryPGStreamEntries': 'pg', 'SecondaryPGStreamEntries': 'pip-pg',
    'SecondaryAudioStreamEntries': 'secondary-audio', 'SecondaryVideoStreamEntries': 'secondary-video',
    'DVStreamEntries': 'dv',
}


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

    def selection(self) -> tuple:
        return self.path, self.angle, self.subpath_clock, tuple((_selector(s), s['codec_name']) for s in self.slots)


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

    @property
    def video(self) -> str:
        return next((t.pieces[0].path for t in self.tracks if t.kind == 'video'), '')

    @property
    def shift(self) -> int:
        return max(0, -min((t.pieces[0].timeline_start for t in self.tracks), default=0))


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
    def __init__(self, service, cancel_event: Event | None, *, log_folder: str = ''):
        self.service = service
        self.cancel = cancel_event
        self.exe = require_tool_path('TS_MUXER_PATH')
        self.ffmpeg = tool_path('FFMPEG_PATH')
        self.error_log = DiscErrorLog(log_folder) if log_folder else None

    def _request(self, source, slots, windows, work, progress=None):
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
        playlist = next((s['_mpls_backup_path'] for s in slots if s.get('_mpls_backup_path')
                         and Path(s['_mpls_source_path']) == Path(source.path)), source.path)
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
                self.error_log.write('demuxFailed', input=source.path, returncode=result.returncode, error=detail)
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
                self.error_log.extraction(source.path, doc)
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
                self.error_log.write('invalidReport', input=source.path, error=str(error))
            raise DemuxError(translate_text('Invalid tsMuxer extraction report for {path}.').format(
                path=source.path)) from error
        return target, rows, doc.get('durationEstimated', False)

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
                directory, rows, _ = self._request(source, [slot], windows, folder.parent / f'{retry}-{n}')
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
                        part['samples'], part['sampleRate'], part.get('styleHash', '')), part

    def _media(self, source, row, folder, estimated, index):
        tracks, warnings, video = [], [], []
        fps = ''
        for i, (slot, track) in enumerate(zip(source.slots, row['tracks'], strict=True)):
            results = list(self._parts(source, slot, track, row, folder, f'retry-{index}-{i}', warnings))
            if not results:
                failures = [_part_error(track, p) for p in track['parts'] if p.get('error')]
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
                        self.error_log.write('extractionShortfall', input=source.path, selector=track['selector'],
                                             seconds=loss / PTS_HZ)
                    warnings.append(translate_text(
                        'Extraction shortfall for {source} ({track}): up to {loss:.3f} seconds per interval.'
                    ).format(source=Path(source.path).name, track=track['selector'], loss=loss / PTS_HZ))
            tracks.append(Track(slot['type'], slot['codec_name'], slot.get('language') or 'und', pieces,
                                target=slot.get('target', ''), profile=' '.join(dict.fromkeys(p.get('profile', '') for p in parts)),
                                channels=first.get('channels', 0), bits=first.get('bitsPerSample', 0),
                                enhancement=enhancement, order=slot.get('order', i),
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
        folder, rows, estimated = self._request(first, first.slots, windows, work, progress)
        try:
            return [self._media(source, row, folder, estimated, i)
                    for i, (source, row) in enumerate(zip(sources, rows, strict=True))]
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise DemuxError(translate_text('Invalid tsMuxer extraction report for {path}.').format(
                path=first.path)) from error
