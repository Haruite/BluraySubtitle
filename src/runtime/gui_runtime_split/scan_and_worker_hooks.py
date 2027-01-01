"""Asynchronous SP-table scan lifecycle for ``BluraySubtitleGUI``.

``refresh_sp_table`` first builds a complete synchronous table3 and then calls
``_start_sp_table_scan`` once. The worker reads the captured row paths without
touching widgets and emits classification and default track-selection results.
The GUI thread applies those results row by row. Only after every result is
applied does ``_on_sp_table_scan_finished`` recompute dependent output names and
mark the scan ready. QThread cleanup happens last and may resume one Remux or
BDMV Encode click that ``main`` queued while the scan was active.
"""
import os
import threading
from typing import Optional

from PyQt6.QtCore import QSignalBlocker, QTimer, QThread, Qt
from PyQt6.QtWidgets import QTableWidget, QTableWidgetItem, QToolButton

from src.core import ENCODE_SP_LABELS
from src.bdmv.auto_selection import bonus_category, short_first_play
from src.runtime.gui_runtime_classes.custom_table_widget import READ_ONLY_HINT_ROLE, StyledComboBox
from src.runtime.gui_runtime_classes.scan_progress_dialog import ScanProgressDialog
from src.runtime.gui_runtime_classes.sp_table_items import SP_STANDALONE_TRACKS_ROLE, SpSelectionItem
from src.runtime.gui_runtime_classes.sp_table_scan_worker import SpTableScanWorker
from src.exports.utils import parse_time_to_seconds, print_exc_terminal
from src.runtime.sp import SpEntry
from src.runtime.sp_scan import clip_durations, has_output_tracks, movie_commentary_target
from src.runtime.gui_runtime_classes.disc_table_widget import selected_playlist_paths
from .gui_base import BluraySubtitleGuiBase


