# BluraySubtitle

[English](README.md) | 简体中文

- **项目文档**
  - [Wiki／媒体概念与开发者指南](docs/wiki/Home.zh-Hans.md)
  - [强制代码修改规范](docs/development/code-standards.zh-Hans.md)
  - [媒体处理方案与工具选型](docs/development/media-pipeline-and-tool-selection.zh-Hans.md)
  - [重构历史](docs/refactoring/refactoring-history.zh-Hans.md)
- **下载**
  - [选择下载文件](docs/wiki/Packages-and-System-Requirements.zh-Hans.md#选择下载文件)
  - [最新构建下载目录](https://sbx.mysmy.top/tools/BluraySubtitle/)
  - [GitHub Releases](https://github.com/Haruite/BluraySubtitle/releases) 提供 4.7 之后各版本的安装包。

BluraySubtitle 是一款跨平台的蓝光处理工具，提供以下五项功能。

1. **原盘 Remux**
2. **原盘压制**
3. **原盘 DIY**
4. **生成合并字幕**
5. **给 MKV 添加章节**

---

## 功能与控制

### 界面与设置

- 在**设置 → 常规 → 对比和编辑语言**中添加语言，或修改程序界面和 [mpv 译文](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#mpv-界面语言)。
- 在**设置 → 界面**中可调整主题、窗口背景、透明度和模糊强度。浅色模式跟随桌面强调色。
- 同一页可设置表格高度和每卷显示的播放列表行数。拖动表格底部调节条改变高度，双击恢复默认值。
- 点击工具栏的**文档**浏览 README、Wiki 和开发文档，点击**翻译**可翻译当前页。
- 在**设置 → 文件命名 → 原盘文字翻译**中可选择要翻译的标题、轨道名等，也可将日语转为罗马音。
- 在**设置 → 常规**中指定原盘 Remux、压制和原盘 DIY 输出的默认上级文件夹。
- 在**工具**页可检查更新或创建启动快捷方式。
- 可编辑的单元格有高亮边框和悬停提示。双击只读单元格可查看复制提示。
- 运行日志可在独立窗口查看。需要排查原盘问题时，在**设置 → 常规**中启用[保存原盘错误日志](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#原盘错误日志)。

### Remux 控制

- 原盘 Remux 和压制支持将多个文件夹或 ISO 一起拖入**原盘与播放列表**，每个输入一个任务。多卷剧集要连续编号时，拖入共同的上级目录。
- 点击[编辑任务](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#原盘任务与卷序)，拖动表格行或标签排序。选中一行切换任务，点击**任务详情**修改名称和路径。
- 输出文件夹上方的**视频封装格式**统一控制原盘 Remux 和压制的视频输出。默认使用 MKV，可在**设置 → 高级 → 视频封装格式**中更改默认值。选择 MP4 后，含软字幕、额外附件等不兼容内容的行会回退到 MKV。将鼠标悬停在输出文件名上可查看原因。详见 [MP4 封装测试](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#mp4-封装测试)。
- [**多版本 MKV**](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#有序章节与多版本) 自动合并原盘中的不同版本，点击**选择版本…**可调整。生成的 `.segments.mkv`、`.segments.01.mkv` 等文件请与主文件放在同一目录。
- **Demux** 沿用 Remux 的音频设置。改名时请保留[轨道信息和配套文本文件](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#demux-与重新封装)。
- **重新封装**将同一目录中输出名相同的轨道合成一个 MKV。已在外部校正延迟的轨道请填 0。输出目录须在输入目录之外。
- 点击每卷的**标题**或**封面**可修改标题、更换或移除封面。默认来源、标题语言和 OCR 阈值在**设置 → 原盘解析**中调整。
- 右键原盘路径或播放列表名称，打开**原盘详情**，可核对菜单跳转、主播放列表评分和缺失文件，或[导出画中画和 SubPath](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#导出画中画和-subpath)。仅对可信原盘使用[分析 BD-J 菜单](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#动态分析-bd-j-菜单)。
- 在**设置 → 原盘解析 → 原盘导航**修改播放器语言、国家和区码后，重新加载原盘。双击原盘路径可用 mpv 打开菜单。MPLS 播放器选用 mpv 时，点击输出行的**播放**可核对实际范围。
- 多角度原盘可在**角度**列切换版本，也可在 SP 表选择其他角度的整版或差异片段。
- 在**编辑轨道**中勾选要保留的轨道，点击轨道行可对比各片段参数。取消勾选全部视频轨道可[单独导出音频或字幕](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#输出格式与文件命名)。可在**设置 → 文件命名**中自定义[轨道名](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#菜单与轨道名称)。
- **自动裁剪多余内容**移除首尾[已识别的静音片段](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#分集自动裁剪)。在**调整时间**中可查看裁剪原因、预览画面和修改切点。
- 双击**字幕路径**为每集选择字幕，点击 **×** 清除。Remux 会内封字幕。需要压缩 PGS 字幕时，在**设置 → 高级 → 视频封装格式**中启用 zlib 压缩。
- **允许非视频轨道部分缺失**默认关闭。开启后，重试仍失败的音频或字幕片段留为空档。视频缺段或整轨缺失仍会失败。详见[缺轨处理](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#3-轨道对齐的-remux-回退)。
- **混流 Dolby Vision** 将 MEL 转为 profile 8.1，FEL 和未知增强层保留 profile 7。关闭时排除[增强层](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#本项目中的-profile-81)。
- 3D 原盘默认[保留原生 MVC](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#蓝光-3d-与-mvc)。在 mpv 右键菜单中可切换 **3D 显示模式**。**MGVC** 仅输出 AVC 基础层，需要增强数据时请保留原盘。

### 音频控制

- Remux 默认将无损音轨转换为 FLAC，保留有损音轨。取消勾选**将无损音轨转换为 FLAC**可保留原始编码，单独导出音轨时也适用。DTS:X 和 TrueHD Atmos 默认保留对象元数据。详见[音频格式与转换目标](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#无损音频转换决策)。
- Remux 和压制默认移除静音轨和重复音轨。在**设置 → 高级 → 音频编码**中可分别关闭，也可调整压缩等级和 AAC 编码器。
- AAC 默认使用 FDK-AAC。自动码率为立体声 160 kbps、5.1 声道 384 kbps、7.1 声道 512 kbps。手动码率按轨道生效。Windows 可在**压制**页下载 qaac。详见[编码器实测](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#aac-lc-编码实测)。
- 如果 Remux 成品还要压制，建议启用 **Remux 时保存 .audio-gaps.json**，并将文件保留在成品旁。带空档的音轨转换后须保存在 Matroska 容器中。
- 原盘提取会尝试[修复受损音频](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#音频修复与编排空档)。转换或校验失败时保留整条原音轨。时长损失阈值仅适用于 AAC 和 Opus，默认 1 秒。详见[音频处理](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#音频处理)。

### 原盘 DIY

- 在**原盘预检**中勾选要编辑的 MPLS。同时间线的版本默认共用配置，勾选**独立配置**可单独设置该版本的字幕和音轨。
- 在**字幕 DIY** 和**音频 DIY** 中匹配文件。新增字幕默认**按分集**匹配。
- 在界面底部选择输出目录和格式（BDMV 目录或 ISO 镜像）。写盘后点击**查看成品对比**核对轨道和菜单选轨。详见[原盘 DIY 使用说明](docs/wiki/Blu-ray-DIY.zh-Hans.md)。

### 合并字幕与添加章节

- 合并字幕时，同一集的不同版本须使用不同后缀。缺集不影响后续集数的[字幕偏移](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#字幕与章节的时间轴)。
- 内置 mpv 播放 BDMV 或蓝光 ISO 时会[自动加载合并字幕](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#原盘合并字幕播放)，优先显示简体中文。
- 给 BDRip 添加章节可用[精简原盘](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#精简原盘应保留哪些文件)。只需要章节时间时，拖入 `PLAYLIST` 即可。分集范围不含结束章节。
- 默认生成 [PBF 外挂章节](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#外挂章节与-mkv-章节)，供 PotPlayer 和装有配套脚本的 mpv 使用。短版 MKV 会截去越界章节。直接编辑时只能撤销最近一批。

### 压制控制

- 首次压制时，点击**下载 VS 脚本**安装缺少的 VapourSynth 脚本及兼容补丁。程序更新会保留用户目录中的脚本。`vsmlrt` 还需要单独安装推理插件。
- x264 支持 8/10-bit，x265 支持 8/10/12-bit。SVT-AV1 标准构建支持 8/10-bit；仅当所选编码器支持时才显示 12-bit 选项。
- 默认使用全部 CPU 插槽压制。要使用 GPU，请在**设置 → 高级 → 视频压制设备设置**开启**启用 GPU 设备压制**，在**压制**区勾选检测到的 GPU，再为正片或 SP 指定设备。不同正片或 SP 分配不同设备时会并行压制。
- 保留来源 CFR／VFR 时间轴和音画同步。VPy 处理须保持帧对应关系，也支持[开头截取测试](#如何快速测试压制不跑完整片)。
- 内置预设只读。可在**高级**中管理用户预设，或直接修改参数。CPU 压制可编辑[压制命令](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#cpu-压制命令)使用 aomenc、rav1e 等编码器。
- 正片和 SP 可逐行指定 VPy，逐轨选择 FLAC、AAC 或 Opus。字幕支持外挂、内挂和内嵌。
- 来源选 **Demux** 时，在轨道表按输出名分组，在下方按组设置压制参数。输出目录须在输入目录之外，已有同名文件会阻止启动。详见[轨道命名和延迟](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#demux-与重新封装)。
- 来源选 **Remux** 时，MKV、MP4 和 MKA 按相对路径列出，改名后仍保留子目录。轨道、章节和附件的修改只用于新输出。已有非空输出会跳过，重新压制时请换用新的输出路径。
- **编辑章节**支持导入 Matroska XML 或 OGM 文本。要保留多版本、嵌套章节和多语言标题，请用 XML。替换附件会保留原 UID，新增附件可留空自动分配。
- **编辑轨道**以主视频为 **0 ms**。其他音视频轨的**延迟**填正数表示晚于主视频，负数表示早于主视频。字幕填 0 保留原始出场时间。清空可恢复原始值。若有轨道提前到文件零点之前，所有轨道和章节会一起后移。
- **编辑轨道**中勾选的多个视频会逐轨压制并封装到同一文件。Dolby Vision 增强层跟随基础层。
- MVC 片源的**3D 输出**默认为 2D。选择**左右格式**或**上下格式**时，输出分辨率按单眼设置，左眼在左侧或上方。
- 字幕文件夹优先按集数匹配正片，手动选择优先。Remux 来源下的 SPs 视频可逐行指定字幕。
- 默认 VPy 提供降噪、去光晕、去振铃、去色带和抗锯齿强度设置。
- [AI 压制助手](docs/wiki/AI-Encode-Assistant.zh-Hans.md)可根据抽样画面设计 VPy、推荐压制参数，也可检查主播放列表和分集。
- 自动 getnative 可能消耗较多时间和内存，默认跳过高度超过 1080 像素的源视频。可在**设置 → 高级 → 默认压制设置**中调整 [getnative 源高度上限](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#自动-getnative)。
- 自动裁剪需检查画面；对比图和坏帧报告分别保存在输出目录的 `Compare` 和 `FrameCheck` 中。完整坏帧检测耗时可能为视频时长的数倍。
- GPU 压制保留 HDR10+ 或 Dolby Vision 时选用 10 位 HEVC。CPU 压制可用 x265 10 位保留 Dolby Vision，或用 x265 10／12 位保留 HDR10+。程序按所选格式继续压制，并在完成报告中列出省略的 HDR 元数据和舍弃的 FEL 残差。
- 参数、滤镜、预览和元数据限制见[视频压制与 VapourSynth](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md)。

### 正片输出和 SP

- **正片输出**默认全选。取消勾选保留原集数、范围和字幕匹配。只输出特典时，在正片表上方点**全不选**，再勾选所需 SP。
- 同时勾选[正片和匹配的评论版](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#sp-轨道和被-mpls-隐藏的轨道)时，评论轨道并入正片。只勾选评论版可单独输出。
- 开启[自动裁剪多余内容](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#分集自动裁剪)后，已核实的有声卷尾版权提示会单列为 SP。同一剧集多卷重复时默认勾选一份。关闭自动裁剪可将提示保留在正片中。
- 在**设置 → 原盘解析 → 特典（SP）**中选择[自动勾选的类别](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#sp-选择与输出)。最低时长仅用于未分类片段，默认 30 秒。关闭**特典内容识别**可加快加载。
- 独立的 OVA 和番外篇默认列入 SP。如需计入正片编号，可在**设置 → 原盘解析**中关闭该选项。
- **音频轨道**和**字幕轨道**可按语言、用途和格式筛选，音轨还可按声道布局筛选。可限制每种语言只留一条轨道，手动选轨优先。

## 依赖要求

从源码运行时，按使用的功能安装相应的工具。

### Python 依赖

需要使用 Python 3.10 及以上版本，启动程序界面还需要安装以下 pip 包。

```bash
python -m pip install PyQt6 numpy soundfile pycountry
```

如果有其他功能要求：

- AI 压制助手需要 `mcp>=2`。[AI 压制助手配置](docs/wiki/AI-Encode-Assistant.zh-Hans.md#连接-mcp-客户端)
- `Pillow` 用于自动 getnative 等图像处理。
- 从源码运行且未使用 Desktop 安装脚本时，可运行 `python tools/install_menu_ocr.py` 启用离线蓝光菜单 OCR。发布包已包含模型。
- 修复受支持的 BD-J 字幕选轨表需要 `cryptography`。
- 系统无法直接报告可用内存时，可以安装 `psutil`，让自动 getnative 按可用内存设置并发数。
- 自定义 VPy 调用 `muvsfunc.getnative()` 绘图时需要 `matplotlib`。
- Windows 和 Linux 打包使用 `PyInstaller`。

### 外部工具

使用 BDMV 目录合并单独的字幕文件或 ZIP 内的字幕只需上述界面依赖。

| 功能 | 工具 |
| --- | --- |
| 7z 和 RAR 字幕压缩包 | Windows 使用 7-Zip，Linux 使用 `libarchive-tools` 提供的 `bsdtar`，macOS 和 FreeBSD 使用系统 `tar` |
| 原盘 Remux、重新封装和压制封装 | MKVToolNix（`mkvmerge`、`mkvinfo`、`mkvextract`、`mkvpropedit`） |
| MP4 输入或输出 | MKVToolNix、FFmpeg 和 ffprobe |
| 给 MKV 添加章节 | 生成外挂文件无需 MKVToolNix。直接编辑需要 `mkvpropedit`，保留原有章节还需 `mkvextract`。 |
| 媒体检测、解码、章节画面预览和音频转换 | `ffmpeg`、`ffprobe` |
| FLAC 或 AAC 音轨转换 | FLAC 使用 `flac` 1.5.0 及以上版本。AAC 可选 `fdkaac`、Windows 上的 qaac 或 FFmpeg 9.1 及以上版本的原生编码器 |
| 原盘 Remux、压制和 DIY | [Haruite/tsMuxer](https://github.com/Haruite/tsMuxer) 的 `tsMuxeR` |
| 读取 ISO 镜像（合并字幕、添加章节、原盘 Remux、压制和 DIY） | [libudfread](https://code.videolan.org/videolan/libudfread) |
| [动态分析 BD-J 菜单](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#动态分析-bd-j-菜单) | Java 17 或 21。Desktop 安装脚本默认安装 Java。 |
| 动态 HDR 元数据 | Dolby Vision 用 `dovi_tool`，HDR10+ 用 `hdr10plus_tool` |
| ASS 字幕渲染、原盘 DIY 文本转 PGS | `libass` |
| Windows 打包版自动更新 | 随包提供的 7-Zip |

### 压制模式额外依赖

- VapourSynth 运行时和脚本使用的插件。默认 VPy 读取原盘裸流需要 BestSource，读取 MKV 和预览 M2TS 需要 L-SMASH Works。
- `x264`、`x265` 或 `SvtAv1EncApp`，按所选编码器安装。
- VPy 预览使用 `vsedit`。

---

## 快速开始

```bash
python src/main.py
```

- 桌面版启动后可关闭终端。要在终端中查看输出，请在启动命令后加上 `--foreground`。
- 支持系统托盘时，关闭主窗口默认会收起到托盘，任务继续运行。点击托盘图标或再次启动同一目录的程序可恢复窗口。要结束程序，请点击**退出**。可在**设置 → 常规**中关闭最小化到托盘。

---

## VPy 编辑与预览

- **编辑脚本**使用系统关联编辑器，**预览脚本**用 `vsedit` 打开已填入片源和字幕路径的副本。关闭 VSEdit 后，已保存的滤镜修改会同步回默认脚本。
- 默认 VPy 可对比处理后画面与原画，操作见 [VSEdit 预览与截图](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#在-vsedit-中对比处理后画面与原画)。
- 隔行、胶转磁和混合 cadence 来源需按[预处理说明](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#隔行胶转磁与混合-cadence-来源)准备。

---

## 仓库辅助脚本

- 向 [`src/scripts/getnative_file.py`](src/scripts/getnative_file.py) 传入视频路径，可查看 getnative 结果和耗时。

---

## 跨平台支持

- 可在具备[所需 Python 依赖](#python-依赖)和相应外部工具的系统上从源码运行。[程序包选型、安装脚本要求和 Docker 用法](docs/wiki/Packages-and-System-Requirements.zh-Hans.md)及[原生 Wayland 启动方式](docs/wiki/Packages-and-System-Requirements.zh-Hans.md#wayland-启动方式)见 Wiki。
- 也可以下载程序包，程序包的适用范围通常比环境配置脚本更广。

### setup_windows_environment.ps1（Windows 环境配置脚本）

首次运行时，先设置当前用户的 PowerShell 执行策略，再从仓库根目录启动脚本。

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned -Force
.\setup_windows_environment.ps1
```

脚本会申请管理员权限、询问显示语言，并支持中断后重新运行。下载时会自动使用已配置的 **Windows 系统代理**。如果无法直连下载源，请先配置系统代理再启动脚本。

完成环境配置后，如果要打包运行环境，在仓库根目录按架构选择一条打包命令运行。

- **x64**

  ```powershell
  pyinstaller BluraySubtitle_windows_x64.spec
  ```

- **ARM64**

  ```powershell
  pyinstaller BluraySubtitle_windows_arm64.spec
  ```

### setup_macos_environment.sh（macOS 环境配置脚本）

安装 Apple 命令行工具后，在仓库根目录运行相应命令。

- 运行 `./setup_macos_environment.sh` 配置源码运行环境。
- 运行 `./setup_macos_environment.sh --mode Build` 为当前架构打包。

### setup_linux_environment.sh（Linux 运行环境脚本）

脚本使用 uv 安装最新稳定版 CPython 3，为程序和 VapourSynth R79 配置独立环境。完成后使用脚本输出的命令启动。

使用具备 `sudo` 权限的普通账户。直接以 `root` 用户运行脚本不保证成功。首次运行前先授予脚本执行权限，再从仓库根目录启动。

```bash
chmod +x setup_linux_environment.sh
./setup_linux_environment.sh
```

- 播放预设和字幕字体见 [Linux 桌面 mpv](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#linux-桌面-mpv-播放)。
- 通过 SSH 运行 `setup_linux_environment.sh` 时，脚本会使用 **tmux** 显示构建日志。

### setup_freebsd_environment.sh（FreeBSD 运行环境脚本）

在 FreeBSD amd64 上从仓库根目录运行 `sh setup_freebsd_environment.sh`。

---

## 常见问题排查

- **分集或匹配错误**
  - 先核对主播放列表、预计单集时长和章节范围，再核对每个文件匹配的集数。
- **字幕显示时间过长**
  - 在字幕匹配表中右键编辑文本字幕，检查结束时间最晚的几行。
- **特典盘**
  - 勾选该卷后，在[正片输出和 SP](#正片输出和-sp) 中选择要导出的内容。要跳过整卷，取消勾选该卷。
- **预览无法启动**
  - 检查 `vsedit` 路径、VPy 文件和插件是否可用。
- **Linux 播放异常**
  - 检查显示连接和选定的 mpv 路径。

---

## FAQ

### 如何快速测试压制，不跑完整片？

可在 VPy 最后两行输出语句前截取开头一段。

```python
res = res.std.Trim(first=0, length=720)
```

`720` 可改成所需帧数。此方法仅截短视频，会省略 HDR10+。getnative 和音频转换仍处理完整来源，字幕和章节也不会截短。测试动态 HDR 或完整流程时，请使用各轨道和动态元数据同步截短的短 MKV。

### 为什么 getnative 获取的每集的原始分辨率不一样？

同一部作品可能混用多种原生分辨率。可先测试几集，结果接近时使用自动 getnative。差异较大时可关闭自动检测，在 VPy 中手动指定分辨率和缩放算法，或留空。

## 鸣谢（Credits）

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
