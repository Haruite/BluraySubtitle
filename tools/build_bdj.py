"""Build libbluray's Java SE and AWT archives without shipping the JDK."""

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED
from zlib import error as ZlibError

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.bdj_paths import java_archives, java_home
from tools.libbluray_source import libbluray_source


def verify_jars(jars: tuple[Path, Path]) -> None:
    for path, entry in zip(jars, ("org/videolan/Libbluray.class", "java/awt/BDToolkit.class")):
        with ZipFile(path) as jar:
            if jar.testzip() or not jar.read(entry).startswith(b"\xca\xfe\xba\xbe"):
                raise ValueError(f"Invalid libbluray archive: {path}")


def current_jars(version: str, directory: Path) -> tuple[Path, Path] | None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(version)
    jars = java_archives(version, directory)
    try:
        verify_jars(jars)
    except (FileNotFoundError, BadZipFile, KeyError, ValueError, ZlibError):
        return None
    return jars


def build_jars(version: str, directory: Path, cache: Path, jdk: Path | None = None) -> tuple[Path, Path]:
    if jars := current_jars(version, directory):
        return jars
    if jdk is None:
        jdk = java_home(compiler=True)
    # Match libbluray's Java SE build.xml, including the AWT boot classes.
    level = "7" if 'JAVA_VERSION="17.' in (jdk / "release").read_text(encoding="utf-8") else "8"
    base = f"libbluray-{version}"
    archive, _ = libbluray_source(version, cache)
    javac = jdk / "bin" / ("javac.exe" if sys.platform == "win32" else "javac")
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as tmp:
        work = Path(tmp)
        staged = java_archives(version, work)
        with tarfile.open(archive) as source:
            source.extractall(work, filter="data")
        source_root = work / base
        classes = source_root / "classes"
        classes.mkdir()
        bdj = "src/libbluray/bdj"
        for roots in (("contrib/asm/src",), (f"{bdj}/java", f"{bdj}/java-j2se", f"{bdj}/java-build-support")):
            sources = [path.relative_to(source_root).as_posix() for root in roots
                       for path in (source_root / root).rglob("*.java")]
            (source_root / "sources.txt").write_text("\n".join(sources), encoding="utf-8")
            subprocess.run([javac, "-J-Dfile.encoding=UTF-8", "-encoding", "UTF-8", "-source", level, "-target", level,
                            "-proc:none", "-Xlint:-options", "-Xlint:-removal", "-XDignore.symbol.file",
                            "-classpath", "classes", "-d", "classes", "@sources.txt"], cwd=source_root, check=True)

        with ZipFile(staged[0], "w", ZIP_DEFLATED) as java, ZipFile(staged[1], "w", ZIP_DEFLATED) as awt:
            for jar in (java, awt):
                jar.writestr("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\r\n\r\n")
            java.write(source_root / "COPYING", "META-INF/libbluray-COPYING")
            java.write(source_root / "contrib/asm/LICENSE.txt", "META-INF/ASM-LICENSE.txt")
            for path in sorted(classes.rglob("*.class")):
                name = path.relative_to(classes).as_posix()
                if name.startswith(("sun/awt/CausedFocusEvent", "java/awt/event/FocusEvent")):
                    continue
                jar = awt if name.startswith(("java/awt/", "sun/")) else java
                jar.write(path, name)
        verify_jars(staged)
        jars = java_archives(version, directory)
        for source, target in zip(staged, jars):
            source.replace(target)
    return jars


def stage_bdj(runtime: Path, cache: Path, previous: Path | None = None) -> tuple[Path, Path]:
    record = json.loads((runtime / "legal/source-index.json").read_text(encoding="utf-8"))
    version = record["versions"]["libbluray"]
    directory = runtime / "share/java"
    # Desktop setup prepares a fresh runtime before switching over from the installed one.
    if previous and (jars := current_jars(version, previous / "share/java")):
        print(f"Reusing verified libbluray {version} BD-J and AWT JARs.", flush=True)
        directory.mkdir(parents=True, exist_ok=True)
        for jar in jars:
            shutil.copy2(jar, directory)
        return java_archives(version, directory)
    return build_jars(version, directory, cache)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("jdk", type=Path, nargs="?")
    parser.add_argument("--directory", type=Path, default=Path.home() / ".bluraysubtitle/bdj")
    parser.add_argument("--check", action="store_true", help="Check both installed BD-J archives without building.")
    args = parser.parse_args()
    home = args.directory
    if args.check:
        print("ready" if current_jars(args.version, home) else "build")
    else:
        build_jars(args.version, home, home / "downloads", args.jdk)
