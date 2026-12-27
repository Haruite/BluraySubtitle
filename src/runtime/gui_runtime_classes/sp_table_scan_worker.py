from contextvars import copy_context
import threading
import traceback

from PyQt6.QtCore import QObject, pyqtSignal

from src.bdmv.menu_ocr import MenuOCR
from src.exports.utils import print_tb_string_terminal
from src.runtime import TaskCancelled
from src.runtime.sp_scan import scan_extras


class SpTableScanWorker(QObject):
    """Probe one immutable snapshot of table3 rows outside the GUI thread.

    Paths and selection policy are captured before the thread starts. Media
    probes are cached by normalized path so repeated clips across playlists are
    read once per scan. Each result contains only row metadata, classification,
    and the calculated selection defaults; the GUI thread remains the sole
    owner of widgets and applies the payload through its current worker identity.
    """

    result = pyqtSignal(int, bool, str, object)
    finished = pyqtSignal()
    canceled = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, rows: list[dict[str, object]], cancel_event: threading.Event, options, threshold,
                 *, naming_details=False, samples=None, pictures=None):
        super().__init__()
        self._context = copy_context()
        self._rows = rows
        self._options = options
        self._threshold = threshold
        self._naming_details = naming_details
        # Only the current worker publishes measurements back to this loaded disc set.
        self.samples = dict(samples or {})
        self.pictures = dict(pictures or {})
        self._cancel_event = cancel_event

    def _check_canceled(self) -> None:
        if self._cancel_event.is_set():
            raise TaskCancelled()

    def run(self):
        self._context.run(self._scan)

    def _scan(self):
        try:
            with MenuOCR(self._check_canceled) as ocr:
                for result in scan_extras(self._rows, self._options, self._threshold, ocr, self._cancel_event,
                                          naming_details=self._naming_details, samples=self.samples,
                                          pictures=self.pictures):
                    self.result.emit(*result)
            self._check_canceled()
            self.finished.emit()
        except TaskCancelled:
            self.canceled.emit()
        except Exception:
            tb = traceback.format_exc()
            print_tb_string_terminal(tb)
            self.failed.emit(tb)
