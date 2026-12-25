"""Capture the source inputs of a binary build before it leaves its native runner."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
INDEX = "source-index.json"


def fdk_version(executable: Path) -> str:
    version, _, checksum = Path(str(executable) + ".build.txt").read_text(encoding="utf-8-sig").splitlines()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or hashlib.sha256(executable.read_bytes()).hexdigest() != checksum.lower():
        raise ValueError(f"FDK-AAC build record does not match {executable}")
    return version


def notice_cache() -> Path:
    return Path(os.environ.get("BLURAY_SETUP_CACHE_DIR", ROOT / "build")) / "downloads/notices"


def _download_notice(source: str) -> bytes:
    github = not source.startswith("https://")
    url = "https://raw.githubusercontent.com/" + source if github else source
    limit = 1024 * 1024
    for attempt in range(5):
        request = Request(url)
        if github and attempt == 2:
            # A saturated raw content backend can fail across successive requests.
            owner, repo, ref, path = source.split("/", 3)
            request = Request(f"https://api.github.com/repos/{owner}/{repo}/contents/{path}?ref={ref}",
                              headers={"Accept": "application/vnd.github.raw+json"})
        try:
            with urlopen(request, timeout=30) as response:
                content = response.read(limit)
                if len(content) == limit:
                    raise ValueError(f"License text too large: {request.full_url}")
                if remaining := getattr(response, "length", None):
                    raise IncompleteRead(content, remaining)
            if len(content) < 80 or b"<html" in content.lower() or content.lstrip().startswith(b'{"message":'):
                raise ValueError(f"Invalid license text from {request.full_url}")
            if source.endswith("/src/clense.cpp"):
                header, end, _ = content.partition(b"*/")
                if not end:
                    raise ValueError(f"Missing license header in {request.full_url}")
                content = header + end + b"\n"
            return content
        except (OSError, IncompleteRead) as error:
            delay = 2 ** (attempt + 1)
            if isinstance(error, HTTPError):
                error.close()
                if request.full_url == url and error.code < 500 and error.code not in (408, 429):
                    raise RuntimeError(f"Cannot download {url}: {error}") from error
                retry_after = (error.headers or {}).get("Retry-After", "")
                if retry_after.isdecimal():
                    delay = max(delay, int(retry_after))
            if attempt == 4:
                raise RuntimeError(f"Cannot download {url}: {error}") from error
            print(f"License download failed for {request.full_url}: {error}. Retrying in {delay}s.", flush=True)
            time.sleep(delay)


def _copy_upstream_text(item: tuple[Path, str]) -> None:
    target, source = item
    # Cache by the complete versioned source. Commit the text and its digest together.
    cache = notice_cache() / hashlib.sha256(source.encode()).hexdigest()
    content = b""
    if cache.is_file():
        digest, _, cached = cache.read_bytes().partition(b"\n")
        if digest == hashlib.sha256(cached).hexdigest().encode("ascii"):
            content = cached
    if not content:
        content = _download_notice(source)
        cache.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cache.parent) as directory:
            pending = Path(directory) / "notice"
            pending.write_bytes(hashlib.sha256(content).hexdigest().encode("ascii") + b"\n" + content)
            pending.replace(cache)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def windows_libraries(legal: Path, arm64: bool) -> dict[str, str]:
    """Keep the MSYS2 notices and versions for dependencies linked into the Windows DLLs."""
    root = Path(os.environ.get("BLURAY_MSYS2_ROOT", r"C:\msys64"))
    prefix = "clangarm64" if arm64 else "ucrt64"
    packages = "mingw-w64-clang-aarch64-" if arm64 else "mingw-w64-ucrt-x86_64-"
    versions = {}
    for name in ("fribidi", "glib2", "libiconv", "gettext-runtime", "libplacebo", "harfbuzz", "graphite2",
                 "libunibreak", "pcre2", "brotli", "freetype", "libpng", "zlib", "bzip2"):
        licenses = root / prefix / "share/licenses" / name
        if licenses.is_dir():
            shutil.copytree(licenses, legal / "msys2" / name, dirs_exist_ok=True)
        for desc in (root / "var/lib/pacman/local").glob(f"{packages}{name}-[0-9]*/desc"):
            fields = dict(re.findall(r"^%([A-Z]+)%\n(.*)", desc.read_text(encoding="utf-8"), re.M))
            if fields["NAME"] == packages + name:
                versions[name] = fields["VERSION"].rsplit("-", 1)[0].split(":")[-1]
    return versions


def _linux_filter_notices(plugins: dict[str, str]) -> dict[str, str]:
    names = {"legacy-filters": "COPYING.LESSER", "lsmas": "VapourSynth/LICENSE",
             "placebo": "COPYING", "assrender": "README.md"}
    files = {}
    for name, url in plugins.items():
        if name in ("znedi3", "mvc", "edge264"):  # Already staged from the exact build inputs.
            continue
        if name == "fmtconv":
            files["fmtconv/COPYING"] = url.replace("/-/archive/", "/-/raw/").rsplit("/", 1)[0] + "/COPYING"
            continue
        match = re.fullmatch(r"https://codeload.github.com/(.+?)/tar.gz/(.+)", url)
        if not match:
            raise ValueError(f"Unsupported filter source: {url}")
        path = names.get(name, "LICENSE")
        if name == "removegrain":
            # License grants for this plugin appear in the source headers.
            path = "src/clense.cpp"
        filename = "COPYRIGHT.txt" if name == "removegrain" else Path(path).name
        files[f"{name}/{filename}"] = f"{match[1]}/{match[2]}/{path}"
    return files


def package_sources(legal: Path, platform: str, versions: dict, plugins: dict, *, dependencies=None, libraries=None) -> None:
    """Use the resolved versions, including distro revisions, never a later lookup of 'latest'."""
    legal.mkdir(parents=True, exist_ok=True)
    for filename in ("GPL-3.0.txt", "getnative-MIT.txt"):
        shutil.copyfile(ROOT / "legal" / filename, legal / filename)
    inputs = {key.removesuffix("_VERSION").lower(): value for key, value in versions.items()
              if key.endswith("_VERSION")}
    record = {"platform": platform, "versions": inputs, "plugins": plugins, "dependencies": dependencies or {},
              "libraries": libraries or {}}
    (legal / INDEX).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if platform not in ("windows", "linux"):
        # These two bundles already stage upstream license trees or FreeBSD ports notices.
        return
    notices = {
        "fdkaac-COPYING.txt": f"nu774/fdkaac/v{inputs['fdkaac']}/COPYING",
        "FDK-AAC-NOTICE.txt": f"mstorsjo/fdk-aac/v{inputs['fdk_aac']}/NOTICE",
        "libFLAC-BSD.txt": f"xiph/flac/{inputs['flac']}/COPYING.Xiph",
        "GPL-2.0.txt": f"xiph/flac/{inputs['flac']}/COPYING.GPL",
        "SVT-AV1-Clear.txt": f"AOMediaCodec/SVT-AV1/v{inputs['svt_av1']}/LICENSE.md",
        "SVT-AV1-BSD2.txt": f"AOMediaCodec/SVT-AV1/v{inputs['svt_av1']}/LICENSE-BSD2.md",
        "dovi_tool-MIT.txt": f"quietvoid/dovi_tool/{inputs['dovi_tool']}/LICENSE",
        "hdr10plus_tool-MIT.txt": f"quietvoid/hdr10plus_tool/{inputs['hdr10plus_tool']}/LICENSE",
    }
    if platform == "linux":
        for name, url in _linux_filter_notices(plugins).items():
            notices["vapoursynth/components/" + name] = url
        notices.update({
            "libass-ISC.txt": f"libass/libass/{inputs['libass']}/COPYING",
            "VSEdit-MIT.txt": f"YomikoR/VapourSynth-Editor/{inputs['vsedit']}/LICENSE",
            "mpv-Copyright.txt": f"mpv-player/mpv/{inputs['mpv']}/Copyright",
        })
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(_copy_upstream_text, ((legal / file, url) for file, url in notices.items())))
