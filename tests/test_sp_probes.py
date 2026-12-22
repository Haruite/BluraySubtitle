"""SP probe reuse must preserve output formats, ordering and manual track policy."""
from contextvars import ContextVar
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.bdmv.extra_content import ExtraContent
from src.bdmv.menu_ocr import Line
from src.runtime import TaskCancelled, sp_cache, sp_video


class ExtraProbeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(sp_cache, "recognition_cache_directory", return_value=self.root))
        self.enterContext(patch.object(sp_cache, "tool_path", return_value=sys.executable))
        self.ocr = SimpleNamespace(enabled=True, version=b"test", read=lambda image: [
            Line("Copyright Notice", .99, 0, 0, 140, 42, (image, 0, 0))])
        self.cancel = Event()

    def scan(self, paths, *, recognize=True, seconds=5, audio=False):
        def rows():
            for i, path in enumerate(paths):
                yield ({"row": i, "m2ts_paths": [str(path)], "duration": seconds}, False,
                       {"classified_type": "video", "has_audio": audio, "content": ExtraContent()})
        return list(sp_video.scan_pictures(rows(), recognize, self.ocr, self.cancel))

    def test_still_sample_is_used_once_and_never_replaces_switch_or_format(self):
        clip = self.root / "card.m2ts"
        clip.touch()
        with (patch.object(sp_video, "M2TS") as parser, patch.object(sp_video, "_frame") as frame,
              patch.object(sp_video, "_still_sample", return_value=(True, bytes([180]) * (768 * 432 * 3))) as sample):
            parser.return_value.get_tracks_info.return_value = [{"pid": 4113, "codec_type": "video", "codec_name": "h264"}]
            parser.return_value.count_video_frames_up_to.return_value = 1
            rows = self.scan([clip, clip])
            first = rows[0][3]["content"]
            self.assertEqual(first.label, "Copyright notice")
            self.assertTrue(first.preview)
            self.assertEqual(rows[1][3]["content"], first)
            self.assertEqual(self.scan([clip])[0][3]["content"], first)
            off = self.scan([clip], recognize=False)[0]
            self.assertEqual(off[2], "single_frame")
            self.assertEqual(off[3]["content"], ExtraContent())
            self.assertEqual(sample.call_count, 1)
            frame.assert_not_called()
            clip.write_bytes(b"updated")
            self.scan([clip])
            self.ocr.version = b"other"
            self.scan([clip])
            self.scan([clip], seconds=12)
            self.assertEqual(sample.call_count, 4)

    def test_virtual_members_use_their_own_key_and_the_container_stamp(self):
        iso = self.root / "disc.iso"
        iso.touch()
        a, b = (iso / "BDMV/STREAM" / name for name in ("00001.m2ts", "00002.m2ts"))
        context = ContextVar("selected_tool")
        context.set("configured")
        def decode(request, cancel):
            self.assertEqual(context.get(), "configured")
            return sp_video.Picture(black=request.path == str(a))

        with patch.object(sp_video, "_decode", side_effect=decode) as probe:
            self.scan([a, b], recognize=False, audio=True)
            probe.assert_not_called()
            for _ in range(2):
                rows = self.scan([b, a, b], audio=True)
                self.assertEqual([(i, result["content"].omit) for i, _, _, result in rows],
                                 [(0, False), (1, True), (2, False)])
            self.assertEqual(probe.call_count, 2)
            iso.write_bytes(b"updated")
            self.scan([b, a], audio=True)
            self.assertEqual(probe.call_count, 4)

    def test_failed_or_cancelled_reads_do_not_hide_a_later_success(self):
        clip = self.root / "clip.m2ts"
        clip.touch()
        def stop(request, cancel):
            cancel.set()
            return sp_video.Picture()
        with patch.object(sp_video, "_decode", side_effect=stop):
            with self.assertRaises(TaskCancelled):
                self.scan([clip])
        self.cancel.clear()
        with patch.object(sp_video, "_decode", side_effect=[
                sp_video.Picture(complete=False), sp_video.Picture(black=True)]) as probe:
            self.assertFalse(self.scan([clip])[0][3]["content"].omit)
            self.assertTrue(self.scan([clip])[0][3]["content"].omit)
            self.assertEqual(probe.call_count, 2)
