"""Platform-specific plugin names and RIFE files used by mpv presets."""

from platform import machine
import sys


_PLATFORM = "freebsd" if sys.platform.startswith("freebsd") else "linux"
_ARCHITECTURE = "aarch64" if machine() in ("aarch64", "arm64") else "x86-64"
RIFE_LIBRARY = f"librife_{_PLATFORM}_{_ARCHITECTURE}.so"
RIFE_MODEL_DIR = "models/rife-v4.6_ensembleFalse"
RIFE_FILES = (RIFE_LIBRARY, f"{RIFE_MODEL_DIR}/flownet.bin", f"{RIFE_MODEL_DIR}/flownet.param")


def plugin_filename(name):
    if not name.endswith(".so"):
        return name
    if sys.platform == "win32":
        return name.removeprefix("lib")[:-3] + ".dll"
    if sys.platform == "darwin":
        return "lib" + name.removeprefix("lib")[:-3] + ".dylib"
    return name


if __name__ == "__main__":
    print(RIFE_LIBRARY, RIFE_MODEL_DIR)
