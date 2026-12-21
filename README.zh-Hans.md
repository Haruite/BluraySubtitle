# BluraySubtitle

[English](README.md) | 简体中文

项目文档：[Wiki／媒体概念与开发者指南](docs/wiki/Home.zh-Hans.md)

开发文档：[强制代码修改规范](docs/development/code-standards.zh-Hans.md) | [媒体处理方案与工具选型](docs/development/media-pipeline-and-tool-selection.zh-Hans.md) | [重构历史](docs/refactoring/refactoring-history.zh-Hans.md)

- [最新构建下载目录](https://sbx.mysmy.top/tools/BluraySubtitle/)
- 版本 4.7 以后，对应版本的安装包会附在 Release 中。[GitHub Releases](https://github.com/Haruite/BluraySubtitle/releases)

[选择下载文件](docs/wiki/Packages-and-System-Requirements.zh-Hans.md#选择下载文件)

BluraySubtitle 是一款跨平台的蓝光处理工具，提供以下五项功能。

1. **原盘 Remux**
2. **原盘压制**
3. **原盘 DIY**
4. **生成合并字幕**
5. **给 MKV 添加章节**

---

## 功能与控制

### 界面与设置

- 界面支持英文和简体中文。浅色模式跟随桌面强调色，深色和彩色模式使用各自的配色。支持窗口透明度的桌面还可以调节不透明度。
- 页面可纵向滚动，拖动表格底部调节条可调整高度。
- 点工具栏的**文档**可浏览 README、Wiki 和开发文档。随程序附带的文档链接会在同一个窗口内跳转。
- **设置**管理常规选项、字体、路径、启动默认值和外部工具。在**工具**页可检查更新或创建启动快捷方式。
- 所有可以互动的控件、可以编辑的单元格外围有一圈加强线，可编辑单元格悬浮有气泡提示，不可编辑单元格双击提示只可复制。
- 主窗口默认脱离终端运行，日志可在独立窗口查看。
- 主窗口和日志窗口都可以设置背景图片和背景图片透明度、模糊度。

### Remux 控制

在**编辑轨道**中选择视频、音频和字幕。程序根据选轨和输出区间自动生成混流命令。

- **允许非视频轨道部分缺失**默认关闭。开启后，逐段重试仍无法提取的音频或字幕片段留为空档。视频缺段或整条已选轨道缺失仍会失败。详见[缺轨处理](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#3-轨道对齐的-remux-回退)。
- **设置 → 常规 → 保存原盘错误日志**默认关闭。开启后，原盘 Remux 和压制会在输出目录生成 `disc-errors-*.log`，检查原本直接复制的音轨需要额外时间。音轨提前结束时保留实际长度，末尾不补静音。详见[原盘错误日志](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#原盘错误日志)。
- 原盘提取会自动尝试[修复受损音频](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#音频修复与编排空档)。完成报告按轨道列出修复、找回原音、补静音和未补齐的数量。原盘编排的空档保持原样。
- **自动裁剪多余内容**按 M2TS 分界点裁剪每集开头和结尾，每端最多 30 秒。请核对[裁剪规则](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#分集自动裁剪)，可在[调整时间](docs/wiki/Interface-Guide.zh-Hans.md#调整时间)中预览并修改切点。
- 所选外挂字幕内封为正片 MKV 的软字幕轨道。
- Remux 和压制默认关闭 PGS 字幕的 zlib 压缩以加快混流。要减小文件体积，可在**设置 → 高级 → Matroska 混流**中勾选**使用 zlib 压缩 PGS 字幕**。批量 Remux 也使用此设置。
- **混流 Dolby Vision**将 MEL 转换为 profile 8.1，FEL 或无法识别的增强层保留 profile 7；关闭时排除增强层。详见 [Dolby Vision 分层处理](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#本项目中的-profile-81)。

### 音频控制

- Remux 保留有损音轨，默认将无损音轨转换为 FLAC；转换开关和压缩等级可在**高级**中配置。
- **Remux 时将 DTS:X 和 TrueHD Atmos 转换为 FLAC**默认关闭，因为 FLAC 无法保留对象元数据。
- Remux 和压制会移除静音及完全重复的音轨，并报告移除结果；独立单轨音频除外。
- 带空档的音轨转换后须保存在 Matroska 容器中。
- 选择 AAC 输出时，可在**设置 → 高级 → 音频编码 → AAC 编码器**中更换编码器，默认使用 FDK-AAC。自动码率下，立体声为 160 kbps，5.1 声道为 384 kbps，7.1 声道为 512 kbps。手动码率对每条音轨分别生效。详见[编码器实测](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#aac-lc-编码实测)。
- Windows 桌面安装脚本会准备 qaac 和 Apple 运行库，发布包使用外部安装的 qaac。需要时可在**外部工具**中指定 `QAAC_PATH`。原生 AAC 要求使用启用了 AAC 编码器的 FFmpeg 9.1 或更高版本。
- **设置 → 高级 → 音频编码**中的 **Remux 时保存 .audio-gaps.json** 默认关闭。如果 Remux 成品要用于后续压制，建议开启，并将 `.audio-gaps.json` 保留在成品旁，供压制时复用音轨间隙检测结果。
- 提取和解码时发现的音频损失会单独报告。转换为 FLAC 时，每段的样本数必须与输入 PCM 完全一致。设置中的时长损失回退阈值只适用于 AAC 和 Opus，默认 1 秒。转换或校验失败时保留整条原音轨。

格式选择见[音频格式与转换目标](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#无损音频转换决策)，清理和验证规则见[媒体处理流程](docs/development/media-pipeline-and-tool-selection.zh-Hans.md#音频处理)。

### 压制控制

- x264 支持 8/10-bit，x265 支持 8/10/12-bit。SVT-AV1 标准构建支持 8/10-bit；仅当所选编码器支持时才显示 12-bit 选项。
- 默认使用全部 CPU 插槽压制。要使用 GPU，请在**设置 → 高级 → 视频压制设备设置**开启**启用 GPU 设备压制**，在**压制**区勾选检测到的 GPU，再为正片或 SP 指定设备。不同正片或 SP 分配不同设备时会并行压制。
- 保留来源 CFR／VFR 时间轴和音画同步。VPy 处理须保持帧对应关系，也支持[开头截取测试](#如何快速测试压制不跑完整片)。
- 内置预设只读；可在**高级**中管理用户预设，也可直接修改压制参数。
- CPU 压制时，可编辑**压制命令**使用 aomenc、rav1e 等编码器。[命令示例](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#cpu-压制命令)
- 每个正片／SP 行可指定 VPy 和逐轨 FLAC/AAC/Opus 转换。字幕支持外挂、内挂和内嵌；Remux 来源还支持编辑章节／附件。
- 字幕文件夹按当前正片行顺序填入字幕，压制前请检查对应关系。
- 默认 VPy 提供降噪、去光晕、去振铃、去色带和抗锯齿强度设置。
- 打开 **AI 压制助手**，可根据抽样画面设计 VPy 和压制参数，检查主播放列表和分集，或推荐压制设置。选择 AI 客户端后，可在助手中开始或继续对话。[AI 压制助手使用说明](docs/wiki/AI-Encode-Assistant.zh-Hans.md)
- 自动 getnative 可能消耗较多时间和内存，并跳过高度超过 1080 像素的源；更高分辨率可用 [getnative 脚本](src/scripts/getnative_file.py)手动分析。
- 自动裁剪需检查画面；对比图和坏帧报告分别保存在输出目录的 `Compare` 和 `FrameCheck` 中。完整坏帧检测耗时可能为视频时长的数倍。
- GPU 压制保留 HDR10+ 或 Dolby Vision 时选用 10 位 HEVC。CPU 压制可用 x265 10 位保留 Dolby Vision，或用 x265 10／12 位保留 HDR10+。程序按所选格式继续压制，并在完成报告中列出省略的 HDR 元数据和舍弃的 FEL 残差。

参数、滤镜、预览和元数据限制见[视频压制与 VapourSynth](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md)。

### SP 管理

**设置 → 常规 → Remux 时保留 SP（特典）**默认勾选。关闭后，在原盘 Remux 和原盘压制中载入原盘时，SP 表的条目默认全部不勾选。
完成主播放列表及分集选择后再检查 SP 表，调整勾选内容。仅 Remux SP 时，取消所有主播放列表，只在 SP 表中保留所需行。编辑轨道会更新输出名称和格式；匹配的评论音轨可以加入正片。详见 [SP 选择、命名与附加规则](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#本项目中的正片与-sp)。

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

使用 BDMV 目录合并字幕只需上述界面依赖。

| 功能 | 工具 |
| --- | --- |
| Remux、压制封装和添加 MKV 章节 | MKVToolNix（`mkvmerge`、`mkvinfo`、`mkvextract`、`mkvpropedit`） |
| 媒体检测、解码和音频转换 | `ffmpeg`、`ffprobe` |
| FLAC 或 AAC 音轨转换 | FLAC 使用 `flac` 1.5.0 及以上版本。AAC 可选 `fdkaac`、Windows 上的 qaac 或 FFmpeg 9.1 及以上版本的原生编码器 |
| 原盘 Remux、压制和 DIY | [Haruite/tsMuxer](https://github.com/Haruite/tsMuxer) 的 `tsMuxeR` |
| 读取 ISO 镜像（合并字幕、原盘 Remux、压制和 DIY） | [libudfread](https://code.videolan.org/videolan/libudfread) |
| 动态 HDR 元数据 | Dolby Vision 用 `dovi_tool`，HDR10+ 用 `hdr10plus_tool` |
| ASS 字幕渲染、原盘 DIY 文本转 PGS | `libass` |
| Windows 打包版自动更新 | 随包提供的 7-Zip |

### 压制模式额外依赖

- VapourSynth 运行时和脚本使用的插件。默认 VPy 读取原盘裸流需要 BestSource，读取 MKV 和预览 M2TS 需要 L-SMASH Works。
- `x264`、`x265` 或 `SvtAv1EncApp`，按所选编码器安装。
- VPy 预览使用 `vsedit`。

> 在**设置 → 外部工具**中修改和检查路径。路径留空时会自动查找已安装的工具。配置保存在 `config.json` 中。

---

## 快速开始

```bash
python src/main.py
```

桌面版启动后在独立进程中运行，可以关闭启动它的终端。在终端里给启动命令加上 `--foreground`，即可同时在终端中查看输出。

桌面支持系统托盘时，关闭主窗口默认会将它收起到托盘，任务会继续运行。单击托盘图标或从同一目录再次启动程序可恢复主窗口。要退出程序，点击主窗口或托盘图标右键菜单中的 **退出**。可在 **设置 → 常规 → 关闭主窗口时最小化到托盘** 关闭此行为。

---

## 各模式使用说明

**生成合并字幕**、**原盘 Remux** 和**原盘压制**都可以加载 BDMV 目录，点击**选择 ISO** 打开单个镜像，或[混合加载同一目录下的原盘与镜像](docs/wiki/Interface-Guide.zh-Hans.md#原盘目录与-iso-混合输入)。镜像只读打开，无需挂载或解压。预览镜像中的播放列表需要支持蓝光的 mpv。

**自动识别**会逐卷判断剧集和电影。可在**原盘类型**列逐卷核对或更正。原盘保持勾选且没有勾选任何主播放列表时，只输出特典。剧集的**预计单集时长**默认为**自动识别**。也可手动输入分钟数（如 `11.2`），按回车重新分集。匹配字幕前请核对[主播放列表和分集顺序](docs/wiki/Blu-ray-Disc-Structure.zh-Hans.md#自动估算主播放列表的方式)。

电影默认输出整条播放列表，可调整起始和结束章节来保留其中一段。混合加载多部作品时，可在**设置 → 文件命名**中调整[文件名格式](docs/wiki/Interface-Guide.zh-Hans.md#输出文件命名)。

## 1）生成合并字幕

典型流程：

1. 加载原盘来源。
2. 加载字幕目录；
3. 检查路径/时长/章节映射；
4. 必要时调整顺序或映射；
5. 执行合并。

注意事项：

- 对不上时先检查 main MPLS；
- 路径顺序错乱时先排序或拖动行；
- 个别字幕时长异常时先修字幕再执行。
- 支持 SRT、ASS、SSA 和 SUP；同一个合并输出不能混用不同字幕格式。
- 每个主播放列表单独合并，字幕保存在原盘目录或 ISO 旁。同一张盘选中多个主播放列表时，文件名会附加播放列表编号。目录来源还会在播放列表旁保存一份。
- 输出路径重名或已有文件时，程序会在写入前停止合并。

## 2）给 MKV 添加章节

典型流程：

1. 加载蓝光章节来源；
2. 加载目标 MKV 目录；
3. 校验 main MPLS；
4. 执行章节写入。

行为说明：

- 蓝光来源可以是完整 BDMV 目录，也可以是只包含播放列表的文件夹，但任需保持原始目录结构。可以在 qBittorrent 下载原盘时只勾选 PLAYLIST 文件夹。
- MKV 按表格顺序与主播放列表的章节匹配，请先检查排列顺序。
- 勾选“直接编辑原文件”时写入源 MKV；否则保存在源目录的 `output` 子目录。
- 章节无法完整匹配或输出已存在时停止写入。

## 3）原盘 Remux

典型流程：

1. 加载原盘来源。
2. （可选）加载字幕目录；
3. 校验主播放列表与章节区间；
4. 在**调整时间**中核对每行的输出范围。
5. 选择输出目录并执行。

请在执行前检查[Remux 设置](#remux-控制)和输出名称。已有或重复输出会中止任务，不覆盖文件。

## 4）原盘压制

典型流程：

1. 选择输入源（原盘 / Remux）；
2. 设置启用的压制设备，为每个视频选择设备，并检查 VPy 和字幕封装；
3. （可选）编辑轨道或一键全选轨道；
4. 使用原盘输入时，选择章节范围，在**调整时间**中核对首尾画面。
5. 执行压制。

原盘输入遇到已有输出时会报错；Remux 输入会跳过已完成的正片／SP、外挂字幕和附带文件，继续剩余任务，可用于中断后恢复压制。空的正片／SP 文件会报错，需先处理。

---

## 5）原盘 DIY

原盘 DIY 可批量新增、替换、删除和排序字幕与主音轨，一次输出到新目录，源盘保持不变。请为选中的各卷预留完整复制和临时文件所需的空间。

1. 选择 BDMV 目录、上级目录或 ISO。**原盘预检**可逐卷查看播放列表并用 mpv 播放原盘。视频时间线相同的列表共用外部文件，部分重叠的列表暂不能一起处理。
2. 在**原盘分集**中勾选各卷、查看轨道。在**字幕 DIY** 和**音频 DIY** 中按播放列表或分集匹配文件，拖动轨道行调整输出顺序。
3. 音频支持 48 kHz AC-3 和 DTS 核心流，可从 MKV、MKA 选轨。每个播放项单独匹配一个文件。试听时按 F8 切换原盘音轨和外部音轨。
4. SRT 优先使用 TextST 文本字幕，在**设置 → 原盘 DIY** 中下拉选择字体。计划用蓝光机播放时，请保持勾选**兼容蓝光机**。
5. 选择源盘以外的新目录，点击**开始原盘 DIY**。也可以先单独**运行 DIY 预检**。

格式选择、共享轨道限制与 BD-J 选轨说明见[原盘 DIY 使用说明](docs/wiki/Blu-ray-DIY.zh-Hans.md)。

---

## VPy 编辑与预览

- **编辑脚本**使用系统关联编辑器，**预览脚本**使用 `vsedit`。默认脚本生成在 `config.json` 旁的 `vpy/vpy_<标识>.vpy`。预览默认脚本时，VSEdit 打开已填入当前行片源和字幕路径的临时副本。关闭 VSEdit 后，已保存的滤镜修改会同步回默认脚本。
- 默认 VPy 可对比处理后画面与原画，操作见 [VSEdit 预览与截图](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#在-vsedit-中对比处理后画面与原画)。
- 隔行、胶转磁和混合 cadence 来源需按[预处理说明](docs/wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#隔行胶转磁与混合-cadence-来源)准备。

---

## 仓库辅助脚本

- [`src/scripts/batch_remux_movie.py`](src/scripts/batch_remux_movie.py)：读取 `config.json` 中的设置，批量 Remux 目标文件夹下所有电影原盘。命令中指定的输出目录会覆盖默认的 Remux 输出目录。
- [`src/scripts/batch_getnative_file.py`](src/scripts/getnative_file.py)：运行时传入视频路径，可输出单个视频的 getnative 结果与耗时秒数。

---

## 跨平台支持

可在具备[所需 Python 依赖](#python-依赖)和相应外部工具的系统上从源码运行。[程序包选型、安装脚本要求和 Docker 用法](docs/wiki/Packages-and-System-Requirements.zh-Hans.md)及[原生 Wayland 启动方式](docs/wiki/Packages-and-System-Requirements.zh-Hans.md#wayland-启动方式)见 Wiki。

也可以下载程序包，程序包的适用范围通常比环境配置脚本更广。

### setup_windows_environment.ps1（Windows 环境配置脚本）

首次运行时，先设置当前用户的 PowerShell 执行策略，再从仓库根目录启动脚本。

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned -Force
.\setup_windows_environment.ps1
```

脚本会申请管理员权限、询问显示语言，并支持中断后重新运行。下载时会自动使用已配置的 **Windows 系统代理**。如果无法直连下载源，请先配置系统代理再启动脚本。

完成环境配置后，如果要打包运行环境，在仓库根目录按架构选择一条打包命令运行。

```powershell
pyinstaller BluraySubtitle_windows_x64.spec
```

```powershell
pyinstaller BluraySubtitle_windows_arm64.spec
```

### setup_macos_environment.sh（macOS 环境配置脚本）

安装 Apple 命令行工具后，在仓库根目录运行 `./setup_macos_environment.sh` 配置源码运行环境。运行 `./setup_macos_environment.sh --mode Build` 可为当前架构打包。

### setup_linux_environment.sh（Linux 运行环境脚本）

脚本使用 uv 安装最新稳定版 CPython 3，为程序和 VapourSynth R79 配置独立环境。完成后使用脚本输出的命令启动。

使用具备 `sudo` 权限的普通账户。直接以 `root` 用户运行脚本不保证成功。首次运行前先授予脚本执行权限，再从仓库根目录启动。

```bash
chmod +x setup_linux_environment.sh
./setup_linux_environment.sh
```

播放预设和字幕字体见 [Linux 桌面 mpv](docs/wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#linux-桌面-mpv-播放)。

通过 SSH 运行 `setup_linux_environment.sh` 时，脚本会使用 **tmux** 显示构建日志。

### setup_freebsd_environment.sh（FreeBSD 运行环境脚本）

在 FreeBSD amd64 上从仓库根目录运行 `sh setup_freebsd_environment.sh`。

---

## 常见问题排查

- 剧集映射不对：
  - 检查 main MPLS，播放MPLS，选择正确的MPLS；
  - 检查章节起止。
  - 检查字幕行顺序，可以点击文件名 header 栏排序。
  - 检查字幕时长。对于时间超长的字幕，可以右键编辑字幕，编辑字幕时会优先展示结束时间最晚的那些行，如果有问题，修改其结束时间后保存，或者一并选择右键删除即可。
- 存在特典盘：
  - 取消特典盘分卷的 main MPLS 选择即可。
- 预览无法启动：
  - 检查 `vsedit` 路径；
  - 检查 VPy 文件与插件可用性。
- Linux 播放异常时，检查显示连接和选定的 mpv 路径。

---

## FAQ

### 如何快速测试压制，不跑完整片？

如需快速测试视频侧流程，可在 VPy 最后两行输出语句前截取开头一段：

```python
res = res.std.Trim(first=0, length=720)
```

`720` 可改成所需帧数。此方法仅截短视频，getnative 和音轨转换仍处理完整来源，音轨、软字幕及章节也不会同步截短。HDR10+ 会被省略，也不适合验证完整 Dolby Vision 流程。测试全部压制流程时，请使用视频、音频、字幕、章节和动态元数据已同步截短的短 MKV。

### 为什么 remux 出来的体积比原盘大？

大概率存在重复的特典片段。解决方法：检查各 MPLS，点击“查看章节”；如果某个 MPLS 的片段与主 MPLS 重叠，选择该 MPLS 为主 MPLS，再取消重复段落的勾选，并检查下方 SP 表，取消相同内容的输出。参见带截图的[《花样少年少女》示例](docs/wiki/Interface-Guide.zh-Hans.md#示例避免重复片段让-remux-体积膨胀)。

### 压制有给章节加 OP 和 ED 标识吗？

没有。如果需要，先 remux 原盘，然后在原盘压制界面选择源为 remux，这时候可以点击编辑章节自行编辑章节标题。

### 为什么 getnative 获取的每集的原始分辨率不一样？

因为有些原盘不止一种原生分辨率，而原盘制作流程中有时候也会加入不同分辨率的素材，导致源分辨率难以分辨。可以先跑一遍测试，如果每集输出的原始分辨率结果基本相同则可以用程序自动的 getnative，否则去掉勾选自动 getnative 选项并编辑 vpy 填入你认为的原始分辨率和缩放算法，或者根本不填。

## 鸣谢（Credits）

- [tsMuxer](https://github.com/Haruite/tsMuxer)
- [BluRay](https://github.com/lw/BluRay)
- [shinya](https://github.com/shimamura-hougetsu/shinya)
- [ass2bdnxml](https://github.com/Masaiki/ass2bdnxml)
- [BDSup2Sub](https://github.com/mjuhasz/BDSup2Sub)
- [Spp2Pgs](https://github.com/subelf/Spp2Pgs)
- [getnative](https://github.com/Infiziert90/getnative)
- [my-vapoursynth-script](https://github.com/xyx98/my-vapoursynth-script)
- [mpv_PlayKit (mpv-lazy)](https://github.com/hooke007/mpv_PlayKit)
