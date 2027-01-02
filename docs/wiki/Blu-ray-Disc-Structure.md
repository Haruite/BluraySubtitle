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

## Files to keep in a reduced disc copy

In Blu-ray Remux or Encode, **Archive disc structure** saves all checked volumes in the current task to one ZIP. It keeps each volume’s `BDMV` and any `CERTIFICATE` folder at their original relative paths. Within a collection, each ISO expands into a folder with its full filename, including `.iso`.

The ZIP keeps the M2TS clips that carry interactive graphics, including separate menu SubPaths, and any additional clips used to read menu backgrounds or match BD-J notices. It omits SSIF video. A clip that also contains video is kept in full and can be large. Extract the ZIP and load the folder to inspect the navigation.

To add chapters to an existing BDRip, you can skip most of the disc download. The `.m2ts` files needed to identify menus and chapter names are usually **10 MB or smaller** each. You can initially skip larger `.m2ts` files and files outside `BDMV`. Keep the original directory layout for each volume.

Some discs store interactive menus and background video together in a large file. If **Missing menu files** appears below the disc type, click it to view and copy the filenames for that volume. Add the files to its `BDMV/STREAM` directory and reload the disc.

For chapter times alone, download only the `.mpls` files in `BDMV/PLAYLIST`.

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

BluraySubtitle classifies an M2TS containing IGS without video as `igs_menu`. For supported SP output it reconstructs page/state images from palette, object, and composition segments. The PNG names keep the stream PID, page number, button state and frame position. A unique incoming button label or episode heading can add a page name. The exported files preserve graphics for inspection.

### Still pictures and one-frame video

A menu background or gallery item may be a genuine video stream containing only one decoded frame. The playlist can keep that frame visible rather than storing seconds or minutes of duplicate frames. The corresponding M2TS can consequently be very small and report a near-zero media duration without being corrupt.

MPLS `PlayItem` also has authored still-playback fields:

| `StillMode` | Meaning |
| ---: | --- |
| `0` | Normal playback; no playlist still |
| `1` | Hold the final presentation for `StillTime` seconds |
| `2` | Hold indefinitely until navigation continues |

The physical one-frame stream and the playlist still instruction are related but distinct. Counting frames in the M2TS does not reveal how long a disc player will keep it on screen; `StillMode`, `StillTime`, and navigation behavior must also be considered.

