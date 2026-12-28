"""Inspect external DIY tracks before any full-disc media check."""

from collections import defaultdict
from pathlib import Path
import struct

from src.bdmv.disc import Finding
from src.core import disc_files
from src.core.ass_style import SrtStyle
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.domain.subtitles import SUBTITLE_EXTENSIONS, Subtitle
from src.domain.subtitles.ass2sup import fps_id_for
from src.domain.subtitles.ass_fonts import FontUse, ass_dialogues, font_summaries, missing_fonts
from src.domain.subtitles.disc_subtitles import _pictures, srt_dialogues
from src.exports.utils import run_command
from src.runtime import TaskCancelled
from .diy import tool_signature
from .diy_audio import audio_error


def video_geometry(playlist):
    formats = {item.video_format for item in playlist.items}
    if not formats or () in formats:
        raise ValueError(translate_text("No video in {file}").format(file=playlist.name))
    if len(formats) != 1:
        raise ValueError(translate_text("Video format changes within the playlist."))
    fmt, rate = formats.pop()
    canvas = {1: (720, 480), 2: (720, 576), 3: (720, 480), 4: (1920, 1080),
              5: (1280, 720), 6: (1920, 1080), 7: (720, 576), 8: (1920, 1080)}
    fps = {1: (24000, 1001), 2: (24, 1), 3: (25, 1), 4: (30000, 1001), 6: (50, 1), 7: (60000, 1001)}
    if fmt not in canvas or rate not in fps:
        raise ValueError(f"VideoFormat {fmt}, FrameRate {rate}")
    return *canvas[fmt], fps[rate]


def capture_inputs(scope, font_directory="", srt_style=SrtStyle()):
    """Freeze paths, tools and file signatures at launch for both commands."""
    disc = scope.disc
    edits, audio_edits = scope.edits, scope.audio_edits
    inputs = {}
    for edit in edits:
        p = disc.playlists[edit.names[0]]
        if edit.delete_slot:
            continue
        if not edit.language.isascii() or len(edit.language) != 3 or not edit.language.isalpha():
            raise ValueError(translate_text("Use a three-letter subtitle language code."))
        if not edit.parts or not any(part.path for part in edit.parts):
            raise ValueError(translate_text("Subtitle file is not selected"))
        end = 0
        for part in edit.parts:
            if not end <= part.start < part.end <= p.duration * 2:
                raise ValueError(translate_text("Invalid or overlapping episode intervals in {name}.").format(name=p.name))
            end = part.end
            if part.path is None:
                continue
            file = Path(part.path)
            if not file.is_file() or file.suffix.lower() not in (('.srt',) if edit.text else SUBTITLE_EXTENSIONS):
                raise ValueError(translate_text("Missing or incompatible subtitle file: {path}").format(path=file))
            if file.suffix.lower() != '.sup' and not edit.text:
                require_tool_path("LIBASS_PATH")
                if font_directory and not Path(font_directory).is_dir():
                    raise NotADirectoryError(font_directory)
            inputs[file] = disc_files.signature(file)

    for edit in audio_edits:
        if error := audio_error(edit, disc.playlists[edit.names[0]]):
            raise ValueError(f"MPLS {edit.names[0]} · A #{edit.operation} · {error}")
        for part in edit.parts:
            file = Path(part.path)
            if not file.is_file() or disc_files.signature(file) != part.track.stamp:
                raise ValueError(translate_text("Input changed during DIY: {path}").format(path=file))
            inputs[file] = part.track.stamp
    scope.ffmpeg = require_tool_path("FFMPEG_PATH") if any(e.parts for e in audio_edits) else ""
    scope.input_stamps = inputs
    scope.font_directory = font_directory
    scope.srt_style = srt_style


