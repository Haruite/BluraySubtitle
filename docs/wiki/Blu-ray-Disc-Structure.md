# Blu-ray Disc Structure

English | [简体中文](Blu-ray-Disc-Structure.zh-Hans.md)

This page follows a Blu-ray title from the directory tree down to transport packets. It focuses on the structures that BluraySubtitle reads and the timing rules that determine what a playlist actually plays.

## The disc root

BluraySubtitle requires readable disc files; it does not decrypt AACS/BD+ content or emulate the complete navigation application.

```text
BDROM/
├── BDMV/
│   ├── index.bdmv
│   ├── MovieObject.bdmv
│   ├── PLAYLIST/xxxxx.mpls
│   ├── CLIPINF/xxxxx.clpi
│   ├── STREAM/xxxxx.m2ts
│   ├── BACKUP/
│   ├── AUXDATA/             (optional)
│   ├── META/                (optional)
│   ├── BDJO/                (BD-J, optional)
│   └── JAR/                 (BD-J, optional)
└── CERTIFICATE/
```

| Entry | Purpose |
| --- | --- |
| `index.bdmv` | Title, first-playback, and menu entry points referring to HDMV objects or BD-J applications |
| `MovieObject.bdmv` | HDMV navigation commands that start playlists, jump between objects, and update player registers |
| `PLAYLIST` | Ordered clip windows, stream selection, subpaths, angles, and marks |
| `CLIPINF` | Timing, program/stream metadata, and seek indexes for the same-numbered M2TS |
| `STREAM` | Multiplexed audiovisual packets; filenames do not identify the content's role |
| `BACKUP` | Copies of navigation and clip metadata, without duplicating the large STREAM directory |
| `AUXDATA`, `META` | Auxiliary sounds/fonts and XML metadata/images |
| `BDJO`, `JAR` | BD-J applications |
| `CERTIFICATE` | Disc/application authenticity data outside this media-extraction path |

A title entry starts an HDMV or BD-J object, which selects a playlist; each playlist then references clip information and media. Menu graphics usually reside inside M2TS streams.

## Special authored content

A disc is a playback application, not just a collection of movie files. Small or unusual streams can be required for menus and navigation and should not be discarded merely because they have almost no duration.

### HDMV/BD-J menus and IGS

Blu-ray has two principal navigation models:

- **HDMV** menus use commands in `MovieObject.bdmv` and graphical/menu streams;
- **BD-J** titles use Java applications from `BDJO`/`JAR`, together with the disc's media and graphics resources.

An HDMV menu is commonly composed from separate planes:

1. a video or still-picture background;
2. an **IGS** (Interactive Graphics Stream, stream type `0x91`) containing menu pages, button groups, object bitmaps, palettes, and normal/selected/activated states; and
3. navigation commands that decide what a button does.

IGS is therefore not an ordinary subtitle and not necessarily a complete menu image by itself. A representative extracted button-state PNG is useful for inspection or preservation, but it does not reproduce the HDMV virtual machine, BD-J application, user-operation masks, sound effects, or all state transitions.

BluraySubtitle classifies an M2TS containing IGS without video as `igs_menu`. For supported SP output it reconstructs page/state images from palette, object, and composition segments. This preserves inspectable graphics, not interactive disc navigation.

### Still pictures and one-frame video

A menu background or gallery item may be a genuine video stream containing only one decoded frame. The playlist can keep that frame visible rather than storing seconds or minutes of duplicate frames. The corresponding M2TS can consequently be very small and report a near-zero media duration without being corrupt.

MPLS `PlayItem` also has authored still-playback fields:

| `StillMode` | Meaning |
| ---: | --- |
| `0` | Normal playback; no playlist still |
| `1` | Hold the final presentation for `StillTime` seconds |
| `2` | Hold indefinitely until navigation continues |

The physical one-frame stream and the playlist still instruction are related but distinct. Counting frames in the M2TS does not reveal how long a disc player will keep it on screen; `StillMode`, `StillTime`, and navigation behavior must also be considered.

