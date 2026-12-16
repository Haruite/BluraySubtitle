"""Process selected elementary audio tracks before the single output mux."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

from src.bdmv.chapter import PTS_HZ
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command
from src.runtime.audio_conversion import (
    AudioEncodingSettings, _ExtractedAudioRun, _analyze_audio_track,
    _convert_audio_runs, _selected_audio_after_cleanup,
    is_immersive_audio_codec, is_lossless_audio_codec,
)
from src.runtime.disc_demux import DiscMedia, Piece, Track


def _intervals(track: Track) -> list[list[Piece]]:
    intervals = []
    for piece in track.pieces:
        if not intervals or intervals[-1][-1].end != piece.start:
            intervals.append([])
        intervals[-1].append(piece)
    return intervals


def _decode(ffmpeg, interval: list[Piece], path: Path, cancel_event, *,
            clean: bool, convert: bool, track_id: int) -> _ExtractedAudioRun:
    first = interval[0]
    analysis = None
    if len(interval) == 1 and first.path.lower().endswith('.w64'):
        wave = first.path
    else:
        wave = str(path) if convert else ''
        if len(interval) == 1:
            inputs = ['-i', first.path]
        else:
            # Authored gaps separate PCM runs. Adjacent pieces append by sample count.
            manifest = path.with_suffix('.ffconcat')
            with manifest.open('x', encoding='utf-8', newline='\n') as stream:
                for piece in interval:
                    escaped = Path(piece.path).absolute().as_posix().replace("'", "'\\''")
                    stream.write("file '" + escaped + "'\n")
            inputs = ['-f', 'concat', '-safe', '0', '-i', str(manifest)]
        if clean:
            analysis = _analyze_audio_track(
                ffmpeg, first.path, first.path, track_id, inputs=inputs, wave64_output=wave, cancel_event=cancel_event,
            )
        else:
            result = run_command(
                [ffmpeg, '-nostdin', '-v', 'error', '-n', *inputs, '-map', '0:a:0',
                 '-c:a', 'pcm_s24le', '-f', 'w64', wave],
                cancel_event=cancel_event, log_template='Audio command: {command}',
            )
            if result.returncode:
                raise RuntimeError(translate_text('Audio decoding failed for {path}.').format(path=first.path))
        if wave and (not path.is_file() or path.stat().st_size <= 128):
            raise RuntimeError(translate_text('Audio decoding failed for {path}.').format(path=first.path))
    # Compare the decode to delivered samples. The demux report accounts for
    # damage and authored gaps before this stage.
    duration = sum(p.samples / p.sample_rate if p.sample_rate else (p.end - p.start) / PTS_HZ for p in interval)
    return _ExtractedAudioRun(first.timeline_start / PTS_HZ, duration, wave, analysis)


def prepare_audio(media: DiscMedia, work: Path, settings: AudioEncodingSettings, *,
                  clean: bool, lossless: bool = False, immersive: bool = False,
                  cancel_event=None, progress=None) -> DiscMedia:
    audio = {i: t for i, t in enumerate(media.tracks) if t.kind == 'audio'}
    if not audio or not (clean or lossless or any(t.target for t in audio.values())):
        return media
    ffmpeg = require_tool_path('FFMPEG_PATH')
    ffprobe = require_tool_path('FFPROBE_PATH')
    originals, decoded, conversions = [], {}, {}
    warnings = list(media.warnings)
    if progress:
        progress(text=translate_text('Decoding selected audio tracks to Wave64'))
    for i, track in audio.items():
        source = track.pieces[0].path
        properties = {'language': track.language}
        originals.append({'id': i, 'codec': track.codec, 'properties': properties})
        try:
            codec = track.target or ('flac' if lossless else '')
            convert = codec and is_lossless_audio_codec('', track.codec, track.profile) and (
                immersive or not is_immersive_audio_codec(track.codec, track.profile)
            )
            if not immersive and not track.profile and track.codec in ('truehd', 'dts_hd_ma'):
                convert = False
            if not clean and not convert:
                continue
            channels = track.channels
            if not channels:
                probe = run_command([ffprobe, '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                                     'stream=channels', '-of', 'json', source], capture_output=True,
                                    cancel_event=cancel_event)
                if probe.returncode:
                    raise RuntimeError(translate_text('Audio decoding failed for {path}.').format(path=source))
                channels = json.loads(probe.stdout)['streams'][0]['channels']
            properties['audio_channels'] = channels
            intervals = _intervals(track)
            decoded[i] = tuple(
                _decode(ffmpeg, group, work / f'pcm-{i}-{n}.w64', cancel_event,
                        clean=clean, convert=bool(convert), track_id=i)
                for n, group in enumerate(intervals)
            )
            if convert:
                depth = track.bits if track.bits and all(len(group) == 1 for group in intervals) else 24
                conversions[i] = codec, channels, depth
        except (OSError, ValueError, KeyError, IndexError, RuntimeError) as error:
            warnings.append(translate_text(
                'Audio extraction failed for track {track}; keeping the original: {path} ({error})'
            ).format(track=i, path=source, error=error))
            print(warnings[-1])

    kept = tuple(audio)
    if clean:
        if progress:
            progress(text=translate_text('Analyzing silent and duplicate audio'))
        kept = _selected_audio_after_cleanup(ffmpeg, str(work), originals, kept, {}, decoded)
    processed = []
    for i, track in enumerate(media.tracks):
        if i in audio and i not in kept:
            continue
        if i in conversions and i in decoded:
            source = track.pieces[0].path
            target, channels, depth = conversions[i]
            if progress:
                progress(text=translate_text('Converting audio track {track} to {codec}').format(
                    track=i, codec=target.upper()))
            runs = decoded[i]
            try:
                result = _convert_audio_runs(
                    ffmpeg, ffprobe, require_tool_path('MKV_MERGE_PATH') if len(runs) > 1 else '',
                    i, runs, target, channels, depth, settings, str(work), source, warning=warnings.append,
                )
                if result:
                    path, codec, _ = result
                    first = track.pieces[0]
                    track = replace(track, codec=codec, pieces=(
                        Piece(path, first.start, track.pieces[-1].end, first.delay),
                    ), audio_runs=tuple((r.timeline_start_seconds, r.timeline_duration_seconds) for r in runs))
            except (OSError, RuntimeError, ValueError) as error:
                warnings.append(translate_text(
                    'Audio conversion failed for track {track}; keeping the original: {path} ({error})'
                ).format(track=i, path=source, error=error))
                print(warnings[-1])
        processed.append(track)
    return replace(media, tracks=tuple(processed), warnings=tuple(warnings))
