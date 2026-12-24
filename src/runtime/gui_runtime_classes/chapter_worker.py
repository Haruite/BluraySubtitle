from contextvars import copy_context
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QObject, pyqtSignal

from src.runtime.chapter_files import ChapterMode, ChapterTarget
from src.runtime.chapter_undo import restore_chapters
from src.core.i18n import translate_text
from src.exports.utils import print_terminal_line, print_tb_string_terminal
from src.runtime import TaskCancelled
from src.runtime.services import BluraySubtitle


@dataclass(frozen=True)
class AddChaptersRequest:
    bdmv_path: str
    mkv_targets: tuple[ChapterTarget, ...]
    mode: ChapterMode
    undo_path: str


@dataclass(frozen=True)
class UndoChaptersRequest:
    undo_path: str


class ChapterWorker(QObject):
    progress = pyqtSignal(int)
    label = pyqtSignal(str)
    finished = pyqtSignal()
    canceled = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, request: AddChaptersRequest | UndoChaptersRequest, cancel_event: threading.Event):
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
            if isinstance(request, UndoChaptersRequest):
                restore_chapters(Path(request.undo_path), self.cancel_event, progress_cb)
                self.finished.emit()
                return
            service = BluraySubtitle(
                request.bdmv_path,
                [], False, progress_cb, disc_folders=[],
            )
            service.add_chapters_to_mkv(request.mkv_targets, request.mode, self.cancel_event,
                                        undo_path=request.undo_path)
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
