"""Technical naming fields derived from selected elementary streams."""

from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
import re
from string import Formatter

from .i18n import translate_text
from .naming_text import text_template
from .video_format import supports_dolby_vision, supports_hdr10plus


VIDEO_PARTS = ("codec", "resolution", "chroma", "depth", "hdr", "fps")
AUDIO_PARTS = ("codec", "objects", "channels", "rate", "depth")
MEDIA_FIELDS = ("media", "video", "audio", "subtitle")
TOKEN_GROUPS = (
    ("hevc", "h264", "av1", "mpeg1video", "mpeg2video", "mpeg4", "vc1", "vp9", "prores", "ffv1"),
    ("yuv420", "yuv422", "yuv444", "gray", "rgb", "p8", "p10", "p12", "p16", "p20", "p24", "p32"),
    ("sdr", "hdr10", "hdr10+", "hlg", "dovi", "atmos", "dtsx"),
    ("flac", "aac", "ac3", "eac3", "truehd", "dts", "dts_hd", "dts_hd_ma", "pcm_bluray", "opus", "mp3", "mlp"),
    ("pgs", "textst", "srt", "ass", "ssa", "vobsub", "dvb_subtitle"),
    ("480i", "480p", "576i", "576p", "720p", "1080i", "1080p", "1440p", "2160p", "4320p"),
    ("23.976fps", "24fps", "25fps", "29.97fps", "30fps", "50fps", "59.94fps", "60fps"),
    ("1.0", "2.0", "3.0", "4.0", "5.0", "5.1", "6.1", "7.1", "44.1kHz", "48kHz", "96kHz", "192kHz"),
)
TOKENS = frozenset(k for group in TOKEN_GROUPS for k in group)
_ENCODERS = {"x264": "h264", "avc": "h264", "x265": "hevc", "svtav1": "av1", "svt-av1": "av1",
             "hdmv_pgs_subtitle": "pgs", "subrip": "srt", "aac_latm": "aac"}
_RESOLUTION = {1: "480i", 2: "576i", 3: "480p", 4: "1080i", 5: "720p", 6: "1080p", 7: "576p", 8: "2160p"}
_FPS = {1: "23.976", 2: "24", 3: "25", 4: "29.97", 6: "50", 7: "59.94"}


def _codec(value):
    value = (value or "unknown").lower()
    return _ENCODERS.get(value, value)


def _video_fields(row, attrs, choice, sdr, dv):
    pixel = (row.get("pix_fmt") or "").replace("yuvj", "yuv").replace("yuva", "yuv")
    match = re.search(r"p(\d+)(?:le|be)?$", pixel)
    bits = row.get("bits_per_raw_sample")
    if not bits or bits == "0":
        bits = match[1] if match else ""
    chroma = next((k for k in ("yuv420", "yuv422", "yuv444", "gray", "rgb") if pixel.startswith(k)), "")
    if not bits and pixel in ("yuv420p", "yuv422p", "yuv444p", "gray"):
        bits = "8"
    if choice:
        chroma, bits = choice.output_chroma_format, choice.bit_depth
    dynamic = attrs.get("DynamicRangeType")
    transfer = row.get("color_transfer")
    side = row.get("side_data_list") or ()
    hdr = ""
    if transfer == "smpte2084" or dynamic == 1:
        hdr = "hdr10"
    elif transfer == "arib-std-b67":
        hdr = "hlg"
    elif transfer in ("bt709", "smpte170m") or dynamic == 0:
        hdr = "sdr"
    if attrs.get("HDRPlusFlag") or any("2094-40" in s.get("side_data_type", "") for s in side):
        hdr = "hdr10+"
    if dv is None:
        dv = row.get("_dovi", False) or dynamic == 2 or any("dv_profile" in s for s in side)
    if dv and (not choice or supports_dolby_vision(choice.encoder, str(bits), chroma)):
        hdr = "dovi"
    if choice and hdr == "hdr10+" and not supports_hdr10plus(choice.encoder, str(bits), chroma):
        hdr = "hdr10"
    if choice and str(bits) == "8" and hdr == "hdr10":
        hdr = ""
    if sdr:
        hdr = "sdr"
    height = row.get("height")
    resolution = _RESOLUTION.get(attrs.get("VideoFormat"), "")
    if height and not resolution:
        resolution = f"{height}p"
    fps = _FPS.get(attrs.get("FrameRate"), "")
    for rate in (row.get("avg_frame_rate"), row.get("r_frame_rate")):
        if fps or not rate:
            continue
        try:
            if (value := Fraction(rate)) > 0:
                fps = f"{float(value):.6g}"
        except (ValueError, ZeroDivisionError):
            pass
    return dict(chroma=chroma, depth=f"p{bits}" if bits and str(bits) != "0" else "", hdr=hdr,
                resolution=resolution, fps=f"{fps}fps" if fps else "")


