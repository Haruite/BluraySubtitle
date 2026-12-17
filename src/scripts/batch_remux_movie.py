"""Remux movie discs using the application settings and movie-mode defaults."""
from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

# The command line overrides both paths. A configured Remux output overrides the fallback below.
movie_folder = r'C:\tmp'
output_folder = r'C:\Remux'

repo_root = str(Path(__file__).resolve().parents[2])
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

from src.core import settings
from src.core.app_config import AppConfig, app_config_path, load_app_config
from src.core.i18n import translate_text
from src.core.tool_paths import resolve_tool_paths, using_tool_paths


def _folder_size_gib(folder: str) -> float:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return round(total / 1024 ** 3, 3)


def iter_bdmv_folders(movie_root: str) -> list[str]:
    """Find disc roots, including a single disc passed directly."""
    def scan_error(error: OSError) -> None:
        raise error

    found = []
    for root, dirs, _ in os.walk(movie_root, onerror=scan_error):
        if 'BDMV' in dirs and os.path.isdir(os.path.join(root, 'BDMV', 'PLAYLIST')):
            found.append(root)
            dirs.clear()
    return sorted(found)


def _progress_cb(value: int | None = None, text: str | None = None) -> None:
    if text:
        prefix = f'[{value}] ' if value is not None else ''
        print(f'{prefix}{text}', flush=True)


def remux_one_disc(bdmv_folder: str, movie_root: str, output_root: str, app_config: AppConfig) -> None:
    from src.runtime.audio_conversion import AudioEncodingSettings
    from src.runtime.remux import RemuxRequest, remux_output_directory
    from src.runtime.services import BluraySubtitle
    from src.runtime.sp import SpEntry

    bs = BluraySubtitle(bdmv_folder, [], False, _progress_cb, movie_mode=True, disc_folders=[bdmv_folder])
    mains = bs.get_default_main_mpls(bdmv_folder, checked=False, movie_mode=True)
    if not mains:
        raise ValueError(translate_text('Main MPLS is not selected'))
    selected = [(bdmv_folder, path) for path in mains]
    configuration, names = bs.build_movie_mode_configuration(selected)
    remux = app_config.remux
    extras = bs.build_movie_mode_sp_entries(configuration) if remux.keep_sp_by_default else []

    # The service appends the disc name itself. Only mirror its parent directories here.
    relative = Path(bdmv_folder).relative_to(movie_root)
    parent = Path(output_root) / relative.parent
    request = RemuxRequest(
        bdmv_path=bdmv_folder,
        subtitle_files=('',) * len(names),
        complete_bluray_folder=False,
        output_folder=str(parent),
        configuration=configuration,
        selected_mpls=tuple(selected),
        sp_entries=tuple(SpEntry.from_mapping(entry) for entry in extras if entry['selected']),
        episode_output_names=tuple(names),
        episode_subtitle_languages=('',) * len(names),
        language_code=app_config.ui.language,
        movie_mode=True,
        convert_lossless_audio_to_flac=remux.convert_lossless_audio_to_flac,
        convert_immersive_audio_to_flac=remux.convert_immersive_audio_to_flac,
        save_audio_gaps=remux.save_audio_gaps,
        save_disc_error_log=remux.save_disc_error_log,
        compress_pgs=remux.compress_pgs,
        allow_partial_missing_non_video_tracks=remux.allow_partial_missing_non_video_tracks,
        audio_encoding=AudioEncodingSettings(**asdict(app_config.audio)),
    )
    parent.mkdir(parents=True, exist_ok=True)
    try:
        bs.episodes_remux(request)
    finally:
        for message in bs.remux_warnings:
            print(message, flush=True)

    bd_size = _folder_size_gib(bdmv_folder)
    remux_size = _folder_size_gib(remux_output_directory(request.output_folder, bdmv_folder))
    summary = translate_text(
        'Remux {path} completed: BDMV size {bd_size} GiB, remux size {remux_size} GiB, '
        'reduced size {reduced_size:.3f} GiB.'
    ).format(path=bdmv_folder, bd_size=bd_size, remux_size=remux_size, reduced_size=bd_size - remux_size)
    print(summary, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=translate_text('Batch Remux Blu-ray movie discs.'))
    parser.add_argument('movie_folder', nargs='?', default=movie_folder,
                        help=translate_text('Movie library, disc root or BDMV folder'))
    parser.add_argument('output_folder', nargs='?',
                        help=translate_text('Output root (defaults to the Remux output in config.json)'))
    args = parser.parse_args()
    if not args.movie_folder.strip() or (args.output_folder is not None and not args.output_folder.strip()):
        parser.error(translate_text('Folder paths cannot be empty.'))

    config_path = app_config_path()
    try:
        config = load_app_config(config_path)
        settings.CURRENT_UI_LANGUAGE = config.ui.language
        tools = resolve_tool_paths(config.tools, config_path.parent)
        root = Path(args.movie_folder).expanduser().absolute()
        if root.name.upper() == 'BDMV' and (root / 'PLAYLIST').is_dir():
            root = root.parent
        if args.output_folder is not None:
            destination = Path(args.output_folder).expanduser()
        elif config.paths.remux_output.strip():
            destination = config_path.parent / Path(os.path.expandvars(config.paths.remux_output)).expanduser()
        else:
            destination = Path(output_folder).expanduser()
        source = os.path.abspath(root)
        output = os.path.abspath(destination)
        discs = iter_bdmv_folders(source)
    except (OSError, ValueError) as error:
        print(translate_text('Cannot start batch Remux. {error}').format(error=error), file=sys.stderr)
        return 1

    if not discs:
        print(translate_text('No BDMV/PLAYLIST found under {path}.').format(path=source), file=sys.stderr)
        return 1
    failures = 0
    with using_tool_paths(tools):
        for i, disc in enumerate(discs, 1):
            print(f'[{i}/{len(discs)}] {disc}', flush=True)
            try:
                remux_one_disc(disc, source, output, config)
            except (OSError, RuntimeError, ValueError, KeyError, IndexError, struct.error,
                    subprocess.SubprocessError) as error:
                failures += 1
                print(translate_text('Remux failed for {path}. {error}').format(path=disc, error=error),
                      file=sys.stderr, flush=True)
    print(translate_text('Batch Remux finished. {completed} completed, {failed} failed.').format(
        completed=len(discs) - failures, failed=failures))
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
