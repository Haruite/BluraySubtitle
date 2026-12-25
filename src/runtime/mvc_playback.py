"""Decode bounded, independently seekable MVC windows for mpv's external video clock."""

from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager
from contextvars import copy_context
from fractions import Fraction
from functools import lru_cache
from http.server import ThreadingHTTPServer
from pathlib import Path
import re
import secrets
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread

from src.bdmv.chapter import PTS_HZ
from src.bdmv.clpi import CLPI
from src.bdmv.disc import playlist_metadata
from src.core import disc_files
from src.core.disc_stream import RangeHandler
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path, tool_path
from src.exports.utils import print_terminal_line, run_command
from src.runtime import TaskCancelled
from src.runtime.mvc import transport_pictures

_WINDOW = 4


class DiscViews:
    """Use matching AVC and MVC access points in the requested PlayItem, including ISO extents."""

    def __init__(self, root, name, angle=1):
        self.root = Path(root)
        self.folder = self.root / "BDMV"
        self.angle = angle
        with disc_files.session(self.root):
            chapter, self.playlist, mpls = playlist_metadata(str(self.folder / "PLAYLIST" / (name + ".mpls")))
        if not self.playlist or "3D" not in self.playlist.features:
            raise ValueError("Missing stereoscopic playlist")
        self.timeline = chapter.for_angle(angle).timeline
        self.right = bool(mpls.data["AppInfoPlayList"]["MVCBaseViewRFlag"])
        self.starts = [item.start for item in self.timeline.items]
        # A per-instance cache releases all CLPI data with the player.
        self.index = lru_cache(maxsize=4)(self._index)

    def _index(self, number):
        item = self.playlist.items[number]
        interval = self.timeline.items[number]
        base = next(t for t in item.tracks if t.slot == "V1")
        side = next(t for t in item.tracks if t.slot == "MVC1" and t.stream.coding == 0x20)
        sub, = (s for s in self.playlist.sub_items[side.subpath] if s.sync_item == number)
        name, stc = sub.clips[self.angle - 1 if item.angles else 0]
        shift = (sub.start - sub.sync_pts) * 2

        def view(clip, clock, pid, dependent):
            clpi = CLPI(str(self.folder / "CLIPINF" / (clip + ".clpi")), strict=False)
            start, end = clpi.packet_range(clock)
            entries = CLPI.parse_access_points(clpi.mvc_cpi, pid) if dependent else clpi.access_points(pid)
            points = [(pts, pos) for pts, pos in entries if start <= pos and (end is None or pos < end)]
            if not points:
                raise ValueError("Missing MVC access points")
            return self.folder / "STREAM" / (clip + ".m2ts"), pid, points, end

        return view(interval.stem, interval.stc, base.pid, False), view(name, stc, side.pid, True), shift

    def window(self, frame, rate, folder, stop):
        ticks = round(frame * PTS_HZ / rate)
        index = bisect_right(self.starts, ticks + round(PTS_HZ / rate / 2)) - 1
        item = self.timeline.items[index]
        time = item.source_in + max(0, ticks - item.start)
        with disc_files.session(self.root):
            base, side, shift = self.index(index)
            # CPI timestamps are truncated to 512 ticks. Include an earlier entry point
            # and a complete trailing GOP for open-GOP references and B pictures.
            def span(view, target):
                path, pid, points, end = view
                left = max(0, bisect_right(points, target, key=lambda p: p[0]) - 2)
                right = bisect_right(points, target + PTS_HZ * _WINDOW, key=lambda p: p[0]) + 1
                limit = points[right][1] if right < len(points) else end
                _, start = points[left]
                # Never fall back to a full clip scan on a damaged or truncated index.
                if target - points[left][0] > 6 * PTS_HZ:
                    raise ValueError("Incomplete MVC index")
                bound = start + (128 << 20) // 192
                return transport_pictures(path, pid, start, min(limit or bound, bound), stop)

            def save(view, delta, file):
                times = []
                with file.open("xb") as out:
                    for pts, data in span(view, time + delta):
                        times.append(pts - delta)
                        out.write(data)
                return times

            left = folder / "base.264"
            right = folder / "view.mvc"
            times = save(base, 0, left)
            if not times or times != save(side, shift, right):
                raise ValueError("Mismatched MVC view clock")
        first = round((item.start + times[0] - item.source_in) * rate / PTS_HZ)
        last = min(round(item.end * rate / PTS_HZ), frame + round(rate * _WINDOW))
        return left, right, first, last


