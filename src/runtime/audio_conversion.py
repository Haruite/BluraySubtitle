"""Automatic audio cleanup, lossless conversion, and verified Matroska muxing."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Callable, Optional

import soundfile

from src.core import mkvtoolnix_ui_language_arg
from src.core.app_config import AudioPreferences
from src.core.atomic_text import write_text_atomic
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path, tool_path
from src.core.media_language import normalize_track_language
from src.exports.utils import (
    get_effective_bit_depth,
    parse_time_to_seconds,
    mkv_codec_id_is_dts_family,
    run_command,
    run_mkvmerge_with_progress,
)
from src.runtime import TaskCancelled
from src.runtime.encode_source import SourceColorMetadata, matroska_static_hdr_arguments
from src.runtime.matroska_input import ContainerEdits, first_packet_ns
from src.runtime.video_timeline import VideoTimeline, track_delay_ms


@dataclass(frozen=True)
class AudioEncodingSettings(AudioPreferences):
    """Audio encoder values captured from application settings at task launch."""

    standalone_m4a: bool = False
    flac_block_size: int = 0

    @property
    def cleanup_enabled(self) -> bool:
        return self.remove_silent_tracks or self.remove_duplicate_tracks

    @property
    def cleanup_progress(self) -> str:
        if self.remove_silent_tracks and self.remove_duplicate_tracks:
            return 'Analyzing silent and duplicate audio'
        return 'Analyzing silent audio tracks' if self.remove_silent_tracks else 'Analyzing duplicate audio tracks'

    def aac_bitrate(self, channels: int) -> int:
        """Auto uses a total bitrate per track, including the LFE channel."""
        return self.aac_bitrate_kbps or channels * (80 if channels <= 2 else 64)

    def __post_init__(self) -> None:
        if not 0 <= self.flac_compression_level <= 8:
            raise ValueError("FLAC compression level must be from 0 to 8")
        if not 0 <= self.ffmpeg_flac_compression_level <= 12:
            raise ValueError("FFmpeg FLAC compression level must be from 0 to 12")
        if not 0 <= self.aac_bitrate_kbps <= 1024:
            raise ValueError(translate_text("AAC bitrate must be from 0 to 1024 kbps"))
        if not 0 <= self.opus_bitrate_kbps <= 1024:
            raise ValueError("Opus bitrate must be from 0 to 1024 kbps")
        if (
                isinstance(self.duration_loss_fallback_threshold_seconds, bool)
                or not isinstance(
                    self.duration_loss_fallback_threshold_seconds,
                    (int, float),
                )
                or not 0.1 <= float(
                    self.duration_loss_fallback_threshold_seconds
                ) <= 60.0
        ):
            raise ValueError(
                "Audio duration-loss fallback threshold must be from 0.1 to 60 seconds"
            )


class AudioMuxFailure(RuntimeError):
    """Final-mux failure whose non-empty task artifacts remain recoverable."""

    def __init__(self, message: str, artifact_paths: tuple[str, ...]) -> None:
        super().__init__(message)
        self.stage = 'Final Matroska mux'
        self.artifact_paths = artifact_paths


@dataclass(frozen=True)
class _ExtractedAudioRun:
    """One decoded interval on a logical audio track's Matroska timeline."""

    timeline_start_seconds: float
    timeline_duration_seconds: Optional[float]
    wave64_path: str
    analysis: tuple[float, str] | None = None

    @cached_property
    def pcm(self):
        info = soundfile.info(self.wave64_path)
        if info.frames <= 0 or info.samplerate <= 0:
            raise ValueError(translate_text('Could not probe audio duration: {path}').format(path=self.wave64_path))
        return info


_AUDIO_GAP_SIDECAR_SUFFIX = '.audio-gaps.json'


def audio_gap_sidecar_path(media_path: str) -> str:
    """Return the sidecar owned by one Matroska output."""
    return os.path.abspath(os.path.normpath(media_path)) + _AUDIO_GAP_SIDECAR_SUFFIX


def _complement_audio_gaps(
        gaps: tuple[tuple[float, float], ...],
        timeline_duration: float,
) -> tuple[tuple[float, float], ...]:
    runs: list[tuple[float, float]] = []
    cursor = 0.0
    for start, end in gaps:
        start = max(cursor, min(float(start), timeline_duration))
        end = max(start, min(float(end), timeline_duration))
        if start > cursor + 0.0005:
            runs.append((cursor, start - cursor))
        cursor = end
    if timeline_duration > cursor + 0.0005:
        runs.append((cursor, timeline_duration - cursor))
    return tuple(runs)


def load_audio_gap_sidecar(
        media_path: str,
        tracks: list[dict[str, object]],
) -> Optional[dict[int, tuple[tuple[float, float], ...]]]:
    """Load a valid sidecar, including an empty marker for continuous audio."""
    sidecar = audio_gap_sidecar_path(media_path)
    if not os.path.isfile(sidecar):
        return None
    try:
        with open(sidecar, 'r', encoding='utf-8') as stream:
            payload = json.load(stream)
        if int(payload.get('version') or 0) != 1:
            return None
        if int(payload.get('media_size') or -1) != os.path.getsize(media_path):
            return None
        rows = payload.get('tracks')
        if not isinstance(rows, list):
            return None
        timeline_duration = float(payload['timeline_duration_seconds'])
        if (
                not math.isfinite(timeline_duration)
                or timeline_duration < 0
                or (rows and timeline_duration <= 0)
        ):
            return None
        track_by_id = {int(track['id']): track for track in tracks if 'id' in track}
        result: dict[int, tuple[tuple[float, float], ...]] = {}
        for row in rows:
            track_id = int(row['track_id'])
            track = track_by_id.get(track_id)
            if track is None or track.get('type') != 'audio':
                return None
            properties = track.get('properties') if isinstance(track.get('properties'), dict) else {}
            expected_uid = str(row.get('track_uid') or '').strip()
            actual_uid = str(properties.get('uid') or '').strip()
            if expected_uid and actual_uid and expected_uid != actual_uid:
                return None
            gaps = tuple(
                (float(gap[0]), float(gap[1]))
                for gap in row.get('gaps') or []
                if isinstance(gap, list) and len(gap) == 2
            )
            if not gaps:
                continue
            previous_end = -1.0
            for start, end in gaps:
                if (
                        not math.isfinite(start) or not math.isfinite(end)
                        or start < 0 or end <= start
                        or start + 0.0005 < previous_end
                        or end > timeline_duration + 0.002
                ):
                    return None
                previous_end = end
            runs = _complement_audio_gaps(gaps, timeline_duration)
            if runs:
                result[track_id] = runs
        return result
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def write_audio_gap_sidecar(
        media_path: str,
        timeline_by_track: dict[int, tuple[tuple[float, float], ...]],
        timeline_duration_seconds: float,
        tracks: Optional[list[dict[str, object]]] = None,
) -> None:
    """Atomically persist detected gaps or an empty continuous-audio marker."""
    sidecar = audio_gap_sidecar_path(media_path)
    duration = float(timeline_duration_seconds)
    track_by_id = {
        int(track['id']): track for track in (tracks or []) if 'id' in track
    }
    rows: list[dict[str, object]] = []
    for track_id in sorted(timeline_by_track):
        runs = sorted(timeline_by_track[track_id])
        cursor = 0.0
        gaps: list[list[float]] = []
        for start, run_duration in runs:
            start = max(0.0, float(start))
            end = min(duration, start + max(0.0, float(run_duration)))
            if start > cursor + 0.0005:
                gaps.append([round(cursor, 6), round(start, 6)])
            cursor = max(cursor, end)
        if duration > cursor + 0.0005:
            gaps.append([round(cursor, 6), round(duration, 6)])
        if not gaps:
            continue
        track = track_by_id.get(int(track_id)) or {}
        properties = track.get('properties') if isinstance(track.get('properties'), dict) else {}
        rows.append({
            'track_id': int(track_id),
            'track_uid': str(properties.get('uid') or ''),
            'gaps': gaps,
        })
    payload = {
        'version': 1,
        'media_size': os.path.getsize(media_path),
        'timeline_duration_seconds': round(duration, 6),
        'tracks': rows,
    }
    write_text_atomic(Path(sidecar), json.dumps(payload, ensure_ascii=False, indent=2) + '\n')


def pgs_compression_args(compress: bool, track_id: int = 0) -> list[str]:
    """mkvmerge scopes compression to a track ID in the following input file."""
    return ['--compression', f"{track_id}:{'zlib' if compress else 'none'}"]


def _identify_tracks(media_path: str, *, metadata: dict | None = None) -> list[dict[str, object]]:
    mkvmerge = tool_path("MKV_MERGE_PATH")
    if not mkvmerge:
        raise FileNotFoundError(translate_text('mkvmerge not found'))
    result = run_command(
        [mkvmerge, '-J', media_path],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='ignore',
    )
    if result.returncode != 0:
        raise RuntimeError(
            translate_text('Could not identify media tracks: {path}').format(path=media_path)
        )
    try:
        info = json.loads(result.stdout or '{}')
        tracks = info.get('tracks') or []
        if metadata is not None:
            metadata.update(info)
    except Exception as error:
        raise RuntimeError(
            translate_text('Could not identify media tracks: {path}').format(path=media_path)
        ) from error
    return [track for track in tracks if isinstance(track, dict)]


