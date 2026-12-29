"""Map a shared subtitle on the playback clock to the actual storage intervals of each edition."""

from __future__ import annotations

from copy import copy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from src.bdmv.chapter import PTS_HZ
from src.core.i18n import translate_text as tr
from src.core.tool_paths import require_tool_path
from src.domain.subtitles.subtitle import Subtitle
from src.domain.subtitles.timecode import format_srt_timestamp, parse_hhmmss_ms_to_seconds
from src.exports.utils import run_command
from src.runtime import TaskCancelled
from .matroska_chapters import NS
from .ordered_chapters import _tool


def validate_subtitle(path, mode, durations):
    if max(durations) - min(durations) > NS // 1000:
        raise ValueError(tr('Editions have different timelines. Choose one edition or remove the shared subtitle · {path}')
                         .format(path=path))
    if mode != 'external' and Path(path).suffix.lower() not in ('.srt', '.ass', '.ssa'):
        raise ValueError(tr('Shared subtitles for multiple editions must be SRT, ASS or SSA · {path}').format(path=path))


def subtitle_windows(editions, path):
    """Each physical instant must correspond to just one instant in the user's subtitle."""
    intervals = {}
    for edition in editions:
        elapsed = 0
        for span in edition.spans:
            intervals.setdefault(span.path, []).append((span.start, span.end, elapsed - span.start))
            elapsed += span.duration
    windows = {}
    for key, spans in intervals.items():
        merged = windows[key] = []
        for start, end, offset in sorted(spans):
            if merged and start <= merged[-1][1]:
                left, right, previous = merged[-1]
                # MPLS and Matroska clocks can differ by a rounding tick at the same cut.
                if abs(offset - previous) <= NS // 1000:
                    merged[-1] = left, max(right, end), previous
                    continue
                if start < right:
                    raise ValueError(tr('Editions have different timelines. Choose one edition or remove the shared subtitle · {path}')
                                     .format(path=path))
            merged.append((start, end, offset))
    return windows


class _TextTrack:
    """Retain the original SRT lines or ASS/SSA events, styles and script header."""

    def __init__(self, path, cancel):
        self.path = str(path)
        self.cancel = cancel
        self.source = Subtitle(self.path, check_cancel=self._check)
        data = self.source.content
        self.srt = hasattr(data, 'lines')
        if self.srt:
            self.cues = [(round(parse_hhmmss_ms_to_seconds(line[1]) * NS),
                          round(parse_hhmmss_ms_to_seconds(line[2]) * NS), line) for line in data.lines]
        else:
            self.cues = [(round(event.Start.total_seconds() * NS), round(event.End.total_seconds() * NS), event)
                         for event in data.events]

    def _check(self):
        if self.cancel and self.cancel.is_set():
            raise TaskCancelled()

    def project(self, events, start, end, destination):
        self._check()
        for left, right, cue in self.cues:
            if right <= start or left >= end:
                continue
            a = max(0, destination + max(start, left) - start)
            b = destination + min(end, right) - start
            if round(b / 1_000_000) <= round(a / 1_000_000):
                continue
            if self.srt:
                events.append([len(events) + 1, format_srt_timestamp(a / NS), format_srt_timestamp(b / NS), cue[3]])
            else:
                event = cue.copy()
                event.Start, event.End = timedelta(seconds=a / NS), timedelta(seconds=b / NS)
                events.append(event)

    def write(self, events, target, *, burn=False):
        if not events:
            if burn:
                return ''
            # A caption-free alternate still needs a matching track header for mkvmerge append.
            empty = target.with_suffix('.mks')
            advance = max((end for _, end, _ in self.cues), default=0) // 1_000_000 + 1
            _tool(['-o', empty, '--sync', f'0:-{advance}', self.path], self.cancel)
            return str(empty)
        result = copy(self.source)
        data = result.content = copy(self.source.content)
        if self.srt:
            data.lines = events
        else:
            data.events = events
        result.dump(str(target), check_cancel=self._check)
        return str(target) + result.output_extension()


