"""Focused tests for the explicit Blu-ray Remux request and output plan."""

from __future__ import annotations

import json
import os
import struct
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.bdmv.chapter import PlaylistTimeline
from src.bdmv.metadata import read_metadata
from src.bdmv.navigation import Navigation, read_navigation
from src.bdmv.selection import plan_disc
from src.runtime import TaskCancelled, mp4
from src.runtime.disc_demux import DemuxError, DiscDemuxer, DiscMedia, Piece, Source, Track
from src.runtime.disc_editions import DiscEditions, Version, aligned_episode, match_tracks, plan_editions, plan_group
from src.runtime.disc_pipeline import DiscJob
from src.runtime.encode_tracks import disc_video
from src.runtime.matroska_chapters import NS, chapter_tree, time_ns
from src.runtime.edition_subtitles import EditionSubtitles
from src.runtime.ordered_chapters import Edition, Span, edition_input, ordered_document
from src.runtime.remux import RemuxRequest, reserve_remux_outputs
from src.runtime.services import BluraySubtitle
from src.runtime.services_split import remux_and_episode_workflows as remux_service_module
from src.runtime.sp import SpEntry
from src.runtime.track_files import (
    check_demux_bases, collect_track_files, export_tracks, mux_track_files, plan_mux, scan_track_folder, track_media,
)


