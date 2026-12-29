"""Matroska editions on a virtual presentation clock, independent of the GUI."""

from __future__ import annotations

from bisect import bisect_right
from copy import deepcopy
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Callable
from xml.etree import ElementTree as ET
import json
import os

from src.core.i18n import translate_text as tr
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command, run_mkvmerge_with_progress
from .matroska_chapters import NS, chapter_tree, chapter_xml, clock_ns, read_chapters, time_ns


@dataclass(frozen=True)
class EditionProgress:
    """Map a phase of one output onto its share of the batch progress bar."""
    report: Callable[[int, float, str | None], None]
    row: int
    name: str
    start: float = 0
    end: float = 1

    def section(self, start, end):
        length = self.end - self.start
        return replace(self, start=self.start + length * start, end=self.start + length * end)

    def update(self, fraction, text=None):
        self.report(self.row, self.start + (self.end - self.start) * fraction, text)

    def tool(self, value):
        self.update(value / 1000)

    def stage(self, operation):
        self.update(0, tr('{operation}: {name}').format(operation=operation, name=self.name))


@dataclass(frozen=True)
class Span:
    path: str
    start: int
    end: int

    @property
    def duration(self):
        return self.end - self.start


@dataclass(frozen=True)
class Edition:
    index: int
    name: str
    default: bool
    spans: tuple[Span, ...]
    chapters: str

    @property
    def duration(self):
        return sum(span.duration for span in self.spans)


@dataclass(frozen=True)
class EditionInput:
    editions: tuple[Edition, ...]
    files: tuple[tuple[str, tuple[int, int]], ...]
    selected: int | None = None  # None preserves the whole presentation.

    @property
    def current(self):
        if self.selected is None:
            return next((e for e in self.editions if e.default), self.editions[0])
        return next(e for e in self.editions if e.index == self.selected)

    def verify_sources(self):
        for path, stamp in self.files:
            stat = os.stat(path, follow_symlinks=False)
            if (stat.st_size, stat.st_mtime_ns) != stamp or os.path.islink(path):
                raise ValueError(tr('Source changed. Reload the folder: {path}').format(path=path))


def _identifier(value):
    return ''.join(value.lower().split()).replace('0x', '').replace('-', '')


def _ordinary_atom(atom, shift):
    """Project nested chapter marks onto the chosen edition, preserving displays and languages."""
    item = deepcopy(atom)
    for child in item.iter('ChapterAtom'):
        for field in ('ChapterTimeStart', 'ChapterTimeEnd'):
            point = child.find(field)
            if point is not None:
                point.text = clock_ns(time_ns(point.text) + shift)
        for tag in ('ChapterSegmentUID', 'ChapterSegmentUUID', 'ChapterSegmentEditionUID', 'ChapterUID'):
            for node in child.findall(tag):
                child.remove(node)
    return item


def edition_titles(path, root, cancel):
    entries = root.findall('EditionEntry')
    if len(entries) == 1 and entries[0].findtext('EditionFlagOrdered') != '1':
        return {}
    if all(e.findtext('EditionDisplay/EditionString') for e in entries):
        return {}
    result = run_command([require_tool_path('MKV_EXTRACT_PATH'), path, 'tags'], capture_output=True,
                         text=True, encoding='utf-8-sig', errors='replace', cancel_event=cancel)
    if result.returncode not in (0, 1):
        raise ValueError(result.stderr or tr('Chapter extraction failed'))
    if not result.stdout.strip():
        return {}
    try:
        tags = ET.fromstring(result.stdout)
    except ET.ParseError as error:
        raise ValueError(tr('Invalid Matroska chapter document.')) from error
    return {uid: title for tag in tags.findall('Tag') if (uid := tag.findtext('Targets/EditionUID'))
            and (title := tag.findtext("Simple[Name='TITLE']/String"))}


