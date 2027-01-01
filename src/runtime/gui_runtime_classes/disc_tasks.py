"""Keep the editable source, output and SP tables together for each disc input."""

import os
from collections import deque
from contextlib import contextmanager
from pathlib import Path

from PyQt6.QtCore import QEvent, QSignalBlocker, QThread, QTimer, Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QPushButton, QTabBar, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src.core import ENCODE_SP_LABELS
from src.exports.utils import print_terminal_line
from .custom_box import _accept_path_action
from .disc_table_widget import RowDragTable
from .disc_task_dialog import DiscTaskDialog


# The window's mixins operate on the active editor. A switch keeps the widgets
# (including edits and playlist metadata) and their associated caches together.
_TABLES = (
    'table1', 'table2', 'table3', 'table1_section', 'table2_section', 'table3_section',
    'table1_description', 'table2_description', 'table3_description', '_sp_selection_row',
)
_SOURCE_MAPS = (
    '_bdmv_inventory', '_chapter_checkbox_states', '_last_config_inputs', '_last_configuration_34',
    '_time_adjustments', '_episode_subtitle_edits', '_sp_stream_samples', '_sp_picture_results',
    '_available_track_selection_config', '_track_selection_config', '_track_lossless_audio_config',
    '_track_language_config', '_track_delay_config', '_track_timing_cache', '_manual_main_tracks',
    '_manual_sp_tracks', '_whole_main_match_track_info_by_main', '_output_folder_values',
    '_output_source_parents', '_vpy_rows', '_vpy_template_by_source', '_encode_device_by_source',
    '_encode_resolution_by_source', '_encode_parameters_by_source',
)
_ENCODE_PANEL = (
    'encode_box', 'encode_device_controls', 'encode_assistant_button', 'encode_tool_combo',
    'encode_bit_depth_combo', 'x265_preset_combo', 'x265_params_edit', 'encode_command_row',
    'encode_command_edit', 'lossless_audio_compression_label', 'encode_lossless_audio_combo',
    'use_getnative_checkbox', 'auto_crop_black_borders_checkbox', 'output_comparison_checkbox',
    'hdr_to_sdr_checkbox', 'frame_check_checkbox', 'encode_resolution_row', 'encode_vpy_template_combo',
    'encode_downloads', 'vpy_processing_row', 'vpy_denoise_strength_spin', 'vpy_dehalo_strength_spin',
    'vpy_dering_strength_spin', 'vpy_deband_strength_spin', 'vpy_antialiasing_strength_spin',
    'sub_pack_external_radio', 'sub_pack_soft_radio', 'sub_pack_hard_radio', '_sub_pack_group',
    '_sub_pack_row', '_generated_cpu_encode_command', '_encode_preset_params', '_vpy_batch_template',
)


def init_source_state(gui):
    """Start an empty input. SP keys and chapter indexes are local to its disc list."""
    for name in _SOURCE_MAPS:
        setattr(gui, name, {})
    gui._bdmv_source_state_path = ''
    gui._sp_scan_completed = True
    gui._sp_scan_error = ''
    gui._episode_folder_subtitles = ()
    gui._vpy_scope = None
    gui.altered = False


class _Editor:
    def __init__(self, gui, encode):
        self.names = _TABLES + _SOURCE_MAPS + (
            '_bdmv_source_state_path', '_sp_scan_completed', '_sp_scan_error', '_episode_folder_subtitles',
            '_output_context', '_output_parents', '_vpy_scope', 'altered',
        ) + (_ENCODE_PANEL if encode else ())
        self.name = ''
        self.language = gui._language_code
        self.save(gui)

    def save(self, gui):
        self.state = {name: getattr(gui, name) for name in self.names}
        self.paths = (gui.bdmv_folder_path.text(), gui.subtitle_folder_path.text(), gui.output_folder_path.text())
        self.checks = {box: box.isChecked() for box in (
            gui.select_all_tracks_checkbox, gui.auto_trim_checkbox, gui.mux_dolby_vision_checkbox,
            gui.remux_flac_checkbox, gui.preserve_mvc_checkbox,
        )}
        self.minutes = gui.approx_episode_minutes_combo.currentText() if gui._get_approx_episode_duration_seconds() else ''
        self.stereo = gui.stereo_combo.currentIndex()

    def bind(self, gui):
        for name, value in self.state.items():
            setattr(gui, name, value)
        for field, path in zip((gui.bdmv_folder_path, gui.subtitle_folder_path, gui.output_folder_path), self.paths):
            with QSignalBlocker(field):
                field.setText(path)
        self.restore_options(gui)
        gui._update_3d_controls()

    def restore_options(self, gui):
        for box, checked in self.checks.items():
            with QSignalBlocker(box):
                box.setChecked(checked)
        minutes = gui.approx_episode_minutes_combo
        with QSignalBlocker(minutes), QSignalBlocker(gui.stereo_combo):
            minutes.setCurrentText(self.minutes or minutes.itemText(0))
            gui.stereo_combo.setCurrentIndex(self.stereo)

    def dispose(self):
        # A hidden hardware probe must finish before its parent is deleted.
        panel = self.state.get('encode_box')
        if panel and any(thread.isRunning() for thread in panel.findChildren(QThread)):
            QTimer.singleShot(100, self.dispose)
            return
        if panel:
            panel.deleteLater()
        for name in ('table1_section', 'table2_section', 'table3_section'):
            self.state[name].deleteLater()


