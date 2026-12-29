"""MP4 export from a timed video. Matroska remains available until verification succeeds."""

from __future__ import annotations

import json
import os
import subprocess
from fractions import Fraction
from pathlib import Path

from src.bdmv.chapter import PTS_HZ
from src.core.i18n import translate_text
from src.core.media_language import normalize_track_language
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command
from src.runtime import TaskCancelled
from src.runtime.chapter_files import ChapterTarget, write_chapter_sidecar
from src.runtime.matroska_chapters import chapter_tree, read_chapters, time_ns

VIDEO_CODECS = {'h264', 'hevc', 'av1', 'mpeg2video'}
AUDIO_CODECS = {'aac', 'flac', 'ac3', 'eac3', 'truehd', 'dts', 'mp3', 'pcm_s16le', 'pcm_s24le', 'pcm_s32le'}
DISC_AUDIO = AUDIO_CODECS | {'lpcm', 'pcm_bluray', 'dts_hd_ma', 'dts_hd', 'dts_hd_hra', 'dts_express'}


def fallback_message(reason: str) -> str:
    return translate_text('Using MKV instead of MP4. {reason}').format(reason=reason)


def ordinary_cover(filename, mime, description=''):
    return not description and (filename.lower(), mime) in (
        ('cover.jpg', 'image/jpeg'), ('cover.jpeg', 'image/jpeg'), ('cover.png', 'image/png'))


def incompatibility(*, videos=1, subtitles=False, attachments=False, stereo=False, gaps=False,
                    video='', audio=()) -> str:
    if subtitles:
        return translate_text('MP4 cannot preserve the selected soft subtitles and their formatting.')
    if attachments:
        return translate_text('MP4 cannot preserve the selected Matroska attachments.')
    if stereo:
        return translate_text('The selected 3D video layout requires Matroska.')
    if videos != 1:
        return translate_text('MP4 export requires one video track.')
    if gaps:
        return translate_text('Matroska is required to preserve audio gaps or the audio gap sidecar.')
    unsupported = video if video and video not in VIDEO_CODECS else next(
        (codec for codec in audio if codec and codec not in DISC_AUDIO), None)
    if unsupported:
        return translate_text('MP4 cannot preserve the selected codec · {codec}').format(codec=unsupported)
    return ''


def attempt(operation, output: Path, cancel_event, verify=None) -> str:
    """Only mux/verification failures may fall back. Never mask a collision or cancellation."""
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelled()
    fallback = output.with_suffix('.mkv')
    for path in (output, fallback):
        if os.path.lexists(path):
            raise FileExistsError(translate_text('Output file already exists: {path}').format(path=path))
    try:
        temporary = operation()
        if not temporary.is_file() or not temporary.stat().st_size:
            raise ValueError(translate_text('MP4 verification failed.'))
        if verify:
            verify(temporary)
    except TaskCancelled:
        raise
    except (OSError, RuntimeError, ValueError, LookupError, TypeError, ArithmeticError, subprocess.SubprocessError) as error:
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelled() from error
        return fallback_message(str(error) or translate_text('MP4 verification failed.'))
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelled()
    if os.path.lexists(output):
        raise FileExistsError(output)
    os.replace(temporary, output)
    return ''


def _command(args, cancel_event, *, probe=False):
    tool = require_tool_path('FFPROBE_PATH' if probe else 'FFMPEG_PATH')
    result = run_command([tool, *args], capture_output=True, text=True, encoding='utf-8', errors='replace',
                         cancel_event=cancel_event, log_template='' if probe else 'Mux command: {command}')
    if result.returncode or (not probe and any(message in result.stderr.lower() for message in (
            'non-monotonic dts', 'non-monotonous dts', 'invalid dts', 'error writing trailer'))):
        raise RuntimeError(translate_text('MP4 muxing or inspection failed · {error}').format(
            error=result.stderr.strip()[-600:] or result.returncode))
    return result.stdout


