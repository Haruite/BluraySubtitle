"""Pair Blu-ray AVC and MVC views on the selected PlayItem timeline."""

from __future__ import annotations

import ast
import re
from bisect import bisect_right
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from struct import pack

from src.bdmv.clpi import CLPI
from src.bdmv.control_data import extensions
from src.bdmv.disc import playlist_metadata
from src.bdmv.m2ts import M2TS
from src.core import disc_files
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command
from src.runtime import TaskCancelled
from src.runtime.encode_source import probe_video_geometry

_MVC_SLICE = re.compile(rb"\x00\x00\x01[\x14\x34\x54\x74]")
_END = re.compile(rb"\x00\x00\x01[\x0a\x0b]")


def _invalid(path):
    return ValueError(translate_text("Cannot match the MVC dependent view to the AVC video in {path}.").format(path=path))


def _pictures(path, stc, pid, first, last, cancel):
    """Seek to an MVC access point and yield PES pictures in decoding order, including B pictures."""
    info = CLPI(str(path.parent.parent / "CLIPINF" / (path.stem + ".clpi")), strict=False)
    start, stop = info.packet_range(stc)
    points = [(pts, spn) for pts, spn in CLPI.parse_access_points(info.mvc_cpi, pid)
              if start <= spn and (stop is None or spn < stop)]
    if points:
        start = points[max(0, bisect_right(points, first, key=lambda p: p[0]) - 2)][1]
        after = bisect_right(points, last, key=lambda p: p[0]) + 1
        if after < len(points):
            stop = points[after][1]
    yield from transport_pictures(path, pid, start, stop, cancel, first, last)


def transport_pictures(path, pid, start, stop, cancel, first=0, last=(1 << 33) - 1):
    """Read just the indexed source packet interval, without decoding or scanning earlier GOPs."""
    length = None if stop is None else (stop - start) * 192

    def check():
        if cancel and cancel.is_set():
            raise TaskCancelled()

    pts = None
    payload = bytearray()
    counter = None
    with disc_files.open_binary(path) as stream:
        for packet in M2TS._iter_transport_packets(stream, layout=(0, 192, 4), start_pos=start * 192,
                                                   max_bytes=length, check_canceled=check):
            data, actual, new = M2TS._ts_payload(packet)
            if actual != pid or not packet[3] & 0x10:
                continue
            if not data or packet[1] & 0x80 or packet[3] & 0xc0:
                raise _invalid(path)
            if counter is not None and packet[3] & 15 != counter and not (
                    packet[3] & 0x20 and packet[4] and packet[5] & 0x80):
                raise _invalid(path)
            counter = (packet[3] + 1) & 15
            if new:
                if pts is not None and first <= pts <= last:
                    yield pts, bytes(payload)
                if len(data) < 14 or data[:3] != b"\0\0\1" or not data[7] & 0x80 or 9 + data[8] > len(data):
                    raise _invalid(path)
                pts = M2TS._pts_from_pes_header(data[9:14])
                data = data[9 + data[8]:]
                payload.clear()
            if pts is not None and first <= pts <= last:
                payload.extend(data)
                if len(payload) > 32 << 20:
                    raise _invalid(path)
    if pts is not None and first <= pts <= last:
        yield pts, bytes(payload)