def edition_input(path, documents, files, names=None):
    """Resolve same-directory Segment UIDs. Never follow file names or URLs from untrusted XML."""
    root = documents.get(path)
    if root is None:
        return None
    entries = root.findall('EditionEntry')
    if len(entries) == 1 and entries[0].findtext('EditionFlagOrdered') != '1':
        return None
    names = names or {}
    by_uid = {}
    for filename, file in files.items():
        if file.segment_uid:
            by_uid.setdefault(_identifier(file.segment_uid), []).append(filename)

    used = {path: files[path].signature}
    editions = []
    for index, entry in enumerate(entries):
        ordered = entry.findtext('EditionFlagOrdered') == '1'
        name = (entry.findtext('EditionDisplay/EditionString') or names.get(entry.findtext('EditionUID'))
                or tr('Edition {number}').format(number=index + 1))
        default = entry.findtext('EditionFlagDefault') == '1'
        spans = []
        flat = chapter_tree('')
        if not ordered:
            spans.append(Span(path, 0, round(files[path].duration * NS)))
            flat[0].extend(deepcopy(entry.findall('ChapterAtom')))
        position = 0
        for atom in entry.findall('ChapterAtom') if ordered else ():
            if atom.findtext('ChapterFlagEnabled') == '0':
                continue
            uid = atom.findtext('ChapterSegmentUID') or atom.findtext('ChapterSegmentUUID')
            target = path
            if uid:
                matches = by_uid.get(_identifier(uid), ())
                if len(matches) != 1:
                    raise ValueError(tr('Missing or ambiguous linked MKV segment {uid} in {path}').format(
                        uid=uid, path=path))
                target, = matches
            if (atom.find('.//ChapterSegmentEditionUID') is not None or atom.find('.//ChapProcess') is not None
                    or any(child.find('ChapterSegmentUID') is not None or child.find('ChapterSegmentUUID') is not None
                           for child in atom.findall('.//ChapterAtom'))):
                raise ValueError(tr('Nested edition links or chapter commands cannot be expanded safely · {path}').format(
                    path=path))
            file = files[target]
            used[target] = file.signature
            duration = round(file.duration * NS)
            start = time_ns(atom.findtext('ChapterTimeStart', ''))
            end = time_ns(atom.findtext('ChapterTimeEnd')) if atom.findtext('ChapterTimeEnd') else duration
            if not 0 <= start < end <= duration + 1_000_000:
                raise ValueError(tr('Invalid chapter time range in edition {name} · {path}').format(name=name, path=path))
            if atom.findtext('ChapterFlagHidden') != '1':
                mark = _ordinary_atom(atom, position - start)
                # The ordered end is a playback cut. Once expanded it is no longer a chapter boundary.
                if (boundary := mark.find('ChapterTimeEnd')) is not None:
                    mark.remove(boundary)
                flat[0].append(mark)
            elif atom.findall('ChapterAtom'):
                flat[0].extend(_ordinary_atom(child, position - start) for child in atom.findall('ChapterAtom'))
            # A chapter mark inside a continuous shot should never force a cut at a non-keyframe.
            if spans and spans[-1].path == target and spans[-1].end == start:
                spans[-1] = replace(spans[-1], end=end)
            else:
                spans.append(Span(target, start, end))
            position += end - start
        if not spans:
            raise ValueError(tr('Empty MKV edition · {name}').format(name=name))
        editions.append(Edition(index, name, default, tuple(spans), chapter_xml(flat)))
    return EditionInput(tuple(editions), tuple(used.items()))


def _tool(args, cancel, progress=None, *, edit=False):
    exe = require_tool_path('MKV_PROP_EDIT_PATH' if edit else 'MKV_MERGE_PATH')
    command = [exe, *map(str, args)]
    if progress is None:
        result = run_command(command, capture_output=True, text=True, encoding='utf-8',
                             errors='replace', cancel_event=cancel, log_template='Mux command: {command}')
    else:
        result = run_mkvmerge_with_progress(command, progress.tool, cancel)
    if result.returncode not in (0, 1):
        raise RuntimeError(result.stderr or result.stdout or tr('Matroska edition mux failed.'))


class _NonKeyframeCut(ValueError):
    pass


