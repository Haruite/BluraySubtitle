"""Render the bundled third-party notices and collect Windows and Linux software versions."""

from __future__ import annotations

from importlib.metadata import distribution, version
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import sysconfig
from typing import Mapping


VERSION = r"[0-9]+(?:\.[0-9]+){1,3}"
PLACEHOLDER = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
WINDOWS_PYTHON_PACKAGES = {
    "PYQT": ("PyQt6", "GPL-3.0-only"),
    "PYQT_SIP": ("PyQt6-sip", "BSD-2-Clause"),
    "SOUNDFILE": ("soundfile", "BSD-3-Clause"),
    "CFFI": ("cffi", "MIT"),
    "TYPING_EXTENSIONS": ("typing-extensions", "PSF-2.0"),
    "PILLOW": ("pillow", "HPND"),
    "PYCOUNTRY": ("pycountry", "LGPL-2.1-only"),
    "CRYPTOGRAPHY": ("cryptography", "Apache-2.0 OR BSD-3-Clause"),
}


def _command_version(
    path: object,
    arguments: tuple[str, ...],
    pattern: str,
    accepted_return_codes: tuple[int, ...] = (0,),
) -> str:
    executable = Path(str(path))
    if not executable.is_file():
        raise FileNotFoundError(f"Missing bundled software: {executable}")
    result = subprocess.run(
        [str(executable), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    output = result.stdout + result.stderr
    match = re.search(pattern, output, re.IGNORECASE | re.MULTILINE)
    if result.returncode not in accepted_return_codes or not match:
        raise RuntimeError(f"Unable to read version from {executable}: {output.strip()}")
    return match.group(1).strip()


def _marker(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Missing bundled software version marker: {path}")
    value = path.read_text(encoding="utf-8-sig").splitlines()[0].strip()
    if not value:
        raise RuntimeError(f"Empty bundled software version marker: {path}")
    return value


def _common_versions(
    settings: Mapping[str, object],
    pyinstaller_version: str,
    libsndfile_version: str,
) -> dict[str, str]:
    ffmpeg_build = _command_version(
        settings["FFMPEG_PATH"],
        ("-version",),
        r"^ffmpeg version\s+(\S+)",
    )
    ffmpeg_release = re.match(rf"(?:n|v)?({VERSION})", ffmpeg_build)
    if not ffmpeg_release:
        raise RuntimeError(f"Unable to read FFmpeg release from: {ffmpeg_build}")

    return {
        "FFMPEG_BUILD": ffmpeg_build,
        "FFMPEG_VERSION": ffmpeg_release.group(1),
        "FLAC_VERSION": _command_version(
            settings["FLAC_PATH"], ("--version",), rf"^flac\s+({VERSION})"
        ),
        "FDKAAC_VERSION": _command_version(
            settings["FDK_AAC_PATH"],
            ("-h",),
            rf"^fdkaac\s+({VERSION})",
            (0, 1),
        ),
        "X264_VERSION": _command_version(
            settings["X264_PATH"], ("--version",), r"^x264\s+([^\r\n]+)"
        ),
        "SVT_AV1_VERSION": _command_version(
            settings["SVT_AV1_PATH"],
            ("--version",),
            rf"\bv?({VERSION})\b",
        ),
        "TSMUXER_VERSION": _command_version(
            settings["TS_MUXER_PATH"],
            ("--help",),
            r"^tsMuxeR version\s+\S+ \(git-([a-f0-9]{40})\)",
        ),
        "DOVI_TOOL_VERSION": _command_version(
            settings["DOVI_TOOL_PATH"],
            ("--version",),
            rf"^dovi_tool\s+({VERSION})",
        ),
        "HDR10PLUS_TOOL_VERSION": _command_version(
            settings["HDR10PLUS_TOOL_PATH"],
            ("--version",),
            rf"^hdr10plus_tool\s+({VERSION})",
        ),
        "MKVTOOLNIX_VERSION": _command_version(
            Path(str(settings["MKVTOOLNIX_PATH"])) / ("mkvmerge.exe" if sys.platform == "win32" else "mkvmerge"),
            ("--version",),
            rf"\bv({VERSION})",
        ),
        "PYTHON_VERSION": platform.python_version(),
        "NUMPY_VERSION": version("numpy"),
        "LIBSNDFILE_VERSION": libsndfile_version,
        "PYINSTALLER_VERSION": pyinstaller_version,
    }


def generate_third_party_notices(
    template_outputs: Mapping[Path, Path],
    settings: Mapping[str, object],
    pyinstaller_version: str,
    libsndfile_version: str,
    package_architecture: str,
    *,
    opencv_directory: Path,
    compatibility: bool = False,
) -> None:
    """Render both Windows notices for the components and build architecture."""
    from tools.package_sources import fdk_version, package_sources, windows_libraries

    arm64 = package_architecture == "arm64"
    software_root = Path(str(settings["X265_PATH"])).parent
    mkv_root = Path(str(settings["MKVTOOLNIX_PATH"]))
    mkv_build = json.loads((mkv_root / "mkvtoolnix-build.json").read_text(encoding="utf-8"))
    mkv_qt = mkv_build["qt_version"]
    mkv_qt_series = ".".join(mkv_qt.split(".")[:2])
    vapoursynth_root = Path(str(settings["VSPIPE_PATH"])).parent
    components = json.loads(
        (vapoursynth_root / "vapoursynth-components.json").read_text(encoding="utf-8")
    )["components"]
    native_rows = "\n".join(
        f"| {component['name']} | `{component['ref']}` | [source]({component['source_url']}) | `legal/vapoursynth/components/{name}/` |"
        for name, component in components.items() if "plugin" in component
    )
    state = json.loads((vapoursynth_root / "vapoursynth-build.json").read_text(encoding="utf-8-sig"))
    r79 = state["version"] == "79"
    if r79:
        vs_upstream = "https://github.com/vapoursynth/vapoursynth"
        vs_tag = "R79"
        vs_license = "LGPL-2.1-or-later"
    else:
        vs_upstream = "https://github.com/AmusementClub/vapoursynth-classic"
        classic_release, classic_api = state["version"].split(".", 1)
        vs_tag = f"R{classic_release}.A{classic_api}"
        vs_license = "LGPL-3.0-or-later"

    versions = {
        **_common_versions(settings, pyinstaller_version, libsndfile_version),
        "FDK_AAC_VERSION": fdk_version(Path(settings["FDK_AAC_PATH"])),
        "X264_OPTIMIZATIONS": "NEON" if arm64 else "PGO + LTO",
        "X265_VERSION": _marker(software_root / "x265-version.txt"),
        "SEVEN_ZIP_VERSION": _command_version(
            settings["SEVEN_ZIP_PATH"], ("i",), rf"^7-Zip(?:\s+\([^)]+\))?\s+({VERSION})"
        ),
        "LIBUDFREAD_VERSION": _marker(Path(settings["LIBUDFREAD_PATH"]).with_name("libudfread-version.txt")),
        "OPENCV_VERSION": _marker(opencv_directory / "version.txt"),
        "LIBASS_VERSION": _marker(software_root / "libass-version.txt"),
        "LIBASS_ASSEMBLY": "AArch64" if arm64 else "x86-64",
        "LIBASS_COMPILER_RUNTIME": (
            "LLVM libc++ (`Apache-2.0 WITH LLVM-exception`)"
            if arm64 else "GCC libstdc++ / libgcc (`GPL-3.0-or-later WITH GCC-exception-3.1`)"
        ),
        "MKVTOOLNIX_QT_VERSION": mkv_qt,
        "MKVTOOLNIX_QT_SOURCE": f"https://download.qt.io/archive/qt/{mkv_qt_series}/{mkv_qt}/submodules/qtbase-everywhere-src-{mkv_qt}.tar.xz",
        "VAPOURSYNTH_UPSTREAM": vs_upstream,
        "VAPOURSYNTH_VERSION": vs_tag,
        "VAPOURSYNTH_LICENSE": vs_license,
        "VAPOURSYNTH_NAME": "VapourSynth" if r79 else "VapourSynth Classic",
        "WINDOWS_ARCHITECTURE": package_architecture,
        "WINDOWS_MSYS2_ENVIRONMENT": "CLANGARM64" if arm64 else "UCRT64",
        "VAPOURSYNTH_COMPONENTS": native_rows,
        "VSEDIT_VERSION": components["vsedit"]["ref"],
        "VSEDIT_QT_VERSION": components["vsedit"]["qt_version"],
        "VSEDIT_QT_SOURCE": components["vsedit"]["qt_source_url"],
    }
    for prefix, (name, legacy_license) in WINDOWS_PYTHON_PACKAGES.items():
        package = distribution(name)
        versions[f"{prefix}_VERSION"] = package.version
        versions[f"{prefix}_LICENSE"] = package.metadata.get("License-Expression") or legacy_license

    if compatibility:
        versions["MKVTOOLNIX_QT_SOURCE"] += f" + https://github.com/crystalidea/qt6windows7/tree/v{mkv_qt}"
    else:
        from tools.mpv.install import uosc_version

        player = Path(settings["MPV_PATH"]).parents[1]
        playback = json.loads((player / "legal/mpv/versions.json").read_text(encoding="utf-8"))
        versions.update(MPV_VERSION=playback["mpv"], LIBBLURAY_VERSION=playback["libbluray"],
                        UOSC_VERSION=".".join(map(str, uosc_version(player / "mpv-defaults/scripts/uosc/main.lua"))))
    render_notices(template_outputs, versions, windows_variant="compat" if compatibility else "standard")
    plugins = {name: item["source_url"] for name, item in components.items() if "plugin" in item}
    dependencies = {d["name"]: d["source_url"] for item in components.values()
                    for d in item.get("source_dependencies", ()) if d.get("source_url")}
    legal = next(iter(template_outputs.values())).parent
    libraries = windows_libraries(legal, arm64)
    if not compatibility and libraries.get("libplacebo") != playback["libplacebo"]:
        libraries["libplacebo_mpv"] = playback["libplacebo"]
    package_sources(legal, "windows", versions, plugins, dependencies=dependencies, libraries=libraries)


def generate_linux_third_party_notices(
    template_outputs: Mapping[Path, Path],
    settings: Mapping[str, object],
    pyinstaller_version: str,
    libsndfile_version: str,
    qt_version: str,
    pyqt_version: str,
    vapoursynth_version: str,
    vapoursynth_components: str,
    uosc_version: str,
    bluray_version: str,
    plugin_sources: dict[str, str],
) -> None:
    """Render Linux notices using the tools and Python libraries selected for staging."""
    if __package__:
        from .package_sources import package_sources
    else:
        from package_sources import package_sources

    python_architecture = {
        "x86_64-linux-gnu": "amd64",
        "aarch64-linux-gnu": "arm64",
    }[sysconfig.get_config_var("MULTIARCH")]
    versions = {
        **_common_versions(settings, pyinstaller_version, libsndfile_version),
        "PYTHON_LIBRARY": sysconfig.get_config_var("INSTSONAME"),
        "GLIBC_VERSION": os.confstr("CS_GNU_LIBC_VERSION").split()[-1],
        "OPENCV_VERSION": _marker(Path(os.environ["BLURAY_OPENCV_DIR"]) / "version.txt"),
        "PYTHON_ARCHITECTURE": python_architecture,
        "FDK_AAC_VERSION": _command_version(
            "/usr/bin/pkg-config", ("--modversion", "fdk-aac"), rf"^({VERSION})$"
        ),
        "LIBUDFREAD_VERSION": _command_version(
            "/usr/bin/pkg-config", ("--modversion", "libudfread"), rf"^({VERSION})$"
        ),
        "LIBASS_VERSION": _command_version(
            "/usr/bin/pkg-config", ("--modversion", "libass"), rf"^({VERSION})$"
        ),
        "X265_VERSION": _command_version(
            settings["X265_PATH"], ("--version",), r"HEVC encoder version\s+(\S+)"
        ),
        "LIBBLURAY_VERSION": bluray_version,
        "MPV_VERSION": _command_version(
            settings["MPV_PATH"], ("--version",), r"^mpv\s+(\S+)"
        ),
        "UOSC_VERSION": uosc_version,
        "VSEDIT_VERSION": _command_version(
            settings["VSEDIT_PATH"], ("--version",), r"^VapourSynth Editor\s+(\S+)"
        ),
        "QT_VERSION": qt_version,
        "PYQT_VERSION": pyqt_version,
        "VAPOURSYNTH_VERSION": vapoursynth_version,
        "VAPOURSYNTH_COMPONENTS": vapoursynth_components,
        "SOUNDFILE_VERSION": version("soundfile"),
        "PILLOW_VERSION": version("pillow"),
        "PYCOUNTRY_VERSION": version("pycountry"),
        "CRYPTOGRAPHY_VERSION": version("cryptography"),
    }
    revision = _marker(Path(settings["X264_PATH"]).with_name("x264-version.txt")).split()[0]
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError(f"Invalid x264 commit: {revision}")
    versions["X264_VERSION"] = revision
    render_notices(template_outputs, versions)
    libraries = {}
    for name, pkg in (("glib2", "glib-2.0"), ("fribidi", "fribidi"), ("libplacebo", "libplacebo"),
                      ("fftw", "fftw3f")):
        libraries[name] = _command_version("/usr/bin/pkg-config", ("--modversion", pkg), rf"^({VERSION})$")
    package_sources(next(iter(template_outputs.values())).parent, "linux", versions, plugin_sources,
                    libraries=libraries)


def render_notices(template_outputs: Mapping[Path, Path], versions: Mapping[str, str], *, windows_variant: str = "") -> None:
    for template_path, output_path in template_outputs.items():
        template = template_path.read_text(encoding="utf-8-sig")
        if windows_variant:
            template = re.sub(r"<!-- windows:(standard|compat) -->\n(.*?)<!-- /windows -->\n",
                              lambda match: match[2] if match[1] == windows_variant else "", template, flags=re.S)
        declared = set(PLACEHOLDER.findall(template))
        missing_values = declared - versions.keys()
        missing_declarations = versions.keys() - declared
        if missing_values or missing_declarations:
            raise RuntimeError(
                f"{template_path.name} software declarations do not match the updater: "
                f"missing values={sorted(missing_values)}, "
                f"missing declarations={sorted(missing_declarations)}"
            )
        for name, value in versions.items():
            template = template.replace("{{" + name + "}}", value)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(template.replace("\n", "\r\n").encode("utf-8"))
