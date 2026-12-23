"""Fetch the OpenCV source tree used by the Linux, macOS and FreeBSD OCR builds."""

import argparse
import hashlib
from http.client import IncompleteRead
import json
from pathlib import Path
import re
import tarfile
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.request import urlopen


def pypi_source(version: str) -> tuple[str, str]:
    # The fourth version component is the wheel packaging revision.
    with urlopen("https://pypi.org/pypi/opencv-python-headless/json", timeout=30) as response:
        releases = json.load(response)["releases"]
    archives = {}
    for name, files in releases.items():
        base, _, revision = name.rpartition(".")
        if base == version and revision.isdecimal():
            for item in files:
                if item["packagetype"] == "sdist" and not item["yanked"]:
                    archives[int(revision)] = item
    if not archives:
        raise ValueError(f"No PyPI source distribution for OpenCV {version}")
    item = archives[max(archives)]
    return item["url"], item["digests"]["sha256"]


def extract(archive: Path, destination: Path, version: str) -> None:
    with TemporaryDirectory(dir=destination.parent) as temp:
        with tarfile.open(archive, "r:gz") as source:
            source.extractall(temp, filter="data")
        root, = Path(temp).iterdir()
        if (root / "opencv/CMakeLists.txt").is_file():
            root = root / "opencv"
        header = root / "modules/core/include/opencv2/core/version.hpp"
        if not header.is_file() or not (root / "CMakeLists.txt").is_file():
            raise ValueError("Missing OpenCV source files")
        fields = dict(re.findall(r"^#define\s+CV_VERSION_(MAJOR|MINOR|REVISION)\s+(\d+)",
                                 header.read_text(encoding="utf-8"), re.M))
        if ".".join(fields.get(key, "") for key in ("MAJOR", "MINOR", "REVISION")) != version:
            raise ValueError(f"Unexpected source version for OpenCV {version}")
        root.rename(destination)


def prepare_opencv(version: str, cache: Path, destination: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / "source.tar.gz"
    receipt = cache / "source.sha256"
    if archive.is_file() and receipt.is_file():
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if receipt.read_bytes().strip() == f"{version} {digest}".encode():
            extract(archive, destination, version)
            return

    github = f"https://codeload.github.com/opencv/opencv/tar.gz/refs/tags/{version}"
    with TemporaryDirectory(dir=cache) as tmp:
        pending = Path(tmp) / "source.tar.gz"
        for attempt in range(3):
            delay = 5 * 2 ** attempt
            for provider in ("GitHub", "PyPI"):
                try:
                    url, expected = (github, "") if provider == "GitHub" else pypi_source(version)
                    checksum = hashlib.sha256()
                    with urlopen(url, timeout=90) as response, pending.open("wb") as output:
                        while block := response.read(1024 * 1024):
                            checksum.update(block)
                            output.write(block)
                    digest = checksum.hexdigest()
                    if expected and digest != expected:
                        raise ValueError(f"OpenCV {version} source checksum mismatch")
                    extract(pending, destination, version)
                except (OSError, IncompleteRead, EOFError, tarfile.TarError, ValueError) as error:
                    if isinstance(error, HTTPError) and error.code == 429:
                        retry = error.headers.get("Retry-After", "")
                        delay = max(delay, 30 * 2 ** attempt, int(retry) if retry.isdecimal() else 0)
                    print(f"OpenCV {version} download from {provider} failed: {error}", flush=True)
                    continue
                pending.replace(archive)
                receipt.write_text(f"{version} {digest}\n")
                return
            if attempt < 2:
                time.sleep(delay)
    raise RuntimeError(f"Unable to fetch OpenCV {version} from GitHub or PyPI")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("cache", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    prepare_opencv(args.version, args.cache, args.destination)
