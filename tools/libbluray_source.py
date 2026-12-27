"""Resolve matching VideoLAN sources for BD-J and the corresponding source distribution."""

from hashlib import file_digest, sha256
from lzma import LZMAError
from pathlib import Path
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from tools.macos_build_support import digest, download, output


def libbluray_urls(version: str) -> tuple[str, str, str]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"Invalid libbluray version: {version}")
    base = f"libbluray-{version}"
    release = f"https://download.videolan.org/pub/videolan/libbluray/{version}/{base}.tar"
    return (f"https://code.videolan.org/videolan/libbluray/-/archive/{version}/{base}.tar.gz",
            release + ".xz", release + ".bz2")


def libbluray_version(source: str) -> str | None:
    match = re.search(r"/archive/(\d+\.\d+\.\d+)/libbluray-", source)
    if match and source == libbluray_urls(match[1])[0]:
        return match[1]
    return None


def _check_sources(path: Path, version: str) -> None:
    # A CDN can return an HTML page with HTTP 200. Check the inputs before compiling.
    root = f"libbluray-{version}"
    with tarfile.open(path) as archive:
        for name in ("COPYING", "contrib/asm/LICENSE.txt", "src/libbluray/bdj/java/org/videolan/Libbluray.java"):
            member = archive.getmember(f"{root}/{name}")
            if not member.isfile() or not member.size:
                raise ValueError(f"Invalid libbluray source: {name}")


def cached_source(version: str, cache: Path) -> tuple[Path, str] | None:
    # Check all URL-indexed entries before contacting either host.
    for url in libbluray_urls(version):
        path = cache / sha256(url.encode()).hexdigest()
        if not path.is_file():
            continue
        try:
            if digest(path) == path.with_suffix(".sha256").read_text(encoding="ascii").strip():
                _check_sources(path, version)
                return path, url
        except (OSError, EOFError, KeyError, ValueError, LZMAError, tarfile.TarError):
            continue
    return None


def _fetch(url: str, version: str, cache: Path, *, checksum: tuple[str, str] | None = None) -> Path:
    # Publish only verified inputs, even when a previous download had a valid receipt for an error page.
    cache.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=cache) as tmp:
        pending = download(url, Path(tmp))
        if checksum:
            algorithm, expected = checksum
            with pending.open("rb") as stream:
                if file_digest(stream, algorithm).hexdigest() != expected.lower():
                    raise ValueError(f"Checksum mismatch for {url}")
        _check_sources(pending, version)
        path = cache / pending.name
        pending.replace(path)
        pending.with_suffix(".sha256").replace(path.with_suffix(".sha256"))
    return path


def libbluray_source(version: str, cache: Path) -> tuple[Path, str]:
    if cached := cached_source(version, cache):
        print(f"Reusing cached libbluray {version} sources.", flush=True)
        return cached
    tag, *releases = libbluray_urls(version)
    try:
        return _fetch(tag, version, cache), tag
    except (subprocess.CalledProcessError, EOFError, KeyError, ValueError, LZMAError, tarfile.TarError) as error:
        print(f"Cannot use {tag} ({error}). Trying the VideoLAN release.", flush=True)

    # The release archive and checksum extensions vary across distro versions.
    curl = ("curl", "-fLsS", "--retry", "4", "--connect-timeout", "20")
    index = output(*curl, releases[0].rsplit("/", 1)[0] + "/")
    for url in releases:
        name = url.rsplit("/", 1)[1]
        receipt = re.search(r'href="' + re.escape(name) + r'\.(sha256|sha512)(sum)?"', index)
        if receipt:
            break
    else:
        raise ValueError(f"No checksummed VideoLAN release for libbluray {version}")
    algorithm = receipt[1]
    fields = output(*curl, url + "." + algorithm + (receipt[2] or "")).split()
    if len(fields) != 2 or fields[1].removeprefix("*") != name:
        raise ValueError(f"Invalid libbluray release checksum: {url}")
    return _fetch(url, version, cache, checksum=(algorithm, fields[0])), url
