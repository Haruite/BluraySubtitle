"""Verify standalone TextST and dependent-view transports unsupported by the clip writer."""

import hashlib

from .clpi import CLPI
from .m2ts import M2TS


def auxiliary_type(clip):
    if clip and len(clip.streams) == 1:
        coding = next(iter(clip.streams.values())).coding
        if coding == 0x92 and clip.text_only:
            return "TextST"
        if coding == 0x20 and clip.mvc_index:
            return "MVC"
    return ""


def _dialog_segment(pes, first):
    # private_stream_2 has no optional PES header. The style segment ends
    # with a separate 16-bit count of the following presentation segments.
    if len(pes) < 9 or pes[:4] != b"\0\0\1\xbf" or len(pes) != 6 + int.from_bytes(pes[4:6], "big"):
        raise ValueError("TextST PES")
    length = int.from_bytes(pes[7:9], "big")
    if first:
        if pes[6] != 0x81 or len(pes) != 11 + length:
            raise ValueError("TextST DialogStyleSegment")
        return int.from_bytes(pes[-2:], "big")
    if pes[6] != 0x82 or length < 12 or len(pes) != 9 + length:
        raise ValueError("TextST DialogPresentationSegment")


def check_auxiliary(stream, clip, progress):
    """Scan the full stream including continuity, PES boundaries and MVC seek points."""
    pid, track = next(iter(clip.streams.items()))
    method = auxiliary_type(clip)
    points = {spn: pts for pts, spn in CLPI.parse_access_points(clip.mvc_index, pid)}
    if method == "MVC" and not points:
        raise ValueError("MVC EP_map")
    digest = hashlib.sha256()
    counters = {}
    segments = 0
    dialogs = None
    text = bytearray()
    packets = 0

    def update():
        progress(stream.tell())

    for packet in M2TS._iter_transport_packets(stream, layout=(0, 192, 4), check_canceled=update):
        spn = packets
        packets += 1
        payload, actual, start = M2TS._ts_payload(packet)
        if packet[1] & 0x80 or packet[3] & 0xc0 or not packet[3] & 0x30:
            raise ValueError(f"TS · SPN {spn}")
        if actual == 0x1fff or not packet[3] & 0x10:
            continue
        if not payload or actual not in (0, 0x1f, 0x100, pid):
            raise ValueError(f"PID 0x{actual:04X} · SPN {spn}")
        cc = packet[3] & 15
        if actual in counters and cc != (counters[actual] + 1) % 16:
            if not (packet[3] & 0x20 and packet[4] and packet[5] & 0x80):
                raise ValueError(f"CC · PID 0x{actual:04X} · SPN {spn}")
        counters[actual] = cc
        if actual != pid:
            continue
        if start:
            if method == "TextST":
                if segments:
                    count = _dialog_segment(text, segments == 1)
                    if count is not None:
                        dialogs = count
                    text.clear()
            else:
                if len(payload) < 9 or payload[:3] != b"\0\0\1" or 9 + payload[8] > len(payload):
                    raise ValueError(f"MVC PES · SPN {spn}")
                if spn in points:
                    if (not payload[7] & 0x80 or payload[8] < 5 or
                            M2TS._pts_from_pes_header(payload[9:14]) & ~511 != points.pop(spn)):
                        raise ValueError(f"MVC EP_map PTS · SPN {spn}")
            segments += 1
        if not segments:
            raise ValueError(f"PES · SPN {spn}")
        if method == "TextST":
            text.extend(payload)
            if len(text) > 65541:
                raise ValueError("TextST PES")
        digest.update(payload)
    if packets != clip.packets or not segments:
        raise ValueError("M2TS size or CLPI packet count mismatch")
    if points:
        raise ValueError(f"MVC EP_map · SPN {min(points)}")
    if method == "TextST":
        count = _dialog_segment(text, segments == 1)
        if segments - 1 != (count if count is not None else dialogs):
            raise ValueError("TextST DialogPresentationSegment")
    return {"method": method, "status": "success", "packetCount": packets,
            "tracks": [{"pid": pid, "codingType": track.coding, "pesCount": segments,
                        "pesSha256": digest.hexdigest()}]}
