"""Resolve the complete MKVToolNix source distribution used by desktop builds."""

import os
from pathlib import Path
import re
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.i18n import translate_text


def latest_mkvtoolnix_version(language: str = "") -> str:
    # The Git archive lacks configure and the bundled libebml, libmatroska and fmt sources.
    # Select a published archive with its checksum even when a newer Git tag already exists.
    with urllib.request.urlopen("https://mkvtoolnix.download/sources/", timeout=60) as response:
        index = response.read().decode("utf-8")
    files = set(re.findall(r'href="(?:\./)?mkvtoolnix-(\d+(?:\.\d+)+)\.tar\.xz(\.sha256)?"', index))
    versions = [version for version, suffix in files if not suffix and (version, ".sha256") in files]
    if not versions:
        locale = language or os.environ.get("BLURAY_LANG") or os.environ.get("LANG", "en")
        raise ValueError(translate_text(
            "No MKVToolNix source archive with a SHA-256 checksum found",
            "zh" if locale.lower().startswith("zh") else "en",
        ))
    return max(versions, key=lambda v: tuple(map(int, v.split("."))))


if __name__ == "__main__":
    print(latest_mkvtoolnix_version(sys.argv[1] if len(sys.argv) > 1 else ""))
