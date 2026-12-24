"""Select mpv's context-menu language for application-launched playback."""

from __future__ import annotations

import shutil
from functools import cache
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from src.core.app_config import application_support_directory
from src.core.atomic_text import write_text_atomic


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


@cache
def prepare_mpv_config(runtime: Path, config: Path) -> None:
    """Keep editable settings outside the signed app and the replaceable Windows runtime."""
    assets = runtime / "mpv-defaults"
    for source in assets.rglob("*"):
        if source.is_file():
            target = config / source.relative_to(assets)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            elif source.name == 'bluray_chapters.lua' and target.is_file() and not target.is_symlink():
                # Upgrade only the unmodified FFmetadata-only loader from the previous package.
                previous = '9adbe8cabd76644751d9ea5ef43acce8741964a21664dc220427627e78e2b005'
                if sha256(target.read_bytes()).hexdigest() == previous:
                    write_text_atomic(target, source.read_text(encoding='utf-8'))


def chapter_loader(config: str, runtime: Path | None) -> Path | None:
    """Use the shipped script when a custom player configuration has no chapter loader."""
    name = "bluray_chapters.lua"
    if config and (Path(config) / "scripts" / name).is_file():
        return None
    support = application_support_directory()
    candidates = ((runtime or support) / "mpv-defaults/scripts", support / "resource/mpv/scripts", support / "tools/mpv")
    return next((directory / name for directory in candidates if (directory / name).is_file()), None)


def mpv_language_options(language: str, config: Path) -> tuple[list[str], TemporaryDirectory[str] | None]:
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
    if menu:
        # The append operation takes one key/value pair, including commas in a path.
        options.append(f"--script-opts-append=select-menu_conf_path={menu}")
    return options, generated
