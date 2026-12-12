import os
import struct
import tempfile
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from src.bdmv import MPLS
from src.bdmv.access_points import ClipVideo, search_access_points
from src.bdmv.chapter import PlaylistTimeline
from src.bdmv.clpi import CLPI
from src.bdmv.m2ts import M2TS


class M2TSParserTest(unittest.TestCase):
    @staticmethod
    def _transport_packet(
        pid: int, payload: bytes, *, payload_unit_start: bool = False, m2ts: bool = True, pcr: int | None = None
    ) -> bytes:
        header = bytes([
            0x47, ((pid >> 8) & 0x1F) | (0x40 if payload_unit_start else 0), pid & 0xFF,
            0x30 if pcr is not None else 0x10,
        ])
        adaptation = b''
        if pcr is not None:
            adaptation = bytes([
                7, 0x10, (pcr >> 25) & 0xFF, (pcr >> 17) & 0xFF, (pcr >> 9) & 0xFF,
                (pcr >> 1) & 0xFF, ((pcr & 1) << 7) | 0x7E, 0,
            ])
        packet = header + adaptation + payload
        if len(packet) > 188:
            raise ValueError('Synthetic TS payload is too large')
        packet += b'\xff' * (188 - len(packet))
        return (b'\x00' * 4 + packet) if m2ts else packet

    @staticmethod
    def _pes(video_payload: bytes, pts: int) -> bytes:
        pts_bytes = bytes([
            0x21 | (((pts >> 30) & 0x07) << 1),
            (pts >> 22) & 0xFF,
            0x01 | (((pts >> 15) & 0x7F) << 1),
            (pts >> 7) & 0xFF,
            0x01 | ((pts & 0x7F) << 1),
        ])
        return b'\x00\x00\x01\xe0\x00\x00\x80\x80\x05' + pts_bytes + video_payload

    def _write_stream(self, *, m2ts: bool = True, first_clock: int = 90_000, last_clock: int = 180_000) -> str:
        pat = bytes.fromhex('00b00d0001c100000001e10000000000')
        pmt = bytes.fromhex('02b0120001c10000f011f00024f011f00000000000')
        # Real HEVC VPS bytes from a UHD Blu-ray. Its timing fields are 24000/1001.
        vps = bytes.fromhex('40010c01ffff222000000300b00000030000030099148c0c00000fa4000177014000')
        data = b''.join([
            self._transport_packet(0x0000, b'\x00' + pat, payload_unit_start=True, m2ts=m2ts),
            self._transport_packet(0x0100, b'\x00' + pmt, payload_unit_start=True, m2ts=m2ts),
            self._transport_packet(0x1011, self._pes(b'\x00\x00\x01' + vps, first_clock), payload_unit_start=True, m2ts=m2ts, pcr=first_clock),
            self._transport_packet(0x1011, self._pes(b'\x00\x00\x01' + vps, last_clock), payload_unit_start=True, m2ts=m2ts, pcr=last_clock),
        ])
        handle, path = tempfile.mkstemp(suffix='.m2ts' if m2ts else '.ts')
        os.close(handle)
        with open(path, 'wb') as stream:
            stream.write(data)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        return path

    def test_m2ts_tracks_timestamps_frame_rate_and_frame_count(self) -> None:
        parser = M2TS(self._write_stream())
        tracks = parser.get_tracks_info()
        self.assertEqual([(track['pid'], track['codec_type'], track['codec_name']) for track in tracks], [(0x1011, 'video', 'hevc')])
        self.assertEqual(tracks[0]['stream_type_id'], 0x24)
        self.assertEqual(parser.get_first_pts(), 90_000)
        self.assertEqual(parser.get_last_pts(), 180_000)
        self.assertEqual(parser.get_duration(prefer_pcr=False), 90_000)
        self.assertAlmostEqual(parser.read_frame_rate_from_m2ts(), 23.976, places=3)
        self.assertEqual(parser.get_total_frames(), 24)

    def test_indexed_idr_and_non_idr_points_use_exact_pts_for_each_clip_occurrence(self):
        pid = 0x1011
        start = 1_600_000
        pts = (start + 25, start + 44_800)
        # One coarse entry and two fine entries. The first lies just below the
        # requested range after rounding down to the CPI's 512-tick resolution.
        info = CLPI()
        info._cpi = (b'\x00\x01' + struct.pack('>H6sI', pid, ((1 << 18) | 2).to_bytes(6, 'big'), 14)
                     + struct.pack('>III', 12, start >> 19, 0)
                     + b''.join(struct.pack('>I', ((t >> 9) & 0x7ff) << 17 | i) for i, t in enumerate(pts)))
        chapter = SimpleNamespace(file_path='', mark_info={}, in_out_time=[('00001', 800000, 845000)] * 2)
        chapter.timeline = PlaylistTimeline(chapter)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, '00001.m2ts')
            for coding, slices in ((0x1b, (0x65, 0x41)), (0x24, (19 << 1, 21 << 1)), (0x24, (20 << 1, 21 << 1))):
                with self.subTest(coding=coding, slices=slices):
                    with open(path, 'wb') as stream:
                        for timestamp, nal in zip(pts, slices):
                            data = self._pes(b'\x00\x00\x01' + bytes([nal, 1]), timestamp)
                            stream.write(self._transport_packet(pid, data, payload_unit_start=True))
                    video = ClipVideo(path, pid, coding, 24, start, info)
                    with patch('src.bdmv.access_points.clip_video', return_value=video):
                        idrs, keys = search_access_points(chapter, (25, 134800), Event(), lambda value: None)
                    self.assertEqual(idrs, [25, 90025])
                    self.assertEqual(keys, [25, 44800, 90025])

    def test_duration_across_clock_wrap(self) -> None:
        parser = M2TS(self._write_stream(first_clock=(1 << 33) - 45_000, last_clock=45_000))
        for prefer_pcr in (True, False):
            with self.subTest(prefer_pcr=prefer_pcr):
                self.assertEqual(parser.get_duration(prefer_pcr=prefer_pcr, use_pts_fallback=False), 90_000)

    def test_plain_ts_layout_uses_the_same_parser(self) -> None:
        parser = M2TS(self._write_stream(m2ts=False))
        self.assertEqual(parser.get_tracks_info(m2ts=False)[0]['pid'], 0x1011)
        self.assertAlmostEqual(parser.read_frame_rate_from_m2ts(m2ts=False), 23.976, places=3)

    def test_mpls_logical_tracks_follow_stn_position_across_play_items(self) -> None:
        def pair(
                pid: int,
                stream_type: int,
                language: str = '',
                **parameters: object,
        ) -> dict[str, object]:
            attributes: dict[str, object] = {'StreamCodingType': stream_type}
            if language:
                attributes['LanguageCode'] = language
            attributes.update(parameters)
            return {
                'StreamEntry': {'RefToStreamPID': pid},
                'StreamAttributes': attributes,
            }

        parser = MPLS()
        parser.data = {'PlayList': {'PlayItems': [
            {'STNTable': {
                'PrimaryVideoStreamEntries': [pair(
                    0x1011, 0x24, VideoFormat=6, FrameRate=1,
                    DynamicRangeType=1, ColorSpace=1, CRFlag=0, HDRPlusFlag=0,
                )],
                'PrimaryAudioStreamEntries': [
                    pair(0x1100, 0x83, 'und', AudioFormat=6, SampleRate=1),
                    pair(0x1101, 0x81, 'jpn', AudioFormat=3, SampleRate=1),
                ],
                'PrimaryPGStreamEntries': [pair(0x12A2, 0x90, 'jpn')],
            }},
            {'STNTable': {
                'PrimaryVideoStreamEntries': [pair(
                    0x1013, 0x24, VideoFormat=6, FrameRate=1,
                    DynamicRangeType=1, ColorSpace=1, CRFlag=0, HDRPlusFlag=0,
                )],
                'PrimaryAudioStreamEntries': [],
                'PrimaryPGStreamEntries': [pair(0x12A3, 0x90, 'eng')],
            }},
            {'STNTable': {
                'PrimaryVideoStreamEntries': [pair(
                    0x1013, 0x24, VideoFormat=6, FrameRate=1,
                    DynamicRangeType=1, ColorSpace=1, CRFlag=0, HDRPlusFlag=0,
                )],
                'PrimaryAudioStreamEntries': [
                    pair(0x1102, 0x83, 'eng', AudioFormat=6, SampleRate=1),
                    pair(0x1103, 0x81, 'jpn', AudioFormat=6, SampleRate=1),
                ],
                'PrimaryPGStreamEntries': [pair(0x12A3, 0x90, 'eng')],
            }},
        ]}}

        tracks = parser.get_tracks_info()
        self.assertEqual([track['pid'] for track in tracks], [
            0x1011, 0x1100, 0x1101, 0x12A2,
        ])
        self.assertEqual(tracks[0]['_mpls_pid_by_play_item'], (0x1011, 0x1013, 0x1013))
        self.assertEqual(tracks[1]['language'], 'eng')
        self.assertEqual(tracks[1]['_mpls_pid_by_play_item'], (0x1100, None, 0x1102))
        self.assertTrue(tracks[1]['_mpls_append_compatible'])
        self.assertFalse(tracks[2]['_mpls_append_compatible'])
        self.assertEqual(tracks[2]['_mpls_incompatible_fields'], ('AudioFormat',))
        self.assertEqual(tracks[3]['language'], 'jpn')


if __name__ == '__main__':
    unittest.main()
