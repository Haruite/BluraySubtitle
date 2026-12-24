"""Cancelable probes for the single Remux input table."""
from contextvars import copy_context
import threading
import traceback

from PyQt6.QtCore import QThread, pyqtSignal

from src.runtime import TaskCancelled
from src.runtime.matroska_input import scan_matroska


class MatroskaScan(QThread):
    reading = pyqtSignal(str)

    def __init__(self, folder, parent):
        super().__init__(parent)
        self.context = copy_context()
        self.folder = folder
        self.cancel = threading.Event()
        self.files = []
        self.error = ''

    def requestInterruption(self):
        self.cancel.set()
        super().requestInterruption()

    def run(self):
        try:
            self.context.run(self._scan)
        except TaskCancelled:
            pass
        except (OSError, ValueError, RuntimeError) as error:
            self.error = str(error)
        except Exception:
            self.error = traceback.format_exc()

    def _scan(self):
        for file in scan_matroska(self.folder, self.cancel):
            self.files.append(file)
            self.reading.emit(file.path)
