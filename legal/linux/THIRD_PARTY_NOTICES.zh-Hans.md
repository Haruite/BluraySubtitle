# 第三方许可声明（随附二进制文件）

**产品：** BluraySubtitle（Linux，PyInstaller 单目录构建）

© 2024 Haruite。BluraySubtitle 原创代码采用 [MIT 许可证](LICENSE)。与开源版 PyQt6 组合的桌面应用按 [GNU GPL 第 3 版](GPL-3.0.txt) 分发，不提供担保。独立工具和资源适用各自的许可证。getnative 移植部分保留[上游 MIT 声明](getnative-MIT.txt)。

[下载站](https://sbx.mysmy.top/tools/BluraySubtitle/)和 [GitHub Releases](https://github.com/Haruite/BluraySubtitle/releases) 提供独立的 `BluraySubtitle_sources.tar.xz`。请核对与程序包一致的提交和 SHA-256 记录。

---

## FFmpeg / FFprobe

- **文件：** `linux/libexec/ffmpeg`, `linux/libexec/ffprobe`
- **版本：** `ffmpeg-{{FFMPEG_BUILD}}`
- **许可证：** 本次构建采用 GPL-2.0-or-later，具体许可见程序的 `-L` 输出。
- **源码：** https://github.com/FFmpeg/FFmpeg/tree/n{{FFMPEG_VERSION}}
- **商标政策：** https://ffmpeg.org/legal.html

---

## FLAC / libFLAC

- **文件：** `linux/libexec/flac` 与 libFLAC 共享库
- **版本：** {{FLAC_VERSION}}
- **许可证：** `flac` 命令行程序采用 GPL-2.0-or-later，`libFLAC` 库采用 BSD-3-Clause。
- **源码：** https://ftp.osuosl.org/pub/xiph/releases/flac/flac-{{FLAC_VERSION}}.tar.xz

---

## fdkaac / FDK-AAC

`fdkaac` v{{FDKAAC_VERSION}} 采用 Zlib 及[随附许可](fdkaac-COPYING.txt)。FDK-AAC v{{FDK_AAC_VERSION}} 采用 [Fraunhofer 许可](FDK-AAC-NOTICE.txt)，不授予专利权。

[fdkaac](https://github.com/nu774/fdkaac/tree/v{{FDKAAC_VERSION}}) · [FDK-AAC](https://github.com/mstorsjo/fdk-aac/tree/v{{FDK_AAC_VERSION}})

---

## x264

- **文件：** `linux/libexec/x264`
- **版本：** `{{X264_VERSION}}`
- **许可证：** GPL-2.0-or-later
- **源码：** https://code.videolan.org/videolan/x264

---

## x265

- **文件：** `linux/libexec/x265`
- **版本：** {{X265_VERSION}}
- **许可证：** GPL-2.0-or-later
- **源码：** https://github.com/Multicorewareinc/x265/tree/{{X265_VERSION}}

---

## SVT-AV1（SvtAv1EncApp）

- **文件：** `linux/libexec/SvtAv1EncApp`
- **版本：** v{{SVT_AV1_VERSION}}
- **许可证：** BSD-3-Clause-Clear / BSD-2-Clause
- **源码：** https://github.com/AOMediaCodec/SVT-AV1/tree/v{{SVT_AV1_VERSION}}

---

## tsMuxeR

- **文件：** `linux/libexec/tsMuxeR`
- **版本：** {{TSMUXER_VERSION}}
- **许可证：** Apache-2.0
- **源码：** https://github.com/Haruite/tsMuxer/tree/{{TSMUXER_VERSION}}

---

## dovi_tool

- **文件：** `linux/libexec/dovi_tool`
- **版本：** {{DOVI_TOOL_VERSION}}
- **许可证：** MIT
- **源码：** https://github.com/quietvoid/dovi_tool/tree/{{DOVI_TOOL_VERSION}}

---

## hdr10plus_tool

- **文件：** `linux/libexec/hdr10plus_tool`
- **版本：** {{HDR10PLUS_TOOL_VERSION}}
- **许可证：** MIT
- **源码：** https://github.com/quietvoid/hdr10plus_tool/tree/{{HDR10PLUS_TOOL_VERSION}}

---

## libbluray

[libbluray {{LIBBLURAY_VERSION}}](https://code.videolan.org/videolan/libbluray) · [LGPL-2.1](libbluray-copyright)

---

## libudfread

- **文件：** `libudfread.so`
- **版本：** {{LIBUDFREAD_VERSION}}
- **许可证：** LGPL-2.1-or-later
- **源码：** https://code.videolan.org/videolan/libudfread/-/tree/{{LIBUDFREAD_VERSION}}
- **许可原文：** `legal/libudfread-COPYING.txt`

---

## libass

- **文件：** `libass.so.9`
- **版本：** {{LIBASS_VERSION}}
- **许可证：** ISC
- **源码：** https://github.com/libass/libass/tree/{{LIBASS_VERSION}}

---

## MKVToolNix

- **文件：** `linux/libexec/mkvmerge`, `mkvextract`, `mkvinfo`, `mkvpropedit`
- **版本：** v{{MKVTOOLNIX_VERSION}}
- **许可证：** GPL-2.0
- **源码：** https://codeberg.org/mbunkus/mkvtoolnix/archive/release-{{MKVTOOLNIX_VERSION}}.zip
- **许可原文：** https://codeberg.org/mbunkus/mkvtoolnix/raw/branch/main/COPYING

---

## mpv

- **文件：** `linux/libexec/mpv` 与 `resource/mpv/` 中的右键菜单
- **版本：** {{MPV_VERSION}}
- **许可证：** GPL-2.0-or-later。其他许可的组件见上游 Copyright 文件。
- **源码：** https://github.com/mpv-player/mpv
- **许可原文：** https://github.com/mpv-player/mpv/blob/master/Copyright

---

## uosc

- {{UOSC_VERSION}} 版包含 `resource/mpv/scripts/uosc/` 和 `resource/mpv/fonts/`。[上游源码](https://github.com/tomasklaen/uosc)
- 按 LGPL-2.1 分发。[随附许可原文](uosc/LICENSE.LGPL)
- [thumbfast](https://github.com/po5/thumbfast) 的原盘适配版按 MPL-2.0 分发。源码见 `resource/mpv/scripts/thumbfast.lua`，许可见 `resource/mpv/bluray-modules/LICENSE.thumbfast`。

## mpv-lazy 着色器

- 程序包包含 mpv-lazy 2026FM 的着色器源码。[来源和许可](mpv_lazy_shaders/COPYRIGHT.zh-Hans.md)

---

## VapourSynth 与 Python 共享运行时

应用与 VSScript 共用 `_internal/` 中的 CPython 运行时和 NumPy 包。

### VapourSynth

- **文件：** `vapoursynth/` 中的核心库、Python 模块、VSScript 和 VSPipe
- **版本：** {{VAPOURSYNTH_VERSION}}
- **许可证：** LGPL-2.1-or-later
- **源码：** https://github.com/vapoursynth/vapoursynth/tree/{{VAPOURSYNTH_VERSION}}
- **随附许可原文：** [COPYING.LESSER](vapoursynth/COPYING.LESSER)

### CPython

- **文件：** `{{PYTHON_LIBRARY}}` 与 `linux/python/`
- **版本：** {{PYTHON_VERSION}}（{{PYTHON_ARCHITECTURE}}）
- **许可证：** PSF-2.0
- **源码：** https://www.python.org/ftp/python/{{PYTHON_VERSION}}/Python-{{PYTHON_VERSION}}.tgz
- **许可原文：** [CPython-LICENSE.txt](CPython-LICENSE.txt)

### GNU C Library

- **版本：** {{GLIBC_VERSION}}
- **文件：** `linux/glibc/`，包括对应架构的动态加载器。
- **随附版权和许可：** [glibc-copyright](glibc-copyright)

### 图形客户端库

包内包含 OpenGL、DRM、VA-API、VDPAU 和 Vulkan 客户端库，随附 [libglvnd](libglvnd0-copyright)、[libdrm](libdrm2-copyright)、[libva](libva2-copyright)、[libvdpau](libvdpau1-copyright) 和 [Vulkan 加载器](libvulkan1-copyright)的版权与许可文本。

### NumPy

- **文件：** `numpy/` 和随附的原生库
- **版本：** {{NUMPY_VERSION}}
- **许可证：** BSD-3-Clause
- **源码：** https://github.com/numpy/numpy/tree/v{{NUMPY_VERSION}}
- **随附许可原文：** `numpy-{{NUMPY_VERSION}}.dist-info/licenses/`

### 原生滤镜插件

下表列出本次构建实际收录的原生滤镜。版本来自安装记录或插件注册信息。

| 组件 | 版本／修订 | 随附文件 | 上游与许可 |
| --- | --- | --- | --- |
{{VAPOURSYNTH_COMPONENTS}}

ZNEDI3 随附[插件本身及 GraphEngine、VSXX 的许可原文](vapoursynth/components/znedi3/)。

---

## VapourSynth Editor

- **文件：** `linux/libexec/vsedit`
- **版本：** {{VSEDIT_VERSION}}
- **许可证：** MIT
- **源码：** https://github.com/YomikoR/VapourSynth-Editor/tree/{{VSEDIT_VERSION}}

---

## Qt 与 PyQt6

### Qt

- **文件：** 位于 `linux/qt/` 中的两套 Qt 共享库和平台插件。
- **版本：** {{QT_VERSION}} / 6.6.3
- **许可证：** Qt 的开源许可，其中提供该选项的库模块采用 LGPL-3.0。详情见各模块的上游声明。
- **源码：** https://code.qt.io/cgit/qt/qtbase.git/tag/?h=v{{QT_VERSION}}
- **许可条款：** https://doc.qt.io/qt-6/licensing.html

### PyQt6

- **文件：** `linux/qt/*/PyQt6/` 中的 Python 绑定
- **版本：** {{PYQT_VERSION}} / 6.6.1
- **许可证：** GPL-3.0
- **源码：** https://www.riverbankcomputing.com/software/pyqt/download

---

## SoundFile 与 libsndfile

### SoundFile

- **文件：** SoundFile Python 模块
- **版本：** {{SOUNDFILE_VERSION}}
- **许可证：** BSD-3-Clause
- **源码：** https://github.com/bastibe/python-soundfile

### libsndfile

- **文件：** SoundFile 用于检测 PCM 位深的 libsndfile 共享库。
- **版本：** {{LIBSNDFILE_VERSION}}
- **许可证：** LGPL-2.1-or-later
- **源码：** https://github.com/libsndfile/libsndfile/tree/{{LIBSNDFILE_VERSION}}

---

## 蓝光菜单文字识别

- [OpenCV](https://github.com/opencv/opencv) {{OPENCV_VERSION}} 在 CPU 上执行文字检测与识别。许可证见 `legal/opencv/`。
- [PP-OCRv6](https://github.com/PaddlePaddle/PaddleOCR) 小型检测和识别模型取自 [RapidOCR](https://pypi.org/project/rapidocr/)。`resource/menu-ocr/` 中的 `models.json` 记录来源、版本和校验值，`LICENSE` 随模型提供。

---

## Python 库

### cryptography

- **用途** BD-J 输出应用签名
- **版本** {{CRYPTOGRAPHY_VERSION}}
- **许可证** Apache-2.0 OR BSD-3-Clause
- **源码** https://pypi.org/project/cryptography/{{CRYPTOGRAPHY_VERSION}}/

### Pillow

- **文件：** `PIL/` 图像库
- **版本：** {{PILLOW_VERSION}}
- **许可证：** HPND
- **源码：** https://github.com/python-pillow/Pillow/tree/{{PILLOW_VERSION}}

### pycountry

- **文件：** pycountry 和 `pycountry/databases/` 中的 ISO 数据集
- **版本：** {{PYCOUNTRY_VERSION}}
- **许可证：** LGPL-2.1-only，数据集许可见上游声明。
- **源码：** https://github.com/pycountry/pycountry

---

## 文字转换与翻译

- [Cutlet](https://github.com/polm/cutlet) 和 [jaconv](https://pypi.org/project/jaconv/) 使用 MIT 许可，[Fugashi](https://github.com/polm/fugashi) 与 MeCab 的许可见随附的 `LICENSE` 和 `LICENSE.mecab`。[mojimoji](https://pypi.org/project/mojimoji/) 使用 Apache-2.0 许可。[UniDic Lite](https://pypi.org/project/unidic-lite/) 词典按需下载，缓存中包含 UniDic 的 BSD 许可。
- [OpenCC](https://github.com/BYVoid/OpenCC) 的中文转换库、配置和词典使用 [Apache-2.0 许可](https://github.com/BYVoid/OpenCC/blob/master/LICENSE)。
- [Argos 分词器](https://pypi.org/project/argos-translate-lt/)和 [SacreMoses](https://github.com/alvations/sacremoses) 使用 MIT 许可。这些组件随翻译引擎按需下载。引擎缓存内的 `.dist-info` 目录包含版本信息和许可文件。
- [CTranslate2](https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE) 使用 MIT 许可。Copyright (c) 2018- SYSTRAN. Copyright (c) 2019- The OpenNMT Authors.
- [SentencePiece](https://github.com/google/sentencepiece/blob/master/LICENSE) 使用 Apache-2.0 许可。[翻译模型](https://github.com/argosopentech/argospm-index)按需单独下载。

---

## PyInstaller 运行时

- **文件：** 单目录包中的引导加载程序与冻结的 Python 运行时。
- **版本：** {{PYINSTALLER_VERSION}}
- **许可证：** GPL-2.0-or-later，含 PyInstaller 引导加载程序例外。
- **源码：** https://github.com/pyinstaller/pyinstaller/releases/tag/v{{PYINSTALLER_VERSION}}
- **许可原文：** https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt

---
