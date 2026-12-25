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
from zipfile import BadZipFile, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.macos_build_support import recipe_digest
from tools.mpv import install
from tools.mpv.portable import build_uosc, verify_player
from tools.windows_build_cache import files_under, publish, read_manifest, restore
from tools.windows_native_tools import (
    clean_tool_environment, file_hash, fingerprint, has_pe_machine, mpv_runtime_files, msys_pkg_config_environment,
    pe_imports, runtime_dependencies, stage_install_file,
)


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


def build(source, sdk, vs, msys, jobs, work, stage):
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
    player = stage / "bin/mpv.exe"
    player.parent.mkdir(parents=True, exist_ok=True)
    strip = msys / "bin" / ("llvm-strip.exe" if arm else "strip.exe")
    subprocess.run([strip, "-o", player, build_dir / player.name], env=env, check=True)
    legal = stage / "legal/mpv"
    legal.mkdir(parents=True)
    for name in ("Copyright", "LICENSE.GPL", "LICENSE.LGPL"):
        shutil.copyfile(source / name, legal / name)
    runtime_libraries(player, sdk, vs, msys, legal)
    # Keep the upstream menu with the matching binary. Localized menus depend on the installed filters.
    (stage / "share").mkdir(exist_ok=True)
    shutil.copyfile(source / "etc/menu.conf", stage / "share/mpv-menu.conf")
    versions = {
        name: subprocess.check_output([msys / "bin/pkgconf.exe", "--modversion", name], env=env, text=True).strip()
        for name in ("libbluray", "libplacebo")
    }
    versions["mpv"] = (source / "MPV_VERSION").read_text(encoding="utf-8").strip()
    (legal / "versions.json").write_text(json.dumps(versions), encoding="utf-8")


def recipes():
    """Only the compilation and native dependency collection code belongs in these keys."""
    print(json.dumps({
        "mpv": recipe_digest(build, runtime_libraries, msys_pkg_config_environment, runtime_dependencies,
                             has_pe_machine, pe_imports),
        "uosc": recipe_digest(build_uosc),
    }))