def _parts(source, spans, work, number, cancel, flac, frame, progress):
    """One sequential read per file, even when a presentation jumps back to earlier ranges."""
    path = Path(source)
    slots = sorted(set((s.start, s.end) for s in spans if s.path == source))
    bounds = sorted({point for pair in slots for point in pair})
    intervals = [(a, b) for a, b in zip(bounds, bounds[1:]) if any(x <= a and b <= y for x, y in slots)]

    # Chapter and block clocks can be rounded in opposite directions by one millisecond.
    def cut(t):
        return clock_ns(max(0, t - 1_000_000))

    # Audio can outlast video by a fraction of a frame. Two cuts before the same IDR lose a GOP.
    cuts = [(intervals[i - 1][1] if i and a - intervals[i - 1][1] < frame else a, b)
            for i, (a, b) in enumerate(intervals)]
    ranges = ','.join(f'{cut(a)}-{cut(b)}' for a, b in cuts)
    folder = work / f'parts-{number}'
    folder.mkdir()
    target = folder / 'part.mkv'
    _tool(['-o', target, '--timestamp-scale', '10000', '--split', 'parts:' + ranges,
           '--no-chapters', '-M', *(['-a', '!' + ','.join(map(str, flac))] if flac else []), path], cancel, progress)
    result = sorted(folder.glob('*.mkv'))
    if len(result) != len(intervals):
        raise _NonKeyframeCut(tr('The edition cuts do not match independently decodable frames · {path}').format(path=path))
    from .matroska_input import identify
    for (a, b), piece in zip(intervals, result, strict=True):
        info = identify(piece, cancel)
        video = next((t['properties'] for t in info['tracks'] if t['type'] == 'video'), None)
        if not video:
            raise ValueError(tr('No video track found: {path}').format(path=source))
        length = time_ns(video['tag_duration']) if video.get('tag_duration') else info['container']['properties']['duration']
        if abs(length - (b - a)) > 2_000_000:
            raise _NonKeyframeCut(tr('The edition cuts do not match independently decodable frames · {path}').format(path=path))
    return {(a, b): [piece for (x, y), piece in zip(intervals, result) if a <= x and y <= b] for a, b in slots}


def track_layout(info, *, linked=False, parameter_changes=False):
    """Use TrackNumber for links. TrackUID and per-file FLAC checksums can differ."""
    keys = ('number',) if linked else ()
    if not parameter_changes:
        keys += ('codec_id', 'audio_channels', 'audio_sampling_frequency', 'audio_bits_per_sample', 'pixel_dimensions')
    return [(t['type'], t['properties'].get('stereo_mode', 0), *(t['properties'].get(k) for k in keys))
            for t in info['tracks']]


def identify_layout(paths, cancel, *, linked=False, parameter_changes=False):
    from .matroska_input import identify
    files = [identify(path, cancel) for path in paths]
    expected = None
    for path, info in zip(paths, files):
        layout = track_layout(info, linked=linked, parameter_changes=parameter_changes)
        if expected is not None and layout != expected:
            raise ValueError(tr('Incompatible tracks in linked MKV segment · {path}').format(path=path))
        expected = layout
    return files


def flac_block_size(rate, frame_ns):
    """Align FLAC packets with frame boundaries on integral sample grids such as 48 kHz at 24000/1001."""
    samples = rate * frame_ns / NS
    count = round(samples)
    return count if 16 <= count <= 4608 and abs(samples - count) < 0.001 else 0


def flac_timestamps(path, work, index, frame_ns):
    """Put frame-aligned packets just after their video cue, keeping the track origin at zero."""
    from .audio_conversion import _flac_streaminfo

    frames, rate, _ = _flac_streaminfo(path)
    block = flac_block_size(rate, frame_ns)
    if not block or not frames:
        return []
    with open(path, 'rb') as stream:
        stream.seek(8)
        if stream.read(4) != block.to_bytes(2, 'big') * 2:
            return []
    # With equal timestamps mkvmerge can place the audio before the IDR in file order.
    # An ordered-chapter seek then loses an entire packet. Separate them by two 10 us ticks.
    times = work / f'flac-{index}.timestamps.txt'
    with times.open('x', encoding='ascii') as out:
        out.write('# timestamp format v2\n0\n')
        for sample in range(block, frames, block):
            out.write(f'{sample * 1000 / rate + 0.02:.6f}\n')
        # The last FLAC frame may be short. Its exact end supplies the final block duration.
        out.write(f'{frames * 1000 / rate + 0.02:.6f}\n')
    return ['--timestamps', f'0:{times}']


