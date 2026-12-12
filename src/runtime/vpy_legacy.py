"""Upgrade historical default VapourSynth script fragments during migration."""

import re

from src.runtime.video_timeline import VPY_HARDSUB_CALL, VPY_LEGACY_HARDSUB_CALLS


_PREVIOUS_GETNATIVE_KERNEL_HELPER = (
    '_NATIVE_BICUBIC = {\n'
    '    "bicubic_0.333_0.333": (1/3, 1/3),\n'
    '    "bicubic_0.5_0.0": (0.5, 0.0),\n'
    '    "bicubic_0.0_0.5": (0.0, 0.5),\n'
    '    "bicubic_0.0_0.75": (0.0, 0.75),\n'
    '    "bicubic_1.0_0.0": (1.0, 0.0),\n'
    '    "bicubic_0.0_1.0": (0.0, 1.0),\n'
    '    "bicubic_0.2_0.5": (0.2, 0.5),\n'
    '    "bicubic_0.5_0.5": (0.5, 0.5),\n'
    '}\n'
    '\n'
    'def _descale_native(clip, width, height, kernel_name):\n'
    '    name = str(kernel_name or "").strip().lower()\n'
    '    if name == "bilinear":\n'
    '        if hasattr(core.descale, "Debilinear"):\n'
    '            return core.descale.Debilinear(clip, width, height)\n'
    '        return core.descale.Descale(clip, width, height, kernel="bilinear")\n'
    '    if name in _NATIVE_BICUBIC or name == "bicubic":\n'
    '        b, c = _NATIVE_BICUBIC.get(name, (1/3, 1/3))\n'
    '        if hasattr(core.descale, "Debicubic"):\n'
    '            return core.descale.Debicubic(clip, width, height, b=b, c=c)\n'
    '        return core.descale.Descale(clip, width, height, kernel="bicubic", b=b, c=c)\n'
    '    if name.startswith("lanczos"):\n'
    '        taps_text = name[len("lanczos"):]\n'
    '        if not taps_text.isdigit():\n'
    '            raise ValueError(f"Invalid getnative Lanczos kernel: {kernel_name}")\n'
    '        taps = int(taps_text)\n'
    '        if hasattr(core.descale, "Delanczos"):\n'
    '            return core.descale.Delanczos(clip, width, height, taps=taps)\n'
    '        return core.descale.Descale(clip, width, height, kernel="lanczos", taps=taps)\n'
    '    spline_filters = {\n'
    '        "spline16": "Despline16",\n'
    '        "spline36": "Despline36",\n'
    '        "spline64": "Despline64",\n'
    '    }\n'
    '    if name in spline_filters:\n'
    '        descaler = getattr(core.descale, spline_filters[name], None)\n'
    '        if descaler is not None:\n'
    '            return descaler(clip, width, height)\n'
    '        return core.descale.Descale(clip, width, height, kernel=name)\n'
    '    raise ValueError(f"Unsupported getnative kernel: {kernel_name}")\n'
    '\n'
)

