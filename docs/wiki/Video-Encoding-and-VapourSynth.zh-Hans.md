# 视频压制与 VapourSynth

[English](Video-Encoding-and-VapourSynth.md) | 简体中文

本页介绍编码器设置及 VPy 处理流程；容器、编码、重混流和压制术语见[媒体基础概念](Media-Fundamentals.zh-Hans.md)。最终编码流封装为 MKV。

## 选择 H.264、H.265 还是 AV1

| 编码器 | 输出位深 | 实际取舍 |
| --- | --- | --- |
| x264 / AVC | 8 位或 10 位 | 成熟、通常更快，对旧播放器兼容较广；同等效果通常比合理配置的新编码需要更多数据 |
| x265 / HEVC | 8/10/12-bit，默认 10-bit | 项目默认；以更多编码计算换取压缩效率，保留 Dolby Vision 须使用 10-bit |
| SVT-AV1 | 取决于所选构建，标准构建支持 8/10-bit | 较新的压缩和胶片颗粒工具，需确认解码支持；当前流程会提示并省略 Dolby Vision |

10-bit SDR 输出可减轻量化／色带问题，但不会把 SDR 变成 HDR。编码背景见[媒体格式](Media-Formats-and-Dolby-Vision.zh-Hans.md#视频格式)。

安装脚本构建未修改的上游 SVT-AV1。所配置的可执行文件在 `--help` 中将 `12` 列为 `--input-depth` 可选值时，压制控件和设置窗口会为 SVT-AV1 提供 12 位选项。保存新的 SVT-AV1 路径后会刷新可选位深。

画质取决于源纹理／运动、编码器版本、码率控制、preset、滤镜和播放条件。应从同一来源截取代表性样本，在目标观看距离比较；把某次测试结果再转成另一编码会增加世代损失，使比较失真。

## 视频压制设备

**启用 GPU 设备压制**默认关闭。在**设置 → 高级 → 视频压制设备设置**开启后，压制区显示 GPU 设置，正片和 SP 表格显示**视频压制设备**列。每个设备有独立的编码工具或格式、位深、预设和色度采样。

**检测 GPU**先查询驱动的编码能力。对每张显卡可输出 `yuv420` 的编码格式和位深组合，用默认的**均衡**预设试压一次，只列出通过的组合。**复制报告**可获取驱动结果、试压命令和结果。使用默认参数时，**色度采样**下拉框复用通过验证的 `yuv420`，并根据当前设置验证候选格式。源码运行时，环境配置脚本会将能力查询工具安装在 FFmpeg 所在目录。

| 安装目标 | 硬件编码后端 |
| --- | --- |
| 标准 Windows x64 | NVIDIA NVENC、Intel Quick Sync、AMD AMF 和 Vulkan |
| Windows ARM64 | 使用原生驱动在 NVIDIA 显卡上使用 NVENC 和 Vulkan |
| Linux x64 | 通过 CUDA 使用 NVIDIA NVENC，借助 VAAPI 和 oneVPL 使用 Intel Quick Sync，通过 AMD 运行时使用 AMD AMF，以及 Vulkan |
| Linux ARM64 | 安装的驱动支持时使用 NVIDIA NVENC 和 Vulkan |
| Intel 与 Apple 芯片的 macOS | 由系统选择的 VideoToolbox 硬件编码器，以及通过原生 NVK 或 MoltenVK 使用 Vulkan |

GPU 出现在界面上需要所配置的 FFmpeg 包含对应硬件后端，且主机驱动可用。Linux 的 AMF 接口由驱动选择 Vulkan 适配器，因此只有一个 AMD 渲染设备时才提供该选项。VideoToolbox 显示一个由系统选择的设备。在 Windows x64，若各厂商后端均未报告可用组合，带 Media Foundation 的自定义 FFmpeg 可提供由系统选择的 8 位硬件编码器。 [FFmpeg 硬件设备文档](https://ffmpeg.org/ffmpeg.html#Advanced-Video-options) · [NVIDIA 原生 ARM64 NVENC 要求](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.1/nvenc-video-encoder-api-prog-guide/index.html#basic-encoding-flow)

Vulkan 使用 GPU 计算着色器压制 FFV1，需要支持 Vulkan 1.3 的 GPU 驱动和编入 `ffv1_vulkan` 的 FFmpeg。8 位、10 位和 12 位均可在试压通过后选择 `yuv420`、`yuv422` 或 `yuv444`。程序将无损 FFV1 v4 视频混流到最终 MKV。 [FFV1 格式和用途](Media-Formats-and-Dolby-Vision.zh-Hans.md#ffv1) · [FFmpeg Vulkan 计算编码器](https://www.khronos.org/blog/video-encoding-and-decoding-with-vulkan-compute-shaders-in-ffmpeg)

在 macOS 上，已安装的原生 NVK 驱动报告符合条件的 Vulkan 适配器时，FFV1 优先使用原生 NVK，其余情况回退到随包提供的 MoltenVK。可通过显式设置 `VK_DRIVER_FILES` 选择其他驱动。macOS 的 FFV1 试压和正式压制均使用 `-async_depth 1`。

在 macOS 上，GPU 检测列出 VideoToolbox 报告的 ProRes 规格。预设决定输出为 10 位 ProRes 422 或 12 位 ProRes 4444。 [ProRes 规格和用途](Media-Formats-and-Dolby-Vision.zh-Hans.md#apple-prores) · [Apple VideoToolbox 编码能力查询](https://developer.apple.com/documentation/videotoolbox/vtcopysupportedpropertydictionaryforencoder(width:height:codectype:encoderspecification:encoderidout:supportedpropertiesout:))

各设备分别按表格顺序处理分配给自己的条目，并可同时压制。附加到正片的 SP 轨道跟随正片输出。每行的 VPy 在滤镜和硬字幕处理后，将输出 0 转成该行的位深和色度采样。VSEdit 预览沿用该格式。

## 输出分辨率

在**原盘压制**的无损音频压缩选项上方选择**输出分辨率**，默认的**原分辨率**采用 VPy 处理后的尺寸。2160p、1440p、1080p、720p 和自定义选项以所填宽高为上限，按显示宽高比等比缩放。例如裁边后的 `3840×1600` 选择 1080p 会输出 `1920×800`。较小的画面默认保持尺寸，勾选**允许放大**后才放大。

选择**自定义分辨率**后，修改宽度或高度会按原视频的显示画幅自动调整另一项。未勾选**允许放大**时，两个输入框分别以原视频的宽度和高度为上限。批次设置以第一条可用正片为参考，没有正片时使用第一条已勾选的独立 SP 视频。单行设置以该行的视频为参考。

批次设置适用于原盘、Remux 和 Demux 来源的视频。右键单击对应行，选择**输出分辨率**可单独设置。VSEdit 预览采用所选尺寸，可针对预览来源分析黑边。压制原盘播放列表时会分析拼接后的来源。程序生成的内嵌字幕在目标尺寸渲染，缩放保留帧顺序和时间戳。

HDR 元数据继续按输出色彩和格式检查。缩放可以校验时，Dolby Vision L5 偏移随裁边和最终画幅调整。自动处理 HDR10+ 时保留校验过的全画幅元数据。画幅或处理窗口无法校验时，程序报告省略的元数据并保留压制后的视频。

## 单视频压制参数

右键单击正片或独立的 SP 视频，选择**压制参数**。取消勾选**跟随压制设备参数**即可单独设置，重新勾选即可恢复跟随。参数覆盖按视频行、所选设备和编码格式保存。设备、编码格式、位深和色度采样仍取压制区的值。自定义 CPU 压制命令通过 `{params}` 插入该行的参数。

## AI 压制助手

连接 MCP 客户端和审阅方案的操作见 [AI 压制助手使用说明](AI-Encode-Assistant.zh-Hans.md)。

## CPU 压制命令

CPU 区域会根据压制工具、输出位深和色度采样生成**压制命令**。手动编辑命令前请先选好这些选项。x264 和 x265 提供 `yuv420`、`yuv422` 和 `yuv444`，随附的 SVT-AV1 使用 `yuv420`。x264 的 4:2:2 默认命令应用 `--profile high422 --output-csp i422`，4:4:4 默认命令应用 `--profile high444 --output-csp i444`。

开始压制时，独立的 `{params}` 占位符会展开为**压制参数**框中的参数。切换预设或修改参数会更新命令使用的参数。也可以将参数直接写在**压制命令**中，使用完全手写的命令。

开始压制时，程序读取界面上的命令，并将 `{X264_PATH}`、`{X265_PATH}` 或 `{SVT_AV1_PATH}` 解析为设置中的编码器路径。也可使用 `PATH` 中的程序名，或用引号括住完整路径。

编码器从标准输入读取所选位深和采样格式的 Y4M。保留一个占位符来声明临时视频格式。`{output.h264}` 对应 H.264 裸流，`{output.hevc}` 对应 HEVC 裸流，`{output.ivf}` 对应 IVF 封装的 AV1。命令应处理每个输入帧，并输出一条符合所选位深和采样格式的视频。BluraySubtitle 为各条目填入临时路径，并用来源时间戳及所选轨道混流。

使用 x264、x265 或 SVT-AV1 时，可在需要填入自动元数据参数的位置保留 `{metadata}`。使用其他编码器时，按需在命令中填写该编码器的元数据参数。

以下 AV1 命令使用 **10 位**和 **yuv420**，可根据素材调整参数。[aomenc 参数](https://aomedia.googlesource.com/aom/+/master/apps/aomenc.c) · [rav1e 文档](https://github.com/xiph/rav1e#compressing-video)

```text
aomenc --codec=av1 --ivf --passes=1 --cpu-used=6 --end-usage=q --cq-level=25 --bit-depth=10 --input-bit-depth=10 --lag-in-frames=0 -o {output.ivf} -
rav1e --speed 10 --quantizer 80 -o {output.ivf} -
```

## BluraySubtitle 压制管线

同一行勾选的视频共用该行的脚本和压制参数，各自保留时间戳和起始偏移。内嵌字幕会渲染到每条所选视频上。多视频 MKV 会临时提取当前待压制的视频，输出目录需留出相应空间。音频、内挂字幕、章节和附件只封装一次。

杜比视界增强层（EL）跟随基础层（BL），不单独编码。分轨 MKV 宜让增强层紧跟基础层并命名为 `DV EL`。未识别的增强层会显示为独立视频，开始前请核对选轨。

未选择视频时，任务跳过 VPy、视频编码、对比图和坏帧检测。此时可内挂或外挂字幕，不能内嵌字幕。

Demux 来源按[轨道文件的输出名和目录](Media-Formats-and-Dolby-Vision.zh-Hans.md#demux-与重新封装)分组。每组共用一份 VPy 和一组压制参数。默认脚本直接读取视频文件，优先采用文件名标注的帧率。轨道表中的字幕会作为独立轨道封装。若要烧录字幕，请在下方的压制输出行指定字幕文件，并取消勾选不需要保留的字幕轨。

原盘输入按每个输出的时间范围提取轨道。

```text
所选 MPLS 与轨道
        │
        ▼
tsMuxer 提取所选区间，视频裸流进入 VPy，音频和字幕单独处理
        │
        ▼
VapourSynth .vpy 脚本
        │
        ▼
vspipe --container y4m
        │
        ├── x264  → .h264
        ├── x265  → .hevc
        ├── SVT-AV1 → .ivf
        └── FFmpeg 硬件编码器 → .h264、.hevc、.ivf 或临时 .mkv
        │
        ▼
将兼容的轨道、章节和元数据封装为 MKV 或 MP4
```

默认脚本使用 BestSource 打开视频裸流。音频在封装前完成清理和转换，附加 SP 的音频与正片音频一起处理。Remux 来源直接读取 MKV，MP4 则先转存为临时 MKV。

`vspipe` 通过管道向编码器提供 Y4M 帧，所以普通压制不需要落盘一份完整的未压缩视频。编码后的视频是临时文件，最终作为视频轨道写入输出容器。

在**设置 → 外部工具**中将 `VSPIPE_PATH` 设为压制和 FrameCheck 使用的 VSPipe。独立安装的 VapourSynth 需要对应的 Python 绑定和 `mvsfunc.py` 等滤镜脚本。Linux 会将 `PLUGIN_PATH` 指定的兼容插件目录传给所配置的 VSPipe。编码器和 VSEdit 的路径在各自对应的行设置。

**压制**页面只检查 `~/.bluraysubtitle/VapourSynthScripts/` 中的脚本文件是否存在。点击**下载 VS 脚本**只会下载并校验缺少的文件，保留已有脚本的自定义修改。`havsfunc` 使用 HolyWu 原版并配套安装 `vsutil`。程序为 `MCDenoise`、`nnedi3_resample`、`vsTAAmbk` 和 `vsmlrt` 应用兼容补丁。更新程序不清理此目录。

## 码率控制与 preset 的含义

### CRF

内置预设使用 **CRF**（Constant Rate Factor）码率控制。CRF 要求编码器追求某个质量水平，而不是固定最终体积：

- CRF 越低，通常画质越高、文件越大；
- CRF 越高，通常损失越多、文件越小；
- 最终体积仍会随源复杂度变化。

x264、x265 和 SVT-AV1 的 CRF 数字不能横向等同。某编码器的 18 不能视为与另一编码器的 18 具有相同画质。

必须满足严格交付体积时，按码率的一遍或多遍压制可能更合适，但 BluraySubtitle 内置预设以 CRF 为主。用户新增预设和直接编辑的参数也可以使用编码器支持的其他模式。

### 编码器 preset

编码器自己的 `--preset` 控制速度与压缩效率的取舍。更慢的 preset 会花更多 CPU 时间搜索编码方案，通常能更高效地保存所选质量。它不是简单的画质开关：相同 CRF 下换成更慢 preset，并不保证体积不变，也不保证每个场景都有肉眼可见的提升。

BluraySubtitle 又在编码器参数之上提供了一层项目预设：

| 项目预设 | 设计用途 |
| --- | --- |
| Very Fast／极速 | 快速预览和短片段测试 |
| Fast／快速 | 较快完成整片压制 |
| Balanced／均衡 | 默认起点 |
| High Quality／高质 | 提高质量预算和分析量 |
| Very High Quality／超高质 | 比高质档增加分析量并进一步降低 CRF |
| Extreme／极限 | 极慢且质量预算很大的起点 |

每个 CPU 编码器都有六组内置预设。在高级设置中，可以从单行**参数预览**复制当前预设的参数。在**自定义压制预设**中，可以用已有预设作为起点新增预设，再修改名称和参数。CPU 自定义预设按编码器保存，GPU 自定义预设按设备、编码格式和位深保存。`config.json` 保存各设备默认值和用户预设。

在压制区选择预设时会填充**压制参数**。直接修改时保留所选预设名称，执行时使用启动瞬间界面所显示的参数。

## 内置参数预设

内置参数见 [`src/core/encode_presets.py`](../../src/core/encode_presets.py)，可作为调整起点。x265 的 `placebo` preset 边际收益明显递减；SVT-AV1 的 preset 数字越大，压制越快，但压缩效率会降低。

## 常用参数的直观含义

| 参数 | 实际含义 |
| --- | --- |
| `--crf` | CRF 模式的质量／体积目标 |
| `--preset` | 编码器投入的分析量与速度 |
| `--aq-mode`、`--aq-strength` | 根据空间／视觉复杂度重新分配量化 |
| `--bframes` | 双向预测帧的最大使用量 |
| `--ref` | 参考帧预算 |
| `--me`、`--subme`、`--merange` | 运动搜索方式、精细度和范围 |
| `--keyint` | 关键帧／GOP 最大间隔 |
| `--rc-lookahead` | 为码率控制和帧类型决策预读的帧数 |
| `--psy-rd`、`--psy-rdoq` | 模式决策和量化中的心理视觉权重 |
| `--deblock` | 环路去块行为 |
| SVT-AV1 `--film-grain` | 胶片颗粒合成强度，不是普通降噪滤镜 |

参数之间会互相影响。复制针对另一种片源的超长命令，可能让画面更差，也可能只是让压制变慢。最终色彩范围、原色、传递特性、矩阵、位深和色度格式必须与处理后的帧一致。

## VapourSynth 做什么

VapourSynth 是由 Python 驱动的帧服务器。一个 `.vpy` 脚本会：

1. 打开并索引视频源；
2. 构建视频帧处理滤镜图；
3. 通过 `set_output()` 暴露一个或多个 `VideoNode`；
4. 在 `vspipe` 或预览程序请求时按需计算帧。

VapourSynth 本身不编码视频。本项目由 `vspipe` 计算所选输出，并把 Y4M 帧送给 x264、x265 或 SVT-AV1。

### VPy 模板

在**设置 → VPy 模板库**中管理模板。内置模板只读，可以新建、导入、编辑或删除自己的模板。要设定压制区的初始模板，请选中模板，点击**设为默认**，再保存或应用设置。

在压制区选择**批次 VPy 模板**。切换时，所有跟随批次设置的正片和独立 SP 都会重新生成脚本。右键单击视频并打开 **VPy 模板**，可以为该行单独指定模板，也可以选择**跟随批次设置**，用批次模板重新生成。通过行内文件选择按钮导入的脚本归该视频单独使用。

载入片源时，每个有视频的输出行会生成自己的 `.vpy`。点击对应行的**编辑**可修改脚本。原盘任务在提取后才确定裸流路径，执行时由程序把路径填入脚本副本的 `a`。Remux 来源直接读取 MKV，MP4 则先转存为临时 MKV。

模板用一处顶层字符串变量 `a` 接收并打开输入路径，将处理后的视频设为输出 `0`。模板引用的其他文件可填写绝对路径。内置模板的文本内嵌字幕步骤使用所选 ASS、SSA 或 SRT 路径。压制任务用自己的脚本副本设置所选输出格式，以及可选的 getnative 处理。

### 在 VSEdit 中对比处理后画面与原画

自动生成的默认 VPy 把处理后的 `res` 设为输出索引 `0`，把原始 `src8` 设为输出索引 `1`。点击“预览脚本”后，在 VSEdit 中选择 **Script > Preview** 或按 `F5` 打开预览窗口。保持同一个帧号，按 `0` 查看处理后画面，按 `1` 查看原画；预览窗口标题会显示当前索引。需要保存当前显示帧时，在预览窗口按 `S` 执行 **Save snapshot**。这些默认按键可在 VSEdit 的 **Settings > Hotkeys** 中查看或修改。

中间处理保留足够精度，降低位深时使用抖动。整片压制前确认输出 `0`、帧数／帧率、扫描类型、色彩属性、裁剪尺寸及代表性运动／渐变。[短片测试说明](../../README.zh-Hans.md#如何快速测试压制不跑完整片)解释何时只需裁切 VPy，何时必须一并裁切整条媒体时间线。

### 自动 getnative

BluraySubtitle 的 getnative 移植自 [Infiziert90/getnative](https://github.com/Infiziert90/getnative)，估算母版放大前的纵向制作分辨率和缩放核。检测结果写入 VPy 的 `native_h` 和 `native_kernel`，供滤镜处理前逆缩放使用；它无法恢复来源中不存在的细节。

**设置 → 高级 → 默认压制设置**中的 **getnative 源高度上限**默认为 1080 像素。程序按每条视频轨道裁边、缩放前的高度判断，超过上限才跳过。例如设为 2160 时，2160p 源仍会分析。设为 0 则不限高度。

[独立 getnative 脚本](../../src/scripts/getnative_file.py)不受此设置影响。可将检测结果 `height` 和 `kernel` 分别填入 VPy 的 `native_h` 和 `native_kernel`。

#### 抽帧与调度

程序通过 FFmpeg 逐轮增量抽取候选帧。候选帧按边缘能量、亮度方差与信息熵排序，优先尝试细节清晰、对比较强的画面。每轮最多投放 20 个样本，并继续受逻辑 CPU 数与当前可用物理内存限制。内存计算会为系统预留 2 GiB，再为每个样本进程预算 800 MiB。800 MiB 只是并发调度估算，并非进程内存硬上限；复杂画面或短暂的最终扫描仍可能超过该数值。

所有已经投放的样本都会运行完毕，每个核和样本一有结果就立即输出。5 条有效曲线只用于判断是否需要下一轮；当前轮完成后得到的全部有效结果仍会参加最终选择。如果不足 5 条，程序才会继续增量抽帧，最多到 100 个样本的安全上限。最终至少需要两条可用曲线才会返回自动检测结果。

#### 单个样本分析什么

`getnative.py` 在应用的 Python 环境内负责抽帧、样本工作进程、原生 VapourSynth 处理图与最终排名。每个工作进程先把 PNG 样本从 RGB 按 BT.709 转成灰度，再检测全部 16 种逆缩放候选：bilinear、8 组不同参数的 bicubic、2/3/4/5 taps 的 Lanczos，以及 Spline16、Spline36、Spline64。每个候选会把画面逆缩放到待测高度，再放大回源尺寸并测量重建误差。纵向搜索范围通常是源高度的 40%～98%。

Windows x64 环境配置脚本将上游 R79 wheel 安装到所选 Python。打包后的应用与 VSScript 共用随附的 CPython 运行时和 NumPy 包。切换系统 Python 次版本后，须重新运行环境配置脚本并重新打包应用。

为了缩短耗时，每个核先对居中的半尺寸画面进行步长 4 粗扫，再在粗扫最佳高度附近执行全帧 1p 细扫。前三种优先核必定进入细扫；此后的核如果同条件粗扫得分不足当前最佳粗扫得分的 45%，可以跳过细扫，但仍会报告粗扫结果。全部核报告完毕后，获胜核还会执行一次全帧步长 4 复核，再在其 ±20p 范围内执行全帧 1p 精扫。每个样本工作进程只使用一个 VapourSynth 帧线程，并把帧缓存上限设为 256 MiB，以控制并发时的内存增长。

#### 曲线判定与多帧汇总

对于每条重建误差曲线，getnative 会按照上游方法寻找相邻高度之间明显的误差突降。候选分辨率取突降处的当前高度，主要得分为“前一高度误差 ÷ 当前高度误差”。误差计算中的 5 像素边缘裁剪只用于排除不可靠的画面边缘，不会给检测高度增加或减少 5p；只有找不到可信的尖锐突降时，才使用宽缓谷底作为回退。

排名前排除不稳定或剧烈振荡的曲线尾段，以及固定的 535p～545p 误报带。稳定曲线的上限为“源高度 × 1040 / 1080”，曲线尾段宽度与高分辨率振荡边界也按源高度缩放。1080p 源排除高于 1040p 的值；2160p 源排除高于 2080p 的值，并保留 1080p 附近候选。

核分析前会跳过纯色样本，判断时排除与误差指标相同的 5 像素边缘。这类画面没有可用于估计缩放核或原生分辨率的空间细节。

可用样本按四舍五入后的高度分组。每个样本的权重是 `min(得分, 2) * (高度 / 搜索范围上限)^4`；每组全部样本的权重之和决定获胜组，完全同分时选择更高的高度。最后用获胜组内的加权高度和缩放核票数生成 VPy 参数。

getnative 是启发式估计：清晰线条通常比暗场、字幕、柔和摄影、噪声或混合分辨率素材产生更清楚的曲线，应比较代表性分集的逐核结果。

### 自动生成 VPy 的画面修复设置

压制页的五项控件设置由内置模板生成的脚本中的 `denoise_strength`、`dehalo_strength`、`dering_strength`、`deband_strength` 和 `antialiasing_strength`。自订模板自行定义滤镜参数。控件的启动默认值保存在**高级**设置。

| 控制 | 范围／默认值 | 用途与处理 |
| --- | --- | --- |
| 降噪 | `0.0`–`3.0` / `0.6` | 保守的空间亮度 `nlm_ispc.NLMeans`（`d=0`、小搜索范围），由 Prewitt 遮罩和 `mvsfunc.LimitFilter` 保护。颗粒／纸张纹理变化时降低强度，加大前检查被移除的噪声。 |
| 去光晕 | `0.0`–`1.0` / `0.0` | 针对宽锐化光晕；基于 [abcxyz](https://github.com/xyx98/my-vapoursynth-script) 的亮度降采样／升采样估计，经 `rgvs.Repair` 限制后按强度混合。 |
| 去振铃 | `0.0`–`1.0` / `0.0` | 针对窄 DCT／缩放振铃；`MinBlur`／`HQDering` 风格遮罩排除边缘本身，只在周围混合修复后受限平滑。 |
| 去色带 | `0.0`–`1.0` / `0.5` | YUV `placebo.Deband`，vs-placebo 不可用时使用 CPU 版 `muvsfunc.SmoothGrad`，由柔化的多平面 Prewitt 遮罩恢复边缘／纹理；渐变或特效受损时降低或关闭。 |
| 抗锯齿 | `0.0`–`1.0` / `0.5` | 受限 EEDI2 亮度结果与去色带来源混合；无锯齿的高细节或刻意像素锐利素材可关闭。 |

`0` 关闭单项；去色带／抗锯齿的 `0.5` 是半量混合，`1` 是完整受限结果。其他修复阶段只作用于亮度。去光晕／去振铃从 `0.15`–`0.25` 起步，明确瑕疵经逐帧检查后才用 `0.25`–`0.35`，整片尽量不超过 `0.4`；强度控制混合量，不控制遮罩宽度或光晕半径。

同时启用去光晕和去振铃前，先辨明瑕疵。颗粒、纸张纹理、雨、辉光、线条和高分辨率原画均可能被误判，须检查明暗、纹理及特效场景。半径、遮罩、阈值等内部参数需要逐镜头调整时，使用自定义 VPy。

### 对比图与完整花屏／坏帧检测

**输出对比图**在 `<实际输出目录>/Compare` 保存一组源／成品 PNG，按相同的零基视频帧号选取对应画面。

**检测花屏／坏帧**重新运行压制使用的 VPy，通过 FFmpeg PSNR 将全部输出帧与成品视频比较，同时检查帧数和解码错误。`<实际输出目录>/FrameCheck/<名称>.frame-check.json` 记录 `pass`、`suspect`（低 PSNR）、`fail`（帧数／解码错误）或 `error`（检查器失败）。非通过结果保留输出文件并增加逐行警告，仍需目视检查。

坏帧检测开关位于 Encode，亮度／色度阈值位于**设置 > 高级 > 默认压制设置**。`encode.frame_check_luma_psnr_threshold_db` 和 `encode.frame_check_chroma_psnr_threshold_db` 接受 `0.0`–`100.0`，默认 `30.0`，U/V 共用色度值；任一适用平面低于阈值即视为可疑，提高阈值会增加敏感度和误报。

完整检查会渲染所有 VPy 帧，可能远慢于视频本身的时长；耗时取决于解码器、滤镜、分辨率、存储和运行环境。

### 自动裁剪黑边

自动裁剪黑边默认关闭。程序按每 150 秒一个采样点计算，目标为 4～24 个，分散在全片各段。原盘 M2TS 和 Remux 文件按时间定位。Demux 来源由 BestSource 读取总帧数，裸流没有时长也能按帧采样。帧率优先使用轨道文件名中的值。默认 VPy 会复用采样时建立的索引。沿用内置滤镜并在输出前用 `res = res.std.Trim(first=0, length=360)` 等方式截取开头固定帧数时，Demux 只在截取范围内采样。短压 AVC 或 HEVC 时可仅为视频开头建立索引。VPy 截取只作用于视频，所选音轨和章节仍保留原有长度和时间。

FFmpeg 检测各采样点的有效画面，取所有有效区域的并集，在其他滤镜之前统一裁剪。暗场、片头片尾和叠加元素可能影响判断，请核对裁剪边距和压制后的画面。

裁剪按偶数对齐，各行之间替换或移除已有受管理块。自定义 VPy 必须具有安全的 `src8`／`res` 插入边界；边界不明确，或非受管理的 `Crop`／`CropAbs` 与非零自动裁剪同时存在时，该行会失败，以避免位置不明或重复裁剪。

### HDR 转 SDR

在**原盘压制**的**输出对比图**下方勾选**HDR 转 SDR**，即可对整个批次的 CPU 和 GPU 压制生效。默认关闭，可在**设置 > 高级 > 默认压制设置**调整默认值。

预览与压制都将 HDR 画面映射到 BT.709。HDR10 和 HDR10+ 使用 PQ 画面，HLG 使用其原有的 HLG 传递函数。UHD Blu-ray 原盘的 Dolby Vision 使用 Profile 7 的 HDR10 兼容基础层。Remux 来源优先使用兼容基础层，Profile 5 使用解码器提供的 RPU 和支持 Vulkan 的 vs-placebo 重建色彩。成品使用 SDR 色彩标记，主动省略的源 HDR 元数据和 FEL 残差属于预期的转换结果。

### 自动 HDR 元数据处理

x265 10-bit 对 Dolby Vision 输入准备基础层和 profile 8.1 RPU 供编码使用；FEL 图像残差无法利用。Profile 8 要求 HEVC Main10 基础层，见 [Dolby 规范第 3.1 节的配置表](https://professional.dolby.com/siteassets/content-creation/dolby-vision-for-content-creators/dolbyvisioninmpegdashspecification_v2_0_public_20190107.pdf)。MEL／FEL 的含义和转换条件见 [Dolby Vision 分层](Media-Formats-and-Dolby-Vision.zh-Hans.md#dolby-vision-基础)，编码器与位深选择见[本页编码器对照](#选择-h264h265-还是-av1)。

启动编码器前，BluraySubtitle 会抽查输出 0 的首帧、中间帧和末帧。稳定的 `_ColorRange`、`_Primaries`、`_Transfer`、`_Matrix` 和 `_ChromaLocation` 属性优先于来源元数据，缺失属性则回退到来源；抽查值不一致时当前行会停止。

实际来源带有 HDR10+ 时，x265 10/12 位 4:2:0 压制会提取经过校验的 JSON，并对照 VPy 输出检查元数据帧数。x265 声明支持 `--dhdr10-info` 时在压制中写入；缺少该参数或原生验证失败时，改由 `hdr10plus_tool` 执行经过验证的后注入。失败时会省略动态元数据继续压制，并保留非空 JSON 供诊断；使用该流程的自定义脚本必须保持帧顺序。

双层 Dolby Vision 原盘使用 BL 压制，从 EL 提取 RPU，编码后由 `dovi_tool` 注入。Remux 来源在 x265 支持 RPU 输入且该行已有 VBV 和母版显示参数时使用原生写入，其余情况或原生验证失败时改用后注入。

同时保留 HDR10+ 和 Dolby Vision 时，程序在最后一次注入后、最终混流前检查 HEVC 中的两种元数据。

硬件压制使用 10 位 4:2:0 HEVC 保留 HDR10+ 和 Dolby Vision，并将兼容的 HDR10 母版显示和亮度元数据写入 Matroska 视频轨。编码后，`dovi_tool` 和 `hdr10plus_tool` 分别向临时 HEVC 注入相应元数据。新码流通过校验并确认已有的 Dolby Vision 元数据仍在后，才会替换上一份码流。

所选输出无法保留全部来源 HDR 元数据时，程序仍按所选设置继续压制。例如，8 位输出会省略自动写入的母版显示和亮度元数据。4:2:2 或 4:4:4 输出时会省略自动写入的 Dolby Vision 和 HDR10+ 元数据。完成报告会列出省略项。元数据工具处理失败时也会留下诊断报告并保留有效的编码视频。

自动裁剪改变编码尺寸时，程序会按实际裁剪值调整每个 Dolby Vision L5 有效画面 preset，再把所得 Profile 8.1 RPU 交给 x265 原生写入或后注入。因此，手工提供 RPU 不能与自动裁剪同时使用。HDR10+ 在此流程中没有对应的裁剪偏移编辑：程序保留来源亮度统计，不在裁剪后重新测量。

最终 MKV 发布后，BluraySubtitle 会反向探测由程序自动补充的静态字段，并再次检查当前启用的动态元数据。Dolby Vision 必须报告 Profile 8，且 RPU 帧数必须与 VPy 输出一致。不匹配时保留 MKV，记录一份不覆盖已有文件的警告报告，并继续处理后续行。

输出 MP4 时，以上检查在发布前执行。FFmpeg 提取 Annex B 裸流供动态元数据工具校验。封装或校验失败时，该行回退到 MKV。将鼠标悬停在输出文件名上可查看原因。详见 [MP4 封装测试](../development/media-pipeline-and-tool-selection.zh-Hans.md#mp4-封装测试)。

## VFR 视频与时间轴

CFR 与 VFR 压制均保留 Remux 来源的逐帧显示时间戳及视频起始偏移。VFR 各帧的实际时间位置由时间戳决定，不能仅凭名义帧率判断时间轴是否一致。

### 实现说明

原盘和 Demux 视频裸流按 VPy 的帧数、帧率和起始偏移建立时间轴。MP4 输入先由 FFmpeg 在输出目录中生成临时 Matroska 副本，执行期间需要为当前行预留副本空间。Remux 来源通过 `mkvextract timestamps_v2` 提取视频显示时间戳。对于每个解码帧对应两个时间戳的隔行 AVC，保持帧数的脚本使用每对场的首个时间戳。封装时通过 `mkvmerge --timestamps` 写入时间轴。

[开头截取测试](../../README.zh-Hans.md#如何快速测试压制不跑完整片)按实际输出帧数读取所需时间戳及结束边界。无法取得来源帧数或时间戳需要高于微秒的精度时，使用整轨提取。

## 隔行、胶转磁与混合 cadence 来源

自动生成的 VPy 无法为所有来源安全地选择同一种自动处理。`_FieldBased` 可以说明某帧是逐行（`0`）、下场优先（`1`）或上场优先（`2`），却不能说明场结构为什么存在。真隔行摄像或视频素材需要反交错；3:2 胶转磁的电影或动画通常需要场匹配后抽帧（IVTC）；逐行、胶转磁和隔行片段混合时，还可能需要按范围分别处理。盲目使用 QTGMC 可能产生不必要的双倍帧率或保留胶转磁顿挫，盲目 IVTC 则可能丢掉真实运动场。容器元数据也可能错误，因此应逐帧检查有代表性的运动、摇镜和片尾，确认场序与 cadence，而不能只相信一个元数据标签。

改变帧数的反交错、IVTC 和混合 cadence 处理应先在外部完成，并将时间戳及音轨同步处理后的逐行文件作为新的压制来源。以下是外部预处理的参考：对确实为真隔行的素材，可以从以下 QTGMC 配置开始：

```python
import havsfunc as haf

# 上场优先使用 TFF=True；下场优先使用 False。
# FPSDivisor=1 把两个时间场都保留为双倍帧率逐行视频。
src8 = haf.QTGMC(src8, TFF=True, Preset="Slower", FPSDivisor=1)
src8 = src8.std.SetFrameProps(_FieldBased=0)
```

只有明确需要单倍帧率逐行结果并检查过运动后，才改用 `FPSDivisor=2`。对规则的 3:2 胶转磁，请安装 VIVTC 等场匹配插件，改用场匹配与抽帧路径，例如：

```python
matched = core.vivtc.VFM(src8, order=1)  # order=1 为 TFF，order=0 为 BFF
src8 = core.vivtc.VDecimate(matched)
src8 = src8.std.SetFrameProps(_FieldBased=0)
```

不能只清除 `_FieldBased`；那只会改元数据，不会重建逐行画面。反交错或 IVTC 应放在位深转换、getnative／descale、降噪和其他修复之前。混合 cadence 应拆分或按条件替换受影响范围，而不是把一种滤镜强制用于整段。完整压制前要预览梳齿、运动 cadence、淡入淡出和滚动 Staff，并核对输出帧率、时长与音画同步。外部预处理使用的 VapourSynth 运行时必须具备 QTGMC／VIVTC 及其依赖。

## 默认脚本使用的插件

默认脚本是可用起点，不是适合所有片源的通用修复方案。它只接受逐行视频，遇到隔行来源会明确报错，而不会按逐行素材错误处理。L-SMASH 索引保存在系统临时目录，不会尝试写入可能只读的原盘来源旁边。启用原生逆缩放时，只有亮度使用检测到的 descale 核；色度按蓝光左侧采样位置缩放，并用重建差异遮罩在片尾文字等最终分辨率合成区域恢复原始 YUV 平面。当前滤镜链包括：

片尾 Staff、画内文字和已经烧录在来源中的字幕并不是通过 OCR 或语义识别。启用原生逆缩放后，脚本会比较原始 16 位亮度与“先逆缩放到检测出的原生高度、再重建到输出尺寸”的亮度，二值化绝对差超过 2 个 8 位码值（换算到 16 位）的区域，再执行两次扩张和一次 Inflate。滤镜与缩放完成后，遮罩白区会恢复原始 YUV 平面。最终母版分辨率才合成的文字通常无法通过原生高度路径准确重建，所以滚动 Staff 和内封硬字幕通常会被保护。细纹理、锐化、线稿或噪点也可能触发同一遮罩；这是有意保留来源的误报，并不是文字分类。可选的外挂 ASS／SSA／SRT 内嵌字幕属于另一条路径，会由 `assrender.TextSub` 直接读取所选字幕文件渲染，不需要识别画面文字。

| namespace／包 | 默认脚本中的作用 |
| --- | --- |
| `bs.VideoSource` | 原盘视频裸流，索引保存在任务目录 |
| `lsmas.LWLibavSource` | MKV 等容器 |
| `fmtc` | 位深转换和重采样 |
| `descale` | 按检测到的原生分辨率执行可选逆向缩放 |
| `nlm_ispc` | 降噪 |
| `placebo`、`muvsfunc.SmoothGrad` | Vulkan 或 CPU 去色带 |
| `mvsfunc.LimitFilter` | 参照原始 clip 限制滤镜改动 |
| `eedi2` | 边缘导向抗锯齿 |
| `rgvs.Repair` | 约束修复后的平面 |
| 内置 `std` 与 `resize` | 平面操作、格式安全缩放和输出构建 |
| `assrender.TextSub` | 可选 ASS/SSA/SRT 内嵌渲染 |

插件可用性取决于运行环境。所需插件或 Python 模块缺失时，脚本会在求值阶段失败；环境配置脚本和“外部工具”设置决定实际使用哪个运行时。

## 常见的其他 VapourSynth 插件

自订脚本经常使用不同的滤镜链。常见类别包括：

| 任务 | 常见示例 | 主要注意事项 |
| --- | --- | --- |
| 源读取 | BestSource、L-SMASH-Works、FFMS2 | 索引和时间戳行为并不相同 |
| 去隔行／IVTC | QTGMC、VIVTC、TIVTC | 必须先确认场序和 cadence |
| 缩放／逆向缩放 | `resize`、fmtconv、descale、基于 zimg 的 helper | 保持 range、matrix、chroma location 和宽高比 |
| 降噪 | BM3D 系列、DFTTest、KNLMeansCL/NLMeans、基于 MVTools 的滤镜 | 过度降噪会破坏纹理和颗粒 |
| 去色带 | neo_f3kdb、libplacebo | 需要适量颗粒／dither 避免再次量化出色带 |
| 抗锯齿 | EEDI2/EEDI3、NNEDI3/ZNEDI3、基于 sangnom 的 helper | 只有线条需要修复时应配合 mask |
| 字幕渲染 | assrender／基于 libass 的滤镜 | 字体和脚本分辨率会影响排版 |

这些名称是生态中的常见选项，不代表 BluraySubtitle 保证提供全部依赖。自订脚本应自行负责插件依赖和输出正确性。

环境配置脚本会编译 CPU 版 NNEDI3 插件 ZNEDI3，自订 VPy 可调用 `core.znedi3.nnedi3`。

随附的 `vsmlrt.py` 提供 Python 接口。运行使用 VSMLRT 的 VPy 时，需自行构建适用于当前平台和架构的推理后端，将它及其依赖安装到 BluraySubtitle 使用的 VapourSynth 运行时，并准备所需模型。 [VSMLRT 上游](https://github.com/AmusementClub/vs-mlrt)

## 延伸阅读

H.264、H.265、AV1、x265、SVT-AV1 和 VapourSynth 的规范与手册链接见 [参考资料](References.zh-Hans.md)。