def _join_flac(paths, tracks, starts, core, target, flac, cancel, progress, spans=(), *, ordered=False):
    """mkvmerge cannot append FLAC. Join decoded samples at the measured video boundaries."""
    # Read each input once, including when a commentary adds a second lossless stream.
    args = [require_tool_path('FFMPEG_PATH'), '-nostdin', '-v', 'error', '-n']
    for i, path in enumerate(paths):
        if spans:
            args.extend(['-ss', clock_ns(spans[i].start), '-t', clock_ns(spans[i].duration)])
        args.extend(['-i', str(path)])
    order, extra, outputs = [], [], []
    frame_ns = next((t['properties'].get('default_duration', 0) for t in tracks[0] if t['type'] == 'video'), 0)
    for track in tracks[0]:
        index, properties = track['id'], track['properties']
        if index not in flac:
            order.append('0:' + str(index - sum(n < index for n in flac)))
            continue
        rate = properties['audio_sampling_frequency']
        filters = []
        for i, group in enumerate(tracks):
            offset = spans[i].start if spans else 0
            delay = max(0, round((group[index]['properties'].get('minimum_timestamp', 0) - offset) * rate / NS))
            chain = f'[{i}:{index}]asetpts=PTS-STARTPTS,adelay={delay}S:all=1'
            if i + 1 < len(paths):
                samples = round(starts[i + 1] * rate / NS) - round(starts[i] * rate / NS)
                chain += f',apad=whole_len={samples},atrim=end_sample={samples}'
            filters.append(chain + f'[s{i}]')
        label = f'[joined{index}]'
        filters.append(''.join(f'[s{i}]' for i in range(len(paths))) + f'concat=n={len(paths)}:v=0:a=1{label}')
        output = target.with_suffix(f'.{index}.flac')
        args.extend(['-filter_complex', ';'.join(filters)])
        outputs.extend(['-map', label, '-c:a', 'flac'])
        if ordered and (block := flac_block_size(rate, frame_ns)):
            outputs.extend(['-frame_size', str(block)])
        outputs.append(str(output))
        order.append(f'{flac.index(index) + 1}:0')
        extra.append((index, properties, output))
    progress.stage(tr('Joining FLAC tracks'))
    result = run_command([*args, *outputs], capture_output=True, text=True, encoding='utf-8', errors='replace',
                         cancel_event=cancel)
    if result.returncode:
        raise RuntimeError(result.stderr or tr('Matroska edition mux failed.'))
    inputs = []
    for index, properties, output in extra:
        if ordered:
            inputs.extend(flac_timestamps(output, target.parent, index, frame_ns))
        inputs.extend(['--language', '0:' + (properties.get('language_ietf') or properties.get('language', 'und')),
                       '--track-name', '0:' + properties.get('track_name', ''),
                       '--default-track-flag', '0:' + str(int(properties.get('default_track', False))), output])
    mux = progress.section(0.5, 1)
    mux.stage(tr('Muxing Matroska'))
    _tool(['-o', target, '--timestamp-scale', '10000', '--track-order', ','.join(order),
           '--no-chapters', core, *inputs], cancel, mux)
    core.unlink()


def _splice_offsets(tracks):
    """Keep whole audio packets at a cut without carrying packet overhang into the next scene."""
    ends = {}
    elapsed = 0
    for group in tracks:
        video = next(t for t in group if t['type'] == 'video')['properties']
        origin = video.get('minimum_timestamp', 0)
        options = []
        for track in group:
            props, index = track['properties'], track['id']
            if track['type'] != 'audio' or props['codec_id'] == 'A_FLAC':
                continue
            if index in ends:
                adjustment = round((elapsed - ends[index]) / 1_000_000)
                if adjustment:
                    options.extend(['--sync', f'{index}:{adjustment}'])
                ends[index] += adjustment * 1_000_000
            if props.get('tag_duration') and video.get('tag_duration'):
                duration = time_ns(props['tag_duration'])
                ends[index] = ends.get(index, elapsed) + props.get('minimum_timestamp', 0) - origin + duration
            else:
                ends.pop(index, None)
        yield options
        if video.get('tag_duration'):
            elapsed += time_ns(video['tag_duration'])


