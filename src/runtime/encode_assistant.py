"""Data and VapourSynth rendering for the local encode assistant."""

import ast
from dataclasses import dataclass
import io
import json
import math
import os
from pathlib import Path
import tempfile
import tokenize

from src.core.disc_stream import media_input
from src.core.i18n import translate_text
from src.core.atomic_text import write_text_atomic as write_assistant_text
from src.core.tool_paths import require_tool_path, tool_path
from src.core.video_format import OutputResolution
from src.exports.utils import get_vspipe_environment, run_vspipe
from src.runtime.encode_source import DEMUX_SOURCE_VPY, hdr_to_sdr_source, probe_actual_encode_source
from src.runtime.hdr_to_sdr import vpy_hdr_to_sdr
from src.runtime.track_files import demux_video_options
from src.runtime.video_crop import detect_black_borders, write_vapoursynth_crop
from src.runtime.vpy_output import vpy_with_output_format
from src.runtime.vpy_templates import bind_vpy_paths, bind_vpy_source


CONNECTION_FILE = 'encode-mcp-connection.json'
FILTER_LIMITS = {
    'denoise_strength': 3.0,
    'dehalo_strength': 1.0,
    'dering_strength': 1.0,
    'deband_strength': 1.0,
    'antialiasing_strength': 1.0,
}


def validated_filter_values(values: dict[str, float]) -> dict[str, float]:
    result = {}
    for name, value in values.items():
        if (name not in FILTER_LIMITS or type(value) not in (float, int)
                or not math.isfinite(value) or not 0 <= value <= FILTER_LIMITS[name]):
            raise ValueError(translate_text('Invalid VPy filter strength: {name}').format(name=name))
        result[name] = round(float(value), 2)
    return result


def script_filter_values(script: str) -> dict[str, float]:
    """Read literal strength assignments from a template or a saved row script."""
    values = {}
    for statement in ast.parse(script).body:
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            continue
        target = statement.targets[0]
        if not isinstance(target, ast.Name):
            continue
        name = target.id.removeprefix('_row_')
        if name in FILTER_LIMITS and isinstance(statement.value, ast.Constant):
            value = statement.value.value
            if type(value) in (int, float):
                values[name] = float(value)
    return values


def set_filter_scope(script: str, *, row_scope: bool) -> str:
    """Keep row filter values independent of globals while retaining editable literals."""
    names = {name: '_row_' + name for name in FILTER_LIMITS}
    if not row_scope:
        names = {target: name for name, target in names.items()}
    tokens = tokenize.generate_tokens(io.StringIO(script).readline)
    return tokenize.untokenize(
        token._replace(string=names[token.string])
        if token.type == tokenize.NAME and token.string in names else token
        for token in tokens
    )


@dataclass(frozen=True)
class AssistantSample:
    row_id: str
    name: str
    source: str
    media_range: tuple[float, float] | None
    frames: tuple[int, ...]
    vpy_text: str | None = None
    vpy_directory: str = ''
    subtitle_path: str = ''
    bit_depth: str = '10'
    chroma_format: str = 'yuv420'
    resolution: OutputResolution = OutputResolution()
    hdr_to_sdr: bool = False
    auto_crop: bool = False


_LOAD_SOURCE = """
import hashlib
import os
import tempfile
import vapoursynth as vs

source = request['source']
key = hashlib.sha1(os.path.normcase(os.path.abspath(source)).encode('utf-8')).hexdigest()
index_path = os.path.join(tempfile.gettempdir(), 'bluraysub_lwlibav_' + key + '.lwi')
plugins = os.environ.get('BLURAYSUB_PLUGIN_PATH', '')
if not hasattr(vs.core, 'lsmas') and os.path.isdir(plugins):
    vs.core.std.LoadAllPlugins(plugins)
before = vs.core.lsmas.LWLibavSource(source, cache=1, cachefile=index_path)
"""