class ScanWorkerHooksMixin(BluraySubtitleGuiBase):
    def _dismiss_sp_scan_progress_ui(self):
        """Close SP table scan progress UI and clear refs (safe when restarting or early-exiting a scan)."""
        dialog = getattr(self, '_sp_scan_progress_dialog', None)
        if dialog is not None and dialog is not getattr(self, '_bdmv_load_dialog', None):
            dialog.finish()
        self._sp_scan_progress_dialog = None
        self._sp_scan_progress_done = 0

    def _on_sp_scan_thread_finished(self):
        """Release the scan thread after all of its queued results are applied."""
        finished_thread = self.sender()
        if getattr(self, '_sp_scan_thread', None) is not finished_thread:
            return
        pending_function_id = getattr(self, '_sp_scan_pending_function_id', None)
        scan_completed = bool(getattr(self, '_sp_scan_completed', False))
        load_dialog = getattr(self, '_bdmv_load_dialog', None)
        disc_load = load_dialog is not None and getattr(self, '_sp_scan_progress_dialog', None) is load_dialog
        scan_error = getattr(self, '_sp_scan_error', '')
        if disc_load and self._sp_scan_cancel_event.is_set() and not self._close_pending:
            self._bdmv_source_state_path = ''
            self._clear_bdmv_tables()
            scan_error = ''
        self._sp_scan_in_progress = False
        self._dismiss_sp_scan_progress_ui()
        self._sp_scan_cancel_event = None
        self._sp_scan_thread = None
        self._sp_scan_worker = None
        if disc_load:
            if scan_completed and not self._close_pending and not self._bdmv_load_cancel_event.is_set():
                load_dialog.bar.setRange(0, 0)
                load_dialog.setLabelText(self.t('Updating SP output names'))
                self._run_bdmv_table_updates(self._build_sp_output_names())
            else:
                self._finish_bdmv_load(scan_error)
        elif scan_error and not self._close_pending:
            self._show_error_dialog(scan_error)
        if pending_function_id in (3, 4):
            self._sp_scan_pending_function_id = None
            self._reset_exe_button()
            if (
                    scan_completed
                    and not bool(getattr(self, '_close_pending', False))
                    and self.get_selected_function_id() == pending_function_id
            ):
                QTimer.singleShot(0, self.main)

    def _on_retired_sp_scan_thread_finished(self):
        """Release a canceled scan only after its worker thread has actually stopped."""
        finished_thread = self.sender()
        retired_scans = getattr(self, '_retired_sp_scans', None)
        if not isinstance(retired_scans, list):
            return
        self._retired_sp_scans = [
            (thread, worker)
            for thread, worker in retired_scans
            if thread is not finished_thread
        ]

    def _retire_sp_table_scan(self):
        """Invalidate and cancel the current scan while retaining its QObjects until thread exit."""
        cancel_event = getattr(self, '_sp_scan_cancel_event', None)
        if isinstance(cancel_event, threading.Event):
            cancel_event.set()

        thread = getattr(self, '_sp_scan_thread', None)
        worker = getattr(self, '_sp_scan_worker', None)
        self._sp_scan_cancel_event = None
        self._sp_scan_thread = None
        self._sp_scan_worker = None
        self._sp_scan_in_progress = False
        self._dismiss_sp_scan_progress_ui()

        if isinstance(thread, QThread) and thread.isRunning():
            retired_scans = getattr(self, '_retired_sp_scans', None)
            if not isinstance(retired_scans, list):
                retired_scans = []
                self._retired_sp_scans = retired_scans
            retired_scans.append((thread, worker))
            thread.finished.connect(self._on_retired_sp_scan_thread_finished)
            thread.requestInterruption()
            thread.quit()

        if getattr(self, '_sp_scan_pending_function_id', None) in (3, 4):
            self._sp_scan_pending_function_id = None
            self._reset_exe_button()

    def _update_exe_button_progress(self, value: Optional[int] = None, text: Optional[str] = None):
        if not hasattr(self, 'exe_button') or not self.exe_button:
            return
        if not hasattr(self, '_exe_button_default_text'):
            self._exe_button_default_text = self.exe_button.text()
        if value is not None:
            self._exe_button_progress_value = int(value)
        if text is not None:
            self._exe_button_progress_text = self.t(str(text))

        v = int(getattr(self, '_exe_button_progress_value', 0) or 0)
        t = str(getattr(self, '_exe_button_progress_text', '') or '').strip()
        cancellable = getattr(self, '_current_cancel_event', None) is not None and t != self.t('Canceling...')
        self.exe_button.show_progress(v, t, self._theme_mode, self.t('(click to cancel)') if cancellable else '')

    def _on_exe_button_progress_value(self, value: int):
        self._update_exe_button_progress(value=value)

    def _on_exe_button_progress_text(self, text: str):
        self._update_exe_button_progress(text=text)

    def _reset_exe_button(self):
        if not hasattr(self, 'exe_button') or not self.exe_button:
            return
        self.exe_button.task = None
        diy = self.get_selected_function_id() == 5
        default_text = self.t("Start Blu-ray DIY") if diy else getattr(self, '_exe_button_default_text', None)
        if default_text:
            self.exe_button.setText(default_text)
        self.exe_button.setStyleSheet('')
        if diy:
            self.diy_page.author.update_button()
        else:
            self.exe_button.setEnabled(True)

    def _show_bottom_message(self, text: str, duration_ms: int = 10000):
        if not hasattr(self, 'bottom_message_label') or not self.bottom_message_label:
            return

        self._bottom_message_text = self.t(text)
        self._bottom_message_remaining = duration_ms // 1000

        self.bottom_message_label.setText(f"{self._bottom_message_text} ({self._bottom_message_remaining}s)")
        self.bottom_message_label.setVisible(True)

        if not hasattr(self, '_bottom_message_timer') or not self._bottom_message_timer:
            self._bottom_message_timer = QTimer(self)
            self._bottom_message_timer.setInterval(1000)

            def update_countdown():
                self._bottom_message_remaining -= 1
                if self._bottom_message_remaining <= 0:
                    self.bottom_message_label.setVisible(False)
                    self.bottom_message_label.setText('')
                    self._bottom_message_timer.stop()
                else:
                    self.bottom_message_label.setText(
                        f"{self._bottom_message_text} ({self._bottom_message_remaining}s)")

            self._bottom_message_timer.timeout.connect(update_countdown)

        self._bottom_message_timer.stop()
        self._bottom_message_timer.start()

    def _start_sp_table_scan(self):
        """Replace the previous scan with one snapshot of the completed table3.

        The synchronous refresh must finish adding, removing, and ordering rows
        before this method is called. The worker receives only paths, row
        indexes, stable track keys, and row state captured here. Starting
        a task must never call this method because that would invalidate the GUI
        snapshot that the task is about to execute.
        """
        if bool(getattr(self, '_close_pending', False)):
            return
        # The click applied to a replaced table snapshot must not resume after
        # its old scan finishes. Retaining the old worker prevents PyQt from
        # deleting a QObject whose run() method is still executing.
        self._retire_sp_table_scan()

        bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
        mpls_col = ENCODE_SP_LABELS.index('mpls_file')
        m2ts_col = ENCODE_SP_LABELS.index('m2ts_file')
        rows: list[dict[str, object]] = []
        for r in range(self.table3.rowCount()):
            try:
                bdmv_index = int(self.table3.item(r, bdmv_col).text().strip())
            except Exception:
                continue
            stream_dir = self._get_stream_dir_for_bdmv_index(bdmv_index)
            playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
            mpls_file = self.table3.item(r, mpls_col).text().strip() if self.table3.item(r, mpls_col) else ''
            mpls_path = os.path.normpath(os.path.join(playlist_dir, mpls_file)) if playlist_dir and mpls_file else ''
            m2ts_text = self.table3.item(r, m2ts_col).text().strip() if self.table3.item(r, m2ts_col) else ''
            m2ts_files = self._split_m2ts_files(m2ts_text)
            m2ts_files_unique = list(dict.fromkeys([os.path.basename(x) for x in m2ts_files if x]))
            m2ts_paths = [os.path.normpath(os.path.join(stream_dir, f)) for f in
                          m2ts_files_unique] if stream_dir else []
            output = self.table3.item(r, ENCODE_SP_LABELS.index('output_name'))
            entry = {'bdmv_index': bdmv_index, 'mpls_file': mpls_file, 'm2ts_file': ','.join(m2ts_files),
                     'output_name': '', 'notice': hasattr(output, 'notice')}
            sp_key = SpEntry.from_mapping(entry).track_key
            sel_item = self.table3.item(r, ENCODE_SP_LABELS.index('select'))
            force_disabled = not sel_item or sel_item.scan_disabled
            # Skip truly empty rows to avoid unnecessary scan/progress popup.
            if (not force_disabled) and (not mpls_path) and (not m2ts_paths):
                continue
            source = self.table1.playlists(bdmv_index - 1)
            name = os.path.splitext(mpls_file)[0]
            note = getattr(source, 'playlist_notes', {}).get(mpls_file)
            duration = self.table3.item(r, ENCODE_SP_LABELS.index('duration'))
            seconds = parse_time_to_seconds(duration.text()) if duration else 0
            # Explicit menu titles, chapter windows and track attachments take
            # precedence over generic video samples and startup heuristics.
            protected = bool(getattr(output, 'variant', None) or hasattr(output, 'menu_chapters')
                             or hasattr(output, 'notice') or hasattr(output, 'angle_part')
                             or note and note.has_sp_metadata)
            duplicate = bool(note and note.identical_to)
            startup = short_first_play(name, seconds, getattr(source, 'first_play', ()))
            row = {'row': r, 'm2ts_paths': m2ts_paths, 'mpls_path': mpls_path, 'sp_key': sp_key,
                   'force_disabled': force_disabled, 'duration': seconds, 'protected': protected,
                   'startup': startup and not protected, 'duplicate': duplicate}
            # The title catalog can list unused trailer slots filled with black padding.
            if (note and note.content == 'Promotional video' and len(m2ts_paths) == 1
                    and len(note.titles) == 1 and not note.titles[0].preview
                    and any(play and label == note.titles[0].text for label, play in note.sources)):
                row['check_padding'] = True
            if sel_item is not None:
                row['disc_root'] = sel_item.disc_root
                row['track_choices'] = sel_item.track_choices
                if not mpls_path and sel_item.clip_tracks is not None:
                    row['clip_tracks'] = sel_item.clip_tracks
            rows.append(row)
            playlist = self._loaded_playlist(mpls_path) if mpls_path else None
            if playlist is not None:
                row['mpls_tracks'] = playlist.tracks
                longest = max(playlist.chapter.timeline.items, key=lambda part: part.end - part.start, default=None)
                if longest:
                    row['representative'] = os.path.join(stream_dir, longest.stem + '.m2ts')
                if not protected and (0 < seconds <= 75 or len(m2ts_paths) > 4):
                    row['durations'] = clip_durations(stream_dir, playlist.chapter.timeline.items)
                elif not protected and len(m2ts_paths) == 1:
                    row['notice_chapter'] = playlist.chapter

        if not rows:
            self._sp_scan_worker = None
            self._sp_scan_in_progress = False
            self._sp_scan_completed = True
            self._sp_scan_error = ''
            return

        label = self.t('Scanning bonus feature tracks...')
        progress_dialog = self._bdmv_load_dialog
        if progress_dialog is None:
            progress_dialog = ScanProgressDialog(self, label)
            self._apply_window_opacity(progress_dialog)
        else:
            progress_dialog.setLabelText(label)
            progress_dialog.set_cancel_enabled(True)
        progress_dialog.bar.setRange(0, len(rows))
        progress_dialog.bar.setValue(0)

        cancel_event = self._bdmv_load_cancel_event or threading.Event()
        self._sp_scan_cancel_event = cancel_event
        self._sp_scan_progress_dialog = progress_dialog
        self._sp_scan_progress_done = 0
        thread = QThread(self)
        worker = SpTableScanWorker(rows, cancel_event, self._app_config.disc_selection, self.table1.ocr_threshold,
                                   naming_details=self.table1.filenames.needs_stream_samples(extras=True),
                                   samples=self._sp_stream_samples, pictures=self._sp_picture_results)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.result.connect(self._on_sp_table_scan_result)
        self._sp_scan_in_progress = True
        self._sp_scan_completed = False
        self._sp_scan_error = ''
        # Let the GUI consume all results before quitting and deleting the sender.
        worker.finished.connect(self._on_sp_table_scan_finished)
        worker.finished.connect(thread.quit, Qt.ConnectionType.QueuedConnection)
        worker.canceled.connect(thread.quit, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._on_sp_table_scan_failed)
        worker.failed.connect(thread.quit, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_sp_scan_thread_finished)
        thread.finished.connect(thread.deleteLater)
        self._sp_scan_thread = thread
        self._sp_scan_worker = worker
        thread.start()

    def _on_sp_table_scan_failed(self, error: str):
        sender = self.sender()
        if sender is None or self._sp_scan_worker is not sender:
            return
        self._sp_scan_error = str(error or self.t('SP track scan failed; refresh the source before starting the task'))

    def _on_sp_table_scan_result(self, row: int, disabled: bool, special: str, payload: object):
        """Apply one result from the current worker without probing media again.

        Worker identity prevents a canceled/replaced scan from modifying the new
        table. The supplied track selection is already the result of the media
        probe and is stored directly under the row's stable SP key.
        """
        sender = self.sender()
        if (sender is None or self._sp_scan_worker is not sender or self._close_pending
                or self._sp_scan_cancel_event.is_set()):
            return
        try:
            sel_col = ENCODE_SP_LABELS.index('select')
            type_col = ENCODE_SP_LABELS.index('m2ts_type')
            out_col = ENCODE_SP_LABELS.index('output_name')
            tracks_col = ENCODE_SP_LABELS.index('tracks')
        except Exception:
            return
        if row < 0 or row >= self.table3.rowCount():
            return
        sel_item = self.table3.item(row, sel_col)
        if not isinstance(sel_item, SpSelectionItem):
            return
        selection_default = None
        sp_key = ''
        tracks_payload = {}
        available_tracks = {}
        m2ts_type = ''
        video_only = False
        allow_tracks_when_disabled = False
        standalone_tracks = None
        if isinstance(payload, dict):
            selection_default = payload.get('selection_default')
            sp_key = str(payload.get('sp_key') or '').strip()
            tracks_payload = payload.get('tracks') or {}
            available_tracks = payload.get('available_tracks') or {}
            m2ts_type = str(payload.get('m2ts_type') or '').strip()
            video_only = bool(payload.get('video_only') or False)
            allow_tracks_when_disabled = bool(payload.get('allow_tracks_when_disabled') or False)
            standalone_tracks = payload.get('standalone_tracks')
        try:
            self._updating_sp_table = True
            sel_item.scan_disabled = disabled
            sel_item.no_tracks = False
            sel_item.track_choices = None
            sel_item.uncovered_default = None
            out_item = self.table3.item(row, out_col)
            if disabled:
                if selection_default:
                    sel_item.set_default(*selection_default)
                sel_item.apply_selection(None)
            elif isinstance(payload, dict):
                volume = int(self.table3.item(row, ENCODE_SP_LABELS.index('bdmv_index')).text())
                filename = self.table3.item(row, ENCODE_SP_LABELS.index('mpls_file')).text()
                source = self.table1.playlists(volume - 1)
                note = source.playlist_notes.get(filename)
                category = bonus_category(
                    note, payload.get('content'), special, payload.get('classified_type') or m2ts_type,
                    variant=getattr(out_item, 'variant', None),
                    segment=hasattr(out_item, 'menu_chapters') or hasattr(out_item, 'notice'),
                    startup=payload.get('startup'), threshold=self.table1.ocr_threshold,
                )
                if not filename and sel_item.category == 'interactive':
                    # A clip probe sees only the audio, not the owning menu SubPath.
                    category = sel_item.category
                if hasattr(out_item, 'angle_part'):
                    category = ''
                if category == 'commentary' and note and self._is_movie_mode(volume):
                    root = self._get_disc_root_for_bdmv_index(volume)
                    mains = {os.path.basename(path) for path in selected_playlist_paths(source, root)}
                    movies = {name: item.playlist for name, item in source.playlist_notes.items()
                              if name in mains and item.chapter.angle == note.chapter.angle}
                    out_item.commentary_main = movie_commentary_target(note.playlist, movies)
                sel_item.classify(category, self._app_config.disc_selection, payload['duration'])
            if out_item:
                out_item.content = payload.get('content') if isinstance(payload, dict) else None
                out_item.setData(Qt.ItemDataRole.UserRole + 2, str(special or ''))
                selected = sel_item.checkState() == Qt.CheckState.Checked
                out_item.setData(
                    READ_ONLY_HINT_ROLE, 'Select this item first.' if not disabled and not selected else None,
                )
                if not selected:
                    out_item.setFlags(out_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    out_item.setText('')
            type_item = self.table3.item(row, type_col)
            if not type_item:
                type_item = QTableWidgetItem('')
                self.table3.setItem(row, type_col, type_item)
            type_item.setText(m2ts_type)
            type_item.setData(Qt.ItemDataRole.UserRole, video_only)
            type_item.setData(SP_STANDALONE_TRACKS_ROLE, standalone_tracks)
            btn_tracks = self.table3.cellWidget(row, tracks_col)
            if isinstance(btn_tracks, QToolButton):
                btn_tracks.setEnabled((not disabled) or allow_tracks_when_disabled)
            # Preview the source independently of the output checkboxes and track filters.
            sel_item.playback_source = ''
            if (not disabled and not special and isinstance(payload, dict)
                    and payload.get('classified_type') in ('video', 'audio_only', 'audio_with_subtitle')):
                sel_item.playback_source = payload['source_path']
            try:
                select_all = bool(
                    getattr(self, 'select_all_tracks_checkbox', None) and self.select_all_tracks_checkbox.isChecked())
                if sp_key and isinstance(tracks_payload, dict) and (not disabled):
                    # Do not call the MPLS default-selection path here. Besides
                    # repeating expensive work in the GUI thread, a second probe
                    # can fail independently and leave a visible selected row
                    # without the configuration already produced by the worker.
                    cfg = getattr(self, '_track_selection_config', None)
                    if not isinstance(cfg, dict):
                        self._track_selection_config = {}
                        cfg = self._track_selection_config
                    available_config = getattr(self, '_available_track_selection_config', None)
                    if not isinstance(available_config, dict):
                        available_config = {}
                        self._available_track_selection_config = available_config
                    available_snapshot = {kind: list(ids) for kind, ids in available_tracks.items()}
                    available_config[sp_key] = available_snapshot
                    path = os.path.normcase(os.path.abspath(payload['source_path']))
                    if hasattr(out_item, 'notice'):
                        # The feature's subtitles can be absent, or contain just a clear event on this card.
                        path = (path, 'notice')
                        tracks_payload = dict(tracks_payload, subtitle=[])
                    manual = self._manual_sp_tracks.get(path)
                    if manual:
                        previous, languages, conversion, delays = manual
                        self._track_delay_config[sp_key] = dict(delays)
                        self._track_language_config[sp_key] = dict(languages)
                        self._track_lossless_audio_config[sp_key] = dict(conversion)
                    else:
                        previous = tracks_payload
                        self._track_language_config.pop(sp_key, None)
                        self._track_delay_config.pop(sp_key, None)
                        self._track_lossless_audio_config.pop(sp_key, None)
                    chosen = available_snapshot if select_all else previous
                    cfg[sp_key] = {kind: list(values) for kind, values in chosen.items() if kind != 'enhancement'}
                    media = not special and m2ts_type != 'igs_menu'
                    sel_item.media_key = sp_key if media else ''
                    if media and not manual and not sel_item.exclusion:
                        options = self._app_config.disc_selection
                        if not has_output_tracks(payload['has_audio'], chosen, sel_item.category, options, select_all=select_all):
                            sel_item.set_default(False, 'No matching tracks under the current filters.')
                    if sel_item.default_selected and hasattr(out_item, 'commentary_main'):
                        sel_item.default_reason = (
                            'The selected commentary tracks are added to the matching movie.' if out_item.commentary_main
                            else 'No unique movie timeline matches this commentary. It is exported separately.'
                        )
            except Exception as error:
                self._sp_scan_error = str(error)
                print_exc_terminal()
        finally:
            self._updating_sp_table = False
        if self._sp_scan_progress_dialog is not None:
            self._sp_scan_progress_done += 1
            self._sp_scan_progress_dialog.bar.setValue(self._sp_scan_progress_done)
        if not bool(getattr(self, '_sp_scan_in_progress', False)):
            try:
                self._recompute_sp_output_names()
            except Exception:
                pass

    def _refresh_encode_device_columns(self) -> None:
        if self.get_selected_function_id() != 4:
            return
        for table in (self.table2, self.table3):
            self._apply_encode_device_column_visibility(table)
            if self.encode_device_controls.gpu_enabled:
                for row in range(table.rowCount()):
                    self._update_encode_device_cell(table, row)
            self._resize_table_columns_for_language(table)
        self._refresh_table_descriptions()
        self._refresh_media_names()

    def _encode_row_source_key(self, table: QTableWidget, row: int) -> tuple[str, ...] | None:
        labels = table.property('columnKeys') or ()
        if 'bdmv_index' not in labels:
            source = self._get_remux_source_path_from_table2_row(row)
            if source:
                return (self._encode_input_mode, os.path.normcase(os.path.abspath(source)))
        elif table is self.table3:
            entry = SpEntry.from_mapping(self._table3_get_sp_entry_for_row(row))
            if entry.bdmv_root and (entry.mpls_file or entry.m2ts_files):
                return ('sp', entry.track_key, entry.m2ts_file_detail)
        else:
            disc = table.item(row, labels.index('bdmv_index'))
            if disc is not None and (playlist := disc.data(Qt.ItemDataRole.UserRole)):
                if not os.path.isabs(playlist):
                    playlist = os.path.join(self._get_disc_root_for_bdmv_index(disc.text()), playlist)
                detail = table.item(row, labels.index('m2ts_file_detail'))
                return ('main', os.path.normcase(os.path.normpath(playlist)), detail.text() if detail else '')
        return None

    def _is_independent_sp_video_row(self, row: int) -> bool:
        labels = self.table3.property('columnKeys') or ()
        if 'video_encode_device' not in labels:
            return False
        selection = self.table3.item(row, labels.index('select'))
        output = self.table3.item(row, labels.index('output_name'))
        return bool(
            selection is not None and selection.flags() & Qt.ItemFlag.ItemIsEnabled
            and selection.checkState() == Qt.CheckState.Checked
            and output is not None and output.flags() & Qt.ItemFlag.ItemIsEditable
            and output.text().strip().lower().endswith(('.mkv', '.mp4'))
        )

    def _update_encode_device_cell(self, table: QTableWidget, row: int) -> None:
        labels = table.property('columnKeys') or ()
        if 'video_encode_device' not in labels or not self.encode_device_controls.gpu_enabled:
            return
        column = labels.index('video_encode_device')
        if (table is self.table3 and not self._is_independent_sp_video_row(row)
                or table is self.table2 and self._encode_input_mode != 'bdmv'
                and (not (source := self._get_remux_source_path_from_table2_row(row))
                     or source.lower().endswith('.mka'))):
            if table.cellWidget(row, column) is not None:
                table.removeCellWidget(row, column)
            return
        identity = self._encode_row_source_key(table, row)

        combo = table.cellWidget(row, column)
        new_combo = combo is None
        if new_combo:
            combo = StyledComboBox(table)
            combo.setProperty('encodeDeviceName', True)

            def remember_choice():
                if combo.encode_source_key is not None and combo.currentData() is not None:
                    self._encode_device_by_source[combo.encode_source_key] = combo.currentData()
                    self._refresh_media_names()

            combo.currentIndexChanged.connect(remember_choice)
        previous = self._encode_device_by_source.get(identity)
        if previous is None and getattr(combo, 'encode_source_key', None) == identity:
            previous = combo.currentData()
        combo.encode_source_key = identity
        with QSignalBlocker(combo):
            combo.clear()
            for key, caption in self.encode_device_controls.enabled_devices():
                combo.addItem(caption, key)
            combo.setCurrentIndex(max(0, combo.findData(previous)))
        if new_combo:
            table.setCellWidget(row, column, combo)
            if table is self.table3:
                table.setColumnWidth(column, max(table.columnWidth(column), combo.sizeHint().width()))

    def ensure_encode_row_widgets(self, row_index: int, table: QTableWidget | None = None):
        if self.get_selected_function_id() != 4:
            return
        table = self.table2 if table is None else table
        labels = table.property('columnKeys') or ()
        if 'vpy_path' not in labels:
            return
        self._update_encode_device_cell(table, row_index)
        vpy_col = labels.index('vpy_path')
        if table.cellWidget(row_index, vpy_col) is None:
            table.setCellWidget(row_index, vpy_col, self.create_vpy_path_widget(parent=table))
        self._sync_encode_row_vpy(table, row_index)

        is_sp = table is self.table3
        actions = (
            (
                'edit_vpy', 'edit', 'Edit the VPy script with the default associated application.',
                self.on_edit_sp_vpy_clicked if is_sp else self.on_edit_vpy_clicked,
            ),
            (
                'preview_script', 'preview', 'Preview the VPy script with VSEdit.',
                self.on_preview_sp_scripts_clicked if is_sp else self.on_preview_script_clicked,
            ),
        )
        for key, label, tooltip, handler in actions:
            column = labels.index(key)
            if table.cellWidget(row_index, column) is None:
                button = QToolButton(table)
                button.setText(self.t(label))
                button.setProperty('toolTipSource', tooltip)
                button.setToolTip(self.t(tooltip))
                button.clicked.connect(handler)
                table.setCellWidget(row_index, column, button)
