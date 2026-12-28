"""Auto-generated split target: lifecycle_and_configuration."""

import multiprocessing
import os
import threading
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import Callable, Optional

from PyQt6.QtCore import QCoreApplication, QThread

from src.core import disc_files
from src.bdmv import Chapter
from src.bdmv.navigation import Navigation
from src.bdmv.selection import PlaylistCandidate
from .service_base import BluraySubtitleServiceBase
from .. import TaskCancelled, worker_process_context
from ...core.i18n import translate_text
from ...domain import Subtitle
from ...domain.subtitles import ass_model
from ...domain.subtitles.subtitle import ASS_EXTENSIONS
from ...domain.subtitles import parse_subtitle_worker as _parse_subtitle_worker


class LifecycleConfigurationMixin(BluraySubtitleServiceBase):
    def __init__(self, bluray_path: str, sub_files: list[str] = None, checked: bool = True,
                 progress_dialog: Optional[object] = None,
                 *, disc_folders: list[str] | None = None):
        self.sub_files = sub_files
        self.mp4_fallbacks: dict[str, str] = {}
        if disc_folders is None:
            disc_folders = sorted(disc_files.sources(bluray_path))
        self.bluray_folders = list(disc_folders)
        self.checked = checked
        self.progress_dialog = progress_dialog
        self._subtitle_cache: dict[str, Subtitle] = {}
        self.allow_partial_missing_non_video_tracks = False

    def t(self, text: str) -> str:
        return translate_text(str(text), getattr(self, '_language_code', None))

    def _progress(self, value: Optional[int] = None, text: Optional[str] = None):
        if self.progress_dialog is None:
            return
        if callable(self.progress_dialog):
            try:
                self.progress_dialog(value, text)
            except TypeError:
                if value is not None:
                    self.progress_dialog(value)
        else:
            if text is not None and hasattr(self.progress_dialog, 'setLabelText'):
                self.progress_dialog.setLabelText(translate_text(text))
            if value is not None and hasattr(self.progress_dialog, 'setValue'):
                self.progress_dialog.setValue(int(value))
        app = QCoreApplication.instance()
        if app and QThread.currentThread() == app.thread():
            QCoreApplication.processEvents()

    def _preload_subtitles(self, file_paths: list[str], cancel_event: Optional[threading.Event] = None):
        """Parse every requested subtitle once and fail if any input cannot be loaded."""
        if not file_paths:
            return
        missing = [p for p in file_paths if p and p not in self._subtitle_cache]
        if not missing:
            return
        local_extensions = ('.sup',) + (ASS_EXTENSIONS if ass_model.ass_native else ())
        local = [path for path in missing if path.lower().endswith(local_extensions)]
        parallel = [path for path in missing if not path.lower().endswith(local_extensions)]
        if local:
            self._preload_subtitles_single(local, cancel_event)
        if parallel:
            try:
                self._preload_subtitles_multiprocess(parallel, cancel_event)
            except TaskCancelled:
                raise
            except Exception as error:
                print(f'Multiprocessing parse failed, switching to single-process mode: {str(error)}')
            remaining = [path for path in parallel if path not in self._subtitle_cache]
            if remaining:
                self._preload_subtitles_single(remaining, cancel_event)
        unloaded = [path for path in missing if path not in self._subtitle_cache]
        if unloaded:
            raise ValueError(translate_text('Failed to load subtitle file: {path}').format(path=unloaded[0]))

    def _preload_subtitles_single(self, file_paths: list[str], cancel_event: Optional[threading.Event] = None):
        """Parse subtitles in single-process mode."""
        def check_cancel():
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()

        for p in file_paths:
            check_cancel()
            try:
                self._subtitle_cache[p] = Subtitle(p, check_cancel=check_cancel)
            except TaskCancelled:
                raise
            except Exception as e:
                print(f'Failed to load subtitle file ｢{p}｣: {str(e)}')

    def _preload_subtitles_multiprocess(self, file_paths: list[str], cancel_event: Optional[threading.Event] = None):
        """Parse subtitles in multiprocessing mode."""
        if cancel_event and cancel_event.is_set():
            raise TaskCancelled()
        if len(file_paths) == 1:
            self._preload_subtitles_single(file_paths, cancel_event)
            return

        if multiprocessing.current_process().name != 'MainProcess':
            return

        max_workers = min(len(file_paths), os.cpu_count() or 1)
        try:
            with ProcessPoolExecutor(max_workers=max_workers, mp_context=worker_process_context()) as ex:
                futures = [ex.submit(_parse_subtitle_worker, p) for p in file_paths]
                for fut in as_completed(futures):
                    if cancel_event and cancel_event.is_set():
                        for f in futures:
                            f.cancel()
                        raise TaskCancelled()
                    p = None
                    try:
                        p, sub = fut.result()
                        if sub is not None:
                            self._subtitle_cache[p] = sub
                    except Exception as e:
                        if p:
                            print(f'Failed to load subtitle file ｢{p}｣: {str(e)}')
                        else:
                            print(f'Failed to load subtitle file: {str(e)}')
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()
        except TaskCancelled:
            raise
        except Exception as e:
            # Propagate exception so caller can decide fallback behavior.
            raise Exception(f'Multiprocessing parse failed: {str(e)}')

    @staticmethod
    def playlist_candidates(bluray_folder: str, checked: bool, navigation: Navigation,
                            chapters: dict[str, Chapter], check_canceled: Callable[[], None] | None):
        stream_folder = os.path.join(bluray_folder, 'BDMV', 'STREAM')
        candidates = []
        stream_sizes: dict[str, int | None] = {}
        menus = {navigation.menu, *(name for name, label in navigation.menu_labels if label == "Interactive menu")}
        for mpls_file_path, chapter in chapters.items():
            if check_canceled is not None:
                check_canceled()
            if os.path.splitext(os.path.basename(mpls_file_path))[0] in menus:
                continue
            if checked:
                total_size = 1
            else:
                total_size = 0
                for clip in dict.fromkeys(row[0] for row in chapter.in_out_time):
                    if check_canceled is not None:
                        check_canceled()
                    m2ts_file = os.path.join(stream_folder, f'{clip}.m2ts')
                    if clip not in stream_sizes:
                        try:
                            stream_sizes[clip] = disc_files.getsize(m2ts_file)
                        except FileNotFoundError:
                            stream_sizes[clip] = None
                    size = stream_sizes[clip]
                    if size is not None:
                        total_size += size
                    else:
                        print(f'\033[31mError, m2ts file ｢{m2ts_file}｣ in ｢{mpls_file_path}｣ not found\033[0m')
            candidates.append(PlaylistCandidate.from_chapter(
                mpls_file_path, chapter, disc_files.getsize(getattr(chapter, 'backup', '') or mpls_file_path), total_size,
            ))
        return candidates
