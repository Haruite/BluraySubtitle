"""Build the common interpreter and R79, and install isolated PyQt runtime branches."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zlib
from copy import copy as shallow_copy
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from tools.build_ass_extension import SOURCES as ASS_EXTENSION_SOURCES
from tools.install_cutlet import PROJECTS as CUTLET_PROJECTS
from tools.macos_build_support import ROOT, copy, copy_licenses, digest, download, message, output, recipe_digest
from tools.macos_macho import inspect_macho
from tools.opencv_source import prepare_opencv

PYLIB = Path(f"python/lib/python{sys.version_info.major}.{sys.version_info.minor}")
SITE = PYLIB / "site-packages"


def pypi(project):
    url = f"https://pypi.org/pypi/{project}/json"
    return json.loads(output("curl", "-fsSL", "--retry", "4", "--connect-timeout", "20", "--max-time", "60", url))


def install_python(ctx, stage):
    source = Path(sys.base_prefix)
    shutil.copytree(
        source,
        stage / "python",
        symlinks=True,
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "*.a", "test", "tests", "idlelib", "tkinter", "_tkinter*", "tcl8*", "tk8*"
        ),
    )
    ctx.run(
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--only-binary=:all:",
        "--no-compile",
        "--platform",
        f"macosx_11_0_{ctx.arch}",
        "--target",
        stage / SITE,
        "--no-deps",
        *ctx.python_requirements,
    )


def translation_build(ctx):
    # CMake and the final pip link must both use the SDK, even when the media
    # toolchain installs a second libc++ in the Conda prefix.
    from cmake import CMAKE_BIN_DIR

    build = shallow_copy(ctx)
    env = ctx.env.copy()
    for key in ("CPPFLAGS", "CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH",
                "CMAKE_PREFIX_PATH", "CMAKE_LIBRARY_PATH", "CMAKE_INCLUDE_PATH", "PKG_CONFIG_PATH",
                "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH"):
        env.pop(key, None)
    env["PATH"] = os.pathsep.join((CMAKE_BIN_DIR, str(Path(sys.executable).parent),
                                  "/usr/bin", "/bin", "/usr/sbin", "/sbin"))
    env["CXXFLAGS"] = ctx.flags + " -stdlib=libc++"
    env["LDFLAGS"] = shlex.join(["-mmacosx-version-min=11.0", "-Wl,-headerpad_max_install_names",
                                 "-L" + str(Path(env["SDKROOT"]) / "usr/lib")])
    build.env = env
    return build


def verify_translation_extensions(site, arch):
    extensions = list(site.rglob("*.so"))
    if not extensions:
        raise ValueError(message("Missing native extension in {path}", path=site))
    for extension in (*extensions, *site.rglob("*.dylib")):
        info = inspect_macho(extension, arch)
        if not info or info.minimum > (11, 0, 0):
            raise ValueError(message("Expected a macOS 11 {arch} extension at {path}", arch=arch, path=extension))
        for dependency in (*info.loads, *info.rpaths):
            if not dependency.startswith(("/usr/lib/", "/System/Library/")):
                raise ValueError(message("External dependency {dependency} in {path}",
                                         dependency=dependency, path=extension))


def translation_jobs(ctx):
    jobs = os.environ.get("CMAKE_BUILD_PARALLEL_LEVEL") or ctx.jobs
    if not jobs.isdecimal() or int(jobs) < 1:
        raise ValueError("CMAKE_BUILD_PARALLEL_LEVEL must be a positive integer")
    return min(int(ctx.jobs), int(jobs))


def install_opencc(ctx, stage, requirements):
    ctx = translation_build(ctx)
    jobs = translation_jobs(ctx)
    print(message("Building {name} with up to {jobs} parallel jobs", name="OpenCC", jobs=jobs), flush=True)
    # A pip wheel from the old combined Python cache can still link Conda's libc++.
    # Only a miss in the verified OpenCC component cache reaches this command.
    ctx.run(sys.executable, "-m", "pip", "install", "--verbose", "--no-deps", "--no-compile", "--no-cache-dir",
            "--target", stage / SITE, *requirements, CMAKE_GENERATOR="Ninja", CMAKE_BUILD_PARALLEL_LEVEL=str(jobs))
    verify_translation_extensions(stage / SITE / "opencc", ctx.arch)


def sentencepiece_protoc(ctx, work, tag):
    # protoc is only a build tool. The shipped extension uses the matching
    # static protobuf-lite built from the sources selected by SentencePiece.
    version = tag.removeprefix("v")
    name = f"protoc-{version}-osx-x86_64.zip"
    try:
        release = json.loads(output("curl", "-fsSL", "--retry", "2", "--connect-timeout", "15", "--max-time", "45",
                                    f"https://api.github.com/repos/protocolbuffers/protobuf/releases/tags/{tag}"))
        checksum = next((item.get("digest") for item in release["assets"] if item["name"] == name), None)
        if not checksum or not re.fullmatch(r"sha256:[0-9a-f]{64}", checksum):
            return None
        url = f"https://github.com/protocolbuffers/protobuf/releases/download/{tag}/{name}"
        asset = download(url, ctx.downloads, checksum.removeprefix("sha256:"))
        with ZipFile(asset) as package:
            executable = Path(package.extract("bin/protoc", work))
        executable.chmod(0o755)
        if output(executable, "--version") == f"libprotoc {version}":
            return executable
    except (BadZipFile, KeyError, OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"{name}: {error}", flush=True)
    return None


def install_sentencepiece(ctx, work, stage, archive):
    ctx = translation_build(ctx)
    url, checksum = archive.split("#sha256=")
    source = ctx.source(url, work / "source", checksum)
    project = source / "sentencepiece"
    build = source / "build"
    # Use the exact dependency tags declared in the verified sdist. Fetching
    # their archives through the setup downloader avoids unbounded Git clones.
    cmake = (project / "CMakeLists.txt").read_text(encoding="utf-8")
    options = []
    for name in ("abseil-cpp", "protobuf", "flatbuffers"):
        spec = re.search(r"FetchContent_Declare\(\s*" + re.escape(name)
                         + r"\s+GIT_REPOSITORY\s+https://github.com/([\w.-]+/[\w.-]+)\.git\s+GIT_TAG\s+([\w.-]+)", cmake)
        if not spec:
            raise ValueError(f"Missing SentencePiece dependency revision for {name}")
        repo, tag = spec.groups()
        print(message("Preparing SentencePiece dependency {repo} {tag}", repo=repo, tag=tag), flush=True)
        dependency = ctx.source(f"https://codeload.github.com/{repo}/tar.gz/{tag}", work / name)
        # setup.py locates Abseil and Protobuf headers in the default FetchContent tree.
        destination = build / ("third_party" if name == "flatbuffers" else "_deps") / (name + "-src")
        destination.parent.mkdir(parents=True, exist_ok=True)
        dependency.rename(destination)
        options.append(f"-DFETCHCONTENT_SOURCE_DIR_{name.upper()}={destination}")
        if name == "protobuf":
            if protoc := sentencepiece_protoc(ctx, work, tag):
                print(message("Using prebuilt protoc {version}", version=tag), flush=True)
                options.append(f"-DSPM_PROTOC_EXECUTABLE={protoc}")
            else:
                print(message("Building {name} {revision}", name="protoc", revision=tag), flush=True)

    # Leave one CPU for the runner on larger machines during heavy C++ builds.
    workers = min(translation_jobs(ctx), max(2, (os.cpu_count() or 2) - 1))
    print(message("Building {name} with up to {jobs} parallel jobs", name="SentencePiece", jobs=workers), flush=True)
    # The training library depends on the core archive. Building just this
    # target leaves out the standalone tools and lets pip reuse both libraries.
    ctx.cmake(project, build, "-DSPM_ENABLE_SHARED=OFF", "-DSPM_ENABLE_LITE=OFF",
              "-DSPM_DISABLE_EMBEDDED_DATA=ON", "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
              "-DFETCHCONTENT_FULLY_DISCONNECTED=ON", f"-DCMAKE_JOB_POOLS=compile_pool={workers}",
              "-DCMAKE_JOB_POOL_COMPILE=compile_pool", *options, target="sentencepiece_train-static")
    ctx.run(sys.executable, "-m", "pip", "install", "--verbose", "--no-deps", "--no-compile",
            "--target", stage / "translation", source)
    verify_translation_extensions(stage / "translation", ctx.arch)


def opencv_version():
    # The fourth component is the packaging revision of the Python wheel.
    return pypi("opencv-python-headless")["info"]["version"].rsplit(".", 1)[0]


def build_menu_opencv(ctx, work, stage, version, site):
    # Current wheels require macOS 15 and there is no upstream FreeBSD wheel.
    # Build a single Python extension with the CPU ONNX reader and image operations.
    source = work / "opencv"
    # FreeBSD discards its general downloads before syncing the component cache.
    prepare_opencv(version, ctx.components / "opencv-source", source)
    build = work / "build"
    ctx.cmake(
        source, build, "-C", ROOT / "tools/menu_opencv.cmake", f"-DPYTHON3_EXECUTABLE={sys.executable}",
        target="opencv_python3", PYTHONPATH=str(ctx.prefix / site),
    )
    extension, = build.rglob("cv2*.so")
    copy(extension, stage / site / extension.name)
    legal = stage / "legal/opencv"
    copy_licenses(source, legal)
    for dependency in ("protobuf", "flatbuffers", "harfbuzz", "zlib", "zlib-ng"):
        copy_licenses(source / "3rdparty" / dependency, legal / dependency)
    (legal / "version.txt").write_text(version + "\n", encoding="utf-8")


def install_vs(ctx, work, stage, archive):
    source = ctx.source(archive["url"], work / "source", archive["digests"]["sha256"])
    # Locate the interpreter adjacent to this R79 installation after moving the app.
    cpp = source / "src/vsscript/vsscript.cpp"
    needle = "readEnvConfig(const std::filesystem::path &vsscriptPath) {"
    code = """
