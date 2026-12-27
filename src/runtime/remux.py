"""Plain-data contracts for the Blu-ray Remux workflow."""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from src.bdmv.chapter import PlaylistTimeline
from src.bdmv.metadata import Title, folder_name
from src.bdmv.selection import work_title
from src.bdmv.track_names import OutputTrackName
from src.core.filenames import ChapterNames, DiscBatchNames, FilenamePreferences
from src.core.naming_text import reserved_basename
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.runtime.audio_conversion import AudioEncodingSettings, validate_audio_cleanup_tools
from src.runtime.sp import SpEntry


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


def mkv_output_name(name: str, row: int) -> str:
    if not name.strip():
        raise ValueError(translate_text('Episode output name is empty in row {row}').format(row=row))
    if (name.rstrip(' .') != name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or reserved_basename(name)):
        raise ValueError(translate_text('Invalid episode output name in row {row}: {name}').format(row=row, name=name))
    return name if name.lower().endswith('.mkv') else name + '.mkv'


def movie_batch_names(volumes: dict[int, tuple[Title, str]]) -> DiscBatchNames:
    return DiscBatchNames.from_volumes(
        ((i, title.disc_text, "movie", "") for i, (title, _) in volumes.items()),
        works={i: work_title(title.text, root, kind="movie") for i, (title, root) in volumes.items()},
        folders={i: folder_name(root) for i, (_, root) in volumes.items()},
    )


def movie_output_names(
        disc_rows: list[tuple[int, str, str]], title: Callable[[str, str], Title],
        formats: FilenamePreferences = FilenamePreferences(), *, captions: dict[str, str] | None = None,
        media=None, batch: DiscBatchNames | None = None,
) -> list[tuple[str, str]]:
    """Use the same volume and alternate-cut numbering in the GUI and batch jobs."""
    counts = Counter(index for index, _, _ in disc_rows)
    sequence = Counter()
    sources = {index: (folder, playlist) for index, folder, playlist in disc_rows}
    volumes = {i: (title(folder, playlist), folder) for i, (folder, playlist) in sources.items()}
    batch = batch or movie_batch_names(volumes)
    names = []
    for index, _, playlist in disc_rows:
        sequence[index] += 1
        mpls = os.path.splitext(os.path.basename(playlist))[0]
        caption = captions.get(playlist, "") if captions else ""
        _, name = batch.main_names(formats, index, batch.folders[index], mpls, True, "",
                                   sequence[index], counts[index], caption, media=media.get(playlist) if media else None)
        names.append((volumes[index][0].text, name))
    return names


@dataclass(frozen=True)
class RemuxRequest:
    """Complete GUI snapshot. output_folder is the final directory, including the visible leaf name."""

    bdmv_path: str
    subtitle_files: tuple[str, ...]
    complete_bluray_folder: bool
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
    clean_audio_tracks: bool = True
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


def validate_remux_tools(request: RemuxRequest) -> None:
    require_tool_path('TS_MUXER_PATH')
    if not request.demux:
        require_tool_path('MKV_MERGE_PATH')
    process_audio = (request.clean_audio_tracks and request.audio_encoding.cleanup_enabled
                     or request.convert_lossless_audio_to_flac)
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


__all__ = ['RemuxMainJob', 'RemuxRequest', 'main_windows', 'mkv_output_name', 'movie_output_names',
           'remux_output_directory']
