"""Build the media toolchain with the deployment target of the compatibility Qt."""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from tools.macos_build_support import Build, copy, copy_licenses, digest, download, output, recipe_digest
from tools.macos_macho import inspect_macho
from tools.mkvtoolnix_source import latest_mkvtoolnix_version
from tools.mpv.portable import build_uosc
from tools.vapoursynth_plugin_releases import SOURCES, latest_tag


GPU_CAPABILITIES_SOURCE = Path(__file__).with_name("gpu_encode_capabilities.cpp")


def tags(repo, pattern):
    lines = output("git", "ls-remote", "--refs", "--tags", repo)
    entries = [
        (m.group(1), line.split()[0])
        for line in lines.splitlines()
        if (m := re.fullmatch(pattern, line.partition("refs/tags/")[2]))
    ]
    if not entries:
        raise ValueError(f"No stable release tag found in {repo}")
    return max(entries, key=lambda x: tuple(map(int, re.findall(r"\d+", x[0]))))


def tsmuxer_source(commit=None):
    repo = "Haruite/tsMuxer"
    if commit is None:
        ref = output("git", "ls-remote", "--exit-code", f"https://github.com/{repo}.git", "refs/heads/master")
        commit, branch = ref.split()
        if branch != "refs/heads/master":
            raise ValueError(f"Unexpected branch for {repo}: {branch}")
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError(f"Invalid master revision for {repo}")
    return commit, f"https://codeload.github.com/{repo}/tar.gz/{commit}"


def github(repo, pattern=r"([vV]?\d+(?:\.\d+)+)"):
    tag, commit = tags(f"https://github.com/{repo}.git", pattern)
    return tag, f"https://codeload.github.com/{repo}/tar.gz/{commit}"


def releases(arch):
    from concurrent.futures import ThreadPoolExecutor

    jobs = {
        "lsmash": lambda: github("l-smash/l-smash", r"(v?2(?:\.\d+)+)"),
        "x265": lambda: github("Multicorewareinc/x265"),
        "svt-av1": lambda: github("AOMediaCodec/SVT-AV1", r"(v\d+(?:\.\d+)+)"),
        "fdk-aac": lambda: github("mstorsjo/fdk-aac"),
        "fdkaac": lambda: github("nu774/fdkaac"),
        "flac": lambda: github("xiph/flac"),
        "ffmpeg": lambda: github("FFmpeg/FFmpeg", r"n(\d+(?:\.\d+)+)"),
        "mpv": lambda: github("mpv-player/mpv", r"(v\d+(?:\.\d+)+)"),
        "uosc": lambda: github("tomasklaen/uosc", r"(\d+(?:\.\d+)+)"),
        "tsmuxer": tsmuxer_source,
        "dovi": lambda: github("quietvoid/dovi_tool"),
        "hdr10plus": lambda: github("quietvoid/hdr10plus_tool"),
        "vsedit": lambda: github("YomikoR/VapourSynth-Editor", r"(R\d+-mod-[\d.]+)"),
    }
    with ThreadPoolExecutor(6) as pool:
        versions = dict(zip(jobs, pool.map(lambda name: jobs[name](), jobs)))
    # The Windows and Linux packages also track VideoLAN's master commit.
    upstream = "https://code.videolan.org/videolan/x264"
    try:
        commit = output("git", "ls-remote", "--exit-code", upstream + ".git", "refs/heads/master").split()[0]
        versions["x264"] = commit, f"{upstream}/-/archive/{commit}/x264-{commit}.tar.gz"
    except subprocess.CalledProcessError:
        commit = output(
            "git", "ls-remote", "--exit-code", "https://github.com/mirror/x264.git", "refs/heads/master"
        ).split()[0]
        versions["x264"] = commit, f"https://codeload.github.com/mirror/x264/tar.gz/{commit}"
    for name in ("libudfread", "libbluray"):
        repo = f"https://code.videolan.org/videolan/{name}"
        tag, _ = tags(repo + ".git", r"(\d+(?:\.\d+)+)")
        versions[name] = tag, f"{repo}/-/archive/{tag}/{name}-{tag}.tar.gz"
    version = latest_mkvtoolnix_version()
    versions["mkvtoolnix"] = version, f"https://mkvtoolnix.download/sources/mkvtoolnix-{version}.tar.xz"
    if arch == "arm64":
        tag = latest_tag(SOURCES["sse2neon"])
        versions["sse2neon"] = tag, f"https://codeload.github.com/DLTcollab/sse2neon/tar.gz/refs/tags/{tag}"
    # 1.4.2 raised the Metal backend's deployment target to macOS 12.
    versions["moltenvk"] = (
        "v1.4.1",
        "https://github.com/KhronosGroup/MoltenVK/releases/download/v1.4.1/MoltenVK-macos.tar",
    )
    return versions


