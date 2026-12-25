"""Read-only Matroska inventory and edits captured for the new output container."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from src.core.episode_files import natural_key
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command
from src.runtime import TaskCancelled


@dataclass(frozen=True)
class Attachment:
    id: int
    filename: str
    mime_type: str
    uid: str
    file_size: int
    description: str = ''
    replacement: str = ''


@dataclass(frozen=True)
class ContainerEdits:
    chapters: str | None = None
    attachments: tuple[Attachment, ...] | None = None
    original_count: int = 0

    def validate(self):
        if self.attachments is None:
            return
        require_tool_path('MKV_PROP_EDIT_PATH')
        uids = set()
        for entry in self.attachments:
            if entry.replacement and not os.path.isfile(entry.replacement):
                raise FileNotFoundError(translate_text('File does not exist: {path}').format(path=entry.replacement))
            if entry.uid:
                if not entry.uid.isdecimal() or not 0 < int(entry.uid) < 2**64 or int(entry.uid) in uids:
                    raise ValueError(translate_text('Invalid or duplicate attachment UID: {uid}').format(uid=entry.uid))
                uids.add(int(entry.uid))

    def apply_attachments(self, temporary_output: str):
        """Only edit the private mux result. Descending IDs survive deletions."""
        if self.attachments is None:
            return
        self.validate()
        retained = {e.id: e for e in self.attachments if e.id}
        args = [require_tool_path('MKV_PROP_EDIT_PATH'), temporary_output]
        for index in range(self.original_count, 0, -1):
            if index not in retained:
                args.extend(['--delete-attachment', str(index)])
        for entry in self.attachments:
            for key, value in (('name', entry.filename), ('mime-type', entry.mime_type), ('uid', entry.uid)):
                if value:
                    args += ['--attachment-' + key, value]
            if not entry.id:
                args += ['--add-attachment', entry.replacement]
            elif entry.replacement:
                args += ['--replace-attachment', f'{entry.id}:{entry.replacement}']
            else:
                args += ['--update-attachment', str(entry.id)]
        if len(args) > 2 and run_command(args).returncode not in (0, 1):
            raise RuntimeError(translate_text('Attachment update failed, please check'))
        actual = identify(temporary_output).get('attachments', [])
        if len(actual) != len(self.attachments) or any(
                (expected.filename and row.get('file_name') != expected.filename)
                or (expected.uid and str(row.get('properties', {}).get('uid')) != expected.uid)
                or (expected.mime_type and row.get('content_type') != expected.mime_type)
                or row.get('size') != expected.file_size for expected, row in zip(self.attachments, actual)):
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


def inspect_input(path, cancel_event=None):
    stamp = signature(path)
    info = identify(path, cancel_event)
    tracks = info.get('tracks', [])
    videos = any(t['type'] == 'video' for t in tracks)
    if ((path.suffix.lower() == '.mka' and (videos or not any(t['type'] == 'audio' for t in tracks)))
            or not any(t['type'] in ('video', 'audio', 'subtitles') for t in tracks)):
        raise ValueError(translate_text('Invalid MKV or MKA track layout: {path}').format(path=path))
    duration = info.get('container', {}).get('properties', {}).get('duration', 0) / 1e9
    if duration <= 0:
        raise ValueError(translate_text('Cannot determine duration: {path}').format(path=path))
    result = run_command([require_tool_path('FFPROBE_PATH'), '-v', 'error', '-show_streams', '-of', 'json', str(path)],
                         capture_output=True, text=True, encoding='utf-8', errors='replace', cancel_event=cancel_event)
    if result.returncode:
        raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=path))
    probes = json.loads(result.stdout)['streams']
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
        streams.append(dict(details, index=str(track['id']), track_id=track['id'], track_number=props.get('number'),
                            track_type=track['type'], codec_id=props.get('codec_id'), language=props.get('language', 'und'),
                            bcp47=props.get('language_ietf', ''), track_name=props.get('track_name', ''),
                            track_uid=props.get('uid'), _detail_streams=[details]))
    _link_enhancement_layers(streams)
    attachments = tuple(Attachment(t['id'], t['file_name'], t['content_type'], str(t['properties'].get('uid', '')),
                                   t['size'], t.get('description', '')) for t in info.get('attachments', []))
    return MatroskaInput(str(path), stamp, duration, tuple(streams), attachments, bool(info.get('chapters')))


def scan_matroska(root, cancel_event):
    def fail(error):
        raise error

    for directory, children, names in os.walk(root, onerror=fail):
        for name in children:
            child = Path(directory) / name
            if child.is_symlink() or child.resolve().parent != Path(directory).resolve():
                raise ValueError(translate_text('Cannot copy a linked path: {path}').format(path=child))
        children.sort(key=natural_key)
        for name in sorted(names, key=natural_key):
            if cancel_event.is_set():
                raise TaskCancelled()
            path = Path(directory) / name
            if path.is_symlink():
                raise ValueError(translate_text('Cannot copy a linked path: {path}').format(path=path))
            if path.suffix.lower() in ('.mkv', '.mka'):
                try:
                    yield inspect_input(path, cancel_event)
                except (KeyError, TypeError, json.JSONDecodeError) as error:
                    raise ValueError(translate_text('Could not identify media tracks: {path}').format(path=path)) from error