def legacy_player_files(root, sdk, vs, libass, mpv_version, ffmpeg_version):
    """Validate the old player with the current shared libraries and recover its unmodified menu."""
    legal = root / "legal/mpv"
    binary = root / "bin/mpv.exe"
    versions = json.loads((legal / "versions.json").read_text(encoding="utf-8"))
    if not isinstance(versions, dict) or versions.get("mpv") != mpv_version or not has_pe_machine(binary):
        return {}
    if not all((legal / name).is_file() for name in ("LICENSE.GPL", "LICENSE.LGPL", "Copyright", "msys2-packages.json")):
        return {}
    # The legacy key mixed the SDK versions with every menu and script. Check the
    # actual FFmpeg build and VSScript API instead of guessing from the filename.
    libraries = [sdk / "bin", vs, libass.parent]
    dependencies = runtime_dependencies([binary], [binary.parent, *libraries])
    env = clean_tool_environment()
    env.update(PATH=os.pathsep.join([*map(str, libraries), env["PATH"]]), VSSCRIPT_PATH=str(vs / "VSScript.dll"),
               PYTHONDONTWRITEBYTECODE="1")
    # Keep the probe away from all cached scripts and configuration files.
    work = root.parent / "probe"
    work.mkdir()

    def probe(*args, data=None):
        return subprocess.check_output(
            [binary, "--no-config", "--terminal=yes", "--load-scripts=no", *args],
            cwd=work, env=env, input=data, stderr=subprocess.STDOUT, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
        )

    version = probe("--version").decode("utf-8", errors="replace")
    if not version.startswith(f"mpv v{mpv_version} ") or f"FFmpeg version: {ffmpeg_version}" not in version.splitlines():
        return {}
    if b"bd://" not in probe("--list-protocols"):
        return {}

    # mpv can keep playing after a filter fails. Require the resized frame, as on Linux.
    (work / "probe.vpy").write_text("video_in.std.AddBorders(left=8, right=8).set_output()\n", encoding="utf-8")
    (work / "menu.lua").write_text(
        'local f = assert(io.open("menu.conf", "wb"))\nf:write(mp.get_property("default-menu", ""))\nf:close()\n',
        encoding="utf-8",
    )
    frames = b"YUV4MPEG2 W64 H48 F24:1 Ip A1:1 C420jpeg\n" + (b"FRAME\n" + bytes(64 * 48 * 3 // 2)) * 4
    output = probe("--vo=null", "--ao=null", "--frames=1", "--no-resume-playback",
                   "--vf=vapoursynth=file=probe.vpy:buffered-frames=4:concurrent-frames=1",
                   "--script=menu.lua", "-", data=frames)
    menu = work / "menu.conf"
    if b"VO: [null] 80x48 " not in output or not menu.stat().st_size:
        return {}
    files = {"bin/mpv.exe": binary, "share/mpv-menu.conf": menu}
    files.update({f"bin/{path.name}": path for path in dependencies.values() if path.parent == binary.parent})
    files.update({f"legal/mpv/{name}": path for name, path in files_under(legal).items()})
    return files


def legacy_uosc_files(root, version):
    assets = root / "mpv-defaults"
    ziggy = root / "bin/ziggy-windows.exe"
    scripts = assets / install.UOSC_DIR
    if ".".join(map(str, install.uosc_version(scripts / "main.lua"))) != version or not has_pe_machine(ziggy):
        return {}
    files = {"bin/ziggy-windows.exe": ziggy, "legal/uosc/LICENSE.LGPL": root / "legal/uosc/LICENSE.LGPL"}
    files.update({f"mpv-defaults/fonts/{font}": assets / "fonts" / font for font in install.UOSC_FONTS})
    content = files_under(scripts)
    if not {"lib/std.lua", "elements/Menu.lua", "intl/zh-hans.json"} <= content.keys():
        return {}
    if not all(path.is_file() for path in files.values()):
        return {}
    files.update({f"mpv-defaults/scripts/uosc/{name}": path for name, path in content.items()})
    return files


def migrate(cache, work, sdk, vs, libass, mpv_version, ffmpeg_version, uosc_version, mpv_key, uosc_key=None):
    """Split the verified combined cache. Publish mpv last because it replaces the source archive."""
    archive = cache / "mpv.zip"
    try:
        with ZipFile(archive) as bundle:
            manifest = read_manifest(bundle)
        names = manifest["files"].keys()
        if "share/mpv-menu.conf" in names or not {"bin/mpv.exe", "mpv-defaults/menu.en.conf"} <= names:
            return []
        previous = manifest["fingerprint"]
    except (BadZipFile, KeyError, OSError, TypeError, ValueError):
        return []

    migrated = []
    with TemporaryDirectory(prefix="legacy-", dir=work) as temp:
        root = Path(temp) / "combined"
        if restore(archive, previous, root) is None:
            return []
        # These three artifacts have independent version and compatibility checks.
        shaders = {name: root / "mpv-defaults" / install.SHADER_PATH / name for name in install.DOWNLOADED_SHADERS}
        if shaders and all(path.is_file() and file_hash(path) == install.DOWNLOADED_SHADERS[name]
                           for name, path in shaders.items()):
            publish(cache / "mpv-shaders.zip", fingerprint(install.DOWNLOADED_SHADERS), shaders)
            migrated.append("shaders")
        if uosc_key:
            try:
                controls = legacy_uosc_files(root, uosc_version)
            except (OSError, ValueError):
                controls = {}
            if controls:
                publish(cache / "uosc.zip", uosc_key, controls)
                migrated.append("uosc")
        try:
            player = legacy_player_files(root, sdk, vs, libass, mpv_version, ffmpeg_version)
        except (OSError, ValueError, subprocess.SubprocessError):
            player = {}
        if player:
            publish(archive, mpv_key, player)
            migrated.append("mpv")
    return migrated


def assemble(stage, uosc, plugins, cache=None):
    """Apply the current controls after restoring or building both native components."""
    shutil.copytree(uosc, stage, dirs_exist_ok=True)
    assets = stage / "mpv-defaults"
    # Keep downloaded shaders reusable without caching project scripts or generated menus.
    if cache and install.DOWNLOADED_SHADERS:
        archive = cache / "mpv-shaders.zip"
        shaders = assets / install.SHADER_PATH
        key = fingerprint(install.DOWNLOADED_SHADERS)
        if restore(archive, key, shaders) is None:
            files = {}
            for name, digest in install.DOWNLOADED_SHADERS.items():
                target = shaders / name
                install.write_if_changed(target, install.download_lazy_shader(name, digest))
                files[name] = target
            publish(archive, key, files)
    menu = (stage / "share/mpv-menu.conf").read_text(encoding="utf-8")
    install.stage_controls(stage, assets, plugins, menu)


def install_desktop(stage, sdk, vs, libass, ffmpeg, player, plugins):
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
        verify_player(runtime, work, os.environ, vs / "VSScript.dll", plugins)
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
    actions.add_parser("recipes").set_defaults(action=recipes)
    migration = actions.add_parser("migrate")
    migration.set_defaults(action=lambda **options: print(json.dumps({"migrated": migrate(**options)})))
    for option in ("mpv-version", "ffmpeg-version", "uosc-version", "mpv-key"):
        migration.add_argument("--" + option, required=True)
    migration.add_argument("--uosc-key")
    compile_player = actions.add_parser("build")
    compile_player.set_defaults(action=build)
    compile_player.add_argument("--jobs", required=True)
    controls = actions.add_parser("build-uosc")
    controls.set_defaults(action=build_uosc)
    resources = actions.add_parser("assemble")
    resources.set_defaults(action=assemble)
    resources.add_argument("--cache", type=Path)
    desktop = actions.add_parser("install")
    desktop.set_defaults(action=install_desktop)
    for command, arguments in (
        (migration, ("cache", "work", "sdk", "vs", "libass")),
        (compile_player, ("source", "sdk", "vs", "msys", "work", "stage")),
        (controls, ("source", "work", "stage")),
        (resources, ("stage", "uosc", "plugins")),
        (desktop, ("sdk", "vs", "stage", "libass", "ffmpeg", "player", "plugins")),
    ):
        for argument in arguments:
            command.add_argument("--" + argument, type=Path, required=True)
    arguments = vars(parser.parse_args())
    action = arguments.pop("action")
    action(**arguments)
