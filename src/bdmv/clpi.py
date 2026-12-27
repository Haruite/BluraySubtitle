import os
import struct
from dataclasses import dataclass
from pathlib import Path

from src.core import disc_files
from .core import InfoDict, unpack_bytes
from .control_data import extensions
from .scan_cache import current_scan


def read_clip(path, *, raw=None):
    def parse():
        if raw is None:
            return CLPI(path)
        info = CLPI()
        info.parse(raw)
        return info

    scan = current_scan.get()
    if scan is None:
        return parse()
    key = os.path.normcase(os.path.abspath(path))
    with scan.clip_lock:
        if key not in scan.clips:
            scan.clips[key] = parse()
        return scan.clips[key]


def clock_error(start, end, bounds):
    if end <= start:
        return "Invalid PlayItem duration"
    if not bounds:
        return "Missing STC"
    # MPLS and CLPI round independently to 45 kHz, including on alternate angles.
    if start < bounds[0] - 1 or end > bounds[1] + 1:
        return "PlayItem outside CLPI time range"
    return ""


@dataclass(frozen=True)
class ClipProperties:
    stream_type: int
    application: int
    recording_rate: int
    video: tuple
    languages: tuple


class CLPI:
    def __init__(self, filename=None, strict=True):
        self.strict = strict
        self.data = {}
        self._cpi = b""
        self.backup = ""
        if filename:
            self.load(filename, strict)

    @staticmethod
    def _parse_stream_coding_info(data: bytes, offset: int) -> tuple[InfoDict, int]:
        ln = unpack_bytes(data, offset, 1)
        block = data[offset: offset + ln + 1]
        info = InfoDict()
        info["Length"] = ln
        info["StreamCodingType"] = unpack_bytes(block, 1, 1)
        t = info["StreamCodingType"]
        if t in (0x01, 0x02, 0x1B, 0x20, 0xEA, 0x24):
            info["VideoFormat"], info["FrameRate"] = divmod(unpack_bytes(block, 2, 1), 16)
            # Unlike STN attributes, CLPI has an aspect/flags byte before the UHD fields.
            if ln >= 3:
                info["AspectRatio"] = block[3] >> 4
                info["OCFlag"] = block[3] >> 1 & 1
            if t == 0x24 and ln >= 5:
                info["CRFlag"] = block[3] & 1
                info["DynamicRangeType"], info["ColorSpace"] = divmod(block[4], 16)
                info["HDRPlusFlag"] = block[5] >> 7
        elif t in [0x03, 0x04, 0x80, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86, 0xA1, 0xA2]:
            info["AudioFormat"], info["SampleRate"] = divmod(unpack_bytes(block, 2, 1), 16)
            info["Language"] = block[3:6].decode("utf-8", errors="ignore")
        elif t in [0x90, 0x91]:
            info["Language"] = block[2:5].decode("utf-8", errors="ignore")
        elif t == 0x92:
            info["CharCode"] = unpack_bytes(block, 2, 1)
            info["Language"] = block[3:6].decode("utf-8", errors="ignore")
        return info, offset + ln + 1

    def load(self, filename, strict):
        def parse(data):
            if data[:4] != b'HDMV' or len(data) < 60:
                raise ValueError("Invalid CLPI header")
            self.parse(data)
        _, source = disc_files.read_control(filename, parse)
        self.backup = str(source) if os.path.abspath(source) != os.path.abspath(filename) else ''

    def parse(self, data: bytes) -> None:
        cpi_start = int.from_bytes(data[16:20], "big")
        if cpi_start:
            length = int.from_bytes(data[cpi_start:cpi_start + 4], "big")
            self._cpi = data[cpi_start + 6:cpi_start + 4 + length]
        else:
            self._cpi = b""
        seq_start = unpack_bytes(data, 8, 4)
        prog_start = unpack_bytes(data, 12, 4)
        seq_len = unpack_bytes(data, seq_start, 4)
        prog_len = unpack_bytes(data, prog_start, 4)
        seq_data = data[seq_start: seq_start + seq_len + 4]
        prog_data = data[prog_start: prog_start + prog_len + 4]

        sequence_info = InfoDict()
        atc_cnt = unpack_bytes(seq_data, 5, 1)
        sequence_info["ATCSequences"] = []
        pos = 6
        for _ in range(atc_cnt):
            atc = InfoDict()
            atc["SPNATCStart"] = unpack_bytes(seq_data, pos, 4)
            stc_cnt = unpack_bytes(seq_data, pos + 4, 1)
            stc_pos = pos + 6
            atc["STCSequences"] = []
            for _j in range(stc_cnt):
                stc = InfoDict()
                stc["STCID"] = seq_data[pos + 5] + _j
                stc["SPNSTCStart"] = unpack_bytes(seq_data, stc_pos + 2, 4)
                stc["PCRPID"] = unpack_bytes(seq_data, stc_pos, 2)
                stc["PresentationStartTime"] = unpack_bytes(seq_data, stc_pos + 6, 4)
                stc["PresentationEndTime"] = unpack_bytes(seq_data, stc_pos + 10, 4)
                atc["STCSequences"].append(stc)
                stc_pos += 14
            sequence_info["ATCSequences"].append(atc)
            pos = stc_pos

        self.data = {
            "ClipStreamType": data[46],
            "ApplicationType": data[47],
            "TSRecordingRate": unpack_bytes(data, 52, 4),
            "NumberOfSourcePackets": unpack_bytes(data, 56, 4),
            "SequenceInfo": sequence_info,
            "ProgramInfo": self.parse_program_info(prog_data),
        }

        self.extents = ()
        self.mvc_cpi = b""
        offset = int.from_bytes(data[24:28], "big")
        if offset:
            try:
                for group, kind, block in extensions(data, offset):
                    if (group, kind) == (2, 4):
                        count, = struct.unpack_from(">I", block, 4)
                        if count <= (len(block) - 8) // 4:
                            self.extents = struct.unpack_from(f">{count}I", block, 8)
                    elif (group, kind) == (2, 6):
                        self.mvc_cpi = block[6:]
            except (ValueError, struct.error):
                # Optional 3D extensions must not hide usable base stream data.
                self.extents = ()
                self.mvc_cpi = b""

    @classmethod
    def parse_program_info(cls, prog_data):
        """Parse either the base ProgramInfo or the MVC ProgramInfo_SS extension."""
        program_info = InfoDict()
        prog_cnt = unpack_bytes(prog_data, 5, 1)
        programs = []
        pos = 6
        for _ in range(prog_cnt):
            p = InfoDict()
            p["SPNProgramSequenceStart"] = unpack_bytes(prog_data, pos, 4)
            p["ProgramMapPID"] = unpack_bytes(prog_data, pos + 4, 2)
            stream_cnt = unpack_bytes(prog_data, pos + 6, 1)
            p["NumberOfStreamsInPS"] = stream_cnt
            p["NumberOfGroups"] = unpack_bytes(prog_data, pos + 7, 1)
            pos += 8
            p["StreamsInPS"] = []
            for _j in range(stream_cnt):
                s = InfoDict()
                s["StreamPID"] = unpack_bytes(prog_data, pos, 2)
                pos += 2
                sc, pos = cls._parse_stream_coding_info(prog_data, pos)
                s["StreamCodingInfo"] = sc
                p["StreamsInPS"].append(s)
            programs.append(p)
        program_info["Programs"] = programs
        return program_info

    def properties(self):
        video, languages = [], []
        for program in self.data["ProgramInfo"]["Programs"]:
            for entry in program["StreamsInPS"]:
                attrs = entry["StreamCodingInfo"]
                if attrs.get("Language") and len(self.data["ProgramInfo"]["Programs"]) == 1:
                    languages.append((entry["StreamPID"], attrs["Language"]))
                if "AspectRatio" in attrs:
                    video.append((entry["StreamPID"], attrs["AspectRatio"], attrs.get("DynamicRangeType"),
                                  attrs.get("ColorSpace"), attrs.get("HDRPlusFlag", 0)))
        return ClipProperties(self.data["ClipStreamType"], self.data["ApplicationType"],
                              self.data["TSRecordingRate"], tuple(dict.fromkeys(video)), tuple(languages))

    def clock(self, stc_id: int):
        for atc in self.data["SequenceInfo"]["ATCSequences"]:
            for clock in atc["STCSequences"]:
                if clock["STCID"] == stc_id:
                    return clock
        raise KeyError(stc_id)

    def packet_range(self, stc_id: int):
        """Source packet interval of this STC, across ATC boundaries."""
        start = self.clock(stc_id)["SPNSTCStart"]
        after = min((clock["SPNSTCStart"] for atc in self.data["SequenceInfo"]["ATCSequences"]
                     for clock in atc["STCSequences"] if clock["SPNSTCStart"] > start), default=None)
        return start, after

    def access_points(self, pid: int) -> list[tuple[int, int]]:
        """Return approximate 90 kHz presentation times and source packet numbers for one PID."""
        return self.parse_access_points(self._cpi, pid)

    def angle_points(self, pid: int):
        return self.parse_access_points(self._cpi, pid, angle_only=True)

    @staticmethod
    def parse_access_points(table: bytes, pid: int, *, angle_only=False) -> list[tuple[int, int]]:
        if len(table) < 2:
            return []
        for index in range(table[1]):
            offset = 2 + index * 12
            stream_pid, counts, address = struct.unpack_from(">H6sI", table, offset)
            if stream_pid != pid:
                continue
            encoded = int.from_bytes(counts, "big")
            coarse_count = (encoded >> 18) & 0xffff
            fine_count = encoded & 0x3ffff
            fine_start = address + struct.unpack_from(">I", table, address)[0]
            if fine_start + fine_count * 4 > len(table):
                return []
            coarse = [struct.unpack_from(">II", table, address + 4 + i * 8) for i in range(coarse_count)]
            coarse.append((fine_count << 14, 0))
            entries = []
            processed = 0
            for i in range(coarse_count):
                reference, packet = coarse[i]
                first = reference >> 14
                limit = coarse[i + 1][0] >> 14
                if first != processed or not first <= limit <= fine_count:
                    return []
                processed = limit
                # Coarse and fine PTS overlap by one bit. The low nine bits come from the PES.
                for j in range(first, limit):
                    fine = struct.unpack_from(">I", table, fine_start + j * 4)[0]
                    if angle_only and not fine & 0x80000000:
                        continue
                    pts = ((reference & 0x3ffe) << 19) | (((fine >> 17) & 0x7ff) << 9)
                    spn = (packet & ~0x1ffff) | (fine & 0x1ffff)
                    entries.append((pts, spn))
            return entries
        return []


