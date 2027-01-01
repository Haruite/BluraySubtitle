"""Static disc navigation, branch ambiguity and evidence used for selection."""
from dataclasses import replace
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from src.bdmv.auto_selection import series_programs
from src.bdmv.bdj_artwork import _chapter_tiles, atlas_index
from src.bdmv.bdj_project import MenuProject, _onq_tracks
from src.bdmv.bdj_tracks import track_images
from src.bdmv.chapter import Chapter, PlaylistTimeline
from src.bdmv.clpi import CLPI
from src.bdmv.control_data import parse_bdjo, playlist_extensions, sound_index
from src.bdmv.disc import Playlist, PlayItem, Stream, Track
from src.bdmv.episodes import episode_plan
from src.bdmv.hdmv import HDMV, PSR, Playback, Route
from src.bdmv.inspection import DiscInfo, Title, navigation_checks
from src.bdmv.structures.sub_path import SubPath, SubPlayItem
from src.runtime import TaskCancelled
from src.runtime.disc_archive import ArchiveDisc, plan_disc_archive, write_disc_archive
from src.runtime.subpath_export import candidates, export_subpaths, plan_exports
from threading import Event
from src.bdmv.mpls import MPLS
from src.bdmv.menu_ocr import Line
from src.bdmv.menu_text import button_lines, chapter_label_areas
from src.bdmv.menu_versions import chapter_table, interleaved_episodes
from src.bdmv.navigation import (
    MenuTitle, Navigation, _episode_shortcuts, _page_targets, _popup_episode_index, _random_menu_targets,
    _shared_episode_titles, _table_episodes, _trace_buttons, read_navigation,
)
from src.bdmv.selection import PlaylistCandidate, select_main_playlists
from src.bdmv.track_names import _set_stream, episode_commentary_switch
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
    def test_disc_archive_keeps_menu_sources_separate_across_volumes(self):
        base = playlist("00001")
        ig = Track("IG1", 0x1400, Stream(0x91), ("00001",), None)
        item = replace(base.items[0], tracks=base.items[0].tracks + (ig,))
        embedded = replace(base, items=(item,))
        menu = SubPlayItem((("00002", 0), ("00003", 0)), 0, 45000, 0, 0)
        separate = replace(base, subpaths=((3, (menu.window(),)),), sub_items=((menu,),))
        with TemporaryDirectory() as folder:
            source = Path(folder) / "BDMV"
            discs = []
            for group, structure in (("A", embedded), ("B", separate)):
                root = source / group / "Disc"
                bd = root / "BDMV"
                (bd / "PLAYLIST").mkdir(parents=True)
                (bd / "PLAYLIST/00001.mpls").write_bytes(group.encode())
                (bd / "STREAM/SSIF").mkdir(parents=True)
                (bd / "STREAM/SSIF/00001.ssif").write_bytes(b"3D")
                for name in ("00001.m2ts", "00002.M2TS", "00003.m2ts", "00004.m2ts"):
                    (bd / "STREAM" / name).write_bytes(name.encode())
                (root / "other.txt").write_bytes(b"outside")
                info = read_navigation(bd, playlists={structure.name: structure}).info
                discs.append(ArchiveDisc(root, frozenset({"00001.mpls"}), info.menu_files))
            cert = discs[0].root / "CERTIFICATE"
            cert.mkdir()
            (cert / "id.bdmv").write_bytes(b"cert")
            output = Path(folder) / "task.zip"
            plan = plan_disc_archive(source, tuple(discs), output)
            write_disc_archive(plan, Event(), lambda _: None)
            with ZipFile(output) as archive:
                self.assertEqual({name for name in archive.namelist() if not name.endswith("/")}, {
                    "A/Disc/BDMV/PLAYLIST/00001.mpls", "B/Disc/BDMV/PLAYLIST/00001.mpls",
                    "A/Disc/CERTIFICATE/id.bdmv", "A/Disc/BDMV/STREAM/00001.m2ts",
                    "B/Disc/BDMV/STREAM/00002.M2TS", "B/Disc/BDMV/STREAM/00003.m2ts",
                })
                self.assertIn("B/Disc/BDMV/STREAM/SSIF/", archive.namelist())
                self.assertEqual(archive.read("A/Disc/BDMV/PLAYLIST/00001.mpls"), b"A")
                self.assertEqual(archive.read("B/Disc/BDMV/PLAYLIST/00001.mpls"), b"B")

    def test_archive_cancellation_and_racing_output(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "Disc"
            bd = root / "BDMV"
            (bd / "PLAYLIST").mkdir(parents=True)
            (bd / "PLAYLIST/00001.mpls").write_bytes(b"playlist")
            disc = ArchiveDisc(root, frozenset({"00001.mpls"}), frozenset())
            output = Path(folder) / "disc.zip"
            plan = plan_disc_archive(bd, (disc,), output)
            cancel = Event()
            with self.assertRaises(TaskCancelled):
                write_disc_archive(plan, cancel, lambda _: cancel.set())
            self.assertFalse(output.exists())
            output.write_bytes(b"another task")
            with self.assertRaises(FileExistsError):
                write_disc_archive(plan, Event(), lambda _: None)
            self.assertEqual(output.read_bytes(), b"another task")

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

    def test_episode_shortcuts_require_matching_pop_up_chapter_ranges(self):
        buttons = [dict(x=0, y=i * 40, size=(240, 40), chapter=("00008", mark))
                   for i, mark in enumerate((0, 3))]
        top = dict(bogs=[dict(buttons=buttons)], lines=[Line("EP4 Arrival", .99, 2, 2, 200, 30),
                                                       Line("EP5 Departure", .99, 2, 42, 200, 70)])
        pages = []
        for i, group in enumerate(((0, 1, 2), (3, 4))):
            jumps = [dict(id=j, x=0, y=j * 40, size=(120, 40),
                          commands=instruction(0x50400001, 5, mark) + instruction(0x21810000, 1))
                     for j, mark in enumerate(group)]
            pages.append(dict(id=i, popup=True, source=True, bogs=[dict(buttons=jumps)],
                              lines=[Line(text, .99, 3, j * 40 + 2, 90, j * 40 + 30)
                                     for j, text in enumerate(("OP", "A Part", "ED"))]))
        vm = HDMV([0, 1], [b"", instruction(0x42820000, 8, 5)])
        playlist = SimpleNamespace(subpaths=[(3, ())])
        chapter = SimpleNamespace(timeline=SimpleNamespace(marks=range(5)))
        with (
            patch("src.bdmv.navigation._menu_items", return_value=[dict(graphics=True)]),
            patch("src.bdmv.navigation._menu_pages", return_value=pages),
        ):
            def index():
                return _popup_episode_index(None, {"00008": playlist}, [top], vm, 0, None, None, {"00008": chapter}, [])

            self.assertEqual([(t.episode, t.start, t.end) for t in index()], [(4, 1, 4), (5, 4, 6)])
            jumps[-1]["commands"] = instruction(0x42c20000, 8, 2)
            self.assertFalse(index())

        candidates = [PlaylistCandidate(f"{n:05d}.mpls", seconds, {}, seconds * 45000, score)
                      for n, seconds, score in [(2, 3000, 8), (4, 1430, 9), (8, 1440, 2)]]
        nav = Navigation(feature="00008", episode_index="00008", groups=(("00002", "00004"),))
        self.assertEqual(select_main_playlists(candidates, nav, False, 1440), ["00008.mpls"])

    def test_numbered_jumps_override_coarse_joins_but_not_conflicting_buttons(self):
        chapter = SimpleNamespace(in_out_time=[(n, 0, 2400 * 45000) for n in ("00011", "00012")],
                                  mark_info={i: [k * 600 * 45000 for k in range(4)] for i in range(2)})
        chapter.timeline = PlaylistTimeline(chapter)
        starts = (1, 3, 5, 7)
        buttons = [(MenuTitle("00001", f"Episode {i}", first, first + 1), set(starts))
                   for i, first in zip((1, 2, 1, 2), starts)]
        def plan(choices):
            titles = _episode_shortcuts(choices, {"00001": chapter}, ())
            return episode_plan(chapter.timeline, titles)

        self.assertEqual(plan(buttons).starts, starts)
        self.assertEqual([t.heading for t in plan(buttons).titles], ["Episode 1", "Episode 2", "", ""])
        self.assertEqual(plan(buttons[:-1]).starts, (1, 5))
        self.assertEqual(plan(buttons + [(MenuTitle("00001", "Episode 3", 3, 4), set(starts))]).starts, (1, 5))

    def test_register_index_needs_both_tables_and_a_unique_playback_target(self):
        chapter = SimpleNamespace(in_out_time=[("00001", 0, 1200 * 45000)],
                                  mark_info={0: [n * 200 * 45000 for n in range(6)]})
        chapter.timeline = PlaylistTimeline(chapter)
        registers = {40: 6, 41: 1, 42: 3, 43: 5, 60: 2, 61: 2, 62: 2}
        top = Title(0, 0, 0, 0, "", Route(registers=registers))
        title = Title(1, 1, 0, 0, "", Route((Playback("00001"),)))
        info = DiscInfo(titles=(top, top, title))
        buttons = [dict(id=i, size=(100, 30), x=0, y=i * 30, commands=instruction(0x50000001, 2, 41 + i))
                   for i in range(3)]
        pages = [dict(bogs=[dict(buttons=buttons)])]
        chapters = {"00001": chapter}
        titles = _table_episodes(*chapter_table(pages, info, chapters))
        self.assertEqual(episode_plan(chapter.timeline, titles).starts, (1, 3, 5))
        self.assertFalse(any(t.heading for t in titles))
        self.assertIsNone(chapter_table(pages, info, chapters | {"00002": chapter}))
        registers[62] = 3
        self.assertIsNone(chapter_table(pages, info, chapters))
        registers[62] = 2
        buttons.pop()
        self.assertIsNone(chapter_table(pages, info, chapters))

    def test_multiclip_titles_require_a_complete_source_and_chapter_match(self):
        def chapter(clips):
            item = SimpleNamespace(in_out_time=[(clip, 0, 700 * 45000) for clip in clips], angle_count=1,
                                   mark_info={i: [0] for i in range(len(clips))})
            item.timeline = PlaylistTimeline(item)
            return item

        chapters = {"1": chapter("ab"), "2": chapter("cd"), "3": chapter("abcd")}
        titles = (MenuTitle("1", "Episode 1 Spring"), MenuTitle("2", "Episode 2 Summer"))
        projected = tuple(_shared_episode_titles(titles, chapters))
        self.assertEqual([(t.start, t.end, t.text) for t in projected], [(1, 3, "Spring"), (3, 5, "Summer")])
        chapters["3"].stc_ids = (0, 0, 1, 0)
        self.assertFalse(list(_shared_episode_titles(titles, chapters)))
        chapters["3"].stc_ids = (0, 0, 0, 0)
        chapters["3"].mark_info[3] = [1]
        self.assertFalse(list(_shared_episode_titles(titles, chapters)))

    def test_incompatible_chain_requires_every_independent_program_and_matching_tracks(self):
        playlists, tracks, chapters = {}, {}, {}
        for n in ("1", "2"):
            first = playlist(n + "0", duration=1400, clip=n + "0")
            last = playlist(n + "1", audio=(0x81,), clip=n + "1")
            for pl in (first, last, replace(first, name=n, items=first.items + last.items)):
                playlists[pl.name] = pl
                path = pl.name + ".mpls"
                chapters[pl.name] = SimpleNamespace(file_path=path, mark_info={i: [0] for i in range(len(pl.items))})
                tracks[path] = [dict(codec_type="audio", _mpls_append_compatible=pl.name != n,
                                     _mpls_incompatible_fields=("StreamCodingType",) if pl.name == n else ())]

        main = ["2.mpls", "1.mpls"]
        nav = Navigation(sequences=(("2", "1"),))
        chosen, updated = series_programs(main, nav, chapters, playlists, tracks)
        self.assertEqual(chosen, ["20.mpls", "10.mpls"])
        self.assertEqual(updated.episode_sequence("20"), ("20", "10"))
        self.assertEqual(dict(updated.menu_labels)["21"], "Separate program")
        playlists["11"] = playlist("11", audio=(0x83,), clip="11")
        self.assertEqual(series_programs(main, nav, chapters, playlists, tracks), (main, nav))

    def test_audio_dramas_require_complete_episode_and_chapter_matches(self):
        a = playlist("00045", duration=1400, clip="00002")
        b = playlist("00021", duration=1430, clip="00003")
        main = replace(a, name="00090", items=(a.items[0], playlist("1", clip="00005").items[0],
                                               b.items[0], playlist("2", clip="00006").items[0]))
        marks = [0, 90 * 45000]
        chapters = {name: SimpleNamespace(mark_info={0: marks}, angle_count=1) for name in (a.name, b.name)}
        chapters[main.name] = SimpleNamespace(mark_info={0: marks, 1: [0], 2: marks, 3: [0]}, angle_count=1,
                                              in_out_time=main.timeline)
        titles = [MenuTitle(b.name, "EP11 Departure"), MenuTitle(a.name, "EP10 Arrival")]
        extras = [MenuTitle(main.name, "Audio Drama EP10.10 One", 3, 4),
                  MenuTitle(main.name, "Audio Drama EP11.10 Two", 6, 7)]

        def verify(other=b, labels=extras):
            return interleaved_episodes({p.name: p for p in (main, a, other)}, chapters, titles, labels)

        pairs = verify()
        projected = tuple(t for _, regular, extra in pairs for t in (regular, extra))
        plan = episode_plan(PlaylistTimeline(chapters[main.name]), projected)
        self.assertEqual([(w.first, w.after, w.seconds) for w in plan.windows], [(1, 3, 1400), (4, 6, 1430)])
        self.assertEqual([t.episode for t in plan.titles if not t.audio_drama], [10, 11])
        self.assertEqual([t.text for t in plan.titles if t.audio_drama], [t.text for t in extras])
        self.assertFalse(verify(labels=extras[:1]))
        self.assertFalse(verify(labels=[extras[0], replace(extras[1], text="Audio Drama EP12.10 Another")]))
        for change in (dict(stc=1), dict(start=1), dict(tracks=b.items[0].tracks[:1])):
            self.assertFalse(verify(replace(b, items=(replace(b.items[0], **change),))))
        chapters[b.name].mark_info[0] = [0, 90 * 45000 + 1]
        self.assertFalse(verify())

    def test_commentary_switch_must_change_playback_for_every_episode(self):
        def panel(page, target, label, slot):
            switch = instruction(0x50400001, 4, slot) + instruction(0x51c00003, PSR, PSR + target)
            x = 0 if label == "ON" else 110
            buttons = [dict(id=0, x=x, y=30, size=(100, 25), commands=switch, page_link=target)]
            for i in (1, 2):
                play = instruction(0x51400001, 0x80040000) + instruction(0x22800000, i)
                buttons.append(dict(id=i, x=0, y=60 * i, size=(100, 25), commands=play, destination=(f"{i:05d}",)))
            return dict(id=page, bogs=[dict(buttons=buttons)],
                        lines=[Line("Audio commentary", .99, 0, 0, 150, 25), Line(label, .99, x + 2, 32, x + 54, 51)])

        sources = {n: playlist(n, (0x80, 0x80)) for n in ("00001", "00002")}
        pairs = [(n, MenuTitle("00088", "", episode=i), None) for i, n in enumerate(sources, 10)]
        pages = [panel(3, 6, "ON", 2), panel(6, 3, "OFF", 1)]
        labels = episode_commentary_switch(pages, HDMV([], []), 0, {}, pairs, sources)
        self.assertEqual([(n, slot, t.episodes) for n, slot, t in labels],
                         [("00001", "A2", ()), ("00002", "A2", ()), ("00088", "A2", (10, 11))])
        unchanged = instruction(0x51c00001, 0x80010000) + instruction(0x22800000, 2)
        pages[1]["bogs"][0]["buttons"][-1]["commands"] = unchanged
        self.assertFalse(episode_commentary_switch(pages, HDMV([], []), 0, {}, pairs, sources))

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

    def test_numbered_episodes_keep_playback_order_and_exclude_base_layer_copies(self):
        with TemporaryDirectory() as folder:
            bd = Path(folder) / "BDMV"
            index = bd / "JAR/00006/playlists.xml"
            index.parent.mkdir(parents=True)
            shows = [("00089", "Feature", 4100, "00012"), ("00052", "Feature02", 3400, "00004"),
                     ("00091", "Feature02_Blo", 3400, "00004"), ("00042", "WRN_Europe", 310, "00008")]
            entries = [f'<playlist id="{name}" name="{title}" duration="{seconds}"/>'
                       for name, title, seconds, _ in shows]
            pl = {n: playlist(n, clip=c, duration=d) for n, _, d, c in shows}
            ranked = [PlaylistCandidate(n + ".mpls", d, {(c, 0): [(0, d)]}, d, d) for n, _, d, c in shows]
            index.write_text("<disc>" + "".join(entries) + "</disc>", encoding="utf-8")
            self.assertFalse(read_navigation(bd, playlists=pl).sequences)
            pl["00045"] = playlist("00045", duration=35)
            entries.append('<playlist id="45" name="Dub_Credit_AllEpisodes" duration="35"/>')
            index.write_text("<disc>" + "".join(entries) + "</disc>", encoding="utf-8")
            nav = read_navigation(bd, playlists=pl)
            self.assertEqual(select_main_playlists(ranked, nav, False, 1440), ["00089.mpls", "00052.mpls"])
            self.assertEqual(dict(nav.menu_labels)["00091"], "Alternate feature version")
            self.assertEqual(dict(nav.menu_labels)["00042"], "Playback notice")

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

    def test_menu_images_follow_controls_and_preserve_missing_positions(self):
        # Atlas packing order is unrelated to scene order. The middle image
        # is missing but the third title must still belong to chapter three.
        images, groups = atlas_index(b'<sheet xmlns="urn:test"><composite name="x">'
                                    b'<image name="last" x="0" y="0" width="200" height="101"/>'
                                    b'<image name="first" x="200" y="0" width="201" height="100"/>'
                                    b'<group name="words"><image name="a" x="0" y="101" width="87" height="20"/>'
                                    b'<image name="b"/><image name="c" x="87" y="101" width="95" height="20"/>'
                                    b'</group></composite></sheet>')
        buttons = [[("red", ("first",)), ("blue", ("missing",)), ("green", ("last",))]]
        pictures, captions = _chapter_tiles(images, groups.values(), buttons, 3, "eng")
        self.assertEqual(pictures, ("first", "missing", "last"))
        self.assertEqual(captions, ("a", "b", "c"))

    def test_playback_slots_survive_reordered_buttons_and_changed_pids(self):
        def item(duration, *streams):
            audio = [{"StreamEntry": {"RefToStreamPID": pid},
                      "StreamAttributes": {"StreamCodingType": 0x81, "LanguageCode": lang}}
                     for pid, lang in streams]
            return {"INTime": 0, "OUTTime": duration, "STNTable": {"PrimaryAudioStreamEntries": audio}}

        mpls = MPLS()
        mpls.data = {"PlayList": {"PlayItems": [item(30, (0x1103, "fra")),
                                               item(900, (0x1102, "eng"), (0x1100, "zho"))]}}
        rows = mpls.get_tracks_info()
        self.assertEqual([(t["language"], t["_mpls_pid_by_play_item"]) for t in rows],
                         [("eng", (0x1103, 0x1102)), ("zho", (None, 0x1100))])
        layout = {"A1": ("Original", "eng"), "A2": ("Local Dub", "fra")}
        buttons = [[("LOCAL_dub", ("dot", "one")), ("Original", ("dot", "two"))]]
        self.assertEqual(dict(track_images(buttons, layout)), {"A2": ("one",), "A1": ("two",)})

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
        self.assertEqual(parse_bdjo(bdjo()[:8] + bytes(24) + bdjo()[32:], "00000"), obj)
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
