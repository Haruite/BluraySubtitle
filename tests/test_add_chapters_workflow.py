"""Workflow tests for ordered chapter matching and safe MKV writes."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

from src.bdmv.chapter import PTS_HZ, PlaylistTimeline
from src.core.episode_files import bonus_file, episode_number, match_files, natural_key
from src.runtime.matching_files import Episode, MatchFile, automatic_matches
from src.core.filenames import ChapterNames
from src.domain.media import mkv_chapter_patch
from src.runtime import TaskCancelled, chapter_undo
from src.runtime.chapter_files import ChapterMode, SidecarFormat, chapter_document, chapter_sidecar, chapter_target
from src.runtime.services import BluraySubtitle  # Import the composed service before its split mixins.
from src.runtime.services_split import subtitle_and_chapter_pipeline as chapter_service_module
from src.runtime.services_split.subtitle_and_chapter_pipeline import SubtitleChapterPipelineMixin


class _FakeChapter:
    in_out_time = [('00001', 0, 900000)]
    mark_info = {0: [0, 225000, 450000, 675000]}


class _FakeMkv:
    durations: dict[str, float] = {}

    def __init__(self, path: str) -> None:
        self.path = path

    def get_duration(self) -> float:
        return self.durations[self.path]


class AddChaptersWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakeMkv.durations = {}

    def test_sidecars_keep_the_episode_clock_and_preflight_all_outputs(self) -> None:
        timeline = PlaylistTimeline(_FakeChapter())
        with tempfile.TemporaryDirectory() as directory:
            targets = []
            for name, first in (('b', 1), ('a', 3)):
                path = str(Path(directory) / f'{name}.mkv')
                Path(path).write_bytes(b'original')
                _FakeMkv.durations[path] = 9.71
                names = ChapterNames('{title}', {first: 'A=B; #1\\2'})
                for fmt in (SidecarFormat.PBF, SidecarFormat.FFMETADATA):
                    output = str(chapter_sidecar(path, fmt))
                    targets.append(chapter_target(path, output, 9.71, timeline, first, first + 2, names))
            first, last = Path(targets[0].output), Path(targets[-1].output)
            last.write_bytes(b'prior')
            service = SimpleNamespace(_progress=lambda *args: None)
            with patch.object(chapter_service_module, 'MKV', _FakeMkv):
                with self.assertRaises(FileExistsError):
                    SubtitleChapterPipelineMixin.add_chapters_to_mkv(service, tuple(targets), ChapterMode.EXTERNAL)
                self.assertFalse(first.exists())
                self.assertEqual(last.read_bytes(), b'prior')
                last.unlink()
                SubtitleChapterPipelineMixin.add_chapters_to_mkv(service, tuple(targets), ChapterMode.EXTERNAL)
            for target in targets:
                self.assertEqual(Path(target.source).read_bytes(), b'original')
                if Path(target.output).suffix == '.pbf':
                    text = Path(target.output).read_text(encoding='utf-16')
                    self.assertEqual(text.splitlines(), ['[Bookmark]', r'0=0*A=B; #1\2*', '1=5000*Chapter 02*'])
                    continue
                text = Path(target.output).read_text(encoding='utf-8')
                self.assertIn('TIMEBASE=1/90000\nSTART=0\nEND=450000', text)
                self.assertIn('START=450000\nEND=873900', text)
                self.assertIn(r'title=A\=B\; \#1\\2', text)

    def test_adjusted_window_rebases_marks_and_stays_in_the_episode(self) -> None:
        timeline = PlaylistTimeline(_FakeChapter())
        start, end = timeline.chapter_range(3, 5)
        target = chapter_target('ep2.mkv', 'out.mkv', 9, timeline, 3, 5, window=(start + PTS_HZ, end))
        self.assertEqual([offset for offset, _ in target.entries], [0, 4 * PTS_HZ])
        with self.assertRaises(ValueError):
            chapter_target('ep2.mkv', 'out.mkv', 9, timeline, 3, 5, window=(start - PTS_HZ, end - 2 * PTS_HZ))

    def test_short_mkv_clips_only_trailing_marks_and_keeps_frame_edits(self) -> None:
        timeline = PlaylistTimeline(_FakeChapter())
        names = ChapterNames('{title}', {2: 'Opening'}, times={2: 5 * PTS_HZ + 3754})
        short = chapter_target('short.mkv', 'out.mkv', 10, timeline, 1, 5, names)
        self.assertEqual(short.omitted, 2)
        self.assertEqual(short.entries[1], (5 * PTS_HZ + 3754, 'Opening'))
        single = chapter_target('one.mkv', 'out.mkv', 1, timeline, 1, 5, names)
        self.assertEqual([tick for tick, _ in single.entries], [0])
        moved = chapter_target('long.mkv', 'out.mkv', 70, timeline, 1, 5, names, times={1: 449999})
        self.assertEqual(moved.entries[1], (449999, 'Opening'))
        self.assertEqual([tick for tick, _ in moved.entries[2:]], [10 * PTS_HZ, 15 * PTS_HZ])
        self.assertEqual(timeline.marks[1], 5 * PTS_HZ)
        with self.assertRaises(ValueError):
            chapter_target('cross.mkv', 'out.mkv', 20, timeline, 1, 5, names, times={1: 10 * PTS_HZ})

    def test_changed_last_file_prevents_every_write(self) -> None:
        timeline = PlaylistTimeline(_FakeChapter())
        for duration in (0, -1, float("nan")):
            with self.assertRaises(ValueError):
                chapter_target('wrong.mkv', 'wrong.mkv', duration, timeline, 1, 5)
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ('a.mkv', 'b.mkv')]
            for path in paths:
                path.touch()
            targets = tuple(chapter_target(str(p), str(p), 10, timeline, first, first + 2)
                            for p, first in zip(paths, (1, 3)))
            _FakeMkv.durations = {str(paths[0]): 10, str(paths[1]): 2}
            with patch.object(chapter_service_module, 'MKV', _FakeMkv), self.assertRaises(ValueError):
                SubtitleChapterPipelineMixin.add_chapters_to_mkv(
                    SimpleNamespace(_progress=lambda *args: None), targets, ChapterMode.REPLACE,
                    undo_path=str(Path(directory) / 'undo.json'))
            self.assertFalse((Path(directory) / 'undo.json').exists())

    def test_rip_matching_does_not_require_identical_cuts_or_select_bonus_videos(self) -> None:
        timeline = PlaylistTimeline(_FakeChapter())
        episode = Episode('00001', 0, 3, 1, 1, 5, timeline, (0, timeline.duration), False)
        files = [
            ('[AI-Raws] Show #03 (BD HEVC 1920x1080)[DDBE88ED].mkv', 18),
            ('Show S01E03.1080p.x265.mkv', 20),
            ('Show #03 Behind the Scenes.mkv', 20),
            ('Show #03 Talk.mkv', 4),
            ('Show #04.mkv', 20),
            ('Show [03.5].mkv', 20),
            ('Show - 03v2 [1080p].mkv', 20),
        ]
        rows = [MatchFile(name, Path(name), '', name, seconds, episode_number(name), '', bonus_file(name))
                for name, seconds in files]
        self.assertEqual(automatic_matches(rows, [episode], True),
                         [episode, episode, None, None, None, None, episode])
        target = chapter_target('rip.mkv', 'target.mkv', rows[0].seconds, timeline, 1, 5)
        self.assertEqual(target.entries[-1][0], 15 * PTS_HZ)

    def test_fractional_episodes_match_their_own_menu_entries(self) -> None:
        names = sorted(['Show [18.5].mkv', 'Show [19].mkv', 'Show [18].mkv'], key=natural_key)
        self.assertEqual([episode_number(name) for name in names], [18, '18.5', 19])
        self.assertEqual(match_files(names, [18, '18.5', 19]), [0, 1, 2])
        self.assertEqual(match_files(names, [18, 19]), [0, None, 1])
        self.assertFalse(bonus_file(names[1]))
        self.assertTrue(bonus_file('SP/Show [18.5].mkv'))

    def test_keep_editions_preserves_nested_chapters_and_sets_one_default(self) -> None:
        previous = ('<Chapters><EditionEntry><EditionUID>9</EditionUID><EditionFlagDefault>1</EditionFlagDefault>'
                    '<ChapterAtom><ChapterUID>42</ChapterUID><ChapterTimeStart>00:00:00</ChapterTimeStart>'
                    '<ChapterAtom><ChapterUID>43</ChapterUID><ChapterTimeStart>00:00:01</ChapterTimeStart>'
                    '<ChapterDisplay><ChapterString>Intro</ChapterString><ChapLanguageIETF>en-US</ChapLanguageIETF>'
                    '</ChapterDisplay></ChapterAtom></ChapterAtom></EditionEntry>'
                    '<EditionEntry><EditionUID>10</EditionUID></EditionEntry></Chapters>')
        xml = chapter_document(((0, 'New'),), 'xml', original=previous)
        new, first, second = ET.fromstring(xml).findall('EditionEntry')
        self.assertEqual(new.findtext('EditionFlagDefault'), '1')
        self.assertEqual(first.findtext('EditionFlagDefault'), '0')
        self.assertEqual([e.findtext('EditionUID') for e in (first, second)], ['9', '10'])
        nested = first.find('ChapterAtom/ChapterAtom')
        self.assertEqual(nested.findtext('ChapterUID'), '43')
        self.assertEqual(nested.findtext('ChapterDisplay/ChapLanguageIETF'), 'en-US')

    def test_binary_undo_only_saves_overwritten_bytes_and_handles_changed_length(self) -> None:
        # Unknown-size Segment, a Void, Cluster data and an optional trailing element.
        head = bytes.fromhex('1a45dfa38018538067ffec83') + b'abc' + bytes.fromhex('1f43b675204000')
        media = bytes(range(256)) * 64
        tail = b'\xec\x83end'

        def edit(view, document):
            with open(view.path, 'r+b') as file:
                file.seek(len(head))
                self.assertEqual(file.read(len(media)), bytes(len(media)))
                file.seek(head.index(b'abc'))
                file.write(b'aBc')
                if document == 'grow':
                    file.seek(0, os.SEEK_END)
                    file.write(tail)
                else:
                    file.truncate(len(head) + len(media))

        with tempfile.TemporaryDirectory() as directory, patch.object(mkv_chapter_patch.MKV, 'edit_chapters', edit):
            folder = Path(directory)
            backup = folder / 'undo.json'
            first, second = folder / 'a.mkv', folder / 'b.mkv'
            original = head + media
            first.write_bytes(original)
            second.write_bytes(original + tail)
            cancel = threading.Event()
            edits = [chapter_undo.prepare_edit(str(f), mode, chapter_undo.file_signature(f), cancel)
                     for f, mode in ((first, 'grow'), (second, 'shrink'))]
            chapter_undo.apply_edits(backup, edits, cancel, lambda *_: None)
            journal = json.loads(backup.read_text(encoding='utf-8'))
            records = journal['files']
            saved = [b''.join(base64.b64decode(data) for _, data in row['ranges']) for row in records]
            self.assertEqual(saved, [b'b', b'b' + tail])
            changed = head.replace(b'abc', b'aBc') + media
            self.assertEqual(first.read_bytes(), changed + tail)
            self.assertEqual(second.read_bytes(), changed)

            valid = backup.read_bytes()
            records[0]['ranges'][0][1] = base64.b64encode(b'Z').decode('ascii')
            backup.write_text(json.dumps(journal), encoding='utf-8')
            with self.assertRaises(ValueError):
                chapter_undo.restore_chapters(backup, cancel, lambda *_: None)
            self.assertEqual(first.read_bytes(), changed + tail)
            self.assertEqual(second.read_bytes(), changed)
            backup.write_bytes(valid)

            # A change to a patched byte blocks the batch, even with the same timestamp.
            info = first.stat()
            with first.open('r+b') as file:
                file.seek(head.index(b'abc') + 1)
                file.write(b'x')
            os.utime(first, ns=(info.st_atime_ns, info.st_mtime_ns))
            with self.assertRaises(ValueError):
                chapter_undo.restore_chapters(backup, cancel, lambda *_: None)
            self.assertEqual(second.read_bytes(), changed)

            # The undo record neither checksums nor rewrites unrelated payload bytes.
            unrelated = b'x' + media[1:]
            first.write_bytes(changed[:len(head)] + unrelated + tail)
            with self.assertRaises(TaskCancelled):
                chapter_undo.restore_chapters(backup, cancel, lambda value, _: cancel.set() if value > 500 else None)
            self.assertEqual(second.read_bytes(), original + tail)
            self.assertEqual(first.read_bytes(), changed[:len(head)] + unrelated + tail)
            cancel.clear()
            chapter_undo.restore_chapters(backup, cancel, lambda *_: None)
            self.assertEqual(first.read_bytes(), head + unrelated)
            self.assertFalse(backup.exists())

    def test_sparse_numbered_files_do_not_shift_or_wrap(self) -> None:
        files = sorted(['ep10.srt', 'ep1.srt', 'ep3.srt'], key=natural_key)
        self.assertEqual([episode_number(path) for path in files], [1, 3, 10])
        self.assertEqual(match_files(files, [1, 2, 3]), [0, 2, None])
        self.assertEqual(match_files(['[group] A [02].ass', 'S01E02.srt'], [1, 2]), [None, None])
        self.assertEqual(match_files(['A.mkv', 'B.mkv'], [1, 2, 3]), [0, 1])


if __name__ == '__main__':
    unittest.main()
