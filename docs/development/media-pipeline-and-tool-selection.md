# Media Pipeline Design and Tool Selection

English | [简体中文](media-pipeline-and-tool-selection.zh-Hans.md)

## Design goals

Blu-ray Remux and Encode share a cross-platform pipeline. Each output uses the tracks chosen in **Edit Tracks** and the time range in its output row. See the [code standards](code-standards.md#5-preflight-and-failure-handling) for request validation and failure handling.

## Current pipeline

### 1. In-process metadata parsing

At load time, the [MPLS parser](../../src/bdmv/mpls.py) reads PlayItems, chapter marks and STN entries across the playlist. A logical track belongs to a playlist, an STN category and a slot. Its PID can vary by PlayItem. The editor shows changes and missing occurrences and disables unsupported types and incompatible entries. See the [STN model](../wiki/Blu-ray-Disc-Structure.md#stn-table).

At execution time the [M2TS parser](../../src/bdmv/m2ts.py) checks the PAT/PMT in the selected window. tsMuxer `--json` lists recognizable tracks in each relevant file. The request reuses these reports and skips the extra full read from `--scan`. Recognition alone cannot establish that every frame decodes successfully.

### 2. Why demux with tsMuxer first

Audio frequently needs cleanup, conversion or duration checks. Remuxing the entire title with MKVToolNix before extracting audio adds a large intermediate write, read and mux. tsMuxer can extract most Blu-ray stream types. The audio processor can use the extracted files directly, as can the video encoder. MKVToolNix handles final muxing, chapter and attachment inclusion, and track verification.

[teaching-droid/tsMuxer](https://github.com/teaching-droid/tsMuxer) fixes PlayItem window handling and TrueHD extraction. The original implementation could include the entire M2TS repeatedly when several PlayItems referenced different parts of it. The fork applies the authored windows with `--playlist-clips=played` and can separate TrueHD from its interleaved AC-3 compatibility stream. See the upstream [metaDemuxer.cpp](https://github.com/teaching-droid/tsMuxer/blob/v4.0.0/tsMuxer/metaDemuxer.cpp) and [main.cpp](https://github.com/teaching-droid/tsMuxer/blob/v4.0.0/tsMuxer/main.cpp).

The [demuxer](../../src/runtime/disc_demux.py) extracts stable PIDs for a whole title in one MPLS pass. For episodes and cuts it intersects the selected window with the PlayItems and writes a temporary playlist containing only those intersections. It retains the original clip clocks for IN/OUT and trims any outer keyframe expansion relative to the shorter playlist. Disc files remain untouched. Stream copying relies on usable random access points. Non-IDR boundaries can lose frames.

If a PlayItem and CLPI use disjoint time windows, the temporary playlist adopts the CLPI clock only when both durations match and the first stream PTS confirms the CLPI start. For joins of whole clips with DTS, tsMuxer already handles overlaps by PTS. The temporary playlist changes connection condition 5 to 6 to prevent a second frame removal based on cumulative duration.

### 3. Track-aligned remux fallback

| Observation | Action |
| --- | --- |
| An STN slot changes PID | Keep one logical track and extract adjacent occurrences with the same PID and codec together |
| An audio or subtitle occurrence is absent from the STN | Preserve the authored gap |
| PAT/PMT declares a PID that tsMuxer cannot identify | Try that clip with the declared codec and PID |
| A batch fails or lacks an output | Retry only missing tracks. If the whole batch fails without identifying a PID, separate video first and split remaining groups only as needed before retrying individual M2TS files |
| A declared non-video occurrence is missing or still fails | Fail by default. **Allow partially missing non-video tracks** permits gaps for these occurrences |
| A whole selected track is absent, video is incomplete or transport formats conflict | Stop the output |

Continuous fragments append by actual stream length. Only initial delays and known gaps affect audio placement. Subtitle timestamps preserve the blank time between the last cue and the next clip. Internal damage does not trigger per-clip audio realignment. Payload-only incompatibilities can still fail at mux time.

### 4. Track processing and output

The [output plan](../../src/runtime/disc_pipeline.py) resolves all providers for each file. Episode-linked SP contributes only selected additional audio and subtitles. The plan deduplicates tracks by M2TS path and PID. If multiple playlists use the same clip sequence and time ranges, a single demux pass includes both main and attached tracks. Each single-track input has its own track ID. The final mux applies language choices, rebased chapters and cover art. Track layout is verified before publication.

- TrueHD selection yields one lossless stream. Even if preflight lists an interleaved pair as `A_AC3`, the `A_MLP` reader extracts TrueHD so that resynchronization after damage does not leave AC-3 frames in the elementary stream. A separately selected AC-3 PID remains independent.
- PGS keeps forced flags within the selected track. TextST uses `keep-text` and `keep-textst` to create an MKS whose native `S_HDMV/TEXTST` format is checked before use.
- Remux processes extracted audio directly. The default Encode VPy opens elementary video with BestSource and containers with LWLibavSource. Automatic cropping samples the selected video PID within the original disc time range. Dual-layer Dolby Vision encoding uses BL for pictures and extracts RPU from EL for injection into compatible HEVC after encoding. See the [Encode pipeline](../wiki/Video-Encoding-and-VapourSynth.md#the-bluraysubtitle-encode-pipeline).

**Save .audio-gaps.json during Remux** records known gaps against final track UIDs. A continuous result has an empty track list. Remux-source Encode checks the media size and UIDs before reusing a record. If it is missing or invalid, FFmpeg detects timestamp gaps while decoding.

## Why eac3to is not the primary demuxer

eac3to lacks native cross-platform support. A compatibility layer adds dependencies and leaves the playlist timing issue below unresolved.

### Observed timing error on the Avatar UHD playlist

On 2026-07-26, eac3to 3.63 reported the following when listing title 3 for `00800.mpls`:

```text
M2TS, 1 video track, 8 audio tracks, 8 subtitle tracks, 2:42:03
TrueHD/AC3 (Atmos), [eng], 7.1 channels, 48kHz, ... -1001ms
DTS-HD Master Audio, [eng], ... -1000ms
...
TrueHD/AC3 (Atmos), [zho], 7.1 channels, 48kHz, ... -1000ms
```

All audio tracks received an approximately one-second negative delay, while the playlist duration is approximately `2:42:02`. A full demux of the same source produced 24 fewer video frames. At 24000/1001 fps, that is approximately 1.001 seconds, matching the additional reported delay.

This is a confirmed compatibility case for this source and eac3to version, not a claim that every eac3to operation has a one-second error.

## TrueHD and Atmos handling

### Current limitation: damaged TrueHD is not repaired

Transport loss or decoder resynchronization may skip frames. A raw `.thd` contains only delivered frames and cannot represent the missing time. Preflight does not decode every frame. Both `--json` recognition and a successful demux can coexist with decoding errors or shorter audio.

In an earlier test, tsMuxeR 2.7.0 reported completion for the 50.053-second Avatar clip `00096.m2ts`. Its two TrueHD PIDs decoded to 6.587 and 10.047 seconds with decoder errors. These observations apply to that version and sample only. They do not predict duration loss with 4.0.

Duration checks can prevent a shortened conversion from replacing an extracted track. They cannot restore samples already lost during extraction or realign audio after damage within a clip. **Allow partially missing non-video tracks** applies to whole occurrences that cannot be extracted.

### Why DGDemux is not integrated

DGDemux has produced substantially better results on the tested damaged TrueHD tracks. Its file-gap processing can fill damaged or missing regions so that the demuxed TrueHD duration stays close to the video duration.

However, the license distributed with DGDemux states that end users may invoke the executables directly, while use by or incorporation into third-party software requires explicit written permission from Donald A. Graft. It also prohibits redistribution. BluraySubtitle therefore cannot call, bundle, or integrate DGDemux without that permission.

Even if permission were obtained, adding DGDemux would introduce another full-disc demux stage, lengthen remux processing, add platform-specific packaging and command handling, and create a second track-order mapping path. The maintenance cost is not currently justified.

## Audio processing

### Audio cleanup

Final Matroska outputs remove tracks below `-60 dB` decoded maximum volume and exact decoded duplicates within the same codec family and channel count. Tracks with different known languages are kept; duplicates retain the earliest source track. Every removal is reported. Standalone single-track audio skips this cleanup.

### Audio conversion policy

FFmpeg decodes TrueHD and DTS. Because FLAC cannot represent DTS:X or TrueHD Atmos object metadata, Remux converts those streams only when its separate Advanced option is enabled. The shared conversion transaction applies to FLAC, AAC, and Opus targets: a decode, analysis, encode, timeline-rebuild, or duration-validation failure in any continuous interval keeps the complete original track.

Conversion processes only the intervals that contain audio and restores leading and intermediate gaps with Matroska timestamps without generating silence. The largest loss across individual intervals determines whether to keep the original track. For compressed disc audio, the application checks the decoded Wave64 header and skips FLAC encoding if the loss already exceeds the threshold. See [FLAC duration loss](../wiki/Media-Formats-and-Dolby-Vision.md#how-flac-duration-loss-is-calculated) for the calculation and disc examples.

## Audio encoder selection

### FDK-AAC instead of qaac

FDK-AAC suits cross-platform deployment and the setup scripts can build `fdkaac`. A positive setting selects a target bitrate. Auto uses FDK-AAC VBR 5.

### FLAC and intermediate PCM

Disc input reuses the LPCM Wave64 files from tsMuxer. Other disc audio needed for cleanup or conversion is decoded to 24-bit PCM per continuous interval. Remux-source Encode uses FFmpeg to batch-decode 32-bit PCM and retries individual tracks after a batch failure. Wave64 avoids the RIFF WAV 4 GiB limit.

Analysis and encoding reuse the decoded files. FLAC output follows the greatest detected 16-, 24-, or 32-bit effective depth across the complete logical track rather than the intermediate container width. The standalone multithreaded encoder handles matching-width continuous input; FFmpeg removes zero padding and provides 16/24-bit fallback. True 32-bit output requires the standalone encoder because FFmpeg's FLAC encoder is limited to 24 bits, so a sparse true-32-bit track remains unchanged rather than being down-packed.

AAC and Opus tracks with gaps are encoded one interval at a time. One append command rebuilds the Matroska timeline. AAC intervals are first wrapped in MKA to apply the MP4 edit list. Opus intervals append directly from Ogg, with pre-skip included in the spacing calculation. Cumulative offsets are rounded to milliseconds. Sparse FLAC uses one FFmpeg encoder stream with retained timestamp discontinuities because MKVToolNix cannot safely append independently encoded FLAC streams. The rebuilt result is decoded over all authored windows in one pass and the duration rule above is applied per interval. Standalone audio formats cannot represent a playlist gap without inserted samples, so a sparse standalone audio job fails instead of hiding the gap or adding silence.

## Tool responsibility summary

| Component | Responsibility |
| --- | --- |
| MPLS, CLPI and M2TS parsers | Track identity, clip windows, clocks and transport types |
| teaching-droid/tsMuxer | JSON preflight, whole-title or interval extraction and native TextST |
| FFmpeg and ffprobe | Audio probing, decoding, analysis, conversion and duration checks |
| FLAC, fdkaac and Opus | Encoding the selected audio targets |
| BestSource and LWLibavSource | Elementary and container input for the default VPy |
| dovi_tool and hdr10plus_tool | Dynamic metadata extraction, processing, injection and verification |
| MKVToolNix | Final mux, chapters, attachments, track verification and existing MKV operations |
