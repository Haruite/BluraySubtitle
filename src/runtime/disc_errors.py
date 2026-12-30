"""Persist disc diagnostics outside the disposable demux and conversion directories."""
from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime
from pathlib import Path
from threading import Lock

from src.bdmv.chapter import PTS_HZ
from src.bdmv.disc import PMT_REPEAT
from src.core.i18n import translate_text


# Keep machine-readable event names stable across UI languages.
_LABELS = {
    'controlError': 'Unreadable control file',
    'primaryControlError': 'The primary control file is missing or unreadable.',
    'missingMedia': 'Missing media file',
    'unrecoveredGap': 'The selected track is still missing after retry.',
    'clockMismatch': 'Playlist and clip clocks differ',
    'declarationConflict': 'The same playlist track has incompatible declarations across PlayItems',
    'streamTypeConflict': 'Playlist and PMT stream types conflict',
    'pidNotInPmt': 'The PMT does not list this PID',
    'missingPmt': 'No PMT was found for this clip',
    'missingIndex': 'The video index could not be rebuilt',
    'damage': 'Damaged transport data',
    'extractionShortfall': 'Audio lost during extraction',
    'audioRepair': 'Audio frame repair',
    'audioDamage': 'Audio frame anomalies',
    'decoder': 'FFmpeg decoder diagnostic',
    'decodeFailed': 'Audio decoding failed',
}


def scan_errors(bdmv: Path, info):
    """Capture only failed checks from the existing scan, without holding menu images or Qt objects."""
    base = dict(disc=str(bdmv.parent), scope='disc')
    for name in info.issues:
        yield dict(base, kind='controlError', input=str(bdmv / name))
    for path in info.backups:
        relative = Path(path).absolute().relative_to(bdmv.absolute() / 'BACKUP')
        yield dict(base, kind='primaryControlError', input=str(bdmv / relative), actualInput=path)
    for name in info.missing:
        yield dict(base, kind='missingMedia', input=str(bdmv / 'STREAM' / name))
    for issue in info.validation:
        event = dict(base, kind='navigationError', playlist=issue.playlist, error=issue.message, **issue.details)
        if issue.warning:
            event['level'] = 'warning'
        yield event


def diy_finding(disc, finding):
    """Use the same identity for a bounded probe and its later deep-check confirmation."""
    event = dict(kind='discError', scope='disc', disc=str(disc.root.parent), error=finding.message,
                 detail=finding.detail, playlist=finding.playlist, playItem=finding.item, clip=finding.clip,
                 **finding.diagnostics)
    if not finding.blocking:
        event['level'] = 'warning'
    if finding.clip and finding.message in (PMT_REPEAT, 'tsMuxeR warning', 'Transport check failed'):
        event['input'] = str(disc.root / 'STREAM' / (finding.clip + '.m2ts'))
    return event


def diy_errors(disc, info):
    """Include physical source errors not already reported by the navigation checks."""
    yield from scan_errors(disc.root, info)
    covered = {(e.playlist, e.details.get('playItem'), e.details.get('clip', ''), e.message)
               for e in info.validation}
    missing = set(info.missing)
    for finding in disc.findings:
        if not finding.blocking and finding.message not in (PMT_REPEAT, 'Cannot read BACKUP', 'BACKUP differs'):
            continue
        if finding.message == 'Missing M2TS' and finding.clip + '.m2ts' in missing:
            continue
        if finding.message == 'Missing navigation file' and finding.detail in info.issues:
            continue
        if (finding.playlist, finding.item, finding.clip, finding.message) in covered:
            continue
        yield diy_finding(disc, finding)


