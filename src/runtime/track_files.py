"""Flat Demux filenames and single-track file inputs for Matroska."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

import pycountry

from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.runtime import TaskCancelled
from src.runtime.chapter_files import chapter_document
from src.exports.utils import run_command
from src.runtime.disc_audio import prepare_audio
from src.runtime.matroska_input import signature
from src.runtime.disc_demux import DiscMedia, Piece, Track
from src.runtime.disc_pipeline import mux_disc, subtitle_pieces
from src.runtime.dolby_vision import inspect_dolby_vision, mux_dolby_vision_layers
from src.runtime.output_files import copy_path_atomically, validate_output_directory
from src.runtime.remux import disc_output_name


_KINDS = {
    'video': '264 h264 avc 265 h265 hevc vc1 m1v m2v mpv ivf av1',
    'audio': 'ac3 eac3 ec3 e-ac3 ddp thd thd+ac3 truehd mlp dts dtsma dtshd dts-hd dtshdma dts-hd-ma '
             'flac w64 wav aac m4a mka mp2 mp3 opus ogg',
    'subtitles': 'sup srt ass ssa vtt mks',
}
_EXTENSIONS = {'.' + ext: kind for kind, extensions in _KINDS.items() for ext in extensions.split()}
_TRACK = re.compile(r'(.+?)\.T(\d+)\.([a-z0-9-]+)(?: FPS (\d+(?:-\d+)?))? DELAY ([+-]?\d+)ms(?: - (.*))?', re.I)
_EAC = re.compile(r'(.+) - (\d+) - (.+)')
_DG = re.compile(r'(.+) PID (\d+)(?: (.*))?', re.I)
_DELAY = re.compile(r'\bDELAY\s*([+-]?\d+)\s*ms\b', re.I)
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def check_demux_bases(outputs, *, chapters: bool) -> None:
    """Reserve each title's track namespace before reading media. Delays and fallback codecs come later."""
    bases = set()
    for output in outputs:
        base = Path(output).absolute().with_suffix('')
        if base in bases:
            raise ValueError(translate_text('Duplicate output path: {path}').format(path=base))
        bases.add(base)
    for parent in {base.parent for base in bases}:
        if not parent.exists():
            continue
        for file in parent.iterdir():
            if not chapters and file.name.lower().endswith('.chapters.txt'):
                continue
            match = re.fullmatch(r'(.+?)(?:\.T\d+\..+|\.chapters\.txt|\.cover\.(?:jpg|png))', file.name, re.I)
            if match and parent / match[1] in bases:
                raise FileExistsError(translate_text('Output file already exists: {path}').format(path=file))


def _require_new_output(path: Path) -> None:
    if os.path.lexists(path):
        raise FileExistsError(translate_text('Output file already exists: {path}').format(path=path))


def _fits(path: Path) -> bool:
    if os.name == 'nt':
        return len(str(path.absolute()).encode('utf-16-le')) < 520
    return len(path.name.encode('utf-8')) <= 255