def is_lossless_audio_codec(
        codec_id: object,
        codec_name: object,
        profile: object = '',
) -> bool:
    """Return whether a codec is a supported lossless source."""
    normalized_codec_id = str(codec_id or '').strip().upper()
    normalized_codec_name = str(codec_name or '').strip().lower()
    description = f'{normalized_codec_name} {str(profile or "").strip().lower()}'
    dts_hd_ma = (
        mkv_codec_id_is_dts_family(normalized_codec_id)
        or normalized_codec_name.startswith('dts')
    ) and (
        'dts-hd master audio' in description
        or 'dts-hd ma' in description
        or normalized_codec_name == 'dts_hd_ma'
        or normalized_codec_name.startswith('dts_hd_ma_')
    )
    return bool(
        normalized_codec_id in (
            'A_PCM/INT/LIT',
            'A_PCM/INT/BIG',
            'A_TRUEHD',
            'A_MLP',
            'A_FLAC',
        )
        or normalized_codec_name.startswith('pcm')
        or normalized_codec_name in ('lpcm', 'truehd', 'mlp', 'flac')
        or 'truehd' in normalized_codec_name
        or dts_hd_ma
    )


def _is_lossless_audio_track(
        track: dict[str, object],
        profile: object = '',
) -> bool:
    properties = track.get('properties') if isinstance(track.get('properties'), dict) else {}
    return is_lossless_audio_codec(
        properties.get('codec_id'),
        track.get('codec'),
        profile,
    )


def disc_audio_target(codec, profile, target, allow_immersive):
    """Use the same conversion decision for disc names and actual audio processing."""
    if not target or not is_lossless_audio_codec("", codec, profile):
        return ""
    if not allow_immersive and (is_immersive_audio_codec(codec, profile) or
                                (not profile and codec in ("truehd", "dts_hd_ma"))):
        return ""
    return target


def is_immersive_audio_codec(
        codec_name: object,
        profile: object = '',
        track_name: object = '',
) -> bool:
    """Return whether channel-based conversion would discard object metadata."""
    description = ' '.join((
        str(codec_name or ''),
        str(profile or ''),
        str(track_name or ''),
    )).strip().lower()
    return bool(
        'atmos' in description
        or 'dts:x' in description
        or 'dts-x' in description
        or 'dts_hd_ma_x' in description
    )


def _is_immersive_audio_track(
        track: dict[str, object],
        profile: object = '',
) -> bool:
    properties = track.get('properties') if isinstance(track.get('properties'), dict) else {}
    return is_immersive_audio_codec(
        track.get('codec'),
        profile,
        properties.get('track_name'),
    )


def probe_audio_streams(ffprobe: str, media_path: str) -> list[tuple[str, float]]:
    # A Matroska container can outlast an individual track by minutes. Use only
    # that stream's duration or DURATION tag when reporting a source shortfall.
    result = run_command(
        [ffprobe, '-v', 'error', '-select_streams', 'a', '-show_entries',
         'stream=profile,duration:stream_tags=DURATION', '-of', 'json', media_path],
        capture_output=True, text=True, encoding='utf-8', errors='ignore',
    )
    data = {} if result.returncode else json.loads(result.stdout)
    streams = data.get('streams', []) if isinstance(data, dict) else []
    if not streams or not isinstance(streams, list) or not all(isinstance(s, dict) for s in streams):
        raise RuntimeError(translate_text('Could not probe audio duration: {path}').format(path=media_path))
    audio = []
    for stream in streams:
        duration = (parse_time_to_seconds(stream.get('duration'))
                    or parse_time_to_seconds((stream.get('tags') or {}).get('DURATION')))
        audio.append((str(stream.get('profile') or ''), duration if math.isfinite(duration) and duration > 0 else 0.0))
    return audio


def probe_audio_stream(
        ffprobe: str,
        media_path: str,
        stream_selector: str = 'a:0',
) -> tuple[str, float]:
    """Return the selected audio profile and duration in seconds."""
    result = run_command(
        [
            ffprobe,
            '-v',
            'error',
            '-select_streams',
            stream_selector,
            '-show_entries',
            'stream=profile,duration:format=duration',
            '-of',
            'json',
            media_path,
        ],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='ignore',
    )
    try:
        payload = json.loads(result.stdout or '{}')
        streams = payload.get('streams') or []
        stream = streams[0] if streams and isinstance(streams[0], dict) else {}
        profile = str(stream.get('profile') or '')
        raw_duration = stream.get('duration')
        if raw_duration in (None, '', 'N/A'):
            raw_duration = (payload.get('format') or {}).get('duration')
        duration = float(raw_duration)
    except (TypeError, ValueError, json.JSONDecodeError, AttributeError, IndexError):
        duration = 0.0
        profile = ''
    if result.returncode != 0 or not math.isfinite(duration) or duration <= 0:
        raise RuntimeError(
            translate_text('Could not probe audio duration: {path}').format(path=media_path)
        )
    return profile, duration


