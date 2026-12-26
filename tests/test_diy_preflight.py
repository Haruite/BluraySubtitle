"""Small, generated disc structures for DIY inspection and authoring checks."""

from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
from shutil import copytree
from struct import pack
from subprocess import CompletedProcess, run
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from src.bdmv.auxiliary import check_auxiliary
from src.bdmv.disc import Clip, Stream, disc_roots, read_disc
from src.bdmv.m2ts import M2TS
from src.bdmv.mpls import MPLS
from src.bdmv.structures import STNTable
from src.domain.subtitles.disc_subtitles import Picture, clip_sup
from src.runtime.disc_author import (
    SubtitleEdit, SubtitlePart, _split_pictures, author_batch, author_disc, authoring_scope, plan_authoring, plan_batch,
    replacement_slots, track_sources,
)
from src.core.tool_paths import tool_path
from src.runtime.gui_runtime_classes.disc_scan_worker import DiscScanWorker
from src.runtime import TaskCancelled
from src.runtime.diy import DiyRequest, checked_scope, free_pids, preflight, prepare_preflight, video_groups
from src.runtime.diy_audio import AudioEdit, AudioPart, AudioTrack, audio_error, prepare_audio
from src.runtime.disc_errors import DiscErrorLog


def _playlist(pids, repeats=1, angle=False):
    # Both playlists use the same external IG menu.
    stn = pack(">2xBxBB8x", 1, len(pids), 1)
    stn += pack(">BBH6xBBB3x", 9, 1, 0x1011, 5, 0x1B, 0x61)
    stn += b"".join(pack(">BBH6xBB3sx", 9, 1, pid, 5, 0x90, b"eng") for pid in pids)
    stn += pack(">BB2xH4xBB3sx", 9, 2, 0x1400, 5, 0x91, b"jpn")
    item = b"00001M2TS" + pack(">HxII12x", 17 if angle else 1, 0, 45000)
    if angle:
        item += b"\x02\0" + b"00002M2TS\0"
    item += pack(">H", len(stn)) + stn
    subpath = pack(">xB3xBH9s5xIIHI", 3, 1, 28, b"00015M2TS", 0, 45000, 0, 0)
    items = pack(">2xHH", repeats, 1) + (pack(">H", len(item)) + item) * repeats
    items += pack(">I", len(subpath)) + subpath
    app = pack(">IxB2xQ2x", 14, 1, 1 << 36)
    return (b"MPLS0200" + pack(">II24x", 58, 62 + len(items)) + app
            + pack(">I", len(items)) + items + pack(">IH", 2, 0))


def _clip_pair(streams):
    seq = pack(">IxB4xBxH4xII", 22, 1, 1, 0x1001, 0, 45000)
    entries = b"".join(pack(">HB", pid, len(info)) + info for pid, info in streams.items())
    program = pack(">IxB4xHBx", 10 + len(entries), 1, 0x100, len(streams)) + entries
    clpi = b"HDMV0200" + pack(">II40xI4x", 64, 64 + len(seq), 32) + seq + program
    pat = bytes.fromhex("00b00d0001c100000001e10000000000")
    pmt = pack(">BH", 2, 0xb000 | (13 + 5 * len(streams))) + bytes.fromhex("0001c10000f001f000")
    pmt += b"".join(pack(">BHH", info[0], pid | 0xE000, 0xF000) for pid, info in streams.items()) + bytes(4)
    packets = [pack(">4xBHBx", 0x47, pid | 0x4000, 0x10) + data[:183] for pid, data in [(0, pat), (0x100, pmt)]]
    if len(pmt) > 183:
        packets.append(pack(">4xBHB", 0x47, 0x100, 0x11) + pmt[183:])
    packets.extend([bytes.fromhex("00000000471fff10")] * (32 - len(packets)))
    return clpi, b"".join(packet.ljust(192, b"\xff") for packet in packets)


class DiyTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "BDMV"
        clpi, media = _clip_pair({0x1011: b"\x1b\x61", 0x1200: b"\x90eng", 0x1201: b"\x90eng", 0x1203: b"\x90eng"})
        menu_info, menu = _clip_pair({0x1400: b"\x91jpn", 0x1204: b"\x90jpn"})
        files = {
            "index.bdmv": b"INDX0200" + pack(">I66xI", 78, 26) + (b"\x40" + bytes(11)) * 2 + bytes(2),
            "MovieObject.bdmv": b"MOBJ0200" + pack(">40xH", 1),
            "PLAYLIST/00800.mpls": _playlist([0x1203, 0x1201], 2),
            "PLAYLIST/00001.mpls": _playlist([0x1202]),
            "CLIPINF/00001.clpi": clpi,
            "STREAM/00001.m2ts": media,
            "CLIPINF/00015.clpi": menu_info,
            "STREAM/00015.m2ts": menu,
        }
        for name, data in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if not name.endswith(".m2ts"):
                backup = self.root / "BACKUP" / name
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_bytes(data if name != "CLIPINF/00001.clpi" else data + b"\0")

    def test_shared_pid_reservation_keeps_slot_order_and_isolates_other_playlist_errors(self):
        self.assertEqual(disc_roots(self.root.parent, lambda: None), (self.root,))
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        self.assertEqual(disc.backup_changes, 1)
        main = disc.playlists["00800"]
        self.assertIn("PG UO", main.features)
        self.assertEqual([(t.slot, t.pid) for t in main.items[0].tracks[1:3]], [("PG1", 0x1203), ("PG2", 0x1201)])
        self.assertEqual(disc.hidden(main.items[0]), {0x1200})
        menu = main.items[0].tracks[-1]
        self.assertEqual(menu.sources, ("00015",))
        self.assertEqual(disc.transport["00015"][menu.pid].coding, 0x91)
        result = prepare_preflight(disc, ("00800",))
        self.assertEqual(result.clips, ("00001",))
        self.assertEqual(result.check_clips, ("00001", "00015"))
        self.assertFalse(result.blocked, result.findings)
        self.assertEqual(result.related, ("00001",))
        self.assertEqual(free_pids(disc, result.clips[0])[0], 0x1204)
        self.assertTrue(prepare_preflight(disc, ("00001",)).blocked)

    def test_backup_references_and_manual_checks_survive_an_edit_on_another_list(self):
        raw = _playlist([0x1203, 0x1201]) + bytes(4)
        (self.root / "PLAYLIST/00800.mpls").write_bytes(raw)
        (self.root / "BACKUP/PLAYLIST/00042.mpls").write_bytes(raw)
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        self.assertEqual(disc.references["00001"], {"00001", "00042", "00800"})
        self.assertEqual(Path(disc.chapters["00042"].backup), self.root / "BACKUP/PLAYLIST/00042.mpls")
        edit = SubtitleEdit(("00800",), (), delete_slot=2)
        plan = authoring_scope(disc, (edit,))
        self.assertEqual(plan.targets[0].protected, {"00001": ("00042",)})
        self.assertFalse(plan.removals)
        ordered = authoring_scope(disc, (), pg_orders={"00800": (2, 1)})
        self.assertFalse(ordered.blocked)
        full = checked_scope(ordered, ("00800", "00001"))
        self.assertTrue(any(f.blocking and f.playlist == "00001" for f in full.findings))
        self.assertEqual(full.write_playlists, ("00800",))
        self.assertEqual(ordered.playlists, ("00800",))
        self.assertEqual(MPLS.with_subtitle_order(MPLS.with_subtitle_order(raw, (2, 1)), (2, 1)), raw)

    def test_an_alternate_angle_reserves_its_hidden_pid_for_the_whole_playlist(self):
        (self.root / "PLAYLIST/00800.mpls").write_bytes(_playlist([0x1201], angle=True))
        clpi, media = _clip_pair({0x1011: b"\x1b\x61", 0x1201: b"\x90eng", 0x1204: b"\x90fra"})
        (self.root / "CLIPINF/00002.clpi").write_bytes(clpi)
        (self.root / "STREAM/00002.m2ts").write_bytes(media)
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        scope = prepare_preflight(disc, ("00800",))
        self.assertEqual(scope.clips, ("00001", "00002"))
        self.assertNotIn(0x1204, free_pids(disc, "00002"))

    def test_partial_final_pmt_keeps_the_valid_initial_map(self):
        # A long repeated PMT may lose only its continuation packet at the cut.
        _, source = _clip_pair({0x1100 + i: b"\x81\x31eng" for i in range(36)})
        data = source + source[192:384]
        sections = {}
        tracks = M2TS.read_pmt(BytesIO(data), sections=sections)
        self.assertEqual(len(tracks), 36)
        self.assertEqual(list(M2TS.incomplete_final_pmt(BytesIO(data), len(data), sections)), [(256, 183, 196)])
        complete = data + source[384:576]
        self.assertFalse(list(M2TS.incomplete_final_pmt(BytesIO(complete), len(complete), sections)))

    def test_shared_textst_is_published_once_with_independent_slots_and_backups(self):
        source = self.root / "PLAYLIST/00800.mpls"
        source.write_bytes(_playlist([0x1203, 0x1201]))
        (self.root / "PLAYLIST/00001.mpls").write_bytes(_playlist([0x1201]))
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        names = ("00800", "00001")
        self.assertEqual(video_groups(disc, names), (names,))
        # The second playlist exposes PID 0x1201 but hides 0x1203.
        self.assertEqual(set(replacement_slots(disc, names[:1])), {1, 2})
        available, shared = track_sources(disc, names[:1])
        self.assertFalse(available.restriction)
        self.assertFalse(shared.restriction)
        self.assertEqual(shared.shared, ("00001",))
        removed = authoring_scope(disc, (SubtitleEdit(names[:1], (), delete_slot=2),))
        self.assertFalse(removed.removals)
        self.assertEqual(removed.targets[0].protected, {"00001": names[1:]})
        sub = self.root.parent / "test.srt"
        sub.write_text("1\n00:00:00,100 --> 00:00:00,400\nFirst\nSecond\n\n"
                       "2\n00:00:00,300 --> 00:00:00,800\n" + "A" * 300 + "\n", encoding="utf8")
        font = self.root.parent / "test.otf"
        font.write_bytes(b"OTTO" + bytes(32))
        edit = SubtitleEdit(names, (SubtitlePart(0, 90000, str(sub), -50),), text=True)
        self.assertEqual(video_groups(disc, names, {names[0]}), (names[:1], names[1:]))
        separate = authoring_scope(disc, tuple(replace(edit, names=(n,)) for n in names))
        self.assertEqual([t.output for t in separate.targets], [(3,), (2,)])
        scope = authoring_scope(disc, (edit,))
        self.assertFalse(scope.blocked, scope.findings)
        self.assertFalse(scope.written_pids)
        # Stub the input deep report only. Read back actual newly written structures.
        scope.deep_reports = {clip: {} for clip in scope.check_clips}
        scope.verified = len(scope.deep_reports)
        scope.tool = "tsMuxeR"
        with TemporaryDirectory() as folder, patch("src.runtime.disc_author.require_tool_path", return_value="tsMuxeR"):
            target = Path(folder) / "output"
            with self.assertRaises(ValueError):
                plan_authoring(disc, (edit,), self.root / "output", font=str(font))
            request = plan_authoring(disc, (edit,), target, checked=scope, font=str(font))
            canceled = Event()
            with self.assertRaises(TaskCancelled):
                author_disc(request, canceled, lambda *_: canceled.set())
            self.assertEqual(list(Path(folder).iterdir()), [])
            author_disc(request, Event(), lambda *_: None)
            out = target / "BDMV"
            new = read_disc(out, lambda: None, lambda *_: None)
            for name, pg in zip(names, ("PG3", "PG2")):
                before, after = disc.playlists[name], new.playlists[name]
                self.assertEqual(before.timeline, after.timeline)
                original = before.items[0].tracks
                tracks = after.items[0].tracks
                self.assertEqual(original, tuple(t for t in tracks if t.slot != pg))
                new_track, = (t for t in tracks if t.slot == pg)
                self.assertEqual((new_track.pid, new_track.sources), (0x1800, ("00000",)))
                rel = f"PLAYLIST/{name}.mpls"
                self.assertEqual((out / rel).read_bytes(), (out / "BACKUP" / rel).read_bytes())
            with new.media["00000"].open("rb") as stream:
                report = check_auxiliary(stream, new.clips["00000"], lambda *_: None)
            self.assertEqual(report["tracks"][0]["pesCount"], 4)  # Style and three distinct overlap states.
            self.assertEqual((out / "AUXDATA/00000.otf").read_bytes(), font.read_bytes())
            self.assertEqual(source.read_bytes(), _playlist([0x1203, 0x1201]))
            deletion = SubtitleEdit(names, (), delete_slot=3)
            keep_one = authoring_scope(new, (replace(deletion, names=names[:1]),))
            self.assertFalse(keep_one.removed_text)
            self.assertEqual(keep_one.targets[0].protected, {"00000": names[1:]})
            cleanup = authoring_scope(new, (deletion,))
            self.assertEqual(cleanup.targets[0].original, (3, 2))
            cleanup.deep_reports = {clip: {} for clip in cleanup.check_clips}
            cleanup.verified = len(cleanup.deep_reports)
            cleanup.tool = "tsMuxeR"
            corrected = Path(folder) / "corrected"
            author_disc(plan_authoring(new, (deletion,), corrected, checked=cleanup), Event(), lambda *_: None)
            restored = read_disc(corrected / "BDMV", lambda: None, lambda *_: None)
            self.assertEqual(restored.playlists, disc.playlists)
            self.assertEqual(restored.media.keys(), disc.media.keys())
            self.assertEqual(restored.clips.keys(), disc.clips.keys())
            with self.assertRaises(FileExistsError):
                author_disc(request, Event(), lambda *_: None)

    def test_independent_cuts_share_only_matching_streams_and_preserve_a_third_list(self):
        # The longer cut includes one exclusive clip before the shared clip.
        main = _playlist([0x1201], 2).replace(b"00001M2TS", b"00002M2TS", 1)
        (self.root / "PLAYLIST/00800.mpls").write_bytes(main)
        for name in ("00001", "00003"):
            (self.root / f"PLAYLIST/{name}.mpls").write_bytes(_playlist([0x1201]))
        for folder, suffix in (("CLIPINF", "clpi"), ("STREAM", "m2ts")):
            path = self.root / folder / f"00001.{suffix}"
            path.with_stem("00002").write_bytes(path.read_bytes())
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        part = SubtitlePart(0, 90000, "episode.sup")
        first = SubtitleEdit(("00800",), (replace(part, path=None), replace(part, start=90000, end=180000)),
                             replace_slot=1)
        second = SubtitleEdit(("00001",), (part,), replace_slot=1)
        together = authoring_scope(disc, (first, second))
        self.assertFalse(together.blocked, together.findings)
        self.assertEqual(together.removals, {"00002": {0x1201}})
        self.assertEqual(together.written_pids, {"00002": {0x1202}, "00001": {0x1202}})
        self.assertEqual(together.targets[0].protected, {"00001": ("00003",)})
        self.assertEqual(together.targets[1].reused, {"00001": ("00800",)})
        delayed = replace(second, parts=(replace(part, delay_ms=50),))
        separate = authoring_scope(disc, (first, delayed))
        self.assertEqual(separate.written_pids["00001"], {0x1202, 0x1204})
        self.assertEqual(separate.targets[1].output_pids, (0x1204,))
        self.assertFalse(separate.targets[1].reused)
        # The original ordinal is validated against its source PID before remapping.
        raw = _playlist([0x1201])
        updated = MPLS.with_subtitle(raw, 0x1201, "eng", replace_slot=1, clip_pids=separate.targets[1].clip_pids)
        self.assertEqual(updated, _playlist([0x1204]))

    def test_editing_an_authored_slot_with_different_source_pids_retains_the_other_list(self):
        raw = _playlist([0x1201], 2).replace(b"00001M2TS", b"00002M2TS", 1)
        raw = raw.replace(pack(">H", 0x1201), pack(">H", 0x1203), 1)
        (self.root / "PLAYLIST/00800.mpls").write_bytes(raw)
        (self.root / "PLAYLIST/00001.mpls").write_bytes(_playlist([0x1201]))
        for folder, suffix in (("CLIPINF", "clpi"), ("STREAM", "m2ts")):
            path = self.root / folder / f"00001.{suffix}"
            path.with_stem("00002").write_bytes(path.read_bytes())
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        edit = SubtitleEdit(("00800",), (), delete_slot=1)
        plan = authoring_scope(disc, (edit,))
        self.assertFalse(plan.blocked, plan.findings)
        target, = plan.targets
        self.assertEqual(target.source_pids, {"00002": 0x1203, "00001": 0x1201})
        self.assertEqual(target.protected, {"00001": ("00001",)})
        self.assertEqual(plan.removals, {"00002": {0x1203}})
        self.assertEqual(MPLS.with_subtitle(raw, target.pid, "eng", delete_slot=1, source_pids=target.source_pids),
                         _playlist([], 2).replace(b"00001M2TS", b"00002M2TS", 1))

    def test_damaged_external_graphics_stop_before_any_transport_scan(self):
        (self.root / "PLAYLIST/00800.mpls").write_bytes(_playlist([0x1201]))
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        path = self.root.parent / "external.sup"
        pcs = pack(">HHBHB3xB8x", 1920, 1080, 16, 0, 128, 1)
        window = pack(">BBHHHH", 1, 0, 0, 0, 16, 16)
        palette = bytes.fromhex("000001808080ff")
        edit = SubtitleEdit(("00800",), (SubtitlePart(0, 90000, str(path)),))
        for width, rle in ((2500, b"\x01\0\0"), (1, b"\x01\x01\0\0"), (1, b"\x02\0\0")):
            with self.subTest(width=width, rle=rle), patch("src.runtime.diy.run_command") as scan:
                ods = pack(">HBB3sHH", 0, 0, 192, (4 + len(rle)).to_bytes(3, "big"), width, 1) + rle
                pic = Picture(100, 1000, pcs, window, palette, (ods,), 0)
                path.write_bytes(clip_sup([pic], 1920, 1080, (24000, 1001)))
                plan = authoring_scope(disc, (edit,))
                result = preflight(DiyRequest(plan, "tsMuxeR"), Event(), lambda *_: None)
                self.assertTrue(any(f.blocking and path.name in f.detail for f in result.findings))
                self.assertFalse(result.verified)
                scan.assert_not_called()

    def test_multiple_edits_keep_source_ordinals_and_allocate_distinct_free_pids(self):
        names = ("00800", "00001")
        for name, order in zip(names, ([0x1203, 0x1201], [0x1201, 0x1203])):
            (self.root / f"PLAYLIST/{name}.mpls").write_bytes(_playlist(order))
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        self.assertEqual([(row.slots, row.pids) for row in track_sources(disc, names)],
                         [((1, 2), (0x1203,)), ((2, 1), (0x1201,))])
        add = SubtitleEdit(names, (SubtitlePart(0, 90000, "example.ass"),))
        change = replace(add, replace_slot=2)
        remove = SubtitleEdit(names, (), delete_slot=1)
        edits = (add, remove, change, replace(add, language="jpn"))
        plan = authoring_scope(disc, edits)
        self.assertFalse(plan.blocked, plan.findings)
        self.assertEqual(plan.written_pids, {"00001": {0x1201, 0x1202, 0x1204}})
        self.assertEqual(plan.removals, {"00001": {0x1203}})
        self.assertEqual([(t.pid, t.original, t.output) for t in plan.targets], [
            (0x1202, (0, 0), (2, 2)), (0x1203, (1, 2), (0, 0)),
            (0x1201, (2, 1), (1, 1)), (0x1204, (0, 0), (3, 3)),
        ])
        ordered = authoring_scope(disc, edits, pg_orders={name: (2, 3, 1) for name in names})
        self.assertEqual([t.output for t in ordered.targets], [(1, 1), (0, 0), (3, 3), (2, 2)])
        with self.assertRaises(ValueError):
            authoring_scope(disc, edits, pg_orders={names[0]: (1, 1, 2)})
        with self.assertRaises(ValueError):
            authoring_scope(disc, edits + (replace(add, replace_slot=1),))
        # Even if supplied in the opposite order, both slots refer to the original STN.
        raw = _playlist([0x1203, 0x1201])
        raw = MPLS.with_subtitle(raw, 0x1201, "eng", delete_slot=2)
        raw = MPLS.with_subtitle(raw, 0x1203, "eng", delete_slot=1)
        self.assertEqual(raw, _playlist([]))
        disc.reserved["00001"].update(range(0x1200, 0x1220))
        with self.assertRaisesRegex(ValueError, "00001"):
            authoring_scope(disc, edits)

    def test_joint_plan_maps_audio_by_pid_and_keeps_unselected_tracks_and_hidden_pids(self):
        first, other = names = ("00800", "00001")
        clip, media = _clip_pair({0x1011: b"\x1b\x61", 0x1200: b"\x90eng", 0x1100: b"\x81\x31eng",
                                  0x1101: b"\x81\x31eng", 0x1102: b"\x81\x31eng"})
        (self.root / "CLIPINF/00001.clpi").write_bytes(clip)
        (self.root / "STREAM/00001.m2ts").write_bytes(media)
        raw = _playlist([0x1200])
        audio = Stream(0x81, "eng", 3, 1)
        main = MPLS.with_audio(raw, [(0, 0x1100, audio, {}), (0, 0x1101, audio, {})], ())
        (self.root / f"PLAYLIST/{first}.mpls").write_bytes(main)
        (self.root / f"PLAYLIST/{other}.mpls").write_bytes(MPLS.with_audio(main, [(1, 0x1100, None, {})], ()))
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        sources = list(track_sources(disc, names, audio=True))
        self.assertEqual([s.slots for s in sources], [(1, 0), (2, 1)])
        self.assertTrue(sources[0].restriction)
        hidden = authoring_scope(disc, (), audio_edits=(AudioEdit((first,), (), delete_slot=2),))
        self.assertFalse(hidden.removals)
        self.assertEqual(hidden.audio_targets[0].protected, {"00001": (other,)})
        delete = AudioEdit(names, (), delete_slot=2)
        with self.assertRaises(ValueError):
            authoring_scope(disc, (), audio_edits=(delete,))
        add = AudioEdit(names, ())
        sub = SubtitleEdit(names, (SubtitlePart(0, 90000, "new.sup"),))
        scope = authoring_scope(disc, (sub,), audio_edits=(delete, add, add),
                                audio_orders={first: (3, 1, 2), other: (2, 1)})
        self.assertFalse(scope.blocked, scope.findings)
        self.assertEqual(scope.written_pids, {"00001": {0x1201, 0x1103, 0x1104}})
        self.assertEqual(scope.removals, {"00001": {0x1101}})
        self.assertEqual([(t.pid, t.output) for t in scope.audio_targets],
                         [(0x1101, (0, 0)), (0x1103, (3, 2)), (0x1104, (1, 1))])
        self.assertEqual(MPLS.with_audio(MPLS.with_audio(main, [], (2, 1)), [], (2, 1)), main)
        disc.linked_subtitles = names
        with self.assertRaises(ValueError):
            authoring_scope(disc, (), audio_orders={first: (2, 1)})

    def test_audio_frame_boundaries_use_clip_origin_and_never_mutate_the_source(self):
        path = self.root.parent / "track.ac3"
        frames = [bytes.fromhex("0b770000004040") + bytes([n]) * 121 for n in range(5)]
        path.write_bytes(b"".join(frames))
        track = AudioTrack(0, "ac3", 48000, 2, "stereo", "", "", 0, 14400, (640, 1))
        part = AudioPart(90000, 90000 + 5760, str(path), track, -34)
        prepared = prepare_audio(part, "chi", [("00001", part.end, 90000 - 900)], self.root / "audio",
                                 "", Event(), lambda: None)["00001"]
        # Two complete frames precede the window. The first retained frame starts at +30 ms.
        self.assertEqual((prepared.shift_ms, prepared.frames), (40, 2))
        self.assertEqual(prepared.path.read_bytes(), frames[2] + frames[3])
        self.assertEqual(path.read_bytes(), b"".join(frames))
        split = prepare_audio(replace(part, start=0, end=14400, delay_ms=0), "chi",
                              [("00001", 4500, 0), ("00002", 14400, 4500)], self.root / "whole",
                              "", Event(), lambda: None)
        self.assertEqual([(t.frames, t.shift_ms) for t in split.values()], [(2, 0), (3, 14)])
        self.assertEqual(b"".join(t.path.read_bytes() for t in split.values()), path.read_bytes())
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        playlist = disc.playlists["00800"]
        self.assertTrue(audio_error(AudioEdit(("00800",), (part,)), playlist))
        first = replace(part, start=0, end=90000, delay_ms=0)
        self.assertFalse(audio_error(AudioEdit(("00800",), (first, part)), playlist))
        self.assertTrue(audio_error(AudioEdit(("00800",), (first, replace(part, start=89999))), playlist))

    def test_pg_reorder_only_changes_selected_stn_and_backup(self):
        raw = _playlist([0x1203, 0x1201])
        for name in ("00800", "00001"):
            (self.root / f"PLAYLIST/{name}.mpls").write_bytes(raw)
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        disc.menu_references["00800", "PG1"] = ("IG 00015 · 3/7",)
        orders = {"00800": (2, 1)}
        scope = authoring_scope(disc, (), pg_orders=orders)
        self.assertFalse(scope.written_pids)
        self.assertEqual(scope.related, ("00001",))
        scope.deep_reports = {clip: {} for clip in scope.check_clips}
        scope.verified = len(scope.deep_reports)
        scope.tool = "tsMuxeR"
        with TemporaryDirectory() as folder, patch("src.runtime.disc_author.require_tool_path", return_value="tsMuxeR"):
            request = plan_authoring(disc, (), Path(folder) / "output", pg_orders=orders, checked=scope)
            log = DiscErrorLog(folder)
            reports = []
            out = author_disc(request, Event(), lambda *_: None, compared=reports.append, error_log=log) / "BDMV"
            self.assertIsNone(log.path)
            report, = reports
            self.assertIn("PG1 → PG2 · IG 00015 · 3/7", report.path.read_text(encoding="utf8"))
            self.assertTrue(any("0x1203" in source and "PG2" in output
                                for _, _, source, output, _ in report.rows))
            self.assertFalse((out / report.path.name).exists())
            for base in (out, out / "BACKUP"):
                self.assertEqual((base / "PLAYLIST/00800.mpls").read_bytes(), _playlist([0x1201, 0x1203]))
            self.assertEqual((out / "PLAYLIST/00001.mpls").read_bytes(), raw)
            for relative in ("STREAM/00001.m2ts", "CLIPINF/00001.clpi", "STREAM/00015.m2ts"):
                self.assertEqual((out / relative).read_bytes(), (self.root / relative).read_bytes())

    def test_batch_keeps_verified_discs_and_continues_after_a_volume_failure(self):
        (self.root / "PLAYLIST/00001.mpls").write_bytes(_playlist([0x1201]))
        with TemporaryDirectory() as folder, patch("src.runtime.disc_author.require_tool_path", return_value="tsMuxeR"):
            base = Path(folder)
            target = base / "output"
            requests = []
            for n, language in enumerate(("eng", "fra", "jpn")):
                root = copytree(self.root, base / str(n) / "BDROM/BDMV")
                disc = read_disc(root, lambda: None, lambda *_: None)
                sub = base / f"{n}.srt"
                sub.write_text(f"1\n00:00:00,100 --> 00:00:00,400\nVolume {n}\n", encoding="utf8")
                edit = SubtitleEdit(("00001",), (SubtitlePart(0, 90000, str(sub)),), language, text=True)
                scope = authoring_scope(disc, (edit,))
                scope.deep_reports = {clip: {} for clip in scope.check_clips}
                scope.verified = len(scope.check_clips)
                scope.tool = "tsMuxeR"
                request = plan_authoring(disc, (edit,), target, checked=scope, font=b"OTTO" + bytes(32))
                requests.append(request)
                relaxed = plan_authoring(disc, (edit,), target, checked=scope, font=request.font, compatible=False)
                self.assertIsNone(relaxed.scope.deep_reports)
            stop = Event()
            canceled = base / "canceled"
            batch = plan_batch([replace(r, destination=canceled) for r in requests])

            def cancel_second(value, total, _):
                if value * 3 > total:
                    stop.set()

            with self.assertRaises(TaskCancelled):
                author_batch(batch, stop, cancel_second)
            self.assertEqual(list(canceled.iterdir()), [canceled / "01 - 0"])
            self.assertTrue((canceled / "01 - 0/BDMV/index.bdmv").is_file())

            (base / "1.srt").write_text("Changed since planning", encoding="utf8")
            result = author_batch(plan_batch(requests), Event(), lambda *_: None)
            self.assertEqual(result.completed, 2)
            self.assertEqual(len(result.failures), 1)
            self.assertIn("02 - 1", result.failures[0])
            self.assertIn("1.srt", result.failures[0])
            self.assertEqual(sorted(p.name for p in target.iterdir()), ["01 - 0", "03 - 2"])
            with self.assertRaises(FileExistsError):
                author_batch(plan_batch(requests), Event(), lambda *_: None)
            languages = []
            for volume in sorted(target.iterdir()):
                disc = read_disc(volume / "BDMV", lambda: None, lambda *_: None)
                track, = [t for t in disc.playlists["00001"].items[0].tracks if t.pid == 0x1800]
                languages.append(track.stream.language)
            self.assertEqual(languages, ["eng", "jpn"])

    def test_overlapping_timelines_and_trimmed_clip_origins(self):
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        result = prepare_preflight(disc, ("00800", "00001"))
        self.assertEqual(result.check_clips, ("00001", "00015"))
        self.assertFalse(any(f.blocking and f.playlist == "00800" for f in result.findings))
        playlist = disc.playlists["00800"]
        with self.assertRaises(ValueError):
            authoring_scope(disc, (SubtitleEdit(("00800",), (), text=True),))
        left, right = playlist.items
        playlist = replace(playlist, items=(replace(left, start=4500), replace(right, clip="00002", start=20000)))
        disc.clips["00002"] = replace(disc.clips["00001"], windows={0: (19000, 45000)})
        frame = Picture(79000, 87000, b"", b"", b"", (), 0)
        (_, first), (_, second) = _split_pictures(disc, playlist, [frame])
        self.assertEqual((first[0].start, first[0].end), (88000, 90000))
        self.assertEqual((second[0].start, second[0].end), (2000, 8000))
        raw = _playlist([0x1203, 0x1201])
        updated = MPLS.with_subtitle(raw, 0x1201, "fra", replace_slot=2)
        last = raw.rindex(b"eng")
        self.assertEqual(updated, raw[:last] + b"fra" + raw[last + 3:])
        with self.assertRaises(ValueError):
            MPLS.with_subtitle(raw, 0x1203, "fra", replace_slot=2)

    def test_menu_orders_episodes_and_damaged_navigation_falls_back_without_replaying_the_menu(self):
        playlists = self.root / "PLAYLIST"
        stream = self.root / "STREAM"
        marks = b"".join(pack(">xBH10x", 1, i) for i in range(999))
        (playlists / "00001.mpls").write_bytes(
            _playlist([], repeats=999)[:-6] + pack(">IH", 2 + len(marks), 999) + marks)
        for name, clip in (("00800", "00002"), ("00002", "00003"), ("00003", "00002")):
            data = _playlist([0x1200]).replace(b"00001M2TS", (clip + "M2TS").encode())
            (playlists / (name + ".mpls")).write_bytes(data)
            (stream / (clip + ".m2ts")).write_bytes(bytes(6144))

        # The only button jumps to title 1, which plays 00800 then jumps to
        # title 2. That title plays 00002 and returns to the top menu.
        def entry(n):
            return pack(">B5xH4x", 0x40, n)

        def jump(n):
            return pack(">III", 0x21810000, n, 0)

        def play(n):
            return pack(">6I", 0x50400001, 5, n, 0x22000000, 5, 0)

        index = entry(0) * 2 + pack(">H", 2) + entry(1) + entry(2)
        (self.root / "index.bdmv").write_bytes(b"INDX0200" + pack(">I66xI", 78, len(index)) + index)
        objects = (play(1), play(800) + jump(2), play(2) + jump(0))
        body = pack(">4xH", len(objects)) + b"".join(pack(">2xH", len(o) // 12) + o for o in objects)
        (self.root / "MovieObject.bdmv").write_bytes(b"MOBJ0200" + pack(">32xI", len(body)) + body)
        page = pack(">B3xB20xB2xB33xH", 0x80, 1, 1, 1, 1) + jump(1)
        ig = pack(">HH4xB", 1920, 1080, 0xc0) + len(page).to_bytes(3, "big") + page
        pes = b"\x00\x00\x01\xbd" + pack(">HB2xBH", len(ig) + 6, 0x80, 0x18, len(ig)) + ig
        (stream / "00015.m2ts").write_bytes((pack(">4xBHB", 0x47, 0x5400, 0x10) + pes).ljust(192, b"\xff"))

        def selected():
            worker = DiscScanWorker(str(self.root.parent), 1, "series", [], episode_seconds=1)
            rows = []
            worker.playlists_ready.connect(lambda _, disc: rows.extend(
                Path(p).stem for p in disc.chapters if p in disc.main_playlists))
            worker.run()
            self.assertFalse(worker.error, worker.error)
            return rows

        self.assertEqual(selected(), ["00800", "00002"])
        (self.root / "MovieObject.bdmv").write_bytes(b"MOBJ")
        self.assertEqual(selected(), ["00002", "00003"])

    def test_mixed_inputs_keep_their_own_playlists_tracks_and_timing_without_staging(self):
        tool = tool_path("TS_MUXER_PATH")
        if not tool or not tool_path("LIBUDFREAD_PATH"):
            self.skipTest("The ISO integration check requires libudfread and Haruite/tsMuxer")
        if b"--bdmv-to-iso" not in run([tool, "--help"], capture_output=True, timeout=10).stdout:
            self.skipTest("This tsMuxeR cannot write UDF test images")
        image = self.root.parent / "Disc 1.ISO"
        run([tool, "--bdmv-to-iso", self.root, image], capture_output=True, timeout=30, check=True)
        self.assertCountEqual(disc_roots(image.parent, lambda: None), [self.root, image])
        folder = read_disc(self.root, lambda: None, lambda *_: None)
        disc = read_disc(image, lambda: None, lambda *_: None)
        self.assertEqual(disc.playlists, folder.playlists)
        self.assertEqual(disc.transport, folder.transport)
        self.assertEqual(disc.sizes, folder.sizes)
        self.assertEqual(disc.findings, folder.findings)
        for mode in (1, 3, 4):
            worker = DiscScanWorker(str(image.parent), mode, "movie", [str(image)])
            worker.run()
            self.assertFalse(worker.error, worker.error)
            self.assertEqual(list(worker.discs), [str(image), str(image.parent)])
            inside, outside = [
                inventory.playlists[str(Path(root) / "BDMV/PLAYLIST/00800.mpls")]
                for root, inventory in worker.discs.items()
            ]
            self.assertEqual(inside.chapter.in_out_time, outside.chapter.in_out_time)
            self.assertEqual(inside.detail, outside.detail)
            self.assertEqual(inside.stream_files, outside.stream_files)
            if mode != 1:
                self.assertEqual([t['pid'] for t in inside.tracks], [t['pid'] for t in outside.tracks])
                self.assertTrue(inside.tracks)
                self.assertEqual(inside.tracks[0]['_mpls_source_path'], inside.path)
        self.assertCountEqual(image.parent.iterdir(), [image, self.root])
        scope = prepare_preflight(disc, ("00800",))
        self.assertEqual(free_pids(disc, scope.clips[0])[0], 0x1204)
        with image.open("ab") as stream:
            stream.write(b"x")
        with self.assertRaisesRegex(ValueError, "Disc contents changed"):
            preflight(DiyRequest(scope, tool), Event(), lambda *_: None)

    def test_pip_associations_preserve_following_tracks_and_alignment(self):
        def entry(pid, attrs):
            return pack(">BBH6xB", 9, 1, pid, 5) + attrs

        body = pack(">2x4xBBB5x", 1, 1, 1)
        body += entry(0x1201, b"\x90eng\0")
        body += entry(0x1a00, b"\xa1\x31eng") + b"\x01\0\x02\0"
        body += entry(0x1b00, b"\x1b\x61\0\0\0") + b"\x02\0\x01\x02\x01\0\x01\0"
        raw = pack(">H", len(body)) + body
        table = STNTable.from_bytes(raw)
        video, = table["SecondaryVideoStreamEntries"]
        self.assertEqual(video["StreamEntry"]["RefToStreamPID"], 0x1b00)
        self.assertEqual(table.calculate_display_size(), len(body))
        self.assertEqual(table.to_bytes(), raw)
        with self.assertRaises(ValueError):
            STNTable.from_bytes(raw[:-1])

    def test_textst_missing_dialog_cannot_pass_a_full_scan(self):
        def packet(segment, cc):
            pes = b"\0\0\1\xbf" + pack(">H", len(segment)) + segment
            padding = 183 - len(pes)
            return pack(">4xBHBB", 0x47, 0x5800, 0x30 | cc, padding) + bytes(padding) + pes

        style = packet(b"\x81\0\x01\0\0\x01", 0)
        dialog = packet(b"\x82\0\x0c" + bytes(12), 1)
        clip = Clip({0x1800: Stream(0x92)}, {}, 2, False, text_only=True)
        report = check_auxiliary(BytesIO(style + dialog), clip, lambda *_: None)
        self.assertEqual(report["tracks"][0]["pesCount"], 2)
        with self.assertRaises(ValueError):
            check_auxiliary(BytesIO(style + bytes.fromhex("00000000471fff10") + bytes(184)), clip, lambda *_: None)

    def test_only_successful_checks_are_reused_across_selections_on_the_same_snapshot(self):
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        request = DiyRequest(prepare_preflight(disc, ("00800",)), "tsMuxeR")
        ok = {"status": "success", "deep": True, "format": 1, "pmtPid": 256, "pcrPid": 4097,
              "tracks": [{"pid": pid, "codingType": t.coding} for pid, t in disc.transport["00001"].items()]}
        responses = [CompletedProcess([], 0, json.dumps(ok), ""),
                     CompletedProcess([], 1, json.dumps({"status": "failed", "error": "EP_map"}), "")]
        canceled = Event()

        def cancel_after_first(done, total, _):
            if done >= disc.sizes["00001"]:
                canceled.set()

        with patch("src.runtime.diy.run_command", side_effect=responses):
            with self.assertRaises(TaskCancelled):
                preflight(request, canceled, cancel_after_first)
            result = preflight(request, Event(), lambda *_: None)
        self.assertEqual(result.reused_clips, ["00001"])
        self.assertEqual(result.verified, 1)
        self.assertTrue(any(f.blocking and f.clip == "00015" and f.detail == "EP_map" for f in result.findings))
        retry = DiyRequest(prepare_preflight(disc, ("00001", "00800")), "tsMuxeR")
        menu = dict(ok, tracks=[{"pid": p, "codingType": t.coding} for p, t in disc.transport["00015"].items()])
        with patch("src.runtime.diy.run_command", side_effect=[CompletedProcess([], 0, json.dumps(menu), "")]):
            second = preflight(retry, Event(), lambda *_: None)
            third = preflight(request, Event(), lambda *_: None)
        self.assertEqual(second.reused_clips, ["00001"])
        self.assertEqual(second.verified, 2)
        self.assertEqual(third.reused_clips, ["00001", "00015"])
        self.assertFalse(third.blocked)
        cancel = Event()
        cancel.set()
        with self.assertRaises(TaskCancelled):
            preflight(request, cancel, lambda *_: None)
        (self.root / "PLAYLIST/00001.mpls").write_bytes(b"MPLS")
        with self.assertRaises(ValueError):
            preflight(request, Event(), lambda *_: None)
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        result = prepare_preflight(disc, ("00800",))
        self.assertTrue(result.blocked)
