"""Read-only Remux inventory and edits captured for the new output container."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from src.core import get_mkvtoolnix_ui_language
from src.core.episode_files import natural_key
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import mkv_codec_id_is_dts_family, run_command
from src.runtime import TaskCancelled
from src.runtime.matroska_chapters import chapter_tree, mp4_chapters, read_chapters, validate_chapters
from src.runtime.ordered_chapters import EditionInput, edition_input, edition_titles


@dataclass(frozen=True)
class Attachment:
    id: int
    filename: str
    mime_type: str
    uid: str
    file_size: int
    description: str = ''
    replacement: str = ''
    replacement_stamp: tuple[int, int] | None = None
    replacement_digest: bytes = b''

    @classmethod
    def from_file(cls, path, cancel, original=None):
        source = Path(path)
        stamp = signature(source)
        checksum = _file_digest(source, cancel)
        if stamp != signature(source):
            raise ValueError(translate_text('Attachment file changed: {path}').format(path=path))
        mime = mimetypes.guess_type(source.name)[0] or 'application/octet-stream'
        return cls(original.id if original else 0, source.name, mime, original.uid if original else '',
                   stamp[0], original.description if original else '', str(source), stamp, checksum)

    def validate_file(self):
        if not self.replacement:
            return
        if not os.path.isfile(self.replacement):
            raise FileNotFoundError(translate_text('File does not exist: {path}').format(path=self.replacement))
        stamp = signature(self.replacement)
        if stamp[0] != self.file_size or (self.replacement_stamp and stamp != self.replacement_stamp):
            raise ValueError(translate_text('Attachment file changed: {path}').format(path=self.replacement))


def _file_digest(path, cancel=None):
    checksum = hashlib.sha256()
    with open(path, 'rb') as stream:
        while block := stream.read(1024 * 1024):
            if cancel and cancel.is_set():
                raise TaskCancelled()
            checksum.update(block)
    return checksum.digest()


_MKV_EXTENSIONS = {
    'A_AAC': '.aac', 'A_AC3': '.ac3', 'A_ALAC': '.caf', 'A_DTS': '.dts', 'A_EAC3': '.ac3', 'A_FLAC': '.flac',
    'A_MLP': '.thd', 'A_MPEG/L2': '.mp2', 'A_MPEG/L3': '.mp3', 'A_OPUS': '.opus', 'A_PCM/INT/BIG': '.wav',
    'A_PCM/INT/LIT': '.wav', 'A_TRUEHD': '.thd', 'A_TTA1': '.tta', 'A_VORBIS': '.ogg', 'A_WAVPACK4': '.wv',
    'S_ASS': '.ass', 'S_HDMV/PGS': '.sup', 'S_HDMV/TEXTST': '.textst', 'S_SSA': '.ass', 'S_TEXT/ASCII': '.srt',
    'S_TEXT/ASS': '.ass', 'S_TEXT/SSA': '.ass', 'S_TEXT/USF': '.usf', 'S_TEXT/UTF8': '.srt',
    'S_TEXT/WEBVTT': '.vtt', 'S_VOBSUB': '.sub', 'V_MPEG1': '.mpg', 'V_MPEG2': '.mpg', 'V_MPEG4/ISO/AVC': '.h264',
    'V_MPEG4/ISO/HEVC': '.h265', 'V_MS/VFW/FOURCC': '.avi', 'V_REAL': '.rm', 'V_THEORA': '.ogg', 'V_VP8': '.ivf',
    'V_VP9': '.ivf',
}
_MP4_EXTENSIONS = {
    'h264': '.h264', 'hevc': '.h265', 'av1': '.ivf', 'vp9': '.ivf', 'mpeg4': '.m4v', 'mpeg2video': '.m2v',
    'aac': '.aac', 'ac3': '.ac3', 'eac3': '.eac3', 'alac': '.m4a', 'dts': '.dts', 'flac': '.flac',
    'mp3': '.mp3', 'opus': '.opus', 'truehd': '.thd', 'mov_text': '.srt', 'webvtt': '.vtt',
}


def extract_track(source, stream, cancel):
    """Export one physical track. MP4 chapter and cover streams can shift FFmpeg's absolute stream index."""
    track_id = int(stream['track_id'])
    mp4 = Path(source).suffix.lower() == '.mp4'
    if mp4:
        codec = stream['codec_name']
        index = stream['_detail_streams'][0]['index']
        extension = '.wav' if codec.startswith('pcm_') else _MP4_EXTENSIONS.get(codec, '.mp4')
        args = [require_tool_path('FFMPEG_PATH'), '-nostdin', '-v', 'error', '-n', '-i', str(source),
                '-map', f'0:{index}', '-map_chapters', '-1', '-map_metadata', '-1',
                '-c', 'srt' if codec == 'mov_text' else 'copy']
        if codec in ('h264', 'hevc'):
            args.extend(['-bsf:v', codec + '_mp4toannexb'])
    else:
        codec = stream.get('codec_id') or ''
        key = 'A_DTS' if mkv_codec_id_is_dts_family(codec) else (
            'A_AAC' if codec.startswith('A_AAC') else ('V_REAL' if codec.startswith('V_REAL/') else codec))
        extension = _MKV_EXTENSIONS.get(key, '.bin')
        args = [require_tool_path('MKV_EXTRACT_PATH'), '--ui-language', get_mkvtoolnix_ui_language(), source, 'tracks']
    folder = mkdtemp(prefix='BluraySubtitle_extract_')
    target = Path(folder) / f'track{track_id}{extension}'
    success = False
    try:
        args.append(str(target) if mp4 else f'{track_id}:{target}')
        result = run_command(args, capture_output=True, text=True, encoding='utf-8', errors='replace', cancel_event=cancel)
        if cancel.is_set():
            raise TaskCancelled()
        if result.returncode not in ((0,) if mp4 else (0, 1)) or not target.is_file() or not target.stat().st_size:
            raise RuntimeError(result.stderr or result.stdout or translate_text('Track extraction failed'))
        success = True
        return folder
    finally:
        if not success:
            shutil.rmtree(folder, ignore_errors=True)


