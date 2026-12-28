"""Convert a playlist or episode subtitle to complete, clip-local display sets."""

from dataclasses import dataclass, replace
import os
from pathlib import Path
from struct import pack, unpack_from

from src.core.ass_style import SrtStyle
from src.core.i18n import translate_text
from . import ass2sup
from .pgs import _packet_headers
from .srt2ass import _apply_srt_to_ass_transform
from .subtitle import Subtitle
from .timecode import parse_hhmmss_ms_to_seconds


@dataclass(frozen=True)
class Picture:
    start: int
    end: int
    composition: bytes
    window: bytes
    palette: bytes
    objects: tuple[bytes, ...]
    lead: int


def srt_dialogues(path):
    try:
        for _, start, end, text in Subtitle(str(path)).content.lines:
            first = round(parse_hhmmss_ms_to_seconds(start) * 90000)
            after = round(parse_hhmmss_ms_to_seconds(end) * 90000)
            if after <= first or not text.strip():
                raise ValueError
            yield first, after, text
    except (IndexError, ValueError, UnboundLocalError) as exc:
        raise ValueError(translate_text("Invalid SRT dialogue in {path}.").format(path=path)) from exc


def _displays(data, cancel):
    """A display set ends at END. PDS updates may define only changed colors."""
    end = 0
    segments = []
    for offset, end, pts, dts in _packet_headers(data):
        cancel()
        kind = data[offset + 10]
        payload = data[offset + 13:end]
        if (not segments and kind != 0x16) or (segments and kind == 0x16):
            raise ValueError(translate_text("Invalid {segment} in SUP.").format(segment="PCS"))
        if kind not in (0x16, 0x17, 0x14, 0x15, 0x80):
            raise ValueError(translate_text("Invalid {segment} in SUP.").format(segment=f"0x{kind:02x}"))
        segments.append((kind, pts, dts, payload))
        if kind == 0x80:
            yield segments
            segments = []
    if end != len(data) or segments or not end:
        raise ValueError(translate_text("Incomplete SUP display set."))


def _rle_colors(parts, width, height):
    """Check object bounds without allocating a decoded bitmap."""
    data = parts[0][11:] + b"".join(part[4:] for part in parts[1:])
    pos = x = y = 0
    colors = set()
    invalid = translate_text("Invalid SUP bitmap or run length.")
    while pos < len(data):
        if y >= height:
            raise ValueError(invalid)
        if data[pos]:
            end = data.find(b"\0", pos)
            if end < 0:
                raise ValueError(invalid)
            x += end - pos
            colors.update(data[pos:end])
            pos = end
        if pos + 2 > len(data):
            raise ValueError(invalid)
        code = data[pos + 1]
        pos += 2
        if not code:
            if x != width:
                raise ValueError(invalid)
            x = 0
            y += 1
            continue
        length = code & 63
        if code & 64:
            if pos >= len(data):
                raise ValueError(invalid)
            length = (length << 8) | data[pos]
            pos += 1
        if not length or x + length > width or (code & 128 and pos >= len(data)):
            raise ValueError(invalid)
        colors.add(data[pos] if code & 128 else 0)
        pos += int(bool(code & 128))
        x += length
    if y != height or x:
        raise ValueError(invalid)
    return colors - {255}


def _check_picture(pcs, window, objects, colors, validated, width, height):
    invalid = translate_text("Invalid SUP window, bitmap position or crop.")
    if not window or len(window) != 1 + 9 * window[0]:
        raise ValueError(invalid)
    windows = {}
    for i in range(1, len(window), 9):
        key, x, y, w, h = unpack_from(">BHHHH", window, i)
        if not w or not h or x + w > width or y + h > height or key in windows:
            raise ValueError(invalid)
        windows[key] = x, y, x + w, y + h
    pos = 11
    for _ in range(pcs[10]):
        key = pcs[pos:pos + 2]
        parts = objects[key]
        w, h = unpack_from(">HH", parts[0], 7)
        if not w or not h or w > width or h > height:
            raise ValueError(invalid)
        win, flags, x, y = unpack_from(">BBHH", pcs, pos + 2)
        if key not in validated:
            validated[key] = _rle_colors(parts, w, h)
        if not validated[key].issubset(colors):
            raise ValueError(translate_text("Missing SUP palette entries."))
        if flags & 128:
            left, top, cw, ch = unpack_from(">HHHH", pcs, pos + 8)
            if not cw or not ch or left + cw > w or top + ch > h:
                raise ValueError(invalid)
            w, h = cw, ch
        if win not in windows:
            raise ValueError(invalid)
        left, top, right, bottom = windows[win]
        if not (left <= x and top <= y and x + w <= right and y + h <= bottom):
            raise ValueError(invalid)
        pos += 16 if flags & 128 else 8


