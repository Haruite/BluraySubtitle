"""Auto-generated split target: subtitle_and_chapter_pipeline."""

from io import BytesIO
import os
import shutil
import tempfile
import threading
from typing import Optional

from src.bdmv import Chapter, M2TS
from src.bdmv.menu_ocr import MenuOCR, gallery_heading
from src.core.filenames import ChapterNames
from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.i18n import translate_text
from src.core.tool_paths import tool_path
from src.domain import MKV, Subtitle
from src.exports.utils import append_ogm_chapter_lines, \
    force_remove_file, print_terminal_line, parse_time_to_seconds, run_command
from .service_base import BluraySubtitleServiceBase
from src.runtime.sp import SpJob
from .. import TaskCancelled


class SubtitleChapterPipelineMixin(BluraySubtitleServiceBase):
    def merge_subtitles(
            self,
            selected_mpls: list[tuple[str, str]],
            movie_tasks: Optional[list[tuple[str, str, str]]] = None,
            series_configuration: Optional[list[tuple[str, str, int, str]]] = None,
            subtitle_suffix: str = '',
            cancel_event: Optional[threading.Event] = None,
    ) -> list[str]:
        """Merge the selected subtitle rows and write every planned output without overwriting files."""
        movie_tasks = list(movie_tasks or [])
        series_configuration = list(series_configuration or [])
        subtitle_files = [task[0] for task in movie_tasks] if movie_tasks else list(self.sub_files or [])
        if not subtitle_files:
            raise ValueError(translate_text('Subtitle file is not selected'))

        def check_cancel():
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()

        self._progress(text='Loading Subtitles')
        self._preload_subtitles(subtitle_files, cancel_event=cancel_event)
        suffix = str(subtitle_suffix or '')
        output_jobs: list[tuple[Subtitle, str, Optional[str]]] = []

        def output_bases(folder: str, selected_mpls_no_ext: str,
                         playlist_rows: list[tuple[str, str]]) -> tuple[str, Optional[str]]:
            folder_key = os.path.normcase(os.path.normpath(folder))
            folder_playlists = {
                os.path.normcase(os.path.normpath(mpls_no_ext))
                for row_folder, mpls_no_ext in playlist_rows
                if os.path.normcase(os.path.normpath(row_folder)) == folder_key
            }
            iso_source = disc_files.is_image(folder)
            if iso_source:
                folder = os.path.splitext(folder)[0]
            if len(folder_playlists) > 1:
                folder += '_' + os.path.basename(selected_mpls_no_ext)
            # ISO members are read-only. Write subtitles only beside the image.
            return folder + suffix, None if iso_source else selected_mpls_no_ext + suffix

        if movie_tasks:
            playlist_rows = [(folder, selected_mpls_no_ext) for _, folder, selected_mpls_no_ext in movie_tasks]
            for subtitle_path, folder, selected_mpls_no_ext in movie_tasks:
                output_jobs.append((
                    self._subtitle_cache[subtitle_path].clone(),
                    *output_bases(folder, selected_mpls_no_ext, playlist_rows),
                ))
        else:
            if series_configuration:
                configuration_rows = [
                    {
                        'folder': folder,
                        'selected_mpls': selected_mpls_no_ext,
                        'bdmv_index': bdmv_index,
                        'offset': offset,
                    }
                    for folder, selected_mpls_no_ext, bdmv_index, offset in series_configuration
                ]
                configuration = {index: row for index, row in enumerate(configuration_rows)}
            else:
                self._progress(text='Generating Configuration')
                configuration = self.generate_configuration_from_selected_mpls(
                    selected_mpls,
                    cancel_event=cancel_event,
                )
                if not configuration:
                    raise ValueError(translate_text('Task configuration is empty'))
                configuration_rows = [configuration[key] for key in sorted(configuration, key=int)]
            if len(configuration_rows) != len(subtitle_files):
                raise ValueError(translate_text(
                    'Could not map all selected subtitle files to the selected main playlists'
                ))

            playlist_rows = [
                (str(row['folder']), str(row['selected_mpls']))
                for row in configuration_rows
            ]
            merged_subtitle = None
            current_playlist = ''
            output_folder_base = ''
            output_mpls_base = ''
            for subtitle_index, (subtitle_path, row) in enumerate(zip(subtitle_files, configuration_rows)):
                check_cancel()
                self._progress(
                    int((subtitle_index + 1) / len(subtitle_files) * 700),
                    f'Merging {subtitle_index + 1}/{len(subtitle_files)}',
                )
                parsed_subtitle = self._subtitle_cache[subtitle_path]
                selected_mpls_no_ext = str(row['selected_mpls'])
                playlist_key = os.path.normcase(os.path.normpath(selected_mpls_no_ext))
                offset_seconds = float(parse_time_to_seconds(row['offset']))
                if current_playlist != playlist_key:
                    if merged_subtitle is not None:
                        output_jobs.append((merged_subtitle, output_folder_base, output_mpls_base))
                    merged_subtitle = parsed_subtitle.clone().shift(offset_seconds, check_cancel=check_cancel)
                    current_playlist = playlist_key
                else:
                    if merged_subtitle.output_extension() != parsed_subtitle.output_extension():
                        raise ValueError(translate_text(
                            'Subtitle formats cannot be mixed within one merged output'
                        ))
                    merged_subtitle.append_subtitle(parsed_subtitle, offset_seconds, check_cancel=check_cancel)
                output_folder_base, output_mpls_base = output_bases(
                    str(row['folder']), selected_mpls_no_ext, playlist_rows,
                )
            if merged_subtitle is not None:
                output_jobs.append((merged_subtitle, output_folder_base, output_mpls_base))
            self.configuration = configuration

        # Plan and validate every destination before the first file is created.
        output_paths: list[str] = []
        normalized_paths: set[str] = set()
        for merged_subtitle, folder_base, mpls_base in output_jobs:
            extension = merged_subtitle.output_extension()
            for base in (folder_base, mpls_base):
                if base is None:
                    continue
                output_path = base + extension
                normalized_path = os.path.normcase(os.path.abspath(output_path))
                if normalized_path in normalized_paths:
                    raise ValueError(translate_text('Duplicate output path: {path}').format(path=output_path))
                if os.path.exists(output_path):
                    raise FileExistsError(
                        translate_text('Output file already exists: {path}').format(path=output_path)
                    )
                normalized_paths.add(normalized_path)
                output_paths.append(output_path)

        for output_index, (merged_subtitle, folder_base, mpls_base) in enumerate(output_jobs, start=1):
            check_cancel()
            self._progress(
                700 + int(output_index / len(output_jobs) * 300),
                f'Writing Subtitle File {output_index}/{len(output_jobs)}',
            )
            merged_subtitle.dump(folder_base, mpls_base, check_cancel=check_cancel)
        self._progress(1000, 'Done')
        return output_paths

    def add_chapters_to_mkv(
            self,
            mkv_targets: list[tuple[str, str]],
            selected_mpls: list[str],
            edit_original: bool,
            cancel_event: Optional[threading.Event] = None,
            chapter_titles: dict[str, ChapterNames] | None = None,
    ) -> None:
        """Match ordered MKVs to ordered playlists and apply the resulting chapter documents."""
        if not mkv_targets:
            raise ValueError(translate_text('MKV file is not selected'))
        if not selected_mpls:
            raise ValueError(translate_text('Main MPLS is not selected'))

        for _, output_path in mkv_targets:
            if not edit_original and os.path.exists(output_path):
                raise FileExistsError(
                    translate_text('Output file already exists: {path}').format(path=output_path)
                )

        durations = []
        for target_index, (mkv_path, _) in enumerate(mkv_targets):
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()
            durations.append(MKV(mkv_path).get_duration())
            self._progress(int((target_index + 1) / len(mkv_targets) * 250), 'Preparing')

        # Each matching chapter mark closes the current MKV. The remaining marks at
        # the end of one playlist belong to that playlist's final unmatched MKV.
        chapter_documents: list[tuple[str, str, str]] = []
        target_index = 0
        for selected_mpls_no_ext in selected_mpls:
            if target_index >= len(mkv_targets):
                break
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()
            mpls_path = selected_mpls_no_ext
            if not mpls_path.lower().endswith('.mpls'):
                mpls_path += '.mpls'
            chapter = Chapter(mpls_path)
            titles = (chapter_titles or {}).get(os.path.normcase(os.path.normpath(mpls_path)))
            source_chapter = 0
            current_duration = durations[target_index]
            play_item_duration = 0.0
            completed_episode_duration = 0.0
            chapter_number = 0
            chapter_lines: list[str] = []

            for play_item_id, (_, in_time, out_time) in enumerate(chapter.in_out_time):
                if target_index >= len(mkv_targets):
                    break
                if cancel_event and cancel_event.is_set():
                    raise TaskCancelled()
                for mark_timestamp in chapter.mark_info.get(play_item_id) or []:
                    if cancel_event and cancel_event.is_set():
                        raise TaskCancelled()
                    relative_time = play_item_duration + (
                        mark_timestamp - in_time
                    ) / 45000 - completed_episode_duration
                    if abs(relative_time - current_duration) < 0.1:
                        source_path, output_path = mkv_targets[target_index]
                        chapter_documents.append(
                            (source_path, output_path, '\n'.join(chapter_lines))
                        )
                        completed_episode_duration += relative_time
                        target_index += 1
                        if target_index >= len(mkv_targets):
                            break
                        current_duration = durations[target_index]
                        chapter_number = 0
                        chapter_lines = []
                        relative_time = 0.0

                    source_chapter += 1
                    chapter_number += 1
                    append_ogm_chapter_lines(
                        chapter_lines,
                        chapter_number,
                        max(0.0, float(relative_time)),
                        titles.resolve(source_chapter, chapter_number) if titles else '',
                    )
                play_item_duration += (out_time - in_time) / 45000

            if target_index < len(mkv_targets):
                source_path, output_path = mkv_targets[target_index]
                chapter_documents.append((source_path, output_path, '\n'.join(chapter_lines)))
                target_index += 1

        if target_index < len(mkv_targets):
            unmatched_path = mkv_targets[target_index][0]
            raise ValueError(
                translate_text(
                    'Could not map all MKV files to the selected main playlists: {path}'
                ).format(path=unmatched_path)
            )

        with tempfile.TemporaryDirectory(prefix='bluray-subtitle-chapters-') as temporary_directory:
            total = len(chapter_documents)
            for document_index, (source_path, output_path, chapter_text) in enumerate(
                    chapter_documents, start=1):
                if cancel_event and cancel_event.is_set():
                    raise TaskCancelled()
                chapter_path = os.path.join(
                    temporary_directory, f'chapter-{document_index:04d}.txt'
                )
                with open(chapter_path, 'w', encoding='utf-8-sig') as chapter_file:
                    chapter_file.write(chapter_text)
                try:
                    MKV(source_path).add_chapter(
                        edit_original,
                        chapter_path,
                        None if edit_original else output_path,
                    )
                except TaskCancelled:
                    if not edit_original and os.path.isfile(output_path):
                        force_remove_file(output_path)
                    raise
                self._progress(250 + int(document_index / total * 750), 'Writing Chapters')
        self._progress(1000, 'Done')

    def completion(self):
        """Complete physical Blu-ray directory layouts after successful processing."""
        if self.checked:
            self._progress(text='Completing Blu-ray folder layout')
            for folder in self.bluray_folders:
                if disc_files.is_image(folder):
                    continue
                bdmv = os.path.join(folder, 'BDMV')
                backup = os.path.join(bdmv, 'BACKUP')
                if os.path.exists(backup):
                    for item in os.listdir(backup):
                        if not os.path.exists(os.path.join(bdmv, item)):
                            if os.path.isdir(os.path.join(backup, item)):
                                shutil.copytree(os.path.join(backup, item), os.path.join(bdmv, item))
                            else:
                                shutil.copy(os.path.join(backup, item), os.path.join(bdmv, item))
                for item in 'AUXDATA', 'BDJO', 'JAR', 'META':
                    if not os.path.exists(os.path.join(bdmv, item)):
                        os.mkdir(os.path.join(bdmv, item))
            print_terminal_line(self.t('[BluraySubtitle] Blu-ray folder layout completed.'))

    def _export_sp_images(self, job: SpJob, output_path: str, *, cancel_event: Optional[threading.Event] = None) -> None:
        def check_canceled():
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()

        check_canceled()
        entry = job.entry
        image_sources = [
            os.path.join(os.path.dirname(job.first_m2ts_path), filename)
            for filename in entry.m2ts_files
        ] or [job.first_m2ts_path]
        if output_path.lower().endswith('.png') and len(image_sources) != 1:
            raise ValueError(
                translate_text('SP row {row} has an invalid image output path: {path}').format(
                    row=job.entry_index,
                    path=output_path,
                )
            )
        if output_path.lower().endswith('.png'):
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            with media_input(image_sources[0]) as media_url:
                result = run_command([
                    tool_path("FFMPEG_PATH"), '-y', '-i', media_url,
                    '-frames:v', '1', '-update', '1', output_path,
                ], cancel_event=cancel_event)
            if result.returncode != 0 or not os.path.isfile(output_path):
                raise RuntimeError(
                    translate_text('SP processing failed in row {row}: {path}').format(
                        row=job.entry_index, path=job.source_path,
                    )
                )
        else:
            os.makedirs(output_path, exist_ok=False)
            if entry.m2ts_type == 'igs_menu' and len(image_sources) == 1:
                print_terminal_line(translate_text(
                    'Extracting IGS menu: {source} -> {output}'
                ).format(source=image_sources[0], output=output_path))
                M2TS(image_sources[0]).extract_igs_menu_png(
                    output_path, filenames=entry.filenames, ocr_threshold=entry.ocr_threshold,
                    check_canceled=check_canceled,
                )
                if not any(os.scandir(output_path)):
                    raise RuntimeError(
                        translate_text('SP processing failed in row {row}: {path}').format(
                            row=job.entry_index, path=job.source_path,
                        )
                    )
            else:
                with MenuOCR(check_canceled) as ocr:
                    for index, source in enumerate(image_sources, 1):
                        check_canceled()
                        with media_input(source) as media_url:
                            result = run_command([
                                tool_path("FFMPEG_PATH"), '-nostdin', '-v', 'error', '-i', media_url,
                                '-map', '0:v:0', '-frames:v', '1', '-c:v', 'png', '-f', 'image2pipe', 'pipe:1',
                            ], capture_output=True, cancel_event=cancel_event)
                        if result.returncode or not result.stdout:
                            raise RuntimeError(
                                translate_text('SP processing failed in row {row}: {path}').format(
                                    row=job.entry_index, path=source,
                                )
                            )
                        # Decode only once. Never rename over another image with the same printed title.
                        title = gallery_heading(BytesIO(result.stdout), ocr, entry.ocr_threshold)
                        if entry.menu_images:
                            name = entry.filenames.image_name(index, title, page=index, state="background")
                        else:
                            name = entry.filenames.image_name(index, title)
                        check_canceled()
                        with open(os.path.join(output_path, name), 'xb') as image:
                            image.write(result.stdout)
