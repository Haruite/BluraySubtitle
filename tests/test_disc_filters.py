"""Regression tests for the automatic choices applied to disc outputs."""
from dataclasses import replace
from types import SimpleNamespace
import unittest

from PyQt6.QtCore import Qt

from src.bdmv.auto_selection import (
    annotate_tracks, audio_parameters, bonus_category, compilation_parts, covered_tracks, select_tracks,
    separate_programs,
)
from src.bdmv.chapter import Chapter
from src.bdmv.disc import PlayItem, Playlist, Stream, Track
from src.bdmv.extra_content import ExtraContent
from src.bdmv.mpls import tracks_for_windows
from src.bdmv.navigation import MenuTitle
from src.bdmv.track_names import TrackName
from src.core.app_config import app_config_from_mapping
from src.core.disc_options import DiscSelection
from src.runtime.gui_runtime_classes.sp_table_items import SpSelectionItem


class DiscFilterTests(unittest.TestCase):
    def test_classification_precedes_duration_and_respects_manual_changes(self):
        item = SpSelectionItem(False, '', disc_root='', allow_default_selection=True)
        prefs = DiscSelection(minimum_seconds=90)
        note = SimpleNamespace(menu=False, content='', group_kind='', audio_description=False, audio_roles={},
                               titles=[MenuTitle('00001', 'WEB trailer')])
        def classify(content):
            return bonus_category(note, content, '', '', variant=False, segment=False, startup=False, threshold=92)

        item.classify(classify(ExtraContent()), prefs, 12)
        self.assertEqual(item.category, 'trailer')
        self.assertTrue(item.default_selected)
        item.classify(classify(ExtraContent('Copyright notice', True)), prefs, 120)
        self.assertFalse(item.default_selected)
        item.effective_seconds = 89
        item.classify('unknown', prefs, 600)
        self.assertFalse(item.default_selected)
        item.apply_selection(False)
        item.classify('opening', prefs, 1)
        self.assertTrue(item.default_selected)
        self.assertEqual(item.checkState(), Qt.CheckState.Unchecked)
        item.apply_selection(None)
        self.assertEqual(item.checkState(), Qt.CheckState.Checked)
        item.exclusion = 'An identical playlist is already listed.'
        item.classify('opening', prefs, 120)
        self.assertFalse(item.default_selected)

    def test_play_all_verifies_song_ranges_and_tracks(self):
        audio = Track('A1', 4352, Stream(0x81, 'jpn', 3), ('00001',), None)
        whole = PlayItem('00001', 0, 1800000, 0, 1, 0, (audio,), (), 0)
        def playlist(key, item):
            return Playlist(key, (item,), (), 1, frozenset(), 0)
        first = replace(whole, end=900000)
        last = replace(whole, start=903003)
        playlists = {'1': playlist('1', first), '2': playlist('2', last), '3': playlist('3', whole)}
        group = [('1', '2', '3')]
        self.assertEqual(compilation_parts(group, playlists), {'3': 'compilation', '1': 'part', '2': 'part'})
        for part in (replace(last, start=950000), replace(last, tracks=(replace(audio, pid=4353),))):
            playlists['2'] = playlist('2', part)
            self.assertFalse(compilation_parts(group, playlists))
        timeline = SimpleNamespace(in_out_time=[('x', 0, 90000), ('x', 45000, 135000), ('x', 150000, 195000)])
        self.assertEqual(Chapter.get_total_time_no_repeat(timeline), 4)

    def test_mixed_sample_rates_need_an_unambiguous_pair_of_menu_programs(self):
        def chapter(name, items):
            return SimpleNamespace(file_path=name + '.mpls', in_out_time=items,
                                   get_total_time=lambda: sum(b - a for _, a, b in items) / 45000)
        first, last = ('a', 0, 9000000), ('b', 0, 4500000)
        chapters = {'1': chapter('1', [first, last]), '2': chapter('2', [first]), '3': chapter('3', [last])}
        good = dict(codec_type='audio', _mpls_append_compatible=True)
        mixed = dict(good, _mpls_append_compatible=False, _mpls_incompatible_fields=('SampleRate',))
        tracks = {'1.mpls': [mixed], '2.mpls': [good], '3.mpls': [good]}
        main = ['1.mpls']
        self.assertIsNone(separate_programs(main, [('2', '3')], chapters, tracks))
        self.assertEqual(separate_programs(main, [tuple(chapters)], chapters, tracks), ('1', '2', '3'))
        chapters['4'] = chapter('4', [first])
        tracks['4.mpls'] = [good]
        self.assertIsNone(separate_programs(main, [tuple(chapters)], chapters, tracks))

    def test_audio_filters_precede_ranking_and_keep_provider_ids(self):
        rows = [
            dict(index='fr', codec_type='audio', language='fre', codec_name='ac3', _mpls_slot_index=0),
            dict(index='stereo', codec_type='audio', language='zh', codec_name='pcm_bluray', channels=2),
            dict(index='main', codec_type='audio', language='chi', codec_name='truehd', pid=4352, bit_rate='N/A'),
            dict(index='extras', codec_type='audio', language='yue', codec_name='dts_hd_ma', channels=8,
                 _audio_role='Audio commentary'),
            dict(index='AD', codec_type='audio', language='eng', codec_name='truehd', _audio_role='Audio description'),
            dict(index=0, codec_type='subtitle', language='eng', codec_name='pgs',
                 _menu_name=TrackName('Forced', 'menu', 99)),
            dict(index='pg2', codec_type='subtitle', language='eng', codec_name='pgs'),
        ]
        audio_parameters(rows, {(4352, 'truehd'): {'channels': 8}, (4352, 'ac3'): {'channels': 2}}, '00001')
        prefs = DiscSelection(best_audio=True, best_subtitle=True)
        self.assertEqual(select_tracks(rows, prefs, 92), (['fr', 'main'], ['pg2']))
        config = replace(prefs, audio_layouts=('stereo',), subtitle_roles=('forced',))
        self.assertEqual(select_tracks(rows, config, 92), (['stereo'], ['0']))
        config = replace(prefs, primary_audio_language=False, audio_formats=('dts_hd_ma',), subtitle_enabled=False)
        self.assertEqual(select_tracks(rows, config, 92), (['extras'], []))
        self.assertEqual(select_tracks(rows, replace(config, audio_enabled=False), 92), ([], []))

    def test_commentary_can_attach_but_does_not_override_one_per_language(self):
        main = dict(index='main', codec_type='audio', language='jpn', _mpls_m2ts_pid_pairs=(('00005', 4352),))
        extra = dict(main, index='sp', _mpls_bucket='PrimaryAudioStreamEntries', _mpls_slot_index=0,
                     _mpls_m2ts_pid_pairs=(('00005', 4353),))
        annotate_tracks([extra], {}, {}, 'Audio commentary')
        self.assertEqual(select_tracks([extra], DiscSelection(audio_roles=('main',)), 92), ([], []))
        self.assertFalse(covered_tracks([main], [extra], DiscSelection(), True))
        self.assertTrue(covered_tracks([main], [extra], DiscSelection(best_audio=True), True))
        self.assertFalse(covered_tracks([main], [extra], DiscSelection(best_audio=True), False))
        self.assertFalse(covered_tracks([main], [dict(extra, _mpls_m2ts_pid_pairs=(('00006', 4352),))],
                                        DiscSelection(), True))

    def test_audio_compatibility_is_scoped_to_each_output(self):
        timeline = SimpleNamespace(items=[SimpleNamespace(start=0, end=90), SimpleNamespace(start=90, end=100)])
        pcm = dict(codec_name='pcm_bluray', stream_type=128, language='jpn', SampleRate=4)
        row = dict(_mpls_incompatible_fields=('SampleRate',), _mpls_append_compatible=False,
                   _mpls_occurrences=(pcm, dict(pcm, SampleRate=1)))
        for windows in [((0, 90),), ((0, 90), (90, 100))]:
            self.assertTrue(tracks_for_windows([row], timeline, windows)[0]['_mpls_append_compatible'])
        self.assertFalse(tracks_for_windows([row], timeline, [(0, 91)])[0]['_mpls_append_compatible'])
        self.assertFalse(row['_mpls_append_compatible'])

    def test_preferences_accept_language_aliases_and_explicit_empty_lists(self):
        self.assertEqual(app_config_from_mapping({}).disc_selection, DiscSelection())
        config = app_config_from_mapping({'disc_selection': {
            'audio_languages': ['ja', 'jpn', 'fre', 'chi'], 'subtitle_languages': [], 'audio_formats': [],
        }})
        self.assertEqual(config.disc_selection.audio_languages, ('jpn', 'fra', 'zho'))
        self.assertEqual(config.disc_selection.subtitle_languages, ())
        self.assertEqual(config.disc_selection.audio_formats, ())
        for value in ({'minimum_seconds': -1}, {'audio_languages': ['invalid']}, {'sp_categories': ['invalid']}):
            with self.assertRaises(ValueError):
                app_config_from_mapping({'disc_selection': value})
