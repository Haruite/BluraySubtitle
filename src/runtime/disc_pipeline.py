"""Disc rows share extraction and track preparation across Remux and Encode."""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import cache
from pathlib import Path
from typing import Callable

from src.bdmv.chapter import Chapter, PTS_HZ
from src.bdmv.audio_roles import episode_commentary_window
from src.bdmv.track_names import formatted_track_name, playlist_key, slot_id
from src.core.filenames import FilenamePreferences
from src.core.media_naming import technical_fields
from src.core import disc_files
from src.core.i18n import translate_text
from src.core.media_language import normalize_track_language
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command, run_command_with_progress
from src.runtime import mp4
from src.runtime.chapter_files import ChapterEntries, chapter_document, chapter_entries
from src.runtime.audio_conversion import (
    _identify_tracks, audio_gap_sidecar_path, pgs_compression_args, write_audio_gap_sidecar,
)
from src.runtime.disc_audio import prepare_audio
from src.runtime.ordered_chapters import NS, flac_timestamps
from src.runtime.disc_demux import DiscDemuxer, DiscMedia, Piece, Source, Track, disc_delays_ms
from src.runtime.video_timeline import main_video_track
from src.runtime.stream_naming import CONTAINER_SUFFIXES, OutputFormats, dv_selected
from src.runtime.dolby_vision import inspect_dolby_vision, mux_dolby_vision_layers
from src.runtime.encode_source import matroska_static_hdr_arguments
from src.runtime.mvc import prepare_stereo
from src.runtime.sp import SpJob



@dataclass(frozen=True)
class DiscJob:
    sources: tuple[Source, ...]
    output: str
    chapters: ChapterEntries = ()
    cover: str = ''
    image: SpJob | None = None
    cover_name: str = 'Cover'
    track_formats: FilenamePreferences = FilenamePreferences()


def _sources(path, slots, start, end, choices, languages, *, include_video, first_order=0, track_names=None,
             angle=1, delays=(), track_formats=FilenamePreferences(), output_formats=OutputFormats()):
    providers = {}
    targets = dict(delays)
    for order, slot in enumerate(slots, start=first_order):
        if slot['type'] == 'video' and not include_video:
            continue
        provider = str(slot.get('_mpls_source_path') or path)
        key, pid = str(slot.get('_mpls_selection_key') or slot['index']), str(slot['pid'])
        identity = slot_id(slot) or str(slot['index'])
        title = (track_names or {}).get(playlist_key(provider), {}).get(identity)
        language = languages.get(key) or languages.get(pid) or slot.get('language') or 'und'
        details = dict(slot, **title.details) if title and title.details else slot
        target = choices.get(key, choices.get(pid, ''))
        dv = dv_selected(slots, slot) if slot['type'] == 'video' else None
        parameters = output_formats.parameters(details, audio=target or output_formats.audio, dv=dv)
        providers.setdefault(provider, []).append(dict(
            slot, order=order, target=target, _name_evidence=title,
            language=language,
            track_name=formatted_track_name(slot, provider, language, title, track_formats,
                                            window=(start, end), parameters=parameters),
            delay_ms=targets.get(key, targets.get(pid)),
        ))
    return [Source(provider, tuple(rows), start, end, angle if Path(provider) == Path(path) else 1)
            for provider, rows in providers.items()]


