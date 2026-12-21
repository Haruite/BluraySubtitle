# 第三方许可声明（随附二进制文件）

**产品：** BluraySubtitle（Windows，PyInstaller 单目录构建）

Windows 打包脚本按所选的随附组件更新版本字段。

---

## 7-Zip

- **文件：** `7z.exe`、`7z.dll`
- **版本：** {{SEVEN_ZIP_VERSION}}
- **许可：** GNU LGPL，部分代码采用 BSD-3-Clause，并包含 unRAR 限制
- **许可原文：** 随附于 `legal/7zip/License.txt`；上游：https://www.7-zip.org/license.txt
- **源码：** https://github.com/ip7z/7zip/tree/{{SEVEN_ZIP_VERSION}}

---

## FFmpeg / FFprobe

- **文件：** `ffmpeg.exe`、`ffprobe.exe`
- **随附构建：** `ffmpeg-{{FFMPEG_BUILD}}`
- **许可证：** GPL v3
- **此构建的源码：** https://github.com/FFmpeg/FFmpeg/tree/n{{FFMPEG_VERSION}}

**商标：** 重新分发 FFmpeg 二进制文件时，请遵守 FFmpeg 的商标政策：https://ffmpeg.org/legal.html

---

## FLAC / libFLAC

- **文件：** `flac.exe`、`libFLAC.dll`
- **版本：** {{FLAC_VERSION}}
- **许可证：** BSD-3-Clause
- **源码：** https://ftp.osuosl.org/pub/xiph/releases/flac/flac-{{FLAC_VERSION}}.tar.xz

---

## fdkaac（命令行编码器）+ FDK-AAC（库）

它们来自**两个独立的上游项目**：`fdkaac` 程序链接或随附 **FDK-AAC** 库的构建产物。

### fdkaac — https://github.com/nu774/fdkaac

- **随附文件：** `fdkaac.exe`
- **版本：** **v{{FDKAAC_VERSION}}**
- **许可证：**
  - 项目大部分代码采用 **Zlib License**，SPDX 标识为 **`Zlib`**。
  - 随附源码还包含 **MIT**（如 `parson`）、**BSD-4-clause**（如 `getopt`）和 **BSD 风格许可证**（如 `lpc.c` / `lpc.h`），均列在同一个 `COPYING` 文件中。
- **许可证全文（此标签）：** https://raw.githubusercontent.com/nu774/fdkaac/v{{FDKAAC_VERSION}}/COPYING
- **源码（标签对应目录树）：** https://github.com/nu774/fdkaac/tree/v{{FDKAAC_VERSION}}
- **源码归档（可重复获取的 tar 包）：** https://github.com/nu774/fdkaac/archive/refs/tags/v{{FDKAAC_VERSION}}.tar.gz

### Fraunhofer FDK AAC Codec Library — https://github.com/mstorsjo/fdk-aac

- **随附方式：** 静态链接到 `fdkaac.exe`
- **版本：** **v{{FDK_AAC_VERSION}}**
- **许可证：** Fraunhofer 的 **“Software License for The Fraunhofer FDK AAC Codec Library for Android”**，属于**项目专用许可证**（上游以 **`NOTICE`** 文件提供）。它不是 Apache-2.0 或 LGPL，也**没有一个被广泛采用的统一 SPDX 标识**；部分清单根据内部政策使用自定义 `LicenseRef-…`。
- **许可证全文（此标签）：** https://raw.githubusercontent.com/mstorsjo/fdk-aac/v{{FDK_AAC_VERSION}}/NOTICE
- **源码（标签对应目录树）：** https://github.com/mstorsjo/fdk-aac/tree/v{{FDK_AAC_VERSION}}
- **源码归档（可重复获取的 tar 包）：** https://github.com/mstorsjo/fdk-aac/archive/refs/tags/v{{FDK_AAC_VERSION}}.tar.gz

**重新分发说明：** 分发二进制文件时，尤其需要在文档或随附材料中**保留完整许可证文本**，并向二进制文件接收者**免费提供 FDK AAC Codec 的完整源码及你的修改（如有）**。**该许可证不授予专利权**；部分 AAC 用途可能需要另行取得专利许可（上游指向 Via Licensing／专利权人）。

**专利与产品合规：** 本节**不构成法律意见**。向最终用户分发 AAC 编码器时，应针对产品和所在地区单独确认**专利与许可**要求，不能只依据上述版权许可证文本判断。

---

## x264

- **文件：** `x264.exe`、`/usr/bin/x264`
- **版本：** `{{X264_VERSION}}`
- **许可证：** GPL-2.0
- **官方仓库：** https://code.videolan.org/videolan/x264.git
- **构建说明：** 使用 MSYS2 {{WINDOWS_MSYS2_ENVIRONMENT}} 将未经修改的官方源码编译为支持 8/10 位的命令行程序，启用 {{X264_OPTIMIZATIONS}}。

