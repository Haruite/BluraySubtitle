# Blu-ray DIY

English | [简体中文](Blu-ray-DIY.zh-Hans.md)

Blu-ray DIY reads a BDMV folder or UDF ISO without changing it. You can add, replace, delete and reorder subtitles and primary audio tracks across several volumes and save the results in a new folder. Menu buttons, graphics and language labels stay as authored. Use the player’s track controls to select new tracks.

## Using the page

1. Choose a BDMV directory or its parent, or click **Select ISO**. You can also drag an image onto the Blu-ray path box. Switch volumes using the drop-down list inside **Disc preflight**. **Play disc in mpv** starts menu playback for that volume. Changing the volume here leaves the scope of the other tabs unchanged. Loading checks navigation files, playlists, CLPI and BACKUP copies. It reads the program map table (PMT) near the start of each referenced clip, including external menus and alternate angles.
2. Under **Disc preflight**, click a row to inspect it and check the playlists you want to process. Playlists with identical timelines share edits by default. Check **Independent** on a version to match files, reorder tracks or delete a track separately.
3. Click **Run DIY preflight** below the target playlists. The application reads the full main clips, alternate angles and SubPaths referenced by the checked playlists. Each file is checked once. Canceling retains completed clip checks so you can resume with the remaining clips. You can browse the lower tables, view the log or click the preflight button again to cancel. The bottom button is reserved for the main task.
4. If BD-J menu records disagree with the disc tracks, check the playlist, slot and language differences under **Source findings**. Open **Preflight** and use **Copy report** to keep the summary, table data and track mappings for the checked playlists. After a deep check the report includes the hashes and diagnostics returned by each checker. Reload the disc if its contents have changed.
5. Review chapter ranges under **Disc episodes** and select actions and files in **Subtitle DIY** and **Audio DIY**. Choose the output format and folder at the bottom of the Blu-ray DIY page. Both editors share the compatibility setting. Run preflight after matching files to check external tracks and menu selections. Click **Start Blu-ray DIY** from either editor to write audio and subtitles together. Manual preflight covers all checked playlists. Writing checks the changed playlists and their dependencies. If the source, compatibility setting and tsMuxeR are unchanged, the application reuses successful checks across selections. Expanding the selection checks only additional clips and retries failures.

## Disc episodes

The upper table uses the disc and playlist controls from Blu-ray Remux. All volumes start checked. Drag a row number or disc path to reorder the volumes, or uncheck a volume to exclude it. The lower table and both editors follow the checked volumes in this order. MPLS and M2TS numbers are local to each disc. The main playlist buttons and preflight checkboxes stay in sync. Playlists share an episode layout, subtitles and external audio by default when their ordered video clip IDs, STC IDs, angles and IN/OUT times match. Check **Independent** to give a version its own rows. Splitting carries over current files, languages, offsets and order. When assignments conflict, the versions stay separate until their settings match. You can also edit cuts that share only some clips together. The BD-J links described below apply to a specific menu version.

Click **view tracks** on a playlist to inspect the original track order, PIDs, languages, codecs and availability across clips. The window shows the source tracks in read-only mode.