def _shared_inputs(sources, timeline_for) -> tuple[Source, ...]:
    """Deduplicate providers by physical relations and combine identical clip windows."""
    if len(sources) < 2:
        return tuple(sources)
    used, groups, combined = set(), {}, []
    for source in sources:
        path = Path(os.path.abspath(source.path))
        playlist = path.suffix.lower() == '.mpls'
        window, key = [], None
        if playlist:
            window = [(i, item) for i, item in enumerate(timeline_for(source.path, source.angle).items)
                      if item.start < source.end and item.end > source.start]
            if window and all('_mpls_occurrences' in slot for slot in source.slots):
                key = (path.parent.parent, tuple(
                    (item.stem, item.stc, item.source_in + max(0, source.start - item.start),
                     item.source_in + min(item.end, source.end) - item.start) for _, item in window
                ))
        selected, shared, relations = [], [], set()
        for slot in source.slots:
            occurrences = slot.get('_mpls_occurrences')
            direct = (playlist and occurrences is not None and slot.get('codec_name') != 'textst'
                      and not any(o and 'subclips' in o for o in occurrences))
            if playlist:
                pairs = ([(item.stem, occurrences[i]['pid']) for i, item in window if occurrences[i]]
                         if direct else slot.get('_mpls_m2ts_pid_pairs', ()))
                signature = {(path.parent.parent / 'STREAM' / (Path(name).stem + '.m2ts'), int(pid))
                             for name, pid in pairs}
            else:
                signature = {(path, int(slot['pid']))}
            if used.intersection(signature):
                continue
            relations.update(signature)
            # An STN slot belongs to its playlist. Only an uninterrupted physical
            # PID can be requested on another provider's identical clip windows.
            if key in groups and direct and len(pairs) == len(window) and len({pid for _, pid in pairs}) == 1:
                shared.append(dict(slot, pid=pairs[0][1], _physical_pid=True))
            else:
                selected.append(slot)
        # Two slots within one provider may exchange PIDs on a repeated clip.
        used.update(relations)
        if shared:
            group = groups[key]
            original = combined[group]
            combined[group] = replace(original, slots=original.slots + tuple(shared))
        if selected:
            if key is not None:
                groups.setdefault(key, len(combined))
            combined.append(replace(source, slots=tuple(selected)))
    return tuple(combined)


def output_timeline(chapter, angle, chapter_titles):
    """Use the scan's chapter numbering for both range validation and chapter output."""
    names = chapter_titles.get(os.path.normcase(os.path.normpath(chapter.file_path))) if chapter_titles else None
    if names and names.blank_end is not None:
        chapter.omit_blank_end(names.blank_end)
    return (chapter.for_angle(angle) if angle != 1 else chapter).timeline


