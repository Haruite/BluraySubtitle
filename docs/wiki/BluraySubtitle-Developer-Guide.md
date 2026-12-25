# BluraySubtitle Developer Guide

English | [简体中文](BluraySubtitle-Developer-Guide.zh-Hans.md)

This page maps the media model to the source tree. See the [Code Modification Standards](../development/code-standards.md) for change requirements.

## Domain definitions

Use the [main MPLS and SP definitions](Blu-ray-Disc-Structure.md#main-content-and-sp-in-this-project) consistently in code and UI. A GUI **segment** is a chapter/file interval: checked intervals contribute to main output and unchecked intervals become SP candidates. It is distinct from a Matroska `Segment`, a PGS segment, or a TS packet.

## Runtime and tool builds

[Windows setup](../../setup_windows_environment.ps1), [Linux setup](../../setup_linux_environment.sh), [macOS setup](../../setup_macos_environment.sh) and [FreeBSD setup](../../setup_freebsd_environment.sh) install the required tools. [`settings.py`](../../src/core/settings.py) defines the default installation paths used by setup. Source runs look for tools when the corresponding path is empty. Desktop setup and the GUI use the same `tools` fields. Relative paths start from the directory containing `config.json`.

- x264 uses official `master` to build an 8/10-bit CLI. Windows x64 uses MSYS2 UCRT64 and PGO. Windows ARM64 uses CLANGARM64 with NEON.
- x265 uses the latest official stable tag to build an 8/10/12-bit multilib CLI, with HDR10+ JSON and Dolby Vision RPU input enabled in each core.
- Windows, Linux and macOS install R79 by default. The Windows packages place the R79 wheel and VSPipe under `_internal/Lib/site-packages/vapoursynth`, where VSScript discovers the adjacent bundled interpreter. External VSPipe launches use the selected executable's runtime environment.
- Windows ARM64 builds R79 and its plugins with CLANGARM64. R79 uses NEON and enables the I8MM and FHM filter kernels when the CPU and Windows expose the required features. Automatic getnative uses native Python. Both architectures build VSEdit with MSVC and use the Qt runtime installed by PyQt6.
- Windows and Linux packages use the [OpenCV build profile](../../tools/menu_opencv.cmake) for CPU menu OCR. Windows `-Mode Build` compiles `cv2.pyd` for the selected Python interpreter before PyInstaller runs. Native x64, ARM64 and Windows 7 builds have separate caches. Windows Desktop setup installs `opencv-python-headless` for source runs.
- Standard Windows and macOS package builds require JDK 17 or 21. Set `JAVA_HOME` if discovery fails. The [BD-J build script](../../tools/build_bdj.py) compiles both JARs from the matching libbluray source. FreeBSD setup installs a build JDK for the same step. Linux packages use the matching files from `libbluray-bdj`.
- Windows packaging uses `-Mode Build` to prepare media tools. Standard packages include vs-placebo. Both builds enable Vulkan in L-SMASH Works without probing the build machine's GPU. Desktop setup still probes the local Vulkan device for R79. L-SMASH Works can decode in software.
- With `-VapourSynthRuntime Classic` on ARM64, Classic, its plugins, and VSEdit use x64 emulation. Automatic getnative then uses the private x64 CPython recorded by Classic setup.

Use the setup scripts as references for custom builds. See [automatic HDR metadata handling](Video-Encoding-and-VapourSynth.md#automatic-hdr-metadata-handling) for parameter requirements and injection fallback.

### macOS builds and publishing

On an Intel or Apple silicon Mac, run `./setup_macos_environment.sh --mode Build` to write the ZIP for that architecture and its verification record to `dist/`. The workflow caches build inputs and native components together for each architecture, verifies the ZIP and uploads it. [macOS package workflow](../../.github/workflows/build-macos-package.yml) · [Release workflow](../../.github/workflows/release-packages.yml)

### Windows x64 compatibility build

In an elevated PowerShell session on a recent x64 Windows build host, run `.\setup_windows_environment.ps1 -Mode Build -CompatibilityWorkDirectory build/windows-compat`. The compatibility workflow calls the shared Windows workflow with this option and uploads the verified `BluraySubtitle_windows_x64_compat.7z`. [Compatibility workflow](../../.github/workflows/windows-x64-compat-package.yml)

The build installs the latest x64 [PythonVista](https://github.com/adang1345/PythonVista) NuGet package into its working directory and uses [CrystalIDE's Qt 6.8.5 backport](https://github.com/crystalidea/qt6windows7) for PyQt6 and VSEdit. The MKVToolNix CLI links a separately built MinGW QtCore using the Qt 6.8.3 backport. VapourSynth R79 uses a `CreateFileW` adapter for the MSVC filesystem library. Both HDR CLIs rebuild the Rust standard library for `x86_64-win7-windows-msvc`. The zsmooth build targets Windows 7 with baseline x86-64 instructions.

### FreeBSD builds and publishing

Run `sh setup_freebsd_environment.sh --mode Build --release 14.5` in a native FreeBSD 14.5 amd64 environment. `--release` checks the build host's release, and `--output` selects the directory for the archive and its verification record. The publishing workflow passes 14.5 to a FreeBSD VM on a GitHub-hosted Linux runner. [FreeBSD package workflow](../../.github/workflows/build-freebsd-package.yml)

## Source-code map

### Blu-ray structures

| Source | Responsibility |
| --- | --- |
| `src/bdmv/structures/mpls_header.py` | Top-level MPLS header and section addresses |
| `src/bdmv/structures/playlist.py` | Play item and subpath collections |
| `src/bdmv/structures/play_item.py` | Clip reference, flags, 45 kHz `INTime`/`OUTTime`, angles, STN |
| `src/bdmv/structures/playlist_mark.py` | Playlist mark collection |
| `src/bdmv/structures/playlist_mark_item.py` | Mark type, play-item reference, timestamp, PID, duration |
| `src/bdmv/structures/stn_table.py` | Stream-category counts and entries |
| `src/bdmv/structures/stream_entry.py` | PID/subpath stream addressing |
| `src/bdmv/structures/stream_attributes.py` | Codec, format, rate, and language attributes |
| `src/bdmv/structures/sub_path.py` | Secondary synchronized paths |
| `src/bdmv/mpls.py` | Load/save MPLS, aggregate logical STN tracks, and patch STN tables from CLPI |

The structured parser uses `InfoDict` records and explicit big-endian byte packing/unpacking. Variable-sized structures use their declared length fields. `update_counts()`, `update_constants()`, and `update_addresses()` must run before serialization when structure sizes change.

### Playlist timing and chapters

`src/bdmv/chapter.py` is the lightweight workflow parser. `Chapter` reads:

- `PlayListStartAddress`;
- each play item’s clip, alternative angles, STC references, `INTime` and `OUTTime`
- the complete mark table in original order and entry marks grouped by play item

It exposes:

```python
in_out_time: list[tuple[str, int, int]]
mark_info: dict[int, list[int]]
```

`get_total_time()` sums `(out_time - in_time) / 45000`.

HDMV commands address `raw_marks` by zero-based index. `link_marks` stores the original indices of link points, including [mislabelled links](Blu-ray-Disc-Structure.md#playlist-marks-and-chapters) confirmed by BACKUP and the BD-J file `bluray_project.bin`. `mark_info` contains only chapter entries used for episode grouping and output. `mark_chapters` maps menu targets to the filtered chapter indices for captions.

`Chapter.for_angle()` keeps the same playlist path and time boundaries while resolving each clip and STC. The selected angle travels through main and SP requests into `Source.selection()` so extraction batches stay separate. The timing view, access point search and frame strip use the selected STC’s presentation and packet bounds. `Chapter.timeline` maps PlayItems and chapter marks to 90 kHz playlist ticks. Episode grouping uses the authored marks. The GUI captures the [trimmed or manually selected interval](Blu-ray-Disc-Structure.md#automatic-episode-trimming) as `[cut_start_pts, cut_end_pts)` and computes the duration and M2TS details from it.

### CLPI

`src/bdmv/clpi.py` reads sequence/program metadata and presentation ranges, maps M2TS paths to same-numbered CLPI files, and builds PID-language mappings. Chinese language variants normalize to `zho`. `CLPI.access_points()` decodes the [CPI entry-point map](Blu-ray-Disc-Structure.md#cpi). On demand, `src/bdmv/access_points.py` reads indexed picture headers and maps timestamps to each PlayItem occurrence.

### M2TS

`src/bdmv/m2ts.py` handles transport alignment, stateful PAT/PMT and PES assembly, PTS/PCR timing and wrap, AVC/HEVC frame-rate parsing with targeted ffprobe fallback, layout classification, IGS image decoding, and CLPI-based STN repair. Its constants are `frame_size = 192`, `_TS_PACKET = 188`, and `_SYNC = 0x47`; the [binary layout](Blu-ray-Disc-Structure.md#m2ts-binary-layout) explains the fields.

Duration prefers PCR and falls back to PTS. Single-frame input may have equal first/last PTS and requires separate frame-count handling. Reads remain bounded and PAT/PMT assembly spans packets.

### Matroska

`src/domain/media/mkv_container.py` reads the duration directly from `Segment/Info`. `chapter_files.py` writes [external chapters](Media-Formats-and-Dolby-Vision.md#external-and-embedded-mkv-chapters) as PBF, FFmetadata or Matroska XML files.

For direct edits, `mkv_chapter_patch.py` runs `mkvpropedit` on a temporary sparse file containing only metadata and compares the bytes before and after the edit. `chapter_undo.py` verifies and writes only the changed ranges and saves their original bytes for undo. Keeping existing chapters also requires reading them with `mkvextract` first.

### Subtitles

`src/domain/subtitles/pgs.py` reads/writes SUP packets, computes end time, shifts timestamps by 90 kHz units when appending, and selects/rebases packets when cutting. Header and display-set details are in [PGS](Media-Formats-and-Dolby-Vision.md#pgs--presentation-graphics).

The same directory contains SRT/ASS/SSA models, time/style/event handling, and ASS-to-SUP conversion. SRT cutting retains only cues wholly inside the interval and renumbers them. ASS parsing follows each declared `Format:` schema and preserves commas in the final text field; SRT-to-ASS maps basic bold, underline, italic, and font-color markup to override tags.

### Workflow and tool integration

| Source | Responsibility |
| --- | --- |
| `src/runtime/remux.py` | Remux request/domain types and shared remux behavior |
| `src/runtime/subpath_export.py` | Auxiliary stream groups, independent SubPath clocks, PiP placement records and raw clip copies |
| `src/bdmv/bdj_runtime.py` | Optional child process for BD-J graphics and navigation events. Disc scanning uses `src/bdmv/inspection.py` without starting the JVM. |
| `src/runtime/sp.py` | SP entry/job types and M2TS-detail interval parsing |
| `src/runtime/encode.py` | Encode request/domain types |
| `src/runtime/audio_conversion.py` | Audio extraction, analysis, conversion, and cleanup helpers |
| `src/runtime/dolby_vision.py` | `dovi_tool` preparation, profile 8.1 conversion, RPU injection |
| `src/runtime/services_split/remux_and_episode_workflows.py` | Main and SP planning, output scheduling |
| `src/runtime/disc_demux.py`, `disc_pipeline.py`, `disc_audio.py` | Disc extraction, track processing and final mux |
| `src/runtime/services_split/subtitle_and_chapter_pipeline.py` | Subtitles, chapters and SP images |
| `src/runtime/services_split/media_info_and_track_mapping.py` | Media probing and identifier mapping |
| `src/runtime/services_split/encode_and_audio_tasks.py` | Video encoding and output verification |
| `src/runtime/gui_runtime_split/configuration_and_modes.py`, `sp_chapter_segment_logic.py` | Disc episode boundaries, chapter range edits and SP selection |
| `src/runtime/matching_files.py` | Subtitle and MKV discovery and matching to existing episodes |
| `src/runtime/gui_runtime_split/scan_and_worker_hooks.py` | Scan launch and worker integration |

The GUI is the execution contract. The workflow captures visible selection, order, output names, chapter ranges, commands, track choices, languages, audio policies, subtitle mode, and Dolby Vision setting into plain request data before launching a worker.

## Discovery model

Blu-ray Remux and Encode use the following discovery steps for disc input.

```text
Locate BDMV roots
    ↓
Enumerate and parse MPLS
    ↓
Estimate/select main playlists
    ↓
Expand main play items and chapter/file boundaries
    ↓
Apply checked main segments and episode chapter ranges
    ↓
Inventory other MPLS, excluded intervals, and uncovered M2TS as SP
    ↓
Build MPLS track choices from STN; inspect raw-M2TS SP metadata
    ↓
Populate track selection and output planning
```

During a GUI disc scan, `playlist_candidates()` builds the candidate list using the [main-playlist scoring rules](Blu-ray-Disc-Structure.md#how-the-automatic-main-playlist-estimate-works). `plan_disc()` selects main content using the disc type and menu navigation. The batch movie Remux script calls `get_default_main_mpls()`. Review the selection on branching, obfuscated or multi-title discs.

## Timing model

### Clock domains

Developers must keep these domains explicit:

| Value | Clock |
| --- | ---: |
| MPLS `INTime`, `OUTTime`, and marks | 45,000 ticks/s |
| MPEG PTS and DTS | 90,000 ticks/s |
| PCR base | 90,000 ticks/s |
| PCR extension | 27,000,000 ticks/s |
| Matroska timestamps | `TimestampScale` nanoseconds per tick |
| PGS SUP PTS/DTS | 90,000 ticks/s |

Name variables with their domain or convert at a clear boundary. Avoid passing an unqualified integer named `time` through multiple layers.

### Play-item window conversion

Use the [MPLS-to-M2TS window formulas](Blu-ray-Disc-Structure.md#intime-and-outtime), including the initial transport PTS. That page also describes clock wrap and access-unit boundary limitations; timestamp precision does not imply frame/sample-exact stream-copy cuts.

## Episode configuration

`_disc_episode_configuration()` builds episode ranges from the selected discs and main playlists. The GUI then matches subtitles or MKVs to those ranges. Subtitle file counts and end times do not affect the split. In movie mode, each selected main playlist supplies one range. Playlists without chapter marks retain their full duration.

**Automatic boundaries and manual duration**

1. Automatic mode first uses [episode starts detected from menus or playlist structure](Blu-ray-Disc-Structure.md#automatic-episode-boundaries). An episode ends at the next detected start or the end of the current run of checked chapters, whichever comes first.
2. If reliable starts are unavailable, `episode_plans()` uses the median duration of detected episodes in selected playlists from the same series. With no samples, the GUI defaults to 24 minutes. A manual episode length overrides automatic detection.
3. For duration-based splits, `_closest_endpoint()` considers only the current run of checked chapters. It excludes candidates that would leave less than `max(0, target seconds - 300)` before the end of that run. The end of the run is always eligible.
4. Find the file boundary and chapter mark closest to the target duration. A change of M2TS between consecutive chapter marks makes the latter mark a file boundary. The end of the run also counts as a file boundary. Prefer the file boundary if its duration is 75% to 150% of the target. Otherwise compare absolute errors, doubling the penalty for a short interval. Ties favor the file boundary.

**Editing chapter ranges**

Each episode uses `[start_at_chapter, end_at_chapter)` with `1 ≤ start_at_chapter < end_at_chapter ≤ ending`. The start must be checked and cannot precede the previous episode's end on the same playlist. The latest possible endpoint is the end of the current run of checked chapters. For example, starting at chapter 1 with chapter 7 as the first unchecked chapter, selecting chapter 7 as the end keeps chapters 1–6. The playlist end, `ending`, is available if the run includes the last chapter.

- Changing the estimated episode length regroups the selected series playlists. Changing selections in **View chapters** recalculates affected playlists from their first checked chapter.
- A start edit keeps the new start, unchecks any chapters skipped by moving it later and recalculates the current end and subsequent ranges.
- An end edit preserves both bounds of the current episode. Later ranges are rebuilt from that end or the first checked chapter after it. Fully covered and zero-length rows are removed.

Manual boundary edits affect only the edited row and subsequent ranges on the same playlist. Other playlists retain their ranges, although later output numbers can change.

## Track identity model

At minimum, the workflow deals with:

| Identifier | Owner |
| --- | --- |
| PID | MPEG transport stream |
| stream type | PMT/BD stream coding |
| MPLS stream entry | authored play-item visibility |
| CLPI stream PID/language | clip metadata |
| MKVToolNix input track ID | one identified input |
| Matroska track number/UID | final container |
| GUI row and selection order | user contract |

Logical-track identity and authored visibility follow the [STN model](Blu-ray-Disc-Structure.md#stn-table). GUI compatibility checks cover codec, video format/frame rate/dynamic range, audio format/sample rate, and TextST character code. Keep the captured source MPLS/STN slot separate from per-PlayItem PIDs and tool-local IDs.

During [track extraction](../development/media-pipeline-and-tool-selection.md#3-track-aligned-remux-fallback), `disc_demux.py` selects logical tracks with `stn=category:index` and tsMuxer resolves the PID for each PlayItem. Physical streams use `track=PID`. Final muxing uses the MKVToolNix track ID for each input. Never infer a transport PID from the Matroska track number `properties.number`.

## Main remux pipeline

`main_windows()` resolves chapter choices and manual edits on the playlist timeline. `disc_pipeline.py` collects source tracks and rebased chapters per output. `disc_demux.py` passes the original MPLS with one or more ranges or an entire M2TS to tsMuxer for transport checks and extraction, then uses its JSON report to locate files and restore timing.

## SP pipeline

`src/runtime/sp.py` supplies the entry/job types and exact M2TS-detail intervals. The [SP rules](Blu-ray-Disc-Structure.md#main-content-and-sp-in-this-project) define discovery, default selection, output naming, and whole-main versus single-episode matching.

Episode-linked SP contributes only distinct selected additional tracks. Main and SP share track processing and the final mux.

Validate selected sources, captured tracks, output paths and required tools before writing. A failed selected row stops Remux. Encode batch behavior follows the [code standards](../development/code-standards.md#5-preflight-and-failure-handling).

## Audio processing

`disc_audio.py` prepares continuous intervals from elementary audio. It shares cleanup, conversion and validation in `audio_conversion.py` with Remux-source Encode. See [audio conversion policy](../development/media-pipeline-and-tool-selection.md#audio-conversion-policy).

## Automatic black-border cropping

`src/runtime/video_crop.py` owns sampling, rectangle aggregation, and replacement/removal of the managed VPy crop block. The [crop section](Video-Encoding-and-VapourSynth.md#automatic-black-border-cropping) specifies sampling and custom-script boundaries.

## Dolby Vision processing

`src/runtime/dolby_vision.py` owns tool validation and task-owned base/RPU intermediates, L5 crop edits, injection, and cleanup. See [profile 8.1](Media-Formats-and-Dolby-Vision.md#profile-81-in-this-project) for layer semantics and [HDR handling](Video-Encoding-and-VapourSynth.md#automatic-hdr-metadata-handling) for encoder eligibility and verification outcomes.

## Subtitle processing

Blu-ray Remux and Encode use `match_files()` to assign files from a subtitle folder to existing main output rows. When both sides have episode numbers, a number must occur exactly once on each side to match. If either side has no usable numbers, files are assigned in order. Manual row assignments take priority.

**Merge Subtitles** uses each checked file's assigned episode and suffix. The offset comes from the start of the selected range on the playlist clock. The table shows subtitle duration for review. `merge_subtitles()` groups files by disc source, playlist and suffix, then merges each group in ascending offset order. Each group must use one subtitle format. See [subtitle and chapter timing](Blu-ray-Disc-Structure.md#subtitle-and-chapter-timing) and [subtitle modes](Media-Formats-and-Dolby-Vision.md#softsub-hardsub-and-external-subtitles).

## Error and verification rules

Apply the [preflight and failure requirements](../development/code-standards.md#5-preflight-and-failure-handling). After execution, verify the planned files, selected track layout, chapters/languages, and requested HDR result. Even after a successful extraction, check the [audio repair report](../development/media-pipeline-and-tool-selection.md#audio-repair-and-authored-gaps) for padding and unfilled losses.

## Tests to consult

| Test file | Main coverage |
| --- | --- |
| `tests/test_m2ts_parser.py` | TS/M2TS timing and MPLS logical tracks across clips |
| `tests/test_sp_workflow.py` | SP matching, commentary variants and physical track deduplication |
| `tests/test_remux_workflow.py` | Main playlist selection, extraction retries, Demux and muxing track files |
| `tests/test_encode_workflow.py` | Encode collisions, resumability, cancellation, retained failure artifacts |
| `tests/test_video_crop.py` | Crop aggregation and safe VPy edits |
| `tests/test_audio_dolby_vision_workflow.py` | Audio gaps, FLAC sample counts, AAC and Opus duration fallback, deduplication, Dolby Vision crop edits |
| `tests/test_add_chapters_workflow.py` | MKV matching, chapter truncation, sidecars and byte-level undo |
| `tests/test_ass2sup.py` | ASS-to-SUP generation |
| `tests/test_configuration_state.py` | Isolated configuration snapshots and scan races |
| `tests/test_chapter_timeline.py` | Episode boundaries, trimming both ends, chapter timing and names |
| `tests/test_merge_subtitle_workflow.py` | Multiple subtitle versions in archives, merge offsets and write collisions |
| `tests/test_getnative.py` | Curve selection and height ranking |

Choose which tests to run or modify under the [testing policy](../development/code-standards.md#11-testing-and-change-reporting). Run a module with `python3 -B -m unittest tests.test_sp_workflow`; use `python3 run_tests.py` when a full regression run is warranted.
