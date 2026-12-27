"""Install Cutlet without a dictionary, including on ABIs without a Fugashi wheel."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import sysconfig
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import build_opener, ProxyHandler


PROJECTS = ("cutlet", "jaconv", "mojimoji", "fugashi")
# Include the specific MeCab source with MSVC support in the wheel recipe.
MECAB_REVISION = "337b0529850c4276e6d404aca70e8d35f3f3ba1d"
MECAB_SHA256 = "af339b19ed2d755d6acf419d87588374b5a8598def0c9a6d1dc26406f5aab4d7"


def build_fugashi(pip, opener, work, requirement, wheels):
    # Fugashi's upstream source build expects an installed MeCab SDK (C:\mecab on Windows).
    # Link MeCab into the extension so that packaged editions need no system dictionary or DLL.
    project = requirement.replace("==", "/")
    with opener.open(f"https://pypi.org/pypi/{project}/json", timeout=30) as response:
        release = json.load(response)
    archive, = (item for item in release["urls"] if item["packagetype"] == "sdist")
    for name, url, checksum in (
        ("fugashi", archive["url"], archive["digests"]["sha256"]),
        ("mecab", f"https://codeload.github.com/chezou/mecab/tar.gz/{MECAB_REVISION}", MECAB_SHA256),
    ):
        with opener.open(url, timeout=90) as response:
            data = response.read()
        if sha256(data).hexdigest() != checksum:
            raise ValueError(url)
        path = work / f"{name}.tar.gz"
        path.write_bytes(data)
        with tarfile.open(path) as package:
            package.extractall(work, filter="data", members=(m for m in package if name == "fugashi"
                               or m.name.startswith(f"mecab-{MECAB_REVISION}/mecab/")))
    source, = work.glob("fugashi-*/setup.py")
    project = source.parent / "pyproject.toml"
    # The Cython version pinned by Fugashi predates newer CPython headers.
    project.write_text(project.read_text(encoding="utf-8").replace("Cython~=3.1.5", "Cython"), encoding="utf-8")
    mecab = source.parent / "mecab"
    (work / f"mecab-{MECAB_REVISION}/mecab").rename(mecab)
    # The bundled 2011 config.guess/config.sub do not recognize AArch64. Use the POSIX
    # features shared by our Linux, macOS and FreeBSD targets for the UTF-8 reader.
    defs = [("DIC_VERSION", "102"), ("MECAB_DEFAULT_RC", '"mecabrc"'), ("VERSION", '"0.996"'),
            ("PACKAGE", '"mecab"'), ("HAVE_GETENV", "1"), ("MECAB_USE_UTF8_ONLY", "1")]
    if sys.platform == "win32":
        defs += [(name, "1") for name in ("_CRT_SECURE_NO_DEPRECATE", "MECAB_USE_THREAD", "DLL_EXPORT",
                                          "HAVE_WINDOWS_H", "UNICODE", "_UNICODE")]
    else:
        defs += [("HAVE_" + name, "1") for name in (
            "DIRENT_H", "FCNTL_H", "STDINT_H", "STRING_H", "SYS_MMAN_H", "SYS_STAT_H", "SYS_TYPES_H",
            "UNISTD_H", "MMAP", "PTHREAD_H", "TLS_KEYWORD", "GCC_ATOMIC_OPS", "UNSIGNED_LONG_LONG_INT")]
    # Keep the Cython wrapper in C. Only the MeCab sources need C++17 compatibility.
    for name in ("char_property.h", "darts.h", "viterbi.cpp"):
        path = mecab / "src" / name
        path.write_bytes(path.read_bytes().replace(b"register ", b""))
    dictionary = mecab / "src/dictionary.cpp"
    dictionary.write_bytes(dictionary.read_bytes().replace(b": public std::binary_function<bool, T1, T2>", b""))
    sources = ["fugashi/fugashi.pyx"] + sorted(
        "mecab/src/" + path.name for path in (mecab / "src").glob("*.cpp") if not path.name.startswith("mecab"))
    source.write_text(
        "from setuptools import Extension, setup\n"
        f"setup(ext_modules=[Extension('fugashi.fugashi', {sources!r}, define_macros={defs!r}, "
        f"libraries={['advapi32'] if sys.platform == 'win32' else []!r}, "
        "include_dirs=['mecab/src'])])\n", encoding="utf-8")
    subprocess.run([*pip, "wheel", "--no-deps", "--wheel-dir", wheels, source.parent], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--proxy")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--wheel-cache", type=Path)
    mode.add_argument("--only", nargs="+", choices=PROJECTS, help="Stage one independently cached component")
    for name in PROJECTS:
        parser.add_argument("--" + name)
    args = parser.parse_args()
    python = [sys.executable, *(["-I"] if sys.flags.isolated else [])]
    pip = [*python, "-m", "pip", "--disable-pip-version-check"]
    if args.proxy:
        pip.extend(["--proxy", args.proxy])
    install = [*pip, "install", "--no-compile", "--upgrade", "--no-deps"]
    if args.target:
        install.extend(["--target", args.target])
    packages = {name: f"{name}=={version}" if (version := getattr(args, name)) else name
                for name in args.only or PROJECTS}
    opener = build_opener(ProxyHandler({"https": args.proxy})) if args.proxy else build_opener()
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        wheels = work / "wheels"
        if args.wheel_cache:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from tools.windows_build_cache import publish, restore

            for name, requirement in packages.items():
                if requirement == name:
                    with opener.open(f"https://pypi.org/pypi/{name}/json", timeout=30) as response:
                        packages[name] = f"{name}=={json.load(response)['info']['version']}"
            abi = sysconfig.get_config_var("SOABI") or sys.implementation.cache_tag
            # Reuse unchanged wheels when only one package changes. The manifest
            # covers each wheel's filename and digest, including its version.
            key = sha256(Path(__file__).read_bytes() + repr((sysconfig.get_platform(), abi)).encode()).hexdigest()
            if restore(args.wheel_cache, key, wheels):
                for path in wheels.glob("*.whl"):
                    name, version, _ = path.name.split("-", 2)
                    if packages.get(name) == f"{name}=={version}":
                        del packages[name]
                    else:
                        path.unlink()
                print("Reusing cached wheels:", ", ".join(name for name in PROJECTS if name not in packages), flush=True)
        wheels.mkdir(exist_ok=True)
        changed = bool(packages)
        if requirement := packages.pop("fugashi", None):
            # Bundled macOS libraries must not refer to a build machine's Homebrew prefix.
            if sys.platform not in ("win32", "linux") or subprocess.run(
                    [*pip, "download", "--no-deps", "--only-binary=:all:", "--dest", wheels, requirement],
                    stderr=subprocess.PIPE).returncode:
                build_fugashi(pip, opener, work, requirement, wheels)
        if packages:
            # Respect the bundle deployment target even when pip runs on a newer Mac.
            options = ["--no-binary=mojimoji", "--no-cache-dir"] if sys.platform == "darwin" else []
            subprocess.run([*pip, "wheel", "--no-deps", "--wheel-dir", wheels, *options, *packages.values()], check=True)
        files = list(wheels.glob("*.whl"))
        subprocess.run([*install, *files], check=True)
        if not args.target and not args.only:
            # Repair a same-version installation with missing native files from these
            # wheels. A generic pip reinstall would require a system MeCab SDK.
            check = [*python, "-B", "-c", "from cutlet.cutlet import load_exceptions; load_exceptions()"]
            if subprocess.run(check).returncode:
                subprocess.run([*install, "--force-reinstall", *files], check=True)
                subprocess.run(check, check=True)
        if args.wheel_cache and changed:
            publish(args.wheel_cache, key, {path.name: path for path in wheels.glob("*.whl")})


if __name__ == "__main__":
    main()