def plan_outputs(main_jobs, sp_jobs, *, main_rows=(), sp_rows=(), chapter_titles=None, track_names=None,
                 chapters_only=False, track_formats=FilenamePreferences(), output_formats=OutputFormats()) -> dict[str, DiscJob]:
    """Resolve attached tracks before decoding or writing any media."""
    jobs = {}
    main_by_key = {int(row.configuration_key): row for row in main_rows}
    linked = {}
    for job in sp_jobs:
        if job.episode_main_mpls_path:
            linked.setdefault(os.path.normcase(os.path.abspath(job.output_path)), []).append(job)

    # The SP scan already removed verified blank end marks. Keep its chapter objects read-only.
    sp_chapters = {job.source_path: job.entry.source.chapter for job in sp_jobs
                   if job.entry.source and job.entry.source.chapter}

    @cache
    def timeline_for(path, angle=1):
        if path in sp_chapters:
            return sp_chapters[path].for_angle(angle).timeline
        return output_timeline(Chapter(path), angle, chapter_titles)

    def chapters_for(path, start, end, *, omit_empty=False):
        names = (chapter_titles or {}).get(os.path.normcase(os.path.normpath(path)))
        return chapter_entries(timeline_for(path), start, end, names, omit_empty=omit_empty)

    def choices(row):
        return dict(zip(map(str, row.audio_tracks), row.audio_codec_choices, strict=True)) if row else {}

    def row_formats(row):
        if getattr(row, "video_encode", None):
            return replace(output_formats, video=row.video_encode)
        return output_formats

    def sp_sources(job, first_order=0, main_angle=1):
        row = sp_rows[job.entry_index - 1] if sp_rows else None
        ext = Path(job.output_path).suffix.lower()
        start, end = 0, 0
        if job.entry.mpls_file:
            timeline = timeline_for(job.source_path, job.entry.angle)
            if (job.episode_main_mpls_path and job.entry.commentary_main
                    and timeline.items != timeline_for(job.episode_main_mpls_path, main_angle).items):
                # Chapter marks can differ. The ordered clip windows must still be identical.
                raise ValueError(translate_text(
                    'SP row {row} does not match the movie timeline or output: {path}'
                ).format(row=job.entry_index, path=job.source_path))
            end = timeline.duration
            if job.entry.chapter_window is not None:
                start, end = job.entry.chapter_window
                if not 0 <= start < end <= timeline.duration:
                    raise ValueError(translate_text('SP row {row} has an invalid chapter range').format(
                        row=job.entry_index))
            elif job.maximum_clips:
                end = timeline.items[job.maximum_clips - 1].end
        sources = _sources(job.source_path, job.slots, start, end, choices(row), dict(job.track_language_overrides),
                           include_video=not job.episode_main_mpls_path and (row.encodes_video if row else ext in ('.mkv', '.mp4')),
                           first_order=first_order, track_names=track_names, angle=job.entry.angle,
                           track_formats=track_formats, output_formats=row_formats(row),
                           delays=row.container_edits.track_delays_ms if row else ())
        if ext not in CONTAINER_SUFFIXES and any(s['delay_ms'] is not None for source in sources for s in source.slots):
            raise ValueError(translate_text(
                'SP output in row {row} cannot store track delays: {path}'
            ).format(row=job.entry_index, path=job.output_path))
        return sources, start, end

    for job in main_jobs:
        for key, name, (start, end) in zip(job.configuration_keys, job.final_outputs, job.windows, strict=True):
            row = main_by_key.get(key)
            sources = _sources(job.mpls_path, job.slots, start, end, choices(row),
                               dict(job.track_language_overrides), include_video=row is None or row.encodes_video,
                               track_names=track_names, angle=job.angle, track_formats=track_formats,
                               output_formats=row_formats(row), delays=row.container_edits.track_delays_ms if row else ())
            # One logical track can have zero, one, or several physical PID relations.
            next_order = len(job.slots)
            for sp in linked.get(os.path.normcase(os.path.abspath(name)), ()):
                if sp.entry.episode_detail:
                    # Check the captured cut against the current sources before any extraction.
                    if (Path(sp.source_path).parent != Path(job.mpls_path).parent
                            or episode_commentary_window(timeline_for(job.mpls_path, job.angle),
                                                         timeline_for(sp.source_path, sp.entry.angle),
                                                         start, end) != sp.entry.chapter_window):
                        raise ValueError(translate_text('SP row {row} has an invalid chapter range').format(
                            row=sp.entry_index))
                attached, _, _ = sp_sources(sp, next_order, job.angle)
                if sp.entry.episode_detail:
                    for provider in attached:
                        for slot in provider.slots:
                            slot['_episode_commentary'] = True
                sources.extend(attached)
                next_order += len(sp.slots)
            output = row.output_path if row else name
            jobs[output] = DiscJob(tuple(sources), output, chapters_for(job.mpls_path, start, end), job.cover_path,
                                   cover_name=track_formats.label("Cover attachment"), track_formats=track_formats)

    for job in sp_jobs:
        if job.episode_main_mpls_path:
            continue
        row = sp_rows[job.entry_index - 1] if sp_rows else None
        output = row.output_path if row else job.output_path
        if Path(job.output_path).suffix.lower() in ('', '.png'):
            jobs[output] = DiscJob((), output, image=job)
            continue
        sources, start, end = sp_sources(job)
        chapters = ()
        if job.entry.mpls_file and (sources or chapters_only):
            chapters = chapters_for(job.source_path, start, end, omit_empty=True)
        jobs[output] = DiscJob(tuple(sources), output, chapters, track_formats=track_formats)
    for job in jobs.values():
        if not job.image and not job.sources and not (chapters_only and job.chapters):
            raise ValueError(translate_text('No tracks are selected for output: {path}').format(path=job.output))
    return {name: replace(job, sources=tuple(replace(source, output=name)
                                            for source in _shared_inputs(job.sources, timeline_for)))
            for name, job in jobs.items()}


def selected_sources(job: DiscJob, keep_dv: bool) -> tuple[Source, ...]:
    if keep_dv:
        return job.sources
    sources = tuple(replace(source, slots=slots) for source in job.sources
                    if (slots := tuple(s for s in source.slots if s.get('_mpls_bucket') != 'DVStreamEntries')))
    if not sources and not job.image:
        raise ValueError(translate_text('No tracks are selected for output: {path}').format(path=job.output))
    return sources


