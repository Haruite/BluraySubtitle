"""Build and install the shared Windows player for Desktop and packaged editions."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.mpv.install import stage_controls
from tools.mpv.portable import build_uosc, verify_player
from tools.windows_native_tools import mpv_runtime_files, msys_pkg_config_environment, runtime_dependencies, stage_install_file


def runtime_libraries(player, sdk, vs, msys, legal):
    # The package already supplies libass, shaderc and the Vulkan loader.
    paths = [sdk / "bin", vs, vs.parent, msys / "bin"]
    dependencies = runtime_dependencies([player], paths)
    packaged = []
    for name, path in dependencies.items():
        if path.parent == paths[-1]:
            shutil.copyfile(path, player.with_name(name))
            packaged.append(f"/{msys.name}/bin/{path.name}")
    pacman = msys.parent / "usr/bin/pacman.exe"

    def query(*args):
        return subprocess.check_output([pacman, *args], encoding="utf-8").splitlines()

    packages = sorted(set(query("-Qqo", *packaged)))
    versions = dict(line.split() for line in query("-Q", *packages))
    for line in query("-Ql", *packages):
        package, file = line.split(maxsplit=1)
        if "/share/licenses/" in file and not file.endswith("/"):
            target = legal / "msys2" / file.split("/share/licenses/")[1]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(msys.parent / file.lstrip("/"), target)
    (legal / "msys2-packages.json").write_text(json.dumps(versions, indent=2) + "\n", encoding="utf-8")


def build(source, uosc, sdk, vs, msys, jobs, work, stage):
    arm = msys.name == "clangarm64"
    # MinGW pkgconf infers a prefix from directories named "pkgconfig".
    pc = work / "pc"
    pc.mkdir()
    for path in (sdk / "lib/pkgconfig").glob("*.pc"):
        content = path.read_text(encoding="utf-8").replace("/usr/local", sdk.as_posix())
        (pc / path.name).write_text(content, encoding="utf-8", newline="\n")
    headers = vs / "sdk/include/vapoursynth"
    (pc / "vapoursynth.pc").write_text(
        f"Name: VapourSynth\nDescription: Filter SDK\nVersion: 79\nCflags: -I\"{headers.as_posix()}\"\n",
        encoding="utf-8", newline="\n",
    )
    env = dict(os.environ, **msys_pkg_config_environment(msys))
    env.update(PATH=os.pathsep.join(map(str, (msys / "bin", sdk / "bin", msys.parent / "usr/bin", os.environ["PATH"]))),
               PKG_CONFIG_PATH=str(pc), CC="clang" if arm else "gcc", CXX="clang++" if arm else "g++")
    build_dir = work / "mpv-build"
    subprocess.run([
        msys / "bin/meson.exe", "setup", build_dir, source, "--buildtype=release", "--wrap-mode=nodownload",
        "-Dlibmpv=false", "-Dauto_features=disabled", "-Dlibbluray=enabled", "-Dvapoursynth=enabled",
        "-Dlua=luajit", "-Dvulkan=enabled", "-Dgl=enabled", "-Dgl-win32=enabled", "-Dwasapi=enabled",
        "-Dd3d11=enabled", "-Dd3d-hwaccel=enabled", "-Dwin32-threads=enabled", "-Dshaderc=enabled",
        "-Dspirv-cross=enabled", "-Dlcms2=enabled", "-Dzlib=enabled",
    ], check=True, env=env)
    subprocess.run([msys / "bin/ninja.exe", "-C", build_dir, "-j", jobs, "mpv.exe"], check=True, env=env)
    build_uosc(uosc, work, stage)
    player = stage / "bin/mpv.exe"
    strip = msys / "bin" / ("llvm-strip.exe" if arm else "strip.exe")
    subprocess.run([strip, "-o", player, build_dir / player.name], env=env, check=True)
    legal = stage / "legal/mpv"
    legal.mkdir(parents=True)
    for name in ("Copyright", "LICENSE.GPL", "LICENSE.LGPL"):
        shutil.copyfile(source / name, legal / name)
    runtime_libraries(player, sdk, vs, msys, legal)
    plugins = "vapoursynth-arm64" if arm else "vapoursynth64"
    menu = (source / "etc/menu.conf").read_text(encoding="utf-8")
    stage_controls(stage, stage / "mpv-defaults", vs / plugins / "plugins", menu)
    versions = {
        name: subprocess.check_output([msys / "bin/pkgconf.exe", "--modversion", name], env=env, text=True).strip()
        for name in ("libbluray", "libplacebo")
    }
    versions["mpv"] = (source / "MPV_VERSION").read_text(encoding="utf-8").strip()
    (legal / "versions.json").write_text(json.dumps(versions), encoding="utf-8")


def install_desktop(stage, sdk, vs, libass, ffmpeg, player):
    """Test a complete staged copy before replacing the Desktop player."""
    files = mpv_runtime_files(stage, sdk / "bin", vs, libass)
    player.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".mpv-", dir=player.parent) as temp:
        work = Path(temp)
        runtime = work / "runtime"
        for name, source in files.items():
            target = runtime / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=24",
                        "-frames:v", "2", "-c:v", "ffv1", "-pix_fmt", "yuv420p10le", work / "source.mkv"],
                       check=True)
        verify_player(runtime, work, os.environ, vs / "VSScript.dll")
        # Publish the executable last, with the same access as its destination directory.
        install_root = player.parent.resolve()
        with ExitStack() as cleanup:
            pending = []
            for name in sorted(files, key=lambda item: item == "mpv.exe"):
                target = player if name == "mpv.exe" else player.parent / name
                with stage_install_file(target, install_root, "mpv", cleanup) as staged, (runtime / name).open("rb") as source:
                    shutil.copyfileobj(source, staged)
                    pending.append((Path(staged.name), target))
            for staged, target in pending:
                staged.replace(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True)
    compile_player = actions.add_parser("build")
    compile_player.set_defaults(action=build)
    compile_player.add_argument("--jobs", required=True)
    for argument in ("source", "uosc", "msys", "work"):
        compile_player.add_argument("--" + argument, type=Path, required=True)
    desktop = actions.add_parser("install")
    desktop.set_defaults(action=install_desktop)
    for argument in ("libass", "ffmpeg", "player"):
        desktop.add_argument("--" + argument, type=Path, required=True)
    for command in (compile_player, desktop):
        for argument in ("sdk", "vs", "stage"):
            command.add_argument("--" + argument, type=Path, required=True)
    arguments = vars(parser.parse_args())
    action = arguments.pop("action")
    action(**arguments)
