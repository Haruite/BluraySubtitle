"""Decode a bounded number of SP clips ahead of the ordered scan and its OCR session."""
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from dataclasses import dataclass, field, replace
import os
import struct
import subprocess

from src.bdmv import M2TS
from src.bdmv.chapter import PTS_HZ, chapter_play_item_file_ranges
from src.bdmv.extra_content import (
    MAX_SP_PROBE_BYTES, ExtraContent, calibration_patch, extra_content, inspect_extra, _black_and_silent, _frame,
)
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
    streams: tuple = field(default=(), compare=False, repr=False)
    card_time: float | None = None
    patch_channel: int | None = None
    patch_series: bool = False

    def format_only(self):
        return replace(self, seconds=0, recognize=False, startup=False, patch_series=False)


@dataclass
class Picture:
    still: bool = False
    black: bool = False
    streams: tuple = ()
    sample: bytes | None = None
    frame: object = None
    complete: bool = True
    patches: tuple = ()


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


def _patch_frames(path, cancel):
    """Sample distinct keyframes of a compact, video-only calibration stream."""
    from PIL import Image

    # Without MPLS marks the length of a card is unknown. Skip duplicate
    # keyframes and allow one black leader before the three primary colors.
    with media_input(path) as url:
        result = run_command([
            tool_path("FFMPEG_PATH"), "-v", "error", "-nostdin", "-threads", "2", "-skip_frame", "nokey",
            "-i", url, "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", "trim=end_frame=64,scale=768:432,mpdecimate",
            "-frames:v", "4", "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-threads", "1", "-f", "rawvideo", "-",
        ], capture_output=True, check=True, timeout=15, cancel_event=cancel)
    size = 768 * 432 * 3
    if len(result.stdout) not in (3 * size, 4 * size):
        return ()
    frames = [Image.frombytes("RGB", (768, 432), result.stdout[i:i + size])
              for i in range(0, len(result.stdout), size)]
    if max(high for _, high in frames[0].getextrema()) <= 12:
        frames.pop(0)
    return tuple(frames[:3]) if len(frames) >= 3 else ()


def _decode(request, cancel):
    """Worker threads own their transport parser, ISO handles and FFmpeg process."""
    def check():
        if cancel.is_set():
            raise TaskCancelled()

    check()
    path = request.path
    picture = Picture()
    try:
        if not request.recognize and not request.still_check:
            return picture
        parser = M2TS(path)
        streams = request.streams or tuple(parser.get_tracks_info())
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
        if not request.recognize or picture.black:
            return picture
        # A short interactive prompt can carry audio over a high-bitrate
        # background. Limit large clips with sound to confirmed IG streams.
        if (len(streams) != len(videos) and disc_files.getsize(path) > MAX_SP_PROBE_BYTES
                and not (0 < request.seconds <= 75 and any(s.get("codec_name") == "igs" for s in streams))):
            return picture
        # Dolby Vision carries its enhancement layer alongside the base picture.
        if len(videos) != 1 and not (len(videos) == 2 and all(s.get("codec_name") == "hevc" for s in videos)
                                     and {str(s.get("pid")) for s in videos} == {"4113", "4117"}):
            return picture
        picture.streams = streams
        if request.patch_series and not picture.still:
            picture.patches = _patch_frames(path, cancel)
        elif not picture.sample and request.seconds > 0 and (request.seconds <= 75 or not request.still_check):
            check()
            if request.card_time is not None:
                picture.frame = _frame(path, request.card_time, cancel, 1)
            else:
                try:
                    picture.frame = _frame(path, request.seconds, cancel, .12 if request.startup else .4)
                except OSError:
                    # An edited playlist can still declare the original duration of
                    # a tiny replacement clip. A failed seek alone proves nothing.
                    if (request.seconds <= 75 or disc_files.getsize(path) > MAX_SP_PROBE_BYTES or len(videos) != 1
                            or any(s.get("codec_type") not in ("audio", "video") for s in streams)):
                        raise
                    audio = [s["pid"] for s in streams if s["codec_type"] == "audio"]
                    if not _black_and_silent(path, audio, cancel):
                        raise
                    picture.black = True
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
    seconds = float(row.get("duration") or 0)
    try:
        compact = (len(paths) == 1 and (not payload["has_audio"] or recognize and seconds > 75)
                   and disc_files.getsize(paths[0]) <= 10 * 1024 * 1024)
        still = not payload["has_audio"] and (len(paths) > 1 or compact)
    except OSError:
        return ()
    # A menu can label an unused slot. A nominal second of padding at
    # 24000/1001 fps lasts 1.001 s. Only confirmed black overrides a title.
    padding = row.get("check_padding") or len(paths) == 1 and 0 < seconds <= 1.001 and not payload["has_audio"]
    durations = row.get("durations") or {}
    inspect = bool(recognize and not row.get("duplicate") and (not row.get("protected") or padding)
                   and (0 < seconds <= 75 or compact and (still or seconds > 75)))
    if inspect and len(paths) > 4:
        # A placeholder reel can carry silent audio and empty PGS in every
        # clip. Bound the total work and require a verdict for every part.
        # Keep the independent still and notice sampling paths for galleries.
        inspect = (not still and not row.get("startup") and all(0 < durations.get(p, 0) <= 15 for p in paths)
                   and sum(durations[p] < 1 for p in paths) <= 1)
        if inspect:
            try:
                inspect = sum(disc_files.getsize(p) for p in paths) <= MAX_SP_PROBE_BYTES
            except OSError:
                return ()
    if not still and not inspect:
        return ()
    # A playlist's STN can hide physical tracks. Reuse only an actual clip PMT.
    streams = tuple(row.get("clip_tracks") or ()) if len(paths) == 1 else ()
    patches = (inspect and still and seconds > 75 and len(streams) == 1
               and streams[0].get("codec_type") == "video" and not row.get("mpls_path"))
    return tuple(ClipRequest(p, still, inspect, durations.get(p, seconds) if inspect else 0,
                             inspect and bool(row.get("startup")), streams, patch_series=patches)
                 for p in (sorted(paths, key=lambda p: -durations.get(p, 0)) if inspect else paths))