def export_attachment(source, entry, destination: Path, cancel):
    """Export original and staged attachments to a new file without opening the payload."""
    entry.validate_file()
    with TemporaryDirectory(dir=destination.parent) as tmp:
        path = Path(tmp) / 'attachment'
        if entry.replacement:
            path = Path(entry.replacement)
        else:
            mp4 = Path(source).suffix.lower() == '.mp4'
            if mp4:
                command = [require_tool_path('FFMPEG_PATH'), '-nostdin', '-v', 'error', '-i', str(source),
                           '-map', f'0:v:disp:attached_pic:{entry.id - 1}', '-frames:v', '1',
                           '-c', 'copy', '-f', 'image2', '-update', '1', str(path)]
            else:
                command = [require_tool_path('MKV_EXTRACT_PATH'), source, 'attachments', f'{entry.id}:{path}']
            result = run_command(command, capture_output=True, text=True, encoding='utf-8',
                                 errors='replace', cancel_event=cancel)
            if result.returncode not in ((0,) if mp4 else (0, 1)) or not path.is_file() or not path.stat().st_size:
                raise RuntimeError(result.stderr or result.stdout or translate_text('Attachment extraction failed'))
        with path.open('rb') as stream, destination.open('xb') as out:
            try:
                while block := stream.read(1024 * 1024):
                    if cancel is not None and cancel.is_set():
                        raise TaskCancelled()
                    out.write(block)
                out.flush()
            except (OSError, TaskCancelled):
                out.close()
                destination.unlink(missing_ok=True)
                raise


