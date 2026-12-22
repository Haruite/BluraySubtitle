from contextvars import copy_context
import os
import threading
import traceback

from PyQt6.QtCore import QObject, pyqtSignal

from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.tool_paths import tool_path
from src.bdmv import M2TS
from src.bdmv.extra_content import ExtraContent, extra_content
from src.bdmv.menu_ocr import MenuOCR
from src.exports.utils import print_tb_string_terminal, run_command
from src.runtime import TaskCancelled
from src.runtime.services import BluraySubtitle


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

    def __init__(self, rows: list[dict[str, object]], cancel_event: threading.Event):
        super().__init__()
        self._context = copy_context()
        self._rows = rows
        self._cancel_event = cancel_event

    def _check_canceled(self) -> None:
        if self._cancel_event.is_set():
            raise TaskCancelled()

    def _read_audio_profiles(self, path: str) -> dict[int, str]:
        return {
            pid: str(row.get('profile') or '')
            for row in BluraySubtitle._read_media_streams(path, cancel_event=self._cancel_event, timeout=15)
            if (pid := BluraySubtitle._stream_service_id(row)) is not None
        }

    def run(self):
        self._context.run(self._scan)

    def _scan(self):
        with MenuOCR(self._check_canceled) as ocr:
            self._run(ocr)

    def _run(self, ocr):
        """Scan rows in visible order and emit exactly one result for each row."""
        try:
            # These caches belong to one table snapshot. They must not survive a
            # refresh because source files and visible selection policy can change.
            streams_cache: dict[str, list[dict[str, object]]] = {}
            still_image_cache: dict[str, bool] = {}
            content_cache = {}
            black_stills = set()
            # Only retain the current row's decoded frame. A script gallery
            # can contain hundreds of different source files.
            sample = None
            audio_only_cache: dict[str, bool] = {}

            def _streams(path: str) -> list[dict[str, object]]:
                key = os.path.normpath(path or '')
                if key in streams_cache:
                    return streams_cache[key]
                try:
                    if str(key).lower().endswith('.m2ts'):
                        v = BluraySubtitle._m2ts_track_streams(key, with_languages=True)
                    elif str(key).lower().endswith('.mpls'):
                        v = BluraySubtitle._mpls_track_streams(key)
                    else:
                        v = BluraySubtitle._read_media_streams(key)
                except Exception:
                    v = []
                streams_cache[key] = v or []
                return streams_cache[key]

            def _available_tracks(streams: list[dict[str, object]]) -> dict[str, list[str]]:
                streams = [s for s in streams if s.get('_mpls_append_compatible') is not False]
                return {
                    'video': [
                        str(stream.get('index', '')).strip()
                        for stream in streams
                        if str(stream.get('codec_type') or '') == 'video'
                        and str(stream.get('index', '')).strip()
                    ],
                    'audio': [
                        str(stream.get('index', '')).strip()
                        for stream in streams
                        if str(stream.get('codec_type') or '') == 'audio'
                        and str(stream.get('index', '')).strip()
                    ],
                    'subtitle': [
                        str(stream.get('index', '')).strip()
                        for stream in streams
                        if str(stream.get('codec_type') or '') in ('subtitle', 'subtitles')
                        and str(stream.get('index', '')).strip()
                    ],
                }

            def _is_audio_only(path: str) -> bool:
                key = os.path.normpath(path or '')
                if key in audio_only_cache:
                    return audio_only_cache[key]
                try:
                    b = bool(BluraySubtitle._is_audio_only_media(key))
                except Exception:
                    b = False
                audio_only_cache[key] = b
                return b

            def _is_still_image(path: str) -> bool:
                nonlocal sample
                key = os.path.normpath(path or '')
                if key in still_image_cache:
                    return still_image_cache[key]
                try:
                    video_track = next(
                        (stream for stream in _streams(key) if stream.get('codec_type') == 'video'),
                        None,
                    )
                    if video_track is None:
                        still_image_cache[key] = False
                        return False
                    frame_count = M2TS(key).count_video_frames_up_to(
                        13,
                        video_pid=int(video_track['pid']),
                        codec_name=str(video_track.get('codec_name') or ''),
                        check_canceled=self._check_canceled,
                    )
                    if frame_count < 1 or frame_count > 12:
                        still_image_cache[key] = False
                        return False

                    # Only a source with at most 12 compressed access units reaches
                    # the decoder. Compare at full resolution before scaling.
                    # A second distinct frame rules out lossless still export,
                    # but its first card can still contain a legal notice.
                    with media_input(key) as media_url:
                        result = run_command([
                            tool_path("FFMPEG_PATH"), '-v', 'error', '-nostdin', '-threads', '2', '-i', media_url,
                            '-map', '0:v:0', '-an', '-sn', '-dn',
                            '-vf', 'trim=end_frame=12,mpdecimate=hi=0:lo=0:frac=1,scale=768:432',
                            '-frames:v', '2', '-fps_mode', 'passthrough', '-pix_fmt', 'rgb24',
                            '-threads', '1', '-f', 'rawvideo', '-',
                        ], capture_output=True, timeout=15, cancel_event=self._cancel_event)
                    size = 768 * 432 * 3
                    is_still = result.returncode == 0 and len(result.stdout) == size
                    if result.returncode == 0 and len(result.stdout) in (size, size * 2):
                        sample = result.stdout[:size]
                        if is_still and not sample.translate(None, bytes(range(13))):
                            black_stills.add(key)
                except TaskCancelled:
                    raise
                except Exception:
                    is_still = False
                still_image_cache[key] = is_still
                return is_still

            for r in self._rows:
                self._check_canceled()
                row = int(r.get('row') or 0)
                m2ts_paths: list[str] = list(r.get('m2ts_paths') or [])
                mpls_path = str(r.get('mpls_path') or '').strip()
                if 'mpls_tracks' in r:
                    streams_cache[mpls_path] = r['mpls_tracks']
                sp_key = str(r.get('sp_key') or '').strip()
                force_disabled = bool(r.get('force_disabled') or False)
                special = ''
                content = ExtraContent()
                tracks_payload: dict[str, list[str]] = {}
                available_tracks: dict[str, list[str]] = {}
                m2ts_type = ''
                video_only = False
                allow_tracks_when_disabled = False
                standalone_tracks = None

                unavailable_reason = ''
                if not force_disabled:
                    if mpls_path:
                        if not disc_files.isfile(mpls_path):
                            unavailable_reason = 'The playlist file is missing.'
                        elif missing := tuple(os.path.basename(p) for p in m2ts_paths if not disc_files.isfile(p)):
                            unavailable_reason = 'Missing source clips'
                            content = ExtraContent(unavailable_reason, True, missing=missing)
                        elif not _streams(mpls_path):
                            unavailable_reason = 'The playlist has no readable tracks.'
                    elif not m2ts_paths or not disc_files.isfile(m2ts_paths[0]):
                        unavailable_reason = 'No source M2TS file was found.'
                    elif not _streams(m2ts_paths[0]):
                        unavailable_reason = 'The M2TS file has no readable tracks.'
                disabled = force_disabled or bool(unavailable_reason)
                selection_default = (False, unavailable_reason) if unavailable_reason else None

                if not disabled:
                    try:
                        streams_first = _streams(m2ts_paths[0]) if m2ts_paths else []
                        try:
                            classified_type = str(M2TS.classify_tracks_type(streams_first) or '').strip()
                            video_only = bool(
                                classified_type == 'video'
                                and not any(
                                    str(stream.get('codec_type') or '') in ('audio', 'subtitle', 'subtitles')
                                    for stream in streams_first
                                )
                            )
                        except Exception:
                            classified_type = ''
                            video_only = False
                        if not mpls_path:
                            m2ts_type = classified_type
                            if m2ts_type == 'igs_menu':
                                selection_default = (False, 'IGS menu. Select this row to extract the menu images.')
                            elif m2ts_type in ('private_or_other', 'mixed_non_video'):
                                disabled = True
                                reason = (
                                    'The M2TS file contains only private or other tracks.'
                                    if m2ts_type == 'private_or_other'
                                    else 'The M2TS file has an unsupported mix of non-video tracks.'
                                )
                                selection_default = (False, reason)
                                allow_tracks_when_disabled = True
                        if mpls_path and disc_files.isfile(mpls_path):
                            try:
                                streams = _streams(mpls_path)
                            except Exception:
                                streams = []
                            pid_to_lang = {
                                int(stream['pid']): str(
                                    stream.get('language') or stream.get('lang') or 'und'
                                )
                                for stream in streams
                                if stream.get('pid') is not None
                            }
                            try:
                                available_tracks = _available_tracks(streams)
                                a, s = BluraySubtitle._default_track_selection_from_streams(streams, pid_to_lang)
                                tracks_payload = {
                                    'video': list(available_tracks.get('video') or []),
                                    'audio': a,
                                    'subtitle': s,
                                }
                            except Exception:
                                tracks_payload = {}
                        elif m2ts_paths:
                            try:
                                streams = _streams(m2ts_paths[0])
                            except Exception:
                                streams = []
                            available_tracks = _available_tracks(streams)
                            a, s = BluraySubtitle._default_track_selection_from_streams(streams)
                            tracks_payload = {
                                'video': list(available_tracks.get('video') or []),
                                'audio': a,
                                'subtitle': s,
                            }
                            if not disabled and classified_type in ('audio_only', 'subtitle_only'):
                                profiles = self._read_audio_profiles(m2ts_paths[0]) if classified_type == 'audio_only' else {}
                                standalone_tracks = [
                                    dict(stream, profile=profiles.get(BluraySubtitle._stream_service_id(stream), ''))
                                    for stream in streams
                                ]
                        sample = None
                        uniq_m2ts_paths = list(dict.fromkeys(p for p in m2ts_paths if p))
                        # The size cap applies only to a lone clip. Multi-clip menu stills
                        # can be stored in larger files.
                        if (
                            selection_default is None
                            and uniq_m2ts_paths
                            and (len(uniq_m2ts_paths) > 1 or disc_files.getsize(uniq_m2ts_paths[0]) <= 10 * 1024 * 1024)
                            and all(not _is_audio_only(p) and _is_still_image(p) for p in uniq_m2ts_paths)
                        ):
                            if len(uniq_m2ts_paths) == 1:
                                special = 'single_frame'
                                selection_default = (True, 'The scan detected a single still image.')
                            else:
                                special = 'multi_frame'
                                selection_default = (True, 'The scan detected a sequence of still images.')
                        seconds = float(r.get('duration') or 0)
                        if (special == 'multi_frame' and all(p in black_stills for p in uniq_m2ts_paths)
                                and all(not any(s.get('codec_type') == 'audio' for s in _streams(p))
                                        for p in uniq_m2ts_paths)):
                            content = ExtraContent('Black screen', True)
                            selection_default = (False, content.label)
                        elif r.get('duplicate'):
                            selection_default = (False, 'An identical playlist is already listed.')
                        elif (not r.get('protected') and classified_type == 'video'
                              and (sample or special == 'single_frame' or r.get('startup') or 30 <= seconds <= 75)):
                            content = extra_content(
                                uniq_m2ts_paths, seconds, _streams, ocr, still=special == 'single_frame',
                                startup=r.get('startup'), durations=r.get('durations'),
                                cancel=self._cancel_event, cache=content_cache,
                                sample=sample if len(uniq_m2ts_paths) == 1 else None,
                            )
                            if content.omit:
                                selection_default = (False, content.label)
                    except TaskCancelled:
                        raise
                    except Exception:
                        pass

                self.result.emit(row, bool(disabled), str(special or ''), {
                    'selection_default': selection_default,
                    'content': content,
                    'sp_key': sp_key,
                    'tracks': tracks_payload,
                    'available_tracks': available_tracks,
                    'mpls_path': mpls_path,
                    'm2ts_type': m2ts_type,
                    'video_only': bool(video_only),
                    'allow_tracks_when_disabled': bool(allow_tracks_when_disabled),
                    'standalone_tracks': standalone_tracks,
                })

            self._check_canceled()
            self.finished.emit()
        except TaskCancelled:
            self.canceled.emit()
        except Exception:
            tb = traceback.format_exc()
            print_tb_string_terminal(tb)
            self.failed.emit(tb)
