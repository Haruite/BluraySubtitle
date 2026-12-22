"""Decode a bounded number of SP clips ahead of the ordered scan and its OCR session."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, replace
import os
import struct
import subprocess

from src.bdmv import M2TS
from src.bdmv.extra_content import ExtraContent, extra_content, inspect_extra, _frame
from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.tool_paths import tool_path
from src.exports.utils import run_command
from src.runtime import TaskCancelled
from .sp_cache import ExtraCache


@dataclass(frozen=True)
class ClipRequest:
    path: str
    still_check: bool
    recognize: bool
    seconds: float
    startup: bool

    def format_only(self):
        return replace(self, seconds=0, recognize=False, startup=False)


@dataclass
class Picture:
    still: bool = False
    black: bool = False
    streams: tuple = ()
    sample: bytes | None = None
    frame: object = None
    complete: bool = True


def _still_sample(path, cancel):
    """Compare at full resolution, retaining the first image for content recognition."""
    with media_input(path) as url:
        result = run_command([
            tool_path("FFMPEG_PATH"), "-v", "error", "-nostdin", "-threads", "2", "-i", url,
            "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", "trim=end_frame=12,mpdecimate=hi=0:lo=0:frac=1,scale=768:432",
            "-frames:v", "2", "-fps_mode", "passthrough", "-pix_fmt", "rgb24",
            "-threads", "1", "-f", "rawvideo", "-",
        ], capture_output=True, check=True, timeout=15, cancel_event=cancel)
    size = 768 * 432 * 3
    if len(result.stdout) not in (size, size * 2):
        raise ValueError("Incomplete still image sample")
    return len(result.stdout) == size, result.stdout[:size]


def _decode(request, cancel):
    """Worker threads own their transport parser, ISO handles and FFmpeg process."""
    def check():
        if cancel.is_set():
            raise TaskCancelled()

    check()
    path = request.path
    picture = Picture()
    try:
        inspect = request.recognize and disc_files.getsize(path) <= 192 * 1024 * 1024
        if not inspect and not request.still_check:
            return picture
        parser = M2TS(path)
        streams = tuple(parser.get_tracks_info())
        videos = [s for s in streams if s.get("codec_type") == "video"]
        if not videos:
            picture.complete = bool(streams)
            return picture
        if request.still_check:
            video = videos[0]
            count = parser.count_video_frames_up_to(
                13, video_pid=int(video["pid"]), codec_name=video.get("codec_name") or "", check_canceled=check)
            if 1 <= count <= 12:
                check()
                picture.still, picture.sample = _still_sample(path, cancel)
                if picture.still and not any(s.get("codec_type") in ("audio", "subtitle") for s in streams):
                    picture.black = not picture.sample.translate(None, bytes(range(13)))
            elif count < 1:
                picture.complete = False
        if not inspect or picture.black:
            return picture
        # Dolby Vision carries its enhancement layer alongside the base picture.
        if len(videos) != 1 and not (len(videos) == 2 and all(s.get("codec_name") == "hevc" for s in videos)
                                     and {str(s.get("pid")) for s in videos} == {"4113", "4117"}):
            return picture
        picture.streams = streams
        if not picture.sample and 0 < request.seconds <= 75:
            check()
            picture.frame = _frame(path, request.seconds, cancel, .12 if request.startup else .4)
    except (OSError, ValueError, TypeError, KeyError, IndexError, struct.error, subprocess.SubprocessError, ImportError):
        picture.complete = False
    return picture


def _requests(row, disabled, payload, recognize):
    if disabled or payload["classified_type"] != "video":
        return ()
    paths = tuple(dict.fromkeys(os.path.normpath(p) for p in row.get("m2ts_paths", ()) if p))
    if not paths:
        return ()
    # Still export is a format decision even when optional content recognition is off.
    try:
        still = not payload["has_audio"] and (len(paths) > 1 or disc_files.getsize(paths[0]) <= 10 * 1024 * 1024)
    except OSError:
        return ()
    seconds = float(row.get("duration") or 0)
    inspect = bool(recognize and not row.get("duplicate") and not row.get("protected")
                   and len(paths) <= 4 and (0 < seconds <= 75 or still and len(paths) == 1))
    if not still and not inspect:
        return ()
    durations = row.get("durations") or {}
    return tuple(ClipRequest(p, still, inspect, durations.get(p, seconds) if inspect else 0,
                             inspect and bool(row.get("startup")))
                 for p in sorted(paths, key=lambda p: -durations.get(p, 0)))


def scan_pictures(rows, recognize, ocr, cancel):
    """Keep decoded images bounded. Only the scan thread touches OCR, SQLite and the result order."""
    workers = min(3, os.cpu_count() or 1)
    pending = deque()
    inflight = {}
    completed = {}

    def check():
        if cancel.is_set():
            raise TaskCancelled()

    def decode_more(fn, *args):
        # Secondary timestamps and silence checks share the same process limit.
        check()
        return pool.submit(copy_context().run, fn, *args).result()

    def submit(request):
        check()
        if request in completed or request in inflight:
            return
        key = cache.key(request)
        result = cache.lookup(key)
        if result is not None:
            completed[request] = result
        else:
            inflight[request] = (key, pool.submit(copy_context().run, _decode, request, cancel))

    def resolve(request):
        submit(request)
        if request not in completed:
            key, future = inflight.pop(request)
            picture = future.result()
            check()
            content = ExtraContent()
            if request.recognize and picture.black:
                content = ExtraContent("Black screen", True)
            elif picture.streams and (picture.sample or 0 < request.seconds <= 75):
                content = inspect_extra(request.path, request.seconds, picture.streams, ocr,
                                        still=picture.still, startup=request.startup, cancel=cancel,
                                        sample=picture.sample, initial=picture.frame, decode=decode_more)
                if not content.preview and not content.label:
                    picture.complete = False
            check()
            result = (picture.still, picture.black, content)
            if picture.complete and (not request.recognize or ocr.enabled):
                cache.store(key, request, result)
                if request.still_check and request.recognize:
                    # Protected rows and scans with recognition off need only the export format.
                    basic = request.format_only()
                    if basic not in inflight and basic not in completed:
                        completed[basic] = (picture.still, picture.black, ExtraContent())
            completed[request] = result
        return completed[request]

    def finish(index, disabled, payload, requests):
        check()
        special = ""
        if requests:
            first = requests[0]
            still = first.still_check
            black = True
            cards = []
            prefetched = 1
            for pos, request in enumerate(requests):
                if pos == prefetched and still and not first.recognize:
                    # Only prefetch a batch of gallery images once a still is confirmed.
                    prefetched = min(pos + workers, len(requests))
                    for item in requests[pos:prefetched]:
                        submit(item)
                image, empty, content = resolve(request)
                still = still and image
                black = black and empty
                cards.append(content)
                # Once an ordinary video is found, a gallery is impossible. Preserve
                # mixed reels unless every clip was independently identified.
                if not still and pos + 1 >= prefetched:
                    if not first.recognize or (not first.startup and not content.omit):
                        break
                    if first.startup and content.omit and content.label != "Black screen":
                        break
            if still:
                special = "single_frame" if len(requests) == 1 else "multi_frame"
            if recognize and still and black and len(requests) > 1:
                payload["content"] = ExtraContent("Black screen", True)
            elif first.recognize:
                payload["content"] = extra_content(cards, startup=first.startup, count=len(requests))
        return index, disabled, special, payload

    with ExtraCache(ocr) as cache, ThreadPoolExecutor(max_workers=workers, thread_name_prefix="SP") as pool:
        try:
            for row, disabled, payload in rows:
                check()
                requests = _requests(row, disabled, payload, recognize)
                if requests:
                    submit(requests[0])
                pending.append((int(row.get("row") or 0), disabled, payload, requests))
                if len(pending) >= workers * 2:
                    yield finish(*pending.popleft())
            while pending:
                yield finish(*pending.popleft())
        finally:
            for _, future in inflight.values():
                future.cancel()
