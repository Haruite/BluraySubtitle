"""Blu-ray video entry points and frame coordinates on the playlist clock."""
import os
import re
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import BinaryIO

from src.core import disc_files
from .chapter import Chapter
from .clpi import CLPI
from .m2ts import M2TS
from src.core.i18n import translate_text


@dataclass(frozen=True)
class ClipVideo:
    path: str
    pid: int
    coding: int
    fps: float
    origin: int
    info: CLPI


def clip_video(playlist: str, stem: str) -> ClipVideo:
    disc = Path(playlist).parent.parent
    filename = Path("CLIPINF") / f"{stem}.clpi"
    path = disc / filename
    info = CLPI(path if disc_files.isfile(path) else disc / "BACKUP" / filename)
    streams = info.data["ProgramInfo"]["Programs"][0]["StreamsInPS"]
    video = next((s for s in streams if s["StreamCodingInfo"]["StreamCodingType"] in (1, 2, 0x1b, 0x24, 0xea)), None)
    if video is None:
        raise ValueError(translate_text("No video in {file}").format(file=path.name))
    coding = video["StreamCodingInfo"]
    fps = {1: 24000 / 1001, 2: 24, 3: 25, 4: 30000 / 1001, 6: 50, 7: 60000 / 1001}
    source = str(disc / "STREAM" / f"{stem}.m2ts")
    origin = M2TS(source).get_first_pts(m2ts=True, max_bytes=1024 * 1024)
    if origin is None:
        origin = info.data["SequenceInfo"]["ATCSequences"][0]["STCSequences"][0]["PresentationStartTime"] * 2
    return ClipVideo(source, video["StreamPID"], coding["StreamCodingType"], fps[coding["FrameRate"]], origin, info)


def _picture_header(stream: BinaryIO, video: ClipVideo, packet_number: int) -> tuple[int, bool]:
    """Read only through the first video slice. Parameter sets and SEI can span several TS packets."""
    stream.seek(packet_number * M2TS.frame_size)
    pts = None
    data = bytearray()
    for _ in range(128):
        block = stream.read(8 * M2TS.frame_size)
        if not block:
            break
        for offset in range(0, len(block), M2TS.frame_size):
            payload, pid, first = M2TS._ts_payload(block[offset + 4:offset + M2TS.frame_size])
            if pid != video.pid or not payload:
                continue
            if first:
                if pts is not None:
                    break
                if len(payload) < 14 or not payload.startswith(b'\x00\x00\x01') or not payload[7] & 128:
                    break
                pts = M2TS._pts_from_pes_header(payload[9:14])
                if video.coding not in (0x1b, 0x24):
                    return pts, False
                payload = payload[9 + payload[8]:]
            if pts is not None:
                data.extend(payload)
        for match in re.finditer(rb'\x00\x00\x01(.)', data, re.DOTALL):
            header = match[1][0]
            if video.coding == 0x1b:
                nal_type = header & 31
                if 1 <= nal_type <= 5:
                    return pts, nal_type == 5
            else:
                nal_type = (header >> 1) & 63
                if nal_type < 32:
                    return pts, nal_type in (19, 20)
        del data[:-3]
    raise ValueError(translate_text("Cannot read the indexed picture in {file}").format(file=os.path.basename(video.path)))


def search_access_points(
        chapter: Chapter, bounds: tuple[int, int], cancel: Event, progress: Callable[[int], None],
) -> tuple[list[int], list[int]]:
    """Classify each relevant EP once and project repeated clips onto each occurrence."""
    low, high = bounds
    videos: dict[str, ClipVideo] = {}
    entries = {}
    requests = []
    for item in chapter.timeline.items:
        if cancel.is_set():
            return [], []
        if item.end <= low or item.start >= high:
            continue
        if item.stem not in videos:
            video = clip_video(chapter.file_path, item.stem)
            videos[item.stem] = video
            entries[item.stem] = video.info.access_points(video.pid)
            if not entries[item.stem]:
                raise ValueError(translate_text("No video access points in {file}").format(file=f"{item.stem}.clpi"))
        for approx, packet in entries[item.stem]:
            tick = item.start + approx - item.source_in
            if max(item.start, low) - 511 <= tick < min(high, item.end):
                requests.append((item, packet))
    keys, idrs = set(), set()
    headers = {}
    with ExitStack() as stack:
        streams = {}
        for index, (item, packet) in enumerate(requests):
            if cancel.is_set():
                return [], []
            video = videos[item.stem]
            if item.stem not in streams:
                streams[item.stem] = stack.enter_context(disc_files.open_binary(video.path, buffering=0))
            key = (item.stem, packet)
            if key not in headers:
                headers[key] = _picture_header(streams[item.stem], video, packet)
            pts, idr = headers[key]
            tick = item.start + pts - item.source_in
            if max(item.start, low) <= tick < min(high, item.end):
                keys.add(tick)
                if idr:
                    idrs.add(tick)
            if index % 32 == 0:
                progress(100 * index // len(requests))
    return sorted(idrs), sorted(keys)
