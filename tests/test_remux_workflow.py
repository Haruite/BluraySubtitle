"""Focused tests for the explicit Blu-ray Remux request and output plan."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.runtime.disc_demux import Clip, DemuxError, DiscDemuxer, Piece, Source
from src.runtime.remux import RemuxRequest
from src.runtime.services import BluraySubtitle  # Import the composed service before its split mixins.
from src.runtime.services_split import remux_and_episode_workflows as remux_service_module
from src.runtime.services_split import lifecycle_and_configuration as lifecycle_module
from src.runtime.services_split.remux_and_episode_workflows import RemuxEpisodeWorkflowsMixin


class RemuxWorkflowTests(unittest.TestCase):
    def test_movie_defaults_distinguish_cuts_from_localized_or_duplicate_playlists(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            playlist = root / 'BDMV' / 'PLAYLIST'
            stream = root / 'BDMV' / 'STREAM'
            playlist.mkdir(parents=True)
            stream.mkdir()
            definitions = {
                '00001': (1000, [('common', 7200), ('theatrical', 1200)]),
                '00002': (800, [('common', 7200), ('theatrical', 1200)]),
                '00003': (900, [('common', 7200), ('extended', 1800)]),
                '00004': (850, [('common', 7200), ('extended', 1800)]),
                '00005': (950, [('common', 7200), ('localized', 1200)]),
                '00006': (800, [('bonus-a', 7200), ('bonus-b', 2000)]),
            }
            chapters = {}
            for name, (size, clips) in definitions.items():
                path = playlist / f'{name}.mpls'
                path.write_bytes(b'\0' * size)
                duration = sum(seconds for _, seconds in clips)
                chapters[str(path)] = SimpleNamespace(
                    in_out_time=[(clip, 0, seconds * 45000) for clip, seconds in clips],
                    mark_info={'marks': list(range(20))},
                    get_total_time=lambda value=duration: value,
                    get_total_time_no_repeat=lambda value=duration: value,
                )
                for clip, _ in clips:
                    (stream / f'{clip}.m2ts').write_bytes(b'\0' * 1000)
            service = BluraySubtitle.__new__(BluraySubtitle)
            with patch.object(lifecycle_module, 'Chapter', side_effect=lambda path: chapters[path]):
                self.assertEqual(
                    [Path(path).stem for path in service.get_default_main_mpls(str(root), False, movie_mode=True)],
                    ['00001', '00003'],
                )
                self.assertEqual(service.get_default_main_mpls(str(root), False), [str(playlist / '00001.mpls')])

    @staticmethod
    def _request(
            root: Path,
            configuration: dict[int, dict[str, int | str]],
            selected_mpls: list[tuple[str, str]],
            output_names: list[str],
    ) -> RemuxRequest:
        return RemuxRequest(
            bdmv_path=str(root / 'Disc'),
            subtitle_files=tuple('' for _ in configuration),
            complete_bluray_folder=False,
            output_folder=str(root / 'Output'),
            configuration=configuration,
            selected_mpls=tuple(selected_mpls),
            sp_entries=(),
            episode_output_names=tuple(output_names),
            episode_subtitle_languages=tuple('eng' for _ in configuration),
        )

    @staticmethod
    def _planning_owner():
        return SimpleNamespace(configuration=None)

    def setUp(self):
        self.enterContext(patch.object(remux_service_module, 'Chapter', return_value=SimpleNamespace(
            timeline=SimpleNamespace(duration=90000, marks=())
        )))

    def test_same_disc_main_playlists_each_get_one_job_in_selected_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / 'Output').mkdir()
            playlist_directory = root / 'Disc' / 'BDMV' / 'PLAYLIST'
            playlist_directory.mkdir(parents=True)
            first = playlist_directory / '00001.mpls'
            second = playlist_directory / '00002.mpls'
            first.write_bytes(b'mpls')
            second.write_bytes(b'mpls')
            configuration = {
                0: {'folder': str(root / 'Disc'), 'selected_mpls': str(first.with_suffix('')), 'bdmv_index': 1},
                1: {'folder': str(root / 'Disc'), 'selected_mpls': str(second.with_suffix('')), 'bdmv_index': 1},
            }
            request = self._request(
                root,
                configuration,
                [(str(root / 'Disc'), str(first.with_suffix(''))),
                 (str(root / 'Disc'), str(second.with_suffix('')))],
                ['First.mkv', 'Second.mkv'],
            )
            request = replace(
                request,
                track_selection_config={
                    f'main::{os.path.normpath(str(first))}': {'audio': ['1']},
                    f'main::{os.path.normpath(str(second))}': {'audio': []},
                },
                track_language_config={
                    f'main::{os.path.normpath(str(first))}': {'1': 'jpn'},
                },
            )

            track_row = {
                'index': '1', 'pid': 1, 'codec_type': 'audio', 'language': 'eng',
                '_mpls_source_path': os.path.normpath(str(first)),
                '_mpls_bucket': 'PrimaryAudioStreamEntries', '_mpls_slot_index': 0,
                '_mpls_append_compatible': True,
            }
            with (
                    patch.object(BluraySubtitle, '_mpls_track_streams', return_value=[track_row]),
            ):
                _destination, jobs = RemuxEpisodeWorkflowsMixin._prepare_remux_main_jobs(
                    self._planning_owner(), request
                )

            self.assertEqual([Path(job.mpls_path).name for job in jobs], ['00001.mpls', '00002.mpls'])
            self.assertEqual([job.configuration_keys for job in jobs], [(0,), (1,)])
            self.assertEqual([Path(job.final_outputs[0]).name for job in jobs], ['First.mkv', 'Second.mkv'])
            self.assertEqual(
                jobs[0].track_language_overrides,
                (('1', 'jpn'),),
            )
            self.assertEqual(jobs[1].track_language_overrides, ())

    def test_existing_or_duplicate_outputs_abort_during_planning(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / 'Output').mkdir()
            playlist_directory = root / 'Disc' / 'BDMV' / 'PLAYLIST'
            playlist_directory.mkdir(parents=True)
            first = playlist_directory / '00001.mpls'
            second = playlist_directory / '00002.mpls'
            first.write_bytes(b'mpls')
            second.write_bytes(b'mpls')
            configuration = {
                0: {'folder': str(root / 'Disc'), 'selected_mpls': str(first.with_suffix('')), 'bdmv_index': 1},
                1: {'folder': str(root / 'Disc'), 'selected_mpls': str(second.with_suffix('')), 'bdmv_index': 1},
            }
            selected = [
                (str(root / 'Disc'), str(first.with_suffix(''))),
                (str(root / 'Disc'), str(second.with_suffix(''))),
            ]
            self.enterContext(patch.object(BluraySubtitle, '_mpls_track_streams', return_value=[]))
            duplicate_request = self._request(root, configuration, selected, ['Same.mkv', 'Same.mkv'])
            with self.assertRaisesRegex(ValueError, 'Duplicate output path'):
                RemuxEpisodeWorkflowsMixin._prepare_remux_main_jobs(
                    self._planning_owner(), duplicate_request
                )

            existing_path = root / 'Output' / 'Disc' / 'First.mkv'
            existing_path.parent.mkdir(parents=True)
            existing_path.write_bytes(b'existing')
            existing_request = self._request(root, configuration, selected, ['First.mkv', 'Second.mkv'])
            with self.assertRaisesRegex(FileExistsError, 'Output file already exists'):
                RemuxEpisodeWorkflowsMixin._prepare_remux_main_jobs(
                    self._planning_owner(), existing_request
                )
            self.assertEqual(existing_path.read_bytes(), b'existing')

    def test_invalid_chapter_range_fails_before_output_directory_creation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / 'Output').mkdir()
            playlist_directory = root / 'Disc' / 'BDMV' / 'PLAYLIST'
            playlist_directory.mkdir(parents=True)
            playlist = playlist_directory / '00001.mpls'
            playlist.write_bytes(b'mpls')
            configuration = {
                0: {
                    'folder': str(root / 'Disc'),
                    'selected_mpls': str(playlist.with_suffix('')),
                    'bdmv_index': 1,
                    'start_at_chapter': 4,
                    'end_at_chapter': 4,
                }
            }
            request = self._request(
                root,
                configuration,
                [(str(root / 'Disc'), str(playlist.with_suffix('')))],
                ['Episode.mkv'],
            )

            with self.assertRaisesRegex(ValueError, 'End chapter must be greater'):
                RemuxEpisodeWorkflowsMixin._prepare_remux_main_jobs(
                    self._planning_owner(), request
                )

            self.assertFalse((root / 'Output' / 'Disc').exists())


class DemuxTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = Mock(allow_partial_missing_non_video_tracks=False)
        self.service._m2ts_track_streams.return_value = [
            {'pid': pid, 'stream_type_id': code} for pid, code in ((4113, 27), (4352, 129), (4353, 129))
        ]
        self.enterContext(patch('src.runtime.disc_demux.require_tool_path', return_value='tsMuxer'))
        self.reader = DiscDemuxer(self.service, None)
        self.clips = [
            Clip(i, self.root / f'{i:05d}.m2ts', i * 90000, (i + 1) * 90000, 0, 0, 90000)
            for i in range(4)
        ]
        for clip in self.clips:
            clip.path.touch()
            self.reader.reports[clip.path] = {'tracks': [
                {'id': 4113, 'codec': 'V_MPEG4/ISO/AVC'}, {'id': 4352, 'codec': 'A_AC3'},
                {'id': 4353, 'codec': 'A_AC3'},
            ]}
        self.enterContext(patch('src.runtime.disc_demux._source_clips', return_value=self.clips))
        self.video = {'type': 'video', 'codec_name': 'h264', 'pid': 4113}
        self.audio = {'type': 'audio', 'codec_name': 'ac3', 'pid': 4352}
        self.source = Source('movie.mpls', (self.video, self.audio), 0, 360000)
        self.calls = []

    def extract(self, source, clips, selections, work, fps, *, single=False):
        pids = tuple(s.pid for s in selections)
        self.calls.append((pids, tuple(c.index for c in clips), single))
        return {pid: Piece(str(work / str(pid)), clips[0].start, clips[-1].end) for pid in pids}

    def test_whole_playlist_then_only_failed_audio_retries_by_clip(self):
        def fail_audio(source, clips, selections, *args, **kwargs):
            outputs = self.extract(source, clips, selections, *args, **kwargs)
            if not kwargs.get('single'):
                outputs.pop(4352, None)
            elif clips[0].index == 2:
                raise DemuxError('damaged PES')
            return outputs

        with patch.object(self.reader, '_extract', side_effect=fail_audio):
            with self.assertRaisesRegex(RuntimeError, '4352'):
                self.reader.extract(self.source, self.root / 'strict')
            self.calls.clear()
            self.service.allow_partial_missing_non_video_tracks = True
            media = self.reader.extract(self.source, self.root / 'partial')
        self.assertEqual(self.calls[0], ((4113, 4352), (0, 1, 2, 3), False))
        self.assertTrue(all(pids == (4352,) for pids, _, _ in self.calls[1:]))
        self.assertEqual(len(media.warnings), 1)
        self.assertIn('00002.m2ts', media.warnings[0])
        self.assertEqual([p.start for p in media.tracks[1].pieces], [0, 90000, 270000])

    def test_pid_change_and_authored_gap_keep_video_whole(self):
        self.audio['_mpls_occurrences'] = ({'pid': 4352}, {'pid': 4352}, None, {'pid': 4353})
        with patch.object(self.reader, '_extract', side_effect=self.extract):
            media = self.reader.extract(self.source, self.root / 'job')
        self.assertEqual(self.calls, [
            ((4113,), (0, 1, 2, 3), False), ((4352,), (0, 1), False), ((4353,), (3,), False),
        ])
        self.assertEqual([(p.start, p.end) for p in media.tracks[1].pieces], [(0, 180000), (270000, 360000)])

    def test_unrecognized_pid_is_isolated_and_complete_loss_is_fatal(self):
        self.reader.reports[self.clips[1].path]['tracks'].pop(1)
        self.service.allow_partial_missing_non_video_tracks = True
        with patch.object(self.reader, '_extract', side_effect=self.extract):
            self.reader.extract(self.source, self.root / 'job')
        self.assertIn(((4352,), (1,), True), self.calls)
        self.assertIn(((4352,), (2, 3), False), self.calls)
        for slot in (self.video, self.audio):
            with self.subTest(kind=slot['type']), patch.object(self.reader, '_extract', return_value={}):
                with self.assertRaisesRegex(RuntimeError, str(slot['pid'])):
                    self.reader.extract(replace(self.source, slots=(slot,)), self.root / slot['type'])
