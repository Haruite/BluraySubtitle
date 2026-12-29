from contextvars import copy_context
import threading
import traceback
from dataclasses import dataclass
from typing import Optional

from PyQt6.QtCore import pyqtSignal, QObject

from src.exports.utils import print_terminal_line, print_tb_string_terminal
from src.runtime import TaskCancelled
from src.runtime.services import BluraySubtitle


@dataclass(frozen=True)
class MergeSubtitleRequest:
    bdmv_path: str
    subtitle_files: tuple[str, ...]
    complete_bluray_folder: bool
    selected_mpls: tuple[tuple[str, str], ...]
    assignments: tuple[tuple[str, str, str, str], ...]


class MergeWorker(QObject):
    progress = pyqtSignal(int)
    label = pyqtSignal(str)
    finished = pyqtSignal()
    canceled = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, request: MergeSubtitleRequest, cancel_event: threading.Event):
        super().__init__()
        self._context = copy_context()
        self.request = request
        self.cancel_event = cancel_event

    def run(self):
        self._context.run(self._run)

    def _run(self):
        try:
            def progress_cb(value: Optional[int] = None, text: Optional[str] = None):
                if value is not None:
                    self.progress.emit(int(value))
                if text:
                    self.label.emit(str(text))
                if self.cancel_event.is_set():
                    raise TaskCancelled()

            progress_cb(text='Preparing')
            request = self.request
            service = BluraySubtitle(
                request.bdmv_path,
                list(request.subtitle_files),
                request.complete_bluray_folder,
                progress_cb,
                disc_folders=list(dict.fromkeys(folder for folder, _ in request.selected_mpls)),
            )
            service.merge_subtitles(
                request.assignments,
                cancel_event=self.cancel_event,
                selected_mpls=request.selected_mpls,
            )
            service.completion()
            if self.cancel_event.is_set():
                raise TaskCancelled()
            print_terminal_line('[BluraySubtitle] Merge worker: finished successfully.')
        except TaskCancelled:
            print_terminal_line('[BluraySubtitle] Merge worker: canceled.')
            self.canceled.emit()
        except Exception:
            tb = traceback.format_exc()
            print_tb_string_terminal(tb)
            self.failed.emit(tb)
        else:
            self.finished.emit()
