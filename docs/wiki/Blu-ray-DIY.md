# Blu-ray DIY

English | [简体中文](Blu-ray-DIY.zh-Hans.md)

Blu-ray DIY inspects a BDMV folder or UDF ISO without changing it. You can also add subtitles across multiple volumes and save the discs in a new folder. Original menu files are copied unchanged. New tracks do not add menu buttons or update language labels.

## Using the page

1. Choose a BDMV directory or its parent, or click **Select ISO**. You can also drag an image onto the Blu-ray path box. Switch volumes using the drop-down list inside **Disc preflight**. **Play disc in mpv** starts menu playback for that volume. Changing the volume here leaves the scope of the other tabs unchanged. Loading checks navigation files, playlists, CLPI and BACKUP copies. It reads the program map table (PMT) near the start of each referenced clip, including external menus and alternate angles.
2. Under **Disc preflight**, select a row to inspect it. Check the playlists to verify together. Changing the selection or subtitle PID immediately updates the candidate PID, shared references and findings using the loaded information.
3. Click **Run DIY preflight** below the target playlists. The application reads the full main clips, alternate angles and SubPaths referenced by the checked playlists. Each file is checked once. You can browse the lower tables, view the log or click the preflight button again to cancel. The bottom button is reserved for the main task.
4. Open **Preflight** and use **Copy report** to keep the summary, table data and track mappings for the checked playlists. After a deep check the report includes the hashes and diagnostics returned by each checker. Reload the disc if its contents have changed.
5. To add subtitles, review the chapter ranges under **Disc episodes** if needed. Assign files and a new folder under **Subtitle DIY**. Click **Start Blu-ray DIY** at the bottom. During the same session, the task reuses a successful deep check for a loaded disc if the clip set, compatibility mode and tsMuxeR path still match. Otherwise it runs a new deep check.

## Disc episodes

The upper table uses the disc and playlist controls from Blu-ray Remux. All volumes start checked. Drag a row number or disc path to reorder the volumes, or uncheck a volume to exclude it. The lower table and **Subtitle DIY** follow the checked volumes in this order. MPLS and M2TS numbers are local to each disc. The main playlist buttons and preflight checkboxes stay in sync. Playlists share an episode layout and subtitle assignment when their ordered video clip IDs, STC clock IDs, angles and IN/OUT times match. Each keeps its own audio, existing subtitles and menus. Independent playlists can be processed together. If different timelines share a main clip, such as a full movie and a shorter cut, process them separately.

**Series mode** uses the Blu-ray Remux episode rules. Select or enter the approximate episode length in minutes and confirm it to regroup chapters.

