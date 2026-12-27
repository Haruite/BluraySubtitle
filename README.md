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
- Light mode follows the desktop accent color. Dark and Colorful have their own palettes. Opacity is adjustable on supported desktops.
- Set default table heights and the number of playlist rows per disc in **Settings → Interface**. Drag the handle below a table to resize it, or double-click the handle to restore its default.
- Open **Documentation** to browse the README, wiki and development guides. Click **Translate** to translate the current page.
- In **Settings → Filenames → Disc text translation**, choose which titles and track names to translate or convert Japanese to romaji.
- Set the default output parent folders for Blu-ray Remux, Encode and Blu-ray DIY under **Settings → General**.
- Open **Tools** to check for updates or create launch shortcuts.
- Interactive controls and editable cells have a highlighted border. Hover over an editable cell for a tooltip. Double-click a read-only cell for a message that its contents can only be copied.
- The main window runs independently of the terminal by default. View the application log in the separate log window.
- **Settings → General → Save a Blu-ray error log** is off by default. When enabled, the first error creates `disc-errors-*.log`. Blu-ray Remux, Demux and Encode save it in the output folder. DIY saves it in the parent of the destination folder. Manual preflight does not create a [Blu-ray error log](docs/development/media-pipeline-and-tool-selection.md#blu-ray-error-log).
- Choose background images, opacity and blur for the main and log windows under **Settings → Interface**.

### Remux controls

- **Demux** uses the Remux audio settings. Clear **Convert lossless audio to FLAC** to keep the original lossless tracks. When renaming files, preserve the [track information and accompanying text files](docs/wiki/Media-Formats-and-Dolby-Vision.md#demux-and-remuxing).
- **Mux track files** combines tracks with the same output name in the same folder into one MKV. Set a track's delay to 0 if you already corrected it elsewhere. Keep the output folder outside the input folder.
- In Blu-ray Remux and Encode, click a disc’s **Title** or **Cover** to edit the title, replace the image or choose **No cover**. **Settings → Disc parsing** controls title and cover sources, the preferred title language, the OCR confidence threshold and opening logo trimming. Manual edits take priority.
- Right-click the disc path or a playlist name and choose **Disc details** to check menu destinations, title names, video metadata and missing files.
- **Settings → Disc parsing → Disc navigation** lets you simulate a player’s language, country and region. Reload the disc to apply changes. A matching menu language can select a localized picture version. Track filters remain separate. Disc scanning requires no Java.
- Double-click a disc path or use **Play** in its row to open the disc menu in mpv.
- In **Disc details → Main playlist selection**, compare the menu targets and candidate scores.
- On multi-angle discs, select an **Angle** in the playlist table. The SP table offers other angles in full or as separate clips where the footage changes.
- With mpv selected for MPLS playback, use **Play** on an output row to check its time range.
- Use **Disc details → Export PiP and SubPaths** for picture-in-picture video, secondary audio, subtitles and whole auxiliary clips.
- **Analyze BD-J menu** runs a trusted disc’s application in a separate process and shows the menu overlay and navigation events.
- In **Edit tracks**, select a row to see its stream parameters and menu evidence. For tracks spanning multiple clips, choose a PlayItem to compare them. Customize [track names and automatic labels](docs/wiki/Blu-ray-Disc-Structure.md#menus-and-track-names) in **Settings → Filenames**. Remux and Encode write the selected track names to the output MKV.
- **Allow partially missing non-video tracks** is off by default. When enabled, audio or subtitle clips that still fail after individual retries leave gaps. Missing video or a whole selected track still fails. See [missing-track handling](docs/development/media-pipeline-and-tool-selection.md#3-track-aligned-remux-fallback).
- Disc extraction automatically attempts to [repair damaged audio](docs/development/media-pipeline-and-tool-selection.md#audio-repair-and-authored-gaps). The completion report lists repaired, recovered, silence-padded and unfilled units per affected track. Authored gaps stay in place.
- **Automatically trim extra content** applies to movies and episodes as soon as you toggle it. It removes [recognized silent clips](docs/wiki/Blu-ray-Disc-Structure.md#automatic-episode-trimming) at either end. Use **Adjust time** to review the images and reasons or change the cuts. Time edits update SP coverage and filenames without rescanning the media.
- In Remux and Encode, double-click **Subtitle path** to choose a file per episode. Click **×** to clear it. Remux embeds the subtitle track.
- By default, Remux and Encode skip zlib compression for PGS subtitles to speed up muxing. To reduce file size, enable **Compress PGS subtitles with zlib** under **Settings → Advanced → Matroska muxing**. Batch Remux uses the same setting.
- **Mux Dolby Vision** converts MEL to profile 8.1 and retains profile 7 for FEL or unrecognized enhancement layers; disabling it excludes the enhancement layer. See [Dolby Vision layer handling](docs/wiki/Media-Formats-and-Dolby-Vision.md#profile-81-in-this-project).
- When a 3D disc is detected, Remux enables **Preserve native 3D (MVC)** by default. When playing the disc or a native 3D MKV in mpv from BluraySubtitle, right-click **3D Display Mode** to choose 2D, side by side or top and bottom, or to swap eyes. See [Blu-ray 3D and MVC](docs/wiki/Media-Formats-and-Dolby-Vision.md#blu-ray-3d-and-mvc).
- For discs marked **MGVC**, only the AVC base layer is used. Keep the original disc or ISO if you need the enhancement data.

### Audio controls

- Remux preserves lossy audio and converts lossless audio to FLAC by default. Configure conversion and compression levels under **Advanced**.
- **Convert DTS:X and TrueHD Atmos to FLAC during Remux** starts disabled because FLAC cannot retain object metadata.
- Remux and Encode remove silent and duplicate audio tracks by default. Toggle each check under **Settings → Advanced → Audio encoding**.
- Converted tracks with gaps require a Matroska container.
- Choose **Settings → Advanced → Audio encoding → AAC encoder** for tracks set to AAC. The default is FDK-AAC. Auto targets 160 kbps for stereo, 384 for 5.1 and 512 for 7.1. A manual rate applies to each track. See the [encoder comparison](docs/development/media-pipeline-and-tool-selection.md#aac-lc-speed-and-quality).
- On Windows, select **Download qaac** in **Encode** if qaac is missing. Native AAC requires FFmpeg 9.1 or later with the AAC encoder enabled.
- **Save .audio-gaps.json during Remux** in **Settings → Advanced → Audio encoding** is off by default. If you plan to encode the Remux output later, enable the option and keep the `.audio-gaps.json` file beside the output so Encode can reuse the audio gap information.
- With Blu-ray error logging enabled, checking audio that would otherwise be copied takes extra time. Audio that ends early keeps its actual length without added silence.
- Extraction and decoding losses are reported separately. FLAC must preserve the input PCM sample count in every interval. The configurable duration-loss threshold applies to AAC and Opus only (default 1 second). Conversion or validation failure keeps the entire original track.
- See [audio formats and conversion targets](docs/wiki/Media-Formats-and-Dolby-Vision.md#lossless-audio-conversion-decisions) for format choices, and [media processing](docs/development/media-pipeline-and-tool-selection.md#audio-processing) for cleanup and validation rules.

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
- Built-in presets are read-only. Manage user presets under **Advanced** or edit encoder parameters directly.
- For CPU encoding, edit **Encoder command** to use another encoder such as aomenc or rav1e. [Command examples](docs/wiki/Video-Encoding-and-VapourSynth.md#cpu-encoder-command)
- Each main or SP row can use its own VPy and per-track FLAC, AAC or Opus conversion. Subtitle modes include external, softsub and hardsub.
- With **Demux** input, tracks sharing an output name within a folder form one MKV. Edit names in the track table to regroup files, then set encoding options per output below. Choose a destination outside the input folder. Existing files with the same names block the job. See [track names and delays](docs/wiki/Media-Formats-and-Dolby-Vision.md#demux-and-remuxing).
- With **Remux** input, MKV and MKA files appear with relative paths. Renaming an output keeps its subfolder. Track, chapter and attachment edits apply only to new outputs. Encode skips existing nonempty files, so choose a new output path to rerun a job.
- **Edit chapters** accepts Matroska XML and OGM text. Use XML to preserve multiple editions, nested chapters and multilingual titles. Replacing an attachment keeps its UID. Leave the UID blank on a new attachment to assign it automatically.
- **Edit tracks** uses the main video as **0 ms**. For other audio and video tracks, a positive **Delay** starts the track later than the main video and a negative value starts it earlier. For subtitles, 0 keeps the original cue times. Clear the field to restore the original value. If a track would start before the beginning of the file, all tracks and chapters move forward together.
- In **Edit tracks**, select the videos to encode. Each selected video is encoded separately and muxed into the same output. Dolby Vision enhancement layers follow their base video. Clear all video tracks to process only audio, subtitles and other selected content.
- **3D output** defaults to 2D for MVC sources. With **Side by side** or **Top and bottom**, the selected resolution applies to each eye. The left eye appears on the left or on top.
- Subtitle folders match main videos by episode number when available. Manual choices take priority. You can assign subtitles individually to videos under SPs.
- The generated VPy provides denoise, dehalo, dering, deband, and anti-aliasing strength controls.
- Open **AI encode assistant** to design a VPy and encoder parameters from sample frames, check playlists and episodes, or recommend encoder settings. Select an AI client to start or continue a conversation in the assistant. [AI encode assistant guide](docs/wiki/AI-Encode-Assistant.md)
- Automatic getnative can use substantial time and memory. It skips sources taller than 1080 pixels by default. Adjust the [source height limit](docs/wiki/Video-Encoding-and-VapourSynth.md#automatic-getnative) under **Settings → Advanced → Default encode settings**.
- Review automatic cropping visually. Comparison images and frame-check reports are saved under `Compare` and `FrameCheck` in the output folder. Full frame checks may take several times the video's duration.
- For GPU encoding with HDR10+ or Dolby Vision, select HEVC 10-bit. On CPU, use x265 10-bit for Dolby Vision or x265 10/12-bit for HDR10+. Encode continues with the selected format and lists omitted HDR metadata and discarded FEL residuals in the completion report.
- For parameters, filters, preview, and metadata limitations, see [Video Encoding and VapourSynth](docs/wiki/Video-Encoding-and-VapourSynth.md).

### SP management

- In **Settings → Disc parsing → Bonus features (SP)**, choose which categories to select automatically for Blu-ray Remux and Encode. Recognized items follow their category. Only unclassified clips use the minimum duration, which defaults to 30 seconds.
- **Settings → Disc parsing** lists separate OVAs and bonus episodes under SP by default when they appear alongside regular episodes. Turn this option off to include them in episode numbering.
- **Recognize bonus content** is on by default. Turn it off for faster loading if you prefer to check notices, black screens and still image titles yourself. Menu labels, track filters and still image export remain available.
- Use **Audio tracks** and **Subtitle tracks** to add languages and filter tracks by purpose and format. Audio also supports channel layout. You can keep one track per language. Manual track edits take priority over the filters.
- Review the SP table after selecting main playlists and episode ranges, then adjust the checked rows. To Remux only SPs, deselect all main playlists and keep the desired SP rows selected. Track edits update output names and formats.
- With **Commentary presentations** and **Audio commentary** enabled, matching commentary tracks are automatically added to movies too. See [SP selection, naming, and attachment rules](docs/wiki/Blu-ray-Disc-Structure.md#main-content-and-sp-in-this-project).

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

- On desktop, BluraySubtitle runs in a separate process so you can close the launching terminal. Add `--foreground` when starting it from a terminal to see output there too.
- On desktops with a system tray, closing the main window sends it to the tray by default and lets tasks continue. Click the tray icon or launch the same installation again to restore the window. Choose **Exit** in the main window or the tray icon’s context menu to quit. You can turn this off under **Settings → General → Minimize to the system tray when closing the main window**.

---

## VPy Editing and Preview

- **Edit script** uses the system-associated editor. **Preview script** uses `vsedit`. The default script is generated as `vpy/vpy_<id>.vpy` next to `config.json`. When previewing the default script, VSEdit opens a temporary copy with the row's video and subtitle paths filled in. Saved filter edits are applied to the default script when VSEdit closes.
- The default VPy supports comparing processed and source frames. See [VSEdit preview and snapshots](docs/wiki/Video-Encoding-and-VapourSynth.md#previewing-processed-and-source-frames-in-vsedit).
- Prepare interlaced, telecined, and mixed-cadence sources using the [preprocessing instructions](docs/wiki/Video-Encoding-and-VapourSynth.md#interlaced-telecined-and-mixed-cadence-sources).

---

## Repository helper scripts

- [`src/scripts/batch_remux_movie.py`](src/scripts/batch_remux_movie.py) uses the settings in `config.json` to remux all movie discs under the specified folder. An output directory supplied on the command line overrides the default Remux output directory.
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
  - To output only extras, keep the disc checked and clear all its main playlists. Uncheck the disc to skip it entirely.
- **Preview won’t start**
  - Check the `vsedit` path, the VPy file and its plugins.
- **Linux playback issues**
  - Check the display connection and the selected mpv executable.

---

## FAQ

### How do I run a short encode test?

For a quick video-side smoke test, add a prefix trim before the final two output lines in VPy:

```python
res = res.std.Trim(first=0, length=720)
```

Set `720` to the frame count you need. This trims only video: getnative and audio conversion still process the complete source, and audio, soft subtitles, and chapters remain untrimmed. HDR10+ is omitted, and this is unsuitable for validating a complete Dolby Vision workflow. To test the whole Encode workflow, use a short MKV with video, audio, subtitles, chapters, and dynamic metadata cut together.

### Why does getnative report different native resolutions per episode?

Blu-ray authoring can combine footage at different native resolutions, which makes the source resolution harder to identify. Run a test pass first. If results are similar across episodes, use **auto getnative**. If they vary, turn it off and enter the native resolution and scaling algorithm you want in the VPy, or leave those settings unset.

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