@dataclass(frozen=True)
class ContainerEdits:
    chapters: str | None = None
    attachments: tuple[Attachment, ...] | None = None
    original_count: int = 0
    # Absence retains the source name. An explicit empty name clears it.
    track_names: tuple[tuple[str, str], ...] = ()
    # A/V delays relative to the main video, or whole-track shifts for subtitles.
    # An omitted track keeps its timing. Zero explicitly aligns a track to the video.
    track_delays_ms: tuple[tuple[str, int], ...] = ()
    reference_video_id: int | None = None

    def validate(self):
        if any(ord(c) < 32 for _, name in self.track_names for c in name):
            raise ValueError(translate_text('Track names cannot contain control characters.'))
        if self.chapters:
            validate_chapters(chapter_tree(self.chapters))
        if self.attachments is None:
            return
        require_tool_path('MKV_PROP_EDIT_PATH')
        if any(entry.replacement_digest for entry in self.attachments):
            require_tool_path('MKV_EXTRACT_PATH')
        uids = set()
        for entry in self.attachments:
            entry.validate_file()
            if (not entry.filename.strip() or not all(entry.mime_type.partition('/'))
                    or any(c.isspace() for c in entry.mime_type)
                    or any(ord(c) < 32 for value in (entry.filename, entry.description) for c in value)):
                raise ValueError(translate_text('Invalid attachment name, MIME type or description: {name}').format(
                    name=entry.filename))
            if entry.uid:
                if (not entry.uid.isascii() or not entry.uid.isdecimal() or len(entry.uid.lstrip('0')) > 20
                        or not 0 < int(entry.uid) < 2**64 or int(entry.uid) in uids):
                    raise ValueError(translate_text('Invalid or duplicate attachment UID: {uid}').format(uid=entry.uid))
                uids.add(int(entry.uid))

    def apply_attachments(self, temporary_output: str):
        """Only edit the private mux result. Descending IDs survive deletions."""
        if self.attachments is None:
            return
        retained = {e.id for e in self.attachments if e.id}
        args = [require_tool_path('MKV_PROP_EDIT_PATH'), temporary_output]
        for index in range(self.original_count, 0, -1):
            if index not in retained:
                args.extend(['--delete-attachment', str(index)])
        for entry in self.attachments:
            entry.validate_file()
            args += ['--attachment-name', entry.filename, '--attachment-mime-type', entry.mime_type,
                     '--attachment-description', entry.description]
            if entry.uid:
                args += ['--attachment-uid', str(int(entry.uid))]
            if not entry.id:
                args += ['--add-attachment', entry.replacement]
            elif entry.replacement:
                args += ['--replace-attachment', f'{entry.id}:{entry.replacement}']
            else:
                args += ['--update-attachment', str(entry.id)]
        if len(args) > 2 and run_command(args).returncode not in (0, 1):
            raise RuntimeError(translate_text('Attachment update failed, please check'))

    def verify_attachments(self, temporary_output: str, actual: list):
        if self.attachments is None:
            return
        if len(actual) != len(self.attachments) or any(
                (expected.filename and row.get('file_name') != expected.filename)
                or (expected.uid and str(row.get('properties', {}).get('uid')) != str(int(expected.uid)))
                or row.get('description', '') != expected.description
                or (expected.mime_type and row.get('content_type') != expected.mime_type)
                or row.get('size') != expected.file_size for expected, row in zip(self.attachments, actual)):
            raise RuntimeError(translate_text('Attachment update failed, please check'))
        changed = [(row['id'], entry) for row, entry in zip(actual, self.attachments) if entry.replacement_digest]
        if changed:
            with TemporaryDirectory(dir=Path(temporary_output).parent) as tmp:
                args = [require_tool_path('MKV_EXTRACT_PATH'), temporary_output, 'attachments']
                args.extend(f'{index}:{Path(tmp) / str(index)}' for index, _ in changed)
                result = run_command(args)
                if result.returncode not in (0, 1) or any(
                        _file_digest(Path(tmp) / str(index)) != entry.replacement_digest for index, entry in changed):
                    raise RuntimeError(translate_text('Attachment update failed, please check'))


def identify(path, cancel_event=None):
    result = run_command([require_tool_path('MKV_MERGE_PATH'), '-J', str(path)], capture_output=True,
                         text=True, encoding='utf-8', errors='replace', cancel_event=cancel_event)
    if result.returncode not in (0, 1):
        raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=path))
    return json.loads(result.stdout)


@dataclass(frozen=True)
class MatroskaInput:
    path: str
    signature: tuple[int, int]
    duration: float
    streams: tuple[dict, ...]
    attachments: tuple[Attachment, ...]
    has_chapters: bool
    has_mvc: bool
    segment_uid: str = ''
    presentation: EditionInput | None = None
    chapter_document: str = ''


def is_mvc_video(properties: dict) -> bool:
    return properties.get('codec_id') == 'V_MPEG4/ISO/AVC' and properties.get('stereo_mode') in (13, 14)


def signature(path):
    stat = os.stat(path)
    return stat.st_size, stat.st_mtime_ns


