from contextvars import copy_context
import threading
import traceback
from dataclasses import dataclass
from typing import Optional

from PyQt6.QtCore import QObject, pyqtSignal

from src.core.filenames import ChapterNames
from src.core.i18n import translate_text
from src.exports.utils import mkvmerge_cancellation_scope, print_terminal_line, print_tb_string_terminal
from src.runtime import TaskCancelled
from src.runtime.services import BluraySubtitle


@dataclass(frozen=True)
class AddChaptersRequest:
    bdmv_path: str
    mkv_targets: tuple[tuple[str, str], ...]
    selected_mpls: tuple[str, ...]
    edit_original: bool
    chapter_titles: dict[str, ChapterNames] | None = None


class ChapterWorker(QObject):
    progress = pyqtSignal(int)
    label = pyqtSignal(str)
    finished = pyqtSignal()
    canceled = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, request: AddChaptersRequest, cancel_event: threading.Event):
        super().__init__()
        self._context = copy_context()
        self.request = request
        self.cancel_event = cancel_event

    def run(self) -> None:
        self._context.run(self._run)

    def _run(self) -> None:
        try:
            def progress_cb(value: Optional[int] = None, text: Optional[str] = None) -> None:
                if value is not None:
                    self.progress.emit(int(value))
                if text:
                    self.label.emit(str(text))
                if self.cancel_event.is_set():
                    raise TaskCancelled()

            request = self.request
            progress_cb(0, 'Preparing')
            service = BluraySubtitle(
                request.bdmv_path,
                [source_path for source_path, _ in request.mkv_targets],
                request.edit_original,
                progress_cb,
            )
            with mkvmerge_cancellation_scope(self.cancel_event):
                service.add_chapters_to_mkv(
                    list(request.mkv_targets),
                    list(request.selected_mpls),
                    request.edit_original,
                    cancel_event=self.cancel_event,
                    chapter_titles=request.chapter_titles,
                )
            if self.cancel_event.is_set():
                raise TaskCancelled()
            print_terminal_line(translate_text('[BluraySubtitle] Add-chapters worker: finished successfully.'))
        except TaskCancelled:
            print_terminal_line(translate_text('[BluraySubtitle] Add-chapters worker: canceled.'))
            self.canceled.emit()
        except Exception:
            error_text = traceback.format_exc()
            print_tb_string_terminal(error_text)
            self.failed.emit(error_text)
        else:
            self.finished.emit()
