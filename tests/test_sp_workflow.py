"""SP output ranges, attachment targets, and logical track identity."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.bdmv.track_names import OutputTrackName, playlist_key
from src.runtime.disc_pipeline import plan_outputs
from src.runtime.remux import RemuxMainJob
from src.runtime.services import BluraySubtitle
from src.runtime.sp import SpEntry


def _main_job(
        root: Path,
        destination: Path,
        *,
        detail: str = '',
) -> RemuxMainJob:
    playlist = root / 'BDMV' / 'PLAYLIST' / '00001.mpls'
    return RemuxMainJob(
        configuration_keys=(0,),
        windows=((0, 90000),),
        bdmv_index=1,
        cover_path='',
        mpls_path=str(playlist),
        slots=(),
        final_outputs=(str(destination / 'EP01.mkv'),),
        m2ts_file_details=(detail,),
    )


class SpPlanningTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = directory / 'Disc'
        self.destination = directory / 'Output'
        playlist = self.root / 'BDMV/PLAYLIST/00002.mpls'
        clip = self.root / 'BDMV/STREAM/00002.m2ts'
        for path in (playlist, clip):
            path.parent.mkdir(parents=True)
            path.touch()
        detail = '00002.m2ts(00:00:00.000-00:24:00.000)'
        self.entry = SpEntry(
            bdmv_index=1, bdmv_root=str(self.root), mpls_file=playlist.name, m2ts_files=(clip.name,),
            m2ts_file_detail=detail, m2ts_type='video', output_name='SPs/Visible Name.mkv', selected=True,
        )
        self.main = _main_job(self.root, self.destination, detail=detail)
        self.service = BluraySubtitle(str(self.root), disc_folders=[str(self.root)])
        self.enterContext(patch.object(BluraySubtitle, '_probe_m2ts_for_remux_source', return_value=(str(clip), '')))
        self.enterContext(patch.object(BluraySubtitle, '_detect_sp_looping_mpls', return_value=0))
        self.enterContext(patch.object(BluraySubtitle, '_mpls_track_streams', return_value=[
            dict(index='4352', pid=4352, codec_type='audio', _mpls_bucket='PrimaryAudioStreamEntries'),
        ]))

    def _plan(self, entry, *mains, movie_mode=False):
        selection = {entry.track_key: {'video': [], 'audio': ['4352']}}
        return self.service._prepare_sp_jobs(
            (entry,), str(self.destination), list(mains), selection, {}, movie_mode=movie_mode,
        )

    def test_linked_sp_contributes_only_distinct_selected_tracks(self):
        main = replace(self.main, final_outputs=(str(self.destination / 'Custom Episode.mkv'),))
        sp, = self._plan(replace(self.entry, output_name='Custom Episode.mkv'), main)
        self.assertEqual(sp.output_path, main.final_outputs[0])
        self.assertEqual(sp.episode_main_mpls_path, main.mpls_path)

        def slot(kind, pid):
            return {'type': kind, 'index': str(pid), 'pid': pid, '_mpls_m2ts_pid_pairs': (('00002', pid),)}

        main = replace(main, slots=(slot('video', 4113), slot('audio', 4352)))
        sp = replace(sp, slots=(*main.slots, slot('subtitles', 4608)), track_language_overrides=(('4608', 'jpn'),))
        item = SimpleNamespace(stem='00002', start=0, end=90000)
        timeline = SimpleNamespace(duration=90000, items=[item], chapter_offsets=lambda *_: [])
        with patch('src.runtime.disc_pipeline.Chapter', return_value=SimpleNamespace(timeline=timeline)):
            job, = plan_outputs([main], [sp]).values()
        self.assertEqual(job.output, main.final_outputs[0])
        self.assertEqual([[s['pid'] for s in source.slots] for source in job.sources], [[4113, 4352], [4608]])
        self.assertEqual(job.sources[1].slots[0]['language'], 'jpn')

    def test_renamed_chapter_keeps_both_slots_when_repeated_clip_swaps_pids(self):
        entry = replace(self.entry, output_name='SPs/Renamed.mkv', chapter_window=(45000, 135000))
        sp, = self._plan(entry)

        def slot(first, second):
            return {'type': 'audio', 'index': str(first), 'pid': first,
                    '_mpls_occurrences': ({'pid': first}, {'pid': second})}

        sp = replace(sp, slots=(slot(4352, 4353), slot(4353, 4352)))
        items = [SimpleNamespace(stem='00002', start=t, end=t + 90000) for t in (0, 90000)]
        timeline = SimpleNamespace(duration=180000, items=items, chapter_offsets=lambda *_: [])
        with patch('src.runtime.disc_pipeline.Chapter', return_value=SimpleNamespace(timeline=timeline)):
            job, = plan_outputs([], [sp]).values()
        source, = job.sources
        self.assertEqual((source.start, source.end), entry.chapter_window)
        self.assertEqual([s['pid'] for s in source.slots], [4352, 4353])

    def test_nonunique_or_different_episode_windows_keep_the_sp_output(self):
        duplicate = replace(self.main,
                            final_outputs=(*self.main.final_outputs, str(self.destination / 'EP02.mkv')),
                            m2ts_file_details=self.main.m2ts_file_details * 2)
        trimmed = replace(self.entry, m2ts_file_detail='00002.m2ts(00:00:10.000-00:24:00.000)')
        for case, entry, main in (
                ('different interval', trimmed, self.main),
                ('duplicate interval', self.entry, duplicate),
                ('one duplicate skipped', replace(self.entry, standalone=True), self.main),
        ):
            with self.subTest(case=case):
                job, = self._plan(entry, main)
                self.assertEqual(job.episode_main_mpls_path, '')
                self.assertEqual(job.output_path, str(self.destination / entry.output_name))

    def test_movie_mode_only_attaches_selected_commentary_to_its_matching_cut(self):
        job, = self._plan(self.entry, self.main, movie_mode=True)
        self.assertEqual(job.episode_main_mpls_path, '')
        movie = replace(self.main, movie=True, windows=((9000, 81000),))
        job, = self._plan(self.entry, movie)
        self.assertEqual(job.episode_main_mpls_path, '')

        commentary = replace(self.entry, commentary_main='00001.mpls', output_name='EP01.mkv')
        self.assertFalse(self._plan(replace(commentary, selected=False), movie))
        linked, = self._plan(commentary, movie)
        self.assertEqual(linked.output_path, movie.final_outputs[0])
        self.assertEqual(linked.entry.chapter_window, movie.windows[0])
        with self.assertRaisesRegex(ValueError, 'does not match the movie timeline'):
            self._plan(commentary, replace(movie, bdmv_index=2))

        # An equal duration cannot hide a changed physical clip at execution time.
        def chapter(path):
            clip = SimpleNamespace(stem=Path(path).stem, start=0, end=90000)
            return SimpleNamespace(timeline=SimpleNamespace(items=[clip], duration=90000))

        with patch('src.runtime.disc_pipeline.Chapter', side_effect=chapter), self.assertRaisesRegex(ValueError, 'does not match the movie timeline'):
            plan_outputs([movie], [linked])


class TrackAlignmentTests(unittest.TestCase):
    def test_menu_names_follow_the_source_slot_and_episode_even_when_pids_match(self):
        main = _main_job(Path('Disc'), Path('Output'))
        alternate = str(Path(main.mpls_path).with_name('00002.mpls'))
        slot = {'type': 'audio', 'pid': 4352, 'index': '4352', '_mpls_bucket': 'PrimaryAudioStreamEntries',
                '_mpls_slot_index': 0}
        main = replace(main, configuration_keys=(0, 1), windows=((0, 90000), (90000, 180000)),
                       final_outputs=('one.mkv', 'two.mkv'),
                       slots=(slot, dict(slot, _mpls_source_path=alternate)))
        names = {playlist_key(main.mpls_path): {'A1': OutputTrackName('Original')},
                 playlist_key(alternate): {'A1': OutputTrackName('Commentary', ((90000, 180000),))}}
        timeline = SimpleNamespace(items=[], chapter_offsets=lambda *_: [])
        with patch('src.runtime.disc_pipeline.Chapter', return_value=SimpleNamespace(timeline=timeline)):
            jobs = plan_outputs([main], [], track_names=names)
        self.assertEqual([[source.slots[0]['track_name'] for source in job.sources] for job in jobs.values()],
                         [['Original', ''], ['Original', 'Commentary']])

    def test_alternate_audio_keeps_its_source_with_or_without_the_main_video(self):
        folder = Path('disc/BDMV/PLAYLIST')
        main = str(folder / '00001.mpls')
        alternate = str(folder / '00002.mpls')

        def streams(path):
            audio = 0x1100 if path == main else 0x1101
            return [
                dict(pid=0x1011, codec_type='video', _mpls_bucket='PrimaryVideoStreamEntries'),
                dict(pid=audio, codec_type='audio', _mpls_bucket='PrimaryAudioStreamEntries'),
            ]

        selection = {'audio': [
            'mpls-slot::00001.mpls::PrimaryAudioStreamEntries::0',
            'mpls-slot::00002.mpls::PrimaryAudioStreamEntries::0',
        ]}
        with patch.object(BluraySubtitle, '_mpls_track_streams', side_effect=streams):
            selected = BluraySubtitle._selected_pid_slots_for_mpls(
                main, selection, alternate_mpls_paths=(alternate,),
            )
            audio_only = BluraySubtitle._selected_pid_slots_for_mpls(
                main, dict(selection, video=[]), alternate_mpls_paths=(alternate,),
            )

        self.assertEqual(audio_only, selected[1:])
        self.assertEqual(
            [(slot['type'], slot['pid'], slot['_mpls_source_path']) for slot in selected],
            [('video', 0x1011, main), ('audio', 0x1100, main), ('audio', 0x1101, alternate)],
        )