def stage_install(ctx, src, work, stage, argv):
    dest = work / "install"
    ctx.run(*argv, cwd=src, DESTDIR=str(dest))
    shutil.copytree(dest / ctx.prefix.relative_to("/"), stage, dirs_exist_ok=True, symlinks=True)


def autotools(ctx, src, work, stage, *opts):
    if not (src / "configure").exists():
        ctx.run("autoreconf", "-fiv", cwd=src)
    ctx.run("bash", "configure", f"--prefix={ctx.prefix}", *opts, cwd=src)
    ctx.run("make", "-j" + ctx.jobs, cwd=src)
    stage_install(ctx, src, work, stage, ["make", f"DESTDIR={work / 'install'}", "install"])


def build_x265(name, ctx, src, work, stage):
    root = src / "source"
    json11 = root / "dynamicHDR10/json11/json11.cpp"
    code = json11.read_text()
    if "#include <cstdint>" not in code:
        json11.write_text("#include <cstdint>\n" + code)
    options = [
        "-DENABLE_SHARED=OFF",
        "-DENABLE_LIBNUMA=OFF",
        "-DENABLE_LAVF=OFF",
        "-DENABLE_HDR10_PLUS=ON",
        "-DENABLE_LSMASH=OFF",
    ]
    for bits in (12, 10):
        directory = work / f"b{bits}"
        ctx.cmake(
            root,
            directory,
            *options,
            "-DHIGH_BIT_DEPTH=ON",
            "-DEXPORT_C_API=OFF",
            "-DENABLE_CLI=OFF",
            f"-DMAIN12={'ON' if bits == 12 else 'OFF'}",
        )
    main = work / "b8"
    main.mkdir()
    for bits in (10, 12):
        (main / f"libx265_main{bits}.a").symlink_to(work / f"b{bits}/libx265.a")
    ctx.cmake(
        root,
        main,
        *options,
        "-DLINKED_10BIT=ON",
        "-DLINKED_12BIT=ON",
        "-DEXTRA_LIB=x265_main10.a;x265_main12.a",
        f"-DEXTRA_LINK_FLAGS=-L{main}",
        target="cli",
    )
    copy(main / "x265", stage / "bin/x265")


