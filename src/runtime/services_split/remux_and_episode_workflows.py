"""Auto-generated split target: remux_and_episode_workflows."""
import copy
import os
import re
import shutil
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from contextvars import copy_context
from dataclasses import replace
from itertools import groupby
from pathlib import Path
from typing import Optional

from src.bdmv.auto_selection import select_tracks
from src.bdmv.chapter import Chapter, PTS_HZ
from src.bdmv.disc import playlist_metadata
from src.bdmv.metadata import read_metadata
from src.bdmv.mpls import tracks_for_windows
from src.core.app_config import RemuxPreferences
from src.core.disc_options import DiscSelection
from src.core import disc_files
from src.core.i18n import translate_text
from src.core.media_language import normalize_track_language
from src.core.tool_paths import require_tool_path, tool_path
from src.exports.utils import (
    get_time_str,
    force_remove_file,
    mkvmerge_cancellation_scope,
    print_terminal_line,
    run_command,
)
from src.runtime.audio_conversion import (
    audio_gap_sidecar_path,
    mux_with_audio_conversion,
)
from src.runtime.matroska_input import prepare_mp4_input, signature
from src.runtime.mvc import MvcSequence
from src.runtime.ordered_chapters import NS, EditionProgress, prepare_edition
from src.runtime.edition_subtitles import EditionSubtitles
from src.runtime.output_files import copy_path_atomically, validate_output_directory
from src.runtime.remux import RemuxMainJob, RemuxRequest, main_windows, disc_output_name, validate_remux_tools
from src.runtime.sp import SpEntry, SpJob, SpSource, media_track_key
from src.runtime.disc_demux import DiscDemuxer, DiscMedia
from src.runtime.track_files import check_demux_bases, export_tracks, track_media
from src.runtime.stream_naming import CONTAINER_SUFFIXES, OutputFormats
from src.runtime.disc_editions import plan_editions, render_group
from src.runtime.disc_pipeline import (
    DiscJob, mux_disc, output_timeline, plan_outputs, prepare_disc, selected_sources,
)
from src.runtime.encode import EncodeRequest, EncodeRow
from src.runtime.encode_tracks import disc_video, isolate_video, track_script, video_row
from src.runtime.encode_results import (
    EncodeBatchResult,
    EncodeRowResult,
    EncodeTaskFailure,
    write_encode_row_error_report,
)
from .service_base import BluraySubtitleServiceBase
from .. import TaskCancelled


def _output_labels(t, is_sp: bool, current: int, total: int, name: str) -> tuple[str, str, str]:
    fields = dict(current=current, total=total, name=name)
    if is_sp:
        preparing = t('Preparing SP {current}/{total}: {name}')
        extracting = t('Extracting SP {current}/{total}: {name}')
        title = t('SP {current}/{total} · {name}')
    else:
        preparing = t('Preparing episode {current}/{total}: {name}')
        extracting = t('Extracting main title {current}/{total}: {name}')
        title = t('Main title {current}/{total} · {name}')
    return preparing.format(**fields), extracting.format(**fields), title.format(**fields)


def _mux_label(t, output: str, progress_name: str) -> str:
    operation = t('Muxing MP4') if output.lower().endswith('.mp4') else (
        t('Muxing final Matroska output') if Path(output).suffix.lower() in CONTAINER_SUFFIXES else t('Saving track'))
    return t('{operation}: {name}').format(operation=operation, name=progress_name)


def _batch_progress(report, main_count: int, counted_sp: list[bool]):
    """Share one 0–1000 bar across independent outputs, including concurrent encoders."""
    # An SP-only export without videos can still advance by completed output.
    if not main_count and not any(counted_sp):
        counted_sp = [True] * len(counted_sp)
    sp_count = sum(counted_sp)
    main_weight = (600 if sp_count else 1000) / main_count if main_count else 0
    sp_weight = (400 if main_count else 1000) / sp_count if sp_count else 0
    weights = [main_weight] * main_count + [sp_weight if counted else 0 for counted in counted_sp]
    completed = [0.0] * len(weights)
    previous = -1
    lock = threading.Lock()

    def update(index: int, fraction: float, text: str | None = None) -> None:
        nonlocal previous
        with lock:
            # Retries can restart at zero. Only the workflow can report 100%,
            # after final muxing, verification and any companion file copies.
            completed[index] = max(completed[index], weights[index] * fraction)
            value = min(999, round(sum(completed)))
            if text or value != previous:
                report(value, text)
                previous = value

    return update


def _remove_disc_work(work: Path) -> None:
    """Best-effort cleanup must not hide a cancellation or an already published output."""
    for delay in (0.1, 0.4, 1.0, 0):
        try:
            shutil.rmtree(work)
            return
        except OSError as error:
            # Windows can briefly retain the muxer's file handles after it exits.
            if delay and getattr(error, 'winerror', None) == 32:
                time.sleep(delay)
                continue
            print_terminal_line(translate_text(
                'Could not remove temporary disc directory {path}. {error}'
            ).format(path=work, error=error), translate=False)
            return


