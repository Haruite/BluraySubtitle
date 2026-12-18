"""Build a standalone HDMV TextST subclip from UTF-8 dialogue intervals."""

from array import array
from html import unescape
from itertools import groupby
import re
from struct import pack, pack_into
import sys

from src.core.i18n import translate_text


def _segment(kind, data):
    if len(data) > 65530:
        raise ValueError(translate_text("TextST dialogue exceeds the PES size limit."))
    return pack(">BH", kind, len(data)) + data


def _style(count):
    # TextST uses a 1920x1080 composition plane. One bottom-aligned region,
    # transparent background, outlined white text and the first CLPI font.
    region = pack(">B4HBx4H10B", 0, 72, 690, 1776, 330, 0, 0, 0, 1776, 330,
                  1, 2, 3, 62, 0, 4, 48, 1, 2, 2)
    palette = bytes((0, 16, 128, 128, 0, 1, 235, 128, 128, 255, 2, 16, 128, 128, 255))
    data = pack(">2xBB", 1, 0) + region + pack(">H", len(palette)) + palette
    return _segment(0x81, data) + pack(">H", count)


def _inline(text):
    lines = unescape(re.sub(r"</?(?:i|b|u|font)(?:\s[^>]*)?>", "", text, flags=re.I)).splitlines()
    result = bytearray()
    for i, line in enumerate(lines):
        if i:
            result.extend(b"\x1b\x0a\x00")
        # Inline strings carry a one-byte byte count. Never split a UTF-8 character.
        while line:
            n = min(255, len(line))
            while len(line[:n].encode()) > 255:
                n -= 1
            data = line[:n].encode()
            result.extend(bytes((27, 1, len(data))) + data)
            line = line[n:]
    return bytes(result)


def _presentations(events):
    # Merge overlapping cues into a single display at each transition.
    changes = []
    for i, (start, end, text) in enumerate(events):
        changes.extend(((start, i, text), (end, i, '')))
    active = {}
    previous = 0
    for tick, group in groupby(sorted(changes), key=lambda c: c[0]):
        if active and tick > previous:
            text = _inline('\n'.join(active[k] for k in sorted(active)))
            if len(text) > 65512:
                raise ValueError(translate_text("TextST dialogue exceeds the PES size limit."))
            data = previous.to_bytes(5) + tick.to_bytes(5) + pack(">xB2xH", 1, len(text)) + text
            yield _segment(0x82, data)
        for _, i, value in group:
            if value:
                active[i] = value
            else:
                active.pop(i, None)
        previous = tick


def _psi(prefix):
    section = bytes.fromhex(prefix)
    crc = 0xffffffff
    for b in section:
        crc ^= b << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04c11db7 if crc & 0x80000000 else 0)) & 0xffffffff
    return b'\0' + section + pack(">I", crc)


