"""Install the optional Windows AAC encoder without shipping Apple's runtime."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import urlopen
import zipfile

from src.core.app_config import application_support_directory
from src.core.github_asset import download_asset
from src.core.i18n import translate_text
from src.runtime.audio_conversion import _probe_aac_encoder
from src.runtime.windows_shell import launch_system_powershell


def _check(executable: Path) -> None:
    info = executable.stat()
    _probe_aac_encoder("qaac", str(executable), info.st_size, info.st_mtime_ns)


def _download_itunes(path: Path, progress, canceled) -> None:
    with urlopen("https://www.apple.com/itunes/download/win64", timeout=45) as response, path.open("xb") as output:
        while block := response.read(512 * 1024):
            if canceled():
                raise InterruptedError
            output.write(block)
            progress(f"{path.name}  {output.tell() / 1048576:.1f} MiB")


def install_qaac(target: Path, seven_zip: str, progress, canceled) -> None:
    if target.is_file():
        _check(target)
        return
    progress("qaac64.exe")
    with urlopen("https://api.github.com/repos/nu774/qaac/releases/latest", timeout=30) as response:
        release = json.load(response)
    asset = next((item for item in release["assets"] if re.fullmatch(r"qaac_[0-9.]+\.zip", item["name"])), None)
    if not asset or not re.fullmatch("sha256:[a-f0-9]{64}", asset.get("digest") or ""):
        raise ValueError(translate_text("No verified qaac release was found."))
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent, prefix=".qaac-") as tmp:
        work = Path(tmp)
        archive = work / "qaac.zip"
        download_asset(asset["browser_download_url"], asset["url"], asset["digest"].removeprefix("sha256:"),
                       asset["size"], archive, progress, canceled)
        executable = work / "qaac64.exe"
        with zipfile.ZipFile(archive) as package:
            member, = [name for name in package.namelist() if Path(name).name.lower() == "qaac64.exe"]
            with package.open(member) as source, executable.open("xb") as output:
                shutil.copyfileobj(source, output)
        try:
            _check(executable)
        except ValueError:
            if not seven_zip or not Path(seven_zip).is_file():
                raise FileNotFoundError(translate_text("Set the 7-Zip path before downloading CoreAudioToolbox."))
            installer = work / "iTunes64Setup.exe"
            _download_itunes(installer, progress, canceled)
            progress("CoreAudioToolbox")
            runtime = work / "QTfiles64"
            script = application_support_directory() / "tools/qaac_runtime.ps1"
            process = launch_system_powershell(
                ["-ExecutionPolicy", "Bypass", "-File", str(script), "-Itunes", str(installer),
                 "-SevenZip", seven_zip, "-Runtime", str(runtime)], cwd=work, stderr=subprocess.PIPE,
                environment={"PSModulePath": str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/Modules")},
            )
            _, error = process.communicate()
            if process.returncode:
                raise RuntimeError(translate_text("Could not verify or extract Apple CoreAudioToolbox.") +
                                   "\n" + error.decode("mbcs", "replace")[:600])
            _check(executable)
            if canceled():
                raise InterruptedError
            destination = target.parent / "QTfiles64"
            destination.mkdir(exist_ok=True)
            for library in runtime.glob("*.dll"):
                os.replace(library, destination / library.name)
        if canceled():
            raise InterruptedError
        # On Windows rename fails if a user installed another copy in the meantime.
        executable.rename(target)
        try:
            _check(target)
        except ValueError:
            target.unlink()
            raise