def _link_enhancement_layers(streams):
    """Link an explicitly identified HEVC EL to its preceding, unpaired base video."""
    base = None
    for stream in streams:
        if stream['codec_type'] != 'video':
            continue
        if stream.get('codec_name') != 'hevc':
            base = None
            continue
        config = next((side for side in stream.get('side_data_list', ()) if 'el_present_flag' in side), {})
        # mkvmerge can mark both flags on a standalone Profile 7 EL. A separate EL
        # carries the RPU and typically has half the untagged base video's dimensions.
        named = re.fullmatch(r'(?:(?:Dolby[ ._-]*Vision|DoVi|DV)[ ._-]*)?(?:EL|Enhancement[ ._-]*Layer)',
                             str(stream.get('track_name') or '').strip(), re.I)
        separate = bool(config.get('el_present_flag') and config.get('bl_present_flag') == 0)
        if base is not None:
            separate = separate or bool(named or (
                config.get('dv_profile') == 7 and config.get('el_present_flag') and config.get('rpu_present_flag')
                and not any('dv_profile' in item for item in base.get('side_data_list', ()))
                and all(stream.get(key) and base.get(key) == 2 * stream[key] for key in ('width', 'height'))
            ))
        if separate:
            stream['enhancement_for'] = base['index'] if base is not None else None
            base = None
        else:
            base = stream


def first_packet_ns(path, stream, cancel_event=None):
    # mkvmerge's short probe can miss a late first cue. FFprobe stream.start_time
    # may then be the container start, so read one packet only when needed.
    result = run_command([
        require_tool_path('FFPROBE_PATH'), '-v', 'error', '-select_streams', str(stream),
        '-read_intervals', '%+#1', '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', str(path),
    ], capture_output=True, text=True, encoding='utf-8', errors='replace', cancel_event=cancel_event, timeout=30)
    if not result.returncode and result.stdout.strip():
        try:
            return int(Decimal(result.stdout.splitlines()[0].split(',')[0]) * 1_000_000_000)
        except (InvalidOperation, ValueError, OverflowError):
            pass
    return None


def inspect_input(path, cancel_event=None):
    stamp = signature(path)
    info = identify(path, cancel_event)
    tracks = info.get('tracks', [])
    videos = any(t['type'] == 'video' for t in tracks)
    if ((path.suffix.lower() == '.mka' and (videos or not any(t['type'] == 'audio' for t in tracks)))
            or not any(t['type'] in ('video', 'audio', 'subtitles') for t in tracks)):
        raise ValueError(translate_text('Invalid MKV or MKA track layout: {path}').format(path=path))
    duration = info.get('container', {}).get('properties', {}).get('duration', 0) / 1e9
    mp4 = path.suffix.lower() == '.mp4'
    result = run_command([require_tool_path('FFPROBE_PATH'), '-v', 'error', '-show_streams',
                          *(['-show_format', '-show_chapters'] if mp4 else []), '-of', 'json', str(path)],
                         capture_output=True, text=True, encoding='utf-8', errors='replace', cancel_event=cancel_event)
    if result.returncode:
        raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=path))
    document = json.loads(result.stdout)
    if mp4:
        duration = float(document.get('format', {}).get('duration', 0))
    if duration <= 0:
        raise ValueError(translate_text('Cannot determine duration: {path}').format(path=path))
    probes = document['streams']
    streams = []
    # FFprobe counts attachments and cover images. Keep mkvmerge IDs from selection to final mux.
    for track in tracks:
        kind = 'subtitle' if track['type'] == 'subtitles' else track['type']
        details = next((p for p in probes if p.get('codec_type') == kind
                        and not p.get('disposition', {}).get('attached_pic')), None)
        if details is None:
            raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=path))
        probes.remove(details)
        props = track['properties']
        name = props.get('track_name', '')
        if mp4:
            handler = details.get('tags', {}).get('handler_name', '')
            if handler not in ('VideoHandler', 'SoundHandler', 'SubtitleHandler'):
                name = handler
        start = props.get('minimum_timestamp')
        if mp4 and details.get('start_time') is not None:
            start = round(float(details['start_time']) * 1_000_000_000)
        if start is None and kind in ('audio', 'video'):
            start = first_packet_ns(path, details['index'], cancel_event)
        streams.append(dict(details, index=str(track['id']), track_id=track['id'], track_number=props.get('number'),
                            track_type=track['type'], codec_id=props.get('codec_id'), language=props.get('language', 'und'),
                            bcp47=props.get('language_ietf', ''), track_name=name,
                            track_uid=props.get('uid'), minimum_timestamp=start,
                            _detail_streams=[details]))
    if mp4 and any(s['codec_type'] in ('audio', 'video', 'subtitle') and not s['disposition'].get('attached_pic')
                   for s in probes):
        raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=path))
    _link_enhancement_layers(streams)
    # MP4 attachment IDs start at zero and the reported UID changes on each probe.
    attachments = tuple(Attachment(i if mp4 else t['id'], t['file_name'], t['content_type'],
                                   '' if mp4 else str(t['properties'].get('uid', '')),
                                   t['size'], t.get('description', ''))
                        for i, t in enumerate(info.get('attachments', []), 1))
    has_mvc = any(track['type'] == 'video' and is_mvc_video(track['properties']) for track in tracks)
    chapters = document.get('chapters') if mp4 else info.get('chapters')
    return MatroskaInput(str(path), stamp, duration, tuple(streams), attachments, bool(chapters), has_mvc,
                         info.get('container', {}).get('properties', {}).get('segment_uid', ''),
                         chapter_document=mp4_chapters(chapters) if mp4 and chapters else '')


