"""Select mpv's context-menu language for application-launched playback."""

from __future__ import annotations

from functools import cache, lru_cache
import json
import re
import shutil
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from src.core.app_config import application_support_directory
from src.core.atomic_text import write_text_atomic
from src.core.i18n import CHINESE_FILES, mpv_catalogs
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


SCRIPT_TEXT = {
    "bluray_defaults": {
        "saved": "Saved as default settings",
        "failed": "Could not save default settings. See the mpv log.",
    },
    "bluray_mvc": {
        "failed": "MVC decoding failed. Restored 2D.",
    },
    "bluray_vs": {
        "failed": "Could not switch VapourSynth preset",
        "invalid": "Enter a multiplier above 1 and at most 10, with a reduced denominator of at most 100",
        "saved": "Interpolation multiplier %s saved",
        "unsaved": "Interpolation multiplier %s applied, but could not be saved",
        "missing": "VapourSynth preset is missing",
        "enabled": "%s enabled",
        "disabled": "VapourSynth preset disabled",
        "prompt": "Interpolation multiplier, e.g. 2.5 or 5/2",
    },
}


def menu_labels() -> dict[str, str]:
    """Use only shipped text when generating or updating installed menu templates."""
    catalog = mpv_catalogs()
    chinese = catalog.originals.get("zh", catalog.originals["en"])
    return {key: chinese[row] or key for key, row in catalog.line_numbers.items()}


def player_labels(language: str) -> dict[str, str]:
    catalog = mpv_catalogs()
    texts = catalog.messages.get(language, catalog.messages["en"])
    return {key: texts[row] for key, row in catalog.line_numbers.items()}


def script_options(labels: dict[str, str], *scripts: str) -> list[str]:
    return [f"{script}-{option}={labels.get(source, source)}"
            for script in scripts for option, source in SCRIPT_TEXT[script].items()]


def translate_mpv_menu(original: str, language: str, *, labels: dict[str, str] | None = None) -> str:
    chinese = menu_labels()
    if labels is None:
        labels = chinese if language == "zh" else {}
    sources = {text: key for key, text in chinese.items() if text not in chinese}
    reload = "Reloading current file..."
    prompt = labels.get(reload, reload).replace("$", "$$")
    # Translate just the known show-text argument, never substitute into arbitrary commands.
    prompt_command = "show-text " + json.dumps(prompt, ensure_ascii=False)
    lines = []
    for line in original.splitlines():
        item = line.lstrip()
        title, separator, commands = item.partition("\t")
        indent = line[:len(line) - len(item)]
        source = sources.get(title, title)
        caption = labels.get(source, source)
        shortcut = re.search(r"&([A-Za-z0-9])", source)
        if shortcut and caption != source and not re.search(r"&[A-Za-z0-9]", caption):
            caption += f" (&{shortcut[1].upper()})"
        if source == "&Reload":
            for old in (reload, chinese.get(reload, reload)):
                suffix = f'show-text "{old}"'
                if commands.endswith(suffix):
                    commands = commands[:-len(suffix)] + prompt_command
                    break
        lines.append(indent + caption + separator + commands)
    return "\n".join(lines) + ("\n" if original.endswith("\n") else "")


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
    "scripts/bluray_defaults.lua": "c7cd8eb506b95f1ceaac9ba07a2a40b55242079fea27dad8a2858b5c48314ff4",
    "scripts/bluray_mvc.lua": "6a1374f569ba02a8a34f4d4bcd3c649f3db0b1d8f19b54144a376a481b528909",
    "scripts/bluray_vs.lua": "161b3bc81ac43931de1c58450143f9cd95dc5feb167ee3328cdb8c2054edb3f7",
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


@cache
def _locale_names() -> dict[str, str]:
    # Setup uses the menu builder without Qt. Only resolve native names when launching the GUI player.
    from PyQt6.QtCore import QLocale

    names = {}
    for locale in QLocale.matchingLocales(QLocale.Language.AnyLanguage, QLocale.Script.AnyScript,
                                         QLocale.Country.AnyCountry):
        code = locale.name().partition("_")[0].lower()
        if code == "zh":
            code = "zh-hant" if locale.script() == QLocale.Script.TraditionalHanScript else "zh-hans"
        for name in (locale.nativeLanguageName(), QLocale.languageToString(locale.language())):
            if name:
                names.setdefault(name.casefold(), code)
    return names


