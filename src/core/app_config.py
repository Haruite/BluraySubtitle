"""Persistent application preferences stored beside the program."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from base64 import b64decode
from binascii import Error as BinasciiError
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable

from src.core.ass_style import SrtStyle
from src.core.disc_translation import DiscTranslation
from src.core.filenames import FilenamePreferences, migrate_filename_templates
from src.core.media_naming import MediaNaming
from src.core.encode_presets import (
    ENCODE_PRESET_NAMES,
    UserEncodePreset,
    UserGpuEncodePreset,
    encode_preset_parameters,
    encode_presets_for_encoder,
)
from src.core.disc_options import DiscSelection, PlayerPreferences, selection_keys
from src.core.i18n import catalogs, translate_text
from src.core.tool_paths import MKVTOOLNIX_TOOLS, default_tool_paths, initial_tool_paths, migrate_tool_paths
from src.core.video_format import CHROMA_FORMATS


APP_CONFIG_FILENAME = "config.json"
DEFAULT_CONFIG_FILENAME = "config.default.json"
CONFIG_SCHEMA_VERSION = 1
MAX_BACKGROUND_BLUR = 40
MAX_LOG_LINE_LIMIT = 100_000
GETNATIVE_HEIGHT_RANGE = (0, 32768)
MIN_OCR_CONFIDENCE = 50
TABLE_HEIGHT_RANGE = (96, 4096)
PLAYLIST_ROWS_RANGE = (1, 100)
UI_SCALE_PERCENTAGES = (0, 62.5, 75, 87.5, 100, 125, 150, 175, 200)
FUNCTION_PAGES = (
    ("bluray_remux", 3, "Blu-ray Remux"),
    ("bluray_encode", 4, "Blu-ray Encode"),
    ("bluray_diy", 5, "Blu-ray DIY"),
    ("merge_subtitles", 1, "Merge Subtitles"),
    ("add_chapters", 2, "Add Chapters To MKV"),
)
FUNCTION_PAGE_IDS = {key: function_id for key, function_id, _ in FUNCTION_PAGES}


@dataclass(frozen=True)
class WindowPreferences:
    geometry: str = ""
    log_geometry: str = ""


@dataclass(frozen=True)
class FontPreferences:
    interface: str = ""
    table: str = ""
    log: str = ""
    editor: str = ""


@dataclass(frozen=True)
class TablePreferences:
    sources_height: int = 480
    main_height: int = 360
    sp_height: int = 360
    playlist_rows: int = 10


@dataclass(frozen=True)
class UiPreferences:
    language: str = "en"
    theme: str = "light"
    font_size: int = 13 if sys.platform == "darwin" else 10
    opacity: int = 100
    save_log_to_file: bool = False
    log_line_limit: int = 4000
    log_theme: str = "follow"
    close_to_tray: bool = True
    check_updates_on_startup: bool = True
    main_background_path: str = ""
    main_background_opacity: int = 20
    main_background_blur: int = 0
    log_background_path: str = ""
    log_background_opacity: int = 20
    log_background_blur: int = 0
    fonts: FontPreferences = FontPreferences()
    tables: TablePreferences = TablePreferences()
    scale_percent: int | float = 0
    suppress_mpv_output: bool = True
    mpls_player: str = "mpv"
    video_player: str = "mpv"
    unchecked_subtitle_suffixes: str = ""


@dataclass(frozen=True)
class StartupPreferences:
    function_page: str = "bluray_remux"
    episode_mode: str = "auto"


@dataclass(frozen=True)
class PathPreferences:
    remux_output: str = ""
    encode_output: str = ""


@dataclass(frozen=True)
class DiyPreferences:
    compatible: bool = True
    output: str = ""
    text_font: str = ""
    font_directory: str = ""
    text_srt: bool = True
    animation_step: int = 1
    srt_style: SrtStyle = SrtStyle()


@dataclass(frozen=True)
class AudioPreferences:
    flac_compression_level: int = 8
    ffmpeg_flac_compression_level: int = 8
    aac_encoder: str = "fdkaac"
    aac_bitrate_kbps: int = 0
    opus_bitrate_kbps: int = 0
    duration_loss_fallback_threshold_seconds: float = 1.0
    remove_silent_tracks: bool = True
    remove_duplicate_tracks: bool = True


@dataclass(frozen=True)
class RemuxPreferences:
    convert_lossless_audio_to_flac: bool = True
    convert_immersive_audio_to_flac: bool = False
    allow_partial_missing_non_video_tracks: bool = False
    save_audio_gaps: bool = False
    save_disc_error_log: bool = False
    keep_sp_by_default: bool = True
    compress_pgs: bool = False
    ocr_confidence_threshold: float = 90.0
    disc_title_language: str = "auto"
    disc_title_source: str = "auto"
    disc_cover_source: str = "auto"
    trim_opening_logos: bool = False
    filter_blank_end_chapters: bool = True
    bonus_episodes_as_sp: bool = True
    video_container: str = "mkv"


@dataclass(frozen=True)
class GpuEncodePreferences:
    device: str
    enabled: bool = False
    codec: str = "hevc"
    bit_depth: str = "10"
    preset: str = "Balanced"
    parameters: str | None = None
    custom_presets: tuple[UserGpuEncodePreset, ...] = ()
    chroma_format: str = "yuv420"


@dataclass(frozen=True)
class EncodePreferences:
    encoder: str = "x265"
    bit_depth: str = "10"
    preset: str = "Balanced"
    custom_presets: tuple[UserEncodePreset, ...] = ()
    cpu_enabled: bool = True
    cpu_parameters: str | None = None
    gpu_enabled: bool = False
    gpu_devices: tuple[GpuEncodePreferences, ...] = ()
    lossless_audio_codec: str = "flac"
    subtitle_mode: str = "external"
    use_getnative: bool = True
    getnative_max_height: int = 1080
    auto_crop_black_borders: bool = False
    output_comparison_images: bool = True
    hdr_to_sdr: bool = False
    check_corrupted_frames: bool = False
    frame_check_luma_psnr_threshold_db: float = 30.0
    frame_check_chroma_psnr_threshold_db: float = 30.0
    vpy_denoise_strength: float = 0.6
    vpy_dehalo_strength: float = 0.0
    vpy_dering_strength: float = 0.0
    vpy_deband_strength: float = 0.5
    vpy_antialiasing_strength: float = 0.5
    chroma_format: str = "yuv420"
    default_vpy_template_id: str = "builtin"
    check_vs_scripts: bool = True
    check_qaac: bool = True


@dataclass(frozen=True)
class AppConfig:
    schema_version: int = CONFIG_SCHEMA_VERSION
    window: WindowPreferences = WindowPreferences()
    ui: UiPreferences = UiPreferences()
    startup: StartupPreferences = StartupPreferences()
    filenames: FilenamePreferences = FilenamePreferences()
    paths: PathPreferences = PathPreferences()
    tools: dict[str, str] = field(default_factory=default_tool_paths)
    audio: AudioPreferences = AudioPreferences()
    remux: RemuxPreferences = RemuxPreferences()
    disc_selection: DiscSelection = DiscSelection()
    encode: EncodePreferences = EncodePreferences()
    diy: DiyPreferences = DiyPreferences()
    player: PlayerPreferences = PlayerPreferences()


def default_app_config() -> AppConfig:
    return AppConfig()


def application_directory() -> Path:
    if bool(getattr(sys, "frozen", False)):
        return Path(sys.executable).resolve().parent
    if runtime := getattr(sys, "_bluray_freebsd_runtime", None):
        return Path(runtime).parent
    return Path(__file__).resolve().parents[2]


def application_support_directory() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS).resolve()
    if runtime := getattr(sys, "_bluray_freebsd_runtime", None):
        return Path(runtime) / "app"
    return application_directory()


def macos_application_bundle() -> Path | None:
    """Finder bundle of the running packaged edition, including renamed installations."""
    bundle = getattr(sys, "_bluray_macos_app", None)
    return Path(bundle) if sys.platform == "darwin" and bundle else None


def application_location_id(directory: Path | None = None) -> str:
    return sha256(os.fsencode(os.path.normcase(str(directory or application_directory())))).hexdigest()[:24]


def app_config_path() -> Path:
    configured_directory = os.environ.get("BLURAY_SUBTITLE_CONFIG_DIR")
    if configured_directory:
        return Path(configured_directory).expanduser().resolve() / APP_CONFIG_FILENAME
    return application_directory() / APP_CONFIG_FILENAME


def default_config_path() -> Path:
    return application_support_directory() / DEFAULT_CONFIG_FILENAME


def _object_section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ValueError(f"Configuration section must be an object: {name}")
    return value


def _string_value(section: dict[str, Any], name: str, default: str) -> str:
    value = section.get(name, default)
    if not isinstance(value, str):
        raise ValueError(f"Configuration value must be a string: {name}")
    return value


def _integer_value(
        section: dict[str, Any],
        name: str,
        default: int,
        minimum: int,
        maximum: int,
) -> int:
    value = section.get(name, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(
            f"Configuration value must be an integer from {minimum} to {maximum}: {name}"
        )
    return value


def _ui_scale_percent(ui: dict[str, Any]) -> int | float:
    value = ui.get("scale_percent", UiPreferences.scale_percent)
    if type(value) not in (int, float) or value not in UI_SCALE_PERCENTAGES:
        raise ValueError(f"Unsupported UI scale: {value!r}")
    return value


def _number_value(
        section: dict[str, Any],
        name: str,
        default: float,
        minimum: float,
        maximum: float,
) -> float:
    value = section.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"Configuration value must be a number from {minimum} to {maximum}: {name}"
        )
    result = float(value)
    if not minimum <= result <= maximum:
        raise ValueError(
            f"Configuration value must be a number from {minimum} to {maximum}: {name}"
        )
    return result


def _boolean_value(section: dict[str, Any], name: str, default: bool) -> bool:
    value = section.get(name, default)
    if type(value) is not bool:
        raise ValueError(f"Configuration value must be a boolean: {name}")
    return value


def _available_encode_preset_name(base_name: str, used_names: set[str]) -> str:
    name = base_name
    suffix = 2
    while name.casefold() in used_names:
        name = f"{base_name} {suffix}"
        suffix += 1
    return name


def _custom_encode_presets(
        section: dict[str, Any],
        default_encoder: str,
        default_preset: str,
) -> tuple[str, tuple[UserEncodePreset, ...]]:
    value = section.get("custom_presets", [])
    if not isinstance(value, list):
        raise ValueError("Configuration value must be a list: custom_presets")
    presets: list[UserEncodePreset] = []
    names_by_encoder: dict[str, set[str]] = {
        "x264": set(),
        "x265": set(),
        "svtav1": set(),
    }
    built_in_names = {name.casefold() for name in ENCODE_PRESET_NAMES}
    newly_reserved_names = {"very fast", "very high quality"}
    previously_reserved_names = built_in_names - newly_reserved_names
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise ValueError(
                f"Custom encode preset {index} must be an object"
            )
        encoder = _string_value(item, "encoder", "").strip().lower()
        if encoder not in names_by_encoder:
            raise ValueError(
                f"Unsupported custom encode preset encoder: {encoder}"
            )
        name = _string_value(item, "name", "").strip()
        if not name:
            raise ValueError("Custom encode preset name must not be empty")
        normalized_name = name.casefold()
        if normalized_name in previously_reserved_names:
            raise ValueError(
                f"Custom encode preset name conflicts with a built-in preset: {name}"
            )
        if normalized_name in names_by_encoder[encoder]:
            raise ValueError(
                f"Duplicate custom encode preset for {encoder}: {name}"
            )
        names_by_encoder[encoder].add(normalized_name)
        presets.append(UserEncodePreset(
            encoder=encoder,
            name=name,
            parameters=_string_value(item, "parameters", "").strip(),
        ))

    # Older configurations could use the new built-in names for custom presets.
    for index, preset in enumerate(presets):
        if preset.name.casefold() not in newly_reserved_names:
            continue
        used_names = names_by_encoder[preset.encoder]
        name = _available_encode_preset_name(f"{preset.name} Custom", used_names | built_in_names)
        used_names.add(name.casefold())
        presets[index] = replace(preset, name=name)
        if preset.encoder == default_encoder and preset.name == default_preset:
            default_preset = name
    return default_preset, tuple(presets)


def _migrate_legacy_encode_parameters(
        section: dict[str, Any],
        encoder: str,
        preset: str,
        custom_presets: tuple[UserEncodePreset, ...],
) -> tuple[str, tuple[UserEncodePreset, ...]]:
    if "preset_parameters" not in section:
        return preset, custom_presets
    legacy_parameters = _string_value(
        section,
        "preset_parameters",
        "",
    ).strip()
    if preset in ENCODE_PRESET_NAMES:
        if legacy_parameters == encode_preset_parameters(encoder, preset):
            return preset, custom_presets
        base_name = f"{preset} Custom"
    elif preset == "Custom":
        base_name = "Custom"
    else:
        return preset, custom_presets
    used_names = {
        item.name.casefold()
        for item in custom_presets
        if item.encoder == encoder
    } | {name.casefold() for name in ENCODE_PRESET_NAMES}
    migrated_name = _available_encode_preset_name(base_name, used_names)
    return migrated_name, custom_presets + (UserEncodePreset(
        encoder=encoder,
        name=migrated_name,
        parameters=legacy_parameters,
    ),)


def _optional_encode_parameters(section: dict[str, Any], name: str) -> str | None:
    return None if section.get(name) is None else _string_value(section, name, "")


def _custom_gpu_encode_presets(entry: dict[str, Any]) -> tuple[UserGpuEncodePreset, ...]:
    items = entry.get("custom_presets", [])
    if not isinstance(items, list):
        raise ValueError("Configuration value must be a list: custom_presets")
    presets = []
    names = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("GPU encode presets must contain objects")
        encoder = _string_value(item, "encoder", "").strip().lower()
        bit_depth = _string_value(item, "bit_depth", "").strip()
        name = _string_value(item, "name", "").strip()
        if not encoder or not bit_depth or not name:
            raise ValueError("GPU encode presets require a codec, bit depth, and name")
        key = (encoder, bit_depth, name.casefold())
        if key in names:
            raise ValueError(f"Duplicate custom encode preset for {encoder}: {name}")
        names.add(key)
        presets.append(UserGpuEncodePreset(
            encoder=encoder,
            bit_depth=bit_depth,
            name=name,
            parameters=_string_value(item, "parameters", "").strip(),
        ))
    return tuple(presets)


def _encode_chroma_format(entry: dict[str, Any]) -> str:
    chroma_format = _string_value(entry, "chroma_format", "yuv420")
    if chroma_format not in CHROMA_FORMATS:
        raise ValueError(f"Unsupported chroma sampling: {chroma_format}")
    return chroma_format


def _gpu_encode_preferences(encode: dict[str, Any]) -> tuple[GpuEncodePreferences, ...]:
    entries = encode.get("gpu_devices", ())
    if not isinstance(entries, (list, tuple)):
        raise ValueError("GPU encode settings must be an array")
    devices = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("GPU encode settings must contain objects")
        key = _string_value(entry, "device", "")
        if not key or key in devices:
            raise ValueError("GPU encode settings require unique device identifiers")
        devices[key] = GpuEncodePreferences(
            key,
            _boolean_value(entry, "enabled", False),
            _string_value(entry, "codec", "hevc"),
            _string_value(entry, "bit_depth", "10"),
            _string_value(entry, "preset", "Balanced"),
            _optional_encode_parameters(entry, "parameters"),
            _custom_gpu_encode_presets(entry),
            _encode_chroma_format(entry),
        )
    return tuple(devices.values())


def app_config_from_mapping(raw: dict[str, Any]) -> AppConfig:
    if not isinstance(raw, dict):
        raise ValueError("Configuration root must be a JSON object")
    schema_version = raw.get("schema_version", CONFIG_SCHEMA_VERSION)
    if type(schema_version) is not int or schema_version != CONFIG_SCHEMA_VERSION:
        raise ValueError(f"Unsupported configuration schema version: {schema_version}")

    window = _object_section(raw, "window")
    ui = _object_section(raw, "ui")
    fonts = _object_section(ui, "fonts")
    tables = _object_section(ui, "tables")
    startup = _object_section(raw, "startup")
    filename_settings = _object_section(raw, "filenames")
    templates = {key: _string_value(filename_settings, key, default)
                 for key, default in vars(FilenamePreferences()).items() if isinstance(default, str)}
    migrate_filename_templates(templates, filename_settings)
    naming_text = _object_section(filename_settings, "labels")
    media = _object_section(filename_settings, "media")
    aliases = _object_section(media, "aliases")
    media_names = MediaNaming(
        aliases={key: _string_value(aliases, key, "") for key in aliases},
        **{key: _string_value(media, key, default) for key, default in vars(MediaNaming()).items()
           if key != "aliases"},
    )
    translation = _object_section(filename_settings, "translation")
    disc_translation = DiscTranslation(**{
        key: (_boolean_value if isinstance(default, bool) else _string_value)(translation, key, default)
        for key, default in vars(DiscTranslation()).items()
    })
    filenames = FilenamePreferences(**templates, media=media_names, translation=disc_translation,
                                    labels={key: _string_value(naming_text, key, "") for key in naming_text})
    filenames.validate()
    paths = _object_section(raw, "paths")
    tools = migrate_tool_paths(_object_section(raw, "tools"))
    audio = _object_section(raw, "audio")
    aac_encoder = _string_value(audio, "aac_encoder", AudioPreferences.aac_encoder)
    if aac_encoder not in ("fdkaac", "qaac", "ffmpeg"):
        raise ValueError(translate_text("Unknown AAC encoder: {encoder}").format(encoder=aac_encoder))
    diy = _object_section(raw, "diy")
    style = _object_section(diy, "srt_style")
    disc = _object_section(raw, "disc_selection")
    choices = {}
    for key, default in vars(DiscSelection()).items():
        if key not in disc:
            continue
        if isinstance(default, tuple):
            choices[key] = selection_keys(key, disc[key])
        elif isinstance(default, bool):
            choices[key] = _boolean_value(disc, key, default)
        else:
            choices[key] = _number_value(disc, key, default, 0, 86400)
    remux = _object_section(raw, "remux")
    video_container = _string_value(remux, "video_container", "mkv")
    if video_container not in ("mkv", "mp4", "editions"):
        raise ValueError(translate_text("Unsupported video container · {value}").format(value=video_container))
    title_language = _string_value(remux, "disc_title_language", "auto")
    if title_language not in ("auto", "jpn", "eng", "zho"):
        raise ValueError(translate_text("Unsupported disc title language · {value}").format(value=title_language))
    title_source = _string_value(remux, "disc_title_source", "auto")
    if title_source not in ("auto", "folder"):
        raise ValueError(translate_text("Unsupported disc title source · {value}").format(value=title_source))
    cover_source = _string_value(remux, "disc_cover_source", "auto")
    if cover_source not in ("auto", "external", "disc", "none"):
        raise ValueError(translate_text("Unsupported disc cover source · {value}").format(value=cover_source))
    encode = _object_section(raw, "encode")

    language = _string_value(ui, "language", "en")
    if language not in catalogs().languages:
        # A user-installed language may be absent after a move or update.
        language = "en"
    theme = _string_value(ui, "theme", "light")
    if theme not in ("light", "dark", "colorful"):
        raise ValueError(f"Unsupported UI theme: {theme}")
    mpls_player = _string_value(ui, "mpls_player", UiPreferences.mpls_player)
    video_player = _string_value(ui, "video_player", UiPreferences.video_player)
    for player in (mpls_player, video_player):
        if player not in ("mpv", "system"):
            raise ValueError(translate_text("Unsupported player · {value}").format(value=player))
    log_theme = _string_value(ui, "log_theme", UiPreferences.log_theme)
    if log_theme not in ("follow", "light", "dark", "colorful"):
        raise ValueError(f"Unsupported log window theme {log_theme!r}")
    function_page = _string_value(startup, "function_page", StartupPreferences.function_page)
    if function_page not in FUNCTION_PAGE_IDS:
        raise ValueError(f"Unsupported startup function page: {function_page}")
    episode_mode = _string_value(startup, "episode_mode", StartupPreferences.episode_mode)
    if episode_mode not in ("auto", "series", "movie"):
        raise ValueError(f"Unsupported startup episode mode: {episode_mode}")
    encoder = _string_value(encode, "encoder", "x265")
    if encoder not in ("x264", "x265", "svtav1"):
        raise ValueError(f"Unsupported default encoder: {encoder}")
    bit_depth = _string_value(encode, "bit_depth", "10")
    if bit_depth not in ("8", "10", "12") or (
            encoder == "x264" and bit_depth == "12"
    ):
        raise ValueError(
            f"Unsupported default bit depth for {encoder}: {bit_depth}"
        )
    preset = _string_value(encode, "preset", "Balanced").strip()
    preset, custom_presets = _custom_encode_presets(encode, encoder, preset)
    preset, custom_presets = _migrate_legacy_encode_parameters(
        encode,
        encoder,
        preset,
        custom_presets,
    )
    if preset not in encode_presets_for_encoder(encoder, custom_presets):
        raise ValueError(f"Unsupported default encode preset: {preset}")
    lossless_audio_codec = _string_value(
        encode,
        "lossless_audio_codec",
        "flac",
    )
    if lossless_audio_codec not in ("flac", "aac", "opus"):
        raise ValueError(
            f"Unsupported default lossless audio target: {lossless_audio_codec}"
        )
    subtitle_mode = _string_value(encode, "subtitle_mode", "external")
    if subtitle_mode not in ("external", "softsub", "hardsub"):
        raise ValueError(f"Unsupported default subtitle packaging: {subtitle_mode}")

    window_geometries = {
        name: _string_value(window, name, "") for name in ("geometry", "log_geometry")
    }
    for geometry in window_geometries.values():
        try:
            b64decode(geometry, validate=True)
        except (BinasciiError, ValueError) as error:
            raise ValueError("Stored window geometry is not valid Base64") from error

    return AppConfig(
        schema_version=schema_version,
        window=WindowPreferences(**window_geometries),
        ui=UiPreferences(
            language=language,
            theme=theme,
            font_size=_integer_value(ui, "font_size", UiPreferences.font_size, 6, 14),
            scale_percent=_ui_scale_percent(ui),
            opacity=_integer_value(ui, "opacity", UiPreferences.opacity, 60, 100),
            save_log_to_file=_boolean_value(ui, "save_log_to_file", UiPreferences.save_log_to_file),
            suppress_mpv_output=_boolean_value(ui, "suppress_mpv_output", UiPreferences.suppress_mpv_output),
            mpls_player=mpls_player,
            video_player=video_player,
            unchecked_subtitle_suffixes=_string_value(ui, "unchecked_subtitle_suffixes", ""),
            log_line_limit=_integer_value(ui, "log_line_limit", UiPreferences.log_line_limit, 1, MAX_LOG_LINE_LIMIT),
            log_theme=log_theme,
            close_to_tray=_boolean_value(ui, "close_to_tray", UiPreferences.close_to_tray),
            check_updates_on_startup=_boolean_value(ui, "check_updates_on_startup", UiPreferences.check_updates_on_startup),
            main_background_path=_string_value(ui, "main_background_path", UiPreferences.main_background_path),
            main_background_opacity=_integer_value(
                ui, "main_background_opacity", UiPreferences.main_background_opacity, 0, 100,
            ),
            main_background_blur=_integer_value(
                ui, "main_background_blur", UiPreferences.main_background_blur, 0, MAX_BACKGROUND_BLUR,
            ),
            log_background_path=_string_value(ui, "log_background_path", UiPreferences.log_background_path),
            log_background_opacity=_integer_value(
                ui, "log_background_opacity", UiPreferences.log_background_opacity, 0, 100,
            ),
            log_background_blur=_integer_value(
                ui, "log_background_blur", UiPreferences.log_background_blur, 0, MAX_BACKGROUND_BLUR,
            ),
            tables=TablePreferences(
                sources_height=_integer_value(tables, "sources_height", TablePreferences.sources_height, *TABLE_HEIGHT_RANGE),
                main_height=_integer_value(tables, "main_height", TablePreferences.main_height, *TABLE_HEIGHT_RANGE),
                sp_height=_integer_value(tables, "sp_height", TablePreferences.sp_height, *TABLE_HEIGHT_RANGE),
                playlist_rows=_integer_value(tables, "playlist_rows", TablePreferences.playlist_rows, *PLAYLIST_ROWS_RANGE),
            ),
            fonts=FontPreferences(
                interface=_string_value(fonts, "interface", ""),
                table=_string_value(fonts, "table", ""),
                log=_string_value(fonts, "log", ""),
                editor=_string_value(fonts, "editor", ""),
            ),
        ),
        filenames=filenames,
        startup=StartupPreferences(
            function_page=function_page,
            episode_mode=episode_mode,
        ),
        diy=DiyPreferences(
            compatible=_boolean_value(diy, "compatible", True),
            output=_string_value(diy, "output", ""),
            text_font=_string_value(diy, "text_font", ""),
            font_directory=_string_value(diy, "font_directory", ""),
            text_srt=_boolean_value(diy, "text_srt", True),
            animation_step=_integer_value(diy, "animation_step", 1, 1, 12),
            srt_style=SrtStyle(
                font=_string_value(style, "font", SrtStyle.font).strip(),
                size=_integer_value(style, "size", SrtStyle.size, 1, 288),
                bold=_boolean_value(style, "bold", SrtStyle.bold),
                italic=_boolean_value(style, "italic", SrtStyle.italic),
                underline=_boolean_value(style, "underline", SrtStyle.underline),
                primary=_integer_value(style, "primary", SrtStyle.primary, 0, 0xFFFFFFFF),
                outline_color=_integer_value(style, "outline_color", SrtStyle.outline_color, 0, 0xFFFFFFFF),
                shadow_color=_integer_value(style, "shadow_color", SrtStyle.shadow_color, 0, 0xFFFFFFFF),
                opaque=_boolean_value(style, "opaque", SrtStyle.opaque),
                outline=_number_value(style, "outline", SrtStyle.outline, 0, 50),
                shadow=_number_value(style, "shadow", SrtStyle.shadow, 0, 50),
                alignment=_integer_value(style, "alignment", SrtStyle.alignment, 1, 9),
                margin_left=_integer_value(style, "margin_left", SrtStyle.margin_left, 0, 383),
                margin_right=_integer_value(style, "margin_right", SrtStyle.margin_right, 0, 383),
                margin_vertical=_integer_value(style, "margin_vertical", SrtStyle.margin_vertical, 0, 287),
            ),
        ),
        paths=PathPreferences(
            remux_output=_string_value(paths, "remux_output", ""),
            encode_output=_string_value(paths, "encode_output", ""),
        ),
        tools={name: _string_value(tools, name, value) for name, value in default_tool_paths().items()},
        audio=AudioPreferences(
            remove_silent_tracks=_boolean_value(audio, "remove_silent_tracks", True),
            remove_duplicate_tracks=_boolean_value(audio, "remove_duplicate_tracks", True),
            flac_compression_level=_integer_value(
                audio,
                "flac_compression_level",
                8,
                0,
                8,
            ),
            ffmpeg_flac_compression_level=_integer_value(
                audio,
                "ffmpeg_flac_compression_level",
                8,
                0,
                12,
            ),
            aac_encoder=aac_encoder,
            aac_bitrate_kbps=_integer_value(
                audio,
                "aac_bitrate_kbps" if "aac_bitrate_kbps" in audio else "fdkaac_bitrate_kbps",
                0,
                0,
                1024,
            ),
            opus_bitrate_kbps=_integer_value(
                audio,
                "opus_bitrate_kbps",
                0,
                0,
                1024,
            ),
            duration_loss_fallback_threshold_seconds=_number_value(
                audio,
                "duration_loss_fallback_threshold_seconds",
                1.0,
                0.1,
                60.0,
            ),
        ),
        disc_selection=DiscSelection(**choices),
        player=PlayerPreferences.from_config(raw.get("player")),
        remux=RemuxPreferences(
            video_container=video_container,
            convert_lossless_audio_to_flac=_boolean_value(
                remux,
                "convert_lossless_audio_to_flac",
                True,
            ),
            convert_immersive_audio_to_flac=_boolean_value(
                remux,
                "convert_immersive_audio_to_flac",
                False,
            ),
            allow_partial_missing_non_video_tracks=_boolean_value(
                remux,
                "allow_partial_missing_non_video_tracks",
                False,
            ),
            save_audio_gaps=_boolean_value(remux, "save_audio_gaps", False),
            save_disc_error_log=_boolean_value(remux, "save_disc_error_log", False),
            compress_pgs=_boolean_value(remux, "compress_pgs", RemuxPreferences.compress_pgs),
            keep_sp_by_default=_boolean_value(remux, "keep_sp_by_default", RemuxPreferences.keep_sp_by_default),
            disc_title_language=title_language,
            disc_title_source=title_source,
            disc_cover_source=cover_source,
            trim_opening_logos=_boolean_value(remux, "trim_opening_logos", False),
            filter_blank_end_chapters=_boolean_value(remux, "filter_blank_end_chapters", True),
            bonus_episodes_as_sp=_boolean_value(remux, "bonus_episodes_as_sp", True),
            ocr_confidence_threshold=_number_value(
                remux, "ocr_confidence_threshold", RemuxPreferences.ocr_confidence_threshold, MIN_OCR_CONFIDENCE, 100,
            ),
        ),
        encode=EncodePreferences(
            default_vpy_template_id=_string_value(encode, "default_vpy_template_id", ""),
            check_vs_scripts=_boolean_value(encode, "check_vs_scripts", EncodePreferences.check_vs_scripts),
            check_qaac=_boolean_value(encode, "check_qaac", EncodePreferences.check_qaac),
            encoder=encoder,
            bit_depth=bit_depth,
            chroma_format=_encode_chroma_format(encode),
            preset=preset,
            custom_presets=custom_presets,
            cpu_enabled=_boolean_value(encode, "cpu_enabled", True),
            cpu_parameters=_optional_encode_parameters(encode, "cpu_parameters"),
            gpu_enabled=_boolean_value(encode, "gpu_enabled", False),
            gpu_devices=_gpu_encode_preferences(encode),
            lossless_audio_codec=lossless_audio_codec,
            subtitle_mode=subtitle_mode,
            use_getnative=_boolean_value(
                encode,
                "use_getnative",
                True,
            ),
            getnative_max_height=_integer_value(
                encode, "getnative_max_height", EncodePreferences.getnative_max_height, *GETNATIVE_HEIGHT_RANGE,
            ),
            auto_crop_black_borders=_boolean_value(
                encode,
                "auto_crop_black_borders",
                False,
            ),
            output_comparison_images=_boolean_value(
                encode,
                "output_comparison_images",
                True,
            ),
            hdr_to_sdr=_boolean_value(encode, "hdr_to_sdr", False),
            check_corrupted_frames=_boolean_value(
                encode,
                "check_corrupted_frames",
                False,
            ),
            frame_check_luma_psnr_threshold_db=_number_value(
                encode,
                "frame_check_luma_psnr_threshold_db",
                30.0,
                0.0,
                100.0,
            ),
            frame_check_chroma_psnr_threshold_db=_number_value(
                encode,
                "frame_check_chroma_psnr_threshold_db",
                30.0,
                0.0,
                100.0,
            ),
            vpy_denoise_strength=_number_value(
                encode,
                "vpy_denoise_strength",
                0.6,
                0.0,
                3.0,
            ),
            vpy_dehalo_strength=_number_value(
                encode,
                "vpy_dehalo_strength",
                0.0,
                0.0,
                1.0,
            ),
            vpy_dering_strength=_number_value(
                encode,
                "vpy_dering_strength",
                0.0,
                0.0,
                1.0,
            ),
            vpy_deband_strength=_number_value(
                encode,
                "vpy_deband_strength",
                0.5,
                0.0,
                1.0,
            ),
            vpy_antialiasing_strength=_number_value(
                encode,
                "vpy_antialiasing_strength",
                0.5,
                0.0,
                1.0,
            ),
        ),
    )


def _read_config_mapping(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid JSON in {path}: {error}") from error
    if not isinstance(raw, dict):
        raise ValueError("Configuration root must be a JSON object")
    return raw


def read_ui_scale_percent(path: Path | None = None) -> int | float:
    """Read the startup scale before Qt initialization and config migration."""
    target = Path(path) if path is not None else app_config_path()
    if not target.is_file():
        target = default_config_path()
    return _ui_scale_percent(_object_section(_read_config_mapping(target), "ui"))


def save_app_config(config: AppConfig, path: Path | None = None, *, preserve_tools: bool = False) -> None:
    target = Path(path) if path is not None else app_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    values = asdict(config)
    if preserve_tools and target.is_file():
        current = _read_config_mapping(target)
        if "tools" in current:
            values["tools"] = current["tools"]
        else:
            values.pop("tools")
    text = json.dumps(values, ensure_ascii=False, indent=2).replace(
        "\n", "\r\n"
    ) + "\r\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=target.parent,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
    except Exception:
        try:
            os.remove(temporary_name)
        except OSError:
            pass
        raise


def load_app_config(
        path: Path | None = None,
        template_path: Path | None = None,
        *,
        settings_path: Path | None = None,
        initial_tools: dict[str, str] | None = None,
        on_tools_initialized: Callable[[AppConfig], None] | None = None,
        require_tools: bool = False,
) -> AppConfig:
    target = Path(path) if path is not None else app_config_path()
    existing = target.is_file()
    if existing or require_tools:
        raw = _read_config_mapping(target)
    else:
        template = Path(template_path) if template_path is not None else default_config_path()
        if not template.is_file():
            raise FileNotFoundError(f"Default configuration does not exist: {template}")
        raw = _read_config_mapping(template)
    initialize_tools = "tools" not in raw
    if initialize_tools:
        if require_tools:
            raise ValueError(f"Configuration is missing the tools section: {target}")
        raw["tools"] = initial_tool_paths(target.parent, settings_path) if initial_tools is None else initial_tools
    config = app_config_from_mapping(raw)
    if not existing or initialize_tools or MKVTOOLNIX_TOOLS.keys() & raw["tools"].keys():
        save_app_config(config, target)
    if initialize_tools and on_tools_initialized is not None:
        on_tools_initialized(config)
    return config


__all__ = [
    "APP_CONFIG_FILENAME",
    "CONFIG_SCHEMA_VERSION",
    "DEFAULT_CONFIG_FILENAME",
    "FUNCTION_PAGES",
    "FUNCTION_PAGE_IDS",
    "UI_SCALE_PERCENTAGES",
    "AppConfig",
    "AudioPreferences",
    "EncodePreferences",
    "GpuEncodePreferences",
    "FontPreferences",
    "PathPreferences",
    "RemuxPreferences",
    "StartupPreferences",
    "TablePreferences",
    "UiPreferences",
    "UserEncodePreset",
    "WindowPreferences",
    "app_config_from_mapping",
    "app_config_path",
    "application_directory",
    "application_location_id",
    "application_support_directory",
    "default_app_config",
    "default_config_path",
    "load_app_config",
    "read_ui_scale_percent",
    "save_app_config",
]