def concatenate(paths, target, cancel, progress, *, attachments=None, markers=False, text_tracks=None, normalized=None):
    progress.stage(tr('Joining MKV segments'))
    tracks = [info['tracks'] for info in normalized or identify_layout(paths, cancel)]
    flac = [t['id'] for t in tracks[0] if t['properties']['codec_id'] == 'A_FLAC'] if len(paths) > 1 else []
    core = target.with_suffix('.core.mkv') if flac else target
    # A storage bank needs a common origin for every track. A flattened edit must not
    # accumulate the last audio packet's overhang on its video clock at every splice.
    mode = 'file' if markers and not normalized else 'track'
    args = ['-o', core, '--timestamp-scale', '10000', '--append-mode', mode]
    if markers or flac:
        args += ['--generate-chapters', 'when-appending']
    if attachments:
        args += ['-D', '-A', '-S', '-T', '--no-chapters', attachments]
    if text_tracks:
        # Keep the original track order and IDs even when FLAC is restored separately.
        order = []
        first = int(bool(attachments))
        source = first + len(text_tracks)
        for t in tracks[0]:
            index = t['id']
            if index in flac:
                continue
            if index not in text_tracks:
                order.append(f'{source}:{index}')
                continue
            props = t['properties']
            order.append(f'{first}:0')
            first += 1
            args += ['--language', '0:' + (props.get('language_ietf') or props.get('language', 'und')),
                     '--track-name', '0:' + props.get('track_name', ''),
                     '--default-track-flag', f"0:{int(props.get('default_track', False))}",
                     '--forced-display-flag', f"0:{int(props.get('forced_track', False))}", text_tracks[index]]
        args += ['--track-order', ','.join(order)]
    offsets = _splice_offsets(tracks) if mode == 'track' else None
    for i, path in enumerate(paths):
        if i:
            args.append('+')
        if offsets:
            args.extend(next(offsets))
        if i or attachments:
            args.append('-M')
        if flac:
            args += ['-a', '!' + ','.join(map(str, flac))]
        if text_tracks:
            args += ['-s', '!' + ','.join(map(str, text_tracks))]
        args.extend(['--no-chapters', path])
    _tool(args, cancel, progress.section(0, 0.4) if flac else progress)
    if not markers and not flac:
        return ()
    entries = chapter_tree(read_chapters(core, cancel)).findall('EditionEntry/ChapterAtom')
    starts = tuple(time_ns(node.findtext('ChapterTimeStart')) for node in entries)
    if len(starts) != len(paths):
        raise RuntimeError(tr('Matroska edition mux failed.'))
    if flac:
        _join_flac(paths, tracks, starts, core, target, flac, cancel, progress.section(0.4, 1), ordered=markers)
    return starts


