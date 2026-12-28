"""Container choices for visible output rows. No media probes in the GUI."""

from pathlib import Path
import os

from PyQt6.QtCore import QSignalBlocker, Qt

from src.core.settings import ENCODE_DEMUX_LABELS, ENCODE_REMUX_LABELS
from src.core.tool_paths import tool_path, tool_path_exists
from src.runtime import mp4
from src.runtime.audio_conversion import disc_audio_target
from src.runtime.sp import media_track_key
from src.runtime.stream_naming import VIDEO_SUFFIXES, disc_track_name


def container_suffix(gui, item, *, reason='', **selection):
    requested = gui.video_container_combo.currentData() == 'mp4'
    if requested:
        reason = reason or mp4.incompatibility(**selection)
        if not reason:
            for name in ('FFMPEG_PATH', 'FFPROBE_PATH'):
                if not tool_path_exists(name, tool_path(name)):
                    reason = gui.t('MP4 requires a working {tool}.').format(tool=name)
                    break
    if requested and reason:
        item.setToolTip(mp4.fallback_message(reason))
        item.container_hint = True
    else:
        clear_hint(item)
    return '.mp4' if requested and not reason else '.mkv'


def clear_hint(item):
    if getattr(item, 'container_hint', False):
        item.setToolTip(getattr(item, 'source_hint', ''))
        item.container_hint = False


def audio_codec(gui, key, stream):
    codec = str(stream.get('codec_name') or '').lower()
    profile = stream.get('profile') or ''
    index = str(stream.get('_mpls_selection_key') or stream.get('index'))
    if gui.get_selected_function_id() == 4:
        target = gui._track_lossless_audio_config.get(key, {}).get(index) or gui._current_encode_lossless_audio_codec()
        convert_immersive = False
    else:
        target = 'flac' if gui.remux_flac_checkbox.isChecked() else ''
        convert_immersive = gui._app_config.remux.convert_immersive_audio_to_flac
    return disc_audio_target(codec, profile, target, convert_immersive) or codec


def refresh_files(gui):
    table = gui.table2
    labels = table.property('columnKeys') or []
    if labels not in (ENCODE_REMUX_LABELS, ENCODE_DEMUX_LABELS):
        return
    with QSignalBlocker(table.model()):
        for row in range(table.rowCount()):
            item = table.item(row, labels.index('output_name'))
            if not item:
                continue
            sub = table.item(row, labels.index('sub_path'))
            soft = bool(sub and sub.text() and gui.sub_pack_soft_radio.isChecked())
            if labels == ENCODE_REMUX_LABELS:
                path = item.data(Qt.ItemDataRole.UserRole)
                file = gui._matroska_inputs.get(path)
                if not file or not path.lower().endswith(VIDEO_SUFFIXES):
                    continue
                key = media_track_key('mkv', path)
                tracks = gui._track_selection_config.get(key, {})
                edits = gui._matroska_edits.get(path)
                attachments = edits.attachments if edits and edits.attachments is not None else file.attachments
                extra = len(attachments) > 1 or any(
                    not mp4.ordinary_cover(a.filename, a.mime_type, a.description) for a in attachments
                )
                layers = {s['index'] for s in file.streams if 'enhancement_for' in s}
                videos = set(tracks.get('video', ())) - layers
                audio = [audio_codec(gui, key, s) for s in file.streams if s['index'] in tracks.get('audio', ())]
                chapter_reason = ''
                if edits and edits.chapters and not mp4.simple_chapters(edits.chapters):
                    chapter_reason = gui.t('The selected video or chapter layout requires Matroska.')
                suffix = container_suffix(gui, item, videos=len(videos), attachments=extra, audio=audio,
                                          reason=chapter_reason,
                                          subtitles=soft or bool(tracks.get('subtitle')))
                item.video_suffix = suffix
                item.setText(disc_track_name(item.filename(), suffix))
            else:
                files = getattr(item, 'track_group', ())
                if not files or not any(f.kind == 'video' for f in files):
                    continue
                suffix = container_suffix(gui, item, videos=sum(f.kind == 'video' for f in files),
                                          subtitles=soft or any(f.kind == 'subtitles' for f in files),
                                          reason=(gui.t('The selected video or chapter layout requires Matroska.')
                                                  if any(f.kind == 'chapters' for f in files) else ''))
                item.setText(disc_track_name(item.text(), suffix))
    table.viewport().update()


def refresh_containers(gui):
    if gui.get_selected_function_id() == 4 and gui._encode_input_mode != 'bdmv':
        refresh_files(gui)
        return
    if gui.get_selected_function_id() not in (3, 4):
        return
    for index in range(gui.disc_tasks.count()):
        with gui.disc_tasks.capture(index):
            if gui.table2.rowCount() or gui.table3.rowCount():
                gui._recompute_sp_output_names()


def show_fallbacks(gui, folder, reasons):
    """Match the worker's exact planned names, including attached SP and inactive tabs."""
    if not reasons or os.path.abspath(gui.output_folder_path.text()) != os.path.abspath(folder):
        return
    for table in (gui.table2, gui.table3):
        labels = table.property('columnKeys') or ()
        if 'output_name' not in labels:
            continue
        with QSignalBlocker(table.model()):
            for row in range(table.rowCount()):
                item = table.item(row, labels.index('output_name'))
                if not item:
                    continue
                path = os.path.abspath(os.path.join(folder, item.text()))
                if path not in reasons:
                    continue
                if hasattr(item, 'set_track_suffix'):
                    item.set_track_suffix('.mkv')
                else:
                    item.video_suffix = '.mkv'
                    item.setText(str(Path(item.text()).with_suffix('.mkv')))
                item.setToolTip(reasons[path])
                item.container_hint = True
        table.viewport().update()
