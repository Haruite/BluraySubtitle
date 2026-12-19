"""External primary audio for preserved Blu-ray clips."""

from dataclasses import dataclass
from fractions import Fraction
import json
import os
from pathlib import Path

from src.core.i18n import translate_text
from src.exports.utils import run_command
from .diy import _read_position


CONTAINERS = (".mkv", ".mka")
AUDIO_EXTENSIONS = (".ac3", ".dts", *CONTAINERS)


@dataclass(frozen=True)
class AudioTrack:
    index: int
    codec: str
    rate: int
    channels: int
    layout: str
    language: str
    title: str
    offset: int  # Relative to the first video frame, in 90 kHz ticks.
    duration: int
    stamp: tuple[int, int]
    rebase: int = 0  # mpv removes the external container's start time before applying audio-delay.
    bitrate: int = 0

    @property
    def supported(self):
        return self.rate == 48000 and self.codec in ("ac3", "dts")

    @property
    def description(self):
        codec = "AC-3" if self.codec == "ac3" else self.codec.upper()
        layout = self.layout if self.layout not in ("", "mono", "stereo") else f"{self.channels}ch"
        bitrate = f"{self.bitrate // 1000} kb/s" if self.bitrate else ""
        return " · ".join(filter(None, (codec, layout, f"{self.rate / 1000:g} kHz", bitrate)))

    @property
    def label(self):
        return " · ".join(filter(None, (f"#{self.index}", self.language, self.title, self.description)))


@dataclass(frozen=True)
class AudioPart:
    start: int
    end: int
    path: str
    track: AudioTrack | None
    delay_ms: int = 0


@dataclass(frozen=True)
class AudioEdit:
    names: tuple[str, ...]
    parts: tuple[AudioPart, ...]
    language: str = "zho"
    replace_slot: int = 0
    delete_slot: int = 0
    operation: int = 0
    append_position: int = 0


@dataclass(frozen=True)
class MuxInput:
    language: str
    path: Path
    coding: int = 0x90
    audio_format: int = 0
    shift_ms: int = 0
    frames: int = 0


def probe_arguments(path):
    fields = ("stream=index,codec_name,codec_type,profile,sample_rate,channels,channel_layout,bit_rate,start_time,duration"
              ":stream_disposition=attached_pic:stream_tags=language,title,DURATION:format=duration,start_time")
    return ["-v", "error", "-show_entries", fields, "-of", "json", str(path)]


def _ticks(value):
    if not value or value == "N/A":
        return 0
    seconds = Fraction()
    for part in str(value).split(":"):
        seconds = seconds * 60 + Fraction(part)
    return round(seconds * 90000)


def audio_tracks(data, stamp):
    info = json.loads(data)
    streams = info["streams"]
    file_start = _ticks(info.get("format", {}).get("start_time"))
    origin = next((_ticks(s.get("start_time")) for s in streams if s["codec_type"] == "video"
                   and not s.get("disposition", {}).get("attached_pic")), 0)
    result = []
    for stream in streams:
        if stream["codec_type"] != "audio":
            continue
        tags = stream.get("tags", {})
        start = _ticks(stream.get("start_time"))
        duration = _ticks(stream.get("duration"))
        if not duration and tags.get("DURATION"):
            duration = _ticks(tags["DURATION"]) - start
        if not duration and len(streams) == 1:
            duration = _ticks(info.get("format", {}).get("duration"))
        codec = stream.get("codec_name", "")
        if codec == "dts" and stream.get("profile") != "DTS":
            codec = stream.get("profile") or "unknown"
        result.append(AudioTrack(
            stream["index"], codec, int(stream.get("sample_rate", 0)), stream.get("channels", 0),
            stream.get("channel_layout", ""), tags.get("language", ""), tags.get("title", ""),
            start - origin, duration, stamp, file_start - origin, int(stream.get("bit_rate", 0))))
    return tuple(result)


def audio_error(edit, playlist):
    """An independent file can start inside its own PlayItem, never in another episode's clip."""
    if edit.delete_slot:
        return ""
    if not edit.language.isascii() or len(edit.language) != 3 or not edit.language.isalpha():
        return translate_text("Use a three-letter audio language code.")
    if len(edit.parts) != len(playlist.items):
        return translate_text("Match one audio file per PlayItem. Continuous audio across clips is not supported.")
    cursor = 0
    formats = set()
    for part, item in zip(edit.parts, playlist.items):
        end = cursor + 2 * (item.end - item.start)
        if not cursor <= part.start < part.end <= end:
            return translate_text("The episode must fit inside a single PlayItem.") + f" · {item.clip}"
        cursor = end
        if not part.path or Path(part.path).suffix.lower() not in AUDIO_EXTENSIONS:
            return translate_text("Select an AC-3, DTS, MKV or MKA file.") + f" · {item.clip}"
        track = part.track
        if not track or not track.supported:
            return translate_text("Select a 48 kHz AC-3 or DTS core track.") + f" · {Path(part.path).name}"
        formats.add((track.codec, track.channels, track.layout))
        offset = track.offset + part.delay_ms * 90
        if offset >= part.end - part.start or (track.duration and track.duration + offset <= 0):
            return translate_text("Audio is outside the playback interval.") + f" · {Path(part.path).name}"
    if len(formats) != 1:
        return translate_text("All episodes of an audio track must use the same codec and channel layout.")
    return ""


