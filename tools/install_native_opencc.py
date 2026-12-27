"""Install OpenCC with parallel source builds and native wheel tags."""

import argparse
from hashlib import sha256
import os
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
    parser.add_argument("version", nargs="?")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--proxy")
    parser.add_argument("--wheel-cache", type=Path)
    args = parser.parse_args()
    jobs = os.environ.get("CMAKE_BUILD_PARALLEL_LEVEL") or str(args.jobs)
    if not jobs.isdecimal() or int(jobs) < 1:
        parser.error("Expected a positive parallel build job count")
    os.environ["CMAKE_BUILD_PARALLEL_LEVEL"] = jobs
    if sys.platform == "win32":
        # MSBuild schedules projects. /MP also compiles source files within a project.
        os.environ.setdefault("CL", "/MP" + jobs)
    print(f"OpenCC CMAKE_BUILD_PARALLEL_LEVEL={jobs}", flush=True)
    pip = [sys.executable]
    if sys.flags.isolated:
        pip.append("-I")
    pip.extend(["-m", "pip", "--disable-pip-version-check"])
    if args.proxy:
        pip.extend(["--proxy", args.proxy])
    install = [*pip, "install", "--verbose", "--no-deps", "--no-compile"]
    if args.target:
        install.extend(["--target", str(args.target)])
    platform = sysconfig.get_platform()
    if platform != "win-arm64" and not sys.platform.startswith("freebsd"):
        requirement = "opencc==" + args.version if args.version else "opencc"
        subprocess.run([*install, "--upgrade", requirement], check=True)
        return

    if not args.version:
        parser.error("A source version is required to adapt the OpenCC build")
    if not args.target:
        install.append("--force-reinstall")
    with TemporaryDirectory() as work:
        # pip does not retain wheels built from an unpacked, patched source directory.
        wheels = Path(work) / "wheels"
        if args.wheel_cache:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from tools.windows_build_cache import publish, restore

            recipe = sha256(Path(__file__).read_bytes()).hexdigest()
            abi = sysconfig.get_config_var("SOABI") or sys.implementation.cache_tag
            key = f"opencc-{args.version}-{platform}-{abi}-{recipe}"
            if restore(args.wheel_cache, key, wheels):
                wheel, = wheels.glob("*.whl")
                subprocess.run([*install, str(wheel)], check=True)
                return
        subprocess.run([*pip, "download", "--no-deps", "--no-binary=opencc", "--dest", work,
                        "opencc==" + args.version], check=True)
        archive, = Path(work).glob("*.tar.gz")
        with tarfile.open(archive) as package:
            package.extractall(work, filter="data")
        source, = Path(work).glob("*/setup.py")
        adapt_build(source.parent, platform)
        if not args.wheel_cache:
            subprocess.run([*install, str(source.parent)], check=True)
            return
        subprocess.run([*pip, "wheel", "--verbose", "--no-deps", "--wheel-dir", wheels, source.parent], check=True)
        wheel, = wheels.glob("*.whl")
        subprocess.run([*install, str(wheel)], check=True)
        subprocess.run([sys.executable, "-I", "-B", "-c", "from opencc import OpenCC; OpenCC('s2twp'); OpenCC('s2hkp')"],
                       check=True)
        publish(args.wheel_cache, key, {wheel.name: wheel})


if __name__ == "__main__":
    main()
