"""VapourSynth preset dependencies shared by setup, the GUI and mpv's VPy scripts."""

from pathlib import Path
from platform import machine
import sys


_ARM = machine().lower() in ("aarch64", "arm64")
_PLATFORM = "freebsd" if sys.platform.startswith("freebsd") else "linux"
RIFE_LIBRARY = {"win32": "rife.dll", "darwin": "librife.dylib"}.get(
    sys.platform, f"librife_{_PLATFORM}_{'aarch64' if _ARM else 'x86-64'}.so")
RIFE_MODEL_DIR = "models/rife-v4.6_ensembleFalse"
RIFE_FILES = (RIFE_LIBRARY, f"{RIFE_MODEL_DIR}/flownet.bin", f"{RIFE_MODEL_DIR}/flownet.param")

PRESETS = {
    "mvtools": ("MVTools Interpolation", ("mvtools.so",)),
    "rife": ("RIFE Vulkan Interpolation", (*RIFE_FILES, "libmiscfilters.so")),
    "ccd": ("CCD Chroma Denoise", ("libccd.so",)),
    "bm3d": ("BM3D CPU Luma Denoise", ("bm3d.so",)),
}


def plugin_filename(name):
    if not name.endswith(".so") or name == RIFE_LIBRARY:
        return name
    stem = name.removeprefix("lib")[:-3]
    if sys.platform == "win32":
        return "MiscFilters.dll" if stem == "miscfilters" else stem + ".dll"
    if sys.platform == "darwin":
        return "lib" + stem + ".dylib"
    return name


def plugin_path(directory, name):
    """Use the same filename aliases for menu discovery and LoadPlugin."""
    directory = Path(directory)
    filename = plugin_filename(name)
    candidates = [filename]
    if name == RIFE_LIBRARY:
        if sys.platform == "win32":
            candidates += ["librife.dll", f"librife_windows_{'arm64' if _ARM else 'x86-64'}.dll"]
        elif sys.platform == "darwin":
            candidates += ["rife.dylib", f"librife_macos_{'arm64' if _ARM else 'x86-64'}.dylib"]
        else:
            candidates += ["librife.so", "rife.so"]
    elif filename.endswith((".dylib", ".dll", ".so")):
        candidates.append(filename.removeprefix("lib") if filename.startswith("lib") else "lib" + filename)
    if sys.platform == "win32" and filename == "MiscFilters.dll":
        # Classic ships SCDetect with the core, next to the external plugin directory.
        candidates.append(directory.absolute().parent / "coreplugins" / filename)
    for candidate in candidates:
        path = directory / candidate
        if path.is_file() and path.stat().st_size:
            return path
    return None


def available_presets(directory):
    return [name for name, (_, files) in PRESETS.items()
            if all(plugin_path(directory, filename) is not None for filename in files)]
