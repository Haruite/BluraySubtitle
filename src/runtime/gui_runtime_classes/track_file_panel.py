"""Editable loose tracks grouped by source directory and visible MKV output name."""
from dataclasses import replace
from pathlib import Path
import traceback

from PyQt6.QtCore import Qt, QThread, QTimer
from PyQt6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QTableWidgetItem, QVBoxLayout, QWidget

from src.runtime import TaskCancelled
from src.runtime.gui_runtime_classes.custom_box import CustomBox
from src.runtime.gui_runtime_classes.custom_table_widget import SelectionTableWidget
from src.runtime.gui_runtime_classes.file_dialog import choose_path
from src.runtime.gui_runtime_classes.file_path_table_widget_item import RelativeOutputItem
from src.runtime.track_files import MuxRequest, plan_mux, scan_track_folder


class TrackFolderScan(QThread):
    def __init__(self, root, parent):
        super().__init__(parent)
        self.root = root
        self.result = None
        self.error = ''

    def run(self):
        try:
            self.result = scan_track_folder(self.root, self.isInterruptionRequested)
        except TaskCancelled:
            return
        except (OSError, ValueError) as error:
            self.error = str(error)
        except Exception:
            self.error = traceback.format_exc()


class TrackFilePanel(QWidget):
    def __init__(self, gui):
        super().__init__(gui)
        self.gui = gui
        self.source = None
        self.scan = None
        self.error = ''
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(200)
        self.debounce.timeout.connect(self.start_scan)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        source_row = QHBoxLayout()
        source_row.setSpacing(4)
        layout.addLayout(source_row)
        label = QLabel(gui.t('Track folder'), self)
        source_row.addWidget(label)
        box = CustomBox(self)
        box.setProperty('sourcePathBox', True)
        source_row.addWidget(box, 1)
        path_layout = QHBoxLayout(box)
        path_layout.setContentsMargins(0, 0, 0, 0)
        path_layout.setSpacing(4)
        self.folder = box.edit
        self.folder.on_drop = self.set_folder
        self.folder.setMinimumWidth(200)
        self.folder.setClearButtonEnabled(True)
        label.setBuddy(self.folder)
        path_layout.addWidget(self.folder, 1)
        choose = QPushButton(gui.t('Select'), box)
        choose.clicked.connect(self.choose_folder)
        path_layout.addWidget(choose)
        browse = QPushButton(gui.t('Open'), box)
        browse.clicked.connect(lambda: gui.open_folder_path(self.folder.text()))
        path_layout.addWidget(browse)
        self.folder.textChanged.connect(self.folder_changed)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.status = QLabel(self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        controls.addWidget(self.status, 1)
        self.combine_dv = QCheckBox(gui.t('Merge detected Dolby Vision layers'), self)
        self.combine_dv.setChecked(True)
        self.combine_dv.hide()
        controls.addWidget(self.combine_dv)
        self.clear_button = QPushButton(gui.t('Clear list'), self)
        self.clear_button.clicked.connect(self.clear)
        controls.addWidget(self.clear_button)
        self.table = SelectionTableWidget(self)
        self.table.setColumnCount(6)
        self.table.setShowGrid(False)
        gui._set_compact_table(self.table)
        section, _ = gui._create_table_section(
            self.table, 'Track files',
            'Files with the same output name in each folder form one MKV. Other files keep their relative paths.',
            360,
        )
        layout.addWidget(section)
        layout.addStretch(1)
        self.retranslate()
        self.table.setWordWrap(False)
        for column, width in enumerate((320, 170, 92, 88, 95, 180)):
            self.table.setColumnWidth(column, width)
        self.table.horizontalHeader().setStretchLastSection(True)

    def retranslate(self):
        t = self.gui.t
        if self.scan or self.debounce.isActive():
            self.status.setText(t('Scanning track folder...'))
        elif self.source:
            self.status.setText(t('{count} companion files will be copied.').format(count=len(self.source.companions)))
        else:
            self.status.setText(self.error)
        self.status.setVisible(bool(self.status.text()))
        self.clear_button.setVisible(bool(self.table.rowCount()))
        self.table.setHorizontalHeaderLabels([t(label) for label in (
            'filename', 'output name', 'track type', 'Language', 'Delay (ms)', 'Track name',
        )])
        kinds = {'video': t('Video'), 'audio': t('Audio'), 'subtitles': t('Subtitles'),
                 'chapters': t('Chapters'), 'cover': t('Cover')}
        for row in range(self.table.rowCount()):
            track = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
            self.table.item(row, 2).setText(kinds[track.kind])

    def clear(self):
        if self.folder.text():
            self.folder.clear()
        else:
            self.folder_changed()

    def folder_changed(self, *, refresh=False):
        self.debounce.stop()
        if self.scan:
            self.scan.requestInterruption()
            self.scan = None
        self.error = ''
        self.source = None
        if not refresh:
            self.table.setRowCount(0)
        self.combine_dv.hide()
        if self.folder.text().strip():
            self.debounce.start()
        self.retranslate()

    def start_scan(self):
        path = self.gui._normalize_path_input(self.folder.text())
        if not path:
            self.clear()
            return
        root = Path(path).absolute()
        self.scan = TrackFolderScan(root, self)
        self.scan.finished.connect(self.scan_finished)
        self.scan.finished.connect(self.scan.deleteLater)
        self.scan.start()

    def scan_finished(self):
        scan = self.sender()
        if scan is not self.scan or self.gui._close_pending:
            return
        self.scan = None
        self.error = scan.error
        self.source = scan.result
        if self.source:
            self.populate_table()
        else:
            self.table.setRowCount(0)
        self.retranslate()

    def choose_folder(self):
        folder = choose_path(self.gui, self.gui.t('Select folder'), self.folder.text().strip())
        if folder:
            self.set_folder(folder)

    def set_folder(self, folder: str):
        # Dropping the same folder again must pick up edits made outside the application.
        folder = self.gui._normalize_path_input(folder)
        current = self.gui._normalize_path_input(self.folder.text())
        if current and Path(folder) == Path(current):
            self.folder_changed(refresh=True)
        else:
            self.folder.setText(folder)

    def populate_table(self):
        table = self.table
        # Only a refresh of the same folder keeps rows. Match by path and parsed metadata,
        # since adding or removing a file can change every row number.
        previous = {}
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            previous[item.data(Qt.ItemDataRole.UserRole)] = (
                item.checkState(), (table.item(row, 1).filename(), *(table.item(row, c).text() for c in range(2, 6))),
            )
        files = self.source.tracks
        previous_paths = {r.path for r in previous}
        paths = {r.path for r in files}
        layers = {r.layer for r in files}
        self.combine_dv.setVisible({'BL', 'EL'} <= layers)
        table.setRowCount(len(files))
        for row, file in enumerate(files):
            relative = file.path.relative_to(self.source.root)
            source = QTableWidgetItem(str(relative))
            source.setData(Qt.ItemDataRole.UserRole, file)
            # DGDemux can export the same TrueHD stream twice, with and without the AC-3 core.
            combined = file.path.suffix.lower() == '.thd+ac3'
            separate = file.path.with_suffix('.thd') if combined else None
            duplicate = separate in paths
            media = file.kind not in ('cover', 'chapters')
            checked = Qt.CheckState.Unchecked if duplicate else Qt.CheckState.Checked
            values = (file.output, '', file.language, str(file.delay) if media else '', file.name)
            if file in previous:
                previous_check, values = previous[file]
                if duplicate == (separate in previous_paths):
                    checked = previous_check
            source.setCheckState(checked)
            tip = str(file.path)
            if combined:
                tip += '\n' + self.gui.t('Uses the TrueHD stream. Select the separate AC-3 file to keep the core.')
            source.setToolTip(tip)
            table.setItem(row, 0, source)
            for column, text in enumerate(values, 1):
                item = RelativeOutputItem(text, relative) if column == 1 else QTableWidgetItem(text)
                table.setItem(row, column, item, editable=column == 1 or media and column >= 3)

    def request(self, output_folder: str) -> MuxRequest:
        if self.error or self.scan or self.debounce.isActive():
            raise ValueError(self.error or self.gui.t('Scanning track folder...'))
        if not self.source:
            raise ValueError(self.gui.t('Select a track folder.'))
        if not self.table.rowCount() and not self.source.companions:
            raise ValueError(self.gui.t('No supported track files found.'))
        rows = []
        for i in range(self.table.rowCount()):
            source, output, _, language, delay, name = (self.table.item(i, n) for n in range(6))
            if source.checkState() != Qt.CheckState.Checked:
                continue
            track = source.data(Qt.ItemDataRole.UserRole)
            try:
                ms = int(delay.text()) if track.kind not in ('cover', 'chapters') else 0
            except ValueError:
                raise ValueError(self.gui.t('Invalid delay in row {row}.').format(row=i + 1)) from None
            rows.append(replace(track, output=output.filename(), language=language.text().strip(), delay=ms, name=name.text()))
        return plan_mux(rows, output_folder, self.gui._app_config.remux.compress_pgs, self.combine_dv.isChecked(),
                        source=self.source)