class _PictureTrack:
    """Carry a displayed PGS composition and its palette into the next segment."""

    def __init__(self, path, cancel):
        from struct import unpack_from
        from src.domain.subtitles.ass2sup import FPS_PRESETS, fps_id_for
        from src.domain.subtitles.disc_subtitles import _displays, _pictures

        def check():
            if cancel and cancel.is_set():
                raise TaskCancelled()

        data = Path(path).read_bytes()
        pcs = next(_displays(data, check))[0][3]
        if len(pcs) < 5:
            raise ValueError(tr('Invalid {segment} in SUP.').format(segment='PCS'))
        self.width, self.height, code = unpack_from('>HHB', pcs)
        self.rate = next((rate[:2] for rate in FPS_PRESETS.values() if fps_id_for(rate[0] / rate[1]) == code), None)
        if not self.rate:
            raise ValueError(tr('Unsupported Blu-ray frame rate: {fps}').format(fps=code))
        self.pictures = tuple(_pictures(data, self.width, self.height, check))

    def project(self, events, start, end, destination):
        a, b, base = (round(t * PTS_HZ / NS) for t in (start, end, destination))
        for picture in self.pictures:
            if picture.start >= b:
                break
            if picture.end > a:
                events.append(replace(picture, start=base + max(0, picture.start - a),
                                      end=base + min(b, picture.end) - a))

    def write(self, events, target, *, burn=False):
        from src.domain.subtitles.disc_subtitles import clip_sup
        target = target.with_suffix('.sup')
        target.write_bytes(clip_sup(events, self.width, self.height, self.rate))
        return str(target)


class EditionSubtitles:
    """Parse once and map a single user file from presentation time to each stored segment."""

    def __init__(self, path, mode, editions, cancel):
        if len(editions) == 1 and mode == 'soft' and Path(path).suffix.lower() == '.sup':
            self.track = _PictureTrack(path, cancel)
        else:
            validate_subtitle(path, mode, [e.duration for e in editions])
            self.track = _TextTrack(path, cancel) if mode != 'external' else None
        self.windows = subtitle_windows(editions, path)
        self.burn = mode == 'hard'
        self.cuts = {}
        if mode == 'soft':
            # A text cue already in progress needs a fresh start where another edition rejoins.
            for edition in editions:
                for span in edition.spans:
                    self.cuts.setdefault(span.path, set()).update((span.start, span.end))

    def render(self, folder, starts):
        if not self.track:
            return ''
        events = []
        for key, base in starts.items():
            for left, right, offset in self.windows.get(key, ()):
                edges = [left, *sorted(t for t in self.cuts.get(key, ()) if left < t < right), right]
                for a, b in zip(edges, edges[1:]):
                    self.track.project(events, a + offset, b + offset, base + a)
        return self.track.write(events, folder / 'edition-subtitle', burn=self.burn)


def expand_text_tracks(edition, layout, selected, work, cancel):
    """mkvmerge splits at packet starts. Restore cues active at entry and cut those crossing an exit."""
    formats = {'S_TEXT/UTF8': '.srt', 'S_TEXT/ASS': '.ass', 'S_TEXT/SSA': '.ssa'}
    keys = [t['id'] for t in next(iter(layout.values())) if str(t['id']) in selected
            and t['properties']['codec_id'] in formats]
    if not keys:
        return {}
    tracks = {key: {} for key in keys}
    sources = dict.fromkeys(span.path for span in edition.spans)
    for i, path in enumerate(sources):
        files = {}
        for key in keys:
            props = layout[path][key]['properties']
            if props['codec_id'] != 'S_TEXT/UTF8' and any(
                    layout[p][key]['properties'].get('codec_private_data') != props.get('codec_private_data')
                    for p in tracks[key]):
                raise ValueError(tr('Incompatible tracks in linked MKV segment · {path}').format(path=path))
            files[key] = work / f"text-{i}-{key}{formats[props['codec_id']]}"
        result = run_command([require_tool_path('MKV_EXTRACT_PATH'), path, 'tracks',
                              *(f'{key}:{file}' for key, file in files.items())],
                             capture_output=True, text=True, encoding='utf-8', errors='replace', cancel_event=cancel)
        if result.returncode not in (0, 1):
            raise RuntimeError(result.stderr or result.stdout or tr('Track extraction failed'))
        for key, file in files.items():
            if file.stat().st_size:
                tracks[key][path] = _TextTrack(file, cancel)
    result = {}
    for key, by_path in tracks.items():
        template = next((t for t in by_path.values() if t.cues), None)
        if template:
            events = []
            position = 0
            for span in edition.spans:
                if track := by_path.get(span.path):
                    track.project(events, span.start, span.end, position)
                position += span.duration
            result[key] = template.write(events, work / f'expanded-text-{key}')
    return result
