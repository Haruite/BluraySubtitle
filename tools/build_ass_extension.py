"""Build the ASS extension with the interpreter that will load it."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = tuple(ROOT / "src/domain/subtitles" / name for name in ("ass_native.c", "ass2sup_native.c"))
MODULE = "_bluraysubtitle_ass"
VERIFY_ASS_EXTENSION = r"""
from _bluraysubtitle_ass import encode_pgs_rle, index_pgs_alpha, parse_events, render_events, scan_duration
from datetime import timedelta

header = b"[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
row = "Dialogue: 0,0:00:00.01,0:00:01.23,Default,,0,0,0,,Text, with commas\n"
assert scan_duration(header + row.encode()) == 1.23
columns = ("Format", "Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR", "MarginV", "Effect", "Text")

class Event:
    pass

events = []
pending, _, _ = parse_events(iter([row]), columns, 2, 3, events, Event, 8)
assert pending is None and events[0].End == timedelta(seconds=1.23)
assert render_events(events, columns, (False, False, True, True) + (False,) * 7, set(), 0, 1) == row
indexes, opacity = index_pgs_alpha(bytes([0, 1]), bytes([255, 255, 255, 0, 0, 0, 0, 255]))
assert opacity[2] == 255 and encode_pgs_rle(indexes, 2, 1) == bytes([0, 1, 2, 0, 0])
"""


def verify_extension(module: Path, *, probe: bool = False) -> bool:
    # Probe the exact file in a separate interpreter so a broken module can be replaced on Windows.
    script = (
        "import os, sys\n"
        "sys.path.insert(0, os.path.dirname(sys.argv[1]))\n"
        "import _bluraysubtitle_ass as native\n"
        "assert os.path.samefile(native.__file__, sys.argv[1])\n"
    )
    result = subprocess.run([sys.executable, "-I", "-B", "-c", script + VERIFY_ASS_EXTENSION, str(module)],
                            check=not probe, capture_output=probe)
    return result.returncode == 0


def desktop_extension(destination: Path, *, check: bool) -> Path | None:
    module = destination.resolve() / (MODULE + sysconfig.get_config_var("EXT_SUFFIX"))
    record = module.parent / "build" / (module.name + ".sha256")

    def signature() -> bytes:
        digest = sha256()
        for path in (*SOURCES, Path(__file__), module):
            digest.update(sha256(path.read_bytes()).digest())
        return digest.hexdigest().encode("ascii")

    ready = False
    if module.is_file():
        recorded = record.is_file()
        if recorded:
            matches = record.read_bytes() == signature()
        else:
            # Adopt working installations made before setup recorded source and binary digests.
            modified = module.stat().st_mtime_ns
            matches = all(src.stat().st_mtime_ns <= modified for src in SOURCES)
        ready = matches and verify_extension(module, probe=True)
        if ready and recorded:
            return module
    if not ready:
        if check:
            return None
        module = build_ass_extension(destination)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_bytes(signature())
    return module


def build_ass_extension(destination: Path) -> Path:
    from setuptools import Distribution, Extension

    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ass-extension-", dir=destination) as directory:
        work = Path(directory)
        # Relative source and object paths avoid duplicating the checkout path under MSVC's build directory.
        for source in SOURCES:
            shutil.copyfile(source, work / source.name)
        previous_directory = Path.cwd()
        try:
            os.chdir(work)
            distribution = Distribution({
                "name": "BluraySubtitle",
                "ext_modules": [Extension(MODULE, [source.name for source in SOURCES])],
            })
            command = distribution.get_command_obj("build_ext")
            command.build_lib = "."
            command.build_temp = "obj"
            command.ensure_finalized()
            command.run()
            module = work / command.get_ext_fullpath(MODULE)
        finally:
            os.chdir(previous_directory)
        verify_extension(module)
        target = destination / module.name
        if os.name == "nt":
            # Moving the build output directly would retain the temporary directory's private ACL.
            with tempfile.NamedTemporaryFile(dir=destination, prefix=".ass-extension-", delete=False) as staging:
                staged_module = Path(staging.name)
            try:
                shutil.copyfile(module, staged_module)
                os.replace(staged_module, target)
            finally:
                staged_module.unlink(missing_ok=True)
        else:
            os.replace(module, target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT)
    parser.add_argument("--check", action="store_true", help="Check the desktop extension without compiling.")
    parser.add_argument("--incremental", action="store_true", help="Reuse a verified desktop extension.")
    args = parser.parse_args()
    if args.check:
        print("ready" if desktop_extension(args.output, check=True) else "build")
    elif args.incremental:
        print(desktop_extension(args.output, check=False))
    else:
        print(build_ass_extension(args.output))