def _pictures(data, width, height, cancel, *, validate=False):
    validated = {}
    objects, palettes = {}, {}
    window = b''
    previous = None
    for display in _displays(data, cancel):
        _, pts, dts, pcs = display[0]
        if len(pcs) < 11 or unpack_from(">HH", pcs) != (width, height):
            raise ValueError(translate_text("SUP canvas must match {width}x{height}.").format(width=width, height=height))
        if previous:
            if pts < previous[0]:
                raise ValueError(translate_text("SUP presentation times are out of order."))
            if pts > previous[0]:
                yield Picture(previous[0], pts, *previous[1:])
            previous = None
        if pcs[7] & 128:
            palettes.clear()
            objects.clear()
            validated.clear()
            window = b''
        for kind, _, _, payload in display[1:]:
            if kind == 0x17:
                window = payload
            elif kind == 0x14:
                if len(payload) < 2 or (len(payload) - 2) % 5:
                    raise ValueError(translate_text("Invalid {segment} in SUP.").format(segment="PDS"))
                colors = palettes.setdefault(payload[0], {})
                for i in range(2, len(payload), 5):
                    colors[payload[i]] = payload[i:i + 5]
            elif kind == 0x15:
                if len(payload) < 4:
                    raise ValueError(translate_text("Invalid {segment} in SUP.").format(segment="ODS"))
                key = payload[:2]
                if payload[3] & 128:
                    objects[key] = []
                    validated.pop(key, None)
                elif key in objects and (objects[key][-1][3] & 64 or objects[key][0][2] != payload[2]):
                    raise ValueError(translate_text("Incomplete SUP graphics object."))
                if key not in objects:
                    raise ValueError(translate_text("Invalid {segment} in SUP.").format(segment="ODS"))
                objects[key].append(payload)
        if not pcs[10]:
            continue
        pos, fragments = 11, []
        for _ in range(pcs[10]):
            parts = objects.get(pcs[pos:pos + 2])
            if (pos + 8 > len(pcs) or not parts or not parts[-1][3] & 64 or len(parts[0]) < 11
                    or sum(len(part) - 4 for part in parts) - 3 != int.from_bytes(parts[0][4:7])):
                raise ValueError(translate_text("Incomplete SUP graphics object."))
            pos += 16 if pcs[pos + 3] & 128 else 8
            fragments.extend(parts)
        if not window or pos != len(pcs) or pcs[9] not in palettes:
            raise ValueError(translate_text("Missing SUP window or palette."))
        if validate:
            _check_picture(pcs, window, objects, palettes[pcs[9]], validated, width, height)
        palette = bytes((pcs[9], 0)) + b''.join(palettes[pcs[9]].values())
        previous = pts, pcs, window, palette, tuple(fragments), max(0, pts - dts) if dts else 0
    if previous:
        # An open final composition persists to the end of the selected interval.
        yield Picture(previous[0], 1 << 32, *previous[1:])


def _sample_animation(events, step):
    # Only combine consecutive one-frame changes. Never shorten static cues or fill gaps.
    pending = None
    for event in events:
        if (pending and event.start_frame == pending.end_frame and event.end_frame == event.start_frame + 1
                and pending.end_frame - pending.start_frame < step):
            pending = replace(pending, end_frame=event.end_frame)
            continue
        if pending:
            yield pending
            pending = None
        if event.end_frame == event.start_frame + 1:
            pending = event
        else:
            yield event
    if pending:
        yield pending


def _ass_time(pts):
    hours, value = divmod(pts // 900, 360000)
    minutes, value = divmod(value, 6000)
    seconds, fraction = divmod(value, 100)
    return f"{hours}:{minutes:02}:{seconds:02}.{fraction:02}"


def srt_dialogue(start, end, text):
    content = r'\N'.join(_apply_srt_to_ass_transform(text).splitlines())
    return f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},SubStyle,,0,0,0,,{content}"


def pictures(path: Path, width, height, rate, work, font_dir, cancel, animation_step=1, progress=None,
             srt_style=SrtStyle()):
    fps = rate[0] / rate[1]
    if path.suffix.lower() == '.sup':
        yield from _pictures(path.read_bytes(), width, height, cancel)
        return
    if path.suffix.lower() == '.srt':
        # Render in the task directory. Never create an ASS next to a source SRT.
        lines = [srt_style.header()]
        for start, end, text in srt_dialogues(path):
            cancel()
            lines.append(srt_dialogue(start, end, text))
        path = work / 'converted.ass'
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8-sig')
    count = ass2sup.estimate_total_frames(str(path), *rate)
    if not count:
        raise ValueError(translate_text("No dialogue events found"))
    jobs = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    events, _ = ass2sup._render_events(str(path), None, width, height, *rate, font_dir, count, jobs, cancel, progress)
    for event in _sample_animation(events, animation_step):
        cancel()
        packets, *_ = ass2sup._build_event_packets(
            event, event.graphics, 0, width, height, fps, ass2sup.fps_id_for(fps), True, 0)
        yield from _pictures(packets, width, height, cancel)


def clip_sup(pictures, width, height, rate):
    """Start each retained composition with its dependencies, even after a seek or cut."""
    fps = rate[0] / rate[1]
    fps_id = ass2sup.fps_id_for(fps)
    if not pictures:
        return ass2sup._build_anchor_packets(width, height, fps, fps_id, 0, 0)
    out = bytearray()
    for i, pic in enumerate(pictures):
        start, end = pic.start, pic.end
        pcs = bytearray(pic.composition)
        pcs[4:9] = pack(">BHBB", fps_id, (2 * i) & 65535, 128, 0)
        decode = max(0, start - pic.lead)
        out += ass2sup.pgs_packet(0x16, start, decode, pcs)
        out += ass2sup.pgs_packet(0x17, max(decode, start - 1), decode, pic.window)
        out += ass2sup.pgs_packet(0x14, decode, 0, pic.palette)
        for obj in pic.objects:
            out += ass2sup.pgs_packet(0x15, start, decode, obj)
        out += ass2sup.pgs_packet(0x80, start, 0, b'')
        if i + 1 == len(pictures) or pictures[i + 1].start > end:
            clear = pack(">HHBHB3x", width, height, fps_id, (2 * i + 1) & 65535, 0)
            out += ass2sup.pgs_packet(0x16, end, 0, clear)
            out += ass2sup.pgs_packet(0x80, end, 0, b'')
    return out
