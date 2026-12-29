"""Plain-data contract and deterministic preflight for Blu-ray Encode."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from src.bdmv.track_names import OutputTrackName
from src.core import disc_files
from src.core.app_config import GETNATIVE_HEIGHT_RANGE, EncodePreferences
from src.core.filenames import ChapterNames, FilenamePreferences
from src.core.i18n import translate_text
from src.core.tool_paths import ENCODER_PATH_NAMES, require_tool_path, tool_path
from src.core.video_format import CHROMA_FORMATS, OutputResolution
from src.runtime.audio_conversion import (
    AudioEncodingSettings,
    require_aac_encoder,
    validate_audio_cleanup_tools,
    validate_audio_conversion_tools,
)
from src.runtime.disc_editions import DiscEditions, validate_outputs
from src.runtime.frame_check import frame_check_report_path
from src.runtime.encode_command import CpuEncodeCommand, capture_cpu_encode_command, default_cpu_encode_command
from src.runtime.encode_source import probe_svt_av1_bit_depths
from src.runtime.hardware_encode import GPU_BACKENDS, VideoEncodeChoice, gpu_chroma_candidates, hardware_encoder_parameters
from src.runtime.matroska_input import ContainerEdits, signature
from src.runtime.ordered_chapters import EditionInput
from src.runtime.edition_subtitles import subtitle_windows, validate_subtitle
from src.runtime.output_files import validate_output_directory
from src.runtime.sp import SpEntry
from src.runtime.stream_naming import CONTAINER_SUFFIXES, DISC_TRACK_SUFFIXES, VIDEO_SUFFIXES
from src.runtime.track_files import MuxRequest
from src.runtime.vpy_templates import bind_vpy_source


@dataclass(frozen=True)
class EncodeSettings:
    """Encode controls captured at task launch."""

    encoder_parameters: str
    subtitle_mode: str
    encoder: str
    bit_depth: str
    use_getnative: bool
    default_lossless_audio_codec: str
    auto_crop_black_borders: bool = False
    output_comparison_images: bool = True
    check_corrupted_frames: bool = False
    frame_check_luma_psnr_threshold_db: float = 30.0
    frame_check_chroma_psnr_threshold_db: float = 30.0
    vpy_denoise_strength: float = 0.6
    vpy_dehalo_strength: float = 0.0
    vpy_dering_strength: float = 0.0
    vpy_deband_strength: float = 0.5
    vpy_antialiasing_strength: float = 0.5
    audio_encoding: AudioEncodingSettings = AudioEncodingSettings()
    # Skip resolving an unused CPU command for GPU-only jobs or completed outputs.
    cpu_command: CpuEncodeCommand | str | None = None
    chroma_format: str = 'yuv420'
    output_resolution: OutputResolution = OutputResolution()
    hdr_to_sdr: bool = False
    getnative_max_height: int = EncodePreferences.getnative_max_height
    stereo_layout: str = "2d"

    def cpu_encode_choice(self) -> VideoEncodeChoice:
        return VideoEncodeChoice(self.encoder, self.bit_depth, self.encoder_parameters, chroma_format=self.chroma_format)

    def resolve_cpu_command(self) -> CpuEncodeCommand | None:
        if not isinstance(self.cpu_command, str):
            return self.cpu_command
        return capture_cpu_encode_command(
            self.cpu_command, self.encoder_parameters, bit_depth=self.bit_depth, chroma_format=self.chroma_format,
        )


@dataclass(frozen=True)
class EncodeRow:
    """One visible main or SP row and its exact planned output."""

    source_path: str
    output_path: str
    vpy_path: str
    subtitle_path: str = ''
    subtitle_language: str = ''
    configuration_key: int | None = None
    configuration: dict[str, int | str] | None = None
    sp_entry: SpEntry | None = None
    selected: bool = True
    uses_main_output: bool = False
    audio_tracks: tuple[str, ...] = ()
    subtitle_tracks: tuple[str, ...] = ()
    audio_codec_choices: tuple[str, ...] = ()
    track_language_overrides: tuple[tuple[str, str], ...] = ()
    video_encode: VideoEncodeChoice | None = None
    output_resolution: OutputResolution | None = None
    encoder_parameters: str | None = None
    materialized_vpy: bool = False
    vpy_script: str | None = None
    source_signature: tuple[int, int] | None = None
    container_edits: ContainerEdits = ContainerEdits()
    # An explicit empty selection is an audio/subtitle job. None is an uncaptured source.
    video_tracks: tuple[str, ...] | None = None
    source_video_ids: tuple[str, ...] = ()
    enhancement_layers: tuple[tuple[str, str], ...] = ()
    presentation: EditionInput | None = None

    @property
    def encodes_video(self) -> bool:
        return self.output_path.lower().endswith(VIDEO_SUFFIXES) and not self.uses_main_output and self.video_tracks != ()


@dataclass(frozen=True)
class EncodeRequest:
    """Complete GUI snapshot consumed by one Encode worker."""

    input_mode: str
    source_root: str
    output_folder: str
    main_rows: tuple[EncodeRow, ...]
    sp_rows: tuple[EncodeRow, ...]
    settings: EncodeSettings
    selected_mpls: tuple[tuple[str, str], ...] = ()
    movie_mode: bool = False
    mux_dolby_vision: bool = True
    allow_partial_missing_non_video_tracks: bool = False
    track_selection_config: dict[str, dict[str, list[str]]] | None = None
    track_language_config: dict[str, dict[str, str]] | None = None
    main_alternate_mpls: dict[str, tuple[str, ...]] | None = None
    compress_pgs: bool = False
    save_disc_error_log: bool = False
    chapter_titles: dict[str, ChapterNames] | None = None
    track_names: dict[str, dict[str, OutputTrackName]] | None = None
    track_formats: FilenamePreferences = FilenamePreferences()
    disc_covers: dict[str, str] | None = None
    demux_plan: MuxRequest | None = None
    disc_errors: tuple[dict, ...] = ()
    editions: dict[int, DiscEditions] | None = None

    @property
    def keep_dolby_vision(self) -> bool:
        return self.mux_dolby_vision and not self.settings.hdr_to_sdr


def validate_encode_request(
        request: EncodeRequest, check_tools: bool = False, *, planned_outputs: set[str] | None = None,
) -> EncodeRequest:
    """Check the request and capture the visible CPU command when a row needs it."""
    if request.input_mode not in ('bdmv', 'remux', 'demux'):
        raise ValueError(
            translate_text('Unsupported encode input mode: {mode}').format(mode=request.input_mode)
        )
    height = request.settings.getnative_max_height
    if type(height) is not int or not GETNATIVE_HEIGHT_RANGE[0] <= height <= GETNATIVE_HEIGHT_RANGE[1]:
        raise ValueError(translate_text('Invalid encode setting: {name}={value}').format(
            name='getnative_max_height', value=height,
        ))
    valid_settings = (
        ('stereo_layout', request.settings.stereo_layout, ('2d', 'sbs', 'tab')),
        ('subtitle_mode', request.settings.subtitle_mode, ('external', 'soft', 'hard')),
        ('encoder', request.settings.encoder, ('x264', 'x265', 'svtav1')),
        ('bit_depth', request.settings.bit_depth, ('8', '10', '12')),
        ('chroma_format', request.settings.chroma_format, CHROMA_FORMATS),
        (
            'default_lossless_audio_codec',
            request.settings.default_lossless_audio_codec,
            ('flac', 'aac', 'opus'),
        ),
    )
    for setting_name, setting_value, allowed_values in valid_settings:
        if setting_value not in allowed_values or (
                setting_name == 'bit_depth'
                and request.settings.encoder == 'x264'
                and setting_value == '12'
        ):
            raise ValueError(
                translate_text('Invalid encode setting: {name}={value}').format(
                    name=setting_name,
                    value=setting_value,
                )
            )
    for setting_name, setting_value, minimum, maximum in (
            (
                'frame_check_luma_psnr_threshold_db',
                request.settings.frame_check_luma_psnr_threshold_db,
                0.0,
                100.0,
            ),
            (
                'frame_check_chroma_psnr_threshold_db',
                request.settings.frame_check_chroma_psnr_threshold_db,
                0.0,
                100.0,
            ),
            ('vpy_denoise_strength', request.settings.vpy_denoise_strength, 0.0, 3.0),
            ('vpy_dehalo_strength', request.settings.vpy_dehalo_strength, 0.0, 1.0),
            ('vpy_dering_strength', request.settings.vpy_dering_strength, 0.0, 1.0),
            ('vpy_deband_strength', request.settings.vpy_deband_strength, 0.0, 1.0),
            (
                'vpy_antialiasing_strength',
                request.settings.vpy_antialiasing_strength,
                0.0,
                1.0,
            ),
    ):
        if (
                isinstance(setting_value, bool)
                or not isinstance(setting_value, (int, float))
                or not minimum <= float(setting_value) <= maximum
        ):
            raise ValueError(
                translate_text('Invalid encode setting: {name}={value}').format(
                    name=setting_name,
                    value=setting_value,
                )
            )
    source_root = os.path.abspath(os.path.normpath(request.source_root))
    output_folder = os.path.abspath(os.path.normpath(request.output_folder))
    if not os.path.isdir(source_root) and not (request.input_mode == "bdmv" and disc_files.is_image(source_root)):
        raise FileNotFoundError(
            translate_text('Encode source folder does not exist: {path}').format(path=source_root)
        )
    validate_output_directory(request.output_folder)
    output_is_in_source = Path(output_folder).resolve().is_relative_to(Path(source_root).resolve())
    if output_is_in_source:
        raise ValueError(
            translate_text('Encode output folder cannot be inside the source folder: {path}').format(
                path=output_folder
            )
        )
    if (not request.main_rows and not (request.input_mode == 'bdmv' and any(row.selected for row in request.sp_rows))
            and not (request.demux_plan and request.demux_plan.copies)):
        raise ValueError(translate_text('Encode task has no main rows'))

    audio_codecs = {'flac', 'aac', 'opus'}
    if request.input_mode == 'demux':
        # Loose tracks use the empty choice for passthrough, including lossy audio.
        audio_codecs.add('')
        plan = request.demux_plan
        if not plan or request.sp_rows or len(request.main_rows) != len(plan.outputs):
            raise ValueError(translate_text('Task configuration is empty'))
        for row, (target, tracks) in zip(request.main_rows, plan.outputs):
            if (Path(row.output_path) != target or not tracks
                    or row.video_tracks != tuple(str(i) for i, t in enumerate(tracks) if t.kind == 'video')
                    or row.audio_tracks != tuple(str(i) for i, t in enumerate(tracks) if t.kind == 'audio')
                    or row.subtitle_tracks != tuple(str(i) for i, t in enumerate(tracks) if t.kind == 'subtitles')):
                raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=source_root))
    elif request.demux_plan is not None:
        raise ValueError(translate_text('Unsupported encode input mode: {mode}').format(mode=request.input_mode))

    if request.input_mode == 'bdmv':
        if request.main_rows and not request.selected_mpls:
            raise ValueError(translate_text('Main MPLS is not selected'))

        def resolve_playlist_path(playlist_root: str, playlist_value: str) -> str:
            root = os.path.normpath(str(playlist_root or request.source_root)).rstrip(os.sep)
            raw_playlist = str(playlist_value or '').strip()
            if disc_files.isfile(raw_playlist):
                return os.path.abspath(os.path.normpath(raw_playlist))
            normalized_playlist = raw_playlist.replace('\\', '/')
            if normalized_playlist.lower().endswith('.mpls'):
                if normalized_playlist.lower().startswith('bdmv/playlist/'):
                    return os.path.abspath(os.path.join(root, *normalized_playlist.split('/')))
                playlist_name = os.path.basename(normalized_playlist)
            else:
                playlist_name = os.path.splitext(os.path.basename(normalized_playlist))[0] + '.mpls'
            return os.path.abspath(os.path.join(root, 'BDMV', 'PLAYLIST', playlist_name))

        selected_playlist_paths: set[str] = set()
        for playlist_root, selected_playlist in request.selected_mpls:
            playlist_path = resolve_playlist_path(playlist_root, selected_playlist)
            if not disc_files.control_exists(playlist_path):
                raise FileNotFoundError(
                    translate_text('Selected main playlist does not exist: {path}').format(
                        path=playlist_path
                    )
                )
            normalized_playlist = os.path.normcase(playlist_path)
            if normalized_playlist in selected_playlist_paths:
                raise ValueError(
                    translate_text('Selected main playlist is duplicated: {path}').format(
                        path=playlist_path
                    )
                )
            selected_playlist_paths.add(normalized_playlist)
        configuration_keys = [row.configuration_key for row in request.main_rows]
        if any(key is None or row.configuration is None for key, row in zip(configuration_keys, request.main_rows)):
            raise ValueError(translate_text('Encode main row has no task configuration'))
        if len(set(configuration_keys)) != len(configuration_keys):
            raise ValueError(translate_text('Encode main rows contain duplicate task configuration keys'))
        configured_playlist_paths: set[str] = set()
        for row in request.main_rows:
            row_configuration = row.configuration or {}
            configured_playlist = resolve_playlist_path(
                str(row_configuration.get('folder') or request.source_root),
                str(row_configuration.get('selected_mpls') or ''),
            )
            normalized_configured_playlist = os.path.normcase(configured_playlist)
            if normalized_configured_playlist not in selected_playlist_paths:
                raise ValueError(
                    translate_text('Task row references an unselected main playlist: {path}').format(
                        path=configured_playlist
                    )
                )
            configured_playlist_paths.add(normalized_configured_playlist)
        unconfigured_playlists = selected_playlist_paths - configured_playlist_paths
        if unconfigured_playlists:
            raise ValueError(
                translate_text('Selected main playlist has no task rows: {path}').format(
                    path=next(iter(unconfigured_playlists))
                )
            )

    reserved_names = {'CON', 'PRN', 'AUX', 'NUL'} | {
        f'{prefix}{number}'
        for prefix in ('COM', 'LPT')
        for number in range(1, 10)
    }
    if planned_outputs is None:
        planned_outputs = set()
    for path in validate_outputs(request.editions, {row.configuration_key: row.output_path for row in request.main_rows},
                                 occupied=planned_outputs, disabled=request.input_mode != 'bdmv', tools=check_tools,
                                 subtitle_mode=request.settings.subtitle_mode,
                                 subtitles={r.output_path: r.subtitle_path for r in request.main_rows if r.subtitle_path}):
        planned_outputs.add(os.path.normcase(path))
    if request.demux_plan:
        planned_outputs.update(os.path.normcase(str(p)) for p in request.demux_plan.directories)
        planned_outputs.update(os.path.normcase(str(p)) for _, p in request.demux_plan.copies)
    selected_rows = [(row, request.input_mode == 'remux' and row.source_path.lower().endswith('.mka'))
                     for row in request.main_rows]
    selected_rows.extend((row, True) for row in request.sp_rows if row.selected)
    attached_tracks = {os.path.normcase(row.output_path) for row in request.sp_rows
                       if row.selected and row.uses_main_output and (row.audio_tracks or row.subtitle_tracks)}

    def is_valid_remux_checkpoint(row: EncodeRow) -> bool:
        if request.input_mode != 'remux' or not os.path.exists(row.output_path):
            return False
        if os.path.isdir(row.source_path):
            return os.path.isdir(row.output_path)
        return os.path.isfile(row.output_path) and os.path.getsize(row.output_path) > 0

    cpu_choices_with_overrides = []
    for row_number, (row, is_sp_row) in enumerate(selected_rows, 1):
        row_is_checkpoint = is_valid_remux_checkpoint(row)
        choice = row.video_encode
        if not row_is_checkpoint and not row.uses_main_output and row.video_tracks is not None:
            if request.input_mode == 'remux' and (row.source_signature is not None or row.source_video_ids):
                video_ids = set(row.video_tracks)
                layer_ids = {layer for _, layer in row.enhancement_layers}
                if (video_ids - set(row.source_video_ids) or video_ids.intersection(layer_ids)
                        or len(video_ids) != len(row.video_tracks)):
                    raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=row.source_path))
            if not row.video_tracks and row.output_path.lower().endswith(DISC_TRACK_SUFFIXES):
                if row.subtitle_path and request.settings.subtitle_mode == 'hard':
                    raise ValueError(translate_text('Burning in subtitles requires a selected video track: {path}').format(
                        path=row.output_path))
                soft_subtitle = row.subtitle_path and request.settings.subtitle_mode == 'soft'
                if not (row.audio_tracks or row.subtitle_tracks or soft_subtitle
                        or os.path.normcase(row.output_path) in attached_tracks):
                    raise ValueError(translate_text('No tracks are selected for output: {path}').format(path=row.output_path))
        if not row_is_checkpoint and row.encodes_video and choice is not None:
            device = choice.device
            if device is None:
                supported = (
                    choice.chroma_format in CHROMA_FORMATS and choice.encoder in ENCODER_PATH_NAMES
                    and choice.bit_depth in (('8', '10') if choice.encoder == 'x264' else ('8', '10', '12'))
                )
            else:
                supported = (
                    device.backend in GPU_BACKENDS and (choice.encoder, choice.bit_depth) in device.formats
                    and choice.output_chroma_format in gpu_chroma_candidates(choice)
                )
            if not supported:
                raise ValueError(translate_text('Unsupported video encoding mode in row {row}').format(row=row_number))
        if not row_is_checkpoint and row.encodes_video:
            effective_choice = choice or request.settings.cpu_encode_choice()
            parameters = effective_choice.parameters if row.encoder_parameters is None else row.encoder_parameters
            try:
                if effective_choice.device is not None:
                    hardware_encoder_parameters(parameters, encoder=effective_choice.encoder)
                elif row.encoder_parameters is not None:
                    cpu_choices_with_overrides.append((row_number, effective_choice, parameters))
            except ValueError as error:
                raise ValueError(translate_text('Video encoding parameters in row {row}: {detail}').format(
                    row=row_number, detail=error,
                )) from error
        if len(row.audio_tracks) != len(row.audio_codec_choices):
            raise ValueError(
                translate_text('Audio codec choices do not match selected tracks in row {row}').format(
                    row=row_number
                )
            )
        if any(codec not in audio_codecs for codec in row.audio_codec_choices):
            raise ValueError(
                translate_text('Invalid audio codec choice in row {row}').format(row=row_number)
            )
        source_path = os.path.abspath(os.path.normpath(row.source_path)) if row.source_path else ''
        if request.input_mode == 'remux' and not os.path.isfile(source_path):
            message = 'SP source does not exist in row {row}' if is_sp_row \
                else 'Encode source does not exist in row {row}'
            raise FileNotFoundError(translate_text(message).format(row=row_number))
        subtitle_path = os.path.abspath(os.path.normpath(row.subtitle_path)) if row.subtitle_path else ''
        if request.input_mode == 'remux' and not row_is_checkpoint:
            if row.source_signature is not None and signature(source_path) != row.source_signature:
                raise ValueError(translate_text('Source changed. Reload the folder: {path}').format(path=source_path))
            row.container_edits.validate()
            if row.presentation:
                row.presentation.verify_sources()
                if row.presentation.selected is None and row.subtitle_path and not row_is_checkpoint:
                    validate_subtitle(row.subtitle_path, request.settings.subtitle_mode,
                                      [e.duration for e in row.presentation.editions])
                    subtitle_windows(row.presentation.editions, row.subtitle_path)
                if row.presentation.selected is None and not row.output_path.lower().endswith('.mkv'):
                    raise ValueError(translate_text('The selected video or chapter layout requires Matroska.'))
        external_subtitle_is_checkpoint = False
        if (
                row_is_checkpoint
                and subtitle_path
                and request.settings.subtitle_mode == 'external'
        ):
            subtitle_extension = os.path.splitext(subtitle_path)[1]
            external_subtitle_path = (
                os.path.splitext(os.path.abspath(row.output_path))[0]
                + subtitle_extension
            )
            external_subtitle_is_checkpoint = os.path.isfile(
                external_subtitle_path
            )
        subtitle_source_is_required = not row_is_checkpoint or (
            request.settings.subtitle_mode == 'external'
            and not external_subtitle_is_checkpoint
        )
        if (
                subtitle_path
                and subtitle_source_is_required
                and not os.path.isfile(subtitle_path)
        ):
            raise FileNotFoundError(
                translate_text('Subtitle file does not exist: {path}').format(path=subtitle_path)
            )
        if (
                subtitle_path
                and not row_is_checkpoint
                and request.settings.subtitle_mode == 'hard'
                and os.path.splitext(subtitle_path)[1].lower() not in ('.ass', '.ssa', '.srt')
        ):
            raise ValueError(
                translate_text('Hardsub supports only ASS/SSA/SRT: {path}').format(
                    path=subtitle_path
                )
            )
        if not row_is_checkpoint and row.encodes_video:
            vpy_path = os.path.abspath(os.path.normpath(row.vpy_path)) if row.vpy_path else ''
            if not os.path.isfile(vpy_path):
                raise FileNotFoundError(
                    translate_text('VPy file does not exist in row {row}: {path}').format(
                        row=row_number,
                        path=vpy_path,
                    )
                )

        output_path = os.path.abspath(os.path.normpath(row.output_path)) if row.output_path else ''
        output_name = os.path.basename(output_path)
        if (
                (not is_sp_row and not output_name.lower().endswith(
                    DISC_TRACK_SUFFIXES if request.input_mode == 'bdmv' and row.video_tracks == () else VIDEO_SUFFIXES))
                or not output_name
                or not os.path.splitext(output_name)[0]
                or (
                    request.input_mode == 'bdmv' and not is_sp_row
                    and os.path.normcase(os.path.dirname(output_path))
                    != os.path.normcase(output_folder)
                )
                or output_name.rstrip(' .') != output_name
                or any(character in output_name for character in '<>:"/\\|?*')
                or any(ord(character) < 32 for character in output_name)
                or os.path.splitext(output_name)[0].upper() in reserved_names
        ):
            raise ValueError(
                translate_text('Invalid encode output name in row {row}: {name}').format(
                    row=row_number,
                    name=output_name,
                )
            )
        try:
            output_is_planned = bool(output_path) and os.path.commonpath(
                (output_folder, output_path)
            ) == output_folder
        except ValueError:
            output_is_planned = False
        if request.input_mode == 'remux':
            resolved = Path(output_path).resolve()
            output_is_planned = (output_is_planned and resolved.is_relative_to(Path(output_folder).resolve())
                                 and not resolved.is_relative_to(Path(source_root).resolve()))
            if row.source_signature is not None:
                relative = Path(source_path).relative_to(source_root)
                output_is_planned = (output_is_planned and Path(output_path).relative_to(output_folder).parent == relative.parent
                                     and (Path(output_path).suffix.lower() == relative.suffix.lower()
                                          or relative.suffix.lower() in VIDEO_SUFFIXES
                                          and Path(output_path).suffix.lower() in VIDEO_SUFFIXES))
        if not output_is_planned:
            raise ValueError(
                translate_text('Encode output is outside the selected output folder: {path}').format(
                    path=output_path
                )
            )
        if request.input_mode != 'remux' and subtitle_path and request.settings.subtitle_mode == 'external':
            sidecar = Path(output_path).with_suffix(Path(subtitle_path).suffix)
            if os.path.normcase(str(sidecar)) in planned_outputs:
                raise ValueError(translate_text('Duplicate output path: {path}').format(path=sidecar))
            if os.path.lexists(sidecar):
                raise FileExistsError(translate_text('Output file already exists: {path}').format(path=sidecar))
            planned_outputs.add(os.path.normcase(str(sidecar)))
        normalized_output = os.path.normcase(output_path)
        if normalized_output in planned_outputs:
            if not (request.input_mode == 'bdmv' and is_sp_row and row.uses_main_output):
                raise ValueError(translate_text('Duplicate output path: {path}').format(path=output_path))
        planned_outputs.add(normalized_output)
        if output_path.lower().endswith('.mp4') and not row.uses_main_output:
            fallback = output_path[:-4] + '.mkv'
            if os.path.normcase(fallback) in planned_outputs:
                raise ValueError(translate_text('Duplicate output path: {path}').format(path=fallback))
            if not row_is_checkpoint and os.path.lexists(fallback):
                raise FileExistsError(translate_text('Output file already exists: {path}').format(path=fallback))
            planned_outputs.add(os.path.normcase(fallback))
        if os.path.exists(output_path):
            if request.input_mode != 'remux':
                raise FileExistsError(
                    translate_text('Output file already exists: {path}').format(path=output_path)
                )
            if not row_is_checkpoint:
                raise FileExistsError(
                    translate_text('Existing resumable output is invalid: {path}').format(path=output_path)
                )
        elif request.settings.check_corrupted_frames and row.encodes_video:
            count = len(row.video_tracks or ())
            separate = count > 1 or len(row.source_video_ids) > 1
            for number in range(1, count + 1) if separate else (0,):
                report_path = frame_check_report_path(output_path, number)
                report_key = os.path.normcase(report_path)
                if os.path.exists(report_path) or report_key in planned_outputs:
                    raise FileExistsError(translate_text('Frame check report already exists: {path}').format(
                        path=report_path))
                planned_outputs.add(report_key)

    if not check_tools:
        return request
    pending_rows = [
        (row, is_sp_row)
        for row, is_sp_row in selected_rows
        if not is_valid_remux_checkpoint(row)
    ]
    pending_video_rows = [
        (row, is_sp_row)
        for row, is_sp_row in pending_rows
        if row.encodes_video
    ]
    pending_matroska_rows = [
        (row, is_sp_row)
        for row, is_sp_row in pending_rows
        if os.path.splitext(row.output_path)[1].lower() in CONTAINER_SUFFIXES
    ]
    if pending_video_rows:
        require_tool_path("VSPIPE_PATH")
        if request.settings.hdr_to_sdr or any(
                (row.output_resolution or request.settings.output_resolution).enabled for row, _ in pending_video_rows
        ):
            require_tool_path("FFPROBE_PATH")
        if tool_path("PLUGIN_PATH"):
            require_tool_path("PLUGIN_PATH")
        choices = {row.video_encode or request.settings.cpu_encode_choice() for row, _ in pending_video_rows}
        cpu_modes = {(choice.encoder, choice.bit_depth) for choice in choices if choice.device is None}
        cpu_command = request.settings.cpu_command
        if cpu_modes and isinstance(cpu_command, str):
            cpu_command = request.settings.resolve_cpu_command()
            request = replace(request, settings=replace(request.settings, cpu_command=cpu_command))
        for row_number, choice, parameters in cpu_choices_with_overrides:
            try:
                if cpu_command is None:
                    default_cpu_encode_command(choice.encoder, choice.bit_depth, parameters, chroma_format=choice.chroma_format)
                else:
                    cpu_command.with_parameters(parameters, bit_depth=choice.bit_depth, chroma_format=choice.chroma_format)
            except ValueError as error:
                raise ValueError(translate_text('Video encoding parameters in row {row}: {detail}').format(
                    row=row_number, detail=error,
                )) from error
        if cpu_modes and cpu_command is not None:
            require_tool_path("FFPROBE_PATH")
        for encoder, depth in cpu_modes:
            if cpu_command is not None:
                if depth != '12' or cpu_command.encoder != 'svtav1' or not cpu_command.uses_builtin_encoder():
                    continue
                encoder, encoder_path = cpu_command.encoder, cpu_command.arguments[0]
            else:
                encoder_path = require_tool_path(ENCODER_PATH_NAMES[encoder])
            if encoder == 'svtav1' and depth == '12' and '12' not in probe_svt_av1_bit_depths(encoder_path):
                raise ValueError(translate_text(
                    'The selected SVT-AV1 encoder does not advertise 12-bit support: {path}'
                ).format(path=encoder_path))
        if any(choice.device is not None for choice in choices):
            require_tool_path("FFMPEG_PATH")
            require_tool_path("FFPROBE_PATH")
            require_tool_path("MKV_INFO_PATH")
    if pending_matroska_rows:
        require_tool_path("MKV_MERGE_PATH")
        if pending_video_rows and request.input_mode == "remux":
            require_tool_path("MKV_EXTRACT_PATH")
    if request.input_mode in ('bdmv', 'demux') and any(
            row.audio_tracks and (request.input_mode == 'bdmv' or request.settings.audio_encoding.cleanup_enabled
                                  or any(row.audio_codec_choices)) for row, _ in pending_rows):
        validate_audio_cleanup_tools()
    if request.input_mode in ('bdmv', 'demux') and any(
            'aac' in row.audio_codec_choices or row.output_path.lower().endswith('.m4a')
            for row, _ in pending_rows
    ):
        require_aac_encoder(request.settings.audio_encoding.aac_encoder)
    if request.input_mode == 'remux':
        for row, _is_sp_row in pending_rows:
            source_extension = os.path.splitext(row.source_path)[1].lower()
            if source_extension not in ('.mkv', '.mp4', '.mka'):
                continue
            validate_audio_conversion_tools(
                row.source_path,
                row.audio_tracks,
                row.audio_codec_choices,
                request.settings.audio_encoding,
            )
    if request.input_mode == 'bdmv' and pending_rows:
        require_tool_path('TS_MUXER_PATH')
        require_tool_path('FFPROBE_PATH')
    if (
            (request.settings.output_comparison_images and any(row.encodes_video for row, _ in selected_rows))
            or (
                pending_video_rows
                and (
                    request.settings.auto_crop_black_borders
                    or request.settings.check_corrupted_frames
                )
            )
    ):
        require_tool_path("FFMPEG_PATH")
        require_tool_path("FFPROBE_PATH")
    scripts = {}
    for row, _ in pending_video_rows:
        if row.materialized_vpy:
            script = Path(row.vpy_path).read_text(encoding='utf-8-sig')
            try:
                bind_vpy_source(script, '')
            except (SyntaxError, ValueError) as error:
                raise ValueError(translate_text('Invalid VPy for {name}: {error}').format(
                    name=os.path.basename(row.output_path), error=error,
                )) from error
            scripts[id(row)] = script
    if scripts:
        request = replace(request, **{
            name: tuple(replace(row, vpy_script=scripts[id(row)]) if id(row) in scripts else row for row in rows)
            for name, rows in (('main_rows', request.main_rows), ('sp_rows', request.sp_rows))
        })
    return request


__all__ = ['EncodeRequest', 'EncodeRow', 'EncodeSettings', 'validate_encode_request']