- The start chapter is inclusive and the end chapter is exclusive. For example, `chapter 01` through `chapter 07` covers chapters 1 through 6. Select `ending` for the end of the playlist. Editing a boundary recalculates later episodes in that playlist. Use **View chapters** to restore skipped chapters.
- **Automatically trim extra content** excludes short leading and trailing clips using the [Remux trimming rules](Blu-ray-Disc-Structure.md#automatic-episode-trimming). Manual cuts in **Adjust time** take priority. Episode subtitle assignments use these intervals. The original chapters and video remain unchanged.
- The M2TS column lists clips covered by the current interval. **Play** opens a single file directly or prompts you to choose among multiple files. Use **Preview** under **Subtitle DIY** to check external subtitles and offsets.

**Movie mode** uses a fixed chapter range for the entire playlist and disables automatic trimming. **Play** opens the playlist. Switching back to series mode restores the previous trim preference.

## Subtitle DIY

Use **By playlist** for one subtitle file per distinct video timeline on each disc. In **By episode** mode, each file starts at its episode boundary. Check the row order before choosing **Match subtitle folder**. The application assigns ASS, SSA, SRT and SUP files from that folder in natural filename order, placing episode 2 before 10. A count mismatch leaves the assignments unchanged. You can also select files individually. Review the rows after changing the episode count or switching editions.

| Column | Meaning |
| --- | --- |
| bdmv index | Row number in the upper Disc episodes table. |
| MPLS | Playlists sharing this assignment. The summary shows each PG number and the output format. |
| Episode | Row number in episode mode. |
| Playlist interval | Start and end relative to the entire playlist. Cues are clipped to this range. Files with no cues inside the range produce an error. |
| Subtitle file | Enter a path or use the button to choose an individual file. |
| sub language | Choose a common language or type a three-letter code using the same editable list as Encode. This updates every episode on that track and leaves other volumes unchanged. |
| Offset (ms) | Positive values delay subtitles. A value of `-500` advances them by half a second. |
| No dialogue | Skip this episode, including during folder matching. Each timeline needs at least one subtitle file. |
| Preview | Play this range in mpv with the external subtitle to check timing. Verify final fonts, effects and track selection on the output disc. |

### Choosing a subtitle format

- **SRT** defaults to Blu-ray TextST where possible. It keeps the text and line breaks with a common style. Select a system font under **Settings → Blu-ray DIY → TextST font**. Choose a font covering the required characters that you can copy with the disc. The application embeds that face in AUXDATA and writes UTF-8 dialogues in a separate clip on PID `0x1800`. A SubPath connects this clip to the playlist. Opening only the main M2TS omits the subtitle.
- SRT uses PGS when the video clock jumps between clips, a track mixes file formats or an existing PGS track is replaced. Clear **Prefer TextST for SRT subtitles** to use graphics subtitles on players with limited text support.
- **ASS and SSA** are rendered to PGS in parallel with libass. The application assigns workers according to the available CPU cores and logs the worker count. Set an extra font folder under Blu-ray DIY settings if needed. The animation step defaults to 1 frame. If animated effects exceed the clip's available bandwidth, try 4 frames. This reduces the animation update rate.
- **SUP** uses existing graphics. Its canvas must match the target subtitle canvas. Pictures crossing a clip boundary reappear at the start of the next clip. UHD uses a 1920×1080 subtitle canvas.

Each timeline gets one new track by default. Replacement is offered for a single group of equivalent playlists when every PlayItem has the same in-mux PGS slot and PID and no unchecked playlist references those main clips. Keeping the existing slot can make the track accessible through the original menu. Writing is unavailable for PiP, still frames, unsupported SubPaths and interleaved 3D discs. PGS writing also excludes multi-angle playlists and repeated main clips.

### Blu-ray player compatibility

**Blu-ray player compatibility** is enabled by default. Change the default under Blu-ray DIY settings. The active setting applies to both preflight and writing. Disc profiles limit the transport rate to 48 Mbit/s for regular Blu-ray and 109 or 127.9 Mbit/s for UHD. For software playback, if animated effects exceed the available bandwidth, try clearing the checkbox to retain per-frame animation. This requires a build of [Haruite/tsMuxer](https://github.com/Haruite/tsMuxer) with `--clip-profile=software`. It allows up to 256 Mbit/s while retaining clock, decode deadline, payload and subtitle mapping checks. The result can exceed hardware player limits.

### Output and playback checks

Choose **Select parent folder** and edit the proposed folder name if needed. Use a new folder outside the source disc. Allow space for the full copy and temporary files. The output keeps BDMV and CERTIFICATE, with updated playlists, clip information and backups. For one disc, the folder contains BDMV directly. The application does not create an ISO.

For multiple discs, the application numbers the selected discs in order and saves each verified disc in its own subfolder immediately. If a disc fails, processing continues without renumbering later discs. The final summary shows success and failure counts and identifies each failed disc and the reason. Canceling stops further work and keeps completed discs. To retry, select only failed or unprocessed discs and choose a new output folder.

Reload the output and use **Play disc in mpv** under **Disc preflight** for each volume, or open a disc in a Blu-ray capable build of [mpv](https://mpv.io/manual/master/#disc-devices) and substitute the actual playlist number. Check early and late cues, episode changes, seeking and menu selection. Menu playback requires support for `bd://menu`. BD-J menus also need Java and the matching libbluray BD-J component.

```sh
mpv --bluray-device="/path/to/Disc_DIY" bd://mpls/00001
mpv --bluray-device="/path/to/Disc_DIY" bd://menu
```

## Reading an ISO

The application uses libudfread to open the image in place. It reads navigation files, clip information and transport data without a mount point or a temporary copy of the disc. The log shows paths such as `film.iso/BDMV/STREAM/00001.m2ts`. These refer to files inside the image. tsMuxeR opens these paths directly for its deep check. If an image and its extracted folder are together, select the entry ending in `.iso` to check the image.

Packages include libudfread. When running from source, leave `LIBUDFREAD_PATH` empty for automatic discovery, or select the shared library in **Settings**. An explicit path takes priority. If the image changes, reload it before checking again.

## New subtitle PID

A packet identifier (PID) distinguishes packets in a transport stream. Video, audio, subtitles and menu graphics in one M2TS each have a PID. Blu-ray uses PGS for graphics subtitles and IG for interactive menus.

**Usually you can leave this field blank.** For each distinct video timeline the application looks for one PGS PID free in all its main clips. This includes all alternative angles. It avoids hidden streams, program map and clock PIDs, and references from other playlists sharing those clips. A separate menu clip is checked without assigning the new subtitle to it.

For example, suppose the main clip has a `PG1` track on `0x1200` and a second playlist declares `0x1201` in that same clip. If all other main clips allow `0x1202`, the new subtitle can use that PID while appearing as the second subtitle (`PG2`) in the current playlist. For an explicit PID, enter a hexadecimal value such as `1202` or `0x1202`. The standard range is `0x1200–0x121F`. When all main clips are UHD, the application prefers `0x12A0–0x12BF`.

A TextST subtitle can take a PG slot while using a different file and PID. Several such subtitles may use the same PID in separate clips. The next PG number and the available PGS PIDs answer different questions. If all 32 standard PGS PIDs are in use on a regular Blu-ray, typing an occupied PID cannot add a track.

## Target playlists

Playlists are initially ordered by the combined duration of distinct main clip windows rounded to seconds, then by stream entry and chapter counts. Replaying the same window in a menu loop does not increase the ranking duration. Confirm the intended edition manually.

| Column | Meaning |
| --- | --- |
| MPLS | Playlist file number. Checkboxes control preflight and subtitle assignment. The highlighted row controls the details below. |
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

Main clip counts include alternate angles. Other clips include separate menu, subtitle and dependent-view files. The full copy estimate sums logical file lengths under BDMV and CERTIFICATE, excluding new subtitles and file system overhead. On a 3D image, SSIF and M2TS files can share sectors. This estimate can exceed the image size.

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

**Source findings** retains issues across the entire disc at load time. **Preflight** focuses on the checked playlists, relevant clips and constraints on adding subtitles. STN errors in other playlists sharing the same clips are flagged separately. An unreadable playlist could hide PID references, preventing a recommendation.

| Column | Meaning |
| --- | --- |
| Level | A Blocker prevents confirming the proposal. A Warning lets verification continue. Review marks an item to inspect, such as a differing BACKUP copy. Passed applies only to the check on that row. |
| MPLS | Playlist involved in the check. Disc-wide or clip-level issues may leave this blank. |
| PI | Affected PlayItem number, starting at zero. |
| Clip | Affected M2TS or CLPI file number. |
| Finding | Check that passed, issue or advisory. |
| Details | Passed clips show stream count and file size. Issues may list paths, PIDs, other playlists, clock differences or tool diagnostics. Differences use a 45 kHz clock with 45000 ticks per second. |

After loading, Passed means the PMT and CLPI have matching stream PIDs and codecs. After preflight, the Finding column identifies the check that passed. Clips that finish with a warning count as verified and have a Warning row. Each clip has at most one Passed row. MPLS and PI identify its first occurrence in the checked playlists. Changing the selection or subtitle PID restores the initial check results.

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

Deep checks do not execute HDMV menus or BD-J programs. Testing menu access to a new subtitle, synchronization, capacity and mux rates requires the actual subtitles and authored output. See [Blu-ray Disc Structure](Blu-ray-Disc-Structure.md).
