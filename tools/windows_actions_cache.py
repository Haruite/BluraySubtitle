"""Prepare and fingerprint Windows build snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.actions_cache import (
    ARCHITECTURES, fingerprint, remove_cache_paths, report_cache_sizes, retain_cache_paths, write_snapshot_key,
)
from tools.build_bdj import current_jars
from tools.libbluray_source import cached_source
from tools.package_sources import notice_cache
from tools.windows_build_cache import files_under, publish, read_manifest, restore
from tools.windows_native_tools import WIN7_QT_SDK_VERSION, WIN7_QT_VERSION, WIN7_SHARED_PLUGINS
from tools.windows_native_tools import fingerprint as build_fingerprint


def split_x64_artifacts(tools: Path) -> None:
    standard = tools / "standard"
    for archive in tools.glob("*.zip"):
        name = archive.stem
        if name.startswith("vs-dll-"):
            # Dependency ZIPs have hashed names. The Vulkan loader belongs with the standard-only vs-placebo plugin.
            try:
                with ZipFile(archive) as bundle:
                    standard_only = any(member.casefold() == "vulkan-1.dll" for member in bundle.namelist())
            except (BadZipFile, OSError):
                continue  # Leave unreadable archives to the existing cache verification.
        else:
            standard_only = (
                name in {"cutlet", "mkvtoolnix", "mkvtoolnix-qtcore", "vsedit", "dovi-tool", "hdr10plus-tool", "tsmuxer", "opencv",
                         "mpv", "uosc", "mpv-shaders", "ffmpeg", "bdj", "libbluray-source"}
                or name.startswith(("vs-classic-", "vapoursynth"))
                or (name.startswith("vs-r79-") and name.removeprefix("vs-r79-") not in WIN7_SHARED_PLUGINS)
            )
        if standard_only:
            standard.mkdir(exist_ok=True)
            archive.replace(standard / archive.name)


def verified_manifest(archive: Path) -> dict:
    with ZipFile(archive) as bundle:
        manifest = read_manifest(bundle)
        for name, checksum in manifest["files"].items():
            with bundle.open(name) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
                    raise ValueError(f"Invalid cached file {archive.name}/{name}")
    return manifest


def tool_fingerprint(directory: Path) -> str:
    entries = []
    for archive in sorted(directory.glob("*.zip")):
        manifest = verified_manifest(archive)
        entries.append((archive.name, manifest["fingerprint"], manifest["files"]))
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode("utf-8")).hexdigest() if entries else ""


def prune_plugin_dependencies(directories: tuple[Path, ...]) -> None:
    required = set()
    for directory in directories:
        for pattern in ("vs-r79-*.zip", "vs-classic-*.zip"):
            for archive in directory.glob(pattern):
                with ZipFile(archive) as bundle:
                    if "component.json" in bundle.namelist():
                        dependencies = json.loads(bundle.read("component.json"))["dependencies"]
                        required.update(f"vs-dll-{build_fingerprint(name.casefold(), digest)}.zip"
                                        for name, digest in dependencies.items())
    remove_cache_paths(archive for directory in directories for archive in directory.glob("vs-dll-*.zip")
                       if archive.name not in required)


def compact_compatibility_cache(work: Path) -> None:
    from tools.build_windows_compat_package import QT_ASSET

    downloads = work / "downloads"
    sdk = downloads / f"qt-sdk-msvc-{WIN7_QT_SDK_VERSION}"
    python_version = ".".join(map(str, sys.version_info[:3]))
    # Keep downloads that are unpacked on every run. The other SDK modules and
    # source downloads are needed only to rebuild one of the component ZIPs.
    retain_cache_paths(downloads, (
        downloads / f"python.{python_version}.nupkg",
        downloads / f"qt-{WIN7_QT_VERSION}" / QT_ASSET,
        downloads / "vapoursynth-79.zip",
        downloads / "pip",
        sdk / "Updates.xml",
        *(path for path in sdk.glob(f"{WIN7_QT_SDK_VERSION}-*qttranslations-*.7z*")
          if path.name.endswith((".7z", ".7z.sha1"))),
    ))
    remove_cache_paths((work / "rust-cargo/registry",))


def compatibility_fingerprint(work: Path) -> str:
    artifacts = tool_fingerprint(work / "cache")
    downloads = fingerprint((("downloads", work / "downloads", "**/*"),))
    return hashlib.sha256(f"{artifacts}/{downloads}".encode("ascii")).hexdigest() if artifacts or downloads else ""


def snapshot_checksums(pip: Path, tools: Path, architecture: str, *, compatibility: Path | None = None) -> dict[str, str]:
    families = [("shared" if architecture == "X64" else "tools", lambda: tool_fingerprint(tools))]
    if compatibility is None:
        families.append(("pip", lambda: fingerprint((("pip", pip, "**/*"),))))
        if architecture == "X64":
            families.append(("standard", lambda: tool_fingerprint(tools / "standard")))
    else:
        families.append(("compat", lambda: compatibility_fingerprint(compatibility)))
    return {family: checksum for family, compute in families if (checksum := compute())}


def bdj_cache(operation: str, tools: Path, architecture: str) -> None:
    """Keep the source reusable when the Java build recipe changes."""
    runtime = ROOT / "build/windows-runtime"
    downloads = runtime / "downloads"
    # At snapshot time the x64 standard artifacts have already been separated from Win7.
    if operation == "snapshot" and architecture == "X64":
        tools = tools / "standard"
    binaries = tools / "bdj.zip"
    sources = tools / "libbluray-source.zip"
    recipe = hashlib.sha256((ROOT / "tools/build_bdj.py").read_bytes()).hexdigest()
    key = f"bdj-jdk17-{recipe}"
    if operation == "prepare":
        restore(binaries, key, runtime / "share/java")
        restore(sources, "libbluray-source-v1", downloads)
        return

    bundle = ROOT / "dist" / f"BluraySubtitle_windows_{architecture.lower()}" / "_internal"
    version = json.loads((bundle / "legal/source-index.json").read_bytes())["versions"]["libbluray"]
    jars = current_jars(version, bundle / "share/java")
    if not jars:
        raise ValueError(f"Missing verified libbluray {version} JARs in {bundle}")
    publish(binaries, key, {jar.name: jar for jar in jars})
    if cached := cached_source(version, downloads):
        archive, _ = cached
        receipt = archive.with_suffix(".sha256")
        publish(sources, "libbluray-source-v1", {archive.name: archive, receipt.name: receipt})
    else:
        # A JAR hit can hide a broken source ZIP until snapshot verification.
        sources.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "snapshot"))
    parser.add_argument("architecture", choices=ARCHITECTURES)
    parser.add_argument("--compatibility", action="store_true")
    args = parser.parse_args()
    temp = Path(os.environ["RUNNER_TEMP"])
    artifacts = temp / "bluraysubtitle-builds/artifacts"
    tools = artifacts / "arm64" if args.architecture == "ARM64" else artifacts
    (tools / "vapoursynth-components.zip").unlink(missing_ok=True)
    compatibility_work = temp / "bluraysubtitle-compat"
    compatibility = compatibility_work if args.compatibility else None
    if args.architecture == "X64":
        split_x64_artifacts(tools)
    if args.operation == "prepare" and args.architecture == "X64" and not args.compatibility:
        # Build helpers read their per-component archives from the same directory on every platform.
        for archive in (tools / "standard").glob("*.zip"):
            archive.replace(tools / archive.name)
    if not args.compatibility:
        bdj_cache(args.operation, tools, args.architecture)
    # Keep notice downloads in the existing artifact cache across standard and compatibility builds.
    notices = notice_cache()
    archive = tools / "license-notices.zip"
    if args.operation == "prepare" and not notices.exists():
        restore(archive, "license-notices-v1", notices)
    if args.operation == "snapshot":
        if files := files_under(notices):
            publish(archive, "license-notices-v1", files)
        pip = temp / "bluraysubtitle-pip"
        if compatibility is None:
            remove_cache_paths((compatibility_work,))
            if args.architecture == "ARM64":
                remove_cache_paths((artifacts / "standard",))
            directories = (tools, tools / "standard") if args.architecture == "X64" else (tools,)
            prune_plugin_dependencies(directories)
            report = (tools, pip)
        else:
            compact_compatibility_cache(compatibility)
            remove_cache_paths((tools / "standard", pip))
            prune_plugin_dependencies((tools,))
            prune_plugin_dependencies((compatibility / "cache",))
            pip = compatibility / "downloads/pip"
            report = (tools, compatibility / "cache", compatibility / "downloads")
        remove_cache_paths((pip / "http", pip / "selfcheck"))
        report_cache_sizes(temp, tuple(path.relative_to(temp).as_posix() for path in report))
        checksums = snapshot_checksums(pip, tools, args.architecture, compatibility=compatibility)
        if checksums:
            # A cache saved before pruning can contain files outside these fingerprints.
            write_snapshot_key({**checksums, "retention": "2"})


if __name__ == "__main__":
    try:
        main()
    except (BadZipFile, KeyError, OSError, TypeError, ValueError) as error:
        sys.exit(str(error))