class _TaskTable(RowDragTable):
    """The tab order is also the run order. Rows are views of those same editors."""

    def __init__(self, tasks):
        super().__init__(tasks)
        self.tasks = tasks
        self.setObjectName('discTaskTable')
        self.setColumnCount(5)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setShowGrid(False)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.currentCellChanged.connect(self._activate)

    def _activate(self, row):
        if row < 0:
            return
        self.tasks.tabs.setCurrentIndex(row)
        if self.tasks.index != row:
            # A pending scan still owns the current editor.
            self.selectRow(self.tasks.index)

    def _can_drop(self, source, target):
        return super()._can_drop(source, target) and not self.tasks.busy()

    def _move_row(self, source, target):
        if not self._can_drop(source, target):
            return False
        # The drag target is an insertion gap counted before removing the source.
        self.tasks.tabs.moveTab(source, target - int(target > source))
        return True

    def show_task(self, row, title, paths):
        for column, value in enumerate((title, *paths)):
            item = self.item(row, column)
            if item is None:
                item = QTableWidgetItem()
                self.setItem(row, column, item)
            item.setText(value)
            item.setToolTip(value)
        if self.cellWidget(row, 4) is None:
            details = QPushButton(self.tasks.gui.t('Task details'))
            details.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            details.clicked.connect(lambda: self.tasks._edit(row))
            self.setCellWidget(row, 4, details)