def verify_dynamic_hdr(path: Path, verify, cancel_event):
    """The HDR metadata tools accept Annex B, not the length-prefixed HEVC samples in MP4."""
    stream = path.with_suffix('.hevc')
    try:
        _command(['-nostdin', '-n', '-v', 'error', '-i', str(path), '-map', '0:v:0', '-c', 'copy',
                  '-bsf:v', 'hevc_mp4toannexb', '-f', 'hevc', str(stream)], cancel_event)
        verify(str(stream))
    finally:
        stream.unlink(missing_ok=True)


def _inspect(path, cancel_event):
    return json.loads(_command(['-v', 'error', '-probesize', '100M', '-analyzeduration', '100M',
                                '-show_streams', '-show_chapters', '-of', 'json', str(path)],
                               cancel_event, probe=True))


def _timing(path, stream, fps, frames, cancel_event):
    """Use a field clock only when the actual MKV packet sequence proves paired fields."""
    rate = Fraction(fps or 0)
    if rate <= 0 or not frames:
        raise ValueError(translate_text('Cannot verify the original video frame rate or count.'))
    # Read timestamps only, without decoding frames. Never flatten gaps or a variable timeline.
    data = _command(['-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=pts',
                     '-of', 'csv=p=0', str(path)], cancel_event, probe=True)
    pts = [int(line.partition(',')[0]) for line in data.splitlines() if line.strip()]
    fields = len(pts) == 2 * frames and stream.get('codec_name') == 'h264' and stream.get(
        'field_order') in ('tt', 'bb', 'tb', 'bt')
    if len(pts) != frames and not fields:
        raise ValueError(translate_text('The video packet count does not match the selected frames.'))
    scale = rate.numerator * (2 if fields else 1)
    step = rate.denominator
    unit = float(Fraction(stream['time_base'])) * scale / step
    order = [round(t * unit) for t in pts]
    if (sorted(order) != list(range(len(order))) or any(abs(t * unit - i) > 0.1 for t, i in zip(pts, order))
            or fields and any(i % 2 or order[j + 1] != i + 1 for j, i in enumerate(order) if not j % 2)):
        raise ValueError(translate_text('The original video timestamps cannot be preserved in MP4.'))
    # The maximum lead of decoding over presentation is measured in packets, not frames.
    depth = max(j - i for j, i in enumerate(order))
    return scale, step, depth, len(order)


def _metadata(args, spec, language, name, default, forced):
    if language:
        args.extend([f'-metadata:s:{spec}', 'language=' + normalize_track_language(language)])
    if name:
        args.extend([f'-metadata:s:{spec}', 'handler_name=' + name])
    flags = [label for label, on in (('default', default), ('forced', forced)) if on]
    args.extend([f'-disposition:{spec}', '+'.join(flags) or '0'])


def _dv(stream):
    return next(((d['dv_profile'], d['dv_bl_signal_compatibility_id'], d['el_present_flag'], d['rpu_present_flag'])
                 for d in stream.get('side_data_list', ()) if 'dv_profile' in d), None)


