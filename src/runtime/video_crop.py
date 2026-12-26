"""Automatic black-border detection and VapourSynth crop writing."""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import random
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from src.bdmv.chapter import PTS_HZ
from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.i18n import translate_text
from src.core.tool_paths import tool_path
from src.exports.utils import run_command, run_vspipe
from src.runtime.encode_source import DEMUX_SOURCE_VPY, probe_vapoursynth_timing, probe_video_geometry

if TYPE_CHECKING:
    from src.runtime.disc_demux import Clip
    from src.runtime.encode_source import ActualEncodeSource


_CROP_RE = re.compile(r'\bcrop=(\d+):(\d+):(\d+):(\d+)\b')
_VPY_CROP_START = '# BluraySubtitle automatic black-border crop: start'
_VPY_CROP_END = '# BluraySubtitle automatic black-border crop: end'


@dataclass(frozen=True)
class VideoCropPlan:
    """One fixed conservative crop derived from sampled source frames."""

    source_width: int
    source_height: int
    duration_seconds: float
    sample_count: int
    sampled_timestamps: tuple[float, ...]
    left: int = 0
    right: int = 0
    top: int = 0
    bottom: int = 0
    variable_borders: bool = False

    @property
    def output_width(self) -> int:
        return self.source_width - self.left - self.right

    @property
    def output_height(self) -> int:
        return self.source_height - self.top - self.bottom

    @property
    def has_crop(self) -> bool:
        return any((self.left, self.right, self.top, self.bottom))


def adaptive_crop_sample_count(duration_seconds: float) -> int:
    """Use one sample per 150 seconds, bounded to 4-24 samples."""
    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError('Video duration must be positive')
    return max(4, min(24, math.ceil(duration_seconds / 150.0)))


def stratified_crop_timestamps(
        duration_seconds: float,
        sample_count: int,
        seed: str,
) -> tuple[float, ...]:
    """Choose one reproducible pseudo-random timestamp from each time bucket."""
    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError('Video duration must be positive')
    if sample_count <= 0:
        raise ValueError('Sample count must be positive')
    edge_guard = min(5.0, duration_seconds * 0.02)
    usable_duration = duration_seconds - edge_guard * 2.0
    if usable_duration <= 0:
        edge_guard = 0.0
        usable_duration = duration_seconds
    random_source = random.Random(
        int.from_bytes(hashlib.sha256(seed.encode('utf-8')).digest()[:8], 'big')
    )
    bucket_width = usable_duration / sample_count
    return tuple(
        min(
            duration_seconds,
            edge_guard + bucket_width * (index + random_source.uniform(0.15, 0.85)),
        )
        for index in range(sample_count)
    )


