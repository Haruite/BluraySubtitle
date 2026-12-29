# BluraySubtitle

English | [简体中文](README.zh-Hans.md)

- **Documentation**
  - [Project wiki](docs/wiki/Home.md)
  - [Mandatory code modification standards](docs/development/code-standards.md)
  - [Media pipeline and tool selection](docs/development/media-pipeline-and-tool-selection.md)
  - [Refactoring history](docs/refactoring/refactoring-history.md)
- **Downloads**
  - [Choose a download](docs/wiki/Packages-and-System-Requirements.md#choose-a-download)
  - [Latest build directory](https://sbx.mysmy.top/tools/BluraySubtitle/)
  - Download packages for versions after 4.7 from [GitHub Releases](https://github.com/Haruite/BluraySubtitle/releases).

BluraySubtitle is a cross-platform GUI for five Blu-ray workflows.

1. **Blu-ray Remux**
2. **Blu-ray Encode**
3. **Blu-ray DIY**
4. **Merge Subtitles**
5. **Add Chapters To MKV**

---

## Features and controls

### Interface and settings

- In **Settings → General → Compare and edit languages**, add a language or edit translations for the interface and [mpv](docs/wiki/Media-Formats-and-Dolby-Vision.md#mpv-interface-language).
- Adjust the theme, window backgrounds, opacity and blur under **Settings → Interface**. Light mode follows the desktop accent color.
- On the same page, set table heights and the number of playlist rows per disc. Drag the handle below a table to resize it or double-click to reset it.
- Open **Documentation** to browse the README, wiki and development guides. Click **Translate** to translate the current page.
- In **Settings → Filenames → Disc text translation**, choose which titles and track names to translate or convert Japanese to romaji.
- Set the default output parent folders for Blu-ray Remux, Encode and Blu-ray DIY under **Settings → General**.
- Open **Tools** to check for updates or create launch shortcuts.
- Editable cells have highlighted borders and tooltips. Double-click a read-only cell for a hint about copying its contents.
- View the application log in its own window. To diagnose disc problems, enable [Save a Blu-ray error log](docs/development/media-pipeline-and-tool-selection.md#blu-ray-error-log) under **Settings → General**.

### Remux controls

- In Blu-ray Remux and Encode, drop folders or ISOs into **Sources and playlists** to create one task per input. For continuous episode numbering across volumes, drop their parent folder.
- Open [Edit task](docs/wiki/Blu-ray-Disc-Structure.md#disc-tasks-and-volume-order) and drag rows or tabs to set the run order. Select a row to switch tasks. Use **Task details** to edit names and paths.
- **Video container** above the output folder applies to all videos in Remux and Encode. The default is MKV. Change it in **Settings → Advanced → Video container**. With MP4 selected, rows that need soft subtitles, extra attachments or another unsupported feature fall back to MKV. Hover over the output filename for the reason. See [MP4 muxing tests](docs/development/media-pipeline-and-tool-selection.md#mp4-muxing-tests).
- [**Multi-edition MKV**](docs/wiki/Media-Formats-and-Dolby-Vision.md#ordered-chapters-and-editions) groups disc versions automatically. Use **Editions…** to adjust the selection. Keep all `.segments.mkv` and `.segments.01.mkv` companion files beside the main MKV.
- **Demux** uses the Remux audio settings. When renaming tracks, preserve the [track information and accompanying text files](docs/wiki/Media-Formats-and-Dolby-Vision.md#demux-and-remuxing).
- **Mux track files** groups tracks with the same output name in one folder into an MKV. Set the delay to 0 for tracks already corrected elsewhere. Choose an output folder outside the input folder.
- Click a disc’s **Title** or **Cover** to edit the title, replace the image or remove the cover. Choose default sources, title language and OCR threshold in **Settings → Disc parsing**.
- Right-click a disc path or playlist name and open **Disc details** to check menu targets, main playlist scores and missing files, or [export PiP and SubPaths](docs/wiki/Blu-ray-Disc-Structure.md#exporting-pip-and-subpaths). Use [Analyze BD-J menu](docs/wiki/Blu-ray-Disc-Structure.md#dynamic-bd-j-menu-analysis) only on trusted discs.
- Reload the disc after changing the player language, country or region under **Settings → Disc parsing → Disc navigation**. Double-click the disc path to open its menu in mpv. With mpv as the MPLS player, click **Play** on an output row to check its range.
- For multi-angle discs, choose an **Angle** in the playlist table. The SP table offers other angles in full or as clips of the differences.
- In **Edit tracks**, choose which tracks to keep and compare stream parameters across clips. Clear all video tracks to [export just audio or subtitles](docs/wiki/Blu-ray-Disc-Structure.md#output-formats-and-filenames). Customize [track names](docs/wiki/Blu-ray-Disc-Structure.md#menus-and-track-names) under **Settings → Filenames**.
- **Automatically trim extra content** removes [recognized silent clips](docs/wiki/Blu-ray-Disc-Structure.md#automatic-episode-trimming) at either end. Use **Adjust time** to review the reasons, preview frames and change cuts.
- Double-click **Subtitle path** to choose a subtitle per episode. Click **×** to clear it. Remux embeds the subtitle. To compress PGS subtitles, enable zlib under **Settings → Advanced → Video container**.
- **Allow partially missing non-video tracks** is off by default. When enabled, failed audio or subtitle clips leave gaps after retries. Missing video or a whole track still fails. See [missing-track handling](docs/development/media-pipeline-and-tool-selection.md#3-track-aligned-remux-fallback).
- **Mux Dolby Vision** converts MEL to profile 8.1 and keeps profile 7 for FEL or unknown enhancement layers. Turning it off excludes the [enhancement layer](docs/wiki/Media-Formats-and-Dolby-Vision.md#profile-81-in-this-project).
- Remux [preserves native 3D (MVC)](docs/wiki/Media-Formats-and-Dolby-Vision.md#blu-ray-3d-and-mvc) by default. Choose **3D Display Mode** in mpv’s context menu. For **MGVC**, only the AVC base layer is exported. Keep the disc for the enhancement data.

### Audio controls

- Remux keeps lossy audio and converts lossless audio to FLAC by default. Clear **Convert lossless audio to FLAC** to keep the original codec, including for standalone audio. DTS:X and TrueHD Atmos retain object metadata by default. See [audio formats and conversion targets](docs/wiki/Media-Formats-and-Dolby-Vision.md#lossless-audio-conversion-decisions).
- Remux and Encode remove silent and duplicate audio tracks by default. Disable either option or adjust compression levels and the AAC encoder under **Settings → Advanced → Audio encoding**.
- AAC defaults to FDK-AAC. Automatic bitrates are 160 kbps for stereo, 384 for 5.1 and 512 for 7.1. Manual rates apply per track. On Windows, **Download qaac** is available in **Encode**. See the [encoder comparison](docs/development/media-pipeline-and-tool-selection.md#aac-lc-speed-and-quality).
- If you plan to encode the Remux output later, enable **Save .audio-gaps.json during Remux** and keep the file beside the output. Converted tracks with gaps require a Matroska container.
- Disc extraction attempts to [repair damaged audio](docs/development/media-pipeline-and-tool-selection.md#audio-repair-and-authored-gaps). Conversion or validation failure keeps the original track. The duration-loss threshold applies only to AAC and Opus and defaults to 1 second. See [audio processing](docs/development/media-pipeline-and-tool-selection.md#audio-processing).

### Blu-ray DIY

- Check the target playlists under **Disc preflight**. Versions with identical timelines share edits by default. Check **Independent** to configure subtitles and audio separately for a version.
- Match files under **Subtitle DIY** and **Audio DIY**. New subtitles default to **By episode**.
- At the bottom of the page, choose the destination folder and output format (BDMV folder or ISO image). After writing, select **View output comparison** to review tracks and menu selections. See the [Blu-ray DIY guide](docs/wiki/Blu-ray-DIY.md).

### Merge subtitles and add chapters

- Use a different suffix for each subtitle version of an episode. Missing episodes leave later [subtitle offsets](docs/wiki/Blu-ray-Disc-Structure.md#subtitle-and-chapter-timing) unchanged.
- The bundled mpv [loads merged subtitles](docs/wiki/Media-Formats-and-Dolby-Vision.md#playing-merged-blu-ray-subtitles) for BDMV folders and Blu-ray ISOs, preferring Simplified Chinese.
- You can add chapters to a BDRip with a [reduced disc](docs/wiki/Blu-ray-Disc-Structure.md#files-to-keep-in-a-reduced-disc-copy). Drop `PLAYLIST` alone if you only need chapter times. Episode ranges exclude the end chapter.
- The default [PBF sidecar](docs/wiki/Media-Formats-and-Dolby-Vision.md#external-and-embedded-mkv-chapters) works with PotPlayer and with mpv using the supplied script. Chapter marks beyond a shorter MKV are omitted. Only the last batch of in-place edits can be undone.

### Encode controls

- In **Encode**, select **Download VS scripts** to install missing VapourSynth scripts and compatibility patches. App updates preserve the scripts in your home directory. `vsmlrt` also requires a separate inference plugin.
- x264 supports 8/10-bit, and x265 supports 8/10/12-bit. Standard SVT-AV1 builds support 8/10-bit. The 12-bit choice appears only when the selected encoder supports it.
- Encode uses all CPU sockets by default. To use a GPU, turn on **Enable GPU encoding** under **Settings → Advanced → Video encoding devices**, select a detected GPU in **Encode**, then assign it to main or SP videos. Videos assigned to different devices can encode concurrently.
- Source CFR/VFR timing and audio/video synchronization are preserved. VPy processing must preserve frame correspondence; [prefix tests](#how-do-i-run-a-short-encode-test) are also supported.
- Built-in presets are read-only. Manage your presets under **Advanced** or edit parameters directly. For CPU encoding, edit the [encoder command](docs/wiki/Video-Encoding-and-VapourSynth.md#cpu-encoder-command) to use aomenc, rav1e or another encoder.
- Each main or SP row can use its own VPy and per-track FLAC, AAC or Opus conversion. Subtitle modes include external, softsub and hardsub.
- With **Demux** input, group tracks by output name and set encoding options per group below the table. Use a destination outside the input folder. Existing files with the same names block the job. See [track names and delays](docs/wiki/Media-Formats-and-Dolby-Vision.md#demux-and-remuxing).
- With **Remux** input, MKV, MP4 and MKA files appear with relative paths. Renaming an output keeps its subfolder. Track, chapter and attachment edits apply only to new outputs. Encode skips existing nonempty files, so choose a new output path to rerun a job.
- **Edit chapters** accepts Matroska XML and OGM text. Use XML to preserve multiple editions, nested chapters and multilingual titles. Replacing an attachment keeps its UID. Leave the UID blank on a new attachment to assign it automatically.
- **Edit tracks** uses the main video as **0 ms**. For other audio and video tracks, a positive **Delay** starts the track later than the main video and a negative value starts it earlier. For subtitles, 0 keeps the original cue times. Clear the field to restore the original value. If a track would start before the beginning of the file, all tracks and chapters move forward together.
- Videos selected in **Edit tracks** are encoded separately and muxed into one file. Dolby Vision enhancement layers follow their base video.
- **3D output** defaults to 2D for MVC sources. With **Side by side** or **Top and bottom**, the selected resolution applies to each eye. The left eye appears on the left or on top.
- Subtitle folders match main videos by episode number when available. Manual choices take priority. You can assign subtitles individually to videos under SPs.
- The generated VPy provides denoise, dehalo, dering, deband, and anti-aliasing strength controls.
- The [AI encode assistant](docs/wiki/AI-Encode-Assistant.md) can use sample frames to design a VPy, recommend encoder settings and check playlists and episode boundaries.
- Automatic getnative can use substantial time and memory. It skips sources taller than 1080 pixels by default. Adjust the [source height limit](docs/wiki/Video-Encoding-and-VapourSynth.md#automatic-getnative) under **Settings → Advanced → Default encode settings**.
- Review automatic cropping visually. Comparison images and frame-check reports are saved under `Compare` and `FrameCheck` in the output folder. Full frame checks may take several times the video's duration.
- For GPU encoding with HDR10+ or Dolby Vision, select HEVC 10-bit. On CPU, use x265 10-bit for Dolby Vision or x265 10/12-bit for HDR10+. Encode continues with the selected format and lists omitted HDR metadata and discarded FEL residuals in the completion report.
- For parameters, filters, preview, and metadata limitations, see [Video Encoding and VapourSynth](docs/wiki/Video-Encoding-and-VapourSynth.md).

### Main outputs and SP

- **Main outputs** are all checked by default. Skipping a row keeps episode numbering, ranges and subtitle assignments. For extras only, click **Deselect all** above the main table and check the SP rows you want.
- Select a [commentary and its matching main output](docs/wiki/Blu-ray-Disc-Structure.md#sp-tracks-and-mpls-hidden-tracks) to include the commentary tracks in the main file. Select the commentary alone to export it separately.
- With [Automatically trim extra content](docs/wiki/Blu-ray-Disc-Structure.md#automatic-episode-trimming) enabled, a verified closing copyright notice with audio becomes a separate SP. Only one copy of a repeated notice is checked by default across volumes of the same series. Turn off automatic trimming to keep it in the episode.
- Under **Settings → Disc parsing → Bonus features (SP)**, choose [categories to select automatically](docs/wiki/Blu-ray-Disc-Structure.md#sp-selection-and-outputs). The minimum duration applies only to unclassified clips and defaults to 30 seconds. Turn off **Recognize bonus content** for faster loading.
- Separate OVAs and bonus episodes appear under SP by default. Turn this option off under **Settings → Disc parsing** to include them in episode numbering.
- Filter **Audio tracks** and **Subtitle tracks** by language, purpose and format, and audio by channel layout. You can keep one track per language. Manual edits take priority.

## Requirements

When running from source, install the tools needed for the features you use.

### Python packages

The application requires Python 3.10 or later. Install these packages to launch the GUI.

```bash
python -m pip install PyQt6 numpy soundfile pycountry
```

Additional packages depend on the features you use.

- The AI encode assistant requires `mcp>=2`. [AI encode assistant setup](docs/wiki/AI-Encode-Assistant.md#connect-an-mcp-client)
- `Pillow` is used for automatic getnative and other image processing.
- For source installations without Desktop setup, run `python tools/install_menu_ocr.py` to enable offline Blu-ray menu OCR. Packaged editions include the models.
- Repairing supported BD-J subtitle tables requires `cryptography`.
- Optionally install `psutil` so automatic getnative can use the available memory when the system cannot report it directly.
- `matplotlib` is needed for plots when a custom VPy uses `muvsfunc.getnative()`.
- Windows and Linux packages use `PyInstaller`.

### External tools

Merging loose subtitles or ZIP files with a BDMV folder requires only the GUI's Python packages above.

| Feature | Tools |
| --- | --- |
| 7z and RAR subtitle archives | 7-Zip on Windows, `bsdtar` from `libarchive-tools` on Linux or system `tar` on macOS and FreeBSD |
| Blu-ray Remux, Mux track files and muxing encoded output | MKVToolNix (`mkvmerge`, `mkvinfo`, `mkvextract`, `mkvpropedit`) |
| MP4 input or output | FFmpeg and ffprobe alongside MKVToolNix |
| Add Chapters To MKV | External chapter files need no MKVToolNix tools. Direct edits require `mkvpropedit`. Keeping existing chapters also requires `mkvextract`. |
| Media inspection, decoding, chapter frame previews and audio conversion | `ffmpeg`, `ffprobe` |
| FLAC or AAC audio conversion | `flac` 1.5.0 or later for FLAC. AAC supports `fdkaac`, qaac on Windows or native FFmpeg 9.1+ |
| Blu-ray Remux, Encode and DIY | `tsMuxeR` from [Haruite/tsMuxer](https://github.com/Haruite/tsMuxer) |
| ISO input for Merge Subtitles, Add Chapters To MKV, Blu-ray Remux, Encode and DIY | [libudfread](https://code.videolan.org/videolan/libudfread) |
| [Dynamic BD-J menu analysis](docs/wiki/Blu-ray-Disc-Structure.md#dynamic-bd-j-menu-analysis) | Java 17 or 21. Desktop setup installs Java by default. |
| Dynamic HDR metadata | `dovi_tool` for Dolby Vision, `hdr10plus_tool` for HDR10+ |
| ASS rendering and DIY text-to-PGS conversion | `libass` |
| Windows package updates | Bundled 7-Zip |

### Encode mode extras

- The VapourSynth runtime and plugins used by your scripts. The default VPy needs BestSource for elementary video from Blu-ray and L-SMASH Works for MKV and M2TS previews.
- `x264`, `x265`, or `SvtAv1EncApp`, depending on which encoder you select.
- `vsedit` for VPy previews.

---

## Quick Start

```bash
python src/main.py
```

- On desktop, you can close the launching terminal. Add `--foreground` to see output in the terminal.
- Where a system tray is available, closing the main window minimizes it to the tray by default and tasks continue. Click the tray icon or launch the same installation again to restore the window. Choose **Exit** to quit. You can disable this behavior under **Settings → General**.

---

## VPy Editing and Preview

- **Edit script** uses the system-associated editor. **Preview script** opens a copy in `vsedit` with the video and subtitle paths filled in. Saved filter edits are applied to the default script when VSEdit closes.
- The default VPy supports comparing processed and source frames. See [VSEdit preview and snapshots](docs/wiki/Video-Encoding-and-VapourSynth.md#previewing-processed-and-source-frames-in-vsedit).
- Prepare interlaced, telecined, and mixed-cadence sources using the [preprocessing instructions](docs/wiki/Video-Encoding-and-VapourSynth.md#interlaced-telecined-and-mixed-cadence-sources).

---

## Repository helper scripts

- Pass a video path to [`src/scripts/getnative_file.py`](src/scripts/getnative_file.py) to print its getnative result and elapsed time in seconds.

---

## Cross-platform support

- Source runs require the [Python dependencies](#python-packages) and external tools for the selected features. The wiki covers [package selection, setup requirements and Docker](docs/wiki/Packages-and-System-Requirements.md) and [native Wayland startup](docs/wiki/Packages-and-System-Requirements.md#starting-under-wayland).
- You can also download a packaged build, which generally runs on more systems than the setup scripts support.

### `setup_windows_environment.ps1` (Windows environment setup)

For the first run, set the current user’s PowerShell execution policy and start setup from the repository root.

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned -Force
.\setup_windows_environment.ps1
```

The script requests administrator permission, asks for the display language, and can be rerun after interruption. Downloads use the configured **Windows system proxy** automatically. Configure it before starting setup if direct access to the download sources is unavailable.

To package the configured runtime environment, run the command for your architecture from the repository root.

- **x64**

  ```powershell
  pyinstaller BluraySubtitle_windows_x64.spec
  ```

- **ARM64**

  ```powershell
  pyinstaller BluraySubtitle_windows_arm64.spec
  ```

### `setup_macos_environment.sh` (macOS environment setup)

Install the Apple Command Line Tools, then run the appropriate command from the repository root.

- Run `./setup_macos_environment.sh` to set up the source environment.
- Run `./setup_macos_environment.sh --mode Build` to build a package for the current architecture.

### `setup_linux_environment.sh` (Linux runtime environment)

Setup uses uv to install the latest stable CPython 3 in a dedicated environment for the application and VapourSynth R79. Run the launch command printed by setup.

Use a regular account with `sudo` access. Running the script directly as `root` is not guaranteed to succeed. Make the script executable before the first run and start it from the repository root.

```bash
chmod +x setup_linux_environment.sh
./setup_linux_environment.sh
```

- See [Linux desktop mpv](docs/wiki/Media-Formats-and-Dolby-Vision.md#linux-desktop-playback-with-mpv) for playback presets and subtitle fonts.
- When run over SSH, `setup_linux_environment.sh` uses **tmux** to display build logs.

### `setup_freebsd_environment.sh` (FreeBSD runtime environment)

On FreeBSD amd64, run `sh setup_freebsd_environment.sh` from the repository root.

---

## Troubleshooting

- **Incorrect episode boundaries or matches**
  - Check the main playlists, estimated episode length and chapter ranges, then verify the episode assigned to each file.
- **Subtitles stay on screen too long**
  - Right-click a text subtitle in the matching table to edit it. Check the lines with the latest end times first.
- **Bonus discs**
  - Keep the disc checked for bonus features. Use [Main outputs and SP](#main-outputs-and-sp) to select what to export. Uncheck the disc to skip it entirely.
- **Preview won’t start**
  - Check the `vsedit` path, the VPy file and its plugins.
- **Linux playback issues**
  - Check the display connection and the selected mpv executable.

---

## FAQ

### How do I run a short encode test?

To test the first few frames, insert a trim before the final two output lines in the VPy script.

```python
res = res.std.Trim(first=0, length=720)
```

Replace `720` with the frame count you need. This trims only video and omits HDR10+. getnative and audio conversion process the full source, and subtitles and chapters keep their original timing. To test dynamic HDR or the entire workflow, use a short MKV with all tracks and dynamic metadata cut together.

### Why does getnative report different native resolutions per episode?

A title can combine footage at different native resolutions. Test a few episodes first. If the results agree, use **auto getnative**. Otherwise, turn it off and choose the resolution and scaling algorithm in VPy or leave them unset.

## Credits

- [tsMuxer](https://github.com/Haruite/tsMuxer)
- [libbluray](https://code.videolan.org/videolan/libbluray)
- [BluRay](https://github.com/lw/BluRay)
- [shinya](https://github.com/shimamura-hougetsu/shinya)
- [ass2bdnxml](https://github.com/Masaiki/ass2bdnxml)
- [BDSup2Sub](https://github.com/mjuhasz/BDSup2Sub)
- [Spp2Pgs](https://github.com/subelf/Spp2Pgs)
- [getnative](https://github.com/Infiziert90/getnative)
- [my-vapoursynth-script](https://github.com/xyx98/my-vapoursynth-script)
- [mpv_PlayKit (mpv-lazy)](https://github.com/hooke007/mpv_PlayKit)
