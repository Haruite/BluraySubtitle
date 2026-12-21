# Interface Guide and Examples

English | [简体中文](Interface-Guide.zh-Hans.md)

> These sample-disc screenshots illustrate the controls; layout and defaults can vary by version. Follow the current interface.

## Main-window content areas

The top settings bar and bottom execution button stay fixed. Use the page scrollbar to move between tables. Each table has its own scrollbars. Drag a column boundary to resize the column or the handle below a table to change its height.

The *Witch Craft Works* example selects the first two discs for 12 TV episodes and leaves the bonus disc for separate processing. Check the estimated episode boundaries against the content: here EP05 and EP11 end at Chapter 31, which also becomes the start of the following episode. The SP table shows short clips and `igs_menu` entries; interactive menu graphics cannot become ordinary Matroska subtitle tracks.

[![Witch Craft Works joined-disc interface](https://sbx.mysmy.top/pictures/interface-20260910-joined-disc-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-joined-disc-en.jpg)

## Interface scale

**Settings → General → UI scale** follows the system by default. Percentages from **62.5%** to **200%** multiply the system scale for text, controls, tables, and dialogs. Save or apply the change, then choose **Restart now** or **Later**. If a task is running, the new scale takes effect on the next launch. Title bars drawn by the desktop use its scaling settings.

## Window backgrounds

Choose images for the main and log windows under **Settings → Paths**. Adjust image opacity and blur under **Settings → General**. Each image is cropped from the center to fill its window. Clear the image path to restore the default background.

## Application log

Enable **Settings → General → Save log to file** to keep output in `logs/` beside `config.json`. The line limit applies to the viewer and its buffer. In the log window, **Ctrl+F** focuses search. Finding a match pauses scrolling. Turn **Auto-scroll to end** back on to follow new output.

On Linux desktops using X11 or XWayland, select the separate log icon on the taskbar to restore the log window.

## Updates and launch shortcuts

In all packaged editions, you can choose a verified version under **Settings → Tools → Check for updates**. The application restarts automatically after installation and keeps external-tool settings, application preferences, and saved logs. If the new program fails to start, the updater restores the previous version. If your Linux desktop blocks a new desktop shortcut, mark the launcher as trusted.

## Disc selection and order

Use the checkbox beside each disc path to choose which volumes to process. Drag a path row before or after another row to set the disc order; clicking a column heading sorts the rows by that column. Unchecked discs remain visible, but their main outputs and SP are excluded.

The **Disc type** column shows the detected type. You can switch an individual disc to series or movie mode. The default in **Settings → General** applies when loading a disc.

Changing the disc selection or order regenerates the output tables. Disc numbers refer to source rows, including unchecked rows. Episode numbers follow the selected content. Review filenames, chapter ranges and attached subtitles before starting.

The source table lists MPLS files by filename. When each episode has its own MPLS, the **Prompt** column shows **Disc order** if the menu identifies a playback sequence. Remux and Encode use that sequence to number the selected episodes. Other selections follow in filename order. With all three *Hero Mask* volumes selected, volume two starts with `00021.mpls` as `EP08` and volume three with `00075.mpls` as `EP16`. If you deselect an earlier playlist, a filename you edited stays with its episode.

For supported HDMV menus, the **Prompt** column identifies recaps, clean openings and endings, OVAs, promotional videos and music videos. An OVA can belong to the disc's continuous playback sequence. Check the selection before matching subtitles if you only want the TV episodes.

In Remux and Encode, **Sources and playlists**, **Main outputs** and **Bonus features (SP)** shrink to fit short lists once the discs finish loading. Drag the handle below a table to set its height. Double-click the handle to restore automatic sizing.

Each disc initially shows up to ten MPLS entries. Drag the lower edge of a row number to change that disc's height. Double-click the edge to fit it again.

Hover over **Prompt** to see the original menu text and chapter ranges. **Episode titles** shows the number of titles found on a playlist. In Remux and Encode, hover over an output filename to check the original menu lettering. If the menu image can be matched to a single output, the preview is available even when OCR cannot read the title. Double-click the filename to correct it. The playlist tooltip shows each available OCR confidence score.

**Settings → General → OCR confidence threshold** sets the minimum score for automatic main and SP filenames. The default is **92%**. Enter a value from 50% to 100% with up to two decimal places. A title that scores exactly the threshold qualifies. **Apply** or **Save** updates automatic filenames immediately and preserves manual edits and previews. Titles below the threshold are marked **Uncertain OCR** in the playlist tooltip. The threshold does not change playlist selection or NC episode boundaries.

### Output filenames

**Settings → Filenames** shows an example below each format. Enter a stem without a folder or extension. A single series keeps the output episode number and any episode label read from the menu. Without a matching title, the suggested name includes a suffix such as `_BD_Vol_001-001`. A single movie uses its disc title. Additional cuts on the same disc have numbered suffixes.

A uniquely identified fractional episode keeps its menu number in `{ep}`. The sequence can therefore read `EP18`, `EP18.5`, `EP19`. If the printed numbers around a fractional episode confirm that a series starts later, the prefix follows that numbering. For example, a set starting with episodes 2, 3 and 3.5 continues with episode 4. In `{ep:02d}`, padding applies to the integer part, giving `03.5`. If the menu prints only an episode number, the filename and preview show that label.

Multiple series, multiple movies, or movies and series together use the mixed formats. The default series name drops the `EP` prefix and keeps the menu heading. Standalone SPs use the volume title for series and the first main filename on the same disc for movies. Changing the movie filename updates that prefix. Bonus-only discs do not count as extra works. Manual names take precedence.

Use `{name}` for the suggested main stem, `{disc}` for the volume title, `{title}` for the menu heading, `{mpls}` for the playlist number and `{vol}` for the disc row. For example, `S01E{ep:02d} {name}` pads the episode number to two digits. Use `{index}` for the position within a disc. In SP formats, `{main}` supplies the movie stem or volume title, `{sp}` the suggested SP stem and `{number}` the SP sequence number. The main menu uses the label `Menu`.

The *Spice and Wolf* folder names sort as volume 2, volume 4, DISC 1, and volume 3. The screenshot shows DISC 1 in the third source row before manual reordering. Drag the paths into story order, then check the regenerated episode numbers and filenames. Review each volume's chapter boundaries and SP selection as well.

[![Spice and Wolf multi-volume interface](https://sbx.mysmy.top/pictures/interface-20260910-disc-order-input-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-disc-order-input-en.jpg)

### Mixed disc folders and ISO images

For **Merge Subtitles**, **Blu-ray Remux** and the Blu-ray input in **Encode**, select the parent folder to load extracted discs and UDF images together. For a single image, click **Select ISO** or drag it onto the Blu-ray path box. Each image that loads has its own row. If a volume is missing, click **View Log** to see which paths the scan skipped and why. In this *Fullmetal Alchemist: Brotherhood* example, volume 11 is an ISO and volume 12 is a folder. Check the volume order before matching subtitles.

- The reader opens playlists and clips in place. The path `Disc.iso/BDMV/PLAYLIST/00800.mpls` identifies playlist 00800 inside that image. Remux and Encode pass this path directly to the [Haruite build of tsMuxeR](https://github.com/Haruite/tsMuxer).
- For an image named `Disc.iso`, a single merged subtitle can be named `Disc.en.srt`. If you select several playlists on the image, preview looks for files such as `Disc_00800.en.srt`. If the folder `Disc` and `Disc.iso` would create the same file, select only one copy of the disc.
- Use mpv with Blu-ray support for playlist playback. [Adjust time](#adjust-time) works across clip boundaries. For individual M2TS previews, frame sampling and cropping, the application makes just the requested clip available through a temporary read-only address on `127.0.0.1`. Allow loopback connections for the media tools. Keep the image accessible until the preview or job finishes.

[![Fullmetal Alchemist mixed ISO and directory sources](https://sbx.mysmy.top/pictures/interface-20260910-mixed-iso-subtitles-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-mixed-iso-subtitles-en.jpg)

## Example: two movie versions on one disc

In **Movie mode**, *Black Hawk Down* selects `00501.mpls` and `00503.mpls`, with durations 02:24:18.649 and 02:31:50.601. The output table gives them distinct `_1` and `_2` filenames. The unchecked alternatives `00502.mpls` and `00504.mpls` repeat the respective video timelines but reference different English subtitle PIDs.

[![Black Hawk Down two selected movie versions](https://sbx.mysmy.top/pictures/interface-20260910-movie-two-versions-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-movie-two-versions-en.jpg)

For equal runtimes, check the **Prompt** column for the language of on-screen text or an **Audio description** presentation. **Identical** means the MPLS files match byte for byte. **No pop-up menu** identifies a copy with matching video, audio, subtitles and chapter marks that omits the other playlist's pop-up graphics. **Same timeline** only confirms matching clips, order, time ranges, clocks and angles. The playlists can expose different tracks from those clips.

Hover over any cell in the **Prompt** column, even a blank one, to inspect the playlist. The tooltip shows the video format, chapters, clips, audio and subtitle counts, language codes and matching playlists. Where applicable, it also shows alternate angles, picture-in-picture tracks, repeated clips, still frames, missing tracks in some PlayItems, PID changes and playback restrictions. Language counts use the first known tag for each track. A separate line flags inconsistent tags across PlayItems.

**Disc playback restrictions (UO)** show how many PlayItems restrict a player control. For example, if 2 of 6 restrict angle changes, the player may ignore the angle button during those two items. You can still choose tracks for Remux and Encode.

On this *Zootopia 2* UHD, the first primary audio track is English on all four picture variants. Preview the phone messages around 00:32:00. They appear in English on `00800`, French on `00801`, Spanish on `00803` and Japanese on `00804`. The menu lists `01309` separately for audio description. It uses the same video as `00800` but offers only the English track with spoken descriptions of the action. You can also select that track on `00800` alongside other audio and subtitles. Playlist numbers vary by release.

## Inspecting MPLS chapters, PlayItems, and tracks

Use **View chapters** to select the main content, **View timing** to check M2TS boundaries, and **Edit tracks** to choose which tracks to keep.

### View chapters

**View chapters** lists chapter intervals on the output timeline and their M2TS files. In Remux/Encode, unchecking an interval of a selected main MPLS excludes it from that main output; review the resulting SP rows separately. The chapter dialog for a non-main playlist is read-only. To edit its chapter selection, first select that playlist as a main MPLS.

[![Zootopia 2 chapter view](https://sbx.mysmy.top/pictures/interface-20260910-movie-chapters-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-movie-chapters-en.jpg)

#### Excluding interleaved audio dramas

*ODDTAXI* interleaves TV episodes and audio dramas in each disc's `00000.mpls`. Keep those main playlists and uncheck the drama intervals in **View chapters**:

- Disc 1: Chapters 6, 12, 18, 24, 30, 35, and 41.
- Disc 2: Chapters 5, 11, 17, 22, 28, and 31.

This produces 7 + 6 TV episode ranges. The excluded dramas appear as separate chapter-segment SP rows, where you can decide whether to keep them. The screenshot shows the beginning of disc 1's chapter selection.

[![ODDTAXI audio-drama chapter intervals unchecked](https://sbx.mysmy.top/pictures/interface-20260910-audio-drama-chapters-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-audio-drama-chapters-en.jpg)

### View M2TS time

**View timing** shows each PlayItem’s M2TS file, source interval (`INTime` and `OUTTime` in 45 kHz ticks), duration, and start and end times on the MPLS timeline.

[![Zootopia 2 M2TS time view](https://sbx.mysmy.top/pictures/interface-20260910-movie-playitems-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-movie-playitems-en.jpg)

### Adjust time

Choose **Adjust time** on a main output row. Drag a handle or enter a time measured from the start of the MPLS. Cuts snap to the nearest chapter mark or M2TS boundary by default. You can also enable IDR frames or all keyframes. Video is copied without re-encoding, so non-IDR cuts may lose nearby frames.

Drag the preview strips to inspect the first and last frames kept and their neighbors. Manual cuts override [automatic trimming](Blu-ray-Disc-Structure.md#automatic-episode-trimming). Choose **Reset range** and **Apply** to restore the default range.

### Edit tracks

In **Edit tracks**, check the desired rows and hover over status for per-PlayItem details. See the [STN model](Blu-ray-Disc-Structure.md#stn-table) for logical-track identity and format restrictions.

Hover over a labeled logical track to check how it was identified. **Audio description** indicates a menu-identified track or a match across all source clips and audio PIDs on the disc. **Likely audio commentary** indicates a separate playlist that reuses an episode's video and chapter marks with a different track in the same language. Preview that playlist to confirm. These labels leave the selection up to you.

In the *Zootopia 2* example, audio and subtitle status directly shows `eng → zho → eng`, while the tooltip lists the language and PID for each group of PlayItems. A language change is informational and does not split one logical track into several tracks.

[![Zootopia 2 Edit tracks dialog](https://sbx.mysmy.top/pictures/interface-20260910-movie-tracks-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-movie-tracks-en.jpg)

The *Avatar: The Way of Water* `00150.mpls` audio row marked **Missing in some clips** does not cover every PlayItem. Actual M2TS omissions are subject to the [partial-missing option](../../README.md#remux-controls).

[![Avatar: The Way of Water track missing in some clips](https://sbx.mysmy.top/pictures/interface-20260910-missing-track-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-missing-track-en.jpg)

## Example: avoiding Remux growth from duplicated clips

Some menus switch credits on and off for one episode. On *WIND BREAKER* season 2 volume 2, both `00001.mpls` and `00002.mpls` contain episodes 16 and 17. The **Prompt** column identifies the regular and NC (creditless) versions of episode 17. The default series selection retains both regular episodes. The SP row takes only the `00003.m2ts` interval beginning at chapter 8 of the other playlist, excluding the shared episode 16 and trailing copyright card. The NC version does not consume an episode number. Check the SP row to keep it.

Selecting only the NC playlist as main moves the corresponding regular episode into the SP table. Selecting both playlists as mains lists both sets of episodes. If no single-episode variant is identified, use the following manual chapter selection method.

*Hana-Kimi* contains 12 regular episodes plus three Non Credit (NC) editions, one on each of the first three volumes. Some MPLS content overlaps. Remuxing every playlist as independent content writes the same physical clips into several outputs, so the combined output size can exceed the disc's unique stored content. This is a typical case covered by the README FAQ question “Why is remux larger than the original disc?”.

On volume 2, both `00000.mpls` and `00001.mpls` cover three episodes. Their references to `00001.m2ts` and `00003.m2ts` duplicate the same content, while `00005.m2ts` is the NC edition corresponding to the episode stored in `00004.m2ts`. Select both playlists as main MPLS entries. Keep all normal chapter intervals in `00000.mpls`:

[![Hana-Kimi volume 2 00000.mpls](https://sbx.mysmy.top/pictures/interface-20260910-hana-regular-chapters-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-hana-regular-chapters-en.jpg)

In `00001.mpls`, uncheck the first 12 duplicated chapter intervals and retain the NC content beginning at Chapter 13. This keeps the three regular episodes and the additional NC edition without writing the repeated episodes twice.

[![Hana-Kimi volume 2 00001.mpls chapter selection](https://sbx.mysmy.top/pictures/interface-20260910-hana-nc-chapters-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-hana-nc-chapters-en.jpg)

The volume-2 output rows now contain three regular episodes and one NC edition. The extra main output also occupies an episode number, so review its filename and subsequent numbering before starting. Check the SP table for any additional overlapping content you do not want to export.

[![Hana-Kimi series Remux interface](https://sbx.mysmy.top/pictures/interface-20260910-hana-outputs-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-hana-outputs-en.jpg)

## Example: why INTime and OUTTime must be honored

On *I Was Reincarnated as the 7th Prince* season 2 volume 1, `00004.mpls` is the NC presentation of episode 1. Its main content comes from the episode's `00002.m2ts`, while `00009.m2ts` and `00010.m2ts` are NC segments. The chapter dialog shows the completed MPLS timeline:

[![Seventh Prince season 2 volume 1 00004.mpls chapters](https://sbx.mysmy.top/pictures/interface-20260910-nc-splice-chapters-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-nc-splice-chapters-en.jpg)

The M2TS time view shows separate ranges from `00002.m2ts` interleaved with `00009.m2ts` and `00010.m2ts`. Copying whole M2TS files while ignoring `INTime` and `OUTTime` would include content that the playlist never references and would not reproduce the authored NC presentation.

[![Seventh Prince season 2 volume 1 00004.mpls PlayItems](https://sbx.mysmy.top/pictures/interface-20260910-nc-splice-playitems-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-nc-splice-playitems-en.jpg)

## Example: a complete matching MPLS supplies another track

On *Re:Zero* season 3 volume 1, `00001.mpls` and the complete-timeline match `00002.mpls` each expose a PCM audio track. The application displays both in one **Edit tracks** dialog and identifies their source MPLS. Both can enter the same main output when their physical M2TS/PID relations do not overlap. The IGS row remains visible but disabled because Matroska cannot represent interactive graphics as an ordinary subtitle track.

[![Re:Zero season 3 volume 1 complete-MPLS track attachment](https://sbx.mysmy.top/pictures/interface-20260910-whole-playlist-tracks-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-whole-playlist-tracks-en.jpg)

See [Blu-ray Disc Structure: SP tracks and MPLS-hidden tracks](Blu-ray-Disc-Structure.md#sp-tracks-and-mpls-hidden-tracks) for the complete rule.

## Example: two commentary providers for one episode

On *Frieren: Beyond Journey's End* season 2 volume 3, `00004.mpls` and `00005.mpls` match the first episode and expose different commentary audio tracks, PIDs 4353 and 4354. With all three volumes selected, both SP rows name the same EP08 output. Each row appends its selected tracks to that episode; open **Edit tracks** on both rows to review them.

[![Frieren two commentary playlists attached to EP08](https://sbx.mysmy.top/pictures/interface-20260910-episode-commentary-providers-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-episode-commentary-providers-en.jpg)

The duration column shows the source playlist duration. A repeating menu can therefore show a much longer time than the clip retained by the menu processing rules; check its PlayItems when reviewing such a row.

## Example: a bonus disc without main episodes

Keep *Sonny Boy*'s BONUS disc checked in the source table, but uncheck its `00035.mpls` main-playlist button. The two TV discs then provide 12 main episodes, and the bonus disc contributes SP outputs.

[![Sonny Boy BONUS disc checked with no main playlist](https://sbx.mysmy.top/pictures/interface-20260910-bonus-disc-no-main-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-bonus-disc-no-main-en.jpg)

The complete 48:52.805 feature becomes `BD_Vol_003_SP06.mkv`, with its existing chapter range. The same table also shows PNG and image-directory outputs for still content. Review their selections and names using the [SP output rules](Blu-ray-Disc-Structure.md#sp-selection-and-outputs).

[![Sonny Boy complete bonus feature and still-image SP outputs](https://sbx.mysmy.top/pictures/interface-20260910-bonus-disc-sp-en.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-bonus-disc-sp-en.jpg)

## Suggested workflow

1. Choose the main MPLS from duration and playback results, not from its number alone.
2. Use **View chapters** to define the movie or episode output ranges.
3. Use **View timing** to check duplicated clips, clip order, and `INTime`/`OUTTime`.
4. Confirm final video, audio, and subtitle choices in **Edit tracks**, and read the tooltip for any exceptional status.
5. Review the SP table last and uncheck duplicated, unwanted, or unnecessary standalone items.