def _dependent(playlist, slot, clips, angle, cancel, progress):
    total = sum(clip.pes_count for clip, _ in clips)
    if not total:
        raise _invalid(playlist.name)
    origin = None
    done = 0
    percent = -1
    for clip, _ in clips:
        index = clip.play_item
        if not 0 <= index < len(playlist.items) or clip.pes_count <= 0:
            raise _invalid(clip.path)
        item = playlist.items[index]
        side = next((t for t in item.tracks if t.slot == slot and t.stream.coding == 0x20), None)
        if not side or side.subpath is None or side.subpath >= len(playlist.sub_items):
            raise _invalid(clip.path)
        items = [i for i in playlist.sub_items[side.subpath] if i.sync_item == index]
        if len(items) != 1 or clip.first_pts is None or clip.last_pts is None:
            raise _invalid(clip.path)
        sub = items[0]
        view = angle - 1 if item.angles else 0
        if not 0 <= view < len(sub.clips):
            raise _invalid(clip.path)
        name, stc = sub.clips[view]
        path = clip.path.with_name(name + ".m2ts")
        shift = (sub.start - sub.sync_pts) * 2
        first, last = clip.first_pts + shift, clip.last_pts + shift
        if origin is None:
            origin = clip.start + clip.first_pts - clip.source_in
        low, high, count = last, first, 0
        for pts, data in _pictures(path, stc, side.pid, first, last, cancel):
            if not _MVC_SLICE.search(data):
                raise _invalid(path)
            count += 1
            done += 1
            if done * 100 // total != percent:
                percent = done * 100 // total
                progress(text=translate_text("Pairing MVC views: {percent}%").format(percent=percent))
            low, high = min(low, pts), max(high, pts)
            # Both elementary streams can end with end_of_sequence. In a joined title this
            # drains the MVC decoder between two views of the same picture.
            yield pts - shift - clip.source_in + clip.start - origin, _END.split(data, 1)[0]
            if count == clip.pes_count:
                break
        if (low, high, count) != (first, last, clip.pes_count):
            raise _invalid(path)


def _access_units(stream):
    # A Blu-ray base-view access unit starts with a NAL type 9 delimiter.
    delimiter = b"\0\0\1\x09"
    buffer = b""
    while chunk := stream.read(4 << 20):
        parts = (buffer + chunk).split(delimiter)
        if len(parts) > 1:
            for part in parts[:-1]:
                if part.strip(b"\0"):
                    yield delimiter + part
        buffer = parts[-1]
        if len(buffer) > 32 << 20:
            raise _invalid(stream.name)
    if buffer:
        yield delimiter + buffer


def _uint(value):
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def _element(tag, data):
    size = len(data)
    # All one bits are reserved for an unknown-size EBML element.
    n = ((size + 1).bit_length() + 6) // 7
    return _uint(tag) + ((1 << (7 * n)) | size).to_bytes(n, "big") + data


def _headers(width, height, fps, units, mode):
    # AVC-compatible configuration. Keep both views' parameter sets in-band at each entry point.
    sps = next((u for u in units if u[0] & 31 == 7), b"")
    pps = next((u for u in units if u[0] & 31 == 8), b"")
    if len(sps) < 4 or not pps:
        raise ValueError(translate_text("Missing AVC parameter sets for the 3D video."))
    avcc = b"\1" + sps[1:4] + b"\xff\xe1" + pack(">H", len(sps)) + sps + b"\1" + pack(">H", len(pps)) + pps
    ebml = _element(0x4282, b"matroska") + _element(0x4287, b"\4") + _element(0x4285, b"\2")
    info = _element(0x2ad7b1, _uint(1000000)) + _element(0x4d80, b"BluraySubtitle") + _element(0x5741, b"BluraySubtitle")
    video = _element(0xb0, _uint(width)) + _element(0xba, _uint(height)) + _element(0x53b8, _uint(mode))
    track = (_element(0xd7, b"\1") + _element(0x73c5, b"\1") + _element(0x83, b"\1")
             + _element(0x86, b"V_MPEG4/ISO/AVC") + _element(0x63a2, avcc)
             + _element(0x23e383, _uint(round(1000000000 / Fraction(fps)))) + _element(0xe0, video))
    return (_element(0x1a45dfa3, ebml) + b"\x18\x53\x80\x67\x01" + b"\xff" * 7
            + _element(0x1549a966, info) + _element(0x1654ae6b, _element(0xae, track)))


