"""Stage native mpv controls shared by Windows and macOS distributions."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile

from tools.mpv import PLAYER_FILES, install


def build_uosc(source: Path, work: Path, stage: Path) -> None:
    """Build the helper for the target CPU. Upstream's desktop binaries are Intel-only."""
    mac = sys.platform == "darwin"
    target = "darwin" if mac else "windows"
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    binary = stage / "bin" / ("ziggy-darwin" if mac else "ziggy-windows.exe")
    binary.parent.mkdir(parents=True, exist_ok=True)
    # Go 1.24 is the last series supporting Big Sur. Keep the compiler out of the package.
    go = shutil.which("go") if not mac else None
    if not go:
        def fetch(url, name):
            path = work / name
            subprocess.run(["curl", "-fsSL", "--retry", "4", "--connect-timeout", "20", "-o", path, url], check=True)
            return path

        releases = json.loads(fetch("https://go.dev/dl/?mode=json&include=all", "go.json").read_bytes())
        release = next(r for r in releases if r["stable"] and (not mac or r["version"].startswith("go1.24.")))
        item = next(f for f in release["files"] if f["os"] == target and f["arch"] == arch and f["kind"] == "archive")
        archive = fetch("https://go.dev/dl/" + item["filename"], item["filename"])
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                raise ValueError("Invalid Go toolchain checksum")
        if mac:
            with tarfile.open(archive) as package:
                package.extractall(work, filter="data")
        else:
            with zipfile.ZipFile(archive) as package:
                package.extractall(work)
        go = work / "go/bin" / ("go" if mac else "go.exe")
    subprocess.run([go, "build", "-trimpath", "-ldflags=-s -w", "-o", binary, "./src/ziggy/ziggy.go"],
                   env=dict(os.environ, CGO_ENABLED="0", GOTOOLCHAIN="local", GOARCH=arch, GOOS=target),
                   cwd=source, check=True)
    assets = stage / "mpv-defaults"
    shutil.copytree(source / "src/uosc", assets / install.UOSC_DIR)
    shutil.copytree(source / "src/fonts", assets / "fonts")
    (stage / "legal/uosc").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / "LICENSE.LGPL", stage / "legal/uosc/LICENSE.LGPL")


def verify_player(runtime: Path, work: Path, environment: dict, vsscript: Path, plugins: Path) -> None:
    """Play the package verifier's clip through the relocated player and VSScript."""
    from src.core.mpv_plugins import PRESETS, plugin_filename, plugin_path
    from src.runtime.mpv_menu import prepare_mpv_config

    windows = sys.platform == "win32"
    programs = runtime if windows else runtime / "bin"
    player = programs / ("mpv.exe" if windows else "mpv")
    ziggy = programs / ("ziggy-windows.exe" if windows else "ziggy-darwin")
    config = work / "mpv config"
    missing = {plugin_filename(name) for _, files in PRESETS.values() for name in files
               if plugin_path(plugins, name) is None}
    if missing:
        raise RuntimeError(f"Missing bundled mpv filter dependencies: {sorted(missing)}")
    prepare_mpv_config(runtime, config, plugins)
    for language in ("en", "zh"):
        menu = (config / f"menu.{language}.conf").read_text(encoding="utf-8")
        for preset in PRESETS:
            if (menu.count(f"script-message-to bluray_vs toggle {preset}\t") != 1
                    or not (config / f"bluray-vs/{preset}.vpy").is_file()):
                raise RuntimeError(f"Missing or duplicate mpv preset in {language}: {preset}")
    for path in (ziggy, vsscript, config / install.UOSC_DIR / "main.lua",
                 *(config / name for name in PLAYER_FILES),
                 config / "menu.zh.conf", config / "menu.en.conf", config / "mpv.conf", runtime / "legal/uosc/LICENSE.LGPL"):
        if not path.is_file():
            raise FileNotFoundError(path)
    env = dict(environment, MPV_UOSC_ZIGGY=str(ziggy), VSSCRIPT_PATH=str(vsscript), PYTHONDONTWRITEBYTECODE="1")

    def run(*args):
        result = subprocess.run([player, "--terminal=yes", *args], cwd=work, env=env, timeout=45,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                creationflags=subprocess.CREATE_NO_WINDOW if windows else 0)
        if result.returncode:
            raise RuntimeError(f"mpv exited with {result.returncode}: {result.stdout[-4000:]}")
        return result.stdout

    if "bd://" not in run("--no-config", "--list-protocols"):
        raise RuntimeError("mpv does not have native Blu-ray support")
    script = work / "mpv.vpy"
    marker = work / "mpv-vs.ok"
    script.write_text(f"from pathlib import Path\nvideo_in.set_output()\nPath({str(marker)!r}).touch()\n", encoding="utf-8")
    # The mpv filter parser treats colons (including drive letters) as parameter separators.
    filename = f"%{len(os.fsencode(script))}%{script}"
    output = run(f"--config-dir={config}", "--vo=null", "--ao=null", "--frames=1", "--no-resume-playback",
                 f"--vf=vapoursynth=file={filename}:buffered-frames=4:concurrent-frames=1", work / "source.mkv")
    if not marker.exists() or "VO: [null]" not in output or "Lua error" in output:
        raise RuntimeError(f"mpv playback or VapourSynth failed: {output[-2500:]}")