def export_tracks(media: DiscMedia, output: str, work: Path, *, chapters: bool, subtitle_file: str,
                  subtitle_language: str, cancel_event=None) -> None:
    """Publish one file per logical track, keeping originals outside the work area read-only."""
    base = Path(output).with_suffix('')
    files: list[tuple[Path, Path, bool]] = []
    tracks = list(media.tracks)
    if subtitle_file:
        tracks.append(Track('subtitles', 'external', subtitle_language or 'und',
                            (Piece(subtitle_file, 0, media.duration),)))
    for index, track in enumerate(tracks, 1):
        parts = subtitle_pieces(track, work, index, cancel_event)
        first = parts[0].timeline_start
        path = Path(parts[0].path)
        if len(parts) > 1:
            # Bare audio cannot represent internal gaps. Keep the first offset in the
            # filename and only the relative spacing between pieces inside the MKA.
            shifted = tuple(replace(p, start=p.start - first, end=p.end - first) for p in parts)
            single = DiscMedia((replace(track, pieces=shifted),), media.duration)
            path = work / f'audio-{index}.mka'
            mux_disc(single, str(path), work, cancel_event=cancel_event)
        prefix = f'{base}.T{index:02d}'
        fps = ' FPS ' + media.fps.replace('/', '-') if track.kind == 'video' and media.fps else ''
        delay = round((first + media.shift) / 90)
        language = track.language or 'und'
        if not re.fullmatch(r'[a-zA-Z0-9-]+', language):
            raise ValueError(translate_text('Invalid track language: {language}').format(language=language))
        suffix = f'.{language}{fps} DELAY {delay}ms'
        title = ' - ' + track.name if track.name else ''
        target = Path(prefix + suffix + title + path.suffix)
        if _INVALID.search(title) or not _fits(target):
            # Keep the language, frame rate and delay visible whenever possible.
            target = Path(prefix + suffix + path.suffix)
            omitted = title
            if not _fits(target):
                target = Path(prefix + path.suffix)
                omitted = suffix + title
            text = work / f'track-{index}.txt'
            text.write_text(omitted, encoding='utf-8')
            files.append((text, Path(prefix + '.txt'), False))
        files.append((path, target, track.codec == 'external'))
    if chapters and media.chapters:
        text = work / 'chapters.txt'
        text.write_text(chapter_document(media.chapters, 'txt', media.shift), encoding='utf-8-sig', newline='\r\n')
        files.append((text, Path(str(base) + '.chapters.txt'), False))
    if not files:
        raise ValueError(translate_text('No tracks are selected for output: {path}').format(path=base))
    if media.cover and tracks:
        with open(media.cover, 'rb') as cover:
            ext = '.png' if cover.read(8) == b'\x89PNG\r\n\x1a\n' else '.jpg'
        files.append((Path(media.cover), Path(str(base) + '.cover' + ext), True))
    for _, target, _ in files:
        _require_new_output(target)
    published = []
    try:
        for source, target, copy in files:
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()
            if not copy:
                # Publish large, disposable extraction files without another media copy.
                # The worker removes its original links during normal workspace cleanup.
                try:
                    os.link(source, target)
                except FileExistsError:
                    raise
                except OSError:
                    # Some network and removable filesystems do not support hard links.
                    if os.name == 'nt':
                        source.rename(target)
                    else:
                        copy = True
            if copy:
                with source.open('rb') as src, target.open('xb') as dst:
                    published.append(target)
                    shutil.copyfileobj(src, dst)
            else:
                published.append(target)
    except (OSError, TaskCancelled):
        for target in published:
            target.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class TrackFile:
    path: Path
    output: str
    kind: str
    number: int = 0
    language: str = ''
    delay: int = 0
    name: str = ''
    fps: str = ''
    forced: bool = False
    default: bool = False
    layer: str = ''
    metadata: Path | None = None
    stamp: tuple[int, int] | None = None

    @property
    def may_be_lossless(self) -> bool:
        return self.kind == 'audio' and self.path.suffix.lower() not in {
            '.ac3', '.eac3', '.ec3', '.e-ac3', '.ddp', '.aac', '.mp2', '.mp3', '.opus', '.ogg',
        }

    def relative_output(self, root: Path, number: int) -> Path:
        return self.path.relative_to(root).parent / disc_output_name(self.output, number, mkv_only=True)


def _language(token: str) -> str:
    if token.lower() in ('chs', 'cht'):
        return 'zh-Hans' if token.lower() == 'chs' else 'zh-Hant'
    primary = token.split('-')[0].lower()
    if not primary.isalpha() or primary in ('dts', 'thd', 'pgs', 'pcm', 'aac', 'avc', 'sup', 'dvh'):
        return ''
    if len(primary) == 2:
        language = pycountry.languages.get(alpha_2=primary)
    elif len(primary) == 3:
        language = pycountry.languages.get(alpha_3=primary) or pycountry.languages.get(bibliographic=primary)
    else:
        language = pycountry.languages.get(name=token)
    if not language:
        return ''
    return token if '-' in token else language.alpha_3


