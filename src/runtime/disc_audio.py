"""Process selected elementary audio tracks before the single output mux."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import soundfile

from src.bdmv.chapter import PTS_HZ
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command
from src.runtime.audio_conversion import (
    AudioEncodingSettings, _ExtractedAudioRun, _analyze_audio_track, _audio_loss_exceeds_limit,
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
            # Append contiguous pieces by sample count. Only a missing PlayItem starts
            # a new interval. Never compensate for samples lost inside a damaged clip.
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
    return _ExtractedAudioRun(first.start / PTS_HZ, (interval[-1].end - first.start) / PTS_HZ, wave, analysis)


def prepare_audio(media: DiscMedia, work: Path, settings: AudioEncodingSettings, *,
                  clean: bool, lossless: bool = False, immersive: bool = False,
                  cancel_event=None, progress=None) -> DiscMedia:
    audio = {i: t for i, t in enumerate(media.tracks) if t.kind == 'audio'}
    if not audio or not (clean or lossless or any(t.target for t in audio.values())):
        return media
    ffmpeg = require_tool_path('FFMPEG_PATH')
    ffprobe = require_tool_path('FFPROBE_PATH')
    originals, decoded, conversions = [], {}, {}
    if progress:
        progress(text=translate_text('Decoding selected audio tracks to Wave64'))
    for i, track in audio.items():
        source = track.pieces[0].path
        properties = {'language': track.language}
        originals.append({'id': i, 'codec': track.codec, 'properties': properties})
        try:
            probe = run_command([ffprobe, '-v', 'error', '-select_streams', 'a:0',
                                 '-show_entries', 'stream=profile,channels,codec_name,bits_per_sample', '-of', 'json', source],
                                capture_output=True, cancel_event=cancel_event)
            if probe.returncode:
                raise RuntimeError(translate_text('Audio decoding failed for {path}.').format(path=source))
            stream, = json.loads(probe.stdout)['streams']
            properties['audio_channels'] = stream.get('channels', 2)
            profile = str(stream.get('profile') or '') + ' ' + track.info
            codec = track.target or ('flac' if lossless else '')
            convert = codec and is_lossless_audio_codec('', track.codec, profile) and (
                immersive or not is_immersive_audio_codec(track.codec, profile)
            )
            if not clean and not convert:
                continue
            intervals = _intervals(track)
            decoded[i] = tuple(
                _decode(ffmpeg, group, work / f'pcm-{i}-{n}.w64', cancel_event,
                        clean=clean, convert=bool(convert), track_id=i)
                for n, group in enumerate(intervals)
            )
            if convert:
                # Reused tsMuxer Wave64 files may contain native 16-bit PCM.
                depth = 24
                if all(len(group) == 1 and group[0].path.lower().endswith('.w64') for group in intervals):
                    depth = int(stream.get('bits_per_sample') or 24)
                elif codec == 'flac':
                    # FLAC preserves the PCM sample count. A short decoded run
                    # cannot recover during encoding, so check its header first.
                    loss = max(round(r.timeline_duration_seconds - soundfile.info(r.wave64_path).duration, 6)
                               for r in decoded[i])
                    if _audio_loss_exceeds_limit(loss, settings.duration_loss_fallback_threshold_seconds, i, source):
                        continue
                conversions[i] = codec, properties['audio_channels'], depth
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            print(translate_text('Audio extraction failed for track {track}; keeping the original: {path} ({error})')
                  .format(track=i, path=source, error=error))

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
                    i, runs, target, channels, depth, settings, str(work), source,
                )
                if result:
                    path, codec, _ = result
                    first = track.pieces[0]
                    track = replace(track, codec=codec, pieces=(
                        Piece(path, first.start, track.pieces[-1].end, first.delay_ms),
                    ), audio_runs=tuple((r.timeline_start_seconds, r.timeline_duration_seconds) for r in runs))
            except (OSError, RuntimeError, ValueError) as error:
                print(translate_text(
                    'Audio conversion failed for track {track}; keeping the original: {path} ({error})'
                ).format(track=i, path=source, error=error))
        processed.append(track)
    return replace(media, tracks=tuple(processed))