def rust_toolchain(ctx, *, provision):
    settings = {"RUSTUP_HOME": os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
                "RUSTFLAGS": "-Ctarget-cpu=" + ("ivybridge" if ctx.arch == "x86_64" else "apple-m1"),
                "CARGO_BUILD_JOBS": ctx.jobs}
    private = ctx.cache / "rust-tools"
    cargo = shutil.which("cargo", path=ctx.env["PATH"])
    rustc = shutil.which("rustc", path=ctx.env["PATH"])
    if not cargo or not rustc or subprocess.run(
        [cargo, "--version"], env={**ctx.env, **settings}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode:
        cargo = private / "bin/cargo"
        rustc = private / "bin/rustc"
        if not cargo.is_file() and provision:
            ctx.run(ctx.cache / "bootstrap/micromamba", "create", "-y", "--override-channels",
                    "-c", "conda-forge", "-p", private, "rust")
    settings["RUSTC"] = str(rustc)
    versions = [subprocess.check_output(command, env={**ctx.env, **settings}, text=True).strip()
                for command in ([cargo, "--version"], [rustc, "--version", "--verbose"])]
    return cargo, settings, versions


def hdr_providers(ctx, media, *, offline=False):
    # Choose a compatible upstream executable before resolving the cache key.
    # Only a source build needs an installed Rust compiler or its version in that key.
    providers = {}
    for name, binary in (("dovi", "dovi_tool"), ("hdr10plus", "hdr10plus_tool")):
        tag = media[name][0]
        url = f"https://github.com/quietvoid/{binary}/releases/download/{tag}/{binary}-{tag}-universal-macOS.zip"
        if offline:
            cached = ctx.downloads / hashlib.sha256(url.encode()).hexdigest()
            receipt = cached.with_suffix(".sha256")
            asset = cached if receipt.is_file() and cached.is_file() and digest(cached) == receipt.read_text().strip() else None
        else:
            try:
                asset = download(url, ctx.downloads)
            except subprocess.CalledProcessError as error:
                if error.returncode != 22:
                    raise
                asset = None
        if asset is not None:
            with tempfile.TemporaryDirectory(dir=ctx.cache) as tmp, zipfile.ZipFile(asset) as archive:
                for member in archive.namelist():
                    if Path(member).name != binary:
                        continue
                    file = Path(tmp) / binary
                    with archive.open(member) as src, file.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    try:
                        info = inspect_macho(file, ctx.arch)
                    except ValueError:
                        continue
                    if info and info.minimum <= (11, 0, 0):
                        providers[name] = {"url": url, "sha256": digest(asset), "member": member}
                        break
        if name not in providers:
            providers[name] = {"rust": rust_toolchain(ctx, provision=not offline)[2]}
    return providers


def build_hdr_cli(name, ctx, work, stage, release):
    binary = "dovi_tool" if name == "dovi" else "hdr10plus_tool"
    source = ctx.source(release[1], work / "source")
    copy_licenses(source, stage / "legal" / name)
    destination = stage / "bin" / binary
    provider = ctx.hdr[name]
    if "url" in provider:
        asset = download(provider["url"], ctx.downloads, provider["sha256"])
        ctx.run("ditto", "-x", "-k", asset, work / "upstream")
        copy_licenses(work / "upstream", stage / "legal" / name)
        copy(work / "upstream" / provider["member"], destination)
    else:
        cargo, settings, versions = rust_toolchain(ctx, provision=False)
        if versions != provider["rust"]:
            raise ValueError(f"The Rust compiler for {name} changed after resolving its cache key")
        ctx.run(cargo, "build", "--locked", "--release", "--bin", binary, cwd=source, **settings)
        copy(source / "target/release" / binary, destination)


def install_moltenvk(name, ctx, work, stage, release):
    _, url = release
    package = ctx.source(url, work / "moltenvk")
    copy_licenses(package, stage / "legal" / name)
    files = [p for p in package.rglob("libMoltenVK.dylib") if "macos" in str(p.parent).lower()]
    copy(min(files, key=lambda p: len(p.parts)), stage / "lib/libMoltenVK.dylib")
    icd = stage / "share/vulkan/icd.d/MoltenVK_icd.json"
    icd.parent.mkdir(parents=True)
    manifests = list(package.rglob("MoltenVK_icd.json"))
    import json

    data = json.loads(manifests[0].read_text())
    data["ICD"]["library_path"] = "../../../lib/libMoltenVK.dylib"
    icd.write_text(json.dumps(data))


def build_qmake(ctx):
    qt = ctx.cache / "qt-sdk"
    qmake = qt / "6.6.3/macos/bin/qmake"
    if not qmake.is_file():
        sdk = qmake.parent.parent
        new_sdk = not sdk.exists()
        try:
            ctx.run("aqt", "install-qt", "mac", "desktop", "6.6.3", "clang_64",
                    "--archives", "qtbase", "--outputdir", qt, cwd=ctx.cache)
        except (OSError, subprocess.SubprocessError):
            # An interrupted extraction can leave qmake in an incomplete cached SDK.
            if new_sdk and sdk.is_dir():
                shutil.rmtree(sdk)
            else:
                qmake.unlink(missing_ok=True)
            raise
    return qmake


def build_autotools(name, ctx, src, work, stage):
    options = ("--enable-static", "--bit-depth=all", "--chroma-format=all") if name == "x264" else ()
    autotools(ctx, src, work, stage, *options)


def autoconf_flags(ctx):
    # Supplying architecture flags disables Autoconf's default optimization.
    return tuple(f"{name}={ctx.env[name]} -O2" for name in ("CFLAGS", "CXXFLAGS"))


def build_aac(name, ctx, src, work, stage):
    autotools(ctx, src, work, stage, *autoconf_flags(ctx))


def build_bluray(name, ctx, src, work, stage):
    if (src / "meson.build").exists():
        build = work / "build"
        opts = ["-Dbdj_jar=disabled"] if name == "libbluray" else []
        ctx.run(
            "meson",
            "setup",
            build,
            src,
            "--prefix",
            ctx.prefix,
            "--libdir",
            "lib",
            "--buildtype=release",
            *opts,
        )
        ctx.run("meson", "compile", "-C", build, "-j", ctx.jobs)
        stage_install(ctx, src, work, stage, ["meson", "install", "-C", build])
    else:
        opts = ["--disable-bdjava-jar"] if name == "libbluray" else []
        autotools(ctx, src, work, stage, *opts, *autoconf_flags(ctx))


def build_ffmpeg(name, ctx, src, work, stage):
    # Prevent version.sh from reporting the parent application's Git revision.
    shutil.copyfile(src / "RELEASE", src / "FF_VERSION")
    # Backport FFmpeg 8538c65284. Vulkan-Headers 1.4.370 dropped the macro,
    # but existing portability drivers still require the extension.
    vulkan = src / "libavutil/hwcontext_vulkan.c"
    source = vulkan.read_bytes()
    legacy = b"{ VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME,"
    if legacy in source:
        vulkan.write_bytes(source.replace(legacy, b'{ "VK_KHR_portability_subset",'))

    autotools(
        ctx,
        src,
        work,
        stage,
        # FFmpeg defaults to gcc even with CC set. Use the Clang wrappers
        # on PATH so a component miss can still reuse compiled objects.
        "--cc=clang",
        "--cxx=clang++",
        "--enable-shared",
        "--disable-static",
        "--disable-doc",
        "--disable-ffplay",
        "--disable-debug",
        "--enable-libopus",
        "--enable-libdav1d",
        "--enable-libbluray",
        "--enable-libass",
        "--enable-videotoolbox",
        "--enable-vulkan",
        "--enable-vulkan-static",
        "--enable-encoder=h264_videotoolbox,hevc_videotoolbox,prores_videotoolbox,ffv1_vulkan",
        "--enable-audiotoolbox",
        "--disable-autodetect",
        "--enable-zlib",
    )


def build_mpv(name, ctx, src, work, stage):
    # Swift's Darwin module must see the SDK's unctrl.h before Conda's ncurses headers.
    bridge = src / "osdep/mac/meson.build"
    bridge.write_text(bridge.read_text().replace(
        "'-I' + libplacebo.get_variable(", "'-Xcc', '-idirafter', '-Xcc', libplacebo.get_variable("))
    build = work / "build"
    ctx.run("meson", "setup", build, src, "--buildtype=release", "--wrap-mode=nodownload",
            "-Dlibmpv=false", "-Dmanpage-build=disabled", "-Dlibbluray=enabled", "-Dlua=luajit",
            "-Dvapoursynth=enabled", "-Dcoreaudio=enabled", "-Dcocoa=enabled", "-Dswift-build=enabled",
            f"-Dswift-flags=-target {ctx.arch}-apple-macosx11.0",
            "-Dgl-cocoa=enabled", "-Dvideotoolbox-gl=enabled", "-Dvulkan=enabled", "-Dvideotoolbox-pl=enabled")
    ctx.run("meson", "compile", "-C", build, "-j", ctx.jobs, "mpv:executable")
    copy(build / "mpv", stage / "bin/mpv")
    copy(src / "Copyright", stage / "legal/mpv/Copyright")
    copy(src / "etc/menu.conf", stage / "share/mpv-menu.conf")


def build_mpv_controls(name, ctx, src, work, stage):
    build_uosc(src, work, stage)


def build_gpu_capabilities(ctx, stage):
    destination = stage / "bin/bluraysub-gpu-capabilities"
    destination.parent.mkdir()
    ctx.run(
        "clang++", "-std=c++17", "-O2", "-I", ctx.deps / "include", GPU_CAPABILITIES_SOURCE,
        "-framework", "VideoToolbox", "-framework", "CoreMedia", "-framework", "CoreFoundation",
        "-o", destination,
    )


def build_cmake_media(name, ctx, src, work, stage):
    build = work / "build"
    opts = ["-DINSTALL_MANPAGES=OFF"] if name == "flac" else []
    ctx.cmake(src, build, "-DBUILD_TESTING=OFF", "-DBUILD_EXAMPLES=OFF", "-DBUILD_DOCS=OFF", *opts)
    stage_install(ctx, src, work, stage, ["cmake", "--install", build])


def build_tsmuxer(name, ctx, src, work, stage, commit):
    copy(src / "NOTICE", stage / "legal" / name / "NOTICE")
    ctx.cmake(
        src,
        work / "build",
        f"-DTSMUXER_GIT_REV={commit}",
        "-DTSMUXER_GUI=OFF",
        "-DTSMUXER_STATIC_BUILD=OFF",
        "-DWITHOUT_PKGCONFIG=OFF",
        target="tsmuxer",
        GIT_CEILING_DIRECTORIES=str(src.parent),
    )
    binary = work / "build/tsMuxer/tsmuxer"
    help_text = output(binary, "--help")
    if not all(flag in help_text for flag in (f"(git-{commit})", "--playlist-ranges=", "--demux-result=", "--check-pmt")):
        raise RuntimeError(f"Expected Haruite/tsMuxer at {commit}")
    copy(binary, stage / "bin/tsMuxeR")


def build_mkvtoolnix(name, ctx, src, work, stage):
    ctx.run(
        "bash",
        "configure",
        f"--prefix={ctx.prefix}",
        "--disable-gui",
        "--disable-update-check",
        f"--with-boost={ctx.deps}",
        f"--with-boost-libdir={ctx.deps}/lib",
        f"--with-docbook-xsl-root={ctx.deps}/share/docbook-xsl",
        f"--with-qmake6={build_qmake(ctx)}",
        cwd=src,
    )
    names = ("mkvmerge", "mkvinfo", "mkvextract", "mkvpropedit")
    ctx.run("ruby", "drake", "-j" + ctx.jobs, *(f"src/{s}" for s in names), cwd=src)
    for binary in names:
        copy(src / "src" / binary, stage / "bin" / binary)
    catalog = stage / "bin/locale/zh_CN/LC_MESSAGES/mkvtoolnix.mo"
    catalog.parent.mkdir(parents=True)
    ctx.run("msgfmt", "-o", catalog, src / "po/zh_CN.po")


def build_vsedit(name, ctx, src, work, stage):
    project = src / "pro/vsedit"
    ctx.run(
        build_qmake(ctx),
        "vsedit.pro",
        "CONFIG+=release",
        "CONFIG-=app_bundle",
        "QMAKE_MACOSX_DEPLOYMENT_TARGET=11.0",
        f"QMAKE_APPLE_DEVICE_ARCHS={ctx.arch}",
        "TARGET=vsedit",
        cwd=project,
        VS_INCLUDE_PATH=str(ctx.prefix / "include/vapoursynth"),
    )
    # Qt 6.6 qmake adds AGL for Intel even though VSEdit has no AGL imports.
    # The macOS 26 SDK no longer provides its link stub.
    makefile = project / "Makefile"
    makefile.write_text(makefile.read_text().replace("-framework AGL", ""))
    ctx.run("make", "-j" + ctx.jobs, cwd=project)
    candidates = [
        p
        for p in src.rglob("vsedit*")
        if p.is_file() and p.name in ("vsedit", "vsedit-32bit") and os.access(p, os.X_OK)
    ]
    (executable,) = candidates
    copy(executable, stage / "libexec/vsedit")

def install_sse2neon(name, ctx, src, work, stage):
    copy(src / "sse2neon.h", stage / "include/sse2neon.h")


_AUTOTOOLS = ("autoconf", "automake", "libtool")


# Each recipe lists staged components followed by Conda build and probe inputs.
MEDIA_RECIPES = {
    "sse2neon": (install_sse2neon, (), ()),
    "libudfread": (build_bluray, (), _AUTOTOOLS + ("pkg-config",)),
    "libbluray": (build_bluray, ("libudfread",), _AUTOTOOLS + (
        "pkg-config", "fontconfig", "freetype", "libxml2", "libxml2-devel",
    )),
    "ffmpeg": (build_ffmpeg, ("libbluray",), (
        "pkg-config", "nasm", "libopus", "dav1d-devel", "libass", "zlib",
        "libvulkan-headers", "libvulkan-loader", "shaderc",
    )),
    "mpv": (build_mpv, ("ffmpeg", "libbluray"), (
        "pkg-config", "libass", "libplacebo", "luajit", "libvulkan-headers", "libvulkan-loader", "shaderc", "zlib",
    )),
    "uosc": (build_mpv_controls, (), ()),
    "lsmash": (build_autotools, (), ()),
    "x264": (build_autotools, ("ffmpeg", "lsmash"), ("pkg-config", "nasm", "ffms2", "gpac")),
    "x265": (build_x265, (), ("nasm",)),
    "svt-av1": (build_cmake_media, (), ("nasm",)),
    "tsmuxer": (build_tsmuxer, (), ("pkg-config", "freetype", "zlib")),
    "fdk-aac": (build_aac, (), _AUTOTOOLS),
    "fdkaac": (build_aac, ("fdk-aac",), _AUTOTOOLS + ("pkg-config", "libiconv")),
    "flac": (build_cmake_media, (), ("pkg-config", "libiconv", "libogg")),
    "dovi": (build_hdr_cli, (), ()),
    "hdr10plus": (build_hdr_cli, (), ()),
    "mkvtoolnix": (build_mkvtoolnix, ("flac",), (
        "docbook-xsl", "gettext-tools", "gmp", "libboost-devel", "libdvdread", "libebml", "libflac", "libiconv",
        "libmatroska", "libogg", "libvorbis", "pkg-config", "pugixml", "ruby", "utfcpp", "zlib",
    )),
    "vsedit": (build_vsedit, (), ()),
    "moltenvk": (install_moltenvk, (), ()),
}


def build_media(ctx, versions, vapoursynth_sdk):
    for name, (builder, dependencies, packages) in MEDIA_RECIPES.items():
        if name == "sse2neon" and ctx.arch != "arm64":
            continue
        release = versions[name]
        prebuilt = builder in (install_moltenvk, build_hdr_cli)

        def install(work, stage):
            if prebuilt:
                builder(name, ctx, work, stage, release)
            else:
                src = ctx.source(release[1], work / "source")
                copy_licenses(src, stage / "legal" / name)
                if builder is build_tsmuxer:
                    builder(name, ctx, src, work, stage, release[0])
                else:
                    builder(name, ctx, src, work, stage)

        # These builds use NASM only for their x86 assembly.
        if ctx.arch == "arm64" and "nasm" in packages:
            packages = tuple(package for package in packages if package != "nasm")
        cmake = builder in (build_cmake_media, build_x265, build_tsmuxer)
        build_tools = ("cmake", "ninja") if cmake else (("meson", "ninja") if builder in (build_bluray, build_mpv) else ())
        helpers = (Build.cmake,) if cmake else ((build_uosc,) if builder == build_mpv_controls else ())
        provider = ctx.hdr.get(name)
        revision = [release, provider] if provider else release

        # Older keys also followed the identity comparison with build_tsmuxer
        # in install(). Recompute them to migrate existing archives.
        def recipe(*extra):
            value = recipe_digest(install, builder, *helpers, *extra)
            if name == "fdk-aac":
                value = [value, recipe_digest(copy_licenses)]
            return [value, vapoursynth_sdk] if name in ("vsedit", "mpv") else value

        previous = recipe(build_tsmuxer) if ctx.previous_keys is not None else None
        downloaded = builder in (install_moltenvk, install_sse2neon) or (provider and "url" in provider)
        ctx.component(name, revision, install, dependencies=dependencies,
                      recipe=recipe(), previous_recipe=previous,
                      scope="download" if downloaded else "native",
                      packages=packages, build_tools=build_tools)

    ctx.component(
        "gpu-capabilities", digest(GPU_CAPABILITIES_SOURCE), lambda _, stage: build_gpu_capabilities(ctx, stage),
        recipe=recipe_digest(build_gpu_capabilities), packages=("libvulkan-headers",),
    )
