"""Locate Java and libbluray's matching BD-J files for menu analysis and playback."""
import json
import os
from pathlib import Path
import re
import shutil
import sys


NO_JAVA = "Set JAVA_HOME to a Java 17 or 21 installation with desktop support."


def java_home(*, compiler: bool = False) -> Path:
    homes = []
    if home := os.environ.get("JAVA_HOME"):
        homes.append(Path(home))
    if java := shutil.which("java"):
        homes.append(Path(java).resolve().parent.parent)
    if sys.platform == "win32":
        programs = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        for folder in ("Eclipse Adoptium", "Java", "Microsoft"):
            homes.extend(sorted((programs / folder).glob("*"), reverse=True))
    elif sys.platform == "darwin":
        for directory in (Path.home() / "Library/Java/JavaVirtualMachines", Path("/Library/Java/JavaVirtualMachines")):
            homes.extend(directory.glob("*/Contents/Home"))
        for root in ("/opt/homebrew", "/usr/local"):
            for version in (17, 21):
                homes.append(Path(root) / f"opt/openjdk@{version}/libexec/openjdk.jdk/Contents/Home")
    else:
        homes.extend(sorted(Path("/usr/lib/jvm").glob("java-*-openjdk*")))
        homes.extend(Path("/usr/local").glob("openjdk*"))
    for home in homes:
        if compiler and not (home / "bin" / ("javac.exe" if sys.platform == "win32" else "javac")).is_file():
            continue
        try:
            release = (home / "release").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if re.search(r'(?m)^JAVA_VERSION="(?:17|21)(?:\.|")', release):
            return home.resolve()
    raise RuntimeError(NO_JAVA)


def java_archives(version: str, directory: Path) -> tuple[Path, Path]:
    return directory / f"libbluray-j2se-{version}.jar", directory / f"libbluray-awt-j2se-{version}.jar"


def jar_environment(version: str, runtime: Path | None) -> dict[str, str]:
    """Override an inherited classpath only with a complete pair for this libbluray."""
    directories = [runtime / "share/java"] if runtime else []
    if sys.platform == "win32":
        directories.append(Path.home() / ".bluraysubtitle/bdj")
    for directory in directories:
        if all(path.is_file() for path in java_archives(version, directory)):
            # libbluray treats a path without the trailing separator as a single JAR.
            return {"LIBBLURAY_CP": str(directory) + os.sep}
    return {}


def menu_environment(runtime: Path) -> dict[str, str]:
    """Look up the player's JARs without loading its native library in the GUI."""
    try:
        record = runtime / "legal/source-index.json"
        if record.is_file():
            version = json.loads(record.read_text(encoding="utf-8"))["versions"]["libbluray"]
        else:
            # Windows Desktop setup installs only the player's version record.
            version = json.loads((runtime / "legal/mpv/versions.json").read_text(encoding="utf-8"))["libbluray"]
        environment = jar_environment(version, runtime)
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not environment:
        return {}
    try:
        environment["JAVA_HOME"] = str(java_home())
    except RuntimeError:
        # Java is optional for playback of ordinary HDMV discs.
        pass
    return environment
