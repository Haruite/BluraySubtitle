"""Select mpv's context-menu language for application-launched playback."""

from __future__ import annotations

import shutil
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from src.core.app_config import application_support_directory
from src.core.atomic_text import write_text_atomic
from src.core.mpv_plugins import PRESETS, available_presets


LAZY_PROFILES = "mpv-lazy/profiles.conf"
PLAYBACK_INCLUDES = (f"include=~~home/{LAZY_PROFILES}", "include=~~home/bluray-defaults.conf")
FILTER_MENU = "VapourSynth Presets"
FILTER_OFF = "Turn Off VapourSynth Preset"
FILTER_STATE = 'p["user-data/bluray-vs/active"]'
MULTIPLIER_MENU = "Interpolation Multiplier"
MULTIPLIER_CUSTOM = "Custom Multiplier…"
MULTIPLIER_STATE = 'p["user-data/bluray-vs/multiplier"]'
MULTIPLIERS = (
    ("1.5×", "3/2"), ("2×", "2"), ("2.5×", "5/2"), ("3×", "3"),
    ("4×", "4"), ("5×", "5"), ("10×", "10"),
)


def default_mpv_config() -> str:
    # Windows otherwise uses a system popup that ignores context_menu.conf.
    options = ("load-context-menu=yes", *PLAYBACK_INCLUDES) if sys.platform == "win32" else PLAYBACK_INCLUDES
    return "\n".join(options) + "\n"


def menu_labels() -> dict[str, str]:
    path = application_support_directory() / "resource/mpv/menu.zh.tsv"
    return dict(line.split("\t", 1) for line in path.read_text(encoding="utf-8").splitlines())


def translate_mpv_menu(original: str, language: str) -> str:
    labels = menu_labels()
    translations = labels if language == "zh" else {value: key for key, value in labels.items()}
    reload = "Reloading current file..."
    old, new = (reload, labels[reload]) if language == "zh" else (labels[reload], reload)
    lines = []
    for line in original.splitlines():
        item = line.lstrip()
        title, separator, commands = item.partition("\t")
        indent = line[:len(line) - len(item)]
        lines.append(indent + translations.get(title, title) + separator + commands.replace(old, new))
    return "\n".join(lines) + "\n"


def preset_menu(presets, labels):
    group = []
    if presets:
        group.append(labels.get(FILTER_MENU, FILTER_MENU))
        for name in presets:
            title = PRESETS[name][0]
            group.append(
                f"\t{labels.get(title, title)}\tscript-message-to bluray_vs toggle {name}"
                f'\tchecked={FILTER_STATE} == "{name}"'
            )
        if "mvtools" in presets or "rife" in presets:
            group.append(f"\t{labels.get(MULTIPLIER_MENU, MULTIPLIER_MENU)}")
            for title, value in MULTIPLIERS:
                group.append(
                    f"\t\t{title}\tscript-message-to bluray_vs multiplier {value}"
                    f'\tchecked={MULTIPLIER_STATE} == "{value}"'
                )
            common = " or ".join(f'{MULTIPLIER_STATE} == "{value}"' for _, value in MULTIPLIERS)
            group.append(
                f"\t\t{labels.get(MULTIPLIER_CUSTOM, MULTIPLIER_CUSTOM)}\tscript-message-to bluray_vs custom-multiplier"
                f"\tchecked={MULTIPLIER_STATE} and not ({common})"
            )
        group.append(
            f"\t{labels.get(FILTER_OFF, FILTER_OFF)}\tscript-message-to bluray_vs off"
            f'\tdisabled=not {FILTER_STATE} or {FILTER_STATE} == ""'
        )
    return group


def with_mvc_menu(text, language):
    """Add the player action once, without replacing edited menu entries."""
    if "script-message-to bluray_mvc " in text:
        return text
    labels = menu_labels() if language == "zh" else {}
    state = 'p["user-data/bluray-mvc/mode"]'
    group = [labels.get("3D Display Mode", "3D Display Mode") + '\thidden=not ' + state]
    for mode, name in (("2d", "2D"), ("sbs", "Side by Side"), ("tab", "Top and Bottom")):
        group.append(f'\t{labels.get(name, name)}\tscript-message-to bluray_mvc mode {mode}\tchecked={state} == "{mode}"')
    group.append(f'\t{labels.get("Swap Eyes", "Swap Eyes")}\tscript-message-to bluray_mvc swap'
                 f'\tchecked=p["user-data/bluray-mvc/swap"]\tdisabled={state} == "2d"')
    lines = text.splitlines()
    index = next((i for i, line in enumerate(lines) if line.endswith("\tscript-message-to bluray_defaults save")), len(lines))
    lines[index:index] = group
    return "\n".join(lines) + "\n"


def _refresh_menu(text, language, presets):
    """Update only an unchanged generated section. Preserve other menu commands."""
    labels = menu_labels() if language == "zh" else {}
    lines = text.splitlines()
    title = labels.get(FILTER_MENU, FILTER_MENU)
    if title in lines:
        start = lines.index(title)
        end = start + 1
        while end < len(lines) and lines[end].startswith("\t"):
            end += 1
        block = lines[start:end]
        previous = [key for key in PRESETS if any(f"bluray_vs toggle {key}\t" in line for line in block)]
        if block != preset_menu(previous, labels):
            return text
    else:
        if any('script-message-to bluray_vs ' in line for line in lines):
            return text
        anchor = next((n for n, line in enumerate(lines) if line.endswith("\tscript-message-to bluray_defaults save")), None)
        if anchor is None:
            return text
        start = end = anchor + 1
    lines[start:end] = preset_menu(presets, labels)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