def _notice_reel(row, requests):
    """Sample silent reels of short notice cards or calibration patches."""
    if row.get("duplicate") or row.get("protected"):
        return ()
    if any(t.get("codec_type") in ("audio", "subtitle") for t in row.get("mpls_tracks", ())):
        return ()
    chapter = row.get("notice_chapter")
    if chapter:
        # A single stream can also hold one language per chapter. Ignore a
        # terminal mark a few frames before the end of the last card.
        timeline = chapter.timeline
        starts = timeline.marks
        if len(starts) < 8 or starts[0] or len(row["m2ts_paths"]) != 1:
            return ()
        # One file can be split into one PlayItem per card. Offsets from
        # the first IN time are valid only on a continuous source clock.
        items = timeline.items
        if not items or any(a.stem != b.stem or a.stc != b.stc or a.source_in + a.end - a.start != b.source_in
                            for a, b in zip(items, items[1:])):
            return ()
        if timeline.duration - starts[-1] < PTS_HZ / 2:
            starts = starts[:-1]
        lengths = [(end - start) / PTS_HZ for start, end in zip(starts, (*starts[1:], timeline.duration))]
    elif len(requests) >= 5 and requests[0].still_check:
        # Require five distinct samples even after dropping a short tail.
        durations = row.get("durations", {})
        lengths = [durations.get(request.path, 0) for request in requests]
        if 0 < lengths[-1] < .5:
            lengths.pop()
    else:
        return ()
    if len(lengths) < 5 or min(lengths) < 1 or max(lengths) > 15:
        return ()
    calibration = max(lengths) - min(lengths) > .1
    if calibration:
        # A run of equally timed primary patches can precede shorter ramps.
        # Allow a lead-in on the first patch. Test all three colors in order.
        if not chapter or max(lengths[1:4]) - min(lengths[1:4]) > .1:
            return ()
        indices = range(3)
    else:
        indices = [round((len(lengths) - 1) * i / 4) for i in (0, 4, 1, 2, 3)]
    if not chapter:
        return tuple(replace(requests[i], recognize=True, seconds=lengths[i]) for i in indices)

    # Reuse one physical stream table for all seeks. A playlist can omit audio.
    path, = row["m2ts_paths"]
    _, start, _, origin, _ = chapter_play_item_file_ranges(chapter)[0]
    if origin is None:
        return ()
    try:
        streams = tuple(M2TS(path).get_tracks_info())
    except (OSError, ValueError, struct.error):
        return ()
    if not streams or any(s.get("codec_type") != "video" for s in streams):
        return ()
    offset = (start - origin) * 2
    return tuple(ClipRequest(path, False, True, lengths[i], False, streams,
                             (offset + starts[i]) / PTS_HZ + .4 * lengths[i],
                             patch_channel=i if calibration else None) for i in indices)