@lru_cache(maxsize=16)
def _probe_aac_encoder(encoder: str, path: str, size: int, modified: int) -> None:
    """Cache successful probes for the exact binary shared by rows and intervals."""
    native = encoder == 'ffmpeg'
    try:
        result = run_command(
            [path, '-h', 'encoder=aac'] if native else [path, '--check'],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=5, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        output = (result.stdout or '') + '\n' + (result.stderr or '')
        if not result.returncode:
            if native:
                match = re.search(r'(?m)^ffmpeg version n?(\d+)\.(\d+)(?=[.\s+\-]|$)', output)
                if match and tuple(map(int, match.groups())) >= (9, 1) and re.search(r'(?m)^Encoder aac \[', output):
                    return
            elif re.search(r'CoreAudioToolbox\s+\d+', output):
                return
    except (OSError, subprocess.TimeoutExpired):
        pass
    if native:
        raise ValueError(translate_text(
            'Native AAC requires FFmpeg 9.1 or later with the aac encoder enabled. Check {path}.'
        ).format(path=path))
    raise ValueError(translate_text(
        'qaac could not load Apple CoreAudioToolbox. Check {path} or run Windows desktop setup.'
    ).format(path=path))


def require_aac_encoder(encoder: str, *, refresh: bool = False) -> str:
    if encoder == 'fdkaac':
        return require_tool_path('FDK_AAC_PATH')
    if encoder == 'qaac':
        if sys.platform != 'win32':
            raise ValueError(translate_text('qaac is available only on Windows.'))
        path = require_tool_path('QAAC_PATH')
    elif encoder == 'ffmpeg':
        path = require_tool_path('FFMPEG_PATH')
    else:
        raise ValueError(translate_text('Unknown AAC encoder: {encoder}').format(encoder=encoder))
    info = os.stat(path)
    if refresh:
        _probe_aac_encoder.cache_clear()
    _probe_aac_encoder(encoder, path, info.st_size, info.st_mtime_ns)
    return path


def _encode_external_aac(
        ffmpeg: str,
        encoder: str,
        wave64_path: str,
        output_path: str,
        options: list[str],
) -> bool:
    """Stream Wave64 as 24-bit WAV, including inputs larger than the RIFF size limit."""
    decoder = run_command(
        [ffmpeg, '-nostdin', '-v', 'error', '-i', wave64_path, '-map', '0:a:0',
         '-c:a', 'pcm_s24le', '-f', 'wav', '-'],
        wait=False,
        stdout=subprocess.PIPE,
        log_template='Audio command: {command}',
    )
    try:
        process = run_command(
            [encoder, *options, '-o', output_path, '-'],
            wait=False,
            stdin=decoder.stdout,
            log_template='Audio command: {command}',
        )
    except Exception:
        decoder.terminate()
        decoder.wait()
        raise
    if decoder.stdout is not None:
        decoder.stdout.close()
    encoder_return_code = process.wait()
    decoder_return_code = decoder.wait()
    return bool(
        decoder_return_code == 0
        and encoder_return_code == 0
        and os.path.isfile(output_path)
        and os.path.getsize(output_path) > 0
    )


def validate_audio_cleanup_tools() -> None:
    """Require the decoder used by automatic audio cleanup."""
    require_tool_path("FFMPEG_PATH")


def _extract_selected_audio_tracks(
        ffmpeg: str,
        source_path: str,
        work_folder: str,
        audio_index_by_track: dict[int, int],
        selected_audio: tuple[int, ...],
        *,
        audio_timeline_by_track: Optional[
            dict[int, tuple[tuple[float, float], ...]]
        ] = None,
        detect_timeline_gaps: bool = False,
) -> dict[int, tuple[_ExtractedAudioRun, ...]]:
    """Decode all selected intervals together, then retry failed logical tracks."""
    if not selected_audio:
        return {}
    if not ffmpeg:
        raise FileNotFoundError(translate_text('ffmpeg executable does not exist'))

    normalized_timeline_by_track: dict[int, tuple[tuple[float, float], ...]] = {}
    for raw_track_id, raw_runs in (audio_timeline_by_track or {}).items():
        track_id = int(raw_track_id)
        normalized_runs: list[tuple[float, float]] = []
        previous_end = -1.0
        for raw_start, raw_duration in raw_runs:
            start = float(raw_start)
            duration = float(raw_duration)
            if (
                    not math.isfinite(start)
                    or not math.isfinite(duration)
                    or start < 0
                    or duration <= 0
                    or start + 0.0005 < previous_end
            ):
                raise ValueError(
                    translate_text(
                        'Invalid audio timeline for track {track}: {path}'
                    ).format(track=track_id, path=source_path)
                )
            normalized_runs.append((start, duration))
            previous_end = start + duration
        if normalized_runs:
            normalized_timeline_by_track[track_id] = tuple(normalized_runs)

    extracted_audio_by_track: dict[int, tuple[_ExtractedAudioRun, ...]] = {}
    for track_id in selected_audio:
        if track_id not in audio_index_by_track:
            raise ValueError(
                translate_text('Selected audio track is missing from: {path}').format(
                    path=source_path
                )
            )
        timeline_runs = normalized_timeline_by_track.get(track_id)
        if timeline_runs:
            extracted_audio_by_track[track_id] = tuple(
                _ExtractedAudioRun(
                    timeline_start_seconds=start,
                    timeline_duration_seconds=duration,
                    wave64_path=os.path.join(
                        work_folder,
                        f'track-{track_id}-run-{run_index:03d}.w64',
                    ),
                )
                for run_index, (start, duration) in enumerate(timeline_runs)
            )
        else:
            extracted_audio_by_track[track_id] = (
                _ExtractedAudioRun(
                    timeline_start_seconds=0.0,
                    timeline_duration_seconds=None,
                    wave64_path=os.path.join(work_folder, f'track-{track_id}.w64'),
                ),
            )

    def extraction_command(track_ids: tuple[int, ...]) -> list[str]:
        command = [ffmpeg, '-y', '-v', 'error', '-nostats']
        uses_copyts = any(
                run.timeline_duration_seconds is not None
                for track_id in track_ids
                for run in extracted_audio_by_track[track_id]
        ) or detect_timeline_gaps
        if uses_copyts:
            command.append('-copyts')
        command.extend(['-i', source_path])
        for track_id in track_ids:
            for run in extracted_audio_by_track[track_id]:
                command.extend(['-map', f'0:a:{audio_index_by_track[track_id]}'])
                if run.timeline_duration_seconds is not None:
                    command.extend([
                        '-af',
                        (
                            f'atrim=start={run.timeline_start_seconds:.9f}:'
                            f'duration={run.timeline_duration_seconds:.9f},'
                            'asetpts=N/SR/TB'
                        ),
                    ])
                elif detect_timeline_gaps:
                    # A shared stderr log can interleave frames from parallel filters.
                    # Keep input timestamps separate while writing continuous PCM.
                    command.extend([
                        '-af', 'asetpts=N/SR/TB',
                        '-stats_enc_pre', run.wave64_path + '.timing',
                        '-stats_enc_pre_fmt', '{ptsi} {tbi} {samp}',
                    ])
                elif uses_copyts:
                    # ``-copyts`` is input-global. Reset the timestamps for a
                    # continuous output that shares this batch with sparse
                    # outputs, otherwise Wave64 can contain almost no PCM even
                    # though FFmpeg exits successfully.
                    command.extend(['-af', 'asetpts=N/SR/TB'])
                command.extend([
                    '-c:a',
                    'pcm_s32le',
                    '-f',
                    'w64',
                    run.wave64_path,
                ])
        return command

    def read_intervals(run: _ExtractedAudioRun) -> tuple[tuple[float, float, int, int], ...]:
        pcm = run.pcm
        rate = pcm.samplerate
        intervals = []
        end = -math.inf
        samples = 0
        timing = run.wave64_path + '.timing'
        error = translate_text('Could not detect audio timeline: {path}').format(path=source_path)
        with open(timing, encoding='ascii') as stream:
            for line in stream:
                pts, timebase, size = line.split()
                numerator, denominator = map(int, timebase.split('/'))
                count = int(size)
                if numerator <= 0 or denominator <= 0 or count <= 0:
                    raise RuntimeError(error)
                at = int(pts) * numerator / denominator
                if at < end - 0.05:
                    raise RuntimeError(error)
                # Matroska timestamps normally round to milliseconds.
                if at > end + 0.0021:
                    intervals.append((at, samples, count))
                else:
                    start, offset, previous = intervals[-1]
                    intervals[-1] = (start, offset, previous + count)
                samples += count
                end = max(end, at + count / rate)
        os.remove(timing)
        if samples != pcm.frames:
            raise RuntimeError(error)
        return tuple((start, count / rate, offset, count) for start, offset, count in intervals)

    def materialize_detected_runs(
            track_id: int,
            detected_runs: tuple[tuple[float, float, int, int], ...],
    ) -> tuple[_ExtractedAudioRun, ...]:
        original_path = extracted_audio_by_track[track_id][0].wave64_path
        if len(detected_runs) == 1:
            start, duration, *_ = detected_runs[0]
            return (_ExtractedAudioRun(start, duration, original_path),)
        command = [ffmpeg, '-y', '-i', original_path]
        result_runs: list[_ExtractedAudioRun] = []
        for run_index, (start, duration, pcm_start, sample_count) in enumerate(detected_runs):
            run_path = os.path.join(
                work_folder, f'track-{track_id}-run-{run_index:03d}.w64'
            )
            command.extend([
                '-map', '0:a:0',
                '-af', (
                    f'atrim=start_sample={pcm_start}:end_sample={pcm_start + sample_count},'
                    'asetpts=N/SR/TB'
                ),
                '-c:a', 'pcm_s32le', '-f', 'w64', run_path,
            ])
            result_runs.append(_ExtractedAudioRun(start, duration, run_path))
        split_result = run_command(
            command,
            log_template='Audio extraction command: {command}',
        )
        if split_result.returncode != 0 or not all(
                os.path.isfile(run.wave64_path) and os.path.getsize(run.wave64_path) > 0
                for run in result_runs):
            raise RuntimeError(
                translate_text('Audio extraction failed for track {track}: {path}').format(
                    track=track_id, path=source_path,
                )
            )
        os.remove(original_path)
        return tuple(result_runs)

    def run_extraction(track_ids: tuple[int, ...]) -> dict[int, tuple[_ExtractedAudioRun, ...]]:
        result = run_command(
            extraction_command(track_ids),
            log_template='Audio extraction command: {command}',
        )
        if result.returncode or not all(
                os.path.isfile(run.wave64_path) and os.path.getsize(run.wave64_path) > 104
                for track_id in track_ids for run in extracted_audio_by_track[track_id]
        ):
            raise RuntimeError(
                translate_text('Audio extraction failed for track {track}: {path}').format(
                    track=','.join(str(track_id) for track_id in track_ids), path=source_path,
                )
            )
        # Preserve the original extraction plan for retries if any track fails.
        outputs = {track_id: extracted_audio_by_track[track_id] for track_id in track_ids}
        if detect_timeline_gaps:
            for track_id, runs in outputs.items():
                if runs[0].timeline_duration_seconds is None:
                    outputs[track_id] = materialize_detected_runs(track_id, read_intervals(runs[0]))
        return outputs

    try:
        return run_extraction(selected_audio)
    except (OSError, RuntimeError, ValueError) as error:
        batch_error = error

    print(
        translate_text(
            'Batch audio extraction failed; retrying each track: {path} ({error})'
        ).format(path=source_path, error=batch_error),
        flush=True,
    )
    for extracted_runs in extracted_audio_by_track.values():
        for extracted_run in extracted_runs:
            if os.path.isfile(extracted_run.wave64_path):
                os.remove(extracted_run.wave64_path)

    recovered_audio_by_track: dict[int, tuple[_ExtractedAudioRun, ...]] = {}
    for track_id, extracted_runs in extracted_audio_by_track.items():
        try:
            recovered_audio_by_track.update(run_extraction((track_id,)))
            continue
        except (OSError, RuntimeError, ValueError) as error:
            track_error = error
        for extracted_run in extracted_runs:
            if os.path.isfile(extracted_run.wave64_path):
                os.remove(extracted_run.wave64_path)
        print(
            translate_text(
                'Audio extraction failed for track {track}; keeping the original: {path} ({error})'
            ).format(track=track_id, path=source_path, error=track_error),
            flush=True,
        )
    return recovered_audio_by_track


def _encode_wave64_to_flac(
        ffmpeg: str,
        flac_encoder: str,
        wave64_path: str,
        output_path: str,
        wave64_bit_depth: int,
        effective_bit_depth: int,
        audio_encoding: AudioEncodingSettings,
) -> bool:
    """Encode one Wave64 interval at the logical track's effective depth."""
    if effective_bit_depth <= 16:
        effective_bit_depth = 16
    elif effective_bit_depth <= 24:
        effective_bit_depth = 24
    else:
        effective_bit_depth = 32

    # A direct FLAC input keeps the configured reference-encoder path when the
    # Wave64 container already has the desired nominal depth. When down-packing
    # zero padding, FFmpeg writes the intended 16- or 24-bit FLAC directly.
    if flac_encoder and effective_bit_depth == wave64_bit_depth:
        try:
            flac_succeeded = run_command([
                flac_encoder,
                f'-{audio_encoding.flac_compression_level}',
                *([f'--blocksize={audio_encoding.flac_block_size}'] if audio_encoding.flac_block_size else []),
                '-j',
                str(os.cpu_count() or 1),
                '-f',
                '-o',
                output_path,
                wave64_path,
            ], log_template='Audio command: {command}').returncode == 0 and (
                os.path.isfile(output_path) and os.path.getsize(output_path) > 0
            )
        except OSError:
            flac_succeeded = False
        if flac_succeeded:
            return True
        if os.path.isfile(output_path):
            os.remove(output_path)

    # This FFmpeg build writes s32 FLAC as 24-bit. A genuinely effective
    # 32-bit stream therefore requires the reference FLAC encoder.
    if effective_bit_depth == 32:
        return False
    conversion_command = [
        ffmpeg,
        '-y',
        '-i',
        wave64_path,
        '-map',
        '0:a:0',
        '-c:a',
        'flac',
    ]
    if effective_bit_depth == 16:
        conversion_command.extend(['-sample_fmt', 's16'])
    else:
        conversion_command.extend([
            '-sample_fmt',
            's32',
            '-bits_per_raw_sample',
            '24',
        ])
    if audio_encoding.flac_block_size:
        conversion_command.extend(['-frame_size', str(audio_encoding.flac_block_size)])
    conversion_command.extend([
        '-compression_level',
        str(audio_encoding.ffmpeg_flac_compression_level),
        output_path,
    ])
    try:
        return run_command(
            conversion_command,
            log_template='Audio command: {command}',
        ).returncode == 0 and (
            os.path.isfile(output_path) and os.path.getsize(output_path) > 0
        )
    except OSError:
        return False


def _encode_wave64_to_codec(
        ffmpeg: str,
        flac_encoder: str,
        wave64_path: str,
        output_path: str,
        target_codec: str,
        channel_count: int,
        wave64_bit_depth: int,
        effective_bit_depth: int,
        audio_encoding: AudioEncodingSettings,
) -> bool:
    """Encode one decoded interval with the selected logical-track codec."""
    if target_codec == 'flac':
        return _encode_wave64_to_flac(
            ffmpeg,
            flac_encoder,
            wave64_path,
            output_path,
            wave64_bit_depth,
            effective_bit_depth,
            audio_encoding,
        )
    if target_codec == 'aac':
        encoder = audio_encoding.aac_encoder
        executable = require_aac_encoder(encoder)
        bitrate = audio_encoding.aac_bitrate(channel_count)
        # Standalone M4A players apply the encoder's priming metadata. With
        # mkvmerge 104 an unadjusted qaac input loses 960 leading samples and
        # FFmpeg's negative-PTS AAC packet adds 1024 samples to every interval.
        if encoder == 'qaac':
            options = ['--ignorelength', '-c', str(bitrate), '-q', '2']
            if not audio_encoding.standalone_m4a:
                options.append('--no-delay')
            return _encode_external_aac(ffmpeg, executable, wave64_path, output_path, options)
        if encoder == 'fdkaac':
            return _encode_external_aac(
                ffmpeg, executable, wave64_path, output_path, ['-I', '-b', str(bitrate * 1000)],
            )
        options = ['-c:a', 'aac', '-profile:a', 'aac_low', '-b:a', f'{bitrate}k']
        if not audio_encoding.standalone_m4a:
            # Use only the packet drop expression. Keep every payload byte intact.
            options.extend(['-bsf:a', r'noise=amount=0:drop=lt(pts\,0)'])
    else:
        options = ['-c:a', 'libopus']
        if channel_count > 2:
            options.extend(['-mapping_family', '1'])
        bitrate = (
            f'{audio_encoding.opus_bitrate_kbps}k'
            if audio_encoding.opus_bitrate_kbps
            else ('128k' if channel_count <= 2 else '256k')
        )
        options.extend(['-b:a', bitrate])
    result = run_command(
        [ffmpeg, '-nostdin', '-n', '-i', wave64_path, '-map', '0:a:0', *options, output_path],
        log_template='Audio command: {command}',
    )
    return result.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0


def _encode_audio_intervals(
        extracted_runs: tuple[_ExtractedAudioRun, ...], target_codec: str, channel_count: int,
        wave64_bit_depth: int, effective_bit_depth: int, audio_encoding: AudioEncodingSettings,
        work_folder: str, track_id: int, source_path: str,
) -> list[str]:
    converted_paths = []
    ffmpeg = tool_path("FFMPEG_PATH")
    flac_encoder = tool_path("FLAC_PATH")
    extension = {
        'flac': '.flac',
        'aac': '.m4a',
        'opus': '.opus',
    }[target_codec]
    for run_index, extracted_run in enumerate(extracted_runs):
        converted_path = os.path.join(
            work_folder,
            f'track-{track_id}-run-{run_index:03d}{extension}',
        )
        converted_paths.append(converted_path)
        if not _encode_wave64_to_codec(
                ffmpeg,
                flac_encoder,
                extracted_run.wave64_path,
                converted_path,
                target_codec,
                extracted_run.pcm.channels if target_codec == 'aac' else channel_count,
                wave64_bit_depth,
                effective_bit_depth,
                audio_encoding,
        ):
            raise RuntimeError(
                translate_text(
                    'Audio conversion failed for track {track}: {path}'
                ).format(track=track_id, path=source_path)
            )

    return converted_paths


def _mux_converted_audio_runs(
        mkvmerge: str,
        ffprobe: str,
        track_id: int,
        extracted_runs: tuple[_ExtractedAudioRun, ...],
        converted_paths: tuple[str, ...],
        output_path: str,
) -> tuple[str, Optional[int]]:
    """Append encoded runs once, preserving authored gaps without silence."""
    explicit_timeline = all(
        run.timeline_duration_seconds is not None for run in extracted_runs
    )
    if not explicit_timeline:
        return converted_paths[0], None
    initial_delay_ms = int(round(extracted_runs[0].timeline_start_seconds * 1000.0))
    if len(extracted_runs) == 1:
        return converted_paths[0], initial_delay_ms

    # Ogg Opus has a stream duration that includes pre-skip. Appending the
    # original streams avoids a separate MKA per interval and keeps that delay
    # in the spacing calculation. AAC needs its MP4 edit list applied first.
    inputs = list(converted_paths)
    output_root = os.path.splitext(output_path)[0]
    for index, path in enumerate(converted_paths):
        if not path.lower().endswith('.m4a'):
            continue
        wrapped = f'{output_root}-run-{index:03d}.mka'
        result = run_command(
            [mkvmerge, '-o', wrapped, '-D', '-a', '0', '-S', path],
            log_template='Audio timeline mux command: {command}',
        )
        if result.returncode not in (0, 1) or not os.path.isfile(wrapped) or not os.path.getsize(wrapped):
            raise RuntimeError(translate_text('Audio timeline mux failed for track {track}').format(track=track_id))
        inputs[index] = wrapped

    append_mappings = [
        f'{run_index}:0:{run_index - 1}:0'
        for run_index in range(1, len(extracted_runs))
    ]
    command = [mkvmerge]
    ui_language = mkvtoolnix_ui_language_arg().strip()
    if ui_language:
        command.extend(ui_language.split())
    command.extend([
        '--append-mode',
        'track',
        '--append-to',
        ','.join(append_mappings),
        '--track-order',
        '0:0',
        '-o',
        output_path,
    ])
    # mkvmerge accepts integer millisecond shifts. Round the cumulative
    # offset once per join so sub-millisecond errors do not accumulate.
    elapsed = 0.0
    applied_ms = 0
    for index, (run, path) in enumerate(zip(extracted_runs, inputs, strict=True)):
        if index:
            command.append('+')
            elapsed += probe_audio_stream(ffprobe, inputs[index - 1])[1]
            total_ms = round((run.timeline_start_seconds - extracted_runs[0].timeline_start_seconds - elapsed) * 1000)
            if total_ms != applied_ms:
                command.extend(['--sync', f'0:{total_ms - applied_ms}'])
            applied_ms = total_ms
        command.extend(['-D', '-a', '0', '-S', path])
    result = run_command(command, log_template='Audio timeline mux command: {command}')
    if result.returncode not in (0, 1) or not (
            os.path.isfile(output_path) and os.path.getsize(output_path) > 0
    ):
        raise RuntimeError(
            translate_text('Audio timeline mux failed for track {track}').format(
                track=track_id
            )
        )
    return output_path, initial_delay_ms


def _encode_sparse_flac_timeline(ffmpeg, runs, output, depth, settings):
    """Use one FLAC stream. Keep block boundaries at the starts of authored gaps."""
    if depth > 24:
        raise RuntimeError(translate_text('Sparse 32-bit FLAC timelines are not supported by FFmpeg'))
    rate = runs[0].pcm.samplerate
    if any((r.pcm.samplerate, r.pcm.channels) != (rate, runs[0].pcm.channels) for r in runs):
        raise RuntimeError(translate_text('Sparse FLAC timeline encoding failed'))
    # Independent FLAC encoders restart frame numbers and write conflicting STREAMINFO.
    # A fixed block may end short only at EOF. Choose a divisor of every earlier run.
    common = math.gcd(*(r.pcm.frames for r in runs[:-1]))
    block = next((n for n in range(min(common, 4608), 15, -1) if common % n == 0), None)
    if not block:
        raise RuntimeError(translate_text('No common FLAC block size preserves all audio gaps.'))
    command = [ffmpeg, '-nostdin', '-v', 'error', '-n']
    for run in runs:
        command.extend(['-i', run.wave64_path])
    inputs = ''.join(f'[{i}:a]' for i in range(len(runs)))
    offsets = []
    samples = offset = 0
    for previous, current in zip(runs, runs[1:]):
        samples += previous.pcm.frames
        start = round((current.timeline_start_seconds - runs[0].timeline_start_seconds) * rate)
        offsets.append(f'gte(N\\,{samples})*({start - samples - offset})')
        offset = start - samples
    graph = (f'{inputs}concat=n={len(runs)}:v=0:a=1,asetnsamples=n={block}:p=0,'
             f'asettb=1/{rate},asetpts=N+{"+".join(offsets)}[audio]')
    command.extend(['-filter_complex', graph, '-map', '[audio]', '-c:a', 'flac', '-frame_size', str(block)])
    command.extend(['-sample_fmt', 's16'] if depth <= 16 else ['-sample_fmt', 's32', '-bits_per_raw_sample', '24'])
    command.extend(['-compression_level', str(settings.ffmpeg_flac_compression_level), output])
    result = run_command(command, log_template='Audio command: {command}')
    if result.returncode or not os.path.isfile(output) or not os.path.getsize(output):
        raise RuntimeError(translate_text('Sparse FLAC timeline encoding failed'))
    return output, round(runs[0].timeline_start_seconds * 1000)


def _sparse_counts(ffprobe, path, runs, codec, track_id):
    """Count decoded samples and verify run placement without materializing another PCM copy."""
    command = [ffprobe, '-v', 'error', '-select_streams', 'a:0', '-show_entries',
               'frame=pts_time,nb_samples:stream=sample_rate,channels', '-of', 'compact=p=1:nk=1', path]
    error = translate_text('Invalid audio timeline for track {track}: {path}').format(track=track_id, path=path)
    # A feature-length file can contain millions of small FLAC blocks.
    with tempfile.TemporaryFile() as frames:
        result = run_command(command, stdout=frames, stderr=subprocess.PIPE)
        if result.returncode or result.stderr:
            raise RuntimeError(error)
        frames.seek(max(0, frames.tell() - 1024))
        stream = next((line for line in frames if line.startswith(b'stream|')), None)
        if not stream:
            raise RuntimeError(error)
        rate, channels = map(int, stream.split(b'|')[1:3])
        if rate <= 0 or channels <= 0:
            raise RuntimeError(error)
        frames.seek(0)
        counts, start, end = [], 0.0, 0.0
        for line in frames:
            if not line.startswith(b'frame|'):
                continue
            stamp, size = line.split(b'|')[1:3]
            at, samples = float(stamp), int(size)
            # Matroska normally rounds presentation timestamps to milliseconds.
            if not counts or at - end > 0.0021:
                i = len(counts)
                if i >= len(runs):
                    raise RuntimeError(error)
                start = runs[i].timeline_start_seconds - runs[0].timeline_start_seconds
                if abs(at - start) > (0.0011 if codec == 'flac' else 0.05):
                    raise RuntimeError(error)
                counts.append(0)
            if samples <= 0 or (codec == 'flac' and abs(at - start - counts[-1] / rate) > 0.0011):
                raise RuntimeError(error)
            counts[-1] += samples
            end = at + samples / rate
    if len(counts) != len(runs):
        raise RuntimeError(error)
    return [(count, rate, channels) for count in counts]


def _flac_streaminfo(path: str) -> tuple[int, int, int]:
    """Read the exact sample count, rate and channels from a native FLAC encoder output."""
    # The packaged libsndfile can read Wave64 even when built without FLAC support.
    with open(path, 'rb') as stream:
        header = stream.read(42)
    if (len(header) != 42 or header[:4] != b'fLaC' or header[4] & 0x7f
            or int.from_bytes(header[5:8], 'big') != 34):
        raise ValueError(translate_text('Could not probe audio duration: {path}').format(path=path))
    # STREAMINFO packs rate (20), channels minus one (3), depth minus one (5)
    # and the per-channel sample count (36) into a single big-endian field.
    fields = int.from_bytes(header[18:26], 'big')
    return fields & ((1 << 36) - 1), fields >> 44, ((fields >> 41) & 7) + 1


def _convert_audio_runs(
        ffmpeg: str, ffprobe: str, mkvmerge: str, track_id: int,
        runs: tuple[_ExtractedAudioRun, ...], codec: str, channels: int, wave_depth: int,
        settings: AudioEncodingSettings, work: str, source: str, source_duration: float | None = None,
        warning: Callable[[str], None] | None = None,
) -> tuple[str, str, int | None] | None:
    """Report pre-encode loss separately and replace a logical track only as a whole."""
    def report(message):
        print(message, flush=True)
        if warning:
            warning(message)

    # Discard authored gaps when measuring the source. Encoders only receive actual PCM.
    expected = [r.timeline_duration_seconds or 0 for r in runs]
    if len(runs) == 1 and source_duration and runs[0].timeline_start_seconds < 0.0011:
        expected = [source_duration]
    short = max(want - r.pcm.duration for want, r in zip(expected, runs))
    if short > 0.1:
        report(translate_text('Decoded audio track {track} is up to {loss:.3f} seconds short before conversion: {path}')
               .format(track=track_id, loss=short, path=source))
    depth = wave_depth
    if codec == 'flac':
        effective = max(get_effective_bit_depth(r.wave64_path, wave_depth) for r in runs)
        depth = 16 if effective <= 16 else 24 if effective <= 24 else 32
    sparse = len(runs) > 1
    timeline = os.path.join(work, f'track-{track_id}-timeline.mka')
    if sparse and codec == 'flac':
        path, delay = _encode_sparse_flac_timeline(ffmpeg, runs, timeline, depth, settings)
    else:
        paths = tuple(_encode_audio_intervals(
            runs, codec, channels, wave_depth, depth, settings, work, track_id, source,
        ))
        path, delay = _mux_converted_audio_runs(mkvmerge, ffprobe, track_id, runs, paths, timeline)
    if sparse:
        actual = _sparse_counts(ffprobe, path, runs, codec, track_id)
    elif codec == 'flac':
        actual = [_flac_streaminfo(path)]
    if codec == 'flac':
        for i, (run, result) in enumerate(zip(runs, actual, strict=True), 1):
            pcm = run.pcm
            if result != (pcm.frames, pcm.samplerate, pcm.channels):
                report(translate_text(
                    'FLAC mismatch on track {track}, interval {index}. Expected {before}, got {after} '
                    '(samples per channel, Hz, channels). Keeping the original: {path}'
                ).format(track=track_id, index=i, before=(pcm.frames, pcm.samplerate, pcm.channels),
                         after=result, path=source))
                return None
    else:
        durations = [n / hz for n, hz, _ in actual] if sparse else [probe_audio_stream(ffprobe, path)[1]]
        loss = max(round(r.pcm.duration - value, 6) for r, value in zip(runs, durations, strict=True))
        threshold = settings.duration_loss_fallback_threshold_seconds
        if loss > threshold:
            report(translate_text(
                'Audio track {track} is {loss:.3f} seconds shorter than the decoded PCM. '
                'Keeping the original because the threshold is {threshold:.3f} seconds: {path}'
            ).format(track=track_id, loss=loss, threshold=threshold, path=source))
            return None
        if loss > 0.1:
            report(translate_text('Converted audio track {track} is {loss:.3f} seconds shorter than the decoded PCM: {path}')
                   .format(track=track_id, loss=loss, path=source))
    return path, codec, delay


def _analyze_audio_track(
        ffmpeg: str,
        extracted_audio: str,
        source_path: str,
        track_id: int,
        *,
        settings: AudioEncodingSettings,
        inputs: list[str] | None = None,
        wave64_output: str = '',
        cancel_event=None,
        diagnostics: Callable[[str, int], None] | None = None,
) -> tuple[float, str]:
    """Run only the requested checks, optionally writing decoded PCM in the same pass."""
    wave = ['-map', '0:a:0', '-c:a', 'pcm_s24le', '-f', 'w64', wave64_output] if wave64_output else []
    logging = ['-loglevel', 'repeat+level+info', '-stats_period', '0.1', '-progress', 'pipe:2'] if diagnostics else []
    volume = ['-af', 'volumedetect'] if settings.remove_silent_tracks else []
    output_args = (['-ar', '8000', '-c:a', 'pcm_s16le', '-f', 'hash', '-hash', 'sha256', '-']
                   if settings.remove_duplicate_tracks else ['-f', 'null', '-'])
    result = run_command(
        [
            ffmpeg, '-nostdin', '-hide_banner', '-nostats', '-n', *logging, *(inputs or ['-i', extracted_audio]), *wave,
            '-map', '0:a:0', *volume, *output_args,
        ],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='ignore',
        log_template='Audio analysis command: {command}', cancel_event=cancel_event,
    )
    if diagnostics:
        diagnostics(result.stderr or '', result.returncode)
    output = f'{result.stdout or ""}\n{result.stderr or ""}'
    volume_match = re.search(
        r'max_volume:\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB',
        output,
        flags=re.IGNORECASE,
    )
    fingerprint_match = re.search(r'\bSHA256=([0-9a-f]+)\b', output, flags=re.IGNORECASE)
    if (result.returncode or (settings.remove_silent_tracks and not volume_match)
            or (settings.remove_duplicate_tracks and not fingerprint_match)):
        raise RuntimeError(
            translate_text('Audio analysis failed for track {track}: {path}').format(
                track=track_id,
                path=source_path,
            )
        )
    return (float(volume_match[1]) if volume_match else 0.0, fingerprint_match[1].lower() if fingerprint_match else '')


def _minimum_timestamp_ns(properties: dict) -> int:
    try:
        return int(properties.get('minimum_timestamp') or 0)
    except (TypeError, ValueError):
        return 0


def _selected_audio_after_cleanup(
        ffmpeg: str,
        source_path: str,
        audio_tracks: list[dict[str, object]],
        selected_audio: tuple[int, ...],
        language_by_track: dict[int, str],
        extracted_audio_by_track: dict[int, tuple[_ExtractedAudioRun, ...]],
        settings: AudioEncodingSettings = AudioEncodingSettings(),
        *, delays_ms: dict[int, int] | None = None,
) -> list[int]:
    """Remove silent and timeline-identical duplicates in source order."""
    kept_audio: list[int] = []
    fingerprints: dict[
        tuple[str, int, tuple[tuple[float, float, str], ...]],
        list[tuple[int, str]],
    ] = {}
    for track in audio_tracks:
        track_id = int(track['id'])
        if track_id not in selected_audio:
            continue
        if not settings.cleanup_enabled or track_id not in extracted_audio_by_track:
            kept_audio.append(track_id)
            continue
        properties = track.get('properties') if isinstance(track.get('properties'), dict) else {}
        codec_id = str(properties.get('codec_id') or '').strip().upper()
        codec_name = str(track.get('codec') or '').strip().lower()
        extracted_runs = extracted_audio_by_track[track_id]
        try:
            analyses = [
                extracted_run.analysis or _analyze_audio_track(
                    ffmpeg,
                    extracted_run.wave64_path,
                    source_path,
                    track_id,
                    settings=settings,
                )
                for extracted_run in extracted_runs
            ]
        except (OSError, RuntimeError, ValueError) as error:
            extracted_audio_by_track.pop(track_id, None)
            kept_audio.append(track_id)
            print(
                translate_text(
                    'Audio extraction failed for track {track}; keeping the original: {path} ({error})'
                ).format(track=track_id, path=source_path, error=error),
                flush=True,
            )
            continue
        if settings.remove_silent_tracks and (maximum_volume := max(result[0] for result in analyses)) < -60.0:
            print(
                translate_text(
                    'Silent audio track {track} was removed ({level:.1f} dB): {path}'
                ).format(track=track_id, level=maximum_volume, path=source_path),
                flush=True,
            )
            continue
        if not settings.remove_duplicate_tracks:
            kept_audio.append(track_id)
            continue
        try:
            channel_count = int(properties.get('audio_channels') or 0)
        except (TypeError, ValueError):
            channel_count = 0
        language = language_by_track.get(track_id) or str(
                properties.get('language_ietf') or properties.get('language') or 'und')
        normalized_language = normalize_track_language(language)
        if codec_id in ('A_PCM/INT/LIT', 'A_PCM/INT/BIG'):
            codec_family = 'pcm'
        elif codec_id in ('A_TRUEHD', 'A_MLP'):
            codec_family = 'truehd'
        elif mkv_codec_id_is_dts_family(codec_id):
            codec_family = 'dts'
        else:
            codec_family = codec_id or codec_name
        # A continuous track omitted from the gap sidecar has no explicit run clock.
        # Compare the actual output time without changing the PCM extraction windows.
        offset = (delays_ms or {}).get(track_id, 0) / 1000
        if extracted_runs[0].timeline_duration_seconds is None:
            if properties.get('minimum_timestamp') is None:
                # Identical samples alone cannot prove that these tracks play at the same time.
                kept_audio.append(track_id)
                continue
            offset += _minimum_timestamp_ns(properties) / 1e9
        timeline_fingerprint = tuple(
            (
                round(extracted_run.timeline_start_seconds + offset, 6),
                round(float(extracted_run.timeline_duration_seconds or 0.0), 6),
                fingerprint,
            )
            for extracted_run, (_maximum_volume, fingerprint) in zip(
                extracted_runs, analyses
            )
        )
        fingerprint_key = (codec_family, channel_count, timeline_fingerprint)
        duplicate_track_id = next(
            (
                kept_track_id
                for kept_track_id, kept_language in fingerprints.get(fingerprint_key, ())
                if (
                    normalized_language == 'und'
                    or kept_language == 'und'
                    or normalized_language == kept_language
                )
            ),
            None,
        )
        if duplicate_track_id is not None:
            print(
                translate_text(
                    'Duplicate audio track {track} was removed; keeping track {kept}: {path}'
                ).format(track=track_id, kept=duplicate_track_id, path=source_path),
                flush=True,
            )
            continue
        fingerprints.setdefault(fingerprint_key, []).append((track_id, normalized_language))
        kept_audio.append(track_id)
    return kept_audio


def validate_audio_conversion_tools(
        source_file: str,
        selected_audio_tracks: tuple[str, ...],
        audio_codec_choices: tuple[str, ...],
        settings: AudioEncodingSettings,
) -> None:
    """Check tools required by automatic cleanup and requested conversions."""
    if selected_audio_tracks == ():
        return
    tracks = _identify_tracks(source_file)
    if len(selected_audio_tracks) != len(audio_codec_choices):
        raise ValueError(
            translate_text('Audio codec choices do not match selected tracks: {path}').format(
                path=source_file
            )
        )
    audio_by_id = {
        int(track['id']): track
        for track in tracks
        if track.get('type') == 'audio' and 'id' in track
    }
    for raw_track_id in selected_audio_tracks:
        if int(raw_track_id) not in audio_by_id:
            raise ValueError(
                translate_text('Selected audio track is missing from: {path}').format(
                    path=source_file
                )
            )
    requires_aac = False
    requires_duration_probe = False
    for raw_track_id, raw_target_codec in zip(selected_audio_tracks, audio_codec_choices):
        track_id = int(raw_track_id)
        track = audio_by_id.get(track_id)
        target_codec = str(raw_target_codec).strip().lower()
        if target_codec not in ('flac', 'aac', 'opus'):
            raise ValueError(
                translate_text('Unsupported lossless audio codec: {codec}').format(
                    codec=target_codec
                )
            )
        properties = track.get('properties') if isinstance(track.get('properties'), dict) else {}
        codec_id = str(properties.get('codec_id') or '').strip().upper()
        conversion_candidate = (
            _is_lossless_audio_track(track)
            or mkv_codec_id_is_dts_family(codec_id)
        )
        if not conversion_candidate or (
                codec_id == 'A_FLAC' and target_codec == 'flac'
        ):
            continue
        if _is_immersive_audio_track(track):
            continue
        requires_duration_probe = True
        if target_codec == 'aac':
            requires_aac = True
    if settings.cleanup_enabled or requires_duration_probe:
        validate_audio_cleanup_tools()
    if requires_duration_probe:
        require_tool_path("FFPROBE_PATH")
    if requires_aac:
        require_aac_encoder(settings.aac_encoder)


def mux_with_audio_conversion(
        source_file: str,
        output_file: str,
        *,
        selected_audio_tracks: tuple[str, ...],
        selected_subtitle_tracks: tuple[str, ...],
        audio_codec_choices: tuple[str, ...],
        track_language_overrides: tuple[tuple[str, str], ...] = (),
        encoded_video_file: str = '',
        video_replacements: dict[int, str] | None = None,
        encoded_video_hdr: SourceColorMetadata | None = None,
        encoded_video_bt709: bool = False,
        video_timestamps_file: str = '',
        stereo_mode: int = 0,
        subtitle_file: str = '',
        subtitle_language: str = '',
        compress_pgs: bool = False,
        audio_encoding: AudioEncodingSettings = AudioEncodingSettings(),
        preserve_failure_artifacts: bool = False,
        progress_callback: Optional[Callable[[str], None]] = None,
        mux_progress: Callable[[int], None] | None = None,
        warning_callback: Callable[[str], None] | None = None,
        container_edits: ContainerEdits = ContainerEdits(),
        cancel_event=None,
        verify_mp4=None,
        mp4_source: str = '',
) -> str:
    """Clean selected Matroska tracks, convert requested audio, and mux atomically."""
    def report_progress(message_source: str, **values: object) -> None:
        if progress_callback is not None:
            progress_callback(translate_text(message_source).format(**values))

    source_path = os.path.abspath(os.path.normpath(source_file))
    output_path = os.path.abspath(os.path.normpath(output_file))
    if not os.path.isfile(source_path):
        raise FileNotFoundError(source_path)
    if os.path.exists(output_path):
        raise FileExistsError(
            translate_text('Output file already exists: {path}').format(path=output_path)
        )

    report_progress('Inspecting media tracks')
    source_info = {}
    tracks = _identify_tracks(source_path, metadata=source_info)
    track_by_id = {int(track['id']): track for track in tracks if 'id' in track}
    source_video = [int(track['id']) for track in tracks if track.get('type') == 'video']
    if encoded_video_file:
        if video_replacements is not None or len(source_video) != 1:
            raise ValueError(translate_text('Invalid MKV or MKA track layout: {path}').format(path=source_path))
        video_replacements = {source_video[0]: encoded_video_file}
    if video_replacements is not None and set(video_replacements).difference(source_video):
        raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=source_path))
    source_audio = [int(track['id']) for track in tracks if track.get('type') == 'audio']
    source_subtitles = [int(track['id']) for track in tracks if track.get('type') == 'subtitles']
    selected_audio = tuple(int(track_id) for track_id in selected_audio_tracks)
    selected_subtitles = tuple(int(track_id) for track_id in selected_subtitle_tracks)
    if any(track_id not in source_audio for track_id in selected_audio):
        raise ValueError(
            translate_text('Selected audio track is missing from: {path}').format(path=source_path)
        )
    if any(track_id not in source_subtitles for track_id in selected_subtitles):
        raise ValueError(
            translate_text('Selected subtitle track is missing from: {path}').format(path=source_path)
        )
    if len(selected_audio) != len(audio_codec_choices):
        raise ValueError(
            translate_text('Audio codec choices do not match selected tracks: {path}').format(
                path=source_path
            )
        )
    names = {int(tid): name for tid, name in container_edits.track_names}
    targets = {int(tid): ms for tid, ms in container_edits.track_delays_ms}
    reference_id = container_edits.reference_video_id
    if (names.keys() | targets.keys()) - track_by_id.keys() or (
            reference_id is not None and reference_id not in source_video):
        raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=source_path))

    def original_start(tid):
        props = track_by_id[tid]['properties']
        if props.get('minimum_timestamp') is None:
            selector = f'a:{source_audio.index(tid)}' if tid in source_audio else f'V:{source_video.index(tid)}'
            start = first_packet_ns(source_path, selector)
            if start is None:
                raise ValueError(translate_text('Cannot determine the start of track {track}: {path}').format(
                    track=tid, path=source_path))
            props['minimum_timestamp'] = start
        return _minimum_timestamp_ns(props)

    # Read the reference from the input even if the video is not being encoded.
    # Preserve its absolute PTS. Only move tracks whose relative delay was edited.
    if reference_id is None and source_video:
        reference_id = source_video[0]
    selected_video = source_video if video_replacements is None else list(video_replacements)
    delays = {}
    for tid, target in targets.items():
        if tid in selected_subtitles:
            delays[tid] = target
        elif tid in selected_video or tid in selected_audio:
            reference = original_start(reference_id) if reference_id is not None else 0
            delays[tid] = target - track_delay_ms(original_start(tid), reference, 1_000_000)
    codec_by_track = dict(zip(selected_audio, audio_codec_choices))
    language_by_track = {
        int(track_id): str(language).strip()
        for track_id, language in track_language_overrides
        if str(language).strip()
    }

    output_parent = os.path.dirname(output_path)
    os.makedirs(output_parent, exist_ok=True)
    work_folder = tempfile.mkdtemp(prefix='_audio_convert_', dir=output_parent)
    output_extension = os.path.splitext(output_path)[1] or '.mkv'
    mp4_output = output_extension.lower() == '.mp4'
    temporary_output = os.path.join(work_folder, 'result.mkv' if mp4_output else f'result{output_extension}')
    replacement_by_track: dict[int, tuple[str, str, Optional[int]]] = {}
    keep_work_folder = False
    try:
        ffmpeg = tool_path("FFMPEG_PATH")
        ffprobe = tool_path("FFPROBE_PATH")
        mkvmerge = tool_path("MKV_MERGE_PATH")
        if not mkvmerge:
            raise FileNotFoundError(translate_text('mkvmerge not found'))
        audio_tracks = [track for track in tracks if track.get('type') == 'audio']
        audio_index_by_track = {
            int(track['id']): audio_index
            for audio_index, track in enumerate(audio_tracks)
        }
        unsupported_codec = next(
            (
                str(codec).strip().lower()
                for codec in codec_by_track.values()
                if str(codec).strip().lower() not in ('flac', 'aac', 'opus')
            ),
            '',
        )
        if unsupported_codec:
            raise ValueError(
                translate_text('Unsupported lossless audio codec: {codec}').format(
                    codec=unsupported_codec
                )
            )

        potential_conversion_tracks: list[int] = []
        for track in audio_tracks:
            track_id = int(track['id'])
            if track_id not in selected_audio:
                continue
            target_codec = str(codec_by_track.get(track_id) or '').strip().lower()
            if not target_codec:
                continue
            properties = track.get('properties') \
                if isinstance(track.get('properties'), dict) else {}
            codec_id = str(properties.get('codec_id') or '').strip().upper()
            if codec_id == 'A_FLAC' and target_codec == 'flac':
                continue
            if (
                    _is_lossless_audio_track(track)
                    or mkv_codec_id_is_dts_family(codec_id)
            ):
                potential_conversion_tracks.append(track_id)

        audio_probe_by_track: dict[int, tuple[str, float]] = {}
        if potential_conversion_tracks:
            try:
                if not ffprobe:
                    raise FileNotFoundError(
                        translate_text('ffprobe executable does not exist')
                    )
                source_audio_probes = probe_audio_streams(ffprobe, source_path)
                if len(source_audio_probes) < len(audio_tracks):
                    raise RuntimeError(
                        translate_text('Could not probe audio duration: {path}').format(
                            path=source_path
                        )
                    )
                audio_probe_by_track = {
                    int(track['id']): source_audio_probes[audio_index]
                    for audio_index, track in enumerate(audio_tracks)
                }
            except (OSError, RuntimeError, ValueError) as error:
                print(
                    translate_text(
                        'Audio probing failed; skipping audio conversion: {path} ({error})'
                    ).format(path=source_path, error=error),
                    flush=True,
                )

        conversion_tracks: set[int] = set()
        for track in audio_tracks:
            track_id = int(track['id'])
            if track_id not in potential_conversion_tracks:
                continue
            if track_id not in audio_probe_by_track:
                continue
            profile, _ = audio_probe_by_track[track_id]
            if not _is_lossless_audio_track(track, profile):
                continue
            if _is_immersive_audio_track(track, profile):
                continue
            conversion_tracks.add(track_id)

        kept_audio = [track_id for track_id in source_audio if track_id in selected_audio]
        decode_tracks = selected_audio if audio_encoding.cleanup_enabled else tuple(
            track_id for track_id in selected_audio if track_id in conversion_tracks
        )
        extracted_audio_by_track = {}
        sidecar = load_audio_gap_sidecar(source_path, tracks) if decode_tracks or mp4_output else None
        if decode_tracks:
            if not ffmpeg:
                raise FileNotFoundError(translate_text('ffmpeg executable does not exist'))
            report_progress('Decoding selected audio tracks to Wave64')
            extracted_audio_by_track = _extract_selected_audio_tracks(
                ffmpeg,
                source_path,
                work_folder,
                audio_index_by_track,
                decode_tracks,
                audio_timeline_by_track=sidecar,
                detect_timeline_gaps=sidecar is None,
            )
            if audio_encoding.cleanup_enabled:
                report_progress(audio_encoding.cleanup_progress)
                kept_audio = _selected_audio_after_cleanup(
                    ffmpeg, source_path, audio_tracks, selected_audio, language_by_track,
                    extracted_audio_by_track, audio_encoding, delays_ms=delays,
                )
            conversion_tracks.intersection_update(extracted_audio_by_track)
        for track in audio_tracks:
            track_id = int(track['id'])
            if track_id not in kept_audio or track_id not in conversion_tracks:
                continue
            target_codec = str(codec_by_track.get(track_id) or '').strip().lower()
            properties = track.get('properties') if isinstance(track.get('properties'), dict) else {}
            extracted_runs = extracted_audio_by_track[track_id]
            try:
                report_progress(
                    'Converting audio track {track} to {codec}',
                    track=track_id,
                    codec=target_codec.upper(),
                )
                try:
                    channel_count = int(properties.get('audio_channels') or 2)
                except (TypeError, ValueError):
                    channel_count = 2
                replacement = _convert_audio_runs(
                    ffmpeg, ffprobe, mkvmerge, track_id, extracted_runs, target_codec, channel_count,
                    32, audio_encoding, work_folder, source_path, audio_probe_by_track[track_id][1], warning_callback,
                )
                if replacement:
                    replacement_by_track[track_id] = replacement
            except TaskCancelled:
                raise
            except (OSError, RuntimeError, ValueError) as error:
                message = translate_text(
                    'Audio conversion failed for track {track}; keeping the original: {path} ({error})'
                ).format(track=track_id, path=source_path, error=error)
                print(message, flush=True)
                if warning_callback:
                    warning_callback(message)

        # mkvmerge drops packets before zero. Shift the common origin only when a
        # selected track would cross it, keeping chapters and external cues aligned.
        selected_ids = set(selected_video) | set(kept_audio) | set(selected_subtitles)
        origin_ms = 0
        for tid, delta in delays.items():
            if delta >= 0 or tid not in selected_ids:
                continue
            props = track_by_id[tid].get('properties') or {}
            start = round(_minimum_timestamp_ns(props) / 1e6)
            if tid in replacement_by_track and replacement_by_track[tid][2] is not None:
                start = replacement_by_track[tid][2]
            elif props.get('minimum_timestamp') is None:
                selector = f's:{source_subtitles.index(tid)}'
                start = (first_packet_ns(source_path, selector) or 0) // 1_000_000
            origin_ms = max(origin_ms, -start - delta)

        input_arguments: list[str] = []
        chapters = container_edits.chapters
        if origin_ms and (source_info.get('chapters') if chapters is None else chapters.strip()):
            input_arguments.extend(['--chapter-sync', str(origin_ms)])
        if chapters is not None:
            input_arguments.append('--no-chapters')
            if chapters.strip():
                edited = Path(work_folder) / 'chapters.xml'
                edited.write_text(chapters, encoding='utf-8-sig')
                input_arguments += ['--chapters', str(edited)]
        if video_replacements is not None:
            input_arguments.append('-D')
        source_audio_to_keep = [
            track_id for track_id in kept_audio if track_id not in replacement_by_track
        ]
        input_arguments.extend(
            ['-a', ','.join(str(track_id) for track_id in source_audio_to_keep)]
            if source_audio_to_keep else ['-A']
        )
        input_arguments.extend(
            ['-s', ','.join(str(track_id) for track_id in selected_subtitles)]
            if selected_subtitles else ['-S']
        )
        for track_id in selected_subtitles:
            if (track_by_id[track_id].get('properties') or {}).get('codec_id') == 'S_HDMV/PGS':
                input_arguments.extend(pgs_compression_args(compress_pgs, track_id))
        for track_id, language in language_by_track.items():
            if track_id in track_by_id:
                input_arguments.extend(['--language', f'{track_id}:{language}'])
        copied = [*source_audio_to_keep, *selected_subtitles]
        if video_replacements is None:
            copied.extend(source_video)
        for tid in copied:
            if tid in names:
                input_arguments.extend(['--track-name', f'{tid}:{names[tid]}'])
            if shift := origin_ms + delays.get(tid, 0):
                input_arguments.extend(['--sync', f'{tid}:{shift}'])
        input_arguments.append(source_path)

        next_input_index = 1
        replacement_input: dict[int, int] = {}
        for track in tracks:
            track_id = int(track['id'])
            replacement = replacement_by_track.get(track_id)
            if not replacement:
                continue
            replacement_path, _target_codec, timeline_delay_ms = replacement
            properties = track.get('properties') if isinstance(track.get('properties'), dict) else {}
            language = language_by_track.get(track_id) or str(properties.get('language') or 'und')
            input_arguments.extend(['--language', f'0:{language}'])
            track_name = names.get(track_id, str(properties.get('track_name') or ''))
            if track_name or track_id in names:
                input_arguments.extend(['--track-name', f'0:{track_name}'])
            input_arguments.extend([
                '--default-track-flag',
                f'0:{"yes" if properties.get("default_track") else "no"}',
                '--forced-display-flag',
                f'0:{"yes" if properties.get("forced_track") else "no"}',
            ])
            delay_ms = (round(_minimum_timestamp_ns(properties) / 1e6)
                        if timeline_delay_ms is None else timeline_delay_ms)
            delay_ms += origin_ms + delays.get(track_id, 0)
            if delay_ms:
                input_arguments.extend(['--sync', f'0:{delay_ms}'])
            input_arguments.append(replacement_path)
            replacement_input[track_id] = next_input_index
            next_input_index += 1

        video_inputs = {}
        for video_id, video_file in (video_replacements or {}).items():
            encoded_path = os.path.abspath(os.path.normpath(video_file))
            if not os.path.isfile(encoded_path):
                raise FileNotFoundError(encoded_path)
            video_inputs[video_id] = next_input_index
            next_input_index += 1
            video_properties = track_by_id[video_id].get('properties') or {}
            video_language = language_by_track.get(video_id) or str(
                video_properties.get('language_ietf') or video_properties.get('language') or 'und')
            input_arguments.extend(['--language', f'0:{video_language}'])
            video_name = names.get(video_id, str(video_properties.get('track_name') or ''))
            if video_name or video_id in names:
                input_arguments.extend(['--track-name', f'0:{video_name}'])
            input_arguments.extend([
                '--default-track-flag',
                f'0:{"yes" if video_properties.get("default_track") else "no"}',
                '--forced-display-flag',
                f'0:{"yes" if video_properties.get("forced_track") else "no"}',
            ])
            shift_ms = origin_ms + delays.get(video_id, 0)
            if not encoded_video_file:
                # Staged MKVs already carry the original absolute timestamps.
                if shift_ms:
                    input_arguments.extend(['--sync', f'0:{shift_ms}'])
                input_arguments.extend(['-A', '-S', '-M', '--no-chapters', '--no-global-tags', encoded_path])
                continue
            if stereo_mode:
                input_arguments.extend(['--stereo-mode', f'0:{stereo_mode}'])
            if video_timestamps_file:
                # External timestamps take precedence over --sync. Change the
                # absolute frame starts and end boundary once, retaining VFR.
                if shift_ms:
                    timeline = VideoTimeline.read(video_timestamps_file)
                    video_timestamps_file = os.path.join(work_folder, 'shifted.timestamps.txt')
                    timeline.write_prefix(video_timestamps_file, len(timeline.timestamps_ns) - 1, shift_ms=shift_ms)
                input_arguments.extend(['--timestamps', f'0:{video_timestamps_file}'])
            else:
                shift_ms += round(_minimum_timestamp_ns(video_properties) / 1e6)
                if shift_ms:
                    input_arguments.extend(['--sync', f'0:{shift_ms}'])
            input_arguments.extend(matroska_static_hdr_arguments(encoded_video_hdr))
            if encoded_video_bt709:
                # Some hardware and custom encoders omit the VPy color properties in the bitstream.
                input_arguments.extend((
                    '--color-matrix-coefficients', '0:1', '--color-transfer-characteristics', '0:1',
                    '--color-primaries', '0:1', '--color-range', '0:1',
                ))
            input_arguments.append(encoded_path)

        external_subtitle_input = -1
        if subtitle_file:
            external_subtitle_path = os.path.abspath(os.path.normpath(subtitle_file))
            if not os.path.isfile(external_subtitle_path):
                raise FileNotFoundError(external_subtitle_path)
            external_subtitle_input = next_input_index
            if external_subtitle_path.lower().endswith('.sup'):
                input_arguments.extend(pgs_compression_args(compress_pgs))
            if origin_ms:
                input_arguments.extend(['--sync', f'0:{origin_ms}'])
            input_arguments.extend(['--language', f'0:{subtitle_language or "und"}', external_subtitle_path])

        track_order: list[str] = []
        expected_languages: list[str | None] = []
        for track in tracks:
            track_id = int(track['id'])
            track_type = str(track.get('type') or '')
            if track_type == 'video':
                if video_replacements is not None:
                    if track_id not in video_inputs:
                        continue
                    track_order.append(f'{video_inputs[track_id]}:0')
                else:
                    track_order.append(f'0:{track_id}')
                expected_languages.append(language_by_track.get(track_id))
            elif track_type == 'audio':
                if track_id not in kept_audio:
                    continue
                if track_id in replacement_input:
                    track_order.append(f'{replacement_input[track_id]}:0')
                else:
                    track_order.append(f'0:{track_id}')
                expected_languages.append(language_by_track.get(track_id))
            elif track_type == 'subtitles':
                if track_id not in selected_subtitles:
                    continue
                track_order.append(f'0:{track_id}')
                expected_languages.append(language_by_track.get(track_id))
            else:
                track_order.append(f'0:{track_id}')
                expected_languages.append(language_by_track.get(track_id))
        if external_subtitle_input >= 0:
            track_order.append(f'{external_subtitle_input}:0')
            expected_languages.append(subtitle_language or 'und')
        if not track_order:
            raise ValueError(
                translate_text('No tracks are selected for output: {path}').format(path=source_path)
            )

        mux_command = [mkvmerge]
        ui_language = mkvtoolnix_ui_language_arg().strip()
        if ui_language:
            mux_command.extend(ui_language.split())
        mux_command.extend([
            '--track-order',
            ','.join(track_order),
            '-o',
            temporary_output,
        ])
        mux_command.extend(input_arguments)
        report_progress('Muxing final Matroska output')
        if mux_progress is not None:
            mux_result = run_mkvmerge_with_progress(mux_command, mux_progress, cancel_event)
        else:
            mux_result = run_command(mux_command, log_template='Mux command: {command}')

        if mux_result.returncode not in (0, 1) or not (
                os.path.isfile(temporary_output) and os.path.getsize(temporary_output) > 0
        ):
            raise RuntimeError(
                translate_text('mkvmerge failed for: {path}').format(path=output_path)
            )

        container_edits.apply_attachments(temporary_output)
        output_info = {}
        output_tracks = _identify_tracks(temporary_output, metadata=output_info)
        container_edits.verify_attachments(temporary_output, output_info.get('attachments', []))
        if chapters is not None and bool(chapters) != bool(output_info.get('chapters')):
            raise RuntimeError(translate_text('The output chapters do not match the requested changes.'))
        if (len(output_tracks) != len(track_order)
                or stereo_mode and not any(t.get('type') == 'video' and t['properties'].get('stereo_mode') == stereo_mode
                                           for t in output_tracks)
                or video_replacements is not None and
                sum(track.get('type') == 'video' for track in output_tracks) != len(video_replacements)):
            raise RuntimeError(
                translate_text('Final track verification failed: {path}').format(path=output_path)
            )
        output_audio = [track for track in output_tracks if track.get('type') == 'audio']
        if len(output_audio) != len(kept_audio):
            raise RuntimeError(
                translate_text('Final audio track verification failed: {path}').format(path=output_path)
            )

        if names:
            ordered_ids = [int(t['id']) for t in tracks if int(t['id']) in selected_ids
                           or t.get('type') not in ('video', 'audio', 'subtitles')]
            for tid, output_track in zip(ordered_ids, output_tracks):
                if tid in names and ((output_track.get('properties') or {}).get('track_name') or '') != names[tid]:
                    raise RuntimeError(translate_text('Final track verification failed: {path}').format(path=output_path))
        for output_track, expected_language in zip(output_tracks, expected_languages):
            if not expected_language:
                continue
            output_properties = output_track.get('properties') \
                if isinstance(output_track.get('properties'), dict) else {}
            actual_languages = {
                normalize_track_language(output_properties.get(property_name))
                for property_name in ('language', 'language_ietf')
                if output_properties.get(property_name)
            }
            if normalize_track_language(expected_language) not in actual_languages:
                raise RuntimeError(
                    translate_text('Final track language verification failed: {path}').format(
                        path=output_path
                    )
                )
        reason = ''
        if mp4_output:
            from src.runtime import mp4

            def export_mp4():
                attachments = output_info.get('attachments', [])
                if (len(attachments) > 1 or any(not mp4.ordinary_cover(
                        a.get('file_name', ''), a.get('content_type', ''), a.get('description')) for a in attachments)
                        or any(a.uid for a in container_edits.attachments or ())):
                    raise ValueError(mp4.incompatibility(attachments=True))
                if stereo_mode or sum(t['type'] == 'video' for t in output_tracks) != 1:
                    raise ValueError(translate_text('The selected video or chapter layout requires Matroska.'))
                if any(tid in conversion_tracks and tid not in replacement_by_track for tid in kept_audio):
                    raise ValueError(translate_text('Audio conversion failed. The original track was kept.'))
                if any(tid in (sidecar or {}) or len(extracted_audio_by_track.get(tid, ())) > 1
                       for tid in kept_audio):
                    raise ValueError(mp4.incompatibility(gaps=True))
                report_progress('Muxing MP4')
                # Keep exact MP4 sample times and AAC priming for unedited, copied tracks.
                passthrough = {
                    i: audio_index_by_track[tid] for i, tid in enumerate(kept_audio)
                    if mp4_source and not origin_ms and tid not in replacement_by_track and tid not in delays
                }
                return mp4.matroska_output(temporary_output, cancel_event, tracks=output_tracks,
                                           cover=bool(attachments), original=mp4_source, passthrough=passthrough)

            reason = mp4.attempt(export_mp4, Path(output_path), cancel_event, verify_mp4)
            if not reason:
                return ''
            output_path = str(Path(output_path).with_suffix('.mkv'))
            if os.path.lexists(output_path):
                raise FileExistsError(output_path)
        os.replace(temporary_output, output_path)
        return reason
    except TaskCancelled:
        raise
    except Exception as error:
        if preserve_failure_artifacts:
            artifact_paths = tuple(
                os.path.join(current_folder, filename)
                for current_folder, _directories, filenames in os.walk(work_folder)
                for filename in filenames
                if (
                    os.path.isfile(os.path.join(current_folder, filename))
                    and os.path.getsize(os.path.join(current_folder, filename)) > 0
                )
            )
            if artifact_paths:
                keep_work_folder = True
                raise AudioMuxFailure(str(error), artifact_paths) from error
        raise
    finally:
        if not keep_work_folder:
            shutil.rmtree(work_folder, ignore_errors=True)


__all__ = [
    'AudioEncodingSettings',
    'AudioMuxFailure',
    'require_aac_encoder',
    'audio_gap_sidecar_path',
    'is_immersive_audio_codec',
    'is_lossless_audio_codec',
    'mux_with_audio_conversion',
    'load_audio_gap_sidecar',
    'pgs_compression_args',
    'probe_audio_stream',
    'probe_audio_streams',
    'validate_audio_cleanup_tools',
    'validate_audio_conversion_tools',
    'write_audio_gap_sidecar',
]
