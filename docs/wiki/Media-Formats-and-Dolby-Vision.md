# Media Formats, Subtitles, and Dolby Vision

English | [简体中文](Media-Formats-and-Dolby-Vision.zh-Hans.md)

This page summarizes the formats encountered in Blu-ray and BluraySubtitle. “Format” can mean a container, codec, elementary-stream representation, or subtitle model, so each section states which layer it describes.

## Video formats

| Codec | Typical use and properties |
| --- | --- |
| MPEG-2 Video | Lossy video on early Blu-ray; less compression-efficient than AVC/HEVC |
| VC-1 | Lossy early-Blu-ray video; usually remuxed or decoded rather than chosen for new encodes |
| AVC / H.264 | Common 1080p Blu-ray video, normally 8-bit 4:2:0; normal disc delivery is lossy |
| MVC | AVC's stereoscopic extension: a base view plus a dependent view, sometimes addressed through extensions/subpaths |
| MGVC | Panasonic’s bit-depth extension. The application identifies it from the `KDM` control files at the disc root and processes only the standard AVC video. |
| HEVC / H.265 | Primary UHD-Blu-ray codec, commonly 10-bit 4:2:0 with Rec. 2020/HDR signaling |
| AV1 | An Encode target through SVT-AV1, rather than a BDMV/UHD-BD source codec in this project |
| [FFV1](#ffv1) | Lossless video for preservation and intermediate files |
| [Apple ProRes](#apple-prores) | High-quality video for editing and post-production |

Codec names identify the bitstream; x264, x265, and SVT-AV1 are encoder implementations. See [encoder selection](Video-Encoding-and-VapourSynth.md#choosing-h264-h265-or-av1) for output depth, compatibility, and Dolby Vision constraints.

### Blu-ray 3D and MVC

A Blu-ray 3D title has a standalone AVC base view and an MVC view that depends on it. The playlist's stereoscopic stream table and SubPaths link the views. Dependent clips do not appear separately under SP. Keep the M2TS and CLPI files referenced for both views even if the disc also contains interleaved SSIF files.

- **Native 3D Remux** pairs the views by PlayItem, angle and timestamp. Each frame contains both AVC and MVC pictures in a single MKV video track. `StereoMode` 13 indicates a left base view and 14 a right base view. Clearing the option or encoding in 2D uses only the base view.
- **mpv playback** starts in 2D. When you select a stereo layout on an MVC title in mpv launched by BluraySubtitle, the application reads a few seconds around the playback position. It uses PlayItems and CLPI entries on disc and keyframes in a native MKV. A local video track delivers both views while mpv keeps the original audio, subtitles and chapters. The `gpu` and `gpu-next` renderers draw text and PGS subtitles at the same position in each eye. Switching to 2D stops stereo decoding. Interactive disc menus stay in 2D.
- **Side by side or top and bottom** works with MVC discs and single AVC/MVC tracks in MKV files with the flags above. Each eye goes through filtering and resizing separately before stacking, left eye first. At 1920×1080 per eye, the results are 3840×1080 side by side and 1920×2160 top and bottom. Ordinary 2D sources keep a single image.

Stereo encoding uses [mvc-source](https://github.com/jens-duttke/mvc-source) and [edge264-mvc](https://github.com/jens-duttke/edge264-mvc). Run setup again if an older installation lacks the plugin. Custom VPy scripts must pass `a` as the first argument to the video source filter, as in the default script. If the views cannot be paired, check the dependent clips and playlist or choose 2D output.

### FFV1

FFV1 is a lossless intra-frame codec. Decoding reproduces the exact pixel samples sent to the encoder. This makes it useful for archiving video or saving a processed intermediate for later work. In BluraySubtitle, the samples being preserved are the frames supplied after filtering and pixel-format conversion. [FFV1 specification (RFC 9043)](https://www.rfc-editor.org/rfc/rfc9043.html)

### Apple ProRes

Apple ProRes is a family of lossy intra-frame codecs designed for editing and post-production. Each frame can be decoded independently, which makes seeking and scrubbing practical. The 10-bit ProRes 422 family uses 4:2:2 chroma and offers Proxy, LT, 422, and HQ in order of increasing target data rate. ProRes 4444 and 4444 XQ use full-resolution 4:4:4 chroma, support up to 12 bits per image component, and can carry an alpha channel. XQ uses a higher target data rate than 4444. [Apple ProRes white paper](https://www.apple.com/final-cut-pro/docs/Apple_ProRes.pdf)

BluraySubtitle lists the available FFV1 and ProRes modes by [video encoding device](Video-Encoding-and-VapourSynth.md#video-encoding-devices).

### Pixel format is separate from codec

Descriptions such as `yuv420p`, `yuv420p10le`, 8-bit, 10-bit, 4:2:0, limited range, Rec. 709, and Rec. 2020 describe decoded sample representation and color signaling. They are not interchangeable with codec names.

Relevant concepts include:

- **bit depth**: number of code-value bits per component;
- **chroma subsampling**: reduced chroma resolution, such as 4:2:0;
- **primaries**: the chromaticity coordinates of the RGB primaries;
- **transfer characteristics**: mapping between signal code values and light;
- **matrix coefficients**: conversion between RGB and luma/chroma components; and
- **range**: limited/video range or full range.

These tags must match the intended signal. Remuxing should preserve correct signaling; encoding must explicitly generate or copy correct output metadata.

## Audio formats

| Format | Compression and characteristics |
| --- | --- |
| PCM / Blu-ray LPCM | Uncompressed samples; Blu-ray adds framing/channel layout. Common rates are 48/96/192 kHz and depths 16/24 bits. Effective precision can be lower than the declared depth. |
| FLAC | Losslessly compresses PCM; compression level affects effort/size, not decoded quality. |
| AC-3 / Dolby Digital | Lossy compatibility audio, often interleaved with TrueHD on Blu-ray. |
| E-AC-3 / Dolby Digital Plus | Lossy Dolby format with greater capability than AC-3; used by streaming and Blu-ray primary/secondary audio. |
| TrueHD / MLP | Lossless channel audio based on Meridian Lossless Packing; may be TrueHD-only or interleaved with AC-3. Can carry Atmos objects/beds/rendering metadata. |
| DTS core | Lossy compatibility layer for older decoders. |
| DTS-HD High Resolution | Lossy extension to DTS core. |
| DTS-HD Master Audio | Lossless residual plus a compatible lossy core; a capable decoder reconstructs the master. |
| AAC | Lossy AAC-LC output. Choose an [AAC encoder and bitrate](../development/media-pipeline-and-tool-selection.md#aac-encoders) under Advanced settings. |
| Opus | Lossy Encode target; Auto uses 128 kbps for up to two channels and 256 kbps for more channels. |

FLAC preserves decoded PCM, not DTS:X or TrueHD Atmos object metadata. The project's FLAC output follows effective sample depth; conversion controls are in the [README](../../README.md#audio-controls).

Disc extraction attempts to repair TrueHD and other audio tracks. Silence padding can preserve duration even when dialogue is lost. Unfilled losses may still affect sync. See [audio repair and authored gaps](../development/media-pipeline-and-tool-selection.md#audio-repair-and-authored-gaps).

## Audio core and extension terminology

“Core” does not necessarily mean a separate selectable disc track. It can be a compatible substream within a compound coded presentation. Different tools may display:

- one logical TrueHD/DTS-HD track;
- the lossless presentation and compatibility core separately; or
- only the core when extension parsing is unsupported.

Track count shown by one tool is therefore not sufficient evidence of the physical stream layout.

## Lossless-audio conversion decisions

The project’s conversion policy can be summarized as:

| Source family | Possible target | Loss model | Project note |
| --- | --- | --- | --- |
| LPCM | FLAC | Lossless PCM-to-PCM representation | Controlled by the lossless-audio option |
| FLAC | FLAC | Lossless | Usually copy unless processing requires re-encode |
| TrueHD/MLP or DTS-HD MA | FLAC | Lossless for a correctly decoded channel presentation | Immersive variants require explicit opt-in |
| DTS core / DTS-HD HR | unchanged | Source is lossy | Excluded from automatic lossless conversion |
| Lossless source | AAC/Opus | Lossy | Encode workflow only, per selected policy |
| AC-3/E-AC-3/AAC/Opus | unchanged | No new codec generation | Selected lossy audio is normally preserved |

### Extraction losses and conversion checks

Consider an audio interval scheduled for 100 seconds. If extraction delivers 98 seconds, the report shows a two-second shortfall. If decoding produces 4,704,000 samples per channel at 48 kHz, FLAC must retain all 4,704,000. Even a one-sample difference keeps the entire original track. The two seconds missing before conversion do not cause a second fallback.

- Disc extraction compares each continuous interval with the samples tsMuxer delivered, excluding initial offsets and authored gaps. Decoding compares the extracted duration with the PCM duration. Shortfalls above 0.1 seconds are reported. [Repair and silence padding](../development/media-pipeline-and-tool-selection.md#audio-repair-and-authored-gaps) have separate counters.
- FLAC validation compares sample rate, channels and samples per channel in each interval. Tracks with gaps also require correct start times. Extra samples in one interval cannot offset missing samples in another.
- For AAC and Opus, subtract each converted duration from its PCM duration. The largest positive difference must stay within the configured threshold (default 1 second). If two intervals fall short by 0.6 and 0.7 seconds, the result is 0.7 seconds.
- When encoding from an existing MKV, the application [reads gap records or detects timestamp discontinuities](../development/media-pipeline-and-tool-selection.md#4-track-processing-and-output) and checks conversion against decoded PCM.

## Demux and remuxing

Demux exports selected tracks before muxing. Video is optional. The trailing `.*` in the output name stands for each track's suffix. Files for the same episode share a prefix, for example `EP01.T02.eng DELAY 32ms - Commentary.ac3` and `EP01.chapters.txt`. A matching numbered text file holds metadata that does not fit in the filename.

A single-track MKA can preserve gaps between audio segments. The filename delay positions the entire track. If you already applied the delay to its timeline while editing, set it to 0 when muxing.

Track assembly and Encode with Demux input share a track table that recognizes common BluraySubtitle, eac3to and DGDemux filenames. It matches tracks, chapters and covers within each folder. Tracks with the same output name are muxed in table order. Output preserves relative paths, copies companion files and skips unchecked tracks.

## Ordered chapters and editions

A Matroska edition describes a playback sequence. Ordered chapters can jump to an earlier point in the same file or reference a segment in another MKV by its Segment UID. For example, two cuts can play A–B–C and A–D–C while storing A and C only once. The container duration can exceed the running time of either cut. Use a player with ordered chapter support, such as mpv, and select the edition there. Players that ignore the order may play the alternate scenes after the default cut.

For Blu-ray Remux and Encode, both MKV modes check the selected tracks within each output range. If a codec, channel layout, sample rate or video format changes across PlayItems, the affected ranges are processed separately. Compatible results share a file. If the difference remains, open `Film.mkv` and keep `Film.segments.01.mkv` and any later numbered files in the same folder. A player without ordered chapter support may stop at the end of the first segment.

With disc input, choosing **Multi-edition MKV** in Remux or Encode groups recognized video versions automatically. This works before or after loading a disc. Automatic grouping looks for shared source intervals and different footage. When the disc menu identifies a whole alternate episode, the other episodes can establish the playlist match without contributing footage to that output. Each authored camera angle can supply an edition from the same playlist. The first main row supplies the filename and track selection. On multi-angle discs, the angle selected in the playlist table is the default. Open **Editions…** to exclude versions or change their names.

Each edition keeps its own chapter marks. The default cut is stored in full. Additional cuts reuse matching M2TS intervals on the same source clock, including part of a longer clip. The remaining scenes usually go into the same file. When Remux includes a Dolby Vision enhancement layer, linking is enabled initially because some players skip frames during in-file Profile 7 jumps. You can change this in **Editions…**. Enabling segment linking puts them in one companion named `<stem>.segments.mkv`. Move the pair together. The main file plays the default edition. Opening the companion alone plays the stored differences in physical order.

All editions need compatible tracks. Hover over the main filename to see which default tracks were excluded. If a manual track selection is incompatible, review **Editions…** before starting. Silent and duplicate track removal is disabled for grouped outputs because a short scene can contain silence in an otherwise active track. Turn off audio gap export before grouping.

Embedded subtitle tracks follow the selected scenes. A single subtitle file can serve multiple editions if the durations match and every shared interval occupies the same playback time. Check that the dialogue and signs actually match both versions. For soft subtitles or burn-in, use SRT, ASS or SSA. Cues spanning a cut continue on the next scene. Timed effects in an ASS cue can restart at the cut. In external mode, Encode copies the subtitle once beside the main file. For different timelines, use the authored subtitle tracks or expand one edition at a time and supply its own file.

When encoding from a disc, the default video and the remaining physical intervals are encoded separately with the same row settings. If a replacement uses a whole new clip, the entire clip is encoded. The application does not search for matching frames in different clips.

A complete creditless episode can share commentary with the regular episode. Keep the matching commentary row checked in the SP table. Keep the LPCM program audio and LPCM commentary selected. The program checks the episode length, internal marks and positions of shared scenes, then compares the decoded program audio of each alternate scene with the same interval on the main timeline. The commentary samples for those intervals come from the original commentary track. A separate commentary that cannot be matched during planning stays an SP. If decoded audio fails the check during muxing, the output stops to prevent misplaced commentary. No opening or ending is substituted from a separate extra.

When encoding an existing MKV, the reader resolves links within the same folder and checks the selected edition against the source files. A missing or ambiguous UID, incompatible tracks or a nested edition reference can prevent expansion. Standard MKV and MP4 use the selected playback order. Cuts between independently decodable frames can require a large temporary lossless SDR file. HDR and Dolby Vision cuts that would lose metadata stop with an error. Choose **Multi-edition MKV** to keep all editions and consolidate linked scenes into the output file.

## Subtitle models

Subtitles fall into two broad models:

- **text subtitles**, where the container stores text, timing, and possibly styling instructions; and
- **bitmap subtitles**, where the stream supplies images, palettes, placement, and display composition.

### SRT

SubRip (`.srt`) is a sequence of cue blocks separated by a blank line. A normal block contains:

1. a decimal cue number;
2. a start and end timestamp separated by `-->`;
3. one or more text lines; and
4. a blank line terminating the block.

```srt
1
00:00:01,000 --> 00:00:03,500
First subtitle line
Second subtitle line

2
00:00:05,250 --> 00:00:07,000
Another subtitle
```

The conventional timestamp form is `HH:MM:SS,mmm`, where `mmm` is milliseconds. Cue numbers identify file order but are not presentation timestamps; tools commonly renumber them after cutting or joining. SRT does not have a single rich style system. Some renderers accept a small HTML-like subset, but support is inconsistent and should not be relied upon for precise layout.

Character encoding is also not declared reliably inside an SRT file. UTF-8 is the safest exchange choice. BluraySubtitle's conversion path tries several Unicode and legacy encodings for existing files, but newly created text should be UTF-8 whenever possible.

When SRT is stored in Matroska as `S_TEXT/UTF8`, the container block timestamp and duration replace the numbered-file timing lines. The block payload contains the UTF-8 cue text, not a complete embedded `.srt` file.

### ASS and SSA

Advanced SubStation Alpha (`.ass`) and SubStation Alpha (`.ssa`) are text-based formats with rich styles, positioning, transforms, drawing, karaoke, and font dependencies. Correct rendering can require attached or installed fonts.

**Merge Subtitles** lists missing fonts per ASS or SSA file, including archive members. Click **Missing fonts** to view and copy the report. The check uses system fonts and the [extra ASS font folder in Blu-ray DIY](Blu-ray-DIY.md#choosing-a-subtitle-format). After adding fonts, click **Recheck fonts**. Missing fonts do not prevent merging the text.

An ASS file is divided into named sections. The important sections are:

| Section | Contents |
| --- | --- |
| `[Script Info]` | Script type, title, script resolution, wrapping and other global settings |
| `[Aegisub Project Garbage]` | Optional editor state; not presentation content |
| `[V4+ Styles]` | A `Format:` schema followed by named `Style:` rows |
| `[Events]` | A `Format:` schema followed by `Dialogue:` and optional `Comment:` rows |

A minimal example is:

```ass
[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,60,&H00FFFFFF,&H00000000,&H80000000,0,0,1,3,1,2,60,60,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:04.50,Default,,0,0,0,,First line\NSecond line
```

`Format:` declares the column order, so a parser should use it instead of assuming one fixed layout. The final `Text` field may contain commas. ASS time normally uses `h:mm:ss.cc`, with centiseconds rather than SRT's milliseconds. `\N` is a forced line break. Override tags inside braces, for example `{\i1}`, `{\pos(960,900)}`, or `{\fad(200,200)}`, can change style, position, animation, drawing, and karaoke for part of an event.

`PlayResX` and `PlayResY` define the script coordinate system; changing them without scaling styles and positions changes the rendered layout. A style's `Fontname` and the inline `\fn` tag use the font's internal family name, which may differ from its filename. Distributing the referenced fonts is therefore part of preserving an ASS presentation.

ASS/SSA can be:

- stored as a soft subtitle track in Matroska;
- distributed externally; or
- rendered to video or converted to a bitmap subtitle format.

Inside Matroska, the global script and style sections are stored as codec private data for `S_TEXT/ASS`/`S_TEXT/SSA`, while each event is stored in a timed block. Fonts should be normal Matroska attachments rather than legacy uuencoded `[Fonts]` data.

See [Installing subtitle fonts](#installing-subtitle-fonts) for Linux playback.

### PGS / Presentation Graphics

PGS is Blu-ray’s bitmap presentation subtitle system. A raw PGS stream is commonly stored in a `.sup` file. It is not text and cannot be edited as text without OCR or manual reconstruction.

A SUP packet commonly begins with:

```text
"PG" magic
PTS (32-bit, 90 kHz)
DTS (32-bit, 90 kHz)
segment type
segment length
segment payload
```

Important segment types include:

| Type | Name | Purpose |
| ---: | --- | --- |
| `0x14` | PDS | Palette Definition Segment |
| `0x15` | ODS | Object Definition Segment containing RLE bitmap data |
| `0x16` | PCS | Presentation Composition Segment |
| `0x17` | WDS | Window Definition Segment |
| `0x80` | END | End of a display set |

A rendered subtitle event is assembled from a display set rather than one standalone image packet. Composition state can acquire, update, reuse, or clear objects. Cutting or concatenating PGS therefore requires timestamp adjustment and preservation of the definitions needed to render each display set.

### IGS / Interactive Graphics

IGS is interactive menu graphics, not ordinary PGS subtitles. See [HDMV/BD-J menus](Blu-ray-Disc-Structure.md#hdmvbd-j-menus-and-igs) for composition and the image-extraction limits.

### TextST

TextST is the Blu-ray text-subtitle format associated with stream type `0x92`. It is distinct from SRT and ASS even though all are text-oriented.

## Softsub, hardsub, and external subtitles

| Packaging | Result | Can be disabled? | Requires renderer/fonts at playback? |
| --- | --- | ---: | ---: |
| External | Separate subtitle file | Yes | Usually |
| Softsub | Subtitle track inside MKV | Yes | Text subtitles usually do |
| Hardsub | Pixels encoded into video | No | No, after encoding |

Converting ASS to PGS keeps subtitles selectable but rasterizes their appearance at a chosen resolution and frame/timing model. Hardsubbing rasterizes directly into the video and then subjects the result to video encoding.

## Playing merged Blu-ray subtitles

The bundled mpv switches merged subtitles with the active playlist and removes automatically added subtitles when returning to the disc menu. Use the subtitle menu to switch versions or select an embedded track. Explicit subtitle files and episode preview offsets take precedence.

- **BDMV** first looks for matching subtitles in `BDMV/PLAYLIST`, such as `00001.chs.ass` and `00001.cht.srt`. If none match, the player checks for copies beside the disc folder.
- **Blu-ray ISO** uses files beside the image. For example, `Disc_00001.chs.ass` matches `00001.mpls` on `Disc.iso`. A file without a playlist number, such as `Disc.chs.ass`, follows the sole main playlist selected in the app. Standalone playback matches the longest title. Include the playlist number for discs with multiple cuts.

For standalone mpv on Windows, copy `bluray_subtitles.lua` from `_internal/mpv-defaults/scripts` in the package or `tools/mpv` in the source tree to `%APPDATA%/mpv/scripts`. For mpv-lazy, use `portable_config/scripts` beside the player. Restart the player. Versions of mpv-lazy without interactive menu support can play titles directly.

## External and embedded MKV chapters

| Sidecar for `EP01.mkv` | Use |
| --- | --- |
| `EP01.pbf` | PotPlayer bookmarks with millisecond precision. Press `H` to view them. mpv and mpv-lazy can read them with `bluray_chapters.lua`. |
| `EP01.chapters.ffmetadata` | Chapters for mpv with times on the original 90 kHz disc clock. |
| `EP01.chapters.xml` | Matroska chapters for MKVToolNix and for mpv or mpv-lazy with the supplied script. |

The bundled mpv includes `bluray_chapters.lua`. For standalone players, follow the [same installation steps](#playing-merged-blu-ray-subtitles) with this script. For `EP01.mkv`, the script checks `EP01.pbf`, `EP01.chapters.xml`, `EP01.xml`, `EP01.chapters.ffmetadata` and `EP01.ffmetadata` in that order. An explicit [mpv chapters file](https://mpv.io/manual/stable/#options-chapters-file) takes priority.

For XML, the script prefers the default visible edition and falls back to the first visible edition. It lists nested chapters on a single timeline and uses the first display name for each chapter.

For in-place edits, keeping existing chapters makes the new edition the default and retains the original editions separately. Replacement writes only the new chapters. Undo checks file identity, length and the affected byte ranges, then restores just those ranges. The next in-place edit replaces the undo record. Creating sidecars leaves it intact.

## mpv interface language

For playback started from BluraySubtitle, choose **mpv** in [Compare and edit languages](../../README.md#interface-and-settings). The right-click menu, playback controls and script messages share a player language file. Keep `%s` placeholders and menu shortcut markers such as `&S`. Each string occupies a single line.

To translate the file directly, copy `mpv/English.txt` from the built-in language folder to `languages/mpv` beside `config.json`. Use the same filename as the interface translation, such as `Français.txt`. uosc uses its own matching language when available. You can override individual messages. Entries without a translation fall back to English. Existing players keep their current settings until you start a new session.

## mpv timeline previews

The bundled uosc and thumbfast provide hover previews for ordinary video, BDMV and ISO sources. Disc previews follow the active playlist and pause during interactive menus. MVC previews show one eye. Configurations with an existing thumbnail provider keep it. See [Blu-ray playback and previews](../development/media-pipeline-and-tool-selection.md#blu-ray-playback-and-previews-in-mpv) for differences in track selection between playback and output.

## Linux desktop playback with mpv

Linux packages include uosc, mpv-lazy presets and shaders, and the English and Simplified Chinese right-click menus. For source installations, run the [Linux setup script](../../README.md#setup_linux_environmentsh-linux-runtime-environment) and reopen mpv. Start playback from BluraySubtitle to use the current interface language for the menu and uosc controls. In a source installation, the language selected during setup is the default when you open mpv directly. The default menu and controls scale to the current display.

### Picture, subtitles, and shaders

- Right-click and open **mpv-lazy** to apply the picture or subtitle preset. Each preset has a **Restore Previous** command. The picture preset enables display-synchronized interpolation and sets the shader list to QCOM Scaling and Sharpening. The subtitle preset sets the size, outline, color, and track preferences using the player's current font.
- Use **mpv-lazy → Shaders** to toggle individual shaders or clear the list. Upscaling shaders run when their scaling conditions are met. Compute shaders such as k7 modernAnime require a renderer and driver with the relevant GPU features. Applying several expensive shaders can cause dropped frames. [mpv-lazy shader guide](https://github.com/hooke007/mpv_PlayKit/wiki/4_GLSL)
- Use **Save as Default Settings** to apply the current picture, subtitle, and shader settings at the next launch. mpv reads these choices from `bluray-defaults.conf`.

[Shader sources and licenses](../../third_party/mpv_lazy_shaders/COPYRIGHT.md)

### Installing subtitle fonts

mpv loads matching font attachments from Matroska (MKV) by default. For a separate font archive, unpack the `.ttf`, `.otf`, and `.ttc` files. [mpv subtitle options](https://mpv.io/manual/stable/#subtitles)

- **mpv only**. Copy the files directly into the `fonts/` subdirectory of the active mpv configuration directory, usually `~/.config/mpv/fonts/`. Create the folder if needed. [mpv configuration directories](https://mpv.io/manual/stable/#files)
- **Current desktop user**. Copy the files into a subdirectory of `~/.local/share/fonts/` (or `$XDG_DATA_HOME/fonts/` if set), and run `fc-cache -f`. This also suits large font packs because mpv preloads files in its own font directory into memory. [Fontconfig user guide](https://fontconfig.pages.freedesktop.org/fontconfig/fontconfig-user.html)

Reopen mpv and load the matching ASS track. For an external subtitle, pass `--sub-file`. Add `-v` and look for `fontselect` in the log to see which font libass selected.

```sh
mpv --sub-file="/path/to/episode.ass" "/path/to/episode.mkv"
```

### VapourSynth filters

The standard Windows package and the bundled macOS player also offer these presets. The menu lists presets with all required plugins and models installed. Updates preserve custom edits to the filter menu.

- In **VapourSynth Presets**, select MVTools or RIFE for frame interpolation, CCD for chroma denoising, or BM3D for CPU luma denoising. Select the active filter again to turn it off. Selecting a different filter replaces the active one.
- **Interpolation Multiplier** applies to both MVTools and RIFE and defaults to 2×. Enter a decimal or a fraction such as `2.5` or `5/2` to use a custom multiplier. Values must be greater than 1× and at most 10×, with a reduced denominator no greater than 100. The choice is saved immediately and reused the next time mpv starts.
- RIFE interpolates at the source resolution. Setup installs the plugin and model on headless systems too. Playback requires a Vulkan-capable GPU and driver.

## Dolby Vision fundamentals

Dolby Vision is an HDR system that combines a coded picture representation with dynamic metadata used to adapt the presentation to a target display. Unlike static HDR metadata alone, the Dolby Vision metadata can change over time.

Useful terms are:

- **BL — Base Layer**: the independently decodable base picture, often compatible with HDR10 on UHD Blu-ray;
- **EL — Enhancement Layer**: additional coded data used by some Dolby Vision profiles;
- **RPU — Reference Processing Unit metadata**: dynamic Dolby Vision metadata carried in the HEVC stream;
- **MEL — Minimum Enhancement Layer**: an enhancement layer whose effective image residual is zero;
- **FEL — Full Enhancement Layer**: an enhancement layer that can carry additional residual picture information; and
- **profile**: a defined combination of coding, layer, compatibility, and metadata constraints.

### Dolby Vision on UHD Blu-ray

UHD Blu-ray Dolby Vision is commonly associated with profile 7. A disc can store a base HEVC layer and a dependent enhancement representation, with RPU metadata. Tool output may show two HEVC video tracks/PIDs, while a Matroska representation may combine the Dolby Vision data into one HEVC track.

Do not use “two video tracks” as the sole Dolby Vision test. Stream descriptors, HEVC NAL-unit content, and Dolby Vision metadata inspection provide stronger evidence.

### Profile 8.1 in this project

Before Remux, the project inspects the original RPU across the playlist and treats identification failure as FEL. Confirmed MEL is converted to profile 8.1 with `dovi_tool -m 2 mux --discard`; FEL or unrecognized layers retain profile 7 with BL, EL, and RPU. All parts of one playlist use the same output profile.

Encode has separate bit-depth, crop, native-writing/injection, and verification requirements. These are documented together under [automatic HDR metadata handling](Video-Encoding-and-VapourSynth.md#automatic-hdr-metadata-handling).

## Format identification checklist

When diagnosing a track, record all of the following:

1. source layer: MPLS, M2TS, MKV, or elementary stream;
2. container track ID and transport PID, if applicable;
3. codec ID and transport stream type;
4. language, name, default, and forced flags;
5. duration and start timestamp;
6. video pixel format/color metadata or audio sample format/channel layout;
7. core/extension or base/enhancement relationships;
8. whether timestamps, delays, or gaps exist only in the source container; and
9. whether the selected operation is stream copy, lossless conversion, or lossy transcode.
