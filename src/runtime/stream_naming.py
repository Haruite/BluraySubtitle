"""Resolve naming parameters from a captured selection, including alternate providers."""

from dataclasses import dataclass

from src.core.media_naming import technical_fields
from .audio_conversion import disc_audio_target
from .hardware_encode import VideoEncodeChoice
from .video_timeline import main_video_track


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


def selected_formats(streams, selection, formats, codecs=None, *, attached=False):
    """Select each logical slot once, without treating an explicit empty selection as all tracks."""
    wanted = {kind: set(map(str, selection.get(kind, ()))) for kind in ("video", "audio", "subtitle")}
    rows = []
    for stream in streams:
        kind = stream.get("codec_type")
        if kind == "subtitles":
            kind = "subtitle"
        if kind not in wanted or stream.get("_mpls_append_compatible") is False:
            continue
        key = str(stream.get("_mpls_selection_key") or stream.get("index"))
        if (key in wanted[kind] or str(stream.get("pid")) in wanted[kind]
                or (kind == "video" and "video" not in selection)):
            rows.append(stream)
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