def _transport(segments, start):
    data = bytearray()
    # The preloaded subtitle stream has no PCR carrier. Each private_stream_2
    # PES contains a whole segment with its own 90 kHz presentation clocks.
    def packet(header, payload):
        ats = (start * 600 - 27000000 + (len(data) // 192) * 846) & 0x3fffffff
        data.extend(pack(">I", ats) + header + payload)

    tables = (
        (0, "00b0110000c100000000e01f0001e100"),
        (0x100, "02b01e0001c10000fffff00c050448444d5688040ffffcfc92f800f000"),
        (0x1f, "7ff019ffffc10000f00a6308c1d4c0ffffffffff00018000"),
    )
    for pid, section in tables:
        packet(pack(">BHB", 0x47, 0x4000 | pid, 0x10), _psi(section).ljust(184, b'\xff'))
    cc = 0
    for segment in segments:
        pes = b"\x00\x00\x01\xbf" + pack(">H", len(segment)) + segment
        for pos in range(0, len(pes), 184):
            part = pes[pos:pos + 184]
            fill = 184 - len(part)
            header = pack(">BHB", 0x47, 0x1800 if pos else 0x5800, (0x30 if fill else 0x10) | cc)
            if fill:
                header += bytes([fill - 1]) + bytes(1 if fill > 1 else 0) + b'\xff' * (fill - 2)
            packet(header, part)
            cc = (cc + 1) & 15
    while len(data) % 6144:
        packet(b'\x47\x1f\xff\x10', b'\xff' * 184)
    return data


def make_textst(events, start, end, language, font_id, version):
    """Use 45 kHz CLPI limits and 90 kHz dialogue times relative to the playlist."""
    if not 0 <= start < end <= 0xffffffff or any(
            not 0 <= a < b <= 2 * (end - start) for a, b, _ in events):
        raise ValueError(translate_text("Invalid TextST presentation time."))
    dialogs = list(_presentations((a + start * 2, b + start * 2, text) for a, b, text in events))
    if not 0 < len(dialogs) <= 65535:
        raise ValueError(translate_text("TextST needs between 1 and 65535 presentations."))
    data = _transport([_style(len(dialogs)), *dialogs], start)
    # One ATC, STC and program. The CPI and ClipMark sections are empty.
    head = b'HDMV' + version + pack(">4I16x", 228, 254, 292, 296)
    clip = pack(">I2xBB4xII128xHB4s25xxB5sx", 184, 1, 6, 6000000, len(data) // 192,
                30, 0x80, b'HDMV', 1, font_id.encode('ascii'))
    sequence = pack(">IxB4xBxH4xII", 22, 1, 1, 0x1fff, start, end)
    program = pack(">IxB4xHBxHBBB3s16x", 34, 1, 0x100, 1, 0x1800, 21, 0x92, 1, language.encode('ascii'))
    return data, head + clip + sequence + program + bytes(8)


def font_from_tables(read_table):
    """Extract one scalable face, including a face inside a TrueType collection."""
    # OpenType SFNT directory. Each table is aligned to four bytes. The checksum
    # for 'head' is calculated with its checksumAdjustment field set to zero.
    def checksum(data):
        words = array("I", data)
        if sys.byteorder == "little":
            words.byteswap()
        return sum(words) & 0xffffffff

    tags = ("BASE CBDT CBLC CFF2 COLR CPAL GDEF GPOS GSUB HVAR JSTF LTSH MATH MVAR OS/2 "
            "PCLT STAT VDMX VORG VVAR avar cmap cvar fpgm fvar gasp glyf gvar hdmx head "
            "hhea hmtx kern loca maxp name post prep vhea vmtx").split()
    tables = {tag: data for tag in sorted(tags + ["CFF ", "cvt "]) if (data := bytes(read_table(tag)))}
    if (len(tables.get("head", b"")) < 54 or not {"cmap", "hhea", "hmtx", "name", "maxp", "OS/2"} <= tables.keys()
            or not ({"CFF ", "CFF2"} & tables.keys() or {"glyf", "loca"} <= tables.keys())):
        raise ValueError(translate_text("Choose a scalable TextST font in Blu-ray DIY settings."))
    count = len(tables)
    power = count.bit_length() - 1
    size = (1 << power) * 16
    flavor = b"OTTO" if "CFF " in tables or "CFF2" in tables else b"\0\1\0\0"
    data = bytearray(pack(">4s4H", flavor, count, size, power, count * 16 - size) + bytes(count * 16))
    for i, (tag, block) in enumerate(tables.items()):
        if tag == "head":
            adjust = len(data) + 8
            block = block[:8] + bytes(4) + block[12:]
        padded = block + bytes(-len(block) % 4)
        pack_into(">4sIII", data, 12 + 16 * i, tag.encode("ascii"), checksum(padded), len(data), len(block))
        data.extend(padded)
    pack_into(">I", data, adjust, (0xb1b0afba - checksum(data)) & 0xffffffff)
    return bytes(data)
