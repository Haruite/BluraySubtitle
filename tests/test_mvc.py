"""Disc stereo selection, transport timing and native Matroska frame boundaries."""

from contextlib import nullcontext
from dataclasses import replace
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from src.bdmv.disc import PlayItem, Playlist, Stream, Track as DiscTrack, mvc_files
from src.bdmv.structures.sub_path import SubPlayItem
from src.domain.media.mkv_container import read_vint
from src.runtime.disc_demux import Clip, DiscMedia, Piece, Source, Track
from src.runtime.mvc import prepare_stereo
from src.runtime.mvc_playback import StereoVideo, playback_stream


def packet(pts, index, picture):
    # Synthetic PID 0x1012 with a small PTS and one slice per PES.
    stamp = b'\x21\0\1' + (2 * pts + 1).to_bytes(2, 'big')
    pes = b'\0\0\1\xe0\0\0\x80\x80\5' + stamp + b'\0\0\1\x74' + picture + b'\0\0\1\x0a'
    padding = 183 - len(pes)
    return b'\0\0\0\0\x47\x50\x12' + bytes((0x30 | index, padding)) + bytes(padding) + pes


def pictures(path):
    stream = BytesIO(path.read_bytes())
    stamp = 0
    while True:
        tag, _ = read_vint(stream, True)
        if tag is None:
            return
        size, _ = read_vint(stream, False)
        if tag in (0x18538067, 0x1f43b675):
            continue
        data = stream.read(size)
        if tag == 0xe7:
            stamp = int.from_bytes(data, 'big')
        if tag == 0xa3:
            pts = stamp + int.from_bytes(data[1:3], 'big', signed=True)
            nals = []
            data = data[4:]
            while data:
                length = int.from_bytes(data[:4], 'big')
                nals.append(data[4:4 + length])
                data = data[4 + length:]
            yield pts, nals


class StereoDiscTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        views = (SubPlayItem((('00001', 0), ('00003', 1)), 100, 235, 0, 50),
                 SubPlayItem((('00005', 2),), 150, 195, 1, 50))
        pip = SubPlayItem((('00007', 0),), 50, 185, 0, 50)
        track = DiscTrack('MVC1', 0x1012, Stream(0x20), ('00001',), 1)
        item = PlayItem('00000', 50, 185, 0, 1, 0, (track,), ('00002',), 0)
        self.playlist = Playlist('00000', (item, replace(item, clip='00004', angles=())),
                                 ((7, ()), (8, ())), 1, frozenset({'3D'}), 0, sub_items=((pip,), views))
        self.source = Source('00000.mpls', ({'_mpls_bucket': 'PrimaryVideoStreamEntries',
                                              '_mpls_slot_index': 0, 'codec_name': 'h264'},), angle=2)
        first = Clip(self.root / '00002.m2ts', 0, 270, 100, 100, 0, 100, 280, 3)
        second = Clip(self.root / '00004.m2ts', 270, 360, 100, 100, 1, 100, 100, 1)
        base = self.root / 'base.264'
        base.write_bytes(b''.join(b'\0\0\1\x09\xf0\0\0\1\x67\x64\0\x28\0\0\1\x68\x80\0\0\1\x65'
                                  + bytes([n]) + b'\0\0\1\x0a' for n in b'ABCD'))
        video = Track('video', 'h264', 'und', (Piece(str(base), 0, 360),), fps='24000/1001',
                      video_clips=((first, 0x1011), (second, 0x1011)))
        self.media = DiscMedia((video,), 360)
        (self.root / '00003.m2ts').write_bytes(packet(200, 0, b'a') + packet(380, 1, b'b') + packet(290, 2, b'c'))
        (self.root / '00005.m2ts').write_bytes(packet(300, 0, b'd'))

    def prepare(self, layout):
        header = SimpleNamespace(data={'AppInfoPlayList': {'MVCBaseViewRFlag': 1}})
        with patch('src.runtime.mvc.playlist_metadata', return_value=(None, self.playlist, header)), \
                patch('src.runtime.mvc.probe_video_geometry', return_value=(1920, 1080, None)), \
                patch('src.runtime.mvc.CLPI') as clpi:
            clpi.return_value.packet_range.return_value = (0, None)
            clpi.parse_access_points.return_value = []
            return prepare_stereo(self.source, self.media, self.root, layout, None, Mock())

    def test_excludes_all_dependent_angles_but_keeps_other_subpaths(self):
        self.assertEqual(mvc_files([self.playlist]), {'00001.m2ts', '00003.m2ts', '00005.m2ts'})
        self.assertEqual(mvc_files([replace(self.playlist, sub_items=())]), {'00001.m2ts'})

    def test_native_pairs_survive_reordered_timestamps_angles_and_clip_changes(self):
        track, = self.prepare('native').tracks
        self.assertEqual(track.stereo_mode, 14)
        blocks = list(pictures(Path(track.pieces[0].path)))
        self.assertEqual([pts for pts, _ in blocks], [0, 2, 1, 3])
        for (_, nals), base, side in zip(blocks, b'ABCD', b'abcd', strict=True):
            self.assertEqual(nals[-2:], [bytes([0x65, base]), bytes([0x74, side])])
            self.assertFalse(any(n[0] & 31 in (10, 11) for n in nals))

    def test_stacking_uses_the_selected_view_and_leaves_2d_alone(self):
        track, = self.prepare('tab').tracks
        self.assertTrue(track.mvc_right)
        self.assertEqual(track.stereo_mode, 3)
        self.assertEqual(Path(track.mvc_path).read_bytes(), b''.join(b'\0\0\1\x74' + bytes([v]) for v in b'abcd'))
        self.playlist = replace(self.playlist, features=frozenset())
        self.assertIs(self.prepare('sbs'), self.media)

    def test_missing_picture_fails_stereo_only(self):
        (self.root / '00003.m2ts').write_bytes(packet(200, 0, b'a') + packet(380, 1, b'b'))
        with self.assertRaises(ValueError):
            self.prepare('native')
        self.assertIs(self.prepare('2d'), self.media)


class StereoStreamTests(TestCase):
    def test_seek_reads_only_requested_frames_and_handles_unaligned_ranges(self):
        requested = []

        def load(video, number, stop):
            def picture(n):
                requested.append(n)
                return nullcontext([memoryview(bytes([n % 256]) * size) for size in (8, 2, 2)])

            video.node = SimpleNamespace(get_frame=picture)
            video.first, video.end = 0, 240000

        with patch.object(StereoVideo, 'load', load), playback_stream('unused.mkv') as url:
            endpoint = urlsplit(url)
            resource = endpoint.path + 'l0/2x2/24000000/10000000.y4m'

            def request(path, start, end):
                connection = HTTPConnection(endpoint.hostname, endpoint.port, timeout=5)
                try:
                    connection.request('GET', path, headers={'Range': f'bytes={start}-{end}'})
                    response = connection.getresponse()
                    return response.status, response.read()
                finally:
                    connection.close()

            header = b'YUV4MPEG2 W4 H2 F24:1 Ip A1:1 C420mpeg2\n'
            self.assertEqual(request(resource, 0, len(header) - 1), (206, header))
            start = len(header) + 180000 * 18 + 15
            self.assertEqual(request(resource, start, start + 10),
                             (206, bytes([180000 % 256]) * 3 + b'FRAME\n' + bytes([180001 % 256]) * 2))
            self.assertEqual(request(resource, len(header) + 240000 * 18, 10**8)[0], 416)
            self.assertEqual(request(resource.replace('l0/', '00800/'), 0, 50)[0], 404)
            self.assertEqual(request('/other.y4m', 0, 50)[0], 404)
            self.assertEqual(requested, [180000, 180001])
