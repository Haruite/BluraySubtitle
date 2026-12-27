"""Build the official OpenCC sdist on platforms its custom wheel builder misidentifies."""

import argparse
from pathlib import Path
import subprocess
import sys
import sysconfig
import tarfile
from tempfile import TemporaryDirectory


def adapt_build(source: Path, platform: str) -> None:
    script = source / "setup.py"
    text = script.read_text(encoding="utf-8")
    if platform == "win-arm64":
        # OpenCC 1.4.2 selects x64 for every 64-bit Windows Python.
        text = text.replace("cmake_args += ['-A', 'x64']", "cmake_args += ['-A', 'ARM64']")
    # Upstream forces win32 for non-AMD64 Windows and manylinux for all remaining
    # POSIX platforms. Let setuptools derive the native tag for this interpreter.
    text = text.replace("'bdist_wheel': BDistWheelCommand,", "")
    script.write_text(text, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("--target", type=Path)
    parser.add_argument("--proxy")
    args = parser.parse_args()
    pip = [sys.executable, "-m", "pip", "--disable-pip-version-check"]
    if args.proxy:
        pip.extend(["--proxy", args.proxy])
    with TemporaryDirectory() as work:
        subprocess.run([*pip, "download", "--no-deps", "--no-binary=opencc", "--dest", work,
                        "opencc==" + args.version], check=True)
        archive, = Path(work).glob("*.tar.gz")
        with tarfile.open(archive) as package:
            package.extractall(work, filter="data")
        source, = Path(work).glob("*/setup.py")
        adapt_build(source.parent, sysconfig.get_platform())
        destination = ["--target", str(args.target)] if args.target else ["--force-reinstall"]
        subprocess.run([*pip, "install", "--no-deps", "--no-compile", *destination, str(source.parent)], check=True)


if __name__ == "__main__":
    main()
