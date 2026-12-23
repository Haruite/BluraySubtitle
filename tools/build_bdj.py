"""Build libbluray's Java SE and AWT archives without shipping the JDK."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.bdj_paths import java_archives, java_home
from tools.macos_build_support import download


def verify_jars(jars: tuple[Path, Path]) -> None:
    for path, entry in zip(jars, ("org/videolan/Libbluray.class", "java/awt/BDToolkit.class")):
        with ZipFile(path) as jar:
            if jar.testzip() or not jar.read(entry).startswith(b"\xca\xfe\xba\xbe"):
                raise ValueError(f"Invalid libbluray archive: {path}")


def build_jars(version: str, directory: Path, cache: Path, jdk: Path) -> tuple[Path, Path]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(version)
    jars = java_archives(version, directory)
    if all(jar.is_file() for jar in jars):
        verify_jars(jars)
        return jars
    # Match libbluray's Java SE build.xml, including the AWT boot classes.
    level = "7" if 'JAVA_VERSION="17.' in (jdk / "release").read_text(encoding="utf-8") else "8"
    base = f"libbluray-{version}"
    url = f"https://code.videolan.org/videolan/libbluray/-/archive/{version}/{base}.tar.gz"
    archive = download(url, cache)
    javac = jdk / "bin" / ("javac.exe" if sys.platform == "win32" else "javac")
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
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

        with ZipFile(work / jars[0].name, "w", ZIP_DEFLATED) as java, ZipFile(
                work / jars[1].name, "w", ZIP_DEFLATED) as awt:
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
        directory.mkdir(parents=True, exist_ok=True)
        for jar in jars:
            if not jar.exists():
                shutil.copyfile(work / jar.name, jar)
    verify_jars(jars)
    return jars


def stage_bdj(runtime: Path, cache: Path) -> tuple[Path, Path]:
    record = json.loads((runtime / "legal/source-index.json").read_text(encoding="utf-8"))
    return build_jars(record["versions"]["libbluray"], runtime / "share/java", cache, java_home(compiler=True))


if __name__ == "__main__":
    home = Path.home() / ".bluraysubtitle/bdj"
    build_jars(sys.argv[1], home, home / "downloads", Path(sys.argv[2]))