For the application’s still-image classification and output rules, see [SP selection and outputs](#sp-selection-and-outputs).

### Other non-feature layouts

Original discs may also contain:

| Layout | Typical purpose | Preservation concern |
| --- | --- | --- |
| Audio-only M2TS | Menu music, commentary, sound program | Do not require a video track |
| Subtitle-only or audio-plus-subtitle M2TS | Auxiliary presentation streams | Choose `.mks`, `.mka`, or a suitable container from selected tracks |
| M2TS not referenced by any MPLS | Orphaned resource or directly accessed menu asset | Playlist-only discovery would miss it |
| Multi-angle PlayItem | Alternate camera/credit/language angle | One MPLS interval can reference alternative clips |
| Secondary video/audio and SubPaths | Picture-in-picture, commentary, MVC dependent view | They are not always part of the primary linear stream |
| Seamless branching | Multiple cuts sharing common clips | File size and filename order do not identify one final title |

This is why BluraySubtitle lists useful unreferenced M2TS files and classifies track composition instead of assuming every SP is an ordinary short video.

## Playing an original disc and checking an MPLS

Playing a BDMV folder is useful for confirming the main feature, but different entry methods do not provide the same semantics.

### PotPlayer folder playback

On Windows, a BDMV/original-disc folder can be dragged into PotPlayer. In this mode it commonly behaves like automatic title selection, often choosing the longest-duration MPLS. That is convenient for a quick check but can select the wrong playlist on episodic discs, seamless-branching editions, playlists with duplicated clips, or discs authored to confuse longest-title heuristics.

This folder-drag path should not be treated as proof of the authored main MPLS. It also does not provide the full original-disc navigation experience in this workflow. Verify the clip order, chapters, languages, and visible content, then select the intended MPLS explicitly in BluraySubtitle.

### mpv playlist playback

mpv's Blu-ray input is a URL-style command, not ordinary opening of the `.mpls` file:

```powershell
mpv "bd://mpls/00001" --bluray-device="<disc-root>"
```

`00001` selects `BDMV/PLAYLIST/00001.mpls`, and `--bluray-device` points to the disc root containing `BDMV`. A general `bd://` command may choose a default title such as `longest` or `first`; use `bd://mpls/<number>` when verifying one specific playlist. The mpv build needs libbluray support, and protected content must already be readable.

BluraySubtitle integrates this command behind the playlist/SP **Play** button. When mpv is configured on Windows, the GUI passes the exact selected MPLS ID and disc root and can add a matching external subtitle for preview. If no usable mpv is configured, Windows falls back to the operating-system file association, whose playlist-selection behavior depends on the associated player.

Direct MPLS playback intentionally bypasses authored top-menu navigation. It is for verifying a selected playlist, not for emulating the complete disc application.

## MPLS, M2TS, and CLPI: how they work together

The three names answer different questions:

| Structure | Main responsibility |
| --- | --- |
| MPLS | Which clips, in which order, and which time interval of each clip? |
| CLPI | What timing/program/index information describes one M2TS clip? |
| M2TS | Where are the actual multiplexed video, audio, and graphics packets? |

An MPLS `PlayItem` contains a five-character `ClipInformationFileName`. For `00042`, the logical relationship is:

```text
PLAYLIST/xxxxx.mpls
  PlayItem.ClipInformationFileName = "00042"
                       │
                       ├── CLIPINF/00042.clpi
                       └── STREAM/00042.m2ts
```

The MPLS does not normally embed the video or audio. The M2TS does not by itself say which portion the title should play. The CLPI provides the timing and stream description needed to navigate the M2TS correctly.

The [Blu-ray DIY guide](Blu-ray-DIY.md) explains how to compare these tables with actual transport streams and trace shared clips.

## MPLS binary layout

An MPLS begins with a header containing:

- a four-byte type indicator, normally `MPLS`;
- a four-byte version indicator;
- `PlayListStartAddress`;
- `PlayListMarkStartAddress`;
- `ExtensionDataStartAddress`; and
- reserved bytes.

The major sections are:

1. `AppInfoPlayList`;
2. `PlayList`, containing `PlayItem` and `SubPath` entries;
3. `PlayListMark`; and
4. optional extension data.

The addresses are byte offsets from the start of the file. Parsers should use the offsets and declared lengths rather than assuming that variable-sized sections immediately follow one another.

### PlayList

The playlist section contains:

- `NumberOfPlayItems`;
- `NumberOfSubPaths`;
- an ordered list of `PlayItem` records; and
- an ordered list of `SubPath` records.

The main linear timeline comes from the `PlayItem` list. Subpaths can carry secondary or synchronized material such as picture-in-picture content.

### PlayItem

A play item includes:

| Field | Meaning |
| --- | --- |
| `ClipInformationFileName` | Five-digit clip identifier |
| `ClipCodecIdentifier` | Normally `M2TS` |
| `IsMultiAngle` | Whether alternative clip references follow |
| `ConnectionCondition` | How this item joins its neighbor |
| `RefToSTCID` | Referenced system-time-clock sequence |
| `INTime` | First authored presentation time |
| `OUTTime` | End of the authored presentation interval |
| `UOMaskTable` | User-operation restrictions |
| `StillMode` / `StillTime` | Still-frame behavior |
| `STNTable` | Streams visible for this play item |

Multi-angle items contain additional clip identifiers and STC references. Different angles may reuse audio or carry different audio, depending on the flags.

### `INTime` and `OUTTime`

MPLS play-item times use a **45 kHz clock**:

```text
duration_seconds = (OUTTime - INTime) / 45,000
```

These values are timestamps within the referenced STC sequence, not byte offsets and not necessarily seconds from the physical beginning of the M2TS file.

The transport stream commonly expresses PTS, DTS, and the PCR base on a **90 kHz clock**. The basic conversion is:

```text
mpls_timestamp_90k = mpls_timestamp_45k × 2
```

To express a playlist boundary relative to the first usable presentation timestamp in an M2TS, BluraySubtitle uses the relationship:

```text
start_seconds = (INTime × 2 - first_m2ts_pts) / 90,000
end_seconds   = start_seconds + (OUTTime - INTime) / 45,000
```

This explains why treating `INTime / 45,000` as a simple file-relative seek can be wrong. M2TS clips often start on a non-zero transport timeline, and a playlist can select only an interior interval.

`OUTTime` describes the end boundary of the authored interval. Whether an individual access unit exactly on that boundary is included can depend on stream type and demuxer semantics. Code that cuts video, audio, PG, and IG streams must respect the tool’s boundary behavior rather than assuming one universal inclusive rule.

### STN table

`STN` means **Stream Number**. A play item’s `STNTable` describes streams that the playlist exposes, grouped into categories such as:

- primary video;
- primary audio;
- primary Presentation Graphics;
- primary Interactive Graphics;
- secondary audio;
- secondary video;
- secondary Presentation Graphics; and
- Dolby Vision or extension-defined entries.

Each entry combines:

- a `StreamEntry`, which identifies a transport PID directly or through a subpath/subclip relationship; and
- `StreamAttributes`, which describe coding type, video format/frame rate, audio format/sample rate, language, and related fields.

This distinction matters in BluraySubtitle. PAT/PMT parsing can reveal streams physically present in an M2TS, while the MPLS STN table defines the streams authored as visible for that playback path. A physically present stream hidden by the playlist must not automatically be treated as selected title content.

Every PlayItem owns its own STN table. The entry counts, PIDs, and attributes are therefore allowed to differ between PlayItems in one playlist. A player-facing stream selection is a stream number within a category, not a promise that the same PID exists in every M2TS. BluraySubtitle consequently treats the same ordinal position in the same STN category as one logical track. Its PID may change, and the position may be absent from one PlayItem and return later. Such an absence is a valid gap on the playlist timeline; it is not evidence that another PID should be substituted.

Language is descriptive metadata rather than the identity of the logical track. The application displays the first explicit language other than `und` and does not split or reject a track merely because a later PlayItem declares another language. **Edit Tracks** reports that transition in the row state (for example, `zho → eng`) and exposes the per-PlayItem PID/language timeline in its tooltip. Coding and presentation parameters are different: if the MPLS itself changes a parameter that prevents the occurrences from sharing one Matroska track, **Edit Tracks** disables the whole logical-track row.

### Blu-ray playback model and Matroska track limits

Blu-ray playback can switch the elementary stream selected for a stream number at a PlayItem boundary because each PlayItem supplies a new STN table. Matroska has a different model: one `TrackEntry` describes one codec and one stable set of track-level parameters. Matroska timestamps can represent a track that starts late or has no packets for an interval, so a Blu-ray gap does not require a silent audio replacement or an empty video/subtitle stream. However, occurrences whose codec or required track parameters change cannot safely be appended to that same Matroska track.

Execution checks, the partial-missing option, sparse audio, and payload-level compatibility limits are covered by the [track-aligned fallback](../development/media-pipeline-and-tool-selection.md#3-track-aligned-remux-fallback).

### Playlist marks and chapters

The `PlayListMark` section contains entries with:

- `MarkType`;
- `RefToPlayItemID`;
- `MarkTimeStamp`;
- `EntryESPID`; and
- `Duration`.

An entry mark commonly becomes a chapter. Its timestamp belongs to the referenced play item’s timebase. To place it on the continuous playlist timeline:

```text
chapter_seconds =
    sum(duration of all earlier play items)
    + (MarkTimeStamp - referenced_item.INTime) / 45,000
```

Marks are metadata, not cuts. A chapter indicates a navigation point. Splitting at a chapter without re-encoding is only exact when the involved streams and container can begin cleanly at that point, normally around a random-access video frame.

## CLPI binary layout

A CLPI header contains addresses for:

- `SequenceInfo`;
- `ProgramInfo`;
- `CPI`;
- clip marks; and
- optional extension data.

### Sequence information

Sequence information divides the clip into arrival-time-clock and system-time-clock sequences. An STC sequence records:

- PCR PID;
- starting source-packet number;
- presentation start time; and
- presentation end time.

An MPLS play item’s `RefToSTCID` identifies the relevant STC sequence. This is the clock context in which `INTime` and `OUTTime` are interpreted.

### Program information

Program information describes programs and their streams, including:

- program-map PID;
- stream count;
- each stream PID; and
- coding information such as codec type, format, sample rate, and language.

The project uses this information when repairing or reconstructing playlist stream tables.

### CPI

The **Characteristic Point Information** index maps presentation times to source-packet numbers at usable access points. A player or demuxer can use it to seek near the requested playlist time without scanning the entire M2TS.

For [Adjust time](Interface-Guide.md#adjust-time), BluraySubtitle uses the primary video's CPI entry-point map to locate source packets. It reads the PES presentation timestamp at each indexed position and checks the first AVC or HEVC slice header to distinguish IDRs from other access points.

## M2TS binary layout

Blu-ray M2TS is based on MPEG-2 Transport Stream, with a four-byte prefix added to every 188-byte TS packet:

```text
M2TS source packet: 192 bytes
├── TP_extra_header: 4 bytes
└── MPEG-2 TS packet: 188 bytes
    ├── fixed header
    ├── optional adaptation field
    └── optional payload
```

Thirty-two 192-byte source packets form a 6,144-byte aligned unit:

```text
32 × 192 = 6,144 bytes = 3 × 2,048-byte logical sectors
```

The standard TS sync byte is `0x47`, found at byte offset 4 of each normal M2TS source packet. This gives a practical alignment check:

```text
offset 4, 196, 388, 580, ... should contain 0x47
```

BluraySubtitle can also detect plain 188-byte TS input and unusual 192-byte layouts by sampling for repeated sync positions.

### Transport packet header

The 188-byte TS packet header includes:

- sync byte `0x47`;
- transport-error indicator;
- payload-unit-start indicator (`PUSI`);
- transport priority;
- 13-bit packet identifier (`PID`);
- scrambling control;
- adaptation-field control; and
- four-bit continuity counter.

The PID identifies which logical stream or table the packet belongs to. The continuity counter helps detect missing, duplicated, or reordered packets for a PID. An adaptation field can carry PCR and other timing/control information.

### PAT and PMT

The **Program Association Table** is carried on PID `0x0000`. It maps a program number to the PID of its **Program Map Table**.

The PMT then lists:

- the PCR PID;
- elementary-stream PIDs;
- stream type codes; and
- descriptors such as language or registration information.

PAT and PMT sections can span multiple TS packets. A parser must honor PUSI, pointer fields, declared section lengths, and multi-packet assembly. Scanning only the first payload fragment is unreliable, especially for UHD titles with large PMTs.

### PES, PTS, DTS, and PCR

Video, audio, and graphics elementary data is commonly wrapped in **Packetized Elementary Stream** packets before being divided across TS packets.

- **PTS** says when a presentation unit should be presented.
- **DTS** says when it should be decoded when decoding order differs from presentation order.
- **PCR** provides the program clock reference used to synchronize the decoder’s timebase.

PTS/DTS and the PCR base use 90 kHz units. PCR also has a finer 27 MHz extension, which is unnecessary for the project’s clip-duration calculation.

Timestamp values wrap because their fields have finite width. Duration code must use modular arithmetic when a clip crosses the wrap point.

## Common Blu-ray stream type codes

The following values are especially relevant to the project:

| Code | Stream |
| ---: | --- |
| `0x02` | MPEG-2 video |
| `0x1B` | AVC/H.264 video |
| `0x20` | MVC dependent video |
| `0x24` | HEVC/H.265 video |
| `0xEA` | VC-1 video |
| `0x80` | Blu-ray LPCM |
| `0x81` | AC-3 |
| `0x82` | DTS core |
| `0x83` | TrueHD |
| `0x84` | E-AC-3 |
| `0x85` | DTS-HD High Resolution |
| `0x86` | DTS-HD Master Audio |
| `0x90` | Presentation Graphics (PGS) |
| `0x91` | Interactive Graphics (IGS) |
| `0x92` | Text Subtitle (TextST) |

Descriptors and Blu-ray extensions can refine the meaning. A stream type code alone is not sufficient to describe every Dolby Vision or private-stream variant.

## Why playlist-aware processing is required

| Disc layout | Consequence |
| --- | --- |
| Interior clip window | Copying an entire M2TS includes unselected content |
| Reused clip or seamless branch | One file can contribute different intervals to several titles |
| Changing track layout | Follow logical STN tracks across PID changes and gaps |
| Obfuscated playlist order | Duration and filenames cannot establish the intended cut |

The [interface examples](Interface-Guide.md) show how to inspect these cases using chapters, M2TS timing, and track selection.

## How the automatic main-playlist estimate works

The initial selection uses disc navigation when it identifies a plausible main title. For HDMV menus, the reader follows the top menu through `index.bdmv` and `MovieObject.bdmv`, reads the interactive graphics buttons and follows simple playlist and title jumps. Several buttons can start the same playlist at different chapters. Other discs use one playlist per episode and jump to the next title after playback. On BD-J discs, the reader can recognize an explicit default feature in some menu data files without running Java.

For conditional HDMV menus, the reader uses register assignments, title targets and the interactive graphics display mode to locate the top menu. When several branches contain always-on buttons, the reader looks for a unique branch with both page links and jumps to playable titles. A script gallery or a return button can occupy a separate branch.

Chapter buttons sometimes calculate their target mark from the current button number. An episode name can appear above a group of chapters or on the button that opens its chapter page. For an episode index with multiple columns, the reader checks button order, episode numbering and the chapter boundaries of consecutive PlayItems. Ambiguous indexes cannot supply names. Index labels alone never select the main playlist or a creditless version.

Menu text can span multiple buttons. The reader assembles the normal graphics at their authored coordinates and runs PP-OCRv6 detection and recognition with OpenCV on the CPU. Built-in glyph matching is also available. When buttons contain only highlights, FFmpeg can read a short background still. If the detector finds an episode number but misses a short title below it, the reader can retry that region separately to recognize punctuation such as `？`. When the number and title occupy separate boxes, the title's confidence determines whether it can supply a filename. Chapter jumps can identify the corresponding image even when the text is unreadable. The disk cache stores text, positions and confidence scores. The original menu crops stay in memory for filename tooltips.

Identifying an NC episode requires agreement between the credit switch, playback branches, episode heading and chapter marks. The playlists must have equal durations and chapter marks, with a single PlayItem replaced for a full episode. The SP uses that item's start and end on the playlist clock, preserving the selected tracks and chapter marks within the interval. The entire playlist remains available for review if the reader identifies only an alternate branch.

The top menu itself is excluded when identified. A menu choice must cover at least 75% of the longest distinct video duration on the disc to take priority over the estimate below. If several choices qualify, their scores decide. Missing or ambiguous navigation falls back to the same estimate.

```text
r = number of distinct (clip, INTime, OUTTime) windows / number of PlayItems
score = distinct video duration
        × (1 + playlist-mark count × r / 5)
        × MPLS file size × r
        × total size of distinct referenced M2TS files
```

Overlapping intervals in one clip count once toward duration. Repeating a short menu hundreds of times also duplicates its marks and stream tables, so the estimate discounts both terms. For otherwise identical timelines, a larger MPLS can indicate a more complete STN. The M2TS size factor is omitted for playlist-only sources. Ties favor the first filename.

**Auto-detect** evaluates each disc independently. A bonus label such as `Special Disc` or `特典DISC` in the volume title or folder leaves the main selection empty, even for a long event recording. Episode headings, NC switches and separate episodes in a playback sequence provide series evidence. For a play-all playlist, the reader also checks for several similar episode-length PlayItems covering most of the runtime or regularly spaced 90-second chapter intervals. A single short program can resemble an episode. A feature and a continuous stream containing several episodes can have the same running time, so check uncertain discs in the **Disc type** column.

A checked disc with all main playlists deselected is a bonus disc. Its playlists are available in the SP table. Unchecking the disc itself excludes it from the task. For movies, one selected playlist gives one output. Its end selector is exclusive, so choosing chapters 2 and 5 keeps chapters 2 through 4. The remaining chapters do not generate new episodes.

In **Series mode**, the reader follows the longest playback sequence containing the primary playlist. If the menu offers independent buttons only, it reads them from top to bottom, then left to right within each row. Without a usable sequence it looks for other episodes only if the primary duration is within 20% of the manual estimate or the 24-minute fallback in automatic mode. Additional playlists must be within 10% of the primary duration and share less than half the shorter distinct video timeline with each selected playlist. Check the resulting order before matching subtitles.

In **Movie mode**, an alternate cut needs at least half the primary score. The shorter duration must be at least 75% of the longer one, and at least 75% of the shorter distinct video timeline must overlap the primary. Each additional cut must differ from every selected runtime by at least 60 seconds and at least 1% of the longer duration. See [movie cuts and localized picture variants](Interface-Guide.md#example-two-movie-versions-on-one-disc).

## Episodic layouts and MPLS-based slicing

The following names are community terminology, not Blu-ray specification terms.

### Continuous-clip or “joined” discs (连体盘)

A joined episodic disc stores several episodes consecutively in one large M2TS. The main playlist selects windows inside that clip, and episode boundaries may be represented by playlist marks or derived file/time boundaries. Treating the M2TS as one episode would therefore merge the whole disc.

### Fragmented-episode or “roujiang” discs (肉酱盘)

A roujiang disc assembles one episode from several M2TS files. Complex examples do not have a one-to-one relationship between clips and chapters: one M2TS may have no playlist mark, while another may contain several marks. Neither “one M2TS equals one episode” nor “one mark equals one M2TS” is a safe rule.

BluraySubtitle handles both layouts through its MPLS-based slicing model. It uses the ordered play-item windows and the derived chapter/file boundary timeline, then builds episode ranges from that playlist timeline. It does not require the physical M2TS layout to match episode boundaries.

### One master playlist or one playlist per episode

Anime discs commonly have one main MPLS that concatenates every episode. Some discs instead expose one MPLS per episode and require the viewer to choose episodes individually in the authored disc interface. The latter layout is especially common on US television releases. BluraySubtitle allows multiple main MPLS selections; select the episode playlists and keep them in the desired processing order.

### Automatic episode boundaries

With **Approx. episode length** set to **Auto-detect**, a complete set of consecutive menu chapter ranges takes priority. For a menu with the episode number above its title and several rows of chapter buttons below, the reader groups buttons by column and checks their chapter targets. One numbered heading can cover an entire extended premiere. The last episode extends to the end of the playlist before trimming.

An episode button can jump to a chapter, start a PlayItem or open a separate page of chapter controls. The reader follows unambiguous button targets and checks them against the playlist. A panel can omit intermediate chapter marks. When the disc also provides separate episode playlists, their titles can carry over to a play-all playlist if the source clips and in/out times match uniquely for every episode.

Without a complete menu, the reader checks for similar PlayItems joined at chapter marks. In a continuous stream it looks for repeating groups of chapters with similar durations and a recurring opening or ending of about 90 seconds. If the boundaries remain uncertain, it estimates the length from the median episode duration on other selected volumes of the same series, falling back to 24 minutes.

Enter a duration in minutes to use timing instead of automatic boundaries. When timing determines the cut, an assigned subtitle supplies the target end time for its row. The program still cuts at chapter marks. You can adjust the chapter range or fine-tune the output time separately.

### Automatic episode trimming

**Automatically trim extra content** runs after episode grouping in Blu-ray Remux and Encode. For each episode, it moves the start to the last PlayItem boundary within the first 30 seconds and the end to the earliest boundary within the last 30 seconds. The 30-second limit applies to the total removed at each end. If the resulting interval would be empty or reversed, the original range is retained.

Only the part used by this episode counts. For example, when an episode ends 1.001 seconds into the next M2TS, trimming can drop those 1.001 seconds even if that file also contains the next episode. The chapter selectors and the next episode's start stay unchanged.

The rule uses playlist structure. It can remove a short scene and cannot detect black frames embedded within a long PlayItem. Check the first and last frames in [Adjust time](Interface-Guide.md#adjust-time) before accepting the cuts.

## Main content and SP in this project

**Main MPLS** means a selected playlist for the movie or episodes; a disc may have several. **SP** is the project's category for additional content: other MPLS files, unchecked main-playlist intervals, and useful M2TS files not covered by any playlist. Neither term is a Blu-ray format. SP may contain video, audio, subtitles, menus, or still images.

### SP selection and outputs

The task waits for SP scanning, then captures the visible selection, order, source, name, tracks, and languages. MPLS-backed rows always use playlist logic; raw M2TS logic applies only when no MPLS belongs to the row. Rows are ordered by volume, then MPLS name, then uncovered M2TS name.

| Source condition | Default selection |
| --- | --- |
| MPLS/M2TS shorter than 30 seconds | Visible but unchecked; repeated MPLS clip names count once toward duration |
| MPLS with at least three distinct files | Checked |
| Each involved M2TS has 1–12 decoded frames, all identical within that file | Checked as still content |
| IGS menu, including zero-duration menus | Available but unchecked; fully black extracted states are omitted |
| Unreadable or unsupported layout | Disabled |

Still content and MPLS files with at least three distinct clips are exempt from the short-content rule. Exact main/episode matches use the attachment rules below. Content fully covered by the main selection remains visible but is unchecked by default unless it contributes new tracks through those rules.

| Selected content | Output |
| --- | --- |
| Video, including implicit video-only content | `.mkv` |
| One audio track from audio-only content | Elementary extension of its selected output format |
| Multiple audio tracks, or uncovered audio-with-subtitle M2TS | `.mka` |
| One subtitle from subtitle-only content | Elementary subtitle extension |
| Multiple subtitle tracks | `.mks` |
| IGS menu | Extracted state images |
| One still clip | `.png` |
| Several still clips in one MPLS | Directory containing `{n}-{m2ts_name}.png` |
| No selected audio/subtitle and no implicit video | Empty name; intentional skip |

Other supported container layouts use `.mkv`. Uncovered M2TS discovery distinguishes video, audio-only, subtitle-only, audio-with-subtitle, IGS, private/other, mixed non-video, and unknown layouts before choosing or disabling output.

Standalone SPs are numbered per disc. For one series the default prefix is `BD_Vol_001_` on the first disc. A single movie omits the volume prefix. Mixed input uses the volume title or movie filename. A standalone M2TS keeps its clip number in place of the SP number. Rows supplying tracks to an episode follow that episode's filename. See [output filenames](Interface-Guide.md#output-filenames).

MPLS container outputs replace existing chapters with playlist-generated chapters, removing the tail marker and omitting a lone zero-time chapter. Edited languages are applied and verified for `.mkv`, `.mka`, and `.mks`, including appended tracks. Raw streams and images cannot store those language settings, so such a configuration is rejected.

Every selected row with a non-empty output must complete. A source or captured selection that becomes unavailable after scanning is an error. Remux failure and append verification are described in the [developer guide](BluraySubtitle-Developer-Guide.md#sp-pipeline).

### SP tracks and MPLS-hidden tracks

An M2TS or CLPI can advertise more physical tracks than the MPLS Stream Number Table makes available for playback. PotPlayer, mpv, eac3to, and mkvmerge may therefore list two audio streams while BluraySubtitle displays only the one that the MPLS exposes. PowerDVD is a useful reference for the authored playback behavior: a track hidden by the MPLS is not offered during normal title playback.

Series mode compares complete, ordered M2TS names and effective source windows through `m2ts_detail`, reusing tracks under these rules:

1. **Whole-main MPLS reuse.** If a non-main MPLS has the same complete detail as exactly one selected main MPLS, both playlists describe the same output timeline. Its audio and subtitle logical tracks are added when their physical `(M2TS path, PID)` relations do not overlap tracks already supplied by the main or an earlier playlist. The combined choices show the source MPLS and STN slot, are sorted by representative PID, and run through the common default-selection algorithm once. The alternate SP row is unchecked by default so the identical content is not remuxed twice; the GUI selection remains authoritative.
2. **Single-episode SP attachment.** When the first rule does not apply and the SP detail matches exactly one episode, link it to that episode. Main and SP use independent default selections. Before muxing, deduplicate physical relations and extract the selected additional audio and subtitles for processing with the main tracks. Equal PIDs or slot numbers in different playlists do not establish identity on their own.

An SP spanning several episodes but not matching a complete selected main MPLS remains an independent output.

Matching requires identical clip names, order, and time ranges, not just duration or M2TS names. Movie-mode SP outputs are always independent.

Some commentary editions of *The Seven Deadly Sins: Four Knights of the Apocalypse* are on bonus discs separate from their main episodes, so they remain independent SP outputs.

On *Witch Craft Works Blu-ray BOX* DISC3, aggregate playlists use some M2TS clips from `2.002` seconds, while standalone playlists start at zero. The additional opening keeps standalone rows selected as SP. Coverage uses exact time ranges rather than filename sets or containment between SP rows.

## Validation checklist for a playlist

Use the [interface workflow](Interface-Guide.md#suggested-workflow) to check the intended MPLS, chapter windows, tracks, and remaining SP content.