class MatroskaViews:
    """Seek the selected AVC/MVC track and keep the first packet's presentation timestamp."""

    def __init__(self, source, stream_index, right):
        self.source = str(source)
        self.index = stream_index
        self.right = right

    def window(self, frame, rate, folder, stop):
        # A single demux gives us Annex B and the actual clock of the preceding keyframe.
        # Negative timestamps are relative to the requested seek point.
        start = max(0, frame / rate - 1)
        result = run_command(
            [require_tool_path("FFMPEG_PATH"), "-nostdin", "-v", "error", "-ss", f"{float(start):.6f}",
             "-i", self.source, "-t", str(_WINDOW + 2), "-avoid_negative_ts", "disabled", "-map", f"0:{self.index}",
             "-c:v", "copy", "-bsf:v", "h264_mp4toannexb", "-f", "tee", "[f=h264]views.264|[f=framecrc]pipe:1"],
            cwd=str(folder), capture_output=True, text=True, encoding="utf-8", errors="replace", cancel_event=stop,
        )
        file = folder / "views.264"
        if result.returncode or not file.is_file():
            raise ValueError("Cannot extract the indexed Matroska view")
        scale = None
        for line in result.stdout.splitlines():
            if line.startswith("#tb 0:"):
                scale = Fraction(line.partition(":")[2].strip())
            elif line.startswith("0,") and scale:
                pts = int(line.split(",")[2])
                first = round((start + pts * scale) * rate)
                return file, None, first, frame + round(rate * _WINDOW)
        raise ValueError("Missing Matroska packet clock")


class StereoVideo:
    """A virtual, constant-rate Y4M file. Only the current short window is materialized."""

    def __init__(self, source, width, height, rate, frames):
        self.source, self.rate = source, rate
        self.width, self.height = 2 * width, height
        self.header = (f"YUV4MPEG2 W{self.width} H{height} F{rate.numerator}:{rate.denominator} "
                       "Ip A1:1 C420mpeg2\n").encode("ascii")
        self.stride = 6 + self.width * height * 3 // 2
        self.size = len(self.header) + self.stride * frames
        self.first = self.end = 0
        self.node = self.temp = None

    def close(self):
        self.node = None
        self.first = self.end = 0
        if self.temp:
            self.temp.cleanup()
            self.temp = None

    def load(self, frame, stop):
        import vapoursynth as vs

        self.close()
        if not hasattr(vs.core, "mvc"):
            plugins = tool_path("PLUGIN_PATH")
            if plugins:
                vs.core.std.LoadAllPlugins(plugins)
        self.temp = TemporaryDirectory(prefix="bluraysubtitle-mvc-")
        path, dependent, first, end = self.source.window(frame, self.rate, Path(self.temp.name), stop)
        self.node = vs.core.mvc.Source(
            str(path), dependent=str(dependent) if dependent else None, stack="sbs", swaplr=self.source.right,
            fpsnum=self.rate.numerator, fpsden=self.rate.denominator, showprogress=False, cachesize=192,
        )
        if (self.node.width, self.node.height) != (self.width, self.height):
            raise ValueError("Unexpected MVC picture size")
        self.first = first
        self.end = min(end, first + self.node.num_frames)
        if not first <= frame < self.end:
            raise ValueError("Missing MVC picture")

    def picture(self, number, stop):
        if not self.first <= number < self.end:
            self.load(number, stop)
        with self.node.get_frame(number - self.first) as frame:
            planes = [frame[i] for i in range(3)]
            return b"".join([b"FRAME\n", *(p if p.c_contiguous else p.tobytes() for p in planes)])