_INTEGER_GETNATIVE_KERNEL_HELPER = (
    _PREVIOUS_GETNATIVE_KERNEL_HELPER
    + 'def _resize_native(clip, width, height, kernel_name):\n'
    '    name = str(kernel_name or "").strip().lower()\n'
    '    if name == "bilinear":\n'
    '        return core.resize.Bilinear(clip, width, height)\n'
    '    if name in _NATIVE_BICUBIC or name == "bicubic":\n'
    '        b, c = _NATIVE_BICUBIC.get(name, (1/3, 1/3))\n'
    '        return core.resize.Bicubic(\n'
    '            clip, width, height, filter_param_a=b, filter_param_b=c\n'
    '        )\n'
    '    if name.startswith("lanczos"):\n'
    '        taps = int(name[len("lanczos"):])\n'
    '        return core.resize.Lanczos(clip, width, height, filter_param_a=taps)\n'
    '    spline_filters = {\n'
    '        "spline16": core.resize.Spline16,\n'
    '        "spline36": core.resize.Spline36,\n'
    '        "spline64": core.resize.Spline64,\n'
    '    }\n'
    '    if name in spline_filters:\n'
    '        return spline_filters[name](clip, width, height)\n'
    '    raise ValueError(f"Unsupported getnative kernel: {kernel_name}")\n'
    '\n'
    'def _rescale_protection_mask(original, reconstructed):\n'
    '    mask = core.std.Expr([original, reconstructed], "x y - abs")\n'
    '    mask = core.std.Binarize(mask, threshold=2 * 256)\n'
    '    return mask.std.Maximum().std.Maximum().std.Inflate()\n'
    '\n'
)
_GETNATIVE_KERNEL_HELPER = (
    _INTEGER_GETNATIVE_KERNEL_HELPER
    .replace('def _descale_native(', 'def _descale_native_clip(', 1)
    + 'def _descale_native(clip, width, height, kernel_name):\n'
    '    try:\n'
    '        return _descale_native_clip(clip, width, height, kernel_name)\n'
    '    except vs.Error as error:\n'
    '        if "Only float32 input is supported" not in str(error):\n'
    '            raise\n'
    '    gray_float = core.query_video_format(GRAY_CF, vs.FLOAT, 32, 0, 0)\n'
    '    floating = core.resize.Point(clip, format=gray_float.id)\n'
    '    descaled = _descale_native_clip(floating, width, height, kernel_name)\n'
    '    return core.resize.Point(descaled, format=clip.format.id)\n'
    '\n'
)
_LEGACY_GETNATIVE_DESCALE_BLOCK = (
    '        kl = (native_kernel or "").lower()\n'
    '        if "lanczos" in kl and hasattr(core.descale, "Delanczos"):\n'
    '            low = core.descale.Delanczos(src16, native_w, nh, taps=3)\n'
    '        elif "bilinear" in kl and hasattr(core.descale, "Debilinear"):\n'
    '            low = core.descale.Debilinear(src16, native_w, nh)\n'
    '        elif hasattr(core.descale, "Debicubic"):\n'
    '            low = core.descale.Debicubic(src16, native_w, nh, b=1/3, c=1/3)\n'
    '        else:\n'
    '            low = core.resize.Bicubic(src16, native_w, nh)\n'
    '        proc16 = low\n'
)
_PREVIOUS_GETNATIVE_DESCALE_BLOCK = (
    '        low = _descale_native(src16, native_w, nh, native_kernel)\n'
    '        proc16 = low\n'
)
_GETNATIVE_DESCALE_BLOCK = (
    '        src16Y = core.std.ShufflePlanes(src16, 0, GRAY_CF)\n'
    '        lowY = _descale_native(src16Y, native_w, nh, native_kernel)\n'
    '        reconstructedY = _resize_native(lowY, target_w, target_h, native_kernel)\n'
    '        rescale_mask = _rescale_protection_mask(src16Y, reconstructedY)\n'
    '        native_chroma = core.resize.Spline64(\n'
    '            src16, native_w, nh, chromaloc_in_s="left", chromaloc_s="left"\n'
    '        )\n'
    '        proc16 = core.std.ShufflePlanes([lowY, native_chroma], [0, 1, 2], YUV_CF)\n'
)

_PREVIOUS_VPY_PROCESSING_SETTINGS = (
    'denoise_strength = 0.6  # 0.0-3.0; 0 disables denoise\n'
    'dehalo_strength = 0.25  # 0.0-1.0; 0 disables dehalo\n'
    'dering_strength = 0.25  # 0.0-1.0; 0 disables dering\n'
    '\n'
)

_PREVIOUS_VPY_PROCESSING_SETTINGS_V2 = (
    'denoise_strength = 0.6  # 0.0-3.0; 0 disables denoise\n'
    'dehalo_strength = 0.0  # 0.0-1.0; enable only for visible sharpening halos\n'
    'dering_strength = 0.0  # 0.0-1.0; enable only for visible ringing\n'
    'deband_strength = 1.0  # 0.0-1.0; 0 disables deband\n'
    'antialiasing_strength = 1.0  # 0.0-1.0; 0 disables anti-aliasing\n'
    '\n'
)

