"""Assemble one source distribution from the verified build records for this commit."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import gzip
from functools import cache
from hashlib import file_digest, sha256
from http.client import HTTPException
import io
import json
import lzma
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from tools.libbluray_source import libbluray_source, libbluray_urls, libbluray_version


ARCHIVE = "BluraySubtitle_sources.tar.xz"
PACKAGES = (
    "windows_x64.7z", "windows_x64_compat.7z", "windows_arm64.7z",
    "linux_x64.tar.xz", "linux_arm64.tar.xz", "freebsd_x64.tar.xz",
    "macos_x64.zip", "macos_arm64.zip",
)
SITE = "https://sbx.mysmy.top/tools/BluraySubtitle"
GNU_ROOT = "https://ftp.gnu.org/gnu/"
GNU_MIRRORS = ("https://mirrors.kernel.org/gnu/", "https://mirrors.ustc.edu.cn/gnu/")
MAX_SIZE = 2**31 - 1


def published_record(name: str) -> dict[str, str]:
    for attempt in range(3):
        try:
            request = Request(f"{SITE}/{name}.txt?poll={time.time_ns()}", headers={"Cache-Control": "no-cache"})
            with urlopen(request, timeout=25) as response:
                return dict(line.split("=", 1) for line in response.read(65536).decode().splitlines() if "=" in line)
        except OSError as error:
            if isinstance(error, HTTPError) and error.code == 404:
                return {}
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def matching_records(commit: str) -> dict[str, dict]:
    names = ["BluraySubtitle_" + entry for entry in PACKAGES]
    with ThreadPoolExecutor(len(names)) as pool:
        records = dict(zip(names, pool.map(published_record, names)))
    missing = [name for name, record in records.items() if record.get("commit") != commit]
    if missing:
        print(f"Skipping sources for {commit}. Missing matching packages: {', '.join(missing)}")
        return {}
    for name, fields in records.items():
        if not re.fullmatch("[a-f0-9]{64}", fields.get("sha256", "")):
            raise ValueError(f"Invalid binary digest for {name}")
        index = json.loads(gzip.decompress(base64.b64decode(fields["sources"], validate=True)))
        if index["platform"] != name.split("_")[1]:
            raise ValueError(f"Wrong source index for {name}")
        records[name] = {**index, "sha256": fields["sha256"]}
    return records


def github(repo: str, ref: str) -> str:
    return f"https://codeload.github.com/{repo}/tar.gz/{ref}"


def source_url(url: str) -> str:
    match = re.fullmatch(r"https://github.com/([^/]+/[^/]+)/tree/(.+)", url)
    if match:
        return github(*match.groups())
    # Only upstream source archives recorded by the build can be fetched.
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.netloc not in {
        "codeload.github.com", "gitlab.com", "files.pythonhosted.org", "code.videolan.org",
        "fftw.org", "www.fftw.org", "github.com", "download.videolan.org",
    } or not (parsed.path.endswith((".tar.gz", ".tar.xz", ".tar.bz2", ".zip")) or
              (parsed.netloc == "codeload.github.com" and "/tar.gz/" in parsed.path))):
        raise ValueError(f"Unexpected source URL: {url}")
    return url


def sources(record: dict) -> dict[str, str]:
    platform = record["platform"]
    versions = record["versions"]

    def version(key):
        # Retain the original package revision in the manifest, strip only the Ports suffix upstream.
        value = versions[key]
        if platform == "freebsd":
            value = re.sub(r"(?:_\d+)?(?:,\d+)?$", "", value)
        return value

    for key, value in versions.items():
        if key != "x264" and not re.fullmatch(r"[A-Za-z0-9._,+~-]+", value):
            raise ValueError(f"Invalid {key} version: {value!r}")
    codec = version("ffmpeg").removeprefix("n")
    mkv = version("mkvtoolnix").removeprefix("v")
    udf = version("libudfread")
    vs = version("vapoursynth")
    result = {
        "ffmpeg": github("FFmpeg/FFmpeg", "n" + codec),
        "flac": github("xiph/flac", version("flac")),
        "fdkaac": github("nu774/fdkaac", "v" + version("fdkaac").lstrip("v")),
        "fdk-aac": github("mstorsjo/fdk-aac", "v" + version("fdk_aac").lstrip("v")),
        "x265": github("Multicorewareinc/x265", version("x265")),
        "mkvtoolnix": f"https://mkvtoolnix.download/sources/mkvtoolnix-{mkv}.tar.xz",
        "libudfread": f"https://download.videolan.org/pub/videolan/libudfread/libudfread-{udf}.tar.xz",
        "libass": github("libass/libass", version("libass")),
        "libsndfile": github("libsndfile/libsndfile", version("libsndfile")),
        "vapoursynth": (github("AmusementClub/vapoursynth-classic", vs) if ".A" in vs
                        else "pypi:VapourSynth/" + vs.lstrip("R")),
        "pycountry": "pypi:pycountry/" + version("pycountry"),
        "PyQt6": "pypi:PyQt6/" + version("pyqt"),
    }
    if platform == "freebsd":
        # The FreeBSD port builds the meson-ports fork, not the VideoLAN branch.
        result["x264"] = "freebsd:x264/" + version("x264")
        if re.search(r"\.\d{8}$", version("libsndfile")):
            result["libsndfile"] = "freebsd:libsndfile/" + version("libsndfile")
        if "libplacebo_mpv" in versions:
            result["libplacebo-mpv"] = github("haasn/libplacebo", "v" + version("libplacebo_mpv").lstrip("v"))
    else:
        revision = versions["x264"].split()[-1]
        if not re.fullmatch("[0-9a-f]{7,40}", revision):
            raise ValueError(f"No x264 commit in {revision}")
        result["x264"] = github("mirror/x264", revision)
    qt = {version("qt") if "qt" in versions else version("vsedit_qt")}
    if "mkvtoolnix_qt" in versions:
        qt.add(version("mkvtoolnix_qt"))
    if platform in ("macos", "linux"):
        qt.add("6.6.3")
        result["PyQt6-compat"] = "pypi:PyQt6/6.6.1"
    for ver in sorted(qt):
        if ver == "6.8.5" and platform == "windows":
            result["qt6windows7"] = github("crystalidea/qt6windows7", "v" + ver)
            continue
        modules = ["qtbase", "qtsvg", "qtimageformats", "qttranslations", "qtmultimedia", "qtwebsockets"]
        if platform in ("linux", "freebsd"):
            modules.append("qtwayland")
        for module in modules:
            result[f"{module}-{ver}"] = github("qt/" + module, "v" + ver)
    if "seven_zip" in versions:
        result["7zip"] = github("ip7z/7zip", version("seven_zip"))
    if "pyinstaller" in versions:
        result["pyinstaller"] = "pypi:pyinstaller/" + version("pyinstaller")
    if "mpv" in versions:
        result["mpv"] = github("mpv-player/mpv", "v" + version("mpv").lstrip("v"))
        result["uosc"] = github("tomasklaen/uosc", version("uosc").lstrip("v"))
    if "libbluray" in versions:
        ver = version("libbluray")
        result["libbluray"] = libbluray_urls(ver)[0]
    if "glibc" in versions:
        result["glibc"] = f"{GNU_ROOT}glibc/glibc-{version('glibc')}.tar.xz"
    for name, revision in record.get("libraries", {}).items():
        ver = re.sub(r"(?:_\d+)?(?:,\d+)?$", "", revision).lstrip("v")
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", ver):
            raise ValueError(f"Invalid library version: {revision}")
        if name == "libbluray":
            result[name] = libbluray_urls(ver)[0]
        elif name == "glib2":
            result[name] = github("GNOME/glib", ver)
        elif name == "fribidi":
            result[name] = github("fribidi/fribidi", "v" + ver)
        elif name in ("libplacebo", "libplacebo_mpv"):
            result[name] = github("haasn/libplacebo", "v" + ver)
        elif name == "libiconv":
            result[name] = f"{GNU_ROOT}libiconv/libiconv-{ver}.tar.gz"
        elif name == "gettext-runtime":
            result[name] = f"{GNU_ROOT}gettext/gettext-{ver}.tar.xz"
        elif name == "fftw":
            result[name] = f"https://fftw.org/fftw-{ver}.tar.gz"
    for group in ("plugins", "dependencies"):
        for name, url in record[group].items():
            # RIFE is MIT. Retain its URL in the package index without republishing
            # the upstream repository's entire collection of trained models.
            if group == "plugins" and name == "rife":
                continue
            result[f"{group}/{name}"] = source_url(url)
    return result


@cache
def port_file(path: str) -> bytes:
    url = "https://raw.githubusercontent.com/freebsd/freebsd-ports/main/" + path
    with urlopen(url, timeout=45) as response:
        return response.read()


def freebsd_materials(record: dict, previous: dict[str, bytes]) -> dict[str, bytes]:
    """Include the native recipes and the patches named in the Ports distinfo files."""
    materials = {}
    for port, repo in (("multimedia/x264", ""), ("audio/libsndfile", "libsndfile/libsndfile"),
                       ("multimedia/x265", "Multicorewareinc/x265")):
        name = port.split("/")[1]
        version = re.sub(r"(?:_\d+)?(?:,\d+)?$", "", record["versions"][name])
        for filename in ("Makefile", "distinfo"):
            key = f"{port}/{filename}"
            materials[key] = previous.get(key) or port_file(key)
        if not re.search(rf"(?m)^(?:PORT|DIST)VERSION=\s*{re.escape(version)}$",
                         materials[f"{port}/Makefile"].decode()):
            raise ValueError(f"FreeBSD {port} has changed since {version}")
        for filename, expected in re.findall(r"SHA256 \(([0-9a-f]{40}\.patch)\) = ([a-f0-9]{64})",
                                             materials[f"{port}/distinfo"].decode()):
            key = f"{port}/{filename}"
            patch = previous.get(key)
            if patch is None or sha256(patch).hexdigest() != expected:
                with urlopen(f"https://github.com/{repo}/commit/{filename}", timeout=45) as response:
                    patch = response.read()
                if sha256(patch).hexdigest() != expected:
                    raise ValueError(f"Incorrect Ports patch digest for {filename}")
            materials[key] = patch
    return materials


def resolve(source: str) -> tuple[str, str]:
    if source.startswith("pypi:"):
        package, version = source[5:].split("/")
        with urlopen(f"https://pypi.org/pypi/{package}/{version}/json", timeout=30) as response:
            release = json.load(response)
        item, = (f for f in release["urls"] if f["packagetype"] == "sdist")
        return source_url(item["url"]), item["digests"]["sha256"]
    if source.startswith("freebsd:libsndfile/"):
        version = source.split("/")[1]
        match = re.search(rf"SHA256 \(libsndfile-libsndfile-{re.escape(version)}-([0-9a-f]+)_GH0.tar.gz\) = "
                          r"([0-9a-f]{64})", port_file("audio/libsndfile/distinfo").decode())
        if not match:
            raise ValueError(f"Cannot identify FreeBSD libsndfile snapshot {version}")
        return github("libsndfile/libsndfile", match[1]), match[2]
    if source.startswith("freebsd:x264/"):
        match = re.search(r"SHA256 \(meson-ports-x264-([a-f0-9]{40})_GL0\.tar\.gz\) = ([a-f0-9]{64})",
                          port_file("multimedia/x264/distinfo").decode())
        if not match:
            raise ValueError("Missing x264 port source digest")
        revision = match[1]
        return (f"https://gitlab.freedesktop.org/gstreamer/meson-ports/x264/-/archive/{revision}/"
                f"x264-{revision}.tar.gz", match[2])
    return source, ""


def save_archive(stream, path: Path) -> str:
    digest = sha256()
    with path.open("wb") as output:
        while data := stream.read(1024 * 1024):
            if output.tell() + len(data) > MAX_SIZE:
                raise ValueError("Source archive too large")
            digest.update(data)
            output.write(data)
    with path.open("rb") as stored:
        if not stored.read(6).startswith((b"\x1f\x8b", b"\xfd7zXZ", b"BZh", b"PK\x03\x04")):
            raise ValueError("Invalid source archive")
    return digest.hexdigest()


def download(source: str, work: Path) -> tuple[Path, str, str]:
    if version := libbluray_version(source):
        archive, url = libbluray_source(version, work)
        if archive.stat().st_size > MAX_SIZE:
            raise ValueError("Source archive too large")
        with archive.open("rb") as stream:
            return archive, url, file_digest(stream, "sha256").hexdigest()
    path = work / sha256(source.encode()).hexdigest()
    gnu = source.startswith(GNU_ROOT)
    if gnu:
        relative = source.removeprefix(GNU_ROOT)
        candidates = (source, *(mirror + relative for mirror in GNU_MIRRORS))
    else:
        candidates = (source,) * 3
    for attempt, candidate in enumerate(candidates, 1):
        try:
            url, expected = resolve(candidate)
            with urlopen(url, timeout=30 if gnu else 120) as response:
                digest = save_archive(response, path)
                length = getattr(response, "headers", {}).get("Content-Length") if gnu else None
                if length is not None and path.stat().st_size != int(length):
                    raise ValueError("Incomplete source archive")
            if expected and expected != digest:
                raise ValueError(f"Incorrect source digest: {url}")
            print(f"Fetched {url}", flush=True)
            # The next build matches direct downloads against the canonical URL in the manifest.
            return path, source if gnu else url, digest
        except (OSError, HTTPException, ValueError) as error:
            if attempt == len(candidates):
                raise RuntimeError(f"Cannot collect {source}: {error}") from error
            if gnu:
                print(f"Cannot fetch {candidate}: {error}. Trying {candidates[attempt]}", flush=True)
            else:
                time.sleep(3 * attempt)


def _freebsd_versions(packages: dict) -> dict:
    return next((item["versions"] for item in packages.values() if item.get("platform") == "freebsd"), {})


def _read_publication(path: Path, work: Path):
    """The manifest comes last, so read members in order to avoid repeated XZ decompression."""
    payloads = {}
    ports = {}
    manifest = {}
    metadata_size = 0
    with tarfile.open(path, "r:xz") as archive:
        for index, member in enumerate(archive):
            if not member.isfile():
                continue
            if member.name.startswith("upstream/"):
                # Archive names are lookup keys only. Never extract an archive-supplied path.
                target = work / f"previous-{index}"
                if member.name in payloads:
                    raise ValueError("Duplicate source archive member")
                with archive.extractfile(member) as stream:
                    try:
                        payloads[member.name] = target, save_archive(stream, target)
                    except ValueError:
                        print(f"Ignoring invalid source member {member.name}", flush=True)
            elif member.name == "manifest.json" or member.name.startswith("ports/"):
                metadata_size += member.size
                if metadata_size > 8 * 1024 * 1024:
                    raise ValueError("Oversized source metadata")
                with archive.extractfile(member) as stream:
                    if member.name == "manifest.json":
                        manifest = json.load(stream)
                    else:
                        ports[member.name.removeprefix("ports/")] = stream.read()
    return manifest, payloads, ports


def previous_sources(previous: dict, records: dict, wanted: list[str], work: Path):
    """Reuse only the sources required by the new binary package records."""
    expected = previous.get("sha256", "")
    if not re.fullmatch("[0-9a-f]{64}", expected):
        return {}, {}
    try:
        path, _, digest = download(f"{SITE}/{ARCHIVE}?sha256={expected}", work)
        if digest != expected:
            raise ValueError("Published source archive checksum mismatch")
        manifest, payloads, ports = _read_publication(path, work)
        if manifest["commit"] != previous["commit"]:
            raise ValueError("Published source commit mismatch")
        old_versions = _freebsd_versions(manifest["packages"])
        versions = _freebsd_versions(records)
        # Port revisions can change the recipe without changing the upstream release.
        for key in list(ports):
            _, component, filename = key.split("/")
            if not filename.endswith(".patch") and (
                    component not in versions or versions[component] != old_versions.get(component)):
                del ports[key]
        reused = {}
        for source in wanted:
            entry = manifest["sources"].get(source)
            if not isinstance(entry, dict):
                continue
            blob = payloads.get(entry.get("file"))
            url = entry.get("url")
            if not blob or blob[1] != entry.get("sha256") or not isinstance(url, str) or not url.startswith("https://"):
                continue
            if source.startswith("https://") and source != url:
                version = libbluray_version(source)
                if not version or url not in libbluray_urls(version)[1:]:
                    continue
            if source.startswith("freebsd:"):
                name = source.split("/")[0].removeprefix("freebsd:")
                if versions.get(name) != old_versions.get(name) and resolve(source) != (url, blob[1]):
                    continue
            reused[source] = blob[0], url, blob[1]
        return reused, ports
    except (OSError, EOFError, HTTPException, RuntimeError, ValueError, KeyError, TypeError, AttributeError,
            tarfile.TarError, lzma.LZMAError) as error:
        print(f"Cannot reuse the previous source distribution: {error}. Fetching upstream sources.", flush=True)
        return {}, {}


def assemble(records: dict, commit: str, output: Path, previous: dict | None = None) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    requests = {package: sources(record) for package, record in records.items()}
    unique = sorted({url for group in requests.values() for url in group.values()})
    with TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        downloads, ports = previous_sources(previous or {}, records, unique, work)
        missing = [source for source in unique if source not in downloads]
        print(f"Reusing {len(downloads)} upstream archives, fetching {len(missing)}.", flush=True)
        with ThreadPoolExecutor(6) as pool:
            downloads.update(zip(missing, pool.map(lambda url: download(url, work), missing)))
        project = work / "BluraySubtitle.tar.gz"
        # Include the actual tracked patches, setup/build scripts, application and CI definitions.
        subprocess.run(["git", "archive", "--format=tar.gz", "-o", project, commit], cwd=ROOT, check=True)
        built = work / ARCHIVE
        files = {}
        with tarfile.open(built, "w:xz", preset=0) as archive:
            archive.add(project, arcname="BluraySubtitle.tar.gz")
            members = {}
            for source in unique:
                path, url, digest = downloads[source]
                filename = urlparse(url).path.split("/")[-1]
                if not filename.endswith((".tar.gz", ".tar.xz", ".tar.bz2", ".zip")):
                    filename = urlparse(url).path.split("/")[2] + "-" + filename + ".tar.gz"
                filename = re.sub(r"[^a-zA-Z0-9_.+-]", "_", filename)
                if digest not in members:
                    members[digest] = f"upstream/{digest[:16]}-{filename}"
                    archive.add(path, arcname=members[digest])
                files[source] = {"file": members[digest], "sha256": digest, "url": url}
            for record in records.values():
                if record.get("platform") == "freebsd":
                    for filename, content in freebsd_materials(record, ports).items():
                        info = tarfile.TarInfo("ports/" + filename)
                        info.size = len(content)
                        archive.addfile(info, io.BytesIO(content))
            manifest = {"commit": commit, "packages": records, "components": requests, "sources": files}
            data = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if built.stat().st_size > MAX_SIZE:
            raise ValueError("The combined source archive exceeds the GitHub asset limit")
        built.replace(output)


def main():
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if os.environ.get("GITHUB_SHA", commit) != commit:
        raise ValueError("The source checkout differs from this workflow commit")
    records = matching_records(commit)
    if not records:
        return
    # Several completion events can see a complete set. A rebuilt binary changes the manifest.
    inputs = sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()
    try:
        previous = published_record(ARCHIVE)
    except (OSError, HTTPException, UnicodeError) as error:
        print(f"Cannot read the previous source record: {error}", flush=True)
        previous = {}
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_run":
        if previous.get("commit") == commit and previous.get("inputs") == inputs:
            print(f"Sources already published for {commit} and these packages.")
            return
    assemble(records, commit, ROOT / "dist" / ARCHIVE, previous)
    record = subprocess.check_output(["git", "show", "--no-patch", "--format=commit=%H%ncommit_time=%cI", "HEAD"],
                                     cwd=ROOT)
    (ROOT / "dist" / "source-commit.txt").write_bytes(record + f"inputs={inputs}\n".encode())
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            print("built=true", file=stream)


if __name__ == "__main__":
    main()