def technical_fields(row, *, choice=None, target="", sdr=False, dv=None):
    """Use the source facts already attached to the STN row. Unknown parameters stay absent."""
    kind = row.get("codec_type") or row.get("type")
    attrs = next((item for item in row.get("_mpls_occurrences", ()) if item), {})
    source = _codec(row.get("codec_name"))
    codec = _codec(choice.encoder if kind == "video" and choice else target or source)
    fields = dict(codec=source, output_codec=codec)
    if kind == "video":
        fields.update(_video_fields(row, attrs, choice, sdr, dv))
    elif kind == "audio":
        channels = row.get("channels") or {1: 1, 3: 2}.get(attrs.get("AudioFormat"))
        layout = str(row.get("channel_layout") or "").split("(")[0]
        if not re.fullmatch(r"\d+[.]\d+", layout):
            layout = {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}.get(channels, f"{channels}ch" if channels else "")
        rate = row.get("sample_rate") or {1: 48000, 4: 96000, 5: 192000}.get(attrs.get("SampleRate"))
        bits = row.get("bits_per_raw_sample") or row.get("bits_per_sample")
        profile = str(row.get("profile") or "").lower().replace("dts_hd_ma_x", "dts:x")
        objects = "atmos" if "atmos" in profile else "dtsx" if "dts:x" in profile or "dts-x" in profile else ""
        if codec != source:
            objects = ""
            if codec != "flac":
                bits = None
            if codec == "opus":
                rate = 48000
        fields.update(channels=layout, rate=f"{int(rate) / 1000:g}kHz" if str(rate).isdigit() and int(rate) else "",
                      objects=objects, depth=f"p{bits}" if str(bits).isdigit() and int(bits) else "")
    return fields


class MediaNamingError(ValueError):
    def __init__(self, key, message):
        super().__init__(message)
        self.key = key


@dataclass(frozen=True)
class MediaNaming:
    aliases: dict[str, str] = field(default_factory=dict, hash=False)
    video: str = "codec chroma depth hdr"
    audio: str = "codec"
    separator: str = "."
    audio_join: str = "+"
    subtitle_join: str = "+"
    audio_count: str = "x{count}"
    subtitle_count: str = "x{count}"

    def validate(self):
        for key, parts in (("video", VIDEO_PARTS), ("audio", AUDIO_PARTS)):
            selected = getattr(self, key).split()
            if "codec" not in selected or not set(selected) <= set(parts) or len(set(selected)) != len(selected):
                raise ValueError(translate_text("Invalid media naming fields."))
        for key, value in self.aliases.items():
            if key not in TOKENS or not value.strip():
                raise MediaNamingError(key, translate_text("Invalid media label: {label}").format(label=key))
        # Filename substitution handles path characters. Preserve notation such as 4:4:4 in track names.
        text_keys = ("separator", "audio_join", "subtitle_join", "audio_count", "subtitle_count")
        for key in (*text_keys, *self.aliases):
            text = self.aliases[key] if key in self.aliases else getattr(self, key)
            if any(ord(c) < 32 for c in text):
                raise MediaNamingError(key, translate_text("Invalid media naming text: {text}").format(text=text))
        for key in ("audio_count", "subtitle_count"):
            template = getattr(self, key)
            try:
                if template and not any(name == "count" for _, name, _, _ in Formatter().parse(template)):
                    raise ValueError
                text_template(template, {"count": 2})
            except ValueError:
                raise MediaNamingError(key, translate_text("Use {count} in the repeat suffix or leave it empty.")) from None

    def _parts(self, kind, fields):
        selected = getattr(self, kind).split() if kind in ("video", "audio") else ("codec",)
        return tuple(value for key in selected if (value := fields.get("output_codec" if key == "codec" else key)))

    def _join(self, parts):
        return self.separator.join(self.aliases.get(value, value) for value in parts)

    def track(self, kind, fields):
        values = {name: self.aliases.get(value, value) for name, value in fields.items()}
        values["params"] = self._join(self._parts(kind, fields))
        return values

    def summary(self, video, audio, subtitles):
        """Count selected tracks by their included parameters, in order of first occurrence."""
        result = {"video": self._join(self._parts("video", video)) if video else ""}
        for kind, tracks in (("audio", audio), ("subtitle", subtitles)):
            keys = [self._parts(kind, fields) for fields in tracks]
            suffix = getattr(self, kind + "_count")
            groups = Counter(keys).items() if suffix else ((key, 1) for key in keys)
            result[kind] = getattr(self, kind + "_join").join(
                self._join(key) + (text_template(suffix, {"count": count}, strip=False) if count > 1 else "")
                for key, count in groups if key)
        result["media"] = self.separator.join(filter(None, result.values()))
        return result

    def example(self):
        video = dict(output_codec="hevc", resolution="2160p", chroma="yuv420", depth="p10", hdr="dovi", fps="23.976fps")
        audio = dict(output_codec="flac", channels="5.1", rate="48kHz", depth="p24")
        return self.summary(video, [audio, audio, dict(output_codec="ac3", channels="2.0", rate="48kHz")],
                            [dict(output_codec="pgs")] * 2)
