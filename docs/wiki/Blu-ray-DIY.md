# Blu-ray DIY

English | [简体中文](Blu-ray-DIY.zh-Hans.md)

Blu-ray DIY inspects a BDMV folder or a UDF ISO image and simulates adding one PGS graphics subtitle track to the checked playlists. All checks are read-only. They do not write subtitles, change menus or create an output disc.

## Using the page

1. Choose a BDMV directory or its parent, or click **Select ISO**. You can also drag an image onto the Blu-ray path box. For a folder containing multiple discs or images, use the drop-down list on the **Disc preflight** tab below the folder path to switch discs. Loading checks navigation files, playlists, CLPI and BACKUP copies. It reads the program map table (PMT) near the start of each referenced clip, including external menus and alternate angles.
2. Select a row to inspect it. Check the playlists to verify together. Changing the selection or subtitle PID immediately updates the candidate PID, shared references and findings using the loaded information.
3. Click **Run DIY preflight** below the target playlists. The application reads the full main clips, alternate angles and SubPaths referenced by the checked playlists. Each file is checked once. You can browse the lower tables, view the log or click the preflight button again to cancel. The bottom button is reserved for the main task.
4. Open **Preflight** and use **Copy report** to keep the summary, table data and track mappings for the checked playlists. After a deep check the report includes the hashes and diagnostics returned by each checker. Reload the disc if its contents have changed.

## Reading an ISO

The application uses libudfread to open the image in place. It reads navigation files, clip information and transport data without a mount point or a temporary copy of the disc. The log shows paths such as `film.iso/BDMV/STREAM/00001.m2ts`. These refer to files inside the image. tsMuxeR opens these paths directly for its deep check. If an image and its extracted folder are together, select the entry ending in `.iso` to check the image.

Packages include libudfread. When running from source, leave `LIBUDFREAD_PATH` empty for automatic discovery, or select the shared library in **Settings**. An explicit path takes priority. If the image changes, reload it before checking again.

## New subtitle PID

A packet identifier (PID) distinguishes packets in a transport stream. Video, audio, subtitles and menu graphics in one M2TS each have a PID. Blu-ray uses PGS for graphics subtitles and IG for interactive menus.

**Usually you can leave this field blank.** The application looks for a PID free in every main clip that would receive the new subtitle. This includes all alternative angles. It avoids hidden streams, program map and clock PIDs, and references from other playlists sharing those clips. A separate menu clip is checked without assigning the new subtitle to it.

For example, suppose the main clip has a `PG1` track on `0x1200` and a second playlist declares `0x1201` in that same clip. If all other main clips allow `0x1202`, the new subtitle can use that PID while appearing as the second subtitle (`PG2`) in the current playlist. For an explicit PID, enter a hexadecimal value such as `1202` or `0x1202`. The standard range is `0x1200–0x121F`. When all main clips are UHD, the application prefers `0x12A0–0x12BF`.

A TextST subtitle can take a PG slot while using a different file and PID. Several such subtitles may use the same PID in separate clips. The next PG number and the available PGS PIDs answer different questions. If all 32 standard PGS PIDs are in use on a regular Blu-ray, typing an occupied PID cannot add a track.

## Target playlists

Playlists are initially ordered by the combined duration of distinct main clip windows rounded to seconds, then by stream entry and chapter counts. Replaying the same window in a menu loop does not increase the ranking duration. Confirm the intended edition manually.

| Column | Meaning |
| --- | --- |
| MPLS | Playlist file number. Checkboxes control the preflight scope. The highlighted row controls the details below. |
| Duration | Sum of OUT minus IN across main PlayItems, counting each repeated interval. |
| Chapters | Number of chapter entry marks. |
| PlayItems | Number of playback entries. A clip can appear more than once. |
| Clips | Number of distinct M2TS files on the main path. |
| Shared | Number of those main clips referenced by at least one other playlist. |
| Hidden PIDs | Distinct PIDs present in a main clip's CLPI or PMT and hidden by at least one corresponding PlayItem's STN. |
| Size | Full size of each main clip counted once. For multiple playlists see the combined size above the table. |
| New slot | Next PG number based on the primary subtitle count in each PlayItem. Multiple values within a playlist would give inconsistent numbers when appending. |
| Same timeline | Other playlists with identical main clip IDs, order and IN/OUT times. They may expose different tracks. |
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