class RemuxEpisodeWorkflowsMixin(BluraySubtitleServiceBase):

    def _prepare_remux_main_jobs(self, request: RemuxRequest) -> tuple[str, list[RemuxMainJob]]:
        """Resolve every selected main playlist and all output paths before the first write."""
        track_selection = request.track_selection_config or {}
        alternate_mpls_by_main = {
            os.path.normcase(os.path.abspath(main_path)): tuple(paths or ())
            for main_path, paths in (request.main_alternate_mpls or {}).items()
            if str(main_path).strip()
        }
        validate_output_directory(request.output_folder)
        if not request.configuration:
            if request.selected_mpls or not any(entry.selected for entry in request.sp_entries):
                raise ValueError(translate_text('Task configuration is empty'))
        elif not request.selected_mpls:
            raise ValueError(translate_text('Main MPLS is not selected'))

        configuration = {
            int(key): dict(value)
            for key, value in request.configuration.items()
            if isinstance(value, dict)
        }
        if len(configuration) != len(request.configuration):
            raise ValueError(translate_text('Task configuration contains an invalid row'))
        ordered_keys = sorted(configuration)
        if len(request.episode_output_names) != len(ordered_keys):
            raise ValueError(translate_text(
                'The number of episode output names ({name_count}) must match the task row count ({row_count})'
            ).format(name_count=len(request.episode_output_names), row_count=len(ordered_keys)))
        if len(request.episode_subtitle_languages) != len(ordered_keys):
            raise ValueError(translate_text(
                'The number of subtitle languages ({language_count}) must match the task row count ({row_count})'
            ).format(language_count=len(request.episode_subtitle_languages), row_count=len(ordered_keys)))
        if len(request.subtitle_files) != len(ordered_keys):
            raise ValueError(translate_text(
                'Could not map all selected subtitle files to the selected main playlists'
            ))
        missing_subtitle = next(
            (
                str(subtitle_path).strip()
                for subtitle_path in request.subtitle_files
                if str(subtitle_path).strip() and not os.path.isfile(str(subtitle_path).strip())
            ),
            '',
        )
        if missing_subtitle:
            raise FileNotFoundError(
                translate_text('Subtitle file does not exist: {path}').format(path=missing_subtitle)
            )

        row_position = {key: position for position, key in enumerate(ordered_keys)}
        dst_folder = request.output_folder
        unmatched_keys = set(ordered_keys)
        selected_paths: set[str] = set()
        jobs: list[RemuxMainJob] = []

        for folder, selected_mpls in request.selected_mpls:
            selected_conf = {'folder': folder, 'selected_mpls': selected_mpls}
            selected_path = self._resolve_mpls_path_from_conf(selected_conf, request.bdmv_path)
            selected_norm = os.path.normcase(os.path.abspath(selected_path))
            if selected_norm in selected_paths:
                raise ValueError(
                    translate_text('Selected main playlist is duplicated: {path}').format(path=selected_path)
                )
            selected_paths.add(selected_norm)
            if not disc_files.control_exists(selected_path):
                raise FileNotFoundError(
                    translate_text('Selected main playlist does not exist: {path}').format(path=selected_path)
                )

            matching_keys = [
                key for key in ordered_keys
                if os.path.normcase(os.path.abspath(
                    self._resolve_mpls_path_from_conf(configuration[key], request.bdmv_path)
                )) == selected_norm
            ]
            if not matching_keys:
                raise ValueError(
                    translate_text('Selected main playlist has no task rows: {path}').format(path=selected_path)
                )
            matching_keys.sort(
                key=lambda key: int(
                    configuration[key].get('chapter_index')
                    or configuration[key].get('start_at_chapter')
                    or 1
                )
            )
            unmatched_keys.difference_update(matching_keys)
            configurations = [configuration[key] for key in matching_keys]
            bdmv_indexes = {int(conf.get('bdmv_index') or 0) for conf in configurations}
            if len(bdmv_indexes) != 1 or next(iter(bdmv_indexes)) <= 0:
                raise ValueError(
                    translate_text('Main playlist task rows have inconsistent disc indexes: {path}').format(
                        path=selected_path
                    )
                )
            for key in matching_keys:
                conf = configuration[key]
                try:
                    start_chapter = int(conf.get('start_at_chapter') or conf.get('chapter_index') or 0)
                    end_chapter = int(conf.get('end_at_chapter') or 0)
                except (TypeError, ValueError) as error:
                    raise ValueError(
                        translate_text('Invalid task configuration in row {row}').format(
                            row=row_position[key] + 1
                        )
                    ) from error
                if end_chapter > 0 and start_chapter >= end_chapter:
                    raise ValueError(
                        translate_text('End chapter must be greater than start chapter in row {row}').format(
                            row=row_position[key] + 1
                        )
                    )

            mpls_path = selected_path
            angle = int(configurations[0].get('angle', 1))
            if any(int(conf.get('angle', 1)) != angle for conf in configurations):
                raise ValueError(translate_text('Cannot batch different playlist angles or tracks.'))
            timeline = output_timeline(Chapter(mpls_path), angle, request.chapter_titles)
            windows = main_windows(timeline, configurations, request.movie_mode)
            root = Path(mpls_path).parents[2]
            if request.disc_covers is None:
                metadata = read_metadata(root)
                image = metadata.artwork(metadata.preferred())
                cover = image.path if image else ''
            else:
                cover = request.disc_covers[os.path.normcase(os.path.abspath(root))]
                if cover and not disc_files.isfile(cover):
                    raise FileNotFoundError(translate_text('Cover image unavailable · {path}').format(path=cover))

            final_outputs: list[str] = []
            for key in matching_keys:
                position = row_position[key]
                output_name = disc_output_name(str(request.episode_output_names[position] or ''), position + 1)
                final_outputs.append(os.path.join(dst_folder, output_name))

            selection_key = media_track_key('main', mpls_path)
            main_track_configuration = dict(track_selection.get(selection_key) or {})
            if selection_key not in track_selection:
                if request.track_selection_config is not None:
                    raise ValueError(translate_text('No track selection was captured for {path}.').format(path=mpls_path))
                streams = self._mpls_track_streams(mpls_path)
                audio_tracks, subtitle_tracks = select_tracks(
                    tracks_for_windows(streams, timeline, windows), DiscSelection(), RemuxPreferences.ocr_confidence_threshold,
                )
                main_track_configuration.update(audio=audio_tracks, subtitle=subtitle_tracks)
            alternate_mpls_paths = tuple(
                os.path.normpath(path)
                for path in alternate_mpls_by_main.get(selected_norm, ())
                if str(path).strip()
            )
            selected_pid_slots = self._selected_pid_slots_for_mpls(
                mpls_path,
                main_track_configuration,
                alternate_mpls_paths=alternate_mpls_paths, windows=windows,
            )
            languages = (request.track_language_config or {}).get(selection_key, {})
            jobs.append(RemuxMainJob(
                configuration_keys=tuple(matching_keys),
                bdmv_index=next(iter(bdmv_indexes)),
                windows=windows,
                cover_path=cover,
                mpls_path=mpls_path,
                final_outputs=tuple(os.path.normpath(path) for path in final_outputs),
                slots=tuple(selected_pid_slots),
                m2ts_file_details=tuple(str(conf.get('m2ts_file_detail') or '').strip() for conf in configurations),
                track_language_overrides=tuple(languages.items()),
                movie=bool(configurations[0].get('movie', request.movie_mode)), angle=angle,
            ))

        if unmatched_keys:
            first_key = min(unmatched_keys)
            unmatched_path = self._resolve_mpls_path_from_conf(
                configuration[first_key], request.bdmv_path
            )
            raise ValueError(
                translate_text('Task row references an unselected main playlist: {path}').format(
                    path=unmatched_path
                )
            )

        occupied = set()
        for job in jobs:
            for output in job.final_outputs:
                key = os.path.normcase(os.path.abspath(output))
                if key in occupied:
                    raise ValueError(translate_text('Duplicate output path: {path}').format(path=output))
                occupied.add(key)
                if not request.demux and os.path.exists(output):
                    raise FileExistsError(translate_text('Output file already exists: {path}').format(path=output))
        return dst_folder, jobs

    def _prepare_sp_jobs(
            self,
            entries: tuple[SpEntry, ...],
            destination_folder: str,
            main_jobs: list[RemuxMainJob],
            track_selection_config: dict[str, dict[str, list[str]]] | None,
            track_language_config: dict[str, dict[str, str]],
            *, movie_mode: bool = False, demux: bool = False,
    ) -> list[SpJob]:
        """Resolve selected SP rows and all exact outputs before the first write."""
        episode_targets_by_detail: dict[
            tuple[int, str], list[tuple[str, str]]
        ] = {}
        occupied_outputs: dict[str, str] = {}
        for main_job in main_jobs:
            for output_path in main_job.final_outputs:
                normalized_output = os.path.normcase(os.path.abspath(output_path))
                occupied_outputs[normalized_output] = 'main'
            if movie_mode or main_job.movie:
                continue
            for detail, output_path in zip(
                    main_job.m2ts_file_details, main_job.final_outputs):
                detail = str(detail or '').strip()
                if detail:
                    episode_targets_by_detail.setdefault(
                        (main_job.bdmv_index, detail), []
                    ).append((
                        os.path.abspath(output_path),
                        main_job.mpls_path,
                    ))

        planned_jobs: list[SpJob] = []
        for entry_index, entry in enumerate(entries, start=1):
            if not entry.selected:
                continue
            entry.validate_output_name(entry_index)
            if entry.bdmv_index <= 0:
                raise ValueError(
                    translate_text('SP row {row} has an invalid Blu-ray disc index').format(
                        row=entry_index
                    )
                )
            disc_root = os.path.abspath(os.path.normpath(entry.bdmv_root)) if entry.bdmv_root else ''
            playlist_folder = os.path.join(disc_root, 'BDMV', 'PLAYLIST') if disc_root else ''
            stream_folder = os.path.join(disc_root, 'BDMV', 'STREAM') if disc_root else ''
            if not disc_files.isdir(playlist_folder) or not disc_files.isdir(stream_folder):
                raise FileNotFoundError(
                    translate_text('SP row {row} has no matching Blu-ray directory').format(
                        row=entry_index
                    )
                )

            if entry.mpls_file:
                source_path = os.path.abspath(os.path.join(playlist_folder, entry.mpls_file))
                if not disc_files.control_exists(source_path):
                    raise FileNotFoundError(
                        translate_text('SP source does not exist in row {row}: {path}').format(
                            row=entry_index,
                            path=source_path,
                        )
                    )
            else:
                if not entry.m2ts_files:
                    raise ValueError(
                        translate_text('SP row {row} has no source file').format(row=entry_index)
                    )
                source_paths = [
                    os.path.abspath(os.path.join(stream_folder, filename))
                    for filename in entry.m2ts_files
                ]
                missing_source = next(
                    (path for path in source_paths if not disc_files.isfile(path)),
                    '',
                )
                if missing_source:
                    raise FileNotFoundError(
                        translate_text('SP source does not exist in row {row}: {path}').format(
                            row=entry_index,
                            path=missing_source,
                        )
                    )
                source_path = source_paths[0]

            # Reuse track, timing and language data only while the source still matches the scan.
            if entry.source and not entry.source.matches(source_path):
                current = None
                if entry.mpls_file:
                    chapter, _, mpls = playlist_metadata(source_path)
                    if mpls is not None:
                        tracks = self._mpls_track_streams(source_path, mpls=mpls)
                        current = SpSource.capture(source_path, tracks, chapter)
                entry = replace(entry, source=current)
            chapter = entry.source.chapter if entry.source else None
            if chapter:
                items = chapter.in_out_time
                first_m2ts_path = os.path.join(stream_folder, items[0][0] + '.m2ts') if items else ''
            elif entry.mpls_file:
                first_m2ts_path, _ = self._probe_m2ts_for_remux_source(source_path)
                first_m2ts_path = os.path.abspath(first_m2ts_path) if first_m2ts_path else ''
            else:
                first_m2ts_path = source_path
            if not first_m2ts_path or not disc_files.isfile(first_m2ts_path):
                raise FileNotFoundError(
                    translate_text('SP source does not exist in row {row}: {path}').format(
                        row=entry_index,
                        path=first_m2ts_path or source_path,
                    )
                )

            output_path = entry.output_path(destination_folder)
            is_image_output = (
                output_path.lower().endswith('.png')
                or not os.path.splitext(os.path.basename(output_path))[1]
            )
            streams = entry.source.tracks if entry.source else ()
            if not entry.source and not entry.mpls_file and not is_image_output:
                streams = self._m2ts_track_streams(source_path, with_languages=True)
            if is_image_output:
                selected_tracks = {}
            elif track_selection_config is None:
                if not streams and entry.mpls_file:
                    streams = self._mpls_track_streams(source_path)
                audio, subtitles = select_tracks(streams, DiscSelection(), RemuxPreferences.ocr_confidence_threshold)
                selected_tracks = {'audio': audio, 'subtitle': subtitles}
            elif entry.track_key not in track_selection_config:
                raise ValueError(
                    translate_text('SP row {row} has no captured track selection').format(
                        row=entry_index
                    )
                )
            else:
                selected_tracks = track_selection_config.get(entry.track_key) or {}

            selected_pid_slots: list[dict[str, object]] = []
            if entry.mpls_file and not is_image_output:
                captured = {'playlist_tracks': streams} if streams else {}
                selected_pid_slots = self._selected_pid_slots_for_mpls(
                    source_path, selected_tracks, **captured
                )
            elif not is_image_output:
                for kind in ('video', 'audio', 'subtitle'):
                    wanted = {str(value) for value in selected_tracks.get(kind) or []}
                    all_video = kind == 'video' and kind not in selected_tracks
                    for stream in streams:
                        if stream['codec_type'] != kind or stream.get('_mpls_append_compatible') is False:
                            continue
                        key = str(stream['index'])
                        if key in wanted or all_video:
                            selected_pid_slots.append(dict(stream, type='subtitles' if kind == 'subtitle' else kind))
                            wanted.discard(key)
                    if wanted:
                        raise ValueError(translate_text('Selected tracks are unavailable in {path}. {tracks}').format(
                            path=source_path, tracks=', '.join(sorted(wanted))))

            normalized_output = os.path.normcase(output_path)
            episode_main_mpls_path = ''
            matching_episode_targets = (
                episode_targets_by_detail.get(
                    (entry.bdmv_index, entry.episode_detail or entry.m2ts_file_detail.strip()), []
                )
                if not entry.standalone and (entry.chapter_window is None or entry.episode_detail)
                else []
            )
            if entry.episode_detail and (len(matching_episode_targets) != 1 or not entry.chapter_window
                                         or not entry.mpls_file or entry.commentary_main):
                raise ValueError(translate_text('SP row {row} has an invalid chapter range').format(row=entry_index))
            if entry.commentary_main and not entry.standalone:
                # The request captured one exact, same-disc movie match before trimming.
                # Only a checked commentary row can contribute its selected tracks.
                movies = [job for job in main_jobs if job.movie and job.bdmv_index == entry.bdmv_index
                          and os.path.basename(job.mpls_path) == entry.commentary_main
                          and os.path.normcase(os.path.abspath(os.path.dirname(job.mpls_path)))
                          == os.path.normcase(playlist_folder)]
                if (not entry.mpls_file or len(movies) != 1 or len(movies[0].final_outputs) != 1
                        or os.path.normcase(os.path.abspath(movies[0].final_outputs[0])) != normalized_output):
                    raise ValueError(translate_text(
                        'SP row {row} does not match the movie timeline or output: {path}'
                    ).format(row=entry_index, path=output_path))
                episode_main_mpls_path = movies[0].mpls_path
                entry = replace(entry, chapter_window=movies[0].windows[0])
            elif len(matching_episode_targets) == 1:
                target_output, episode_main_mpls_path = matching_episode_targets[0]
                visible_output_name = os.path.normcase(os.path.normpath(
                    entry.output_name.replace('/', os.sep)
                ))
                target_output_name = os.path.normcase(os.path.basename(target_output))
                if visible_output_name != target_output_name:
                    raise ValueError(
                        translate_text('SP row {row} does not match a planned episode output: {path}').format(
                            row=entry_index,
                            path=output_path,
                        )
                    )
                output_path = os.path.abspath(os.path.normpath(target_output))
                normalized_output = os.path.normcase(output_path)
            else:
                if normalized_output in occupied_outputs:
                    raise ValueError(
                        translate_text('Duplicate output path: {path}').format(path=output_path)
                    )
                if (not demux or is_image_output) and os.path.exists(output_path):
                    raise FileExistsError(
                        translate_text('Output file already exists: {path}').format(path=output_path)
                    )
                occupied_outputs[normalized_output] = 'sp'

            language_overrides = track_language_config.get(entry.track_key) or {}
            if not demux and language_overrides and Path(output_path).suffix.lower() not in CONTAINER_SUFFIXES:
                # The editor also snapshots unchanged languages and unselected tracks.
                changed = is_image_output
                for slot in selected_pid_slots:
                    if slot['type'] == 'video':
                        continue
                    key = str(slot.get('_mpls_selection_key') or slot['index'])
                    language = language_overrides.get(key) or language_overrides.get(str(slot['pid']))
                    if language and normalize_track_language(language) != normalize_track_language(slot.get('language')):
                        changed = True
                        break
                if changed:
                    raise ValueError(translate_text(
                        'Track languages cannot be applied to SP output in row {row}: {path}'
                    ).format(row=entry_index, path=output_path))
            loop = 0
            if entry.mpls_file and not is_image_output:
                loop = chapter.loop_clip_count() if chapter else self._detect_sp_looping_mpls(source_path)
            planned_jobs.append(SpJob(
                entry_index=entry_index,
                entry=entry,
                source_path=source_path,
                first_m2ts_path=first_m2ts_path,
                output_path=output_path,
                episode_main_mpls_path=episode_main_mpls_path,
                slots=tuple(selected_pid_slots),
                maximum_clips=loop or 0,
                track_language_overrides=tuple(language_overrides.items()),
            ))
        return planned_jobs

    def episodes_remux(
            self,
            request: RemuxRequest,
            cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """Run a captured disc request using only its planned sources and selected tracks."""
        self.remux_warnings = []
        self.mp4_fallbacks.clear()
        self._language_code = request.language_code
        self.allow_partial_missing_non_video_tracks = bool(
            request.allow_partial_missing_non_video_tracks
        )
        dst_folder, jobs = self._prepare_remux_main_jobs(request)
        sp = self._prepare_sp_jobs(
            request.sp_entries, dst_folder, jobs, request.track_selection_config, request.track_language_config or {},
            movie_mode=request.movie_mode, demux=request.demux,
        )
        plans = plan_outputs(jobs, sp, chapter_titles=request.chapter_titles, track_names=request.track_names,
                             track_formats=request.track_formats,
                             output_formats=OutputFormats(audio="flac" if request.convert_lossless_audio_to_flac else "",
                                                          immersive=request.convert_immersive_audio_to_flac,
                                                          keep_dv=request.mux_dolby_vision),
                             chapters_only=request.demux and request.export_chapters)
        if not request.demux:
            planned = {os.path.normcase(path) for path in plans}
            for path in plans:
                if path.lower().endswith('.mp4'):
                    fallback = path[:-4] + '.mkv'
                    if os.path.normcase(fallback) in planned:
                        raise ValueError(translate_text('Duplicate output path: {path}').format(path=fallback))
                    if os.path.lexists(fallback):
                        raise FileExistsError(translate_text('Output file already exists: {path}').format(path=fallback))
        validate_remux_tools(request)
        if request.demux:
            check_demux_bases((job.output for job in plans.values() if not job.image), chapters=request.export_chapters)
        elif request.save_audio_gaps:
            for output in plans:
                actual = str(Path(output).with_suffix('.mkv')) if output.lower().endswith('.mp4') else output
                if os.path.lexists(audio_gap_sidecar_path(actual)):
                    raise FileExistsError(audio_gap_sidecar_path(actual))
        reader = DiscDemuxer(self, cancel_event, log_folder=dst_folder if request.save_disc_error_log else '',
                            disc_errors=request.disc_errors)
        subtitle_by_output = {
            output: (request.subtitle_files[position], request.episode_subtitle_languages[position])
            for position, output in enumerate(
                path for _, path in sorted((key, path) for job in jobs
                                          for key, path in zip(job.configuration_keys, job.final_outputs))
            ) if position < len(request.subtitle_files) and request.subtitle_files[position]
        }
        editions = plan_editions(request, plans, {
            key: path for job in jobs for key, path in zip(job.configuration_keys, job.final_outputs, strict=True)
        }, self._mpls_track_streams)
        # plan_outputs emits all main windows first, then only independent SP outputs.
        main_count = sum(len(job.final_outputs) for job in jobs)
        progress = _batch_progress(self._progress, main_count, [True] * (len(plans) - main_count))
        # Within each output, reserve the middle quarter for track preparation.
        extraction_share, mux_start = 0.50, 0.75

        def labels(index, plan):
            is_sp = index >= main_count
            current = index + 1 - (main_count if is_sp else 0)
            total = len(plans) - main_count if is_sp else main_count
            return _output_labels(self.t, is_sp, current, total, Path(plan.output).name)

        def process(index, plan, primary):
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()
            name = plan.output
            output = Path(name)
            output.parent.mkdir(parents=True, exist_ok=True)
            preparing, extracting, progress_name = labels(index, plan)
            progress(index, 0, preparing)
            work = Path(tempfile.mkdtemp(prefix='.disc-', dir=output.parent))
            try:
                if plan.image:
                    target = work / output.name
                    self._export_sp_images(plan.image, str(target), cancel_event=cancel_event)
                    if output.exists():
                        raise FileExistsError(output)
                    target.rename(output)
                    progress(index, 1)
                    return
                subtitle, language = subtitle_by_output.get(name, ('', ''))
                stereo_layout = 'native' if request.preserve_mvc else '2d'
                if name in editions:
                    captions = EditionSubtitles(subtitle, 'soft', editions[name].editions, cancel_event) if subtitle else None

                    def render(part, job, folder, settings, raw, phase):
                        prepared = prepare_disc(
                            job, reader, folder, settings, primary=raw, stereo_layout=stereo_layout,
                            lossless=request.convert_lossless_audio_to_flac,
                            immersive=request.convert_immersive_audio_to_flac, progress_name=phase.name,
                        )
                        self.remux_warnings.extend(prepared.warnings)
                        text = captions.render(folder, {str(part): 0}) if captions else ''
                        mux = phase.section(0.5, 1)
                        mux.stage(self.t('Muxing Matroska'))
                        mux_disc(prepared, job.output, folder, subtitle_file=text, subtitle_language=language,
                                 compress_pgs=request.compress_pgs, save_gaps=request.save_audio_gaps,
                                 cancel_event=cancel_event, mux_progress=mux.tool)
                        return prepared.shift, prepared.timestamp_scale

                    remaining = EditionProgress(progress, index, progress_name, extraction_share)
                    render_group(editions[name], work, request.audio_encoding, reader, render, remaining, primary,
                                 save_gaps=request.save_audio_gaps, captions=captions)
                    progress(index, 1)
                    return
                media = prepare_disc(
                    plan, reader, work, request.audio_encoding, primary=primary,
                    demux=request.demux, stereo_layout=stereo_layout,
                    lossless=request.convert_lossless_audio_to_flac,
                    immersive=request.convert_immersive_audio_to_flac, progress_name=progress_name,
                    extraction_progress=lambda value: progress(
                        index, extraction_share * value / 1000, extracting if value == 0 else None,
                    ),
                )
                self.remux_warnings.extend(media.warnings)
                if request.demux:
                    progress(index, mux_start, self.t('Exporting tracks for {name}').format(name=output.stem))
                    export_tracks(media, name, work, chapters=request.export_chapters, subtitle_file=subtitle,
                                  subtitle_language=language, cancel_event=cancel_event)
                    progress(index, 1)
                    return
                progress(index, mux_start, _mux_label(self.t, name, progress_name))
                reason = mux_disc(
                    media, name, work, subtitle_file=subtitle, subtitle_language=language,
                    compress_pgs=request.compress_pgs, save_gaps=request.save_audio_gaps, cancel_event=cancel_event,
                    mux_progress=lambda value: progress(index, mux_start + (1 - mux_start) * value / 1000),
                )
                if reason:
                    self.mp4_fallbacks[name] = reason
                    self.remux_warnings.append(f'{output.with_suffix(".mkv").name} · {reason}')
                progress(index, 1)
            except (OSError, ValueError, RuntimeError) as error:
                if reader.error_log:
                    reader.error_log.write('outputFailed', scope='remux', output=name, error=str(error))
                raise
            finally:
                _remove_disc_work(work)

        # Consecutive episodes can share a scan even when their attached SP
        # tracks, chapter lists, language overrides or conversion choices differ.
        def batch_key(item):
            index, job = item
            return job.sources[0].selection() if job.sources and job.sources[0].end else index

        rows = ((i, replace(job, sources=selected_sources(job, request.mux_dolby_vision)) if job.sources else job)
                for i, job in enumerate(plans.values()))
        for _, group in groupby(rows, key=batch_key):
            batch = list(group)
            index, plan = batch[0]
            if not plan.sources:
                process(index, plan, None)
                continue
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()
            parent = Path(plan.output).parent
            parent.mkdir(parents=True, exist_ok=True)
            shared = Path(tempfile.mkdtemp(prefix='.disc-ranges-', dir=parent))
            try:
                def report_scan(value):
                    for number, job in batch:
                        progress(number, extraction_share * value / (1000 * len(job.sources)))

                sources = tuple(job.sources[0] for _, job in batch)
                if len(batch) > 1:
                    progress(index, 0, self.t('Extracting {count} playlist ranges from {path}').format(
                        count=len(batch), path=sources[0].path))
                else:
                    progress(index, 0, labels(index, plan)[1])
                results = reader.extract_ranges(sources, shared / 'ranges', report_scan)
                for (number, job), primary in zip(batch, results, strict=True):
                    process(number, job, primary)
                    for track in primary.tracks:
                        for piece in track.pieces:
                            # A busy file gets another cleanup attempt with the batch directory.
                            try:
                                Path(piece.path).unlink(missing_ok=True)
                            except OSError:
                                pass
            finally:
                _remove_disc_work(shared)
        if not request.demux:
            self.completion()
        self._progress(1000, 'Done')

    def _encode_rows(
            self,
            request: EncodeRequest,
            main_rows: list[EncodeRow],
            sp_rows: list[EncodeRow],
            cancel_event: Optional[threading.Event],
            *,
            companion_root: str = '',
            disc_jobs: Optional[dict[str, DiscJob]] = None,
    ) -> EncodeBatchResult:
        """Encode every planned row through one shared execution path."""
        selected_sp_rows = [row for row in sp_rows if row.selected and not row.uses_main_output]
        editions = plan_editions(
            request, disc_jobs, {row.configuration_key: row.output_path for row in main_rows},
            self._mpls_track_streams,
        )
        # Remux-source outputs are durable checkpoints for multi-day Encode tasks.
        resume_existing_outputs = request.input_mode == 'remux'

        def source_key(path: str) -> str:
            return os.path.normcase(os.path.realpath(path))

        independent_rows = main_rows + selected_sp_rows
        cpu_choice = request.settings.cpu_encode_choice()

        self.encode_warnings = []
        self.mp4_fallbacks.clear()
        if request.settings.auto_crop_black_borders and any(row.encodes_video for row in independent_rows):
            warning = translate_text(
                'Automatic black-border detection can be wrong; verify the encoded picture.'
            )
            self._progress(text=warning)

        def write_comparison_images(
                row: EncodeRow,
                source_path: str,
                row_number: int,
                progress_name: str,
                image_output: str,
                video_number: int,
        ) -> None:
            self._progress(text=self.t(
                'Generating comparison images: {name}'
            ).format(name=progress_name))
            frame_counts: list[int] = []
            # The encoded clip owns the comparison length. Decode it first, then stop
            # the source scan as soon as it reaches the same number of frames.
            scan_paths = (row.output_path, source_path)
            for scan_index, scan_path in enumerate(scan_paths, start=1):
                def report_frame_scan(
                        frames: int,
                        fps: float,
                        fraction: Optional[float],
                        remaining_seconds: Optional[float],
                ) -> None:
                    if fraction is None or remaining_seconds is None:
                        message = self.t(
                            'Comparison frame scan {current}/{total}: {name}; '
                            '{frames} frames, {fps:.1f} fps'
                        ).format(
                            current=scan_index,
                            total=len(scan_paths),
                            name=progress_name,
                            frames=frames,
                            fps=fps,
                        )
                    else:
                        message = self.t(
                            'Comparison frame scan {current}/{total}: {name}; '
                            '{percent:.1f}%, {frames} frames, {fps:.1f} fps, '
                            'ETA {eta}'
                        ).format(
                            current=scan_index,
                            total=len(scan_paths),
                            name=progress_name,
                            percent=fraction * 100.0,
                            frames=frames,
                            fps=fps,
                            eta=get_time_str(remaining_seconds),
                        )
                    print_terminal_line(message)

                frame_counts.append(self._video_frame_count_static(
                    scan_path,
                    progress_callback=report_frame_scan,
                    cancel_event=cancel_event,
                    max_frames=(frame_counts[0] if frame_counts else None),
                ))
            encoded_frames, source_frames = frame_counts
            shared_frames = min(source_frames, encoded_frames)
            if shared_frames <= 0:
                raise RuntimeError(
                    translate_text(
                        'Could not determine a shared comparison frame for: {path}'
                    ).format(path=row.output_path)
                )
            frame_number = shared_frames // 2
            output_stem = os.path.splitext(os.path.basename(image_output))[0]
            short_stem = re.sub(
                r'[<>:"/\\|?*\x00-\x1f]+',
                '_',
                output_stem,
            )
            short_stem = re.sub(r'\s+', '_', short_stem).strip(' ._')[:40]
            if not short_stem:
                short_stem = 'output'
            if video_number:
                short_stem += f'-V{video_number}'
            comparison_folder = os.path.join(
                os.path.dirname(image_output),
                'Compare',
            )
            image_base = (
                f'{row_number:03d}-{short_stem}-f{frame_number:06d}'
            )
            image_pairs = (
                (source_path, os.path.join(
                    comparison_folder,
                    image_base + '-source.png',
                )),
                (row.output_path, os.path.join(
                    comparison_folder,
                    image_base + '-encoded.png',
                )),
            )
            if all(
                    os.path.isfile(image_path)
                    and os.path.getsize(image_path) > 0
                    for _media_path, image_path in image_pairs
            ):
                return
            os.makedirs(comparison_folder, exist_ok=True)
            ffmpeg_path = tool_path("FFMPEG_PATH")
            for media_path, image_path in image_pairs:
                if os.path.exists(image_path):
                    if os.path.isfile(image_path) and os.path.getsize(image_path) > 0:
                        continue
                    raise FileExistsError(
                        translate_text(
                            'Comparison image output is invalid: {path}'
                        ).format(path=image_path)
                    )
                command = [
                    ffmpeg_path,
                    '-hide_banner',
                    '-loglevel',
                    'error',
                    '-nostdin',
                    '-n',
                    '-i',
                    media_path,
                    '-map',
                    '0:v:0',
                    '-vf',
                    f'select=eq(n\\,{frame_number})',
                    '-fps_mode',
                    'passthrough',
                    '-frames:v',
                    '1',
                    '-update',
                    '1',
                    image_path,
                ]
                result = run_command(
                    command,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='ignore',
                )
                if result.returncode != 0 or not (
                        os.path.isfile(image_path)
                        and os.path.getsize(image_path) > 0
                ):
                    if os.path.isfile(image_path) and os.path.getsize(image_path) == 0:
                        force_remove_file(image_path)
                    detail = str(result.stderr or result.stdout or '').strip()
                    raise RuntimeError(
                        translate_text(
                            'Could not create comparison image: {path}. {error}'
                        ).format(
                            path=image_path,
                            error=detail or translate_text('unknown error'),
                        )
                    )
            self._progress(
                text=self.t('Comparison images saved: {path}').format(
                    path=comparison_folder
                )
            )

        def write_comparison_images_or_warn(
                row_service,
                row: EncodeRow,
                source_path: str,
                row_number: int,
                progress_name: str,
                diagnostic: tuple[str, int] | None = None,
        ) -> None:
            if not request.settings.output_comparison_images:
                return
            try:
                write_comparison_images(
                    row,
                    source_path,
                    row_number,
                    progress_name,
                    *(diagnostic or (row.output_path, 0)),
                )
            except TaskCancelled:
                raise
            except Exception as error:
                message = translate_text(
                    'Comparison images could not be created for {name}: {error}'
                ).format(
                    name=os.path.basename(row.output_path),
                    error=str(error),
                )
                row_service.encode_warnings.append(message)
                self._progress(text=message)

        def completed_row(
                row_service,
                row: EncodeRow,
                row_type: str,
        ) -> EncodeRowResult:
            row_warnings = tuple(row_service.encode_warnings)
            return EncodeRowResult(
                row_type=row_type,
                source_path=row.source_path,
                output_path=row.output_path,
                status=(
                    'completed_with_warnings'
                    if row_warnings
                    else 'completed'
                ),
                warnings=row_warnings,
            )

        def failed_row(
                row_service,
                row: EncodeRow,
                row_type: str,
                error: Exception,
        ) -> EncodeRowResult:
            artifact_paths = tuple(dict.fromkeys(
                os.path.abspath(os.path.normpath(path))
                for path in tuple(getattr(error, 'artifact_paths', ()) or ())
                if (
                    (os.path.isfile(path) and os.path.getsize(path) > 0)
                    or os.path.isdir(path)
                )
            ))
            stage = str(getattr(error, 'stage', '') or 'Encode row execution')
            try:
                report_path = write_encode_row_error_report(
                    row_type,
                    row.source_path,
                    row.output_path,
                    stage,
                    error,
                    artifact_paths,
                )
            except Exception as report_error:
                report_path = ''
                print(
                    translate_text(
                        'Failed to write Encode row error report: {error}'
                    ).format(error=report_error),
                    flush=True,
                )
            failure_message = translate_text(
                'Encode row failed; later rows will continue: {path}. '
                'Error report: {report}'
            ).format(
                path=row.output_path,
                report=report_path or translate_text('unavailable'),
            )
            self._progress(text=failure_message)
            return EncodeRowResult(
                row_type=row_type,
                source_path=row.source_path,
                output_path=row.output_path,
                status=(
                    'failed_with_artifacts'
                    if artifact_paths
                    else 'failed'
                ),
                message=str(error),
                report_path=report_path,
                artifact_paths=artifact_paths,
                warnings=tuple(row_service.encode_warnings) + (failure_message,),
            )

        def execute_video_row(
                row_service,
                row_index: int,
                row: EncodeRow,
                source_path: str,
                progress_name: str,
                disc_media: Optional[DiscMedia] = None,
                *, position: int = 0, count: int = 1, enhancement: str = '',
                final_output: tuple[str, int] | None = None,
                edition_progress: EditionProgress | None = None,
                mvc_sequence: MvcSequence | None = None,
        ) -> None:
            phase = edition_progress or EditionProgress(progress, row_index, progress_name)
            frames = phase.section(position / count, (position + 1) / count)
            mux_progress = None
            if edition_progress:
                mux_progress = frames.section(0.95, 1).tool
                frames = frames.section(0, 0.95)

            def frame_progress(current: int, total: int) -> None:
                message = self.t('Encoding video: {name} ({current}/{total} frames)').format(
                    name=progress_name, current=current, total=total,
                )
                frames.update(current / total, message)

            choice = row.video_encode or cpu_choice
            parameters = choice.parameters if row.encoder_parameters is None else row.encoder_parameters
            cpu_command = request.settings.cpu_command if choice.device is None else None
            if isinstance(cpu_command, str):
                # A completed output may have disappeared after preflight.
                cpu_command = request.settings.resolve_cpu_command()
                require_tool_path("FFPROBE_PATH")
            if cpu_command is not None and row.encoder_parameters is not None:
                cpu_command = cpu_command.with_parameters(
                    parameters, bit_depth=choice.bit_depth, chroma_format=choice.chroma_format,
                )
            row_service.encode_task(
                row.output_path,
                row.vpy_path,
                parameters,
                request.settings.subtitle_mode,
                source_file=source_path,
                encoder=choice.encoder,
                bit_depth=choice.bit_depth,
                hardware_device=choice.device,
                cpu_command=cpu_command,
                chroma_format=choice.chroma_format,
                output_resolution=row.output_resolution or request.settings.output_resolution,
                hdr_to_sdr=request.settings.hdr_to_sdr,
                input_mode=request.input_mode,
                container_edits=row.container_edits,
                mp4_source=row.source_path if request.input_mode == 'remux' and row.source_path.lower().endswith('.mp4') else '',
                selected_audio_tracks=row.audio_tracks,
                selected_subtitle_tracks=row.subtitle_tracks,
                audio_codec_choices=row.audio_codec_choices,
                track_language_overrides=row.track_language_overrides,
                subtitle_path=row.subtitle_path,
                subtitle_language=row.subtitle_language,
                compress_pgs=request.compress_pgs,
                audio_encoding=request.settings.audio_encoding,
                disc_media=disc_media,
                enhancement_file=enhancement,
                stereo_layout=request.settings.stereo_layout,
                mvc_sequence=mvc_sequence,
                frame_check_output=final_output,
                getnative_max_height=request.settings.getnative_max_height if request.settings.use_getnative else None,
                auto_crop_black_borders=request.settings.auto_crop_black_borders,
                vpy_denoise_strength=request.settings.vpy_denoise_strength,
                vpy_dehalo_strength=request.settings.vpy_dehalo_strength,
                vpy_dering_strength=request.settings.vpy_dering_strength,
                vpy_deband_strength=request.settings.vpy_deband_strength,
                vpy_antialiasing_strength=(
                    request.settings.vpy_antialiasing_strength
                ),
                materialized_vpy=row.materialized_vpy,
                check_corrupted_frames=request.settings.check_corrupted_frames,
                frame_check_luma_psnr_threshold_db=(
                    request.settings.frame_check_luma_psnr_threshold_db
                ),
                frame_check_chroma_psnr_threshold_db=(
                    request.settings.frame_check_chroma_psnr_threshold_db
                ),
                progress_name=progress_name,
                frame_progress=frame_progress,
                mux_progress=mux_progress,
                cancel_event=cancel_event,
            )
            actual = row.output_path
            if actual in row_service.mp4_fallbacks:
                actual = str(Path(actual).with_suffix('.mkv'))
            if not os.path.isfile(actual):
                raise RuntimeError(
                    translate_text('Encode output is missing: {path}').format(
                        path=row.output_path
                    )
                )

        planned_output_paths = set()
        for row in independent_rows:
            path = os.path.normcase(os.path.abspath(row.output_path))
            if path in planned_output_paths:
                raise ValueError(translate_text('Duplicate output path: {path}').format(path=row.output_path))
            planned_output_paths.add(path)
            if path.lower().endswith('.mp4'):
                fallback = path[:-4] + '.mkv'
                if fallback in planned_output_paths:
                    raise ValueError(translate_text('Duplicate output path: {path}').format(path=fallback))
                if not os.path.exists(path) and os.path.lexists(fallback):
                    raise FileExistsError(translate_text('Output file already exists: {path}').format(path=fallback))
                planned_output_paths.add(fallback)
        external_subtitles: list[tuple[str, str, str]] = []
        if request.settings.subtitle_mode == 'external':
            for row in main_rows:
                if not row.subtitle_path:
                    continue
                subtitle_extension = os.path.splitext(row.subtitle_path)[1]
                subtitle_destination = os.path.join(
                    os.path.dirname(row.output_path),
                    os.path.splitext(os.path.basename(row.output_path))[0] + subtitle_extension,
                )
                normalized_destination = os.path.normcase(os.path.abspath(subtitle_destination))
                if normalized_destination in planned_output_paths:
                    raise ValueError(
                        translate_text('Duplicate output path: {path}').format(
                            path=subtitle_destination
                        )
                    )
                if os.path.exists(subtitle_destination) and (not resume_existing_outputs or not os.path.isfile(subtitle_destination)):
                    raise FileExistsError(
                        translate_text(
                            'Existing resumable output is invalid: {path}'
                            if resume_existing_outputs else 'Output file already exists: {path}'
                        ).format(path=subtitle_destination)
                    )
                planned_output_paths.add(normalized_destination)
                external_subtitles.append((
                    row.subtitle_path,
                    subtitle_destination,
                    row.output_path,
                ))

        companion_files: list[tuple[str, str]] = []
        companion_directories = []
        if request.demux_plan:
            companion_directories.extend(request.demux_plan.directories)
            for source, target in request.demux_plan.copies:
                if os.path.normcase(str(target)) in planned_output_paths:
                    raise ValueError(translate_text('Duplicate output path: {path}').format(path=target))
                companion_files.append((str(source), str(target)))
        scanned = any(row.source_signature is not None for row in main_rows)
        if companion_root and os.path.isdir(companion_root):
            root_path = os.path.abspath(os.path.normpath(companion_root))
            encoded_source_paths = {
                os.path.normcase(os.path.abspath(row.source_path))
                for row in independent_rows
                if row.source_path
            }
            encoded_source_paths.update(
                os.path.normcase(os.path.abspath(path))
                for row in independent_rows if row.presentation for path, _ in row.presentation.files
            )
            external_by_destination = {
                os.path.normcase(os.path.abspath(destination)): os.path.normcase(os.path.abspath(source))
                for source, destination, _video_output in external_subtitles
            }
            def fail_scan(error):
                raise error

            output_root = Path(request.output_folder).resolve()
            for current_folder, directories, filenames in os.walk(root_path, onerror=fail_scan):
                if cancel_event and cancel_event.is_set():
                    raise TaskCancelled()
                relative_folder = os.path.relpath(current_folder, root_path)
                if scanned:
                    for directory in directories:
                        source_dir = Path(current_folder) / directory
                        destination = output_root / relative_folder / directory
                        if source_dir.is_symlink() or source_dir.resolve().parent != Path(current_folder).resolve():
                            raise ValueError(translate_text('Cannot copy a linked path: {path}').format(path=source_dir))
                        if (destination.resolve() != destination or os.path.lexists(destination) and not destination.is_dir()
                                or os.path.normcase(str(destination)) in planned_output_paths):
                            raise ValueError(translate_text('Invalid output folder: {path}').format(path=destination))
                        companion_directories.append(destination)
                for filename in filenames:
                    source_path = os.path.join(current_folder, filename)
                    if os.path.normcase(os.path.abspath(source_path)) in encoded_source_paths:
                        continue
                    if scanned and os.path.islink(source_path):
                        raise ValueError(translate_text('Cannot copy a linked path: {path}').format(path=source_path))
                    if scanned and source_path.lower().endswith(('.mkv', '.mp4', '.mka')):
                        raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=source_path))
                    # Disc diagnostics contain source paths and belong to the original Remux task.
                    if re.fullmatch(r'disc-errors-\d{8}-\d{6}-[a-z0-9_]+\.log', filename):
                        continue
                    if filename.lower().endswith('.mkv.audio-gaps.json') or (
                            filename.lower().endswith('.mka.audio-gaps.json')):
                        owner_path = source_path[:-len('.audio-gaps.json')]
                        if os.path.normcase(os.path.abspath(owner_path)) in encoded_source_paths:
                            continue
                    relative_path = filename if relative_folder == '.' else os.path.join(relative_folder, filename)
                    destination_path = os.path.join(request.output_folder, relative_path)
                    normalized_destination = os.path.normcase(os.path.abspath(destination_path))
                    if (
                            normalized_destination in external_by_destination
                            and external_by_destination[normalized_destination]
                            == os.path.normcase(os.path.abspath(source_path))
                    ):
                        continue
                    if normalized_destination in planned_output_paths:
                        raise ValueError(
                            translate_text('Duplicate output path: {path}').format(
                                path=destination_path
                            )
                        )
                    if os.path.exists(destination_path) and (not resume_existing_outputs or not os.path.isfile(destination_path)):
                        raise FileExistsError(
                            translate_text(
                                'Existing resumable output is invalid: {path}'
                                if resume_existing_outputs else 'Output file already exists: {path}'
                            ).format(path=destination_path)
                        )
                    planned_output_paths.add(normalized_destination)
                    companion_files.append((source_path, destination_path))

        for row in independent_rows:
            if not os.path.exists(row.output_path):
                continue
            source_path = os.path.normpath(row.source_path)
            valid_checkpoint = (
                os.path.isdir(row.output_path)
                if os.path.isdir(source_path)
                else os.path.isfile(row.output_path)
                and os.path.getsize(row.output_path) > 0
            )
            if not (resume_existing_outputs and valid_checkpoint):
                raise FileExistsError(
                    translate_text(
                        'Existing resumable output is invalid: {path}'
                        if resume_existing_outputs else 'Output file already exists: {path}'
                    ).format(path=row.output_path)
                )

        os.makedirs(request.output_folder, exist_ok=True)
        for directory in companion_directories:
            directory.mkdir(exist_ok=True)
        planned_rows = []
        sp_number = len(selected_sp_rows)
        for row_index, row in enumerate(independent_rows):
            is_sp = row_index >= len(main_rows)
            sequence = row_index + 1 - (len(main_rows) if is_sp else 0)
            video = row.encodes_video
            choice = row.video_encode or cpu_choice
            lane = None
            if video and not os.path.exists(row.output_path):
                lane = choice.device.key if choice.device is not None else 'cpu'
            planned_rows.append((row_index, row, is_sp, sequence, video, lane))

        # Disc Encode spends its progress budget on video frames alone.
        counted_sp = [video or disc_jobs is None for _, _, is_sp, _, video, _ in planned_rows if is_sp]
        progress = _batch_progress(self._progress, len(main_rows), counted_sp)
        lanes = dict.fromkeys(item[-1] for item in planned_rows if item[-1] is not None)
        fallback_lane = 'cpu' if 'cpu' in lanes else next(iter(lanes), 'cpu')
        queues = {lane: [] for lane in lanes or (fallback_lane,)}
        for item in planned_rows:
            queues[item[-1] or fallback_lane].append(item)
        parallel = len(queues) > 1
        if parallel and cancel_event is None:
            cancel_event = threading.Event()
        reader = None
        if disc_jobs:
            reader = DiscDemuxer(self, cancel_event, log_folder=request.output_folder if request.save_disc_error_log else '',
                                disc_errors=request.disc_errors)
        source_counts = Counter(source_key(row.source_path) for _, row, _, _, _, lane in planned_rows if lane and not disc_jobs)
        source_locks = {
            key: threading.Lock() for key, count in source_counts.items() if parallel and count > 1
        }
        row_results: dict[int, EncodeRowResult] = {}

        def run_row(row_index: int, row: EncodeRow, is_sp: bool, sequence: int, video: bool) -> EncodeRowResult:
            row_type = 'SP row' if is_sp else 'Main row'
            row_service = copy.copy(self)
            row_service.encode_warnings = []
            preparing, extracting, progress_name = _output_labels(
                self.t, is_sp, sequence, sp_number if is_sp else len(main_rows), Path(row.output_path).name,
            )
            progress(row_index, 0, preparing)
            source_path = os.path.normpath(row.source_path)
            if os.path.exists(row.output_path):
                if not resume_existing_outputs:
                    raise FileExistsError(translate_text('Output file already exists: {path}').format(path=row.output_path))
                valid = os.path.isdir(row.output_path) if os.path.isdir(source_path) else (
                    os.path.isfile(row.output_path) and os.path.getsize(row.output_path) > 0
                )
                if not valid:
                    raise FileExistsError(translate_text('Existing resumable output is invalid: {path}').format(
                        path=row.output_path,
                    ))
                self._progress(text=self.t('Skipping existing output: {path}').format(path=row.output_path))
                if video and len(row.source_video_ids) <= 1:
                    write_comparison_images_or_warn(row_service, row, source_path, row_index + 1, progress_name)
                return completed_row(row_service, row, row_type)
            if row.source_signature is not None and signature(source_path) != row.source_signature:
                raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=source_path))
            os.makedirs(os.path.dirname(row.output_path), exist_ok=True)
            work = None
            disc_media = None
            edition_progress = None
            final_mux_progress = None
            mvc_sequences = {}
            replacements = {}
            subtitle_mode = request.settings.subtitle_mode
            soft_subtitle = row.subtitle_path if subtitle_mode == 'soft' else ''

            try:
                if row.presentation:
                    work = Path(tempfile.mkdtemp(prefix='.editions-', dir=os.path.dirname(row.output_path)))
                    phases = EditionProgress(progress, row_index, progress_name)
                    phases.update(0, self.t('Preparing MKV editions · {name}').format(name=progress_name))
                    prepare = len(row.presentation.files) > 1 or row.presentation.selected is not None
                    prepared_at = 0.1 if prepare else 0
                    captions = (EditionSubtitles(row.subtitle_path, subtitle_mode, row.presentation.editions, cancel_event)
                                if row.presentation.selected is None and row.subtitle_path else None)
                    stereo_tracks = (row.video_tracks or ('0',)) if video and request.settings.stereo_layout != '2d' else ()
                    source_path, chapters, starts, mvc_sequences = prepare_edition(
                        source_path, row.presentation, work, cancel_event,
                        phases.section(0, prepared_at), row.subtitle_tracks, stereo_tracks,
                    )
                    edition_progress = phases.section(prepared_at, 1)
                    if not video:
                        final_mux_progress = edition_progress.tool
                    if captions and subtitle_mode != 'external':
                        row = replace(row, subtitle_path=captions.render(work, starts))
                        soft_subtitle = row.subtitle_path if subtitle_mode == 'soft' else ''
                    if chapters is not None:
                        row = replace(row, container_edits=replace(row.container_edits, chapters=chapters))
                elif request.input_mode == 'remux' and source_path.lower().endswith('.mp4'):
                    work = Path(tempfile.mkdtemp(prefix='.remux-', dir=os.path.dirname(row.output_path)))
                    source_path = prepare_mp4_input(source_path, work, cancel_event)
                elif request.demux_plan:
                    work = Path(tempfile.mkdtemp(prefix='.tracks-', dir=os.path.dirname(row.output_path)))
                    _, tracks = request.demux_plan.outputs[row_index]
                    disc_media = track_media(
                        tracks, work, combine_dv=request.demux_plan.combine_dv, progress=self._progress,
                        audio_settings=request.settings.audio_encoding, audio_choices=row.audio_codec_choices,
                        mp4_output=row.output_path.lower().endswith('.mp4'),
                        cancel_event=cancel_event,
                    )
                    row_service.encode_warnings.extend(disc_media.warnings)
                elif disc_jobs is not None:
                    job = disc_jobs[row.output_path]
                    work = Path(tempfile.mkdtemp(prefix='.disc-', dir=os.path.dirname(row.output_path)))
                    if row.output_path in editions:
                        group = editions[row.output_path]
                        captions = (EditionSubtitles(row.subtitle_path, subtitle_mode, group.editions, cancel_event)
                                    if row.subtitle_path else None)

                        def render(part, piece, folder, settings, raw, phase):
                            prepared = prepare_disc(
                                piece, reader, folder, settings, primary=raw, encode=True,
                                stereo_layout=request.settings.stereo_layout,
                                keep_dv=request.keep_dolby_vision, progress_name=phase.name,
                            )
                            row_service.encode_warnings.extend(prepared.warnings)
                            text = ''
                            if captions:
                                # Soft subtitles are shifted by mux_disc. Burn-in uses the first decoded video frame.
                                video = next(t for t in prepared.tracks if t.kind == 'video')
                                start = -video.pieces[0].timeline_start if subtitle_mode == 'hard' else 0
                                text = captions.render(folder, {str(part): round(start * NS / PTS_HZ)})
                            target = replace(row, output_path=piece.output, subtitle_path=text)
                            diagnostic = (row.output_path, part)
                            with track_script(target) as scripted:
                                execute_video_row(row_service, row_index, scripted, prepared.video, phase.name,
                                                  prepared, edition_progress=phase, final_output=diagnostic)
                            if part == 0:
                                write_comparison_images_or_warn(row_service, target, prepared.video,
                                                                row_index + 1, progress_name, diagnostic)
                            return prepared.shift, prepared.timestamp_scale

                        render_group(group, work, request.settings.audio_encoding, reader, render,
                                     EditionProgress(progress, row_index, progress_name), encode=True, captions=captions)
                    elif job.image:
                        target = work / Path(row.output_path).name
                        row_service._export_sp_images(job.image, str(target), cancel_event=cancel_event)
                        if os.path.exists(row.output_path):
                            raise FileExistsError(row.output_path)
                        target.rename(row.output_path)
                    else:
                        disc_media = prepare_disc(
                            job, reader, work, request.settings.audio_encoding, encode=True,
                            stereo_layout=request.settings.stereo_layout,
                            keep_dv=request.keep_dolby_vision, progress_name=progress_name,
                            extraction_progress=lambda value: self._progress(text=extracting) if value == 0 else None,
                        )
                        row_service.encode_warnings.extend(disc_media.warnings)
                        if video and not disc_media.video:
                            raise ValueError(translate_text('No video track found: {path}').format(path=row.output_path))
                if video and row.output_path not in editions:
                    videos = [t for t in disc_media.tracks if t.kind == 'video'] if disc_media else []
                    separate = (len(videos) > 1 if disc_media else
                                len(row.source_video_ids) > 1 or len(row.video_tracks or ()) > 1)
                    if separate and edition_progress:
                        final_mux_progress = edition_progress.section(0.95, 1).tool
                        edition_progress = edition_progress.section(0, 0.95)
                    if separate and not work:
                        work = Path(tempfile.mkdtemp(prefix='.video-', dir=os.path.dirname(row.output_path)))
                    ids = tuple(map(str, range(len(videos)))) if videos else row.video_tracks or ('0',)
                    layers = dict(row.enhancement_layers) if request.keep_dolby_vision else {}
                    with source_locks.get(source_key(source_path), nullcontext()):
                        for position, track_id in enumerate(ids):
                            if cancel_event is not None and cancel_event.is_set():
                                raise TaskCancelled()
                            target, media, name, enhancement = row, disc_media, progress_name, ''
                            source = media.video if media else source_path
                            diagnostic = None
                            if separate:
                                folder = work / f'video-{position + 1}'
                                folder.mkdir()
                                target = video_row(row, folder, position + 1, request.settings.subtitle_mode == 'hard')
                                diagnostic = (row.output_path, position + 1)
                                name = self.t('Video {track} / {count} · {name}').format(
                                    track=position + 1, count=len(ids), name=progress_name)
                                self._progress(text=name)
                                if media:
                                    media = disc_video(media, videos[position], folder)
                                    source = media.video
                                else:
                                    source, enhancement = isolate_video(
                                        source_path, track_id, layers.get(track_id), folder, cancel_event,
                                    )
                            with track_script(target) as scripted:
                                execute_video_row(
                                    row_service, row_index, scripted, source, name, media, position=position,
                                    count=len(ids), enhancement=enhancement, final_output=diagnostic,
                                    edition_progress=edition_progress,
                                    mvc_sequence=mvc_sequences.get(track_id),
                                )
                            if target.output_path in row_service.mp4_fallbacks:
                                row = target = replace(target, output_path=str(Path(target.output_path).with_suffix('.mkv')))
                            write_comparison_images_or_warn(row_service, target, source, row_index + 1, name, diagnostic)
                            if separate:
                                replacements[int(track_id)] = target.output_path
                                if not media:
                                    force_remove_file(source)
                                    if enhancement:
                                        force_remove_file(enhancement)
                reason = ''
                if disc_media and (not video or replacements):
                    self._progress(text=_mux_label(self.t, row.output_path, progress_name))
                    reason = mux_disc(disc_media, row.output_path, work, compress_pgs=request.compress_pgs,
                             encoded_videos=tuple(replacements.values()), subtitle_file=soft_subtitle,
                             subtitle_language=row.subtitle_language, cancel_event=cancel_event)
                elif disc_jobs is None and (not video or replacements):
                    if source_path.lower().endswith(('.mka', '.mkv')) and os.path.isfile(source_path):
                        reason = mux_with_audio_conversion(
                            source_path, row.output_path, cancel_event=cancel_event, video_replacements=replacements,
                            container_edits=row.container_edits,
                            selected_audio_tracks=row.audio_tracks,
                            selected_subtitle_tracks=row.subtitle_tracks,
                            audio_codec_choices=row.audio_codec_choices,
                            track_language_overrides=row.track_language_overrides,
                            subtitle_file=soft_subtitle, subtitle_language=row.subtitle_language,
                            compress_pgs=request.compress_pgs,
                            audio_encoding=request.settings.audio_encoding,
                            preserve_failure_artifacts=True,
                            warning_callback=row_service.encode_warnings.append,
                            mux_progress=final_mux_progress,
                            progress_callback=lambda operation: self._progress(text=self.t('{operation}: {name}').format(
                                operation=operation, name=progress_name,
                            )),
                        )
                    else:
                        copy_path_atomically(source_path, row.output_path, preserve_failure_artifacts=True)
                if reason and row.output_path.lower().endswith('.mp4'):
                    self.mp4_fallbacks[row.output_path] = reason
                    row = replace(row, output_path=str(Path(row.output_path).with_suffix('.mkv')))
                    row_service.encode_warnings.append(f'{Path(row.output_path).name} · {reason}')
            except (TaskCancelled, FileExistsError):
                if work:
                    _remove_disc_work(work)
                raise
            except Exception as error:
                if reader and reader.error_log:
                    reader.error_log.write('outputFailed', scope='encode', output=row.output_path, error=str(error))
                if isinstance(error.__cause__, FileExistsError):
                    raise
                if work and any(work.iterdir()):
                    error = EncodeTaskFailure(
                        getattr(error, 'stage', 'Encode row execution'), str(error),
                        (*getattr(error, 'artifact_paths', ()), str(work)),
                    )
                elif work:
                    work.rmdir()
                return failed_row(row_service, row, row_type, error)
            if work:
                _remove_disc_work(work)
            return completed_row(row_service, row, row_type)

        def run_lane(queue) -> None:
            with mkvmerge_cancellation_scope(cancel_event):
                for row_index, row, is_sp, sequence, video, _lane in queue:
                    if cancel_event is not None and cancel_event.is_set():
                        raise TaskCancelled()
                    result = run_row(row_index, row, is_sp, sequence, video)
                    row_results[row_index] = result
                    progress(row_index, 1)

        if parallel:
            with ThreadPoolExecutor(max_workers=len(queues)) as executor:
                futures = [executor.submit(copy_context().run, run_lane, queue) for queue in queues.values()]
                try:
                    for future in as_completed(futures):
                        future.result()
                except BaseException:
                    cancel_event.set()
                    raise
        else:
            run_lane(next(iter(queues.values())))
        ordered_results = tuple(row_results[index] for index in range(len(planned_rows)))
        self.encode_warnings.extend(warning for row in ordered_results for warning in row.warnings)

        if companion_files:
            self._progress(text=self.t('Copying companion files'))
            for source_path, destination_path in companion_files:
                if cancel_event and cancel_event.is_set():
                    raise TaskCancelled()
                if os.path.exists(destination_path):
                    if resume_existing_outputs and os.path.isfile(destination_path):
                        self._progress(
                            text=self.t('Skipping existing output: {path}').format(path=destination_path)
                        )
                        continue
                    raise FileExistsError(
                        translate_text(
                            'Existing resumable output is invalid: {path}'
                            if resume_existing_outputs else 'Output file already exists: {path}'
                        ).format(path=destination_path)
                    )
                copy_path_atomically(source_path, destination_path, cancel_event=cancel_event)
        if external_subtitles:
            self._progress(text=self.t('Copying external subtitles'))
            for source_path, destination_path, video_output_path in external_subtitles:
                if cancel_event and cancel_event.is_set():
                    raise TaskCancelled()
                if video_output_path in self.mp4_fallbacks:
                    video_output_path = str(Path(video_output_path).with_suffix('.mkv'))
                if not os.path.isfile(video_output_path):
                    continue
                if os.path.exists(destination_path):
                    if resume_existing_outputs and os.path.isfile(destination_path):
                        self._progress(
                            text=self.t('Skipping existing output: {path}').format(path=destination_path)
                        )
                        continue
                    raise FileExistsError(
                        translate_text(
                            'Existing resumable output is invalid: {path}'
                            if resume_existing_outputs else 'Output file already exists: {path}'
                        ).format(path=destination_path)
                    )
                copy_path_atomically(source_path, destination_path)
        self._progress(1000, 'Done')
        return EncodeBatchResult(ordered_results)

    def episodes_encode(
            self,
            request: EncodeRequest,
            cancel_event: Optional[threading.Event] = None,
    ) -> EncodeBatchResult:
        """Run one complete Encode request without consulting GUI state."""
        self.allow_partial_missing_non_video_tracks = bool(
            request.allow_partial_missing_non_video_tracks
        )

        if request.input_mode in ('remux', 'demux'):
            return self._encode_rows(
                request,
                list(request.main_rows),
                list(request.sp_rows),
                cancel_event,
                companion_root=request.source_root if request.input_mode == 'remux' else '',
            )

        configuration = {
            int(row.configuration_key): dict(row.configuration or {})
            for row in request.main_rows
        }
        subtitle_files = tuple(row.subtitle_path for row in request.main_rows)
        episode_output_names = tuple(
            os.path.basename(row.output_path)
            for row in request.main_rows
        )
        episode_subtitle_languages = tuple(
            row.subtitle_language
            for row in request.main_rows
        )
        if any(row.sp_entry is None for row in request.sp_rows):
            raise ValueError(translate_text('Encode SP row has no task configuration'))
        sp_entries = tuple(
            row.sp_entry for row in request.sp_rows if row.sp_entry is not None
        )
        disc_request = RemuxRequest(
            bdmv_path=request.source_root,
            subtitle_files=subtitle_files,
            output_folder=request.output_folder,
            configuration=configuration,
            selected_mpls=request.selected_mpls,
            sp_entries=sp_entries,
            episode_output_names=episode_output_names,
            episode_subtitle_languages=episode_subtitle_languages,
            movie_mode=request.movie_mode,
            track_selection_config=request.track_selection_config,
            track_language_config=request.track_language_config,
            main_alternate_mpls=request.main_alternate_mpls,
            chapter_titles=request.chapter_titles,
            disc_covers=request.disc_covers,
        )

        folder, main_jobs = self._prepare_remux_main_jobs(disc_request)
        sp_jobs = self._prepare_sp_jobs(
            sp_entries, folder, main_jobs, request.track_selection_config, request.track_language_config or {},
            movie_mode=request.movie_mode,
        )
        plans = plan_outputs(main_jobs, sp_jobs, main_rows=request.main_rows, sp_rows=request.sp_rows,
                             chapter_titles=request.chapter_titles, track_names=request.track_names,
                             track_formats=request.track_formats,
                             output_formats=OutputFormats(video=request.settings.cpu_encode_choice(),
                                                          keep_dv=request.keep_dolby_vision, sdr=request.settings.hdr_to_sdr))
        return self._encode_rows(
            request, list(request.main_rows), list(request.sp_rows), cancel_event, disc_jobs=plans,
        )