---

## x265

- **文件：** `x265.exe`、`/usr/bin/x265`
- **版本：** {{X265_VERSION}}
- **许可证：** GPL-2.0
- **此构建的源码：** https://github.com/Multicorewareinc/x265/tree/{{X265_VERSION}}
- **构建说明：** 使用官方源码，构建为静态链接的 8/10/12 位 multilib 命令行程序，并在目标平台上启用原生 HDR10+ JSON 输入支持。受管理的构建会向上游 `dynamicHDR10/json11/json11.cpp` 添加缺失的 `<cstdint>` 头文件，以兼容当前 C++ 编译器。

---

## SVT-AV1（SvtAv1EncApp）

- **文件：** `SvtAv1EncApp.exe`
- **版本：** v{{SVT_AV1_VERSION}}
- **许可证：** BSD 3-Clause
- **源码：** https://github.com/AOMediaCodec/SVT-AV1/archive/refs/tags/v{{SVT_AV1_VERSION}}.zip
- **构建说明：** 随附的 Windows 编码器由此标签的未修改上游源码构建。

---

## tsMuxeR

- **文件：** `tsMuxeR.exe`
- **版本：** {{TSMUXER_VERSION}}
- **许可证：** Apache-2.0
- **源码：** https://github.com/Haruite/tsMuxer/archive/{{TSMUXER_VERSION}}.zip

---

## dovi_tool

- **文件：** `dovi_tool.exe`
- **版本：** {{DOVI_TOOL_VERSION}}
- **许可证：** MIT
- **源码：** https://github.com/quietvoid/dovi_tool/archive/refs/tags/{{DOVI_TOOL_VERSION}}.zip
<!-- windows:compat -->
- 使用 `x86_64-win7-windows-msvc` 目标编译 Rust 标准库和命令行程序。
<!-- /windows -->

---

## hdr10plus_tool

- **文件：** `hdr10plus_tool.exe`、`/usr/bin/hdr10plus_tool`
- **版本：** {{HDR10PLUS_TOOL_VERSION}}
- **许可证：** MIT
- **此构建的源码：** https://github.com/quietvoid/hdr10plus_tool/tree/{{HDR10PLUS_TOOL_VERSION}}
<!-- windows:standard -->
- **构建说明：** Windows setup 下载官方 MSVC 发布版；Linux setup 下载官方 musl 发布版，该版本由上游启用内部字体功能构建。本项目不在本地编译此工具。
<!-- /windows -->
<!-- windows:compat -->
- 使用 `x86_64-win7-windows-msvc` 目标编译 Rust 标准库和命令行程序。
<!-- /windows -->

---

## libudfread

- **文件：** `libudfread.dll`
- **版本：** {{LIBUDFREAD_VERSION}}
- **许可证：** LGPL-2.1-or-later
- **源码：** https://download.videolan.org/pub/videolan/libudfread/libudfread-{{LIBUDFREAD_VERSION}}.tar.xz
- **许可原文：** `legal/libudfread-COPYING.txt`

---

## libass

- **文件：** `libass-9.dll`
- **版本：** {{LIBASS_VERSION}}
- **许可证：** ISC
- **源码：** https://github.com/libass/libass/archive/refs/tags/{{LIBASS_VERSION}}.zip
- **构建方式：** 使用 MSYS2 {{WINDOWS_MSYS2_ENVIRONMENT}} 构建共享库，静态链接非系统依赖。字体由 Windows DirectWrite/GDI 提供（`-Dfontconfig=disabled`），启用 libunibreak 和 {{LIBASS_ASSEMBLY}} 汇编。随附 DLL 仅导入 Windows 系统 DLL。
- **静态链接组件：** FreeType（FTL/GPL）、FriBidi（LGPL-2.1-or-later）、HarfBuzz（MIT）、libunibreak（Zlib）、GNU libiconv/gettext（LGPL）、GLib（LGPL-2.1-or-later）、PCRE2（BSD）、Graphite2（MPL/LGPL/GPL）、Brotli（MIT）、bzip2、libpng、zlib，以及 {{LIBASS_COMPILER_RUNTIME}}。源码及许可证元数据可从 https://packages.msys2.org/ 获取。

---

## MKVToolNix