def prepare_mp4_input(source, work: Path, cancel_event) -> str:
    """Give the existing timestamp, DV and audio tools a private, indexed Matroska input."""
    original = inspect_input(Path(source), cancel_event)
    target = work / 'source.mkv'
    # MKVToolNix identifies TrueHD in QuickTime but writes it as A_QUICKTIME.
    # FFmpeg preserves the native audio codec, edit-list offsets and chapter starts.
    args = [require_tool_path('FFMPEG_PATH'), '-nostdin', '-v', 'error', '-n', '-copyts', '-i', str(source),
            '-c', 'copy', '-avoid_negative_ts', 'disabled', '-map_chapters', '0']
    for index, track in enumerate(original.streams):
        args += ['-map', f"0:{track['_detail_streams'][0]['index']}"]
        if track['track_name']:
            args += [f'-metadata:s:{index}', 'title=' + track['track_name']]
        if track['codec_name'] == 'mov_text':
            args += [f'-c:{index}', 'srt']
    for entry in original.attachments:
        image = work / f'cover-{entry.id}'
        export_attachment(source, entry, image, cancel_event)
        args += ['-attach', str(image), f'-metadata:s:t:{entry.id - 1}', 'mimetype=' + entry.mime_type,
                 f'-metadata:s:t:{entry.id - 1}', 'filename=' + entry.filename]
    result = run_command([*args, str(target)], cancel_event=cancel_event, log_template='Mux command: {command}')
    if result.returncode or not target.is_file():
        raise RuntimeError(translate_text('Could not identify media tracks: {path}').format(path=source))
    staged = inspect_input(target, cancel_event)
    if (len(staged.streams) != len(original.streams) or staged.has_chapters != original.has_chapters
            or len(staged.attachments) != len(original.attachments)
            or any((a['index'], a['codec_type'], 'subrip' if a['codec_name'] == 'mov_text' else a['codec_name'])
                   != (b['index'], b['codec_type'], b['codec_name'])
                   for a, b in zip(original.streams, staged.streams))):
        raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=source))
    return str(target)


def scan_matroska(root, cancel_event):
    def fail(error):
        raise error

    for directory, children, names in os.walk(root, onerror=fail):
        for name in children:
            child = Path(directory) / name
            if child.is_symlink() or child.resolve().parent != Path(directory).resolve():
                raise ValueError(translate_text('Cannot copy a linked path: {path}').format(path=child))
        children.sort(key=natural_key)
        files, documents = {}, {}
        for name in sorted(names, key=natural_key):
            if cancel_event.is_set():
                raise TaskCancelled()
            path = Path(directory) / name
            if path.is_symlink():
                raise ValueError(translate_text('Cannot copy a linked path: {path}').format(path=path))
            if path.suffix.lower() in ('.mkv', '.mp4', '.mka'):
                try:
                    file = inspect_input(path, cancel_event)
                    files[file.path] = file
                    if file.has_chapters and path.suffix.lower() == '.mkv':
                        xml = read_chapters(path, cancel_event)
                        files[file.path] = replace(file, chapter_document=xml)
                        documents[file.path] = chapter_tree(xml)
                except (KeyError, TypeError, json.JSONDecodeError) as error:
                    raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=path)) from error
        linked = set()
        for filename, root_doc in documents.items():
            presentation = edition_input(filename, documents, files, edition_titles(filename, root_doc, cancel_event))
            if presentation:
                files[filename] = replace(files[filename], presentation=presentation)
                linked.update(name for name, _ in presentation.files if name != filename)
        for file in files.values():
            if file.path not in linked or file.presentation:
                yield file
