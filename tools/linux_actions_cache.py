"""Fingerprint the combined Ubuntu build cache."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.actions_cache import fingerprint, write_snapshot_key


def apt_manifest_archives(manifest: Path) -> dict[str, str] | None:
    if not manifest.is_file():
        return None
    packages = json.loads(manifest.read_bytes())
    if not packages:
        return None
    required = {}
    for _, _, _, source in packages:
        if source is None:
            continue
        filename, checksum = source
        if Path(filename).name != filename or not filename.endswith(".deb"):
            raise ValueError(f"Invalid package in the cached APT manifest: {filename}")
        required[f"archives/{filename}"] = checksum
    return required


def apt_fingerprint(cache: Path) -> str:
    manifest = cache / "apt-runtime/packages.json"
    required = apt_manifest_archives(manifest)
    if required is None:
        return ""
    return fingerprint((
        ("manifest", manifest.parent, manifest.name),
        ("archives", cache / "apt", "*.deb"),
    ), required)


def compact_cache(cache: Path) -> bool:
    # Native archives and the prepared SDK, Python, and uosc directories serve warm builds.
    downloads = cache / "downloads"
    unused = [path for path in downloads.glob("*") if re.fullmatch(r"[0-9a-f]{64}", path.name) and path.is_file()]
    required = apt_manifest_archives(cache / "apt-runtime/packages.json")
    if required is not None:
        unused.extend(path for path in (cache / "apt").glob("*.deb") if f"archives/{path.name}" not in required)
    for path in unused:
        path.unlink()
    return bool(unused)


def snapshot_checksums(cache: Path, home: Path) -> dict[str, str]:
    checksums = {
        "setup": fingerprint((
            *((name, cache / name, "**/*") for name in ("downloads", "pip", "ccache", "cargo")),
            ("cargo-registry", home / ".cargo/registry/cache", "**/*"),
            ("cargo-git", home / ".cargo/git/db", "**/*"),
        )),
        "tools": fingerprint((("components", cache / "builds/components", "*.tar.xz"),)),
    }
    checksums["apt"] = apt_fingerprint(cache)
    return {name: digest for name, digest in checksums.items() if digest}


def main() -> None:
    cache = Path(os.environ["BLURAY_SETUP_CACHE_DIR"])
    compacted = compact_cache(cache)
    if os.environ.get("CACHED_BUILD") == "true" and not compacted:
        return
    checksums = snapshot_checksums(cache, Path.home())
    if "tools" not in checksums or "apt" not in checksums:
        raise ValueError("The Ubuntu cache needs verified tool archives and an APT manifest")
    write_snapshot_key(checksums)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError) as error:
        sys.exit(str(error))
