"""Remux movie discs using the application settings and movie-mode defaults."""
from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

# The command line overrides both paths. A configured Remux output overrides the fallback below.
movie_folder = r'C:\tmp'
output_folder = r'C:\Remux'

repo_root = str(Path(__file__).resolve().parents[2])
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

from src.core import disc_files, settings
from src.bdmv.metadata import feature_language
from src.core.disc_translation import DiscTextBatch
from src.core.filenames import ChapterNames, safe_menu_text
from src.core.app_config import AppConfig, app_config_path, load_app_config
from src.core.i18n import translate_text
from src.core.tool_paths import resolve_tool_paths, using_tool_paths


def _folder_size_gib(folder: str) -> float:
    if disc_files.is_image(folder):
        return round(os.path.getsize(folder) / 1024 ** 3, 3)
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
    return sorted(disc_files.sources(movie_root))


def _progress_cb(value: int | None = None, text: str | None = None) -> None:
    if text:
        prefix = f'[{value}] ' if value is not None else ''
        print(f'{prefix}{text}', flush=True)


def _translate_names(settings, batch, language, captions, extras, chapters, tracks):
    texts = DiscTextBatch(settings, app_config_path().parent / "languages/models")
    for text in (batch.titles[1], batch.works[1]):
        texts.add(1, "disc", text, language)
    for title in captions.values():
        texts.add(1, "titles", title, language)
    for entry in extras:
        if entry["selected"]:
            texts.add(1, "titles", entry.get("title"), language)
            entry["text_language"] = language
    for names in chapters.values():
        for text in names.values():
            texts.add(1, "chapters", text, language)
    for slots in tracks.values():
        for name in slots.values():
            if not name.role or name.text != name.role:
                texts.add(1, "tracks", name.text, language)
    values = texts.translate(lambda label, done, total: _progress_cb(text=label), lambda: False)[1]
    for path, title in captions.items():
        captions[path] = safe_menu_text(values.get(("titles", title), title))
    for entry in extras:
        if title := entry.get("title"):
            entry["title"] = safe_menu_text(values.get(("titles", title), title))
    for names in chapters.values():
        for number, text in names.items():
            names[number] = values.get(("chapters", text), text)
    for slots in tracks.values():
        for key, name in slots.items():
            if ("tracks", name.text) in values:
                slots[key] = replace(name, text=values["tracks", name.text])
    return replace(batch, titles={1: values.get(("disc", batch.titles[1]), batch.titles[1])},
                   works={1: values.get(("disc", batch.works[1]), batch.works[1])})


