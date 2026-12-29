"""Auto-generated split target: subtitle_and_chapter_pipeline."""

from collections import Counter
from io import BytesIO
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Optional

from src.bdmv import M2TS
from src.bdmv.chapter import PTS_HZ
from src.bdmv.menu_ocr import MenuOCR, gallery_heading
from src.core.disc_translation import DiscTextBatch
from src.runtime.chapter_files import (
    ChapterMode, ChapterTarget, chapter_document, check_chapter_outputs, write_chapter_sidecar,
)
from src.runtime.chapter_undo import apply_edits, file_signature, prepare_edit
from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.i18n import translate_text
from src.core.tool_paths import tool_path
from src.domain import MKV, Subtitle
from src.exports.utils import print_terminal_line, parse_time_to_seconds, run_command
from .service_base import BluraySubtitleServiceBase
from src.runtime.sp import SpJob
from .. import TaskCancelled


class SubtitleChapterPipelineMixin(BluraySubtitleServiceBase):
    def merge_subtitles(
            self,
            assignments: tuple[tuple[str, str, str, str], ...],
            cancel_event: Optional[threading.Event] = None,
            *, selected_mpls: tuple[tuple[str, str], ...] = (),
    ) -> list[str]:
        """Merge the selected subtitle rows and write every planned output without overwriting files."""
        subtitle_files = self.sub_files or []
        if not subtitle_files:
            raise ValueError(translate_text('Subtitle file is not selected'))
        if len(assignments) != len(subtitle_files):
            raise ValueError(translate_text(
                'Could not map all selected subtitle files to the selected main playlists'
            ))

        def check_cancel():
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()

        self._progress(text='Loading Subtitles')
        self._preload_subtitles(subtitle_files, cancel_event=cancel_event)
        output_jobs: list[tuple[Subtitle, str, Optional[str]]] = []

        # File order may cross disc boundaries. Group by the assigned playlist, then follow its clock.
        groups: dict[tuple[str, str, str], list[tuple[float, str]]] = {}
        for subtitle_path, (folder, playlist, offset, suffix) in zip(subtitle_files, assignments):
            groups.setdefault((folder, playlist, suffix), []).append((float(parse_time_to_seconds(offset)), subtitle_path))
        # mpv treats an unnumbered sidecar as the default title. Keep the
        # playlist ID even when only one of several selected cuts has subtitles.
        playlists = set(selected_mpls) or {(folder, playlist) for folder, playlist, _ in groups}
        playlist_counts = Counter(folder for folder, _ in playlists)
        processed = 0
        for (folder, playlist, suffix), rows in groups.items():
            merged_subtitle = None
            for seconds, subtitle_path in sorted(rows, key=lambda row: row[0]):
                check_cancel()
                processed += 1
                self._progress(
                    int(processed / len(subtitle_files) * 700),
                    translate_text('Merging {current}/{total}').format(current=processed, total=len(subtitle_files)),
                )
                parsed_subtitle = self._subtitle_cache[subtitle_path]
                if merged_subtitle is None:
                    merged_subtitle = parsed_subtitle.clone().shift(seconds, check_cancel=check_cancel)
                else:
                    if merged_subtitle.output_extension() != parsed_subtitle.output_extension():
                        raise ValueError(translate_text(
                            'Subtitle formats cannot be mixed within one merged output'
                        ))
                    merged_subtitle.append_subtitle(parsed_subtitle, seconds, check_cancel=check_cancel)
            # ISO members are read-only. Write subtitles only beside the image.
            iso_source = disc_files.is_image(folder)
            folder_base = os.path.splitext(folder)[0] if iso_source else folder
            if playlist_counts[folder] > 1:
                folder_base += '_' + os.path.basename(playlist)
            output_jobs.append((merged_subtitle, folder_base + suffix, None if iso_source else playlist + suffix))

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
                translate_text('Writing Subtitle File {current}/{total}').format(
                    current=output_index, total=len(output_jobs)),
            )
            merged_subtitle.dump(folder_base, mpls_base, check_cancel=check_cancel)
        self._progress(1000, 'Done')
        return output_paths

    def add_chapters_to_mkv(
            self, mkv_targets: tuple[ChapterTarget, ...], mode: ChapterMode,
            cancel_event: Optional[threading.Event] = None, *, undo_path: str = '',
    ) -> None:
        """Check the entire captured batch before changing even one MKV or creating a sidecar."""
        if not mkv_targets:
            raise ValueError(translate_text('MKV file is not selected'))
        check_chapter_outputs(mkv_targets, mode)
        external = mode == ChapterMode.EXTERNAL
        if not external and not undo_path:
            raise ValueError(translate_text('No chapter backup path is available.'))
        signatures = []
        file_ids = set()
        durations = {}
        total = len(mkv_targets)
        for index, target in enumerate(mkv_targets):
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()
            if not external:
                signature = file_signature(target.source)
                file_id = tuple(signature[:2])
                if signature[1] and file_id in file_ids:
                    raise ValueError(translate_text('Duplicate output path: {path}').format(path=target.source))
                file_ids.add(file_id)
                signatures.append(signature)
            if target.source not in durations:
                durations[target.source] = MKV(target.source).get_duration()
            duration = durations[target.source]
            if (duration != target.duration or not target.entries or target.entries[0][0] < 0
                    or target.entries[-1][0] >= duration * PTS_HZ
                    or any(a[0] >= b[0] for a, b in zip(target.entries, target.entries[1:]))):
                raise ValueError(translate_text('No usable chapters or chapter beyond the end of {path}.').format(
                    path=target.source))
            self._progress(int((index + 1) / total * 100), 'Preparing')

        if external:
            for index, target in enumerate(mkv_targets, 1):
                if cancel_event and cancel_event.is_set():
                    raise TaskCancelled()
                write_chapter_sidecar(target)
                self._progress(100 + int(index / total * 900), 'Writing chapter files')
        else:
            edits = []
            with tempfile.TemporaryDirectory(prefix='bluray-subtitle-chapters-') as directory:
                chapter_path = Path(directory) / 'chapters.xml'
                for index, (target, signature) in enumerate(zip(mkv_targets, signatures), 1):
                    if cancel_event and cancel_event.is_set():
                        raise TaskCancelled()
                    original = MKV(target.source).extract_chapters() if mode == ChapterMode.KEEP else ''
                    chapter_path.write_text(chapter_document(target.entries, 'xml', original=original), encoding='utf-8')
                    edit = prepare_edit(os.path.abspath(target.source), str(chapter_path), signature, cancel_event)
                    if edit:
                        edits.append(edit)
                    self._progress(100 + int(index / total * 800), 'Checking chapter changes')
            apply_edits(Path(undo_path), edits, cancel_event, self._progress)
        self._progress(1000, 'Done')

    def completion(self):
        """Complete physical Blu-ray directory layouts after successful processing."""
        if self.checked:
            self._progress(text='Completing Blu-ray folder layout')
            for folder in self.bluray_folders:
                if disc_files.is_image(folder) or not os.path.isdir(os.path.join(folder, 'BDMV')):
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
        batch = (DiscTextBatch(entry.filenames.translation, Path(entry.translation_directory))
                 if entry.translation_directory else None)
        models = {}

        def translated_title(text):
            if not text or batch is None:
                return text
            batch.add(0, "images", text, entry.text_language)
            if batch.pending:
                batch.translate(lambda label, done, total: self._progress(text=label), check_canceled, models=models)
            return batch.results[0].get(("images", text), text)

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
                    translate_title=translated_title,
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
                        title = translated_title(gallery_heading(BytesIO(result.stdout), ocr, entry.ocr_threshold))
                        if entry.menu_images:
                            name = entry.filenames.image_name(index, title, page=index, state="background")
                        else:
                            name = entry.filenames.image_name(index, title)
                        check_canceled()
                        with open(os.path.join(output_path, name), 'xb') as image:
                            image.write(result.stdout)