def _mux(work, args, video, audio, chapters, cancel_event, *, packets=0, cover=False, start=None):
    target = work / 'verified.mp4'
    _command(['-nostdin', '-n', '-v', 'warning', *args, '-movie_timescale', '720000', '-strict', '-2',
              str(target)], cancel_event)
    info = _inspect(target, cancel_event)
    streams = info['streams']
    pictures = [s for s in streams if s['disposition'].get('attached_pic')]
    videos = [s for s in streams if s['codec_type'] == 'video' and s not in pictures]
    sounds = [s for s in streams if s['codec_type'] == 'audio']
    if (len(videos) != 1 or len(pictures) != int(cover) or len(sounds) != len(audio)
            or videos[0]['codec_name'] != video['codec_name'] or _dv(videos[0]) != _dv(video)
            or packets and int(videos[0].get('nb_frames', 0)) != packets
            or start is not None and abs(float(videos[0]['start_time']) - start) > 0.00005):
        raise ValueError(translate_text('MP4 video or track layout verification failed.'))
    for actual, (codec, offset, language, name) in zip(sounds, audio):
        tags = actual.get('tags', {})
        if (actual['codec_name'] != codec or not int(actual.get('nb_frames', 0))
                or offset is not None and abs(float(actual['start_time']) - offset) > 0.00005
                or language and normalize_track_language(tags.get('language')) != normalize_track_language(language)
                or name and tags.get('handler_name') != name):
            raise ValueError(translate_text('MP4 audio timing or track metadata verification failed.'))
    actual = [(float(row['start_time']), row.get('tags', {}).get('title', '')) for row in info['chapters']]
    if len(actual) != len(chapters) or any(
            abs(a - t) > 0.001 or n != title for (a, n), (t, title) in zip(actual, chapters)):
        raise ValueError(translate_text('MP4 chapter verification failed.'))
    return target


def disc_output(media, work, stage_video, cancel_event, *, encoded=False, timed=False):
    video_track, = (t for t in media.tracks if t.kind == 'video')
    audio_tracks = [t for t in media.tracks if t.kind == 'audio']
    if media.mp4_issue:
        raise ValueError(media.mp4_issue)
    if any(len(t.pieces) != 1 or len(t.audio_runs) > 1 or t.pieces[0].start for t in media.tracks):
        raise ValueError(incompatibility(gaps=True))
    video_path = work / 'mp4-video.mkv'
    stage_video(video_track, video_path)
    video = _inspect(video_path, cancel_event)['streams'][0]
    reason = incompatibility(video=video['codec_name'], audio=[t.codec for t in audio_tracks])
    if reason:
        raise ValueError(reason)
    piece = video_track.pieces[0]
    start = ((piece.timeline_start + media.shift) / PTS_HZ + video_track.delay_ms / 1000
             if not timed else float(video.get('start_time', 0)))
    args = ['-copyts']
    if start and not timed:
        args += ['-itsoffset', f'{start:.9f}']
    args += ['-i', str(video_path)]
    options = ['-map', '0:v:0', '-c', 'copy']
    if video['codec_name'] == 'hevc':
        options += ['-tag:v:0', 'hvc1']
    packets = 0
    if not encoded:
        scale, step, depth, packets = _timing(video_path, video, video_track.fps or media.fps, piece.frames, cancel_event)
        offset = round(start * scale)
        options += ['-video_track_timescale', str(scale), '-bsf:v:0',
                    f'setts=time_base=1/{scale}:prescale=1:pts=round((PTS-{offset})/{step})*{step}+{offset}:'
                    f'dts=(N-{depth})*{step}+{offset}:duration={step}']
    else:
        options += ['-video_track_timescale', '1000000']
    _metadata(options, 'v:0', video_track.language, video_track.name, True, video_track.forced)
    audio = []
    for index, track in enumerate(audio_tracks):
        piece = track.pieces[0]
        offset = (piece.timeline_start + media.shift) / PTS_HZ + track.delay_ms / 1000
        codec = track.codec
        if codec.startswith('dts'):
            codec = 'dts'
        if codec in ('pcm_bluray', 'lpcm', 'pcm'):
            codec = 'pcm_s24le' if track.bits == 24 else 'pcm_s16le'
        if offset:
            args += ['-itsoffset', f'{offset:.9f}']
        if codec == 'truehd':
            args += ['-f', 'truehd']
        args += ['-i', piece.path]
        options += ['-map', f'{index + 1}:a:0']
        _metadata(options, f'a:{index}', track.language, track.name, track.default or index == 0, track.forced)
        audio.append((codec, offset, track.language, track.name))
    next_input = len(audio) + 1
    if media.cover:
        args += ['-i', media.cover]
        options += ['-map', f'{next_input}:v:0', '-disposition:v:1', 'attached_pic']
        next_input += 1
    chapters = [(tick + media.shift, title or f'Chapter {i:02}') for i, (tick, title)
                in enumerate(media.chapters, 1)]
    if chapters:
        # The QuickTime chapter track always begins at zero. Keep the requested cut
        # at its true position after any random-access pre-roll.
        if chapters[0][0] > 0:
            chapters.insert(0, (0, translate_text('Pre-roll')))
        meta = work / 'mp4.ffmetadata'
        write_chapter_sidecar(ChapterTarget(str(video_path), str(meta), (media.duration + media.shift) / PTS_HZ, tuple(chapters)))
        args += ['-f', 'ffmetadata', '-i', str(meta)]
        options += ['-map_chapters', str(next_input)]
    return _mux(work, args + options, video, audio, [(t / PTS_HZ, n) for t, n in chapters], cancel_event,
                packets=packets, cover=bool(media.cover), start=start)