def _native(base, pairs, target, fps, mode, cancel):
    # Feeding combined Annex B to mkvmerge moves the dependent slices to the next frame.
    # Pass it complete, timestamped Matroska blocks instead, one per stereo pair.
    width, height, _ = probe_video_geometry(str(base), cancel_event=cancel)
    cluster = bytearray()
    start = 0
    with base.open("rb") as source, target.open("xb") as output:
        frames = _access_units(source)
        for number, (pts, dependent) in enumerate(pairs):
            picture = next(frames, None)
            if not picture:
                raise _invalid(base)
            units = [u.rstrip(b"\0") for u in picture.split(b"\0\0\1")[1:] if u and u[0] & 31 not in (10, 11)]
            if not any(u and u[0] & 31 in (1, 5) for u in units):
                raise _invalid(base)
            key = any(u and u[0] & 31 in (5, 7) for u in units)
            if not number:
                output.write(_headers(width, height, fps, units, mode))
            stamp = round(pts / 90)
            if not cluster or key or abs(stamp - start) > 1000:
                if cluster:
                    output.write(_element(0x1f43b675, cluster))
                start = stamp
                cluster = bytearray(_element(0xe7, _uint(start)))
            units.extend(u.rstrip(b"\0") for u in dependent.split(b"\0\0\1")[1:])
            block = bytearray(pack(">BhB", 0x81, stamp - start, 0x80 if key else 0))
            for unit in units:
                if unit:
                    block += pack(">I", len(unit))
                    block += unit
            cluster += _element(0xa3, block)
        if not cluster or next(frames, None) is not None:
            raise _invalid(base)
        output.write(_element(0x1f43b675, cluster))


def prepare_stereo(source, media, work, layout, cancel, progress):
    if layout == "2d" or Path(source.path).suffix.lower() != ".mpls":
        return media
    indexes = [i for i, slot in enumerate(source.slots) if slot.get("_mpls_bucket") == "PrimaryVideoStreamEntries"
               and slot["codec_name"] == "h264"]
    if not indexes:
        return media
    _, playlist, mpls = playlist_metadata(source.path)
    if not playlist:
        if mpls and "ExtensionData" in mpls.data and any(
                group == 2 and kind in (1, 2) for group, kind, _ in extensions(mpls.data["ExtensionData"].to_bytes())):
            raise _invalid(source.path)
        return media
    if "3D" not in playlist.features:
        return media
    tracks = list(media.tracks)
    right = bool(mpls.data["AppInfoPlayList"]["MVCBaseViewRFlag"])
    for i in indexes:
        slot = f"MVC{source.slots[i]['_mpls_slot_index'] + 1}"
        if not any(t.slot == slot for item in playlist.items for t in item.tracks):
            if slot == "MVC1" and any(kind == 8 for kind, _ in playlist.subpaths):
                raise _invalid(source.path)
            continue
        track = tracks[i]
        work.mkdir(exist_ok=True)
        pairs = _dependent(playlist, slot, track.video_clips, source.angle, cancel, progress)
        if layout == "native":
            dest = work / f"{slot}.mkv"
            _native(Path(track.pieces[0].path), pairs, dest, track.fps, 14 if right else 13, cancel)
            tracks[i] = replace(track, pieces=(replace(track.pieces[0], path=str(dest)),), stereo_mode=14 if right else 13)
        else:
            dest = work / f"{slot}.mvc"
            with dest.open("xb") as stream:
                for _, data in pairs:
                    stream.write(data)
            tracks[i] = replace(track, mvc_path=str(dest), mvc_right=right, stereo_mode=1 if layout == "sbs" else 3)
    return replace(media, tracks=tuple(tracks))


