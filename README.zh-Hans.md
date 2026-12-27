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
- 浅色模式跟随桌面强调色，深色和彩色模式使用各自的配色。支持窗口透明度的桌面还可以调节不透明度。
- 在**设置 → 界面**中设置默认表格高度和每卷播放列表显示行数。拖动表格底部调节条可调整高度，双击可恢复默认高度。
- 点击工具栏的**文档**浏览 README、Wiki 和开发文档，点击**翻译**可翻译当前页。
- 在**设置 → 文件命名 → 原盘文字翻译**中可选择要翻译的标题、轨道名等，也可将日语转为罗马音。
- 在**设置 → 常规**中指定原盘 Remux、压制和原盘 DIY 输出的默认上级文件夹。
- 在**工具**页可检查更新或创建启动快捷方式。
- 所有可以互动的控件、可以编辑的单元格外围有一圈加强线，可编辑单元格悬浮有气泡提示，不可编辑单元格双击提示只可复制。
- 主窗口默认脱离终端运行，运行日志可在独立窗口查看。
- **设置 → 常规 → 保存原盘错误日志**默认关闭。开启后，首次发现错误时才创建 `disc-errors-*.log`。原盘 Remux、Demux 和压制将日志保存在输出目录，DIY 写盘时保存在目标目录的上一级。手动预检不生成[原盘错误日志](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#原盘错误日志)。
- 在**设置 → 界面**中为主窗口和日志窗口分别设置背景图片、不透明度和模糊强度。

### Remux 控制

- **Demux** 沿用 Remux 的音频转换设置。需要原始无损音轨时，请关闭**将无损音轨转换为 FLAC**。改名时保留[轨道信息和配套文本文件](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#demux-与重新封装)。
- **重新封装**会将同一目录下输出文件名相同的轨道合成一个 MKV。已在外部校正延迟的轨道，请将延迟设为 0。输出目录须在输入目录之外。
- 在原盘 Remux 和压制中，点击每卷的**标题**或**封面**，可修改标题、更换图片或选择**无封面**。在**设置 → 原盘解析**中选择标题和封面的来源、标题语言，调整 OCR 置信度阈值和片头发行商标识裁剪选项。手动修改优先。
- 右键点击原盘路径或播放列表名称，选择**原盘详情**可核对菜单跳转、标题、视频元数据和缺失的文件。
- 在**设置 → 原盘解析 → 原盘导航**中可设置模拟播放器的语言、国家和区码，重新加载原盘后生效。有对应画面版本时优先匹配菜单语言，轨道筛选单独设置。扫描无需安装 Java。
- 双击原盘路径或点击同一行的**播放**按钮，可用 mpv 打开原盘菜单。
- 在**原盘详情 → 主播放列表选择**中对照菜单目标和候选评分。
- 多角度原盘可在播放列表的**角度**列切换版本，在 SP 表中勾选其他角度的整版或单独的差异片段。
- MPLS 播放器选用 mpv 时，点击输出行的**播放**可核对实际输出范围。
- 在**原盘详情 → 导出画中画和 SubPath**中可单独保存画中画、副音轨、字幕或完整的辅助片段。
- **分析 BD-J 菜单**会在独立进程中运行可信原盘的应用，显示菜单图层和跳转记录。
- 在**编辑轨道**中点击轨道行可查看参数和菜单识别依据。跨片段的轨道可以切换播放项对比参数。在**设置 → 文件命名**中可以自定义[轨道名和自动添加的文字](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#菜单与轨道名称)。Remux 和压制会把已选轨道的名称写入输出 MKV。
- **允许非视频轨道部分缺失**默认关闭。开启后，逐段重试仍无法提取的音频或字幕片段留为空档。视频缺段或整条已选轨道缺失仍会失败。详见[缺轨处理](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#3-轨道对齐的-remux-回退)。
- 原盘提取会自动尝试[修复受损音频](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#音频修复与编排空档)。完成报告按轨道列出修复、找回原音、补静音和未补齐的数量。原盘编排的空档保持原样。
- **自动裁剪多余内容**对电影和剧集均生效，切换后立即更新输出范围。程序只移除首尾[已识别的静音片段](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#分集自动裁剪)。可在**调整时间**中查看画面、裁剪原因和修改切点。修改时间后会更新 SP 覆盖关系和文件名，无需重新扫描媒体。
- 原盘 Remux 和压制可双击**字幕路径**逐集选字幕，点击 **×** 清除。Remux 将字幕内封为软字幕轨道。
- Remux 和压制默认关闭 PGS 字幕的 zlib 压缩以加快混流。要减小文件体积，可在**设置 → 高级 → Matroska 混流**中勾选**使用 zlib 压缩 PGS 字幕**。批量 Remux 也使用此设置。
- **混流 Dolby Vision**将 MEL 转换为 profile 8.1，FEL 或无法识别的增强层保留 profile 7；关闭时排除增强层。详见 [Dolby Vision 分层处理](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#本项目中的-profile-81)。
- 检测到 3D 原盘后，Remux 默认勾选**保留原生 3D（MVC）**。从程序启动 mpv 播放原盘或原生 3D MKV 时，可在右键菜单的 **3D 显示模式**中切换 2D、左右、上下或交换左右眼。详见[蓝光 3D 与 MVC](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#蓝光-3d-与-mvc)。
- 标有 **MGVC** 的原盘仅使用 AVC 基础层。输出不含增强数据，如需保留请保存原盘。

### 音频控制

- Remux 保留有损音轨，默认将无损音轨转换为 FLAC；转换开关和压缩等级可在**高级**中配置。
- **Remux 时将 DTS:X 和 TrueHD Atmos 转换为 FLAC**默认关闭，因为 FLAC 无法保留对象元数据。
- Remux 和压制默认移除静音轨和重复音轨，可在**设置 → 高级 → 音频编码**中分别开关。
- 带空档的音轨转换后须保存在 Matroska 容器中。
- 选择 AAC 输出时，可在**设置 → 高级 → 音频编码 → AAC 编码器**中更换编码器，默认使用 FDK-AAC。自动码率下，立体声为 160 kbps，5.1 声道为 384 kbps，7.1 声道为 512 kbps。手动码率对每条音轨分别生效。详见[编码器实测](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#aac-lc-编码实测)。
- Windows 缺少 qaac 时，可在**压制**页面点击**下载 qaac**。原生 AAC 要求 FFmpeg 9.1 或更高版本且启用 AAC 编码器。
- **设置 → 高级 → 音频编码**中的 **Remux 时保存 .audio-gaps.json** 默认关闭。如果 Remux 成品要用于后续压制，建议开启，并将 `.audio-gaps.json` 保留在成品旁，供压制时复用音轨间隙检测结果。
- 开启原盘错误日志后，检查原本直接复制的音轨需要额外时间。音轨提前结束时保留实际长度，末尾不补静音。
- 提取和解码时发现的音频损失会单独报告。转换为 FLAC 时，每段的样本数必须与输入 PCM 完全一致。设置中的时长损失回退阈值只适用于 AAC 和 Opus，默认 1 秒。转换或校验失败时保留整条原音轨。
- 格式选择见[音频格式与转换目标](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#无损音频转换决策)，清理和验证规则见[媒体处理流程](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#音频处理)。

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
- 内置预设只读；可在**高级**中管理用户预设，也可直接修改压制参数。
- CPU 压制时，可编辑**压制命令**使用 aomenc、rav1e 等编码器。[命令示例](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#cpu-压制命令)
- 正片和 SP 可逐行指定 VPy，逐轨选择 FLAC、AAC 或 Opus。字幕支持外挂、内挂和内嵌。
- 来源选 **Demux** 时，同一目录内输出名相同的轨道会合并为一个 MKV。可在轨道表改名分组，在下方按组设置压制参数。输出目录须在输入目录之外，已有同名文件会阻止启动。详见[轨道命名和延迟](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#demux-与重新封装)。
- 来源选 **Remux** 时，MKV 和 MKA 按相对路径列出，改名后仍保留子目录。轨道、章节和附件的修改只用于新输出。已有非空输出会跳过，重新压制时请换用新的输出路径。
- **编辑章节**支持导入 Matroska XML 或 OGM 文本。要保留多版本、嵌套章节和多语言标题，请用 XML。替换附件会保留原 UID，新增附件可留空自动分配。
- **编辑轨道**以主视频为 **0 ms**。其他音视频轨的**延迟**填正数表示晚于主视频，负数表示早于主视频。字幕填 0 保留原始出场时间。清空可恢复原始值。若有轨道提前到文件零点之前，所有轨道和章节会一起后移。
- 在**编辑轨道**中勾选要压制的视频。所选视频逐轨压制后封装到同一文件，Dolby Vision 增强层不单独压制。取消全部视频可只处理音频、字幕等内容。
- MVC 片源的**3D 输出**默认为 2D。选择**左右格式**或**上下格式**时，输出分辨率按单眼设置，左眼在左侧或上方。
- 字幕文件夹优先按集数匹配正片，手动选择优先。Remux 来源下的 SPs 视频可逐行指定字幕。
- 默认 VPy 提供降噪、去光晕、去振铃、去色带和抗锯齿强度设置。
- 打开 **AI 压制助手**，可根据抽样画面设计 VPy 和压制参数，检查主播放列表和分集，或推荐压制设置。选择 AI 客户端后，可在助手中开始或继续对话。[AI 压制助手使用说明](docs/wiki/AI-Encode-Assistant.zh-Hans.md)
- 自动 getnative 可能消耗较多时间和内存，默认跳过高度超过 1080 像素的源视频。可在**设置 → 高级 → 默认压制设置**中调整 [getnative 源高度上限](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#自动-getnative)。
- 自动裁剪需检查画面；对比图和坏帧报告分别保存在输出目录的 `Compare` 和 `FrameCheck` 中。完整坏帧检测耗时可能为视频时长的数倍。
- GPU 压制保留 HDR10+ 或 Dolby Vision 时选用 10 位 HEVC。CPU 压制可用 x265 10 位保留 Dolby Vision，或用 x265 10／12 位保留 HDR10+。程序按所选格式继续压制，并在完成报告中列出省略的 HDR 元数据和舍弃的 FEL 残差。
- 参数、滤镜、预览和元数据限制见[视频压制与 VapourSynth](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md)。

### SP 管理

- 在**设置 → 原盘解析 → 特典（SP）**中选择原盘 Remux 和压制时自动勾选的类别。已识别的内容按类别选择，仅未分类片段使用最低时长，默认 30 秒。
- 正片和独立的 OVA、番外篇同盘时，默认将明确标注的番外内容列入 SP。在**设置 → 原盘解析**中关闭此选项，可让这些播放列表参与正片编号。
- **特典内容识别**默认开启。关闭后加载更快，需要自行核对提示画面、黑场和静帧标题。菜单标题、轨道筛选和静帧导出仍可使用。
- 在**音频轨道**和**字幕轨道**中添加需要保留的语言，按用途、格式筛选轨道，音轨还可按声道布局筛选。可选择每种语言只留一条轨道。手动编辑轨道的结果优先。
- 完成主播放列表及分集选择后再检查 SP 表，调整勾选内容。仅 Remux SP 时，取消所有主播放列表，只在 SP 表中保留所需行。编辑轨道会更新输出名称和格式。
- 启用特典中的**评论版**和音频轨道中的**评论音轨**后，电影模式也会自动附加匹配的评论音轨。详见 [SP 选择、命名与附加规则](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#本项目中的正片与-sp)。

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

- 桌面版启动后在独立进程中运行，可以关闭启动它的终端。在终端里给启动命令加上 `--foreground`，即可同时在终端中查看输出。
- 桌面支持系统托盘时，关闭主窗口默认会将它收起到托盘，任务会继续运行。单击托盘图标或从同一目录再次启动程序可恢复主窗口。要退出程序，点击主窗口或托盘图标右键菜单中的 **退出**。可在 **设置 → 常规 → 关闭主窗口时最小化到托盘** 关闭此行为。

---

## VPy 编辑与预览

- **编辑脚本**使用系统关联编辑器，**预览脚本**使用 `vsedit`。默认脚本生成在 `config.json` 旁的 `vpy/vpy_<标识>.vpy`。预览默认脚本时，VSEdit 打开已填入当前行片源和字幕路径的临时副本。关闭 VSEdit 后，已保存的滤镜修改会同步回默认脚本。
- 默认 VPy 可对比处理后画面与原画，操作见 [VSEdit 预览与截图](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#在-vsedit-中对比处理后画面与原画)。
- 隔行、胶转磁和混合 cadence 来源需按[预处理说明](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#隔行胶转磁与混合-cadence-来源)准备。

---

## 仓库辅助脚本

- [`src/scripts/batch_remux_movie.py`](src/scripts/batch_remux_movie.py)：读取 `config.json` 中的设置，批量 Remux 目标文件夹下所有电影原盘。命令中指定的输出目录会覆盖默认的 Remux 输出目录。
- [`src/scripts/getnative_file.py`](src/scripts/getnative_file.py)：运行时传入视频路径，可输出单个视频的 getnative 结果与耗时秒数。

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
  - 只输出特典时，勾选该卷并取消勾选该卷的全部主播放列表。要跳过整卷，取消勾选该卷。
- **预览无法启动**
  - 检查 `vsedit` 路径、VPy 文件和插件是否可用。
- **Linux 播放异常**
  - 检查显示连接和选定的 mpv 路径。

---

## FAQ

### 如何快速测试压制，不跑完整片？

如需快速测试视频侧流程，可在 VPy 最后两行输出语句前截取开头一段：

```python
res = res.std.Trim(first=0, length=720)
```

`720` 可改成所需帧数。此方法仅截短视频，getnative 和音轨转换仍处理完整来源，音轨、软字幕及章节也不会同步截短。HDR10+ 会被省略，也不适合验证完整 Dolby Vision 流程。测试全部压制流程时，请使用视频、音频、字幕、章节和动态元数据已同步截短的短 MKV。

### 为什么 getnative 获取的每集的原始分辨率不一样？

因为有些原盘不止一种原生分辨率，而原盘制作流程中有时候也会加入不同分辨率的素材，导致源分辨率难以分辨。可以先跑一遍测试，如果每集输出的原始分辨率结果基本相同则可以用程序自动的 getnative，否则去掉勾选自动 getnative 选项并编辑 vpy 填入你认为的原始分辨率和缩放算法，或者根本不填。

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
