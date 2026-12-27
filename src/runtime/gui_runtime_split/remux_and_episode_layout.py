"""Disc loading, episode tables and Remux task capture."""
import copy
import os
import threading
import traceback
from collections.abc import Generator
from functools import partial
from time import monotonic

from PyQt6.QtCore import Qt, QSignalBlocker, QTimer, QThread, QObject, QModelIndex
from PyQt6.QtWidgets import QTableWidget, QToolButton, QTableWidgetItem, \
    QAbstractItemView

from src.bdmv.episodes import episode_plan
from src.core import disc_files
from src.core import BDMV_LABELS, \
    ENCODE_LABELS, \
    REMUX_LABELS, CURRENT_UI_LANGUAGE, MPLS_INFO_LABELS, MPLS_INFO_TRACKS_LABELS
from src.exports.utils import get_time_str
from src.runtime.gui_runtime_classes.media_names import disc_track_names
from src.runtime.gui_runtime_classes.custom_table_widget import SelectionTableWidget, StyledComboBox
from src.runtime.gui_runtime_classes.disc_scan_worker import DiscPlaylists, DiscScanWorker, PlaylistInventory
from src.runtime.gui_runtime_classes.disc_table_widget import (
    DiscTypeWidget, playlist_notes, selected_playlist_paths,
)
from src.runtime.gui_runtime_classes.remux_worker import RemuxWorker
from src.runtime.gui_runtime_classes.scan_progress_dialog import ScanProgressDialog
from src.runtime.output_files import validate_output_directory
from src.runtime.remux import RemuxRequest, mkv_output_name, validate_remux_tools
from src.runtime.sp import SpEntry
from src.runtime.track_files import MuxRequest, check_demux_bases
from .gui_base import BluraySubtitleGuiBase


def _choose_angle(gui, note, index):
    """Switch just this playlist. Keep chapter controls, time edits and user output names."""
    path = os.path.normpath(note.chapter.file_path)
    inventory = gui._bdmv_inventory[gui._bdmv_root_from_mpls_path(path)]
    playlist = inventory.playlists[path].for_angle(index + 1)
    inventory.playlists[path] = playlist
    note.chapter = playlist.chapter
    labels = gui._table2_labels_for_current_mode()
    gui._refresh_table2_m2ts_duration_from_widgets(labels)
    gui.refresh_sp_table(gui._last_configuration_34)


