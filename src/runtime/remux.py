"""Plain-data contracts for the Blu-ray Remux workflow."""

from __future__ import annotations

from dataclasses import dataclass
import os

from src.bdmv.chapter import PTS_HZ, PlaylistTimeline
from src.core.i18n import translate_text
from src.runtime.audio_conversion import AudioEncodingSettings
from src.runtime.sp import SpEntry


def remux_output_directory(output_folder: str, source_root: str) -> str:
    return os.path.join(os.path.normpath(output_folder), os.path.basename(os.path.normpath(source_root)))


@dataclass(frozen=True)
class RemuxRequest:
    """Complete GUI snapshot consumed by one Remux worker."""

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


def split_timecode(ticks: int) -> str:
    # Rounding up by even a fraction of a millisecond can select the following GOP.
    milliseconds = ticks * 1000 // PTS_HZ
    minutes, milliseconds = divmod(milliseconds, 60000)
    return f'{minutes // 60:02d}:{minutes % 60:02d}:{milliseconds // 1000:02d}.{milliseconds % 1000:03d}'


def main_split_plan(
        timeline: PlaylistTimeline, rows: list[dict[str, int | str]], movie: bool,
) -> tuple[str, tuple[tuple[int, int], ...]]:
    """Keep the chapter-based split for contiguous, unedited episodes."""
    final = len(timeline.marks) + 1
    starts = [int(row.get('start_at_chapter') or row.get('chapter_index') or 1) for row in rows]
    windows: list[tuple[int, int]] = []
    use_parts = False
    for index, row in enumerate(rows):
        first = starts[index]
        next_start = starts[index + 1] if index + 1 < len(rows) else final
        after = int(row.get('end_at_chapter') or next_start)
        if movie or not timeline.marks:
            lower, upper = 0, timeline.duration
        else:
            if not 1 <= first < after <= final:
                raise ValueError(translate_text('Invalid task configuration in row {row}').format(row=index + 1))
            lower, upper = timeline.chapter_range(first, after)
            use_parts |= (after != next_start or (index == 0 and first != 1)
                          or not row.get('chapter_segments_fully_checked', True))
        start = int(row.get('cut_start_pts', lower))
        end = int(row.get('cut_end_pts', upper))
        if not lower <= start < end <= upper or (windows and start < windows[-1][1]):
            raise ValueError(translate_text('Invalid or overlapping time range in row {row}').format(row=index + 1))
        use_parts |= (start, end) != (lower, upper)
        windows.append((start, end))
    split = ''
    if use_parts:
        split = 'parts:' + ','.join(f'{split_timecode(a)}-{split_timecode(b)}' for a, b in windows)
    elif len(windows) > 1:
        split = 'chapters:' + ','.join(str(start) for start in starts[1:])
    return split, tuple(windows)


@dataclass(frozen=True)
class RemuxMainJob:
    """One selected main playlist, its PID selection, command, and planned outputs."""

    configuration_keys: tuple[int, ...]
    bdmv_index: int
    mux_arguments: tuple[str, ...]
    windows: tuple[tuple[int, int], ...]
    cover_path: str
    volume: str
    primary_output: str
    mpls_path: str
    # Main-job values are decimal PID strings retained for fallback and logs.
    audio_tracks: tuple[str, ...]
    subtitle_tracks: tuple[str, ...]
    expected_outputs: tuple[str, ...]
    final_outputs: tuple[str, ...]
    m2ts_file_details: tuple[str, ...] = ()
    track_language_overrides: tuple[tuple[str, str], ...] = ()
    # Canonical main-track contract: (``video`` | ``audio`` | ``subtitles``, MPEG PID).
    # Tuple order follows ascending MPLS PID; GUI row order has no runtime meaning.
    track_pids: tuple[tuple[str, int], ...] = ()
    starts_on_later_clip: bool = False
    # Whole-main alternate playlists may expose additional logical tracks over the
    # exact same PlayItem timeline.
    alternate_mpls_paths: tuple[str, ...] = ()
    # Provider-qualified logical selections: (MPLS path, STN bucket, slot index).
    track_source_slots: tuple[tuple[str, str, int], ...] = ()


__all__ = ['RemuxMainJob', 'RemuxRequest', 'main_split_plan', 'remux_output_directory', 'split_timecode']