def _probe_video_geometry_and_duration(video_path: str, *, cancel_event=None) -> tuple[int, int, float]:
    ffprobe_path = tool_path("FFPROBE_PATH")
    result = run_command(
        [
            ffprobe_path,
            '-v',
            'error',
            '-select_streams',
            'v:0',
            '-show_entries',
            'stream=width,height,duration:format=duration',
            '-of',
            'json',
            video_path,
        ],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        cancel_event=cancel_event,
    )
    if result.returncode != 0:
        detail = str(result.stderr or result.stdout or '').strip()
        raise RuntimeError(detail or translate_text(
            'Could not probe video dimensions and duration: {path}'
        ).format(path=video_path))
    try:
        payload = json.loads(result.stdout or '{}')
        stream = (payload.get('streams') or [])[0]
        width = int(stream['width'])
        height = int(stream['height'])
        duration = float(stream.get('duration') or payload['format']['duration'])
    except (IndexError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise RuntimeError(
            translate_text('Could not probe video dimensions and duration: {path}').format(
                path=video_path
            )
        ) from error
    if width <= 0 or height <= 0 or not math.isfinite(duration) or duration <= 0:
        raise RuntimeError(
            translate_text('Could not probe video dimensions and duration: {path}').format(
                path=video_path
            )
        )
    return width, height, duration


def _valid_crop_rectangles(
        text: str,
        source_width: int,
        source_height: int,
) -> list[tuple[int, int, int, int]]:
    rectangles: list[tuple[int, int, int, int]] = []
    for match in _CROP_RE.finditer(text):
        width, height, x, y = (int(value) for value in match.groups())
        if (
                width < source_width // 2
                or height < source_height // 2
                or x < 0
                or y < 0
                or x + width > source_width
                or y + height > source_height
        ):
            continue
        rectangles.append((x, y, x + width, y + height))
    return rectangles


def _sample_demux_frames(
        source: str, environment: dict[str, str], cancel_event: Event | None, prefix_frames: int | None,
) -> tuple[float, tuple[float, ...], str]:
    """Build the job's BestSource index once, then send only the sampled frames to cropdetect."""
    vspipe = tool_path('VSPIPE_PATH')
    with tempfile.TemporaryDirectory(prefix='crop-') as folder:
        script = Path(folder) / 'sample.vpy'
        script.write_text(DEMUX_SOURCE_VPY + 'before.set_output()\n', encoding='utf-8')
        frames, rate = probe_vapoursynth_timing(str(script), vspipe, environment, cancel_event=cancel_event)
        if not rate:
            raise ValueError(translate_text('Cannot determine the video frame rate: {path}').format(path=source))
        if prefix_frames:
            frames = min(frames, prefix_frames)
        duration = float(frames / rate)
        points = stratified_crop_timestamps(duration, adaptive_crop_sample_count(duration),
                                            f'{os.path.normcase(source)}|{duration:.6f}')
        indices = sorted({min(frames - 1, int(t * rate)) for t in points})
        script.write_text(
            DEMUX_SOURCE_VPY + f'vs.core.std.Splice([before[i:i + 1] for i in {indices}]).set_output()\n',
            encoding='utf-8',
        )
        # Keep requests ordered for large GOPs. Each sampled frame needs its own
        # detection, including the first two normally skipped by cropdetect.
        with tempfile.TemporaryFile() as errors:
            reader = run_vspipe(
                [vspipe, '--requests', '1', '--container', 'y4m', str(script), '-'],
                env=environment, wait=False, stdout=subprocess.PIPE, stderr=errors,
            )
            result = None
            try:
                result = run_command(
                    [tool_path('FFMPEG_PATH'), '-hide_banner', '-nostdin', '-i', 'pipe:0',
                     '-vf', 'cropdetect=limit=0.094:round=2:reset=1:skip=0', '-f', 'null', '-'],
                    stdin=reader.stdout, capture_output=True, text=True, encoding='utf-8', errors='replace',
                    cancel_event=cancel_event,
                )
            finally:
                reader.stdout.close()
                if (result is None or result.returncode) and reader.poll() is None:
                    reader.kill()
                reader.wait()
            if reader.returncode or result.returncode:
                errors.seek(0)
                raise RuntimeError((errors.read().decode('utf-8', 'replace') + result.stderr).strip()[-3500:]
                                   or translate_text('Automatic black-border analysis failed: {path}').format(path=source))
    return duration, tuple(float(i / rate) for i in indices), result.stderr


def _sample_timed_video(
        source_path: str, video_clips: tuple[tuple[Clip, int], ...],
        source_probe: ActualEncodeSource | None, cancel_event: Event | None,
) -> tuple[int, int, float, tuple[float, ...], list[tuple[int, int, int, int]]]:
    if video_clips and source_probe is not None:
        source_width, source_height = (int(source_probe.stream[axis]) for axis in ('width', 'height'))
        duration = video_clips[-1][0].end / PTS_HZ
        # A task's temporary raw filename changes between runs. Sample the same
        # frames when the authored clip windows and selected stream are unchanged.
        seed = '|'.join(f'{os.path.normcase(c.path)}:{c.source_in}:{c.end}:{pid}' for c, pid in video_clips)
    else:
        with media_input(source_path) as media_url:
            source_width, source_height, duration = _probe_video_geometry_and_duration(
                media_url, cancel_event=cancel_event,
            )
        seed = os.path.normcase(source_path)
    sample_count = adaptive_crop_sample_count(duration)
    timestamps = stratified_crop_timestamps(
        duration,
        sample_count,
        f'{seed}|{duration:.6f}',
    )
    ffmpeg_path = tool_path("FFMPEG_PATH")
    rectangles: list[tuple[int, int, int, int]] = []
    for timestamp in timestamps:
        sample_path, stream, seek = source_path, '0:v:0', timestamp
        if video_clips:
            # Seeking inside an elementary stream can decode from its beginning
            # for every sample. Use the matching transport stream and its clock.
            tick = round(timestamp * PTS_HZ)
            clip, pid = next(pair for pair in video_clips if pair[0].start <= tick < pair[0].end)
            sample_path, stream = str(clip.path), f'0:i:{pid}'
            seek = (clip.offset() + tick - clip.start) / PTS_HZ
        with media_input(sample_path) as media_url:
            result = run_command(
                [
                    ffmpeg_path,
                    '-hide_banner',
                    '-loglevel',
                    'info',
                    '-nostdin',
                    '-ss',
                    f'{seek:.6f}',
                    '-i',
                    media_url,
                    '-map',
                    stream,
                    '-an',
                    '-sn',
                    '-dn',
                    '-frames:v',
                    '3',
                    '-vf',
                    'cropdetect=limit=0.094:round=2:reset=1',
                    '-f',
                    'null',
                    '-',
                ],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                cancel_event=cancel_event,
            )
        if result.returncode != 0:
            detail = str(result.stderr or result.stdout or '').strip()
            raise RuntimeError(detail or translate_text(
                'Automatic black-border analysis failed: {path}'
            ).format(path=source_path))
        rectangles.extend(_valid_crop_rectangles(
            f'{result.stdout or ""}\n{result.stderr or ""}',
            source_width,
            source_height,
        ))
    return source_width, source_height, duration, timestamps, rectangles


def detect_black_borders(
        video_path: str, *, cancel_event=None,
        video_clips: tuple[tuple[Clip, int], ...] = (), source_probe: ActualEncodeSource | None = None,
        demux_env: dict[str, str] | None = None, prefix_frames: int | None = None,
) -> VideoCropPlan:
    """Detect a fixed crop from stratified samples without writing images."""
    source_path = os.path.abspath(os.path.normpath(video_path))
    if not disc_files.isfile(source_path):
        raise FileNotFoundError(source_path)
    if demux_env is not None:
        if source_probe is None:
            source_width, source_height, _ = probe_video_geometry(source_path, cancel_event=cancel_event)
        else:
            source_width, source_height = (int(source_probe.stream[axis]) for axis in ('width', 'height'))
        duration, timestamps, log = _sample_demux_frames(source_path, demux_env, cancel_event, prefix_frames)
        rectangles = _valid_crop_rectangles(log, source_width, source_height)
    else:
        source_width, source_height, duration, timestamps, rectangles = _sample_timed_video(
            source_path, video_clips, source_probe, cancel_event,
        )
    if not rectangles:
        raise RuntimeError(
            translate_text('Automatic black-border analysis returned no valid frames: {path}').format(
                path=source_path
            )
        )

    # The union of all active rectangles cannot remove pixels used by any sample.
    active_left = min(rectangle[0] for rectangle in rectangles)
    active_top = min(rectangle[1] for rectangle in rectangles)
    active_right = max(rectangle[2] for rectangle in rectangles)
    active_bottom = max(rectangle[3] for rectangle in rectangles)
    left = active_left - active_left % 2
    top = active_top - active_top % 2
    right = source_width - active_right
    right -= right % 2
    bottom = source_height - active_bottom
    bottom -= bottom % 2
    if source_width - left - right <= 0 or source_height - top - bottom <= 0:
        raise RuntimeError(
            translate_text('Automatic black-border analysis returned an invalid crop: {path}').format(
                path=source_path
            )
        )
    return VideoCropPlan(
        source_width=source_width,
        source_height=source_height,
        duration_seconds=duration,
        sample_count=len(timestamps),
        sampled_timestamps=timestamps,
        left=left,
        right=right,
        top=top,
        bottom=bottom,
        variable_borders=len(set(rectangles)) > 1,
    )


def remove_vapoursynth_crop(script: str, script_path: str = '<VPy>') -> str:
    """Remove the managed crop while retaining manual processing."""
    cleaned_lines: list[str] = []
    inside_managed_block = False
    for line in script.splitlines(keepends=True):
        marker = line.strip()
        if marker == _VPY_CROP_START:
            if inside_managed_block:
                raise RuntimeError(
                    translate_text('VPy automatic crop block is incomplete: {path}').format(
                        path=script_path
                    )
                )
            inside_managed_block = True
            continue
        if marker == _VPY_CROP_END:
            if not inside_managed_block:
                raise RuntimeError(
                    translate_text('VPy automatic crop block is incomplete: {path}').format(
                        path=script_path
                    )
                )
            inside_managed_block = False
            continue
        if not inside_managed_block:
            cleaned_lines.append(line)
    if inside_managed_block:
        raise RuntimeError(
            translate_text('VPy automatic crop block is incomplete: {path}').format(
                path=script_path
            )
        )
    return ''.join(cleaned_lines)


def write_vapoursynth_crop(
        vpy_path: str,
        crop_plan: VideoCropPlan | None,
) -> None:
    """Replace the task-owned managed crop block in a VapourSynth script."""
    script_path = os.path.abspath(os.path.normpath(vpy_path))
    with open(script_path, 'r', encoding='utf-8') as stream:
        original = stream.read()
    cleaned = remove_vapoursynth_crop(original, script_path)
    cleaned_lines = cleaned.splitlines(keepends=True)

    if crop_plan is not None and crop_plan.has_crop:
        insertion_index = None
        clip_name = 'src8'
        try:
            syntax_tree = ast.parse(''.join(cleaned_lines), filename=script_path)
        except SyntaxError as error:
            raise RuntimeError(
                translate_text('Could not find a safe VPy crop insertion point: {path}').format(
                    path=script_path
                )
            ) from error
        if any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ('Crop', 'CropAbs')
                for node in ast.walk(syntax_tree)
        ):
            raise RuntimeError(
                translate_text(
                    'The VPy already contains a manual crop; automatic cropping '
                    'cannot also be applied: {path}'
                ).format(path=script_path)
            )
        for node in syntax_tree.body:
            value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
            if value is not None and any(
                    isinstance(child, ast.Name)
                    and isinstance(child.ctx, ast.Load)
                    and child.id == 'src8'
                    for child in ast.walk(value)
            ):
                insertion_index = node.lineno - 1
                break
        if insertion_index is None:
            clip_name = 'res'
            for node in syntax_tree.body:
                if isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = (
                        node.targets
                        if isinstance(node, ast.Assign)
                        else [node.target]
                    )
                    target_is_res = any(
                        isinstance(child, ast.Name)
                        and isinstance(child.ctx, ast.Store)
                        and child.id == 'res'
                        for target in targets
                        for child in ast.walk(target)
                    )
                    value_uses_res = any(
                        isinstance(child, ast.Name)
                        and isinstance(child.ctx, ast.Load)
                        and child.id == 'res'
                        for child in ast.walk(node.value)
                    )
                    if target_is_res and value_uses_res:
                        insertion_index = node.lineno - 1
                        break
                if (
                        isinstance(node, ast.Expr)
                        and isinstance(node.value, ast.Call)
                        and isinstance(node.value.func, ast.Attribute)
                        and node.value.func.attr in ('set_output', 'SetOutput')
                        and any(
                            isinstance(child, ast.Name) and child.id == 'res'
                            for child in ast.walk(node.value.func.value)
                        )
                ):
                    insertion_index = node.lineno - 1
                    break
        if insertion_index is None:
            raise RuntimeError(
                translate_text('Could not find a safe VPy crop insertion point: {path}').format(
                    path=script_path
                )
            )
        crop_lines = [
            _VPY_CROP_START + '\n',
            (
                f'{clip_name} = {clip_name}.std.Crop('
                f'left={crop_plan.left}, right={crop_plan.right}, '
                f'top={crop_plan.top}, bottom={crop_plan.bottom})\n'
            ),
            _VPY_CROP_END + '\n',
        ]
        cleaned_lines[insertion_index:insertion_index] = crop_lines

    if cleaned != original or (crop_plan is not None and crop_plan.has_crop):
        with open(script_path, 'w', encoding='utf-8', newline='') as stream:
            stream.write(''.join(cleaned_lines).replace('\r\n', '\n').replace('\n', '\r\n'))


__all__ = [
    'VideoCropPlan',
    'adaptive_crop_sample_count',
    'detect_black_borders',
    'remove_vapoursynth_crop',
    'stratified_crop_timestamps',
    'write_vapoursynth_crop',
]
