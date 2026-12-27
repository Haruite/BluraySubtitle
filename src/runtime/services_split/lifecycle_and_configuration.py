"""Auto-generated split target: lifecycle_and_configuration."""

import multiprocessing
import os
import struct
import threading
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import QCoreApplication, QThread

from src.core import disc_files
from src.bdmv import Chapter, MPLS
from src.bdmv.metadata import Title, feature_metadata, read_metadata
from src.core.app_config import RemuxPreferences
from src.bdmv.navigation import Navigation, read_navigation
from src.bdmv.selection import PlaylistCandidate, is_bonus_disc, select_main_playlists
from .service_base import BluraySubtitleServiceBase
from .. import TaskCancelled, worker_process_context
from ...core import DEFAULT_APPROX_EPISODE_DURATION_SECONDS
from ...core.i18n import translate_text
from ...domain import Subtitle
from ...domain.subtitles import ass_model
from ...domain.subtitles.subtitle import ASS_EXTENSIONS
from ...domain.subtitles import parse_subtitle_worker as _parse_subtitle_worker


class LifecycleConfigurationMixin(BluraySubtitleServiceBase):
    def __init__(self, bluray_path: str, sub_files: list[str] = None, checked: bool = True,
                 progress_dialog: Optional[object] = None,
                 approx_episode_duration_seconds: float | None = None,
                 movie_mode: bool = False,
                 mux_dolby_vision: bool = True, *, disc_folders: list[str] | None = None):
        self.sub_files = sub_files
        self.bdmv_path = bluray_path
        if disc_folders is None:
            disc_folders = sorted(disc_files.sources(bluray_path))
        self.bluray_folders = list(disc_folders)
        self.checked = checked
        self.progress_dialog = progress_dialog
        self.configuration = {}
        self._subtitle_cache: dict[str, Subtitle] = {}
        self._disc_titles: dict[str, Title] = {}
        self.movie_mode = bool(movie_mode)
        self.mux_dolby_vision = bool(mux_dolby_vision)
        self.allow_partial_missing_non_video_tracks = False
        self._dovi_mux_plan: Optional[dict[str, object]] = None
        self._sp_index_by_bdmv: dict[int, int] = {}
        try:
            val = float(approx_episode_duration_seconds or DEFAULT_APPROX_EPISODE_DURATION_SECONDS)
            self.approx_episode_duration_seconds = val if val > 0 else DEFAULT_APPROX_EPISODE_DURATION_SECONDS
        except Exception:
            self.approx_episode_duration_seconds = DEFAULT_APPROX_EPISODE_DURATION_SECONDS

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

    def get_default_main_mpls(
            self, bluray_folder: str, checked: bool, movie_mode: bool = False, *,
            chapters: dict[str, Chapter] | None = None, check_canceled: Callable[[], None] | None = None,
            navigation: Navigation | None = None, structures=None, remux: RemuxPreferences = RemuxPreferences(),
    ) -> list[str]:
        """Resolve menu choices first, then score playable titles and possible alternate cuts."""
        if navigation is None:
            navigation = read_navigation(Path(bluray_folder) / 'BDMV', check_canceled)
        candidates = self.playlist_candidates(bluray_folder, checked, navigation, chapters, check_canceled)
        episode_seconds = getattr(self, 'approx_episode_duration_seconds', DEFAULT_APPROX_EPISODE_DURATION_SECONDS)
        main = select_main_playlists(candidates, navigation, movie_mode, episode_seconds, check_canceled)
        if structures is not None:
            playlist = structures.get(Path(main[0]).stem) if main else None
            metadata = feature_metadata(bluray_folder, playlist, navigation.info.catalog, artwork=False)
            self._disc_titles[os.path.normpath(bluray_folder)] = metadata.preferred(
                remux.disc_title_language, remux.disc_title_source)
            title = metadata.preferred()
        elif main:
            title = self._resolve_disc_title(bluray_folder, main[0])
        if main and is_bonus_disc(title.text, bluray_folder, navigation, main[0]):
            return []
        return main

    @staticmethod
    def playlist_candidates(bluray_folder: str, checked: bool, navigation: Navigation,
                            chapters: dict[str, Chapter] | None, check_canceled: Callable[[], None] | None):
        mpls_folder = os.path.join(bluray_folder, 'BDMV', 'PLAYLIST')
        stream_folder = os.path.join(bluray_folder, 'BDMV', 'STREAM')
        candidates = []
        playlist_paths = chapters if chapters is not None else (
            os.path.join(mpls_folder, name)
            for name in disc_files.playlist_names(mpls_folder)
        )
        stream_sizes: dict[str, int | None] = {}
        menus = {navigation.menu, *(name for name, label in navigation.menu_labels if label == "Interactive menu")}
        for mpls_file_path in playlist_paths:
            if check_canceled is not None:
                check_canceled()
            if os.path.splitext(os.path.basename(mpls_file_path))[0] in menus:
                continue
            chapter = chapters[mpls_file_path] if chapters is not None else Chapter(mpls_file_path)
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

    @staticmethod
    def _disc_paths_for_output_title(bdmv_root: str, selected_mpls_no_ext: str) -> tuple[str, str, str]:
        """
        Resolve ``(mpls_path, meta_dl_dir, stream_dir)`` for title lookup.

        ``selected_mpls_no_ext`` may be a stem (``00800``), ``BDMV/PLAYLIST/00800``, or a full path.
        """
        root = os.path.normpath(str(bdmv_root or '')).rstrip(os.sep)
        raw = str(selected_mpls_no_ext or '').strip().replace('\\', '/')
        stem = os.path.basename(raw)
        if stem.lower().endswith('.mpls'):
            stem = stem[:-5]
        candidates: list[str] = []
        if raw.lower().endswith('.mpls'):
            candidates.append(raw)
        if raw:
            if os.path.isabs(raw):
                candidates.append(raw)
            else:
                if root:
                    candidates.append(os.path.join(root, raw))
                candidates.append(raw)
            if not raw.lower().endswith('.mpls'):
                if root:
                    candidates.append(os.path.join(root, raw + '.mpls'))
                candidates.append(raw + '.mpls')
        if root:
            candidates.append(os.path.join(root, 'BDMV', 'PLAYLIST', f'{stem}.mpls'))
            candidates.append(os.path.join(root, f'{stem}.mpls'))
        candidates.append(f'{stem}.mpls')
        mpls_path = ''
        for cand in candidates:
            try:
                cp = os.path.normpath(cand)
            except Exception:
                continue
            if disc_files.control_exists(cp):
                mpls_path = cp
                break
        if not mpls_path:
            mpls_path = os.path.normpath(
                os.path.join(root, 'BDMV', 'PLAYLIST', f'{stem}.mpls') if root else f'{stem}.mpls')
        playlist_dir = os.path.normpath(os.path.join(os.path.dirname(mpls_path), '..'))
        if (disc_files.isdir(os.path.join(playlist_dir, 'PLAYLIST'))
                or disc_files.isdir(os.path.join(playlist_dir, 'BACKUP', 'PLAYLIST'))):
            bdmv_dir = playlist_dir
        elif root and disc_files.isdir(os.path.join(root, 'BDMV')):
            bdmv_dir = os.path.normpath(os.path.join(root, 'BDMV'))
        else:
            bdmv_dir = playlist_dir
        meta_folder = os.path.join(bdmv_dir, 'META', 'DL')
        stream_dir = os.path.join(bdmv_dir, 'STREAM')
        return mpls_path, meta_folder, stream_dir

    @staticmethod
    def _read_disc_title(bdmv_root: str, selected_mpls_no_ext: str) -> Title:
        mpls_path, meta_folder, _stream_dir = LifecycleConfigurationMixin._disc_paths_for_output_title(
            bdmv_root, selected_mpls_no_ext)
        try:
            tracks = MPLS(mpls_path, strict=False).get_tracks_info()
            language = next((row.get('language') or '' for row in tracks if row.get('codec_type') == 'audio'), '')
        except (OSError, ValueError, KeyError, IndexError, struct.error, AssertionError):
            language = ''
        root = Path(meta_folder).parents[2]
        return read_metadata(root, language, artwork=False).preferred()

    def _resolve_disc_title(self, folder: str, playlist: str) -> Title:
        root = os.path.normpath(folder)
        if not hasattr(self, '_disc_titles'):
            self._disc_titles = {}
        if root not in self._disc_titles:
            self._disc_titles[root] = self._read_disc_title(root, playlist)
        return self._disc_titles[root]

    @staticmethod
    def _configuration_drop_invalid_episode_rows(
            configuration: dict[int, dict[str, int | str]],
    ) -> dict[int, dict[str, int | str]]:
        """Remove episodes whose chapter bounds are invalid (start >= end)."""
        if not configuration:
            return configuration
        kept: list[dict[str, int | str]] = []
        for k in sorted(configuration.keys(), key=lambda x: int(x)):
            row = configuration[k]
            if not isinstance(row, dict):
                continue
            try:
                s = int(row.get('start_at_chapter') or row.get('chapter_index') or 0)
                e = int(row.get('end_at_chapter') or 0)
            except Exception:
                kept.append(dict(row))
                continue
            if e <= 0:
                kept.append(dict(row))
                continue
            if s >= e:
                continue
            kept.append(dict(row))
        return {i: dict(v) for i, v in enumerate(kept)}
