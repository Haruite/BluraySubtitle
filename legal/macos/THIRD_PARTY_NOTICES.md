# Third-party notices (bundled binaries)

**Product:** BluraySubtitle (macOS, {{PYTHON_ARCHITECTURE}})

© 2024 Haruite. Original BluraySubtitle code is available under the [MIT license](BluraySubtitle-LICENSE.txt). The desktop application combined with open-source PyQt6 is distributed under [GNU GPL version 3](GPL-3.0.txt), without warranty. Independent tools and assets retain their own terms. The getnative adaptation retains its [upstream MIT notice](getnative-MIT.txt).

Find `BluraySubtitle_sources.tar.xz` alongside the binary downloads on the [download site](https://sbx.mysmy.top/tools/BluraySubtitle/) and [GitHub Releases](https://github.com/Haruite/BluraySubtitle/releases). Check the build commit and the SHA-256 records against the included manifest.

---

## thumbfast

- The Blu-ray adaptation of [thumbfast](https://github.com/po5/thumbfast) is distributed under MPL-2.0. See `mpv-defaults/scripts/thumbfast.lua` for source and `mpv-defaults/bluray-modules/LICENSE.thumbfast` for the license.

---

## FFmpeg / FFprobe

- **Files:** `bin/ffmpeg`, `bin/ffprobe`
- **Version:** `ffmpeg-{{FFMPEG_VERSION}}`
- **License:** LGPL-2.1-or-later as built. The bundled program prints its license with `-L`.
- **Source:** https://github.com/FFmpeg/FFmpeg/tree/n{{FFMPEG_VERSION}}
- **Trademark policy:** https://ffmpeg.org/legal.html

---

## FLAC / libFLAC

- **Files:** `bin/flac`
- **Version:** {{FLAC_VERSION}}
- **License:** The `flac` command line uses GPL-2.0-or-later. The `libFLAC` library uses BSD-3-Clause.
- **Source:** https://ftp.osuosl.org/pub/xiph/releases/flac/flac-{{FLAC_VERSION}}.tar.xz

---

## fdkaac / FDK-AAC

`fdkaac` v{{FDKAAC_VERSION}} uses Zlib and the [included terms](fdkaac/COPYING). FDK-AAC v{{FDK_AAC_VERSION}} uses the [Fraunhofer license](fdk-aac/NOTICE), which grants no patent rights.

[fdkaac](https://github.com/nu774/fdkaac/tree/v{{FDKAAC_VERSION}}) · [FDK-AAC](https://github.com/mstorsjo/fdk-aac/tree/v{{FDK_AAC_VERSION}})

---

## x264

- **Files:** `bin/x264`
- **Version:** `{{X264_VERSION}}`
- **License:** GPL-2.0-or-later
- **Source:** https://code.videolan.org/videolan/x264

---

## x265

- **Files:** `bin/x265`
- **Version:** {{X265_VERSION}}
- **License:** GPL-2.0-or-later
- **Source:** https://github.com/Multicorewareinc/x265/tree/{{X265_VERSION}}

---

## SVT-AV1 (SvtAv1EncApp)

- **Files:** `bin/SvtAv1EncApp`
- **Version:** v{{SVT_AV1_VERSION}}
- **License:** BSD-3-Clause-Clear / BSD-2-Clause
- **Source:** https://github.com/AOMediaCodec/SVT-AV1/tree/v{{SVT_AV1_VERSION}}

---

## tsMuxeR

- **Files:** `bin/tsMuxeR`
- **Version:** {{TSMUXER_VERSION}}
- **License:** Apache-2.0
- **Source:** https://github.com/Haruite/tsMuxer/tree/{{TSMUXER_VERSION}}

---

## dovi_tool

- **Files:** `bin/dovi_tool`
- **Version:** {{DOVI_TOOL_VERSION}}
- **License:** MIT
- **Source:** https://github.com/quietvoid/dovi_tool/tree/{{DOVI_TOOL_VERSION}}

---

## hdr10plus_tool

- **Files:** `bin/hdr10plus_tool`
- **Version:** {{HDR10PLUS_TOOL_VERSION}}
- **License:** MIT
- **Source:** https://github.com/quietvoid/hdr10plus_tool/tree/{{HDR10PLUS_TOOL_VERSION}}

---

## libudfread

- **Files:** `lib/libudfread.dylib`
- **Version:** {{LIBUDFREAD_VERSION}}
- **License:** LGPL-2.1-or-later
- **Source:** https://code.videolan.org/videolan/libudfread/-/tree/{{LIBUDFREAD_VERSION}}
- **License text:** `legal/libudfread/`

---

## libass

- **Files:** `lib/libass.9.dylib`
- **Version:** {{LIBASS_VERSION}}
- **License:** ISC
- **Source:** https://github.com/libass/libass/tree/{{LIBASS_VERSION}}

---

## MKVToolNix

- **Files:** `bin/mkvmerge`, `mkvextract`, `mkvinfo`, `mkvpropedit`
- **Version:** v{{MKVTOOLNIX_VERSION}}
- **License:** GPL-2.0
- **Source:** https://codeberg.org/mbunkus/mkvtoolnix/archive/release-{{MKVTOOLNIX_VERSION}}.zip
- **License text:** https://codeberg.org/mbunkus/mkvtoolnix/raw/branch/main/COPYING

---

## Shared VapourSynth and Python runtime

The application and VSScript share the CPython runtime and NumPy package in `Contents/Resources/Runtime/`.

### VapourSynth

- **Files:** `{{SITE_PACKAGES}}/vapoursynth/` including the core, the Python module, VSScript and VSPipe
- **Version:** {{VAPOURSYNTH_VERSION}}
- **License:** LGPL-2.1-or-later
- **Source:** https://github.com/vapoursynth/vapoursynth/tree/{{VAPOURSYNTH_VERSION}}
- **Bundled license text:** [COPYING.LESSER](vapoursynth/COPYING.LESSER)

### CPython

- **Files:** `python/lib/libpython.dylib` and `python/`
- **Version:** {{PYTHON_VERSION}} ({{PYTHON_ARCHITECTURE}})
- **License:** PSF-2.0
- **Source:** https://www.python.org/ftp/python/{{PYTHON_VERSION}}/Python-{{PYTHON_VERSION}}.tgz
- **License text:** [CPython-LICENSE.txt](CPython-LICENSE.txt)

### NumPy

- **Files:** `{{SITE_PACKAGES}}/numpy/` and its bundled native libraries
- **Version:** {{NUMPY_VERSION}}
- **License:** BSD-3-Clause
- **Source:** https://github.com/numpy/numpy/tree/v{{NUMPY_VERSION}}
- **Bundled license texts:** `{{SITE_PACKAGES}}/numpy-{{NUMPY_VERSION}}.dist-info/licenses/`

### Native filter plugins

The table lists the native filters in this build. Versions come from the installation record or the registered plugin version.

| Component | Version / revision | Bundled file | Upstream and license |
| --- | --- | --- | --- |
{{VAPOURSYNTH_COMPONENTS}}

ZNEDI3 includes the [plugin, GraphEngine, and VSXX licenses](znedi3/).

---

## VapourSynth Editor

- **Files:** `bin/vsedit`
- **Version:** {{VSEDIT_VERSION}}
- **License:** MIT
- **Source:** https://github.com/YomikoR/VapourSynth-Editor/tree/{{VSEDIT_VERSION}}

---

## Qt and PyQt6

### Qt

- **Files:** Qt libraries and platform plugins for both variants under `qt/`.
- **Version:** {{QT_VERSION}} / 6.6.3
- **License:** Open-source Qt terms, including LGPL-3.0 for the library modules that offer that option. See each module’s upstream notices.
- **Source:** https://code.qt.io/cgit/qt/qtbase.git/tag/?h=v{{QT_VERSION}}
- **License terms:** https://doc.qt.io/qt-6/licensing.html

### PyQt6

- **Files:** `qt/*/PyQt6/` Python bindings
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

- [OpenCV](https://github.com/opencv/opencv) runs detection and recognition on the CPU. See `legal/opencv/` for licenses.
- The small [PP-OCRv6](https://github.com/PaddlePaddle/PaddleOCR) detector and recognizer come from [RapidOCR](https://pypi.org/project/rapidocr/). The `app/resource/menu-ocr/` directory contains the model source, release and checksums in `models.json` and the accompanying `LICENSE`.

---

## Pillow and pycountry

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

## Additional bundled libraries

| Component | Version / revision | Source and license |
| --- | --- | --- |
{{ADDITIONAL_COMPONENTS}}
