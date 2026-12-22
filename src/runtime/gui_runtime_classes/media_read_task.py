"""Cancellable background reads for modal media inspectors."""
from contextvars import copy_context
from threading import Event

from PyQt6.QtCore import QObject, QRunnable, pyqtSignal

from src.runtime import TaskCancelled


class _Signals(QObject):
    ready = pyqtSignal(object, object, str)
    progress = pyqtSignal(object, int)


class MediaReadTask(QRunnable):
    """Discard obsolete results when the selection changes or the dialog closes."""

    def __init__(self, operation, slot, progress=None):
        super().__init__()
        self.cancel = Event()
        self.context = copy_context()
        self.signals = _Signals()
        self.signals.ready.connect(slot)
        self.operation = operation
        self.report = progress is not None
        if progress is not None:
            self.signals.progress.connect(progress)

    def run(self):
        if self.cancel.is_set():
            return
        try:
            if self.report:
                result = self.context.run(
                    self.operation, self.cancel, lambda pct: self.signals.progress.emit(self.cancel, pct)
                )
            else:
                result = self.context.run(self.operation, self.cancel)
        except TaskCancelled:
            return
        except Exception as exc:
            self.signals.ready.emit(self.cancel, None, str(exc))
        else:
            self.signals.ready.emit(self.cancel, result, '')
