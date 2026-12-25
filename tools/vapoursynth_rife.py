"""Build the RIFE playback filter for the package's native CPU and OS target."""

from pathlib import Path
import re
import subprocess

from tools.mpv.vapoursynth.rife_assets import RIFE_MODEL_DIR
from tools.vapoursynth_plugin_releases import SOURCES


def checkout(destination: Path, ref: str, git="git"):
    """Fetch only the selected model and the two submodules pinned by this release."""
    src = destination / "rife"
    if not (src / ".git").is_dir():
        destination.mkdir(parents=True, exist_ok=True)
        subprocess.run([git, "clone", "--depth", "1", "--branch", ref, "--filter=blob:none", "--sparse",
                        f"https://github.com/{SOURCES['rife'].repository}.git", src], check=True)
    subprocess.run([git, "-C", src, "sparse-checkout", "set", "RIFE", RIFE_MODEL_DIR, "subprojects"], check=True)
    for path, module in ((src, "subprojects/ncnn"), (src / "subprojects/ncnn", "glslang")):
        subprocess.run([git, "-C", path, "submodule", "update", "--init", "--depth", "1", module], check=True)
    return src


def prepare_cmake(source: Path, include: Path, *, windows_arm64=False):
    # Use upstream's layer selection, but let CMake handle ncnn's per-file SIMD options.
    options = re.findall(r"add_cmake_defines\(\{'(\w+)': (true|false)\}\)",
                         (source / "meson.build").read_text(encoding="utf-8"))
    if dict(options).get("NCNN_VULKAN") != "true":
        raise ValueError("Unsupported RIFE ncnn configuration")
    # MinGW interprets wide printf %s differently from MSVC. Avoid both the
    # conversion and the fixed 256-character buffers in the upstream loaders.
    loader = source / "RIFE/rife.cpp"
    code = loader.read_text(encoding="utf-8")
    for kind, literal, call in (("wchar_t", "L", "swprintf"), ("char", "", "sprintf")):
        start = f"    {kind} parampath[256];"
        if start not in code:
            continue
        end = code.index("\n", code.index(f"    {call}(modelpath,", code.index(start)))
        code = code[:code.index(start)] + (
            f'    auto prefix = modeldir + {literal}"/" + name;\n'
            f'    auto param = prefix + {literal}".param", model = prefix + {literal}".bin";\n'
            '    auto parampath = param.c_str(), modelpath = model.c_str();'
        ) + code[end:]
    code = re.sub(r'fwprintf\(stderr, L"_wfopen .*?;', 'throw "failed to open model file";', code)
    loader.write_text(code, encoding="utf-8")
    plugin = source / "RIFE/plugin.cpp"
    code = plugin.read_text(encoding="utf-8")
    if '#include <filesystem>' not in code:
        code = code.replace('#include <fstream>', '#include <fstream>\n#include <filesystem>')
        code = code.replace('std::ifstream ifs{ modelPath + "/flownet.param" };',
                            'std::ifstream ifs{ std::filesystem::u8path(modelPath + "/flownet.param") };')
    plugin.write_text(code, encoding="utf-8")
    config = """cmake_minimum_required(VERSION 3.15)
project(BlurayRife LANGUAGES C CXX)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(NCNN_OPENMP OFF CACHE BOOL "" FORCE)
"""
    config += "".join(f'set({key} {value} CACHE BOOL "" FORCE)\n' for key, value in options)
    if windows_arm64:
        # ncnn's processor check is case-sensitive. Set the target after project() detects the host.
        # Use NEON intrinsics because Clang cannot emit Windows SEH for ncnn's inline ARM assembly.
        config += 'set(CMAKE_SYSTEM_PROCESSOR aarch64)\nset(NCNN_GNU_INLINE_ASM OFF CACHE BOOL "" FORCE)\n'
    config += f"""add_subdirectory(subprojects/ncnn)
add_library(rife MODULE RIFE/plugin.cpp RIFE/rife.cpp RIFE/warp.cpp)
target_link_libraries(rife PRIVATE ncnn)
target_include_directories(rife PRIVATE "{include.as_posix()}")
target_compile_features(rife PRIVATE cxx_std_20)
set_target_properties(rife PROPERTIES CXX_VISIBILITY_PRESET hidden)
if(APPLE)
    set_target_properties(rife PROPERTIES SUFFIX ".dylib")
elseif(WIN32)
    set_target_properties(rife PROPERTIES PREFIX "")
    target_compile_definitions(rife PRIVATE NOMINMAX)
endif()
"""
    (source / "CMakeLists.txt").write_text(config, encoding="utf-8")
