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

HDMV commands address `raw_marks` by zero-based index. `mark_chapters` maps those targets to entry indices for captions. `mark_info` contains only entry marks.

`Chapter.for_angle()` keeps the same playlist path and time boundaries while resolving each clip and STC. The selected angle travels through main and SP requests into `Source.selection()` so extraction batches stay separate. The timing view, access point search and frame strip use the selected STC’s presentation and packet bounds. `Chapter.timeline` maps PlayItems and chapter marks to 90 kHz playlist ticks. Episode grouping uses the authored marks. The GUI captures the [trimmed or manually selected interval](Blu-ray-Disc-Structure.md#automatic-episode-trimming) as `[cut_start_pts, cut_end_pts)` and computes the duration and M2TS details from it.

### CLPI

`src/bdmv/clpi.py` reads sequence/program metadata and presentation ranges, maps M2TS paths to same-numbered CLPI files, and builds PID-language mappings. Chinese language variants normalize to `zho`. `CLPI.access_points()` decodes the [CPI entry-point map](Blu-ray-Disc-Structure.md#cpi). On demand, `src/bdmv/access_points.py` reads indexed picture headers and maps timestamps to each PlayItem occurrence.

### M2TS

`src/bdmv/m2ts.py` handles transport alignment, stateful PAT/PMT and PES assembly, PTS/PCR timing and wrap, AVC/HEVC frame-rate parsing with targeted ffprobe fallback, layout classification, IGS image decoding, and CLPI-based STN repair. Its constants are `frame_size = 192`, `_TS_PACKET = 188`, and `_SYNC = 0x47`; the [binary layout](Blu-ray-Disc-Structure.md#m2ts-binary-layout) explains the fields.

Duration prefers PCR and falls back to PTS. Single-frame input may have equal first/last PTS and requires separate frame-count handling. Reads remain bounded and PAT/PMT assembly spans packets.

### Matroska

`src/domain/media/mkv_container.py` includes a small EBML reader used to obtain duration directly from `Segment/Info`, avoiding a full `mkvinfo` scan for this common query. It also exposes chapter operations through configured MKVToolNix tools.

This reader is deliberately narrow. General Matroska identification, remuxing, track extraction, metadata editing, append, and split behavior remain MKVToolNix responsibilities.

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
| `src/runtime/gui_runtime_split/sp_chapter_segment_logic.py` | Main segment/SP GUI relationship |
| `src/runtime/gui_runtime_split/scan_and_worker_hooks.py` | Scan launch and worker integration |

The GUI is the execution contract. The workflow captures visible selection, order, output names, chapter ranges, commands, track choices, languages, audio policies, subtitle mode, and Dolby Vision setting into plain request data before launching a worker.

## Discovery model

A simplified discovery pipeline is:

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

Automatic main-playlist selection is a convenience, not an authority. Manual selection remains necessary for branching, obfuscated, compilation, and unusual multi-title discs.

`get_default_main_mpls()` in `src/runtime/services_split/lifecycle_and_configuration.py` implements the [main-playlist estimate](Blu-ray-Disc-Structure.md#how-the-automatic-main-playlist-estimate-works). With `checked=True`, the M2TS-size factor is replaced by `1`.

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

Changing the approximate episode length regroups the selected series playlists. Three other inputs trigger recalculation.

1. MPLS segment check states in **`table1 → view chapters`**
2. Per-row **`start_at_chapter`** in **`table2`**
3. Per-row **`end_at_chapter`** in **`table2`**

**Priority 1: `view chapters` checkbox changes → full recompute**

1. First **checked** segment starts episode 1’s `start_at_chapter`.
2. On an **unchecked** segment start, the current episode **ends** there; `end_at_chapter` is set; the next episode starts after that segment.
3. In automatic mode, use the next [detected episode start](Blu-ray-Disc-Structure.md#automatic-episode-boundaries) or the end of the checked run, whichever comes first. If no reliable starts are available or a manual length was entered, continue with the timing rules below. The target is the subtitle end time for that row, if available, or the approximate episode length.
4. To avoid creating a short tail episode, define minimum useful tail length as **`max(0, approx episode length − 300 seconds)`**. Before comparing endpoints, discard every non-ending candidate whose remaining time to the MPLS end is shorter than this threshold. This filter applies to both file-boundary and chapter candidates; **`ending`** is always eligible.
5. Two end candidates are selected from the eligible checked nodes:
   - **A**: nearest **file boundary** (from chapter view: this node vs previous node **changes m2ts**);
   - **B**: nearest **chapter** node.
6. Pick end:
   - if A’s error is in **`[-¼ × target, +½ × target]`**, prefer **A**;
   - else multiply **negative** error by **−2**, compare A vs B, take the smaller adjusted error as `end_at_chapter`.
   - If no useful non-ending candidate remains, use **`ending`** and absorb the tail into the current episode.

**Priority 2: `start_at_chapter` changes → recompute from first changed episode**

1. Compare with the previous configuration and locate the changed MPLS and its earliest changed episode.
2. Episodes before that row and episodes belonging to other MPLS playlists stay unchanged.
3. The edited start is authoritative. From that episode onward on the same MPLS, recompute every end and every later start/end with the same rules; do not reuse stale later bounds.
4. Sync uncheck: checked nodes between the previous episode end and the new start are unchecked; for the first episode on an MPLS, nodes before the new start are unchecked. The next generated range starts at the first still-checked node.
5. Remove invalid or fully consumed rows and add continuation rows as needed until the checked MPLS tail is covered.

**Priority 3: `end_at_chapter` changes → expand / shrink**

1. The edited episode’s start and explicit end are authoritative. Episodes before it and episodes belonging to other MPLS playlists stay unchanged.
2. If `end_at_chapter` is **moved earlier**, recompute all following ranges on the same MPLS and add continuation rows until its checked tail is covered.
3. If `end_at_chapter` is **moved later**, remove every following row fully covered by the new end. The first remaining range starts at the first still-checked node at or after the new end, then all following ranges are recomputed with the same endpoint rules.
4. Automatically generated continuation rows never reuse old later bounds, and zero-length rows are discarded.

Each playlist retains its own chapter ranges. Editing the boundaries on one volume can shift later output numbers while preserving the chapter selections on other playlists.

**Dropdown constraints**

- Nodes **unchecked** in `view chapters` must be **disabled** in both `start_at_chapter` and `end_at_chapter` combos.
- Still require **`end_at_chapter > start_at_chapter`**.
- Every emitted series row must satisfy **`1 ≤ start_at_chapter < end_at_chapter ≤ ending`**. Invalid, reversed, zero-length, and `ending`-as-start rows are removed before rebuilding the GUI.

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

`properties.number` from MKVToolNix is not a transport PID. SP append/recovery requires a real `stream_id` or `original_transport_stream_id`. If no valid PID can be mapped, the selected job fails instead of guessing.

Logical-track identity and authored visibility follow the [STN model](Blu-ray-Disc-Structure.md#stn-table). GUI compatibility checks cover codec, video format/frame rate/dynamic range, audio format/sample rate, and TextST character code. Keep the captured source MPLS/STN slot separate from per-PlayItem PIDs and tool-local IDs.

During [track extraction](../development/media-pipeline-and-tool-selection.md#3-track-aligned-remux-fallback), tsMuxer resolves the PID of each STN slot per PlayItem. Final muxing uses the track ID of each single-track input.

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

Subtitle maximum end times inform episode-duration estimates, and selected SRT/ASS/SSA/SUP files map to main output rows in visible order. A merged subtitle output must use one format. Invalid subtitle duration is a source-data problem to fix, not a reason to silently reorder or truncate rows. Output packaging follows the [subtitle modes](Media-Formats-and-Dolby-Vision.md#softsub-hardsub-and-external-subtitles).

## Error and verification rules

Apply the [preflight and failure requirements](../development/code-standards.md#5-preflight-and-failure-handling). After execution, verify the planned files, selected track layout, chapters/languages, and requested HDR result. Even after a successful extraction, check the [audio repair report](../development/media-pipeline-and-tool-selection.md#audio-repair-and-authored-gaps) for padding and unfilled losses.

## Tests to consult

| Test file | Main coverage |
| --- | --- |
| `tests/test_m2ts_parser.py` | TS/M2TS timing and MPLS logical tracks across clips |
| `tests/test_sp_workflow.py` | SP matching, physical track deduplication, missing tracks, sparse append |
| `tests/test_remux_workflow.py` | Main remux contracts and fallbacks |
| `tests/test_encode_workflow.py` | Encode collisions, resumability, cancellation, retained failure artifacts |
| `tests/test_video_crop.py` | Crop aggregation and safe VPy edits |
| `tests/test_audio_dolby_vision_workflow.py` | Audio gaps, FLAC sample counts, AAC and Opus duration fallback, deduplication, Dolby Vision crop edits |
| `tests/test_add_chapters_workflow.py` | Main playlist order and chapter-to-MKV mapping |
| `tests/test_ass2sup.py` | ASS-to-SUP generation |
| `tests/test_configuration_state.py` | Isolated configuration snapshots and scan races |
| `tests/test_chapter_timeline.py` | Chapter tail-trim windows and content preservation |
| `tests/test_merge_subtitle_workflow.py` | Subtitle merge offsets and write collisions |
| `tests/test_getnative.py` | Curve selection and height ranking |

Choose which tests to run or modify under the [testing policy](../development/code-standards.md#11-testing-and-change-reporting). Run a module with `python3 -B -m unittest tests.test_sp_workflow`; use `python3 run_tests.py` when a full regression run is warranted.