_VPY_PROCESSING_SETTINGS = (
    'denoise_strength = 0.6  # 0.0-3.0; 0 disables denoise\n'
    'dehalo_strength = 0.0  # 0.0-1.0; enable only for visible sharpening halos\n'
    'dering_strength = 0.0  # 0.0-1.0; enable only for visible ringing\n'
    'deband_strength = 0.5  # 0.0-1.0; 0 disables deband\n'
    'antialiasing_strength = 0.5  # 0.0-1.0; 0 disables anti-aliasing\n'
    '\n'
)

_VPY_PROCESSING_HELPERS = (
    'def _merge_luma(clip, luma):\n'
    '    return core.std.ShufflePlanes([luma, clip], [0, 1, 2], YUV_CF)\n'
    '\n'
    'def _m4(value):\n'
    '    return max(16, int(round(value / 4.0)) * 4)\n'
    '\n'
    'def _scale_8bit(value, clip):\n'
    '    return value * (1 << (clip.format.bits_per_sample - 8))\n'
    '\n'
    'def _denoise_luma_protected(clip, strength):\n'
    '    strength = max(0.0, min(float(strength), 3.0))\n'
    '    if strength == 0.0:\n'
    '        return clip\n'
    '    filtered = core.nlm_ispc.NLMeans(\n'
    '        clip, d=0, a=2, s=2, h=strength, channels="Y", wmode=3\n'
    '    )\n'
    '    source_y = core.std.ShufflePlanes(clip, 0, GRAY_CF)\n'
    '    filtered_y = core.std.ShufflePlanes(filtered, 0, GRAY_CF)\n'
    '    # Preserve line art and other strong spatial detail before limiting pixel changes.\n'
    '    edge_mask = source_y.std.Prewitt().std.Binarize(_scale_8bit(5, source_y))\n'
    '    edge_mask = edge_mask.std.Maximum().std.Inflate()\n'
    '    protected_y = core.std.MaskedMerge(filtered_y, source_y, edge_mask)\n'
    '    limited_y = mvf.LimitFilter(\n'
    '        protected_y, source_y, thr=max(0.45, strength * 0.65), elast=2.0\n'
    '    )\n'
    '    return _merge_luma(clip, limited_y)\n'
    '\n'
    'def _dehalo_luma(clip, strength):\n'
    '    strength = max(0.0, min(float(strength), 1.0))\n'
    '    if strength == 0.0:\n'
    '        return clip\n'
    '    source_y = core.std.ShufflePlanes(clip, 0, GRAY_CF)\n'
    '    halo = core.resize.Bicubic(\n'
    '        source_y, _m4(source_y.width / 2.4), _m4(source_y.height / 2.4),\n'
    '        filter_param_a=1/3, filter_param_b=1/3\n'
    '    )\n'
    '    halo = core.resize.Bicubic(\n'
    '        halo, source_y.width, source_y.height, filter_param_a=1, filter_param_b=0\n'
    '    )\n'
    '    halo_low = _scale_8bit(8, source_y)\n'
    '    halo_high = _scale_8bit(24, source_y)\n'
    '    halo_blend = _scale_8bit(32, source_y)\n'
    '    # Conservative abcxyz-style halo estimate, repaired and blended on luma only.\n'
    '    candidate = core.std.Expr(\n'
    '        [source_y, halo],\n'
    '        f"x {halo_low} + y < x {halo_low} + "\n'
    '        f"x {halo_high} - y > x {halo_high} - y ? ? "\n'
    '        f"x y - abs * x {halo_blend} x y - abs - * + {halo_blend} /"\n'
    '    )\n'
    '    repaired = core.rgvs.Repair(source_y, candidate, 1)\n'
    '    return _merge_luma(\n'
    '        clip, core.std.Merge(source_y, repaired, weight=strength)\n'
    '    )\n'
    '\n'
    'def _min_blur_luma(clip):\n'
    '    rg11 = core.rgvs.RemoveGrain(clip, 11)\n'
    '    rg4 = core.rgvs.RemoveGrain(clip, 4)\n'
    '    return core.std.Expr(\n'
    '        [clip, rg11, rg4],\n'
    '        "x y - x z - * 0 < x x y - abs x z - abs < y z ? ?"\n'
    '    )\n'
    '\n'
    'def _dering_luma(clip, strength):\n'
    '    strength = max(0.0, min(float(strength), 1.0))\n'
    '    if strength == 0.0:\n'
    '        return clip\n'
    '    source_y = core.std.ShufflePlanes(clip, 0, GRAY_CF)\n'
    '    smoothed_y = _min_blur_luma(source_y)\n'
    '    smoothed_y = core.rgvs.Repair(smoothed_y, source_y, 1)\n'
    '    smoothed_y = mvf.LimitFilter(\n'
    '        smoothed_y, source_y, thr=1.2, brighten_thr=0.6, elast=2.0\n'
    '    )\n'
    '    # HQDering-style ring mask: process the narrow band around strong edges, not the edge.\n'
    '    edge = source_y.std.Prewitt().std.Binarize(_scale_8bit(10, source_y))\n'
    '    outer = edge.std.Maximum().std.Maximum()\n'
    '    ring_mask = core.std.Expr([outer, edge], "x y -")\n'
    '    ring_mask = ring_mask.std.Inflate().std.Convolution(\n'
    '        matrix=[1, 1, 1, 1, 1, 1, 1, 1, 1], divisor=9\n'
    '    )\n'
    '    ringed_y = core.std.MaskedMerge(source_y, smoothed_y, ring_mask)\n'
    '    return _merge_luma(\n'
    '        clip, core.std.Merge(source_y, ringed_y, weight=strength)\n'
    '    )\n'
    '\n'
)

