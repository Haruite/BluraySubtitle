"""Small, generated disc structures for read-only DIY checks."""

from io import BytesIO
import json
from pathlib import Path
from struct import pack
from subprocess import CompletedProcess, run
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from src.bdmv.auxiliary import check_auxiliary
from src.bdmv.disc import Clip, Stream, disc_roots, read_disc
from src.bdmv.m2ts import M2TS
from src.bdmv.structures import STNTable
from src.core.tool_paths import tool_path
from src.runtime.gui_runtime_classes.disc_scan_worker import DiscScanWorker
from src.runtime import TaskCancelled
from src.runtime.diy import DiyRequest, preflight, prepare_preflight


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
        result = prepare_preflight(disc, ("00800",), "")
        self.assertEqual(result.clips, ("00001",))
        self.assertEqual(result.check_clips, ("00001", "00015"))
        self.assertFalse(result.blocked, result.findings)
        self.assertEqual(result.related, ("00001",))
        self.assertEqual(result.candidate, 0x1204)
        for name, pid in (("00001", ""), ("00800", "0x1202"), ("00800", "1200")):
            with self.subTest(name=name, pid=pid):
                result = prepare_preflight(disc, (name,), pid)
                self.assertTrue(result.blocked)
                self.assertIsNone(result.candidate)

    def test_an_alternate_angle_reserves_its_hidden_pid_for_the_whole_playlist(self):
        (self.root / "PLAYLIST/00800.mpls").write_bytes(_playlist([0x1201], angle=True))
        clpi, media = _clip_pair({0x1011: b"\x1b\x61", 0x1201: b"\x90eng", 0x1204: b"\x90fra"})
        (self.root / "CLIPINF/00002.clpi").write_bytes(clpi)
        (self.root / "STREAM/00002.m2ts").write_bytes(media)
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        scope = prepare_preflight(disc, ("00800",), "")
        self.assertEqual(scope.clips, ("00001", "00002"))
        self.assertEqual(scope.candidate, 0x1205)
        self.assertTrue(prepare_preflight(disc, ("00800",), "1204").blocked)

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
            worker = DiscScanWorker(str(image.parent), mode, True, [str(image)])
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
        scope = prepare_preflight(disc, ("00800",), "")
        self.assertEqual(scope.candidate, 0x1204)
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

    def test_incomplete_sources_and_failed_checks_cannot_offer_a_pid(self):
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        request = DiyRequest(prepare_preflight(disc, ("00800",), ""), "tsMuxeR")
        ok = {"status": "success", "deep": True, "format": 1, "pmtPid": 256, "pcrPid": 4097,
              "tracks": [{"pid": pid, "codingType": t.coding} for pid, t in disc.transport["00001"].items()]}
        responses = [CompletedProcess([], 0, json.dumps(ok), ""),
                     CompletedProcess([], 1, json.dumps({"status": "failed", "error": "EP_map"}), "")]
        with patch("src.runtime.diy.run_command", side_effect=responses):
            result = preflight(request, Event(), lambda *_: None)
        self.assertEqual(result.verified, 1)
        self.assertEqual(request.scope.candidate, 0x1204)
        self.assertTrue(any(f.blocking and f.clip == "00015" and f.detail == "EP_map" for f in result.findings))
        self.assertIsNone(result.candidate)
        cancel = Event()
        cancel.set()
        with self.assertRaises(TaskCancelled):
            preflight(request, cancel, lambda *_: None)
        (self.root / "PLAYLIST/00001.mpls").write_bytes(b"MPLS")
        with self.assertRaises(ValueError):
            preflight(request, Event(), lambda *_: None)
        disc = read_disc(self.root, lambda: None, lambda *_: None)
        result = prepare_preflight(disc, ("00800",), "")
        self.assertTrue(result.blocked)
        self.assertIsNone(result.candidate)