def identify_track_file(path: Path) -> TrackFile | None:
    ext, stem = path.suffix.lower(), path.stem
    if ext in ('.txt', '.xml'):
        match = re.fullmatch(r'(?:(.+?)(?: - (?:\d+ - )?|[._ ]))?chapters?', stem, re.I)
        if match:
            return TrackFile(path, match[1] or '', 'chapters')
        return None
    if ext in ('.png', '.jpg', '.jpeg'):
        match = re.fullmatch(r'(?:(.+?)(?: - |[._ ]))?cover', stem, re.I)
        return TrackFile(path, match[1] or '', 'cover') if match else None
    kind = _EXTENSIONS.get(ext)
    if not kind:
        return None
    metadata = None
    match = _TRACK.fullmatch(stem)
    if (match and not match[6]) or re.fullmatch(r'.+\.T\d+', stem, re.I):
        sidecar = path.with_name(f'{match[1]}.T{match[2]}.txt') if match else path.with_suffix('.txt')
        if sidecar.is_file():
            with sidecar.open(encoding='utf-8-sig') as file:
                stem += file.readline().rstrip('\r\n')
            match = _TRACK.fullmatch(stem)
            if not match:
                raise ValueError(translate_text('Invalid track metadata: {path}').format(path=sidecar))
            metadata = sidecar
    if match:
        return TrackFile(path, match[1], kind, int(match[2]), match[3], int(match[5]), match[6] or '',
                         (match[4] or '').replace('-', '/'), metadata=metadata)

    number, delay, language, name, layer = 0, 0, '', '', ''
    if delay_match := _DELAY.search(stem):
        delay = int(delay_match[1])
        left, right = stem[:delay_match.start()].rstrip(), stem[delay_match.end():].lstrip()
        if (left[-1:], right[:1]) in (('(', ')'), ('[', ']')):
            left, right = left[:-1], right[1:]
        # Leave a single separator so "EP.eng DELAY 32ms - Name" still matches the language suffix.
        stem = (left.rstrip(' ._') + ' ' + right.lstrip()).rstrip(' ._-')
    dg = _DG.fullmatch(stem)
    if match := dg or _EAC.fullmatch(stem):
        base, number, info = match[1], int(match[2]), match[3] or ''
        details, _, name = info.partition(' - ')
        if not dg and not delay_match and (offset := re.search(r',\s*([+-]?\d+)\s*ms$', details, re.I)):
            delay = int(offset[1])
        # eac3to reports the language inside brackets or as a comma-separated name.
        # DGDemux places the ISO code after channel layout, rate and bitrate.
        tokens = re.findall(r'\[([a-zA-Z-]+)\]', details)
        tokens.extend(re.split(r'[ ,()]+', details) if dg else details.split(', ')[1:])
        for token in tokens:
            if token and (language := _language(token)):
                break
        if ext in ('.hevc', '.h265', '.265'):
            if dg:
                layer = {4113: 'BL', 4117: 'EL'}.get(number, '')
            elif '2160p' in info.lower() or '1080p' in info.lower():
                layer = 'BL' if '2160p' in info.lower() else 'EL'
    else:
        base = stem
        info = ''
        # Keep a dot-delimited language and optional title when a user adds a new track.
        suffix = re.fullmatch(r'(.+?)(?:\.| \[)([a-zA-Z]{2,3}(?:-[a-zA-Z0-9]+)*)\]?(?: - (.+))?', stem)
        if suffix and (code := _language(suffix[2])):
            language, base, name = code, suffix[1], suffix[3] or ''
        while '.' in base:
            prefix, _, token = base.rpartition('.')
            if token.lower() not in ('forced', 'default'):
                if language or not (code := _language(token)):
                    break
                language = code
            info += ' ' + token
            base = prefix
        if match := re.fullmatch(r'(.+)\.T(\d+)', base, re.I):
            base, number = match[1], int(match[2])
    return TrackFile(path, base, kind, number, language, delay, name,
                     forced=bool(re.search(r'\bforced\b(?!\s+(?:captions?|subs?))', info, re.I)),
                     default=bool(re.search(r'\bdefault\b', info, re.I)), layer=layer)