def locale_code(language: str) -> str:
    tag = language.casefold().replace("_", "-")
    for code, filename in CHINESE_FILES.items():
        if tag == Path(filename).stem.replace("（", " (").replace("）", ")") or tag == Path(filename).stem:
            tag = code
            break
    if tag in ("zh", "zh-cn", "zh-sg", "zh-hans", "zh-hans-cn"):
        return "zh-hans"
    if tag in ("zt", "zh-hant"):
        return "zh-hant"
    if tag in ("zh-tw", "zh-hant-tw"):
        return "zh-tw"
    if tag in ("zh-hk", "zh-hant-hk", "zh-mo"):
        return "zh-hk"
    if re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,8})*", tag):
        return tag.partition("-")[0]
    return _locale_names().get(tag.split(" (", 1)[0], "")


@lru_cache(maxsize=8)
def _uosc_locales(directory: Path) -> dict[str, dict[str, str]]:
    locales = {}
    for path in directory.glob("*.json"):
        try:
            entries = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(entries, dict):
            locales[path.stem] = {key: text for key, text in entries.items() if isinstance(text, str)}
    return locales


def player_text(language: str, row: int, native: dict[str, str], draft: str | None = None) -> str:
    """Use a native control label before falling back to the user's edited English."""
    catalog = mpv_catalogs()
    source = catalog.originals["en"][row]
    defaults = catalog.originals.get(language)
    if draft is None:
        text = catalog.messages.get(language, catalog.messages["en"])[row]
        raw = catalog.texts.get(language)
        if source in native and (raw is None or raw[row] != text):
            return native[source]
    else:
        text = draft
    if source in native and (not text.strip() or text == source or (defaults and text == defaults[row])):
        return native[source]
    return text


def uosc_locale(language: str, config: Path) -> tuple[str, dict[str, str], dict[str, str]]:
    """Return the locale tag, the active uosc dictionary and the per-playback overrides."""
    root = application_support_directory()
    for folder in (config, root / "resource/mpv", root / "mpv-defaults"):
        directory = folder / "scripts/uosc/intl"
        if directory.is_dir():
            break
    locales = _uosc_locales(directory)
    code = locale_code(language) or "en"
    name = next((key for key in locales if key.casefold() == code), None)
    if not name and locales and code != "zh-hans":
        code = "en"
    native = locales.get(name, {})
    # uosc lowercases language tags when opening files, including on case-sensitive systems.
    overlay = dict(native) if name and not (directory / (code + ".json")).is_file() else {}
    catalog = mpv_catalogs()
    for key in set().union(*locales.values()):
        row = catalog.line_numbers.get(key)
        if row is None:
            continue
        text = player_text(language, row, native)
        if text != key and text != native.get(key):
            overlay[key] = text
    return code, native, overlay


def mpv_language_options(language: str, config: Path, *, mvc=False) -> tuple[list[str], TemporaryDirectory[str] | None]:
    base = "zh" if language == "zh" else "en"
    filename = f"menu.{base}.conf"
    labels = player_labels(language)
    locale, _, overlay = uosc_locale(language, config)
    assets = application_support_directory() / "resource/mpv"
    legacy = config / "menu.conf"
    candidates = [config / filename, legacy, assets / filename]
    if legacy.is_symlink() and legacy.resolve() == assets / "menu.en.conf":
        candidates.remove(legacy)

    # uosc splits language options on commas. Use its home alias if the OS temp directory contains one.
    use_home = bool(overlay) and "," in gettempdir() and config.is_dir()
    temp_parent = config if use_home else None
    generated = None
    menu = None
    for path in candidates:
        if not path.is_file():
            continue
        try:
            original = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        if not original.strip():
            continue
        text = with_mvc_menu(original, base) if mvc else original
        text = translate_mpv_menu(text, base, labels=labels)
        menu = path
        if original != text:
            generated = TemporaryDirectory(prefix="bluraysubtitle-mpv-", dir=temp_parent)
            menu = Path(generated.name) / filename
            menu.write_text(text, encoding="utf-8")
        break

    if overlay:
        generated = generated or TemporaryDirectory(prefix="bluraysubtitle-mpv-", dir=temp_parent)
        path = Path(generated.name) / "uosc.json"
        path.write_text(json.dumps(overlay, ensure_ascii=False), encoding="utf-8")
        # uosc loads the first dictionary last, on top of its own language.
        reference = f"~~home/{path.parent.name}/{path.name}" if use_home else str(path)
        locale = f"{reference},{locale}"

    options = [
        "--script-opts-append=uosc-languages=" + locale,
        f"--script-opts-append=bluray_defaults-language={base}",
        f"--script-opts-append=bluray_vs-language={base}",
    ]
    options.extend("--script-opts-append=" + entry for entry in script_options(labels, "bluray_defaults", "bluray_vs"))
    if menu:
        options.append(f"--script-opts-append=select-menu_conf_path={menu}")
    return options, generated
