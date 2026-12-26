"""Build VapourSynth mvc-source and its statically linked edge264-mvc decoder."""

from pathlib import Path
import sys


# Preserve the previous cache keys only for the exact equivalent build recipes.
# Compiler, architecture and upstream releases remain separate cache inputs.
LEGACY_RECIPES = {
    # macOS, Python 3.15
    "645aa2a55deca1f0ee180f0cc97df686212965dc2322e84ffde1930b546dfcb1":
        "b80468f9258014d97d4cacca27827906f8b2bdec293397e645d614b2f83449c3",
    # FreeBSD, Python 3.12
    "4c7bd2d8a82f01329b8f82acd9564894d88f88eb75bcd6d6a6523de2dc4ca947":
        "b6c6fde48c9d31da0bd662c9a9fe1f9a7581aa36aa8a57fc2ecb68f237e88085",
    # Linux used sha256sum on stdin for the entire CRLF checkout of this file.
    "0e9fc17a14210a73225233a686f8a9015fce9ecea011256c71872745872f7ce4":
        "33628e085675c4385f30e5c1f5eb5264c4de8917081fc1f359bbb16d685e0b6d  -",
}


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
    from tools.macos_build_support import copy_licenses, fingerprint, recipe_digest

    # FreeBSD lacks ENODATA. Keep end-of-stream distinct from ENOMSG.
    extra_flags = () if mac else ("-DENODATA=ENOATTR",)
    compiler = "clang" if mac else "cc"
    plugin = "libmvc.dylib" if mac else "libvsmvc.so"
    license_prefix = "" if mac else "vs-"

    def install(work, stage):
        inputs = {}
        for name in ("mvc", "edge264"):
            release = releases[name]
            inputs[name] = ctx.source(release.source_url, work / name, release.sha256)
            copy_licenses(inputs[name], stage / "legal" / (license_prefix + name))
        dest = stage / "plugins" / plugin
        dest.parent.mkdir(exist_ok=True)
        ctx.run(*mvc_command(inputs["mvc"], inputs["edge264"], dest, compiler, [*ctx.flags.split(), *extra_flags]))

    recipe = fingerprint([
        recipe_digest(install, mvc_command, copy_licenses), compiler, extra_flags, plugin, license_prefix,
    ])
    ctx.component("vs-mvc", [releases[k].source_url for k in ("mvc", "edge264")], install,
                  recipe=LEGACY_RECIPES.get(recipe, recipe))


def build_linux():
    import os
    import shlex
    import subprocess

    subprocess.run(mvc_command(*map(Path, sys.argv[1:]), os.environ.get("CC", "cc"),
                               shlex.split(os.environ.get("CFLAGS", ""))), check=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--recipe"]:
        import hashlib
        import inspect

        source = inspect.getsource(mvc_command) + inspect.getsource(build_linux)
        recipe = hashlib.sha256(source.encode()).hexdigest()
        print(LEGACY_RECIPES.get(recipe, recipe))
    else:
        build_linux()
