"""Run captured Remux and Encode tasks in order, with one final GUI report."""

from contextvars import copy_context
from threading import Event
import traceback

from PyQt6.QtCore import QThread, pyqtSignal

from src.core.i18n import translate_text
from src.exports.utils import mkvmerge_cancellation_scope, print_tb_string_terminal, print_terminal_line
from src.runtime import TaskCancelled
from src.runtime.encode import EncodeRequest
from src.runtime.encode_results import EncodeBatchResult, format_encode_batch_error_summary
from src.runtime.remux import RemuxRequest
from src.runtime.services import BluraySubtitle
from src.runtime.services_split.media_info_and_track_mapping import mpls_playlist_caches_clear
from src.runtime.track_files import MuxRequest, mux_track_files


MediaRequest = RemuxRequest | EncodeRequest | MuxRequest


def task_label(current: int, total: int, path: str) -> str:
    return translate_text('Task {current}/{total} · {path}').format(current=current, total=total, path=path)


class MediaWorker(QThread):
    task_started = pyqtSignal(int, int, str)
    progress = pyqtSignal(int)
    label = pyqtSignal(str)

    def __init__(self, requests: tuple[MediaRequest, ...], parent=None):
        super().__init__(parent)
        self.requests = requests
        self._context = copy_context()
        self.cancel_event = Event()
        self.messages = []
        self.mp4_fallbacks = {}
        self._request_index = 0
        self.errors = False
        self.canceled = False

    def run(self):
        self._context.run(self._run)

    def _progress(self, value=None, text=None):
        if self.cancel_event.is_set():
            raise TaskCancelled()
        if value is not None:
            self.progress.emit(int(value))
        if text:
            self.label.emit(str(text))

    def _execute(self, request: MediaRequest) -> tuple[bool, str]:
        mpls_playlist_caches_clear()
        if isinstance(request, MuxRequest):
            mux_track_files(request, self._progress, self.cancel_event)
            return False, ''

        # Each request already captures its sources, including SP-only discs.
        encode = isinstance(request, EncodeRequest)
        root = request.source_root if encode else request.bdmv_path
        service = BluraySubtitle(root, progress_dialog=self._progress, disc_folders=[])
        self.mp4_fallbacks[self._request_index] = service.mp4_fallbacks
        if encode:
            result = service.episodes_encode(request, cancel_event=self.cancel_event)
            if not isinstance(result, EncodeBatchResult):
                raise RuntimeError(translate_text('Encode batch did not return a result'))
            warnings = tuple(getattr(service, 'encode_warnings', ()) or ())
            if result.failed_rows:
                return True, format_encode_batch_error_summary(result, warnings)
        else:
            service.episodes_remux(request, cancel_event=self.cancel_event)
            warnings = getattr(service, 'remux_warnings', ()) or ()
        return False, '\n\n'.join(map(str, warnings))

    def _run(self):
        total = len(self.requests)
        for current, request in enumerate(self.requests, 1):
            self._request_index = current - 1
            if self.cancel_event.is_set():
                self.canceled = True
                break
            heading = ''
            encode = isinstance(request, EncodeRequest)
            if total > 1:
                path = request.source_root if encode else request.bdmv_path
                self.task_started.emit(current, total, path)
                heading = task_label(current, total, path)
                print_terminal_line(heading)
            try:
                with mkvmerge_cancellation_scope(self.cancel_event):
                    errors, message = self._execute(request)
                if self.cancel_event.is_set():
                    raise TaskCancelled()
            except TaskCancelled:
                self.canceled = True
                print_terminal_line(translate_text('[BluraySubtitle] Encode worker: canceled.' if encode else
                                                   '[BluraySubtitle] Remux worker: canceled.'))
                break
            except Exception:
                errors, message = True, traceback.format_exc()
                print_tb_string_terminal(message)
            else:
                if errors:
                    status = '[BluraySubtitle] Encode worker: completed with row errors.'
                elif message:
                    status = ('[BluraySubtitle] Encode worker: finished with warnings.' if encode else
                              '[BluraySubtitle] Remux worker: finished with warnings.')
                else:
                    status = ('[BluraySubtitle] Encode worker: finished successfully.' if encode else
                              '[BluraySubtitle] Remux worker: finished successfully.')
                print_terminal_line(translate_text(status))
            self.errors |= errors
            if message:
                self.messages.append(f'{heading}\n{message}' if heading else message)
            # Parallel encoder failures can also set the event to stop unsafe work.
            if self.cancel_event.is_set():
                break
