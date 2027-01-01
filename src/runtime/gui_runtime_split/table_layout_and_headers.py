"""Target module for table/layout/header methods of `BluraySubtitleGUI`."""
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFontMetrics, QPainter, QPalette, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QGroupBox, QHeaderView, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QTableWidget, QVBoxLayout, QWidget,
)

from src.core import BDMV_LABELS, EPISODE_LABELS, SUBTITLE_LABELS, MKV_LABELS, REMUX_LABELS, \
    ENCODE_SP_LABELS, CURRENT_UI_LANGUAGE, \
    MPLS_INFO_LABELS, MPLS_INFO_TRACKS_LABELS
from src.core.app_config import TABLE_HEIGHT_RANGE
from src.runtime.gui_runtime_classes.chapter_dialog import export_chapters
from src.runtime.gui_runtime_classes.disc_export import export_disc_archive
from src.runtime.gui_runtime_classes.episode_subtitle import EpisodeSubtitleEdit
from .gui_base import BluraySubtitleGuiBase


class _TableHeightHandle(QWidget):
    def __init__(self, table: QTableWidget, tooltip: str, initial_height: int,
                 workspace: BluraySubtitleGuiBase | None):
        super().__init__(table.parentWidget())
        self._table = table
        self._workspace = workspace
        self._initial_height = initial_height
        self.preferred_height = None
        table.setFixedHeight(initial_height)
        if workspace is not None:
            table.horizontalHeader().geometriesChanged.connect(self.fit_height)
            table.horizontalScrollBar().rangeChanged.connect(self.fit_height)
            table.verticalHeader().sectionResized.connect(self.fit_height)
            table.verticalHeader().sectionCountChanged.connect(self.fit_height)
            if table.objectName() in ('table2', 'table3'):
                # Clearing the source can leave an already empty output table unchanged.
                workspace.table1.verticalHeader().sectionCountChanged.connect(self.fit_height)
        self._drag_origin = None
        self.setFixedHeight(12)
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)

    def set_default_height(self, height):
        if height != self._initial_height:
            self._initial_height = height
            self.preferred_height = None
            self.fit_height()

    def fit_height(self):
        gui = self._workspace
        # The scanner fills the three tables in batches, including temporary rows.
        if gui is None or gui._bdmv_load_dialog is not None:
            return
        table = self._table
        height = self.preferred_height
        if height is None:
            height = self._initial_height
            disc_outputs = gui._bdmv_source_state_path and gui.get_selected_function_id() in (1, 2, 3, 4)
            if (table.objectName() == 'discTaskTable'
                    or gui.table1.rowCount() and (table is gui.table1 or disc_outputs)):
                rows = table.verticalHeader()
                content = table.horizontalHeader().height() + (rows.length() or rows.defaultSectionSize())
                content += 2 * table.frameWidth()
                if table.horizontalScrollBar().maximum():
                    content += table.horizontalScrollBar().sizeHint().height()
                height = min(height, content)
        if height != table.height():
            table.setFixedHeight(height)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = self.palette().color(QPalette.ColorRole.WindowText)
        color.setAlpha(140)
        painter.setPen(QPen(color, 2, cap=Qt.PenCapStyle.RoundCap))
        for offset in (-2, 2):
            painter.drawLine(self.width() // 2 - 24, self.height() // 2 + offset,
                             self.width() // 2 + 24, self.height() // 2 + offset)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = (event.globalPosition().y(), self._table.height())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None:
            start_y, start_height = self._drag_origin
            height = round(start_height + event.globalPosition().y() - start_y)
            self.preferred_height = max(TABLE_HEIGHT_RANGE[0] if self._workspace is not None else 160, height)
            self._table.setFixedHeight(self.preferred_height)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_origin = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._workspace is not None:
            self._drag_origin = None
            self.preferred_height = None
            self.fit_height()
        else:
            super().mouseDoubleClickEvent(event)


class TableLayoutHeadersMixin(BluraySubtitleGuiBase):
    def _set_m2ts_file_detail_columns_visible(self, visible: bool) -> None:
        for table in (self.table2, self.table3):
            if table is None:
                continue
            keys = table.property('columnKeys') or ()
            if 'm2ts_file_detail' not in keys:
                continue
            column = keys.index('m2ts_file_detail')
            table.setColumnHidden(column, not visible)
            if visible:
                table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
                table.setColumnWidth(column, max(280, table.columnWidth(column)))

    def _apply_encode_device_column_visibility(self, table: QTableWidget) -> None:
        keys = table.property('columnKeys') or ()
        if 'video_encode_device' in keys:
            column = keys.index('video_encode_device')
            controls = getattr(self, 'encode_device_controls', None)
            show_device = self.get_selected_function_id() == 4 and controls is not None and controls.gpu_enabled
            table.setColumnHidden(column, not show_device)
            if show_device:
                header = table.horizontalHeader()
                output_position = header.visualIndex(keys.index('output_name'))
                device_position = header.visualIndex(column)
                header.moveSection(device_position, output_position + int(device_position > output_position))
                table.setColumnWidth(column, max(180, table.columnWidth(column)))

    def _set_table_headers(self, table: QTableWidget, keys: list[str]):
        table.setProperty('columnKeys', list(keys))
        if table is getattr(self, 'table2', None) and keys == EPISODE_LABELS:
            # The shared header keeps hidden sections by logical index across page switches.
            for column in range(table.columnCount()):
                table.showColumn(column)
            table.setColumnHidden(keys.index('adjust_time'), not any(
                table.cellWidget(row, keys.index('adjust_time')) for row in range(table.rowCount())))
        self._apply_encode_device_column_visibility(table)
        disc_table = table is getattr(self, 'table1', None)
        sp_selection_row = getattr(self, '_sp_selection_row', None)
        if table is getattr(self, 'table3', None) and sp_selection_row is not None:
            sp_selection_row.setVisible('select' in keys)
        table.setShowGrid(False)
        if table.objectName() in ('table3', 'playlistTable') or isinstance(table.window(), QDialog):
            table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        try:
            display_keys = ['disc_path' if disc_table and key == 'path' else key for key in keys]
            # For table2 (remux/encode views), show the language column as sub_language.
            if table is getattr(self, 'table2', None) and 'language' in display_keys:
                function_id = self.get_selected_function_id() if hasattr(self, 'get_selected_function_id') else 0
                if function_id in (3, 4, 5):
                    display_keys = ['sub_language' if k == 'language' else k for k in display_keys]
            table.setHorizontalHeaderLabels(self._localized_headers_for_keys(display_keys))
        except Exception:
            pass

    def _refresh_all_table_headers(self):
        try:
            if hasattr(self, 'table1') and self.table1:
                self._set_table_headers(self.table1, BDMV_LABELS)
                for row in range(self.table1.rowCount()):
                    self.table1.refresh_play_hint(row)
                    source = self.table1.disc_type(row)
                    if source is not None:
                        source.refresh()
        except Exception:
            pass

        try:
            if hasattr(self, 'table2') and self.table2:
                function_id = self.get_selected_function_id()
                if function_id in (1, 2):
                    self._set_table_headers(self.table2, EPISODE_LABELS)
                elif function_id == 5:
                    self._set_table_headers(self.table2, REMUX_LABELS)
                else:
                    self._set_table_headers(self.table2, self._table2_labels_for_current_mode())
                self._resize_table_columns_for_language(self.table2)
                self._scroll_table_to_primary_column(self.table2)
        except Exception:
            pass

        try:
            if hasattr(self, 'table3') and self.table3:
                labels = ENCODE_SP_LABELS
                self._set_table_headers(self.table3, labels)
                self._resize_table_columns_for_language(self.table3)
                self._scroll_table_to_primary_column(self.table3)
        except Exception:
            pass

        try:
            if hasattr(self, 'table1') and self.table1:
                for r in range(self.table1.rowCount()):
                    info_table = self.table1.playlists(r)
                    if isinstance(info_table, QTableWidget):
                        info_keys = (
                            MPLS_INFO_TRACKS_LABELS
                            if info_table.columnCount() == len(MPLS_INFO_TRACKS_LABELS)
                            else MPLS_INFO_LABELS
                        )
                        self._set_table_headers(info_table, info_keys)
                        for index in range(info_table.rowCount()):
                            note = info_table.item(index, info_keys.index('playlist_notes'))
                            if note is not None:
                                note.retranslate(self.t, self.table1.ocr_threshold)
                        self._resize_table_columns_for_language(info_table)
        except Exception:
            pass

    def _adjust_combo_width_to_contents(self, combo: QComboBox, padding: int = 44, min_width: int = 80,
                                        max_width: int = 520):
        # PyQt6: bool(QComboBox()) is False — use explicit None check only.
        if combo is None:
            return
        try:
            fm = QFontMetrics(combo.font())
            longest = 0
            for i in range(combo.count()):
                longest = max(longest, fm.horizontalAdvance(combo.itemText(i)))
            w = int(longest + padding)
            w = max(min_width, min(max_width, w))
            combo.setFixedWidth(w)
        except Exception:
            pass

    def _resize_table_columns_for_language(self, table: QTableWidget):
        if table is None:
            return
        disc_table = table is getattr(self, 'table1', None)
        playlist = table.objectName() == 'playlistTable'
        keys = list(table.property('columnKeys') or [])
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setWordWrap(disc_table)
        table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        table.ensurePolished()
        if disc_table:
            table.resizeColumnToContents(keys.index('size'))
        else:
            self._set_compact_table(table)
            table.resizeColumnsToContents()
        header_metrics = QFontMetrics(header.font())
        cell_metrics = QFontMetrics(table.font())
        for column, key in enumerate(keys):
            item = table.horizontalHeaderItem(column)
            minimum = header_metrics.horizontalAdvance(item.text() if item else '') + (18 if playlist else 28)
            width = max(minimum, table.columnWidth(column))
            if key in ('output_name', 'duration'):
                text_width = max((
                    cell_metrics.horizontalAdvance(cell.text())
                    for row in range(table.rowCount()) if (cell := table.item(row, column)) is not None
                ), default=0)
                if key == 'output_name':
                    width = max(320, minimum, text_width + 36)
                else:
                    # Native item painting needs room for its text margins as well as the timestamp.
                    width = max(width, text_width + 16)
            elif key == 'ep_duration' and any(table.cellWidget(r, column) for r in range(table.rowCount())):
                width = max(width, 210)
            elif key == 'path' and disc_table:
                continue
            elif key == 'play' and disc_table:
                width = max(minimum, 48)
            elif key == 'size' and disc_table:
                width = max(width, 96)
            elif key == 'filename' and keys in (SUBTITLE_LABELS, MKV_LABELS):
                width = max(minimum, min(510, max(290, width)))
            elif key == 'missing_fonts':
                width = max(minimum, min(230, width))
            elif key == 'suffix':
                width = max(140, width + 18)
            elif key == 'episode':
                width = max(100, width)
                # All subtitle rows share the same choices, including unassigned cuts.
                if keys == SUBTITLE_LABELS and table.rowCount():
                    combo = table.cellWidget(0, column)
                    if isinstance(combo, QComboBox):
                        width = max(width, max((cell_metrics.horizontalAdvance(combo.itemText(i))
                                                for i in range(combo.count())), default=0) + 50)
            elif key in ('path', 'sub_path'):
                width = max(minimum, min(360, max(220, width)))
            elif key == 'vpy_path':
                width = max(minimum, 300)
            elif key == 'video_encode_device' and not table.isColumnHidden(column):
                width = max(minimum, 180, max((
                    combo.sizeHint().width() for row in range(table.rowCount())
                    if isinstance((combo := table.cellWidget(row, column)), QComboBox)
                ), default=0))
            elif key in ('m2ts_file', 'm2ts_file_detail'):
                width = max(minimum, min(280, width))
            elif key in ('adjust_time', 'chapter_time'):
                width = max(minimum, cell_metrics.horizontalAdvance(self.t('Adjust time')) + 32)
            elif key == 'disc_type' and disc_table:
                # Allow for the drop-down arrow and the themed field margins at the current font size.
                choices = ('Auto · Series', 'Auto · Movie', 'Series mode', 'Movie mode', 'Bonus disc')
                width = max(minimum, max(cell_metrics.horizontalAdvance(self.t(name)) for name in choices) + 50)
                for row in range(table.rowCount()):
                    source = table.cellWidget(row, column)
                    if source is not None and source.menu_warning is not None:
                        width = max(width, source.sizeHint().width() + 2)
            elif disc_table and key == 'title':
                width = max(minimum, min(320, max(215, cell_metrics.horizontalAdvance('0') * 28)))
            elif disc_table and key == 'cover':
                width = max(minimum, 188)
            elif key == 'info' and disc_table:
                width = max((
                    child.horizontalHeader().length()
                    + child.verticalHeader().sizeHint().width()
                    + child.verticalScrollBar().sizeHint().width() + child.frameWidth() * 2
                    for row in range(table.rowCount())
                    if isinstance((child := table.cellWidget(row, column)), QTableWidget)
                ), default=620)
            table.setColumnWidth(column, width)
        if keys in (SUBTITLE_LABELS, MKV_LABELS):
            header.setSectionResizeMode(keys.index('filename'), QHeaderView.ResizeMode.Stretch)
        if disc_table:
            table.fit_path_width()
            table.fit_disc_rows()
        self._set_m2ts_file_detail_columns_visible(False)

    def _set_compact_table(self, table: QTableWidget, row_height: int = 28, header_height: int | None = None):
        # Cell widgets include theme padding that font metrics alone do not capture.
        for row in range(table.rowCount()):
            for column in range(table.columnCount()):
                widget = table.cellWidget(row, column)
                if widget is not None:
                    widget.ensurePolished()
                    row_height = max(row_height, widget.sizeHint().height() + 2)
        row_height = max(row_height, table.fontMetrics().height() + 10)
        if header_height is not None:
            table.setProperty('compactHeaderMinimum', header_height)
        header_height = max(table.property('compactHeaderMinimum') or 0, table.horizontalHeader().fontMetrics().height() + 10)
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.verticalHeader().setMinimumSectionSize(row_height)
        table.verticalHeader().setDefaultSectionSize(row_height)
        table.horizontalHeader().setFixedHeight(header_height)

    def _scroll_table_to_primary_column(self, table: QTableWidget):
        def scroll():
            bar = table.horizontalScrollBar()
            if bar.isSliderDown():
                return
            keys = list(table.property('columnKeys') or [])
            # Keep the disc path and selection checkbox in view on narrow windows.
            if (table.rowCount() == 0 or 'output_name' not in keys or 'filename' in keys
                    or (table is self.table2 and 'select' in keys)):
                bar.setValue(bar.minimum())
                return
            column = keys.index('output_name')
            left = table.columnViewportPosition(column) + bar.value()
            spare = max(0, table.viewport().width() - table.columnWidth(column))
            target = min(bar.maximum(), max(0, left - spare // 2))
            # Start at a whole column so the leading header and cell text stay readable.
            header = table.horizontalHeader()
            bar.setValue(max((
                header.sectionPosition(index)
                for index in range(header.count())
                if not header.isSectionHidden(index) and header.sectionPosition(index) <= target
            ), default=0))

        QTimer.singleShot(0, scroll)

    def _create_table_section(
            self, table: QTableWidget, title: str, description: str, initial_height: int,
    ) -> tuple[QGroupBox, QLabel]:
        section = QGroupBox(self.t(title), self)
        section.setProperty('workspaceSection', True)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(10, 20, 10, 10)
        layout.setSpacing(8)
        hint = QLabel(self.t(description), section)
        hint.setWordWrap(True)
        hint.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        if table is self.table1:
            header = QHBoxLayout()
            header.addWidget(hint, 1)
            export = QPushButton(self.t('Export all chapter files'), section)
            export.clicked.connect(lambda: export_chapters(self))
            header.addWidget(export)
            # The shared table for the other pages is built before the task editors.
            if (tasks := getattr(self, 'disc_tasks', None)) and tasks.page:
                archive = QPushButton(self.t('Archive disc structure'), section)
                archive.setToolTip(self.t(
                    'Save the checked discs in this task as one ZIP for navigation and menu analysis.'
                ))
                archive.setEnabled(False)
                table.verticalHeader().sectionCountChanged.connect(lambda _, count: archive.setEnabled(count > 0))
                archive.clicked.connect(lambda: export_disc_archive(self, table))
                header.addWidget(archive)
            layout.addLayout(header)
        else:
            layout.addWidget(hint)
        layout.addWidget(table)
        workspace = self if table.objectName() in ('table1', 'table2', 'table3', 'discTaskTable') else None
        table.height_handle = _TableHeightHandle(table, self.t('Drag to adjust table height'), initial_height, workspace)
        layout.addWidget(table.height_handle)
        section.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        if table is self.table1:
            table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            table.verticalHeader().setMinimumSectionSize(72)
            table.verticalHeader().setDefaultSectionSize(100)
        return section, hint

    def _refresh_table_descriptions(self):
        if getattr(self, 'table2_section', None) is None:
            return
        for handle in self.findChildren(_TableHeightHandle):
            tooltip = self.t('Drag to adjust table height')
            handle.setToolTip(tooltip)
            handle.setAccessibleName(tooltip)
        function_id = self.get_selected_function_id()
        if function_id in (3, 4):
            source_hint = (
                'Drop disc folders or ISO files anywhere here. Each input adds a task. '
                'Check discs and drag rows to set episode order within the task.'
            )
        elif function_id == 5:
            source_hint = 'Select the playlists to use in both DIY pages.'
        else:
            source_hint = (
                'Check the discs to process. Drag the row numbers or disc paths to set episode order. '
                'Review regenerated outputs after changing the selection or order.'
            )
        self.table1_description.setText(self.t(source_hint))
        if function_id == 1:
            title = self.t('Disc episodes')
            description = self.t('As in Remux, the end chapter is excluded. Subtitles merge in start time order within each playlist.')
        elif function_id == 2:
            title = self.t('Disc episodes')
            description = self.t('Review episode numbers and chapter ranges. The end chapter is excluded.')
        elif function_id == 5:
            title = self.t("Disc episodes")
            description = self.t("Chapter boundaries and adjusted times determine where each episode subtitle starts and ends.")
        elif function_id == 3 and self.demux_radio.isChecked():
            title = self.t('Main outputs')
            description = self.t('The .* placeholder represents the exported track suffixes. You can deselect video in Edit tracks.')
        elif function_id == 4 and self._encode_input_mode == 'demux':
            title = self.t('Encode outputs')
            description = self.t('Edit output names in the track list above. Video tracks in each group share these settings.')
        elif function_id == 4 and getattr(self, '_encode_input_mode', 'bdmv') == 'remux':
            title = self.t('MKV, MP4 and MKA files')
            description = self._matroska_error or self.t(
                'Subfolders are preserved. Track, chapter and attachment edits apply only to new outputs.')
        else:
            title = self.t('Main outputs')
            description = self.t('Skipping a main output keeps episode numbering and ranges. Selected SPs then export separately.')
        controls = getattr(self, 'encode_device_controls', None)
        if function_id == 4 and controls is not None and controls.gpu_enabled:
            description += ' ' + self.t(
                'Assign each video to a device. Different devices can encode at the same time.'
            )
        self.table2_section.setTitle(title)
        self.table2_description.setText(description)

    def _set_table_column_visual_order(self, table: QTableWidget, order: list[int]):
        keys = table.property('columnKeys') or ()
        if 'video_encode_device' in keys and 'output_name' in keys:
            device = keys.index('video_encode_device')
            output = keys.index('output_name')
            if device in order and output in order:
                order = [column for column in order if column != device]
                order.insert(order.index(output) + 1, device)
        header = table.horizontalHeader()
        for desired_visual_index, logical_index in enumerate(order):
            if logical_index < 0 or logical_index >= table.columnCount():
                continue
            current_visual_index = header.visualIndex(logical_index)
            if current_visual_index != desired_visual_index:
                header.moveSection(current_visual_index, desired_visual_index)

    def _reset_table3_column_layout(self):
        """Logical column index must match header label; hidden/detail columns + resize can desync on Windows."""
        if not hasattr(self, 'table3') or not self.table3:
            return
        t = self.table3
        hdr = t.horizontalHeader()
        hdr.setSectionsMovable(False)
        n = int(t.columnCount())
        if n <= 1:
            return
        try:
            self._set_table_column_visual_order(t, list(range(n)))
        except Exception:
            pass

    def _set_table2_default_column_order(self):
        self._set_table_column_visual_order(self.table2, list(range(self.table2.columnCount())))

    def _refresh_language_column_defaults(self):
        labels = self._table2_labels_for_current_mode()
        if not labels or self.table2 is None:
            return
        lang_col = labels.index('language')
        auto_lang = 'eng' if getattr(self, '_language_code', CURRENT_UI_LANGUAGE) != 'zh' else 'chi'
        for r in range(self.table2.rowCount()):
            editor = self.table2.cellWidget(r, labels.index('sub_path'))
            if isinstance(editor, EpisodeSubtitleEdit):
                editor.retranslate()
            w = self.table2.cellWidget(r, lang_col)
            if not isinstance(w, QComboBox):
                continue
            prev_auto = str(getattr(w, '_auto_lang', auto_lang) or auto_lang)
            prev_text = w.currentText().strip()
            if (not prev_text) or (prev_text == prev_auto):
                w.setCurrentText(auto_lang)
            w._auto_lang = auto_lang
        self._update_language_combo_enabled_state()

    def _update_language_combo_enabled_state(self):
        labels = self._table2_labels_for_current_mode()
        if not labels or self.table2 is None:
            return
        sub_col = labels.index('sub_path')
        lang_col = labels.index('language')
        any_subtitle = False
        auto_lang = 'eng' if getattr(self, '_language_code', CURRENT_UI_LANGUAGE) != 'zh' else 'chi'
        for r in range(self.table2.rowCount()):
            sub_item = self.table2.item(r, sub_col)
            has_sub = bool(sub_item and sub_item.text() and sub_item.text().strip())
            any_subtitle |= has_sub
            w = self.table2.cellWidget(r, lang_col)
            if isinstance(w, QComboBox):
                w.setEnabled(has_sub)
                if not has_sub:
                    w.setCurrentText(auto_lang)
                    w._auto_lang = auto_lang
        if self.get_selected_function_id() == 4 and hasattr(self, '_sub_pack_row'):
            self._sub_pack_row.setEnabled(any_subtitle or bool(self.subtitle_folder_path.text().strip()))
