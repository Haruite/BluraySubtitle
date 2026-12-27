"""Build the native tools that need features beyond the default FreeBSD packages."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

from tools.lsmash_ffmpeg_compat import adapt_sources
from tools.vs_placebo_compat import guard_placebo_context
from tools.vapoursynth_mvc import mvc_component
from tools.macos_build_support import Build, copy, copy_licenses, digest, download, fingerprint, message, output, recipe_digest
from tools.macos_media import autoconf_flags, build_tsmuxer, github
from tools.macos_python_runtime import build_cutlet, build_menu_opencv, cutlet_versions, opencv_version, pypi
from tools.mpv.install import UOSC_DIR, UOSC_FONTS
from tools.mpv.vapoursynth.rife_assets import RIFE_LIBRARY, RIFE_MODEL_DIR
from tools.translation_assets import engine_version, published_digest, published_engine
from tools.vapoursynth_plugin_releases import LEGACY_SOURCE_KEYS, R79_PLUGIN_NAMESPACES, SOURCES, PluginRelease, prepare_bestsource, resolve_releases


ROOT = Path(__file__).resolve().parents[1]
LOCAL = Path("/usr/local")
PYTHON_VERSION = f"{sys.version_info.major}.{sys.version_info.minor}"
PYTHON_SITE = Path("lib") / f"python{PYTHON_VERSION}" / "site-packages"
VAPOURSYNTH_VERSION = "79"
PLUGIN_NAMESPACES = R79_PLUGIN_NAMESPACES | {"ccd": "ccd", "bm3d": "bm3d", "rife": "rife"}
SOURCE_TOOLS = {
    "vsedit": ("YomikoR/VapourSynth-Editor", r"(R\d+-mod-[\d.]+)"),
    "hdr10plus_tool": ("quietvoid/hdr10plus_tool", r"(v?\d+(?:\.\d+)+)"),
    "fdkaac": ("nu774/fdkaac", r"(v?\d+(?:\.\d+)+)"),
    "mpv": ("mpv-player/mpv", r"(v\d+(?:\.\d+)+)"),
    "uosc": ("tomasklaen/uosc", r"(\d+(?:\.\d+)+)"),
}


class FreeBSDBuild(Build):
    def __init__(self, cache: Path):
        self.cache = cache
        self.arch = "amd64"
        self.flags = "-march=x86-64-v2"
        self.jobs = str(os.cpu_count() or 1)
        self.prefix = cache / "native"
        self.deps = LOCAL
        self.components = cache / "components"
        self.components.mkdir(exist_ok=True)
        self.downloads = cache / "downloads"
        self.expected = None
        self.restore = self.planning = False
        self.built = {}
        self.python_abi = sys.version
        self.system_packages = dict(line.split("\t")[:2] for line in output("pkg", "query", "%n\t%v").splitlines())
        self.version = output("uname", "-r").split("-", 1)[0]
        compiler = output("/usr/bin/cc", "--version").splitlines()[0]
        self.identities = {"native": (self.version, compiler, self.flags, str(self.prefix))}
        self.env = dict(
            os.environ,
            PATH=os.pathsep.join((str(self.prefix / "bin"), str(LOCAL / "bin"), os.environ["PATH"])),
            CFLAGS=self.flags,
            CXXFLAGS=self.flags,
            CPPFLAGS=f"-I{self.prefix}/include -I{LOCAL}/include",
            LDFLAGS=f"-L{self.prefix}/lib -L{LOCAL}/lib -Wl,-rpath,{self.prefix}/lib",
            PKG_CONFIG_PATH=f"{self.prefix}/lib/pkgconfig:{LOCAL}/libdata/pkgconfig:{LOCAL}/lib/pkgconfig",
            CMAKE_PREFIX_PATH=f"{self.prefix}:{LOCAL}",
            CMAKE_POLICY_VERSION_MINIMUM="3.10",
            CARGO_HOME=str(cache / "cargo"),
            GOMODCACHE=str(cache / "go-mod"),
            GOCACHE=str(cache / "go-build"),
            PIP_CACHE_DIR=str(cache / "pip"),
            CCACHE_DIR=str(cache / "ccache"),
            CCACHE_BASEDIR=str(cache),
            CCACHE_MAXSIZE=os.environ.get("CCACHE_MAXSIZE", "1G"),
            CCACHE_COMPILERCHECK="content",
        )

    def conda_inputs(self, packages):
        return {name: self.system_packages.get(name) for name in packages}

    def git_source(self, repo, tag, destination, *, revision="", submodules=(), sparse=(), keep_git=True):
        identity = fingerprint([repo, tag, revision, submodules, sparse])
        if not keep_git:
            identity += "-source"
        cache = self.downloads / "git"
        archive = cache / f"{identity}.tar.gz"
        receipt = cache / f"{identity}.sha256"
        if archive.is_file() and receipt.is_file() and digest(archive).encode() == receipt.read_bytes().strip():
            try:
                with tarfile.open(archive) as snapshot:
                    snapshot.extractall(destination, filter="data")
                return
            except (tarfile.TarError, gzip.BadGzipFile, EOFError):
                if destination.exists():
                    shutil.rmtree(destination)

        # Git can otherwise repack submodule objects while tar is reading them.
        git = ("git", "-c", "maintenance.auto=false", "-c", "gc.auto=0")
        options = ("--filter=blob:none", "--sparse") if sparse else ()
        self.run(*git, "clone", "--depth=1", *options, "--branch", tag, repo, destination)
        if revision and output("git", "rev-parse", f"refs/tags/{tag}", cwd=destination) != revision:
            raise ValueError(f"The tag {tag} changed while checking out {repo}")
        if sparse:
            self.run(*git, "sparse-checkout", "set", *sparse, cwd=destination)
        if submodules:
            self.run(*git, "submodule", "update", "--init", "--recursive", "--depth=1", *submodules, cwd=destination)

        # libplacebo uses Git metadata to identify its build version.
        def include(entry):
            if keep_git or Path(entry.name).name != ".git":
                return entry
            return None

        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as pending:
            staged = Path(pending) / "source.tar.gz"
            with tarfile.open(staged, "w:gz", compresslevel=2) as snapshot:
                snapshot.add(destination, arcname=".", filter=include)
            checksum = staged.with_suffix(".sha256")
            checksum.write_text(digest(staged) + "\n")
            staged.replace(archive)
            checksum.replace(receipt)

    def cmake(self, source, build, *args, target=None, **environment):
        self.run("cmake", "-S", source, "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                 "-DCMAKE_C_COMPILER_LAUNCHER=ccache", "-DCMAKE_CXX_COMPILER_LAUNCHER=ccache",
                 f"-DCMAKE_INSTALL_PREFIX={self.prefix}", *args, **environment)
        self.run("cmake", "--build", build, "--parallel", self.jobs, *(["--target", target] if target else []))

    def meson(self, source, build, *options, **environment):
        self.run("meson", "setup", build, source, "--buildtype=release", "-Db_lto=false",
                 f"--prefix={self.prefix}", *options, CC="ccache cc", CXX="ccache c++", **environment)
        self.run("meson", "compile", "-C", build, "-j", self.jobs)


def build_vapoursynth(ctx, work, stage, archive):
    source = ctx.source(archive["url"], work / "source", archive["digests"]["sha256"])
    memory = source / "src/core/memoryuse.cpp"
    memory.write_text(memory.read_text().replace("#elif defined(VS_TARGET_OS_DARWIN)", "#elif defined(__FreeBSD__)")
                      .replace('"hw.memsize"', '"hw.physmem"'))
    cpp = source / "src/vsscript/vsscript.cpp"
    text = cpp.read_text()
    marker = "readEnvConfig(const std::filesystem::path &vsscriptPath) {"
    if text.count(marker) != 1:
        raise ValueError("Unexpected VapourSynth interpreter discovery")
    # VSPipe and mpv must embed the interpreter from the relocated package.
    patch = f"""
    const auto privateLib = vsscriptPath.parent_path().parent_path().parent_path().parent_path();
    const auto privatePython = privateLib.parent_path() / "bin/python3";
    const auto privateLibrary = privateLib / "{sysconfig.get_config_var('INSTSONAME')}";
    if (std::filesystem::is_regular_file(privatePython) && std::filesystem::is_regular_file(privateLibrary))
        return {{privatePython, privateLibrary}};