_RENDER_FRAMES = """
import math
from pathlib import Path
import runpy
import sys
import numpy as np
from PIL import Image, ImageChops, ImageStat

folder = Path(request['folder'])
after = None
if request['script']:
    sys.path.insert(0, request['script_dir'])
    os.chdir(request['script_dir'])
    runpy.run_path(request['script'], run_name='__vapoursynth__')
    output = vs.get_output(0)
    after = getattr(output, 'clip', output)
    if (before.num_frames, before.fps) != (after.num_frames, after.fps):
        raise ValueError('The candidate VPy must preserve the source frame count and frame rate.')

fps = float(before.fps)
start, end = 0, before.num_frames
if request['range'] is not None:
    if fps <= 0:
        raise ValueError('Selecting an MPLS clip range requires a known frame rate.')
    start = max(0, math.ceil(request['range'][0] * fps - 0.001))
    end = min(end, math.ceil(request['range'][1] * fps - 0.001))
if start >= end:
    raise ValueError('The selected media range does not contain a video frame.')
indices = request['frames'] or sorted({start + int((end - start - 1) * f) for f in (0.25, 0.7)})
if any(not start <= frame < end for frame in indices):
    raise ValueError(f'Sample frames must lie in [{start}, {end}) for this source.')

def render_rgb(clip, frame_number):
    # Work on a one-frame node so the display transform only reads the selected frame.
    node = clip[frame_number:frame_number + 1]
    with node.get_frame(0) as frame:
        props = {key: int(frame.props[key]) for key in (
            '_Primaries', '_Transfer', '_Matrix', '_Range', '_ColorRange',
            '_DurationNum', '_DurationDen',
        ) if key in frame.props}
    if request['hdr'] and props.get('_Transfer', 2) in (2, 14, 16, 18):
        node = _bluraysub_hdr_to_sdr(node, vs)
    options = {}
    if node.format.color_family == vs.YUV:
        with node.get_frame(0) as frame:
            if frame.props.get('_Matrix', 2) in (0, 2):
                options['matrix_in'] = 6 if node.height <= 576 else 1
    width = min(node.width, 960)
    height = max(1, round(node.height * width / node.width))
    rgb = node.resize.Bicubic(width, height, format=vs.RGB24, **options)
    with rgb.get_frame(0) as frame:
        image = Image.fromarray(np.stack([np.asarray(frame[plane]) for plane in range(3)], axis=2))
    return image, props

rows = []
for n in indices:
    original, props = render_rgb(before, n)
    before_file = folder / f'{n:08d}-before.png'
    original.save(before_file)
    row = {'frame': n, 'seconds_at_constant_fps': n / fps if fps > 0 else None,
           'before': str(before_file), 'before_properties': props}
    if after is not None:
        processed, after_props = render_rgb(after, n)
        after_file = folder / f'{n:08d}-after.png'
        processed.save(after_file)
        duration_keys = ('_DurationNum', '_DurationDen')
        for key in duration_keys:
            if key in props and key in after_props and props[key] != after_props[key]:
                raise ValueError(f'The candidate VPy changed frame {n} duration.')
        row.update(after=str(after_file), after_properties=after_props)
        if original.size == processed.size:
            mean = ImageStat.Stat(ImageChops.difference(original, processed)).mean
            row['mean_display_rgb_difference_0_to_255'] = round(sum(mean) / 3, 3)
    rows.append(row)

result = {'frame_range': [start, end], 'frames': rows, 'source_size': [before.width, before.height],
          'source_bit_depth': before.format.bits_per_sample, 'fps': fps,
          'after_size': [after.width, after.height] if after is not None else None}
(folder / 'frames.json').write_text(json.dumps(result), encoding='utf-8')
# VSPipe --info still expects an output when the request only captured source frames.
if after is None:
    before.set_output(0)
"""


def render_assistant_sample(sample: AssistantSample, folder: Path, *, input_mode: str, cancel_event) -> dict:
    """Render source frames and a candidate graph at the same frame positions."""
    source = probe_actual_encode_source(sample.source, cancel_event=cancel_event)
    hdr_source = hdr_to_sdr_source(source, input_mode=input_mode)
    vspipe = require_tool_path('VSPIPE_PATH')
    plugins = tool_path('PLUGIN_PATH')
    environment = get_vspipe_environment(vspipe, plugins)
    for key in ('BLURAYSUB_VPY_TIMECODES', 'BLURAYSUB_VPY_FRAMES'):
        environment.pop(key, None)
    folder.mkdir()
    with tempfile.TemporaryDirectory(prefix='vpy-', dir=folder) as work, media_input(sample.source) as media_url:
        environment['BLURAYSUB_VPY_SOURCE'] = media_url
        working_dir = Path(work)
        if input_mode == 'demux':
            environment.update(demux_video_options(sample.source, working_dir))
        draft = None
        if sample.vpy_text is not None:
            script = bind_vpy_paths(sample.vpy_text, sample.source, sample.subtitle_path)
            if media_url != sample.source:
                script = bind_vpy_source(script, media_url)
            script = vpy_with_output_format(
                script, sample.bit_depth, sample.chroma_format, sample.resolution,
                hdr_to_sdr=hdr_source if sample.hdr_to_sdr else None,
            )
            draft = working_dir / 'candidate.vpy'
            draft.write_text(script, encoding='utf-8')
            if sample.auto_crop:
                crop = detect_black_borders(
                    sample.source, cancel_event=cancel_event, source_probe=source,
                    demux_env=environment if input_mode == 'demux' else None,
                )
                write_vapoursynth_crop(str(draft), crop)
        request = {
            'folder': str(folder), 'source': media_url, 'range': sample.media_range,
            'frames': sample.frames, 'script': str(draft) if draft else '',
            'script_dir': sample.vpy_directory or str(working_dir), 'hdr': hdr_source.is_hdr,
        }
        wrapper = working_dir / 'render.vpy'
        wrapper.write_text(
            f'import json\nrequest = json.loads({json.dumps(request)!r})\n'
            + (DEMUX_SOURCE_VPY if input_mode == 'demux' else _LOAD_SOURCE)
            + (vpy_hdr_to_sdr(hdr_source) if hdr_source.is_hdr else '')
            + _RENDER_FRAMES,
            encoding='utf-8',
        )
        result = run_vspipe(
            [vspipe, '--info', str(wrapper)], env=environment, capture_output=True, encoding='utf-8',
            errors='replace', timeout=300, cancel_event=cancel_event,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip()[-3500:] or translate_text('VapourSynth frame sampling failed.'))
    metadata = json.loads((folder / 'frames.json').read_text(encoding='utf-8'))
    color = {name: source.stream[name] for name in (
        'color_space', 'color_transfer', 'color_primaries', 'color_range', 'pix_fmt',
    ) if name in source.stream}
    return {
        **metadata, 'row_id': sample.row_id, 'name': sample.name, 'source': Path(sample.source).name,
        'codec': source.codec_name, 'color': color, 'display_tone_map': hdr_source.is_hdr,
    }