# LF-normalized digests of the unmodified helpers shipped before multi-platform discovery.
_LEGACY_DEFAULTS = {
    "bluray-vs/rife_assets.py": "4b725ed9d2e8670c8f6de6479a210f4280093203a8e3831469f1435266f3aaa9",
    "bluray-vs/filters.py": "635b5f9deab5b80c516dea88aa6efcc4692dd43ffb8fda02b62e98f7a555ef7b",
}


def has_thumbnail_engine(config: Path) -> bool:
    scripts = config / "scripts"
    return any((scripts / name).is_file() for name in (
        "thumbfast.lua", "thumbfast/main.lua", "thumb_engine.lua", "thumb_engine/main.lua",
        "mpv_thumbnail_script_client_osc.lua", "mpv_thumbnail_script_server.lua",
    ))


def prepare_mpv_config(runtime: Path, config: Path, plugins: Path | None = None) -> None:
    """Keep editable settings outside the signed app and the replaceable Windows runtime."""
    assets = runtime / "mpv-defaults"
    presets = available_presets(plugins) if plugins else list(PRESETS)
    presets = [key for key in presets if (assets / f"bluray-vs/{key}.vpy").is_file()]
    for source in assets.rglob("*"):
        if not source.is_file():
            continue
        relative = source.relative_to(assets)
        if relative.as_posix() == "scripts/thumbfast.lua" and has_thumbnail_engine(config):
            continue
        target = config / relative
        if target.is_symlink() or not target.resolve().is_relative_to(config.resolve()):
            continue
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        if not target.is_file():
            continue
        if relative.as_posix() == "mpv.conf" and sys.platform == "win32":
            # Older Desktop installations can still supply the original two-line template.
            if target.read_bytes().splitlines() == [line.encode("utf-8") for line in PLAYBACK_INCLUDES]:
                write_text_atomic(target, default_mpv_config())
        elif relative.as_posix() in ("menu.en.conf", "menu.zh.conf"):
            try:
                old = target.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            language = target.name.split(".")[1]
            updated = with_mvc_menu(_refresh_menu(old, language, presets), language)
            if old != updated:
                write_text_atomic(target, updated)
        elif relative.as_posix() in _LEGACY_DEFAULTS:
            content = target.read_bytes().replace(b"\r\n", b"\n")
            if sha256(content).hexdigest() == _LEGACY_DEFAULTS[relative.as_posix()]:
                write_text_atomic(target, source.read_text(encoding="utf-8"))
        elif source.name == 'bluray_chapters.lua':
            # Upgrade only untouched copies of the original and PBF-aware loaders.
            previous = {
                '9adbe8cabd76644751d9ea5ef43acce8741964a21664dc220427627e78e2b005',
                'b8c90ea34dcafc9539b0439f6a5e5daa6d599a1848f45b9010fb61b624b18a8c',
                'e89ee601161eab8c86ef30448f8fd47e2c4e01f5eb39c178f08477e95958f5be',
            }
            content = target.read_bytes()
            if sha256(content).hexdigest() in previous and content != source.read_bytes():
                write_text_atomic(target, source.read_text(encoding='utf-8'))


def playback_loader(name: str, config: str, runtime: Path | None) -> Path | None:
    """Supply a shipped playback script only if the player's own configuration lacks it."""
    if config and (Path(config) / "scripts" / name).is_file():
        return None
    support = application_support_directory()
    candidates = [support / "mpv-defaults/scripts", support / "resource/mpv/scripts", support / "tools/mpv"]
    if runtime:
        candidates.append(runtime / "mpv-defaults/scripts")
    return next((directory / name for directory in candidates if (directory / name).is_file()), None)


def mpv_language_options(language: str, config: Path, *, mvc=False) -> tuple[list[str], TemporaryDirectory[str] | None]:
    language = "zh" if language == "zh" else "en"
    filename = f"menu.{language}.conf"
    generated = None
    if (config / filename).is_file():
        menu = str(config / filename)
    else:
        directory = application_support_directory() / "resource/mpv"
        fallback = directory / filename
        menu = str(fallback) if fallback.is_file() else ""
        try:
            legacy_path = config / "menu.conf"
            legacy = ""
            if not (menu and legacy_path.is_symlink() and legacy_path.resolve() == directory / "menu.en.conf"):
                legacy = legacy_path.read_text(encoding="utf-8-sig")
            if legacy.strip():
                generated = TemporaryDirectory(prefix="bluraysubtitle-mpv-")
                localized = Path(generated.name) / filename
                localized.write_text(translate_mpv_menu(legacy, language), encoding="utf-8")
                menu = str(localized)
        except (OSError, UnicodeError):
            if generated is not None:
                generated.cleanup()
                generated = None

    options = [
        "--script-opts-append=uosc-languages=" + ("zh-hans" if language == "zh" else "en"),
        f"--script-opts-append=bluray_defaults-language={language}",
        f"--script-opts-append=bluray_vs-language={language}",
    ]
    if mvc and menu:
        # Older installations may have only a local menu. Preserve all user edits.
        try:
            original = Path(menu).read_text(encoding="utf-8-sig")
            updated = with_mvc_menu(original, language)
            if updated != original:
                generated = generated or TemporaryDirectory(prefix="bluraysubtitle-mpv-")
                localized = Path(generated.name) / filename
                localized.write_text(updated, encoding="utf-8")
                menu = str(localized)
        except (OSError, UnicodeError):
            pass
    if menu:
        # The append operation takes one key/value pair, including commas in a path.
        options.append(f"--script-opts-append=select-menu_conf_path={menu}")
    return options, generated
