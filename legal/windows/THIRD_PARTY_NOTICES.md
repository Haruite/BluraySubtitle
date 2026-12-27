# Third-party notices (bundled binaries)

**Product:** BluraySubtitle (Windows, PyInstaller one-folder build)

© 2024 Haruite. Original BluraySubtitle code is available under the [MIT license](LICENSE). The desktop application combined with open-source PyQt6 is distributed under [GNU GPL version 3](GPL-3.0.txt), without warranty. Independent tools and assets retain their own terms. The getnative adaptation retains its [upstream MIT notice](getnative-MIT.txt).

Find `BluraySubtitle_sources.tar.xz` alongside the binary downloads on the [download site](https://sbx.mysmy.top/tools/BluraySubtitle/) and [GitHub Releases](https://github.com/Haruite/BluraySubtitle/releases). Check the build commit and the SHA-256 records against the included manifest.

---

## 7-Zip

- **Files:** `7z.exe`, `7z.dll`
- **Version:** {{SEVEN_ZIP_VERSION}}
- **License:** GNU LGPL with BSD-3-Clause portions and the unRAR restriction
- **License text:** bundled at `legal/7zip/License.txt`; upstream: https://www.7-zip.org/license.txt
- **Source:** https://github.com/ip7z/7zip/tree/{{SEVEN_ZIP_VERSION}}

---

<!-- windows:standard -->
## mpv and uosc

- [mpv v{{MPV_VERSION}}](https://github.com/mpv-player/mpv/tree/v{{MPV_VERSION}}) shares the FFmpeg libraries below. See `legal/mpv/Copyright` and the accompanying GPL and LGPL texts.
- [libbluray {{LIBBLURAY_VERSION}}](https://code.videolan.org/videolan/libbluray) provides Blu-ray playback. The player’s native dependencies and notices are in `legal/mpv/`.
- [uosc {{UOSC_VERSION}}](https://github.com/tomasklaen/uosc/tree/{{UOSC_VERSION}}) includes Ziggy. See `legal/uosc/LICENSE.LGPL` and `legal/mpv_lazy_shaders/` for the control and shader licenses.
- The Blu-ray adaptation of [thumbfast](https://github.com/po5/thumbfast) is distributed under MPL-2.0. See `mpv-defaults/scripts/thumbfast.lua` for source and `mpv-defaults/bluray-modules/LICENSE.thumbfast` for the license.

---

<!-- /windows -->
## FFmpeg / FFprobe

- **Files:** `ffmpeg.exe`, `ffprobe.exe`
- **Shipped build:** `ffmpeg-{{FFMPEG_BUILD}}`
- **License:** GPL v3
- **Source for this build:** https://github.com/FFmpeg/FFmpeg/tree/n{{FFMPEG_VERSION}}

**Trademark:** If you redistribute FFmpeg binaries, follow FFmpeg’s trademark policy: https://ffmpeg.org/legal.html

---

## FLAC / libFLAC

- **Files:** `flac.exe`, `libFLAC.dll`
- **Version:** {{FLAC_VERSION}}
- **License:** The `flac` command line uses GPL-2.0-or-later. The `libFLAC` library uses BSD-3-Clause.
- **Source:** https://ftp.osuosl.org/pub/xiph/releases/flac/flac-{{FLAC_VERSION}}.tar.xz

---

## fdkaac / FDK-AAC

`fdkaac` v{{FDKAAC_VERSION}} uses Zlib and the [included terms](fdkaac-COPYING.txt). FDK-AAC v{{FDK_AAC_VERSION}} uses the [Fraunhofer license](FDK-AAC-NOTICE.txt), which grants no patent rights.

[fdkaac](https://github.com/nu774/fdkaac/tree/v{{FDKAAC_VERSION}}) · [FDK-AAC](https://github.com/mstorsjo/fdk-aac/tree/v{{FDK_AAC_VERSION}})

---

## x264

- **Files:** `x264.exe`, `/usr/bin/x264`
- **Version:** `{{X264_VERSION}}`
- **License:** GPL-2.0-or-later
- **Official repository:** https://code.videolan.org/videolan/x264.git
- **Build note:** MSYS2 {{WINDOWS_MSYS2_ENVIRONMENT}} builds the unmodified official source as an 8/10-bit CLI with {{X264_OPTIMIZATIONS}}.

---

## x265

- **Files:** `x265.exe`, `/usr/bin/x265`
- **Version:** {{X265_VERSION}}
- **License:** GPL-2.0-or-later
- **Source for this build:** https://github.com/Multicorewareinc/x265/tree/{{X265_VERSION}}
- **Build note:** built from the official source as a statically linked 8/10/12-bit multilib CLI with native HDR10+ JSON input support on the target platform. The managed build adds the missing `<cstdint>` include to upstream `dynamicHDR10/json11/json11.cpp` for compatibility with current C++ compilers.

---

## SVT-AV1 (SvtAv1EncApp)

- **Files:** `SvtAv1EncApp.exe`
- **Version:** v{{SVT_AV1_VERSION}}
- **License:** BSD-3-Clause-Clear / BSD-2-Clause
- **Source:** https://github.com/AOMediaCodec/SVT-AV1/archive/refs/tags/v{{SVT_AV1_VERSION}}.zip
- **Build note:** The bundled Windows encoder is built from this unmodified upstream tag.

---

## tsMuxeR

- **Files:** `tsMuxeR.exe`
- **Version:** {{TSMUXER_VERSION}}
- **License:** Apache-2.0
- **Source:** https://github.com/Haruite/tsMuxer/archive/{{TSMUXER_VERSION}}.zip

---

## dovi_tool

- **Files:** `dovi_tool.exe`
- **Version:** {{DOVI_TOOL_VERSION}}
- **License:** MIT
- **Source:** https://github.com/quietvoid/dovi_tool/archive/refs/tags/{{DOVI_TOOL_VERSION}}.zip
<!-- windows:compat -->
- The Rust standard library and CLI are built for `x86_64-win7-windows-msvc`.
<!-- /windows -->

---

## hdr10plus_tool

- **Files:** `hdr10plus_tool.exe`, `/usr/bin/hdr10plus_tool`
- **Version:** {{HDR10PLUS_TOOL_VERSION}}
- **License:** MIT
- **Source for this build:** https://github.com/quietvoid/hdr10plus_tool/tree/{{HDR10PLUS_TOOL_VERSION}}
<!-- windows:standard -->
- **Build note:** Windows setup downloads the official MSVC release; Linux setup downloads the official musl release built upstream with its internal font feature. The tool is not compiled locally.
<!-- /windows -->
<!-- windows:compat -->
- The Rust standard library and CLI are built for `x86_64-win7-windows-msvc`.
<!-- /windows -->

---

## libudfread

- **Files:** `libudfread.dll`
- **Version:** {{LIBUDFREAD_VERSION}}
- **License:** LGPL-2.1-or-later
- **Source:** https://download.videolan.org/pub/videolan/libudfread/libudfread-{{LIBUDFREAD_VERSION}}.tar.xz
- **License text:** `legal/libudfread-COPYING.txt`

---

## libass

- **Files:** `libass-9.dll`
- **Version:** {{LIBASS_VERSION}}
- **License:** ISC
- **Source:** https://github.com/libass/libass/archive/refs/tags/{{LIBASS_VERSION}}.zip
- **Build:** MSYS2 {{WINDOWS_MSYS2_ENVIRONMENT}} builds the shared library and statically links its non-system dependencies. The build uses Windows DirectWrite/GDI for fonts (`-Dfontconfig=disabled`) and enables libunibreak and {{LIBASS_ASSEMBLY}} assembly. The packaged DLL imports only Windows system DLLs.
- **Statically linked components:** FreeType (FTL/GPL), FriBidi (LGPL-2.1-or-later), HarfBuzz (MIT), libunibreak (Zlib), GNU libiconv/gettext (LGPL), GLib (LGPL-2.1-or-later), PCRE2 (BSD), Graphite2 (MPL/LGPL/GPL), Brotli (MIT), bzip2, libpng, zlib, and {{LIBASS_COMPILER_RUNTIME}}. Source and license metadata are available from https://packages.msys2.org/.

---

## MKVToolNix

- **Files:** `mkvmerge.exe`, `mkvextract.exe`, `mkvinfo.exe`, `mkvpropedit.exe`
- **Version:** v{{MKVTOOLNIX_VERSION}}
- **License:** GPL v2
- **Full license text:** https://codeberg.org/mbunkus/mkvtoolnix/raw/branch/main/COPYING
- **Source:** https://codeberg.org/mbunkus/mkvtoolnix/archive/release-{{MKVTOOLNIX_VERSION}}.zip
- **QtCore version:** {{MKVTOOLNIX_QT_VERSION}}. The MinGW build statically links the ICU-free QtCore into `libmtxcommon.dll`. Corresponding source: {{MKVTOOLNIX_QT_SOURCE}}
- **Bundled license texts:** `legal/mkvtoolnix/`
- **Notes:** Additional bundled libraries and assets are listed in upstream `README.md` (section “Included third-party components and their licenses”) under `doc/licenses/`.

---

## Shared VapourSynth and Python runtime

The application and VSScript share the CPython runtime and NumPy package in `_internal/`. VapourSynth runtime and plugin license texts are included in `legal/vapoursynth/`.

### {{VAPOURSYNTH_NAME}}

- **Upstream:** {{VAPOURSYNTH_UPSTREAM}}
- **Release / tag:** {{VAPOURSYNTH_VERSION}}
- **License:** `{{VAPOURSYNTH_LICENSE}}`
- **License and source:** {{VAPOURSYNTH_UPSTREAM}}/tree/{{VAPOURSYNTH_VERSION}}
- **Upstream dependencies:** The corresponding source release lists its zimg and libp2p dependencies.

### CPython — shared Windows runtime

- **Files:** Python DLLs, extension modules, and standard-library archive from the Python used to build the application.
- **Version:** {{PYTHON_VERSION}} ({{WINDOWS_ARCHITECTURE}})
- **Upstream:** https://www.python.org/ftp/python/{{PYTHON_VERSION}}/
- **License:** **Python Software Foundation License** — SPDX: **`PSF-2.0`**
- **Bundled license text:** `DLLs/LICENSE.txt`
- **License overview:** https://docs.python.org/3/license.html
- **Corresponding source (CPython):** https://www.python.org/ftp/python/{{PYTHON_VERSION}}/Python-{{PYTHON_VERSION}}.tgz
<!-- windows:compat -->
- [Compatibility patches and runtime](https://github.com/adang1345/PythonVista/releases/tag/v{{PYTHON_VERSION}})
- [Legacy path library](https://github.com/adang1345/api-ms-win-core-path)
<!-- /windows -->

### NumPy

- **Version:** {{NUMPY_VERSION}}
- **License:** BSD-3-Clause; bundled dependency notices are included in `numpy-{{NUMPY_VERSION}}.dist-info/licenses/`.
- **Source:** https://github.com/numpy/numpy/tree/v{{NUMPY_VERSION}}

### Native filter plugins

| Component | Release / revision | Upstream | License and copyright texts |
| --- | --- | --- | --- |
{{VAPOURSYNTH_COMPONENTS}}

The installation manifest `legal/vapoursynth-components.json` records source revisions, release download URLs, registered plugin versions, and installed file hashes. Dependencies and their available license texts are included with each component.

<!-- windows:standard -->
Source-built Windows plugins statically link compiler runtimes where supported. The current vs-placebo build includes libplacebo, libdovi, Little CMS, and SPIRV-Cross statically. It shares `libshaderc_shared.dll` with L-SMASH Works. That plugin links its FFmpeg libraries statically and provides a VapourSynth entry point. The Windows x64 build also provides an AviSynth entry point. ASSRender uses the bundled libass DLL. The Vulkan loader remains a separate DLL. DFTTest and MVTools share one FFTW DLL. The component notices record the dependencies and license texts of the versions included in the package.
<!-- /windows -->
<!-- windows:compat -->
The zsmooth DLL links single-precision FFTW statically and is built for the baseline x86-64 instruction set. The component notices include the source links and license texts for the bundled filters.
<!-- /windows -->

---

### VapourSynth Editor

- **Files:** the editor programs and launchers in `vsedit/` share the Qt libraries in `PyQt6/Qt6/`.
- **Version:** {{VSEDIT_VERSION}}
- **License:** MIT
- **Source:** https://github.com/YomikoR/VapourSynth-Editor/archive/refs/tags/{{VSEDIT_VERSION}}.zip
- **Qt version:** {{VSEDIT_QT_VERSION}}; corresponding source: {{VSEDIT_QT_SOURCE}}
- **Bundled license texts:** `legal/vsedit/`. The `Qt/` subdirectory includes the LGPL v3 and GPL v3 texts for the dynamically linked Qt libraries.

---

## Blu-ray menu text recognition

- [OpenCV](https://github.com/opencv/opencv) {{OPENCV_VERSION}} runs detection and recognition on the CPU. See `legal/opencv/` for licenses.
- The small [PP-OCRv6](https://github.com/PaddlePaddle/PaddleOCR) detector and recognizer come from [RapidOCR](https://pypi.org/project/rapidocr/). The `resource/menu-ocr/` directory contains the model source, release and checksums in `models.json` and the accompanying `LICENSE`.

---

## Bundled Python libraries

The license files for these packages are included in their respective `.dist-info/` directories under `_internal/`.

| Package | Bundled component | Version | License | Source |
| --- | --- | --- | --- | --- |
| PyQt6 | Python bindings in `PyQt6/` | {{PYQT_VERSION}} | `{{PYQT_LICENSE}}` | [Release files](https://pypi.org/project/PyQt6/{{PYQT_VERSION}}/#files) |
| PyQt6-sip | SIP runtime extension `PyQt6/sip*.pyd` | {{PYQT_SIP_VERSION}} | `{{PYQT_SIP_LICENSE}}` | [Release files](https://pypi.org/project/PyQt6-sip/{{PYQT_SIP_VERSION}}/#files) |
| SoundFile | Audio I/O Python module | {{SOUNDFILE_VERSION}} | `{{SOUNDFILE_LICENSE}}` | [Release files](https://pypi.org/project/soundfile/{{SOUNDFILE_VERSION}}/#files) |
| CFFI | `_cffi_backend*.pyd` used by SoundFile | {{CFFI_VERSION}} | `{{CFFI_LICENSE}}` | [Release files](https://pypi.org/project/cffi/{{CFFI_VERSION}}/#files) |
| typing_extensions | Python typing helpers used by SoundFile | {{TYPING_EXTENSIONS_VERSION}} | `{{TYPING_EXTENSIONS_LICENSE}}` | [Release files](https://pypi.org/project/typing-extensions/{{TYPING_EXTENSIONS_VERSION}}/#files) |
| Pillow | `PIL/` image library | {{PILLOW_VERSION}} | `{{PILLOW_LICENSE}}` | [Release files](https://pypi.org/project/pillow/{{PILLOW_VERSION}}/#files) |
| pycountry | Python module and ISO datasets in `pycountry/databases/` | {{PYCOUNTRY_VERSION}} | `{{PYCOUNTRY_LICENSE}}` | [Release files](https://pypi.org/project/pycountry/{{PYCOUNTRY_VERSION}}/#files) |
| cryptography | BD-J application signing | {{CRYPTOGRAPHY_VERSION}} | `{{CRYPTOGRAPHY_LICENSE}}` | [Release files](https://pypi.org/project/cryptography/{{CRYPTOGRAPHY_VERSION}}/#files) |

---

## Text conversion and translation

- [Cutlet](https://github.com/polm/cutlet) and [jaconv](https://pypi.org/project/jaconv/) use the MIT license. See the bundled `LICENSE` and `LICENSE.mecab` for [Fugashi](https://github.com/polm/fugashi) and MeCab. [mojimoji](https://pypi.org/project/mojimoji/) uses Apache-2.0. The [UniDic Lite](https://pypi.org/project/unidic-lite/) dictionary downloads on demand and includes the UniDic BSD license in its cache.
- [OpenCC](https://github.com/BYVoid/OpenCC) provides the Chinese conversion library, profiles and dictionaries under the [Apache-2.0 license](https://github.com/BYVoid/OpenCC/blob/master/LICENSE).
- [Argos tokenizers](https://pypi.org/project/argos-translate-lt/) and [SacreMoses](https://github.com/alvations/sacremoses) use the MIT license. These components are downloaded on demand. Their `.dist-info` directories in the engine cache contain version and license information.
- [CTranslate2](https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE) uses the MIT license. Copyright (c) 2018- SYSTRAN. Copyright (c) 2019- The OpenNMT Authors.
- [SentencePiece](https://github.com/google/sentencepiece/blob/master/LICENSE) uses the Apache-2.0 license. [Translation models](https://github.com/argosopentech/argospm-index) are downloaded separately on demand.

---

## libsndfile

- **File** `_soundfile_data/libsndfile_{{WINDOWS_ARCHITECTURE}}.dll`, loaded by SoundFile for PCM bit-depth detection.
- **Version** {{LIBSNDFILE_VERSION}}
- **License** LGPL-2.1-or-later. The license text accompanies the DLL at `_soundfile_data/COPYING`. The size-optimized build produced by Windows setup includes the built-in audio formats.
- **Source** [libsndfile release {{LIBSNDFILE_VERSION}}](https://github.com/libsndfile/libsndfile/tree/{{LIBSNDFILE_VERSION}})

---

## PyInstaller runtime

- **Files:** Bootloader and frozen Python runtime in the one-folder bundle.
- **Version:** {{PYINSTALLER_VERSION}}
- **License:** PyInstaller is **GPL-2.0-or-later** with a runtime exception for the bootloader’s effect on your app — read current PyInstaller `COPYING.txt`: https://github.com/pyinstaller/pyinstaller
- **Source:** https://github.com/pyinstaller/pyinstaller/releases/tag/v{{PYINSTALLER_VERSION}}

---
