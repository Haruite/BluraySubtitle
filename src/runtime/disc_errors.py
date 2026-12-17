"""Persist disc diagnostics outside the disposable demux and conversion directories."""
from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime
from pathlib import Path
from threading import Lock

from src.bdmv.chapter import PTS_HZ
from src.core.i18n import translate_text


# Keep machine-readable event names stable across UI languages.
_LABELS = {
    'selection': 'Extraction range and selected tracks',
    'clockMismatch': 'Playlist and clip clocks differ',
    'declarationConflict': 'The same playlist track has incompatible declarations across PlayItems',
    'streamTypeConflict': 'Playlist and PMT stream types conflict',
    'pidNotInPmt': 'The PMT does not list this PID',
    'missingPmt': 'No PMT was found for this clip',
    'missingIndex': 'The video index could not be rebuilt',
    'rebuiltIndex': 'The video index was rebuilt from the clip',
    'damage': 'Damaged transport data',
    'extractionShortfall': 'Audio lost during extraction',
    'earlyEnd': 'Audio ended early without silence padding',
    'audioRepair': 'Audio frame repair',
    'audioDamage': 'Audio frame anomalies',
    'decoder': 'FFmpeg decoder diagnostic',
    'decodeFailed': 'Audio decoding failed',
    'missingDiagnostics': 'This tsMuxer report lacks disc diagnostics. Update tsMuxer for full coverage.',
}


class DiscErrorLog:
    """One UTF-8 JSON line per finding, shared by all outputs of a disc task."""

    def __init__(self, folder: str):
        Path(folder).mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._seen = set()
        self._audio = {}
        with tempfile.NamedTemporaryFile(dir=folder, prefix=f'disc-errors-{datetime.now():%Y%m%d-%H%M%S}-',
                                         suffix='.log', delete=False) as stream:
            self.path = Path(stream.name)
        self.write('start', timeBase=PTS_HZ)
        print(translate_text('Blu-ray error log saved to {path}').format(path=self.path), flush=True)

    def write(self, kind: str, **details):
        if 'pid' in details:
            details['pidHex'] = f"0x{details['pid']:04X}"
        event = dict(kind=kind, **details)
        with self._lock:
            # Shared ranges and per-PlayItem retries can repeat the same source finding.
            if kind != 'decoder':
                key = json.dumps(event, ensure_ascii=False, sort_keys=True)
                if key in self._seen:
                    return
                self._seen.add(key)
            if kind in _LABELS:
                event['label'] = translate_text(_LABELS[kind])
            event['time'] = datetime.now().isoformat(timespec='seconds')
            with self.path.open('a', encoding='utf-8', newline='\n') as stream:
                stream.write(json.dumps(event, ensure_ascii=False) + '\n')

    def extraction(self, path: str, report: dict):
        """Keep facts from the report even when an incompatible track aborts the request."""
        if 'ranges' in report and 'issues' not in report:
            self.write('missingDiagnostics', input=path)
        for issue in report.get('issues', ()):
            self.write(input=path, **issue)
        for error in report.get('sourceErrors', ()):
            self.write('sourceError', input=path, **error)
        for row in report.get('ranges', ()):
            self.write('selection', input=path, rangeStart=row['start'], rangeEnd=row['end'],
                       tracks={track['selector']: track['status'] for track in row['tracks']})
            for track in row['tracks']:
                context = dict(input=path, selector=track['selector'], rangeStart=row['start'], rangeEnd=row['end'])
                if track.get('error'):
                    self.write('trackError', **context, error=track['error'], **track.get('conflict', {}))
                for part in track['parts']:
                    visits = part.get('occurrences', ())
                    clips = {v['playItem']: v['source'] for v in visits if 'playItem' in v}
                    if part.get('error'):
                        self.write('partError', **context, error=part['error'], pid=part['failedPid'],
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
                    if part.get('earlyEndTicks') and visits:
                        last = visits[-1]
                        self.write('earlyEnd', **context, source=last['source'], playItem=last['playItem'],
                                   pid=last['pid'], audioEnd=part['end'], expectedEnd=part['end'] + part['earlyEndTicks'],
                                   seconds=round(part['earlyEndTicks'] / PTS_HZ, 6))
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
            match = re.search(r'\[(warning|error|fatal|panic)\]\s*(.+)', line)
            if not match or match[2].startswith(('Estimating duration from bitrate', 'Discarding stream metadata')):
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