def simple_chapters(xml: str, duration_ns=None) -> bool:
    return simple_chapter_tree(chapter_tree(xml), duration_ns)


def simple_chapter_tree(root, duration_ns=None) -> bool:
    editions = root.findall('EditionEntry')
    if len(editions) != 1:
        return False
    edition = editions[0]
    atoms = edition.findall('ChapterAtom')
    # FFmpeg materializes implicit MP4 chapter ends while staging the video in MKV.
    for index, atom in enumerate(atoms):
        if end := atom.findtext('ChapterTimeEnd'):
            following = (time_ns(atoms[index + 1].findtext('ChapterTimeStart'))
                         if index + 1 < len(atoms) else duration_ns)
            if following is None or abs(time_ns(end) - following) > 1_000_000:
                return False
    return (edition.findtext('EditionFlagOrdered', '0') == '0'
            and edition.findtext('EditionFlagHidden', '0') == '0' and edition.find('EditionDisplay') is None
            and all(len(atom.findall('ChapterDisplay')) <= 1
                    and atom.find('ChapterAtom') is None and atom.find('ChapterSegmentUID') is None
                    and atom.find('ChapterSegmentUUID') is None and atom.find('ChapterSegmentEditionUID') is None
                    and atom.find('ChapProcess') is None and atom.find('ChapterTrack') is None
                    and atom.findtext('ChapterFlagHidden', '0') == '0'
                    and atom.findtext('ChapterFlagEnabled', '1') == '1'
                    for atom in atoms))


def _truehd_clock(stream, props, offset):
    # At 48 kHz one TrueHD access unit lasts only 40 samples, shorter than an MKV millisecond.
    # Refuse to synthesize a continuous clock when the mux statistics indicate any gap.
    rate = int(stream['sample_rate'])
    frames = int(props.get('tag_number_of_frames', 0))
    duration = time_ns(props.get('tag_duration', '')) if props.get('tag_duration') else 0
    if rate not in (48000, 96000, 192000) or not frames or abs(duration / 1e9 - frames / 1200) > 0.001:
        raise ValueError(incompatibility(gaps=True))
    step = rate // 1200
    stamp = f'N*{step}+{round(offset * rate)}'
    return f'setts=time_base=1/{rate}:prescale=1:pts={stamp}:dts={stamp}:duration={step}'


