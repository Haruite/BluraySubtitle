"""Target module for track/chapter/attachment editing methods."""
import mimetypes
import os
import shutil
import tempfile
import traceback
from functools import partial
from dataclasses import replace
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QPlainTextEdit, QWidget, QHBoxLayout, QPushButton, \
    QLabel, QTableWidget, QLineEdit, QTableWidgetItem, QToolButton, QHeaderView, QComboBox

from src.bdmv.chapter import Chapter
from src.bdmv.auto_selection import select_tracks
from src.bdmv.mpls import tracks_for_windows
from src.bdmv.structures import STNTable
from src.bdmv.track_names import playlist_key, slot_id
from src.core import disc_files
from src.core import get_mkvtoolnix_ui_language, ENCODE_SP_LABELS
from src.core.tool_paths import tool_path
from src.exports.utils import run_command, mkv_codec_id_is_dts_family, print_terminal_line
from src.runtime.audio_conversion import is_lossless_audio_codec
from src.runtime.matroska_input import Attachment, ContainerEdits
from src.runtime.gui_runtime_classes.custom_box import PathEdit
from src.runtime.gui_runtime_classes.custom_table_widget import SelectionTableWidget, StyledComboBox
from src.runtime.gui_runtime_classes.disc_table_widget import audio_role_detail
from src.runtime.gui_runtime_classes.track_details import TrackDetails, main_ranges
from src.runtime.gui_runtime_classes.file_dialog import choose_path
from src.runtime.gui_runtime_classes.widget_animations import AnimatedDialog, AnimatedMessageBox, MediaDetailsDialog
from src.runtime.services import BluraySubtitle
from src.runtime.sp import SpEntry, media_track_key
from .gui_base import BluraySubtitleGuiBase


_MKV_CODEC_INFO: dict[str, tuple[str, str]] = {
    'A_AAC': ('aac', '.aac'),
    'A_AC3': ('ac3', '.ac3'),
    'A_ALAC': ('', '.caf'),
    'A_DTS': ('dts', '.dts'),
    'A_EAC3': ('eac3', '.ac3'),
    'A_FLAC': ('flac', '.flac'),
    'A_MLP': ('truehd', '.thd'),
    'A_MPEG/L2': ('mp2', '.mp2'),
    'A_MPEG/L3': ('mp3', '.mp3'),
    'A_OPUS': ('', '.opus'),
    'A_PCM/INT/BIG': ('lpcm', '.wav'),
    'A_PCM/INT/LIT': ('lpcm', '.wav'),
    'A_TRUEHD': ('truehd', '.thd'),
    'A_TTA1': ('', '.tta'),
    'A_VORBIS': ('', '.ogg'),
    'A_WAVPACK4': ('', '.wv'),
    'S_ASS': ('', '.ass'),
    'S_HDMV/PGS': ('', '.sup'),
    'S_HDMV/TEXTST': ('', '.textst'),
    'S_SSA': ('', '.ass'),
    'S_TEXT/ASCII': ('', '.srt'),
    'S_TEXT/ASS': ('', '.ass'),
    'S_TEXT/SSA': ('', '.ass'),
    'S_TEXT/USF': ('', '.usf'),
    'S_TEXT/UTF8': ('', '.srt'),
    'S_TEXT/WEBVTT': ('', '.vtt'),
    'S_VOBSUB': ('', '.sub'),
    'V_MPEG1': ('', '.mpg'),
    'V_MPEG2': ('', '.mpg'),
    'V_MPEG4/ISO/AVC': ('', '.h264'),
    'V_MPEG4/ISO/HEVC': ('', '.h265'),
    'V_MS/VFW/FOURCC': ('', '.avi'),
    'V_REAL': ('', '.rm'),
    'V_THEORA': ('', '.ogg'),
    'V_VP8': ('', '.ivf'),
    'V_VP9': ('', '.ivf'),
}


_MPLS_TRACK_LABELS = {
    'PrimaryVideoStreamEntries': 'Main video #{number}',
    'PrimaryAudioStreamEntries': 'Main audio #{number}',
    'PrimaryPGStreamEntries': 'Subtitle #{number}',
    'PrimaryIGStreamEntries': 'Interactive graphics #{number}',
    'SecondaryAudioStreamEntries': 'Secondary audio #{number}',
    'SecondaryVideoStreamEntries': 'Secondary video #{number}',
    'SecondaryPGStreamEntries': 'Secondary subtitle #{number}',
    'DVStreamEntries': 'Dolby Vision video #{number}',
}


def _mpls_logical_track_presentation(stream: dict[str, object], translate, *, read_only=False, audio_role=None) -> dict[str, str]:
    """Build the MPLS-only labels shown by Edit Tracks without changing track identity."""
    bucket = str(stream.get('_mpls_bucket') or '')
    try:
        number = int(stream.get('_mpls_slot_index') or 0) + 1
    except (TypeError, ValueError):
        number = 1
    track_template = _MPLS_TRACK_LABELS.get(bucket, 'Track #{number}')
    track_label = translate(track_template).format(number=number)
    source_path = str(stream.get('_mpls_source_path') or '').strip()
    if source_path:
        track_label = f'{os.path.basename(source_path)} / {track_label}'

    occurrences = tuple(stream.get('_mpls_occurrences') or ())
    pid_sequence: list[int] = []
    distinct_pids: list[int] = []
    language_sequence: list[str] = []
    for occurrence in occurrences:
        if not isinstance(occurrence, dict):
            continue
        try:
            pid = int(occurrence.get('pid'))
        except (TypeError, ValueError):
            pid = None
        if pid is not None:
            if not pid_sequence or pid_sequence[-1] != pid:
                pid_sequence.append(pid)
            if pid not in distinct_pids:
                distinct_pids.append(pid)
        language = str(occurrence.get('language') or 'und').strip() or 'und'
        if not language_sequence or language_sequence[-1] != language:
            language_sequence.append(language)

    if not distinct_pids:
        try:
            distinct_pids.append(int(stream.get('pid')))
        except (TypeError, ValueError):
            pass
    def pid_text(pid):
        return f"0x{pid:04X}" if read_only and isinstance(pid, int) else str(pid)

    pid_label = ' / '.join(pid_text(pid) for pid in distinct_pids)

    status_parts: list[str] = []
    if occurrences and any(occurrence is None for occurrence in occurrences):
        status_parts.append(translate('Missing in some clips'))
    if len(pid_sequence) > 1:
        status_parts.append(translate('PID changes'))
    if len(language_sequence) > 1:
        status_parts.append(
            translate('Language changes: {languages}').format(
                languages=' → '.join(language_sequence),
            )
        )
    unsupported_reason = str(stream.get('_mpls_unsupported_reason') or '').strip()
    if unsupported_reason and not read_only:
        status_parts.append(translate('Unsupported in Matroska') if stream.get('codec_name') == 'igs'
                            else translate('Unsupported by tsMuxer'))
    elif stream.get('_mpls_append_compatible') is False and not unsupported_reason:
        status_parts.append(translate('Incompatible parameters'))
    status_label = translate('; ').join(status_parts) if status_parts else translate('Complete')

    detail_lines: list[str] = []
    if audio_role:
        track_label += ' · ' + translate(audio_role.label)
        detail_lines.append(audio_role_detail(audio_role, Path(source_path).stem, translate))
    if occurrences:
        run_start = 0
        run_value: object = object()

        def occurrence_value(occurrence: object) -> object:
            if not isinstance(occurrence, dict):
                return None
            try:
                pid_value = int(occurrence.get('pid'))
            except (TypeError, ValueError):
                pid_value = str(occurrence.get('pid') or '')
            language_value = str(occurrence.get('language') or 'und').strip() or 'und'
            return pid_value, language_value

        def append_run(start: int, end: int, value: object) -> None:
            item_range = str(start + 1) if start == end else f'{start + 1}–{end + 1}'
            if value is None:
                detail_lines.append(
                    translate('PlayItem {items}: missing').format(items=item_range)
                )
                return
            pid_value, language_value = value
            detail_lines.append(
                translate('PlayItem {items}: PID {pid}, language {language}').format(
                    items=item_range,
                    pid=pid_text(pid_value),
                    language=language_value,
                )
            )

        for occurrence_index, occurrence in enumerate(occurrences):
            value = occurrence_value(occurrence)
            if occurrence_index == 0:
                run_value = value
                continue
            if value == run_value:
                continue
            append_run(run_start, occurrence_index - 1, run_value)
            run_start = occurrence_index
            run_value = value
        append_run(run_start, len(occurrences) - 1, run_value)

    incompatible_fields = ', '.join(map(
        str, stream.get('_mpls_incompatible_fields') or ()
    ))
    if not read_only and stream.get('_mpls_append_compatible') is False:
        if unsupported_reason:
            detail_lines.extend(['', translate(unsupported_reason)])
        else:
            detail_lines.extend([
                '',
                translate(
                    'This logical track cannot be selected because its MPLS parameters '
                    'change between playlist clips: {fields}'
                ).format(fields=incompatible_fields or translate('unknown parameters')),
            ])
    return {
        'track': track_label,
        'pid': pid_label,
        'status': status_label,
        'tooltip': '\n'.join(detail_lines),
    }


