"""Cancellable disc exports initiated outside the main execution button."""

from contextvars import copy_context
from functools import partial
import os
from pathlib import Path
from threading import Event

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QFileDialog

from src.exports.utils import print_terminal_line
from src.runtime import TaskCancelled
from src.runtime.disc_archive import ArchiveDisc, plan_disc_archive, write_disc_archive
from .scan_progress_dialog import ScanProgressDialog


class DiscExportWorker(QThread):
    progress = pyqtSignal(int)

    def __init__(self, operation):
        super().__init__()
        self.context = copy_context()
        self.operation = operation
        self.cancel = Event()
        self.canceled = False
        self.error = ""

    def run(self):
        try:
            self.context.run(self.operation, self.cancel, self.progress.emit)
        except TaskCancelled:
            self.canceled = True
        except Exception as error:
            self.error = str(error) or type(error).__name__

    def execute(self, parent, title, cancel_text):
        progress = ScanProgressDialog(parent, title, cancel_text, show_delay_ms=None)
        progress.bar.setRange(0, 1000)
        progress.cancel_requested.connect(self.cancel.set)
        self.progress.connect(progress.bar.setValue)
        self.finished.connect(progress.finish)
        self.start()
        progress.exec()
        self.wait()


def export_disc_archive(gui, table):
    if table is not gui.table1:
        return
    if gui.disc_tasks.busy() or gui.disc_tasks.pending:
        gui._show_bottom_message("Loading...")
        return
    t = gui.t
    source = Path(os.path.abspath(gui._normalize_path_input(gui.bdmv_folder_path.text())))
    if os.path.normcase(source) != gui._bdmv_source_state_path:
        gui._show_error_dialog(t("Source changed. Reload the folder: {path}").format(path=source))
        return
    discs = []
    for number, root, _ in table.selected_discs():
        volume = table.disc_type(number - 1)
        if volume is None or os.path.normpath(volume.root) != root:
            gui._show_error_dialog(t("Source changed. Reload the folder: {path}").format(path=root))
            return
        disc = volume.disc
        playlists = frozenset(Path(p).name.lower() for p in disc.chapters)
        discs.append(ArchiveDisc(Path(os.path.abspath(root)), playlists, disc.navigation.info.menu_files))
    if not discs:
        gui._show_error_dialog(t("Check at least one disc to archive."))
        return
    title = t("Archive disc structure")
    folder = gui._normalize_path_input(gui.output_folder_path.text())
    if not os.path.isdir(folder):
        folder = gui._output_parent_folder()
    name = discs[0].root.name if source == discs[0].root / "BDMV" else source.name
    path, _ = QFileDialog.getSaveFileName(
        gui, title, str(Path(folder) / ((name or "BDMV") + ".zip")), t("ZIP archive (*.zip)"),
        options=QFileDialog.Option.DontConfirmOverwrite,
    )
    if not path:
        return
    try:
        output = Path(path if path.lower().endswith(".zip") else path + ".zip")
        request = plan_disc_archive(source, tuple(discs), output)
    except (ValueError, OSError, RuntimeError) as error:
        gui._show_error_dialog(str(error))
        return
    worker = DiscExportWorker(partial(write_disc_archive, request))
    worker.execute(gui, t("Archiving disc structure…"), t("Cancel"))
    if worker.error:
        gui._show_error_dialog(worker.error)
    elif worker.canceled:
        gui._show_bottom_message("Canceled.")
    else:
        message = t("Exported to {path}").format(path=output)
        print_terminal_line(message)
        gui.open_folder_path(str(output.parent))
        gui._show_task_summary(title, message)
