# BluraySubtitle 开发者指南

[English](BluraySubtitle-Developer-Guide.md) | 简体中文

本页说明媒体模型与项目源码的对应关系。修改要求见[代码修改规范](../development/code-standards.zh-Hans.md)。

## 领域定义

主播放列表和特典的定义见[正片与 SP](Blu-ray-Disc-Structure.zh-Hans.md#本项目中的正片与-sp)。界面中的**片段**指章节或文件区间。勾选片段决定参与分集的范围，正片输出表的勾选在分集后生效。

## 运行环境与工具构建

[Windows setup](../../setup_windows_environment.ps1)、[Linux setup](../../setup_linux_environment.sh)、[macOS setup](../../setup_macos_environment.sh) 和 [FreeBSD setup](../../setup_freebsd_environment.sh) 安装所需工具。[`settings.py`](../../src/core/settings.py) 提供 setup 使用的默认安装路径。源码运行时，工具路径留空即自动查找。Desktop setup 与 GUI 读取同一组 `tools` 字段，并以配置目录为基准解析相对路径。

- x264 使用官方 `master` 构建支持 8/10-bit 的 CLI。Windows x64 使用 MSYS2 UCRT64 与 PGO。Windows ARM64 使用 CLANGARM64 并启用 NEON。
- x265 使用官方最新稳定标签，构建 8/10/12-bit multilib CLI，各核心均启用 HDR10+ JSON 和 Dolby Vision RPU 输入。
- Windows、Linux 和 macOS 默认安装 R79。Windows 打包版将 R79 wheel 和 VSPipe 放在 `_internal/Lib/site-packages/vapoursynth`，VSScript 从该目录定位随包的解释器。外部 VSPipe 调用使用所选可执行文件的运行环境。
- Windows ARM64 使用 CLANGARM64 构建 R79 及其插件。R79 使用 NEON，在 CPU 和 Windows 提供所需特性时启用 I8MM 和 FHM 滤镜内核。自动 getnative 使用原生 Python。两种架构均使用 MSVC 构建 VSEdit，并使用 PyQt6 安装的 Qt 运行库。
- Windows 和 Linux 打包使用同一份 [OpenCV 构建配置](../../tools/menu_opencv.cmake)，通过 CPU 识别菜单文字。Windows 的 `-Mode Build` 会在运行 PyInstaller 前为目标 Python 解释器编译 `cv2.pyd`。x64 标准版、ARM64 版和 Windows 7 兼容版分别缓存编译结果。Windows 的 Desktop 安装模式直接安装 `opencv-python-headless`，供源码运行使用。
- 构建 Windows 标准版或 macOS 发布包需要 JDK 17 或 21，自动检测失败时可设置 `JAVA_HOME`。[BD-J 构建脚本](../../tools/build_bdj.py)使用对应版本的 libbluray 源码编译两个 JAR。FreeBSD 安装脚本会为此安装构建用的 JDK。Linux 打包直接使用 `libbluray-bdj` 中的配套文件。
- Windows 打包使用 `-Mode Build` 准备媒体工具。标准包包含 vs-placebo。标准包和兼容包都为 L-SMASH Works 启用 Vulkan，并跳过对构建机 GPU 的检测。R79 的桌面安装仍会检测本机的 Vulkan 设备。L-SMASH Works 可使用软件解码。
- Windows ARM64 使用 `-VapourSynthRuntime Classic` 时，Classic、插件和 VSEdit 使用 x64 仿真。自动 getnative 使用 Classic setup 记录的独立 x64 CPython。

自定义构建可参考 setup 脚本。HDR 参数条件与注入回退见[自动 HDR 元数据处理](Video-Encoding-and-VapourSynth.zh-Hans.md#自动-hdr-元数据处理)。

### macOS 构建与发布

[macOS 打包命令](../../README.zh-Hans.md#setup_macos_environmentshmacos-环境配置脚本)在 `dist/` 中生成当前架构的 ZIP 和校验文件。[打包工作流](../../.github/workflows/build-macos-package.yml)按架构缓存构建输入和原生组件，校验并上传 ZIP，供[发布工作流](../../.github/workflows/release-packages.yml)使用。

### Windows x64 兼容版构建

在较新版本的 x64 Windows 上以管理员身份打开 PowerShell，运行 `.\setup_windows_environment.ps1 -Mode Build -CompatibilityWorkDirectory build/windows-compat`。兼容版工作流以该选项调用共用的 Windows 工作流，并上传校验通过的 `BluraySubtitle_windows_x64_compat.7z`。[兼容版工作流](../../.github/workflows/windows-x64-compat-package.yml)

构建将最新版 x64 [PythonVista](https://github.com/adang1345/PythonVista) NuGet 包安装到工作目录，并为 PyQt6 和 VSEdit 使用 [CrystalIDE 的 Qt 6.8.5 移植版](https://github.com/crystalidea/qt6windows7)。MKVToolNix 命令行程序链接独立编译的 MinGW QtCore，使用 Qt 6.8.3 移植补丁。VapourSynth R79 通过 `CreateFileW` 适配 MSVC 文件系统库。两个 HDR 命令行工具以 `x86_64-win7-windows-msvc` 为目标重新编译 Rust 标准库。zsmooth 以 Windows 7 和基础 x86-64 指令集为编译目标。

### FreeBSD 构建与发布

在原生 FreeBSD 14.5 amd64 环境中运行 `sh setup_freebsd_environment.sh --mode Build --release 14.5`。`--release` 核对构建系统版本，`--output` 设置归档和校验文件的输出目录。发布工作流在 GitHub 托管的 Linux runner 中启动 FreeBSD 虚拟机，并传入 14.5。[FreeBSD 打包工作流](../../.github/workflows/build-freebsd-package.yml)

## 源码导航

### 蓝光结构

| 源码 | 职责 |
| --- | --- |
| `src/bdmv/structures/mpls_header.py` | 顶层 MPLS 头和区域地址 |
| `src/bdmv/structures/playlist.py` | 播放项与子路径集合 |
| `src/bdmv/structures/play_item.py` | 片段引用、标记、45 kHz `INTime`/`OUTTime`、多角度和 STN |
| `src/bdmv/structures/playlist_mark.py` | 播放列表标记集合 |
| `src/bdmv/structures/playlist_mark_item.py` | 标记类型、播放项引用、时间戳、PID 和时长 |
| `src/bdmv/structures/stn_table.py` | 流分类数量和条目 |
| `src/bdmv/structures/stream_entry.py` | PID／子路径流寻址 |
| `src/bdmv/structures/stream_attributes.py` | 编解码、格式、采样率／帧率和语言属性 |
| `src/bdmv/structures/sub_path.py` | 次要同步路径 |
| `src/bdmv/mpls.py` | 读取／保存 MPLS、汇总逻辑 STN 轨道，并根据 CLPI 修补 STN 表 |

结构化解析器使用 `InfoDict` 记录和显式大端字节打包／解包。可变长度结构以其声明长度为准。结构大小变化后，序列化前必须执行相应的 `update_counts()`、`update_constants()` 和 `update_addresses()`。

### 播放列表时间与章节

`src/bdmv/chapter.py` 是工作流使用的轻量解析器。`Chapter` 会读取：

- `PlayListStartAddress`；
- 每个播放项的片段名称、备用角度、STC 引用、`INTime` 和 `OUTTime`
- 按原始顺序排列的完整标记表，以及按播放项分组的入口标记

它公开：

```python
in_out_time: list[tuple[str, int, int]]
mark_info: dict[int, list[int]]
```

`get_total_time()` 对 `(out_time - in_time) / 45000` 求和。

HDMV 命令按从 0 开始的索引访问 `raw_marks`。`link_marks` 记录链接点的原始索引，包括通过 BACKUP 和 BD-J `bluray_project.bin` [核实的误标链接点](Blu-ray-Disc-Structure.zh-Hans.md#播放列表标记与章节)。`mark_info` 只包含用于分集和输出的章节入口。`mark_chapters` 将菜单目标映射到过滤后的章节索引以匹配标题。

`Chapter.for_angle()` 在保持播放列表路径和时间边界的同时解析各片段及其 STC。正片和 SP 请求将所选角度传递给 `Source.selection()`，使不同角度分批提取。查看时间、搜索随机访问点和预览相邻帧时，程序采用所选 STC 的呈现时间和数据包范围。`Chapter.timeline` 把播放项和章节点映射到 90 kHz 的播放列表时间轴。分集仍使用原盘章节点。界面将[自动裁剪或手动选定的区间](Blu-ray-Disc-Structure.zh-Hans.md#分集自动裁剪)记录为 `[cut_start_pts, cut_end_pts)`，并据此计算时长和 M2TS 明细。

### CLPI

`src/bdmv/clpi.py` 读取序列／节目元数据和呈现区间，将 M2TS 映射到同编号 CLPI，并建立 PID 语言映射。中文语言变体统一为 `zho`。`CLPI.access_points()` 解析 [CPI 入口点表](Blu-ray-Disc-Structure.zh-Hans.md#cpi)。`src/bdmv/access_points.py` 按需读取索引指向的图像头，将时间戳映射到每次引用该文件的播放项。

### M2TS

`src/bdmv/m2ts.py` 负责传输包对齐、有状态 PAT/PMT 与 PES 拼装、PTS/PCR 时间及回绕、AVC/HEVC 帧率解析和针对性 ffprobe 回退、布局分类、IGS 图像解码，以及基于 CLPI 的 STN 修复。常量为 `frame_size = 192`、`_TS_PACKET = 188`、`_SYNC = 0x47`，字段见[二进制结构](Blu-ray-Disc-Structure.zh-Hans.md#m2ts-二进制结构)。

时长优先使用 PCR，缺失时回退 PTS；单帧输入的首尾 PTS 可能相同，需单独处理帧数。读取范围有界，PAT/PMT 拼装跨包保持状态。

### Matroska

`src/domain/media/mkv_container.py` 直接读取 `Segment/Info` 中的时长。`chapter_files.py` 将[外挂章节](Media-Formats-and-Dolby-Vision.zh-Hans.md#外挂章节与-mkv-章节)写成 PBF、FFmetadata 或 Matroska XML 文件。

直接编辑章节时，`mkv_chapter_patch.py` 在只含元数据的临时稀疏文件上运行 `mkvpropedit`，比较编辑前后的字节。`chapter_undo.py` 只对变动区间进行校验和写入，并保存撤销所需的原始字节。保留原有章节时，先用 `mkvextract` 读取已有章节。

### 字幕

`src/domain/subtitles/pgs.py` 读写 SUP 包、计算结束时间，追加时以 90 kHz 单位平移时间戳，裁切时选择数据包并重定位。包头与显示集见 [PGS](Media-Formats-and-Dolby-Vision.zh-Hans.md#pgs--presentation-graphics)。

同目录还包含 SRT/ASS/SSA 模型、时间／样式／事件处理和 ASS-to-SUP 转换。SRT 裁切只保留完整位于区间内的字幕并重新编号。ASS 按声明的 `Format:` 解析，保留末尾文本字段中的逗号；SRT-to-ASS 将基本粗体、下划线、斜体和字体颜色标记转成覆盖标签。

### 工作流与工具集成

| 源码 | 职责 |
| --- | --- |
| `src/runtime/remux.py` | Remux 请求／领域类型和共享行为 |
| `src/runtime/subpath_export.py` | 辅助轨道组合、独立 SubPath 时钟、画中画位置记录及源片段复制 |
| `src/bdmv/bdj_runtime.py` | 处理 BD-J 图层和导航事件的可选子进程。原盘扫描使用 `src/bdmv/inspection.py`，无需启动 JVM。 |
| `src/runtime/sp.py` | SP 条目／任务类型和 M2TS detail 区间解析 |
| `src/runtime/encode.py` | Encode 请求／领域类型 |
| `src/runtime/audio_conversion.py` | 音频提取、分析、转换和清理辅助逻辑 |
| `src/runtime/dolby_vision.py` | `dovi_tool` 准备、profile 8.1 转换和 RPU 注入 |
| `src/runtime/services_split/remux_and_episode_workflows.py` | 正片与 SP 规划、输出调度 |
| `src/runtime/disc_demux.py`、`disc_pipeline.py`、`disc_audio.py` | 原盘提取、轨道处理和最终封装 |
| `src/runtime/services_split/subtitle_and_chapter_pipeline.py` | 字幕、章节和 SP 图片 |
| `src/runtime/services_split/media_info_and_track_mapping.py` | 媒体探测和标识符映射 |
| `src/runtime/services_split/encode_and_audio_tasks.py` | 视频压制与成品校验 |
| `src/runtime/gui_runtime_split/configuration_and_modes.py`、`sp_chapter_segment_logic.py` | 原盘分集、章节范围调整与 SP 划分 |
| `src/runtime/matching_files.py` | 扫描字幕与 MKV，匹配已有分集 |
| `src/runtime/gui_runtime_split/scan_and_worker_hooks.py` | 扫描启动和 Worker 集成 |

原盘 Remux 和压制由 [`DiscTasks`](../../src/runtime/gui_runtime_classes/disc_tasks.py) 分别保存各输入的表格和选项。启动时，`_capture_media_requests()` 按标签顺序读取各任务并检查跨任务输出冲突。[`MediaWorker`](../../src/runtime/gui_runtime_classes/media_worker.py) 为每个请求创建独立的服务实例。某行 Remux 失败时，当前任务结束，后续输入继续执行。

## 内容发现模型

原盘 Remux 和原盘压制使用以下扫描流程。

```text
定位 BDMV 根目录
    ↓
枚举并解析 MPLS
    ↓
估算／选择主播放列表
    ↓
展开主播放项和章节／文件边界
    ↓
应用主片段勾选状态和剧集章节范围
    ↓
把其他 MPLS、排除区间和未覆盖 M2TS 统计为 SP
    ↓
根据 STN 构建 MPLS 选轨；检查原始 M2TS SP 元数据
    ↓
填充选轨与输出规划
```

GUI 扫描原盘时，`playlist_candidates()` 根据[主播放列表评分规则](Blu-ray-Disc-Structure.zh-Hans.md#自动估算主播放列表的方式)生成候选列表。`plan_disc()` 结合原盘类型和菜单导航选择正片。遇到分支、混淆或多标题原盘，请核对选择结果。

## 时间模型

### 时钟域

开发者必须明确区分：

| 数值 | 时钟 |
| --- | ---: |
| MPLS `INTime`、`OUTTime` 和标记 | 45,000 tick/s |
| MPEG PTS 和 DTS | 90,000 tick/s |
| PCR base | 90,000 tick/s |
| PCR extension | 27,000,000 tick/s |
| Matroska 时间戳 | 每 tick 为 `TimestampScale` 纳秒 |
| PGS SUP PTS/DTS | 90,000 tick/s |

变量名应体现所在时钟域，或在明确边界处换算。不要让一个没有单位限定的 `time` 整数跨越多个层次传递。

### 播放项窗口换算

使用[MPLS 到 M2TS 的窗口公式](Blu-ray-Disc-Structure.zh-Hans.md#intime-与-outtime)，计入初始传输 PTS。该页也说明时钟回绕和访问单元边界限制；时间戳精度不代表流复制能逐帧／逐样本精确切割。

## 分集配置

`_disc_episode_configuration()` 根据勾选的原盘和主播放列表生成分集。界面随后将字幕或 MKV 匹配到已有分集。字幕文件的数量和字幕结束时间均不参与分集。电影模式下，每条已选主播放列表对应一个区间。没有章节点的播放列表保留整段。

**自动分集与手动时长**

1. 自动模式优先使用[从菜单或播放列表结构识别的分集起点](Blu-ray-Disc-Structure.zh-Hans.md#自动识别分集边界)。当前集在下一集起点或当前连续勾选区间的终点结束，取较早者。
2. 未识别出可靠起点时，`episode_plans()` 汇总同一系列各已选播放列表中识别出的单集，取时长中位数。没有样本时，默认按 24 分钟估算。手动指定**预计单集时长**后，直接用该值估算。
3. 按时长估算时，`_closest_endpoint()` 只在当前连续勾选区间内找终点。若候选点至该区间末尾的剩余时长小于 `max(0, 目标秒数 - 300)`，则排除该点。区间末尾本身始终是候选点。
4. 分别找出最接近目标时长的文件边界和章节点。相邻章节点对应的 M2TS 不同时，后一个节点是文件边界。区间末尾也计入文件边界。若文件边界对应的时长在目标的 75% 至 150% 之间，优先采用该边界。否则比较绝对偏差，偏短的偏差按两倍计算，得分相同取文件边界。

**修改章节范围**

分集范围为 `[start_at_chapter, end_at_chapter)`，满足 `1 ≤ start_at_chapter < end_at_chapter ≤ ending`。起点必须位于勾选的章节，同一播放列表中不得早于上一集终点。终点最远可选到当前连续勾选区间的末尾。例如，从第 1 章开始，第 7 章是首个未勾选的章节时，可选第 7 章的起点作为终点，保留第 1 至 6 章。如果连续勾选到末章，可选 `ending`（播放列表末尾）。

- 修改预计单集时长会重新划分已选剧集播放列表。修改**查看章节**中的勾选状态时，从受影响播放列表的第一个勾选章节开始重算。
- 修改起点时保留新起点，取消勾选向后移动时跳过的章节，重算当前集终点和后续区间。
- 修改终点时保留当前集起止点，从新终点或其后第一个勾选章节开始重算后续区间。被覆盖或长度为零的行会被移除。

手动修改起止点只影响同一播放列表中从该行开始的范围。其他播放列表的范围保持不变，后续输出编号可能变化。

## 轨道标识模型

工作流至少涉及：

| 标识 | 所属层 |
| --- | --- |
| PID | MPEG 传输流 |
| stream type | PMT／蓝光流编码 |
| MPLS stream entry | 编排的播放项可见性 |
| CLPI 流 PID／语言 | 片段元数据 |
| MKVToolNix 输入轨道 ID | 某个被识别的输入 |
| Matroska track number／UID | 最终容器 |
| GUI 行和选择顺序 | 用户执行契约 |

逻辑轨道身份及编排可见性遵循 [STN 模型](Blu-ray-Disc-Structure.zh-Hans.md#stn-表)。GUI 兼容检查涵盖编码、视频格式／帧率／动态范围、音频格式／采样率及 TextST 字符编码；已捕获的来源 MPLS／STN 槽位须与逐 PlayItem PID 和工具内部 ID 分开。

[轨道提取](../development/media-pipeline-and-tool-selection.zh-Hans.md#3-轨道对齐的-remux-回退)时，`disc_demux.py` 用 `stn=类别:序号` 指定逻辑轨道，tsMuxer 按播放项解析 PID。直接选择物理流时用 `track=PID`。最终封装使用各输入的 MKVToolNix 轨道 ID，不能从 Matroska 轨道号 `properties.number` 推断传输 PID。

## 主 Remux 管线

`main_windows()` 将章节选择和手动调整换算为播放列表时间区间。`disc_pipeline.py` 组织每个输出所需的来源和相对章节，`disc_demux.py` 将原始 MPLS 和一个或多个区间，或整段 M2TS，交给 tsMuxer 核对传输类型并提取，再按 JSON 报告定位产物并还原时间线。

## SP 管线

界面先判定 [SP 关联关系](Blu-ray-Disc-Structure.zh-Hans.md#sp-轨道和被-mpls-隐藏的轨道)，再筛选要输出的正片。`_prepare_sp_jobs()` 根据 `SpEntry.standalone` 让匹配到多个正片的 SP 保持独立，避免取消勾选部分正片后误合并。[输出规划](../development/media-pipeline-and-tool-selection.zh-Hans.md#4-轨道处理和输出)按目标文件汇总来源。

## 音频处理

`disc_audio.py` 从裸流准备连续音频区间，与 Remux 来源共用 `audio_conversion.py` 的清理、转换和验证逻辑。详见[音频转换规则](../development/media-pipeline-and-tool-selection.zh-Hans.md#音频转换规则)。

## 自动裁剪黑边

`src/runtime/video_crop.py` 负责采样、矩形汇总，以及受管理 VPy 裁剪块的替换／移除。采样规则和自定义脚本边界见[裁剪说明](Video-Encoding-and-VapourSynth.zh-Hans.md#自动裁剪黑边)。

## Dolby Vision 处理

`src/runtime/dolby_vision.py` 负责工具校验、任务自有基础层／RPU 中间文件、L5 裁剪修改、注入与清理。分层语义见 [profile 8.1](Media-Formats-and-Dolby-Vision.zh-Hans.md#本项目中的-profile-81)，编码器适用条件和验证结果见 [HDR 处理](Video-Encoding-and-VapourSynth.zh-Hans.md#自动-hdr-元数据处理)。

## 字幕处理

原盘 Remux 和压制通过 `match_files()` 将字幕文件夹中的文件匹配到已有正片行。字幕和正片都有可识别的集数时，只匹配在两边各出现一次的集数。任一侧完全没有可用集数时，按顺序匹配。逐行手动选择优先。

**生成合并字幕**使用每个已勾选文件对应的分集和后缀。偏移取自所选区间在播放列表上的起点，字幕时长用于显示和核对。`merge_subtitles()` 按原盘来源、播放列表和后缀分组，组内按偏移升序合并。每组只能使用一种字幕格式。参见[字幕与章节的时间轴](Blu-ray-Disc-Structure.zh-Hans.md#字幕与章节的时间轴)和[字幕封装方式](Media-Formats-and-Dolby-Vision.zh-Hans.md#软字幕硬字幕与外挂字幕)。

## 错误与验证规则

遵守[预检查与失败处理要求](../development/code-standards.zh-Hans.md#5-预检查与失败处理)。执行后验证计划文件、所选轨道布局、章节／语言和请求的 HDR 结果。即使提取成功，也要检查[音频修复报告](../development/media-pipeline-and-tool-selection.zh-Hans.md#音频修复与编排空档)中补静音和未补齐的数量。

## 相关测试

| 测试文件 | 主要覆盖 |
| --- | --- |
| `tests/test_m2ts_parser.py` | TS/M2TS 时钟与 MPLS 跨片段逻辑轨道 |
| `tests/test_sp_workflow.py` | SP 匹配、评论版关联、物理轨道去重 |
| `tests/test_remux_workflow.py` | 正片选择、跨任务冲突、取消、提取重试、Demux 和重新封装 |
| `tests/test_encode_workflow.py` | Encode 输出冲突、恢复执行、取消与失败产物保留 |
| `tests/test_video_crop.py` | 裁剪区域合并与安全修改 VPy |
| `tests/test_audio_dolby_vision_workflow.py` | 音轨空档、FLAC 样本数校验、AAC 和 Opus 时长回退、去重与 Dolby Vision 裁剪 |
| `tests/test_add_chapters_workflow.py` | MKV 匹配、章节截断、外挂文件与二进制撤销 |
| `tests/test_ass2sup.py` | ASS → SUP 生成 |
| `tests/test_configuration_state.py` | 配置快照隔离与扫描任务竞态 |
| `tests/test_chapter_timeline.py` | 分集边界、首尾裁剪、章节时间与命名 |
| `tests/test_merge_subtitle_workflow.py` | 压缩包内的多版本字幕、合并偏移与写入冲突 |
| `tests/test_getnative.py` | 曲线筛选与高度排序 |

按[测试规范](../development/code-standards.zh-Hans.md#11-测试与修改报告)选择运行或修改哪些测试。单模块可运行 `python3 -B -m unittest tests.test_sp_workflow`；需要完整回归时运行 `python3 run_tests.py`。