class TrackAttachmentEditingMixin(BluraySubtitleGuiBase):
    def _bdmv_root_from_mpls_path(self, mpls_path: str) -> str:
        try:
            p = os.path.normpath(str(mpls_path or ''))
            # .../<root>/BDMV/PLAYLIST/*.mpls
            return os.path.normpath(os.path.dirname(os.path.dirname(os.path.dirname(p))))
        except Exception:
            return ''

    @staticmethod
    def _is_lossless_audio_stream_dict(s: dict[str, object]) -> bool:
        codec_type = str(s.get('codec_type') or '').strip().lower()
        if codec_type != 'audio':
            return False
        codec_id = str(s.get('codec_id') or '').strip().upper()
        codec_name = str(s.get('codec_name') or '').strip().lower()

        return is_lossless_audio_codec(
            codec_id,
            codec_name,
            s.get('profile'),
        )

    def _streams_for_track_config_key(self, key: str) -> list[dict[str, object]]:
        k = str(key or '')
        try:
            if k.startswith('mkv::'):
                source = self._matroska_inputs.get(k[len('mkv::'):])
                return self._streams_for_track_selection_dialog(source.streams) if source else []
            if k.startswith('main::'):
                mpls = k[len('main::'):]
                if mpls and disc_files.control_exists(mpls):
                    return self._read_mpls_track_info(mpls)
            if k.startswith('sp::'):
                parts = k.split('::')
                if len(parts) >= 4:
                    try:
                        bdmv_index = int(parts[1])
                    except Exception:
                        bdmv_index = 0
                    kind = parts[2]
                    rest = '::'.join(parts[3:])
                    if kind == 'mpls' and rest:
                        playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
                        if playlist_dir:
                            mpls = os.path.normpath(os.path.join(playlist_dir, os.path.basename(rest)))
                            if disc_files.control_exists(mpls):
                                return self._read_mpls_track_info(mpls)
                    elif kind == 'm2ts' and rest:
                        stream_dir = self._get_stream_dir_for_bdmv_index(bdmv_index)
                        if stream_dir:
                            m2 = os.path.normpath(os.path.join(stream_dir, os.path.basename(rest)))
                            if disc_files.isfile(m2):
                                return self._read_m2ts_track_info(m2)
        except Exception:
            pass
        return []

    def apply_lossless_audio_preset_globally(self, codec: str) -> None:
        c = str(codec or 'flac').strip().lower()
        if c not in ('flac', 'aac', 'opus'):
            c = 'flac'
        cfg_out = getattr(self, '_track_lossless_audio_config', None)
        if not isinstance(cfg_out, dict):
            cfg_out = {}
        sel = getattr(self, '_track_selection_config', None) or {}
        keys: set[str] = set()
        if isinstance(sel, dict):
            keys |= set(sel.keys())
        keys |= set(cfg_out.keys())
        for key in sorted(keys):
            streams = self._streams_for_track_config_key(str(key))
            if not streams:
                continue
            m: dict[str, str] = dict(cfg_out.get(key) or {})
            for s in streams:
                if not self._is_lossless_audio_stream_dict(s):
                    continue
                ix = str(s.get('index', ''))
                if not ix:
                    continue
                m[ix] = c
            cfg_out[str(key)] = m
        self._track_lossless_audio_config = cfg_out

    def _edit_chapters_for_mkv(self, mkv_path: str):
        edits = self._matroska_edits.get(mkv_path, ContainerEdits())
        content = edits.chapters
        if content is None and self._matroska_inputs[mkv_path].has_chapters:
            result = run_command(
                [tool_path("MKV_EXTRACT_PATH"), mkv_path, 'chapters', '--simple'],
                capture_output=True, text=True, encoding='utf-8-sig', errors='replace',
            )
            if result.returncode not in (0, 1):
                self._show_error_dialog(result.stderr or self.t('Chapter extraction failed'))
                return
            content = result.stdout
        dlg = AnimatedDialog(self)
        dlg.setWindowTitle(self.t('edit chapters'))
        layout = QVBoxLayout()
        dlg.setLayout(layout)
        editor = QPlainTextEdit(dlg)
        editor.setPlainText(content or '')
        layout.addWidget(editor)
        btn_row = QWidget(dlg)
        btn_layout = QHBoxLayout()
        btn_layout.setContentsMargins(0, 0, 0, 0)
        btn_row.setLayout(btn_layout)
        btn_save = QPushButton(self.t('Save'), dlg)
        btn_close = QPushButton(self.t('Close'), dlg)
        btn_layout.addStretch(1)
        btn_layout.addWidget(btn_save)
        btn_layout.addWidget(btn_close)
        layout.addWidget(btn_row)
        status_label = QLabel('', dlg)
        status_label.setVisible(False)
        layout.addWidget(status_label)

        def on_save():
            current = self._matroska_edits.get(mkv_path, ContainerEdits())
            self._matroska_edits[mkv_path] = replace(current, chapters=editor.toPlainText())
            status_label.setText(self.t('Saved for the new output only.'))
            status_label.setVisible(True)

        btn_save.clicked.connect(on_save)
        btn_close.clicked.connect(dlg.accept)
        dlg.resize(820, 560)
        self._apply_window_opacity(dlg)
        dlg.exec()

    def _extract_attachment_to_temp_and_open(self, mkv_path: str, attachment_id: str, filename: str):
        if not tool_path("MKV_EXTRACT_PATH"):
            AnimatedMessageBox.information(self, ' ', self.t('mkvextract not found'))
            return
        attachment_id = str(attachment_id or '').strip()
        if not attachment_id:
            AnimatedMessageBox.information(self, ' ', self.t('Attachment ID not found'))
            return
        safe_name = os.path.basename(str(filename or '').strip()) or f'attachment_{attachment_id}.bin'
        safe_name = safe_name.replace('\\', '_').replace('/', '_')
        temporary_directory = tempfile.mkdtemp(prefix='BluraySubtitle_attach_')
        output_path = os.path.join(temporary_directory, safe_name)
        try:
            result = run_command(
                [tool_path("MKV_EXTRACT_PATH"), '--ui-language', get_mkvtoolnix_ui_language(), mkv_path,
                 'attachments', f'{attachment_id}:{output_path}'],
                capture_output=True, text=True, encoding='utf-8', errors='ignore',
            )
        except Exception:
            shutil.rmtree(temporary_directory, ignore_errors=True)
            self._show_error_dialog(traceback.format_exc())
            return
        if result.returncode not in (0, 1) or not os.path.isfile(output_path):
            output = ((result.stdout or '') + '\n' + (result.stderr or '')).strip()
            shutil.rmtree(temporary_directory, ignore_errors=True)
            self._show_error_dialog(output or self.t('Attachment extraction failed'))
            return
        self.open_folder_path(temporary_directory)

    def _extract_track_to_temp_and_open(self, mkv_path: str, track_id: int, codec_id: str):
        if not tool_path("MKV_EXTRACT_PATH"):
            AnimatedMessageBox.information(self, ' ', self.t('mkvextract not found'))
            return
        codec_id = str(codec_id or '').strip()
        codec_key = 'A_DTS' if mkv_codec_id_is_dts_family(codec_id) else (
            'A_AAC' if codec_id.startswith('A_AAC') else ('V_REAL' if codec_id.startswith('V_REAL/') else codec_id)
        )
        extension = (_MKV_CODEC_INFO.get(codec_key) or ('', '.bin'))[1]
        temporary_directory = tempfile.mkdtemp(prefix='BluraySubtitle_extract_')
        output_path = os.path.join(temporary_directory, f'track{track_id}{extension}')
        try:
            result = run_command(
                [tool_path("MKV_EXTRACT_PATH"), '--ui-language', get_mkvtoolnix_ui_language(), mkv_path,
                 'tracks', f'{track_id}:{output_path}'],
                capture_output=True, text=True, encoding='utf-8', errors='ignore',
            )
        except Exception:
            shutil.rmtree(temporary_directory, ignore_errors=True)
            self._show_error_dialog(traceback.format_exc())
            return
        if result.returncode not in (0, 1) or not os.path.isfile(output_path):
            output = ((result.stdout or '') + '\n' + (result.stderr or '')).strip()
            shutil.rmtree(temporary_directory, ignore_errors=True)
            self._show_error_dialog(output or self.t('Track extraction failed'))
            return
        self.open_folder_path(temporary_directory)
    def _parse_stream_pid(self, raw_id: object) -> Optional[int]:
        if isinstance(raw_id, int):
            return int(raw_id)
        s = str(raw_id or '').strip()
        if not s:
            return None
        try:
            if s.lower().startswith('0x'):
                return int(s, 16)
            if any(c in 'abcdefABCDEF' for c in s):
                return int(s, 16)
            return int(s, 10)
        except Exception:
            try:
                return int(s, 16)
            except Exception:
                return None

    def _pid_lang_from_streams(self, streams: list[dict[str, object]]) -> dict[int, str]:
        out: dict[int, str] = {}
        for s in streams or []:
            lang = 'und'
            try:
                direct = s.get('lang') or s.get('language')
                if direct:
                    lang = str(direct)
                else:
                    tags = s.get('tags') or {}
                    if isinstance(tags, dict):
                        tag_lang = tags.get('lang') or tags.get('language')
                        if tag_lang:
                            lang = str(tag_lang)
            except Exception:
                lang = 'und'
            pid = self._parse_stream_pid(s.get('id'))
            if pid is not None:
                out[pid] = lang
            try:
                idx = int(str(s.get('index') or '').strip())
                out[idx] = lang
            except Exception:
                pass
        return out

    def _read_m2ts_track_info(self, m2ts_path: str) -> list[dict[str, object]]:
        streams = BluraySubtitle._m2ts_track_streams(m2ts_path, with_languages=True)
        probed_by_pid = {}
        for stream in BluraySubtitle._read_media_streams(m2ts_path):
            if (pid := BluraySubtitle._stream_service_id(stream)) is not None:
                probed_by_pid.setdefault(pid, []).append(stream)
        out: list[dict[str, object]] = []
        for s in streams:
            row = dict(s)
            row['index'] = str(row.get('index', ''))
            try:
                probed = probed_by_pid.get(int(row.get('pid')), [])
            except (TypeError, ValueError):
                probed = []
            row['_detail_streams'] = probed
            row['profile'] = (probed[-1].get('profile') or '') if probed else ''
            out.append(row)
        return out

    def _read_mpls_track_info(self, mpls_path: str) -> list[dict[str, object]]:
        """Read track rows from the playlist's STN."""
        playlist = self._loaded_playlist(mpls_path)
        if playlist is not None:
            return playlist.tracks
        return BluraySubtitle._mpls_track_streams(mpls_path)

    def _main_mpls_track_rows(self, mpls_path: str) -> list[dict[str, object]]:
        """Use the same track identity for standalone and shared main playlists."""
        source_path = os.path.normpath(mpls_path)
        rows: list[dict[str, object]] = []
        streams = self._read_mpls_track_info(source_path)
        if any(row.get('_mpls_incompatible_fields') for row in streams):
            ranges = main_ranges(self).get(playlist_key(source_path))
            if ranges:
                loaded = self._loaded_playlist(source_path)
                timeline = (loaded.chapter if loaded else Chapter(source_path)).timeline
                streams = tracks_for_windows(streams, timeline, ranges)
        for stream in streams:
            key = BluraySubtitle._mpls_track_selection_key(
                source_path,
                str(stream.get('_mpls_bucket') or stream.get('codec_type') or ''),
                int(stream.get('_mpls_slot_index') or 0),
            )
            rows.append({**stream, 'index': key, '_mpls_selection_key': key, '_mpls_source_path': source_path})
        return rows


    def _show_attachments_dialog(self, mkv_path: str):

        dlg = AnimatedDialog(self)
        dlg.setWindowTitle(self.t('Edit Attachment'))
        layout = QVBoxLayout()
        dlg.setLayout(layout)

        table = SelectionTableWidget(dlg)
        table.setObjectName('attachmentTable')
        self._set_compact_table(table, row_height=22, header_height=22)
        cols = ['filename', 'mime_type', 'uid', 'file_size', 'id', 'extract']
        table.setColumnCount(len(cols))
        self._set_table_headers(table, cols)
        layout.addWidget(table)

        form = QWidget(dlg)
        form_layout = QHBoxLayout()
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setSpacing(6)
        form.setLayout(form_layout)
        form_layout.addWidget(QLabel(self.t('filename'), form))
        name_edit = QLineEdit(form)
        name_edit.setMinimumWidth(160)
        form_layout.addWidget(name_edit)
        form_layout.addWidget(QLabel(self.t('mime_type'), form))
        mime_edit = QLineEdit(form)
        mime_edit.setMinimumWidth(150)
        form_layout.addWidget(mime_edit)
        form_layout.addWidget(QLabel(self.t('UID'), form))
        uid_edit = QLineEdit(form)
        uid_edit.setMinimumWidth(140)
        form_layout.addWidget(uid_edit)
        form_layout.addStretch(1)
        layout.addWidget(form)

        file_row = QWidget(dlg)
        file_layout = QHBoxLayout()
        file_layout.setContentsMargins(0, 0, 0, 0)
        file_layout.setSpacing(6)
        file_row.setLayout(file_layout)
        file_layout.addWidget(QLabel(self.t('Select attachment file'), file_row))
        file_edit = PathEdit(file_row, directory=False)
        file_edit.setMinimumWidth(360)
        file_layout.addWidget(file_edit)
        btn_browse = QPushButton(self.t('Select'), file_row)
        file_layout.addWidget(btn_browse)
        layout.addWidget(file_row)

        status_label = QLabel('', dlg)
        status_label.setVisible(False)
        layout.addWidget(status_label)

        btn_row = QWidget(dlg)
        btn_layout = QHBoxLayout()
        btn_layout.setContentsMargins(0, 0, 0, 0)
        btn_layout.setSpacing(6)
        btn_row.setLayout(btn_layout)
        btn_add = QPushButton(self.t('Add Attachment'), dlg)
        btn_replace = QPushButton(self.t('Replace'), dlg)
        btn_update = QPushButton(self.t('Update'), dlg)
        btn_delete = QPushButton(self.t('Delete'), dlg)
        btn_refresh = QPushButton(self.t('Refresh'), dlg)
        btn_close = QPushButton(self.t('Close'), dlg)
        btn_layout.addWidget(btn_add)
        btn_layout.addWidget(btn_replace)
        btn_layout.addWidget(btn_update)
        btn_layout.addWidget(btn_delete)
        btn_layout.addWidget(btn_refresh)
        btn_layout.addStretch(1)
        btn_layout.addWidget(btn_close)
        layout.addWidget(btn_row)

        original = self._matroska_inputs[mkv_path].attachments
        edits = self._matroska_edits.get(mkv_path, ContainerEdits())
        rows = list(original if edits.attachments is None else edits.attachments)

        def refresh():
            table.setRowCount(0)
            table.setRowCount(len(rows))
            for i, entry in enumerate(rows):
                for c, field in enumerate(cols):
                    if field == 'extract':
                        btn = QToolButton(table)
                        btn.setText(self.t('extract'))
                        if entry.replacement:
                            btn.clicked.connect(partial(self.open_file_path, entry.replacement))
                        else:
                            btn.clicked.connect(partial(self._extract_attachment_to_temp_and_open, mkv_path,
                                                        str(entry.id), entry.filename))
                        table.setCellWidget(i, c, btn)
                    else:
                        table.setItem(i, c, QTableWidgetItem(str(getattr(entry, field) or '')))
            table.resizeColumnsToContents()

        def on_select_row():
            i = table.currentRow()
            if 0 <= i < len(rows):
                entry = rows[i]
                name_edit.setText(entry.filename)
                mime_edit.setText(entry.mime_type)
                uid_edit.setText(entry.uid)

        def browse_file():
            path = choose_path(dlg, self.t('Select attachment file'), file_edit.text(), directory=False)
            if path:
                file_edit.setText(path)
                name_edit.setText(os.path.basename(path))
                mime_edit.setText(mimetypes.guess_type(path)[0] or 'application/octet-stream')
                uid_edit.clear()

        def stage(action):
            i = table.currentRow()
            pending = rows.copy()
            if action != 'add' and not 0 <= i < len(rows):
                return
            if action == 'delete':
                pending.pop(i)
            else:
                entry = Attachment(0, '', '', '', 0) if action == 'add' else rows[i]
                if action in ('add', 'replace'):
                    path = self._normalize_path_input(file_edit.text())
                    if not os.path.isfile(path):
                        self._show_error_dialog(self.t('Select attachment file'))
                        return
                    entry = replace(entry, replacement=path, file_size=os.path.getsize(path))
                entry = replace(entry, filename=name_edit.text().strip() or entry.filename or os.path.basename(entry.replacement),
                                mime_type=mime_edit.text().strip() or entry.mime_type,
                                uid=uid_edit.text().strip() or entry.uid)
                if action == 'add':
                    pending.append(entry)
                else:
                    pending[i] = entry
            current = self._matroska_edits.get(mkv_path, ContainerEdits())
            edited = replace(current, attachments=tuple(pending), original_count=len(original))
            try:
                edited.validate()
            except (ValueError, OSError) as error:
                self._show_error_dialog(str(error))
                return
            self._matroska_edits[mkv_path] = edited
            rows[:] = pending
            refresh()
            status_label.setText(self.t('Saved for the new output only.'))
            status_label.show()

        btn_browse.clicked.connect(browse_file)
        table.currentCellChanged.connect(lambda _r, _c, _pr, _pc: on_select_row())
        btn_refresh.clicked.connect(refresh)
        btn_add.clicked.connect(partial(stage, 'add'))
        btn_replace.clicked.connect(partial(stage, 'replace'))
        btn_update.clicked.connect(partial(stage, 'update'))
        btn_delete.clicked.connect(partial(stage, 'delete'))
        btn_close.clicked.connect(dlg.accept)

        refresh()
        if table.rowCount() > 0:
            table.setCurrentCell(0, 0)

        dlg.resize(980, 520)
        self._apply_window_opacity(dlg)
        dlg.exec()

    def _show_tracks_dialog(
            self,
            title: str,
            streams: list[dict[str, object]],
            selected_indexes: Optional[set[str]] = None,
            pid_lang: Optional[dict[int, str]] = None,
            source_mkv: Optional[str] = None,
            language_map: Optional[dict[str, str]] = None,
            lossless_audio_map: Optional[dict[str, str]] = None,
            *, read_only: bool = False,
    ) -> Optional[set[str]]:
        dlg = MediaDetailsDialog(self)
        dlg.setWindowTitle(title)
        layout = QVBoxLayout()
        dlg.setLayout(layout)
        table = SelectionTableWidget(dlg)
        table.setObjectName('trackTable')
        encoding = self.get_selected_function_id() == 4
        optional_video = encoding or (self.get_selected_function_id() == 3 and self.demux_radio.isChecked())
        dark = self._theme_mode == 'dark'
        disabled_background = QColor('#30343b' if dark else '#e5e7eb')
        disabled_text = QColor('#9aa0b3' if dark else '#6b7280')
        is_mpls_pid_rows = read_only or any(bool((s or {}).get('_mpls_pid_row')) for s in (streams or []))
        is_mkvinfo = (
            not is_mpls_pid_rows
            and (bool(source_mkv) or any(('codec_id' in (s or {})) or ('track_id' in (s or {})) for s in (streams or [])))
        )
        show_audio_convert_col = not read_only and self.get_selected_function_id() == 4
        la_in = lossless_audio_map if isinstance(lossless_audio_map, dict) else {}
        if is_mkvinfo:
            cols = ['track_number', 'select', 'track_uid', 'track_type', 'language', 'codec_id']
            if show_audio_convert_col:
                cols.append('audio_convert')
            cols.append('extract')
        elif is_mpls_pid_rows:
            cols = [
                'select', 'logical_track', 'track_name', 'pid', 'language', 'codec_type',
                'codec_name', 'track_status',
            ]
            if show_audio_convert_col:
                cols.append('audio_convert')
        else:
            cols = [
                'index', 'select', 'pid', 'program_number', 'pmt_pid', 'is_pcr_pid',
                'stream_type', 'language', 'codec_type', 'codec_name'
            ]
            if show_audio_convert_col:
                cols.append('audio_convert')
            cols.append('language_from_pmt_descriptor')
        if read_only:
            cols.remove('select')
            cols.remove('track_name')
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setColumnCount(len(cols))
        self._set_table_headers(table, cols)
        if not is_mkvinfo:
            try:
                header_item = table.horizontalHeaderItem(cols.index('language_from_pmt_descriptor'))
                if header_item:
                    header_item.setText('language_\nfrom_pmt_\ndescriptor')
            except Exception:
                pass
        table.setRowCount(len(streams))
        selected = selected_indexes or set()
        pid_to_lang = pid_lang or {}
        providers = self.table1.track_providers() if is_mpls_pid_rows else {}
        name_cells = []
        for r, s in enumerate(streams):
            idx_text = str(s.get('index', ''))
            codec_type = str(s.get('codec_type') or '')
            append_compatible = s.get('_mpls_append_compatible') is not False
            # A combined main dialog can contain slots from several provider playlists.
            source = s.get('_mpls_source_path')
            note = providers.get(playlist_key(source)) if source else None
            slot = slot_id(s) if note else ''
            audio_role = note.audio_role(slot, self.table1.ocr_threshold) if note else None
            mpls_presentation = (
                _mpls_logical_track_presentation(s, self.t, read_only=read_only, audio_role=audio_role)
                if is_mpls_pid_rows else {}
            )
            if not read_only:
                select_btn = QToolButton(table)
                select_btn.setCheckable(True)
                mandatory = codec_type == 'video' and not optional_video
                is_selected = append_compatible and (mandatory or idx_text in selected)
                select_btn.setChecked(is_selected)
                if mandatory or not append_compatible:
                    select_btn.setEnabled(False)
                # Standalone M2TS rows have no status column for the disabled selection reason.
                if not is_mpls_pid_rows and s.get('_mpls_unsupported_reason'):
                    select_btn.setToolTip(self.t(s['_mpls_unsupported_reason']))
                select_btn.clicked.connect(lambda _, row=r: table.setCurrentCell(row, cols.index('select')))
                table.setCellWidget(r, cols.index('select'), select_btn)
            for c, key in enumerate(cols):
                if key == 'select':
                    continue
                if key == 'track_name':
                    editable = bool(note and slot and append_compatible and
                                    (slot == 'V1' or codec_type in ('audio', 'subtitle', 'subtitles')))
                    item = QTableWidgetItem()
                    if editable:
                        accepted = note.track_name(slot, self.table1.ocr_threshold)
                        initial = accepted.text if accepted else ''
                        item.setText(initial)
                        name_cells.append((item, note, slot, initial))
                        label = note.track_labels.get(slot)
                        if label:
                            value = self.t(label.text) if label.confidence is None and not label.preview else label.text
                            details = [value, self.t(label.evidence)]
                            if label.confidence is not None:
                                details.append(f'OCR {label.confidence:.2f}%')
                            if label.episodes:
                                details.append(self.t('Only matching episode ranges receive this name.'))
                            if accepted is None:
                                details.append(self.t('Check the menu image before entering a name.'))
                                mpls_presentation['status'] = self.t('Review name') + ' · ' + mpls_presentation['status']
                                mpls_presentation['tooltip'] = '\n'.join(details) + '\n' + mpls_presentation['tooltip']
                            item.setToolTip('\n'.join(details))
                            item.menu_preview = label.preview
                    table.setItem(r, c, item, editable=editable)
                    continue
                if key == 'audio_convert':
                    if not self._is_lossless_audio_stream_dict(s):
                        table.setItem(r, c, QTableWidgetItem(''))
                        continue
                    options = ['flac', 'aac', 'opus']
                    wanted = str(la_in.get(idx_text, '') or '').strip().lower()
                    cb = StyledComboBox(table)
                    cb.currentTextChanged.connect(cb.setToolTip)
                    cb.addItems(options)
                    if wanted and wanted in options:
                        cb.setCurrentText(wanted)
                    cb.setEnabled(append_compatible)
                    table.setCellWidget(r, c, cb)
                    continue
                if key == 'extract':
                    if source_mkv and is_mkvinfo and s.get('track_id') is not None:
                        btn = QToolButton(table)
                        btn.setText(self.t('extract'))
                        btn.setToolTip(btn.text())
                        try:
                            tid = int(s['track_id'])
                        except Exception:
                            tid = -1
                        cid = str(s.get('codec_id') or '')
                        if tid >= 0:
                            btn.clicked.connect(partial(self._extract_track_to_temp_and_open, source_mkv, tid, cid))
                            table.setCellWidget(r, c, btn)
                        else:
                            table.setItem(r, c, QTableWidgetItem(''))
                    else:
                        table.setItem(r, c, QTableWidgetItem(''))
                    continue
                if key == 'track_number' and is_mkvinfo:
                    v = s.get('track_number', s.get('track_id', s.get('index', '')))
                elif key == 'track_type' and is_mkvinfo:
                    v = s.get('track_type', codec_type)
                elif key == 'codec_id' and is_mkvinfo:
                    v = s.get('codec_id', s.get('codec_name', ''))
                elif key == 'language':
                    if is_mkvinfo:
                        v = s.get('language', s.get('lang', 'und'))
                    elif is_mpls_pid_rows:
                        v = s.get('language', s.get('lang', 'und'))
                    else:
                        v = 'und'
                        try:
                            pid = self._parse_stream_pid(s.get('pid'))
                            if pid is None:
                                pid = self._parse_stream_pid(s.get('id'))
                            if pid is not None and pid in pid_to_lang:
                                v = pid_to_lang.get(pid, 'und')
                            else:
                                try:
                                    idx = int(str(s.get('index') or '').strip())
                                    v = pid_to_lang.get(idx, 'und')
                                except Exception:
                                    v = 'und'
                        except Exception:
                            v = 'und'
                    override_lang = str((language_map or {}).get(idx_text, '') or '').strip()
                    if override_lang:
                        v = override_lang
                elif is_mpls_pid_rows and key == 'logical_track':
                    v = mpls_presentation.get('track', '')
                elif is_mpls_pid_rows and key == 'pid':
                    v = mpls_presentation.get('pid', '')
                elif is_mpls_pid_rows and key == 'track_status':
                    v = mpls_presentation.get('status', '')
                else:
                    v = s.get(key, '')
                item = QTableWidgetItem('' if v is None else str(v))
                if not read_only and not append_compatible:
                    # Keep the row inspectable even when the selection button is disabled.
                    item.setBackground(disabled_background)
                    item.setForeground(disabled_text)
                if key == 'track_status' or (key == 'logical_track' and audio_role):
                    item.setToolTip(mpls_presentation['tooltip'])
                table.setItem(r, c, item, editable=not read_only and append_compatible and key == 'language')
        alternate_mpls_color = QColor('#28323d' if dark else '#edf6ff')
        for row in range(table.rowCount()):
            if streams[row].get('_mpls_append_compatible') is False:
                continue
            if not bool(streams[row].get('_whole_main_alternate_track')):
                continue
            for column in range(table.columnCount()):
                item = table.item(row, column)
                if item is not None:
                    item.setBackground(alternate_mpls_color)
        self._set_compact_table(table, header_height=64 if 'language_from_pmt_descriptor' in cols else 28)
        table.resizeColumnsToContents()
        if 'track_name' in cols:
            column = cols.index('track_name')
            table.setColumnWidth(column, max(235, min(420, table.columnWidth(column) + 16)))
        if not is_mkvinfo:
            try:
                stream_type_col = cols.index('stream_type')
                lang_desc_col = cols.index('language_from_pmt_descriptor')
                table.setColumnWidth(stream_type_col, 93)
                table.setColumnWidth(lang_desc_col, 73)
                header = table.horizontalHeader()
                header.setSectionResizeMode(stream_type_col, QHeaderView.ResizeMode.Fixed)
                header.setSectionResizeMode(lang_desc_col, QHeaderView.ResizeMode.Fixed)
            except Exception:
                pass
        if encoding and not read_only:
            # Only the base layer is an independently encodable video.
            buttons = {str(stream['index']): table.cellWidget(i, cols.index('select'))
                       for i, stream in enumerate(streams)}
            primary = {(s.get('_mpls_source_path'), s.get('_mpls_slot_index')): str(s['index'])
                       for s in streams if s.get('_mpls_bucket') == 'PrimaryVideoStreamEntries'}
            for stream in streams:
                base = stream.get('enhancement_for')
                if stream.get('_mpls_bucket') == 'DVStreamEntries':
                    base = primary.get((stream.get('_mpls_source_path'), stream.get('_mpls_slot_index')))
                if ('enhancement_for' in stream or stream.get('_mpls_bucket') == 'DVStreamEntries') and (
                        stream.get('_mpls_append_compatible') is not False):
                    button = buttons[str(stream['index'])]
                    button.setChecked(base in buttons and buttons[base].isChecked())
                    if base in buttons:
                        buttons[base].toggled.connect(button.setChecked)
                    button.setEnabled(False)
                    button.setToolTip(self.t('The enhancement layer follows its base layer and is not encoded separately.'))
        layout.addWidget(table, 1)
        if streams:
            layout.addWidget(TrackDetails(self, dlg, table, streams, cols, providers, source_mkv))
        if read_only:
            close = QPushButton(self.t('Close'), dlg)
            close.clicked.connect(dlg.reject)
            layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
            dlg.resize(max(760, min(1060, table.horizontalHeader().length() + 80)), 620)
            self._apply_window_opacity(dlg)
            dlg.exec()
            return None
        btn_row = QWidget(dlg)
        btn_layout = QHBoxLayout()
        btn_layout.setContentsMargins(0, 0, 0, 0)
        btn_row.setLayout(btn_layout)
        btn_ok = QPushButton(self.t('Select'), dlg)
        btn_cancel = QPushButton(self.t('Cancel'), dlg)
        btn_cancel.clicked.connect(dlg.reject)
        status_label = QLabel(dlg)
        status_label.setVisible(False)

        def apply_and_accept():
            if any(any(ord(c) < 32 for c in item.text()) for item, *_ in name_cells):
                status_label.setText(self.t('Track names cannot contain control characters.'))
                status_label.show()
                return
            language_selected_map: dict[str, str] = {}
            lossless_audio_map_out: dict[str, str] = {}
            if 'audio_convert' in cols:
                lac = cols.index('audio_convert')
                for r, st in enumerate(streams):
                    if st.get('_mpls_append_compatible') is False:
                        continue
                    idx = str(st.get('index', ''))
                    cb = table.cellWidget(r, lac)
                    if isinstance(cb, QComboBox):
                        v = (cb.currentText() or '').strip().lower()
                        if v in ('flac', 'aac', 'opus'):
                            lossless_audio_map_out[idx] = v
            self._last_track_lossless_audio_map = lossless_audio_map_out
            if 'language' in cols:
                lang_col_for_save = cols.index('language')
                for r, st in enumerate(streams):
                    if st.get('_mpls_append_compatible') is False:
                        continue
                    idx = str(st.get('index', ''))
                    it = table.item(r, lang_col_for_save)
                    if it:
                        lv = str(it.text() or '').strip()
                        if lv and (not source_mkv or lv != st.get('language', 'und')):
                            language_selected_map[idx] = lv
            self._last_track_language_map = language_selected_map
            dlg.accept()

        btn_ok.clicked.connect(apply_and_accept)
        btn_layout.addStretch(1)
        btn_layout.addWidget(btn_ok)
        btn_layout.addWidget(btn_cancel)
        layout.addWidget(btn_row)
        layout.addWidget(status_label)
        if is_mpls_pid_rows:
            content_width = (
                table.verticalHeader().width()
                + sum(table.columnWidth(column) for column in range(table.columnCount()))
                + table.verticalScrollBar().sizeHint().width()
                + 32
            )
            available = self.screen().availableGeometry()
            dlg.resize(min(max(760, content_width), int(available.width() * .93)),
                       min(max(580, table.verticalHeader().length() + 310), int(available.height() * .85)))
        else:
            dlg.resize(980, 620)
        self._apply_window_opacity(dlg)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        for item, note, slot, initial in name_cells:
            if item.text() != initial:
                # A deliberate blank suppresses automatic naming for this slot.
                note.track_edits[slot] = item.text()
        selected_after: set[str] = set()
        for r, s in enumerate(streams):
            if s.get('_mpls_append_compatible') is False:
                continue
            idx_text = str(s.get('index', ''))
            btn = table.cellWidget(r, cols.index('select'))
            checked = isinstance(btn, QToolButton) and btn.isChecked()
            if checked:
                selected_after.add(idx_text)
        return selected_after

    def _validate_main_audio(self) -> None:
        if not self._app_config.disc_selection.audio_enabled:
            return
        for path in self._get_selected_main_mpls_paths():
            key = media_track_key('main', path)
            selected = self._track_selection_config.get(key, {})
            manual = self._manual_main_tracks.get(key)
            if selected.get('audio') or (manual is not None and not manual.get('audio')):
                continue
            if any(row['codec_type'] == 'audio' for row in self._read_mpls_track_info(path)):
                raise ValueError(self.t(
                    'No audio selected for {path}. Check the filters or confirm a video-only output in Edit tracks.'
                ).format(path=path))

    def _refresh_track_selection_config_for_selected_main(self):
        if self.get_selected_function_id() not in (3, 4):
            return
        for mpls_path in self._get_selected_main_mpls_paths():
            try:
                self._ensure_default_track_config_for_main(mpls_path)
            except Exception:
                pass

    @staticmethod
    def _streams_for_track_selection_dialog(streams: list[dict[str, object]]) -> list[dict[str, object]]:
        """Normalize stream rows so ``index``/``codec_type`` match edit-tracks dialog expectations."""
        out: list[dict[str, object]] = []
        for s in streams or []:
            if not isinstance(s, dict):
                continue
            row = dict(s)
            try:
                row['index'] = str(row.get('index', '')).strip()
            except Exception:
                row['index'] = ''
            ctype = str(row.get('codec_type') or '').strip().lower()
            if ctype == 'subtitles':
                ctype = 'subtitle'
            row['codec_type'] = ctype
            lang = BluraySubtitle._norm_lang_for_track_selection(
                row.get('language') or row.get('lang') or 'und')
            row['language'] = lang
            row['lang'] = lang
            out.append(row)
        return out

    def _default_track_lists_for_mpls_path(self, mpls_path: str) -> Optional[tuple[list[str], list[str]]]:
        """Return the default logical audio and subtitle selections for one main MPLS."""
        streams = self._main_mpls_track_rows(mpls_path)
        if not streams:
            return None
        self._cache_available_track_ids(
            media_track_key('main', mpls_path), streams,
        )
        return select_tracks(streams, self._app_config.disc_selection, self.table1.ocr_threshold)

    def _default_track_lists_for_mkv_path(self, mkv_path: str) -> Optional[tuple[list[str], list[str]]]:
        """Use the shared track selection rules on the MKV streams."""
        mkv_path = os.path.normpath(str(mkv_path or ''))
        if not mkv_path or not os.path.isfile(mkv_path):
            return None
        streams = self._matroska_inputs[mkv_path].streams
        if not streams:
            return None
        pid_lang = BluraySubtitle._pid_lang_from_media_streams(streams)
        ui_streams = self._streams_for_track_selection_dialog(streams)
        self._cache_available_track_ids(media_track_key('mkv', mkv_path), ui_streams)
        return BluraySubtitle._default_track_selection_from_streams(ui_streams, pid_lang)

    def _ensure_default_track_config_for_main(self, mpls_path: str):
        cfg = getattr(self, '_track_selection_config', None)
        if not isinstance(cfg, dict):
            self._track_selection_config = {}
            cfg = self._track_selection_config
        key = media_track_key('main', mpls_path)
        available = getattr(self, '_available_track_selection_config', None)
        if key in cfg and isinstance(available, dict) and key in available:
            return
        had_config = key in cfg
        pair = self._default_track_lists_for_mpls_path(mpls_path)
        if not pair:
            return
        copy_audio_track, copy_sub_track = pair
        if had_config and isinstance(cfg.get(key), dict) and isinstance(available, dict):
            cfg[key].setdefault('video', list((available.get(key) or {}).get('video') or []))
        if not had_config:
            select_all = bool(
                getattr(self, 'select_all_tracks_checkbox', None)
                and self.select_all_tracks_checkbox.isChecked()
            )
            selected_tracks = available.get(key) if select_all and isinstance(available, dict) else None
            if isinstance(selected_tracks, dict):
                cfg[key] = {
                    'video': list(selected_tracks.get('video') or []),
                    'audio': list(selected_tracks.get('audio') or []),
                    'subtitle': list(selected_tracks.get('subtitle') or []),
                }
            else:
                cfg[key] = {
                    'video': list((available or {}).get(key, {}).get('video') or []),
                    'audio': copy_audio_track,
                    'subtitle': copy_sub_track,
                }

    def _ensure_default_track_config_for_mkv(self, mkv_path: str) -> None:
        cfg = getattr(self, '_track_selection_config', None)
        if not isinstance(cfg, dict):
            self._track_selection_config = {}
            cfg = self._track_selection_config
        mkv_path = os.path.normpath(str(mkv_path or ''))
        key = media_track_key('mkv', mkv_path)
        available = getattr(self, '_available_track_selection_config', None)
        if key in cfg and isinstance(available, dict) and key in available:
            return
        had_config = key in cfg
        pair = self._default_track_lists_for_mkv_path(mkv_path)
        if not pair:
            return
        if not had_config:
            cfg[key] = {'video': list(self._available_track_selection_config[key]['video']),
                        'audio': list(pair[0]), 'subtitle': list(pair[1])}

    def _ensure_default_track_config_for_sp_mpls(
            self, bdmv_index: int, mpls_file: str, sp_key: str) -> None:
        """Initialize an MPLS-backed SP selection with the common default algorithm."""
        if not sp_key:
            return
        cfg = getattr(self, '_track_selection_config', None)
        if not isinstance(cfg, dict):
            self._track_selection_config = {}
            cfg = self._track_selection_config
        mpls_name = str(mpls_file or '').strip()
        if not mpls_name:
            return
        playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
        if not playlist_dir:
            return
        mpls_path = os.path.normpath(os.path.join(playlist_dir, mpls_name))
        streams = self._read_mpls_track_info(mpls_path)
        if not streams:
            return
        available_tracks = self._cache_available_track_ids(sp_key, streams)
        if sp_key in cfg:
            return
        default_audio, default_subtitle = select_tracks(streams, self._app_config.disc_selection, self.table1.ocr_threshold)
        if sp_key not in cfg:
            select_all = bool(
                getattr(self, 'select_all_tracks_checkbox', None)
                and self.select_all_tracks_checkbox.isChecked()
            )
            selected_tracks = available_tracks if select_all else None
            if isinstance(selected_tracks, dict):
                cfg[sp_key] = {
                    'video': list(selected_tracks.get('video') or []),
                    'audio': list(selected_tracks.get('audio') or []),
                    'subtitle': list(selected_tracks.get('subtitle') or []),
                }
            else:
                cfg[sp_key] = {
                    'video': list(available_tracks.get('video') or []),
                    'audio': list(default_audio),
                    'subtitle': list(default_subtitle),
                }

    def _remux_mkv_source_for_edit(
            self,
            table: QTableWidget,
            row_or_source: int | str,
    ) -> str:
        if isinstance(row_or_source, str):
            return os.path.normpath(row_or_source)
        return self._get_remux_source_path_from_table2_row(row_or_source)

    def on_edit_attachments_from_mkv_row(
            self,
            table: QTableWidget,
            row_index: int | str,
    ):
        try:
            src = self._remux_mkv_source_for_edit(table, row_index)
            if not src or not os.path.exists(src):
                AnimatedMessageBox.information(self, " ", self.t('MKV file not found'))
                return
            self._show_attachments_dialog(src)
        except Exception:
            self._show_error_dialog(traceback.format_exc())

    def on_edit_chapters_from_mkv_row(
            self,
            table: QTableWidget,
            row_index: int | str,
    ):
        try:
            src = self._remux_mkv_source_for_edit(table, row_index)
            if not src or not os.path.exists(src):
                AnimatedMessageBox.information(self, " ", self.t('MKV file not found'))
                return
            self._edit_chapters_for_mkv(src)
        except Exception:
            self._show_error_dialog(traceback.format_exc())

    def on_edit_tracks_from_mkv_row(
            self,
            table: QTableWidget,
            row_index: int | str,
    ):
        try:
            src = self._remux_mkv_source_for_edit(table, row_index)
            key = media_track_key('mkv', src)
            if not src or not os.path.exists(src):
                AnimatedMessageBox.information(self, " ", self.t('MKV file not found'))
                return
            self._ensure_default_track_config_for_mkv(src)
            streams = self._streams_for_track_selection_dialog(self._matroska_inputs[src].streams)
            cfg = getattr(self, '_track_selection_config', {})
            selected = {value for kind in ('video', 'audio', 'subtitle') for value in cfg[key].get(kind, ())}
            la_map = dict((getattr(self, '_track_lossless_audio_config', {}).get(key) or {}))
            selected_after = self._show_tracks_dialog(
                f"{self.t('edit tracks')}: {os.path.abspath(src)}",
                streams,
                selected,
                source_mkv=src,
                language_map=dict((getattr(self, '_track_language_config', {}).get(key) or {})),
                lossless_audio_map=la_map,
            )
            if selected_after is None:
                return
            cfg[key] = {
                kind: [st['index'] for st in streams if st['codec_type'] == kind and st['index'] in selected_after]
                for kind in ('video', 'audio', 'subtitle')
            }
            la_cfg = getattr(self, '_track_lossless_audio_config', {}) or {}
            if not isinstance(la_cfg, dict):
                la_cfg = {}
            la_cfg[key] = dict(getattr(self, '_last_track_lossless_audio_map', {}) or {})
            self._track_lossless_audio_config = la_cfg
            lang_cfg = getattr(self, '_track_language_config', {})
            lang_cfg[key] = dict(getattr(self, '_last_track_language_map', {}) or {})
            self._track_language_config = lang_cfg
        except Exception:
            self._show_error_dialog(traceback.format_exc())

    def on_edit_tracks_from_mpls(self, mpls_path: str):
        try:
            if self.get_selected_function_id() == 5:
                # Inspect only this source playlist, in original STN order.
                streams = sorted(self._read_mpls_track_info(mpls_path), key=lambda row: (
                    STNTable.stream_names.index(row['_mpls_bucket']), row['_mpls_slot_index']))
                self._show_tracks_dialog(f"{self.t('view tracks')} · {mpls_path}", streams, read_only=True)
                return
            self._ensure_default_track_config_for_main(mpls_path)
            streams = self._main_mpls_track_rows(mpls_path)
            # Only an alternate MPLS whose complete m2ts_detail equals this selected main may expose
            # additional PIDs in the shared main dialog. Single-episode SP append tracks stay separate.
            alternate_info = dict(
                (getattr(self, '_whole_main_match_track_info_by_main', {}) or {}).get(
                    os.path.normcase(os.path.abspath(mpls_path)),
                    {},
                ) or {}
            )
            if alternate_info.get('streams'):
                streams = [dict(stream) for stream in alternate_info['streams']]
                streams.sort(key=lambda stream: int(stream.get('pid') or 0))
            pid_lang = self._pid_lang_from_streams(streams)
            key = media_track_key('main', mpls_path)
            self._cache_available_track_ids(key, streams)
            cfg = getattr(self, '_track_selection_config', {}).get(key, {})
            selected = {s for kind in ('video', 'audio', 'subtitle') for s in cfg.get(kind, ())}
            la_map = dict((getattr(self, '_track_lossless_audio_config', {}).get(key) or {}))
            selected_after = self._show_tracks_dialog(
                f"{self.t('edit tracks')}: {os.path.abspath(mpls_path)}",
                streams,
                selected,
                pid_lang,
                language_map=dict((getattr(self, '_track_language_config', {}).get(key) or {})),
                lossless_audio_map=la_map,
            )
            if selected_after is None:
                return
            video: list[str] = []
            audio: list[str] = []
            subtitle: list[str] = []
            for s in streams:
                selection_id = str(s.get('index', '')).strip()
                if selection_id not in selected_after:
                    continue
                ctype = str(s.get('codec_type') or '')
                if ctype == 'video':
                    video.append(selection_id)
                elif ctype == 'audio':
                    audio.append(selection_id)
                elif ctype in ('subtitle', 'subtitles'):
                    subtitle.append(selection_id)
            # Resolve provider-qualified selections to PIDs when building the remux request.
            self._track_selection_config[key] = {
                'video': video,
                'audio': audio,
                'subtitle': subtitle,
            }
            self._manual_main_tracks[key] = self._track_selection_config[key]
            la_cfg = getattr(self, '_track_lossless_audio_config', {}) or {}
            if not isinstance(la_cfg, dict):
                la_cfg = {}
            la_cfg[key] = dict(getattr(self, '_last_track_lossless_audio_map', {}) or {})
            self._track_lossless_audio_config = la_cfg
            lang_cfg = getattr(self, '_track_language_config', {})
            lang_cfg[key] = dict(getattr(self, '_last_track_language_map', {}) or {})
            self._track_language_config = lang_cfg
        except Exception:
            self._show_error_dialog(traceback.format_exc())

    def on_edit_tracks_from_sp_table(self, row: int):
        try:
            if row < 0 or row >= self.table3.rowCount():
                sender = self.sender()
                if sender is not None and hasattr(self, 'table3') and self.table3:
                    try:
                        row = self.table3.indexAt(sender.pos()).row()
                    except Exception:
                        row = -1
            if row < 0 or row >= self.table3.rowCount():
                return
            bdmv_item = self.table3.item(row, ENCODE_SP_LABELS.index('bdmv_index'))
            bdmv_index = int(bdmv_item.text().strip()) if bdmv_item and bdmv_item.text().strip() else 0
            mpls_item = self.table3.item(row, ENCODE_SP_LABELS.index('mpls_file'))
            mpls_file = mpls_item.text().strip() if mpls_item and mpls_item.text() else ''
            m2ts_item = self.table3.item(row, ENCODE_SP_LABELS.index('m2ts_file'))
            m2ts_text = m2ts_item.text().strip() if m2ts_item and m2ts_item.text() else ''
            entry = {'bdmv_index': bdmv_index, 'mpls_file': mpls_file, 'm2ts_file': m2ts_text, 'output_name': ''}
            key = SpEntry.from_mapping(entry).track_key
            cfg = getattr(self, '_track_selection_config', None)
            if not isinstance(cfg, dict):
                self._track_selection_config = {}
                cfg = self._track_selection_config

            pid_lang: dict[int, str] = {}
            streams: list[dict[str, object]] = []
            if mpls_file:
                playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
                if not playlist_dir:
                    AnimatedMessageBox.information(self, " ",
                                            self.t('Matching Blu-ray directory not found (bdmv_index={bdmv_index}), cannot locate MPLS file').format(bdmv_index=bdmv_index))
                    return
                mpls_path = os.path.normpath(os.path.join(playlist_dir, mpls_file))
                if not disc_files.control_exists(mpls_path):
                    AnimatedMessageBox.information(self, " ", self.t('MPLS file not found:\n{mpls_path}').format(mpls_path=mpls_path))
                    return
                streams = self._read_mpls_track_info(mpls_path)
                n_raw = len(streams)
                pid_lang = self._pid_lang_from_streams(streams)
                n_filt = len(streams)
                if not streams:
                    print_terminal_line(
                        f'[edit tracks] table3 SP (mpls row): empty after read/filter raw={n_raw} filtered={n_filt} '
                        f'mpls={mpls_path!s}'
                    )
            else:
                m2ts_files = self._split_m2ts_files(m2ts_text)
                if not m2ts_files:
                    AnimatedMessageBox.information(self, " ", self.t('M2TS file not found'))
                    return
                stream_dir = self._get_stream_dir_for_bdmv_index(bdmv_index)
                if not stream_dir:
                    AnimatedMessageBox.information(self, " ",
                                            self.t('Matching Blu-ray directory not found (bdmv_index={bdmv_index}), cannot locate M2TS file').format(bdmv_index=bdmv_index))
                    return
                m2ts_path = os.path.normpath(os.path.join(stream_dir, m2ts_files[0]))
                if not disc_files.isfile(m2ts_path):
                    print_terminal_line(
                        f'[edit tracks] table3 SP (orphan m2ts): file missing m2ts_path={m2ts_path!s}'
                    )
                    AnimatedMessageBox.information(self, " ", self.t('M2TS file not found:\n{m2ts_path}').format(m2ts_path=m2ts_path))
                    return
                streams = self._read_m2ts_track_info(m2ts_path)
                n_raw = len(streams)
                pid_lang = BluraySubtitle._pid_lang_from_media_streams(streams)
                if not streams:
                    print_terminal_line(
                        f'[edit tracks] table3 SP (orphan m2ts): _read_m2ts_track_info returned no streams '
                        f'm2ts={m2ts_path!s}'
                    )

            if key not in cfg:
                self._ensure_default_track_config_for_sp_mpls(bdmv_index, mpls_file, key)
            if key not in cfg:
                a, s = select_tracks(streams, self._app_config.disc_selection, self.table1.ocr_threshold)
                cfg[key] = {
                    'video': [
                        str(stream.get('index', ''))
                        for stream in streams
                        if str(stream.get('codec_type') or '') == 'video'
                        and stream.get('_mpls_append_compatible') is not False
                    ],
                    'audio': a,
                    'subtitle': s,
                }
            cur = cfg.get(key, {})
            selected = {s for kind in ('video', 'audio', 'subtitle') for s in cur.get(kind, ())}
            la_map = dict((getattr(self, '_track_lossless_audio_config', {}).get(key) or {}))
            selected_after = self._show_tracks_dialog(
                f"{self.t('edit tracks')}: {os.path.abspath(mpls_path if mpls_file else m2ts_path)}",
                streams,
                selected,
                pid_lang,
                language_map=dict((getattr(self, '_track_language_config', {}).get(key) or {})),
                lossless_audio_map=la_map,
            )
            if selected_after is None:
                return
            video: list[str] = []
            audio: list[str] = []
            subtitle: list[str] = []
            for st in streams:
                idx = str(st.get('index', ''))
                if idx not in selected_after:
                    continue
                ctype = str(st.get('codec_type') or '')
                if ctype == 'video':
                    video.append(idx)
                elif ctype == 'audio':
                    audio.append(idx)
                elif ctype in ('subtitle', 'subtitles'):
                    subtitle.append(idx)
            cfg[key] = {
                'video': video,
                'audio': audio,
                'subtitle': subtitle,
            }
            la_cfg = getattr(self, '_track_lossless_audio_config', {}) or {}
            if not isinstance(la_cfg, dict):
                la_cfg = {}
            la_cfg[key] = dict(getattr(self, '_last_track_lossless_audio_map', {}) or {})
            self._track_lossless_audio_config = la_cfg
            lang_cfg = getattr(self, '_track_language_config', {})
            lang_cfg[key] = dict(getattr(self, '_last_track_language_map', {}) or {})
            self._track_language_config = lang_cfg
            path = os.path.normcase(os.path.abspath(mpls_path if mpls_file else m2ts_path))
            self._manual_sp_tracks[path] = (cfg[key], dict(lang_cfg[key]), dict(la_cfg[key]))
            keep_row = row
            keep_col = ENCODE_SP_LABELS.index('output_name')
            keep_h_scroll = self.table3.horizontalScrollBar().value() if self.table3.horizontalScrollBar() else 0
            keep_v_scroll = self.table3.verticalScrollBar().value() if self.table3.verticalScrollBar() else 0
            self._recompute_sp_output_names()
            try:
                if self.table3.horizontalScrollBar():
                    self.table3.horizontalScrollBar().setValue(keep_h_scroll)
                if self.table3.verticalScrollBar():
                    self.table3.verticalScrollBar().setValue(keep_v_scroll)
                if 0 <= keep_row < self.table3.rowCount():
                    keep_item = self.table3.item(keep_row, keep_col) or self.table3.item(keep_row, 0)
                    if keep_item:
                        self.table3.setCurrentItem(keep_item)
            except Exception:
                pass
        except Exception:
            self._show_error_dialog(traceback.format_exc())
