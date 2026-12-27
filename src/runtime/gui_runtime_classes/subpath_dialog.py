"""Explicit, per-playlist auxiliary outputs for the selected disc."""
from contextvars import copy_context
from pathlib import Path
import struct
import subprocess
from threading import Event

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QFormLayout, QHBoxLayout, QLabel, QPushButton, QTableWidgetItem, QVBoxLayout,
)

from src.bdmv.chapter import PTS_HZ
from src.bdmv.m2ts import M2TS
from src.bdmv.track_names import playlist_key
from src.core import disc_files
from src.exports.utils import get_time_str
from src.runtime import TaskCancelled
from src.runtime.subpath_export import candidates, export_subpaths, plan_exports
from .custom_box import PathEdit
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .file_dialog import choose_path
from .scan_progress_dialog import ScanProgressDialog
from .track_details import main_ranges
from .widget_animations import AnimatedMessageBox, MediaDetailsDialog


class _Exporter(QThread):
    progress = pyqtSignal(int)

    def __init__(self, jobs):
        super().__init__()
        self.context = copy_context()
        self.jobs = jobs
        self.cancel = Event()
        self.completed = 0
        self.error = ""

    def run(self):
        try:
            self.context.run(self.write)
        except TaskCancelled:
            pass
        except Exception as error:
            self.error = str(error)

    def write(self):
        for _ in export_subpaths(self.jobs, self.cancel, self.progress.emit):
            self.completed += 1


class SubpathDialog(MediaDetailsDialog):
    def __init__(self, gui, disc, notes, parent):
        super().__init__(parent)
        self.gui = gui
        self.disc = disc
        self.chapters = {Path(path).stem: notes[Path(path).name].chapter if Path(path).name in notes else chapter
                         for path, chapter in disc.chapters.items()}
        self.ranges = main_ranges(gui) if gui.get_selected_function_id() in (3, 4) else {}
        t = gui.t
        self.setWindowTitle(t("Export PiP and SubPaths"))
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.playlist = StyledComboBox(self)
        for name, playlist in sorted(disc.structures.items()):
            if next(candidates(playlist), None):
                self.playlist.addItem(name + ".mpls", name)
        for path in disc.chapters:
            if path in disc.main_playlists and (index := self.playlist.findData(Path(path).stem)) >= 0:
                self.playlist.setCurrentIndex(index)
                break
        self.scope = StyledComboBox(self)
        form.addRow("MPLS", self.playlist)
        form.addRow(t("Export scope"), self.scope)
        layout.addLayout(form)
        self.table = SelectionTableWidget(self)
        columns = ("Select", "Content type", "tracks", "SubPath", "M2TS file", "Duration", "output name")
        self.table.setColumnCount(len(columns))
        self.table.setHorizontalHeaderLabels([t(k) for k in columns])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.table)
        help_text = QLabel(t(
            "PiP includes a JSON file with positioning and timing. Independent tracks and whole clips use their full duration."
        ))
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        destination = QHBoxLayout()
        destination.addWidget(QLabel(t("Output Folder")))
        self.folder = PathEdit(self)
        self.folder.setText(gui._output_parent_folder())
        destination.addWidget(self.folder)
        browse = QPushButton(t("Browse"))
        browse.clicked.connect(self._browse)
        destination.addWidget(browse)
        layout.addLayout(destination)
        actions = QHBoxLayout()
        actions.addStretch()
        export = QPushButton(t("Export"))
        export.clicked.connect(self._export)
        actions.addWidget(export)
        close = QPushButton(t("Close"))
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.playlist.currentIndexChanged.connect(self._playlist)
        self.scope.currentIndexChanged.connect(self._populate)
        self._playlist()
        area = self.screen().availableGeometry()
        self.resize(min(940, area.width() - 48), min(560, area.height() - 48))

    def _browse(self):
        if folder := choose_path(self, self.gui.t("Select Output Folder"), self.folder.text()):
            self.folder.setText(folder)

    def _playlist(self):
        name = self.playlist.currentData()
        if not name:
            return
        self.chapter = self.chapters[name]
        self.scope.blockSignals(True)
        self.scope.clear()
        self.scope.addItem(self.gui.t("Full playlist"), None)
        for start, end in self.ranges.get(playlist_key(self.chapter.file_path), ()):
            if start or end != self.chapter.timeline.duration:
                self.scope.addItem(f"{get_time_str(start / PTS_HZ)} – {get_time_str(end / PTS_HZ)}", (start, end))
        self.scope.blockSignals(False)
        self._populate()

    def _populate(self):
        playlist = self.disc.structures[self.playlist.currentData()]
        window = self.scope.currentData()
        self.choices = sorted(candidates(playlist, self.chapter), key=lambda c: (
            c.raw, not c.name.startswith("SV"), not c.name.startswith("SA")))
        self.table.setRowCount(len(self.choices))
        tracks = {track.slot: track for item in playlist.items for track in item.tracks}
        for i, choice in enumerate(self.choices):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Unchecked)
            bounds = choice.bounds(playlist, window)
            if (window and (choice.raw or choice.clock is not None)) or (bounds and bounds[1] <= bounds[0]):
                check.setFlags(Qt.ItemFlag.NoItemFlags)
            self.table.setItem(i, 0, check)
            descriptions = []
            for slot in choice.slots:
                track = tracks[slot]
                codec = M2TS._codec_from_stream_type(track.stream.coding)[1]
                if track.stream.coding == 0xA2:
                    codec = "DTS Express"
                descriptions.append(" ".join(filter(None, (slot, codec, track.stream.language))))
            values = (self.gui.t(choice.label), " + ".join(descriptions), ", ".join(map(str, choice.paths)),
                      ", ".join(name + ".m2ts" for name in choice.clips),
                      get_time_str((bounds[1] - bounds[0]) / PTS_HZ) if bounds and bounds[1] > bounds[0] else "—",
                      choice.filename(playlist, self.chapter, window))
            for column, text in enumerate(values, 1):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(i, column, item)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(4, min(240, self.table.columnWidth(4)))

    def _export(self):
        selected = [c for i, c in enumerate(self.choices)
                    if self.table.item(i, 0).checkState() == Qt.CheckState.Checked]
        try:
            with disc_files.session(self.disc.source_path):
                jobs = plan_exports(self.folder.text().strip(), self.disc.structures[self.playlist.currentData()],
                                    self.chapter, selected, self.scope.currentData(), formats=self.gui._app_config.filenames)
        except (OSError, RuntimeError, KeyError, ValueError, IndexError, struct.error, AssertionError, subprocess.SubprocessError) as error:
            self.gui._show_error_dialog(str(error))
            return
        t = self.gui.t
        worker = _Exporter(jobs)
        progress = ScanProgressDialog(self, self.windowTitle(), t("Cancel"), show_delay_ms=None)
        progress.bar.setRange(0, 1000)
        progress.cancel_requested.connect(worker.cancel.set)
        worker.progress.connect(progress.bar.setValue)
        worker.finished.connect(progress.finish)
        worker.start()
        progress.exec()
        worker.wait()
        if worker.error:
            self.gui._show_error_dialog(worker.error)
        else:
            text = t("Exported {count} outputs to {folder}.").format(count=worker.completed, folder=jobs[0].output.parent)
            if worker.completed < len(jobs):
                text = t("Canceled.") + " " + text
            AnimatedMessageBox.information(self, self.windowTitle(), text)
