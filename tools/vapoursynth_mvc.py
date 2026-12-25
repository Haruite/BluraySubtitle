"""Build VapourSynth mvc-source and its statically linked edge264-mvc decoder."""

from pathlib import Path
import sys


def windows_unicode_paths(source: Path) -> None:
    """The VS API passes UTF-8 paths. The decoder uses both Win32 and CRT file functions."""
    path = source / "src/mvcsource.c"
    text = path.read_text(encoding="utf-8")
    if "CreateFileA(path," not in text:
        return
    helper = r"""
static int mvc_path_wide(const char *path, wchar_t *wide) {
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, 32768);
}
static FILE *mvc_index_open(const char *path, const wchar_t *mode) {
    wchar_t wide[32768];
    return mvc_path_wide(path, wide) ? _wfopen(wide, mode) : NULL;
}
static void mvc_index_remove(const char *path) {
    wchar_t wide[32768];
    if (mvc_path_wide(path, wide)) _wremove(wide);
}
"""
    text = text.replace("#include <windows.h>", "#include <windows.h>" + helper, 1)
    text = text.replace("HANDLE hf = CreateFileA(path,", "wchar_t wide[32768];\n"
                        "\tif (!mvc_path_wide(path, wide)) return NULL;\n\tHANDLE hf = CreateFileW(wide,")
    text = text.replace('fopen(cpath, "', 'mvc_index_open(cpath, L"').replace("remove(cpath)", "mvc_index_remove(cpath)")
    path.write_text(text, encoding="utf-8", newline="\n")


def mvc_command(source: Path, decoder: Path, target: Path, compiler: str, flags=()) -> list[str]:
    major, minor, _ = (source / "VERSION").read_text(encoding="utf-8").strip().split(".")
    link = {".dll": ("-shared", "-static"), ".so": ("-shared", "-fPIC"),
            ".dylib": ("-dynamiclib", "-fPIC")}[target.suffix]
    return [compiler, *flags, "-O3", "-std=gnu11", "-DNDEBUG", "-pthread", "-fvisibility=hidden",
            "-fwrapv", "-flax-vector-conversions", "-Wno-override-init", *link,
            f"-DMVC_VERSION_MAJOR={int(major)}", f"-DMVC_VERSION_MINOR={int(minor)}",
            "-I" + (source / "include").as_posix(), "-I" + decoder.as_posix(),
            (source / "src/plugin.c").as_posix(), (source / "src/mvcsource.c").as_posix(),
            (decoder / "src/edge264mvc.c").as_posix(), "-o", target.as_posix()]


def mvc_component(ctx, releases, *, mac):
    from tools.macos_build_support import copy_licenses, recipe_digest

    def install(work, stage):
        inputs = {}
        for name in ("mvc", "edge264"):
            release = releases[name]
            inputs[name] = ctx.source(release.source_url, work / name, release.sha256)
            copy_licenses(inputs[name], stage / "legal" / (name if mac else "vs-" + name))
        dest = stage / "plugins" / ("libmvc.dylib" if mac else "libvsmvc.so")
        dest.parent.mkdir(exist_ok=True)
        flags = ctx.flags.split()
        if not mac:
            # FreeBSD lacks ENODATA. Keep the decoder's end-of-stream result distinct from ENOMSG.
            flags.append("-DENODATA=ENOATTR")
        ctx.run(*mvc_command(inputs["mvc"], inputs["edge264"], dest, "clang" if mac else "cc", flags))

    ctx.component("vs-mvc", [releases[k].source_url for k in ("mvc", "edge264")], install,
                  recipe=recipe_digest(install, mvc_command, copy_licenses))


if __name__ == "__main__":
    import os
    import shlex
    import subprocess

    subprocess.run(mvc_command(*map(Path, sys.argv[1:]), os.environ.get("CC", "cc"),
                               shlex.split(os.environ.get("CFLAGS", ""))), check=True)