#ifdef __APPLE__
    const auto privateLib = vsscriptPath.parent_path().parent_path().parent_path().parent_path();
    const auto privatePython = privateLib.parent_path() / "bin/python3";
    const auto privateDylib = privateLib / "LIBPYTHON";
    if (std::filesystem::is_regular_file(privatePython) && std::filesystem::is_regular_file(privateDylib))
        return {privatePython, privateDylib};
#endif
""".replace("LIBPYTHON", f"libpython{sys.version_info.major}.{sys.version_info.minor}.dylib")
    original = cpp.read_text()
    if needle not in original:
        raise ValueError("Unexpected R79 Python discovery implementation")
    cpp.write_text(original.replace(needle, needle + code, 1))
    # Apple's floating-point std::to_chars entry points first shipped in 13.3.
    # Boost.Charconv implements the same fixed-format and precision overloads.
    for filename in ("vspipe.cpp", "vsjson.cpp"):
        path = source / "src/vspipe" / filename
        text = path.read_text().replace(
            "#include <charconv>", "#include <charconv>\n#include <boost/charconv.hpp>"
        )
        path.write_text(
            text.replace("std::to_chars(", "boost::charconv::to_chars(").replace(
                "std::chars_format::fixed", "boost::charconv::chars_format::fixed"
            )
        )
    wheels = work / "wheels"
    build_dir = work / "meson"
    try:
        ctx.run(
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-build-isolation",
            "--no-deps",
            "-v",
            f"--config-settings=build-dir={build_dir}",
            "-w",
            wheels,
            source,
            LDFLAGS=ctx.env["LDFLAGS"] + " -lboost_charconv",
        )
    except subprocess.CalledProcessError:
        log = build_dir / "meson-logs/meson-log.txt"
        if log.exists():
            print(log.read_text()[-5000:], file=sys.stderr)
        raise
    (wheel,) = wheels.glob("*.whl")
    ctx.run(
        sys.executable, "-m", "pip", "install", "--no-deps", "--no-compile", "--target", stage / SITE, wheel
    )
    install_vs_sdk(ctx, source, stage)
    executable = stage / "bin/vspipe"
    executable.parent.mkdir(exist_ok=True)
    executable.symlink_to(Path("..") / SITE / "vapoursynth/vspipe")


def install_vs_sdk(ctx, source, stage):
    for header in (source / "include").glob("*.h"):
        copy(header, stage / "include/vapoursynth" / header.name)
    pc = stage / "lib/pkgconfig/vapoursynth.pc"
    pc.parent.mkdir(parents=True, exist_ok=True)
    pc.write_text(
        f"prefix={ctx.prefix}\n"
        "libdir=${prefix}/lib\nincludedir=${prefix}/include/vapoursynth\n"
        "Name: VapourSynth\nDescription: VapourSynth filter SDK\nVersion: 79\nCflags: -I${includedir}\n"
    )


def install_qt(ctx, stage, branch, requirements):
    target = stage / "qt" / branch
    platform = f"macosx_{'11' if branch == '6.6' else '26'}_0_{ctx.arch}"
    ctx.run(
        sys.executable,
        "-m",
        "pip",
        "install",
        "--only-binary=:all:",
        "--disable-pip-version-check",
        "--no-compile",
        "--platform",
        platform,
        "--target",
        target,
        *requirements,
    )
    # Keep the GUI, network and SVG frameworks used by the main window and VSEdit.
    package = target / "PyQt6"
    qt = package / "Qt6"
    modules = {"QtCore", "QtGui", "QtWidgets", "QtNetwork", "QtDBus", "QtSvg", "QtOpenGL", "QtOpenGLWidgets"}
    for path in package.glob("Qt*.abi3.so"):
        if path.name.split(".")[0] not in modules:
            path.unlink()
    for framework in (qt / "lib").glob("*.framework"):
        if framework.stem not in modules:
            shutil.rmtree(framework)
    for path in (qt / "plugins").iterdir():
        if path.is_dir() and path.name not in ("platforms", "imageformats", "iconengines", "styles", "tls"):
            shutil.rmtree(path)
    for name in ("qml", "qsci", "bindings", "uic"):
        directory = (qt if name == "qml" else package) / name
        if directory.is_dir():
            shutil.rmtree(directory)
    for file in (qt / "translations").glob("*.qm"):
        if file.stem not in ("qt_zh_CN", "qtbase_zh_CN", "qt_en", "qtbase_en"):
            file.unlink()
    if not (qt / "plugins/platforms/libqcocoa.dylib").is_file():
        raise ValueError(f"Qt {branch} has no Cocoa platform plugin")


def resolved_wheels(requirements, platform_tag):
    # Pin transitive wheels too. A newer CFFI or SIP build must change the key.
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "wheels.json"
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--dry-run", "--ignore-installed",
                        "--only-binary=:all:", "--disable-pip-version-check", "--platform", platform_tag,
                        "--report", str(report), *requirements], check=True)
        wheels = []
        for item in json.loads(report.read_bytes())["install"]:
            source = item["download_info"]
            sha = source["archive_info"]["hashes"]["sha256"]
            wheels.append(f"{item['metadata']['name']} @ {source['url']}#sha256={sha}")
        return sorted(wheels)


def cutlet_versions():
    return {name: pypi(name)["info"]["version"] for name in CUTLET_PROJECTS}


def build_cutlet(ctx, site, versions):
    # Keep the two native builds independent of each other and of spelling data changes.
    installer = ROOT / "tools/install_cutlet.py"
    recipe = digest(installer)
    groups = {"cutlet": ("cutlet", "jaconv"), "mojimoji": ("mojimoji",), "fugashi": ("fugashi",)}
    for component, projects in groups.items():
        requirements = {name: versions[name] for name in projects}

        def install(_, stage):
            build = translation_build(ctx) if sys.platform == "darwin" else ctx
            options = [option for name, version in requirements.items() for option in (f"--{name}", version)]
            build.run(sys.executable, "-B", installer, "--target", stage / site, "--only", *projects, *options)
            if sys.platform == "darwin" and component != "cutlet":
                verify_translation_extensions(stage / site, ctx.arch)

        ctx.component(component, [requirements, site.as_posix(), recipe], install,
                      recipe=recipe_digest(install), python_abi=component != "cutlet")


def python_releases(arch):
    projects = ("numpy", "soundfile", "pycountry", "pillow", "psutil", "packaging")
    native_requirements = ["opencc==" + pypi("opencc")["info"]["version"]]
    sentencepiece_source = None
    if arch == "x86_64":
        archive = next(a for a in pypi("sentencepiece")["urls"] if a["packagetype"] == "sdist")
        sentencepiece_source = archive["url"] + "#sha256=" + archive["digests"]["sha256"]
    # macOS wheels from cryptography 49 onward are arm64-only.
    crypto = "cryptography<49" if arch == "x86_64" else "cryptography"
    archive = next(a for a in pypi("VapourSynth/79")["urls"] if a["packagetype"] == "sdist")
    sip = "PyQt6-sip==" + pypi("PyQt6-sip")["info"]["version"]
    branches = {
        "6.6": ("6.6.1", "6.6.3"),
        "latest": (pypi("PyQt6")["info"]["version"], pypi("PyQt6-Qt6")["info"]["version"]),
    }
    return {
        "opencv": opencv_version(),
        "native_requirements": native_requirements,
        "cutlet": cutlet_versions(),
        "sentencepiece_source": sentencepiece_source,
        "requirements": resolved_wheels(
            [*(f"{p}=={pypi(p)['info']['version']}" for p in projects), crypto, "mcp>=2"], f"macosx_11_0_{arch}"
        ),
        "vapoursynth": {"url": archive["url"], "digests": {"sha256": archive["digests"]["sha256"]}},
        "qt": {
            branch: resolved_wheels([f"PyQt6=={binding}", f"PyQt6-Qt6=={qt}", sip],
                                   f"macosx_{'11' if branch == '6.6' else '26'}_0_{arch}")
            for branch, (binding, qt) in branches.items()
        },
    }


def previous_opencv_dependencies(ctx, numpy_digest, cached):
    # Old OpenCV archives included the entire Python component key. When only another
    # wheel changed, verify the original NumPy wheel in the matching Python archive.
    current = [ctx.previous_keys["python"]]
    if cached(current) or not numpy_digest:
        return current
    for archive in ctx.components.glob("python-*.tar.gz"):
        keys = [archive.name.removeprefix("python-").removesuffix(".tar.gz")]
        if not cached(keys):
            continue
        try:
            if archive.with_suffix(".sha256").read_text().strip() != digest(archive):
                continue
            with tarfile.open(archive) as runtime:
                for member in runtime:
                    if not member.name.endswith("/direct_url.json") or not member.isfile():
                        continue
                    package = Path(member.name).parent
                    if package.parent != SITE or not package.match("numpy-*.dist-info"):
                        continue
                    record = json.load(runtime.extractfile(member))
                    if record["archive_info"]["hashes"]["sha256"] == numpy_digest:
                        return keys
                    break
        except (OSError, EOFError, ValueError, KeyError, TypeError, tarfile.TarError, zlib.error):
            continue
    return current


def build_python(ctx, versions):
    ctx.python_requirements = versions["requirements"]
    ctx.component(
        "python",
        [sys.version, ctx.python_requirements],
        lambda w, s: install_python(ctx, s),
        scope="python",
        recipe=recipe_digest(install_python),
    )
    if native := versions.get("native_requirements"):
        ctx.component("opencc", native, lambda _, stage: install_opencc(ctx, stage, native),
                      recipe=recipe_digest(install_opencc), python_abi=True)
    if cutlet := versions.get("cutlet"):
        build_cutlet(ctx, SITE, cutlet)
    if sentencepiece := versions.get("sentencepiece_source"):
        from tools.translation_assets import engine_version, published_digest, published_engine

        ctx.engine_version = engine_version(ctx, "sentencepiece", sentencepiece.split("#sha256=")[-1])

        def build_sentencepiece(work, stage):
            if checksum := published_digest(ctx.engine_version):
                published_engine(ctx, checksum, stage / "translation")
                verify_translation_extensions(stage / "translation", ctx.arch)
            else:
                install_sentencepiece(ctx, work, stage, sentencepiece)

        ctx.component("sentencepiece", sentencepiece, build_sentencepiece,
                      recipe=recipe_digest(install_sentencepiece), python_abi=True)
    # The binding uses Python's ABI and NumPy headers, independent of the other runtime wheels.
    numpy_digest = next((wheel.rpartition("#sha256=")[2] for wheel in ctx.python_requirements
                         if wheel.partition(" @ ")[0].casefold() == "numpy"), None)
    opencv_recipe = recipe_digest(build_menu_opencv)
    ctx.component(
        "opencv", [versions["opencv"], digest(ROOT / "tools/menu_opencv.cmake")],
        lambda work, stage: build_menu_opencv(ctx, work, stage, versions["opencv"], SITE),
        recipe=[opencv_recipe, numpy_digest], python_abi=True,
        previous_recipe=opencv_recipe,
        previous_dependencies=lambda cached: previous_opencv_dependencies(ctx, numpy_digest, cached),
    )
    ass_builder = ROOT / "tools/build_ass_extension.py"
    ctx.component(
        "ass-extension",
        [digest(path) for path in (ass_builder, *ASS_EXTENSION_SOURCES)],
        lambda _, stage: ctx.run(sys.executable, "-B", ass_builder, "--output", stage / SITE),
        scope="python",
        build_tools=("setuptools",),
        python_abi=True,
    )
    archive = versions["vapoursynth"]
    ctx.component(
        "vapoursynth",
        archive["digests"]["sha256"],
        lambda w, s: install_vs(ctx, w, s, archive),
        recipe=recipe_digest(install_vs),
        packages=("zimg", "libboost-devel", "pkg-config"),
        build_tools=("Cython", "meson", "meson-python", "ninja"), python_abi=True,
    )
    for branch, packages in versions["qt"].items():
        ctx.component(
            f"qt-{branch}",
            packages,
            lambda w, s: install_qt(ctx, s, branch, packages),
            recipe=recipe_digest(install_qt),
            scope="download",
        )

    # Native filters consume the headers and pkg-config file from this source release.
    return archive["digests"]["sha256"], recipe_digest(install_vs_sdk)