def _decode_ranges(edition, tracks, work, cancel, stereo_tracks):
    """Only non-random-access cuts need decoded video. Keep compressed audio and subtitles."""
    from .matroska_input import is_mvc_video
    from .mvc import MvcSequence, first_view_pts, view_copy_args

    ranges = {}
    mvc = {t['id']: t['properties'] for t in tracks
           if str(t['id']) in stereo_tracks and is_mvc_video(t['properties'])}
    clips = {index: {} for index in mvc}
    rates = {}
    for span in edition.spans:
        if span in ranges:
            continue
        if span.path not in {s.path for s in ranges}:
            probe = run_command([require_tool_path('FFPROBE_PATH'), '-v', 'error', '-select_streams', 'v',
                                 '-show_streams', '-of', 'json', span.path], capture_output=True, text=True,
                                encoding='utf-8', errors='replace', cancel_event=cancel)
            if probe.returncode:
                raise ValueError(probe.stderr)
            # Do not silently discard dynamic metadata when rendering a non-keyframe cut.
            streams = json.loads(probe.stdout)['streams']
            if any(s.get('color_transfer') in ('smpte2084', 'arib-std-b67')
                   or any('DOVI' in d.get('side_data_type', '') for d in s.get('side_data_list', ()))
                   for s in streams):
                raise _NonKeyframeCut(tr('The edition cuts do not match independently decodable frames · {path}').format(
                    path=span.path))
            for index, props in mvc.items():
                duration = props.get('default_duration')
                rates[index] = (Fraction(NS, duration).limit_denominator(1001) if duration else
                                Fraction(next(s['r_frame_rate'] for s in streams if s['index'] == index)))
        target = work / f'decoded-{len(ranges)}.mkv'
        seek = max(0, span.start - 2 * NS)
        args = [require_tool_path('FFMPEG_PATH'), '-nostdin', '-v', 'error', '-n', '-ss', clock_ns(seek),
                '-i', span.path, '-ss', clock_ns(span.start - seek), '-t', clock_ns(span.duration),
                '-map_chapters', '-1', '-c', 'copy', '-c:v', 'ffv1', '-level:v', '3', '-g:v', '1',
                '-fps_mode:v', 'passthrough']
        for track in tracks:
            index = track['id']
            args.extend(['-map', f'0:{index}'])
            if track['properties']['codec_id'] == 'A_FLAC':
                args.extend([f'-c:{index}', 'flac'])
        args.append(str(target))
        # FFV1 carries the base view and mux timing only. Save the original
        # stereo packets with their reference pictures and trim both eyes after decoding.
        for index in mvc:
            name = f'{target.stem}-{index}'
            args.extend(['-t', clock_ns(span.end - seek + NS), *view_copy_args(index, name + '.264', name + '.pts')])
        result = run_command(args, cwd=str(work) if mvc else None, capture_output=True, text=True, encoding='utf-8',
                             errors='replace', cancel_event=cancel)
        if result.returncode:
            raise RuntimeError(result.stderr or tr('Matroska edition mux failed.'))
        for index in mvc:
            base = work / f'{target.stem}-{index}'
            with base.with_suffix('.pts').open(encoding='ascii') as lines:
                origin = first_view_pts(lines) + Fraction(seek, NS)
            start = round((Fraction(span.start, NS) - origin) * rates[index])
            end = round((Fraction(span.end, NS) - origin) * rates[index])
            clips[index][span] = str(base.with_suffix('.264')), start, end
        ranges[span] = target
    sequences = {str(index): MvcSequence(rates[index], props['stereo_mode'] == 14,
                                         tuple(clips[index][s] for s in edition.spans))
                 for index, props in mvc.items()}
    return [ranges[s] for s in edition.spans], sequences