def extract_mvc_track(source, video, folder, cancel):
    """mkvextract preserves both views of a native AVC/MVC track in Annex B form."""
    path = Path(folder) / "stereo.264"
    result = run_command(
        [require_tool_path("MKV_EXTRACT_PATH"), source, "tracks", f"{video['id']}:{path}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cancel_event=cancel,
    )
    if result.returncode not in (0, 1) or not path.is_file():
        raise RuntimeError(result.stderr or result.stdout or str(result.returncode))
    with path.open("rb") as stream:
        if not _MVC_SLICE.search(stream.read(4 << 20)):
            raise _invalid(source)
    return str(path)


def view_copy_args(index, filename, timestamps):
    """Keep MVC NALs and the seek's actual packet clock in the same demux pass."""
    return ["-avoid_negative_ts", "disabled", "-map", f"0:{index}", "-c:v", "copy",
            "-bsf:v", "h264_mp4toannexb", "-f", "tee", f"[f=h264]{filename}|[f=framecrc]{timestamps}"]


def first_view_pts(lines):
    scale = None
    for line in lines:
        if line.startswith("#tb 0:"):
            scale = Fraction(line.partition(":")[2].strip())
        elif line.startswith("0,") and scale:
            return int(line.split(",")[2]) * scale
    raise ValueError(translate_text("The MVC decoder did not return the expected stereo picture pairs."))


@dataclass(frozen=True)
class MvcSequence:
    rate: Fraction
    right: bool
    clips: tuple[tuple[str, int, int], ...]


def stereo_vpy(script, source, dependent, right, layout, rate, width, height, frames, clips=()):
    """Filter each eye independently, then pack the two outputs on their common frame clock."""
    source_calls = 0

    class BindView(ast.NodeTransformer):
        def visit_Call(self, node):
            nonlocal source_calls
            if isinstance(node.func, ast.Attribute) and node.args and isinstance(node.args[0], ast.Name):
                if node.func.attr in ("VideoSource", "LWLibavSource", "Source") and node.args[0].id == "a":
                    source_calls += 1
                    return ast.Name(id="_mvc_eye", ctx=ast.Load())
                # The wrapper loads the configured directory once for both eyes.
                if node.func.attr == "LoadAllPlugins" and node.args[0].id == "PLUGIN_PATH":
                    return ast.Constant(value=None)
            return self.generic_visit(node)

    filters = ast.unparse(BindView().visit(ast.parse(script)))
    if not source_calls:
        raise ValueError(translate_text("3D encoding requires a VPy source call using the input variable a."))
    missing = translate_text("The mvc-source VapourSynth plugin is required for 3D encoding. Run setup again.")
    mismatch = translate_text("The MVC decoder did not return the expected stereo picture pairs.")
    return f"""import os
import vapoursynth as vs
core = vs.core
plugins = os.environ.get("BLURAYSUB_PLUGIN_PATH", "")
if os.path.isdir(plugins):
    core.std.LoadAllPlugins(plugins)
if not hasattr(core, "mvc"):
    raise RuntimeError({missing!r})
def load_views(path, dependent=None):
    return core.mvc.Source(path, dependent=dependent, stack="sbs", swaplr={right!r},
                           fpsnum={rate.numerator}, fpsden={rate.denominator}, showprogress=False)
clips = {clips!r}
if clips:
    parts = []
    for path, start, end in clips:
        pair = load_views(path)
        if not 0 <= start < end <= pair.num_frames:
            raise ValueError({mismatch!r})
        parts.append(pair[start:end])
    views = core.std.Splice(parts)
else:
    views = load_views({source!r}, {dependent or None!r})
if views.width != {2 * width} or views.height != {height} or ({frames} and views.num_frames != {frames}):
    raise ValueError({mismatch!r})
filters = compile({filters!r}, __file__, 'exec')
def filter_eye(eye):
    ns = dict(__name__=__name__, __file__=__file__, _mvc_eye=eye)
    vs.clear_outputs()
    exec(filters, ns)
    output = vs.get_output(0)
    return getattr(output, 'clip', output), ns.get('_bluraysub_resize_input_size')
left, _bluraysub_resize_input_size = filter_eye(views.std.Crop(right={width}))
right, _ = filter_eye(views.std.Crop(left={width}))
if left.num_frames != right.num_frames or left.fps != right.fps:
    raise ValueError({mismatch!r})
stack = core.std.{'StackHorizontal' if layout == 'sbs' else 'StackVertical'}
stack([left, right]).set_output(0)
stack([views.std.Crop(right={width}), views.std.Crop(left={width})]).set_output(1)
"""
