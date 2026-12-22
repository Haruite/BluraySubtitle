"""Shared SP probing and playlist measurements for desktop and batch disc jobs."""
import os
from pathlib import Path
import traceback

from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.tool_paths import tool_path
from src.bdmv import M2TS
from src.bdmv.auto_selection import annotate_tracks, audio_parameters, select_tracks
from src.bdmv.extra_content import ExtraContent, extra_content
from src.exports.utils import print_tb_string_terminal, run_command
from src.runtime import TaskCancelled
from src.runtime.diy import video_timeline


def prepare_tracks(service, stream_dir, tracks, chapters, main_names, roles, names, navigation, cancel_event):
    """Retain authored stream roles and measure the main programs' representative tracks."""
    contents = dict(navigation.menu_labels)
    samples = {}
    for path, rows in tracks.items():
        name = Path(path).stem
        annotate_tracks(rows, roles.get(name, {}), names.get(name, {}), contents.get(name))
        if name not in main_names or sum(s['codec_type'] == 'audio' for s in rows) < 2:
            continue
        item = max(chapters[name].timeline.items, key=lambda part: part.end - part.start, default=None)
        if not item:
            continue
        if item.stem not in samples:
            probe = service._read_media_streams(os.path.join(stream_dir, item.stem + '.m2ts'),
                                                cancel_event=cancel_event, timeout=8)
            samples[item.stem] = {(service._stream_service_id(s), s['codec_name']): s for s in probe
                                  if s.get('codec_type') == 'audio' and s.get('codec_name')}
        audio_parameters(rows, samples[item.stem], item.stem)


def movie_commentary_target(playlist, movies):
    """Compare the complete authored timelines before applying any movie cuts."""
    if not playlist or not playlist.items:
        return ''
    timeline = video_timeline(playlist)
    matches = [name for name, movie in movies.items() if movie and video_timeline(movie) == timeline]
    return matches[0] if len(matches) == 1 else ''


def has_output_tracks(payload, chosen, category, options, *, select_all=False):
    if category == 'commentary' and not select_all and 'commentary' not in options.audio_roles:
        return False
    if not chosen.get('audio') and (category in ('commentary', 'description')
                                    or options.audio_enabled and payload.get('has_audio')):
        return False
    return any(chosen.values())


def scan_extras(rows, options, threshold, ocr, cancel_event):
    """Yield a media classification and track choices for each source in order."""
    from src.runtime.services import BluraySubtitle

    def check_canceled():
        if cancel_event.is_set():
            raise TaskCancelled()

    # These caches belong to one table snapshot. They must not survive a
    # refresh because source files and visible selection policy can change.
    streams_cache: dict[str, list[dict[str, object]]] = {}
    still_image_cache: dict[str, bool] = {}
    content_cache = {}
    profile_cache = {}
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
                check_canceled=check_canceled,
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
                ], capture_output=True, timeout=15, cancel_event=cancel_event)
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

    for r in rows:
        check_canceled()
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
        m2ts_type = classified_type = ''
        has_audio = False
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

        if not disabled:
            try:
                streams = _streams(mpls_path or m2ts_paths[0])
                classified_type = M2TS.classify_tracks_type(streams)
                has_audio = any(s.get('codec_type') == 'audio' for s in streams)
                video_only = classified_type == 'video' and not has_audio
                if not mpls_path:
                    m2ts_type = classified_type
                    if m2ts_type in ('private_or_other', 'mixed_non_video'):
                        disabled = True
                        unavailable_reason = (
                            'The M2TS file contains only private or other tracks.'
                            if m2ts_type == 'private_or_other'
                            else 'The M2TS file has an unsupported mix of non-video tracks.'
                        )
                        allow_tracks_when_disabled = True
                need_specs = (options.best_audio and sum(s['codec_type'] == 'audio' for s in streams) > 1
                              or not mpls_path and any(s['codec_type'] == 'audio' for s in streams))
                if need_specs and m2ts_paths and (options.audio_enabled or not mpls_path):
                    sample_path = r.get('representative') or m2ts_paths[0]
                    if sample_path not in profile_cache:
                        probe = BluraySubtitle._read_media_streams(sample_path, cancel_event=cancel_event,
                                                                  timeout=8)
                        profile_cache[sample_path] = {
                            (BluraySubtitle._stream_service_id(s), s['codec_name']): s for s in probe
                            if s.get('codec_type') == 'audio' and s.get('codec_name')
                        }
                    streams = [dict(s) for s in streams]
                    audio_parameters(streams, profile_cache[sample_path],
                                     os.path.splitext(os.path.basename(sample_path))[0])
                available_tracks = _available_tracks(streams)
                a, s = select_tracks(streams, options, threshold)
                tracks_payload = {'video': list(available_tracks['video']), 'audio': a, 'subtitle': s}
                if not mpls_path and not disabled and classified_type in ('audio_only', 'subtitle_only'):
                    standalone_tracks = streams
                sample = None
                uniq_m2ts_paths = list(dict.fromkeys(p for p in m2ts_paths if p))
                # The size cap applies only to a lone clip. Multi-clip menu stills
                # can be stored in larger files.
                if (
                    classified_type == 'video' and not has_audio and uniq_m2ts_paths
                    and (len(uniq_m2ts_paths) > 1 or disc_files.getsize(uniq_m2ts_paths[0]) <= 10 * 1024 * 1024)
                    and all(not _is_audio_only(p) and _is_still_image(p) for p in uniq_m2ts_paths)
                ):
                    special = 'single_frame' if len(uniq_m2ts_paths) == 1 else 'multi_frame'
                seconds = float(r.get('duration') or 0)
                if (special == 'multi_frame' and all(p in black_stills for p in uniq_m2ts_paths)
                        and all(not any(s.get('codec_type') == 'audio' for s in _streams(p))
                                for p in uniq_m2ts_paths)):
                    content = ExtraContent('Black screen', True)
                elif (not r.get('duplicate') and not r.get('protected') and classified_type == 'video'
                      and (sample or special == 'single_frame' or r.get('startup')
                           or 0 < seconds <= 75)):
                    content = extra_content(
                        uniq_m2ts_paths, seconds, _streams, ocr, still=special == 'single_frame',
                        startup=r.get('startup'), durations=r.get('durations'),
                        cancel=cancel_event, cache=content_cache,
                        sample=sample if len(uniq_m2ts_paths) == 1 else None,
                    )
            except TaskCancelled:
                raise
            except Exception:
                # A broken clip should not cancel the other discs or appear ready without tracks.
                print_tb_string_terminal(traceback.format_exc())
                if not tracks_payload:
                    disabled = True
                    unavailable_reason = 'The playlist has no readable tracks.'

        yield row, bool(disabled), special, {
            'selection_default': (False, unavailable_reason) if unavailable_reason else None,
            'startup': r.get('startup'), 'duplicate': r.get('duplicate'),
            'duration': r.get('duration', 0),
            'source_path': mpls_path or (m2ts_paths[0] if m2ts_paths else ''),
            'content': content,
            'sp_key': sp_key,
            'tracks': tracks_payload,
            'available_tracks': available_tracks,
            'mpls_path': mpls_path,
            'm2ts_type': m2ts_type,
            'classified_type': classified_type,
            'video_only': bool(video_only),
            'has_audio': has_audio,
            'allow_tracks_when_disabled': bool(allow_tracks_when_disabled),
            'standalone_tracks': standalone_tracks,
        }