def prepare_edition(source, selection, work, cancel, progress, subtitle_tracks=(), stereo_tracks=()):
    """Return the encode input, chapter edits, subtitle origins and any separate MVC sequences."""
    selection.verify_sources()
    if selection.selected is None:
        if len(selection.files) == 1:
            return source, None, {source: 0}, {}
        paths = [path for path, _ in selection.files]
        target = work / 'complete.mkv'
        starts = concatenate(paths, target, cancel, progress, markers=True)
        layout = {path: (start, '') for path, start in zip(paths, starts)}
        return str(target), ordered_document(selection.editions, layout), dict(zip(paths, starts, strict=True)), {}
    edition = selection.current
    sources = list(dict.fromkeys([source, *(s.path for s in edition.spans)]))
    layout = {path: info['tracks'] for path, info in zip(sources, identify_layout(sources, cancel))}
    tracks = layout[source]
    if not any(t['type'] == 'video' for t in tracks):
        raise ValueError(tr('No video track found: {path}').format(path=source))
    flac = [t['id'] for t in tracks if t['properties']['codec_id'] == 'A_FLAC']
    target = work / 'expanded.mkv'
    if len(edition.spans) == 1 and edition.spans[0].path == source and edition.spans[0].start == 0:
        from .matroska_input import identify
        if abs(identify(source, cancel)['container']['properties']['duration'] - edition.duration) <= 1_000_000:
            return source, edition.chapters, {}, {}
    from .edition_subtitles import expand_text_tracks
    text = expand_text_tracks(edition, layout, subtitle_tracks, work, cancel)
    frame = next((t['properties'].get('default_duration') for t in tracks if t['type'] == 'video'), None)
    inputs = list(dict.fromkeys(s.path for s in edition.spans))
    sequences = {}
    split, progress = progress.section(0, 0.5), progress.section(0.5, 1)
    try:
        by_source = {path: _parts(path, edition.spans, work, i, cancel, flac, frame or 2_000_000,
                                  split.section(i / len(inputs), (i + 1) / len(inputs)))
                     for i, path in enumerate(inputs)}
    except _NonKeyframeCut:
        parts, sequences = _decode_ranges(edition, tracks, work, cancel, stereo_tracks)
        concatenate(parts, target, cancel, progress, attachments=source, text_tracks=text)
    else:
        parts = [piece for s in edition.spans for piece in by_source[s.path][s.start, s.end]]
        core = work / 'video.mkv' if flac else target
        # The split parts omit FLAC, so later track numbers have shifted.
        remapped = {key - sum(n < key for n in flac): value for key, value in text.items()}
        concatenate(parts, core, cancel, progress.section(0, 0.4) if flac else progress,
                    attachments=source, text_tracks=remapped)
        if flac:
            starts = []
            offset = 0
            for span in edition.spans:
                starts.append(offset)
                offset += span.duration
            _join_flac([s.path for s in edition.spans], [layout[s.path] for s in edition.spans], starts, core, target,
                       flac, cancel, progress.section(0.4, 1), edition.spans)
    return str(target), edition.chapters, {}, sequences


def video_cues(path, info, work, cancel):
    """Read the final video index once, after append and any FLAC remux."""
    track = next((t['id'] for t in info['tracks'] if t['type'] == 'video'), None)
    if track is None:
        raise ValueError(tr('No video track found: {path}').format(path=path))
    target = work / (path.name + '.cues')
    result = run_command([require_tool_path('MKV_EXTRACT_PATH'), str(path), 'cues', f'{track}:{target}'],
                         capture_output=True, text=True, encoding='utf-8', errors='replace', cancel_event=cancel)
    if result.returncode not in (0, 1):
        raise RuntimeError(result.stderr or result.stdout or tr('Matroska edition mux failed.'))
    with target.open(encoding='utf-8-sig') as lines:
        return sorted(time_ns(line.split()[0].removeprefix('timestamp='))
                      for line in lines if line.startswith('timestamp='))


def _cue_advance(cues, point):
    # Chapter and packet timestamps can round differently in the player. Keep a
    # microsecond of headroom, and never snap a cut to an unrelated earlier GOP.
    index = bisect_right(cues, point + 1000)
    if index and point - cues[index - 1] <= 1_000_000:
        return min(point, 1_000_000, point - cues[index - 1] + 1000)
    return 0