_LEGACY_VPY_FILTER_BLOCK = (
    'nr16 = core.nlm_ispc.NLMeans(proc16, d=0, wmode=3, h=3)\n'
)

_VPY_FILTER_BLOCK = (
    'nr16 = _denoise_luma_protected(proc16, denoise_strength)\n'
    'nr16 = _dehalo_luma(nr16, dehalo_strength)\n'
    'nr16 = _dering_luma(nr16, dering_strength)\n'
)

_PREVIOUS_VPY_POST_FILTER_BLOCK = (
    '_nr_pl = core.fmtc.bitdepth(nr16, bits=16)\n'
    'dbed = core.placebo.Deband(_nr_pl, planes=7, iterations=2, threshold=4.5, radius=16.0, grain=0.0)\n'
    'dbed = mvf.LimitFilter(dbed, _nr_pl, thr=0.55, elast=1.5, planes=[0, 1, 2])\n'
    'nr16Y = core.std.ShufflePlanes(_nr_pl, 0, GRAY_CF)\n'
    'aa_nr16Y = core.eedi2.EEDI2(nr16Y, field=1, mthresh=10, lthresh=20, vthresh=20, maxd=24, nt=50)\n'
    'aa_nr16Y = core.fmtc.resample(aa_nr16Y, proc_w, proc_h, 0, -0.5).std.Transpose()\n'
    'aa_nr16Y = core.eedi2.EEDI2(aa_nr16Y, field=1, mthresh=10, lthresh=20, vthresh=20, maxd=24, nt=50)\n'
    'aa_nr16Y = core.fmtc.resample(aa_nr16Y, proc_h, proc_w, 0, -0.5).std.Transpose()\n'
    'if (\n'
    '    aa_nr16Y.width != nr16Y.width\n'
    '    or aa_nr16Y.height != nr16Y.height\n'
    '    or aa_nr16Y.format.id != nr16Y.format.id\n'
    '):\n'
    '    aa_nr16Y = core.resize.Bicubic(\n'
    '        aa_nr16Y, nr16Y.width, nr16Y.height, format=nr16Y.format\n'
    '    )\n'
    'aaedY = core.rgvs.Repair(aa_nr16Y, nr16Y, 2)\n'
    'dbedY = core.std.ShufflePlanes(dbed, 0, GRAY_CF)\n'
    'mergedY = mvf.LimitFilter(dbedY, aaedY, thr=1.0, elast=1.5)\n'
    'merged = core.std.ShufflePlanes([mergedY, dbed], [0,1,2], YUV_CF)\n'
)

