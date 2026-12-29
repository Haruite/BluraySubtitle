"""Disc selection keeps playlist identity when embedded rows move."""

from dataclasses import replace
from types import SimpleNamespace
import os
import struct
import unittest

import numpy as np
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem, QToolButton

from src.bdmv.audio_roles import episode_commentary_window
from src.bdmv.chapter import PTS_HZ, PlaylistTimeline
from src.bdmv.closing_notice import _card_interval, _recording_group
from src.bdmv.disc import PlayItem, Stream, Track
from src.bdmv.extra_content import ExtraContent, extra_content, notice_label
from src.bdmv.menu_ocr import Line
from src.bdmv.menu_text import episode_tiles
from src.bdmv.menu_versions import credit_switch, replacement_episode
from src.bdmv.navigation import Navigation, _chapter_page, _choose_menu_branch, _grid_chapters, _linked_headings, _printed_chapters
from src.bdmv.selection import PlaylistCandidate, bonus_episode_paths, plan_disc, rank_playlists, series_identity
from src.bdmv.track_names import TrackName, playlist_track_names
from src.core.filenames import DiscBatchNames, FilenamePreferences
from src.core import BDMV_LABELS, ENCODE_SP_LABELS, MPLS_INFO_LABELS, REMUX_LABELS
from src.runtime.gui_runtime_classes.sp_table_items import SpSelectionItem
from src.runtime.gui_runtime_classes.disc_table_widget import DiscTableWidget
from src.runtime.gui_runtime_split.configuration_and_modes import ConfigurationModesMixin
from src.runtime.gui_runtime_split.output_and_tracks import OutputTracksMixin
from src.runtime.gui_runtime_split.remux_and_episode_layout import RemuxEpisodeLayoutMixin


class DiscSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_ova_requires_an_explicit_label_and_regular_episodes(self):
        mains = ["00042.mpls", "00043.mpls", "00073.mpls"]
        nav = Navigation(menu_labels=(("00073", "OVA"),))
        self.assertEqual(bonus_episode_paths(mains, nav), {"00073.mpls"})
        self.assertFalse(bonus_episode_paths(mains[-1:], nav))
        self.assertFalse(bonus_episode_paths(mains, Navigation()))
        scores = [PlaylistCandidate(path, 1200, {}, ticks, score)
                  for path, ticks, score in zip(mains, [100, 100, 40], [80, 100, 30])]
        ranking = rank_playlists(scores, replace(nav, feature="00042"))
        self.assertEqual((ranking.primary, ranking.candidates[0].name), ("00042", "00043"))
        self.assertEqual(rank_playlists(scores, replace(nav, feature="00073")).primary, "00043")

    def test_track_names_require_agreement_with_menu_and_stream(self):
        tracks = tuple(Track(f'A{index}', 4351 + index, Stream(0x81, 'eng', 3), ('00001',), None)
                       for index in range(1, 4))
        main = SimpleNamespace(name='00001', items=[SimpleNamespace(tracks=tracks, start=0, end=90000)])
        label = TrackName('English 2.0', 'Menu stream command', 95)
        nav = Navigation(track_buttons=(('', 'A1', label), ('', 'A2', replace(label, text='French 2.0')),
                                        ('', 'A3', label), ('', 'A3', replace(label, text='Commentary'))))
        names = playlist_track_names(nav, {main.name: main}, {main.name}, {})[main.name]
        self.assertTrue(names['A1'].accepted(95))
        self.assertFalse(names['A1'].accepted(96))
        self.assertFalse(names['A2'].accepted(0))
        self.assertFalse(names['A3'].accepted(0))

    def test_play_all_and_bonus_discs_can_be_as_long_as_films(self):
        def choose(title, lengths):
            chapter = SimpleNamespace(
                timeline=SimpleNamespace(marks=(0,)), get_total_time=lambda: sum(lengths),
                in_out_time=[(str(i), 0, length * 45000) for i, length in enumerate(lengths)],
                mark_info={0: [0]},
            )
            candidate = PlaylistCandidate.from_chapter("00001.mpls", chapter, 100, 1000)
            profile, mains = plan_disc(lambda _: title, "Disc", {"00001": chapter}, Navigation(feature="00001"),
                                       [candidate], "auto", 1440, None)
            return profile.kind, mains

        self.assertEqual(choose("Special Disc", [5760]), ("bonus", []))
        self.assertEqual(choose("Film", [5760]), ("movie", ["00001.mpls"]))
        self.assertEqual(choose("Show Vol.1", [1440] * 4), ("series", ["00001.mpls"]))

    def test_disc_notices_require_explicit_restrictions_or_a_rating_card(self):
        def classify(*lines, score=.99):
            return notice_label([Line(text, score, 0, 0, 0, 0) for text in lines])

        self.assertEqual(classify("Warning", "Unauthorized", "reproduction is prohibited."), "Copyright notice")
        self.assertEqual(classify("THIS MOTION PICTURE HAS BEEN RATED", "PG"), "Rating notice")
        self.assertEqual(classify("Copyright 2025", "Making of the film", "All rights reserved"), "")
        self.assertEqual(classify("Copyright Notice", score=.21), "")

    def test_warning_cards_require_evidence_across_the_entire_extra(self):
        heading = Line("WARNING!", .99, 30, 0, 220, 30)
        body = Line("?", .22, 30, 50, 240, 90)
        self.assertEqual(notice_label([heading, body], card=True), "Legal notice")
        self.assertFalse(notice_label([heading], card=True))
        self.assertFalse(notice_label([heading, body]))
        self.assertFalse(notice_label([replace(heading, text="Warning signs"), body], card=True))
        self.assertEqual(notice_label([replace(heading, text="Piracy is not a victimless crime.")], card=True),
                         "Copyright notice")
        clips = {"warning": ExtraContent("Copyright notice", True, "sample"),
                 "pad": ExtraContent("Black screen", True), "interview": ExtraContent(preview="interview")}
        self.assertEqual(extra_content([clips["pad"], clips["warning"]], startup=False, count=2), clips["warning"])
        self.assertFalse(extra_content([clips["warning"], clips["interview"]], startup=False, count=2).omit)

    def test_commentary_alignment_checks_the_entire_shared_cut(self):
        def timeline(first, last):
            return PlaylistTimeline(SimpleNamespace(
                in_out_time=[("00003", first * 45000, 120 * 45000), ("00005", 0, last * 45000)],
                mark_info={0: [first * 45000, 90 * 45000], 1: [0, 20 * 45000]},
            ))

        main, sp = timeline(0, 80), timeline(59, 58)
        bounds = 60 * PTS_HZ, main.duration
        self.assertEqual(episode_commentary_window(main, sp, *bounds), (PTS_HZ, sp.duration))
        self.assertEqual(episode_commentary_window(main, sp, bounds[0], bounds[1] - 25 * PTS_HZ),
                         (PTS_HZ, sp.duration - 3 * PTS_HZ))
        # A different last scene must stay standalone even when the main output ends before it.
        split = sp.duration - 3 * PTS_HZ
        last = sp.items[-1]
        sp.items[-1:] = [replace(last, end=split), replace(last, stem="00009", start=split)]
        self.assertIsNone(episode_commentary_window(main, sp, bounds[0], bounds[1] - 25 * PTS_HZ))
        sp = timeline(59, 58)
        for change in (dict(stem="00006"), dict(stc=1), dict(source_in=2)):
            sp.items[1] = replace(main.items[1], end=sp.duration, start=61 * PTS_HZ, **change)
            self.assertIsNone(episode_commentary_window(main, sp, *bounds))
        sp = timeline(59, 58)
        sp.marks[1] += 2
        self.assertIsNone(episode_commentary_window(main, sp, *bounds))

    def test_audible_card_requires_a_safe_cut_and_matching_recording(self):
        times = list(range(0, 31 * PTS_HZ, PTS_HZ // 24))
        frames = np.zeros((len(times), 64), np.uint8)
        frames[:7 * 24] = 200
        frames[9 * 24:-24, :10] = 180
        sound = np.zeros(31 * 8000, np.float32)
        sound[10 * 8000:28 * 8000] = np.random.default_rng(42).standard_normal(18 * 8000)
        start = 7 * PTS_HZ

        def inspect(idrs=(start,)):
            return _card_interval(frames, times, 31 * PTS_HZ, 24, sound, idrs)

        cut, mask, audio = inspect()
        self.assertEqual(cut, start)
        groups = []
        self.assertEqual(_recording_group(groups, mask, audio), _recording_group(groups, mask, np.roll(audio, 5)))
        self.assertNotEqual(_recording_group(groups, mask, audio[::-1]), 0)
        self.assertIsNone(inspect(()))
        sound[7 * 8000] = 1
        self.assertIsNone(inspect())
        sound[7 * 8000] = 0
        frames[16 * 24] = 255
        self.assertIsNone(inspect())
        frames[16 * 24] = frames[15 * 24]
        sound.fill(0)
        sound[12 * 8000] = 1
        sound[30 * 8000:] = .2
        self.assertIsNone(inspect())

    def test_skipped_episode_keeps_next_output_and_allows_independent_commentary(self):
        table = QTableWidget(2, len(REMUX_LABELS))
        source = {0: dict(start_at_chapter=1, end_at_chapter=7), 1: dict(start_at_chapter=7, end_at_chapter=13)}
        gui = SimpleNamespace(table2=table, _table2_labels_for_current_mode=lambda: REMUX_LABELS,
                              _generate_configuration_from_ui_inputs=lambda: source, _is_movie_mode=lambda _: False)
        for row, state in enumerate((Qt.CheckState.Unchecked, Qt.CheckState.Checked)):
            table.setItem(row, REMUX_LABELS.index('bdmv_index'), QTableWidgetItem('1'))
            selection = QTableWidgetItem()
            selection.setCheckState(state)
            table.setItem(row, REMUX_LABELS.index('select'), selection)
            detail = QTableWidgetItem(f'clip{row}')
            detail.setData(Qt.ItemDataRole.UserRole, (100 * row + 3, 100 * row + 98))
            table.setItem(row, REMUX_LABELS.index('m2ts_file_detail'), detail)
        captured = ConfigurationModesMixin._configuration_for_service_run(gui)
        self.assertEqual(captured, {1: dict(source[1], m2ts_file_detail='clip1',
                                            cut_start_pts=103, cut_end_pts=198, angle=1)})
        self.assertEqual(len(source), 2)

        commentary = SpSelectionItem(False, '', disc_root='disc', allow_default_selection=True)
        commentary.apply_selection(True)
        targets = OutputTracksMixin._main_attachments(gui)
        self.assertTrue(targets[1, 'clip1'].selected)
        commentary.update_availability(targets[1, 'clip0'], tracks=True)
        self.assertTrue(commentary.flags() & Qt.ItemFlag.ItemIsEnabled)
        self.assertEqual(commentary.checkState(), Qt.CheckState.Checked)
        self.assertIsNone(commentary.attachment)
        table.item(0, REMUX_LABELS.index('select')).setCheckState(Qt.CheckState.Checked)
        commentary.update_availability(OutputTracksMixin._main_attachments(gui)[1, 'clip0'], tracks=True)
        self.assertEqual(commentary.attachment.row, 0)
        self.assertEqual(commentary.checkState(), Qt.CheckState.Checked)
        table.deleteLater()

    def test_movie_time_cuts_reverse_coverage_but_preserve_manual_sp_selection(self):
        table = QTableWidget(1, len(ENCODE_SP_LABELS))
        select = SpSelectionItem(True, "Included", disc_root="movie", allow_default_selection=True)
        table.setItem(0, ENCODE_SP_LABELS.index("select"), select)
        for key, text in (("bdmv_index", "1"), ("m2ts_file", "00004.m2ts"),
                          ("m2ts_file_detail", "00004.m2ts(00:00:00.000-00:00:03.000)")):
            table.setItem(0, ENCODE_SP_LABELS.index(key), QTableWidgetItem(text))
        owner = SimpleNamespace(table3=table, get_selected_function_id=lambda: 3, _is_movie_mode=lambda _: True,
                                _movie_main_duration_map_from_table1=lambda: {})
        owner._sp_coverage_reason = lambda *args: OutputTracksMixin._sp_coverage_reason(owner, *args)
        owner._sp_covered_by_table2_movie_row = lambda *a: OutputTracksMixin._sp_covered_by_table2_movie_row(owner, *a)

        def trim(start):
            owner._iter_table2_episode_m2ts_details = lambda _: [
                (f"00004.m2ts(00:00:0{start}.000-00:00:10.000)", "movie.mpls")]
            OutputTracksMixin._apply_table3_uncheck_rows_covered_by_table2(owner, 1)

        trim(0)
        self.assertFalse(select.default_selected)
        trim(4)
        self.assertTrue(select.default_selected)
        self.assertEqual(select.default_reason, "Included")
        select.apply_selection(True)
        trim(0)
        self.assertFalse(select.default_selected)
        self.assertEqual(select.checkState(), Qt.CheckState.Checked)
        table.deleteLater()

    def test_mixed_names_keep_seasons_distinct_and_follow_the_movie_output(self):
        formats = FilenamePreferences()
        volumes = [(i, title, "series", series_identity(title))
                   for i, title in enumerate(("Show Vol.1", "Show Vol.2"), 1)]
        volumes.append((3, "Bonus Disc", "bonus", ""))
        single = DiscBatchNames.from_volumes(volumes)
        self.assertFalse(single.mixed)
        self.assertNotEqual(series_identity("Show 2 Vol.1"), volumes[0][3])
        self.assertEqual(series_identity("Show \u2161", "Show VOL.02/BDROM"), volumes[0][3])
        self.assertNotEqual(series_identity("Show \u2161", "Show II VOL.01/BDROM"), volumes[0][3])
        mixed = DiscBatchNames.from_volumes([*volumes, (4, "Film", "movie", "")])
        args = (formats, 2, "Show Vol.2", "00001", False, "07", 1, 1, "Arrival")
        self.assertEqual(single.main_names(*args)[1], "EP07 Show Vol.2 - Arrival.mkv")
        self.assertEqual(mixed.main_names(*args)[1], "Show Vol.2 - Arrival.mkv")
        self.assertEqual(mixed.sp_names(formats, 2, "", "00002", "01", "SP01", "", "Menu")[1],
                         "Show Vol.2_SP01 Menu")
        self.assertEqual(mixed.sp_names(formats, 4, "Edited", "00002", "01", "SP01", "", "Menu")[1],
                         "Edited_SP01 Menu")
        with self.assertRaises(ValueError):
            replace(formats, movie="../{name}").validate()
        with self.assertRaises(ValueError):
            replace(formats, series="{name.__class__}").validate()

    def test_top_menu_must_be_the_only_branch_with_page_and_playback_buttons(self):
        def pages(title):
            buttons = [dict(commands=struct.pack('>III', 0x51c00003, 0x80000000, 0x80000002)),
                       dict(commands=struct.pack('>III', 0x21810000, title, 0))]
            return [dict(bogs=[dict(buttons=buttons)])]

        objects = [struct.pack('>III', 0x22800000, 0, 0), struct.pack('>III', 0x22800000, 42, 0)]
        branches = {'00001': pages(0), '00005': pages(1)}
        self.assertEqual(_choose_menu_branch(branches, [0, 1], objects), '00005')
        branches['00001'] = pages(1)
        self.assertEqual(_choose_menu_branch(branches, [0, 1], objects), '')

    def test_credit_selector_matches_only_the_changed_episode_and_ignores_the_tail(self):
        # The menu jumps to different titles for two positions of a toggle.
        def button(x, y, *commands):
            return dict(x=x, y=y, size=(140, 60), commands=b''.join(struct.pack('>III', *c) for c in commands))

        branch = ((0x48400200, 8, 1), (0x21810000, 2, 0), (0x21810000, 1, 0))
        controls = [button(0, 300, *branch), button(140, 300, (0x50400001, 8, 1), (0x31800004, 1, 0)),
                    button(280, 300, (0x50400001, 8, 0), (0x31800004, 2, 0))]
        page = dict(bogs=[dict(buttons=controls)], lines=[
            Line('\u7b2c9\u8a71\u30af\u30ec\u30b8\u30c3\u30c8 ON', .98, 140, 310, 275, 340),
            Line('OFF', .99, 280, 310, 350, 340),
            Line('Episode 8 First', .98, 0, 0, 120, 24),
            Line('Episode 9 Second', .98, 0, 100, 130, 124),
        ])
        titles = (None, 1, 2)
        objects = [struct.pack('>III', 0x50400001, 8, 1), struct.pack('>III', 0x42820000, 6, 4),
                   struct.pack('>III', 0x42820000, 9, 4)]
        switch = credit_switch([page], 0, titles, objects)
        self.assertEqual((switch.regular, switch.alternate, switch.episode), ('00009', '00006', 9))
        marks = [button(i % 2 * 140, i // 2 * 100, (0x50400001, 4, i), *branch) for i in range(4)]
        captions = list(_printed_chapters(page, marks, titles, objects, switch))
        self.assertEqual([(c.episode, c.start, c.end) for c in captions], [(8, 1, 3), (9, 3, 5)])

        def playlist(clip):
            items = [PlayItem(name, 0, duration * 45000, 0, 1, 0, (), (), 0, ())
                     for name, duration in [('00001', 120), (clip, 120), ('00008', 9)]]
            return SimpleNamespace(items=items, timeline=PlaylistTimeline(SimpleNamespace(
                in_out_time=[(item.clip, item.start, item.end) for item in items],
                mark_info={0: (0, 60 * 45000), 1: (0, 60 * 45000)},
            )))

        discs = {'00009': playlist('00004'), '00006': playlist('00003')}
        result = replacement_episode(switch, captions, discs, discs)
        self.assertEqual(result.clips, ('00004', '00003'))
        self.assertEqual(result.window, (120 * PTS_HZ, 240 * PTS_HZ))
        # The final mark starts late in a shared end card. Keep its leading seconds
        # out of the changed episode, even when the user selects just its final chapter.
        alternate = discs['00006']
        alternate.visible_marks = lambda: [(i, t * PTS_HZ, '') for i, t in enumerate((0, 60, 120, 180, 248), 1)]
        default = result.default_selection(alternate)
        self.assertEqual(default, (False, False, True, True, False))
        self.assertEqual(result.selected_windows(alternate, default), (result.window,))
        self.assertEqual(result.selected_windows(alternate, (True, False, False, True, False)),
                         ((0, 60 * PTS_HZ), (180 * PTS_HZ, 240 * PTS_HZ)))
        self.assertEqual(result.selected_windows(alternate, (True,) * 5), ((0, 249 * PTS_HZ),))
        self.assertFalse(result.selected_windows(alternate, (False,) * 5))
        self.assertIsNone(replacement_episode(replace(switch, episode=8), captions, discs, discs))
        discs['00006'].timeline.marks[2] += 1
        self.assertIsNone(replacement_episode(switch, captions, discs, discs))

    def test_menu_heading_follows_chapter_targets_after_skipping_or_merging_episodes(self):
        # Buttons set a zero-based mark before jumping to the same playback title.
        playback = struct.pack('>III', 0x42820000, 8, 5)

        def heading(title, marks):
            buttons = [{'text': f'\u300e{title}\u300f', 'commands': b''}]
            for mark in marks:
                buttons.append({'commands': struct.pack('>6I', 0x50400001, 5, mark, 0x21810000, 1, 0)})
            return _chapter_page(buttons, (None, 0), [playback])

        self.assertIsNone(heading('Ambiguous', [0, 2]))
        table = DiscTableWidget()
        table.setColumnCount(len(BDMV_LABELS))
        table.setRowCount(1)
        source = QTableWidget()
        table.setCellWidget(0, BDMV_LABELS.index('info'), source)
        source.menu_titles = {'00008': (heading('First', [0, 1]), heading('Second', [3, 2]))}
        owner = SimpleNamespace(table1=table)
        row = dict(bdmv_index=1, selected_mpls='00008', disc_output_name='Series', chapter_index=3, end_at_chapter=5)
        names = OutputTracksMixin._build_episode_output_name_map(owner, {0: row})
        self.assertEqual(names[0], 'EP1 Series - Second.mkv')
        source.menu_titles['00008'] = (replace(heading('Second', [3, 2]), usable=False),)
        names = OutputTracksMixin._build_episode_output_name_map(owner, {0: row})
        self.assertEqual(names[0], 'EP1 Series_BD_Vol_001-001.mkv')
        source.menu_titles['00008'] = (heading('First', [0, 1]), heading('Second', [3, 2]))
        row['chapter_index'] = 1
        names = OutputTracksMixin._build_episode_output_name_map(owner, {0: row})
        self.assertEqual(names[0], 'EP1 Series_BD_Vol_001-001.mkv')
        table.deleteLater()

    def test_episode_link_uses_the_destination_chapters_and_rejects_conflicting_labels(self):
        def link(title):
            button = dict(x=0, y=0, size=(160, 80), commands=struct.pack(
                '>III', 0x51c00003, 0x80000000, 0x80000003))
            return dict(id=1, bogs=[dict(buttons=[button])], lines=[
                Line('#2', .99, 60, 0, 90, 28), Line(title, .98, 20, 32, 140, 68)])

        linked = _linked_headings([link('Second')])
        self.assertFalse(_linked_headings([link('Second'), link('Different')]))
        playback = struct.pack('>9I', 0x50400001, 4, 7, 0x50000001, 6, 4, 0x42020000, 6, 9)
        buttons = [dict(x=0, y=i * 50, commands=struct.pack('>6I', 0x50400001, 9, i, 0x21810000, 1, 0))
                   for i in (5, 6)]
        captions = list(_printed_chapters({}, buttons, (None, 0), [playback], None, linked[3]))
        self.assertEqual([(t.playlist, t.start, t.end, t.text) for t in captions], [('00007', 6, 8, 'Second')])

    def test_centered_episode_titles_group_multiple_rows_of_chapter_jumps(self):
        page = dict(lines=[
            Line('EPISODE 51', .99, 160, 20, 320, 45), Line('EPISODE52', .99, 660, 20, 820, 45),
            Line('Premiere', .98, 110, 50, 370, 86), Line('Second', .97, 660, 50, 820, 86),
        ])
        buttons = [dict(x=80 + 500 * (i // 4) + 200 * (i % 2), y=115 + 40 * (i // 2 % 2),
                        size=(120, 30), commands=struct.pack('>III', 0x42c20000, 1, i))
                   for i in reversed(range(8))]
        titles = list(_printed_chapters(page, buttons, (), (), None))
        self.assertEqual([(t.heading, t.start, t.end) for t in titles],
                         [('EPISODE 51 Premiere', 1, 5), ('EPISODE52 Second', 5, 9)])
        buttons.pop(1)
        self.assertFalse(list(_printed_chapters(page, buttons, (), (), None)))

    def test_episode_grid_requires_agreement_with_the_playlist_marks(self):
        lines = [Line('EPISODES', 1, 0, 0, 200, 20),
                 Line('2. Second', .99, 0, 70, 160, 96), Line('1. First', .97, 0, 30, 160, 56)]
        buttons = [dict(id=n, x=0, y=30 + 40 * n, size=(180, 30),
                        commands=struct.pack('>6I', 0x50400001, 8, 2 * n, 0x50000001, 4, 8)) for n in (1, 0)]
        tiles = episode_tiles(buttons, lines)
        length = 1200 * PTS_HZ
        items = [SimpleNamespace(start=i * length, end=(i + 1) * length) for i in (0, 1)]
        timeline = SimpleNamespace(marks=[0, length // 2, length, length * 3 // 2], items=items)
        chapter = SimpleNamespace(timeline=timeline)
        names = list(_grid_chapters(tiles, {'00008': chapter}))
        self.assertEqual([(t.text, t.start, t.end) for t in names], [('First', 1, 3), ('Second', 3, 5)])
        self.assertFalse(list(_grid_chapters(tiles, {'00008': chapter, '00009': chapter})))
        timeline.marks[2] += 1
        self.assertFalse(list(_grid_chapters(tiles, {'00008': chapter})))

    def test_move_and_uncheck_keep_playlists_attached_to_the_selected_disc(self):
        table = DiscTableWidget()
        table.blockSignals(True)
        table.setColumnCount(len(BDMV_LABELS))
        by_folder = {}
        table.setRowCount(3)
        for row, folder in enumerate(('/disc-a', '/disc-b', '/disc-c')):
            item = QTableWidgetItem(folder)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            table.setItem(row, 0, item)
            playlists = QTableWidget(1, len(MPLS_INFO_LABELS))
            playlists.setItem(0, 0, QTableWidgetItem('00001.mpls'))
            main = QToolButton()
            main.setCheckable(True)
            main.setChecked(True)
            playlists.setCellWidget(0, MPLS_INFO_LABELS.index('main'), main)
            table.setCellWidget(row, BDMV_LABELS.index('info'), playlists)
            by_folder[folder] = playlists
            table.setRowHeight(row, 30)
        table.sync_selection()
        table.blockSignals(False)
        table.setCurrentCell(0, 0)
        changes = []
        table.discsChanged.connect(lambda: changes.append(True))
        event = SimpleNamespace(
            source=lambda: table,
            position=lambda: QPointF(10, 1000),
            ignore=lambda: None,
            setDropAction=lambda action: None,
            accept=lambda: None,
        )
        table.dropEvent(event)
        self.app.processEvents()
        self.assertEqual([table.item(row, 0).text() for row in range(3)],
                         ['/disc-b', '/disc-c', '/disc-a'])
        for row in range(3):
            self.assertIs(table.playlists(row), by_folder[table.item(row, 0).text()])
        table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        self.assertFalse(table.playlists(0).isEnabled())
        owner = SimpleNamespace(table1=table)
        selected = ConfigurationModesMixin.get_selected_mpls_no_ext(owner)
        self.assertEqual(selected, [
            (folder, os.path.normpath(folder + '/BDMV/PLAYLIST/00001'))
            for folder in ('/disc-c', '/disc-a')
        ])
        self.assertEqual(len(changes), 2)

        outputs = QTableWidget(6, len(REMUX_LABELS))
        bdmv_col = REMUX_LABELS.index('bdmv_index')
        output_col = REMUX_LABELS.index('output_name')
        for row in range(6):
            folder = ('/disc-a', '/disc-b', '/disc-c')[row // 2]
            item = QTableWidgetItem(str(row // 2 + 1))
            item.setData(Qt.ItemDataRole.UserRole, os.path.normpath(folder + '/BDMV/PLAYLIST/00001'))
            outputs.setItem(row, bdmv_col, item)
            outputs.setItem(row, output_col, QTableWidgetItem(f'{folder} edited episode {row % 2 + 1}'))
        owner.table2 = outputs
        owner.get_selected_function_id = lambda: 3
        RemuxEpisodeLayoutMixin._align_output_rows_to_selected_discs(owner)
        self.assertEqual([outputs.item(row, output_col).text() for row in range(outputs.rowCount())], [
            f'{folder} edited episode {episode}'
            for folder in ('/disc-c', '/disc-a') for episode in (1, 2)
        ])
        self.assertEqual([outputs.item(row, bdmv_col).text() for row in range(outputs.rowCount())],
                         ['2', '2', '3', '3'])
        table.horizontalHeader().sectionClicked.emit(0)
        self.assertEqual([table.item(row, 0).text() for row in range(3)],
                         ['/disc-b', '/disc-c', '/disc-a'])
        self.assertEqual(table.item(0, 0).checkState(), Qt.CheckState.Unchecked)
        outputs.close()
        outputs.deleteLater()
        table.close()
        table.deleteLater()
