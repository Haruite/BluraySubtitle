# Third-party notices (bundled binaries)

**Product:** BluraySubtitle (Linux, PyInstaller one-folder build)

© 2024 Haruite. Original BluraySubtitle code is available under the [MIT license](LICENSE). The desktop application combined with open-source PyQt6 is distributed under [GNU GPL version 3](GPL-3.0.txt), without warranty. Independent tools and assets retain their own terms. The getnative adaptation retains its [upstream MIT notice](getnative-MIT.txt).

Find `BluraySubtitle_sources.tar.xz` alongside the binary downloads on the [download site](https://sbx.mysmy.top/tools/BluraySubtitle/) and [GitHub Releases](https://github.com/Haruite/BluraySubtitle/releases). Check the build commit and the SHA-256 records against the included manifest.

---

## FFmpeg / FFprobe

- **Files:** `linux/libexec/ffmpeg`, `linux/libexec/ffprobe`
- **Version:** `ffmpeg-{{FFMPEG_BUILD}}`
- **License:** GPL-2.0-or-later in this build; see the program’s `-L` output for build-specific terms.
- **Source:** https://github.com/FFmpeg/FFmpeg/tree/n{{FFMPEG_VERSION}}
- **Trademark policy:** https://ffmpeg.org/legal.html

---

## FLAC / libFLAC

- **Files:** `linux/libexec/flac` and the shared libFLAC
- **Version:** {{FLAC_VERSION}}
- **License:** The `flac` command line uses GPL-2.0-or-later. The `libFLAC` library uses BSD-3-Clause.
- **Source:** https://ftp.osuosl.org/pub/xiph/releases/flac/flac-{{FLAC_VERSION}}.tar.xz

---

## fdkaac / FDK-AAC

`fdkaac` v{{FDKAAC_VERSION}} uses Zlib and the [included terms](fdkaac-COPYING.txt). FDK-AAC v{{FDK_AAC_VERSION}} uses the [Fraunhofer license](FDK-AAC-NOTICE.txt), which grants no patent rights.

[fdkaac](https://github.com/nu774/fdkaac/tree/v{{FDKAAC_VERSION}}) · [FDK-AAC](https://github.com/mstorsjo/fdk-aac/tree/v{{FDK_AAC_VERSION}})

---

## x264

- **Files:** `linux/libexec/x264`
- **Version:** `{{X264_VERSION}}`
- **License:** GPL-2.0-or-later
- **Source:** https://code.videolan.org/videolan/x264

---

## x265

- **Files:** `linux/libexec/x265`
- **Version:** {{X265_VERSION}}
- **License:** GPL-2.0-or-later
- **Source:** https://github.com/Multicorewareinc/x265/tree/{{X265_VERSION}}

---

## SVT-AV1 (SvtAv1EncApp)

- **Files:** `linux/libexec/SvtAv1EncApp`
- **Version:** v{{SVT_AV1_VERSION}}
- **License:** BSD-3-Clause-Clear / BSD-2-Clause
- **Source:** https://github.com/AOMediaCodec/SVT-AV1/tree/v{{SVT_AV1_VERSION}}

---

## tsMuxeR

- **Files:** `linux/libexec/tsMuxeR`
- **Version:** {{TSMUXER_VERSION}}
- **License:** Apache-2.0
- **Source:** https://github.com/Haruite/tsMuxer/tree/{{TSMUXER_VERSION}}

---

## dovi_tool

- **Files:** `linux/libexec/dovi_tool`
- **Version:** {{DOVI_TOOL_VERSION}}
- **License:** MIT
- **Source:** https://github.com/quietvoid/dovi_tool/tree/{{DOVI_TOOL_VERSION}}

---

## hdr10plus_tool

- **Files:** `linux/libexec/hdr10plus_tool`
- **Version:** {{HDR10PLUS_TOOL_VERSION}}
- **License:** MIT
- **Source:** https://github.com/quietvoid/hdr10plus_tool/tree/{{HDR10PLUS_TOOL_VERSION}}

---

## libbluray

[libbluray {{LIBBLURAY_VERSION}}](https://code.videolan.org/videolan/libbluray) · [LGPL-2.1](libbluray-copyright)

---

## libudfread

- **Files:** `libudfread.so`
- **Version:** {{LIBUDFREAD_VERSION}}
- **License:** LGPL-2.1-or-later
- **Source:** https://code.videolan.org/videolan/libudfread/-/tree/{{LIBUDFREAD_VERSION}}
- **License text:** `legal/libudfread-COPYING.txt`

---

## libass

- **Files:** `libass.so.9`
- **Version:** {{LIBASS_VERSION}}
- **License:** ISC
- **Source:** https://github.com/libass/libass/tree/{{LIBASS_VERSION}}

---

## MKVToolNix

- **Files:** `linux/libexec/mkvmerge`, `mkvextract`, `mkvinfo`, `mkvpropedit`
- **Version:** v{{MKVTOOLNIX_VERSION}}
- **License:** GPL-2.0
- **Source:** https://codeberg.org/mbunkus/mkvtoolnix/archive/release-{{MKVTOOLNIX_VERSION}}.zip
- **License text:** https://codeberg.org/mbunkus/mkvtoolnix/raw/branch/main/COPYING

---

## mpv

- **Files:** `linux/libexec/mpv` and the context menus in `resource/mpv/`
- **Version:** {{MPV_VERSION}}
- **License:** GPL-2.0-or-later. See the upstream Copyright file for portions under other terms.
- **Source:** https://github.com/mpv-player/mpv
- **License text:** https://github.com/mpv-player/mpv/blob/master/Copyright

---

## uosc

- Version {{UOSC_VERSION}} includes `resource/mpv/scripts/uosc/` and `resource/mpv/fonts/`. [Upstream source](https://github.com/tomasklaen/uosc)
- Distributed under LGPL-2.1. [Bundled license](uosc/LICENSE.LGPL)
- The Blu-ray adaptation of [thumbfast](https://github.com/po5/thumbfast) is distributed under MPL-2.0. See `resource/mpv/scripts/thumbfast.lua` for source and `resource/mpv/bluray-modules/LICENSE.thumbfast` for the license.

## mpv-lazy shaders

- The package includes the shader source files from mpv-lazy 2026FM. [Sources and licenses](mpv_lazy_shaders/COPYRIGHT.md)

---

## Shared VapourSynth and Python runtime

The application and VSScript share the CPython runtime and NumPy package in `_internal/`.

### VapourSynth

- **Files:** `vapoursynth/` including the core, the Python module, VSScript and VSPipe
- **Version:** {{VAPOURSYNTH_VERSION}}
- **License:** LGPL-2.1-or-later
- **Source:** https://github.com/vapoursynth/vapoursynth/tree/{{VAPOURSYNTH_VERSION}}
- **Bundled license text:** [COPYING.LESSER](vapoursynth/COPYING.LESSER)

### CPython

- **Files:** `{{PYTHON_LIBRARY}}` and `linux/python/`
- **Version:** {{PYTHON_VERSION}} ({{PYTHON_ARCHITECTURE}})
- **License:** PSF-2.0
- **Source:** https://www.python.org/ftp/python/{{PYTHON_VERSION}}/Python-{{PYTHON_VERSION}}.tgz
- **License text:** [CPython-LICENSE.txt](CPython-LICENSE.txt)

### GNU C Library

- **Version:** {{GLIBC_VERSION}}
- **Files:** `linux/glibc/`, including the dynamic loader for the target architecture.
- **Bundled copyright and licenses:** [glibc-copyright](glibc-copyright)

### Graphics client libraries

The package includes the client libraries for OpenGL, DRM, VA-API, VDPAU and Vulkan. Their copyright and license texts are included for [libglvnd](libglvnd0-copyright), [libdrm](libdrm2-copyright), [libva](libva2-copyright), [libvdpau](libvdpau1-copyright) and the [Vulkan loader](libvulkan1-copyright).

### NumPy

- **Files:** `numpy/` and its bundled native libraries
- **Version:** {{NUMPY_VERSION}}
- **License:** BSD-3-Clause
- **Source:** https://github.com/numpy/numpy/tree/v{{NUMPY_VERSION}}
- **Bundled license texts:** `numpy-{{NUMPY_VERSION}}.dist-info/licenses/`

### Native filter plugins

The table lists the native filters in this build. Versions come from the installation record or the registered plugin version.

| Component | Version / revision | Bundled file | Upstream and license |
| --- | --- | --- | --- |
{{VAPOURSYNTH_COMPONENTS}}

ZNEDI3 includes the [plugin, GraphEngine, and VSXX licenses](vapoursynth/components/znedi3/).

---

## VapourSynth Editor

- **Files:** `linux/libexec/vsedit`
- **Version:** {{VSEDIT_VERSION}}
- **License:** MIT
- **Source:** https://github.com/YomikoR/VapourSynth-Editor/tree/{{VSEDIT_VERSION}}

---

## Qt and PyQt6

### Qt

- **Files:** Qt libraries and platform plugins for both variants under `linux/qt/`.
- **Version:** {{QT_VERSION}} / 6.6.3
- **License:** Open-source Qt terms, including LGPL-3.0 for the library modules that offer that option. See each module’s upstream notices.
- **Source:** https://code.qt.io/cgit/qt/qtbase.git/tag/?h=v{{QT_VERSION}}
- **License terms:** https://doc.qt.io/qt-6/licensing.html

### PyQt6

- **Files:** `linux/qt/*/PyQt6/` Python bindings
- **Version:** {{PYQT_VERSION}} / 6.6.1
- **License:** GPL-3.0
- **Source:** https://www.riverbankcomputing.com/software/pyqt/download

---

## SoundFile and libsndfile

### SoundFile

- **Files:** SoundFile Python module
- **Version:** {{SOUNDFILE_VERSION}}
- **License:** BSD-3-Clause
- **Source:** https://github.com/bastibe/python-soundfile

### libsndfile

- **Files:** The shared libsndfile loaded by SoundFile for PCM bit-depth detection.
- **Version:** {{LIBSNDFILE_VERSION}}
- **License:** LGPL-2.1-or-later
- **Source:** https://github.com/libsndfile/libsndfile/tree/{{LIBSNDFILE_VERSION}}

---

## Blu-ray menu text recognition

- [OpenCV](https://github.com/opencv/opencv) {{OPENCV_VERSION}} runs detection and recognition on the CPU. See `legal/opencv/` for licenses.
- The small [PP-OCRv6](https://github.com/PaddlePaddle/PaddleOCR) detector and recognizer come from [RapidOCR](https://pypi.org/project/rapidocr/). The `resource/menu-ocr/` directory contains the model source, release and checksums in `models.json` and the accompanying `LICENSE`.

---

## Python libraries

### cryptography

- **Use** BD-J application signing
- **Version** {{CRYPTOGRAPHY_VERSION}}
- **License** Apache-2.0 OR BSD-3-Clause
- **Source** https://pypi.org/project/cryptography/{{CRYPTOGRAPHY_VERSION}}/

### Pillow

- **Files:** `PIL/` image library
- **Version:** {{PILLOW_VERSION}}
- **License:** HPND
- **Source:** https://github.com/python-pillow/Pillow/tree/{{PILLOW_VERSION}}

### pycountry

- **Files:** pycountry and the ISO datasets in `pycountry/databases/`
- **Version:** {{PYCOUNTRY_VERSION}}
- **License:** LGPL-2.1-only. See the upstream notices for the datasets.
- **Source:** https://github.com/pycountry/pycountry

---

## Text conversion and translation

- [Cutlet](https://github.com/polm/cutlet) and [jaconv](https://pypi.org/project/jaconv/) use the MIT license. See the bundled `LICENSE` and `LICENSE.mecab` for [Fugashi](https://github.com/polm/fugashi) and MeCab. [mojimoji](https://pypi.org/project/mojimoji/) uses Apache-2.0. The [UniDic Lite](https://pypi.org/project/unidic-lite/) dictionary downloads on demand and includes the UniDic BSD license in its cache.
- [OpenCC](https://github.com/BYVoid/OpenCC) provides the Chinese conversion library, profiles and dictionaries under the [Apache-2.0 license](https://github.com/BYVoid/OpenCC/blob/master/LICENSE).
- [Argos tokenizers](https://pypi.org/project/argos-translate-lt/) and [SacreMoses](https://github.com/alvations/sacremoses) use the MIT license. These components are downloaded on demand. Their `.dist-info` directories in the engine cache contain version and license information.
- [CTranslate2](https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE) uses the MIT license. Copyright (c) 2018- SYSTRAN. Copyright (c) 2019- The OpenNMT Authors.
- [SentencePiece](https://github.com/google/sentencepiece/blob/master/LICENSE) uses the Apache-2.0 license. [Translation models](https://github.com/argosopentech/argospm-index) are downloaded separately on demand.

---

## PyInstaller runtime

- **Files:** Bootloader and frozen Python runtime in the one-folder bundle.
- **Version:** {{PYINSTALLER_VERSION}}
- **License:** GPL-2.0-or-later with the PyInstaller bootloader exception.
- **Source:** https://github.com/pyinstaller/pyinstaller/releases/tag/v{{PYINSTALLER_VERSION}}
- **License text:** https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt

---