See [SP selection](#sp-selection-and-outputs) for still-image classification and [output formats](#output-formats-and-filenames) for the files produced.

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

Double-click a disc path or use the disc row’s **Play** button to open `bd://menu` with the folder or ISO as the device. Menu navigation depends on the player and the disc. For local playlists, **Settings → External tools → MPLS player** determines how **Play** opens the file. With mpv, the app passes the playlist ID, disc root and any selected preview options. **System association** passes only the file path to the associated application. Files inside an ISO require mpv.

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

**Edit Tracks** shows each PlayItem’s PID and language in the tooltip. Changes to either field leave the logical track intact. A supported track whose format changes remains selectable for [automatic MKV segmentation](Media-Formats-and-Dolby-Vision.md#ordered-chapters-and-editions).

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

BluraySubtitle counts entry marks (`0x01`) as chapters. Link marks (`0x02`) retain their original positions in the navigation table. If an entry, a link and another entry appear in that order, a menu jump to the third mark reaches chapter 2. A link between chapters adds no chapter to the output.

Some reauthored discs label a link point just before a chapter as another entry mark, creating a chapter only a few frames long. BluraySubtitle checks the corresponding BACKUP playlist against the BD-J menu's mark table. When they agree and the pair matches the current play item, it filters the link point and keeps the chapter start from the primary playlist. Missing or conflicting evidence leaves even very short chapters intact.

**Settings → Disc parsing → Automatically filter blank final chapters** is on by default. Reload the disc after changing it. On playlists with multiple chapters, the program removes the last mark only if the final chapter lasts at most two seconds, stays black or nearly black throughout and has no audible content. The preceding chapter extends to the original playback end. No audio or video is cut. Missing M2TS files or inconclusive checks leave the mark in place.

The mark timestamp uses the referenced play item’s clock. The following calculation places it on the continuous playlist timeline.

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

For **Adjust time**, BluraySubtitle uses the primary video's CPI entry-point map to locate source packets. It reads the PES presentation timestamp at each indexed position and checks the first AVC or HEVC slice header to distinguish IDRs from other access points.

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

## Inspecting disc navigation

**Navigation checks** lists discrepancies in title and button destinations, playlist marks, PlayItem boundaries, angle numbers, secondary stream references and SubPaths. A timing check compares each PlayItem to its clip’s selected STC and tolerates one tick at 45 kHz. The tab appears when the scan finds a discrepancy. The scan leaves the original control files intact.

Right-click a disc path or playlist name and choose **Disc details** to see the scan results for that volume. The navigation table lists First Playback, Top Menu and the numbered titles, including hidden entries and restrictions on direct jumps. A destination is the first playback reached from that entry. A button can instead open a page, select a stream or enter a specific PlayItem or mark. PlayItems and marks are displayed starting at 1.

**Settings → Disc parsing → Disc navigation** sets the simulated player's menu, audio and subtitle languages, country and region for the next scan. An unspecified preference remains unknown. The reader follows HDMV comparisons, register operations, calls, returns and playback commands within a fixed instruction budget. When a condition is unknown, only the results shared by the possible paths are reliable. These preferences do not override track filters.

A disc with a BD-J top menu can still contain HDMV titles. The reader checks both, reads BDJO application entries and looks for playlist descriptions in supported BD-J projects, menu tables, XML and properties files. It checks references against available playlists, including duration, clip order, angles and stream languages when supplied. **Playlist sources** lists the purpose, original identifier and validation result. Identifiers alone cannot validate a project left over from another disc. If a copy appends one common extension to the BDJO files, the reader must validate a renamed object before looking for matching XML and properties files. Standard filenames take priority. The scanner never executes Java code, so choices generated only at runtime can remain unresolved.

A top menu can depend on register assignments made after the opening clip. The reader follows those commands and checks the destination against interactive graphics. Randomized backgrounds appear together under **Random top menu**. Discs that start the program directly can have a pop-up menu without a separate top menu. Chapter panels may use other playlists. On supported layouts the reader also checks vertical titles printed on the background behind transparent buttons.

For BD-J, the reader checks explicit menu references against the playlist structure. Without a verified reference, a unique long video loop with one soundtrack can be marked **Likely top menu**. This identifies the background with limited confidence. The interactive buttons may still require the BD-J application. Repeated BD-J backgrounds follow the **Looping video backgrounds** selection rule.

**Overview** lists the provider, organization ID and disc ID when available. `META/DL` can supply volume numbers, alternative names, a table of contents, production credits, content type and declared runtime. A title name needs an unambiguous playlist destination. Chapter names in `META/TN` are matched by playlist number and visible chapter count. If a supported control file is missing or malformed, the scanner tries its mirror under `BDMV/BACKUP`. This cannot restore missing M2TS files.

**Video metadata** shows each CLPI file’s aspect ratio, dynamic range, color space and declared recording rate when available. MPLS rows list mastering luminance, MaxCLL, MaxFALL, chromaticity coordinates and picture-in-picture placement. PiP times use the source presentation clock, which can start above zero. **Edit tracks** also shows available CLPI angle-change points and 3D extent counts for the selected clip.

## How the automatic main-playlist estimate works

The initial selection uses disc navigation when it identifies a plausible main title. For HDMV menus, the reader follows the top menu through `index.bdmv` and `MovieObject.bdmv`, reads the interactive graphics buttons and follows playlist and title jumps. Several buttons can start the same playlist at different chapters. Other discs use one playlist per episode and jump to the next title after playback. On BD-J discs, menu data can identify the default feature without running Java. When numbered playlists and episode information agree, the reader follows the authored order even if the premiere or finale runs longer. A base-layer version of the same episode does not add another episode.

For conditional HDMV menus, the reader uses register assignments, title targets and the interactive graphics display mode to locate the top menu. When several branches contain always-on buttons, the reader looks for a unique branch with both page links and jumps to playable titles. A script gallery or a return button can occupy a separate branch. If several targets have always-on graphics and none uniquely identifies the top menu, the program labels the verified interactive menus and excludes them from feature scoring. Buttons in a shared pop-up menu can supply missing SP names when their destination is explicit.

On some concert discs, First Playback and Top Menu both jump directly to the performance. If the title has only pop-up graphics or no interactive graphics, the performance remains eligible as the main playlist even when the volume is named “Bonus Disc”. On a track list, several buttons can all request mark zero while targeting different playlists. Each button can name its own SP. A Play All button can use the name of the link that opened the track list.

Chapter titles follow the mark targeted by each button. A concert menu can omit interludes, so the fifth song button may jump to chapter seven. For a play-all playlist with separate track playlists, the reader compares the source clip and exact in-point of each chapter. A track may end up to 100 ms early but may never cross the next boundary. Matching keeps the original chapter times. A chapter panel takes priority over a shortcut to the same episode. Episode headings name the episodes only. When viewers must choose an episode before selecting a chapter, the reader checks the chapter jumps for each episode. Missing or conflicting labels and OCR below the configured threshold use the **Without menu title** template.

Chapter buttons sometimes calculate their target mark from the current button number. An episode name can appear above a group of chapters or on the button that opens its chapter page. When several titles share a line, the reader can use the button boundaries to read them separately. Chapters skipped by a pop-up menu keep their original marks. Only buttons with verified destinations supply chapter names.

One PlayItem can contain several episodes, and a single episode can span several PlayItems. The reader checks consecutive episode numbers against button destinations and episode lengths. If the menu stores a table of start chapters and chapter counts, the entries must cover the entire playlist. A play-all playlist can use the individual episode titles when clip order, time ranges and chapter marks match exactly. Ambiguous matches do not supply titles.

Menu text can span multiple buttons. The reader assembles the normal graphics at their authored coordinates and runs PP-OCRv6 detection and recognition with OpenCV on the CPU. Built-in glyph matching is also available. When buttons contain only highlights, FFmpeg can read a short background still. If the detector finds an episode number but misses a short title below it, the reader can retry that region separately to recognize punctuation such as `？`. When the number and title occupy separate boxes, the title's confidence determines whether it can supply a filename. Chapter jumps can identify the corresponding image even when the text is unreadable. The disk cache stores text, positions and confidence scores. The original menu crops stay in memory for filename tooltips.

When a full-page scan merges several extras into one line or misses a title, the reader retries each unmatched playback button separately. If only a number such as #01 is clickable, the reader checks the text immediately to its left and the heading above the group. Numbers separated by a slash can share a title. When several columns have a heading above numbered buttons, the reader matches each number or range to an unambiguous heading for a clean opening, clean ending or preview. It uses the button command to identify the playlist. For a group of clean openings or endings, the reader checks button layout, playback targets and durations before applying a shared category. Individual chapter names remain separate. Named previews can skip video sampling. The filename tooltip shows the relevant lettering and the selected number. The lowest confidence among the matched parts determines whether the title is used automatically.

Identifying an NC episode requires agreement between the credit switch, playback branches, episode heading and chapter marks. The playlists must have equal durations and chapter marks, with a single PlayItem replaced for a full episode. The SP uses that item's start and end on the playlist clock, preserving the selected tracks and chapter marks within the interval. The entire playlist remains available for review if the reader identifies only an alternate branch.

A chaptered logo can precede the first episode button. The menu index is usable when its first jump coincides with the automatic trim boundary and its remaining ranges form a continuous sequence. Separate broadcast and video edits retain their own titles and chapter ranges when the paired buttons agree with the sequence of source clips.

A bonus-disc banner or a menu explicitly identifying a recording-session collection can identify a bonus disc. Concert set lists and music video programs use movie mode to keep the program together.

**Disc details → Main playlist selection** shows the initial choices and the evidence for each candidate. Scores are relative to the highest score on this disc, set to 100. Distinct scores that round to the same two decimal places display five decimal places. A lower-scoring playlist can win when the menu identifies the feature, a picture language matches the preference or a related cut has a more complete track selection. Changing the checkboxes later preserves this record of the scan.

Some top menus have just one playback button per episode, with chapters listed in the feature's pop-up menu. The reader follows the jumps in both menus. If consecutive episode numbers target one playlist and the pop-up pages cover exactly the chapters in each episode, that playlist takes priority even over a longer bonus event. Episode buttons supply episode titles and the pop-up supplies chapter names. The reader adds no other episodes by runtime. A numbered, episode-length version with a clean opening or ending counts as an alternate episode. Standalone short clips retain their opening or ending category.

The top menu itself is excluded when identified. Without this complete index, a menu choice must cover at least 75% of the longest distinct video duration on the disc to take priority over the estimate below. If several choices qualify, their scores decide. Missing or ambiguous navigation falls back to the same estimate.

```text
r = number of distinct (clip, STC ID, INTime, OUTTime) windows / number of PlayItems
score = distinct video duration
        × (1 + entry-mark count × r / 5)
        × MPLS file size × r
        × total size of distinct referenced M2TS files
```

Overlapping intervals on the same clip and clock count once toward duration. Repeating a short menu hundreds of times also duplicates its marks and stream tables, so the estimate discounts both terms. The program omits the size factor for every candidate on the disc if the input is a standalone `PLAYLIST` folder or a referenced M2TS file is missing. Ties favor the first filename.

When a menu supplies no qualifying choice, a longer program with sound can outrank a silent reel of cards or a gallery of still images. A long HD feature with lossless sound can also take priority over an SD compilation or a much shorter program with many chapter marks. If a short selection of excerpts comes entirely from one continuous, chaptered feature, the reader favors that feature when its audio and video quality is at least as high. When several longer programs qualify, a full scene menu and lossless surround sound help distinguish the feature from a collection of extras. If several lists place the same final mark beyond the end of a clip, the reader looks for a unique longer version that covers that mark and shares at least 90% of the shorter timeline. Check the original scores and the preferred presentation in **Disc details**.

For nearly identical cuts, the reader compares the predominant video format, lossless and multichannel audio, and the number of audio and subtitle streams. When a regular presentation has only a start and end stop, a version with scene chapters can take priority. Both playback duration and distinct source duration must agree within one second. The usual requirement of 90% shared material drops to 75% for a uniquely labeled picture branch matching the menu language. If a separately encoded picture-in-picture version wins on score alone, the reader prefers the regular version when both have at least three scenes and all scene start times match.

**Auto-detect** evaluates each disc independently. A bonus label such as `Special Disc` or `特典DISC` in the volume title or folder leaves the main selection empty, even for a long event recording. Episode headings, NC switches and separate episodes in a playback sequence provide series evidence. On a play-all playlist, episodes can have similar lengths or repeat the same chapter offsets at every PlayItem boundary. Two similar lengths alone do not establish an episode boundary inside a scene. On a single-item playlist, recurring 90-second chapters can suggest episodes when the estimated episodes cover at least 75% of the runtime. A single short program can resemble an episode. A feature and a continuous stream containing several episodes can have the same running time, so check uncertain discs in the **Disc type** column.

Remux and Encode keep the detected disc type visible and leave main playlists with missing video files unchecked by default. If the disc is checked and no main playlist is selected, only checked SP entries are output. Unchecking the disc itself excludes it from the task. For movies, one selected playlist gives one output. Its end selector is exclusive, so choosing chapters 2 and 5 keeps chapters 2 through 4. The remaining chapters do not generate new episodes.

In **Series mode**, the reader follows the longest playback sequence containing the primary playlist. If the menu offers independent buttons only, it reads them from top to bottom, then left to right within each row. Without a usable sequence it looks for other episodes only if the primary duration is within 20% of the manual estimate or the 24-minute fallback in automatic mode. Additional playlists must be within 10% of the primary duration and share less than half the shorter distinct video timeline with each selected playlist. If a complete sequence of distinct chapter timelines repeats under different clip IDs and no menu titles distinguish the two sets, the estimate keeps the set containing the primary playlist. BD-J episode labels can preserve season numbering across volumes even when the button indices restart. A verified single episode on the final disc keeps its full range when loaded on its own. If several pages of episode buttons repeat the same printed numbers and chapter timelines, the reader selects one set and keeps the titles for the other presentations. Check the resulting order before matching subtitles.

In **Movie mode**, a disc can contain several independent films. When each button leads through a separate interactive menu to one feature and the films share no footage, the reader keeps them in button order. A UHD menu can also offer SDR and HDR encodes of the same film on one page. When the scene starts, running times and track configurations agree, the other choice appears as an alternate feature version.

A BD-J project can label a single source clip as the feature even when the complete presentations add a seamless ending. The reader prefers a complete presentation when at least two such versions agree on duration and scene starts, the project identifies every component separately and any existing scene chapters on the source agree.

An alternate cut normally needs at least half the primary score. A smaller stream table can lower the score. A chaptered cut with multiple alternating replacements at matching positions can still qualify if the picture language agrees and the cut has no picture-in-picture track. The shorter runtime must be at least 75% of the longer one. Normally the cuts must share at least 75% of the shorter distinct video timeline and keep common scenes in the same order. When replacement scenes alternate with matching PlayItems in the same positions, 50% overlap can suffice. A verified BD-J feature table can also link independently encoded cuts in the same picture language.

An additional cut normally differs from every selected runtime by at least 60 seconds and at least 1% of the longer duration. When the BD-J table identifies both cuts and the alternating PlayItems confirm the edit, a difference of more than one second suffices. For a difference of one second or less, both listed cuts must share the opening and closing items. At least two separated scenes must change, and the project must identify both sources for every replacement as individual feature segments with matching time ranges. Without that table, both cuts must share the opening item. At least two separate interior replacements must each extend the same cut by more than one second. A separately encoded final item may differ by up to one second and does not count toward the two replacements. A different picture language rules out this inference.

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

With **Approx. episode length** set to **Auto-detect**, a complete set of consecutive menu chapter ranges takes priority. For a menu with the episode number above its title and several rows of chapter buttons below, the reader groups buttons by column and checks their chapter targets. One numbered heading can cover an entire extended premiere. The last episode extends to the end of the selected chapters before trimming.

An episode button can jump to a chapter, start a PlayItem or open a separate page of chapter controls. The reader follows unambiguous button targets and checks them against the playlist. A panel can omit intermediate chapter marks. When the disc also provides separate episode playlists, their titles can carry over to a play-all playlist if the source clips and in/out times match uniquely for every episode.

Some play-all lists alternate episodes with audio dramas. Each episode must match a unique numbered playlist by clip, clock, in/out times, program tracks and chapter marks. Each intervening chapter must name an audio drama for the preceding episode. The program uses the individual episode titles and the play-all chapter names. When the menu offers a commentary switch, the reader follows both settings through the episode buttons and checks which audio track changes.

The drama chapters start unchecked. Remux and Encode list them as separate SPs with their video, selected audio and subtitles. The menu number stays intact, including trailing zeros in labels such as `10.10`. Automatic trimming removes verified silent closing cards from the last drama. Turn it off to retain those cards.

Without a complete menu, the reader checks for similar PlayItems joined at chapter marks. In a continuous stream it looks for repeating groups of chapters with similar durations and a recurring opening or ending of about 90 seconds. If the boundaries remain uncertain, it uses the median duration of episodes detected in the selected playlists of the same series, falling back to 24 minutes.

In filenames, `{ep}` uses the menu episode number, including fractional numbers such as `18.5`. If a number is missing, the program uses the series’ numbering offset when it is consistent, or the output order otherwise. Fractional episodes and verified unnumbered specials do not advance the regular count. The default format omits the episode prefix for a titled special between consecutive episodes. With mixed input, numbering continues across volumes of the same series and starts separately for each series.

A trailing Roman numeral can indicate a sequel. The reader treats it as a volume number only when the enclosing release folder confirms both the work and the volume. For example, `Show Ⅱ` under `Show VOL.02/BDROM` groups with `Show` and keeps `Ⅱ` in the displayed volume title.

Enter a duration in minutes to estimate episode boundaries on all pages. The disc determines the episode ranges before external subtitles or MKVs are matched. The program still cuts at chapter marks. You can adjust the chapter range or fine-tune the output time separately.

### Automatic episode trimming

**Automatically trim extra content** applies to movie and episode outputs longer than one minute. Each end can move by up to 30 seconds at PlayItem boundaries. The scan checks short clips for silent black frames, copyright or legal notices, and stationary distributor logos. A logo at the start stays unless **Trim recognized opening distributor logos** is enabled in **Settings → Disc parsing**.

Trimming stops at the first unconfirmed clip. If a short clip contains several cards separated by fades to black, each card must be identified. When a chapter starts 0.25 to 2 seconds into the next episode’s clip, the previous episode can end at the clip boundary only if the entire overlap is black and silent. A scene with music, changing credits or an inconclusive sample stays in the selection. Manual cuts in **Adjust time** take priority. The chapter selectors and adjacent episodes keep their boundaries.

Disc Remux and Encode also check features confirmed by both the top episode menu and the pop-up chapter menu. An audible copyright notice sometimes shares the last episode's final PlayItem. The reader must recognize stationary copyright text at the end, confirm sound during the notice and find an IDR frame in the silent black interval before it. It then separates the picture and sound together as an SP, preserving the episode's preview or C part. Turn off automatic trimming or adjust the end manually to keep the notice in the episode.

### Subtitle and chapter timing

Merge Subtitles and Add Chapters To MKV use the episode ranges from Blu-ray Remux. The disc determines the ranges before file matching. The end chapter is exclusive. Selecting chapter 1 as the start and chapter 7 as the end includes chapters 1–6.

For movies, a subtitle named `00800.chs.ass` or `Film_00800.chs.ass` matches playlist `00800.mpls`. If several cuts are selected and the filename does not identify one, choose the playlist by number and duration in the subtitle table.

For series, Merge Subtitles matches files by episode number. Each subtitle file takes its offset from the start of its episode on the playlist. If episode 3 starts at minute 48, its offset remains 48 minutes even when the subtitles for episode 2 are missing. Filenames and language folders distinguish versions in ZIP, 7z and RAR archives, for example `chs/EP01.ass` and `EP01.cht.ass`.

By default, only the first subtitle file for each episode and suffix is checked. Enter `.cht, .tc` under **Settings → Advanced → Merge Subtitles → Subtitle suffixes to leave unchecked** to keep matching rows available for manual selection. The filter matches the end of the **Subtitle suffix** column regardless of case. For example, `.cht` matches `.Team.CHT` and leaves `.cht&jpn` unaffected.

Add Chapters To MKV uses duration to help match files. When several MKVs match the same episode, the program checks the file closest to the episode duration by default. If all episodes form a continuous range on one playlist and the MKV duration is within 0.5 seconds of the combined duration, the program prefers the entire range.

Chapter times are relative to the start of the matched range. Marks at or beyond the end of the MKV are omitted. Earlier marks retain their times. In the MKV matching table, you can adjust the chapter marks for each file frame by frame without affecting episode cuts or subtitle offsets. When only playlists are available, episode cuts snap to chapter marks and M2TS boundaries.

### Disc titles and covers

Under **Settings → Disc parsing**, choose a localized title from disc metadata or use the folder or ISO name directly. The default preference follows the first primary audio language. For labels such as `DISC1`, the program looks for a work title in the parent folders and retains the disc number. The cover normally comes from the selected title's XML thumbnails, preferring the largest valid image by pixel count. The disc folder can also supply `cover.jpg` or `folder.png`, and an ISO can use an image with the same stem. You can prefer external images, restrict automatic selection to disc artwork or disable cover attachments. Per-disc edits take priority for the loaded session. Cover attachments apply to main outputs.

## Dynamic BD-J menu analysis

Open **Disc details → Analyze BD-J menu** and choose **Start analysis** only for a trusted disc. The disc application runs in a separate process. The preview shows both BD-J and HDMV menu graphics on mixed discs. It omits the soundtrack and background video, including any text drawn directly into the video. **Stop** ends the session. Menu choices leave output selections untouched.

Use the buttons or the arrow keys and Enter to navigate. The status above the buttons explains when **Top menu** or **Pop-up menu** is unavailable. Some discs restrict these actions during startup. If the Java application misses a key, wait for the menu to finish loading and try again.

The log shows titles, playlists, play items, chapters and streams. Navigation still reads M2TS files. On a partial copy, restore any missing clips listed in the log and restart analysis. The analyzer skips isolated unreadable blocks with a warning and stops if too many consecutive blocks fail.

**No time limit** means the disc controls when the still image ends. If a menu is active, use the arrow keys and Enter to continue. Timed stills advance automatically. When available, **End still** skips the remaining wait.

Dynamic analysis requires **Java 17 or 21 with desktop support** for the same architecture as BluraySubtitle. Ordinary disc scans and navigation checks work without Java.

The standard Windows, macOS, Linux and FreeBSD packages include libbluray and its matching BD-J and AWT files, `libbluray-j2se-<version>.jar` and `libbluray-awt-j2se-<version>.jar`. The analyzer and bundled mpv locate them automatically. The Java runtime is a separate installation. The Windows 7 compatibility package also requires an external BD-J enabled libbluray and its matching JARs.

For source installations, run the Desktop setup script without arguments to prepare Java and the BD-J files.

- Windows reuses JDK 17 or 21 or installs [Microsoft OpenJDK 17](https://learn.microsoft.com/en-us/java/openjdk/install) through WinGet. If WinGet is unavailable, setup downloads and verifies Microsoft’s signed MSI installer. For the libbluray installed with mpv, setup builds the matching JARs in `%USERPROFILE%\.bluraysubtitle\bdj`.
- Debian and Ubuntu use OpenJDK and [libbluray-bdj](https://packages.ubuntu.com/resolute/all/java/libbluray-bdj). FreeBSD uses the OpenJDK 17 package. On macOS, setup installs Eclipse Temurin 17 in the user’s Java library if it cannot find a supported JDK.
- If detection fails, set `JAVA_HOME` to the runtime directory, `LIBBLURAY_PATH` to the absolute path of the native library and `LIBBLURAY_CP` to the directory containing the matching JARs, with a trailing path separator. Use the same architecture as BluraySubtitle.

## Main content and SP in this project

**Main MPLS** means a selected playlist for the movie or episodes; a disc may have several. **SP** is the project's category for additional content: other MPLS files, chapter ranges excluded from a main playlist, and useful M2TS files not covered by any playlist. Neither term is a Blu-ray format. SP may contain video, audio, subtitles, menus, or still images.

The **Main outputs** table controls which rows to export after episode splitting. If you uncheck episode 2, it stays in the table and episode 3 keeps its number, range and subtitle assignment.

**Settings → Disc parsing → List separate OVAs and bonus episodes under SP** applies to a series with several main playlists. If the menu clearly labels an extra episode on a separate playlist, it goes to SP and leaves the regular episode numbers unchanged. The SP category controls its checkmark. Fractional episode numbers alone do not trigger this rule. Manual playlist choices take priority.

For a multi-angle playlist, the **Angle** column selects the version for Remux and Encode. Angle 1 is the initial choice. Each other angle appears unchecked in SP. Select its full playlist to export another version, or select individual differences to omit shared footage. Adjacent changed PlayItems form a single interval. A shared middle section separates two differences. If all footage differs, only the full version appears.

With mpv selected for MPLS playback, **Play** on an output row opens the source playlist at the selected angle and interval. This includes episode boundaries, confirmed trims, manual adjustments and SP excerpts. Looping menu previews use the same single cycle as export. Playback language preferences cannot distinguish all same-language tracks. **View timing** shows the STC ID for each PlayItem.

### Disc tasks and volume order

The **Edit task** table shows the run order from top to bottom. Dragging task tabs updates the same order. Each task keeps its own track selections, episode ranges, names and encoding settings. To change the episode order within one series, drag row numbers or disc paths in that task’s **Sources and playlists** table. Volumes in separate tasks have independent numbering.

Open **Task details** or double-click a tab to change the task name, input, subtitle folder or output folder. Replacing the input rescans the source and resets that task’s selections and row edits. Click **×** on a tab to remove the task.

With multiple tasks, the execution button shows the current task number, input folder and overall progress above the current task’s progress. Each task contributes equally. Click the button to cancel the batch.

### Exporting PiP and SubPaths

In **Disc details → Export PiP and SubPaths**, choose the playlist, scope and output folder. The dialog starts with no rows selected. Files go under `<output>/<disc>/SubPaths/`. For synchronized media, the scope can be a full playlist or a current main output interval. Whole source clips and independently timed tracks require the full scope.

- **PiP with linked tracks** combines a secondary video slot with the audio and PiP subtitle slots explicitly referenced by its STN entry. The video is a separate MKV. A companion JSON records the source intervals, angle, placement and scaling information. The source and PiP time fields use 45 kHz and the output range uses 90 kHz.
- **PiP video**, **Secondary audio** and subtitle rows export individually as MKV, MKA and MKS. Separate appearances of a secondary video have separate files.
- A browsable slideshow can use a single frame as its main picture while its audio continues for minutes. That audio and asynchronous PiP use the SubPath’s own clock. Use a tsMuxer build supporting `--subpath-clock`. Older builds can extract a single audio track when the entire clip matches the SubPath exactly.
- **Whole source clip** copies the referenced M2TS unchanged, including any menu graphics or other streams in it. This can be much larger than an individual track.

### SP selection and outputs

The SP table groups rows by volume. Each volume lists playlists first, then M2TS files outside those playlists, with each group sorted by filename. Rows with an MPLS follow its playlist. The remaining rows use the M2TS directly.

| Source condition | Default selection |
| --- | --- |
| Recognized bonus episodes, recaps, alternate episode cuts, clean openings and endings, promos, music and interviews | Selected even when short |
| Menu video, stills, galleries, audio or subtitle extras | Selected when supported |
| Menu buttons for a play-all version and matching individual segments | Individual segments selected, compilation unchecked |
| Main feature segments, alternate feature versions, dub credits and test patterns verified against disc metadata | Unchecked by default. Enable the corresponding category to include them |
| Unclassified clips | Selected at 30 seconds or longer by default. Overlapping ranges of the same clip count once |
| Audible copyright notices separated from the main output | Controlled by **Excluded chapters and closing notices**. Matching pictures and recordings across volumes of a series default to one checked copy. Each volume remains selectable |
| Other verified notices, black placeholders, unnamed startup clips, looping backgrounds, interactive menus and IGS images | Unchecked. IGS extraction skips fully black states |
| Identical playlists and content already covered by the main output | Manual selection |
| Unreadable or unsupported layout | Disabled |

Select only video to export a silent clip. If an SP row is unavailable because no tracks are selected, use **Edit tracks** to choose tracks first. Demux can also export chapters alone.

The **Prompt** column shows the available menu title, type and playlist relationship. Both the disc and SP tables identify identical MPLS files and show the on-screen text language when known. Playlists with the same timeline can still differ in tracks or chapters. Hover over it to see playlist details and any available image, including on unchecked rows. Hover over the checkbox in **Select** to see the default state and its reason.

Verified menu titles and purposes take priority and skip frame sampling for content recognition. When a submenu’s Play buttons all lead to one playlist, the parent button can supply its title. For BD-J chapter menus, the reader follows jumps and image arrays to match artwork to chapter numbers. A scene thumbnail supplies a preview. A separate caption can supply a chapter name through OCR.

When several category buttons jump to different positions in the same gallery, the reader looks above the buttons for a gallery heading to name the folder. During export, it reads the heading at the top of each image separately. The category, caption and issue number can form one title on a single line. Images below the OCR confidence threshold use the template for missing titles.

With **Recognize bonus content** enabled, the scanner looks for explicit restrictions and notices on stills and samples several points in short videos, since a warning and a studio logo can share a clip. On Dolby Vision discs the scanner can read the base picture even when the file also carries an enhancement layer. For an ordinary short reel of up to four source clips, each clip must independently qualify as a notice or black padding before the entire reel can be excluded on this basis. For a long sequence of short, evenly timed video-only cards, the scanner samples both ends and three interior points. Both ends and at least one interior sample must show a notice. A copyright year alone is insufficient. It checks a short video for black frames and silent audio before treating it as a black placeholder. Short unnamed clips on the authored first-play route can be skipped even if the precise logo or notice is unknown. Named features and alternate episode cuts take precedence over this heuristic.

The scanner reuses frames decoded for still image detection. Up to three clips can be decoded concurrently. A separate cache in the user cache directory stores SP classifications and thumbnails. Changes to the source file or ISO size or modification time invalidate the corresponding results. The scanner applies current track and category preferences on each scan.

Turning off **Recognize bonus content** skips optional sampling for notices, black screens and still titles. The scanner can still decode a small number of frames to distinguish PNG and gallery exports from videos. Menu OCR and main output trimming have separate controls.

Changing a main output with **Adjust time** or automatic trimming reuses the current SP results. It updates coverage, track compatibility and attachment names while retaining manual SP choices. Changing the main playlist updates the list of extras and reuses available track and picture results for the loaded discs.

Change categories or turn off automatic selection under **Settings → Disc parsing → Bonus features (SP)**. Changing a filter preserves manual choices. A play-all match requires the same ordered clips, tracks and timing, allowing a gap of up to 0.1 seconds between adjacent song buttons. The reader can check buttons across two HDMV pages when each links back to the other. On a page with unrelated extras, consecutive button IDs can identify a play-all followed by its individual programs. Each item must start at a chapter mark and match one single-item extra in order. When a BD-J button page is unavailable, the reader can also verify a compilation if each PlayItem starts a chapter and matches a unique individual program in the project. If the project independently identifies every part as an extra, a skip point can be up to two seconds away from a join. This requires one scene per part and matching end stops on the compilation and its last part. Program titles can name chapters that start exactly at the joins.

### Output formats and filenames

In disc Remux and Encode, the final track selection determines the file extension. Custom names keep their filename stem. Main files also count [attached SP tracks](#sp-tracks-and-mpls-hidden-tracks).

| Selected content | Output |
| --- | --- |
| At least one video track | `.mkv` |
| One audio track alone | The [target audio format](Media-Formats-and-Dolby-Vision.md#lossless-audio-conversion-decisions). With the original codec, LPCM uses Wave64 (`.w64`), TrueHD uses `.thd` and DTS or DTS-HD uses `.dts` |
| Multiple audio tracks or audio with subtitles, without video | `.mka` |
| One subtitle track alone | `.sup` for PGS, `.srt` for SubRip or `.mks` for TextST |
| Multiple subtitle tracks | `.mks` |
| IGS menu | Extracted state images |
| One still clip | `.png` |
| Several still clips in one MPLS | Folder of PNG images numbered in playback order |
| SP with no selected tracks | Empty name, skipped |

A track that needs an explicit delay or changed language tag uses `.mka` or `.mks` to preserve that information.

In **Settings → Filenames**, select an output type and edit its two formats side by side. Each format lists its own placeholders. Click a placeholder to insert it and preview the result. A missing disc field used by the first format selects the fallback. When the first format uses only guaranteed fields, a usable title selects it. Titles below the OCR confidence threshold count as missing.

For main features and SPs, `{work}` is the work title inferred from the volume or release folder. Hover over the volume title to check it. Use `{disc}` for the volume title from the disc or a manual edit, `{folder}` for the source folder or ISO filename without its extension, and `{title}` for a menu or on-screen title. When an episode has a title but the volume has none, the default episode formats use `{folder}` in place of `{disc}` and keep the episode title.

**Disc text translation** applies to the selected work and volume titles, episode and menu titles, extras, track names, chapters and image titles. Existing templates such as `{work} - {title}` use the converted text. Manual edits take priority. Turn off both conversion options to show the original text again.

**Prefer romaji for Japanese** works on its own or alongside translation. Japanese text uses Cutlet and the UniDic Lite dictionary, which downloads on first use. If a title contains only kanji and detection is incorrect, select Japanese as the source language. For unusual readings, enter one correction per line, for example `鬼滅の刃=Kimetsu no Yaiba`. Longer matches take priority.

For main features and SPs, use `{video}`, `{audio}` and `{subtitle}` for the main video, selected audio and selected subtitles. Use `{media}` to combine the available parts. For example, `{work} [{media}]` can produce `Film [hevc.yuv420.p10.dovi.flacx2+ac3.pgsx2].mkv`. Picture-in-picture video and Dolby Vision enhancement layers do not count separately. Filenames reflect the current selections and planned output codecs. Resolution and frame rate describe the source video.

In **Codecs and parameters**, choose which parameters to include and how to spell them, such as `H.265` for `hevc` or `10bit` for `p10`. Audio and subtitles have separate type separators and count suffixes. Tracks with matching parameters are grouped in order of first appearance. Two FLAC tracks appear as `flacx2` with just the codec selected. Including channels can separate them into `flac.2.0+flac.5.1`. Set the count suffix to `×{count}` for `flac×2` or clear it to list every track.

**Output Folder** sets only the last directory name. It defaults to the input folder name or the ISO filename without its extension. `{task}` expands to Remux, Demux, Mux or Encode. For example, `{work} [{task}]` can produce `Film [Remux]`. Volumes that share a work title can use `{work}`. Only a single disc supplies `{disc}`. Mixed works, inputs without disc metadata or missing fields use the fallback. A manually entered path takes priority.

Movies default to `{work}` and fall back to `{folder}`. Multiple features selected on one disc get suffixes such as `_1` and `_2` in output order. If the format includes `{index}` or `{index:02d}`, it controls numbering. For mixed series, `{work} EP{ep:02d}` numbers each series separately even without episode titles.

Standalone SPs are numbered per disc. For one series the default prefix is `BD_Vol_001_` on the first disc. A single movie omits the volume prefix. Mixed input uses the volume title or movie filename. Standalone video, audio and subtitle M2TS files use the clip number in place of the SP number. For SPs, `{mpls}` requires a playlist. Use `{source}` to allow a clip or SP ID when no playlist exists. Rows supplying tracks to a movie or episode use that output's filename.

Gallery images default to `{index:02d} {title}` or just the number if the title is missing. Menu image names also include the state `{state}`, such as `normal_start`. Menu templates support the page number `{page}` and the hexadecimal IGS stream ID `{pid}`. For separate menu backgrounds, the page number is the image index, the state is `background` and formats requiring `{pid}` use the fallback.

For Matroska output from MPLS, playlist chapters replace existing chapters. The tail marker and a lone unnamed chapter at time zero are omitted. Language edits are verified for all tracks, including appended tracks.

If a source or selected track becomes unavailable after scanning, the task reports an error. See [Error and verification rules](BluraySubtitle-Developer-Guide.md#error-and-verification-rules).

### Automatic track selection

**Settings → Disc parsing** has separate audio and subtitle filters. Add languages by name or ISO code, or select all languages. By default the audio list includes Japanese, English, Chinese and the first main audio language on the playlist. The subtitle list includes English and Chinese. Chinese variants share the same language group. Leave the one-track limit off to keep different dubs with the same language tag.

Filters run before ranking. With one track per language enabled, the main soundtrack takes priority, followed by lossless encoding, immersive audio, channel count, bit depth, sample rate and bitrate. Regular subtitles take priority over hearing-impaired subtitles. The reader uses stream roles and reliable menu labels. Unmarked subtitles count as regular. Check the actual tracks in **Edit tracks** when labels are missing.

When a mixed-rate play-all has a verified pair of separate programs, the first becomes the main output and the second appears in SP.

Some discs append a short clip to each episode and switch codecs on every audio track at the join. If each episode and clip has a unique standalone playlist with matching source ranges, chapter marks and non-menu tracks, the reader selects the standalone episodes in playback order and lists the clips as SPs. If the filters leave a main output without audio while audio selection is enabled, review the filters or explicitly confirm video-only output in **Edit tracks**.

### Menus and track names

**Track details** initially samples a long clip in the selected range. Switch PlayItems to check differences in PID, language and encoding parameters. The panel shows the source before conversion. A short PGS sample can confirm a forced subtitle object. Its absence leaves the forced status unknown.

The track table follows the playback order within each MPLS stream group. If a language tag changes between clips, the table shows the language covering the most playback time. HDMV commands and BD-J menu buttons can supply names for individual tracks, including regional dubs and subtitle variants. When different HDMV track buttons share the same position, the preview uses each button’s own image. Several states of one track still represent a single choice. **Navigation checks** reports discrepancies with the source. An outdated menu entry does not invalidate labels on other tracks.

In **Settings → Filenames**, set separate formats for Blu-ray video, audio and subtitle track names. For example, use `{language} · {title}` for audio and `{language} {codec}` as the fallback. `{language}` uses the output language. `{codec}` and `{pid}` use the source codec and hexadecimal PID. Use `{output_codec}` for the output codec or `{params}` for the current track’s parameters as configured in **Codecs and parameters**. The latter skips missing values. `{slot}` identifies the playlist slot, such as `A2`. `{role}` can identify confirmed audio description or commentary. Leave a format empty to omit the track name.

Use **Automatic naming text** to change labels the program adds. For example, change “Audio description” to `AD` or clear “Menu” to omit that label. This affects output names only. Original menu text and track selection stay intact. The button on each row restores its default.

Names follow the source MPLS, STN category and ordinal when tracks from different playlists share an output. If the menu limits a commentary to specific episodes, its automatic name applies only to the corresponding output ranges. A separate commentary playlist can take its audio track name from its menu button.

OCR confidence measures text recognition. A reauthored disc can retain obsolete menu commands. If the menu conflicts with the tracks, the match is ambiguous or the OCR score falls below the threshold, the tooltip shows the candidate for review. Manual edits take priority while the disc is loaded. Clearing the name suppresses automatic naming for that track.

### SP tracks and MPLS-hidden tracks

M2TS and CLPI can declare streams that the MPLS stream number table hides during title playback. Players and extraction tools can therefore list more streams than the playlist offers. Some players also list the AC-3 compatibility stream of a TrueHD track separately. When both share one PID and one playlist slot, BluraySubtitle shows one track.

Matching considers all main rows on the same disc. Two identical ranges remain ambiguous even if only one is checked. When a match is unique and both rows are checked, the main file receives the selected additional audio and subtitles. If only the SP is checked or there is no unique match, it exports separately with its own timeline and filename. Changing the main checkmark preserves the SP selection.

For series, `m2ts_detail` compares clip names, order and effective time ranges. When all three agree, the following rules apply.

1. **Whole-main MPLS reuse.** If a non-main MPLS has the same complete detail as exactly one selected main MPLS, both playlists describe the same output timeline. Its audio and subtitle logical tracks are added when their physical `(M2TS path, PID)` relations do not overlap tracks already supplied by the main or an earlier playlist. The combined choices show the source MPLS and STN slot, are sorted by representative PID, and run through the common default-selection algorithm once. The alternate SP row is unchecked by default so the identical content is not remuxed twice; the GUI selection remains authoritative.
2. **Single-episode SP attachment.** If the whole playlist does not match, look for an individual episode that matches the SP. Main and SP have separate default selections. The muxer deduplicates physical track mappings across them. Matching PIDs or slot numbers alone cannot establish identity across playlists. An SP spanning multiple episodes remains separate unless it matches a complete main playlist.

Episode commentary can include a brief lead-in or stop before a closing copyright card. For single-angle commentary, the reader allows up to two seconds of lead-in and up to 30 seconds of difference at the end. At least two interior marks must align, and the clip order, clock IDs and source timestamps must match throughout the overlap. A unique match contributes only the shared interval. An early ending receives no silent padding. Hover over the checkbox to see the target row and the commentary source interval. A commentary with a different video branch exports separately.

Movie mode only links commentary presentations. The full video timelines must have identical clip names, order, clock IDs, angles and IN/OUT times. Chapter marks may differ. Attached tracks follow the movie’s chapter selection and time adjustments.

Automatic SP selection checks qualifying commentaries when **Commentary presentations** and **Audio commentary** are enabled. The one-track-per-language limit favors the main soundtrack. You can override the selection in the SP table.

Some commentary editions of *The Seven Deadly Sins: Four Knights of the Apocalypse* are on bonus discs separate from their main episodes, so they remain independent SP outputs.

On *Witch Craft Works Blu-ray BOX* DISC3, aggregate playlists use some M2TS clips from `2.002` seconds, while standalone playlists start at zero. The additional opening keeps standalone rows selected as SP. Coverage uses exact time ranges rather than filename sets or containment between SP rows.

## Validation checklist for a playlist

Confirm the main MPLS, check chapter ranges and clip order, then review the selected tracks and SP outputs.