def demux_video_options(source: str, work: Path, fps: str | None = None) -> dict[str, str]:
    """Use a per-video index. Previews read the same rate as the track list."""
    if fps is None:
        track = identify_track_file(Path(source))
        fps = track.fps if track else ''
    return {
        'BLURAYSUB_VPY_SOURCE': os.path.normpath(source),
        'BLURAYSUB_BS_CACHE': str(work / 'source'),
        'BLURAYSUB_DEMUX_FPS': fps,
    }


def collect_track_files(paths) -> list[TrackFile]:
    rows = [row for path in paths if (row := identify_track_file(path))]
    groups = {row.output for row in rows if row.kind in _KINDS}
    if len(groups) == 1:
        rows = [row if row.output else replace(row, output=next(iter(groups))) for row in rows]
    order = {'video': 0, 'audio': 1, 'subtitles': 2, 'chapters': 3, 'cover': 4}
    return sorted(rows, key=lambda row: (row.output.casefold(), row.number or 100000, order[row.kind],
                                         row.path.suffix.lower() != '.thd', row.path.name.casefold()))


@dataclass(frozen=True)
class TrackFolder:
    root: Path
    tracks: tuple[TrackFile, ...]
    companions: tuple[Path, ...]
    directories: tuple[Path, ...]


def _linked_directory(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or (os.name == 'nt' and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT)


def scan_track_folder(root: Path, interrupted=None) -> TrackFolder:
    """Match chapters and covers locally. Only files outside the track list are copied."""
    def on_error(error):
        raise error

    root = root.absolute()
    if not root.is_dir():
        raise NotADirectoryError(translate_text('Folder does not exist:\n{normalized}').format(normalized=root))
    tracks, companions, directories = [], [], []
    for folder, children, filenames in os.walk(root, onerror=on_error):
        if interrupted and interrupted():
            raise TaskCancelled()
        parent = Path(folder)
        children.sort(key=str.casefold)
        if parent != root:
            directories.append(parent.relative_to(root))
        for name in children:
            if _linked_directory(parent / name):
                raise ValueError(translate_text('Cannot copy a linked path: {path}').format(path=parent / name))
        paths = []
        for name in sorted(filenames, key=str.casefold):
            if interrupted and interrupted():
                raise TaskCancelled()
            path = parent / name
            if path.is_symlink():
                raise ValueError(translate_text('Cannot copy a linked path: {path}').format(path=path))
            paths.append(path)
        rows = collect_track_files(paths)
        groups = {row.output for row in rows if row.kind in _KINDS}
        used = set()
        for row in rows:
            if row.output not in groups:
                continue
            tracks.append(replace(row, stamp=signature(row.path)))
            used.add(row.path)
            if row.metadata:
                used.add(row.metadata)
        companions.extend(path.relative_to(root) for path in paths if path not in used)
    return TrackFolder(root, tuple(tracks), tuple(companions), tuple(directories))


@dataclass(frozen=True)
class MuxRequest:
    outputs: tuple[tuple[Path, tuple[TrackFile, ...]], ...]
    compress_pgs: bool
    combine_dv: bool
    directories: tuple[Path, ...] = ()
    copies: tuple[tuple[Path, Path], ...] = ()


def _layer_pair(rows):
    videos = [r for r in rows if r.kind == 'video']
    if len(videos) == 2 and {r.layer for r in videos} == {'BL', 'EL'}:
        return sorted(videos, key=lambda r: r.layer)
    return None


def plan_mux(rows: list[TrackFile], folder: str, compress_pgs: bool = False, combine_dv: bool = True,
             source: TrackFolder | None = None) -> MuxRequest:
    validate_output_directory(folder)
    if rows:
        require_tool_path('MKV_MERGE_PATH')
    elif not source or not source.companions:
        raise ValueError(translate_text('Task configuration is empty'))
    root = Path(folder).resolve()
    directories = [root] if not root.exists() else []
    copies = []
    output_dirs = {root}
    copy_targets = set()
    if source:
        original = source.root.resolve()
        if not original.is_dir():
            raise NotADirectoryError(translate_text('Folder does not exist:\n{normalized}').format(normalized=original))
        if root.is_relative_to(original):
            raise ValueError(translate_text('Choose an output folder outside the track folder.'))
        # The scan lists parents before children. Do not follow a redirected directory
        # or allow a companion file to take a planned MKV or directory path.
        for relative in source.directories:
            directory = root / relative
            if (directory.parent not in output_dirs or directory == original or '..' in relative.parts
                    or os.path.lexists(directory) and (_linked_directory(directory) or not directory.is_dir())):
                raise ValueError(translate_text('Invalid output folder: {path}').format(path=directory))
            output_dirs.add(directory)
            directories.append(directory)
        for relative in source.companions:
            path, target = source.root / relative, root / relative
            if target.parent not in output_dirs or '..' in relative.parts:
                raise ValueError(translate_text('Invalid output folder: {path}').format(path=target))
            if target in output_dirs or target in copy_targets:
                raise ValueError(translate_text('Duplicate output path: {path}').format(path=target))
            if not path.is_file() or path.is_symlink():
                raise ValueError(translate_text('File does not exist: {path}').format(path=path))
            _require_new_output(target)
            copy_targets.add(target)
            copies.append((path, target))
    groups: dict[Path, list[TrackFile]] = {}
    for n, row in enumerate(rows, 1):
        if not row.path.is_file() or not (stamp := signature(row.path))[0]:
            raise ValueError(translate_text('Missing or empty track file: {path}').format(path=row.path))
        if row.stamp and (row.stamp != stamp or row.path.is_symlink()):
            raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=row.path))
        if row.fps and not re.fullmatch(r'[1-9][0-9]*(?:/[1-9][0-9]*)?', row.fps):
            raise ValueError(translate_text('Invalid track metadata: {path}').format(path=row.path))
        if row.language and not re.fullmatch(r'[a-zA-Z0-9-]+', row.language):
            raise ValueError(translate_text('Invalid track language: {language}').format(language=row.language))
        target = root / (row.relative_output(source.root, n) if source else disc_output_name(row.output, n, mkv_only=True))
        if target.parent not in output_dirs:
            raise ValueError(translate_text('Invalid output folder: {path}').format(path=target.parent))
        if target in output_dirs or target in copy_targets:
            raise ValueError(translate_text('Duplicate output path: {path}').format(path=target))
        group = groups.setdefault(target, [])
        if group and group[0].output != row.output:
            raise ValueError(translate_text('Duplicate output path: {path}').format(path=target))
        group.append(row)
    for target, group in groups.items():
        _require_new_output(target)
        if combine_dv and (pair := _layer_pair(group)):
            require_tool_path('DOVI_TOOL_PATH')
            base, enhancement = pair
            if (base.delay != enhancement.delay or enhancement.name or
                    enhancement.language and enhancement.language != base.language):
                raise ValueError(translate_text('Conflicting Dolby Vision layer settings for {path}.').format(path=target))
        if not any(r.kind in _KINDS for r in group):
            raise ValueError(translate_text('No tracks are selected for output: {path}').format(path=target))
        for kind in ('chapters', 'cover'):
            if sum(r.kind == kind for r in group) > 1:
                raise ValueError(translate_text('Select only one chapter file and one cover for {path}.').format(path=target))
    return MuxRequest(tuple((target, tuple(group)) for target, group in groups.items()), compress_pgs, combine_dv,
                      tuple(directories), tuple(copies))