class DiscTasks(QWidget):
    def __init__(self, gui):
        super().__init__(gui)
        self.gui = gui
        self.page = None
        self.saved = {}
        self.editors = []
        self.index = 0
        self.pending = deque()
        self.adding = False
        self._pending_replacement = None
        self.retry = QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.timeout.connect(self._advance)
        self.tabs = QTabBar(self)
        self.tabs.setObjectName('discTaskTabs')
        self.tabs.setExpanding(False)
        self.tabs.setDocumentMode(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideMiddle)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setToolTip(gui.t('Drag tabs to change the run order. Double-click a tab to edit the task.'))
        self.tabs.tabMoved.connect(self._move)
        self.tabs.tabBarDoubleClicked.connect(self._edit)
        self.tabs.currentChanged.connect(self._select)
        self.tabs.tabCloseRequested.connect(self._remove)
        self.add_button = QPushButton(gui.t('Add task'), self)
        self.add_button.clicked.connect(self._add)
        self.edit_button = QPushButton(gui.t('Edit task'), self)
        self.edit_button.setCheckable(True)
        self.edit_button.toggled.connect(self._toggle_table)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        bar = QHBoxLayout()
        bar.addWidget(self.tabs, 1)
        bar.addWidget(self.add_button)
        bar.addWidget(self.edit_button)
        layout.addLayout(bar)
        self.table = _TaskTable(self)
        self.section, _ = gui._create_table_section(
            self.table, 'Run order',
            'Drag rows to set the run order from top to bottom. Select a row to switch tasks. '
            'Open Task details to edit the name and folders.',
            gui._app_config.ui.tables.main_height,
        )
        layout.addWidget(self.section)
        self.section.hide()
        for field in (gui.bdmv_folder_path, gui.subtitle_folder_path, gui.output_folder_path):
            field.textChanged.connect(self._refresh_current)
        self.setAcceptDrops(True)
        self.hide()

    def count(self):
        return len(self.editors)

    def _toggle_table(self, expanded):
        self.edit_button.setText(self.gui.t('Hide task list' if expanded else 'Edit task'))
        self.section.setVisible(expanded)
        if expanded:
            self.refresh_tabs()

    def _set_task(self, index, paths):
        path = paths[0]
        source = Path(path)
        name = source.name
        if name.upper() == 'BDMV' and source.parent.name:
            name = source.parent.name
        title = self.editors[index].name or name or path or self.gui.t('New task')
        self.tabs.setTabText(index, f'{index + 1} · {title}'.replace('&', '&&'))
        self.tabs.setTabToolTip(index, path)
        if self.edit_button.isChecked():
            self.table.show_task(index, title, paths)

    def _refresh_current(self):
        if not self.page or not self.editors:
            return
        gui = self.gui
        paths = (gui.bdmv_folder_path.text(), gui.subtitle_folder_path.text(), gui.output_folder_path.text())
        self.add_button.setEnabled(bool(paths[0].strip()))
        self._set_task(self.index, paths)

    def refresh_tabs(self):
        if not self.page:
            return
        self.editors[self.index].language = self.gui._language_code
        with QSignalBlocker(self.tabs), QSignalBlocker(self.table):
            if self.edit_button.isChecked():
                self.table.setHorizontalHeaderLabels([self.gui.t(key) for key in (
                    'Tab name', 'Disc path', 'Subtitle folder', 'Output Folder', 'Action',
                )])
                self.table.setRowCount(len(self.editors))
            while self.tabs.count() > len(self.editors):
                self.tabs.removeTab(self.tabs.count() - 1)
            for i, editor in enumerate(self.editors):
                if self.tabs.count() == i:
                    self.tabs.addTab('')
                if i != self.index:
                    self._set_task(i, editor.paths)
            self.tabs.setCurrentIndex(self.index)
            self._refresh_current()
            if self.edit_button.isChecked():
                self.gui._set_compact_table(self.table)
                self.table.height_handle.fit_height()
                if self.table.currentRow() != self.index or not self.table.selectedIndexes():
                    self.table.selectRow(self.index)

    def _sections(self):
        gui = self.gui
        sections = [gui.table1_section, gui.table2_section, gui.table3_section]
        if self.page == 4:
            sections.append(gui.encode_box)
        return sections

    def _replace_sections(self, previous):
        for old, new in zip(previous, self._sections()):
            if old is new:
                continue
            old.hide()
            old.parentWidget().layout().replaceWidget(old, new)
            new.show()

    def _show(self, previous):
        gui = self.gui
        self._replace_sections(previous)
        if self.page == 3:
            for table in (gui.table2, gui.table3):
                table.setProperty('demuxOutputs', gui.demux_radio.isChecked())
        editor = self.editors[self.index]
        if editor.language != gui._language_code:
            gui._refresh_all_table_headers()
            gui._refresh_language_column_defaults()
            editor.language = gui._language_code
        # A saved editor can outlive a change of the shared container choice.
        from .edition_selection import enabled
        if gui.table2.rowCount() and enabled(gui) != getattr(gui.table1, 'editions_active', False):
            gui._recompute_sp_output_names()
        gui._refresh_table_descriptions()
        for table in (gui.table1, gui.table2, gui.table3):
            table.height_handle.fit_height()
        gui._update_3d_controls()
        self.refresh_tabs()

    def _new_tables(self):
        gui = self.gui
        init_source_state(gui)
        gui._output_parents = gui._output_parents.copy()
        for field in (gui.bdmv_folder_path, gui.subtitle_folder_path):
            with QSignalBlocker(field):
                field.clear()
        gui._init_disc_tables(gui._table2_labels_for_current_mode())
        gui.table1.playlist_rows = gui._app_config.ui.tables.playlist_rows
        gui.table1_section.setAcceptDrops(True)
        gui._set_m2ts_file_detail_columns_visible(False)
        gui._set_table2_default_column_order()
        for column in ('vpy_path', 'edit_vpy', 'preview_script'):
            gui.table3.setColumnHidden(ENCODE_SP_LABELS.index(column), self.page != 4)

    def _new(self):
        gui = self.gui
        self.base.restore_options(gui)
        self._new_tables()
        if self.page == 4:
            # Reuse the device inventory, including a probe still running at startup.
            devices = self.base.state['encode_device_controls']
            gui._vpy_batch_template = None
            gui.init_encode_box()
            gui._apply_saved_encode_defaults(devices=devices.devices)
            devices.devices_changed.connect(gui.encode_device_controls.set_devices)
        gui._sync_output_folder()
        self.index = len(self.editors)
        self.editors.append(_Editor(gui, self.page == 4))

    def enter(self):
        gui = self.gui
        page = gui.get_selected_function_id()
        if self.page or not (page == 3 or page == 4 and gui._encode_input_mode == 'bdmv'):
            return
        self.page = page
        self.setVisible(page != 3 or not gui.mux_files_radio.isChecked())
        self.base = _Editor(gui, page == 4)
        previous = self._sections()
        self.editors, self.index = self.saved.pop(page, ([], 0))
        gui._bdmv_load_timer.stop()
        gui._bdmv_load_pending = False
        if self.editors:
            self.editors[self.index].bind(gui)
        else:
            self._new()
        self._show(previous)
        # A page switch can interrupt the timer for a manually edited path.
        path = gui._normalize_path_input(gui.bdmv_folder_path.text())
        state_path = os.path.normcase(os.path.abspath(path)) if path else ''
        if state_path != gui._bdmv_source_state_path:
            gui.on_bdmv_folder_path_change()

    def leave(self):
        if not self.page:
            return
        self.retry.stop()
        self.pending.clear()
        self.adding = False
        gui = self.gui
        self.editors[self.index].save(gui)
        self.saved[self.page] = self.editors, self.index
        previous = self._sections()
        self.base.bind(gui)
        self._replace_sections(previous)
        self.page = None
        self.editors = []
        self.index = 0
        self.hide()

    @contextmanager
    def capture(self, index):
        """Read inactive editors without showing them or restarting any scan."""
        if index == self.index or not self.page:
            yield
            return
        current = self.editors[self.index]
        current.save(self.gui)
        try:
            self.editors[index].bind(self.gui)
            yield
        finally:
            current.bind(self.gui)

    def update_remux_outputs(self):
        """Switch the operation for all disc tabs, keeping their separate destinations."""
        gui = self.gui
        for index, editor in enumerate(self.editors):
            if index == self.index:
                continue
            with self.capture(index):
                for table in (gui.table2, gui.table3):
                    table.setProperty('demuxOutputs', gui.demux_radio.isChecked())
                if gui.table2.rowCount() or gui.table3.rowCount():
                    gui._recompute_sp_output_names()
                gui._sync_output_folder()
                editor.save(gui)
        self.refresh_tabs()

    def busy(self):
        gui = self.gui
        return bool(gui._close_pending or gui._bdmv_load_pending or getattr(gui, '_current_cancel_event', None)
                    or getattr(gui, '_sp_scan_thread', None) or getattr(gui, '_subtitle_scan_thread', None)
                    or gui._subtitle_scan_debounce.isActive())

    def _switch(self, index):
        gui = self.gui
        if gui._vpy_binding_timer.isActive():
            gui._vpy_binding_timer.stop()
            gui._refresh_encode_vpy_bindings()
        previous = self._sections()
        self.editors[self.index].save(gui)
        if index == len(self.editors):
            self._new()
        else:
            self.index = index
            self.editors[index].bind(gui)
        self._show(previous)

    def _move(self, source, target):
        # Qt can move a neighbouring tab past the dragged tab. Keep the active
        # editor by identity even when several tasks use the same disc path.
        active = self.editors[self.index]
        self.editors.insert(target, self.editors.pop(source))
        self.index = self.editors.index(active)
        self.refresh_tabs()

    def _select(self, index):
        if self.busy():
            with QSignalBlocker(self.tabs):
                self.tabs.setCurrentIndex(self.index)
        elif index >= 0 and index != self.index:
            self._switch(index)

    def _edit(self, index):
        if index < 0 or self.busy() or self.pending:
            return
        self.tabs.setCurrentIndex(index)
        gui = self.gui
        dialog = DiscTaskDialog(gui, self.editors[index].name)
        try:
            if not dialog.exec():
                return
            name = dialog.name.text().strip()
            source, subtitles, output = dialog.paths()
            old_source, old_subtitles, old_output = dialog.original_paths
        finally:
            dialog.deleteLater()

        if source != old_source:
            # Retain the old tables until the replacement has finished scanning.
            # The encoder and task options belong to the tab, not the input.
            self._pending_replacement = _Editor(gui, encode=False), name
            previous = self._sections()
            self._new_tables()
            self._show(previous)
            with QSignalBlocker(gui.subtitle_folder_path):
                gui.subtitle_folder_path.setText(subtitles)
            self._load_input(source, output)
            return

        self._set_name(name)
        if output != old_output:
            self._set_output(output)
        if subtitles != old_subtitles:
            gui.subtitle_folder_path.setText(subtitles)

    def _set_output(self, path):
        gui = self.gui
        if path:
            gui.output_folder_path.setText(path)
            gui._edit_output_folder(path)
        else:
            gui._output_folder_values.pop(gui._output_context, None)
            gui._sync_output_folder()

    def _set_name(self, name):
        self.editors[self.index].name = name
        self._refresh_current()

    def _add(self):
        if not self.busy() and self.gui.bdmv_folder_path.text():
            self._switch(len(self.editors))
            self.gui.bdmv_folder_path.setFocus()

    def _remove(self, index):
        if self.busy():
            return
        if index == self.index:
            self._switch(index - 1 if index else 1)
        self.editors.pop(index).dispose()
        if self.index > index:
            self.index -= 1
        self.refresh_tabs()

    def add_paths(self, paths):
        self.pending.extend(paths)
        self._advance()

    def _advance(self):
        if not self.pending or self.gui._close_pending or self.adding:
            return
        if self.busy():
            self.retry.start(100)
            return
        if self.gui.bdmv_folder_path.text().strip():
            self._switch(len(self.editors))
        self._load_input(self.pending.popleft())

    def _load_input(self, path, output=''):
        self.adding = True
        self.gui.bdmv_folder_path.setText(path)
        if output:
            self._set_output(output)
        # A drop or picker supplies a complete path. Only typing needs the debounce.
        self.gui._bdmv_load_timer.stop()
        self.gui._start_bdmv_load()

    def scan_finished(self, canceled):
        if not self.page or not self.adding or self.gui._close_pending:
            return
        self.adding = False
        if canceled:
            self.pending.clear()
        loaded = bool(self.gui.table1.rowCount())
        if not loaded and not canceled:
            path = self.gui.bdmv_folder_path.text()
            message = self.gui.t('No readable Blu-ray discs found in {path}').format(path=path)
            print_terminal_line(message)
            self.gui._show_bottom_message(message)
        if self._pending_replacement:
            previous, name = self._pending_replacement
            self._pending_replacement = None
            if loaded:
                self.editors[self.index].save(self.gui)
                self._set_name(name)
                previous.dispose()
            else:
                failed = _Editor(self.gui, encode=False)
                sections = self._sections()
                previous.bind(self.gui)
                self._show(sections)
                failed.dispose()
        elif not loaded:
            if len(self.editors) > 1:
                self._remove(self.index)
            else:
                self.gui.bdmv_folder_path.clear()
        self._advance()

    def drop_area(self, target) -> QWidget | None:
        """Use the same active section for native and corrected drag positions."""
        gui = self.gui
        if (not self.page or self.isHidden() or gui._close_pending or getattr(gui, '_current_cancel_event', None)
                or not isinstance(target, QWidget)):
            return None
        # Embedded playlist tables and path editors can be the actual Qt drop target.
        return next((area for area in (self, gui.table1_section, gui.bluray_path_box)
                     if target is area or area.isAncestorOf(target)), None)

    def drop_event(self, target, event):
        area = self.drop_area(target)
        if area is None or not event.mimeData().hasUrls():
            return False
        if event.type() != QEvent.Type.Drop:
            return _accept_path_action(event)
        # A real jump away from the table can resemble a queued KWin move.
        # On release the pointer is current, even if the event coordinates are stale.
        if not area.rect().contains(target.mapTo(area, event.position().toPoint())):
            hit = self.gui.childAt(self.gui.mapFromGlobal(QCursor.pos()))
            if self.drop_area(hit) is not area:
                event.ignore()
                return True
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if not paths or not all(path.is_dir() or path.suffix.lower() == '.iso' for path in paths):
            event.ignore()
            return True
        if _accept_path_action(event):
            self.add_paths([os.path.normpath(path) for path in paths])
        return True