def _frame(header, codec):
    # Keep complete sync frames. Match the 48 kHz forms accepted by tsMuxeR's preserved-clip writer.
    if len(header) == 12 and codec == "ac3" and header[:2] == b"\x0b\x77":
        rates = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640)
        index = header[4] >> 1
        if index < len(rates) and header[5] >> 3 <= 8:
            mode = header[6] >> 5
            return rates[index] * 4, 2880, mode, 1 if mode == 1 else 3 if mode in (0, 2) else 6
    if len(header) == 12 and codec == "dts" and header[:4] == b"\x7f\xfe\x80\x01":
        samples = 32 * (1 + ((header[4] & 1) << 6) + (header[5] >> 2))
        length = 1 + ((header[5] & 3) << 12) + (header[6] << 4) + (header[7] >> 4)
        if samples in (512, 1024, 2048) and length >= 12 and header[8] >> 2 & 15 == 13:
            mode = ((header[7] & 15) << 2) | (header[8] >> 6)
            return length, samples * 15 // 8, mode, 1 if mode == 0 else 3 if mode <= 4 else 6
    raise ValueError(translate_text("Expected 48 kHz AC-3 or big-endian DTS core frames."))


def _packet_times(path):
    # FFmpeg emits packet times in the same demux pass as the elementary stream.
    # A raw file would silently close gaps in a Matroska track.
    with path.open(encoding="utf-8") as lines:
        step = None
        for line in lines:
            if line.startswith("#tb "):
                step = Fraction(line.split(":")[1].strip()) * 90000
            elif not line.startswith("#"):
                if step is None:
                    raise ValueError("FFmpeg framecrc")
                fields = line.split(",")
                yield round(int(fields[2]) * step), int(fields[4])


def prepare_audio(part, language, origin, work, ffmpeg, cancel_event, cancel, progress=None):
    """Map one independent episode into the physical clip clock and trim only at frame boundaries."""
    source = Path(part.path).absolute()
    track = part.track
    raw = source
    timing = None
    if source.suffix.lower() in CONTAINERS:
        raw = work.with_suffix("." + track.codec)
        timing = work.with_suffix(".crc")
        select = ["-map", f"0:{track.index}", "-c", "copy"]
        real_path = os.path.realpath(source)

        def poll(process):
            if progress and (position := _read_position(process, real_path)):
                progress(min(1.0, position / max(track.stamp[0], 1)))

        result = run_command(
            [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-copyts", "-i", str(source),
             *select, "-f", "framecrc", str(timing), *select, "-f", track.codec, str(raw)],
            cancel_event=cancel_event, on_poll=poll, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise ValueError(f"{source} · FFmpeg · {result.stderr or result.returncode}")
    times = _packet_times(timing) if timing else None
    first_pts = None
    pts = 0
    offset = track.offset + part.delay_ms * 90
    count = 0
    length = raw.stat().st_size
    start_at = stop_at = shift = 0
    layout = None
    try:
        with raw.open("rb") as f:
            while f.tell() < length:
                cancel()
                pos = f.tell()
                size, duration, mode, audio_format = _frame(f.read(12), track.codec)
                if pos + size > length or layout not in (None, mode):
                    raise ValueError(translate_text("Truncated audio frame or changing channel layout."))
                layout = mode
                if times is not None:
                    stamp, packet_size = next(times, (0, 0))
                    if first_pts is None:
                        first_pts = stamp
                    if size != packet_size or abs(stamp - first_pts - pts) > 90:
                        raise ValueError(translate_text("External track has discontinuous timestamps or incomplete frames."))
                if 0 <= pts + offset < part.end - part.start:
                    if not count:
                        start_at = pos
                        shift = round((part.start - origin + pts + offset) / 90)
                    count += 1
                    stop_at = pos + size
                f.seek(size - 12, 1)
                pts += duration
        if not count:
            raise ValueError(translate_text("Audio is outside the playback interval."))
        if times is not None and next(times, None) is not None:
            raise ValueError(translate_text("External track has discontinuous timestamps or incomplete frames."))
    except (ValueError, IndexError) as exc:
        raise ValueError(f"{source} · {exc}") from exc
    finally:
        if times is not None:
            times.close()
    # The extracted stream belongs to this task. Trim its tail in place when possible.
    if timing and not start_at and stop_at < length:
        with raw.open("r+b") as f:
            f.truncate(stop_at)
    elif start_at or stop_at < length or any(c in str(raw) for c in '"\r\n'):
        clipped = work.with_suffix(".trim." + track.codec)
        with raw.open("rb") as src, clipped.open("xb") as dst:
            src.seek(start_at)
            while remaining := stop_at - src.tell():
                cancel()
                block = src.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError(str(source))
                dst.write(block)
        if timing:
            raw.unlink()
        raw = clipped
    print(translate_text("{file} · {frames} audio frames · clip offset {shift} ms · trimmed {bytes} bytes").format(
        file=source.name, frames=count, shift=shift, bytes=length - (stop_at - start_at)), flush=True)
    return MuxInput(language, raw, 0x81 if track.codec == "ac3" else 0x82, audio_format, shift, count)