def remux_one_disc(bdmv_folder: str, movie_root: str, output_root: str, app_config: AppConfig) -> None:
    from src.runtime.audio_conversion import AudioEncodingSettings
    from src.runtime.remux import RemuxRequest, movie_batch_names, movie_output_names, remux_output_directory
    from src.runtime.stream_naming import OutputFormats, selected_formats
    from src.runtime.services import BluraySubtitle
    from src.bdmv.scan_cache import disc_scan
    from src.bdmv.audio_roles import playlist_audio_roles
    from src.bdmv.auto_selection import movie_programs, select_tracks
    from src.bdmv.disc import has_mgvc, playlist_metadata
    from src.bdmv.extra_content import confirmed_trim, filter_blank_end_chapters, inspect_edges
    from src.bdmv.mpls import tracks_for_windows
    from src.bdmv.track_names import accepted_track_name, capture_parameters, commentary, playlist_key, playlist_track_names
    from src.runtime.sp_scan import prepare_tracks
    from src.bdmv.menu_ocr import MenuOCR
    from src.bdmv.navigation import read_navigation
    from src.runtime.disc_errors import scan_errors
    from src.runtime.sp import SpEntry, media_track_key

    bs = BluraySubtitle(bdmv_folder, [], False, _progress_cb, movie_mode=True, disc_folders=[bdmv_folder])
    bd = Path(bdmv_folder) / 'BDMV'
    if has_mgvc(bd.parent):
        print(translate_text(
            "Only the AVC base layer is used. The MGVC enhancement data is omitted from the output."
        ), flush=True)
    chapters, structures, tracks = {}, {}, {}
    with disc_scan(), MenuOCR() as ocr:
        for filename in disc_files.playlist_names(bd / 'PLAYLIST'):
            if filename.lower().endswith('.mpls'):
                path = str(bd / 'PLAYLIST' / filename)
                chapter, structure, mpls = playlist_metadata(path)
                tracks[path] = bs._mpls_track_streams(path, mpls=mpls) if mpls is not None else []
                chapters[Path(filename).stem] = chapter
                if structure is not None:
                    structures[structure.name] = structure
        if app_config.remux.filter_blank_end_chapters:
            filter_blank_end_chapters(chapters, structures, None, lambda: None)
        navigation = read_navigation(bd, ocr=ocr, chapters=chapters, playlists=structures, preferences=app_config.player)
        mains = bs.get_default_main_mpls(bdmv_folder, checked=False, movie_mode=True, navigation=navigation,
                                         chapters={c.file_path: c for c in chapters.values()},
                                         structures=structures, remux=app_config.remux)
        if not mains and not app_config.remux.keep_sp_by_default:
            return
        mains, navigation = movie_programs(mains, navigation, chapters, tracks)
        main_names = {Path(path).stem for path in mains}
        roles = playlist_audio_roles(bd, navigation, structures, main_names, chapters, lambda: None)
        labels = playlist_track_names(bd, navigation, structures, main_names, roles, ocr)
        prepare_tracks(bs, bd / 'STREAM', tracks, chapters, main_names, roles, labels, navigation, None,
                       naming_details=app_config.filenames.needs_stream_samples())
        cards = inspect_edges(bd, structures.values(), chapters, ocr, None, lambda: None,
                              main_names=main_names, menu=navigation.menu)
    selected = [(bdmv_folder, path) for path in mains]
    remux = app_config.remux
    captions = {}
    for path in mains:
        matches = [t for t in navigation.menu_titles if t.playlist == Path(path).stem and not t.start]
        if len(matches) == 1 and matches[0].can_name(remux.ocr_confidence_threshold) and not commentary(matches[0].heading):
            captions[path] = safe_menu_text(matches[0].heading)
    configuration, names = bs.build_movie_mode_configuration(selected, app_config.filenames, captions=captions)
    options = app_config.disc_selection
    selection = {}
    main_tracks = {}
    main_parameters = {}
    output_formats = OutputFormats(audio="flac" if remux.convert_lossless_audio_to_flac else "",
                                   immersive=remux.convert_immersive_audio_to_flac)
    for conf in configuration.values():
        path = bs._resolve_mpls_path_from_conf(conf, bdmv_folder)
        timeline = chapters[Path(path).stem].timeline
        window, removed = confirmed_trim(timeline, (0, timeline.duration), cards, remux.trim_opening_logos)
        if removed:
            conf['cut_start_pts'], conf['cut_end_pts'] = window
        rows = tracks_for_windows(tracks[path], timeline, (window,))
        audio, subs = select_tracks(rows, options, remux.ocr_confidence_threshold)
        if options.audio_enabled and not audio and any(row['codec_type'] == 'audio' for row in rows):
            raise ValueError(translate_text("No audio matches the disc filters for {path}.").format(path=path))
        selection[media_track_key('main', path)] = {'audio': audio, 'subtitle': subs}
        if app_config.filenames.uses_media_names:
            main_parameters[path] = selected_formats(rows, selection[media_track_key("main", path)], output_formats)
        chosen = set(audio + subs)
        main_tracks[Path(path).name] = [row for row in rows if str(row['index']) in chosen]
    extras = bs.build_movie_mode_sp_entries(
        configuration, app_config.filenames, navigation=navigation, ocr_threshold=remux.ocr_confidence_threshold,
        chapters=chapters, options=options, structures=structures, tracks=tracks, roles=roles, main_tracks=main_tracks,
    ) if remux.keep_sp_by_default else []
    track_names = {}
    for name, chapter in chapters.items():
        slot_labels = labels.get(name, {})
        audio = roles.get(name, {})
        titles = [t for t in navigation.menu_titles if t.playlist == name]
        for slot in slot_labels.keys() | audio.keys():
            value = accepted_track_name(slot_labels.get(slot), audio.get(slot), titles, chapter,
                                        remux.ocr_confidence_threshold, app_config.filenames)
            if value is not None:
                track_names.setdefault(playlist_key(chapter.file_path), {})[slot] = value
    if app_config.filenames.uses_track_parameters:
        for path, rows in tracks.items():
            capture_parameters(track_names, path, rows)
    targets = {Path(path).name: path for path in mains}
    for entry in extras:
        if not entry['selected']:
            continue
        selection[SpEntry.from_mapping(entry).track_key] = entry['tracks']
        if streams := entry.pop("name_streams", ()):
            source = bd / "PLAYLIST" / entry["mpls_file"] if entry["mpls_file"] else bd / "STREAM" / entry["m2ts_file"]
            if app_config.filenames.uses_track_parameters:
                capture_parameters(track_names, source, streams)
            if not app_config.filenames.uses_media_names:
                continue
            if main := entry.get("commentary_main"):
                if targets[main] in main_parameters:
                    _, audio, subs = selected_formats(streams, entry["tracks"], output_formats, attached=True)
                    main_parameters[targets[main]][1].extend(audio)
                    main_parameters[targets[main]][2].extend(subs)
            else:
                entry["media"] = app_config.filenames.media.summary(*selected_formats(
                    streams, entry["tracks"], output_formats))
    recognized = {}
    for caption in navigation.chapter_titles:
        if caption.heading and caption.can_name(remux.ocr_confidence_threshold):
            recognized.setdefault(caption.playlist, {})[caption.start] = caption.heading
    title = bs._resolve_disc_title(bdmv_folder, mains[0] if mains else "")
    batch = movie_batch_names({1: (title, bdmv_folder)})
    translation = app_config.filenames.translation
    if translation.active:
        language = title.language or feature_language(structures.get(Path(p).stem) for p in mains)
        batch = _translate_names(translation, batch, language,
                                 captions, extras, recognized, track_names)
    if app_config.filenames.uses_media_names or translation.active:
        # Attachments are known only after SP selection. Use the cached volume title and selected streams.
        media = {path: app_config.filenames.media.summary(*params) for path, params in main_parameters.items()}
        results = movie_output_names([(1, bdmv_folder, path) for path in mains], bs._resolve_disc_title,
                                     app_config.filenames, captions=captions, media=media, batch=batch)
        names = [name for _, name in results]
        outputs = dict(zip(mains, names, strict=True))
        for conf in configuration.values():
            conf['output_name'] = outputs[conf['selected_mpls']]
        for entry in extras:
            if main := entry.get("commentary_main"):
                entry["output_name"] = outputs[targets[main]]
        bs._assign_movie_sp_output_names(extras, configuration, app_config.filenames, batch=batch)
    chapter_titles = {
        os.path.normcase(os.path.normpath(chapter.file_path)):
            ChapterNames(app_config.filenames.chapter_title, recognized.get(name, {}),
                         untitled_template=app_config.filenames.chapter_title_untitled, blank_end=chapter.blank_end)
        for name, chapter in chapters.items()
    }

    # Keep the library hierarchy, formatting only the destination for this disc.
    relative = Path(bdmv_folder).relative_to(movie_root)
    parent = Path(output_root) / relative.parent
    request = RemuxRequest(
        bdmv_path=bdmv_folder,
        subtitle_files=('',) * len(names),
        complete_bluray_folder=False,
        output_folder=remux_output_directory(str(parent), bdmv_folder, app_config.filenames, batch=batch),
        configuration=configuration,
        selected_mpls=tuple(selected),
        track_selection_config=selection,
        chapter_titles=chapter_titles,
        track_names=track_names,
        track_formats=app_config.filenames,
        sp_entries=tuple(SpEntry.from_mapping(dict(entry, filenames=app_config.filenames,
                                                    ocr_threshold=remux.ocr_confidence_threshold))
                         for entry in extras if entry['selected']),
        episode_output_names=tuple(names),
        episode_subtitle_languages=('',) * len(names),
        language_code=app_config.ui.language,
        movie_mode=True,
        convert_lossless_audio_to_flac=remux.convert_lossless_audio_to_flac,
        convert_immersive_audio_to_flac=remux.convert_immersive_audio_to_flac,
        save_audio_gaps=remux.save_audio_gaps,
        save_disc_error_log=remux.save_disc_error_log,
        disc_errors=tuple(scan_errors(bd, navigation.info)) if remux.save_disc_error_log else (),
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
    remux_size = _folder_size_gib(request.output_folder)
    summary = translate_text(
        'Remux {path} completed: BDMV size {bd_size} GiB, remux size {remux_size} GiB, '
        'reduced size {reduced_size:.3f} GiB.'
    ).format(path=bdmv_folder, bd_size=bd_size, remux_size=remux_size, reduced_size=bd_size - remux_size)
    print(summary, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=translate_text('Batch Remux Blu-ray movie discs.'))
    parser.add_argument('movie_folder', nargs='?', default=movie_folder,
                        help=translate_text('Movie library, disc root, BDMV folder or ISO image'))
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
                with disc_files.session(disc):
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