def clpi_path_from_m2ts_path(m2ts_path: str) -> str:
    """
    Map ``.../BDMV/STREAM/xxxxx.m2ts`` to ``.../BDMV/CLIPINF/xxxxx.clpi`` (Blu-ray layout).
    """
    p = Path(os.path.normpath(str(m2ts_path or "").strip()))
    if p.suffix.lower() != ".m2ts":
        return ""
    if p.parent.name.lower() == "stream":
        return str(p.parent.parent / "CLIPINF" / f"{p.stem}.clpi")
    parts = list(p.parts)
    for i, part in enumerate(parts):
        if part.lower() == "stream":
            parts[i] = "CLIPINF"
            return str(Path(*parts).with_name(f"{p.stem}.clpi"))
    return ""


def _normalize_clip_language_code(raw: object) -> str:
    """Trim BD padding; lowercase ISO 639-2/T codes; map Chinese variants to ``zho`` for track-selection parity."""
    t = str(raw or "").replace("\x00", "").strip().lower()
    if not t:
        return "und"
    t = t[:3]
    if t in ("chi", "cmn", "yue", "nan"):
        return "zho"
    return t


def pid_to_lang_from_clpi_path(clpi_path: str) -> dict[int, str]:
    """Build transport-stream PID -> ISO-639-2 language (or ``und``) from a clip info file (first program)."""
    out: dict[int, str] = {}
    path = os.path.normpath(str(clpi_path or "").strip())
    if not path or not disc_files.control_exists(path):
        return out
    try:
        clip = read_clip(path)
        programs = (clip.data.get("ProgramInfo") or {}).get("Programs") or []
    except Exception:
        return out
    if not programs:
        return out
    for stream in programs[0].get("StreamsInPS") or []:
        try:
            pid = int(stream.get("StreamPID", -1))
        except Exception:
            continue
        sci = stream.get("StreamCodingInfo")
        if not isinstance(sci, dict):
            sci = {}
        raw = sci.get("Language", "und")
        if raw is None:
            raw = "und"
        out[pid] = _normalize_clip_language_code(raw)
    return out


def pid_to_lang_from_m2ts_path(m2ts_path: str) -> dict[int, str]:
    """Same as ``src/tmp.py`` (shinya ``ClipInformationFile``): CLPI next to the M2TS under ``CLIPINF``."""
    return pid_to_lang_from_clpi_path(clpi_path_from_m2ts_path(m2ts_path))


__all__ = ["CLPI", "clpi_path_from_m2ts_path", "pid_to_lang_from_clpi_path", "pid_to_lang_from_m2ts_path"]
