"""Process selected elementary audio tracks before the single output mux."""
from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from functools import partial
import json
from pathlib import Path

from src.bdmv.chapter import PTS_HZ
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command
from src.runtime.audio_conversion import (
    AudioEncodingSettings, _ExtractedAudioRun, _analyze_audio_track, _extract_selected_audio_tracks,
    _convert_audio_runs, _selected_audio_after_cleanup,
    disc_audio_target,
)
from src.runtime.disc_demux import DiscMedia, Piece, Track
from src.runtime.disc_errors import DiscErrorLog
from src.runtime.ordered_chapters import NS, flac_block_size


def _intervals(track: Track) -> list[list[Piece]]:
    intervals = []
    for piece in track.pieces:
        if not intervals or intervals[-1][-1].end != piece.start:
            intervals.append([])
        intervals[-1].append(piece)
    return intervals


def _decode(ffmpeg, interval: list[Piece], path: Path, cancel_event, *,
            cleanup: AudioEncodingSettings | None, convert: bool, track_id: int,
            error_log: DiscErrorLog | None) -> _ExtractedAudioRun:
    first = interval[0]
    analysis = None
    pcm_input = len(interval) == 1 and first.path.lower().endswith('.w64')
    wave = str(path) if convert and not pcm_input else ''
    if not pcm_input or error_log:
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
        if cleanup:
            analysis = _analyze_audio_track(
                ffmpeg, first.path, first.path, track_id, settings=cleanup, inputs=inputs,
                wave64_output=wave, cancel_event=cancel_event,
                diagnostics=partial(error_log.decoder, [p.path for p in interval]) if error_log else None,
            )
        else:
            # Copy-only tracks need a decoder check only when the error log was requested.
            output = ['-c:a', 'pcm_s24le', '-f', 'w64', wave] if wave else ['-f', 'null', '-']
            logging = (['-loglevel', 'repeat+level+warning', '-stats_period', '0.1', '-progress', 'pipe:2']
                       if error_log else ['-v', 'error'])
            result = run_command(
                [ffmpeg, '-nostdin', '-nostats', '-n', *logging, *inputs, '-map', '0:a:0', *output],
                capture_output=bool(error_log), text=True, encoding='utf-8', errors='replace',
                cancel_event=cancel_event, log_template='Audio command: {command}',
            )
            if error_log:
                error_log.decoder([p.path for p in interval], result.stderr or '', result.returncode)
            if result.returncode:
                raise RuntimeError(translate_text('Audio decoding failed for {path}.').format(path=first.path))
        if wave and (not path.is_file() or path.stat().st_size <= 128):
            raise RuntimeError(translate_text('Audio decoding failed for {path}.').format(path=first.path))
    # Compare the decode to delivered samples. The demux report accounts for
    # damage and authored gaps before this stage.
    duration = sum(p.samples / p.sample_rate if p.sample_rate else (p.end - p.start) / PTS_HZ for p in interval)
    return _ExtractedAudioRun(first.timeline_start / PTS_HZ, duration, first.path if pcm_input else wave, analysis)