_LEGACY_WINDOWS_VPY_POST_FILTER_BLOCK = _PREVIOUS_VPY_POST_FILTER_BLOCK.replace(
    'dbed = core.placebo.Deband(_nr_pl, planes=7, iterations=2, threshold=4.5, radius=16.0, grain=0.0)\n',
    'dbed = core.neo_f3kdb.Deband(_nr_pl, 12, 72, 48, 48, 0, 0, output_depth=16)'
    '.neo_f3kdb.Deband(24, 56, 32, 32, 0, 0, output_depth=16)\n',
)

_PREVIOUS_VPY_POST_FILTER_BLOCK_V2 = (
    '# placebo.Deband accepts only 8/16-bit integer or 32-bit float.\n'
    '_nr_pl = core.fmtc.bitdepth(nr16, bits=16)\n'
    'deband_strength = max(0.0, min(float(deband_strength), 1.0))\n'
    'if deband_strength == 0.0:\n'
    '    dbed = _nr_pl\n'
    'else:\n'
    '    dbed_candidate = core.placebo.Deband(\n'
    '        _nr_pl, planes=7, iterations=2, threshold=4.5, radius=16.0, grain=0.0\n'
    '    )\n'
    '    dbed_candidate = mvf.LimitFilter(\n'
    '        dbed_candidate, _nr_pl, thr=0.55, elast=1.5, planes=[0, 1, 2]\n'
    '    )\n'
    '    dbed = dbed_candidate if deband_strength == 1.0 else core.std.Merge(\n'
    '        _nr_pl, dbed_candidate, weight=deband_strength\n'
    '    )\n'
    'dbedY = core.std.ShufflePlanes(dbed, 0, GRAY_CF)\n'
    'antialiasing_strength = max(\n'
    '    0.0, min(float(antialiasing_strength), 1.0)\n'
    ')\n'
    'if antialiasing_strength == 0.0:\n'
    '    mergedY = dbedY\n'
    'else:\n'
    '    nr16Y = core.std.ShufflePlanes(_nr_pl, 0, GRAY_CF)\n'
    '    aa_nr16Y = core.eedi2.EEDI2(\n'
    '        nr16Y, field=1, mthresh=10, lthresh=20, vthresh=20, maxd=24, nt=50\n'
    '    )\n'
    '    aa_nr16Y = core.fmtc.resample(\n'
    '        aa_nr16Y, proc_w, proc_h, 0, -0.5\n'
    '    ).std.Transpose()\n'
    '    aa_nr16Y = core.eedi2.EEDI2(\n'
    '        aa_nr16Y, field=1, mthresh=10, lthresh=20, vthresh=20, maxd=24, nt=50\n'
    '    )\n'
    '    aa_nr16Y = core.fmtc.resample(\n'
    '        aa_nr16Y, proc_h, proc_w, 0, -0.5\n'
    '    ).std.Transpose()\n'
    '    if (\n'
    '        aa_nr16Y.width != nr16Y.width\n'
    '        or aa_nr16Y.height != nr16Y.height\n'
    '        or aa_nr16Y.format.id != nr16Y.format.id\n'
    '    ):\n'
    '        aa_nr16Y = core.resize.Bicubic(\n'
    '            aa_nr16Y, nr16Y.width, nr16Y.height, format=nr16Y.format\n'
    '        )\n'
    '    aaedY = core.rgvs.Repair(aa_nr16Y, nr16Y, 2)\n'
    '    antialiasedY = mvf.LimitFilter(dbedY, aaedY, thr=1.0, elast=1.5)\n'
    '    mergedY = (\n'
    '        antialiasedY\n'
    '        if antialiasing_strength == 1.0\n'
    '        else core.std.Merge(dbedY, antialiasedY, weight=antialiasing_strength)\n'
    '    )\n'
    'merged = core.std.ShufflePlanes([mergedY, dbed], [0,1,2], YUV_CF)\n'
)

