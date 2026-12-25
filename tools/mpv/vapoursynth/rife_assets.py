"""Source-tree entry point for the portable mpv plugin registry."""

from pathlib import Path
from runpy import run_path


registry = run_path(str(Path(__file__).resolve().parents[3] / "src/core/mpv_plugins.py"))
RIFE_LIBRARY = registry["RIFE_LIBRARY"]
RIFE_MODEL_DIR = registry["RIFE_MODEL_DIR"]
RIFE_FILES = registry["RIFE_FILES"]
plugin_filename = registry["plugin_filename"]
plugin_path = registry["plugin_path"]

if __name__ == "__main__":
    print(RIFE_LIBRARY, RIFE_MODEL_DIR)
