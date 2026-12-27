"""Static disc navigation, branch ambiguity and evidence used for selection."""
from dataclasses import replace
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from zipfile import ZipFile

from src.bdmv.bdj_project import MenuProject, _onq_tracks
from src.bdmv.chapter import Chapter
from src.bdmv.clpi import CLPI
from src.bdmv.control_data import parse_bdjo, playlist_extensions, sound_index
from src.bdmv.disc import Playlist, PlayItem, Stream, Track
from src.bdmv.hdmv import HDMV, PSR, Playback, Route
from src.bdmv.inspection import DiscInfo, Title, navigation_checks
from src.bdmv.structures.sub_path import SubPath
from src.runtime.subpath_export import candidates, export_subpaths, plan_exports
from threading import Event
from src.bdmv.menu_ocr import Line
from src.bdmv.menu_text import button_lines, chapter_label_areas
from src.bdmv.navigation import _page_targets, _random_menu_targets, _trace_buttons, read_navigation
from src.bdmv.selection import PlaylistCandidate, select_main_playlists
from src.bdmv.track_names import _set_stream
from src.core import disc_files
from src.core.app_config import app_config_from_mapping, load_app_config, save_app_config
from src.core.disc_options import PlayerPreferences


def instruction(op, dst=0, src=0):
    return struct.pack(">III", op, dst, src)


def playlist(name, audio=(0x83,), duration=90, clip="00001"):
    streams = (Track("V1", 4113, Stream(0x1B), (clip,), None),) + tuple(
        Track(f"A{i}", 4351 + i, Stream(codec, "eng"), (clip,), None)
        for i, codec in enumerate(audio, 1))
    item = PlayItem(clip, 0, duration * 45000, 0, 0, 0, streams, (), 0)
    return Playlist(name, (item,), (), 2, frozenset(), 0)


def bdjo():
    # One application, one cache entry, automatic playback of one permitted playlist.
    terminal = b"*****" + b"\x18"
    cache = b"\1\0\1" + b"00000eng" + bytes(3)
    access = struct.pack(">I", (1 << 21) | (1 << 19)) + b"00004\0"
    app = struct.pack(">BBIH", 1, 0x10, 6, 2) + bytes(14)
    app += bytes(2) + b"\0\0" + bytes(2) + b"\x0500000\0\0\x05Start\x04\x03arg\0"
    sections = [struct.pack(">I", len(section)) + section for section in (terminal, cache, access, b"\1\0" + app)]
    sections.extend([bytes(4), bytes(2)])
    offsets = [48 + sum(map(len, sections[:i])) for i in range(6)]
    return b"BDJO0200" + struct.pack(">6I", *offsets) + bytes(16) + b"".join(sections)