- **文件：** `mkvmerge.exe`、`mkvextract.exe`、`mkvinfo.exe`、`mkvpropedit.exe`
- **版本：** v{{MKVTOOLNIX_VERSION}}
- **许可证：** GPL v2
- **许可证全文：** https://codeberg.org/mbunkus/mkvtoolnix/raw/branch/main/COPYING
- **源码：** https://codeberg.org/mbunkus/mkvtoolnix/archive/release-{{MKVTOOLNIX_VERSION}}.zip
- **QtCore 版本：** {{MKVTOOLNIX_QT_VERSION}}。MinGW 构建将无 ICU 的 QtCore 静态链接进 `libmtxcommon.dll`。对应源码为 {{MKVTOOLNIX_QT_SOURCE}}。
- **随附许可文本：** `legal/mkvtoolnix/`。
- **说明：** 其他随附库及资源列在上游 `README.md` 的“Included third-party components and their licenses”一节中，相关许可证位于 `doc/licenses/`。

---

## VapourSynth 与 Python 共享运行时

应用与 VSScript 共用 `_internal/` 中的 CPython 运行时和 NumPy。VapourSynth 运行时与插件的许可文本位于 `legal/vapoursynth/`。

### {{VAPOURSYNTH_NAME}}

- **上游：** {{VAPOURSYNTH_UPSTREAM}}
- **发布版本／标签：** {{VAPOURSYNTH_VERSION}}
- **许可证：** `{{VAPOURSYNTH_LICENSE}}`
- **许可和源码：** {{VAPOURSYNTH_UPSTREAM}}/tree/{{VAPOURSYNTH_VERSION}}
- **上游依赖：** 对应的源码版本记录了 zimg 和 libp2p 依赖。

### CPython — Windows 共享运行时