"""
    cpp.write_text(text.replace(marker, marker + patch))
    build = work / "build"
    # The PyPI source archive includes the pinned subprojects used by its release wheels.
    ctx.run(sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-v",
            "-Cbuild-dir=" + str(build), "-w", work / "wheel", source, CC="ccache cc", CXX="ccache c++")
    wheel, = (work / "wheel").glob("*.whl")
    ctx.run(sys.executable, "-m", "pip", "install", "--no-deps", "--no-compile", "--target", stage / PYTHON_SITE, wheel)
    installed = stage / PYTHON_SITE / "vapoursynth"
    if not (installed / "libvapoursynth.so").exists():
        library, = installed.glob("libvapoursynth.so.*")
        (installed / "libvapoursynth.so").symlink_to(library.name)
    for header in (source / "include").glob("*.h"):
        copy(header, stage / "include/vapoursynth" / header.name)
    copy_licenses(source, stage / "legal/vapoursynth")
    library = ctx.prefix / PYTHON_SITE / "vapoursynth"
    pc = stage / "lib/pkgconfig"
    pc.mkdir(parents=True)
    common = f"libdir={library}\nincludedir={ctx.prefix}/include/vapoursynth\n"
    for name, link in (("vapoursynth", "vapoursynth"), ("vapoursynth-script", "vsscript")):
        (pc / (name + ".pc")).write_text(common + f"Name: {name}\nDescription: VapourSynth SDK\n"
                                         f"Version: {VAPOURSYNTH_VERSION}\n"
                                         f"Cflags: -I${{includedir}}\nLibs: -L${{libdir}} -l{link}\n")


def build_vsedit(ctx, source, stage):
    project = source / "pro/vsedit"
    pro = project / "vsedit.pro"
    pro.write_text(pro.read_text().replace(', "x86_64")', ', "amd64|x86_64")'))
    console = source / "common-src/win32_console.cpp"
    console.write_text(re.sub(r"(?m)^#pragma comment \(lib, .*\)\n", "", console.read_text()))
    qmake = next(path for path in (LOCAL / "lib/qt6/bin/qmake", LOCAL / "bin/qmake6") if path.is_file())
    ctx.run(qmake, "vsedit.pro", "CONFIG+=release", "QMAKE_CXX=ccache c++", f"QMAKE_CXXFLAGS+={ctx.flags}",
            "-after", "TARGET=vsedit", cwd=project,
            VS_INCLUDE_PATH=str(ctx.prefix / "include/vapoursynth"))
    ctx.run("gmake", "-j" + ctx.jobs, cwd=project)
    executable, = (path for path in source.rglob("vsedit") if path.is_file() and os.access(path, os.X_OK))
    copy(executable, stage / "bin/vsedit")


def build_freebsd_tsmuxer(ctx, source, work, stage, commit):
    renderer = source / "tsMuxer/osdep/textSubtitlesRenderFT.cpp"
    text = renderer.read_text()
    marker = "#elif defined(__NetBSD__)"
    if "defined(__FreeBSD__)" not in text:
        text = text.replace(marker, '#elif defined(__FreeBSD__)\nconst static char FONT_ROOT[] = "/usr/local/share/fonts/";\n' + marker)
        renderer.write_text(text)
    build_tsmuxer("tsmuxer", ctx, source, work, stage, commit)


def build_mpv(ctx, source, work, stage, placebo):
    tag, url = placebo
    renderer = source / "subprojects/libplacebo"
    renderer.parent.mkdir(exist_ok=True)
    submodules = ("glad", "jinja", "markupsafe", "Vulkan-Headers", "fast_float")
    ctx.git_source("https://github.com/haasn/libplacebo.git", tag, renderer, revision=url.rsplit("/", 1)[1],
                   submodules=tuple(f"3rdparty/{name}" for name in submodules))
    build = work / "build"
    ctx.meson(source, build, "-Dlibbluray=enabled", "-Dvapoursynth=enabled", "-Dlua=luajit",
              "-Dlibmpv=false", "-Dmanpage-build=disabled", "-Dvulkan=enabled",
              "-Dx11=enabled", "-Dwayland=enabled", "-Doss-audio=enabled", "-Ddvbin=disabled",
              "-Ddvdnav=enabled", "-Dgl=enabled", "-Dshaderc=disabled", "--force-fallback-for=libplacebo",
              "-Dlibplacebo:vulkan=enabled", "-Dlibplacebo:opengl=enabled", "-Dlibplacebo:shaderc=enabled",
              LDFLAGS=ctx.env["LDFLAGS"] + " -Wl,--exclude-libs,libplacebo.a")
    copy(build / "mpv", stage / "bin/mpv")
    legal = stage / "legal/libplacebo-mpv"
    copy_licenses(renderer, legal)
    for name in submodules:
        copy_licenses(renderer / "3rdparty" / name, legal / name)


def build_uosc(ctx, source, stage, tag):
    assets = stage / "mpv"
    uosc = assets / UOSC_DIR
    shutil.copytree(source / "src/uosc", uosc, ignore=shutil.ignore_patterns("bin"))
    fonts = assets / "fonts"
    fonts.mkdir()
    url = f"https://github.com/tomasklaen/uosc/releases/download/{tag}/uosc.zip"
    with ZipFile(download(url, ctx.downloads)) as release:
        for name in UOSC_FONTS:
            (fonts / name).write_bytes(release.read(f"fonts/{name}"))
    binary = uosc / "bin/ziggy-freebsd"
    binary.parent.mkdir()
    environment = dict(ctx.env, CGO_ENABLED="0", GOAMD64="v2", GOTOOLCHAIN="local")
    # The release archive can sit inside the application's Git checkout.
    subprocess.run(
        ["go", "build", "-buildvcs=false", "-trimpath", "-ldflags=-s -w", "-o", binary, "./src/ziggy"],
        cwd=source, env=environment, check=True,
    )
    license_root = stage / "legal/uosc"
    copy_licenses(Path(output("go", "env", "GOROOT")), license_root / "go")
    modules = subprocess.check_output(
        ["go", "list", "-buildvcs=false", "-deps", "-f",
         '{{with .Module}}{{if not .Main}}{{.Path}}{{"\t"}}{{.Dir}}{{end}}{{end}}', "./src/ziggy"],
        cwd=source, env=environment, text=True,
    )
    for module in sorted(set(modules.splitlines()) - {""}):
        path, directory = module.split("\t")
        copy_licenses(Path(directory), license_root / "go-modules" / path)


def build_fdkaac(ctx, source, stage):
    if not (source / "configure").is_file():
        ctx.run("autoreconf", "-fiv", cwd=source)
    ctx.run("sh", "configure", f"--prefix={ctx.prefix}", *autoconf_flags(ctx), cwd=source)
    ctx.run("gmake", "-j" + ctx.jobs, cwd=source)
    copy(source / "fdkaac", stage / "bin/fdkaac")


def build_hdr10plus(ctx, source, stage):
    ctx.run("cargo", "build", "--locked", "--release", "--bin", "hdr10plus_tool", cwd=source,
            RUSTFLAGS="-Ctarget-cpu=x86-64-v2", CARGO_BUILD_JOBS=ctx.jobs)
    copy(source / "target/release/hdr10plus_tool", stage / "bin/hdr10plus_tool")


def build_translation(ctx, work, stage, versions):
    # There is no FreeBSD wheel for CTranslate2. Build its CPU backend with the Ports BLAS.
    source = work / "ctranslate2"
    build = work / "build"
    ctx.git_source("https://github.com/OpenNMT/CTranslate2.git", "v" + versions["ctranslate2"], source,
                   submodules=("third_party/spdlog", "third_party/cpu_features"), keep_git=False)
    ctx.cmake(source, build, "-DBUILD_CLI=OFF", "-DWITH_MKL=OFF", "-DWITH_OPENBLAS=ON",
              "-DOPENMP_RUNTIME=NONE", "-DCMAKE_INSTALL_LIBDIR=lib")
    ctx.run("cmake", "--install", build, "--prefix", stage)
    install = (sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-compile",
               "--target", stage / "translation")
    ctx.run(*install, "--no-deps", source / "python", "argos-translate-lt==" + versions["argos-translate-lt"],
            CTRANSLATE2_ROOT=str(stage), CMAKE_BUILD_PARALLEL_LEVEL=ctx.jobs)
    ctx.run(*install, "sacremoses==" + versions["sacremoses"], "pyyaml>=5.3,<7")
    copy_licenses(source, stage / "legal/ctranslate2")


def install_translation(ctx, work, stage, versions):
    checksum = published_digest(ctx.engine_version)
    if not checksum:
        build_translation(ctx, work, stage, versions)
        return
    # Restore only the compiled component and pip packages. The runtime
    # assembler supplies matching Ports libraries and their license notices.
    site = work / "engine"
    published_engine(ctx, checksum, site)
    if not (site / "lib/libctranslate2.so").is_file() or not any((site / "ctranslate2").glob("_ext.*.so")):
        raise ValueError(message("Invalid component cache {path}.", path=site))
    shutil.copytree(site, stage / "translation", ignore=shutil.ignore_patterns("lib", "sentencepiece"))
    for library in (site / "lib").glob("libctranslate2.so*"):
        copy(library, stage / "lib" / library.name)
    source = ctx.source("https://codeload.github.com/OpenNMT/CTranslate2/tar.gz/v" + versions["ctranslate2"],
                        work / "source")
    copy_licenses(source, stage / "legal/ctranslate2")


def install_mcp(ctx, stage, version):
    ctx.run(sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-compile",
            "--target", stage / "mcp", f"mcp=={version}")


def translation_release(project):
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version
    from src.core.translation_engine import COMPONENT_REQUIREMENTS

    versions = pypi(project)["releases"]
    supported = SpecifierSet(COMPONENT_REQUIREMENTS.get(project, ""))
    return max((version for version in supported.filter(versions, prereleases=False)
                if any(not file.get("yanked") for file in versions[version])), key=Version)


def build_source_tools(ctx, tsmuxer):
    tools = {"tsmuxer": tsmuxer}
    with ThreadPoolExecutor(max_workers=8) as pool:
        renderer = pool.submit(github, "haasn/libplacebo", r"(v\d+(?:\.\d+)+)")
        tools.update(zip(SOURCE_TOOLS, pool.map(lambda pair: github(*pair), SOURCE_TOOLS.values()), strict=True))
        rife_source = SOURCES["rife"]
        rife = pool.submit(github, rife_source.repository, f"({rife_source.stable_tags})")
        names = [LEGACY_SOURCE_KEYS.get(name, name) for name in PLUGIN_NAMESPACES if name != "rife"]
        filters = pool.submit(resolve_releases, [*names, "edge264"])
        metadata = pypi("VapourSynth")
        mcp_version = pypi("mcp")["info"]["version"]
        opencc = translation_release("opencc")
        cutlet = cutlet_versions()
        translation = {name: translation_release(name) for name in ("ctranslate2", "argos-translate-lt", "sacremoses")}
        archive, = (asset for asset in metadata["releases"][VAPOURSYNTH_VERSION] if asset["packagetype"] == "sdist")
        releases = filters.result()
        releases["rife"] = PluginRelease(*rife.result())
        placebo = renderer.result()
    opencv = opencv_version()
    ctx.component("opencv", [opencv, digest(ROOT / "tools/menu_opencv.cmake")],
                  lambda work, stage: build_menu_opencv(ctx, work, stage, opencv, PYTHON_SITE),
                  recipe=recipe_digest(build_menu_opencv),
                  packages=("cmake-core", "ninja", "py" + PYTHON_VERSION.replace(".", "") + "-numpy"),
                  python_abi=True)
    installer = ROOT / "tools/install_native_opencc.py"
    ctx.component("opencc", [opencc, digest(installer)],
                  lambda _, stage: ctx.run(sys.executable, "-B", installer, opencc, "--jobs", ctx.jobs,
                                           "--target", stage / "opencc"),
                  packages=("cmake-core",), python_abi=True)
    build_cutlet(ctx, Path("cutlet"), cutlet)
    ctx.engine_version = engine_version(ctx, "core", translation)
    ctx.component("translation", translation, lambda work, stage: install_translation(ctx, work, stage, translation),
                  recipe=recipe_digest(build_translation), packages=("cmake-core", "ninja", "openblas"), python_abi=True)
    ctx.component("mcp", mcp_version, lambda _, stage: install_mcp(ctx, stage, mcp_version),
                  recipe=recipe_digest(install_mcp), packages=("rust",), python_abi=True)
    ctx.component("vapoursynth", [VAPOURSYNTH_VERSION, archive["digests"]["sha256"]],
                  lambda work, stage: build_vapoursynth(ctx, work, stage, archive),
                  recipe=recipe_digest(build_vapoursynth), packages=("meson", "ninja", "zimg"), python_abi=True)
    versions = {"vapoursynth": [f"R{VAPOURSYNTH_VERSION}", "https://github.com/vapoursynth/vapoursynth"],
                "libplacebo-mpv": placebo}
    builders = {"tsmuxer": build_freebsd_tsmuxer, "vsedit": build_vsedit, "mpv": build_mpv,
                "fdkaac": build_fdkaac, "hdr10plus_tool": build_hdr10plus, "uosc": build_uosc}
    for name, (tag, url) in tools.items():
        builder = builders[name]

        def install(work, stage):
            source = ctx.source(url, work / "source")
            if name == "mpv":
                builder(ctx, source, work, stage, placebo)
            elif name == "tsmuxer":
                builder(ctx, source, work, stage, tag)
            elif name == "uosc":
                builder(ctx, source, stage, tag)
            else:
                builder(ctx, source, stage)
            copy_licenses(source, stage / "legal" / name)

        packages = {"mpv": ("ffmpeg", "libbluray", "libdvdnav", "libass", "libplacebo", "luajit", "vulkan-loader",
                            "wayland", "wayland-protocols", "libXpresent", "mesa-libs"),
                    "vsedit": ("qt6-base", "qt6-multimedia", "qt6-websockets"),
                    "tsmuxer": ("cmake-core", "ninja", "freetype2"),
                    "fdkaac": ("fdk-aac",),
                    "hdr10plus_tool": ("rust",),
                    "uosc": ("go",)}[name]
        dependencies = ("vapoursynth",) if name in {"mpv", "vsedit"} else ()
        inputs = [tag, url, *placebo] if name == "mpv" else [tag, url]
        helpers = (build_tsmuxer,) if name == "tsmuxer" else ()
        ctx.component(name, inputs, install, dependencies=dependencies,
                      recipe=recipe_digest(install, builder, FreeBSDBuild.cmake, FreeBSDBuild.meson, copy_licenses, *helpers),
                      packages=packages)
        versions[name] = [tag, url]
    build_filters(ctx, releases)
    versions.update({"vs-" + name: [release.ref, release.source_url] for name, release in releases.items()})
    return versions


def make_filter(ctx, source, files, target, *flags, cpp=True):
    ctx.run("ccache", "c++" if cpp else "cc", "-shared", "-fPIC", "-O3", ctx.flags,
            *(["-std=c++17"] if cpp else []), f"-I{ctx.prefix}/include/vapoursynth", f"-I{ctx.prefix}/include", "-I/usr/local/include",
            *flags, *files, "-o", target, cwd=source)


def build_zsmooth(ctx, source, stage):
    match = re.search(r'\.minimum_zig_version\s*=\s*"([\d.]+)"', (source / "build.zig.zon").read_text())
    if match is None:
        raise ValueError("zsmooth does not declare its Zig toolchain version")
    system_zig = shutil.which("zig" + match[1].rsplit(".", 1)[0].replace(".", "")) or shutil.which("zig")
    zig = ctx.cache / ("zig-" + match[1])
    if system_zig and output(system_zig, "version") == match[1]:
        compiler = system_zig
    else:
        compiler = zig / "zig"
    if not Path(compiler).is_file():
        with urlopen("https://ziglang.org/download/index.json", timeout=30) as response:
            release = json.load(response)[match[1]]["x86_64-freebsd"]
        with tempfile.TemporaryDirectory(dir=ctx.cache) as pending:
            sources = ctx.source(release["tarball"], Path(pending) / "zig", release["shasum"])
            sources.rename(zig)
    build = source / "build.zig"
    text, declarations = re.subn(r'(?ms)^    const fftw_dep = b\.dependency\("fftw", \.\{.*?^    \}\);\n',
                                  "", build.read_text(), count=1)
    link = 'root_module.linkLibrary(fftw_dep.artifact("fftw3f"));'
    if declarations != 1 or text.count(link) != 1:
        raise ValueError("Unexpected zsmooth FFTW build dependency")
    build.write_text(text.replace(link, '''root_module.addLibraryPath(.{ .cwd_relative = "/usr/local/lib" });
    root_module.linkSystemLibrary("fftw3f_threads", .{});
    root_module.linkSystemLibrary("fftw3f", .{});'''))
    ctx.run(compiler, "build", "-Doptimize=ReleaseFast", "-Dtarget=x86_64-freebsd", "-Dcpu=baseline",
            "-j" + ctx.jobs, cwd=source, ZIG_GLOBAL_CACHE_DIR=str(ctx.cache / "zig-cache"))
    library = stage / "libzsmooth.so"
    copy(source / "zig-out/lib/libzsmooth.so", library)
    ctx.run("brandelf", "-t", "FreeBSD", library)


def build_rife(ctx, work, stage, release):
    source = work / "source"
    # Use the ncnn and glslang submodules selected by the RIFE release.
    ctx.git_source(SOURCES["rife"].url + ".git", release.ref, source, revision=release.source_url.rsplit("/", 1)[1],
                   submodules=("subprojects/ncnn",), sparse=("RIFE", RIFE_MODEL_DIR, "subprojects"))
    build = work / "build"
    ctx.meson(source, build, "-Duse_system_ncnn=false", PYTHONPATH=str(ctx.prefix / PYTHON_SITE))
    copy(build / "librife.so", stage / RIFE_LIBRARY)
    shutil.copytree(source / RIFE_MODEL_DIR, stage / RIFE_MODEL_DIR)
    legal = stage.parent / "legal/vs-rife"
    ncnn = source / "subprojects/ncnn"
    copy_licenses(source, legal)
    copy_licenses(ncnn, legal / "ncnn")
    copy_licenses(ncnn / "glslang", legal / "glslang")


def build_filters(ctx, releases):
    direct_filters = {
        "bilateral": ("libbilateral.so", ("source", "*.cpp")),
        "sangnom": ("libsangnommod.so", ("src", "sangnom.cpp")),
        "removegrain": ("libremovegrain.so", ("src", "*.cpp")),
        "vivtc": ("libvivtc.so", ("src", "vivtc.c")),
    }
    sdk = str(ctx.prefix / PYTHON_SITE)
    if "mvc" in releases:
        mvc_component(ctx, releases, mac=False)
    for name, release in releases.items():
        if name in ("mvc", "edge264"):
            continue

        def install(work, stage):
            plugins = stage / "plugins"
            plugins.mkdir()
            if name == "rife":
                build_rife(ctx, work, plugins, release)
                return
            source = ctx.source(release.source_url, work / "source", release.sha256)
            copy_licenses(source, stage / "legal" / ("vs-" + name))
            build = work / "build"
            if name in direct_filters:
                filename, (parent, glob) = direct_filters[name]
                make_filter(ctx, source, sorted((source / parent).glob(glob)), plugins / filename,
                            "-Iinclude", cpp=name != "vivtc")
            elif name == "legacy-filters":
                make_filter(ctx, source, ["src/filters/eedi3/eedi3.c"], plugins / "libeedi3.so", "-Iinclude", cpp=False)
                make_filter(ctx, source, ["src/filters/misc/miscfilters.cpp"], plugins / "libmiscfilters.so",
                            "-Iinclude", "-I.", "-DVS_TARGET_CPU_X86")
            elif name == "znedi3":
                ctx.run("gmake", "-j" + ctx.jobs, "X86=1", "X86_AVX512=1", cwd=source)
                copy(source / "vsznedi3.so", plugins / "znedi3.so")
                copy(source / "nnedi3_weights.bin", plugins / "nnedi3_weights.bin")
            elif name == "fmtconv":
                location = source / "build/unix" if (source / "build/unix/autogen.sh").is_file() else source
                ctx.run("sh", "autogen.sh", cwd=location)
                # FreeBSD's amd64 name does not select the x86 objects in this configure script.
                ctx.run("sh", "configure", f"--build=x86_64-unknown-freebsd{ctx.version}",
                        f"--prefix={ctx.prefix}", cwd=location, CC="ccache cc", CXX="ccache c++")
                ctx.run("gmake", "-j" + ctx.jobs, cwd=location)
                copy(next(path for path in location.rglob("libfmtconv.so*") if path.is_file()), plugins / "libfmtconv.so")
            elif name == "zsmooth":
                build_zsmooth(ctx, source, plugins)
            elif name in {"assrender", "nlm_ispc"}:
                options = ()
                if name == "nlm_ispc":
                    options = ("-DCMAKE_DISABLE_FIND_PACKAGE_Git=ON", f"-DVCS_TAG={release.ref}",
                               "-DCMAKE_ISPC_INSTRUCTION_SETS=sse2-i32x4;avx2-i32x8")
                ctx.cmake(source, build, *options)
                shared = "libvsnlm_ispc.so" if name == "nlm_ispc" else "libassrender.so"
                copy(next(build.rglob(shared)), plugins / shared)
            else:
                if name == "bestsource":
                    prepare_bestsource(source)
                if name == "lsmas":
                    version = subprocess.check_output(["pkg-config", "--modversion", "libavcodec"], env=ctx.env, text=True)
                    adapt_sources(source, int(version.split(".")[0]))
                    source = source / "VapourSynth"
                if name == "eedi3m":
                    header = source / "EEDI3/EEDI3.h"
                    header.write_text("#include <cmath>\n" + header.read_text())
                flags = ctx.env["LDFLAGS"] + (" -lfftw3f_threads" if name == "dfttest" else "")
                ctx.meson(source, build, PYTHONPATH=sdk, LDFLAGS=flags)
                shared, = (path for path in build.glob("*.so") if path.is_file())
                copy(shared, plugins / shared.name)

        packages = {"bestsource": ("ffmpeg", "xxhash"), "lsmas": ("ffmpeg", "l-smash", "xxhash"), "assrender": ("libass",),
                    "nlm_ispc": ("ispc",), "dfttest": ("fftw3-float",), "mvtools": ("fftw3-float",),
                    "eedi3m": ("fftw3-float",), "placebo": ("libplacebo", "shaderc", "vulkan-headers"),
                    "zsmooth": ("fftw3-float", "zig015"),
                    "rife": ("vulkan-headers", "vulkan-loader")}.get(name, ())
        builders = {"bestsource": prepare_bestsource, "rife": build_rife, "zsmooth": build_zsmooth, "lsmas": adapt_sources}
        builder = builders.get(name, make_filter)
        recipe = [recipe_digest(install, builder, FreeBSDBuild.cmake, FreeBSDBuild.meson), direct_filters.get(name)]
        if name == "placebo":
            # Keep the Vulkan patch out of the shared recipe for all other filters.
            def install_placebo(work, stage):
                source = ctx.source(release.source_url, work / "source", release.sha256)
                copy_licenses(source, stage / "legal/vs-placebo")
                guard_placebo_context(source)
                ctx.meson(source, work / "build", PYTHONPATH=sdk)
                copy(work / "build/libvs_placebo.so", stage / "plugins/libvs_placebo.so")

            install = install_placebo
            recipe = [recipe_digest(install, guard_placebo_context, FreeBSDBuild.meson)]
        if name == "rife":
            recipe.extend((RIFE_LIBRARY, RIFE_MODEL_DIR))
        ctx.component("vs-" + name, [release.ref, release.source_url, release.sha256], install, recipe=recipe,
                      dependencies=("vapoursynth",), packages=packages)
