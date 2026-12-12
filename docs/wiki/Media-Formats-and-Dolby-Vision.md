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
| HEVC / H.265 | Primary UHD-Blu-ray codec, commonly 10-bit 4:2:0 with Rec. 2020/HDR signaling |
| AV1 | An Encode target through SVT-AV1, rather than a BDMV/UHD-BD source codec in this project |
| [FFV1](#ffv1) | Lossless video for preservation and intermediate files |
| [Apple ProRes](#apple-prores) | High-quality video for editing and post-production |

Codec names identify the bitstream; x264, x265, and SVT-AV1 are encoder implementations. See [encoder selection](Video-Encoding-and-VapourSynth.md#choosing-h264-h265-or-av1) for output depth, compatibility, and Dolby Vision constraints.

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
| AAC | Lossy Encode target via `fdkaac`; bitrate `0` selects FDK-AAC VBR mode 5. |
| Opus | Lossy Encode target; Auto uses 128 kbps for up to two channels and 256 kbps for more channels. |

FLAC preserves decoded PCM, not DTS:X or TrueHD Atmos object metadata. The project's FLAC output follows effective sample depth; conversion controls are in the [README](../../README.md#audio-controls).

Damaged TrueHD can retain a plausible container duration while decoded audio becomes shorter. The normal tools do not synthesize replacement TrueHD frames; consult the [documented limitation and validation](../development/media-pipeline-and-tool-selection.md#current-limitation-damaged-truehd-is-not-repaired) before discarding a problematic source.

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

### How FLAC duration loss is calculated

Blu-ray Remux and Encode use the selected MPLS range to determine **the expected duration of each continuous audio interval**. Adjacent PlayItems with continuous audio form one interval even across M2TS files or PID changes. Known gaps at the start or between intervals are excluded. Encoded silence contains samples and counts toward the duration. If a track ends early or loses frames within an expected interval, the missing time counts as a loss.

- Actual duration in seconds = samples per channel ÷ sample rate.
- Loss per interval in seconds = `max(0, expected duration − actual duration)`.
- The largest interval loss determines the result for the track. If two intervals fall short by 0.6 and 0.7 seconds, the result is 0.7 seconds. Extra samples in one interval cannot offset a loss in another.

The application reports a loss over 0.1 seconds. If the loss **exceeds** the fallback threshold (1 second by default), it discards the entire conversion and keeps the extracted original track in the MKV. A loss exactly at the threshold does not trigger fallback.

FLAC preserves the input PCM sample count. If the loss already exceeds the threshold after decoding compressed audio, the application skips FLAC encoding. Fallback cannot restore frames lost during extraction. The check cannot locate missing frames or establish sync throughout the title.

When encoding from an existing MKV, the application takes the expected duration from the file’s audio track. For tracks with gaps, it [reads gap records or detects timestamp discontinuities](../development/media-pipeline-and-tool-selection.md#4-track-processing-and-output) to identify continuous intervals without reopening the disc playlist.

On one UHD edition of *Avatar: The Way of Water*, playlist `00800.mpls` spans 41 PlayItems. With immersive audio conversion enabled, the Chinese TrueHD track (PID 4357) covered one continuous interval of 11,554.166911 seconds. The FLAC contains 554,567,920 samples per channel at 48,000 Hz.

```text
11554.166911 − 554567920 ÷ 48000 ≈ 0.668578 s
```

The log reports a loss of 0.669 seconds, so the default threshold accepts the FLAC. Subtracting the MKV track tag of `03:12:33.499` from the displayed playlist duration of `03:12:34.167` gives 0.668 seconds. Timestamp precision and rounding account for the roughly one-millisecond difference. The English TrueHD track (PID 4352) was already 14.519 seconds short after decoding, so the MKV retained the original track.

**Video and audio can also end at different times.** On one UHD edition of *Zootopia 2*, the Chinese DTS 5.1 track (PID 4354) ran about 8.075 seconds shorter than the video. The audio ending early in the final M2TS accounted for about 8.029 seconds. Remux copied this lossy DTS track directly without converting it to FLAC.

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

## Linux desktop playback with mpv

Linux packages include uosc, mpv-lazy presets and shaders, and the English and Simplified Chinese right-click menus. For source installations, run the [Linux setup script](../../README.md#setup_linux_environmentsh-linux-runtime-environment) and reopen mpv. Start playback from BluraySubtitle to use the current interface language for the menu and uosc controls. In a source installation, the language selected during setup is the default when you open mpv directly. The default menu and controls scale to the current display.

### Picture, subtitles, and shaders

- Right-click and open **mpv-lazy** to apply the picture or subtitle preset. Each preset has a **Restore Previous** command. The picture preset enables display-synchronized interpolation and sets the shader list to QCOM Scaling and Sharpening. The subtitle preset sets the size, outline, color, and track preferences using the player's current font.
- Use **mpv-lazy → Shaders** to toggle any of the 10 shaders or clear the list. Upscaling shaders run when their scaling conditions are met. Compute shaders such as k7 modernAnime require a renderer and driver with the relevant GPU features. Applying several expensive shaders can cause dropped frames. [mpv-lazy shader guide](https://github.com/hooke007/mpv_PlayKit/wiki/4_GLSL)
- Use **Save as Default Settings** to apply the current picture, subtitle, and shader settings at the next launch. mpv reads these choices from `bluray-defaults.conf`.

Setup and package builds verify the downloaded Ani4Kv2, AniSD, and QCOM shaders against the pinned mpv-lazy release. The Ani4Kv2 and AniSD model weights are for noncommercial use under CC BY-NC 4.0. [Shader sources and licenses](../../third_party/mpv_lazy_shaders/COPYRIGHT.md)

### Installing subtitle fonts

mpv loads matching font attachments from Matroska (MKV) by default. For a separate font archive, unpack the `.ttf`, `.otf`, and `.ttc` files. [mpv subtitle options](https://mpv.io/manual/stable/#subtitles)

- **mpv only**. Copy the files directly into the `fonts/` subdirectory of the active mpv configuration directory, usually `~/.config/mpv/fonts/`. Create the folder if needed. [mpv configuration directories](https://mpv.io/manual/stable/#files)
- **Current desktop user**. Copy the files into a subdirectory of `~/.local/share/fonts/` (or `$XDG_DATA_HOME/fonts/` if set), and run `fc-cache -f`. This also suits large font packs because mpv preloads files in its own font directory into memory. [Fontconfig user guide](https://fontconfig.pages.freedesktop.org/fontconfig/fontconfig-user.html)

Reopen mpv and load the matching ASS track. For an external subtitle, pass `--sub-file`. Add `-v` and look for `fontselect` in the log to see which font libass selected.

```sh
mpv --sub-file="/path/to/episode.ass" "/path/to/episode.mkv"
```

### VapourSynth filters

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