class RemuxEpisodeLayoutMixin(BluraySubtitleGuiBase):
    def _bdmv_index_for_table1_folder_norm(self, folder_norm: str) -> int:
        try:
            fn = os.path.normpath(str(folder_norm or ''))
            for r in range(self.table1.rowCount()):
                it = self.table1.item(r, 0)
                if not it or not str(it.text() or '').strip():
                    continue
                if os.path.normpath(it.text().strip()) == fn:
                    return int(r + 1)
        except Exception:
            pass
        return 0

    def _bdmv_to_first_main_mpls_from_table1(self) -> dict[int, str]:
        """table1 row order -> first selected main mpls (no ext) for that disc; matches bdmv_index column."""
        out: dict[int, str] = {}
        try:
            selected = self.get_selected_mpls_no_ext()
            for r in range(self.table1.rowCount()):
                it = self.table1.item(r, 0)
                if not it or not str(it.text() or '').strip():
                    continue
                root = os.path.normpath(it.text().strip())
                bi = int(r + 1)
                for folder, m in selected:
                    if os.path.normpath(str(folder)) == root:
                        out[bi] = str(m).strip()
                        break
        except Exception:
            pass
        return out

    def _get_remux_source_path_from_table2_row(self, row_index: int) -> str:
        labels = self.table2.property('columnKeys') or ()
        if 'output_name' not in labels:
            return ''
        out_col = labels.index('output_name')
        item = self.table2.item(row_index, out_col)
        if item:
            data = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, str) and data:
                return os.path.normpath(data)
        if self._encode_input_mode == 'remux' and hasattr(self, 'remux_folder_path'):
            folder = self._normalize_path_input(self.remux_folder_path.text())
            if folder and item and item.text().strip():
                return os.path.normpath(os.path.join(folder, item.text().strip()))
        return ''

    def _get_selected_main_mpls_paths(self) -> list[str]:
        out: list[str] = []
        for bdmv_index in range(self.table1.rowCount()):
            info = self.table1.playlists(bdmv_index)
            if not isinstance(info, QTableWidget):
                continue
            root_item = self.table1.item(bdmv_index, 0)
            root = root_item.text().strip() if root_item and root_item.text() else ''
            if not root or root_item.checkState() != Qt.CheckState.Checked:
                continue
            out.extend(selected_playlist_paths(info, root))
        return out

    def _resync_episode_tables_from_main_mpls_selection(self, *, changed_path: str = '', changed_disc: str = '') -> None:
        """Rebuild changed playlists while retaining complete edited ranges on the others."""
        if self.get_selected_function_id() not in (1, 2, 3, 4):
            return
        self._sync_output_folder()
        inputs = self._collect_config_inputs()
        existing = set(inputs['row_mpls'].values())
        rebuild = {path for folder, path in inputs['selected_mpls']
                   if path not in existing or path == changed_path or folder == changed_disc}
        self.on_configuration(self._disc_episode_configuration(inputs, rebuild=rebuild))

    def _align_output_rows_to_selected_discs(self) -> None:
        """Keep edited output cells with their source before regenerating names."""
        labels = ENCODE_LABELS if self.get_selected_function_id() == 4 else REMUX_LABELS
        bdmv_col = labels.index('bdmv_index')
        selected = self.get_selected_mpls_no_ext()
        selected_order = {os.path.normpath(path): index for index, (_, path) in enumerate(selected)}
        disc_indices = {os.path.normpath(path): self._bdmv_index_for_table1_folder_norm(folder)
                        for folder, path in selected}
        retained = []
        for row in reversed(range(self.table2.rowCount())):
            item = self.table2.item(row, bdmv_col)
            source = str(item.data(Qt.ItemDataRole.UserRole) or '') if item else ''
            key = os.path.normpath(source) if source else ''
            if key not in selected_order:
                self.table1.remember_episode_name(self.table2.item(row, labels.index('output_name')))
                self.table2.removeRow(row)
                continue
            item.setText(str(disc_indices[key]))
            retained.append((selected_order[key], row, item))
        for target, (_, _, item) in enumerate(sorted(retained, key=lambda entry: entry[:2])):
            source = item.row()
            if source != target:
                self.table2.model().moveRows(QModelIndex(), source, 1, QModelIndex(), target)

    def on_disc_table_changed(self) -> None:
        """Rebuild derived outputs from the visible disc selection and order."""
        if self.get_selected_function_id() == 5:
            self.diy_page.author.refresh_output()
            self.diy_page._invalidate()
            return
        if getattr(self, '_disc_refresh_active', False):
            self._disc_refresh_pending = True
            return
        self._disc_refresh_active = True
        try:
            self.altered = True
            self._retire_sp_table_scan()
            function_id = self.get_selected_function_id()
            if function_id in (3, 4):
                self._align_output_rows_to_selected_discs()
                self._refresh_track_selection_config_for_selected_main()
            if function_id in (1, 2, 3, 4):
                self._resync_episode_tables_from_main_mpls_selection()
        finally:
            self._disc_refresh_active = False
            # Busy-dialog updates can deliver another checkbox or sort event.
            # Rebuild once more from the final state after the outer refresh.
            if getattr(self, '_disc_refresh_pending', False):
                self._disc_refresh_pending = False
                QTimer.singleShot(0, self.on_disc_table_changed)

    def _table1_bluray_folder_order(self) -> list[str]:
        out: list[str] = []
        try:
            for r in range(self.table1.rowCount()):
                it = self.table1.item(r, 0)
                if it and str(it.text() or '').strip():
                    out.append(os.path.normpath(it.text().strip()))
        except Exception:
            pass
        return out

    def _update_main_row_play_button(self):
        subtitle = self.match_panels[1].has_selection()
        for bdmv_index in range(self.table1.rowCount()):
            info: QTableWidget = self.table1.playlists(bdmv_index)
            if not info:
                continue
            for mpls_index in range(info.rowCount()):
                main_btn: QToolButton = info.cellWidget(mpls_index, MPLS_INFO_LABELS.index('main'))
                if main_btn and main_btn.isChecked():
                    play_btn = info.cellWidget(mpls_index, MPLS_INFO_LABELS.index('play'))
                    if play_btn:
                        play_btn.setProperty('action', 'preview' if subtitle else 'play')
                        play_btn.setText(self.t('preview') if subtitle else self.t('play'))
                        info.resizeColumnsToContents()

    def on_bdmv_folder_path_change(self):
        if self._close_pending:
            return
        if self.get_selected_function_id() == 4 and self._encode_input_mode == 'bdmv':
            self._update_3d_controls(reset=True)
        self._bdmv_load_pending = True
        self._bdmv_load_replaced = self._bdmv_load_dialog is not None
        self._cancel_subtitle_folder_scan()
        if self._disc_scan_worker is not None:
            self._disc_scan_worker.cancel_event.set()
        elif self._bdmv_load_dialog is not None:
            if self._bdmv_table_updates is not None:
                self._bdmv_source_state_path = None
            self._retire_sp_table_scan()
            self._finish_bdmv_load()
        self._bdmv_load_timer.start()

    def _start_bdmv_load(self) -> None:
        if self._close_pending or self._disc_scan_worker is not None or self._bdmv_load_dialog is not None:
            return
        raw = self.bdmv_folder_path.text()
        path = self._normalize_path_input(raw)
        if raw.strip().startswith('file://') and path and path != raw.strip():
            with QSignalBlocker(self.bdmv_folder_path):
                self.bdmv_folder_path.setText(path)

        function_id = self.get_selected_function_id()
        self._retire_sp_table_scan()
        if function_id == 5:
            self._bdmv_load_pending = False
            self.diy_page.load_folder(path)
            return
        if function_id == 4 and self._encode_input_mode != 'bdmv':
            self._bdmv_load_pending = False
            return
        if not path:
            if function_id == 4:
                self._vpy_scope = None
            self._bdmv_load_pending = False
            self._bdmv_source_state_path = ''
            self._clear_bdmv_tables(keep_secondary_table=function_id in (1, 2))
            if function_id in (3, 4) and self.subtitle_folder_path.text().strip():
                self.on_subtitle_folder_path_change()
            return

        self._bdmv_load_replaced = False
        self._bdmv_load_dialog = ScanProgressDialog(self, self.t('Loading...'), self.t('Cancel'))
        self._bdmv_load_dialog.setLabelText(self.t('Scanning for Blu-ray discs...'))
        self._apply_window_opacity(self._bdmv_load_dialog)
        self._bdmv_load_dialog.cancel_requested.connect(self._cancel_bdmv_load)
        # The scan can finish inside Qt's animation timer. Return from that tick
        # before opening any modal dialog, including translation and error messages.
        self._bdmv_load_dialog.finished.connect(self._on_bdmv_progress_finished, Qt.ConnectionType.QueuedConnection)
        state_path = os.path.normcase(os.path.abspath(path))
        previous_order = self._table1_bluray_folder_order() if state_path == self._bdmv_source_state_path else []
        for table in (self.table1, self.table2, self.table3):
            table.setEnabled(False)
        worker = DiscScanWorker(
            path, function_id, self._app_config.startup.episode_mode, previous_order, self,
            player=self._app_config.player, episode_seconds=self._get_approx_episode_duration_seconds(),
            bonus_episodes_as_sp=self._app_config.remux.bonus_episodes_as_sp,
            filter_blank_end_chapters=self._app_config.remux.filter_blank_end_chapters,
            naming_details=self._app_config.filenames.needs_stream_samples(),
        )
        self._disc_scan_worker = worker
        self._bdmv_load_cancel_event = worker.cancel_event
        worker.progress.connect(self._on_bdmv_scan_progress)
        worker.sources_found.connect(self._on_bdmv_sources_found)
        worker.playlists_ready.connect(self._on_bdmv_playlists_ready)
        worker.finished.connect(self._on_bdmv_scan_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _cancel_bdmv_load(self) -> None:
        cancel_event = self._bdmv_load_cancel_event
        if cancel_event is not None:
            cancel_event.set()
        self._bdmv_load_dialog.setLabelText(self.t('Canceling...'))
        self._bdmv_load_dialog.bar.setRange(0, 0)

    def _on_bdmv_scan_progress(self, text: str, disc: int, discs: int, completed: int, total: int) -> None:
        worker = self._disc_scan_worker
        if worker is not None and worker is self.sender() and not worker.cancel_event.is_set():
            dialog = self._bdmv_load_dialog
            label = self.t(text)
            if discs > 1:
                prefix = self.t('Disc {current}/{total}').format(current=disc, total=discs)
                label = f'{prefix} · {label}'
            dialog.setLabelText(f'{label} · {completed}/{total}' if total else label)
            dialog.bar.setRange(0, total)
            if total:
                dialog.bar.setValue(completed)

    def _on_bdmv_sources_found(self, sources: tuple[str, ...]) -> None:
        worker = self._disc_scan_worker
        if worker is None or worker is not self.sender() or worker.cancel_event.is_set():
            return
        state_path = os.path.normcase(os.path.abspath(worker.source_folder))
        function_id = worker.function_id

        def add_sources() -> Generator[None, None, None]:
            source_changed = state_path != self._bdmv_source_state_path
            self._bdmv_source_state_path = None
            previous_checks = {
                self.table1.item(row, 0).text(): self.table1.item(row, 0).checkState()
                for row in range(self.table1.rowCount()) if self.table1.item(row, 0)
            } if not source_changed else {}
            if source_changed or not sources:
                self._clear_bdmv_tables(keep_secondary_table=function_id in (1, 2))
            self.table1.setColumnCount(len(BDMV_LABELS))
            self._set_table_headers(self.table1, BDMV_LABELS)
            self.table1.episode_name_edits.clear()
            self.table1.sp_name_edits.clear()
            self.table1.clip_track_edits.clear()
            self.table1.setRowCount(0)
            self.table1.setRowCount(len(sources))
            self.table1.horizontalScrollBar().setValue(0)
            for row, source in enumerate(sources):
                source_item = QTableWidgetItem(os.path.normpath(source))
                source_item.setFlags(source_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                source_item.setCheckState(previous_checks.get(source_item.text(), Qt.CheckState.Checked))
                with QSignalBlocker(self.table1):
                    self.table1.add_disc(row, source_item)
                yield
            self._resize_table_columns_for_language(self.table1)

        self._run_bdmv_table_updates(add_sources())

    def _on_bdmv_playlists_ready(self, row: int, disc: DiscPlaylists) -> None:
        worker = self._disc_scan_worker
        if worker is not None and worker is self.sender() and not worker.cancel_event.is_set():
            self._run_bdmv_table_updates(self._build_disc_row(row, disc, worker.function_id))

    def _on_bdmv_scan_finished(self) -> None:
        worker = self.sender()
        if worker is None or worker is not self._disc_scan_worker:
            return
        self._disc_scan_worker = None
        current_path = self._normalize_path_input(self.bdmv_folder_path.text())
        self._bdmv_load_replaced |= (
            current_path != worker.source_folder or self.get_selected_function_id() != worker.function_id
            or (worker.function_id == 4 and self._encode_input_mode != 'bdmv')
        )
        if self._close_pending or self._bdmv_load_replaced:
            self._finish_bdmv_load()
            return
        error = self._bdmv_load_error or worker.error
        function_id = worker.function_id
        if worker.was_canceled or worker.cancel_event.is_set() or error:
            self._bdmv_source_state_path = ''
            self._clear_bdmv_tables(keep_secondary_table=function_id in (1, 2))
            self._finish_bdmv_load(error)
            return

        self._bdmv_load_dialog.bar.setRange(0, 0)
        self._bdmv_load_dialog.setLabelText(self.t('Updating table rows...'))
        inventory = worker.discs
        has_discs = bool(inventory)
        skipped_rows = worker.skipped_rows

        def apply_inventory() -> Generator[None, None, None]:
            # A small PLAYLIST can finish before the queued source reset even starts.
            self._bdmv_inventory = inventory
            self._sp_stream_samples.clear()
            self._sp_picture_results.clear()
            self._track_timing_cache.clear()
            # Queued playlist updates use the original row numbers, even if a later stream read failed.
            if skipped_rows and not has_discs:
                self._clear_bdmv_tables(keep_secondary_table=function_id in (1, 2))
            else:
                for row in reversed(skipped_rows):
                    self.table1.removeRow(row)
                    yield
            self._bdmv_source_state_path = os.path.normcase(os.path.abspath(current_path))
            if function_id in (3, 4):
                self._update_3d_controls()
            self._resize_table_columns_for_language(self.table1)
            self._scroll_table_to_primary_column(self.table1)
            self.table1.sync_selection()
            self.altered = True
            if has_discs and function_id in (3, 4):
                yield
                self._refresh_track_selection_config_for_selected_main()
                yield
                yield from self._build_remux_encode_tables_for_mode()
            elif function_id in (1, 2):
                self._bind_disc_files()
            if skipped_rows:
                message = self.t('Skipped unreadable discs ({count}). See the log for details.').format(
                    count=len(skipped_rows))
                self._show_bottom_message(message)

        self._run_bdmv_table_updates(apply_inventory())

    def _run_bdmv_table_updates(self, updates: Generator[None, None, None]) -> None:
        """Populate widgets in short turns so the scan dialog can paint and cancel."""
        if self._bdmv_table_updates is not None:
            # New results can arrive while the previous disc's rows are still being added.
            self._bdmv_table_update_queue.append(updates)
            return
        self._bdmv_table_updates = updates

        def apply_batch():
            if self._bdmv_table_updates is not updates:
                return
            if self._bdmv_load_cancel_event.is_set():
                if self._disc_scan_worker is None:
                    self._bdmv_source_state_path = ''
                    self._clear_bdmv_tables(keep_secondary_table=self.get_selected_function_id() in (1, 2))
                    self._finish_bdmv_load()
                return
            deadline = monotonic() + 0.012
            try:
                while self._bdmv_table_updates is updates and monotonic() < deadline:
                    next(updates)
            except StopIteration:
                if self._bdmv_table_updates is updates:
                    self._bdmv_table_updates = None
                    if self._bdmv_table_update_queue:
                        self._run_bdmv_table_updates(self._bdmv_table_update_queue.popleft())
                    elif self._disc_scan_worker is None and getattr(self, '_sp_scan_thread', None) is None:
                        self._finish_bdmv_load()
                return
            except Exception:
                if self._bdmv_table_updates is not updates:
                    return
                error = traceback.format_exc()
                if self._disc_scan_worker is not None:
                    self._bdmv_load_error = error
                    self._bdmv_load_cancel_event.set()
                else:
                    self._bdmv_source_state_path = ''
                    self._clear_bdmv_tables(keep_secondary_table=self.get_selected_function_id() in (1, 2))
                    self._finish_bdmv_load(error)
                return
            if self._bdmv_table_updates is updates:
                QTimer.singleShot(1, apply_batch)
            else:
                updates.close()

        QTimer.singleShot(0, apply_batch)

    def _finish_bdmv_load(self, error: str = '') -> None:
        self._bdmv_table_update_queue.clear()
        updates, self._bdmv_table_updates = self._bdmv_table_updates, None
        if updates is not None and not updates.gi_running:
            updates.close()
        dialog = self._bdmv_load_dialog
        if dialog is not None:
            if error and not self._close_pending and not self._bdmv_load_replaced:
                dialog.finished.connect(lambda: QTimer.singleShot(0, lambda: self._show_error_dialog(error)))
            dialog.finish()

    def _on_bdmv_progress_finished(self) -> None:
        self._bdmv_load_dialog = None
        self._bdmv_load_cancel_event = None
        self._bdmv_load_error = ''
        for table in (self.table1, self.table2, self.table3):
            table.setEnabled(True)
            if not self._bdmv_load_replaced:
                table.height_handle.fit_height()
        self._bdmv_load_pending = self._bdmv_load_replaced and not self._close_pending
        self._bdmv_load_replaced = False
        if self._bdmv_load_pending:
            self._bdmv_load_timer.start()
        elif (not self._close_pending and self.subtitle_folder_path.text().strip()
              and self._bdmv_source_state_path and self.get_selected_function_id() in (3, 4)):
            self.on_subtitle_folder_path_change()
        if not self._close_pending and not self._bdmv_load_pending:
            if self._bdmv_source_state_path and self.table1.filenames.translation.active:
                self._apply_filename_preferences()
            else:
                self._sync_output_folder()
        if self.get_selected_function_id() == 4 and not self._bdmv_load_pending:
            self._refresh_encode_vpy_bindings()

    def _loaded_playlist(self, path: str) -> PlaylistInventory | None:
        if not self._bdmv_inventory:
            return None
        path = os.path.normpath(path)
        root = self._bdmv_root_from_mpls_path(path)
        disc = self._bdmv_inventory.get(root)
        if disc is None or path not in disc.playlists:
            disc = self._bdmv_inventory.get(os.path.dirname(path))
        return disc.playlists.get(path) if disc is not None else None

    def _clear_bdmv_tables(self, *, keep_secondary_table: bool = False) -> None:
        self._bdmv_inventory = {}
        self.table1.translation_cache.clear()
        self._sp_stream_samples.clear()
        self._sp_picture_results.clear()
        self._update_3d_controls(reset=True)
        with QSignalBlocker(self.table1):
            self.table1.setRowCount(0)
        self.table1.sync_selection()
        if keep_secondary_table:
            # The matching panel owns the external files independently of the disc.
            self._bind_disc_files()
        else:
            self.table2.setRowCount(0)
        self.table3.setRowCount(0)
        self._last_configuration_34 = {}
        self._time_adjustments.clear()
        self._episode_subtitle_edits.clear()
        self._episode_folder_subtitles = ()
        self._last_config_inputs = {}
        self._chapter_combo_debounce.stop()
        self._pending_chapter_edit = None
        self._whole_main_match_track_info_by_main = {}
        self._available_track_selection_config = {}
        self._track_selection_config = {}
        self._manual_main_tracks = {}
        self._manual_sp_tracks = {}
        self._track_lossless_audio_config = {}
        self._track_language_config = {}
        self._track_delay_config = {}
        self._track_timing_cache.clear()
        self._sp_scan_completed = False
        self._sp_scan_error = ''
        self.altered = True

    def _build_disc_row(self, row: int, disc: DiscPlaylists, function_id: int) -> Generator[None, None, None]:
        info_headers = list(MPLS_INFO_TRACKS_LABELS if function_id in (3, 4, 5) else MPLS_INFO_LABELS)
        if function_id in (3, 4) and any(ch.angle_count > 1 for ch in disc.chapters.values()):
            info_headers.append('angle')
        chapter_label = self.t('view chapters')
        timing_label = self.t('view timing')
        main_label = self.t('main')
        play_label = self.t('play')
        track_label = self.t('view tracks') if function_id == 5 else self.t('edit tracks')
        source_path = disc.source_path
        table_widget = SelectionTableWidget()
        table_widget.setObjectName('playlistTable')
        # These annotations belong to the visible source and outlive the temporary scan inventory.
        table_widget.menu_titles = {}
        table_widget.episode_plans = {}
        table_widget.menu_playlist = disc.navigation.menu
        table_widget.first_play = disc.navigation.first_play
        table_widget.playlist_notes = {}
        table_widget.subpath_sources = {}
        for name, structure in disc.structures.items():
            for _, windows in structure.subpaths:
                for clip, *_ in windows:
                    table_widget.subpath_sources.setdefault(clip, set()).add(name)
        table_widget.episode_variant = disc.navigation.variant
        table_widget.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._set_compact_table(table_widget, row_height=20, header_height=20)
        table_widget.setColumnCount(len(info_headers))
        self._set_table_headers(table_widget, info_headers)
        table_widget.setRowCount(len(disc.chapters))
        table_widget.movie_ranges = {
            path[:-5]: (1, max(1, len(chapter.timeline.marks)) + 1)
            for path, chapter in disc.chapters.items()
        }
        size = QTableWidgetItem(disc.size)
        size.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table1.setItem(row, BDMV_LABELS.index('size'), size)
        source = DiscTypeWidget(disc, table_widget, self)
        self.table1.setCellWidget(row, BDMV_LABELS.index('disc_type'), source)
        self.table1.setCellWidget(row, BDMV_LABELS.index('info'), table_widget)
        if source.title_cell is not None:
            self.table1.setCellWidget(row, BDMV_LABELS.index('title'), source.title_cell)
            self.table1.setCellWidget(row, BDMV_LABELS.index('cover'), source.cover_cell)
        series = source.override == 'series' or (source.override == 'auto' and disc.profile.kind == 'series')
        notes = playlist_notes(disc, series, self.t, self.table1.ocr_threshold)
        for mpls_n, (mpls_path, chapter, note) in enumerate(notes):
            note.translations = source.translations
            mpls_file = os.path.basename(mpls_path)
            table_widget.setItem(mpls_n, 0, QTableWidgetItem(mpls_file))
            table_widget.item(mpls_n, 0).setData(Qt.ItemDataRole.UserRole, mpls_path)
            table_widget.setItem(mpls_n, 1, QTableWidgetItem(get_time_str(chapter.get_total_time())))
            table_widget.setItem(mpls_n, info_headers.index('playlist_notes'), note)
            table_widget.playlist_notes[mpls_file] = note
            if 'angle' in info_headers and chapter.angle_count > 1:
                selector = StyledComboBox()
                for number in range(1, chapter.angle_count + 1):
                    clips = [item.stem for item, group in zip(chapter.for_angle(number).timeline.items, chapter.sources)
                             if len(group) > 1]
                    selector.addItem(str(number))
                    selector.setItemData(number - 1, ', '.join(clips), Qt.ItemDataRole.ToolTipRole)
                selector.currentIndexChanged.connect(partial(_choose_angle, self, note))
                table_widget.setCellWidget(mpls_n, info_headers.index('angle'), selector)
            table_widget.episode_plans[os.path.normpath(mpls_path[:-5])] = episode_plan(
                chapter.timeline, note.titles, standalone=bool(note.position and mpls_path in disc.main_playlists),
            )
            if note.titles:
                table_widget.menu_titles[os.path.splitext(mpls_file)[0]] = note.titles
            btn1 = QToolButton()
            btn1.setText(chapter_label)
            btn1.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            table_widget.setCellWidget(mpls_n, info_headers.index('chapters'), btn1)
            timing_button = QToolButton()
            timing_button.setText(timing_label)
            timing_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            timing_button.clicked.connect(partial(self.on_view_mpls_play_items, mpls_path))
            table_widget.setCellWidget(mpls_n, info_headers.index('m2ts_timing'), timing_button)
            btn2 = QToolButton()
            btn2.setObjectName('mainPlaylistToggle')
            btn2.setCheckable(True)
            btn2.setToolTip(main_label)
            btn2.setAccessibleName(main_label)
            btn2.setChecked(mpls_path in disc.main_playlists)
            if mpls_path in disc.bonus_episodes:
                btn2.clicked.connect(lambda _, button=btn2: button.setProperty('manualBonus', True))
            btn2.clicked.connect(partial(self.on_button_main, mpls_path))
            btn1.clicked.connect(
                lambda _checked=False, path=mpls_path, source=source_path:
                self.on_button_click(path, self._bdmv_index_for_table1_folder_norm(source)))
            table_widget.setCellWidget(mpls_n, info_headers.index('main'), btn2)
            btn3 = QToolButton()
            btn3.setText(play_label)
            btn3.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn3.setProperty('action', 'play')
            btn3.clicked.connect(partial(self.on_button_play, mpls_path, btn3))
            table_widget.setCellWidget(mpls_n, info_headers.index('play'), btn3)
            if 'tracks' in info_headers:
                btn4 = QToolButton()
                btn4.setText(track_label)
                btn4.clicked.connect(partial(self.on_edit_tracks_from_mpls, mpls_path))
                table_widget.setCellWidget(mpls_n, info_headers.index('tracks'), btn4)
            yield
        self._resize_table_columns_for_language(table_widget)
        source.refresh()
        table_widget.horizontalScrollBar().rangeChanged.connect(self.table1.fit_disc_rows)

    def remux_episodes(self):
        """Capture the ready Remux GUI state into one request and start its worker.

        ``main`` calls this only after the BDMV SP scan has completed. This
        method must not refresh table1/table2/table3: it snapshots their current
        visible values, performs deterministic preflight, and gives the immutable
        request to the worker.
        """
        if (
                bool(getattr(self, '_close_pending', False))
                or getattr(self, '_current_cancel_event', None) is not None
        ):
            return False
        try:
            output_folder = self._normalize_path_input(self.output_folder_path.text())
            validate_output_directory(output_folder)

            selected_mpls = self.get_selected_mpls_no_ext()
            demux = self.demux_radio.isChecked()
            if not demux:
                self._validate_main_audio()
            normalized_selected_mpls: list[tuple[str, str]] = []
            for folder, mpls_no_extension in selected_mpls:
                folder_path = os.path.normpath(str(folder or '').strip())
                playlist_path = os.path.normpath(str(mpls_no_extension or '').strip())
                playlist_file = playlist_path if playlist_path.lower().endswith('.mpls') else f'{playlist_path}.mpls'
                if not disc_files.control_exists(playlist_file):
                    raise FileNotFoundError(
                        self.t('Selected main playlist does not exist: {path}').format(path=playlist_file)
                    )
                normalized_selected_mpls.append((folder_path, os.path.splitext(playlist_file)[0]))

            configuration = (
                self._configuration_for_service_run()
                if selected_mpls or self.table2.rowCount()
                else {}
            )
            sub_files = [
                self.table2.item(row, 0).text() if self.table2.item(row, 0) else ''
                for row in range(self.table2.rowCount())
            ]
            episode_output_names = self._get_episode_output_names_from_table2()
            episode_subtitle_languages = self._get_episode_subtitle_languages_from_table2()

            sp_entries = (
                [
                    SpEntry.from_mapping(self._table3_get_sp_entry_for_row(row))
                    for row in range(self.table3.rowCount())
                ]
                if hasattr(self, 'table3')
                else []
            )
            if not configuration and not any(entry.selected for entry in sp_entries):
                raise ValueError(self.t('Task configuration is empty'))
            if len(episode_output_names) != len(configuration):
                raise ValueError(self.t(
                    'The number of episode output names ({name_count}) must match the task row count ({row_count})'
                ).format(name_count=len(episode_output_names), row_count=len(configuration)))
            if len(episode_subtitle_languages) != len(configuration):
                raise ValueError(self.t(
                    'The number of subtitle languages ({language_count}) must match the task row count ({row_count})'
                ).format(language_count=len(episode_subtitle_languages), row_count=len(configuration)))
            filenames = [mkv_output_name(name, row) for row, name in enumerate(episode_output_names, 1)]

            dovi_checkbox = getattr(self, 'mux_dolby_vision_checkbox', None)
            flac_checkbox = getattr(self, 'remux_flac_checkbox', None)
            if dovi_checkbox is None:
                raise RuntimeError(self.t('Dolby Vision option is unavailable'))
            if flac_checkbox is None:
                raise RuntimeError(self.t('FLAC audio conversion option is unavailable'))
            selection = copy.deepcopy(self._track_selection_config)
            if not demux:
                # A previous Demux edit may have deselected some of the mandatory Remux video tracks.
                for key, chosen in selection.items():
                    available = self._available_track_selection_config.get(key, {})
                    if 'video' in available:
                        chosen['video'] = list(available['video'])
            request = RemuxRequest(
                demux=demux,
                export_chapters=demux and self.export_chapters_checkbox.isChecked(),
                bdmv_path=os.path.normpath(self.bdmv_folder_path.text().strip()),
                subtitle_files=tuple(sub_files),
                complete_bluray_folder=bool(self.checkbox1.isChecked()),
                output_folder=output_folder,
                configuration=copy.deepcopy(configuration),
                selected_mpls=tuple(normalized_selected_mpls),
                chapter_titles=self.table1.chapter_titles(),
                track_names=disc_track_names(self),
                track_formats=self.table1.filenames,
                disc_covers=self.table1.disc_covers(),
                sp_entries=tuple(sp_entries),
                episode_output_names=tuple(episode_output_names),
                episode_subtitle_languages=tuple(episode_subtitle_languages),
                language_code=str(
                    getattr(self, '_language_code', CURRENT_UI_LANGUAGE) or CURRENT_UI_LANGUAGE
                ),
                movie_mode=bool(self._is_movie_mode()),
                mux_dolby_vision=bool(dovi_checkbox.isChecked()),
                preserve_mvc=not self.preserve_mvc_checkbox.isHidden() and self.preserve_mvc_checkbox.isChecked(),
                convert_lossless_audio_to_flac=bool(flac_checkbox.isChecked()),
                convert_immersive_audio_to_flac=(
                    self._app_config.remux.convert_immersive_audio_to_flac
                ),
                save_audio_gaps=self._app_config.remux.save_audio_gaps,
                save_disc_error_log=self._app_config.remux.save_disc_error_log,
                disc_errors=self.table1.disc_errors() if self._app_config.remux.save_disc_error_log else (),
                compress_pgs=self._app_config.remux.compress_pgs,
                allow_partial_missing_non_video_tracks=(
                    bool(getattr(
                        getattr(self._app_config, 'remux', None),
                        'allow_partial_missing_non_video_tracks',
                        False,
                    ))
                ),
                audio_encoding=self._captured_audio_encoding_settings(),
                track_selection_config=selection,
                track_language_config=copy.deepcopy(getattr(self, '_track_language_config', {}) or {}),
                main_alternate_mpls={
                    str(main_path): tuple(
                        os.path.normpath(str(path))
                        for path in (info.get('mpls_paths') or ())
                        if str(path).strip()
                    )
                    for main_path, info in (
                        getattr(self, '_whole_main_match_track_info_by_main', {}) or {}
                    ).items()
                },
            )
            validate_remux_tools(request)
            if demux:
                check_demux_bases((os.path.join(output_folder, name) for name in filenames), chapters=request.export_chapters)
        except Exception:
            self._show_error_dialog(
                f"{self.t('Failed to build the task from the current GUI configuration')}"
                f"\n\n{traceback.format_exc()}"
            )
            return False

        self._start_remux_worker(request)
        return True

    def _start_remux_worker(self, request: RemuxRequest | MuxRequest) -> None:
        files = isinstance(request, MuxRequest)
        demux = not files and request.demux
        cancel_event = threading.Event()
        self._current_cancel_event = cancel_event
        self.remux_mode_row.setEnabled(False)
        self._exe_button_default_text = self.exe_button.text()
        self._update_exe_button_progress(0, 'Preparing')

        self._remux_thread = QThread(self)
        self._remux_worker = RemuxWorker(request, cancel_event)
        self._remux_worker.moveToThread(self._remux_thread)
        self._remux_thread.started.connect(self._remux_worker.run)
        self._remux_worker.progress.connect(self._on_exe_button_progress_value)
        self._remux_worker.label.connect(self._on_exe_button_progress_text)

        if isinstance(self._remux_worker, QObject):
            for terminal_signal in (
                    self._remux_worker.finished,
                    self._remux_worker.finished_with_warnings,
                    self._remux_worker.canceled,
                    self._remux_worker.failed,
            ):
                terminal_signal.connect(self._remux_worker.deleteLater)
                terminal_signal.connect(self._remux_thread.quit)
            self._remux_thread.finished.connect(self._remux_thread.deleteLater)

        def cleanup():
            self._current_cancel_event = None
            self.remux_mode_row.setEnabled(True)
            self._reset_exe_button()
            self._remux_thread = None
            self._remux_worker = None

        def on_finished():
            cleanup()
            self._show_bottom_message('Muxing completed!' if files else 'Demux completed!' if demux
                                      else 'Blu-ray remux completed!')

        def on_canceled():
            cleanup()

        def on_finished_with_warnings(message: str):
            cleanup()
            title = 'Demux completed with warnings' if demux else 'Blu-ray remux completed with warnings'
            self._show_bottom_message(title)
            self._show_task_summary(self.t(title), message)

        def on_failed(message: str):
            cleanup()
            self._show_error_dialog(message)

        self._remux_worker.finished.connect(on_finished)
        self._remux_worker.finished_with_warnings.connect(on_finished_with_warnings)
        self._remux_worker.canceled.connect(on_canceled)
        self._remux_worker.failed.connect(on_failed)
        self._remux_thread.start()