def prepare_audio(media: DiscMedia, work: Path, settings: AudioEncodingSettings | None, *,
                  clean: bool, lossless: bool = False, immersive: bool = False, mp4_output: bool = False,
                  cancel_event=None, progress=None, error_log: DiscErrorLog | None = None) -> DiscMedia:
    audio = {i: t for i, t in enumerate(media.tracks) if t.kind == 'audio'}
    settings = settings or AudioEncodingSettings()
    clean = clean and settings.cleanup_enabled
    process = clean or lossless or any(t.target for t in audio.values())
    if not audio or not (error_log or process):
        return media
    ffmpeg = require_tool_path('FFMPEG_PATH')
    ffprobe = require_tool_path('FFPROBE_PATH') if process else ''
    originals, decoded, conversions = [], {}, {}
    warnings = list(media.warnings)
    if progress:
        progress(text=translate_text('Checking selected audio tracks by decoding') if error_log else
                 translate_text('Decoding selected audio tracks to Wave64'))
    for i, track in audio.items():
        source = track.pieces[0].path
        properties = {'language': track.language}
        originals.append({'id': i, 'codec': track.codec, 'properties': properties})
        try:
            codec = disc_audio_target(track.codec, track.profile, track.target or ('flac' if lossless else ''), immersive)
            convert = bool(codec)
            if not clean and not convert and not error_log:
                continue
            channels = track.channels
            if not channels and (clean or convert):
                probe = run_command([ffprobe, '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                                     'stream=channels', '-of', 'json', source], capture_output=True,
                                    cancel_event=cancel_event)
                if probe.returncode:
                    raise RuntimeError(translate_text('Audio decoding failed for {path}.').format(path=source))
                channels = json.loads(probe.stdout)['streams'][0]['channels']
            properties['audio_channels'] = channels
            if source.lower().endswith('.mka'):
                # Demux stores the first offset in the filename and internal gaps in the container.
                runs = _extract_selected_audio_tracks(ffmpeg, source, str(work), {i: 0}, (i,),
                                                      detect_timeline_gaps=True)
                if not runs.get(i):
                    raise RuntimeError(translate_text('Audio decoding failed for {path}.').format(path=source))
                offset = track.pieces[0].timeline_start / PTS_HZ
                decoded[i] = tuple(replace(r, timeline_start_seconds=r.timeline_start_seconds + offset)
                                   for r in runs[i])
                depth = 32
            else:
                intervals = _intervals(track)
                decoded[i] = tuple(
                    _decode(ffmpeg, group, work / f'pcm-{i}-{n}.w64', cancel_event,
                            cleanup=settings if clean else None, convert=bool(convert), track_id=i, error_log=error_log)
                    for n, group in enumerate(intervals)
                )
                depth = track.bits if track.bits and all(len(group) == 1 for group in intervals) else 24
            if convert:
                conversions[i] = codec, channels, depth
        except (OSError, ValueError, KeyError, IndexError, RuntimeError) as error:
            warnings.append(translate_text(
                'Audio extraction failed for track {track}; keeping the original: {path} ({error})'
            ).format(track=i, path=source, error=error))
            print(warnings[-1])

    kept = tuple(audio)
    if clean:
        if progress:
            progress(text=translate_text(settings.cleanup_progress))
        kept = _selected_audio_after_cleanup(
            ffmpeg, str(work), originals, kept, {}, decoded, settings,
            delays_ms={i: track.delay_ms for i, track in audio.items()},
        )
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
                first = track.pieces[0]
                offset = first.timeline_start + media.shift + track.delay_ms * 90
                # Only align a continuous interval. Authored holes and early endings stay intact.
                align = (mp4_output and target in ('flac', 'aac') and len(runs) == 1
                         and len(track.pieces) == 1 and not first.start and offset > 0)
                if align:
                    run = runs[0]
                    padded = work / f'aligned-{i}.w64'
                    lead = round(offset * run.pcm.samplerate / PTS_HZ)
                    result = run_command(
                        [ffmpeg, '-nostdin', '-v', 'error', '-n', '-i', run.wave64_path,
                         '-af', f'adelay={lead}S:all=1', '-c:a', 'pcm_s32le', '-f', 'w64', str(padded)],
                        cancel_event=cancel_event, log_template='Audio command: {command}',
                    )
                    aligned = replace(run, timeline_start_seconds=0, wave64_path=str(padded),
                                      timeline_duration_seconds=(run.pcm.frames + lead) / run.pcm.samplerate)
                    if result.returncode or aligned.pcm.frames != run.pcm.frames + lead:
                        raise ValueError(translate_text('Could not align the audio samples for MP4.'))
                    runs = (aligned,)
                    depth = 32
                options = replace(settings, standalone_m4a=True) if mp4_output else settings
                if media.edition_part and target == 'flac' and media.fps:
                    block = flac_block_size(runs[0].pcm.samplerate, NS / Fraction(media.fps))
                    options = replace(options, flac_block_size=block)
                result = _convert_audio_runs(
                    ffmpeg, ffprobe, require_tool_path('MKV_MERGE_PATH') if len(runs) > 1 else '',
                    i, runs, target, channels, depth, options,
                    str(work), source, warning=warnings.append,
                )
                if result:
                    path, codec, delay = result
                    if align:
                        first = replace(first, delay=-media.shift)
                        track = replace(track, delay_ms=0)
                    elif source.lower().endswith('.mka') and delay is not None:
                        first = replace(first, delay=delay * 90)
                    track = replace(track, codec=codec, pieces=(
                        Piece(path, first.start, track.pieces[-1].end, first.delay),
                    ), audio_runs=tuple((r.timeline_start_seconds, r.timeline_duration_seconds) for r in runs))
            except (OSError, RuntimeError, ValueError) as error:
                warnings.append(translate_text(
                    'Audio conversion failed for track {track}; keeping the original: {path} ({error})'
                ).format(track=i, path=source, error=error))
                print(warnings[-1])
        processed.append(track)
    issue = warnings[-1] if mp4_output and len(warnings) > len(media.warnings) else ''
    return replace(media, tracks=tuple(processed), warnings=tuple(warnings), mp4_issue=issue)