def _geometry(width, height, fps, duration):
    width, height = int(width), int(height)
    rate = min((Fraction(n, d) for n, d in ((24000, 1001), (24, 1), (25, 1), (30000, 1001),
                                            (50, 1), (60000, 1001))), key=lambda r: abs(float(r) - fps))
    frames = round(duration * rate)
    if (not 0 < width <= 1920 or not 0 < height <= 1080 or width % 2 or height % 2
            or abs(float(rate) - fps) > .001 or not 0 < frames <= 10_000_000):
        raise ValueError("Invalid Blu-ray 3D geometry")
    return width, height, rate, frames


class _VideoHandler(RangeHandler):
    def _report(self, error):
        print_terminal_line(translate_text("MVC playback failed for {path}: {error}").format(
            path=self.server.path, error=error), translate=False)

    def _resource(self):
        server = self.server
        if not self.path.startswith(server.route):
            return
        match = re.fullmatch(r"(\d{5}|[lr]\d{1,3})/(\d{1,4})x(\d{1,4})/(\d{1,9})/(\d{1,10})\.y4m",
                             self.path[len(server.route):])
        if not match:
            return
        name, width, height, fps, duration = match.groups()
        try:
            with server.lock:
                if server.stopped.is_set():
                    return
                if server.current != self.path:
                    geometry = _geometry(width, height, int(fps) / 1e6, int(duration) / 1e3)
                    if name.isdigit() and name in server.titles:
                        source = DiscViews(server.path, name, server.angle)
                    elif not server.titles and name[0] in "lr":
                        source = MatroskaViews(server.path, int(name[1:]), name[0] == "r")
                    else:
                        return
                    if server.video:
                        server.video.close()
                    video = StereoVideo(source, *geometry)
                    # Verify the decoder before mpv selects the external track. If this fails,
                    # video-add can leave the working 2D track and its clock untouched.
                    try:
                        server.context.copy().run(video.load, 0, server.stopped)
                    except Exception:
                        video.close()
                        raise
                    server.video = video
                    server.current = self.path
                self.video = server.video
                if self.command == "GET":
                    server.reader = self
                return self.video.size, "video/x-yuv4mpeg"
        except TaskCancelled:
            return
        except Exception as exc:
            self._report(exc)

    def finish(self):
        super().finish()
        # Release the window on video-remove. A newer range request owns its own seek.
        with self.server.lock:
            if self.server.reader is self:
                self.server.reader = None
                self.video.close()

    def _transfer(self, start, remaining):
        video, server = self.video, self.server
        if start < len(video.header):
            data = video.header[start:start + remaining]
            self.wfile.write(data)
            start += len(data)
            remaining -= len(data)
        # mpv may reconnect mid-frame, or close an obsolete request during a seek.
        try:
            while remaining and not server.stopped.is_set():
                number, offset = divmod(start - len(video.header), video.stride)
                with server.lock:
                    if server.reader is not self or server.stopped.is_set():
                        break
                    data = video.picture(number, server.stopped)
                length = min(len(data) - offset, remaining)
                self.wfile.write(memoryview(data)[offset:offset + length])
                start += length
                remaining -= length
        except (ConnectionError, TimeoutError, TaskCancelled):
            pass
        except Exception as exc:
            self._report(exc)


@contextmanager
def playback_stream(path, titles=(), angle=1):
    """Limit a player to its own disc playlists or Matroska file, until its QProcess exits."""
    with ThreadingHTTPServer(("127.0.0.1", 0), _VideoHandler) as server:
        server.route = "/" + secrets.token_urlsafe(24) + "/"
        server.path = Path(path).absolute()
        server.titles = frozenset(titles)
        server.angle = angle
        server.context = copy_context()
        server.lock = Lock()
        server.stopped = Event()
        server.current = server.video = server.reader = None
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{server.route}"
        finally:
            server.stopped.set()
            server.shutdown()
            thread.join()
            with server.lock:
                if server.video:
                    server.video.close()