- **文件：** 来自应用构建所用 Python 的 DLL、扩展模块与标准库归档。
- **版本：** {{PYTHON_VERSION}}（{{WINDOWS_ARCHITECTURE}}）
- **上游：** https://www.python.org/ftp/python/{{PYTHON_VERSION}}/
- **许可证：** **Python Software Foundation License**，SPDX 标识为 **`PSF-2.0`**。
- **随附许可证全文：** `DLLs/LICENSE.txt`
- **许可证概览：** https://docs.python.org/3/license.html
- **对应源码（CPython）：** https://www.python.org/ftp/python/{{PYTHON_VERSION}}/Python-{{PYTHON_VERSION}}.tgz
<!-- windows:compat -->
- [兼容补丁和运行时](https://github.com/adang1345/PythonVista/releases/tag/v{{PYTHON_VERSION}})
- [旧版系统路径库](https://github.com/adang1345/api-ms-win-core-path)
<!-- /windows -->

### NumPy

- **版本：** {{NUMPY_VERSION}}
- **许可证：** BSD-3-Clause；随附依赖的许可说明位于 `numpy-{{NUMPY_VERSION}}.dist-info/licenses/`。
- **源码：** https://github.com/numpy/numpy/tree/v{{NUMPY_VERSION}}

### VapourSynth Python 滤镜脚本

- **来源：** [AmusementClub/tools 2025H1p](https://github.com/AmusementClub/tools/releases/tag/2025H1p) 的 `vapoursynth_portable_25H1.1p_cpu.7z` 中的 `VapourSynthScripts` 目录。
- **文件：** 在 `third_party/vapoursynth_scripts/` 中管理的 11 个 Python 模块。
- **版权、来源与许可：** 随附于 `legal/vapoursynth_scripts/COPYRIGHT.md`，已取得的许可文本位于 `legal/vapoursynth_scripts/licenses/`。各脚本保留其上游署名和许可，程序的 MIT 许可证不对其重新许可。部分文件未明确声明上游许可，详情见该说明。
- **对应源码：** Python 文件随共用运行时一同提供。

### 原生滤镜插件

| 组件 | 版本／修订 | 上游 | 许可与版权文本 |
| --- | --- | --- | --- |
{{VAPOURSYNTH_COMPONENTS}}

安装清单 `legal/vapoursynth-components.json` 记录源码修订、发布包下载地址、插件注册版本和已安装文件哈希。各组件同时附有依赖及其已取得的许可文本。

<!-- windows:standard -->
源码构建的 Windows 插件在支持的情况下静态链接编译器运行库。当前配方将 libplacebo、libdovi、Little CMS 和 SPIRV-Cross 静态链接到 vs-placebo。vs-placebo 与 L-SMASH Works 共用 `libshaderc_shared.dll`。L-SMASH Works 静态链接所用的 FFmpeg 库，并提供 VapourSynth 入口。Windows x64 构建还提供 AviSynth 入口。ASSRender 使用包内的 libass DLL。Vulkan 加载器保留为独立 DLL。DFTTest 和 MVTools 共用一份 FFTW DLL。随附的组件说明记录本包实际使用的依赖及许可文本。
<!-- /windows -->
<!-- windows:compat -->
zsmooth DLL 静态链接单精度 FFTW，并以基础 x86-64 指令集为编译目标。随附的组件说明列出了相关滤镜的源码链接及许可文本。
<!-- /windows -->

---

### VapourSynth Editor

- **文件：** `vsedit/` 中的编辑器程序和启动器共用 `PyQt6/Qt6/` 下的 Qt 库。
- **版本：** {{VSEDIT_VERSION}}
- **许可证：** MIT
- **源码：** https://github.com/YomikoR/VapourSynth-Editor/archive/refs/tags/{{VSEDIT_VERSION}}.zip
- **Qt 版本：** {{VSEDIT_QT_VERSION}}；对应源码：{{VSEDIT_QT_SOURCE}}
- **随附许可文本：** `legal/vsedit/`。其 `Qt/` 子目录收录动态链接的 Qt 库所用的 LGPL v3 和 GPL v3 文本。

---

## 蓝光菜单文字识别

- [OpenCV](https://github.com/opencv/opencv) {{OPENCV_VERSION}} 在 CPU 上执行文字检测与识别。许可证见 `legal/opencv/`。
- [PP-OCRv6](https://github.com/PaddlePaddle/PaddleOCR) 小型检测和识别模型取自 [RapidOCR](https://pypi.org/project/rapidocr/)。`resource/menu-ocr/` 中的 `models.json` 记录来源、版本和校验值，`LICENSE` 随模型提供。

---

## 随包提供的 Python 库

这些库的许可原文随包保存在 `_internal/` 下各自的 `.dist-info/` 目录。

| Python 库 | 随包组件 | 版本 | 许可证 | 源码 |
| --- | --- | --- | --- | --- |
| PyQt6 | `PyQt6/` 中的 Python 绑定 | {{PYQT_VERSION}} | `{{PYQT_LICENSE}}` | [发行文件](https://pypi.org/project/PyQt6/{{PYQT_VERSION}}/#files) |
| PyQt6-sip | SIP 运行时扩展 `PyQt6/sip*.pyd` | {{PYQT_SIP_VERSION}} | `{{PYQT_SIP_LICENSE}}` | [发行文件](https://pypi.org/project/PyQt6-sip/{{PYQT_SIP_VERSION}}/#files) |
| SoundFile | 音频读写 Python 模块 | {{SOUNDFILE_VERSION}} | `{{SOUNDFILE_LICENSE}}` | [发行文件](https://pypi.org/project/soundfile/{{SOUNDFILE_VERSION}}/#files) |
| CFFI | SoundFile 使用的 `_cffi_backend*.pyd` | {{CFFI_VERSION}} | `{{CFFI_LICENSE}}` | [发行文件](https://pypi.org/project/cffi/{{CFFI_VERSION}}/#files) |
| typing_extensions | SoundFile 使用的 Python 类型标注辅助库 | {{TYPING_EXTENSIONS_VERSION}} | `{{TYPING_EXTENSIONS_LICENSE}}` | [发行文件](https://pypi.org/project/typing-extensions/{{TYPING_EXTENSIONS_VERSION}}/#files) |
| Pillow | `PIL/` 图像处理库 | {{PILLOW_VERSION}} | `{{PILLOW_LICENSE}}` | [发行文件](https://pypi.org/project/pillow/{{PILLOW_VERSION}}/#files) |
| pycountry | Python 模块和 `pycountry/databases/` 中的 ISO 数据集 | {{PYCOUNTRY_VERSION}} | `{{PYCOUNTRY_LICENSE}}` | [发行文件](https://pypi.org/project/pycountry/{{PYCOUNTRY_VERSION}}/#files) |
| cryptography | BD-J 输出应用签名 | {{CRYPTOGRAPHY_VERSION}} | `{{CRYPTOGRAPHY_LICENSE}}` | [发行文件](https://pypi.org/project/cryptography/{{CRYPTOGRAPHY_VERSION}}/#files) |

---

## libsndfile

- **文件** `_soundfile_data/libsndfile_{{WINDOWS_ARCHITECTURE}}.dll`，由 SoundFile 加载，用于检测 PCM 位深。
- **版本** {{LIBSNDFILE_VERSION}}
- **许可证** LGPL-2.1-or-later。随附许可文本位于 `_soundfile_data/COPYING`。Windows setup 编译的精简版保留内置音频格式。
- **源码** [libsndfile {{LIBSNDFILE_VERSION}}](https://github.com/libsndfile/libsndfile/tree/{{LIBSNDFILE_VERSION}})

---

## PyInstaller 运行时

- **文件：** 单目录包中的引导加载程序与冻结的 Python 运行时。
- **版本：** {{PYINSTALLER_VERSION}}
- **许可证：** PyInstaller 采用 **GPL-2.0-or-later**，并为引导加载程序对应用的影响提供运行时例外。请阅读当前 PyInstaller 的 `COPYING.txt`：https://github.com/pyinstaller/pyinstaller
- **源码：** https://github.com/pyinstaller/pyinstaller/releases/tag/v{{PYINSTALLER_VERSION}}

---
