"""Capture the source inputs of a binary build before it leaves its native runner."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
INDEX = "source-index.json"


def fdk_version(executable: Path) -> str:
    version, _, checksum = Path(str(executable) + ".build.txt").read_text(encoding="utf-8-sig").splitlines()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or hashlib.sha256(executable.read_bytes()).hexdigest() != checksum.lower():
        raise ValueError(f"FDK-AAC build record does not match {executable}")
    return version


def _copy_upstream_text(item: tuple[Path, str]) -> None:
    target, source = item
    for attempt in range(3):
        try:
            url = source if source.startswith("https://") else "https://raw.githubusercontent.com/" + source
            with urlopen(url, timeout=30) as response:
                content = response.read(1024 * 1024)
            if len(content) < 80 or b"<html" in content.lower() or len(content) == 1024 * 1024:
                raise ValueError(f"Invalid license text from {source}")
            if source.endswith("/src/clense.cpp"):
                content = content[:content.index(b"*/") + 2] + b"\n"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            return
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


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
        if name == "znedi3":  # Staged directly from the sdist.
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
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(_copy_upstream_text, ((legal / file, url) for file, url in notices.items())))