def _audio_duration(tool, path, track, cancel_event):
    # Stream copy and framecrc alone do not check coded audio frame CRCs.
    result = run_command(
        [tool, "-nostdin", "-v", "error", "-xerror", "-err_detect", "crccheck+explode",
         "-i", str(path.absolute()), "-map", f"0:{track.index}", "-progress", "pipe:1", "-f", "null", "-"],
        cancel_event=cancel_event, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode or result.stderr.strip():
        raise ValueError(translate_text("External audio failed decoding.") + " " + result.stderr.strip()[:800])
    times = [int(line[12:]) for line in result.stdout.splitlines()
             if line.startswith("out_time_us=") and line[12:].isdigit()]
    if not times or not times[-1]:
        raise ValueError(translate_text("External audio failed decoding."))
    return round(times[-1] * 0.09) - track.offset + track.rebase


def _subtitle_times(path, geometry, cancel):
    suffix = path.suffix.lower()
    rates = set()
    fonts = {}
    if suffix == ".sup":
        width, height, _ = geometry
        events = []
        for pic in _pictures(path.read_bytes(), width, height, cancel, validate=True):
            rates.add(pic.composition[4])
            events.append((pic.start, pic.end))
    elif suffix == ".srt":
        events = [(start, end) for start, end, _ in srt_dialogues(path)]
    else:
        script = Subtitle(str(path), check_cancel=cancel).content
        events, fonts = ass_dialogues(script, cancel)
    return events, rates, fonts


def inspect_inputs(scope, cancel_event, progress):
    """Keep successful external checks on this volume, independent of track timing."""
    def cancel():
        if cancel_event.is_set():
            raise TaskCancelled()

    if not (scope.edits or scope.audio_edits):
        return True
    if scope.input_stamps is None:
        try:
            capture_inputs(scope)
        except (ValueError, OSError, RuntimeError) as exc:
            scope.findings.append(Finding("External track check failed", str(exc), blocking=True))
            return False
    cache = scope.disc.input_checks
    decoder = scope.ffmpeg, tool_signature(scope.ffmpeg) if scope.ffmpeg else None
    valid = True
    checked_subtitles = set()
    font_groups = defaultdict(list)
    for audio, edits in ((False, scope.edits), (True, scope.audio_edits)):
        for edit in edits:
            name = edit.names[0]
            for index, part in enumerate(edit.parts, 1):
                cancel()
                if part.path is None:
                    continue
                path = Path(part.path)
                desc = f"{'A' if audio else 'PG'} #{edit.operation} · {index} · {path}"
                progress(translate_text("Checking external track") + " · " + desc)
                try:
                    stamp = scope.input_stamps[path]
                    if disc_files.signature(path) != stamp:
                        raise ValueError(translate_text("Input changed during DIY: {path}").format(path=path))
                    geometry = None if audio or edit.text else video_geometry(scope.disc.playlists[name])
                    canvas = geometry[:2] if path.suffix.lower() == ".sup" else None
                    key = (path, stamp, part.track.index, decoder) if audio else (path, stamp, canvas)
                    if key not in cache:
                        value = (_audio_duration(scope.ffmpeg, path, part.track, cancel_event) if audio
                                 else _subtitle_times(path, geometry, cancel))
                        if disc_files.signature(path) != stamp:
                            raise ValueError(translate_text("Input changed during DIY: {path}").format(path=path))
                        cache[key] = value
                    delay = part.delay_ms * 90
                    span = part.end - part.start
                    if audio:
                        end = cache[key] + part.track.offset + delay
                        if end <= 0:
                            raise ValueError(translate_text("Audio is outside the playback interval."))
                        if span - end > 2880:
                            detail = desc + f" · {(span - end) / 90000:.3f} s"
                            scope.findings.append(Finding("Audio ends early", detail, name))
                    else:
                        events, rates, fonts = cache[key]
                        if not edit.text and path not in checked_subtitles:
                            # Shared playlist versions and repeated parts may reference the same subtitle.
                            checked_subtitles.add(path)
                            if path.suffix.lower() == ".srt" and events:
                                fonts = {scope.srt_style.font: FontUse({"SubStyle"}, len(events))}
                            for font, use in fonts.items():
                                font_groups[font].append(use)
                        inside = sum(a + delay < span and b + delay > 0 for a, b in events)
                        if not inside:
                            raise ValueError(translate_text("No subtitles within the assigned interval: {path}").format(path=path))
                        if inside < len(events):
                            detail = desc + f" · {len(events) - inside}/{len(events)}"
                            scope.findings.append(Finding("Subtitle events outside the assigned interval", detail, name))
                        if rates and rates != {fps_id_for(geometry[2][0] / geometry[2][1])}:
                            scope.findings.append(Finding("SUP frame rate differs from video", desc, name))
                    scope.verified_inputs.append((name, desc))
                except (ValueError, OSError, RuntimeError, IndexError, KeyError, struct.error) as exc:
                    scope.findings.append(Finding("External track check failed", desc + " · " + str(exc),
                                                   name, blocking=True))
                    valid = False
    if font_groups:
        progress(translate_text("Checking ASS fonts"))
        missing = missing_fonts(font_groups, scope.font_directory, cancel)
        summaries = font_summaries({font: font_groups[font] for font in missing})
        scope.findings.extend(Finding("Missing ASS font", line) for line in summaries)
    return valid
