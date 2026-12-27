"""Recover completed Windows and Linux component archives from failed Actions builds."""

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import BadZipFile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.actions_cache import write_snapshot_key


def component_paths(temp: Path) -> dict[str, tuple[Path, str]]:
    if os.environ["RUNNER_OS"] == "Linux":
        cache = Path(os.environ["BLURAY_SETUP_CACHE_DIR"])
        return {"linux": (cache / "builds/components", "*.tar.xz"), "pip": (cache / "pip", "cutlet.zip")}
    tools = temp / "bluraysubtitle-builds/artifacts"
    if os.environ["RUNNER_ARCH"] == "ARM64":
        tools /= "arm64"
    paths = {"windows": (tools, "*.zip")}
    if os.environ.get("WINDOWS_COMPATIBILITY"):
        paths["compat"] = (temp / "bluraysubtitle-compat/cache", "*.zip")
    return paths


def verify_linux_component(path: Path) -> None:
    from tools.linux_setup_cache import read_manifest

    # Verify the payload without installing anything. Setup still checks the
    # current recipe, dependencies and allowed installation paths on replay.
    with lzma.open(path) as source, tarfile.open(fileobj=source, mode="r|") as archive:
        record = read_manifest(archive)
        files = record["files"]
        if not record["recipe"] or not isinstance(record["plugins"], dict) or not isinstance(files, dict) or not files:
            raise ValueError("Invalid component manifest")
        while (member := archive.next()) is not None:
            name = "/" + member.name
            if (name not in files or Path(member.name).is_absolute() or ".." in Path(name).parts
                    or not (member.isfile() or member.issym())):
                raise ValueError(f"Unexpected member {member.name}")
            _, checksum, mode = files.pop(name)
            if member.issym():
                actual = "link:" + member.linkname
            else:
                with archive.extractfile(member) as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != checksum or member.mode & 0o777 != mode:
                raise ValueError(f"Invalid cached file {member.name}")
        if files:
            raise ValueError("Incomplete component archive")
        # tar can finish before XZ has checked its footer.
        while source.read(1024 * 1024):
            pass


def verified(path: Path) -> bool:
    try:
        if path.suffix == ".zip":
            from tools.windows_actions_cache import verified_manifest

            verified_manifest(path)
        else:
            verify_linux_component(path)
        return True
    except (BadZipFile, tarfile.TarError, lzma.LZMAError, zlib.error, EOFError, KeyError, OSError,
            RuntimeError, TypeError, ValueError) as error:
        print(f"Skipping invalid component {path.name}: {error}", flush=True)
        return False


def archives(paths: dict[str, tuple[Path, str]]):
    for group, (directory, pattern) in paths.items():
        for path in directory.glob(pattern):
            if path.is_file() and not path.is_symlink():
                yield f"{group}/{path.name}", path


def identity(path: Path) -> list[int]:
    # Both component writers atomically replace their archive after the installer succeeds.
    stat = path.stat()
    return [stat.st_ino, stat.st_size, stat.st_mtime_ns]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "snapshot"))
    args = parser.parse_args()
    temp = Path(os.environ["RUNNER_TEMP"])
    partial = temp / "bluraysubtitle-partial"
    baseline = temp / "bluraysubtitle-component-baseline.json"
    paths = component_paths(temp)
    if args.operation == "prepare":
        original = {name: identity(path) for name, path in archives(paths)}
        if partial.is_dir() and not partial.is_symlink():
            with TemporaryDirectory(dir=temp) as work:
                incoming = Path(work) / "incoming"
                partial.rename(incoming)
                for group, (destination, pattern) in paths.items():
                    if (incoming / group).is_symlink():
                        continue
                    for archive in (incoming / group).glob(pattern):
                        if not archive.is_file() or archive.is_symlink() or not verified(archive):
                            continue
                        destination.mkdir(parents=True, exist_ok=True)
                        archive.replace(destination / archive.name)
                        print(f"Recovered {archive.name} from a previous build", flush=True)
        baseline.write_text(json.dumps(original), encoding="utf-8")
        return

    original = json.loads(baseline.read_bytes())
    checksums = {}
    for name, archive in archives(paths):
        if original.get(name) == identity(archive) or not verified(archive):
            continue
        target = partial / name
        target.parent.mkdir(parents=True, exist_ok=True)
        archive.replace(target)
        with target.open("rb") as stream:
            checksums[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    print(f"Verified {len(checksums)} partial build components: {', '.join(sorted(checksums))}", flush=True)
    write_snapshot_key(checksums)


if __name__ == "__main__":
    main()
