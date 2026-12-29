"""Plain-data contracts for the Blu-ray Remux workflow."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from src.bdmv.chapter import PlaylistTimeline
from src.bdmv.metadata import folder_name
from src.bdmv.track_names import OutputTrackName
from src.core.filenames import ChapterNames, DiscBatchNames, FilenamePreferences
from src.core.naming_text import reserved_basename
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.runtime.audio_conversion import AudioEncodingSettings, audio_gap_sidecar_path, validate_audio_cleanup_tools
from src.runtime.disc_editions import DiscEditions, validate_outputs
from src.runtime.sp import SpEntry
from src.runtime.stream_naming import DISC_TRACK_SUFFIXES


def remux_output_directory(
        output_folder: str, source_root: str, formats: FilenamePreferences = FilenamePreferences(),
        *, task: str = "Remux", batch: DiscBatchNames | None = None,
) -> str:
    """Suggest one leaf under the chosen parent without looking up the source again."""
    work, disc = batch.directory_titles() if batch else ("", "")
    name = formats.directory_name(folder_name(source_root) or task, task, work=work, disc=disc)
    destination = os.path.join(os.path.normpath(output_folder), name)
    if os.path.normcase(os.path.abspath(destination)) == os.path.normcase(os.path.abspath(source_root)):
        destination += "_" + task
    return destination


def disc_output_name(name: str, row: int, *, mkv_only: bool = False) -> str:
    if not name.strip():
        raise ValueError(translate_text('Episode output name is empty in row {row}').format(row=row))
    if (name.rstrip(' .') != name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or reserved_basename(name)):
        raise ValueError(translate_text('Invalid episode output name in row {row}: {name}').format(row=row, name=name))
    return name if name.lower().endswith('.mkv' if mkv_only else DISC_TRACK_SUFFIXES) else name + '.mkv'


@dataclass(frozen=True)
class RemuxRequest:
    """Complete GUI snapshot. output_folder is the final directory, including the visible leaf name."""

    bdmv_path: str
    subtitle_files: tuple[str, ...]
    output_folder: str
    configuration: dict[int, dict[str, int | str]]
    selected_mpls: tuple[tuple[str, str], ...]
    sp_entries: tuple[SpEntry, ...]
    episode_output_names: tuple[str, ...]
    episode_subtitle_languages: tuple[str, ...]
    language_code: str = 'en'
    movie_mode: bool = False
    mux_dolby_vision: bool = True
    convert_lossless_audio_to_flac: bool = True
    convert_immersive_audio_to_flac: bool = False
    allow_partial_missing_non_video_tracks: bool = False
    audio_encoding: AudioEncodingSettings = AudioEncodingSettings()
    # ``main::`` and MPLS-backed ``sp::`` values use provider-qualified MPLS slot keys.
    # Legacy decimal PIDs are accepted while normalizing a captured request. MKV and
    # no-MPLS single-M2TS SP keys retain source-local track IDs.
    track_selection_config: dict[str, dict[str, list[str]]] | None = None
    track_language_config: dict[str, dict[str, str]] | None = None
    main_alternate_mpls: dict[str, tuple[str, ...]] | None = None
    save_audio_gaps: bool = False
    compress_pgs: bool = False
    save_disc_error_log: bool = False
    chapter_titles: dict[str, ChapterNames] | None = None
    track_names: dict[str, dict[str, OutputTrackName]] | None = None
    track_formats: FilenamePreferences = FilenamePreferences()
    disc_covers: dict[str, str] | None = None
    demux: bool = False
    export_chapters: bool = False
    preserve_mvc: bool = True
    disc_errors: tuple[dict, ...] = ()
    editions: dict[int, DiscEditions] | None = None


def reserve_remux_outputs(request: RemuxRequest, planned_outputs: set[str]) -> list[str]:
    """Reserve visible destinations across inputs without reading the media again."""
    for subtitle in request.subtitle_files:
        if subtitle and not os.path.isfile(subtitle):
            raise FileNotFoundError(translate_text('Subtitle file does not exist: {path}').format(path=subtitle))
    main = [os.path.abspath(os.path.join(request.output_folder, disc_output_name(name, row)))
            for row, name in enumerate(request.episode_output_names, 1)]
    main_paths = {os.path.normcase(path) for path in main}
    outputs = list(main)
    outputs.extend(validate_outputs(request.editions, dict(zip(sorted(request.configuration), main)),
                                    disabled=request.demux, gaps=request.save_audio_gaps,
                                    subtitles={p: sub for p, sub in zip(main, request.subtitle_files) if sub}))
    for entry in request.sp_entries:
        if not entry.selected:
            continue
        output = entry.output_path(request.output_folder)
        # Attached SP tracks share a main output only within this input.
        if entry.standalone or os.path.normcase(output) not in main_paths:
            outputs.append(output)
    bases = []
    for path in outputs:
        suffix = os.path.splitext(path)[1]
        if request.demux and suffix.lower() not in ('', '.png'):
            bases.append(path)
            continue
        paths = [path]
        if path.lower().endswith('.mp4'):
            paths.append(path[:-4] + '.mkv')
        if request.save_audio_gaps and not request.demux:
            paths.append(audio_gap_sidecar_path(paths[-1]))
        for target in paths:
            key = os.path.normcase(target)
            if key in planned_outputs:
                raise ValueError(translate_text('Duplicate output path: {path}').format(path=target))
            if os.path.lexists(target):
                raise FileExistsError(translate_text('Output file already exists: {path}').format(path=target))
            planned_outputs.add(key)
    return bases


def validate_remux_tools(request: RemuxRequest) -> None:
    require_tool_path('TS_MUXER_PATH')
    if not request.demux:
        require_tool_path('MKV_MERGE_PATH')
    process_audio = request.audio_encoding.cleanup_enabled or request.convert_lossless_audio_to_flac
    if process_audio or request.save_disc_error_log:
        validate_audio_cleanup_tools()
    if process_audio:
        require_tool_path('FFPROBE_PATH')


def main_windows(
        timeline: PlaylistTimeline, rows: list[dict[str, int | str]], movie: bool,
) -> tuple[tuple[int, int], ...]:
    """Resolve chapter bounds and edited cuts once on the original playlist clock."""
    final = len(timeline.marks) + 1
    starts = [int(row.get('start_at_chapter') or row.get('chapter_index') or 1) for row in rows]
    windows: list[tuple[int, int]] = []
    for index, row in enumerate(rows):
        first = starts[index]
        next_start = starts[index + 1] if index + 1 < len(rows) else final
        after = int(row.get('end_at_chapter') or next_start)
        if not timeline.marks or (movie and not row.get('end_at_chapter') and first == 1):
            lower, upper = 0, timeline.duration
        else:
            if not 1 <= first < after <= final:
                raise ValueError(translate_text('Invalid task configuration in row {row}').format(row=index + 1))
            lower, upper = timeline.chapter_range(first, after)
        start = int(row.get('cut_start_pts', lower))
        end = int(row.get('cut_end_pts', upper))
        if not lower <= start < end <= upper or (windows and start < windows[-1][1]):
            raise ValueError(translate_text('Invalid or overlapping time range in row {row}').format(row=index + 1))
        windows.append((start, end))
    return tuple(windows)


@dataclass(frozen=True)
class RemuxMainJob:
    """All output windows sharing a selected playlist and its resolved STN rows."""

    configuration_keys: tuple[int, ...]
    bdmv_index: int
    windows: tuple[tuple[int, int], ...]
    cover_path: str
    mpls_path: str
    final_outputs: tuple[str, ...]
    slots: tuple[dict, ...]
    m2ts_file_details: tuple[str, ...] = ()
    track_language_overrides: tuple[tuple[str, str], ...] = ()
    movie: bool = False
    angle: int = 1


__all__ = ['RemuxMainJob', 'RemuxRequest', 'main_windows', 'disc_output_name',
           'remux_output_directory', 'reserve_remux_outputs', 'validate_remux_tools']