def track_media(rows: tuple[TrackFile, ...], work: Path, *, combine_dv: bool, progress,
                cancel_event, audio_settings=None, audio_choices=(), mp4_output=False) -> DiscMedia:
    """Resolve one output group. Encode consumes elementary video directly, including a verified EL."""
    encode = audio_settings is not None
    for row in rows:
        if row.stamp and signature(row.path) != row.stamp:
            raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=row.path))
    layer_path = ''
    if combine_dv and (pair := _layer_pair(rows)):
        base, enhancement = pair
        profile, layer = inspect_dolby_vision(str(enhancement.path), str(work / 'layer.rpu'), check_cancel=progress)
        # Resolution alone does not prove a pair. Never discard an unrelated second video.
        if profile == 7:
            rows = tuple(r for r in rows if r is not enhancement)
            if encode:
                layer_path = str(enhancement.path)
            else:
                video = work / 'combined.hevc'
                mux_dolby_vision_layers(str(base.path), str(enhancement.path), convert_to_p81=layer == 'MEL',
                                        destination=str(video))
                rows = tuple(replace(r, path=video) if r is base else r for r in rows)
    tracks = []
    chapters = cover = ''
    choices = iter(audio_choices)
    for row in rows:
        if cancel_event and cancel_event.is_set():
            raise TaskCancelled()
        if row.kind == 'chapters':
            chapters = str(row.path)
        elif row.kind == 'cover':
            cover = str(row.path)
        else:
            codec = {'.sup': 'pgs', '.thd+ac3': 'truehd'}.get(row.path.suffix.lower(), 'external')
            piece = Piece(str(row.path), 0, 0, row.delay * 90)
            track = Track(row.kind, codec, row.language, (piece,), name=row.name, forced=row.forced,
                          default=row.default, fps=row.fps, layer_path=layer_path if row.kind == 'video' else '')
            if encode and row.kind == 'audio':
                target = next(choices)
                if target or audio_settings.cleanup_enabled or mp4_output:
                    track = _audio_input(track, target, cancel_event)
            tracks.append(track)
    rates = [t.fps for t in tracks if t.kind == 'video']
    fps = rates[0] if len(rates) == 1 else ''
    media = DiscMedia(tuple(tracks), 0, cover=cover, fps=fps, enhancement=layer_path,
                      work_folder=str(work), chapter_file=chapters)
    if encode:
        media = prepare_audio(media, work, audio_settings, clean=True, mp4_output=mp4_output,
                              cancel_event=cancel_event, progress=progress)
    return media


