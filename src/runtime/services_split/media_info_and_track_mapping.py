"""Auto-generated split target: media_info_and_track_mapping."""

import json
import os
import queue
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Mapping
from typing import Callable, Optional

import pycountry

from src.bdmv import M2TS, MPLS, Chapter, pid_to_lang_from_m2ts_path
from src.bdmv.mpls import tracks_for_windows
from src.bdmv.m2ts import M2TSTiming, unsupported_disc_stream
from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.i18n import translate_text
from src.core.tool_paths import tool_path
from src.core.media_language import normalize_track_language
from src.exports.utils import get_time_str, parse_time_to_seconds, run_command
from .service_base import BluraySubtitleServiceBase
from .. import TaskCancelled

# SP/detail views repeatedly query the same STREAM files and MPLS playlists. M2TS owns the parsed-value
# caches; this process cache only keeps one parser per unchanged file so all callers share those results.
_M2TS_PARSER_CACHE: dict[str, tuple[tuple[int, int], M2TS]] = {}
_M2TS_PARSER_CACHE_LOCK = threading.RLock()
_MPLS_PLAY_ROWS_CACHE: dict[str, tuple[tuple[int, int], Chapter]] = {}
_MKVMERGE_IDENTIFY_CACHE: dict[
    tuple[str, str], tuple[tuple[int, int], dict[str, object]]
] = {}
_MKVMERGE_IDENTIFY_CACHE_LOCK = threading.RLock()


def mpls_playlist_caches_clear() -> None:
    """Clear MPLS-derived UI caches after playlist interpretation settings change."""
    _MPLS_PLAY_ROWS_CACHE.clear()


def _normalized_media_path(path: str) -> str:
    # Windows shares can be case-sensitive; preserve the spelling used for I/O.
    return os.path.normpath(os.path.abspath(path))


def _cached_m2ts_parser(m2ts_path: str) -> Optional[M2TS]:
    path = _normalized_media_path(m2ts_path)
    try:
        signature = disc_files.signature(path)
    except OSError:
        return None
    with _M2TS_PARSER_CACHE_LOCK:
        cached = _M2TS_PARSER_CACHE.get(path)
        if cached and cached[0] == signature:
            return cached[1]
        parser = M2TS(path)
        _M2TS_PARSER_CACHE[path] = (signature, parser)
        return parser


def _read_m2ts_timing(
        m2ts_path: str, *, check_canceled: Callable[[], None] | None = None,
) -> M2TSTiming | None:
    if not m2ts_path or not disc_files.isfile(m2ts_path):
        return None
    parser = _cached_m2ts_parser(m2ts_path)
    if parser is None:
        return None, None
    try:
        return parser.get_first_pts(m2ts=True, check_canceled=check_canceled), int(
            parser.get_duration(check_canceled=check_canceled),
        )
    except (OSError, TypeError, ValueError, IndexError, struct.error):
        return None, None


def _m2ts_clip_window(timing: M2TSTiming | None, in_time: int, out_time: int) -> tuple[bool, float, float]:
    clip_sec = max(0.0, (out_time - in_time) / 45000.0)
    pts, dur90 = timing if timing is not None else (None, None)
    if pts is None:
        return False, 0.0, clip_sec
    start_sec = (in_time * 2 - pts) / 90000.0
    end_sec = start_sec + clip_sec
    file_dur_sec = (dur90 / 90000.0) if (dur90 is not None and dur90 > 0) else clip_sec
    if abs(start_sec) < 1e-3 and abs(end_sec - file_dur_sec) < 1e-3:
        return False, 0.0, file_dur_sec
    start = max(0.0, start_sec)
    end = max(0.0, end_sec)
    if end <= start + 1e-3:
        # Avoid a zero-length split when the raw interval is out of range.
        return False, 0.0, file_dur_sec
    return True, start, end


def _cached_chapter(mpls_path: str) -> Chapter | None:
    """Cache playlist rows for detail views only while the MPLS file is unchanged."""
    key = _normalized_media_path(mpls_path)
    try:
        if not disc_files.isfile(key):
            return Chapter(key)
        signature = disc_files.signature(key)
        cached = _MPLS_PLAY_ROWS_CACHE.get(key)
        if cached and cached[0] == signature:
            return cached[1]
        chapter = Chapter(key)
        if chapter.backup:
            return chapter
    except (OSError, ValueError, TypeError, KeyError, IndexError, struct.error, AssertionError):
        _MPLS_PLAY_ROWS_CACHE.pop(key, None)
        return None
    _MPLS_PLAY_ROWS_CACHE[key] = (signature, chapter)
    return chapter


def _svc_cls():
    from ..services.bluray_subtitle_entry import BluraySubtitle
    return BluraySubtitle