class NavigationTests(unittest.TestCase):
    def test_subclip_identity_references_and_raw_export(self):
        # Two subclips share the same window but use different STCs.
        block = struct.pack(">H5s4sIBIIHIB5s4sB", 39, b"00042", b"M2TS", 3, 1, 45000, 135000,
                            0, 90000, 2, b"00043", b"M2TS", 7)
        path = SubPath(raw=bytes([0, 6, 0, 0, 0, 1]) + block)
        item, = path.play_items()
        self.assertEqual(item.clips, (("00042", 1), ("00043", 7)))
        self.assertEqual(list(path.clip_windows(1)), [("00043", 45000, 135000, 0, 90000)])
        base = playlist("00010")
        video = Track("SV1", 6912, Stream(0x1b), ("00043",), 0, 1, ((1,), ()))
        audios = tuple(Track(f"SA{i}", 6655 + i, Stream(0xa1), ("00043",), 0, 1) for i in (1, 2))
        primary = replace(base.items[0], tracks=base.items[0].tracks + (video, *audios))
        pl = replace(base, items=(primary,), subpaths=((6, (item.window(),)),), sub_items=((item,),))
        choices = list(candidates(pl))
        self.assertEqual(choices[0].slots, ("SV1", "SA2"))
        self.assertEqual(choices[0].clock, 0)
        raw = next(c for c in choices if c.name == "00043.m2ts")
        with TemporaryDirectory() as folder:
            root = Path(folder) / "Disc" / "BDMV"
            stream = root / "STREAM"
            stream.mkdir(parents=True)
            (stream / raw.name).write_bytes(b"subclip")
            dest = Path(folder) / "Output"
            dest.mkdir()
            chapter = SimpleNamespace(file_path=str(root / "PLAYLIST/00010.mpls"), angle_count=1)
            jobs = plan_exports(dest, pl, chapter, [raw])
            output, = export_subpaths(jobs, Event(), lambda _: None)
            self.assertEqual(output.read_bytes(), b"subclip")
            with self.assertRaises(FileExistsError):
                plan_exports(dest, pl, chapter, [raw])

    def test_navigation_validates_raw_mark_numbers_and_secondary_references(self):
        pl = playlist("00001")
        video = Track("SV1", 6912, Stream(0x1b), ("00001",), 7, 0, ((2,), ()))
        pl = replace(pl, items=(replace(pl.items[0], tracks=pl.items[0].tracks + (video,)),))
        chapter = SimpleNamespace(raw_marks=((1, 0, 0), (2, 0, 100)), in_out_time=[("00001", 0, 200)])
        route = Route((Playback("00001", mark=1), Playback("00001", mark=2)))
        info = DiscInfo(titles=(Title(1, 0, 0, 0, "", route),))
        with TemporaryDirectory() as root:
            checks = list(navigation_checks(Path(root), info, {pl.name: pl}, {pl.name: chapter}, None))
        invalid, = [e for e in checks if e.message == "Invalid mark reference"]
        self.assertEqual((invalid.playlist, invalid.location, invalid.details),
                         ("00001", "#1 → Mark 3", {"title": 1, "mark": 2}))
        self.assertIn("Invalid SubPath reference", [c.message for c in checks])
        self.assertIn("Invalid stream reference", [c.message for c in checks])

    def test_unknown_language_keeps_only_shared_results(self):
        eng = int.from_bytes(b"eng", "big")
        branch = (instruction(0x48400200, PSR + 18, eng) + instruction(0x20810000, 4)
                  + instruction(0x22800000, 803) + instruction(0x20020000)
                  + instruction(0x22800000, 800))
        vm = HDMV([], [branch])
        self.assertTrue(vm.trace(0).uncertain)
        self.assertEqual(vm.trace(0).names, ())
        for language, expected in (("eng", "00800"), ("spa", "00803")):
            vm = HDMV([], [branch], PlayerPreferences(menu=language))
            self.assertEqual(vm.trace(0).names, (expected,))
        common = instruction(0x22800000, 99)
        self.assertEqual(HDMV([], [common + branch.replace(instruction(0x20810000, 4),
                                                           instruction(0x20810000, 5))]).trace(0).names, ("00099",))

    def test_calls_marks_and_packed_stream_registers(self):
        obj = (instruction(0x21830000, 1) + instruction(0x50400003, 2, 1)
               + instruction(0x42820000, 78, 2))
        sub = (instruction(0x50400001, 2, 2) + instruction(0x50400001, 3, 4)
               + instruction(0x51400001, 0x8002c003, 0x8002) + instruction(0x01040000))
        vm = HDMV([0, 1], [obj, sub])
        result = vm.trace(0, title=0)
        self.assertEqual(result.plays, (Playback("00078", mark=3, audio=2, subtitle=4, angle=2),))
        self.assertEqual(result.registers[PSR + 4], 0)
        self.assertEqual(vm.trace(instruction(0x22850000, 5), initial=result.registers).plays[0].mark, 5)
        self.assertTrue(HDMV([], [instruction(0x20810000)]).trace(0).uncertain)

    def test_ig_page_stream_and_item_links_start_in_independent_states(self):
        commands = [instruction(0x51c00003, PSR + 3, PSR + 6),
                    instruction(0x50400001, 1, 3) + instruction(0x51400001, 0x80010000, 0),
                    instruction(0x42c10000, 2, 1), instruction(0x42c10000, 3, 0)]
        buttons = [dict(id=i, commands=cmd) for i, cmd in enumerate(commands)]
        timeline = SimpleNamespace(marks=[0, 100, 200], items=[SimpleNamespace(start=0), SimpleNamespace(start=200)])
        chapters = dict.fromkeys(("00002", "00003"), SimpleNamespace(timeline=timeline))
        vm = HDMV([], [instruction(0x22800000, 9)])
        pages = [{"id": 1, "bogs": [{"buttons": buttons}]}]
        actions = _trace_buttons(vm, pages, 0, vm.trace(0), "00009", chapters)
        self.assertEqual(actions[0].target_page, 6)
        self.assertEqual(_set_stream(buttons[1]), "A3")
        self.assertIsNone(actions[2].play.audio)
        marks, _ = _page_targets(buttons, [], [], chapters=chapters)
        self.assertEqual([m for _, m in marks], [("00002", 2)])

    def test_numbered_chapter_tiles_exclude_text_inside_movie_stills(self):
        page = {"lines": []}
        marks = []
        for i in range(3):
            x = i * 300
            marks.append((dict(x=x, y=50, size=(290, 240)), ("00002", i)))
            page["lines"].append(Line("Logo", 1, x + 50, 125, x + 250, 154))
            if i < 2:
                page["lines"].append(Line(f"0{i + 1}", 1, x + 5, 230, x + 36, 258))
            page["lines"].append(Line("Caption", 1, x + 45, 230, x + 230, 258))
        regions = list(chapter_label_areas(marks, page))
        self.assertEqual([[line.text for line in button_lines(button, page["lines"])] for button, _ in regions],
                         [["01", "Caption"], ["02", "Caption"], ["Caption"]])
        self.assertEqual(list(chapter_label_areas(marks[:1], page)), marks[:1])

    def test_mixed_title_table_and_backup_objects(self):
        with TemporaryDirectory() as folder:
            bd = Path(folder) / "BDMV"
            backup = bd / "BACKUP"
            (backup / "BDJO").mkdir(parents=True)
            (bd / "META/DL").mkdir(parents=True)
            (bd / "META/TN").mkdir()
            hdmv = struct.pack(">B5xH4x", 64, 0)
            java = b"\x80\0\0\0\xc0\0" + b"00000\0"
            index = b"INDX0200" + struct.pack(">I", 78) + bytes(70) + java * 2 + b"\0\1" + hdmv
            (bd / "index.bdmv").write_bytes(b"INDX")
            (backup / "index.bdmv").write_bytes(index)
            (backup / "MovieObject.bdmv").write_bytes(b"MOBJ0200" + bytes(40) + b"\0\1\0\0\0\1" +
                                                       instruction(0x22800000, 2))
            (backup / "BDJO/00000.bdjo").write_bytes(bdjo())
            (bd / "META/DL/bdmt_eng.xml").write_text(
                '<disc><title><name>Concert</name><alternative>Live</alternative><setNumber>2</setNumber>'
                '<numSets>3</numSets></title><tableOfContents><titleName titleNumber="1">Main Feature</titleName>'
                '</tableOfContents></disc>', encoding="utf-8")
            for lang, names in (("eng", ["One", "Two"]), ("fra", ["Un", "Deux"]), ("spa", ["Uno"])):
                (bd / f"META/TN/tnmt_{lang}_00002.xml").write_text(
                    '<disc><chapters>' + ''.join(f'<name>{s}</name>' for s in names) + '</chapters></disc>',
                    encoding="utf-8")
            chapters = {"00002": SimpleNamespace(visible_marks=lambda: [(1, 0, "A"), (2, 10, "A")])}
            for lang, expected in (("fra", ["Un", "Deux"]), ("spa", ["One", "Two"])):
                nav = read_navigation(bd, playlists={"00002": playlist("00002")}, chapters=chapters,
                                      preferences=PlayerPreferences(menu=lang))
                self.assertEqual(nav.feature, "00002")
                self.assertEqual(nav.info.titles[1].route.names, ("00004",))
                self.assertEqual(nav.info.catalog.labels[0].volume, 2)
                self.assertEqual(nav.info.catalog.labels[0].alternative, "Live")
                self.assertEqual([c.text for c in nav.chapter_titles], expected)
                self.assertEqual(len(nav.info.backups), 3)
                self.assertEqual(nav.info.missing, ("00001.m2ts",))
            self.assertEqual((bd / "index.bdmv").read_bytes(), b"INDX")

    def test_static_jar_rejects_unrelated_authoring_data(self):
        with TemporaryDirectory() as folder:
            bd = Path(folder) / "BDMV"
            (bd / "JAR").mkdir(parents=True)
            with ZipFile(bd / "JAR/00000.jar", "w") as jar:
                jar.writestr("data/test.xml", '<disc><playlist id="7" name="Feature" duration_ms="55000"/>'
                             '<playlist id="2" name="Wrong title" duration="1:30"><PlayItem clip="00003"/></playlist>'
                             '<playlist id="1" name="Feature" duration="90" angles="1" aud="eng"/></disc>')
                jar.writestr("data/test.properties", "playlist.3.title=Clean opening\nplaylist.3.duration=90")
                jar.writestr("empty.xml", "<")
                jar.writestr("untrusted.class", b"")
            folder = bd / "JAR/00001/data"
            folder.mkdir(parents=True)
            (folder / "info.xml").write_text('<mpls file="00008.mpls"><name>Test patterns</name>'
                                             '<duration>90</duration></mpls>', encoding="utf-8")
            pl = {k: playlist(k) for k in ("00001", "00002", "00003", "00007", "00008")}
            nav = read_navigation(bd, playlists=pl)
            self.assertEqual(nav.feature, "00001")
            self.assertEqual([n.text for n in nav.menu_titles], ["Clean opening", "Test patterns"])
            self.assertEqual(dict(nav.menu_labels), {"00003": "Clean opening", "00008": "Test patterns"})
            self.assertEqual([r.reason for r in nav.info.resources], ["Duration mismatch", "Clip mismatch", "", "", ""])
            self.assertFalse((bd / "JAR/untrusted.class").exists())

    def test_project_stream_language_is_checked_independently_of_feature_timing(self):
        def text(value):
            return struct.pack(">H", len(value)) + value

        # A new Chinese soundtrack replaced the original description without changing the video.
        project = text(b"FPL_MainFeature") + struct.pack(">HI", 0, 1) + text(b"2D")
        project += struct.pack(">ffIIHff", 24, 90, 1, 0, 0, 600, 690)
        project += bytes(8) + struct.pack(">I", 1) + text(b"V1") + bytes(22)
        project += struct.pack(">I", 1) + text(b"eng_ADES") + struct.pack(">IH", 0, 1) + text(b"eng") + bytes(14)
        with TemporaryDirectory() as folder:
            bd = Path(folder) / "BDMV"
            path = bd / "JAR/00001/bluray_project.bin"
            path.parent.mkdir(parents=True)
            path.write_bytes(project)
            original = playlist("00001")
            item = original.items[0]
            actual = replace(item, tracks=(item.tracks[0], replace(item.tracks[1], stream=Stream(0x83, "zho"))))
            trusted = read_navigation(bd, playlists={"00001": original})
            self.assertEqual(trusted.info.project.descriptions["00001"], {"A1"})
            changed = read_navigation(bd, playlists={"00001": replace(original, items=(actual,))})
            self.assertEqual(changed.feature, "00001")
            self.assertFalse(changed.info.project.descriptions)
            self.assertEqual(changed.info.project.conflicts[0][2], "Track mismatch")

    def test_menu_subtitles_follow_physical_tracks_across_slots(self):
        def version(name, pids):
            base = playlist(name)
            subtitles = tuple(Track(f"PG{i}", pid, Stream(0x90, "zho"), ("00001",), None)
                              for i, pid in enumerate(pids, 1))
            return replace(base, items=(replace(base.items[0], tracks=base.items[0].tracks + subtitles),))

        pl = {"00001": version("00001", [0x1200, 0x1202, 0x1201]),
              "00002": version("00002", [0x1201, 0x1202])}
        tables = {"tblSubtitles_res.qct": {"BUTTON_0": ("Chinese Traditional", 1),
                                           "BUTTON_1": ("Chinese Simplified", 0)}}
        project = MenuProject()
        _onq_tracks(project, {"00001": {"sub": "zho,zho,zho"}, "00002": {"sub": "zho,zho"}}, pl, tables)
        self.assertNotIn(("00001", "PG1"), project.tracks)
        self.assertEqual(project.tracks["00001", "PG2"].text, "Chinese Traditional")
        self.assertEqual(project.tracks["00001", "PG3"].text, "Chinese Simplified")
        project.reconcile(pl, {"00001": SimpleNamespace(languages=((0x1201, "eng"),))}, (), {})
        self.assertNotIn(("00001", "PG3"), project.tracks)
        self.assertNotIn(("00002", "PG1"), project.tracks)
        self.assertIn(("00001", "PG2"), project.tracks)

    def test_menu_references_require_loop_evidence_and_do_not_choose_between_backgrounds(self):
        with TemporaryDirectory() as folder:
            bd = Path(folder) / "BDMV"
            (bd / "BDJO").mkdir(parents=True)
            (bd / "BDJO/00000.bdjo").write_bytes(bdjo())
            (bd / "index.bdmv").write_bytes(b"INDX0200" + struct.pack(">I", 78) + bytes(82)
                                           + b"\x80" + bytes(5) + b"00000" + bytes(3))
            base = playlist("00020", duration=60)
            loop = replace(base, items=base.items * 50)
            choices = {"00020": loop, "00007": replace(loop, name="00007")}
            self.assertFalse(read_navigation(bd, playlists=choices).menu)
            inferred = read_navigation(bd, playlists={"00020": loop})
            self.assertEqual(dict(inferred.menu_labels)["00020"], "Likely top menu")
            project = bd / "JAR/00000"
            project.mkdir(parents=True)
            path = project / "bluray_project.bin"
            for header in (struct.pack(">I", 7), struct.pack(">HIH2s", 0, 7, 2, b"2D")):
                path.write_bytes(b"\0\x0eTMPL Main Menu" + header + struct.pack(">ff", 24, 3000))
                self.assertEqual(read_navigation(bd, playlists=choices).menu, "00007")
                self.assertFalse(read_navigation(bd, playlists={"00007": replace(base, name="00007")}).menu)
            path.unlink()
            xml = project / "playlists.xml"
            xml.write_text('<PlayList id="20" name="_Menu VID" duration="2940" playitems="49"/>', encoding="utf8")
            self.assertEqual(read_navigation(bd, playlists=choices).menu, "00020")
            xml.write_text('<PlayList id="20" name="_Menu VID" duration="2880" playitems="49"/>', encoding="utf8")
            self.assertFalse(read_navigation(bd, playlists=choices).menu)

    def test_post_splash_registers_and_random_menu_targets(self):
        boot = instruction(0x22800000, 50) + instruction(0x50400001, 3, 7) + instruction(0x21810000, 0)
        top = instruction(0x22000000, 3)
        vm = HDMV([1], [boot, top])
        state = vm.trace(0, title=65535, stop=1, reset=True)
        self.assertEqual(state.names, ("00050",))
        self.assertEqual(vm.trace(1, title=0, first=True, initial=state.registers).names, ("00007",))
        random = (instruction(0x50400008, 4, 2) + instruction(0x48400200, 4, 1)
                  + instruction(0x50400001, 3, 7) + instruction(0x48400200, 4, 2)
                  + instruction(0x50400001, 3, 8) + top)
        choices = ("00007", "00008")
        self.assertEqual(_random_menu_targets(random, choices), choices)
        self.assertFalse(_random_menu_targets(random[12:], choices))
        self.assertFalse(_random_menu_targets(random, choices + ("00009",)))

    def test_bdjo_cache_application_and_truncation(self):
        obj = parse_bdjo(bdjo(), "00000")
        self.assertEqual(obj.cache, ((1, "00000", "eng"),))
        self.assertTrue(obj.auto_start)
        self.assertFalse(obj.access_all)
        self.assertEqual(obj.apps[0].entry, "Start")
        self.assertEqual(obj.apps[0].parameters, ("arg",))
        with self.assertRaises(ValueError):
            parse_bdjo(bdjo()[:-1], "00000")

    def test_backup_playlist_only_and_non_control_files(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            bd = root / "BDMV"
            backup = bd / "BACKUP/PLAYLIST"
            backup.mkdir(parents=True)
            item = struct.pack(">H5s7xII", 20, b"00008", 0, 45000)
            raw = b"MPLS0200" + struct.pack(">II", 40, 72) + bytes(24) + bytes(6) + b"\0\1\0\0" + item + bytes(6)
            path = bd / "PLAYLIST/00002.mpls"
            (backup / path.name).write_bytes(raw)
            self.assertEqual(list(disc_files.sources(root)), [str(root)])
            self.assertEqual(list(disc_files.sources(root / 'BDMV', allow_playlists=True)), [str(root)])
            loose = root / 'copy' / 'PLAYLIST'
            loose.mkdir(parents=True)
            self.assertEqual(list(disc_files.sources(loose, allow_playlists=True)), [str(loose)])
            self.assertEqual(list(disc_files.sources(loose)), [])
            self.assertEqual(disc_files.playlist_names(path.parent), [path.name])
            self.assertTrue(disc_files.control_exists(path))
            self.assertEqual(Chapter(path).in_out_time, [("00008", 0, 45000)])
            self.assertIsNone(disc_files.backup_path(bd / "STREAM/00002.m2ts"))
            self.assertFalse(path.exists())

    def test_pip_hdr_sound_and_angle_changes(self):
        pip = bytes(4) + struct.pack(">HHBxB2xB2xIHII", 1, 1, 2, 0x18, 6, 20, 1, 45000, 22 << 20 | 55 << 8 | 32)
        hdr = bytes(4) + b"\1\0\0\0" + struct.pack(">B3x12H", 16, *range(8), 1000, 10, 800, 350)
        lights, windows = playlist_extensions({(3, 5): hdr, (1, 1): pip})
        self.assertEqual((lights[0].max_cll, lights[0].max_fall), (800, 350))
        self.assertEqual(windows[0].positions, ((45000, 22, 55, 2),))
        self.assertEqual(playlist_extensions({(3, 5): bytes(8)}), ((), ()))
        raw = b"BCLK0200" + struct.pack(">I", 56) + bytes(33) + b"\1\x31\x40" + struct.pack(">II", 0, 8) + bytes(8)
        self.assertEqual(sound_index(raw), ((2, 2),))
        counts = ((1 << 18) | 2).to_bytes(6, "big")
        table = b"\0\1\x10\x11" + counts + struct.pack(">7I", 14, 12, 0, 0, 1, 0x80000002, 0)
        self.assertEqual(CLPI.parse_access_points(table, 4113, angle_only=True), [(0, 2)])

    def test_preferences_round_trip_and_equal_cut_quality(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            config = app_config_from_mapping({"player": {"menu": "FRA", "region": "b", "country": "fr"}})
            save_app_config(config, path)
            self.assertEqual(load_app_config(path).player, PlayerPreferences("fra", "", "", "FR", "B"))
            self.assertEqual(PlayerPreferences.from_config({"region": "Z", "audio": []}), PlayerPreferences())
            regular = playlist("00800", (0x83, 0x81))
            restricted = playlist("00004", (0x81,))
            nav = read_navigation(Path(folder), playlists={"00800": regular, "00004": restricted, "00801": regular})
            full = PlaylistCandidate("00800.mpls", 100, {"a": [(0, 100)]}, 100, 900)
            reduced = replace(full, path="00004.mpls", duration=100.0004, score=1000)
            french = replace(full, path="00801.mpls", intervals={"a": [(0, 86)]}, score=800)
            self.assertEqual(select_main_playlists([reduced, full], nav, True, 1400), [full.path])
            nav = replace(nav, feature="00800", picture_languages=(("00801", "fra"),),
                          info=replace(nav.info, preferences=config.player))
            self.assertEqual(select_main_playlists([reduced, full, french], nav, True, 1400), [french.path])
