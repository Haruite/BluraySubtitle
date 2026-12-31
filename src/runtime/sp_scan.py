"""Shared SP probing and playlist measurements for desktop and batch disc jobs."""
from dataclasses import dataclass
from functools import cache
from itertools import groupby
import os
from pathlib import Path
import traceback

from src.core import disc_files
from src.core.disc_options import AUDIO_LAYOUTS
from src.bdmv import M2TS
from src.bdmv.auto_selection import annotate_tracks, audio_parameters, available_track_ids, select_tracks
from src.bdmv.extra_content import ExtraContent
from src.exports.utils import print_tb_string_terminal
from src.runtime import TaskCancelled
from src.runtime.diy import video_timeline
from .sp_video import scan_pictures


# Short, unreferenced menu streams are excluded from duration-based auto-selection.
SP_ORPHAN_M2TS_SKIP_DURATION_BYTES = 512 * 1024


@dataclass(frozen=True)
class StandaloneStream:
    duration: float
    detail: str
    reason: str
    tracks: list[dict[str, object]]


def standalone_streams(stream_dir, referenced, check_canceled=None):
    """Read each unreferenced clip once, excluding dependent MVC views."""
    from src.runtime.services import BluraySubtitle

    if not disc_files.isdir(stream_dir):
        return
    for name in sorted(disc_files.listdir(stream_dir)):
        if check_canceled:
            check_canceled()
        if not name.lower().endswith('.m2ts') or name.lower() in referenced:
            continue
        path = os.path.join(stream_dir, name)
        tracks = BluraySubtitle._m2ts_track_streams(path, with_languages=True)
        if not tracks:
            # Isolated clock packets cannot establish a playable interval.
            yield name, StandaloneStream(0.0, name, 'The M2TS file has no readable tracks.', tracks)
            continue
        if {s.get('codec_name') for s in tracks if s.get('codec_type') == 'video'} == {'mvc'}:
            continue
        duration, detail = BluraySubtitle._standalone_m2ts_timing(path, check_canceled=check_canceled)
        try:
            size = disc_files.getsize(path)
        except OSError:
            reason = 'The size of this standalone M2TS could not be read.'
            duration = 0.0
        else:
            if size < SP_ORPHAN_M2TS_SKIP_DURATION_BYTES:
                reason = 'This standalone M2TS is too small for duration-based selection.'
                duration = 0.0
            else:
                reason = 'No usable duration was found for this standalone M2TS.' if not duration else ''
        yield name, StandaloneStream(duration, detail, reason, tracks)


def _sample_streams(service, path, cancel_event):
    probe = service._read_media_streams(path, cancel_event=cancel_event, timeout=8)
    return {(service._stream_service_id(s), s["codec_name"]): s for s in probe
            if s.get("codec_type") in ("audio", "video") and s.get("codec_name")}


def _stream_parameters(rows, samples, clip):
    audio_parameters(rows, samples, clip)
    for row in rows:
        if row.get("codec_type") not in ("video", "audio"):
            continue
        row["_sampled_clip"] = clip
        pid = next((p for stem, p in row.get("_mpls_m2ts_pid_pairs", ()) if stem == clip), row.get("pid"))
        codec = row.get("codec_name")
        stream = samples.get((pid, "dts" if codec in ("dts_hd", "dts_hd_ma") else codec))
        if stream:
            for key in ("pix_fmt", "width", "height", "color_transfer", "side_data_list", "avg_frame_rate",
                        "r_frame_rate", "bits_per_raw_sample", "bits_per_sample", "channel_layout"):
                if stream.get(key):
                    row[key] = stream[key]


def prepare_tracks(service, stream_dir, tracks, chapters, main_names, roles, names, navigation, cancel_event,
                   *, naming_details=False):
    """Retain authored stream roles and measure the main programs' representative tracks."""
    contents = dict(navigation.menu_labels)
    samples = {}
    for path, rows in tracks.items():
        name = Path(path).stem
        annotate_tracks(rows, roles.get(name, {}), names.get(name, {}), contents.get(name))
        if name not in main_names or (not naming_details and sum(s['codec_type'] == 'audio' for s in rows) < 2):
            continue
        item = max(chapters[name].timeline.items, key=lambda part: part.end - part.start, default=None)
        if not item:
            continue
        if item.stem not in samples:
            path = os.path.join(stream_dir, item.stem + '.m2ts')
            samples[item.stem] = _sample_streams(service, path, cancel_event)
        _stream_parameters(rows, samples[item.stem], item.stem)
    # A bonus or alternate playlist can point at the very same clip.
    for path, rows in tracks.items():
        name = Path(path).stem
        if name not in main_names and name in chapters:
            item = max(chapters[name].timeline.items, key=lambda part: part.end - part.start, default=None)
            if item and item.stem in samples:
                _stream_parameters(rows, samples[item.stem], item.stem)


