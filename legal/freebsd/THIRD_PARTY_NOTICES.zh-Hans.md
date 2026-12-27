# 第三方许可声明（随附二进制文件）

**产品** BluraySubtitle（FreeBSD amd64，构建系统为 {{FREEBSD_VERSION}}）

© 2024 Haruite。BluraySubtitle 原创代码采用 [MIT 许可证](LICENSE)。与开源版 PyQt6 组合的桌面应用按 [GNU GPL 第 3 版](GPL-3.0.txt) 分发，不提供担保。独立工具和资源适用各自的许可证。getnative 移植部分保留[上游 MIT 声明](getnative-MIT.txt)。

[下载站](https://sbx.mysmy.top/tools/BluraySubtitle/)和 [GitHub Releases](https://github.com/Haruite/BluraySubtitle/releases) 提供独立的 `BluraySubtitle_sources.tar.xz`。请核对与程序包一致的提交和 SHA-256 记录。

---

## FFmpeg / FFprobe

- **文件** `libexec/ffmpeg`、`libexec/ffprobe` 及 FFmpeg 共享库
- **版本** {{FFMPEG_VERSION}}
- **许可证** {{FFMPEG_LICENSE}}。可用 `ffmpeg -L` 查看当前构建的许可条款。
- **源码** {{FFMPEG_SOURCE}}
- **许可原文** {{FFMPEG_LICENSE_FILES}}
- **商标政策** https://ffmpeg.org/legal.html

---

## FLAC / libFLAC

- **文件** `libexec/flac` 及 libFLAC 共享库
- **版本** {{FLAC_VERSION}}
- **许可证** {{FLAC_LICENSE}}
- **源码** {{FLAC_SOURCE}}
- **许可原文** {{FLAC_LICENSE_FILES}}

---

## fdkaac（命令行编码器）+ FDK-AAC（库）

### fdkaac

- **文件** `libexec/fdkaac`
- **版本** {{FDKAAC_VERSION}}
- **许可证** Zlib。附加声明见 [COPYING](fdkaac/COPYING)。
- **源码** {{FDKAAC_SOURCE}}

### Fraunhofer FDK AAC Codec Library

- **文件** fdkaac 加载的 libfdk-aac 共享库
- **版本** {{FDK_AAC_VERSION}}
- **许可证** {{FDK_AAC_LICENSE}}
- **源码** {{FDK_AAC_SOURCE}}
- **许可原文** {{FDK_AAC_LICENSE_FILES}}

---

## x264

- **文件** `libexec/x264`
- **版本** {{X264_VERSION}}
- **许可证** {{X264_LICENSE}}
- **源码** {{X264_SOURCE}}
- **许可原文** {{X264_LICENSE_FILES}}

---

## x265

- **文件** `libexec/x265` 及 libx265 共享库
- **版本** {{X265_VERSION}}
- **许可证** {{X265_LICENSE}}
- **源码** {{X265_SOURCE}}
- **许可原文** {{X265_LICENSE_FILES}}

---

## SVT-AV1（SvtAv1EncApp）

- **文件** `libexec/SvtAv1EncApp` 及 SVT-AV1 编码器共享库
- **版本** {{SVT_AV1_VERSION}}
- **许可证** {{SVT_AV1_LICENSE}} (BSD-3-Clause-Clear)
- **源码** {{SVT_AV1_SOURCE}}
- **许可原文** {{SVT_AV1_LICENSE_FILES}}

---

## tsMuxeR

- **文件** `libexec/tsMuxeR`
- **版本** {{TSMUXER_VERSION}}
- **许可证** [Apache-2.0](tsmuxer/LICENSE)
- **源码** {{TSMUXER_SOURCE}}

---

## dovi_tool

- **文件** `libexec/dovi_tool`
- **版本** {{DOVI_TOOL_VERSION}}
- **许可证** {{DOVI_TOOL_LICENSE}}
- **源码** {{DOVI_TOOL_SOURCE}}
- **许可原文** {{DOVI_TOOL_LICENSE_FILES}}

---

## hdr10plus_tool

- **文件** `libexec/hdr10plus_tool`
- **版本** {{HDR10PLUS_TOOL_VERSION}}
- **许可证** [MIT](hdr10plus_tool/LICENSE)
- **源码** {{HDR10PLUS_TOOL_SOURCE}}

---

## libudfread

- **文件** `lib/` 中的 libudfread 共享库
- **版本** {{LIBUDFREAD_VERSION}}
- **许可证** {{LIBUDFREAD_LICENSE}}
- **源码** {{LIBUDFREAD_SOURCE}}
- **许可原文** {{LIBUDFREAD_LICENSE_FILES}}

---

## libass

- **文件** `lib/` 中的 libass 共享库
- **版本** {{LIBASS_VERSION}}
- **许可证** {{LIBASS_LICENSE}}
- **源码** {{LIBASS_SOURCE}}
- **许可原文** {{LIBASS_LICENSE_FILES}}

---

## MKVToolNix

- **文件** `libexec/mkvmerge`、`libexec/mkvextract`、`libexec/mkvinfo`、`libexec/mkvpropedit`
- **版本** {{MKVTOOLNIX_VERSION}}
- **许可证** {{MKVTOOLNIX_LICENSE}}
- **源码** {{MKVTOOLNIX_SOURCE}}
- **许可原文** {{MKVTOOLNIX_LICENSE_FILES}}

---

## mpv

- **文件** `libexec/mpv` 及 `mpv/` 中的右键菜单
- **版本** {{MPV_VERSION}}
- **许可证** [GPL-2.0-or-later](mpv/LICENSE.GPL)，部分代码采用 [LGPL](mpv/LICENSE.LGPL)。
- **源码** {{MPV_SOURCE}}

### libplacebo 渲染库

- **文件** 链接到 `libexec/mpv` 的 libplacebo
- **版本** {{LIBPLACEBO_MPV_VERSION}}
- **许可证** [随附许可证及依赖声明](libplacebo-mpv/LICENSE)
- **源码** {{LIBPLACEBO_MPV_SOURCE}}

---

## uosc

- **文件** `mpv/scripts/uosc/`（含原生 Ziggy 辅助工具）及 `mpv/fonts/` 中的 uosc 字体
- **版本** {{UOSC_VERSION}}
- **许可证** [LGPL-2.1](uosc/LICENSE.LGPL)。Ziggy 依赖的许可声明见 `legal/uosc/`。
- **源码** {{UOSC_SOURCE}}
- [thumbfast](https://github.com/po5/thumbfast) 的原盘适配版按 MPL-2.0 分发。源码见 `mpv/scripts/thumbfast.lua`，许可见 `mpv/bluray-modules/LICENSE.thumbfast`。

## mpv-lazy 着色器

随附播放预设与着色器含有各自的[源码及许可声明](mpv_lazy_shaders/COPYRIGHT.zh-Hans.md)。

---

## VapourSynth 与 Python 共享运行时

程序与 VSScript 共用 `python/` 中的 CPython 及 NumPy。

### VapourSynth

- **文件** `{{SITE_PACKAGES}}/vapoursynth/`，包含核心、Python 模块、VSScript 和 VSPipe
- **版本** {{VAPOURSYNTH_VERSION}}
- **许可证** [LGPL-2.1-or-later](vapoursynth/COPYING.LESSER)
- **源码** {{VAPOURSYNTH_SOURCE}}

### CPython

- **文件** `python/` 中的解释器与标准库
- **版本** {{PYTHON_VERSION}}
- **许可证** {{PYTHON_LICENSE}}
- **源码** {{PYTHON_SOURCE}}
- **许可原文** {{PYTHON_LICENSE_FILES}}

### NumPy

- **文件** `{{SITE_PACKAGES}}/numpy/` 及随附原生库
- **版本** {{NUMPY_VERSION}}
- **许可证** {{NUMPY_LICENSE}}
- **源码** {{NUMPY_SOURCE}}
- **许可原文** {{NUMPY_LICENSE_FILES}}

### 原生滤镜插件

`plugins/` 中的原生滤镜使用下表所列的源码和版本。

| 组件 | 版本或修订 | 源码 | 随附许可文件目录 |
| --- | --- | --- | --- |
{{VAPOURSYNTH_COMPONENTS}}

---

## VapourSynth Editor

- **文件** `libexec/vsedit`
- **版本** {{VSEDIT_VERSION}}
- **许可证** [MIT](vsedit/LICENSE)
- **源码** {{VSEDIT_SOURCE}}

---

## Qt 与 PyQt6

### Qt

- **文件** `lib/` 中的 Qt 共享库及 `qt/` 中的插件和翻译
- **版本** {{QT_VERSION}}
- **许可证** [Qt 开源许可条款](https://doc.qt.io/qt-6/licensing.html)。各模块的具体条款见相应的许可声明。
- **源码** {{QT_SOURCE}}
- **许可原文** {{QT_LICENSE_FILES}}

### PyQt6

- **文件** `{{SITE_PACKAGES}}/PyQt6/` Python 绑定
- **版本** {{PYQT_VERSION}}
- **许可证** {{PYQT_LICENSE}}
- **源码** {{PYQT_SOURCE}}
- **许可原文** {{PYQT_LICENSE_FILES}}

---

## SoundFile 与 libsndfile

### SoundFile

- **文件** SoundFile Python 模块
- **版本** {{SOUNDFILE_VERSION}}
- **许可证** {{SOUNDFILE_LICENSE}}
- **源码** {{SOUNDFILE_SOURCE}}
- **许可原文** {{SOUNDFILE_LICENSE_FILES}}

### libsndfile

- **文件** `lib/libsndfile.so.1`
- **版本** {{LIBSNDFILE_VERSION}}
- **许可证** {{LIBSNDFILE_LICENSE}}
- **源码** {{LIBSNDFILE_SOURCE}}
- **许可原文** {{LIBSNDFILE_LICENSE_FILES}}

---

## 蓝光菜单文字识别

- [OpenCV](https://github.com/opencv/opencv) 在 CPU 上执行文字检测与识别。许可证见 `legal/opencv/`。
- [PP-OCRv6](https://github.com/PaddlePaddle/PaddleOCR) 小型检测和识别模型取自 [RapidOCR](https://pypi.org/project/rapidocr/)。`app/resource/menu-ocr/` 中的 `models.json` 记录来源、版本和校验值，`LICENSE` 随模型提供。

---

## Pillow 与 pycountry

### Pillow

- **文件** `{{SITE_PACKAGES}}/PIL/`
- **版本** {{PILLOW_VERSION}}
- **许可证** {{PILLOW_LICENSE}}
- **源码** {{PILLOW_SOURCE}}
- **许可原文** {{PILLOW_LICENSE_FILES}}

### pycountry

- **文件** `{{SITE_PACKAGES}}/pycountry/` 及随附的 ISO 数据集
- **版本** {{PYCOUNTRY_VERSION}}
- **许可证** {{PYCOUNTRY_LICENSE}}
- **源码** {{PYCOUNTRY_SOURCE}}
- **许可原文** {{PYCOUNTRY_LICENSE_FILES}}

---

## 文字转换与翻译

- [Cutlet](https://github.com/polm/cutlet) 和 [jaconv](https://pypi.org/project/jaconv/) 使用 MIT 许可，[Fugashi](https://github.com/polm/fugashi) 与 MeCab 的许可见随附的 `LICENSE` 和 `LICENSE.mecab`。[mojimoji](https://pypi.org/project/mojimoji/) 使用 Apache-2.0 许可。[UniDic Lite](https://pypi.org/project/unidic-lite/) 词典按需下载，缓存中包含 UniDic 的 BSD 许可。
- [OpenCC](https://github.com/BYVoid/OpenCC) 的中文转换库、配置和词典使用 [Apache-2.0 许可](https://github.com/BYVoid/OpenCC/blob/master/LICENSE)。
- [Argos 分词器](https://pypi.org/project/argos-translate-lt/)和 [SacreMoses](https://github.com/alvations/sacremoses) 使用 MIT 许可。这些组件随翻译引擎按需下载。引擎缓存内的 `.dist-info` 目录包含版本信息和许可文件。
- [CTranslate2](https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE) 使用 MIT 许可。Copyright (c) 2018- SYSTRAN. Copyright (c) 2019- The OpenNMT Authors.
- [SentencePiece](https://github.com/google/sentencepiece/blob/master/LICENSE) 使用 Apache-2.0 许可。[翻译模型](https://github.com/argosopentech/argospm-index)按需单独下载。

---

## 其他随附库

下表按 FreeBSD Ports 发布的许可声明列出其他随附库。Ports 提供的许可文件收集于 `legal/ports/`，随附 FreeBSD 基础系统库的许可原文位于 `legal/freebsd-base/`。

| 组件 | 版本 | 许可证 | 源码 |
| --- | --- | --- | --- |
{{ADDITIONAL_COMPONENTS}}
