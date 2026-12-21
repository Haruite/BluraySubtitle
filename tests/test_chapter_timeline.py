"""Play-item intersections, manual intervals, and chapter-based splitting."""

import unittest
from types import SimpleNamespace

from src.bdmv.chapter import PlaylistTimeline, PTS_HZ
from src.bdmv.episodes import episode_plan
from src.bdmv.navigation import MenuTitle
from src.runtime.remux import main_windows


def _timeline(seconds, marks):
    items = [(f'{i:05d}', 450000, 450000 + length * 45000) for i, length in enumerate(seconds)]
    return PlaylistTimeline(SimpleNamespace(in_out_time=items, mark_info={
        index: [(10 + mark) * 45000 for mark in times] for index, times in marks.items()
    }))


class ChapterTimelineTests(unittest.TestCase):
    def test_trim_both_edges_including_partial_items_with_cumulative_limit(self):
        timeline = _timeline([100, 10, 80, 10, 100], {})
        for lo, hi, expected in [
            (80, 220, (110, 190)), (79, 221, (100, 200)), (99, 201, (110, 190)),
            (110, 190, (110, 190)), (99, 120, (99, 120)), (0, 300, (0, 300)),
        ]:
            with self.subTest(lo=lo, hi=hi):
                self.assertEqual(timeline.trim_edges(lo * PTS_HZ, hi * PTS_HZ),
                                 tuple(t * PTS_HZ for t in expected))

    def test_menu_jumps_keep_an_extended_episode_and_exclude_the_trailing_logo(self):
        timeline = _timeline([1440, 1440, 1440, 8], {0: [0, 90], 1: [0, 90], 2: [0, 90], 3: [7]})
        first = MenuTitle('00001', 'Premiere', 1, 5, 1, usable=False)
        last = MenuTitle('00001', 'Next', 5, 7, 2)
        plan = episode_plan(timeline, (last, first))
        self.assertEqual([(w.first, w.after, w.offset, w.seconds) for w in plan.windows],
                         [(1, 5, 0, 2880), (5, 8, 2880, 1440)])
        # An incomplete menu cannot override the three chapter-aligned items.
        self.assertEqual(episode_plan(timeline, (last,)).starts, (1, 3, 5))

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