_PREVIOUS_VPY_POST_FILTER_BLOCK_V3 = _PREVIOUS_VPY_POST_FILTER_BLOCK_V2.replace(
    '    dbed_candidate = mvf.LimitFilter(\n'
    '        dbed_candidate, _nr_pl, thr=0.55, elast=1.5, planes=[0, 1, 2]\n'
    '    )\n',
    '    dbed_candidate = mvf.LimitFilter(\n'
    '        dbed_candidate, _nr_pl, thr=0.55, elast=1.5, planes=[0, 1, 2]\n'
    '    )\n'
    '    # Protect edge and texture planes while debanding flatter regions.\n'
    '    detail_mask = _nr_pl.std.Prewitt().std.Binarize(\n'
    '        threshold=_scale_8bit(3, _nr_pl)\n'
    '    )\n'
    '    detail_mask = (\n'
    '        detail_mask.std.Maximum().std.Maximum().std.Inflate().std.Convolution(\n'
    '            matrix=[1, 1, 1, 1, 1, 1, 1, 1, 1], divisor=9\n'
    '        )\n'
    '    )\n'
    '    dbed_candidate = core.std.MaskedMerge(\n'
    '        dbed_candidate, _nr_pl, detail_mask\n'
    '    )\n',
).replace(
    '    antialiasedY = mvf.LimitFilter(dbedY, aaedY, thr=1.0, elast=1.5)\n',
    '    antialiasedY = mvf.LimitFilter(aaedY, dbedY, thr=1.0, elast=1.5)\n',
)


_VPY_POST_FILTER_BLOCK = _PREVIOUS_VPY_POST_FILTER_BLOCK_V3.replace(
    '    dbed_candidate = core.placebo.Deband(\n'
    '        _nr_pl, planes=7, iterations=2, threshold=4.5, radius=16.0, grain=0.0\n'
    '    )\n',
    '    dbed_candidate = None\n'
    '    if hasattr(core, "placebo"):\n'
    '        try:\n'
    '            dbed_candidate = core.placebo.Deband(\n'
    '                _nr_pl, planes=7, iterations=2, threshold=4.5, radius=16.0, grain=0.0\n'
    '            )\n'
    '        except vs.Error as error:\n'
    '            if "vs-placebo: Vulkan initialization failed" not in str(error):\n'
    '                raise\n'
    '    if dbed_candidate is None:\n'
    '        from muvsfunc import SmoothGrad\n'
    '        dbed_candidate = SmoothGrad(_nr_pl, radius=9, thr=0.55, elast=1.5)\n',
)