class MediaInfoTrackMappingMixin(BluraySubtitleServiceBase):

    @staticmethod
    def _detect_sp_looping_mpls(mpls_path: str) -> int:
        return Chapter(mpls_path).loop_clip_count()

    @staticmethod
    def mkvinfo_dolby_vision_track_id(mkv_path: str) -> Optional[int]:
        """
        Return mkvmerge/mkvextract video track id when *mkvinfo* reports Dolby Vision (dvvC block addition).

        Uses ``mkvinfo --ui-language en``; matches tracks whose block-addition mapping includes
        ``Dolby Vision configuration``.
        """
        mkv_path = os.path.normpath(str(mkv_path or ''))
        if not mkv_path or not os.path.isfile(mkv_path):
            return None
        info_exe = tool_path("MKV_INFO_PATH")
        if not info_exe or not os.path.isfile(info_exe):
            return None
        ui_lang = 'en' if sys.platform == 'win32' else 'en_US'
        try:
            proc = run_command(
                [info_exe, mkv_path, '--ui-language', ui_lang],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='ignore',
            )
        except Exception:
            return None
        if proc.returncode != 0:
            return None
        text = proc.stdout or ''
        in_track = False
        is_video = False
        has_dovi = False
        track_id: Optional[int] = None
        first_dovi_tid: Optional[int] = None

        def _flush_track() -> None:
            nonlocal in_track, is_video, has_dovi, track_id, first_dovi_tid
            if in_track and is_video and has_dovi and track_id is not None and first_dovi_tid is None:
                first_dovi_tid = int(track_id)
            in_track = False
            is_video = False
            has_dovi = False
            track_id = None

        for raw in text.splitlines():
            line = raw.strip()
            if line in ('|+ Track', '| + Track', '|  + Track'):
                _flush_track()
                in_track = True
                continue
            if not in_track:
                continue
            if (
                    line.startswith('|+ Track type: video')
                    or line.startswith('| + Track type: video')
                    or line.startswith('|  + Track type: video')
            ):
                is_video = True
                continue
            if 'track ID for mkvmerge & mkvextract:' in line:
                nums = re.findall(r'\d+', line.split(':', 1)[-1])
                if nums:
                    try:
                        track_id = int(nums[-1])
                    except Exception:
                        track_id = None
                continue
            low = line.lower()
            if 'dolby vision configuration' in low or 'dvvC'.lower() in low or '(dvvc)' in low:
                has_dovi = True
        _flush_track()
        return first_dovi_tid

    @staticmethod
    def _norm_lang_for_track_selection(raw: object) -> str:
        """Normalize ISO/BCP47/MKV language tags for default eng/zho track picking."""
        return normalize_track_language(raw)

    @staticmethod
    def _pid_lang_from_media_streams(streams: list[dict[str, object]]) -> dict[int, str]:
        """Build index/PID → language map from ffprobe/M2TS stream dicts (encode/remux defaults)."""
        out: dict[int, str] = {}
        for s in streams or []:
            if not isinstance(s, dict):
                continue
            lang = 'und'
            try:
                direct = s.get('lang') or s.get('language') or s.get('language_from_pmt_descriptor')
                if direct:
                    lang = str(direct)
                else:
                    tags = s.get('tags') or {}
                    if isinstance(tags, dict):
                        tag_lang = tags.get('lang') or tags.get('language')
                        if tag_lang:
                            lang = str(tag_lang)
            except Exception:
                lang = 'und'
            try:
                if len(lang) == 2:
                    language = pycountry.languages.get(alpha_2=lang.lower())
                    if language:
                        lang = getattr(language, 'bibliographic', getattr(language, 'alpha_3', None)) or lang
            except Exception:
                pass
            lang = _svc_cls()._norm_lang_for_track_selection(lang)
            try:
                idx = int(str(s.get('index') or '').strip())
                out[idx] = lang
            except Exception:
                pass
            try:
                sid = str(s.get('id') or '').strip()
                if sid:
                    if sid.lower().startswith('0x'):
                        out[int(sid, 16)] = lang
                    elif any(c in 'abcdefABCDEF' for c in sid):
                        out[int(sid, 16)] = lang
                    else:
                        out[int(sid, 10)] = lang
            except Exception:
                pass
            try:
                pid = int(str(s.get('pid') or '').strip())
                out[pid] = lang
            except Exception:
                pass
        return out

    @staticmethod
    def _default_track_selection_from_streams(
            streams: list[dict[str, object]],
            pid_to_lang: Optional[dict[int, str]] = None
    ) -> tuple[list[str], list[str]]:
        # Track zero must remain selectable for audio-only and subtitle-only sources.
        streams = [
            {**stream, 'index': '' if stream.get('index') is None else str(stream['index'])}
            for stream in (streams or []) if stream.get('_mpls_append_compatible') is not False
        ]
        pid_lang = pid_to_lang or {}

        def _parse_pid(raw_id: object) -> Optional[int]:
            s = str(raw_id or '').strip()
            if not s:
                return None
            try:
                if s.lower().startswith('0x'):
                    return int(s, 16)
                if any(c in 'abcdefABCDEF' for c in s):
                    return int(s, 16)
                return int(s, 10)
            except Exception:
                try:
                    return int(s, 16)
                except Exception:
                    return None

        def _get_lang(stream_info: dict[str, object]) -> str:
            if stream_info.get('_mpls_pid_row') and stream_info.get('language'):
                return _svc_cls()._norm_lang_for_track_selection(stream_info['language'])
            pid = _parse_pid(stream_info.get('pid'))
            if pid is None:
                pid = _parse_pid(stream_info.get('id'))
            if pid is not None and pid in pid_lang:
                return _svc_cls()._norm_lang_for_track_selection(pid_lang.get(pid, 'und'))
            try:
                idx = int(str(stream_info.get('index') or '').strip())
                if idx in pid_lang:
                    return _svc_cls()._norm_lang_for_track_selection(pid_lang.get(idx, 'und'))
            except Exception:
                pass
            for key in ('language', 'lang'):
                if stream_info.get(key):
                    return _svc_cls()._norm_lang_for_track_selection(stream_info.get(key))
            tags = stream_info.get('tags')
            if isinstance(tags, dict):
                for key in ('language', 'lang'):
                    if tags.get(key):
                        return _svc_cls()._norm_lang_for_track_selection(tags.get(key))
            return 'und'

        audio_type_weight = {'': -1, 'aac': 1, 'ac3': 2, 'eac3': 3, 'lpcm': 4, 'dts': 5, 'dts_hd_ma': 6, 'truehd': 7}
        selected_eng_audio_track = ['', '']
        selected_zho_audio_track = ['', '']
        copy_sub_track: list[str] = []
        for stream_info in streams:
            if stream_info.get('_mpls_append_compatible') is False:
                continue
            codec_type = str(stream_info.get('codec_type') or '')
            if codec_type == 'audio':
                codec_name = str(stream_info.get('codec_name') or '')
                if codec_name == 'dts' and str(stream_info.get('profile') or '') == 'DTS-HD MA':
                    codec_name = 'dts_hd_ma'
                lang = _get_lang(stream_info)
                idx = str(stream_info.get('index') or '')
                if lang == 'eng':
                    if not selected_eng_audio_track[1] or audio_type_weight.get(codec_name, -1) > audio_type_weight.get(
                            selected_eng_audio_track[1], -1):
                        selected_eng_audio_track = [idx, codec_name]
                elif lang == 'zho':
                    if not selected_zho_audio_track[1] or audio_type_weight.get(codec_name, -1) > audio_type_weight.get(
                            selected_zho_audio_track[1], -1):
                        selected_zho_audio_track = [idx, codec_name]
            elif codec_type in ('subtitle', 'subtitles'):
                lang = _get_lang(stream_info)
                if lang in ['eng', 'zho']:
                    copy_sub_track.append(str(stream_info.get('index') or ''))
        if not copy_sub_track:
            for stream_info in streams:
                if stream_info.get('_mpls_append_compatible') is False:
                    continue
                if str(stream_info.get('codec_type') or '') in ('subtitle', 'subtitles'):
                    copy_sub_track.append(str(stream_info.get('index') or ''))
                    break
        if not selected_zho_audio_track[0] and not selected_eng_audio_track[0]:
            copy_audio_track: list[str] = []
            for stream_info in streams:
                if stream_info.get('_mpls_append_compatible') is False:
                    continue
                if str(stream_info.get('codec_type') or '') == 'audio':
                    copy_audio_track.append(str(stream_info.get('index') or ''))
                    break
            for stream_info in streams:
                if stream_info.get('_mpls_append_compatible') is False:
                    continue
                if str(stream_info.get('codec_type') or '') == 'audio':
                    lang = _get_lang(stream_info)
                    idx = str(stream_info.get('index') or '')
                    if lang == 'jpn' and idx not in copy_audio_track:
                        copy_audio_track.append(idx)
        else:
            if selected_eng_audio_track[0] and selected_zho_audio_track[0]:
                copy_audio_track = [selected_eng_audio_track[0], selected_zho_audio_track[0]]
            elif not selected_eng_audio_track[0]:
                copy_audio_track = [selected_zho_audio_track[0]]
            else:
                copy_audio_track = [selected_eng_audio_track[0]]
            first_audio_index = 1
            for stream_info in streams:
                if stream_info.get('_mpls_append_compatible') is False:
                    continue
                if str(stream_info.get('codec_type') or '') == 'audio':
                    first_audio_index = stream_info.get('index') or 1
                    break
            if str(first_audio_index) not in (selected_zho_audio_track[0], selected_eng_audio_track[0]):
                copy_audio_track.append(str(first_audio_index))
        return [x for x in copy_audio_track if x != ''], [x for x in copy_sub_track if x != '']

    @staticmethod
    def _read_media_streams(
            media_path: str, *, cancel_event: threading.Event | None = None, timeout: float | None = None,
    ) -> list[dict[str, object]]:
        if not media_path or not disc_files.isfile(media_path):
            return []
        exe = tool_path("FFPROBE_PATH")
        try:
            with media_input(media_path) as media_url:
                p = run_command(
                    [exe, "-v", "error", "-show_streams", "-of", "json", media_url],
                    capture_output=True,
                    text=True,
                    cancel_event=cancel_event,
                    timeout=timeout,
                )
        except TaskCancelled:
            raise
        except Exception:
            return []
        if p.returncode != 0:
            return []
        try:
            data = json.loads(p.stdout or "{}")
            streams = data.get('streams') or []
            return streams if isinstance(streams, list) else []
        except Exception:
            return []

    @staticmethod
    def _stream_service_id(stream: dict) -> Optional[int]:
        """MPEG-TS elementary-stream PID from normalized ``pid`` or ffprobe ``id`` metadata."""
        if not isinstance(stream, dict):
            return None
        raw = stream.get('pid')
        if raw is None:
            raw = stream.get('id')
        if raw is None:
            return None
        try:
            if isinstance(raw, int):
                return int(raw) & 0xFFFF
            s = str(raw).strip()
            if s.lower().startswith('0x'):
                return int(s, 16)
            return int(s, 0)
        except Exception:
            return None

    @staticmethod
    def _m2ts_track_streams(m2ts_path: str, *, with_languages: bool = False) -> list[dict[str, object]]:
        parser = _cached_m2ts_parser(m2ts_path)
        if parser is None:
            return []
        try:
            tracks = parser.get_tracks_info()
        except (OSError, TypeError, ValueError):
            return []
        streams: list[dict[str, object]] = []
        languages = pid_to_lang_from_m2ts_path(m2ts_path) if with_languages else {}
        for index, track in enumerate(tracks):
            row = dict(track)
            try:
                pid = int(row['pid'])
            except (KeyError, TypeError, ValueError):
                pid = None
            if with_languages:
                language = languages.get(pid)
                if not language or language == 'und':
                    language = row.get('language_from_pmt_descriptor') or 'und'
                row['language'] = language
            row['codec_type'] = str(row.get('codec_type') or '')
            row['index'] = index
            if 'dv_base_pid' in row:
                row['enhancement_for'] = next(str(n) for n, t in enumerate(tracks) if t['pid'] == row['dv_base_pid'])
            reason = unsupported_disc_stream(str(row.get('codec_name') or ''))
            if reason:
                row.update(_mpls_append_compatible=False, _mpls_unsupported_reason=reason)
            row['id'] = f'0x{pid:04x}' if pid is not None else ''
            streams.append(row)
        return streams

    @staticmethod
    def _m2ts_duration_90k(m2ts_path: str) -> int:
        parser = _cached_m2ts_parser(m2ts_path)
        if parser is None:
            return 0
        try:
            return int(parser.get_duration())
        except (OSError, TypeError, ValueError):
            return 0

    @staticmethod
    def _video_frame_count_static(
            media_path: str,
            progress_callback: Optional[
                Callable[[int, float, Optional[float], Optional[float]], None]
            ] = None,
            cancel_event: Optional[threading.Event] = None,
            max_frames: Optional[int] = None,
    ) -> int:
        if not media_path or not os.path.exists(media_path):
            return -1
        exe = tool_path("FFPROBE_PATH")
        if progress_callback is None and cancel_event is None and max_frames is None:
            cmd = [exe, "-v", "error", "-count_frames", "-select_streams", "v:0",
                   "-show_entries", "stream=nb_read_frames,nb_frames", "-of", "json", media_path]
            try:
                p = run_command(cmd, capture_output=True, text=True, encoding='utf-8', errors='ignore')
            except Exception:
                return -1
            if p.returncode != 0:
                return -1
            try:
                data = json.loads(p.stdout or "{}")
            except Exception:
                return -1
            streams = data.get('streams') or []
            if not streams:
                return -2
            s0 = streams[0] if isinstance(streams[0], dict) else {}
            for k in ('nb_read_frames', 'nb_frames'):
                try:
                    v = int(str(s0.get(k) or '').strip())
                    if v >= 0:
                        return v
                except Exception:
                    pass
            return -1

        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelled()
        duration_seconds: Optional[float] = None
        duration_cmd = [
            exe,
            '-v',
            'error',
            '-select_streams',
            'v:0',
            '-show_entries',
            'stream=duration:stream_tags=DURATION',
            '-of',
            'json',
            media_path,
        ]
        try:
            duration_result = run_command(
                duration_cmd,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='ignore',
                timeout=30,
            )
        except Exception:
            duration_result = None
        if duration_result is not None and duration_result.returncode == 0:
            try:
                duration_document = json.loads(duration_result.stdout or '{}')
                duration_streams = duration_document.get('streams') or []
                duration_stream = (
                    duration_streams[0]
                    if duration_streams and isinstance(duration_streams[0], dict)
                    else {}
                )
                duration_values = (
                    duration_stream.get('duration'),
                    (duration_stream.get('tags') or {}).get('DURATION'),
                )
                for duration_value in duration_values:
                    parsed_duration = parse_time_to_seconds(
                        duration_value,
                        default=None,
                    )
                    if parsed_duration is not None and parsed_duration > 0:
                        duration_seconds = parsed_duration
                        break
            except (AttributeError, TypeError, ValueError):
                pass

        cmd = [exe, "-v", "error", "-select_streams", "v:0",
               "-show_frames", "-show_entries", "frame=best_effort_timestamp_time",
               "-of", "csv=p=0", media_path]
        output_queue: queue.Queue[Optional[str]] = queue.Queue(maxsize=64)
        reader_stop_event = threading.Event()
        emit_progress = progress_callback or (
            lambda _frames, _fps, _fraction, _remaining: None
        )
        with tempfile.TemporaryFile() as stderr_file:
            process = run_command(
                cmd,
                wait=False,
                stdout=subprocess.PIPE,
                stderr=stderr_file,
                text=True,
                encoding='utf-8',
                errors='ignore',
                bufsize=1,
            )
            if process.stdout is None:
                process.terminate()
                process.wait()
                return -1

            def read_output() -> None:
                try:
                    for output_line in process.stdout:
                        while not reader_stop_event.is_set():
                            try:
                                output_queue.put(output_line, timeout=0.2)
                                break
                            except queue.Full:
                                continue
                        if reader_stop_event.is_set():
                            break
                except (OSError, ValueError):
                    pass
                finally:
                    while not reader_stop_event.is_set():
                        try:
                            output_queue.put(None, timeout=0.2)
                            break
                        except queue.Full:
                            continue

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            frame_count = 0
            frame_limit = None if max_frames is None else max(int(max_frames), 0)
            reached_frame_limit = frame_limit == 0
            latest_media_seconds: Optional[float] = None
            first_media_seconds: Optional[float] = None
            started_at = time.monotonic()
            last_progress_at = started_at
            try:
                emit_progress(0, 0.0, None, None)
                while not reached_frame_limit:
                    if cancel_event is not None and cancel_event.is_set():
                        raise TaskCancelled()
                    try:
                        output_line = output_queue.get(timeout=0.2)
                    except queue.Empty:
                        if process.poll() is not None and not reader.is_alive():
                            break
                        continue
                    if output_line is None:
                        break
                    timestamp_text = output_line.strip().split(',', 1)[0]
                    if not timestamp_text:
                        continue
                    frame_count += 1
                    try:
                        latest_media_seconds = float(timestamp_text)
                    except ValueError:
                        latest_media_seconds = None
                    if first_media_seconds is None and latest_media_seconds is not None:
                        first_media_seconds = latest_media_seconds
                    current_time = time.monotonic()
                    if frame_limit is not None and frame_count >= frame_limit:
                        reached_frame_limit = True
                        break
                    # Terminal progress is emitted as complete lines, so keep long
                    # scans readable instead of appending one line every second.
                    if current_time - last_progress_at < 15.0:
                        continue
                    elapsed_seconds = max(current_time - started_at, 0.001)
                    frames_per_second = frame_count / elapsed_seconds
                    progress_fraction: Optional[float] = None
                    remaining_seconds: Optional[float] = None
                    if frame_limit is not None:
                        progress_fraction = min(frame_count / frame_limit, 1.0)
                        if frames_per_second > 0:
                            remaining_seconds = max(
                                frame_limit - frame_count,
                                0,
                            ) / frames_per_second
                    elif (
                            duration_seconds is not None
                            and latest_media_seconds is not None
                            and first_media_seconds is not None
                    ):
                        decoded_seconds = max(
                            latest_media_seconds - first_media_seconds,
                            0.0,
                        )
                        progress_fraction = min(
                            max(decoded_seconds / duration_seconds, 0.0),
                            1.0,
                        )
                        if decoded_seconds > 0:
                            media_seconds_per_second = decoded_seconds / elapsed_seconds
                            remaining_seconds = max(
                                duration_seconds - decoded_seconds,
                                0.0,
                            ) / media_seconds_per_second
                    emit_progress(
                        frame_count,
                        frames_per_second,
                        progress_fraction,
                        remaining_seconds,
                    )
                    last_progress_at = current_time
                if reached_frame_limit and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                return_code = process.wait()
            except BaseException:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                raise
            finally:
                reader_stop_event.set()
                process.stdout.close()
                reader.join(timeout=1.0)
            if return_code != 0 and not reached_frame_limit:
                return -1
        elapsed_seconds = max(time.monotonic() - started_at, 0.001)
        emit_progress(
            frame_count,
            frame_count / elapsed_seconds,
            1.0 if duration_seconds is not None or frame_limit is not None else None,
            0.0 if duration_seconds is not None or frame_limit is not None else None,
        )
        return frame_count

    @staticmethod
    def _is_audio_only_media(media_path: str) -> bool:
        if str(media_path or '').lower().endswith('.m2ts'):
            streams = _svc_cls()._m2ts_track_streams(media_path)
        else:
            streams = _svc_cls()._read_media_streams(media_path)
        if not streams:
            return False
        has_audio = False
        has_video = False
        for s in streams:
            c = str(s.get('codec_type') or '')
            if c == 'audio':
                has_audio = True
            elif c == 'video':
                has_video = True
        return has_audio and (not has_video)

    @staticmethod
    def _mkvmerge_identify_json(media_path: str) -> dict[str, object]:
        if not media_path or not os.path.exists(media_path):
            return {}
        normalized_path = _normalized_media_path(media_path)
        try:
            stat = os.stat(normalized_path)
            signature = (int(stat.st_size), int(stat.st_mtime_ns))
        except OSError:
            return {}
        exe = tool_path("MKV_MERGE_PATH")
        cache_key = (exe, normalized_path)
        with _MKVMERGE_IDENTIFY_CACHE_LOCK:
            cached = _MKVMERGE_IDENTIFY_CACHE.get(cache_key)
            if cached and cached[0] == signature:
                return cached[1]
        try:
            p = run_command(
                [exe, "--identify", "--identification-format", "json", media_path],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='ignore',
            )
        except Exception:
            return {}
        if p.returncode != 0:
            return {}
        try:
            data = json.loads(p.stdout or "{}")
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        with _MKVMERGE_IDENTIFY_CACHE_LOCK:
            _MKVMERGE_IDENTIFY_CACHE[cache_key] = (signature, data)
        return data

    @staticmethod
    def _mpls_track_streams(mpls_path: str, *, mpls: MPLS | None = None) -> list[dict[str, object]]:
        """Build Edit Tracks rows directly from the MPLS stream table."""
        try:
            if mpls is None:
                mpls = MPLS(mpls_path, strict=False)
            rows = mpls.get_tracks_info()
            counts = Counter(row['pid'] for row in rows)
            # Keep PiP out of the mandatory feature video selection. The separate
            # export reads the same STN slots directly, including any authored gaps.
            main_video = any(r['_mpls_bucket'] == 'PrimaryVideoStreamEntries' for r in rows)
            for row in rows:
                if main_video and row['_mpls_bucket'] == 'SecondaryVideoStreamEntries':
                    row.update(_mpls_append_compatible=False,
                               _mpls_unsupported_reason='Use Export PiP and SubPaths in Disc details.')
                if counts[row['pid']] > 1:
                    row['index'] = _svc_cls()._mpls_track_selection_key(
                        mpls_path, row['_mpls_bucket'], row['_mpls_slot_index'],
                    )
            return rows
        except (OSError, KeyError, IndexError, TypeError, ValueError, struct.error):
            return []

    @staticmethod
    def _mpls_track_selection_key(
            mpls_path: str,
            bucket: str,
            slot_index: int,
    ) -> str:
        """Return a provider-qualified GUI/request identity for one MPLS slot."""
        return 'mpls-slot::{name}::{bucket}::{slot}'.format(
            name=os.path.basename(os.path.normpath(mpls_path)),
            bucket=str(bucket),
            slot=int(slot_index),
        )

    @staticmethod
    def _mpls_track_mapping_signature(
            logical_slot: dict[str, object],
    ) -> tuple[tuple[str, int], ...]:
        """Return the physical M2TS/PID relations owned by one logical MPLS track."""
        source_path = os.path.abspath(os.path.normpath(str(
            logical_slot.get('_mpls_source_path') or ''
        )))
        stream_folder = os.path.normpath(os.path.join(
            os.path.dirname(source_path), '..', 'STREAM'
        ))
        signature: list[tuple[str, int]] = []
        seen: set[tuple[str, int]] = set()
        for raw_clip, raw_pid in logical_slot.get('_mpls_m2ts_pid_pairs') or ():
            clip_name = str(raw_clip or '').strip()
            if not clip_name:
                continue
            if not clip_name.lower().endswith('.m2ts'):
                clip_name += '.m2ts'
            try:
                pid = int(raw_pid)
            except (TypeError, ValueError):
                continue
            relation = (
                os.path.normcase(os.path.abspath(os.path.join(stream_folder, clip_name))),
                pid,
            )
            if relation in seen:
                continue
            signature.append(relation)
            seen.add(relation)
        return tuple(signature)

    @staticmethod
    def _selected_pid_slots_for_mpls(
            mpls_path: str,
            track_configuration: dict[str, object],
            *,
            alternate_mpls_paths: tuple[str, ...] = (),
            windows: tuple[tuple[int, int], ...] = (),
            optional_video: bool = False,
            playlist_tracks: tuple[dict[str, object], ...] | None = None,
    ) -> list[dict[str, object]]:
        """Normalize captured MPLS PID selections in ascending PID order."""
        selected_by_type: dict[str, list[str]] = {
            'video': [],
            'audio': [],
            'subtitles': [],
        }
        for config_name, track_type in (
                ('video', 'video'),
                ('audio', 'audio'),
                ('subtitle', 'subtitles')):
            for raw_pid in track_configuration.get(config_name) or []:
                try:
                    selected_by_type[track_type].append(str(raw_pid).strip())
                except (TypeError, ValueError, AttributeError):
                    continue

        mpls_rows: list[dict[str, object]] = []
        for source_path in (mpls_path, *alternate_mpls_paths):
            source_rows = (playlist_tracks if source_path == mpls_path and playlist_tracks is not None
                           else _svc_cls()._mpls_track_streams(source_path))
            if windows and any(s.get('_mpls_incompatible_fields') for s in source_rows):
                source_rows = tracks_for_windows(source_rows, Chapter(source_path).timeline, windows)
            for source_row in source_rows:
                row = dict(source_row)
                row['_mpls_source_path'] = os.path.normpath(source_path)
                row['_mpls_selection_key'] = _svc_cls()._mpls_track_selection_key(
                    source_path,
                    str(row.get('_mpls_bucket') or row.get('codec_type') or ''),
                    int(row.get('_mpls_slot_index') or 0),
                )
                mpls_rows.append(row)
        mpls_rows.sort(key=lambda row: int(row.get('pid') or 0))
        if not selected_by_type['video'] and not (optional_video and 'video' in track_configuration):
            selected_by_type['video'] = [
                str(row['_mpls_selection_key'])
                for row in mpls_rows
                if str(row.get('codec_type') or '') == 'video'
                and row['_mpls_source_path'] == os.path.normpath(mpls_path)
                and row.get('_mpls_append_compatible') is not False
            ]

        # Reject stale or disabled selections before coalescing shared physical streams.
        for name, values in selected_by_type.items():
            kind = 'subtitle' if name == 'subtitles' else name
            available = {
                value for row in mpls_rows
                if row.get('codec_type') in (kind, name) and row.get('_mpls_append_compatible') is not False
                for value in (row['_mpls_selection_key'], str(row.get('pid')))
            }
            missing = set(values) - available
            if missing:
                raise ValueError(translate_text(
                    'Selected tracks are unavailable in {path}. {tracks}'
                ).format(path=mpls_path, tracks=', '.join(sorted(missing))))

        slots: list[dict[str, object]] = []
        consumed: set[tuple[str, str, int]] = set()
        for row in mpls_rows:
            if row.get('_mpls_append_compatible') is False:
                continue
            track_type = str(row.get('codec_type') or '').strip().lower()
            if track_type == 'subtitle':
                track_type = 'subtitles'
            try:
                pid = int(row.get('pid'))
            except (TypeError, ValueError):
                continue
            source_path = os.path.normcase(os.path.abspath(str(
                row.get('_mpls_source_path') or mpls_path
            )))
            bucket = str(row.get('_mpls_bucket') or track_type)
            slot_index = int(row.get('_mpls_slot_index') or 0)
            key = (source_path, bucket, slot_index)
            selected_values = selected_by_type.get(track_type, [])
            selected = str(row.get('_mpls_selection_key') or '') in selected_values
            if not selected:
                selected = str(pid) in selected_values
            if selected and key not in consumed:
                selected_row = dict(row)
                selected_row.update({'type': track_type, 'pid': pid})
                slots.append(selected_row)
                consumed.add(key)
        return slots

    @staticmethod
    def _resolve_mpls_path_from_conf(conf: dict[str, int | str], bdmv_root: str = '') -> str:
        """Absolute ``.mpls`` path from configuration row (``folder`` + ``selected_mpls`` stem or rel path)."""
        folder = os.path.normpath(str(conf.get('folder') or bdmv_root or '')).rstrip(os.sep)
        raw = str(conf.get('selected_mpls') or '').strip()
        if not raw:
            return ''
        if disc_files.control_exists(raw):
            return os.path.normpath(raw)
        if not folder:
            return raw if raw.lower().endswith('.mpls') else f'{raw}.mpls'
        norm = raw.replace('\\', '/')
        if norm.lower().endswith('.mpls'):
            if norm.lower().startswith('bdmv/playlist/'):
                return os.path.normpath(os.path.join(folder, *norm.split('/')))
            return os.path.normpath(os.path.join(folder, 'BDMV', 'PLAYLIST', os.path.basename(norm)))
        if norm.lower().startswith('bdmv/playlist/'):
            return os.path.normpath(os.path.join(folder, *norm.split('/')) + '.mpls')
        stem = os.path.splitext(os.path.basename(norm))[0]
        return os.path.normpath(os.path.join(folder, 'BDMV', 'PLAYLIST', f'{stem}.mpls'))

    @staticmethod
    def _probe_m2ts_for_remux_source(source_path: str) -> tuple[str, str]:
        """Return ``(first_play_item_m2ts, mpls_path_or_empty)`` for remux identify checks."""
        src = os.path.normpath(str(source_path or ''))
        if not src or not disc_files.control_exists(src):
            return '', ''
        if src.lower().endswith('.m2ts'):
            return src, ''
        if not src.lower().endswith('.mpls'):
            return '', ''
        try:
            ch = Chapter(src)
            playlist_dir = os.path.dirname(src)
            stream_dir = os.path.normpath(os.path.join(playlist_dir, '..', 'STREAM'))
            def _stream_m2ts_path(stem_or_name: str) -> str:
                name = str(stem_or_name or '').strip()
                if not name:
                    return ''
                if not name.lower().endswith('.m2ts'):
                    name = f'{name}.m2ts'
                return os.path.normpath(os.path.join(stream_dir, name))

            play_rows = list(ch.in_out_time or [])
            if play_rows:
                first_name = str(play_rows[0][0] or '').strip()
                if first_name:
                    probe = _stream_m2ts_path(first_name)
                    if disc_files.isfile(probe):
                        return probe, src
        except Exception:
            pass
        return '', src

    @staticmethod
    def m2ts_file_detail_whole_stream_file(m2ts_path: str) -> str:
        """``basename(start-end)`` for one .m2ts using container duration (no playlist in/out)."""
        return MediaInfoTrackMappingMixin._standalone_m2ts_timing(m2ts_path)[1]

    @staticmethod
    def _standalone_m2ts_timing(
            m2ts_path: str, *, check_canceled: Callable[[], None] | None = None,
    ) -> tuple[float, str]:
        name = os.path.basename(str(m2ts_path or '')) or ''
        try:
            timing = _read_m2ts_timing(m2ts_path, check_canceled=check_canceled)
            dur90 = timing[1] if timing is not None else None
            end = max(0.0, (dur90 / 90000.0)) if (dur90 is not None and dur90 > 0) else 0.0
        except TaskCancelled:
            raise
        except Exception:
            end = 0.0
        st = get_time_str(0.0)
        ed = get_time_str(end)
        if st == '0':
            st = '00:00:00.000'
        if ed == '0':
            ed = '00:00:00.000'
        return end, f'{name}({st}-{ed})'

    @staticmethod
    def m2ts_file_detail_from_mpls_playlist(
            mpls_path: str, *, chapter: Chapter | None = None,
            check_canceled: Callable[[], None] | None = None,
            stream_timings: dict[str, M2TSTiming | None] | None = None,
    ) -> str:
        """
        ``name.m2ts(start-end),...`` for each ``Chapter(mpls_path).in_out_time`` row.
        Per README: ``start = (in_time*2 - first_pts)/90000``,
        ``end = start + (out_time-in_time)/45000``; clip base name is tuple[0].
        During a disc scan, collect stream timings by basename for reuse across playlists.
        """
        mp = str(mpls_path or '').strip()
        if not mp.lower().endswith('.mpls') or (chapter is None and not disc_files.control_exists(mp)):
            return ''
        playlist_dir = os.path.dirname(os.path.normpath(mp))
        stream_dir = os.path.normpath(os.path.join(playlist_dir, '..', 'STREAM'))
        try:
            chapter = chapter if chapter is not None else Chapter(mp)
            rows = chapter.in_out_time
        except Exception:
            return ''
        if not rows:
            return ''
        eps = 1e-5
        parts: list[str] = []
        for index, (fname, in_time, out_time) in enumerate(rows):
            if check_canceled is not None:
                check_canceled()
            base_name = f'{fname}.m2ts'
            clip_sec = max(0.0, (out_time - in_time) / 45000.0)
            if clip_sec <= eps:
                continue
            if stream_timings is not None and base_name in stream_timings:
                timing = stream_timings[base_name]
            else:
                timing = _read_m2ts_timing(os.path.join(stream_dir, base_name), check_canceled=check_canceled)
                if stream_timings is not None:
                    stream_timings[base_name] = timing
            # Full-playlist detail reflects the authored in/out points even for whole files.
            pts = timing[0] if timing is not None else None
            if getattr(chapter, 'stc_ids', ()):
                pts = chapter.clock_origins.get((fname, chapter.stc_ids[index]), pts)
            slice_start = max(0.0, (in_time * 2 - pts) / 90000.0) if pts is not None else 0.0
            slice_end = slice_start + clip_sec
            if slice_end <= slice_start + eps:
                continue
            st = get_time_str(slice_start)
            ed = get_time_str(slice_end)
            if st == '0':
                st = '00:00:00.000'
            if ed == '0':
                ed = '00:00:00.000'
            parts.append(f'{base_name}({st}-{ed})')
        return ','.join(parts)

    @staticmethod
    def m2ts_file_basenames_from_mpls_playlist(mpls_path: str) -> list[str]:
        """
        Playlist play-item order: each ``Chapter(mpls_path).in_out_time`` row contributes ``<clip>.m2ts``
        from the tuple's clip-information filename (first field).
        """
        mp = str(mpls_path or '').strip()
        if not mp or not mp.lower().endswith('.mpls') or not disc_files.control_exists(mp):
            return []
        try:
            rows = list(Chapter(mp).in_out_time or [])
        except Exception:
            return []
        return list(dict.fromkeys([f'{fname}.m2ts' for fname, _, _ in rows]))

    @staticmethod
    def m2ts_file_detail_for_standalone_m2ts_paths(m2ts_paths: list[str]) -> str:
        parts: list[str] = []
        for p in m2ts_paths or []:
            pn = os.path.normpath(str(p or '').strip())
            if not pn:
                continue
            parts.append(MediaInfoTrackMappingMixin.m2ts_file_detail_whole_stream_file(pn))
        return ','.join(parts)

    @staticmethod
    def m2ts_file_detail_for_mpls_timeline_window(
            mpls_path: str, w0: float, w1: float, *, chapter: Chapter | None = None,
            stream_timings: Mapping[str, M2TSTiming | None] | None = None,
    ) -> str:
        """
        ``name.m2ts(start-end),...`` for the overlap of [w0,w1) with each playlist clip.
        """
        # The displayed times are rounded to milliseconds. Ignore rounding at a clip boundary.
        overlap_tolerance = 0.0011
        if w1 <= w0 + overlap_tolerance:
            return ''
        mp = str(mpls_path or '').strip()
        if not mp.lower().endswith('.mpls') or (chapter is None and not disc_files.control_exists(mp)):
            return ''
        playlist_dir = os.path.dirname(os.path.normpath(mp))
        stream_dir = os.path.normpath(os.path.join(playlist_dir, '..', 'STREAM'))
        chapter = chapter if chapter is not None else _cached_chapter(mp)
        play_rows = chapter.in_out_time if chapter is not None else ()
        if not play_rows:
            return ''
        eps = overlap_tolerance
        parts: list[str] = []
        acc = 0.0
        for index, (fname, in_time, out_time) in enumerate(play_rows):
            clip_acc = acc
            dur = max(0.0, (out_time - in_time) / 45000.0)
            seg_lo = max(w0, clip_acc)
            seg_hi = min(w1, clip_acc + dur)
            acc = clip_acc + dur
            if dur <= eps or seg_lo + eps >= seg_hi:
                continue
            base_name = f'{fname}.m2ts'
            timing = (stream_timings.get(base_name) if stream_timings is not None
                      else _read_m2ts_timing(os.path.join(stream_dir, base_name)))
            if timing is None:
                continue
            if getattr(chapter, 'stc_ids', ()):
                origin = chapter.clock_origins.get((fname, chapter.stc_ids[index]))
                if origin is not None:
                    timing = origin, None
            need, a, b = _m2ts_clip_window(timing, in_time, out_time)
            full_lo = 0.0 if not need else float(a)
            full_hi = float(b)
            span = max(0.0, full_hi - full_lo)
            if span <= eps:
                continue
            p0 = (seg_lo - clip_acc) / dur
            p1 = (seg_hi - clip_acc) / dur
            p0 = min(1.0, max(0.0, p0))
            p1 = min(1.0, max(0.0, p1))
            if p1 <= p0 + eps / max(dur, eps):
                continue
            slice_start = full_lo + p0 * span
            slice_end = full_lo + p1 * span
            if slice_end <= slice_start + eps:
                continue
            st = get_time_str(slice_start)
            ed = get_time_str(slice_end)
            if st == '0':
                st = '00:00:00.000'
            if ed == '0':
                ed = '00:00:00.000'
            parts.append(f'{base_name}({st}-{ed})')
        return ','.join(parts)
