"""Isolate independent video streams for the single-source VPy and HDR pipeline."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import os
import shutil
import tempfile
from pathlib import Path

from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import force_remove_file, run_command
from src.runtime.disc_demux import DiscMedia, Track
from src.runtime.encode import EncodeRow
from src.runtime.matroska_input import ContainerEdits


@contextmanager
def track_script(row: EncodeRow):
    """Start each video with the captured script, next to its relative imports."""
    descriptor, path = tempfile.mkstemp(prefix='.encode-', suffix='.vpy', dir=Path(row.vpy_path).absolute().parent)
    os.close(descriptor)
    try:
        if row.vpy_script is None:
            shutil.copyfile(row.vpy_path, path)
        else:
            Path(path).write_text(row.vpy_script, encoding='utf-8', newline='\r\n')
        yield replace(row, vpy_path=path)
    finally:
        force_remove_file(path)


def video_row(row: EncodeRow, folder: Path, number: int, burn_in: bool) -> EncodeRow:
    """Defer all shared tracks, attachments and chapters to the final mux."""
    return replace(row, output_path=str(folder / f'V{number}.mkv'), audio_tracks=(), subtitle_tracks=(),
                   audio_codec_choices=(), track_language_overrides=(), container_edits=ContainerEdits(),
                   subtitle_path=row.subtitle_path if burn_in else '')


def disc_video(media: DiscMedia, track: Track, folder: Path) -> DiscMedia:
    # Compute the shift before isolating the track. Audio may have started before the first video.
    piece = track.pieces[0]
    video = replace(track, pieces=(replace(piece, delay=piece.delay + media.shift),))
    return replace(media, tracks=(video,), cover='', chapters=(), chapter_file='', work_folder=str(folder),
                   video_clips=track.video_clips, fps=track.fps or media.fps, enhancement=track.layer_path)


def isolate_video(source: str, track_id: str, enhancement_id: str | None, folder: Path, cancel_event):
    """Keep original timestamps, even when only a non-first track was selected."""
    video = folder / 'source.mkv'
    commands = [(video, [
        require_tool_path('MKV_MERGE_PATH'), '-o', str(video), '--video-tracks', str(int(track_id)),
        '-A', '-S', '-M', '--no-chapters', '--no-global-tags', '-T', source,
    ])]
    enhancement = ''
    if enhancement_id is not None:
        layer = folder / 'el.hevc'
        enhancement = str(layer)
        commands.append((layer, [require_tool_path('MKV_EXTRACT_PATH'), source, 'tracks',
                                 f'{int(enhancement_id)}:{layer}']))
    for path, command in commands:
        result = run_command(command, cancel_event=cancel_event)
        if result.returncode not in (0, 1) or not path.is_file() or not path.stat().st_size:
            raise RuntimeError(translate_text('Could not isolate video track {track}: {path}').format(
                track=track_id if path == video else enhancement_id, path=source))
    return str(video), enhancement