def prepare_disc(job: DiscJob, reader: DiscDemuxer, work: Path, settings, *,
                 primary: DiscMedia | None = None,
                 encode=False, stereo_layout='2d', keep_dv=True, lossless=False, immersive=False, demux=False,
                 progress_name: str = '', extraction_progress: Callable[[int], None] | None = None) -> DiscMedia:
    def report_track_progress(text: str) -> None:
        reader.service._progress(text=reader.service.t('{operation}: {name}').format(
            operation=text, name=progress_name,
        ))

    tracks = []
    warnings = []
    duration, fps = 0, ''
    video_clips = ()
    sources = selected_sources(job, keep_dv)
    for index, source in enumerate(sources):
        if index == 0 and primary is not None:
            media = primary
        else:
            def report(value: int, step=index) -> None:
                extraction_progress((step * 1000 + value) // len(sources))

            media, = reader.extract_ranges((source,), work / f'source-{index}', report if extraction_progress else None)
        if stereo_layout != '2d' and not demux:
            media = prepare_stereo(source, media, work / f'mvc-{index}', stereo_layout, reader.cancel, reader.service._progress)
        if encode:
            def slot_key(slot):
                return slot.get('_mpls_source_path') or source.path, slot.get('_mpls_slot_index')

            pairs = tuple(zip(source.slots, media.tracks, strict=True))
            layers = {slot_key(slot): track.pieces[0].path for slot, track in pairs if track.enhancement}
            physical = {slot['dv_base_pid']: track.pieces[0].path for slot, track in pairs if 'dv_base_pid' in slot}
            for slot, track in pairs:
                if 'dv_base_pid' in slot:
                    continue
                if keep_dv and slot.get('pid') in physical:
                    track = replace(track, layer_path=physical[slot['pid']])
                if slot.get('_mpls_bucket') == 'PrimaryVideoStreamEntries':
                    track = replace(track, layer_path=layers.get(slot_key(slot), ''))
                tracks.append(track)
        else:
            tracks.extend(media.tracks)
        warnings.extend(media.warnings)
        duration = duration or media.duration
        fps = fps or media.fps
        video_clips = video_clips or media.video_clips
    if extraction_progress:
        extraction_progress(1000)
    if progress_name:
        report_track_progress(reader.service.t('Processing tracks'))
    enhancement = next((t.pieces[0].path for t in tracks if t.enhancement), '')
    if demux and enhancement and not any(t.kind == 'video' and not t.enhancement for t in tracks):
        # A separately selected enhancement layer has no base layer to combine with.
        enhancement = ''
        tracks = [replace(t, enhancement=False) for t in tracks]
    tracks = [t for t in tracks if not t.enhancement]
    tracks.sort(key=lambda t: (('video', 'audio', 'subtitles').index(t.kind), t.order))
    if encode:
        # The same playlist can supply several episodes with different first packets.
        # Resolve edited starts once per output, after joining all providers.
        targets = {slot['order']: slot['delay_ms'] for source in sources for slot in source.slots
                   if slot.get('delay_ms') is not None and slot['type'] in ('audio', 'video')}
        if targets:
            video = main_video_track(slot for source in sources for slot in source.slots)
            starts = {t.order: t.pieces[0].timeline_start for t in tracks if t.kind in ('audio', 'video')}
            if video is None or video.get('_mpls_slot_index', 0) != 0:
                reference = reader.omitted_video_start(sources[0], work / 'video-start')
            else:
                reference = starts[video['order']]
            original = disc_delays_ms(starts, reference)
            tracks = [replace(t, delay_ms=targets[t.order] - original[t.order]) if t.order in targets else t
                      for t in tracks]
        enhancement = next((t.layer_path for t in tracks if t.kind == 'video'), '')
    cover = job.cover
    if cover and disc_files.image_path(cover):
        local_cover = work / ('cover' + Path(cover).suffix)
        with disc_files.open_binary(cover) as artwork, local_cover.open('xb') as file:
            shutil.copyfileobj(artwork, file)
        cover = str(local_cover)
    media = DiscMedia(tuple(tracks), duration, job.chapters, cover, fps, enhancement,
                      work_folder=str(work), warnings=tuple(warnings), video_clips=video_clips, cover_name=job.cover_name,
                      edition_part=any(source.edition_part for source in sources))
    if enhancement and not encode:
        profile, layer = inspect_dolby_vision(enhancement, str(work / 'original.rpu'), check_cancel=reader.service._progress)
        mux_dolby_vision_layers(media.video, enhancement, convert_to_p81=profile == 7 and layer == 'MEL')
    suffix = Path(job.output).suffix.lower()
    standalone = not demux and suffix not in CONTAINER_SUFFIXES
    if standalone and len(tracks) == 1 and tracks[0].kind == 'audio':
        if encode:
            codec = {'.m4a': 'aac', '.flac': 'flac', '.opus': 'opus'}.get(suffix, '')
        else:
            codec = 'flac' if lossless and suffix == '.flac' else ''
        media = replace(media, tracks=(replace(tracks[0], target=codec),))
        if codec == 'aac':
            settings = replace(settings, standalone_m4a=True)
    media = prepare_audio(media, work, settings, clean=not standalone,
                          lossless=lossless and not standalone, immersive=immersive or standalone,
                          mp4_output=not demux and suffix == '.mp4',
                          cancel_event=reader.cancel, error_log=reader.error_log,
                          progress=report_track_progress if progress_name else reader.service._progress)
    if job.track_formats.uses_track_parameters:
        # A failed conversion keeps the original. Only the track metadata may follow that
        # change here, since the user has already approved the visible output path.
        by_order = {slot['order']: (source, slot) for source in sources for slot in source.slots
                    if slot['type'] == 'audio'}
        updated = []
        for track in media.tracks:
            if track.kind == 'audio' and track.order in by_order:
                source, slot = by_order[track.order]
                name = slot.get('_name_evidence')
                details = dict(slot, **name.details) if name and name.details else dict(slot)
                if track.channels:
                    details['channels'] = track.channels
                if track.bits:
                    details['bits_per_raw_sample'] = track.bits
                if track.profile:
                    details['profile'] = track.profile
                text = formatted_track_name(slot, source.path, track.language, name, job.track_formats,
                                            window=(source.start, source.end),
                                            parameters=technical_fields(details, target=track.codec))
                track = replace(track, name=text)
            updated.append(track)
        media = replace(media, tracks=tuple(updated))
    return replace(media, warnings=tuple(f'{Path(job.output).name}: {w}' for w in media.warnings))


def _standalone(media: DiscMedia, output: Path, cancel_event) -> None:
    track, = media.tracks
    if track.kind == 'subtitles' and track.codec == 'pgs' and output.suffix.lower() == '.sup':
        if len(track.pieces) > 1 or track.pieces[0].start:
            _join_pgs(track, output)
        else:
            shutil.copyfile(track.pieces[0].path, output)
        return
    if track.pieces[0].start or track.pieces[-1].end + track.early_end_ticks != media.duration or any(
            a.end != b.start for a, b in zip(track.pieces, track.pieces[1:])):
        raise RuntimeError(translate_text('Standalone audio output cannot preserve playlist gaps: {path}').format(path=output))
    if len(track.pieces) == 1 and Path(track.pieces[0].path).suffix.lower() == output.suffix.lower():
        shutil.copyfile(track.pieces[0].path, output)
        return
    if output.suffix.lower() in ('.flac', '.opus') or (
            output.suffix.lower() == '.m4a' and track.codec != 'aac'):
        raise RuntimeError(translate_text('Audio conversion failed for track {track}: {path}').format(
            track=0, path=output))
    if len(track.pieces) == 1:
        inputs = ['-i', track.pieces[0].path]
    else:
        manifest = output.with_suffix('.ffconcat')
        manifest.write_text(''.join("file '" + Path(p.path).as_posix().replace("'", "'\\''") + "'\n"
                                    for p in track.pieces), encoding='utf-8')
        inputs = ['-f', 'concat', '-safe', '0', '-i', str(manifest)]
    result = run_command([require_tool_path('FFMPEG_PATH'), '-nostdin', '-v', 'error', '-n',
                          *inputs, '-map', '0:0', '-c', 'copy', str(output)], cancel_event=cancel_event)
    if result.returncode:
        raise RuntimeError(translate_text('Final track verification failed: {path}').format(path=output))


def _join_pgs(track: Track, path: Path) -> Piece:
    """SUP carries its own cue clock. Preserve the empty time after the last cue of a clip."""
    with path.open('xb') as out:
        for piece in track.pieces:
            with open(piece.path, 'rb') as src:
                while header := bytearray(src.read(13)):
                    if len(header) != 13 or header[:2] != b'PG':
                        raise ValueError(translate_text('Invalid subtitle file: {path}').format(path=piece.path))
                    for offset in (2, 6):
                        stamp = int.from_bytes(header[offset:offset + 4], 'big')
                        if stamp or offset == 2:
                            header[offset:offset + 4] = ((stamp + piece.start) % 2**32).to_bytes(4, 'big')
                    size = int.from_bytes(header[11:], 'big')
                    payload = src.read(size)
                    if len(payload) != size:
                        raise ValueError(translate_text('Invalid subtitle file: {path}').format(path=piece.path))
                    out.write(header)
                    out.write(payload)
    return Piece(str(path), 0, track.pieces[-1].end)


def _mux(command: list[str], path: Path, cancel_event, progress: Callable[[int], None] | None = None) -> None:
    if progress is not None:
        # GUI mode distinguishes actual mux progress from localized input preparation messages.
        command = [command[0], '--gui-mode', '--output-charset', 'UTF-8', *command[1:]]
    # Long fallback playlists can exceed the Windows command line length.
    if sum(len(arg) + 3 for arg in command) > 28000:
        options = path.with_suffix('.options.json')
        options.write_text(json.dumps(command[1:], ensure_ascii=False), encoding='utf-8')
        command = [command[0], '@' + str(options)]
    if progress is None:
        result = run_command(command, cancel_event=cancel_event, log_template='Mux command: {command}')
    else:
        result = run_command_with_progress(
            command, progress_pattern=r'#GUI#progress\s+(\d{1,3})%', progress=progress,
            progress_template=translate_text('Progress: {percent}%'),
            cancel_event=cancel_event, log_template='Mux command: {command}',
        )
    if result.returncode not in (0, 1) or not path.is_file() or not path.stat().st_size:
        raise RuntimeError(translate_text('mkvmerge failed for: {path}').format(path=path))


def _join_textst(parts: tuple[Piece, ...], path: Path, cancel_event) -> Piece:
    # mkvmerge appends subtitles at the end of the longest track in the file.
    # Join in an isolated MKS so the main video's duration cannot move a cue.
    args = [require_tool_path('MKV_MERGE_PATH'), '-o', str(path), parts[0].path]
    for previous, current in zip(parts, parts[1:]):
        first_ms, _ = current.cue_bounds_ms
        _, last_ms = previous.cue_bounds_ms
        pause = round((current.start - previous.start) / 90) + first_ms - last_ms
        args.extend(['+', '--sync', f'0:{pause}', current.path])
    _mux(args, path, cancel_event)
    return Piece(str(path), parts[0].start, parts[-1].end)


def subtitle_pieces(track: Track, work: Path, index: int, cancel_event) -> tuple[Piece, ...]:
    if len(track.pieces) > 1:
        if track.codec == 'pgs':
            return (_join_pgs(track, work / f'sub-{index}.sup'),)
        if track.codec == 'textst':
            return (_join_textst(track.pieces, work / f'sub-{index}.mks', cancel_event),)
    return track.pieces


def mux_disc(media: DiscMedia, output_file: str, work: Path, *, encoded_video_file='', encoded_videos: tuple[str, ...] = (),
             video_timestamps_file='', encoded_video_hdr=None, encoded_video_bt709=False,
             subtitle_file='', subtitle_language='', compress_pgs=False, save_gaps=False, cancel_event=None,
             mux_progress: Callable[[int], None] | None = None, verify_mp4=None) -> str:
    """One final mux. Input-local IDs are independent of transport PIDs and STN slot numbers."""
    output = Path(output_file)
    reason = ''
    if output.suffix.lower() == '.mp4':
        def stage_video(track, path):
            command = [require_tool_path('MKV_MERGE_PATH'), '-o', str(path), '--timestamp-scale', '10000',
                       '-A', '-S', '-M', '--no-chapters']
            if encoded_video_file:
                if video_timestamps_file:
                    command += ['--timestamps', f'0:{video_timestamps_file}']
                command.extend(matroska_static_hdr_arguments(encoded_video_hdr))
                if encoded_video_bt709:
                    command += ['--color-matrix-coefficients', '0:1', '--color-transfer-characteristics', '0:1',
                                '--color-primaries', '0:1', '--color-range', '0:1']
            elif track.fps or media.fps:
                command += ['--default-duration', f'0:{track.fps or media.fps}fps']
            command.append(encoded_video_file or track.pieces[0].path)
            _mux(command, path, cancel_event, mux_progress)

        def create_mp4():
            videos = [t for t in media.tracks if t.kind == 'video']
            incompatible = mp4.incompatibility(
                videos=len(videos), subtitles=subtitle_file or any(t.kind == 'subtitles' for t in media.tracks),
                stereo=any(t.stereo_mode or t.mvc_path for t in videos), gaps=save_gaps,
            )
            if incompatible:
                raise ValueError(incompatible)
            if encoded_videos or media.chapter_file:
                raise ValueError(translate_text('The selected video or chapter layout requires Matroska.'))
            return mp4.disc_output(media, work, stage_video, cancel_event, encoded=bool(encoded_video_file),
                                   timed=bool(video_timestamps_file))

        reason = mp4.attempt(create_mp4, output, cancel_event, verify_mp4)
        if not reason:
            return ''
        output = output.with_suffix('.mkv')

    temporary = work / ('output' + output.suffix)
    if output.exists():
        raise FileExistsError(output)
    if output.suffix.lower() not in CONTAINER_SUFFIXES:
        _standalone(media, temporary, cancel_event)
    else:
        tracks = list(media.tracks)
        if subtitle_file:
            codec = 'pgs' if Path(subtitle_file).suffix.lower() == '.sup' else 'external'
            tracks.append(Track('subtitles', codec, subtitle_language or 'und',
                                (Piece(subtitle_file, 0, media.duration),)))
        if not tracks:
            raise ValueError(translate_text('No tracks are selected for output: {path}').format(path=output))
        args = [require_tool_path('MKV_MERGE_PATH'), '-o', str(temporary)]
        if media.edition_part:
            args.extend(['--timestamp-scale', str(media.timestamp_scale)])
        chapter_file = media.chapter_file
        if chapter_file:
            if media.shift:
                args.extend(['--chapter-sync', str(round(media.shift / 90))])
            args.extend(['--chapters', chapter_file])
        elif media.chapters:
            chapter = work / 'chapters.txt'
            chapter.write_text(chapter_document(media.chapters, 'txt', media.shift), encoding='utf-8-sig')
            args.extend(['--chapters', str(chapter)])
        if media.cover:
            with open(media.cover, 'rb') as file:
                png = file.read(8) == b'\x89PNG\r\n\x1a\n'
            args.extend(['--attachment-name', media.cover_name + ('.png' if png else '.jpg'),
                         '--attachment-mime-type', 'image/png' if png else 'image/jpeg', '--attach-file', media.cover])
        inputs, order, joins = [], [], []
        audio_runs = {}
        file_id = 0
        replacement_count = len(encoded_videos) if encoded_videos else int(bool(encoded_video_file))
        if replacement_count and replacement_count != sum(track.kind == 'video' for track in tracks):
            raise ValueError(translate_text('Final track verification failed: {path}').format(path=output))
        staged_videos = iter(encoded_videos)
        for index, track in enumerate(tracks):
            parts = subtitle_pieces(track, work, index, cancel_event)
            if track.kind == 'audio':
                runs = track.audio_runs or tuple((p.timeline_start / PTS_HZ, (p.end - p.start) / PTS_HZ)
                                                 for p in parts)
                offset = media.shift / PTS_HZ + track.delay_ms / 1000
                audio_runs[index] = tuple((start + offset, length) for start, length in runs)
            staged = bool(encoded_videos) and track.kind == 'video'
            encoded = bool(encoded_video_file) and track.kind == 'video'
            if staged or encoded:
                parts = (replace(parts[0], path=next(staged_videos) if staged else encoded_video_file),)
            order.append(f'{file_id}:0')
            for part_index, piece in enumerate(parts):
                if part_index:
                    inputs.append('+')
                    joins.append(f'{file_id}:0:{file_id-1}:0')
                    previous = parts[part_index - 1]
                    # mkvmerge appends after the last sample, which can fall either
                    # side of the authored cut by part of a frame.
                    end = (previous.timeline_start + previous.sample_duration
                           if previous.sample_duration else previous.end)
                    delay = round((piece.timeline_start - end) / 90)
                else:
                    # Subsequent joins are relative to the previous part. Shift the track only once.
                    delay = round((piece.timeline_start + media.shift) / 90) + track.delay_ms
                inputs.append('--no-chapters')
                if track.codec == 'truehd' and piece.path.lower().endswith('.thd+ac3'):
                    # The second input-local track is the embedded AC-3 compatibility stream.
                    inputs += ['--audio-tracks', '0']
                if track.language:
                    inputs += ['--language', f'0:{track.language}']
                if track.stereo_mode:
                    inputs += ['--stereo-mode', f'0:{track.stereo_mode}']
                if track.forced:
                    inputs += ['--forced-display-flag', '0:1']
                if track.default:
                    inputs += ['--default-track-flag', '0:1']
                if track.name:
                    inputs += ['--track-name', f'0:{track.name}']
                if track.codec == 'pgs':
                    inputs.extend(pgs_compression_args(compress_pgs))
                if (media.edition_part and track.codec == 'flac' and media.fps
                        and len(parts) == 1 and piece.path.lower().endswith('.flac')):
                    inputs.extend(flac_timestamps(piece.path, work, index, NS / Fraction(media.fps)))
                if staged:
                    delay = 0
                elif encoded:
                    if video_timestamps_file:
                        inputs += ['--timestamps', f'0:{video_timestamps_file}']
                        delay = 0
                    inputs.extend(matroska_static_hdr_arguments(encoded_video_hdr))
                    if encoded_video_bt709:
                        inputs.extend(['--color-matrix-coefficients', '0:1', '--color-transfer-characteristics', '0:1',
                                       '--color-primaries', '0:1', '--color-range', '0:1'])
                elif track.kind == 'video' and not track.stereo_mode and (track.fps or media.fps):
                    inputs += ['--default-duration', f'0:{track.fps or media.fps}fps']
                if delay:
                    inputs += ['--sync', f'0:{delay}']
                inputs.append(piece.path)
                file_id += 1
        if joins:
            args += ['--append-mode', 'track', '--append-to', ','.join(joins)]
        args += ['--track-order', ','.join(order), *inputs]
        _mux(args, temporary, cancel_event, mux_progress)
        actual = _identify_tracks(str(temporary))
        if [row['type'] for row in actual] != [t.kind for t in tracks]:
            raise RuntimeError(translate_text('Final track verification failed: {path}').format(path=output))
        for row, track in zip(actual, tracks):
            props = row['properties']
            if track.stereo_mode and props.get('stereo_mode') != track.stereo_mode:
                raise RuntimeError(translate_text('Final track verification failed: {path}').format(path=output))
            if track.name and props.get('track_name') != track.name:
                raise RuntimeError(translate_text('Final track name verification failed: {path}').format(path=output))
            if track.language and normalize_track_language(track.language) not in {
                    normalize_track_language(props.get(k) or 'und') for k in ('language', 'language_ietf')}:
                raise RuntimeError(translate_text('Final track language verification failed: {path}').format(path=output))
            expected_codec = {
                'textst': 'S_HDMV/TEXTST', 'pgs': 'S_HDMV/PGS', 'truehd': 'A_TRUEHD',
                'ac3': 'A_AC3', 'eac3': 'A_EAC3', 'flac': 'A_FLAC', 'opus': 'A_OPUS',
                'dts': 'A_DTS', 'dts_hd': 'A_DTS', 'dts_hd_ma': 'A_DTS',
            }.get(track.codec)
            if expected_codec and props.get('codec_id') != expected_codec:
                raise RuntimeError(translate_text('Final track verification failed: {path}').format(path=output))
            # A projected text track can deliberately contain only its header on a caption-free interval.
            empty_text = media.edition_part and track.codec == 'external' and subtitle_file.endswith('.mks')
            if not empty_text and any(str(props.get(k)) == '0' for k in ('tag_number_of_bytes', 'tag_number_of_frames')):
                raise RuntimeError(translate_text('Final track verification failed: {path}').format(path=output))
        if save_gaps:
            duration = (media.duration + media.shift) / PTS_HZ
            for runs in audio_runs.values():
                start, length = runs[-1]
                duration = max(duration, start + length)
            write_audio_gap_sidecar(str(temporary), audio_runs, duration, actual)

    if output.exists():
        raise FileExistsError(output)
    if not temporary.is_file() or not temporary.stat().st_size:
        raise RuntimeError(translate_text('Final track verification failed: {path}').format(path=output))
    if save_gaps and os.path.isfile(audio_gap_sidecar_path(str(temporary))):
        sidecar = Path(audio_gap_sidecar_path(str(output)))
        if sidecar.exists():
            raise FileExistsError(sidecar)
        os.replace(audio_gap_sidecar_path(str(temporary)), sidecar)
        try:
            os.replace(temporary, output)
        except OSError:
            sidecar.unlink()
            raise
    else:
        os.replace(temporary, output)
    return reason