class DiscErrorLog:
    """One UTF-8 JSON line per finding, shared by all outputs of a disc task."""

    def __init__(self, folder, errors=()):
        self.folder = Path(folder)
        self.path: Path | None = None
        self._lock = Lock()
        self._seen = set()
        self._audio = {}
        for error in errors:
            self.write(**error)

    def write(self, kind: str, **details):
        if details.get('pid') is not None:
            details['pidHex'] = f"0x{details['pid']:04X}"
        event = dict(kind=kind, timeBase=PTS_HZ, **details)
        with self._lock:
            # Shared ranges and per-PlayItem retries can repeat the same source finding.
            if kind != 'decoder':
                key = json.dumps(event, ensure_ascii=False, sort_keys=True)
                if key in self._seen:
                    return
                self._seen.add(key)
            if self.path is None:
                self.folder.mkdir(parents=True, exist_ok=True)
                prefix = f'disc-errors-{datetime.now():%Y%m%d-%H%M%S}-'
                with tempfile.NamedTemporaryFile(dir=self.folder, prefix=prefix, suffix='.log', delete=False) as stream:
                    self.path = Path(stream.name)
                print(translate_text('Blu-ray error log saved to {path}').format(path=self.path), flush=True)
            if kind in ('navigationError', 'discError'):
                event['label'] = translate_text(details['error'])
            elif kind in _LABELS:
                event['label'] = translate_text(_LABELS[kind])
            event['time'] = datetime.now().isoformat(timespec='seconds')
            with self.path.open('a', encoding='utf-8', newline='\n') as stream:
                stream.write(json.dumps(event, ensure_ascii=False) + '\n')

    def extraction(self, path: str, report: dict, *, angle=1, subpath_clock=None, outputs=(), retry=False):
        """Keep facts from the report even when an incompatible track aborts the request."""
        base = dict(scope='extraction', input=path, actualInput=report.get('source', path), angle=angle)
        if subpath_clock is not None:
            base['subPathClock'] = subpath_clock
        for issue in report.get('issues', ()):
            if issue['kind'] != 'rebuiltIndex':
                self.write(**(base | issue))
        for error in report.get('sourceErrors', ()):
            self.write('sourceError', **(base | error))
        for index, row in enumerate(report.get('ranges', ())):
            interval = dict(base, rangeStart=row['start'], rangeEnd=row['end'])
            if index < len(outputs) and outputs[index]:
                interval['output'] = outputs[index]
            if retry:
                interval['retry'] = True
            for track in row['tracks']:
                context = dict(interval, selector=track['selector'])
                if track.get('error'):
                    self.write('trackError', **context, error=track['error'], **track.get('conflict', {}))
                for part in track['parts']:
                    visits = part.get('occurrences', ())
                    clips = {v['playItem']: v['source'] for v in visits if 'playItem' in v}
                    if part.get('error'):
                        self.write('unrecoveredGap' if retry else 'partError', **context, error=part['error'], pid=part['failedPid'],
                                   playItem=part['failedPlayItem'], source=clips.get(part['failedPlayItem']))
                    for event in part.get('audioEvents', ()):
                        self.write('audioRepair', **context, seconds=round(event['duration'] / PTS_HZ, 6), **event)
                    for damage in part.get('damage', ()):
                        self.write('damage', **context, source=clips.get(damage['playItem']), **damage)
                    counts = ('repairedUnits', 'recoveredUnits', 'paddedUnits', 'unfilledUnits', 'resyncs', 'droppedBytes')
                    if (part.get('audioEventsTruncated') or part.get('unfilledUnits') or part.get('resyncs')
                            or (not part.get('audioEvents') and any(part.get(k) for k in counts[:3]))):
                        self.write('audioDamage', **context, **{k: part.get(k, 0) for k in counts},
                                   eventsTruncated=part.get('audioEventsTruncated', False))
                    if part.get('path') and ('channels' in part or part.get('sampleRate')):
                        with self._lock:
                            self._audio[Path(part['path'])] = (context, part.get('firstPts', part['start']), visits)

    def decoder(self, paths: list[str], stderr: str, returncode: int):
        """Associate decoder output with its logical track, never with a temporary filename alone."""
        with self._lock:
            segments = [self._audio.pop(p) for p in map(Path, paths) if p in self._audio]
        context, start, _ = segments[0] if segments else ({'input': paths[0]}, 0, ())
        visits = [visit for _, _, group in segments for visit in group]
        position = None
        for line in stderr.splitlines():
            if line.startswith('out_time_us='):
                value = line.partition('=')[2]
                if value.isdigit():
                    position = start + round(int(value) * PTS_HZ / 1_000_000)
                continue
            match = re.search(r'\[(error|fatal|panic)\]\s*(.+)', line)
            if not match:
                continue
            # Progress is sampled by FFmpeg. It cannot establish a damaged frame's exact PTS.
            visit = visits[0] if len(visits) == 1 else None
            if not visit and position is not None:
                visit = next((v for v in visits if v['start'] <= position < v['end']), None)
            location = {k: visit[k] for k in ('playItem', 'pid', 'source') if k in visit} if visit else {}
            self.write('decoder', **context, **location, lastProgress=position, approximate=len(visits) > 1,
                       level=match[1], message=match[2])
        if returncode:
            self.write('decodeFailed', **context, returncode=returncode, error=stderr[-1000:])