def _audio_input(track: Track, target: str, cancel_event) -> Track:
    piece = track.pieces[0]
    result = run_command([
        require_tool_path('FFPROBE_PATH'), '-v', 'error', '-select_streams', 'a:0',
        '-show_entries', 'stream=codec_name,profile,channels,bits_per_raw_sample,bits_per_sample',
        '-of', 'json', piece.path,
    ], capture_output=True, cancel_event=cancel_event)
    streams = json.loads(result.stdout).get('streams') if not result.returncode else None
    if not streams:
        raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=piece.path))
    stream = streams[0]
    codec = stream['codec_name']
    if codec == 'flac' and target == 'flac':
        target = ''
    if codec.startswith('pcm_'):
        codec = 'pcm'
    return replace(track, target=target, codec=codec, profile=stream.get('profile') or '',
                   channels=stream.get('channels', 0),
                   bits=int(stream.get('bits_per_raw_sample') or stream.get('bits_per_sample') or 0))


def mux_track_files(request: MuxRequest, progress, cancel_event) -> None:
    count = len(request.outputs)
    for directory in request.directories:
        if cancel_event and cancel_event.is_set():
            raise TaskCancelled()
        directory.mkdir(exist_ok=True)
    mux_end = (900 if request.copies else 1000) if count else 0
    for i, (target, rows) in enumerate(request.outputs):
        progress(i * mux_end // count, translate_text('Muxing {path}').format(path=target))
        with tempfile.TemporaryDirectory(dir=target.parent, prefix='.mux-') as work:
            media = track_media(rows, Path(work), combine_dv=request.combine_dv,
                                progress=progress, cancel_event=cancel_event)
            mux_disc(media, str(target), Path(work), compress_pgs=request.compress_pgs,
                     cancel_event=cancel_event,
                     mux_progress=lambda value: progress((i * 1000 + value) * mux_end // (1000 * count)))
    for i, (source, target) in enumerate(request.copies):
        if cancel_event and cancel_event.is_set():
            raise TaskCancelled()
        progress(mux_end + (1000 - mux_end) * i // len(request.copies),
                 translate_text('Copying {path}').format(path=source))
        copy_path_atomically(str(source), str(target), cancel_event=cancel_event)
    progress(1000, 'Done')