def scan_pictures(rows, recognize, ocr, cancel, *, pictures=None):
    """Keep decoded images bounded. Only the scan thread touches OCR, SQLite and the result order."""
    # Each FFmpeg probe uses two decoder threads. Limit simultaneous reads on large systems.
    workers = min(6, max(1, (os.cpu_count() or 1) // 2))
    pending = deque()
    inflight = {}
    # Rebuilding the table for the same inventory also reuses inconclusive samples.
    # Only complete results enter the persistent cache. Reloading the source retries the rest.
    completed = pictures if pictures is not None else {}

    def check():
        if cancel.is_set():
            raise TaskCancelled()

    def decode(fn, *args):
        check()
        return loop.run_in_executor(pool, copy_context().run, fn, *args)

    async def inspect(request, key, initial):
        # A secondary seek must not block OCR or decoding for the other pending clips.
        picture = await initial
        check()
        content = ExtraContent()
        if picture.patches:
            for channel, frame in enumerate(picture.patches):
                content = calibration_patch(frame, channel, ocr)
                if not content.omit:
                    break
        elif request.patch_channel is not None:
            if picture.frame is not None:
                content = calibration_patch(picture.frame, request.patch_channel, ocr)
        elif request.recognize and picture.black:
            content = ExtraContent("Black screen", True)
        elif picture.streams and (picture.sample or picture.frame is not None or 0 < request.seconds <= 75):
            content = await inspect_extra(request.path, request.seconds, picture.streams, ocr,
                                          still=picture.still or request.card_time is not None,
                                          startup=request.startup, cancel=cancel,
                                          sample=picture.sample, initial=picture.frame, decode=decode,
                                          check_canceled=check)
            if not content.preview and not content.label:
                picture.complete = False
        check()
        result = (picture.still, picture.black, content)
        if picture.complete and (not request.recognize or ocr.enabled):
            cache.store(key, request, result)
            if request.still_check and request.recognize:
                basic = request.format_only()
                if basic not in inflight and basic not in completed:
                    completed[basic] = (picture.still, picture.black, ExtraContent())
        return result

    def submit(request):
        check()
        if request in completed or request in inflight:
            return
        key = cache.key(request)
        result = cache.lookup(key)
        if result is not None:
            completed[request] = result
        else:
            initial = decode(_decode, request, cancel)
            inflight[request] = loop.create_task(inspect(request, key, initial))

    def resolve(request):
        submit(request)
        if request not in completed:
            completed[request] = loop.run_until_complete(inflight.pop(request))
        return completed[request]

    def finish(row, disabled, payload, requests, reel):
        check()
        special = ""
        if reel and reel[0].patch_channel is not None:
            for patch in reel:
                _, _, card = resolve(patch)
                if card.label != "Test patterns":
                    break
            else:
                payload["content"] = card
                return int(row.get("row") or 0), disabled, special, payload
        elif reel:
            # Both ends and at least one interior card must independently carry
            # a notice. Unreadable translations in between cannot confirm one.
            detected = []
            for page in reel:
                _, _, card = resolve(page)
                if card.omit and card.label not in ("Black screen", "Distributor logo"):
                    detected.append(card)
                elif page in reel[:2]:
                    break
            if len(detected) >= 3:
                payload["content"] = next((c for c in detected if c.label == "Copyright notice"), detected[0])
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
            elif first.recognize and not payload["content"].omit:
                # A format probe of the whole stream cannot invalidate the
                # independently verified cards at authored chapter positions.
                content = extra_content(cards, startup=first.startup, count=len(requests))
                if not row.get("protected") or content.label == "Black screen":
                    payload["content"] = content
        return int(row.get("row") or 0), disabled, special, payload

    with (ExtraCache(ocr) as cache, closing(asyncio.new_event_loop()) as loop,
          ThreadPoolExecutor(max_workers=workers, thread_name_prefix="SP") as pool):
        try:
            for row, disabled, payload in rows:
                check()
                requests = _requests(row, disabled, payload, recognize)
                reel = _notice_reel(row, requests) if recognize and ocr.enabled and not disabled else ()
                if requests or reel:
                    submit((reel or requests)[0])
                pending.append((row, disabled, payload, requests, reel))
                if len(pending) >= workers * 2:
                    yield finish(*pending.popleft())
            while pending:
                yield finish(*pending.popleft())
        finally:
            for task in inflight.values():
                task.cancel()
            if inflight:
                loop.run_until_complete(asyncio.gather(*inflight.values(), return_exceptions=True))
