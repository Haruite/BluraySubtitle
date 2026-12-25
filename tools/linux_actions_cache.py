"""Fingerprint the combined Ubuntu build cache."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.actions_cache import (
    fingerprint, remove_cache_paths, report_cache_sizes, retain_cache_paths, write_snapshot_key,
)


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


def compact_cache(cache: Path, home: Path, receipts: Path) -> None:
    downloads = cache / "downloads"
    retained = [downloads / "opencv", downloads / "notices"]
    for name in ("cpython", "uosc"):
        directory = downloads / name
        receipt = receipts / name
        selected = Path(receipt.read_text().strip()) if receipt.is_file() else directory
        retained.append(selected if selected.is_relative_to(directory) and selected.is_file() else directory)

    qt = downloads / "qt66"
    sdks = []
    for record in cache.glob("build-environment-*"):
        lines = record.read_text().splitlines()
        if len(lines) > 1:
            prefix = Path(lines[1])
            if prefix.name == "usr" and prefix.is_relative_to(qt) and prefix.parent.name.startswith("sdk-") and prefix.is_dir():
                sdks.append(prefix.parent)
    # The verified SDK can be reused directly. RPMs and the index are needed to assemble it only.
    retain_cache_paths(downloads, [*retained, *(sdks or [qt])])

    # These downloads and objects are only used by the libdovi source fallback.
    unused = [cache / "cargo", home / ".cargo/registry/cache", home / ".cargo/git/db",
              cache / "pip/http", cache / "pip/selfcheck", cache / "ccache/tmp"]
    required = apt_manifest_archives(cache / "apt-runtime/packages.json")
    if required is not None:
        unused.extend(path for path in (cache / "apt").glob("*.deb") if f"archives/{path.name}" not in required)
    remove_cache_paths(unused)


def snapshot_checksums(cache: Path) -> dict[str, str]:
    checksums = {
        "setup": fingerprint(tuple((name, cache / name, "**/*") for name in ("downloads", "pip", "ccache"))),
        "tools": fingerprint((("components", cache / "builds/components", "*.tar.xz"),)),
    }
    checksums["apt"] = apt_fingerprint(cache)
    return {name: digest for name, digest in checksums.items() if digest}


def main() -> None:
    cache = Path(os.environ["BLURAY_SETUP_CACHE_DIR"])
    compact_cache(cache, Path.home(), Path(os.environ["BLURAY_LINUX_CACHE_RECEIPTS"]))
    report_cache_sizes(cache, (
        "builds/components", "apt", "downloads/cpython", "downloads/notices", "downloads/opencv",
        "downloads/qt66", "downloads/uosc", "pip", "ccache",
    ))
    checksums = snapshot_checksums(cache)
    if "tools" not in checksums or "apt" not in checksums:
        raise ValueError("The Ubuntu cache needs verified tool archives and an APT manifest")
    # A cache saved before pruning can contain files outside these fingerprints.
    write_snapshot_key({**checksums, "retention": "2"})


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError) as error:
        sys.exit(str(error))