def matroska_output(source, cancel_event, *, tracks, cover, original, passthrough):
    """An Encode from Remux already has a verified private MKV with the source timecodes."""
    info = _inspect(source, cancel_event)
    pictures = [s for s in info['streams'] if s['disposition'].get('attached_pic')]
    video, = [s for s in info['streams'] if s['codec_type'] == 'video' and s not in pictures]
    sounds = [s for s in info['streams'] if s['codec_type'] == 'audio']
    reason = incompatibility(video=video['codec_name'], audio=[s['codec_name'] for s in sounds],
                             subtitles=any(s['codec_type'] == 'subtitle' for s in info['streams']),
                             attachments=any(s['codec_type'] not in ('video', 'audio', 'subtitle') for s in info['streams']))
    if reason:
        raise ValueError(reason)
    if len(pictures) != int(cover) or len(sounds) + 1 != len(tracks):
        raise ValueError(translate_text('MP4 video or track layout verification failed.'))
    args = ['-copyts', '-probesize', '100M', '-analyzeduration', '100M', '-i', str(source)]
    originals = []
    if passthrough:
        args += ['-i', str(original)]
        originals = [s for s in _inspect(original, cancel_event)['streams'] if s['codec_type'] == 'audio']
    chapters = [(float(row['start_time']), row.get('tags', {}).get('title', '')) for row in info['chapters']]
    duration = video.get('tags', {}).get('DURATION')
    if chapters and not simple_chapters(read_chapters(source, cancel_event), time_ns(duration) if duration else None):
        raise ValueError(translate_text('The selected video or chapter layout requires Matroska.'))
    if chapters and chapters[0][0] > 0:
        chapters.insert(0, (0, translate_text('Pre-roll')))
        meta = Path(source).with_suffix('.ffmetadata')
        entries = tuple((round(t * PTS_HZ), name) for t, name in chapters)
        duration = float(info['chapters'][-1]['end_time'])
        write_chapter_sidecar(ChapterTarget(str(source), str(meta), duration, entries))
        args += ['-f', 'ffmetadata', '-i', str(meta), '-map_chapters', '2' if passthrough else '1']
    else:
        args += ['-map_chapters', '0']
    args += ['-map', '0:v:0', '-c', 'copy', '-video_track_timescale', '1000000']
    for i in range(len(sounds)):
        args += ['-map', f'1:a:{passthrough[i]}' if i in passthrough else f'0:a:{i}']
    if video['codec_name'] == 'hevc':
        args += ['-tag:v:0', 'hvc1']
    if pictures:
        args += ['-map', f"0:{pictures[0]['index']}", '-disposition:v:1', 'attached_pic']
    audio = []
    props = [t['properties'] for t in tracks if t['type'] == 'audio']
    video_props = next(t['properties'] for t in tracks if t['type'] == 'video')
    for i, stream in enumerate([video, *sounds]):
        tags = stream.get('tags', {})
        language, name = tags.get('language', 'und'), tags.get('title', '')
        flags = stream['disposition']
        _metadata(args, 'v:0' if not i else f'a:{i - 1}', language, name, flags['default'], flags['forced'])
        if i:
            codec = stream['codec_name']
            start = props[i - 1].get('minimum_timestamp')
            offset = start / 1e9 if start is not None else float(stream.get('start_time', 0))
            if i - 1 in passthrough:
                original_stream = originals[passthrough[i - 1]]
                if original_stream['codec_name'] != codec:
                    raise ValueError(translate_text('MP4 audio timing or track metadata verification failed.'))
                offset = float(original_stream.get('start_time', 0))
            elif codec == 'truehd':
                args += [f'-bsf:a:{i - 1}', _truehd_clock(stream, props[i - 1], offset)]
            elif offset > 0 and codec == 'flac':
                # A short edit list can trim the same number of samples from the tail.
                # FLAC can be aligned losslessly without touching a compressed lossy track.
                if int(stream.get('bits_per_raw_sample', 0)) > 24:
                    raise ValueError(translate_text('Could not align the audio samples for MP4.'))
                lead = round(offset * int(stream['sample_rate']))
                args += [f'-filter:a:{i - 1}', f'asetpts=PTS-STARTPTS,adelay={lead}S:all=1',
                         f'-c:a:{i - 1}', 'flac']
                offset = 0
            elif offset and codec in ('aac', 'mp3'):
                raise ValueError(translate_text('Could not align the audio samples for MP4.'))
            audio.append((codec, offset, language, name))
    return _mux(Path(source).parent, args, video, audio, chapters, cancel_event,
                packets=int(video_props.get('tag_number_of_frames', 0)),
                cover=cover, start=float(video.get('start_time', 0)))
