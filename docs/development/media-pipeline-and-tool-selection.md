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

Encode measures delays from the main video on a disc or the default independent video track in a Remux file. If no video is marked as default, it uses the first independent video. Audio-only files use the file origin. The editor compares first packet times at each disc cut and shows differing delays in output order. Muxing preserves the original video start and shifts each edited track by the difference between its requested and original delay. Subtitle shifts apply to all cues and default to zero. Audio deduplication compares decoded content and adjusted playback intervals, including the source start time for tracks omitted from the gap record.

For Remux input, the chapter editor reads the full Matroska XML. Before accepting edits, it checks time bounds and tests the chapters in a small mux with the installed MKVToolNix. Untouched chapters pass through. Clearing the list removes them from the output. Encode applies attachment edits to the temporary mux result, checks the metadata and extracts new or replaced attachments to compare their SHA-256 hashes with those captured during editing.

## Blu-ray extraction and tool selection

BluraySubtitle selects logical tracks from the STN, extracts them with tsMuxer and uses MKVToolNix for Matroska assembly. Tests on 2026-12-17 covered [opening delay](#eac3to-and-opening-delay), [playback windows and logical tracks](#playback-windows-and-logical-tracks), [MPLS identification](#mkvtoolnix-chapters-and-track-detection), [individual M2TS files](#reading-individual-m2ts-files-with-mkvtoolnix), [muxing performance](#mkvtoolnix-muxing-performance) and [damaged audio](#extracting-damaged-audio). Track counts and durations can match even when the extracted pictures or audio are wrong.

The UHD copies of *Avatar*, *Avatar: The Way of Water*, *Zootopia* and *Zootopia 2* were all reauthored (DIY) discs. Inconsistent updates to playlists, clip information and streams during reauthoring could explain timeline offsets, conflicting track declarations or missing tracks. The results apply to these copies. Without unmodified retail discs for comparison, the origin of each anomaly remains uncertain. Separate synthetic discs isolated cut points, repeated playback and damaged audio.

### tsMuxer and PlayItem timing

The [teaching-droid fork](https://github.com/teaching-droid/tsMuxer) addressed a core timing problem. A PlayItem can use only part of an M2TS file. In played mode the demuxer uses [IN_time and OUT_time](https://github.com/teaching-droid/tsMuxer/commit/13a509ff) and preserves [deliberate replays of the same interval](https://github.com/teaching-droid/tsMuxer/commit/664e36b9). A cut can require an earlier key picture for decoding.

[Haruite/tsMuxer](https://github.com/Haruite/tsMuxer) builds on that work. The following changes matter to BluraySubtitle.

| Problem | Handling in the current fork |
| --- | --- |
| A PID changes meaning, a slot changes PID or a clip is omitted during parsing | [Keep the PlayItems](https://github.com/Haruite/tsMuxer/commit/c5cc598b) and resolve the selected STN slot per item. Separate TrueHD from its AC-3 companion before cutting and handle repeated DTS cores at joins. |
| Multiple episode extractions reread the same source | [Extract multiple ranges](https://github.com/Haruite/tsMuxer/commit/75e322d0) with shared reads, retaining offsets, gaps and independent files. The [standalone M2TS interface](https://github.com/Haruite/tsMuxer/commit/d8142380) uses the same report format. |
| A remastered clip has a different clock or incomplete tables | [Verify and align the clip clock](https://github.com/Haruite/tsMuxer/commit/02d4650b) when the full interval matches, rebuild missing video indexes, try PIDs absent from the PMT and report incompatible declarations. Preserve video dependencies and active PGS cues at cuts. |
| Audio is damaged or ends early | [Report repairs and early endings](https://github.com/Haruite/tsMuxer/commit/ec14a5ee) separately. Repair damaged units inside continuous intervals and leave a clean short ending unpadded. |

The fork can also [write and verify a numbered M2TS and CLPI pair](https://github.com/Haruite/tsMuxer/commit/28e6a682). It can retain or remap PIDs and preserve clip timing. BluraySubtitle’s Matroska workflow uses the extraction interface.

### eac3to and opening delay

A 2026-07-26 test of eac3to 3.63 showed roughly one second of negative audio delay on the *Avatar* UHD disc. In the follow-up, Linux 4.02 omitted the first 24 pictures. Windows 4.05 kept them but underreported the picture count by 24.

The tests ran eac3to 4.05 on Windows and the native Linux 4.02 build on Ubuntu 26.10 under WSL 2. Their supplied configurations used fast and normal checks respectively. Both version and platform changed, so the tests cannot isolate the effect of the operating system.

The full extraction of *Avatar* (2009) UHD title 3, `00800.mpls`, covered 39 PlayItems, HEVC, three English audio tracks and chapters. The playlist lasts 9,722.003 seconds at 24000/1001 fps. Counting HEVC first slices and parsing the stream independently with FFmpeg gave the same picture counts.

| Measurement | 4.02 Linux | 4.05 Windows |
| --- | ---: | ---: |
| Detailed title listing | 2:42:03 | 2:42:00 |
| Delay on eight audio tracks | −1001 or −1000 ms | No second-scale offset |
| Reported picture count | 233,067 | 233,071 |
| Pictures in the elementary stream | 233,071 | 233,095 |
| Chapters | 36 | 36 |

For 4.05 the first three pictures of every PlayItem matched their expected positions. Removing the first 11,811 bytes of its video (24 pictures, 1.001 seconds) yielded a byte-for-byte match with 4.02. The corresponding prefixes were 31 AC-3 frames (992 ms) and 94 DTS-HD MA frames (about 1,002.67 ms). Applying the listed negative delay again to trimmed audio would double the correction. The earlier 3.63 build was not retested.

Both TrueHD files started at the same point. The 4.02 filename included `DELAY -1001ms`. It reported failed gap correction and an empty track but returned 0. Comparing access units showed one extra unit at each of the 38 joins in 4.02, about 31.67 ms in total. Both streams decoded to the end with `quant_step_size larger than huff_lsbs` diagnostics.

### Playback windows and logical tracks

Decoded frame hashes were compared on a generated 24 fps AVC disc. Both eac3to builds gave the same results.

| Playlist arrangement | Expected pictures | eac3to default | `-strictpl` | mkvmerge 104.0 |
| --- | ---: | ---: | ---: | ---: |
| Seconds 4–12 of a 16-second file | 192 | 384 | 192 | 192 |
| Same file played twice in full | 768 | 768 | 768 | 768 |
| Seconds 4–8, 8–12 and 4–8 of the same file | 288 | 1,152 | 288 | 288 |
| Two four-second clips played A-B-A | 288 | 288 | 288 | 288 |
| Seconds 4.5–11.5 starting inside a GOP | 168 | 384 | 156 | 156 |

In the last test, strict mode and mkvmerge both started at frame 120 instead of the requested frame 108, counting from zero. A separate test with identical files showed both eac3to builds constructing incorrect M2TS paths when extracting directly from an MPLS under a Chinese directory name. The ASCII path worked.

*Avatar* `00002.mpls` plays 150, 151, 151, 151, 150. The second LPCM slot switches to PID `0x1102` on the third visit to 151. Both eac3to builds repeated all clips but stayed on `0x1101`. mkvmerge failed to append the differing track counts by default. Selecting `--audio-tracks 1,2` completed the mux but also produced the wrong audio at seconds 5–7. Comparing PCM against the two physical PIDs confirmed that the current tsMuxer’s `stn=audio:2` followed the correct stream. Both choices contained 384,000 samples.

### MKVToolNix chapters and track detection

The tests used 104.0. The relevant input, mux, output and extraction modules in `c55e94a3f` matched release-104.0. [Append mapping](https://codeberg.org/mbunkus/mkvtoolnix/src/commit/2836ac01aa18cabf13fb37b9d2fc1afc5fb5408a/src/merge/mkvmerge.cpp#L3107) uses local track IDs. The [chapter parser](https://codeberg.org/mbunkus/mkvtoolnix/src/commit/2836ac01aa18cabf13fb37b9d2fc1afc5fb5408a/src/common/bluray/mpls.cpp#L477) drops the last entry mark by default if it lies within five seconds of the end.

| UHD feature 00800.mpls | STN entries | Output tracks / distinct PIDs | Source marks | Default chapters | Last entry kept |
| --- | ---: | ---: | ---: | ---: | ---: |
| Avatar | 17 | 19 / 17 | 36 | 35 | 36 |
| Avatar: The Way of Water | 16 | 18 / 16 | 76 | 75 | 76 |
| Zootopia | 13 | 14 / 13 | 23 | 22 | 23 |
| Zootopia 2 | 13 | 13 / 12 | 24 | 23 | 24 |

These are identification results. Adding `--engage keep_last_chapter_in_mpls` when opening the MPLS preserved the final mark. A TrueHD companion can appear separately and a Dolby Vision enhancement layer can merge with the base layer. Track counts alone cannot establish coverage.

The *Zootopia 2* playlists 00054, 00062, 00063, 00068, 00069, 00072, 00074 and 00077 each declared 15 tracks. Default detection found only five PGS tracks. Further testing of 00054 showed the following.

- Increasing `--probe-range-percentage` to 100 did not restore video or audio. Direct muxing returned 0 and produced a 7,678-byte file with five empty tracks.
- The PlayItem and physical clip had equal durations with clocks about 588.349 seconds apart. Both eac3to builds detected the discrepancy with `-auditpl`. Strict mode skipped all base-layer video and failed.
- Moving only the IN, OUT and chapter times on a test copy let mkvmerge produce 13 tracks and 1,538 video pictures with a Dolby Vision Profile 7 enhancement layer. A packet scan confirmed that `0x12A5` and `0x12A6` had no data. Five audio PIDs also had conflicting STN and PMT types.

These cases involve opening an MPLS directly in mkvmerge. BluraySubtitle’s [muxing workflow](../../src/runtime/disc_pipeline.py) generates chapters for each output range, passes them with `--chapters` and sets explicit append mappings for separate track parts. Before publishing, it checks the track layout and rejects tracks whose statistics explicitly report zero frames or bytes.

### Reading individual M2TS files with MKVToolNix

Each PlayItem in the four DIY copies of `00800.mpls` was checked with `mkvmerge -J clip.m2ts` against the PIDs in its STN. MKVToolNix 104.0 missed tracks in three intermediate clips among [168 individual M2TS files](../testing/2026-12-17-m2ts.csv). The PMTs listed the affected PIDs, and a packet scan found payload for all of them. The baseline and performance builds gave the same default identification results for these clips.

| Film and PlayItem | Previous → affected → next clip | PIDs missed by default | Tracks at default → 5% probe | Subtitle `0x12A0` ID (previous → affected) |
| --- | --- | --- | ---: | ---: |
| *Avatar*, item 5 | 00108 → 00073 → 00109 | `0x1011` HEVC | 18 → 19 | 11 → 10 |
| *Avatar*, item 29 | 00119 → 00096 → 00120 | `0x1011` HEVC | 18 → 19 | 11 → 10 |
| *Avatar: The Way of Water*, item 6 | 00084 → 00123 → 00086 | `0x1103` and `0x1104` AC-3, `0x1105` TrueHD and companion AC-3 | 14 → 18 | 10 → 6 |

Muxing each affected clip on its own returned 0. Both *Avatar* outputs contained only audio and subtitles. The *Way of Water* output lacked four audio tracks. Appending `previous.m2ts + affected.m2ts + next.m2ts` returned 2 in all three cases because the middle input lacked ID 18 or 14. This explains the earlier Remux fallback that checked the local ID of each selected PID across clips. Even a missing unselected track can renumber later selected tracks.

The [default probe percentage](https://codeberg.org/mbunkus/mkvtoolnix/src/commit/2836ac01aa18cabf13fb37b9d2fc1afc5fb5408a/src/merge/generic_reader.cpp#L22) is 0.3%. The [TS reader](https://codeberg.org/mbunkus/mkvtoolnix/src/commit/2836ac01aa18cabf13fb37b9d2fc1afc5fb5408a/src/input/r_mpeg_ts.cpp#L1370) uses the larger of that fraction of the file and 10 MiB as its probe limit, capped at EOF. [Tracks that fail probing](https://codeberg.org/mbunkus/mkvtoolnix/src/commit/2836ac01aa18cabf13fb37b9d2fc1afc5fb5408a/src/input/r_mpeg_ts.cpp#L1599) receive no local ID.

- Both *Avatar* clips started with a PMT before the PAT. The next HEVC video parameter sets (VPS) occurred at about 10.33 and 10.23 MiB. In separate 18 MiB copies of each opening, moving the PAT ahead of the two PMT packets restored video detection at the default limit. Only the first three TS packets were reordered, retaining each position’s arrival timestamp and all subsequent data.
- In *The Way of Water*, each affected audio PID had only one PES start within the first 10 MiB. The second starts were all beyond 12.6 MiB. The probe log still requested more data at the default limit.
- All 38 *Zootopia* clips exposed the expected PIDs. In all 50 *Zootopia 2* clips, `0x1015` was combined with the Dolby Vision base layer. With `--engage keep_dolby_vision_layers_separate`, all 50 exposed the enhancement layer separately.

A 1% probe still left all three affected files at the 10 MiB limit. With `--probe-range-percentage 5`, all three standalone muxes recovered the missing tracks and all three append operations returned 0. This percentage was verified only on these samples. Logical track selection, absent streams and playback windows still need separate checks. The current [track-aligned fallback](#3-track-aligned-remux-fallback) uses tsMuxer extraction reports to handle failed intervals.

### MKVToolNix muxing performance

On 2026-12-17, three mkvmerge 104.0 builds ran on Windows 11 with an i5-13600KF. Both input and output were on drive C, a Lexar ARES 4 TB NVMe SSD. All builds used MSYS2 UCRT64, GCC 16.2.0, `-O2 -DNDEBUG` and the same dependencies.

- **Baseline** used the 104.0 release source.
- **Parser only** used `memchr` to locate the final `0x01` of each candidate start code in AVC and HEVC elementary streams, then checked the preceding zeros. The parser scans only new bytes and recognizes three- and four-byte start codes across buffer boundaries.
- **Both changes** also reduced the MKV write buffer from 20 MiB to 1 MiB on Windows fixed drives that explicitly report [no seek penalty](https://learn.microsoft.com/en-us/windows/win32/api/winioctl/ns-winioctl-device_seek_penalty_descriptor). Rotating disks, failed queries and other platforms retain the 20 MiB buffer.

| Input | Baseline | Parser only | Both changes | Throughput gain |
| --- | ---: | ---: | ---: | ---: |
| Eight elementary streams with HEVC | 7.390 s · 481.3 MiB/s | 5.537 s · 642.4 MiB/s | 5.270 s · 675.0 MiB/s | 40.2% |
| Three elementary streams with AVC | 2.060 s · 501.8 MiB/s | — | 1.445 s · 715.4 MiB/s | 42.6% |
| Eight-track MKV remux | 4.632 s · 768.0 MiB/s | — | 4.405 s · 807.6 MiB/s | 5.2% |

The eight-track input was a 481-second excerpt from *Avatar* with one HEVC video track, two FLAC audio tracks and five PGS subtitle tracks. One test muxed the eight extracted streams. The other remuxed the same excerpt from MKV, bypassing the elementary stream start code scanner. A 241-second excerpt from *Stars Align* supplied one AVC, one FLAC and one AC-3 track.

PGS compression was disabled. All runs used `--deterministic lab1217` and `--flush-on-close`. Each combination ran once to warm up, then six times with the build order rotated. The table shows median wall time from process start to exit, including the final flush. Extraction, conversion and hashing were outside the timed interval. Throughput is the MKV size divided by median time. Input reads could hit the system cache. These figures measure muxing on this system and do not establish sustained SSD speeds.

Both elementary stream cases were faster than baseline in all six rounds. The parser alone raised eight-track HEVC throughput by 33.5%. MKV remuxing improved in five of six rounds, with a smaller gain. Round 0 in the [individual runs](../testing/2026-12-17-mkvmerge.csv) was the warm-up. For each input, all builds produced identical SHA-256 hashes during warm-up. Every timed output matched the expected size.

### MKVToolNix maintenance

BluraySubtitle has no current plans to maintain an MKVToolNix fork. tsMuxer handles logical track selection, timeline correction and audio repair. BluraySubtitle generates chapters and handles [AAC priming](#aac-encoder-priming) before muxing. The performance changes were confined to experimental builds and are outside the release pipeline. Wider adoption would start with reproducible cases and patches for upstream review, plus tests on more devices.

## Blu-ray playback and previews in mpv

### Track sources and playback state

BluraySubtitle passes a selected MPLS to mpv through `bd://mpls`. Interactive navigation uses `bd://menu` with a separate disc device. mpv 0.42.0 registers the tracks declared by libbluray for the title and can add physical streams from the transport. Player track IDs belong to the playback session. Check output selections against each PlayItem's STN category, ordinal and PID. The following observations concern playback with the project's Windows build of mpv.

| Check | Reproduction and effect |
| --- | --- |
| Hidden audio and language | On volume 1 of The Apothecary Diaries season 2, `00000.mpls` joins six clips and declares only `0x1100`. All six M2TS files contain `0x1100` and `0x1101`, both tagged `jpn` in CLPI. mpv lists both LPCM tracks and leaves `0x1101` unlabeled. Opening episode 29's commentary playlist `00003.mpls` directly reverses the result. It declares only `0x1101` and mpv leaves `0x1100` unlabeled. Opening `00004.m2ts` directly leaves both unlabeled. |
| Title changes | In disc menu mode, select `00000` and then `00003`. mpv selects the correct PID `0x1101` but reuses its old empty language label. The player can also retain a previous embedded subtitle even though `00003` declares no PG stream. Recheck the actual tracks after changing titles. |
| External subtitle selection | With `00000.ass` alongside the main playlist, manually select embedded PGS, switch to the commentary and return. The merged subtitle loader selects the ASS track again. It reloads subtitles by active MPLS, so even the same title may receive a different subtitle ID. |
| Multiple tracks in one language | Preview passes language preferences using `alang` and `slang`. Three Chinese tracks on Zootopia 2 `00800.mpls` share `zho`. Supplying only this language selects E-AC-3 on `0x1101` and cannot specify DTS on `0x1102`. TrueHD and the AC-3 core sharing its PID can also appear separately. |
| DTS-HD MA seeking | Starting Alita 3D ISO `00800.mpls` at 1457.5 seconds with the first DTS-HD MA track produced an FFmpeg diagnostic about residual channels without a core. Playback continued. Starting at the beginning or selecting the second AC-3 track at the same position did not reproduce it. This log alone cannot establish disc damage. |

### Timeline thumbnails

uosc displays the image. The bundled adaptation of [thumbfast](https://github.com/po5/thumbfast) starts a preview process on first hover, coalesces pointer movement and seeks precisely when the pointer settles. The preview omits the main player's menu, audio, subtitles and VapourSynth presets. It requires seekable video and suppresses disc previews during interactive menus or when the active title cannot be identified.

Upstream thumbfast reopens `bd://menu` alone, losing the device and current title. Opening a bare MPLS path in a separate player also bypasses the main player's path conversion. The preview rebuilds a `bd://mpls` URL from the opened source and active title, follows the angle and discards the old image on title changes. MVC previews use one eye of the original video because the temporary stereo track belongs to the parent. For video above 1080p, the preview shows a keyframe first, then seeks to the requested time. UHD previews use FFmpeg scaling and tone mapping, avoiding a dependency on `zscale` and an undersized demuxer buffer limit.

## Audio repair and authored gaps

The application passes the configured FFmpeg path to tsMuxer when available. [Audio repair](https://github.com/Haruite/tsMuxer/blob/master/docs/USAGE.md#repairing-blu-ray-audio-during-extraction) runs automatically inside each continuous part. tsMuxer can repair damaged headers or frame boundaries and recover matching original audio from another clip on the disc. For supported TrueHD, DTS, DTS-HD, AC-3 and E-AC-3 layouts it can use compatible silence verified by FFmpeg. Truncated LPCM can retain complete sample groups and fill the remainder with zeros.

The completion report gives counts of repaired, recovered, silence-padded and unfilled units for each affected output and track. Units depend on the codec. Silence helps retain timing but cannot restore dialogue. Gaps longer than ten seconds or without compatible padding can remain unfilled and affect sync. A successful exit code alone cannot establish complete recovery.

For example, if the playlist omits an audio slot from seconds 4 to 12, the next part still starts at second 12. Extraction and conversion leave that interval empty. The partial-track option controls retries for failed occurrences independently of repair.

When the last complete audio frame ends before the selected interval, the track keeps its actual length. A truncated final frame can still be repaired. An internal gap followed by more audio still needs timing correction. The demux report distinguishes an early end of more than 32 ms from missing units and excludes estimated clip durations.

### Extracting damaged audio

Tests on 2026-12-17 checked whether elementary streams decoded continuously and whether the container preserved the timing of later audio.

The first two PlayItems of *Avatar: The Way of Water*, 00062 and 00121, retained their original IN/OUT, M2TS and CLPI data. The 212.879-second test excluded other clips that might have supplied original audio. Each cell gives the end of the English elementary stream decoded with FFmpeg 9.1 `-err_detect explode -xerror` or the first fatal error.

| Extraction | TrueHD | DTS-HD MA | AC-3 |
| --- | ---: | ---: | ---: |
| Both eac3to builds, `-normal` | 212.207 s | Failed at 202.944 s | 212.672 s |
| mkvmerge followed by mkvextract | 212.101 s | Failed at 202.944 s | 212.416 s |
| Haruite/tsMuxer | 212.650 s | 212.875 s | 212.896 s |

The two eac3to builds produced identical bytes for each track. tsMuxer inserted 531 TrueHD units, 21 DTS-HD frames and 7 AC-3 frames, leaving about 230 ms after the TrueHD ending. Silence can preserve timing but cannot restore dialogue.

On generated media, normal mode in both eac3to builds detected an AC-3 CRC error and continued WAV decoding. The extracted elementary stream retained the error. With a damaged TrueHD length field, both eac3to builds and MKVToolNix produced streams that failed strict decoding. Removing 32 AC-3 frames, 96 DTS frames or 1,200 TrueHD units inside a clip shortened the eac3to and MKVToolNix elementary streams by 1.024, 1.024 and 1 second respectively. MKV timestamps preserved the gap. When only the audio ended about one second early, `-auditpl` reported no problem.

## Blu-ray error log

**Settings → General → Save a Blu-ray error log** also applies to the batch movie script through `remux.save_disc_error_log`. The first error creates a UTF-8 `disc-errors-*.log` with one JSON object per error. Remux, Demux and disc Encode use the output folder. DIY saves the error log in the parent of the destination folder so it survives cleanup of an unfinished disc. Manual preflight does not create a Blu-ray error log. Review paths and tool messages before sharing.

The [Blu-ray error log](../../src/runtime/disc_errors.py) reuses scan results. Disc-level errors cover missing or unreadable controls, fallback to BACKUP after a primary file failure, missing media, invalid navigation targets, marks, angles, SubPaths, clocks and stream declarations. These can involve unselected playlists. Extraction errors include PMT conflicts, damaged data, failed retries, audio frame damage and decoder errors. The log identifies the logical and physical inputs, angle, output, slot and PID when available. DIY failures include the writing stage and affected clips or tracks. Successful selections, ordinary decoder warnings and early audio endings alone produce no entries.

Each record specifies a 90 kHz time base. PlayItem and mark indices start at zero. Angles and STN slots start at one. Audio checks reuse analysis or conversion, with a separate FFmpeg decode for selected copy-only tracks. `lastProgress` is the most recent FFmpeg position, if available. The clip associated with a multi-clip decoder error is an estimate.

## Audio processing

### Audio cleanup

The `audio.remove_silent_tracks` and `audio.remove_duplicate_tracks` settings both default to `true`. With both disabled, tracks copied directly skip analysis unless disc error logging is enabled. Standalone single-track audio skips cleanup.

The silence check removes tracks with a decoded peak below `-60 dB`. The duplicate check keeps the first track in source order when the decoded audio, timeline, codec family and channel count match. Tracks with different known languages are kept. Each removal is reported.

### Audio conversion policy

FFmpeg decodes TrueHD and DTS. Because FLAC cannot preserve DTS:X or TrueHD Atmos object metadata, Remux converts those streams only when its separate Advanced option is enabled. A failure in decoding, analysis, encoding, timeline reconstruction or validation in any interval keeps the entire original track.

Conversion processes only intervals containing audio and restores leading and intermediate gaps with Matroska timestamps. Extraction and decoding losses are reported separately. FLAC validation checks sample rate, channels and samples per channel against the PCM input in each interval. AAC and Opus use the greatest shortening of any one interval relative to PCM. See [extraction losses and conversion checks](../wiki/Media-Formats-and-Dolby-Vision.md#extraction-losses-and-conversion-checks).

## Audio encoder selection

### AAC encoders

`audio.aac_encoder` selects `fdkaac` (default), `qaac` (Windows) or `ffmpeg` (native AAC-LC in 9.1 and later). The settings dialog checks the configured executables. Windows desktop setup extracts the matching Apple libraries from the signed iTunes installer into [`QTfiles64` next to qaac64](https://github.com/nu774/makeportable/blob/master/makeportable2.cmd). The Windows release uses an external installation. Set `QAAC_PATH` to the executable. The output of `qaac64 --check` must identify CoreAudioToolbox.

`audio.aac_bitrate_kbps` specifies the total target per track. The previous `fdkaac_bitrate_kbps` value is accepted when the new field is absent. Auto (`0`) assigns 80 kbps per channel for mono or stereo and 64 kbps per channel for larger layouts, including LFE.

### AAC encoder priming

AAC encoders insert priming samples before the program audio. Standalone M4A files retain the encoder’s delay metadata so players can locate the audio using the edit list. When the muxer interprets priming differently, the waveform can shift in Matroska. Each continuous interval of a track with gaps is encoded separately, so the shift can recur at every start. A track-wide delay cannot recover samples that have already been trimmed.

The table shows what happened when MKVToolNix 104.0 muxed the default 48 kHz outputs and how BluraySubtitle handles [encoding for MKV](../../src/runtime/audio_conversion.py).

| Encoder | Default output muxed directly | Handling for MKV |
| --- | --- | --- |
| fdkaac | Waveform starts aligned | Keep the default priming behavior |
| qaac | Lost the first 960 samples of each interval, about 20 ms | Encode with `--no-delay` |
| Native FFmpeg AAC | Added 1,024 priming samples per interval, about 21.33 ms | Drop packets with negative PTS and keep the remaining payloads intact |

The retest muxed four intervals separated by gaps, decoded the MKV and compared each waveform with its source PCM. The largest start time error across all three encoders was 0.015 ms. Authored gaps retained their original timing.

### AAC-LC speed and quality

At the default rates, qaac and fdkaac had similar speeds and both outpaced native FFmpeg AAC. Cross-platform availability makes fdkaac a practical default. Windows users can also choose qaac. Native AAC works with an existing FFmpeg installation.

On 2026-12-17, the i5-13600KF test used qaac 3.07 (CoreAudioToolbox 7.10.9.0), fdkaac 1.0.9 and native FFmpeg 9.1 AAC. The encoders received the same 90 seconds of 48 kHz, 24-bit PCM for each layout, taken from six passages on the first English TrueHD tracks of the four films. Values show **speed relative to real time / mean ViSQOL score**. Higher values are better for both.

| Layout | Total kbps | qaac | fdkaac | FFmpeg 9.1 |
| --- | ---: | ---: | ---: | ---: |
| 2.0 | 64 | 161.1× / 3.643 | 160.6× / 3.877 | 90.1× / 4.135 |
| 2.0 | 96 | 147.6× / 4.420 | 146.4× / 4.160 | 83.8× / 4.331 |
| 2.0 | 128 | 129.7× / 4.566 | 141.9× / 4.438 | 75.3× / 4.525 |
| 2.0 | 160 | 131.1× / 4.640 | 130.2× / 4.509 | 68.5× / 4.641 |
| 2.0 | 192 | 128.2× / 4.684 | 122.5× / 4.586 | 66.5× / 4.683 |
| 2.0 | 256 | 119.0× / 4.718 | 112.6× / 4.597 | 65.1× / 4.715 |
| 2.0 | 320 | 110.6× / 4.721 | 103.9× / 4.601 | 62.8× / 4.722 |
| 5.1 | 192 | 61.4× / 4.134 | 59.8× / 4.005 | 30.9× / 4.232 |
| 5.1 | 256 | 58.1× / 4.473 | 56.8× / 4.354 | 28.9× / 4.385 |
| 5.1 | 320 | 56.5× / 4.571 | 52.9× / 4.501 | 27.5× / 4.517 |
| 5.1 | 384 | 54.5× / 4.630 | 51.8× / 4.560 | 26.4× / 4.580 |
| 5.1 | 448 | 54.4× / 4.679 | 51.6× / 4.574 | 24.5× / 4.623 |
| 5.1 | 512 | 52.5× / 4.700 | 49.8× / 4.624 | 24.2× / 4.687 |
| 7.1 | 320 | 43.3× / 4.483 | 42.5× / 4.254 | 21.5× / 4.413 |
| 7.1 | 384 | 41.9× / 4.557 | 41.7× / 4.411 | 20.8× / 4.451 |
| 7.1 | 512 | 40.7× / 4.640 | 37.2× / 4.586 | 18.1× / 4.604 |
| 7.1 | 640 | 38.3× / 4.694 | 37.5× / 4.603 | 17.6× / 4.666 |

FFmpeg scored highest at 64 kbps stereo and 192 kbps for 5.1. qaac scored highest at the other multichannel settings. fdkaac produced less waveform error at several rates. No blind listening test was performed. Small score differences do not establish audible preference.

#### Test method

- The six extraction starts in seconds were *Avatar* 360, *The Way of Water* 4850, *Zootopia* 2500, *Zootopia 2* 5370, *The Way of Water* 9120 and *Zootopia* 6240. Each passage used 15 seconds after the first 0.5 seconds. The 7.1 bed supplied the 5.1 and stereo mixes. Peak amplitude was normalized to 0.91 per layout.
- qaac used `-c K -q 2`, fdkaac used `-p 2 -m 0 -a 1 -b B` and FFmpeg used `-c:a aac -profile:a aac_low -b:a Kk`. K is kbps and B is K × 1000. FFmpeg 9.1 decoded all 51 standalone M4A outputs to 4,320,000 samples per channel with correct channel mappings and no sample offset at three checkpoints.
- After warm-up, each encoder used the same four performance-core logical processors. Five randomized runs measured median time including launch, WAV input and M4A output. AAC payload rates were within 0.51 kbps of target. Disc I/O ran concurrently. Nine additional timings at the three default rates were within 5% of their medians.
- [visqol-python 3.8.0](https://github.com/talker93/visqol-python) ran in [ViSQOL audio mode](https://github.com/google/visqol). Each segment excluded 0.1 seconds at either end and averaged all channels except LFE. Six segments received equal weight. This does not measure spatial reproduction. The [raw data](../testing/2026-12-17-aac.csv) includes waveform SNR, stereo difference or surround SNR, all timings and individual scores.

### FLAC and intermediate PCM

Disc input reuses the LPCM Wave64 files from tsMuxer. Other disc audio needed for cleanup or conversion is decoded to 24-bit PCM per continuous interval. Remux-source Encode uses FFmpeg to batch-decode 32-bit PCM and retries individual tracks after a batch failure. Wave64 avoids the RIFF WAV 4 GiB limit.

Analysis and encoding reuse the decoded files. FLAC output follows the greatest detected 16-, 24-, or 32-bit effective depth across the complete logical track rather than the intermediate container width. The standalone multithreaded encoder handles matching-width continuous input; FFmpeg removes zero padding and provides 16/24-bit fallback. True 32-bit output requires the standalone encoder because FFmpeg's FLAC encoder is limited to 24 bits, so a sparse true-32-bit track remains unchanged rather than being down-packed.

### Muxing audio with gaps

AAC and Opus tracks with gaps are encoded one interval at a time. One append command rebuilds the Matroska timeline. AAC intervals are first wrapped in MKA to apply the MP4 edit list. Opus intervals append directly from Ogg, with pre-skip included in the spacing calculation. Cumulative offsets are rounded to milliseconds.

FLAC uses one encoder stream. The input sample counts determine a block size that aligns with every gap. If no common block size works, the original track is kept. A single ffprobe pass over the rebuilt track supplies frame times and sample counts for each interval. A standalone audio file cannot carry playlist gaps with timestamps, so a sparse standalone job fails explicitly.

## Tool responsibility summary

| Component | Responsibility |
| --- | --- |
| MPLS, CLPI and M2TS parsers | Track identity, clip windows, clocks and transport types |
| Haruite/tsMuxer | Transport type checks, STN and PID selection, ranges, audio repair, native TextST and extraction reports |
| FFmpeg and ffprobe | Audio probing, decoding, analysis, conversion and duration checks |
| FLAC, fdkaac, qaac and FFmpeg | Encoding the selected audio targets |
| BestSource and LWLibavSource | Elementary and container input for the default VPy |
| dovi_tool and hdr10plus_tool | Dynamic metadata extraction, processing, injection and verification |
| MKVToolNix | Final mux, chapters, attachments, track verification and existing MKV operations |
| mpv, uosc, thumbfast | Disc navigation and playback, player controls and timeline previews |