def upgrade_legacy_vpy(existing: str) -> str:
    marker = 'native_kernel = ""  # optional, auto-generated by app\n\n'
    upgraded = existing
    for previous_call in VPY_LEGACY_HARDSUB_CALLS:
        upgraded = upgraded.replace(previous_call, VPY_HARDSUB_CALL)
    if (
            _PREVIOUS_GETNATIVE_KERNEL_HELPER in upgraded
            and _PREVIOUS_GETNATIVE_DESCALE_BLOCK in upgraded
    ):
        upgraded = upgraded.replace(
            _PREVIOUS_GETNATIVE_KERNEL_HELPER,
            _GETNATIVE_KERNEL_HELPER,
            1,
        ).replace(
            _PREVIOUS_GETNATIVE_DESCALE_BLOCK,
            _GETNATIVE_DESCALE_BLOCK,
            1,
        )
    if _INTEGER_GETNATIVE_KERNEL_HELPER in upgraded:
        upgraded = upgraded.replace(_INTEGER_GETNATIVE_KERNEL_HELPER, _GETNATIVE_KERNEL_HELPER, 1)
    if _LEGACY_GETNATIVE_DESCALE_BLOCK in existing and marker in existing:
        upgraded = upgraded.replace(
            marker,
            marker + _GETNATIVE_KERNEL_HELPER,
            1,
        ).replace(
            _LEGACY_GETNATIVE_DESCALE_BLOCK,
            _GETNATIVE_DESCALE_BLOCK,
            1,
        )
    can_upgrade_filter = (
        marker in upgraded
        and _GETNATIVE_KERNEL_HELPER in upgraded
        and _GETNATIVE_DESCALE_BLOCK in upgraded
    )
    if _LEGACY_VPY_FILTER_BLOCK in upgraded and can_upgrade_filter:
        filter_upgrade_base = upgraded
        missing_settings = []
        for setting_line in _VPY_PROCESSING_SETTINGS.splitlines(keepends=True):
            setting_name = setting_line.split('=', 1)[0].strip()
            if not setting_name:
                continue
            if not re.search(
                    rf'^{re.escape(setting_name)}\s*=',
                    upgraded,
                    re.MULTILINE,
            ):
                missing_settings.append(setting_line)
        if missing_settings:
            upgraded = upgraded.replace(
                marker,
                marker + ''.join(missing_settings) + '\n',
                1,
            )
        if 'def _denoise_luma_protected(' not in upgraded:
            upgraded = upgraded.replace(
                _GETNATIVE_KERNEL_HELPER,
                _GETNATIVE_KERNEL_HELPER + _VPY_PROCESSING_HELPERS,
                1,
            )
        required_helpers = (
            'def _denoise_luma_protected(',
            'def _dehalo_luma(',
            'def _dering_luma(',
        )
        required_settings = (
            'denoise_strength',
            'dehalo_strength',
            'dering_strength',
            'deband_strength',
            'antialiasing_strength',
        )
        if (
                all(helper in upgraded for helper in required_helpers)
                and all(
                    re.search(
                        rf'^{re.escape(name)}\s*=',
                        upgraded,
                        re.MULTILINE,
                    )
                    for name in required_settings
                )
        ):
            upgraded = upgraded.replace(
                _LEGACY_VPY_FILTER_BLOCK,
                _VPY_FILTER_BLOCK,
                1,
            )
        else:
            upgraded = filter_upgrade_base
    if (
            _PREVIOUS_VPY_PROCESSING_SETTINGS_V2 in upgraded
            and _PREVIOUS_VPY_POST_FILTER_BLOCK_V2 in upgraded
    ):
        upgraded = upgraded.replace(
            _PREVIOUS_VPY_PROCESSING_SETTINGS_V2,
            _VPY_PROCESSING_SETTINGS,
            1,
        ).replace(
            _PREVIOUS_VPY_POST_FILTER_BLOCK_V2,
            _VPY_POST_FILTER_BLOCK,
            1,
        )
    previous_post_filter = next((
        block
        for block in (
            _PREVIOUS_VPY_POST_FILTER_BLOCK,
            _LEGACY_WINDOWS_VPY_POST_FILTER_BLOCK,
        )
        if block in upgraded
    ), None)
    if (
            previous_post_filter is not None
            and _PREVIOUS_VPY_PROCESSING_SETTINGS in upgraded
    ):
        upgraded = upgraded.replace(
            _PREVIOUS_VPY_PROCESSING_SETTINGS,
            _VPY_PROCESSING_SETTINGS,
            1,
        ).replace(
            previous_post_filter,
            _VPY_POST_FILTER_BLOCK,
            1,
        )
    elif (
            previous_post_filter is not None
            and _VPY_PROCESSING_SETTINGS in upgraded
    ):
        upgraded = upgraded.replace(
            previous_post_filter,
            _VPY_POST_FILTER_BLOCK,
            1,
        )
    if can_upgrade_filter and _PREVIOUS_VPY_POST_FILTER_BLOCK_V3 in upgraded:
        upgraded = upgraded.replace(
            _PREVIOUS_VPY_POST_FILTER_BLOCK_V3, _VPY_POST_FILTER_BLOCK, 1,
        )
    return upgraded