**Series mode** uses the same [automatic episode boundaries](Blu-ray-Disc-Structure.md#automatic-episode-boundaries) as Blu-ray Remux. To override them, enter the approximate episode length in minutes and press Enter.

- The start chapter is inclusive and the end chapter is exclusive. For example, `chapter 01` through `chapter 07` covers chapters 1 through 6. Select `ending` for the end of the playlist. Editing a boundary recalculates later episodes in that playlist. Use **View chapters** to restore skipped chapters.
- **Automatically trim extra content** excludes short leading and trailing clips using the [Remux trimming rules](Blu-ray-Disc-Structure.md#automatic-episode-trimming). Manual cuts in **Adjust time** take priority. Episode file assignments use these intervals. The original chapters and video remain unchanged.
- The M2TS column lists clips covered by the current interval. **Play** opens a single file directly or prompts you to choose among multiple files. Use **Preview** under **Subtitle DIY** to check external subtitles and offsets.

Choose **Movie mode** in the **Disc type** column to start with the whole playlist. You can adjust the start and end chapters. Toggling **Automatically trim extra content** also updates movie intervals for external audio and subtitles.

## Subtitle DIY

**Subtitle tracks** lists the source subtitles by disc and video timeline. Each original track has one row. In the **Action** column, choose **Replace** or **Delete**, or return to **Keep** to undo the change. **Status** identifies other playlists using the track and explains any editing restrictions. Deletion needs no file.

Drag a row or its number to the insertion line to change the output order on the same timeline. Hold the pointer near an edge to scroll or press Esc to cancel. Rows marked for deletion do not participate. **Source PG** identifies the original track, while **Output PG** updates as you move rows. For an order-only change, the application updates the playlist’s PG entries and copies the media files intact. A standalone M2TS player may list streams in a different order.

Select a row on the intended timeline and click **Add subtitle**. New tracks default to **By episode**, with a separate time origin for each episode. Choose **By playlist** for one file covering the entire feature. With multiple timelines, **Add to all timelines** adds a track to each and lets you match the files together. Select a new or replaced track and choose **Copy as new track** to reuse its files, language and offsets. **Remove** cancels only the new row. Volumes with no changes are omitted.

| Column | Meaning |
| --- | --- |
| bdmv index, MPLS | Disc number and playlists sharing the track. |
| Source PG, Output PG | The original and resulting PG numbers. Deleting shifts later numbers down. If you delete PG2 and replace the original PG3, the replacement occupies PG2. |
| PID, Format, sub language | Arrows indicate PID or language changes. Hover over the PID to see the output number for each clip. |
| Action, Status | The current choice and the filename, number of matches or reason a track is read-only. |

### Subtitle files

Select a new or replaced track to display its file assignments below. **By playlist** takes one file per timeline. In **By episode** mode, each file starts at its episode boundary. Check the row order before choosing **Match subtitle folder**. Files are assigned in natural filename order, placing episode 2 before 10. A count mismatch leaves the assignments unchanged. You can also select files individually.

| Column | Meaning |
| --- | --- |
| bdmv index | Row number in the upper Disc episodes table. |
| MPLS | Playlists using this file. |
| Episode | Row number in episode mode. |
| Playlist interval | Start and end relative to the entire playlist. Cues are clipped to this range. Files with no cues inside the range produce an error. |
| Subtitle file | Enter a path or use the button to choose an individual file. |
| sub language | Choose a common language or type a three-letter code using the same editable list as Encode. This updates every episode on that track and leaves other volumes unchanged. |
| Offset (ms) | Positive values delay subtitles. A value of `-500` advances them by half a second. |
| No dialogue | Skip this episode, including during folder matching. Each timeline needs at least one subtitle file. |
| Preview | Play this range in mpv with the external subtitle to check timing. Verify final fonts, effects and track selection on the output disc. |

### Choosing a subtitle format

- **SRT** defaults to Blu-ray TextST where possible. It keeps the text and line breaks with a common style. Select a system font under **Settings → Blu-ray DIY → TextST font**. Choose a font covering the required characters that you can copy with the disc. The application embeds that face in AUXDATA and writes UTF-8 dialogues in a separate clip on PID `0x1800`. A SubPath connects this clip to the playlist. Opening only the main M2TS omits the subtitle.
- SRT uses PGS when the video clock jumps between clips, a track mixes file formats or an existing PGS track is replaced. Clear **Prefer TextST for SRT subtitles** to use graphics subtitles on players with limited text support. Under **Settings → Blu-ray DIY → SRT to ASS style**, edit the sample text to preview fonts, colors, placement and margins. These settings only apply to SRT rendered as PGS. TextST and existing ASS or SSA styles are unaffected.
- **Font checks** cover styles used in dialogue, inline `\fn` overrides and the font used to render SRT as PGS. Preflight and the prompt before writing show one row per missing font on each volume, with the number of subtitle files, total cues and styles. Each file counts once even if multiple playlists use it. Before conversion, you can copy the report, continue with substitute fonts, or cancel and set **Settings → Blu-ray DIY → Extra ASS font folder**. A font may still lack individual glyphs.
- **ASS and SSA** are rendered to PGS in parallel with libass. The application assigns workers according to the available CPU cores and logs the worker count. The animation step defaults to 1 frame. If animated effects exceed the clip's available bandwidth, try 4 frames. This reduces the animation update rate.
- **SUP** uses existing graphics. Its canvas must match the target subtitle canvas. Pictures crossing a clip boundary reappear at the start of the next clip. UHD uses a 1920×1080 subtitle canvas.

Replacement and deletion require an identifiable track in every PlayItem. One PG slot can use different PIDs across clips. One PID can have different PG numbers across playlists. When another playlist needs the original track, replacement uses a new PID and deletion removes only the selected reference from the shared clip.

Each playlist supports one TextST track. An isolated preloaded TextST clip on the last SubPath can be replaced with SRT or deleted. Its original clip remains while any playlist still references it. Further additions use PGS when TextST is already in use. Writing is unavailable for PiP, still frames, unsupported SubPaths and interleaved 3D discs. PGS writing also excludes multi-angle playlists and repeated main clips.

### BD-J playlist links and track selection

[A report on Disney discs with alternate cuts](https://cnlang.org/thread-50433-1-126.html) describes players freezing when a new subtitle is selected. Some BD-J applications switch playlists with the audio language and keep their own subtitle table. The menu may fail to find a newly added track beyond the end of that table.

The application identifies a specific US UHD edition of *Zootopia* by its menu file fingerprint. Checking or unchecking any playlist from `00800` through `00803` selects or clears all four. They share subtitles trimmed to each cut. The ending of `00800` is 12.012 seconds shorter. Playlist `00004` shares video but is excluded from this group.

In-place replacement retains the original menu selection. When the table needs to change, the application updates the BD-J program in the output copy, signs it with a newly issued certificate and updates the backups. Private keys stay in memory. Other menu versions are copied unchanged. Check subtitles, pop-up menus and audio switching on the intended player, especially for hardware playback.

## Audio DIY

**Disc audio track** shows primary audio slots in the playlist. A1 and A2 describe playback order. A PID identifies a physical stream in a clip, including hidden streams. A track can occupy different slots in playlists sharing a clip. TrueHD and its companion AC-3 on the same PID appear as one track. AC-3 on a separate PID has its own row. The multichannel designation alone cannot distinguish 5.1 from 7.1.

- **Add audio track** assigns a PID automatically, preferring one number across the target clips. Use **Add to all timelines** to match files across volumes. **Copy as new track** copies the files, offsets and language for independent editing.
- **Replace** assigns a new PID where another playlist needs the original stream. **Delete** must leave at least one primary audio track. Only streams with no remaining references are removed from a clip. A primary audio slot can use different PIDs across clips. Tracks sharing a PID with another slot or carrying the program clock remain protected.
- Drag a row or its number to change the **Output track** order. Order-only edits preserve the media files byte for byte. Player and menu preferences can override the first track.
- Audio editing is unavailable for recognized BD-J audio links, primary audio selection restrictions, multiple angles, repeated clips and picture-in-picture dependencies. Check **Status** for the reason.

### File matching and listening

Use **By playlist** for one continuous audio file or **By episode** for separate files. A file can span several PlayItems. The start time of each complete audio frame determines its destination clip. Each clip needs frames from exactly one file. If two episodes share a clip, use one continuous file for the playlist.

**Match audio folder** sorts filenames in natural numeric order and fills rows in table order. The counts must match. For multiple volumes you can also select a parent folder containing one audio subfolder per volume and no audio files at the top level. Subfolders in natural filename order correspond to volumes in table order. Check the files, tracks and timing, particularly for repeated episode numbers or different cuts.

| Column | Meaning |
| --- | --- |
| Audio file, External audio track | Select 48 kHz AC-3 or big-endian DTS core as an elementary stream or a track in MKV or MKA. Choose the stream number for multi-track containers. All episodes on one output track must use the same codec and channel layout. |
| Audio language | Three-letter output code shared across episodes on the same track and timeline. |
| Offset (ms) | Positive values delay the audio. Negative values advance it. Container audio retains the offset from the source video, with the manual adjustment applied once. Hover to see both offsets. Select a row to copy its offset to all matched rows in this table. |
| End difference | Estimated adjusted audio end minus the interval end. Positive values indicate overrun, negative values indicate an early end, and a dash indicates an unknown duration. |
| Disc audio track, Listen | Select a reference track and a point near the beginning, middle or end. Click **Listen** and press F8 in mpv to switch between disc and external audio. Use **Listen to disc audio** to check the source alone. |

The writer copies whole compressed frames whose start times fall inside the interval. An early ending leaves a gap without added silence. For example, each AC-3 frame lasts 32 ms. Advancing the track by 125 ms places four frame starts before the interval and the next one at 3 ms. Different episode delays can cause a short gap or timestamp warning during continuous playback. Check the input if the track contains timestamp jumps, format changes or damaged frames.

## Blu-ray player compatibility

**Blu-ray player compatibility** is enabled by default. Change the default under Blu-ray DIY settings. The active setting applies to both preflight and writing. Disc profiles limit the transport rate to 48 Mbit/s for regular Blu-ray and 109 or 127.9 Mbit/s for UHD. For software playback, if animated effects exceed the available bandwidth, try clearing the checkbox to retain per-frame animation. This requires a build of [Haruite/tsMuxer](https://github.com/Haruite/tsMuxer) with `--clip-profile=software`. It allows up to 256 Mbit/s while retaining clock, decode deadline, payload and subtitle mapping checks. The result can exceed hardware player limits.

## External tracks and menu checks

After matching files, click **Run DIY preflight**. External files and their playback intervals are checked before the full clip checks. Starting a write directly runs the same checks. Successful checks are reused for unchanged inputs.

- The selected external audio stream is decoded. Damaged frames block writing. If audio ends more than 32 ms early, the warning shows the shortfall. The track keeps its actual length.
- SUP checks cover the canvas, windows, bitmap size and placement, palette references and run-length coding. A frame rate mismatch calls for a sync check. If no subtitles fall within the assigned interval, adjust the file or offset.
- After deleting, replacing or reordering a track, look under **Preflight** for affected slots. For example, after deleting A1 a menu command for A1 plays the former A2. The table lists known HDMV titles, menu pages and buttons, plus related versions such as audio description and commentary. A question mark indicates an uncertain target. Verify unresolved mappings and dynamic BD-J selections on a player.

## Output and playback checks

Set the folder name in **Settings → Filenames → DIY output folder**. The default is `{folder}_DIY`. After choosing **Select parent folder**, you can edit the full path. Use a new folder outside the source disc. Choose **BDMV folder** or **ISO image** under **Output format**. Folder output keeps BDMV and the original CERTIFICATE directory. The image uses the volume folder name and resides inside that folder. ISO-only output still requires space for a temporary disc tree. Preflight estimates peak usage. Rendering and layer padding affect actual size.

Select **View output comparison** or open **Disc preflight → Output comparison** to review playlist digests, slots, languages, codecs, clip PIDs, shared tracks, video hashes, timestamps, backups and sizes. ISO checks compare file sizes, control files and media boundaries. Each volume includes `diy-report.txt` outside BDMV and the image. **Copy comparison** copies the current volume’s report. When enabled, the separate disc error log records errors and source stream warnings.

For multiple discs, the application numbers the selected discs in order and saves each verified disc in its own subfolder immediately. If a disc fails, processing continues without renumbering later discs. The final summary shows success and failure counts and identifies each failed disc and the reason. Canceling stops further work and keeps completed discs. To retry, select only failed or unprocessed discs and choose a new output folder.

Reload the output and use **Play disc in mpv** under **Disc preflight** for each volume, or open a disc in a Blu-ray capable build of [mpv](https://mpv.io/manual/master/#disc-devices) and substitute the actual playlist number. Check early and late cues, episode changes, seeking and menu selection. Menu playback requires support for `bd://menu`. BD-J menus also need Java and the matching libbluray BD-J component.

```sh
mpv --bluray-device="/path/to/Disc_DIY" bd://mpls/00001
mpv --bluray-device="/path/to/Disc_DIY" bd://menu
```

## Reading an ISO

The application uses libudfread to open the image in place. It reads navigation files, clip information and transport data without a mount point or a temporary copy of the disc. The log shows paths such as `film.iso/BDMV/STREAM/00001.m2ts`. These refer to files inside the image. tsMuxeR opens these paths directly for its deep check. If an image and its extracted folder are together, select the entry ending in `.iso` to check the image.

Packages include libudfread. When running from source, leave `LIBUDFREAD_PATH` empty for automatic discovery, or select the shared library in **Settings**. An explicit path takes priority. If the image changes, reload it before checking again.

## Shared clips and automatic PID assignment

Each playlist (MPLS) uses a stream table (STN) to map slots such as A1 and PG2 to a PID in each clip. Versions can share an M2TS and retain distinct track orders. To add a track to another version, check its MPLS under **Disc preflight** and locate its number in the editor.

For example, two versions can use the same subtitle on PID 0x1200. Replacing PG1 in the first version assigns a free PID to the new subtitle. The second version still plays 0x1200. Deleting PG1 in the first version changes only its STN. Deleting both references removes the subtitle data if no other playlist uses it.

The application combines all audio and PGS changes for a clip in one mux. Playlists can share an output stream when the input file, track, language and timing match. Different files, offsets or cut positions can require separate PIDs. Order or reference changes alone leave the media intact. Unedited playlists remain unchanged. Opening a shared M2TS directly may expose extra tracks, so check each version through its MPLS.

Automatic assignment avoids hidden streams, clock and program table PIDs and all remaining references. Standard PGS uses 0x1200–0x121F. UHD clips prefer 0x12A0–0x12BF. When a common PID is unavailable, individual clips can use different numbers. If a clip has no free PID, the message identifies the clip and playlists so you can reduce the track count or adjust the assignments.

## Target playlists

Playlists are initially ordered by the combined duration of distinct main clip windows rounded to seconds, then by stream entry and chapter counts. Replaying the same window in a menu loop does not increase the ranking duration. Confirm the intended edition manually.

| Column | Meaning |
| --- | --- |
| MPLS | Playlist file number. Checkboxes control preflight and track assignment. The highlighted row controls the details below. |
| Independent | Give this MPLS its own settings on a shared timeline. Check the MPLS itself to include it in preflight or writing. |
| Duration | Sum of OUT minus IN across main PlayItems, counting each repeated interval. |
| Chapters | Number of chapter entry marks. |
| PlayItems | Number of playback entries. A clip can appear more than once. |
| Clips | Number of distinct M2TS files on the main path. |
| Shared | Number of those main clips referenced by at least one other playlist. |
| Hidden PIDs | Distinct PIDs present in a main clip's CLPI or PMT and hidden by at least one corresponding PlayItem's STN. |
| Size | Full size of each main clip counted once. For multiple playlists see the combined size above the table. |
| New slot | Next PG number based on the primary subtitle count in each PlayItem. Multiple values within a playlist would give inconsistent numbers when appending. |
| Same timeline | Other playlists with identical main clip IDs, order, STC IDs, angles and IN/OUT times. They may expose different tracks. |
| Features | Flags such as HDR, DV, alternate angles, repeated clips, PID changes, partial tracks and subtitle restrictions. |

Main clip counts include alternate angles. Other clips include separate menu, subtitle and dependent-view files. The full copy estimate sums logical file lengths under BDMV and CERTIFICATE, excluding new tracks and file system overhead. On a 3D image, SSIF and M2TS files can share sectors. This estimate can exceed the image size.

## Structure

### PlayItems

| Column | Meaning |
| --- | --- |
| PI | Zero-based PlayItem number within this playlist. |
| M2TS | Main clip ID. For example, `00002` refers to `STREAM/00002.m2ts`. |
| IN | Start of playback on the source clip clock. |
| OUT | End of playback on the source clip clock. IN and OUT are independent of the cumulative title time. |
| CLPI | Time range of the referenced clock sequence in the clip information file, for checking IN and OUT. |
| STC | System time clock sequence ID referenced by this PlayItem. |
| CC | Connection condition code describing how the item joins the preceding item. |
| Uses | Number of occurrences of this main clip in the current playlist. |
| UO | Combined playlist and PlayItem user operation mask, with recognized restrictions such as audio switching or subtitle toggling. |
| Other MPLS | Other playlist IDs referencing this clip. |
| Angles | Alternate angle clip IDs for this PlayItem. |

### Stream mapping

| Column | Meaning |
| --- | --- |
| STN | Playlist stream category and one-based number. V, A, PG and IG represent primary video, audio, subtitles and menu graphics. SV, SA and SPG are secondary streams. DV refers to Dolby Vision entries. MVC identifies a dependent video view in the stereoscopic stream table. Hidden means the main clip carries the stream but the current PlayItem does not expose it. |
| PID | Hexadecimal packet identifier in the corresponding M2TS. The same logical slot can change PIDs between PlayItems. |
| M2TS | Actual clip carrying this track. A menu can use a separate file. |
| SubPath | SubPath number and type. For instance, `#0 · 3` means interactive graphics SubPath 0 of type 3. Blank means no SubPath reference. |
| MPLS | Codec and language declared by the STN. |
| CLPI | Codec and language declared for this PID in the clip information file. |
| PMT | Codec and language read from the M2TS on this row. A PMT may omit language descriptors. |

For example, video `V1` may come from `00002.m2ts` and menu `IG1` from `00015.m2ts`. Look for `IG1` PID `0x1400` in the latter's PMT. If MPLS and CLPI show `igs jpn` and PMT shows only `igs`, the PMT identifies the menu codec but supplies no language. A dash means that table has no entry for the PID. **PMT unavailable** means the clip's map could not be obtained.

## Preflight and source findings

**Source findings** retains issues across the entire disc at load time. **Preflight** lists the checked playlists, relevant clips, retained tracks and output mappings. STN errors in other playlists sharing the same clips are flagged separately. An unreadable playlist prevents verification of all PID references and blocks writing.

| Column | Meaning |
| --- | --- |
| Level | A Blocker prevents confirming the proposal. A Warning lets verification continue. Review marks an item to inspect, such as a differing BACKUP copy. Passed applies only to the check on that row. |
| MPLS | Playlist involved in the check. Disc-wide or clip-level issues may leave this blank. |
| PI | Affected PlayItem number, starting at zero. |
| Clip | Affected M2TS or CLPI file number. |
| Finding | Check that passed, issue or advisory. |
| Details | Passed clips show stream count and file size. Issues may list paths, PIDs, other playlists, clock differences or tool diagnostics. Differences use a 45 kHz clock with 45000 ticks per second. |

After loading, Passed means the PMT and CLPI have matching stream PIDs and codecs. After preflight, the Finding column identifies the check that passed. Clips that finish with a warning count as verified and have a Warning row. Each clip has at most one Passed row. MPLS and PI identify its first occurrence in the checked playlists. Changing the selection or track assignments refreshes the findings from the loaded structures. Run preflight again to see counts for reused checks and clips that need muxing.

- **tsMuxeR deep check** covers standard clips, including alternate angles. A clip may end partway through the last repeat of its PMT. For example, `183/227 B` means 183 of the expected 227 bytes are present. When the fixed header is present and every available byte matches the start of a complete, CRC-checked PMT, this is a warning. The checker continues verifying tracks and entry points. A conflicting map, an incomplete PAT or an interrupted table within the clip still blocks the proposal. If tsMuxeR reports that it stopped at the final program table, update it and repeat the check.
- **TextST stream check** reads the entire standalone subtitle clip, checks packet continuity and PES lengths, and compares the number of dialogs with the style segment.
- **MVC stream check** reads the dependent view, checks packet continuity and PES headers, and verifies the presentation times at the CLPI stereoscopic entry points. During loading, the application compares the SSIF length with the combined view lengths when SSIF files are present. Rebuilding interleaved 3D output remains blocked.

Double-click a finding with location data to jump to a PlayItem or clip reference. The preflight button shows progress for the current clip followed by overall progress weighted by file size. The log records commands, elapsed time, warnings and failures. If the read position is unavailable, elapsed time updates while the clip runs and overall progress advances when the clip finishes.

## Clip references

| Column | Meaning |
| --- | --- |
| Clip | Clip number found in a filename or reference, including clips missing a matching file. |
| Size | Full size of the M2TS file. |
| CLPI | Clock ranges recorded in the clip information file. |
| MPLS | All referencing playlists, including alternate angles and SubPaths. Unreferenced clips may still be menu resources. |
| Reserved PIDs | Known assignments from CLPI, PMT, playlist declarations and clock information. |

Deep checks do not execute HDMV menus or BD-J programs. Testing menu access to new tracks, audio and subtitle synchronization, capacity and mux rates requires the actual inputs and authored output. See [Blu-ray Disc Structure](Blu-ray-Disc-Structure.md).