def ordered_document(editions, layout, *, clocks=None, cues=None):
    """Split at storage boundaries and at real chapter marks. Hidden continuations still play."""
    root = ET.Element('Chapters')
    for i, edition in enumerate(editions, 1):
        parent = ET.SubElement(root, 'EditionEntry')
        ET.SubElement(parent, 'EditionUID').text = str(i)
        ET.SubElement(parent, 'EditionFlagDefault').text = str(int(edition.default))
        ET.SubElement(parent, 'EditionFlagOrdered').text = '1'
        display = ET.SubElement(parent, 'EditionDisplay')
        ET.SubElement(display, 'EditionString').text = edition.name
        ET.SubElement(display, 'EditionLanguageIETF').text = 'und'
        marks = {time_ns(c.findtext('ChapterTimeStart')): c for c in
                 chapter_tree(edition.chapters).findall('EditionEntry/ChapterAtom')}
        elapsed = 0
        previous = None
        for span in edition.spans:
            offset, uid = layout[span.path]
            if clocks:
                # Match the stored frame when mkvmerge rounded its timestamp down.
                # Move the full interval together so edition duration cannot drift over many joins.
                shift, scale = clocks[span.path]
                local = shift + span.start
                offset -= max(0, local - round(local / scale) * scale)
            after = elapsed + span.duration
            # A sum of individually rounded 90 kHz intervals can straddle a mark by a few ns.
            for tick in tuple(marks):
                if tick != after and abs(tick - after) <= len(edition.spans) and after not in marks:
                    marks[after] = marks.pop(tick)
            boundaries = [elapsed, *sorted(t for t in marks if elapsed < t < after), after]
            origin = offset + span.start - elapsed
            advance = 0
            if cues and previous is None:
                # An alternate edition can begin inside the appended storage bank.
                start = elapsed + origin
                origin -= _cue_advance(cues[uid], start)
            elif cues:
                # Move both sides of the splice equally so later chapter marks stay put.
                stop, last_uid, end, duration = previous
                start = elapsed + origin
                advance = min(duration - 1, max(_cue_advance(cues[last_uid], end), _cue_advance(cues[uid], start)))
                stop.text = clock_ns(end - advance)
                # At file zero there is no preroll. Carry the difference forward
                # instead of writing a negative timestamp or shortening the edition.
                origin += max(0, advance - start)
            for a, b in zip(boundaries, boundaries[1:]):
                atom = ET.SubElement(parent, 'ChapterAtom')
                start = a + origin - (advance if a == elapsed else 0)
                ET.SubElement(atom, 'ChapterTimeStart').text = clock_ns(start)
                stop = ET.SubElement(atom, 'ChapterTimeEnd')
                stop.text = clock_ns(b + origin)
                if uid:
                    ET.SubElement(atom, 'ChapterSegmentUID', format='hex').text = uid
                if a in marks:
                    atom.extend(deepcopy(marks[a].findall('ChapterDisplay')))
                else:
                    ET.SubElement(atom, 'ChapterFlagHidden').text = '1'
            previous = stop, uid, after + origin, after + origin - start
            elapsed = after
    return chapter_xml(root)


def apply_editions(target, doc, work, cancel):
    """Only edit a private file. Verify edition order, ranges and segment references."""
    chapters = work / 'editions.xml'
    chapters.write_text(doc, encoding='utf-8-sig')
    # Older players read edition titles from targeted Matroska tags only.
    tags = ET.Element('Tags')
    for entry in chapter_tree(doc).findall('EditionEntry'):
        tag = ET.SubElement(tags, 'Tag')
        targets = ET.SubElement(tag, 'Targets')
        ET.SubElement(targets, 'TargetTypeValue').text = '60'
        ET.SubElement(targets, 'EditionUID').text = entry.findtext('EditionUID')
        simple = ET.SubElement(tag, 'Simple')
        ET.SubElement(simple, 'Name').text = 'TITLE'
        ET.SubElement(simple, 'String').text = entry.findtext('EditionDisplay/EditionString')
    titles = work / 'titles.xml'
    ET.ElementTree(tags).write(titles, encoding='utf-8', xml_declaration=True)
    _tool([target, '--chapters', chapters, '--tags', f'global:{titles}'], cancel, edit=True)
    actual = read_chapters(target, cancel)

    def structure(document):
        return [(e.findtext('EditionDisplay/EditionString'), e.findtext('EditionFlagDefault', '0'),
                 e.findtext('EditionFlagOrdered', '0'), [
                     (time_ns(a.findtext('ChapterTimeStart')), time_ns(a.findtext('ChapterTimeEnd')),
                      _identifier(a.findtext('ChapterSegmentUID', '')), a.findtext('ChapterFlagHidden', '0'),
                      tuple(d.findtext('ChapterString', '') for d in a.findall('ChapterDisplay')))
                     for a in e.findall('ChapterAtom')]) for e in chapter_tree(document).findall('EditionEntry')]
    if structure(actual) != structure(doc):
        raise RuntimeError(tr('Matroska edition mux failed.'))