def movie_commentary_target(playlist, movies):
    """Compare the complete authored timelines before applying any movie cuts."""
    if not playlist or not playlist.items:
        return ''
    timeline = video_timeline(playlist)
    matches = [name for name, movie in movies.items() if movie and video_timeline(movie) == timeline]
    return matches[0] if len(matches) == 1 else ''


def sp_track_choices(streams, options, threshold):
    """Plan from parsed tracks only. An additional sample can refine the audio ranking later."""
    available = available_track_ids(streams)
    audio, subtitles = select_tracks(streams, options, threshold)
    return available, {'video': list(available['video']), 'audio': audio, 'subtitle': subtitles}


def has_output_tracks(has_audio, chosen, category, options, *, select_all=False):
    if category == 'commentary' and not select_all and 'commentary' not in options.audio_roles:
        return False
    if not chosen.get('audio') and (category in ('commentary', 'description')
                                    or options.audio_enabled and has_audio):
        return False
    return any(chosen.values())


def clip_durations(stream_dir, items):
    """Use the longest occurrence when the same physical clip also provides padding."""
    durations = {}
    for item in items:
        path = os.path.join(stream_dir, item.stem + '.m2ts')
        durations[path] = max(durations.get(path, 0), (item.end - item.start) / 90000)
    return durations


def scan_extras(rows, options, threshold, ocr, cancel_event, *, naming_details=False, samples=None, pictures=None):
    """Yield one result per row in display order, independent of decoder completion order."""
    def track_rows():
        # ISO directory lookups share a single UDF handle on the scan thread.
        for root, group in groupby(rows, key=lambda row: row.get('disc_root')):
            with disc_files.session(root):
                yield from _track_rows(group, options, threshold, cancel_event,
                                       naming_details=naming_details, samples=samples)

    yield from scan_pictures(track_rows(), options.recognize_sp_content, ocr, cancel_event, pictures=pictures)


def _track_rows(rows, options, threshold, cancel_event, *, naming_details=False, samples=None):
    from src.runtime.services import BluraySubtitle

    def check_canceled():
        if cancel_event.is_set():
            raise TaskCancelled()

    # Always apply current track filters. Only visual evidence survives a refresh.
    has_playlist = cache(disc_files.control_exists)
    has_clip = cache(disc_files.isfile)
    streams_cache: dict[str, list[dict[str, object]]] = {}
    profile_cache = {} if samples is None else samples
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

    for r in rows:
        check_canceled()
        m2ts_paths: list[str] = list(r.get('m2ts_paths') or [])
        mpls_path = str(r.get('mpls_path') or '').strip()
        if 'mpls_tracks' in r:
            streams_cache[mpls_path] = r['mpls_tracks']
        elif not mpls_path and m2ts_paths and 'clip_tracks' in r:
            streams_cache[os.path.normpath(m2ts_paths[0])] = r['clip_tracks']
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
                if not has_playlist(mpls_path):
                    unavailable_reason = 'The playlist file is missing.'
                elif missing := tuple(os.path.basename(p) for p in m2ts_paths if not has_clip(p)):
                    unavailable_reason = 'Missing source clips'
                    content = ExtraContent(unavailable_reason, True, missing=missing)
                elif not _streams(mpls_path):
                    unavailable_reason = 'The playlist has no readable tracks.'
            elif not m2ts_paths or not has_clip(m2ts_paths[0]):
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
                # The main program may already have supplied the same measurements.
                need_specs = not mpls_path and classified_type == 'audio_only'
                if (naming_details and not disabled and not r.get('duplicate')
                        and (classified_type == 'video' or has_audio)):
                    need_specs = True
                if options.audio_enabled and has_audio:
                    compare_audio = options.best_audio and sum(s['codec_type'] == 'audio' for s in streams) > 1
                    filter_profile = filter_dts and any(s.get('codec_name') == 'dts' for s in streams)
                    need_specs = need_specs or compare_audio or (not mpls_path and (filter_layout or filter_profile))
                choices = r.get('track_choices')
                if need_specs and m2ts_paths:
                    sample_path = os.path.normpath(r.get('representative') or m2ts_paths[0])
                    clip = Path(sample_path).stem
                    if not any(s.get('_sampled_clip') == clip for s in streams):
                        if sample_path not in profile_cache:
                            profile_cache[sample_path] = _sample_streams(BluraySubtitle, sample_path, cancel_event)
                        streams = [dict(s) for s in streams]
                        _stream_parameters(streams, profile_cache[sample_path], clip)
                        choices = None
                available_tracks, tracks_payload = choices or sp_track_choices(streams, options, threshold)
                if not disabled and (not mpls_path or need_specs):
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
