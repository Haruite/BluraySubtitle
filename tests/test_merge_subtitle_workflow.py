"""Workflow tests for subtitle merging and output safety."""

from __future__ import annotations

import datetime
import os
import struct
import tempfile
import threading
import unittest
import zipfile
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.core.episode_files import subtitle_suffix, version_suffixes
from src.domain import Subtitle
from src.runtime.matching_files import scan_files
from src.domain.subtitles import ass_model
from src.runtime import TaskCancelled
from src.runtime.services import BluraySubtitle  # Import the composed service before its split mixins.
from src.runtime.services_split.subtitle_and_chapter_pipeline import SubtitleChapterPipelineMixin


class MergeSubtitleWorkflowTests(unittest.TestCase):
    @staticmethod
    def _write_srt(path: Path, text: str) -> None:
        path.write_text(
            f'1\n00:00:00,000 --> 00:00:01,000\n{text}\n\n',
            encoding='utf-8-sig',
        )

    @staticmethod
    def _write_sup(path: Path, pts: int = 90000) -> None:
        path.write_bytes(b'PG' + struct.pack('>IIBH', pts, pts, 0x16, 1) + b'\x00')

    @staticmethod
    def _service(subtitle_files: list[str], configuration: dict[int, dict[str, int | str]]):
        service = SimpleNamespace(
            sub_files=subtitle_files,
            _subtitle_cache={},
            _progress=lambda *args, **kwargs: None,
            assignments=tuple((row['folder'], row['selected_mpls'], row['offset'], row.get('suffix', '')) for row in configuration.values()),
        )

        def preload(paths: list[str], cancel_event=None) -> None:
            service._subtitle_cache.update({path: Subtitle(path) for path in paths})

        service._preload_subtitles = preload
        return service

    def test_subtitle_duration_keeps_a_distant_final_event(self) -> None:
        subtitle = Subtitle.from_parsed(SimpleNamespace(events=[
            SimpleNamespace(End=datetime.timedelta(seconds=20)),
            SimpleNamespace(End=datetime.timedelta(seconds=600)),
        ]))
        self.assertEqual(subtitle.max_end_time(), 600.0)

    def test_ass_duration_and_merge_preserve_reordered_event_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.ass'
            source.write_text(
                '[Script Info]\nTitle: Test\n[V4+ Styles]\nFormat: Name, Fontname\n'
                'Style: Default,Arial\n[Events]\nFormat: Layer, End, Start, Style, copy, Text\n'
                'Dialogue: 0,0:00:05.25,0:00:04.00,Default,tag,First, with a comma\n'
                'Comment: 0,0:00:01.00,0:00:00.00,Default,tag,Earlier event\n',
                encoding='utf-16',
            )
            subtitle = Subtitle(str(source))
            self.assertEqual(Subtitle.read_duration(str(source)), 5.25)
            self.assertEqual(subtitle.max_end_time(), 5.25)

            merged = subtitle.clone()
            merged.append_subtitle(subtitle, 7.0)
            merged.dump(str(root / 'disc'), str(root / 'playlist'))

            output = root / 'disc.ass'
            self.assertEqual(output.read_bytes(), (root / 'playlist.ass').read_bytes())
            self.assertEqual(subtitle.max_end_time(), 5.25)
            self.assertEqual(Subtitle.read_duration(str(output)), 12.25)
            self.assertIn('Default,tag,First, with a comma', output.read_text(encoding='utf-8-sig'))

    @unittest.skipUnless(ass_model.ass_native, 'ASS extension is unavailable')
    def test_native_ass_matches_fallback_for_mixed_rows_and_shifted_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / 'one.ass', root / 'two.ass'
            header = (
                '[Script Info]\nTitle: Test\n[V4+ Styles]\nFormat: Name, Fontname\n'
                'Style: Default,{font}\n[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
            )
            first.write_text(
                header.format(font='Arial') +
                'Comment: 0,0:00:00.00,0:00:01.23,Default,,0,0,0,,Leading comment\n'
                'Dialogue: 0,0:00:01.00,0:00:03.45,Default,,0,0,0,,  Text, \\u5b57 \\U0001F642  \n',
                encoding='utf-8-sig',
            )
            second.write_text(
                header.format(font='Verdana') +
                'Dialogue: 0,0.125,4.56789,Default,,0,0,0,,Nonstandard timestamp\n'
                '; ignored\n'
                'Dialogue: 0,0:00:08.00,0:00:09.25,Default,,0,0,0,,Later line\n'
                '[Aegisub Project Garbage]\nLast Style Storage: Default\n',
                encoding='utf-16',
            )

            def merge(name):
                native_first, native_second = Subtitle(str(first)), Subtitle(str(second))
                merged = native_first.clone().shift(-0.003)
                merged.append_subtitle(native_second, 86400.010025)
                merged.content.delete_lines.add(0)
                merged.dump(str(root / name))
                return ((root / (name + '.ass')).read_bytes(),
                        [Subtitle.read_duration(str(p)) for p in (first, second)])

            with patch.object(ass_model, '_EVENT_BATCH_SIZE', 2):
                actual, durations = merge('native')
            with patch.object(ass_model, 'ass_native', None):
                expected, reference = merge('python')
            self.assertEqual(actual, expected)
            self.assertEqual(durations, reference)
            self.assertEqual(durations, [3.45, 9.25])

    def test_cancelled_ass_dump_removes_both_partial_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.ass'
            source.write_text(
                '[Script Info]\n[V4+ Styles]\nFormat: Name, Fontname\nStyle: Default,Arial\n'
                '[Events]\nFormat: Start, End, Style, Text\n'
                'Dialogue: 0:00:01.00,0:00:02.00,Default,Test\n',
                encoding='utf-8',
            )

            def cancel():
                raise TaskCancelled()

            with self.assertRaises(TaskCancelled):
                Subtitle(str(source)).dump(str(root / 'disc'), str(root / 'playlist'), check_cancel=cancel)
            self.assertEqual(list(root.glob('*.ass')), [source])

    def test_completion_preserves_unowned_files_in_the_working_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory, chdir(temporary_directory):
            paths = [Path(name) for name in ('chapter.txt', 'mkvinfo.txt', 'info.json', '.meta')]
            for path in paths:
                path.write_bytes(b'existing user data')
            service = SimpleNamespace(checked=False)
            SubtitleChapterPipelineMixin.completion(service)
            self.assertEqual([path.read_bytes() for path in paths], [b'existing user data'] * len(paths))

    def test_sup_subtitles_are_merged_and_dumped_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            first_path = root / 'first.sup'
            second_path = root / 'second.sup'
            self._write_sup(first_path)
            self._write_sup(second_path, 180000)

            merged = Subtitle(str(first_path))
            merged.append_subtitle(Subtitle(str(second_path)), 10.0)
            folder_base = str(root / 'Disc.en')
            playlist_base = str(root / '00001.en')
            merged.dump(folder_base, playlist_base)

            output = (root / 'Disc.en.sup').read_bytes()
            expected = b''.join(
                b'PG' + struct.pack('>IIBH', pts, pts, 0x16, 1) + b'\x00'
                for pts in (90_000, 1_080_000)
            )
            self.assertEqual(output, expected)
            self.assertEqual((root / '00001.en.sup').read_bytes(), expected)
            with self.assertRaises(FileExistsError):
                merged.dump(folder_base, playlist_base)

    def test_sup_timing_and_cut_preserve_payloads_and_wrapped_dts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.sup'

            def packet(pts, dts, payload=b'\\x00\\xff'):
                return struct.pack('>2sIIBH', b'PG', pts, dts, 0x15, len(payload)) + payload

            first = packet(90000, 0)
            second = packet(180000, 135000, b'graphics')
            distant = packet(500 * 90000, 0)
            valid = first + second + distant + distant + packet(18000 * 90000, 0)
            source.write_bytes(valid + b'PG\\x00')
            self.assertEqual(Subtitle.read_duration(str(source)), 2.0)
            subtitle = Subtitle(str(source))
            merged = subtitle.clone()
            merged.content.cut_pgs(1.0, 2.0)
            merged.dump(str(root / 'cut'))
            subtitle.dump(str(root / 'uncut'))
            self.assertEqual((root / 'uncut.sup').read_bytes(), valid)
            self.assertEqual((root / 'cut.sup').read_bytes(),
                             packet(0, 0xFFFFFFFF - 89999) + packet(90000, 45000, b'graphics'))
            self.assertEqual(Subtitle.read_duration(str(root / 'cut.sup')), 1.0)

    def test_archive_language_folders_and_filename_tags_produce_independent_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'show.zip'
            with zipfile.ZipFile(archive, 'w') as package:
                for path in ('chs/Show.01.srt', 'cht/Show.01.srt', 'Show [03].chs.srt', 'Show [03].cht.srt'):
                    package.writestr(path, '1\n00:00:00,000 --> 00:00:01,000\n' + path + '\n\n')
                package.writestr('fonts/font.ttf', 'ignored')
            rows, errors = scan_files([archive], False, (), directory, lambda: None, lambda *_: None)
            self.assertFalse(errors)
            self.assertEqual([(row.number, row.suffix) for row in rows],
                             [(1, '.chs'), (1, '.cht'), (3, '.chs'), (3, '.cht')])
            self.assertEqual(subtitle_suffix('Show [02].Kamigami.chs&jpn.ass'), '.Kamigami.chs&jpn')
            self.assertEqual(version_suffixes(['Show.01.full.ass', 'Show.01.lite.ass']), {0: '.full', 1: '.lite'})
            service = self._service([row.path for row in rows], {})
            assignments = tuple((str(root / 'Series'), str(root / '00001'),
                                 '0' if row.number == 1 else '00:00:10', row.suffix) for row in rows)
            outputs = SubtitleChapterPipelineMixin.merge_subtitles(service, assignments)
            self.assertEqual(len(outputs), 4)
            for lang, other in [('chs', 'cht'), ('cht', 'chs')]:
                text = (root / f'00001.{lang}.srt').read_text(encoding='utf-8-sig')
                self.assertIn(lang + '/Show.01.srt', text)
                self.assertIn('00:00:10,000', text)
                self.assertNotIn(other, text)

    def test_series_merge_writes_one_output_pair_after_mapping_all_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            first_path = root / 'episode1.srt'
            second_path = root / 'episode2.srt'
            self._write_srt(first_path, 'First')
            self._write_srt(second_path, 'Second')
            playlist_directory = root / 'Disc' / 'BDMV' / 'PLAYLIST'
            playlist_directory.mkdir(parents=True)
            folder_base = str(root / 'Disc')
            playlist_base = str(playlist_directory / '00001')
            configuration = {
                0: {'folder': folder_base, 'selected_mpls': playlist_base, 'offset': '00:00:10', 'suffix': '.en'},
                1: {'folder': folder_base, 'selected_mpls': playlist_base, 'offset': '00:00:00.200', 'suffix': '.en'},
            }
            service = self._service([str(second_path), str(first_path)], configuration)

            output_paths = SubtitleChapterPipelineMixin.merge_subtitles(
                service,
                service.assignments,
                cancel_event=threading.Event(),
            )

            self.assertEqual(
                output_paths,
                [folder_base + '.en.srt', playlist_base + '.en.srt'],
            )
            output_text = Path(output_paths[0]).read_text(encoding='utf-8-sig')
            self.assertEqual(output_text.strip(), (
                '1\n00:00:00,200 --> 00:00:01,200\nFirst\n\n'
                '2\n00:00:10,000 --> 00:00:11,000\nSecond'
            ))

    def test_iso_merge_writes_only_beside_the_image_without_overwriting(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            image = root / 'Disc.ISO'
            image.write_bytes(b'original image')
            subtitle = root / 'episode.srt'
            self._write_srt(subtitle, 'Episode')
            playlists = image / 'BDMV' / 'PLAYLIST'
            playlist_base = str(playlists / '00001')
            configuration = {
                0: {'folder': str(image), 'selected_mpls': playlist_base, 'offset': '00:00:10', 'suffix': '.en'},
            }
            service = self._service([str(subtitle)], configuration)
            outputs = SubtitleChapterPipelineMixin.merge_subtitles(
                service, service.assignments,
            )
            self.assertEqual(outputs, [str(root / 'Disc.en.srt')])
            self.assertEqual(Path(outputs[0]).read_text(encoding='utf-8-sig').strip(),
                             '1\n00:00:10,000 --> 00:00:11,000\nEpisode')
            self.assertFalse(playlists.exists())
            self.assertEqual(image.read_bytes(), b'original image')
            with self.assertRaises(FileExistsError):
                SubtitleChapterPipelineMixin.merge_subtitles(
                    service, service.assignments,
                )

    def test_matching_image_and_directory_names_collide_before_the_first_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disc = root / 'Volume'
            image = root / 'Volume.iso'
            image.write_bytes(b'original')
            (disc / 'BDMV/PLAYLIST').mkdir(parents=True)
            subtitle = root / 'episode.srt'
            self._write_srt(subtitle, 'Episode')
            selected = [(str(source), str(source / 'BDMV/PLAYLIST/00001')) for source in (disc, image)]
            service = self._service([str(subtitle)] * 2, {})
            with self.assertRaisesRegex(ValueError, 'Duplicate output path'):
                SubtitleChapterPipelineMixin.merge_subtitles(
                    service, tuple((*pair, '0', '') for pair in selected),
                )
            self.assertFalse((root / 'Volume.srt').exists())
            self.assertFalse((disc / 'BDMV/PLAYLIST/00001.srt').exists())
            self.assertEqual(image.read_bytes(), b'original')

    def test_existing_output_aborts_before_any_new_output_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            subtitle_path = root / 'episode.srt'
            self._write_srt(subtitle_path, 'Episode')
            playlist_directory = root / 'Disc' / 'BDMV' / 'PLAYLIST'
            playlist_directory.mkdir(parents=True)
            folder_base = str(root / 'Disc')
            playlist_base = str(playlist_directory / '00001')
            existing_output = Path(folder_base + '.srt')
            existing_output.write_text('existing', encoding='utf-8')
            configuration = {
                0: {'folder': folder_base, 'selected_mpls': playlist_base, 'offset': '0'},
            }
            service = self._service([str(subtitle_path)], configuration)

            with self.assertRaises(FileExistsError):
                SubtitleChapterPipelineMixin.merge_subtitles(
                    service,
                    service.assignments,
                    cancel_event=threading.Event(),
                )

            self.assertEqual(existing_output.read_text(encoding='utf-8'), 'existing')
            self.assertFalse(Path(playlist_base + '.srt').exists())

    def test_mixed_formats_and_incomplete_mapping_are_explicit_errors(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            srt_path = root / 'episode.srt'
            sup_path = root / 'episode.sup'
            self._write_srt(srt_path, 'Episode')
            self._write_sup(sup_path)
            folder_base = str(root / 'Disc')
            playlist_base = str(root / '00001')
            one_row = {
                0: {'folder': folder_base, 'selected_mpls': playlist_base, 'offset': '0'},
            }
            incomplete_service = self._service([str(srt_path), str(sup_path)], one_row)

            with self.assertRaises(ValueError):
                SubtitleChapterPipelineMixin.merge_subtitles(
                    incomplete_service,
                    incomplete_service.assignments,
                )

            two_rows = {
                **one_row,
                1: {'folder': folder_base, 'selected_mpls': playlist_base, 'offset': '00:00:10'},
            }
            mixed_service = self._service([str(srt_path), str(sup_path)], two_rows)
            with self.assertRaises(ValueError):
                SubtitleChapterPipelineMixin.merge_subtitles(
                    mixed_service,
                    mixed_service.assignments,
                )

            self.assertFalse(os.path.exists(folder_base + '.srt'))
            self.assertFalse(os.path.exists(folder_base + '.sup'))


if __name__ == '__main__':
    unittest.main()
