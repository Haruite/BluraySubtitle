"""IDE contracts for the split `BluraySubtitle` service.

The declarations are verified against the mixins by
`tools/check_split_contracts.py`.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any, Callable, Optional


from src.bdmv import Chapter, MPLS
from src.bdmv.episodes import EpisodePlan
from src.bdmv.m2ts import M2TSTiming
from src.bdmv.navigation import Navigation
from src.core.app_config import RemuxPreferences
from src.core.disc_options import DiscSelection
from src.core.filenames import ChapterNames, FilenamePreferences
from src.core.video_format import OutputResolution
from src.runtime.audio_conversion import AudioEncodingSettings
from src.runtime.remux import RemuxMainJob, RemuxRequest
from src.runtime.encode import EncodeRequest, EncodeRow
from src.runtime.encode_command import CpuEncodeCommand
from src.runtime.encode_results import EncodeBatchResult
from src.runtime.hardware_encode import GpuEncodeDevice
from src.runtime.sp import SpEntry, SpJob
from src.runtime.disc_demux import DiscMedia
from src.runtime.disc_pipeline import DiscJob


class BluraySubtitleServiceBase:
    """Base class with declared attrs/method contracts for service split."""

    __init_service_base_attrs__: bool = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize optionally declared attrs for tooling."""
        if not bool(getattr(type(self), "__init_service_base_attrs__", False)):
            return
        self._disc_output_name_cache = None
        self._sp_index_by_bdmv = None
        self._subtitle_cache = None
        self.approx_episode_duration_seconds = None
        self.bdmv_path = None
        self.bluray_folders = None
        self.checked = None
        self.configuration = None
        self.episode_subtitle_languages = None
        self.encode_warnings = None
        self.movie_mode = None
        self.progress_dialog = None
        self.remux_warnings = None
        self.sub_files = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        for _name, _obj in BluraySubtitleServiceBase.__dict__.items():
            if _name in {"__init__", "__init_subclass__"}:
                continue
            _fn = None
            if isinstance(_obj, staticmethod):
                _fn = _obj.__func__
            elif isinstance(_obj, classmethod):
                _fn = _obj.__func__
            elif callable(_obj):
                _fn = _obj
            if _fn is not None:
                setattr(_fn, "__service_base_stub__", True)

    # BEGIN GENERATED MIXIN CONTRACTS
    def _assign_movie_sp_output_names(self, entries, configuration, formats) -> None:
        raise NotImplementedError

    @staticmethod
    def _configuration_drop_invalid_episode_rows(configuration: dict[int, dict[str, int | str]]) -> dict[int, dict[str, int | str]]:
        raise NotImplementedError

    @staticmethod
    def _default_track_selection_from_streams(streams: list[dict[str, object]], pid_to_lang: Optional[dict[int, str]]=None) -> tuple[list[str], list[str]]:
        raise NotImplementedError

    @staticmethod
    def _detect_sp_looping_mpls(mpls_path: str) -> int:
        raise NotImplementedError

    @staticmethod
    def _disc_paths_for_output_title(bdmv_root: str, selected_mpls_no_ext: str) -> tuple[str, str, str]:
        raise NotImplementedError

    def _encode_rows(self, request: EncodeRequest, main_rows: list[EncodeRow], sp_rows: list[EncodeRow], cancel_event: Optional[threading.Event], *, companion_root: str='', disc_jobs: Optional[dict[str, DiscJob]]=None) -> EncodeBatchResult:
        raise NotImplementedError

    @staticmethod
    def _enrich_configuration_chapter_bounds(configuration: dict[int, dict[str, int | str]]) -> None:
        raise NotImplementedError

    def _export_sp_images(self, job: SpJob, output_path: str, *, cancel_event: Optional[threading.Event]=None) -> None:
        raise NotImplementedError

    def _extract_sample_images(self, video_path: str, temp_dir: str, max_total: int=100, score_map: Optional[dict[str, float]]=None, *, cancel_event: Optional[threading.Event]=None) -> list[str]:
        raise NotImplementedError

    @staticmethod
    def _finalize_configuration_episode_rows(configuration: dict[int, dict[str, int | str]]) -> dict[int, dict[str, int | str]]:
        raise NotImplementedError

    @staticmethod
    def _frame_discriminability_score(image_path: str) -> float:
        raise NotImplementedError

    @staticmethod
    def _group_selected_mpls_by_folder_runs(selected_mpls: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
        raise NotImplementedError

    def _infer_native_resolution(self, video_path: str, *, cancel_event: Optional[threading.Event]=None) -> Optional[dict]:
        raise NotImplementedError

    @staticmethod
    def _is_audio_only_media(media_path: str) -> bool:
        raise NotImplementedError

    @staticmethod
    def _m2ts_duration_90k(m2ts_path: str) -> int:
        raise NotImplementedError

    @staticmethod
    def _m2ts_track_streams(m2ts_path: str, *, with_languages: bool=False) -> list[dict[str, object]]:
        raise NotImplementedError

    @staticmethod
    def _mkvmerge_identify_json(media_path: str) -> dict[str, object]:
        raise NotImplementedError

    def _movie_sp_covered_by_table2(self, bdmv_index: int, sp_detail: str, table2_details: list[str]) -> bool:
        raise NotImplementedError

    @staticmethod
    def _mpls_track_mapping_signature(logical_slot: dict[str, object]) -> tuple[tuple[str, int], ...]:
        raise NotImplementedError

    @staticmethod
    def _mpls_track_selection_key(mpls_path: str, bucket: str, slot_index: int) -> str:
        raise NotImplementedError

    @staticmethod
    def _mpls_track_streams(mpls_path: str, *, mpls: MPLS | None=None) -> list[dict[str, object]]:
        raise NotImplementedError

    @staticmethod
    def _norm_lang_for_track_selection(raw: object) -> str:
        raise NotImplementedError

    @staticmethod
    def _pid_lang_from_media_streams(streams: list[dict[str, object]]) -> dict[int, str]:
        raise NotImplementedError

    def _preload_subtitles(self, file_paths: list[str], cancel_event: Optional[threading.Event]=None):
        raise NotImplementedError

    def _preload_subtitles_multiprocess(self, file_paths: list[str], cancel_event: Optional[threading.Event]=None):
        raise NotImplementedError

    def _preload_subtitles_single(self, file_paths: list[str], cancel_event: Optional[threading.Event]=None):
        raise NotImplementedError

    def _prepare_remux_main_jobs(self, request: RemuxRequest, *, destination: str='') -> tuple[str, list[RemuxMainJob]]:
        raise NotImplementedError

    def _prepare_sp_jobs(self, entries: tuple[SpEntry, ...], destination_folder: str, main_jobs: list[RemuxMainJob], track_selection_config: dict[str, dict[str, list[str]]] | None, track_language_config: dict[str, dict[str, str]]) -> list[SpJob]:
        raise NotImplementedError

    @staticmethod
    def _probe_m2ts_for_remux_source(source_path: str) -> tuple[str, str]:
        raise NotImplementedError

    def _progress(self, value: Optional[int]=None, text: Optional[str]=None):
        raise NotImplementedError

    @staticmethod
    def _read_media_streams(media_path: str, *, cancel_event: threading.Event | None=None, timeout: float | None=None) -> list[dict[str, object]]:
        raise NotImplementedError

    def _resolve_disc_output_name(self, selected_mpls_no_ext: str) -> str:
        raise NotImplementedError

    @staticmethod
    def _resolve_mpls_path_from_conf(conf: dict[str, int | str], bdmv_root: str='') -> str:
        raise NotImplementedError

    @staticmethod
    def _selected_pid_slots_for_mpls(mpls_path: str, track_configuration: dict[str, object], *, alternate_mpls_paths: tuple[str, ...]=(), windows: tuple[tuple[int, int], ...]=()) -> list[dict[str, object]]:
        raise NotImplementedError

    def _sp_m2ts_detail_for_entry(self, bdmv_index: int, mpls_file: str, m2ts_files: list[str]) -> str:
        raise NotImplementedError

    @staticmethod
    def _standalone_m2ts_timing(m2ts_path: str, *, check_canceled: Callable[[], None] | None=None) -> tuple[float, str]:
        raise NotImplementedError

    @staticmethod
    def _stream_service_id(stream: dict) -> Optional[int]:
        raise NotImplementedError

    @staticmethod
    def _video_frame_count_static(media_path: str, progress_callback: Optional[Callable[[int, float, Optional[float], Optional[float]], None]]=None, cancel_event: Optional[threading.Event]=None, max_frames: Optional[int]=None) -> int:
        raise NotImplementedError

    def _volume_configuration_no_sub_files(self, volume_selected: list[tuple[str, str]], cancel_event: Optional[threading.Event]=None, episode_plans: dict[str, EpisodePlan] | None=None) -> dict[int, dict[str, int | str]]:
        raise NotImplementedError

    def add_chapters_to_mkv(self, mkv_targets: list[tuple[str, str]], selected_mpls: list[str], edit_original: bool, cancel_event: Optional[threading.Event]=None, chapter_titles: dict[str, ChapterNames] | None=None) -> None:
        raise NotImplementedError

    def build_movie_mode_configuration(self, selected_mpls: list[tuple[str, str]], formats: FilenamePreferences=FilenamePreferences()) -> tuple[dict[int, dict[str, int | str]], list[str]]:
        raise NotImplementedError

    def build_movie_mode_sp_entries(self, configuration: dict[int, dict[str, int | str]], formats: FilenamePreferences=FilenamePreferences(), *, navigation: Navigation | None=None, ocr_threshold: float=RemuxPreferences.ocr_confidence_threshold, chapters: dict[str, Chapter] | None=None, options: DiscSelection=DiscSelection(), structures=None, tracks=None, roles=None, main_tracks=None) -> list[dict[str, object]]:
        raise NotImplementedError

    def completion(self):
        raise NotImplementedError

    def encode_task(self, output_file: str, vpy_path: str, encoder_parameters: str, subtitle_mode: str, *, source_file: str, encoder: str, bit_depth: str, selected_audio_tracks: tuple[str, ...], selected_subtitle_tracks: tuple[str, ...], audio_codec_choices: tuple[str, ...], track_language_overrides: tuple[tuple[str, str], ...], subtitle_path: str='', subtitle_language: str='', compress_pgs: bool=False, audio_encoding: AudioEncodingSettings=AudioEncodingSettings(), disc_media: Optional[DiscMedia]=None, auto_crop_black_borders: bool=False, vpy_denoise_strength: float=0.6, vpy_dehalo_strength: float=0.0, vpy_dering_strength: float=0.0, vpy_deband_strength: float=0.5, vpy_antialiasing_strength: float=0.5, materialized_vpy: bool=False, check_corrupted_frames: bool=False, frame_check_luma_psnr_threshold_db: float=30.0, frame_check_chroma_psnr_threshold_db: float=30.0, progress_name: str='', frame_progress: Callable[[int, int], None] | None=None, cancel_event: Optional[threading.Event]=None, hardware_device: GpuEncodeDevice | None=None, cpu_command: CpuEncodeCommand | None=None, chroma_format: str='yuv420', output_resolution: OutputResolution=OutputResolution(), hdr_to_sdr: bool=False, input_mode: str='remux') -> None:
        raise NotImplementedError

    def episodes_encode(self, request: EncodeRequest, cancel_event: Optional[threading.Event]=None) -> EncodeBatchResult:
        raise NotImplementedError

    def episodes_remux(self, request: RemuxRequest, cancel_event: Optional[threading.Event]=None) -> None:
        raise NotImplementedError

    def generate_configuration_from_selected_mpls(self, selected_mpls: list[tuple[str, str]], subtitle_chapters: Optional[dict[int, tuple[str, int]]]=None, subtitle_index: Optional[int]=None, cancel_event: Optional[threading.Event]=None, subtitle_durations: Optional[dict[str, float]]=None, movie_playlists: frozenset[str]=frozenset(), episode_plans: dict[str, EpisodePlan] | None=None) -> dict[int, dict[str, int | str]]:
        raise NotImplementedError

    def get_default_main_mpls(self, bluray_folder: str, checked: bool, movie_mode: bool=False, *, chapters: dict[str, Chapter] | None=None, check_canceled: Callable[[], None] | None=None, navigation: Navigation | None=None) -> list[str]:
        raise NotImplementedError

    @staticmethod
    def m2ts_file_basenames_from_mpls_playlist(mpls_path: str) -> list[str]:
        raise NotImplementedError

    @staticmethod
    def m2ts_file_detail_for_mpls_timeline_window(mpls_path: str, w0: float, w1: float, *, chapter: Chapter | None=None, stream_timings: Mapping[str, M2TSTiming | None] | None=None) -> str:
        raise NotImplementedError

    @staticmethod
    def m2ts_file_detail_for_standalone_m2ts_paths(m2ts_paths: list[str]) -> str:
        raise NotImplementedError

    @staticmethod
    def m2ts_file_detail_from_mpls_playlist(mpls_path: str, *, chapter: Chapter | None=None, check_canceled: Callable[[], None] | None=None, stream_timings: dict[str, M2TSTiming | None] | None=None) -> str:
        raise NotImplementedError

    @staticmethod
    def m2ts_file_detail_whole_stream_file(m2ts_path: str) -> str:
        raise NotImplementedError

    def merge_subtitles(self, selected_mpls: list[tuple[str, str]], movie_tasks: Optional[list[tuple[str, str, str]]]=None, series_configuration: Optional[list[tuple[str, str, int, str]]]=None, subtitle_suffix: str='', cancel_event: Optional[threading.Event]=None) -> list[str]:
        raise NotImplementedError

    @staticmethod
    def mkvinfo_dolby_vision_track_id(mkv_path: str) -> Optional[int]:
        raise NotImplementedError

    @staticmethod
    def playlist_candidates(bluray_folder: str, checked: bool, navigation: Navigation, chapters: dict[str, Chapter] | None, check_canceled: Callable[[], None] | None):
        raise NotImplementedError

    @staticmethod
    def resolve_disc_output_title(bdmv_root: str, selected_mpls_no_ext: str) -> str:
        raise NotImplementedError

    def t(self, text: str) -> str:
        raise NotImplementedError

    # END GENERATED MIXIN CONTRACTS
