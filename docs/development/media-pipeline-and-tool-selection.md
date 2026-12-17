# Media Pipeline Design and Tool Selection

English | [简体中文](media-pipeline-and-tool-selection.zh-Hans.md)

## Design goals

Blu-ray Remux and Encode share a cross-platform pipeline. Each output uses the tracks chosen in **Edit Tracks** and the time range in its output row. See the [code standards](code-standards.md#5-preflight-and-failure-handling) for request validation and failure handling.

## Current pipeline

### 1. In-process metadata parsing

At load time, the [MPLS parser](../../src/bdmv/mpls.py) reads PlayItems, chapter marks and STN entries across the playlist. A logical track belongs to a playlist, an STN category and a slot. Its PID can vary by PlayItem. The editor shows changes and missing occurrences and disables unsupported types and incompatible entries. See the [STN model](../wiki/Blu-ray-Disc-Structure.md#stn-table).

The [M2TS parser](../../src/bdmv/m2ts.py) lists tracks for standalone M2TS files. At extraction time tsMuxer uses `--check-pmt` to check selected PIDs and stream types against the PAT/PMT. Each request reuses the results for a given file.

### 2. Extracting playlist ranges with tsMuxer

The setup scripts resolve the latest commit on [Haruite/tsMuxer](https://github.com/Haruite/tsMuxer) `master` and build the CLI from that revision. Package checks verify the embedded Git revision and the playlist interface. For a source installation, point `TS_MUXER_PATH` at a build of this fork.

The [demuxer](../../src/runtime/disc_demux.py) passes the original MPLS to tsMuxer. Each `--playlist-ranges` interval includes its start and excludes its end, in 90 kHz ticks from the start of the playlist. For example, `0:5400000,5400000:10800000` requests two one-minute outputs. Consecutive Remux rows with the same primary playlist, selectors and codecs share a request. tsMuxer can merge overlapping reads during a clip visit. A repeated visit to that clip can still require another read.

For a logical selection such as `stn=audio:1`, tsMuxer follows the first primary audio slot across PlayItems. It resolves each PID, applies the clip windows and handles joins. Standalone M2TS files use `track=` to select physical PIDs over the entire clip and share the MPLS report format. Without CLPI, the first presentation timestamp and PCR span provide an estimate. This estimate is excluded from early-end and extraction loss calculations.

For a playlist cut without usable CLPI entry points, tsMuxer can scan the affected clip to rebuild a video index shared by the selected tracks and ranges. It keeps the pictures needed to decode the end of the selection in presentation order. Adjacent outputs can share pictures when a cut falls inside a GOP. For PGS, tsMuxer looks back for the display state at the cut so a subtitle already on screen appears from the start of the new interval.

The application checks the source, time base, requested ranges and track selectors in the `--demux-result` JSON report. It verifies the reported files, codecs and byte counts. A video cut may start at an earlier random access point. For each file, `outputStart + fileOffset − requestedStart` gives its position relative to the requested cut. A common shift keeps the earliest track at or above zero and moves chapters with the tracks. Subtitle cues retain their local times.

### 3. Track-aligned remux fallback

| Observation | Action |
| --- | --- |
| A slot changes PID | Follow the same logical track across the change |
| The PMT omits a declared PID | Try the same PID in the clip. Report recovered data. A conflicting type fails the track and the report identifies the PlayItem, PID and both types |
| An audio or subtitle slot is absent in part of the playlist | Preserve the authored gap |
| A declared audio or subtitle part fails | Stop by default. With **Allow partially missing non-video tracks**, retry just that track as separate PlayItem ranges, keeping successful files |
| An individual retry still fails | Report the clip and PID and leave a gap if the output has other usable parts of that track |
| A whole selected track is absent, video is incomplete, transport formats conflict or the report is invalid | Stop the output |

A declared gap can yield a partial track even when extraction succeeds. A nonzero exit code requires an identifiable failed part for selective retry. For separate audio files, the mux uses the previous file’s sample count and rate to position the next part.

### 4. Track processing and output

The [output plan](../../src/runtime/disc_pipeline.py) deduplicates selected main and episode-linked SP tracks. An attached track with a stable PID across identical clip windows can share the main scan. Tracks that depend on a different playlist’s changing PIDs, missing slots or TextST subpaths use that playlist. MKVToolNix muxes the elementary streams, processed audio, chapters and attachments. Each input has its own track ID. The application verifies the final track layout before publishing the file.

- `A_MLP` extracts the lossless TrueHD stream from an interleaved TrueHD/AC-3 PID. A separately selected AC-3 PID remains independent.
- PGS keeps forced flags within the selected track. For TextST, tsMuxer follows the SubPath and writes native `S_HDMV/TEXTST` in MKS files. The application verifies the codec and joins the cues on the playlist clock. When subclips have different styles, the completion report warns that the merged track uses the first style.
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

## Audio repair and authored gaps

The application passes the configured FFmpeg path to tsMuxer when available. [Audio repair](https://github.com/Haruite/tsMuxer/blob/master/docs/USAGE.md#repairing-blu-ray-audio-during-extraction) runs automatically inside each continuous part. tsMuxer can repair damaged headers or frame boundaries and recover matching original audio from another clip on the disc. For supported TrueHD, DTS, DTS-HD, AC-3 and E-AC-3 layouts it can use compatible silence verified by FFmpeg. Truncated LPCM can retain complete sample groups and fill the remainder with zeros.

The completion report gives counts of repaired, recovered, silence-padded and unfilled units for each affected output and track. Units depend on the codec. Silence helps retain timing but cannot restore dialogue. Gaps longer than ten seconds or without compatible padding can remain unfilled and affect sync. A successful exit code alone cannot establish complete recovery.

For example, if the playlist omits an audio slot from seconds 4 to 12, the next part still starts at second 12. Extraction and conversion leave that interval empty. The partial-track option controls retries for failed occurrences independently of repair.

When the last complete audio frame ends before the selected interval, the track keeps its actual length. A truncated final frame can still be repaired. An internal gap followed by more audio still needs timing correction. The demux report distinguishes an early end of more than 32 ms from missing units and excludes estimated clip durations.

## Blu-ray error log

**Settings → General → Save a Blu-ray error log** also applies to the batch movie script through `remux.save_disc_error_log`. Each task writes a separate UTF-8 `disc-errors-*.log` in its output folder, with one JSON object per line. Entries survive extraction failures. The log contains source paths and decoder messages. Review it before sharing. Encoding a Remux file leaves the log in the source folder.

The [disc log](../../src/runtime/disc_errors.py) records the selected ranges and tracks, playlist clock corrections, incompatible declarations across PlayItems, STN and PMT discrepancies, failed selections, frame damage, repairs and early endings. Playlist checks use the declarations for clips visited by the task, including unselected slots. Only selected audio is decoded. The checks reuse audio analysis or conversion, and FFmpeg decodes copy-only tracks to a null output. Decoder messages describe the extracted stream and can include splice warnings.

Positions and durations use 90 kHz ticks unless a field specifies seconds. PlayItem indices start at zero. `lastProgress` is the last reported FFmpeg position and can be absent. For a multi-clip interval the associated clip is approximate. For an early ending, `audioEnd` and `expectedEnd` give the actual and planned ends on the playlist timeline.

## Audio processing

### Audio cleanup

Final Matroska outputs remove tracks below `-60 dB` decoded maximum volume and exact decoded duplicates within the same codec family and channel count. Tracks with different known languages are kept; duplicates retain the earliest source track. Every removal is reported. Standalone single-track audio skips this cleanup.

### Audio conversion policy

FFmpeg decodes TrueHD and DTS. Because FLAC cannot preserve DTS:X or TrueHD Atmos object metadata, Remux converts those streams only when its separate Advanced option is enabled. A failure in decoding, analysis, encoding, timeline reconstruction or validation in any interval keeps the entire original track.

Conversion processes only intervals containing audio and restores leading and intermediate gaps with Matroska timestamps. Extraction and decoding losses are reported separately. FLAC validation checks sample rate, channels and samples per channel against the PCM input in each interval. AAC and Opus use the greatest shortening of any one interval relative to PCM. See [extraction losses and conversion checks](../wiki/Media-Formats-and-Dolby-Vision.md#extraction-losses-and-conversion-checks).

## Audio encoder selection

### FDK-AAC instead of qaac

FDK-AAC suits cross-platform deployment and the setup scripts can build `fdkaac`. A positive setting selects a target bitrate. Auto uses FDK-AAC VBR 5.

### FLAC and intermediate PCM

Disc input reuses the LPCM Wave64 files from tsMuxer. Other disc audio needed for cleanup or conversion is decoded to 24-bit PCM per continuous interval. Remux-source Encode uses FFmpeg to batch-decode 32-bit PCM and retries individual tracks after a batch failure. Wave64 avoids the RIFF WAV 4 GiB limit.

Analysis and encoding reuse the decoded files. FLAC output follows the greatest detected 16-, 24-, or 32-bit effective depth across the complete logical track rather than the intermediate container width. The standalone multithreaded encoder handles matching-width continuous input; FFmpeg removes zero padding and provides 16/24-bit fallback. True 32-bit output requires the standalone encoder because FFmpeg's FLAC encoder is limited to 24 bits, so a sparse true-32-bit track remains unchanged rather than being down-packed.

AAC and Opus tracks with gaps are encoded one interval at a time. One append command rebuilds the Matroska timeline. AAC intervals are first wrapped in MKA to apply the MP4 edit list. Opus intervals append directly from Ogg, with pre-skip included in the spacing calculation. Cumulative offsets are rounded to milliseconds.

FLAC uses one encoder stream. The input sample counts determine a block size that aligns with every gap. If no common block size works, the original track is kept. A single ffprobe pass over the rebuilt track supplies frame times and sample counts for each interval. A standalone audio file cannot carry playlist gaps with timestamps, so a sparse standalone job fails explicitly.

## Tool responsibility summary

| Component | Responsibility |
| --- | --- |
| MPLS, CLPI and M2TS parsers | Track identity, clip windows, clocks and transport types |
| Haruite/tsMuxer | Transport type checks, STN and PID selection, ranges, audio repair, native TextST and extraction reports |
| FFmpeg and ffprobe | Audio probing, decoding, analysis, conversion and duration checks |
| FLAC, fdkaac and Opus | Encoding the selected audio targets |
| BestSource and LWLibavSource | Elementary and container input for the default VPy |
| dovi_tool and hdr10plus_tool | Dynamic metadata extraction, processing, injection and verification |
| MKVToolNix | Final mux, chapters, attachments, track verification and existing MKV operations |