class TrackFileTests(unittest.TestCase):
    def test_encoding_each_loose_video_uses_the_group_origin_but_not_its_shared_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('EP.T01.und FPS 24000-1001 DELAY 0ms.264', 'EP.T02.eng DELAY -125ms.ac3',
                         'EP.T03.jpn FPS 25 DELAY 250ms.264', 'EP.chapters.xml', 'EP.cover.jpg'):
                (root / name).write_bytes(b'track')
            scan = scan_track_folder(root)
            settings = SimpleNamespace(cleanup_enabled=False)
            media = track_media(scan.tracks, root, combine_dv=True, progress=None, cancel_event=None,
                                audio_settings=settings, audio_choices=('',))
            self.assertEqual((media.chapter_file, media.cover), (str(root / 'EP.chapters.xml'), str(root / 'EP.cover.jpg')))
            videos = [disc_video(media, t, root) for t in media.tracks if t.kind == 'video']
            self.assertEqual([(v.fps, v.tracks[0].pieces[0].timeline_start // 90) for v in videos],
                             [('24000/1001', 125), ('25', 375)])
            self.assertTrue(all(len(v.tracks) == 1 and not v.chapter_file and not v.cover for v in videos))

    def test_recursive_mux_keeps_local_groups_and_copies_only_companions(self):
        with tempfile.TemporaryDirectory() as folder, patch('src.runtime.track_files.require_tool_path'):
            root = Path(folder)
            source, output = root / 'tracks', root / 'output'
            sub = Path('SPs') / 'Disc 2'
            (source / sub).mkdir(parents=True)
            (source / 'Art' / 'Empty').mkdir(parents=True)
            for parent in (source, source / sub):
                (parent / 'EP01.T01.eng DELAY 0ms.ac3').write_bytes(b'audio')
                (parent / 'EP01.T01.txt').write_text(' - ' + parent.name, encoding='utf-8')
                (parent / 'Chapters.txt').write_bytes(b'chapters')
            (source / sub / 'EP01.eng.sup').write_bytes(b'unchecked')
            (source / 'Art' / 'cover.jpg').write_bytes(b'photo')
            (source / sub / 'notes.txt').write_bytes(b'')
            scan = scan_track_folder(source)
            selected = [r for r in scan.tracks if r.kind != 'subtitles']
            plan = plan_mux(selected, str(output), source=scan)
            self.assertEqual([(path.relative_to(output.resolve()), tracks[0].name) for path, tracks in plan.outputs],
                             [(Path('EP01.mkv'), 'tracks'), (sub / 'EP01.mkv', 'Disc 2')])
            self.assertEqual({path.relative_to(source) for path, _ in plan.copies},
                             {Path('Art/cover.jpg'), sub / 'notes.txt'})
            with self.assertRaises(ValueError):
                plan_mux(selected, str(source / sub), source=scan)
            (source / sub / 'EP01.mkv').write_bytes(b'conflict')
            with self.assertRaises(ValueError):
                plan_mux(selected, str(output), source=scan_track_folder(source))
            self.assertFalse(output.exists())
            with patch('src.runtime.track_files.mux_disc'):
                mux_track_files(plan, Mock(), threading.Event())
            self.assertTrue((output / 'Art' / 'Empty').is_dir())
            self.assertEqual((output / 'Art' / 'cover.jpg').read_bytes(), b'photo')
            self.assertEqual((output / sub / 'notes.txt').read_bytes(), b'')
            self.assertFalse((output / sub / 'EP01.eng.sup').exists())
            with self.assertRaises(FileExistsError):
                plan_mux(selected, str(output), source=scan)

    def test_canceling_companion_copy_removes_only_the_partial_file(self):
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder) / 'tracks', Path(folder) / 'output'
            source.mkdir()
            output.mkdir()
            asset = source / 'notes.txt'
            asset.write_bytes(b'notes')
            kept = output / 'keep'
            kept.write_bytes(b'keep')
            plan = plan_mux([], str(output), source=scan_track_folder(source))
            cancel = threading.Event()
            with self.assertRaises(TaskCancelled):
                mux_track_files(plan, lambda *_: cancel.set(), cancel)
            self.assertEqual(list(output.iterdir()), [kept])
            self.assertEqual(asset.read_bytes(), b'notes')

    def test_flat_files_keep_preroll_and_names_after_moving_and_replacing_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            work, source = root / 'work', root / 'out'
            work.mkdir()
            source.mkdir()
            video, audio, subtitle = work / 'raw.hevc', work / 'raw.thd', work / 'raw.sup'
            video.write_bytes(b'video')
            audio.write_bytes(b'audio')
            subtitle.write_bytes(b'subtitle')
            long_title = 'Long subtitle name ' * 20
            media = DiscMedia((
                Track('video', 'hevc', 'und', (Piece(str(video), 0, 90000, -9000),), name='Cut 1.2'),
                Track('audio', 'truehd', 'eng', (Piece(str(audio), 0, 90000, 2880),), name='Cast / Director'),
                Track('subtitles', 'pgs', 'jpn', (Piece(str(subtitle), 0, 90000),), name=long_title),
            ), 90000, chapters=((0, 'Opening'),), fps='24000/1001')
            output = source / 'Show.01.mkv'
            export_tracks(media, str(output), work, chapters=True, subtitle_file='', subtitle_language='')
            self.assertFalse(output.exists())
            self.assertIn('00:00:00.100', (source / 'Show.01.chapters.txt').read_text(encoding='utf-8-sig'))
            with self.assertRaises(FileExistsError):
                check_demux_bases([output], chapters=True)
            source = source.rename(root / 'moved')
            exported = next(source.glob('*.thd'))
            exported.rename(exported.with_suffix('.flac'))
            v, a, s, chapters = collect_track_files(source.iterdir())
            self.assertEqual((v.output, v.fps, v.delay, v.name), ('Show.01', '24000/1001', 0, 'Cut 1.2'))
            self.assertEqual((a.output, a.language, a.delay, a.name), ('Show.01', 'eng', 132, 'Cast / Director'))
            self.assertEqual((s.name, s.delay, s.metadata.name), (long_title, 100, 'Show.01.T03.txt'))
            self.assertEqual((chapters.output, chapters.kind), ('Show.01', 'chapters'))

    def test_groups_foreign_tracks_and_rejects_whole_batch_on_conflict(self):
        with tempfile.TemporaryDirectory() as folder, patch('src.runtime.track_files.require_tool_path'):
            root = Path(folder)
            for name in (
                'EP01 - 10 - Subtitle (PGS), [jpn], 12 captions.sup',
                'EP01 - 2 - h265, 2160p24.h265', 'EP01 - Chapters.txt',
                'EP02 PID 4352 2.0ch 48KHz 192Kbps eng DELAY -32ms.ac3', 'EP02 PID 4113.hevc',
                'EP02.chapters.txt', 'EP02.qp.txt', 'EP02.zh-Hans.forced.ass', 'log123.txt',
            ):
                (root / name).write_bytes(b'track')
            rows = collect_track_files(root.iterdir())
            (first, a), (last, b) = plan_mux(rows, folder).outputs
            self.assertEqual((first.name, last.name), ('EP01.mkv', 'EP02.mkv'))
            self.assertEqual([(r.kind, r.language) for r in a],
                             [('video', ''), ('subtitles', 'jpn'), ('chapters', '')])
            self.assertEqual([(r.kind, r.language, r.delay) for r in b], [
                ('video', '', 0), ('audio', 'eng', -32), ('subtitles', 'zh-Hans', 0), ('chapters', '', 0),
            ])
            self.assertTrue(b[2].forced)
            with self.assertRaises(ValueError):
                plan_mux(rows + [replace(a[0], output='../escape')], folder)
            last.write_bytes(b'keep')
            with self.assertRaises(FileExistsError):
                plan_mux(rows, folder)
            self.assertFalse(first.exists())
            self.assertEqual(last.read_bytes(), b'keep')


class RemuxWorkflowTests(unittest.TestCase):
    def test_volume_title_and_cover_use_the_same_language_and_ignore_corrupt_images(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'Concert' / 'DISC1'
            folder = root / 'BDMV' / 'META' / 'DL'
            folder.mkdir(parents=True)
            self.assertEqual(read_metadata(root).preferred().text, 'Concert DISC1')
            for lang, names in (('jpn', ['small.png', 'large.jpg', 'broken.jpg']), ('eng', ['en.png'])):
                images = ''.join(f'<thumbnail href="./{name}"/>' for name in names)
                (folder / f'bdmt_{lang}.xml').write_text(
                    f'<discinfo><title><name>{lang}\nversion</name></title>{images}</discinfo>', encoding='utf-8')
            (folder / 'broken.jpg').write_bytes(bytes(4000))
            for name, width in [('small.png', 40), ('large.jpg', 64), ('en.png', 80), ('unrelated.jpg', 120)]:
                Image.new('RGB', (width, 40)).save(folder / name)
            metadata = read_metadata(root, 'ja')
            self.assertEqual(metadata.preferred().text, 'jpn version')
            self.assertEqual(Path(metadata.artwork(metadata.preferred()).path).name, 'large.jpg')
            self.assertEqual(metadata.artwork(metadata.preferred('eng')).format, 'PNG')
            self.assertEqual(len(metadata.covers), 4)
            self.assertEqual(metadata.preferred('jpn', 'folder').text, 'DISC1')
            self.assertIsNone(metadata.artwork(metadata.preferred(), 'none'))
            local = root / 'cover.png'
            Image.new('RGB', (32, 18)).save(local)
            metadata = read_metadata(root, 'ja')
            self.assertEqual(metadata.artwork(metadata.preferred(), 'external').path, str(local))
            self.assertEqual(metadata.artwork(metadata.preferred(), 'disc').size, (64, 40))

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
                    timeline=SimpleNamespace(marks=[]),
                )
                for clip, _ in clips:
                    (stream / f'{clip}.m2ts').write_bytes(b'\0' * 1000)

            def selected(navigation, mode='movie'):
                candidates = BluraySubtitle.playlist_candidates(str(root), False, navigation, chapters, None)
                by_name = {Path(path).stem: chapter for path, chapter in chapters.items()}
                _, paths = plan_disc(lambda _: 'Film', str(root), by_name, navigation, candidates, mode, 1440, None)
                return [Path(path).stem for path in paths]

            self.assertEqual(selected(Navigation()), ['00001', '00003'])
            self.assertEqual(selected(Navigation(), 'series'), ['00001'])

            # A localized picture branch can be larger than the menu's
            # default feature. A genuinely longer cut should still survive.
            (root / 'BDMV/index.bdmv').write_bytes(
                b'INDX0200' + (78).to_bytes(4, 'big') + bytes(82) + b'\x80' + bytes(5) + b'00000' + bytes(3))
            menu = root / 'BDMV/JAR/03001'
            menu.mkdir(parents=True)

            def feature(suffix, number):
                name = b'FPL_MainFeature' + suffix
                return len(name).to_bytes(2, 'big') + name + struct.pack('>HIH2s', 0, number, 2, b'2D')

            (menu / 'bluray_project.bin').write_bytes(
                feature(b'', 5) + feature(b'_fra', 1) + feature(b'_Narrative', 2)
                + feature(b'_spa', 4) + feature(b'_ita', 4))
            navigation = read_navigation(root / 'BDMV')
            self.assertEqual(navigation.feature, '00005')
            self.assertEqual(dict(navigation.picture_languages), {'00001': 'fra'})
            self.assertEqual(selected(navigation), ['00005', '00003'])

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
            output_folder=str(root / 'Output' / 'Custom'),
            configuration=configuration,
            selected_mpls=tuple(selected_mpls),
            sp_entries=(),
            episode_output_names=tuple(output_names),
            episode_subtitle_languages=tuple('eng' for _ in configuration),
        )

    def test_parameter_segments_use_selected_slots_and_rebase_ordered_chapters(self):
        timeline = PlaylistTimeline(SimpleNamespace(in_out_time=[(str(i), 0, 45000) for i in range(4)], mark_info={}))
        pcm = dict(codec_type='audio', codec_name='pcm_bluray', stream_type=128, language='jpn', SampleRate=4)
        audio = dict(_mpls_incompatible_fields=('SampleRate',), _mpls_append_compatible=False, language='eng',
                     _mpls_occurrences=(pcm, dict(pcm, pid=4353), dict(pcm, SampleRate=1), pcm))
        video = dict(type='video', codec_name='h264', language='und')
        source = Source('show.mpls', (video, audio), 45000, 315000)
        job = DiscJob((source,), 'show.mkv', ((0, 'First'), (180000, 'Second')))
        request = self._request(Path('.'), {}, [], [])
        jobs = {job.output: job}
        with patch('src.runtime.disc_editions.Chapter', return_value=SimpleNamespace(timeline=timeline)), \
                patch('src.runtime.disc_editions.require_tool_path'):
            plan = plan_editions(request, jobs, {}, None)[job.output]
            self.assertEqual(plan.segments, ('show.segments.01.mkv', 'show.segments.02.mkv'))
            self.assertEqual([(p.sources[0].start, p.sources[0].end) for p in plan.jobs],
                             [(45000, 180000), (180000, 270000), (270000, 315000)])
            self.assertTrue(all(p.sources[0].slots[1]['_mpls_append_compatible'] for p in plan.jobs))
            self.assertEqual(plan.editions[0].duration, 3 * NS)
            doc = ordered_document(plan.editions, {'0': (0, ''), '1': (0, 'ab' * 16), '2': (0, 'cd' * 16)})
            names = [(time_ns(n.findtext('ChapterTimeStart')), n.findtext('ChapterDisplay/ChapterString'))
                     for n in chapter_tree(doc).findall('EditionEntry/ChapterAtom') if n.find('ChapterDisplay') is not None]
            self.assertEqual(names, [(0, 'First'), (NS // 2, 'Second')])
            for stable in (replace(source, slots=(video,)), replace(source, end=180000)):
                single = {job.output: replace(job, sources=(stable,))}
                self.assertFalse(plan_editions(request, single, {}, None))
            with self.assertRaisesRegex(ValueError, 'Duplicate output path'):
                plan_editions(request, {job.output: job, plan.segments[0]: DiscJob((), plan.segments[0])}, {}, None)

    def test_edition_plan_shares_subranges_and_reuses_another_alternates_scene(self):
        def chapter(*ranges):
            source = SimpleNamespace(in_out_time=[(clip, a * 45000, b * 45000) for clip, a, b in ranges],
                                     mark_info={0: [ranges[0][1] * 45000]})
            return SimpleNamespace(timeline=PlaylistTimeline(source), angle_count=1)

        chapters = {
            'a.mpls': chapter(('one', 5, 25)),
            'b.mpls': chapter(('two', 0, 3), ('one', 13, 20)),
            'c.mpls': chapter(('two', 0, 3), ('one', 13, 17), ('three', 1, 4)),
        }
        def slot(count):
            return dict(pid=4113, type='video', codec_name='h264', _mpls_bucket='PrimaryVideoStreamEntries',
                        _mpls_pid_by_play_item=(4113,) * count)

        main = Version('a.mpls', 450000, 1350000, 'Main')
        group = DiscEditions(main, (Version('b.mpls', 0, 900000, 'NC'), Version('c.mpls', 0, 900000, 'Dub')), True)
        job = DiscJob((Source(main.path, (slot(1),), main.start, main.end),), 'Episode.mkv',
                      ((0, 'Opening'), (450000, 'Act 1')))
        with patch('src.runtime.disc_editions.Chapter', side_effect=chapters.__getitem__):
            plan = plan_group(job, group, lambda path: [slot(3)])
            with self.assertRaises(ValueError):
                plan_group(job, replace(group, others=(replace(group.others[0], path='other/b.mpls'),)),
                           lambda path: [slot(3)])
        self.assertEqual([(j.sources[0].start, j.sources[0].end) for j in plan.jobs],
                         [(450000, 1350000), (0, 270000), (630000, 900000)])
        self.assertEqual(plan.editions[2].spans, (Span('1', 0, 3 * NS), Span('0', 3 * NS, 7 * NS),
                                                  Span('2', 0, 3 * NS)))
        uid = 'ab' * 16
        doc = ordered_document(plan.editions, {'0': (0, ''), '1': (0, uid), '2': (3 * NS, uid)})
        main_file = SimpleNamespace(segment_uid='cc' * 16, signature=(1, 1), duration=10)
        other_file = SimpleNamespace(segment_uid=uid, signature=(2, 1), duration=6)
        files = {'main.mkv': main_file, 'moved.mkv': other_file}
        inputs = {'main.mkv': chapter_tree(doc)}
        read = edition_input('main.mkv', inputs, files)
        self.assertEqual(read.current.name, 'Main')
        self.assertEqual([e.duration for e in read.editions], [10 * NS] * 3)
        self.assertEqual(read.editions[2].spans[-1], Span('moved.mkv', 3 * NS, 6 * NS))
        self.assertEqual(len(chapter_tree(read.editions[2].chapters)[0]), 1)
        self.assertIn('Act 1', read.current.chapters)
        for ambiguous in ({'main.mkv': main_file}, dict(files, duplicate=other_file)):
            with self.assertRaises(ValueError):
                edition_input('main.mkv', inputs, ambiguous)

    def test_shared_subtitle_covers_the_splice_once_and_rejects_reordered_scenes(self):
        main = Edition(0, 'Main', True, (Span('main', 0, 3 * NS),), '')
        other = Edition(1, 'Other', False, (Span('main', 0, NS), Span('alternate', 0, NS),
                                            Span('main', 2 * NS, 3 * NS)), '')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = root / 'source.srt'
            original.write_text('1\n00:00:00,800 --> 00:00:02,200\nAcross\n', encoding='utf-8')
            sub = EditionSubtitles(str(original), 'soft', (main, other), threading.Event())
            projected = Path(sub.render(root, {'main': 0, 'alternate': 4 * NS})).read_text(encoding='utf-8-sig')
            self.assertEqual([line for line in projected.splitlines() if '-->' in line], [
                '00:00:00,800 --> 00:00:01,000', '00:00:01,000 --> 00:00:02,000',
                '00:00:02,000 --> 00:00:02,200', '00:00:04,000 --> 00:00:05,000',
            ])
            reversed_cut = replace(other, spans=other.spans[::-1])
            with self.assertRaises(ValueError):
                EditionSubtitles(str(original), 'soft', (main, reversed_cut), threading.Event())

    def test_ordered_reentry_includes_the_rounded_keyframe_without_changing_duration(self):
        cut = 2 * NS + 300_000
        edition = Edition(0, 'Shared', True, (Span('bank', cut, cut + NS),), '')
        doc = ordered_document((edition,), {'bank': (0, '')}, clocks={'bank': (0, 1_000_000)})
        atom = chapter_tree(doc).find('EditionEntry/ChapterAtom')
        self.assertEqual(atom.findtext('ChapterTimeStart'), '00:00:02.000')
        self.assertEqual(atom.findtext('ChapterTimeEnd'), '00:00:03.000')

    def test_multi_angle_plan_keeps_the_chosen_default_and_reuses_the_middle(self):
        def angle(number):
            items = [(f'in{number}', 0, 90000), ('common', 0, 180000), (f'out{number}', 0, 90000)]
            timeline = PlaylistTimeline(SimpleNamespace(in_out_time=items, mark_info={}))
            return SimpleNamespace(timeline=timeline, angle_count=2, for_angle=angle)

        slot = dict(type='video', _mpls_bucket='PrimaryVideoStreamEntries', _mpls_pid_by_play_item=(4113,) * 3)
        main = Version('movie.mpls', 90000, 630000, 'Second', 2)
        source = Source(main.path, (slot,), main.start, main.end, angle=2)
        versions = DiscEditions(main, (replace(main, angle=1, name='First'),))
        with patch('src.runtime.disc_editions.Chapter', return_value=angle(1)):
            plan = plan_group(DiscJob((source,), 'Movie.mkv'), versions, None)
            self.assertEqual([(job.sources[0].angle, job.sources[0].start, job.sources[0].end)
                              for job in plan.jobs], [(2, 90000, 630000), (1, 90000, 180000), (1, 540000, 630000)])
            self.assertTrue(plan.editions[0].default)
            self.assertEqual(plan.editions[1].spans, (Span('1', 0, NS), Span('0', NS, 5 * NS), Span('2', 0, NS)))
            with self.assertRaises(ValueError):
                plan_group(DiscJob((replace(source, angle=1),), 'Movie.mkv'), versions, None)

    def test_equal_duration_alone_cannot_move_a_commentary_to_another_cut(self):
        main = Version('series.mpls', 900000, 9900000, 'Main')
        episode = Version('alternate.mpls', 0, 9000000, 'Alternate')
        first = PlaylistTimeline(SimpleNamespace(in_out_time=[('previous', 0, 450000), ('episode', 0, 4500000)],
                                                 mark_info={1: [0, 450000, 4050000]}))
        def alternate(offset=0, mark=450000):
            return PlaylistTimeline(SimpleNamespace(
                in_out_time=[('new', 0, 450000), ('episode', 450000 + offset, 4050000 + offset),
                             ('credits', 0, 450000)], mark_info={0: [0], 1: [mark], 2: [0]}))
        self.assertTrue(aligned_episode(main, first, episode, alternate()))
        self.assertFalse(aligned_episode(main, first, episode, alternate(offset=4500, mark=454500)))
        self.assertFalse(aligned_episode(main, first, episode, alternate(mark=454500)))
        self.assertFalse(aligned_episode(main, first, replace(episode, end=8900000), alternate()))

    def test_commentary_follows_the_original_samples_and_refuses_a_different_program(self):
        import numpy as np
        import soundfile
        from src.runtime.disc_editions import _commentary_part

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def audio(name, data, order):
                path = root / (name + '.w64')
                soundfile.write(path, data, 48000, format='W64', subtype='PCM_16')
                piece = Piece(str(path), 0, len(data) * 90 // 48, samples=len(data), sample_rate=48000)
                return Track('audio', 'pcm_bluray', 'jpn', (piece,), order=order)

            program = np.arange(96000, dtype='int16')
            commentary = np.flip(program).copy()
            main = DiscMedia((audio('A', program, 1), audio('B', commentary, 2)), 180000)
            source = Source('alternate.mpls', (), 45000, 135000)
            alt = DiscMedia((audio('alt', program[24000:72000], 1),), 90000)
            result = _commentary_part(source, main, alt, ({'order': 2},), root, None)
            actual, rate = soundfile.read(result.tracks[1].pieces[0].path, dtype='int16')
            self.assertEqual(rate, 48000)
            np.testing.assert_array_equal(actual, commentary[24000:72000])
            with self.assertRaises(ValueError):
                _commentary_part(replace(source, start=45090, end=135090), main, alt, ({'order': 2},), root, None)

    def test_shared_pid_and_not_slot_order_selects_the_correct_dub(self):
        def audio(*pids):
            return dict(codec_name='ac3', _mpls_bucket='PrimaryAudioStreamEntries', _mpls_pid_by_play_item=pids)
        first, second = audio(10, 4, 20), audio(20, 3, 10)
        self.assertEqual(match_tracks([first], [first, second], [(0, 2, 100), (2, 0, 200)]), [second])
        self.assertEqual(match_tracks([first], [first], [(0, 2, 100)]), [None])
        self.assertEqual(match_tracks([first], [first, first], [(0, 0, 100)]), [None])

    def test_linked_files_are_reserved_with_their_owning_row_before_muxing(self):
        with tempfile.TemporaryDirectory() as folder:
            request = self._request(Path(folder), {4: {}}, [], ['Movie.mkv'])
            group = DiscEditions(Version('a.mpls', 0, 100, 'A'), (Version('b.mpls', 0, 100, 'B'),), True)
            request = replace(request, editions={4: group})
            planned = set()
            reserve_remux_outputs(request, planned)
            with self.assertRaises(ValueError):
                reserve_remux_outputs(replace(request, editions=None, episode_output_names=('Movie.segments.mkv',)),
                                      planned)
            with self.assertRaises(ValueError):
                reserve_remux_outputs(replace(request, demux=True), set())
            with self.assertRaises(ValueError):
                reserve_remux_outputs(replace(request, editions={0: group}), set())
            self.assertFalse(Path(request.output_folder).exists())

    def test_linked_output_rolls_back_only_the_new_companion_on_a_late_conflict(self):
        from src.runtime.disc_editions import _publish

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            main, extra = root / 'Movie.mkv', root / 'Movie.segments.mkv'
            candidate, scenes = root / 'ready.mkv', root / 'scenes.mkv'
            candidate.write_bytes(b'main')
            scenes.write_bytes(b'scenes')
            main.write_bytes(b'preserve')
            with self.assertRaises(FileExistsError):
                _publish([(scenes, extra), (candidate, main)], None)
            self.assertFalse(extra.exists())
            self.assertEqual(main.read_bytes(), b'preserve')
            self.assertEqual(scenes.read_bytes(), b'scenes')
            self.assertEqual(candidate.read_bytes(), b'main')

    def test_mp4_and_fallback_names_are_exclusive_across_discs(self):
        with tempfile.TemporaryDirectory() as folder:
            request = self._request(Path(folder), {0: {}}, [], ['Movie.mp4'])
            planned = set()
            reserve_remux_outputs(request, planned)
            for name in ('Movie.mp4', 'Movie.mkv'):
                with self.assertRaises(ValueError):
                    reserve_remux_outputs(replace(request, episode_output_names=(name,)), planned)
            with self.assertRaises(ValueError):
                reserve_remux_outputs(replace(request, save_audio_gaps=True), {
                    os.path.normcase(str(Path(request.output_folder) / 'Movie.mkv.audio-gaps.json'))
                })
            self.assertFalse(Path(request.output_folder).exists())

    def test_verification_precedes_publication_and_never_masks_cancellation_or_collision(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'output.mp4'
            candidate = path.with_name('temporary.mp4')
            candidate.write_bytes(b'candidate')
            cancel = threading.Event()
            reason = mp4.attempt(lambda: candidate, path, cancel, Mock(side_effect=ValueError('bad timing')))
            self.assertIn('bad timing', reason)
            self.assertFalse(path.exists())
            with self.assertRaises(TaskCancelled):
                mp4.attempt(Mock(side_effect=TaskCancelled()), path, cancel)
            fallback = path.with_suffix('.mkv')
            fallback.write_bytes(b'keep')
            with self.assertRaises(FileExistsError):
                mp4.attempt(lambda: candidate, path, cancel)
            self.assertEqual(fallback.read_bytes(), b'keep')
            fallback.unlink()
            self.assertFalse(mp4.attempt(lambda: candidate, path, cancel))
            self.assertEqual(path.read_bytes(), b'candidate')

    def test_field_clock_needs_both_field_order_and_a_complete_paired_grid(self):
        stream = {'codec_name': 'h264', 'time_base': '1/100000', 'field_order': 'tt'}
        def timing(positions, count):
            data = ''.join(f'{round(x * 1001 * 100000 / 60000)}\n' for x in positions)
            with patch.object(mp4, '_command', return_value=data):
                return mp4._timing('source.mkv', stream, '30000/1001', count, None)

        self.assertEqual(timing([0, 1, 4, 5, 2, 3], 3), (60000, 1001, 2, 6))
        self.assertEqual(timing([0, 4, 2], 3), (30000, 1001, 1, 3))
        for invalid in ([0, 1, 4, 5, 2, 2], [0, 1, 2, 4, 3, 5], [0, 1, 2, 3, 6, 7]):
            with self.assertRaises(ValueError):
                timing(invalid, 3)
        stream['field_order'] = 'progressive'
        with self.assertRaises(ValueError):
            timing(range(6), 3)

    def test_mp4_keeps_unsupported_tracks_and_chapter_structures_in_mkv(self):
        self.assertFalse(mp4.incompatibility(video='hevc', audio=['truehd', 'flac']))
        for selection in (dict(subtitles=True), dict(attachments=True), dict(videos=2), dict(stereo=True),
                          dict(gaps=True), dict(audio=['aac', 'opus']), dict(video='vc1')):
            self.assertTrue(mp4.incompatibility(**selection))
        for atom in ('<ChapterAtom/>', '<ChapterDisplay/><ChapterDisplay/>', '<ChapterFlagHidden>1</ChapterFlagHidden>'):
            self.assertFalse(mp4.simple_chapters(
                f'<Chapters><EditionEntry><ChapterAtom>{atom}</ChapterAtom></EditionEntry></Chapters>'))

    def test_another_disc_cannot_claim_a_main_or_sp_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = self._request(root, {0: {}}, [], ['Movie'])
            extra = SpEntry(1, str(root), '00001.mpls', (), '', '', 'SPs/Clip.mkv', True)
            first = replace(first, sp_entries=(extra,))
            planned = set()
            reserve_remux_outputs(first, planned)
            second = replace(first, bdmv_path=str(root / 'Other'))
            with self.assertRaisesRegex(ValueError, 'Movie.mkv'):
                reserve_remux_outputs(second, planned)
            with self.assertRaisesRegex(ValueError, 'Clip.mkv'):
                reserve_remux_outputs(replace(second, episode_output_names=('Other',)), planned)
            self.assertEqual(list(root.iterdir()), [])

    def test_disc_failures_are_local_and_cancel_stops_the_queue(self):
        from src.runtime.gui_runtime_classes.media_worker import MediaWorker

        requests = tuple(self._request(Path(name), {}, [], []) for name in ('A', 'B', 'C', 'D'))
        completed = []

        def remux(service, request, cancel_event):
            if request is requests[0]:
                raise OSError('read failure')
            if request is requests[2]:
                cancel_event.set()
                raise TaskCancelled()
            completed.append(request.bdmv_path)
            service.remux_warnings = ['second warning']

        worker = MediaWorker(requests)
        with patch.object(BluraySubtitle, 'episodes_remux', remux):
            worker.run()
        self.assertEqual(completed, [requests[1].bdmv_path])
        self.assertTrue(worker.canceled)
        self.assertTrue(worker.errors)
        self.assertEqual(len(worker.messages), 2)
        for message, request, reason in zip(worker.messages, requests, ('read failure', 'second warning')):
            self.assertIn(request.bdmv_path, message)
            self.assertIn(reason, message)

    def _playlist_request(self, root: Path, names: list[str]) -> RemuxRequest:
        (root / 'Output').mkdir()
        folder = root / 'Disc'
        playlists = folder / 'BDMV' / 'PLAYLIST'
        playlists.mkdir(parents=True)
        selected = []
        configuration = {}
        for row in range(len(names)):
            path = playlists / f'{row + 1:05d}.mpls'
            path.write_bytes(b'mpls')
            stem = str(path.with_suffix(''))
            selected.append((str(folder), stem))
            configuration[row] = dict(folder=str(folder), selected_mpls=stem, bdmv_index=1)
        self.enterContext(patch.object(remux_service_module, 'Chapter', return_value=SimpleNamespace(
            timeline=SimpleNamespace(duration=90000, marks=())
        )))
        return self._request(root, configuration, selected, names)

    def test_same_disc_main_playlists_each_get_one_job_in_selected_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request = self._playlist_request(root, ['First.mka', 'Second.mkv'])
            first, second = (path + '.mpls' for _, path in request.selected_mpls)
            request = replace(
                request,
                track_selection_config={
                    f'main::{first}': {'video': [], 'audio': ['1']},
                    f'main::{second}': {'audio': []},
                },
                track_language_config={f'main::{first}': {'1': 'jpn'}},
            )
            track = dict(index='1', pid=1, codec_type='audio', language='eng',
                         _mpls_bucket='PrimaryAudioStreamEntries', _mpls_slot_index=0)
            service = BluraySubtitle(str(root), disc_folders=[])
            with patch.object(BluraySubtitle, '_mpls_track_streams', return_value=[track]):
                destination, jobs = service._prepare_remux_main_jobs(request)

            self.assertEqual(Path(destination), root / 'Output' / 'Custom')
            self.assertEqual([job.mpls_path for job in jobs], [first, second])
            self.assertEqual([job.configuration_keys for job in jobs], [(0,), (1,)])
            self.assertEqual([job.final_outputs for job in jobs], [
                (str(Path(destination) / name),) for name in request.episode_output_names
            ])
            self.assertEqual([job.track_language_overrides for job in jobs], [(('1', 'jpn'),), ()])

    def test_existing_or_duplicate_outputs_abort_during_planning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request = self._playlist_request(root, ['First.mkv', 'Second.mkv'])
            service = BluraySubtitle(str(root), disc_folders=[])
            self.enterContext(patch.object(BluraySubtitle, '_mpls_track_streams', return_value=[]))
            with self.assertRaisesRegex(ValueError, 'Duplicate output path'):
                service._prepare_remux_main_jobs(replace(request, episode_output_names=('Same.mkv', 'Same.mkv')))

            existing_path = Path(request.output_folder) / 'First.mkv'
            existing_path.parent.mkdir(parents=True)
            existing_path.write_bytes(b'existing')
            with self.assertRaisesRegex(FileExistsError, 'Output file already exists'):
                service._prepare_remux_main_jobs(request)
            self.assertEqual(existing_path.read_bytes(), b'existing')

    def test_invalid_chapter_range_fails_before_output_directory_creation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request = self._playlist_request(root, ['Episode.mkv'])
            service = BluraySubtitle(str(root), disc_folders=[])
            for end in (4, 3):
                with self.subTest(end=end), self.assertRaisesRegex(ValueError, 'End chapter must be greater'):
                    configuration = {0: dict(request.configuration[0], start_at_chapter=4, end_at_chapter=end)}
                    service._prepare_remux_main_jobs(replace(request, configuration=configuration))
            self.assertFalse(Path(request.output_folder).exists())


class DemuxTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = Mock(allow_partial_missing_non_video_tracks=False)
        self.enterContext(patch('src.runtime.disc_demux.require_tool_path', return_value='tsmuxer'))
        self.reader = DiscDemuxer(self.service, None)
        self.video = {'type': 'video', 'codec_name': 'h264', 'pid': 4113,
                      '_mpls_bucket': 'PrimaryVideoStreamEntries', '_mpls_slot_index': 0}
        self.audio = {'type': 'audio', 'codec_name': 'ac3', 'pid': 4352,
                      '_mpls_bucket': 'PrimaryAudioStreamEntries', '_mpls_slot_index': 1,
                      '_mpls_occurrences': ({'pid': 4352}, {'pid': 4352}, None, {'pid': 4353})}
        self.source = Source('movie.mpls', (self.video, self.audio), 0, 360000)
        self.attempts = []
        self.fail = set()
        self.command = self.enterContext(patch('src.runtime.disc_demux.run_command_with_progress',
                                               side_effect=self.demux))

    def demux(self, command, **kwargs):
        _, meta, target = command
        options, *tracks = Path(meta).read_text(encoding='utf-8').splitlines()
        intervals = next(x.split('=')[1] for x in options.split() if x.startswith('--playlist-ranges='))
        selectors = [next(f[4:] for f in line.split(', ') if f.startswith('stn=')) for line in tracks]
        self.attempts.append((intervals, selectors))
        ranges = []
        failed = False
        for interval in intervals.split(','):
            start, end = map(int, interval.split(':'))
            origin = start - 9000 if 'video:1' in selectors else start
            entries = []
            for selector in selectors:
                video = selector == 'video:1'
                parts = []
                spans = [(start, end)] if video or end - start < 360000 else [
                    (start, start + 180000), (start + 270000, end)]
                for a, b in spans:
                    path = Path(target) / f'{len(ranges)}-{len(entries)}-{len(parts)}'
                    if (selector, a, b) in self.fail:
                        failed = True
                        parts.append(dict(status='failed', error='missing', failedPid=4352,
                                          failedPlayItem=b // 90000 - 1, occurrences=[
                            dict(start=i, end=i + 90000, playItem=i // 90000, pid=4352, source=f'{i}.m2ts')
                            for i in range(a, b, 90000)
                        ]))
                        continue
                    occ = {'pid': 4113, 'start': a, 'end': b, 'in': a + 45000, 'clipStart': 45000,
                           'source': '00001.m2ts', 'frameRateIndex': 1}
                    path.write_bytes(b'data')
                    parts.append(dict(path=str(path), occurrences=[occ], start=a, end=b, status='success', bytes=4,
                                      codec='V_MPEG4/ISO/AVC' if video else 'A_AC3',
                                      fileOffset=0 if video else a - origin + 180,
                                      samples=0 if video else (b - a) * 48000 // 90000,
                                      sampleRate=0 if video else 48000,
                                      recoveredUnits=0, repairedUnits=0, paddedUnits=int(not video), unfilledUnits=0))
                entries.append(dict(selector=selector, status='success' if video else 'partial',
                                    parts=parts, gaps=[] if video else [{'start': 180000, 'end': 270000}]))
            ranges.append(dict(start=start, end=end, outputStart=origin, tracks=entries))
        (Path(target) / 'result.json').write_text(json.dumps(
            dict(format=1, source=self.source.path, timeBase=90000, ranges=ranges)), encoding='utf-8')
        return SimpleNamespace(returncode=2 if failed else 0, stdout='', stderr='')

    def test_backup_report_identifies_the_physical_playlist_only(self):
        logical = self.source
        backup = str(self.root / 'BDMV/BACKUP/PLAYLIST/00001.mpls')
        self.video.update(_mpls_source_path=logical.path, _mpls_backup_path=backup)
        self.source = replace(logical, path=backup)
        self.reader.extract_ranges((logical,), self.root / 'backup')
        lines = (self.root / 'backup/input.meta').read_text(encoding='utf-8').splitlines()
        self.assertTrue(all(f'"{backup}"' in line for line in lines[1:]))
        self.source = logical
        with self.assertRaises(DemuxError):
            self.reader.extract_ranges((logical,), self.root / 'mismatch')

    def test_ranges_keep_slot_identity_and_align_gaps_to_video_preroll(self):
        second = replace(self.source, start=360000, end=720000)
        results = self.reader.extract_ranges((self.source, second), self.root / 'batch')
        self.assertEqual(self.attempts, [('0:360000,360000:720000', ['video:1', 'audio:2'])])
        for media in results:
            self.assertEqual(media.shift, 9000)
            clip, pid = media.video_clips[0]
            self.assertEqual((clip.start, clip.end, pid), (0, 360000, 4113))
            self.assertEqual([(p.timeline_start, p.end) for p in media.tracks[1].pieces],
                             [(180, 180000), (270180, 360000)])
            self.assertEqual(len(media.warnings), 1)
        self.assertNotEqual(results[0].video, results[1].video)

    def test_standalone_shortfall_excludes_initial_delay_and_unreliable_pcr_duration(self):
        source = Source('extra.m2ts', ({'type': 'audio', 'codec_name': 'ac3', 'pid': 4352},))

        def extract(command, **kwargs):
            folder = Path(command[-1])
            path = folder / 'track.ac3'
            path.write_bytes(b'data')
            part = dict(path=str(path), start=0, end=360000, status='success', bytes=4, codec='A_AC3',
                        fileOffset=45000, samples=samples, sampleRate=48000, channels=2,
                        recoveredUnits=0, repairedUnits=0, paddedUnits=0, unfilledUnits=0)
            row = dict(start=0, end=360000, outputStart=0, tracks=[dict(selector='4352', parts=[part])])
            report = dict(format=1, source=source.path, timeBase=90000, duration=360000,
                          durationEstimated=estimated, ranges=[row])
            (folder / 'result.json').write_text(json.dumps(report), encoding='utf-8')
            return SimpleNamespace(returncode=0)

        self.command.side_effect = extract
        for samples, estimated, warnings in ((168000, False, 0), (120000, False, 1), (120000, True, 0)):
            with self.subTest(samples=samples, estimated=estimated):
                media, = self.reader.extract_ranges((source,), self.root / f'{samples}-{estimated}')
                self.assertEqual(media.tracks[0].pieces[0].timeline_start, 45000)
                self.assertEqual(len(media.warnings), warnings)

    def test_error_log_ignores_success_and_separates_physical_sources_and_angles(self):
        from src.runtime.disc_errors import DiscErrorLog

        log = DiscErrorLog(self.root)
        report = dict(source='BACKUP/PLAYLIST/00001.mpls', issues=[],
                      ranges=[dict(start=0, end=90000, tracks=[dict(selector='video:1', status='success', parts=[])])])
        log.extraction(self.source.path, report)
        log.decoder(['copy.ac3'], '[warning] sample warning', 0)
        self.assertFalse(list(self.root.glob('disc-errors-*.log')))
        report['issues'].append(dict(kind='pidNotInPmt', playItem=0, pid=4352))
        for angle in (1, 1, 2):
            log.extraction(self.source.path, report, angle=angle)
        events = [json.loads(line) for line in log.path.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([(e['angle'], e['actualInput']) for e in events], [(1, report['source']), (2, report['source'])])

    def test_disc_log_reuses_audio_analysis_and_survives_failed_extraction(self):
        from src.runtime.disc_audio import prepare_audio

        source = replace(self.source, slots=(self.audio,), end=90000)
        reader = DiscDemuxer(self.service, None, log_folder=str(self.root))
        diagnostic = SimpleNamespace(returncode=0, stdout='SHA256=abcd',
                                     stderr='[truehd] [error] invalid frame\n[info] max_volume: -12 dB')
        with (
            patch('src.runtime.disc_audio.require_tool_path', side_effect=lambda key: key),
            patch('src.runtime.disc_audio.run_command', return_value=diagnostic) as check,
            patch('src.runtime.audio_conversion.run_command', return_value=diagnostic) as analysis,
        ):
            for label, clean, log in [('disabled', False, None), ('copy', False, reader.error_log),
                                      ('clean', True, reader.error_log)]:
                media, = (reader if log else self.reader).extract_ranges((source,), self.root / label)
                media = replace(media, tracks=(replace(media.tracks[0], channels=2),))
                result = prepare_audio(media, self.root, None, clean=clean, error_log=log)
                self.assertEqual(result.tracks, media.tracks)
            self.assertEqual((check.call_count, analysis.call_count), (1, 1))
        self.fail.add(('audio:2', 0, 90000))
        with self.assertRaises(DemuxError):
            reader.extract_ranges((source,), self.root / 'failed')
        path, = self.root.glob('disc-errors-*.log')
        events = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        self.assertFalse(any(e['kind'] in ('start', 'selection') for e in events))
        self.assertEqual([e['selector'] for e in events if e['kind'] == 'decoder'], ['audio:2', 'audio:2'])
        self.assertEqual((events[-1]['kind'], events[-1]['pidHex']), ('partError', '0x1100'))
        self.assertEqual(events[-1]['source'], '0.m2ts')

    def test_early_end_is_separate_from_internal_repair_and_extraction_loss(self):
        from src.runtime.disc_pipeline import _standalone

        source = replace(self.source, slots=(self.audio,), end=360000)
        reader = DiscDemuxer(self.service, None, log_folder=str(self.root))

        def extract(command, **kwargs):
            folder = Path(command[-1])
            path = folder / 'track.ac3'
            path.write_bytes(b'audio')
            clip = dict(playItem=1, source='00001.m2ts', pid=4352)
            event = dict(**clip, action='padded', start=90000, duration=2880, units=1)
            part = dict(path=str(path), start=0, end=270000, earlyEndTicks=90000, status='success',
                        bytes=5, codec='A_AC3', fileOffset=0, samples=144000, sampleRate=48000, channels=2,
                        recoveredUnits=0, repairedUnits=0, paddedUnits=1, unfilledUnits=0,
                        occurrences=[clip], audioEvents=[event])
            track = dict(selector='audio:2', status='partial', parts=[part], gaps=[dict(start=270000, end=360000)])
            report = dict(format=1, source=source.path, timeBase=90000, issues=[],
                          ranges=[dict(start=0, end=360000, outputStart=0, tracks=[track])])
            (folder / 'result.json').write_text(json.dumps(report), encoding='utf-8')
            return SimpleNamespace(returncode=0)

        self.command.side_effect = extract
        media, = reader.extract_ranges((source,), self.root / 'early')
        self.assertEqual(len(media.warnings), 2)
        output = self.root / 'output.ac3'
        _standalone(media, output, None)
        self.assertEqual(output.read_bytes(), b'audio')
        events = [json.loads(line) for line in reader.error_log.path.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([(e['kind'], e['seconds']) for e in events], [('audioRepair', 0.032)])
        self.assertEqual(media.tracks[0].early_end_ticks, 90000)

    def test_failed_track_only_retries_affected_occurrences(self):
        self.fail = {('audio:2', 0, 180000), ('audio:2', 90000, 180000)}
        with self.assertRaisesRegex(DemuxError, 'missing'):
            self.reader.extract_ranges((self.source,), self.root / 'strict')
        self.service.allow_partial_missing_non_video_tracks = True
        media, = self.reader.extract_ranges((self.source,), self.root / 'partial')
        self.assertEqual(self.attempts[-1], ('0:90000,90000:180000', ['audio:2']))
        self.assertEqual([(p.start, p.end) for p in media.tracks[1].pieces], [(0, 90000), (270000, 360000)])
        self.assertTrue(any('90000.m2ts' in w for w in media.warnings))
        self.fail.update({('audio:2', 0, 90000), ('audio:2', 270000, 360000)})
        with self.assertRaisesRegex(DemuxError, '4352'):
            self.reader.extract_ranges((self.source,), self.root / 'missing')
        self.fail = {('video:1', 0, 360000)}
        with self.assertRaisesRegex(DemuxError, 'missing'):
            self.reader.extract_ranges((self.source,), self.root / 'video')
