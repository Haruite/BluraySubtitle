from contextvars import copy_context
import threading
import traceback

from PyQt6.QtCore import pyqtSignal, QObject

from src.core.i18n import translate_text
from src.domain.subtitles import list_subtitle_files
from src.exports.utils import print_tb_string_terminal
from src.runtime import TaskCancelled


class SubtitleFolderScanWorker(QObject):
    progress = pyqtSignal(int)
    result = pyqtSignal(object)
    canceled = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, subtitle_folder: str, cancel_event: threading.Event):
        super().__init__()
        self._context = copy_context()
        self.subtitle_folder = subtitle_folder
        self.cancel_event = cancel_event

    def run(self):
        self._context.run(self._run)

    def _run(self):
        try:
            if self.cancel_event.is_set():
                raise TaskCancelled()
            files = list_subtitle_files(self.subtitle_folder)
            unreadable = []
            for index, path in enumerate(files, 1):
                if self.cancel_event.is_set():
                    raise TaskCancelled()
                # Matching uses filenames. Check access without parsing events or scanning large SUP files.
                try:
                    with open(path, 'rb', buffering=0) as stream:
                        stream.read(1)
                except OSError:
                    unreadable.append(path)
                self.progress.emit(index * 1000 // len(files))
            if self.cancel_event.is_set():
                raise TaskCancelled()
            if unreadable:
                # Dropping a file would shift subsequent unnumbered matches.
                raise ValueError(translate_text('Could not read subtitles: {paths}').format(paths='\n'.join(unreadable)))
            self.result.emit(tuple(files))
        except TaskCancelled:
            self.canceled.emit()
        except Exception:
            tb = traceback.format_exc()
            print_tb_string_terminal(tb)
            self.failed.emit(tb)
