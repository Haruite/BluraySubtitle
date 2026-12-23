"""Shared SP probing and playlist measurements for desktop and batch disc jobs."""
import os
from pathlib import Path
import traceback

from src.core import disc_files
from src.core.disc_options import AUDIO_LAYOUTS
from src.bdmv import M2TS
from src.bdmv.auto_selection import annotate_tracks, audio_parameters, select_tracks
from src.bdmv.extra_content import ExtraContent
from src.exports.utils import print_tb_string_terminal
from src.runtime import TaskCancelled
from src.runtime.diy import video_timeline
from .sp_video import scan_pictures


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


def clip_durations(stream_dir, items):
    """Use the longest occurrence when the same physical clip also provides padding."""
    durations = {}
    for item in items:
        path = os.path.join(stream_dir, item.stem + '.m2ts')
        durations[path] = max(durations.get(path, 0), (item.end - item.start) / 90000)
    return durations


def scan_extras(rows, options, threshold, ocr, cancel_event):
    """Yield one result per row in display order, independent of decoder completion order."""
    tracks = _track_rows(rows, options, threshold, cancel_event)
    yield from scan_pictures(tracks, options.recognize_sp_content, ocr, cancel_event)


def _track_rows(rows, options, threshold, cancel_event):
    from src.runtime.services import BluraySubtitle

    def check_canceled():
        if cancel_event.is_set():
            raise TaskCancelled()

    # Always apply current track filters. Only visual evidence survives a refresh.
    streams_cache: dict[str, list[dict[str, object]]] = {}
    profile_cache = {}
    filter_layout = bool(AUDIO_LAYOUTS.keys() - options.audio_layouts)
    filter_dts = 0 < len({"dts", "dts_hd", "dts_hd_ma"}.intersection(options.audio_formats)) < 3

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

    for r in rows:
        check_canceled()
        m2ts_paths: list[str] = list(r.get('m2ts_paths') or [])
        mpls_path = str(r.get('mpls_path') or '').strip()
        if 'mpls_tracks' in r:
            streams_cache[mpls_path] = r['mpls_tracks']
        sp_key = str(r.get('sp_key') or '').strip()
        force_disabled = bool(r.get('force_disabled') or False)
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
                if not disc_files.control_exists(mpls_path):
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
                # A single audio track in a video needs no FFprobe pass when its
                # layout and DTS profile cannot affect selection. Audio exports still need full specs.
                need_specs = not mpls_path and classified_type == 'audio_only'
                if options.audio_enabled and has_audio:
                    compare_audio = options.best_audio and sum(s['codec_type'] == 'audio' for s in streams) > 1
                    filter_profile = filter_dts and any(s.get('codec_name') == 'dts' for s in streams)
                    need_specs = need_specs or compare_audio or (not mpls_path and (filter_layout or filter_profile))
                if need_specs and m2ts_paths:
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
            except TaskCancelled:
                raise
            except Exception:
                # A broken clip should not cancel the other discs or appear ready without tracks.
                print_tb_string_terminal(traceback.format_exc())
                if not tracks_payload:
                    disabled = True
                    unavailable_reason = 'The playlist has no readable tracks.'

        yield r, bool(disabled), {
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
