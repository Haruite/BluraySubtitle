"""Play-item intersections, manual intervals, and chapter-based splitting."""

import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from src.bdmv.chapter import Chapter, PlayInterval, PlaylistTimeline, PTS_HZ, chapter_play_item_file_ranges
from src.bdmv.clpi import CLPI
from src.bdmv.episodes import episode_plan
from src.bdmv.extra_content import ExtraContent, confirmed_trim
from src.bdmv.navigation import MenuTitle, _chapter_captions, _mark_target
from src.core.filenames import ChapterNames, chapter_title, episode_prefixes
from src.runtime.chapter_files import chapter_document, chapter_entries, plan_chapter_files, write_chapter_files
from src.runtime.disc_pipeline import plan_outputs
from src.runtime.remux import RemuxMainJob, main_windows
from src.runtime.sp import SpEntry, SpJob


def _timeline(seconds, marks):
    items = [(f'{i:05d}', 450000, 450000 + length * 45000) for i, length in enumerate(seconds)]
    return PlaylistTimeline(SimpleNamespace(in_out_time=items, mark_info={
        index: [(10 + mark) * 45000 for mark in times] for index, times in marks.items()
    }))


class ChapterTimelineTests(unittest.TestCase):
    def test_menu_jump_uses_raw_mark_ids_but_only_entries_become_chapters(self):
        items = [dict(ClipInformationFileName="00001", INTime=45000, OUTTime=495000, RefToSTCID=0, Angles=[])]
        marks = [dict(MarkType=kind, RefToPlayItemID=0, MarkTimeStamp=pts)
                 for kind, pts in ((1, 45000), (2, 90000), (1, 270000), (2, 270000))]
        chapter = Chapter("00008.mpls", header={"PlayList": {"PlayItems": items},
                                                "PlayListMark": {"PlayListMarks": marks}})

        def jump(number):
            button = {"commands": struct.pack(">III", 0x42c20000, 8, number)}
            return _mark_target(button, (), (), None, {"00008": chapter})

        self.assertEqual(chapter.timeline.marks, [0, 5 * PTS_HZ])
        self.assertEqual([n for n, _, _ in chapter.visible_marks()], [1, 2])
        self.assertEqual(chapter_entries(chapter.timeline, 0, 10 * PTS_HZ), ((0, ""), (5 * PTS_HZ, "")))
        self.assertIsNone(jump(1))
        self.assertEqual(jump(2), ("00008", 1))
        self.assertEqual(jump(3), ("00008", 1))
        self.assertIsNone(jump(4))

    def test_alternate_clip_clock_and_output_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "PLAYLIST" / "00001.mpls"
            path.parent.mkdir()
            # The fallback reader must preserve angle-specific STC ids even without a complete STN.
            data = bytearray(174)
            struct.pack_into(">4s4xII", data, 0, b"MPLS", 40, 140)
            struct.pack_into(">H", data, 46, 2)
            struct.pack_into(">H5s4xHBII", data, 50, 44, b"00001", 16, 0, 45000, 135000)
            struct.pack_into(">Bx5s4xB", data, 84, 2, b"00002", 7)
            struct.pack_into(">H5s4xHBII", data, 96, 32, b"00003", 0, 0, 0, 90000)
            struct.pack_into(">H", data, 144, 2)
            struct.pack_into(">BHI", data, 147, 1, 0, 45000)
            struct.pack_into(">BHI", data, 161, 2, 1, 0)
            path.write_bytes(data)
            clpi = root / "CLIPINF" / "00002.clpi"
            clpi.parent.mkdir()
            data = bytearray(120)
            struct.pack_into(">4s4xII", data, 0, b"HDMV", 64, 104)
            struct.pack_into(">IxBIBB", data, 64, 36, 1, 0, 2, 6)
            struct.pack_into(">HIII", data, 76, 4097, 0, 0, 90000)
            struct.pack_into(">HIII", data, 90, 4097, 1024, 45000, 135000)
            struct.pack_into(">I", data, 104, 2)
            clpi.write_bytes(data)
            chapter = Chapter(str(path))
            other = chapter.for_angle(2)
            self.assertEqual(chapter.mark_chapters, (0, None))
            self.assertEqual(list(chapter.angle_windows(2)), [(0, 2 * PTS_HZ)])
            self.assertEqual(other.timeline.items[0].stc, 7)
            self.assertEqual(other.timeline.items[1], chapter.timeline.items[1])
            self.assertEqual(other.for_angle(1).timeline.items, chapter.timeline.items)
            self.assertEqual(chapter_play_item_file_ranges(other)[0][-2:], (45000, 135000))
            self.assertEqual(other.clock_origins["00002", 7], -PTS_HZ)
            self.assertEqual(CLPI(clpi).packet_range(6), (0, 1024))
            with self.assertRaises(ValueError):
                chapter.for_angle(3)

            window = 0, 2 * PTS_HZ
            slots = (dict(type="video", codec_name="hevc", pid=4113, index="4113"),)
            main = RemuxMainJob((0,), 1, (window,), "", str(path), ("film.mkv",), slots, angle=2)
            entry = SpEntry.from_mapping(dict(mpls_file=path.name, chapter_window=window, angle=1))
            sp = SpJob(1, entry, str(path), "", "extra.mkv", "", slots, ())
            plans = plan_outputs([main], [sp])
            a, b = (job.sources[0] for job in plans.values())
            self.assertEqual((a.angle, b.angle), (2, 1))
            self.assertNotEqual(a.selection(), b.selection())

    def test_trim_both_edges_including_partial_items_with_cumulative_limit(self):
        timeline = _timeline([100, 10, 80, 10, 100], {})
        for lo, hi, expected in [
            (80, 220, (110, 190)), (79, 221, (100, 200)), (99, 201, (110, 190)),
            (110, 190, (110, 190)), (99, 120, (99, 120)), (0, 300, (0, 300)),
        ]:
            with self.subTest(lo=lo, hi=hi):
                self.assertEqual(timeline.trim_edges(lo * PTS_HZ, hi * PTS_HZ),
                                 tuple(t * PTS_HZ for t in expected))

    def test_output_trim_requires_contiguous_confirmed_cards_and_protects_the_feature(self):
        timeline = _timeline([12, 1300, 20, 6, 8], {0: [0], 1: [0]})
        full = (0, timeline.duration)
        logo = ExtraContent('Distributor logo', True)
        cards = {'00000': logo, '00003': ExtraContent('Copyright notice', True), '00004': logo}
        # Unidentified credits preceding two silent notices remain in the output.
        self.assertEqual(confirmed_trim(timeline, full, cards)[0], (0, 1332 * PTS_HZ))
        self.assertEqual(confirmed_trim(timeline, full, cards, True)[0], (12 * PTS_HZ, 1332 * PTS_HZ))
        self.assertEqual(confirmed_trim(timeline, full, {'00003': cards['00003']}), (full, ()))
        short = _timeline([29, 2, 29], {})
        self.assertEqual(confirmed_trim(short, (0, short.duration), {'00000': logo}, True)[0],
                         (0, short.duration))

    def test_trim_only_the_verified_lead_in_of_the_following_clip(self):
        timeline = _timeline([1422, 1422], {0: [0], 1: [1, 300]})
        second = timeline.items[1]
        bounds = timeline.chapter_range(1, 2)
        black = ExtraContent('Black screen', True)
        self.assertEqual(bounds[1], second.start + PTS_HZ)
        key = (second.stem, second.stc, second.source_in, PTS_HZ)
        self.assertEqual(confirmed_trim(timeline, bounds, {key: black})[0], (0, second.start))
        for other in ((second.stem, second.stc, second.source_in + 1, PTS_HZ),
                      (second.stem, second.stc, second.source_in, PTS_HZ // 2)):
            self.assertEqual(confirmed_trim(timeline, bounds, {other: black}), (bounds, ()))
        longer = timeline.chapter_range(1, 3)
        self.assertEqual(confirmed_trim(timeline, longer, {key: black}), (longer, ()))

    def test_episode_prefixes_follow_menu_numbers_and_skip_fractional_inserts(self):
        self.assertEqual(episode_prefixes(['25', '', '27', '27.5', '28'], mixed=False),
                         ['25', '26', '27', '27.5', '28'])
        self.assertEqual(episode_prefixes(['37', '39', '38'], mixed=False), ['37', '39', '38'])
        self.assertEqual(episode_prefixes(['25', '', '3.5', '4'], mixed=True), ['25', '02', '03.5', '04'])
        self.assertEqual(episode_prefixes(['', ''], mixed=False), ['1', '2'])

    def test_menu_jumps_keep_an_extended_episode_and_exclude_the_trailing_logo(self):
        timeline = _timeline([1440, 1440, 1440, 8], {0: [0, 90], 1: [0, 90], 2: [0, 90], 3: [7]})
        first = MenuTitle('00001', 'Premiere', 1, 5, 1, usable=False)
        last = MenuTitle('00001', 'Next', 5, 7, 2)
        plan = episode_plan(timeline, (last, first))
        self.assertEqual([(w.first, w.after, w.offset, w.seconds) for w in plan.windows],
                         [(1, 5, 0, 2880), (5, 8, 2880, 1440)])
        # An incomplete menu cannot override the three chapter-aligned items.
        self.assertEqual(episode_plan(timeline, (last,)).starts, (1, 3, 5))

    def test_menu_index_after_a_chaptered_logo_must_match_the_trim_boundary(self):
        lengths = [1400, 1400, 1400, 1800, 1400, 1750]
        timeline = _timeline([20, *lengths], {0: [0, 10], **{n: [0] for n in range(1, 7)}})
        titles = tuple(MenuTitle("00001", "Cut", i, i + 1) for i in range(3, 9))
        plan = episode_plan(timeline, titles)
        self.assertEqual(plan.starts, (1, 4, 5, 6, 7, 8))
        self.assertEqual([w.seconds for w in plan.windows], lengths)
        self.assertIsNone(episode_plan(timeline, titles[1:]))

    def test_short_episodes_require_supported_chapter_boundaries(self):
        short = _timeline([672, 672, 8], {0: [0, 90], 1: [0, 90]})
        self.assertEqual(episode_plan(short, ()).seconds, 672)
        self.assertIsNone(episode_plan(_timeline([672, 672], {0: [0, 90], 1: [1, 90]}), ()))
        continuous = _timeline([1344], {0: [0, 90, 582, 672, 762, 1254]})
        self.assertEqual(episode_plan(continuous, ()).starts, (1, 4))
        # A single complete menu heading outweighs the recurring pattern.
        title = MenuTitle('00001', 'Special', 1, 7, 51)
        self.assertEqual(episode_plan(continuous, (title,)).starts, (1,))
        self.assertIsNone(episode_plan(_timeline([3600], {0: list(range(0, 3600, 300))}), ()))

    def test_adjustment_keeps_episode_count_and_rebases_chapters(self):
        timeline = _timeline([90, 90], {0: [0, 60], 1: [1, 45]})
        rows = [{'chapter_index': 1, 'end_at_chapter': 3}, {'chapter_index': 3, 'end_at_chapter': 5}]
        self.assertEqual(main_windows(timeline, rows, False), ((0, 91 * PTS_HZ), (91 * PTS_HZ, 180 * PTS_HZ)))
        rows[0].update(cut_start_pts=15 * PTS_HZ, cut_end_pts=90 * PTS_HZ)
        windows = main_windows(timeline, rows, False)
        self.assertEqual(windows, ((15 * PTS_HZ, 90 * PTS_HZ), (91 * PTS_HZ, 180 * PTS_HZ)))
        self.assertEqual(timeline.chapter_offsets(*windows[0]), [0, 45 * PTS_HZ])
        self.assertEqual(timeline.chapter_offsets(*windows[1]), [0, 44 * PTS_HZ])
        rows[0]['cut_end_pts'] = 92 * PTS_HZ
        with self.assertRaises(ValueError):
            main_windows(timeline, rows, False)

    def test_chapter_names_follow_source_clocks_and_survive_an_adjusted_cut(self):
        full = _timeline([120, 8], {0: [0, 60]})
        single = _timeline([60], {0: [0]})
        # The second song is a range of the same clip, ending two frames early.
        single.items[0] = PlayInterval('00000', 0, 60 * PTS_HZ - 6006, 70 * PTS_HZ)
        chapters = {'main': SimpleNamespace(timeline=full), 'song': SimpleNamespace(timeline=single)}
        titles = list(_chapter_captions(chapters, [], [MenuTitle('song', 'Part <2> & coda')]))
        names = {title.start: title.text for title in titles if title.playlist == 'main'}
        self.assertEqual(names, {2: 'Part <2> & coda'})
        cuts = chapter_entries(full, 62 * PTS_HZ, 120 * PTS_HZ, ChapterNames('{title}', names))
        self.assertEqual(cuts, ((0, 'Part <2> & coda'),))
        self.assertEqual(ET.fromstring(chapter_document(cuts, 'xml')).findtext('.//ChapterString'), names[2])
        self.assertIn('CHAPTER01NAME=Part <2> & coda', chapter_document(cuts, 'txt'))
        # Equal durations and positions on a different clip cannot establish a match.
        single.items[0] = PlayInterval('00001', 0, 60 * PTS_HZ, 70 * PTS_HZ)
        self.assertFalse(any(t.playlist == 'main' for t in _chapter_captions(chapters, [], [MenuTitle('song', 'Other')])))

    def test_chapter_template_restarts_per_output_and_preserves_manual_text(self):
        timeline = _timeline([120], {0: [0, 30, 60, 90]})
        names = ChapterNames('{index:02d} - {title}', {1: 'Introduction', 3: 'OP: A & B', 4: 'ED'},
                             {4: 'Edited {index}'})
        first = chapter_entries(timeline, 0, 60 * PTS_HZ, names)
        second = chapter_entries(timeline, 65 * PTS_HZ, 120 * PTS_HZ, names)
        self.assertEqual(first, ((0, '01 - Introduction'), (30 * PTS_HZ, '02')))
        self.assertEqual(second, ((0, '01 - OP: A & B'), (25 * PTS_HZ, 'Edited {index}')))
        self.assertIn('CHAPTER01NAME=01 - OP: A & B', chapter_document(second, 'txt'))
        self.assertEqual(ET.fromstring(chapter_document(second, 'xml')).findtext('.//ChapterString'), '01 - OP: A & B')
        self.assertFalse(chapter_entries(timeline, 30 * PTS_HZ, 60 * PTS_HZ, names, omit_empty=True))
        self.assertEqual(chapter_title('Chapter {index:02d}', 2, 'Opening'), 'Chapter 02')
        for invalid in ('{title.upper}', '{ep}', '{index:99999d}', '{title!r}', '{', ''):
            with self.assertRaises(ValueError):
                chapter_title(invalid, 1, 'Intro')

    def test_chapter_export_checks_the_batch_and_keeps_named_singletons(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            rows = [('01.mpls', ((0, ''),)), ('02.mpls', ((0, 'Overture'),))]
            target = root / 'Disc' / 'Chapters'
            plan = plan_chapter_files(folder, 'txt', rows, destination=target)
            self.assertFalse(target.exists())
            self.assertEqual(list(write_chapter_files(plan, 'txt')), [target / '02.txt'])
            with self.assertRaises(FileExistsError):
                plan_chapter_files(folder, 'txt', [('03.mpls', ((0, 'First'),)), *rows], destination=target)
            self.assertFalse((target / '03.txt').exists())
            with self.assertRaises(ValueError):
                plan_chapter_files(folder, 'xml', [('../outside.mkv', ((0, 'Part'),))], destination=target)

    def test_movie_chapter_bounds_limit_the_adjusted_window(self):
        timeline = _timeline([120], {0: [0, 30, 90]})
        row = dict(start_at_chapter=2, end_at_chapter=3)
        self.assertEqual(main_windows(timeline, [row], True), ((30 * PTS_HZ, 90 * PTS_HZ),))
        row["cut_end_pts"] = 91 * PTS_HZ
        with self.assertRaises(ValueError):
            main_windows(timeline, [row], True)

    def test_single_movie_window_is_not_widened_to_the_whole_playlist(self):
        timeline = _timeline([10, 100], {0: [0]})
        row = {'cut_start_pts': PTS_HZ * 10, 'cut_end_pts': PTS_HZ * 20}
        self.assertEqual(main_windows(timeline, [row], True)[0], (10 * PTS_HZ, 20 * PTS_HZ))


if __name__ == '__main__':
    unittest.main()
