"""Resolve naming parameters from a captured selection, including alternate providers."""

from dataclasses import dataclass
import os

from src.bdmv.mpls import selectable_track
from src.core.media_naming import technical_fields
from .audio_conversion import disc_audio_target, is_immersive_audio_codec, is_lossless_audio_codec
from .hardware_encode import VideoEncodeChoice
from .video_timeline import main_video_track


VIDEO_SUFFIXES = ('.mkv', '.mp4')
MATROSKA_SUFFIXES = ('.mkv', '.mka', '.mks')
AUDIO_SUFFIXES = ('.w64', '.flac', '.opus', '.m4a', '.ac3', '.eac3', '.dts', '.thd', '.mp2', '.mp3')
SUBTITLE_SUFFIXES = ('.sup', '.srt')
CONTAINER_SUFFIXES = MATROSKA_SUFFIXES + ('.mp4',)
DISC_TRACK_SUFFIXES = CONTAINER_SUFFIXES + AUDIO_SUFFIXES + SUBTITLE_SUFFIXES


def disc_track_name(name: str, suffix: str) -> str:
    """Keep the edited stem, including dots in titles, when the selected track layout changes."""
    if not name or name.lower().endswith(suffix):
        return name
    if name.lower().endswith(DISC_TRACK_SUFFIXES):
        name = os.path.splitext(name)[0]
    return name + suffix


def single_track_suffix(stream, *, lossless_target: str, convert_immersive: bool):
    """Match the selected conversion or the original stream extracted by tsMuxer."""
    codec = str(stream.get('codec_name') or '').lower()
    if stream.get('codec_type') in ('subtitle', 'subtitles'):
        if codec == 'textst':
            return '.mks'
        return '.srt' if codec in ('subrip', 'srt') else '.sup'
    if is_lossless_audio_codec(stream.get('codec_id'), codec, stream.get('profile')):
        if lossless_target and (convert_immersive or not is_immersive_audio_codec(
                codec, stream.get('profile'), stream.get('track_name'))):
            return '.m4a' if lossless_target == 'aac' else '.' + lossless_target
        if codec.startswith('pcm') or codec == 'lpcm':
            return '.w64'
        if codec in ('truehd', 'mlp'):
            return '.thd'
    if codec.startswith('dts'):
        return '.dts'
    suffix = '.m4a' if codec == 'aac' else '.' + codec
    return suffix if suffix in AUDIO_SUFFIXES else '.mka'


@dataclass(frozen=True)
class OutputFormats:
    video: VideoEncodeChoice | None = None
    audio: str = ""
    immersive: bool = False
    keep_dv: bool = True
    sdr: bool = False

    def parameters(self, row, *, audio=None, dv=None):
        target = ""
        if row.get("codec_type", row.get("type")) == "audio":
            target = disc_audio_target(row.get("codec_name"), row.get("profile") or "",
                                       self.audio if audio is None else audio, self.immersive)
        return technical_fields(row, choice=self.video, target=target, sdr=self.sdr,
                                dv=dv if self.keep_dv else False)


def dv_selected(rows, primary):
    """An enhancement belongs to the primary view, never to a secondary video or another provider."""
    if not primary:
        return None
    for row in rows:
        if row.get("_mpls_source_path") != primary.get("_mpls_source_path"):
            continue
        if row.get("_mpls_bucket") == "DVStreamEntries" and row.get("_mpls_slot_index") == primary.get("_mpls_slot_index"):
            return True
        if "dv_base_pid" in row and row["dv_base_pid"] == primary.get("pid"):
            return True
    return None


def selected_streams(streams, selection):
    """Select each logical slot once, without treating an explicit empty selection as all tracks."""
    wanted = {kind: set(map(str, selection.get(kind, ()))) for kind in ("video", "audio", "subtitle")}
    rows = []
    for stream in streams:
        kind = stream.get("codec_type")
        if kind == "subtitles":
            kind = "subtitle"
        if kind not in wanted or not selectable_track(stream):
            continue
        key = str(stream.get("_mpls_selection_key") or stream.get("index"))
        if (key in wanted[kind] or str(stream.get("pid")) in wanted[kind]
                or (kind == "video" and "video" not in selection)):
            rows.append(stream)
    return rows


def selected_formats(streams, selection, formats, codecs=None, *, attached=False):
    rows = selected_streams(streams, selection)
    primary = None if attached else main_video_track(
        r for r in rows if r.get("_mpls_bucket") != "SecondaryVideoStreamEntries"
        and r.get("codec_name") != "mvc" and not r.get("_whole_main_alternate_track"))
    video = formats.parameters(primary, dv=dv_selected(rows, primary)) if primary else None
    audio, subs = [], []
    for row in rows:
        key = str(row.get("_mpls_selection_key") or row.get("index"))
        if row["codec_type"] == "audio":
            audio.append(formats.parameters(row, audio=(codecs or {}).get(key) or formats.audio))
        elif row["codec_type"] in ("subtitle", "subtitles"):
            subs.append(formats.parameters(row))
    return video, audio, subs
