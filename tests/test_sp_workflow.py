"""SP output ranges, attachment targets, and logical track identity."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.bdmv.track_names import OutputTrackName, playlist_key
from src.runtime.disc_pipeline import plan_outputs
from src.runtime.remux import RemuxMainJob
from src.runtime.sp import SpEntry, SpJob
from src.runtime.services_split.media_info_and_track_mapping import MediaInfoTrackMappingMixin
from src.runtime.services_split.remux_and_episode_workflows import RemuxEpisodeWorkflowsMixin
from src.runtime.services_split import media_info_and_track_mapping as track_module
from src.runtime.services_split import remux_and_episode_workflows as remux_module


def _disc(root: Path) -> tuple[Path, Path]:
    playlist = root / 'BDMV' / 'PLAYLIST'
    stream = root / 'BDMV' / 'STREAM'
    playlist.mkdir(parents=True)
    stream.mkdir(parents=True)
    (playlist / '00001.mpls').write_bytes(b'mpls')
    (playlist / '00002.mpls').write_bytes(b'mpls')
    (stream / '00001.m2ts').write_bytes(b'm2ts')
    (stream / '00002.m2ts').write_bytes(b'm2ts')
    return playlist, stream


def _entry(root: Path, **changes) -> SpEntry:
    values = {
        'bdmv_index': 1,
        'bdmv_root': str(root),
        'mpls_file': '00002.mpls',
        'm2ts_files': ('00002.m2ts',),
        'm2ts_file_detail': '',
        'm2ts_type': 'video',
        'output_name': 'SPs/Visible Name.mkv',
        'selected': True,
    }
    values.update(changes)
    return SpEntry(**values)


def _main_job(
        root: Path,
        destination: Path,
        *,
        detail: str = '',
        output_name: str = 'EP01.mkv',
) -> RemuxMainJob:
    playlist = root / 'BDMV' / 'PLAYLIST' / '00001.mpls'
    return RemuxMainJob(
        configuration_keys=(0,),
        windows=((0, 90000),),
        bdmv_index=1,
        cover_path='',
        mpls_path=str(playlist),
        slots=(),
        final_outputs=(str(destination / output_name),),
        m2ts_file_details=(detail,),
    )


def _selected_pid_slots_for_test(path, selected_tracks, *, optional_video=False):
    return [
        {
            'type': track_type,
            'pid': int(pid),
            '_mpls_source_path': os.path.normpath(path),
            '_mpls_bucket': track_type,
            '_mpls_slot_index': slot_index,
        }
        for config_name, track_type in (
            ('video', 'video'), ('audio', 'audio'), ('subtitle', 'subtitles')
        )
        for slot_index, pid in enumerate(selected_tracks.get(config_name) or [])
    ]


def _plan_sp_jobs(
        root: Path,
        destination: Path,
        entries: tuple[SpEntry, ...],
        main_jobs: list[RemuxMainJob],
        *,
        movie_mode: bool = False,
) -> list[SpJob]:
    fake_service_class = SimpleNamespace(
        _probe_m2ts_for_remux_source=lambda _path: (
            str(root / 'BDMV' / 'STREAM' / '00002.m2ts'),
            {},
        ),
        _selected_pid_slots_for_mpls=_selected_pid_slots_for_test,
        _detect_sp_looping_mpls=lambda path: None,
    )
    service = RemuxEpisodeWorkflowsMixin()
    service.movie_mode = movie_mode
    track_selection = {
        entry.track_key: {'audio': ['1'], 'subtitle': []}
        for entry in entries
    }
    with patch.object(remux_module, '_svc_cls', return_value=fake_service_class):
        return service._prepare_sp_jobs(
            entries, str(destination), main_jobs, track_selection, {},
        )


class SpPlanningTests(unittest.TestCase):
    def test_episode_linked_sp_targets_the_planned_main_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / 'Disc'
            _disc(root)
            destination = Path(temporary_directory) / 'Output'
            detail = '00002.m2ts(00:00:00.000-00:24:00.000)'
            entry = _entry(
                root,
                output_name='Custom Episode.mkv',
                m2ts_file_detail=detail,
            )
            main_job = _main_job(
                root,
                destination,
                detail=detail,
                output_name='Custom Episode.mkv',
            )
            jobs = _plan_sp_jobs(root, destination, (entry,), [main_job])
            self.assertEqual(jobs[0].output_path, main_job.final_outputs[0])
            self.assertEqual(jobs[0].episode_main_mpls_path, main_job.mpls_path)

    def test_linked_sp_contributes_only_distinct_selected_tracks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'Disc'
            _disc(root)
            destination = root.parent / 'out'
            main = _main_job(root, destination, detail='same')
            linked = _entry(root, output_name='EP01.mkv', m2ts_file_detail='same')
            sp, = _plan_sp_jobs(root, destination, (linked,), [main])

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
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'Disc'
            _disc(root)
            entry = _entry(root, output_name='SPs/Renamed.mkv', chapter_window=(45000, 135000))
            sp, = _plan_sp_jobs(root, root.parent / 'out', (entry,), [])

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

    def test_same_m2ts_with_different_window_remains_independent_sp(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / 'Disc'
            _disc(root)
            destination = Path(temporary_directory) / 'Output'
            entry = _entry(
                root,
                m2ts_file_detail='00002.m2ts(00:00:10.000-00:24:00.000)',
            )
            main_job = _main_job(
                root,
                destination,
                detail='00002.m2ts(00:00:00.000-00:24:00.000)',
            )
            jobs = _plan_sp_jobs(root, destination, (entry,), [main_job])

            self.assertEqual(jobs[0].output_path, str(destination / 'SPs' / 'Visible Name.mkv'))
            self.assertEqual(jobs[0].episode_main_mpls_path, '')

    def test_duplicate_episode_detail_is_not_an_attachment_target(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / 'Disc'
            _disc(root)
            destination = Path(temporary_directory) / 'Output'
            detail = '00002.m2ts(00:00:00.000-00:24:00.000)'
            entry = _entry(root, m2ts_file_detail=detail)
            single_job = _main_job(root, destination, detail=detail)
            main_job = replace(
                single_job,
                final_outputs=(
                    str(destination / 'EP01.mkv'),
                    str(destination / 'EP02.mkv'),
                ),
                m2ts_file_details=(detail, detail),
            )
            jobs = _plan_sp_jobs(root, destination, (entry,), [main_job])

            self.assertEqual(jobs[0].episode_main_mpls_path, '')

    def test_movie_mode_only_attaches_selected_commentary_to_its_matching_cut(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / 'Disc'
            _disc(root)
            destination = Path(temporary_directory) / 'Output'
            detail = '00002.m2ts(00:00:00.000-00:24:00.000)'
            entry = _entry(root, m2ts_file_detail=detail)
            main_job = _main_job(root, destination, detail=detail)
            jobs = _plan_sp_jobs(
                root, destination, (entry,), [main_job], movie_mode=True,
            )

            self.assertEqual(jobs[0].episode_main_mpls_path, '')
            movie = replace(main_job, movie=True, windows=((9000, 81000),))
            jobs = _plan_sp_jobs(root, destination, (entry,), [movie])
            self.assertEqual(jobs[0].episode_main_mpls_path, '')

            commentary = replace(entry, commentary_main='00001.mpls', output_name='EP01.mkv')
            self.assertFalse(_plan_sp_jobs(root, destination, (replace(commentary, selected=False),), [movie]))
            linked, = _plan_sp_jobs(root, destination, (commentary,), [movie])
            self.assertEqual(linked.output_path, movie.final_outputs[0])
            self.assertEqual(linked.entry.chapter_window, movie.windows[0])
            with self.assertRaises(ValueError):
                _plan_sp_jobs(root, destination, (commentary,), [replace(movie, bdmv_index=2)])

            # An equal duration cannot hide a changed physical clip at execution time.
            def chapter(path):
                clip = SimpleNamespace(stem=Path(path).stem, start=0, end=90000)
                return SimpleNamespace(timeline=SimpleNamespace(items=[clip], duration=90000))

            with patch('src.runtime.disc_pipeline.Chapter', side_effect=chapter), self.assertRaises(ValueError):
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

    def test_full_match_selection_deduplicates_shared_physical_relations(self) -> None:
        main_mpls = os.path.abspath(os.path.join('disc', 'BDMV', 'PLAYLIST', '00001.mpls'))
        alternate_mpls = os.path.abspath(os.path.join('disc', 'BDMV', 'PLAYLIST', '00002.mpls'))

        def row(path, track_type, pid, bucket):
            return {
                'pid': pid,
                'codec_type': track_type,
                '_mpls_source_path': path,
                '_mpls_bucket': bucket,
                '_mpls_slot_index': 0,
                '_mpls_m2ts_pid_pairs': (('00001', pid),),
                '_mpls_append_compatible': True,
            }

        streams_by_path = {
            main_mpls: [
                row(main_mpls, 'video', 0x1011, 'PrimaryVideoStreamEntries'),
                row(main_mpls, 'audio', 0x1100, 'PrimaryAudioStreamEntries'),
            ],
            alternate_mpls: [
                row(alternate_mpls, 'video', 0x1011, 'PrimaryVideoStreamEntries'),
                row(alternate_mpls, 'audio', 0x1101, 'PrimaryAudioStreamEntries'),
            ],
        }
        fake_service_class = SimpleNamespace(
            _mpls_track_streams=lambda path: streams_by_path[os.path.normpath(path)],
            _mpls_track_selection_key=MediaInfoTrackMappingMixin._mpls_track_selection_key,
        )
        configuration = {
            'video': [],
            'audio': [
                'mpls-slot::00001.mpls::PrimaryAudioStreamEntries::0',
                'mpls-slot::00002.mpls::PrimaryAudioStreamEntries::0',
            ],
            'subtitle': [],
        }

        with patch.object(track_module, '_svc_cls', return_value=fake_service_class):
            selected = MediaInfoTrackMappingMixin._selected_pid_slots_for_mpls(
                main_mpls,
                configuration,
                alternate_mpls_paths=(alternate_mpls,),
            )
            audio_only = MediaInfoTrackMappingMixin._selected_pid_slots_for_mpls(
                main_mpls, configuration, alternate_mpls_paths=(alternate_mpls,), optional_video=True,
            )

        self.assertEqual(audio_only, selected[1:])
        self.assertEqual(
            [(slot['type'], slot['pid']) for slot in selected],
            [('video', 0x1011), ('audio', 0x1100), ('audio', 0x1101)],
        )
        self.assertEqual(
            os.path.normpath(selected[-1]['_mpls_source_path']),
            alternate_mpls,
        )
