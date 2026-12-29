# 媒体格式、字幕与 Dolby Vision

[English](Media-Formats-and-Dolby-Vision.md) | 简体中文

本页汇总蓝光原盘和 BluraySubtitle 中常见的格式。“格式”可能指容器、编解码器、基本流表示或字幕模型，因此每一节都会明确其所在层次。

## 视频格式

| 编码 | 常见用途与特征 |
| --- | --- |
| MPEG-2 Video | 早期蓝光有损视频，压缩效率低于 AVC／HEVC |
| VC-1 | 早期蓝光有损视频，通常用于重混流或解码而非新压制目标 |
| AVC / H.264 | 常见 1080p 蓝光视频，通常为 8-bit 4:2:0；常规原盘发行使用有损编码 |
| MVC | AVC 立体扩展：基础视图加依赖视图，可通过扩展／子路径寻址 |
| MGVC | 松下的色深扩展。程序根据原盘根目录下的 `KDM` 控制文件识别，只处理普通 AVC 视频。 |
| HEVC / H.265 | UHD 蓝光主要编码，常见 10-bit 4:2:0 及 Rec. 2020／HDR 信令 |
| AV1 | 项目通过 SVT-AV1 提供的压制目标，不是这里的 BDMV／UHD-BD 来源编码 |
| [FFV1](#ffv1) | 用于归档和中间文件的无损视频编码 |
| [Apple ProRes](#apple-prores) | 用于剪辑和后期制作的高画质视频编码 |

编码名称标识位流，x264、x265、SVT-AV1 则是编码器实现。输出位深、兼容性及 Dolby Vision 限制见[编码器选择](Video-Encoding-and-VapourSynth.zh-Hans.md#选择-h264h265-还是-av1)。

### 蓝光 3D 与 MVC

蓝光 3D 的 AVC 主视角可以独立播放，MVC 副视角依赖主视角。程序根据播放列表的立体视频轨道表和子路径关联两眼，副视角片段不单独列入 SP。即使原盘有交错存储的 SSIF 文件，仍需保留播放列表引用的两眼 M2TS 和对应的 CLPI。

- **原生 3D Remux** 根据播放项、角度和时间戳配对两眼，将同一帧的 AVC 与 MVC 画面写进同一条 MKV 视频轨。`StereoMode` 为 13 时主视角是左眼，为 14 时主视角是右眼。关闭保留选项或选择 2D 压制时只使用主视角。
- **mpv 播放** 默认使用 2D。从 BluraySubtitle 启动 mpv 后，在 MVC 正片上选择左右或上下格式时，程序只读取播放位置附近几秒的码流。原盘按播放项和 CLPI 索引读取，原生 MKV 按关键帧定位。播放器保留原音轨、字幕和章节，通过本机临时视频轨接收双眼画面。`gpu` 和 `gpu-next` 分别在两眼相同的位置绘制文字与 PGS 字幕。切回 2D 后停止双眼解码。原盘交互菜单使用 2D。
- **左右或上下压制** 支持 MVC 原盘和带上述标记的 AVC＋MVC 单轨 MKV。每只眼分别执行滤镜和缩放，再按左眼在前的顺序拼接。每眼 1920×1080 时，左右格式为 3840×1080，上下格式为 1920×2160。普通 2D 片源保持单画面。

双眼压制使用 [mvc-source](https://github.com/jens-duttke/mvc-source) 和 [edge264-mvc](https://github.com/jens-duttke/edge264-mvc)。旧环境缺少插件时请重新运行安装脚本。自定义 VPy 需像默认脚本一样，将变量 `a` 作为视频源滤镜的第一个参数。若两眼无法配对，请检查副视角文件和播放列表，或选择 2D 输出。

### FFV1

FFV1 是一种无损帧内编码。解码能精确还原送入编码器的像素样本，适合归档视频，或保存经过处理的中间文件供后续使用。在 BluraySubtitle 中，无损保存的对象是经过滤镜处理和像素格式转换后送入编码器的画面。 [FFV1 规范（RFC 9043）](https://www.rfc-editor.org/rfc/rfc9043.html)

### Apple ProRes

Apple ProRes 是一组面向剪辑和后期制作的有损帧内编码。每帧可独立解码，便于定位和拖动预览。10 位 ProRes 422 系列采用 4:2:2 色度抽样，按目标码率从低到高分为 Proxy、LT、422 和 HQ。ProRes 4444 和 4444 XQ 采用全分辨率 4:4:4 色度，每个图像分量最高 12 位，并可携带 Alpha 通道。XQ 的目标码率高于 4444。 [Apple ProRes 白皮书](https://www.apple.com/final-cut-pro/docs/Apple_ProRes.pdf)

BluraySubtitle 按[视频压制设备](Video-Encoding-and-VapourSynth.zh-Hans.md#视频压制设备)列出可用的 FFV1 和 ProRes 组合。

### 像素格式不等于编解码格式

`yuv420p`、`yuv420p10le`、8-bit、10-bit、4:2:0、limited range、Rec. 709、Rec. 2020 等描述的是解码样本表示和色彩信令，不能与编解码器名称混为一谈。

相关概念包括：

- **位深（bit depth）**：每个分量的编码位数；
- **色度抽样（chroma subsampling）**：降低色度分辨率，例如 4:2:0；
- **色彩原色（primaries）**：RGB 原色的色度坐标；
- **传输特性（transfer characteristics）**：信号码值与光之间的映射；
- **矩阵系数（matrix coefficients）**：RGB 与亮度／色度分量之间的转换；
- **色彩范围（range）**：limited/video range 或 full range。

这些标签必须与信号含义匹配。重混流应保留正确的信令；重新编码则必须显式生成或复制正确的输出元数据。

## 音频格式

| 格式 | 压缩方式与特征 |
| --- | --- |
| PCM / Blu-ray LPCM | 未压缩样本；蓝光增加帧结构／声道布局。常见 48/96/192 kHz、16/24 位，有效精度可能低于标称位深。 |
| FLAC | 无损压缩 PCM；压缩等级影响耗时／体积，不影响解码质量。 |
| AC-3 / Dolby Digital | 有损兼容音频，蓝光上常与 TrueHD 交织存储。 |
| E-AC-3 / Dolby Digital Plus | 比 AC-3 提供更多能力的有损 Dolby 格式，用于流媒体及蓝光主／次音频。 |
| TrueHD / MLP | 基于 Meridian Lossless Packing 的无损声道音频，可独立存在或与 AC-3 交织；可携带 Atmos 对象、声床及渲染元数据。 |
| DTS core | 面向旧解码器的有损兼容层。 |
| DTS-HD High Resolution | DTS core 的有损扩展。 |
| DTS-HD Master Audio | 无损残差加兼容有损核心，完整解码器可重建母版。 |
| AAC | 有损的 AAC-LC 输出。在高级设置中选择 [AAC 编码器和码率](../development/media-pipeline-and-tool-selection.zh-Hans.md#aac-编码器)。 |
| Opus | 有损压制目标；自动码率在不超过两声道时为 128 kbps，更多声道为 256 kbps。 |

FLAC 保留解码 PCM，不保留 DTS:X 或 TrueHD Atmos 对象元数据。项目的 FLAC 输出遵循有效样本位深，转换控制见 [README](../../README.zh-Hans.md#音频控制)。

原盘提取会尝试修复 TrueHD 等音轨。若完成报告中有补静音，即使时长吻合也可能听不到原来的对白。未补齐的损失仍可能造成偏移。详见[音频修复与编排空档](../development/media-pipeline-and-tool-selection.zh-Hans.md#音频修复与编排空档)。

## 音频 core 与 extension

“Core” 不一定表示原盘中一条独立可选的轨道。它可以是复合编码呈现内部的兼容子流。不同工具可能显示为：

- 一条逻辑 TrueHD/DTS-HD 轨道；
- 无损呈现与兼容 core 分开显示；
- 工具不支持扩展解析时只显示 core。

因此，不能仅凭某个工具显示的轨道数量判断物理流布局。

## 无损音频转换决策

项目的转换策略可以概括为：

| 源系列 | 可能目标 | 损失模型 | 项目说明 |
| --- | --- | --- | --- |
| LPCM | FLAC | PCM 表示间无损转换 | 由无损音频选项控制 |
| FLAC | FLAC | 无损 | 通常直接复制，除非处理过程要求重编码 |
| TrueHD/MLP 或 DTS-HD MA | FLAC | 对正确解码后的声道呈现无损 | 沉浸式变体需要明确启用 |
| DTS core / DTS-HD HR | 不变 | 源本来有损 | 排除在自动无损转换之外 |
| 无损源 | AAC/Opus | 有损 | 仅用于 Encode，并按所选策略执行 |
| AC-3/E-AC-3/AAC/Opus | 不变 | 不产生新的编解码世代 | 所选有损音频通常原样保留 |

### 提取损失与转换校验

提取、解码和编码分别检查。例如，播放列表中的一段音频应有 100 秒，提取后只剩 98 秒。程序会报告这段音频缩短了 2 秒。若解码得到的 PCM 为 48 kHz、每声道 4,704,000 个样本，FLAC 也必须保留这 4,704,000 个样本。即使只差一个样本，整条轨道也会回退。原本缺少的 2 秒不会引起第二次回退。

- 原盘提取按各连续区间的播放范围和 tsMuxer 交付的样本数计算短缺，排除起始偏移和编排空档。解码时再检查输入与 PCM 的时长差。超过 0.1 秒的短缺会提示。[修复和补静音](../development/media-pipeline-and-tool-selection.zh-Hans.md#音频修复与编排空档)另有计数。
- FLAC 逐段核对采样率、声道数和每声道样本数。带空档的轨道还要验证各段起点。某段多出的样本不能抵消其他段缺少的样本。
- AAC 和 Opus 按每段的 PCM 时长减去转换结果时长，取最大正差。超过设置阈值（默认 1 秒）时保留整条原音轨。若两段分别短 0.6 秒和 0.7 秒，判断值为 0.7 秒。
- 从已有 MKV 压制时，程序[读取空档记录或检测时间戳间断](../development/media-pipeline-and-tool-selection.zh-Hans.md#4-轨道处理和输出)，再按实际解码的 PCM 校验转换结果。

## Demux 与重新封装

Demux 在封装前导出所选轨道，允许不选视频。输出名末尾的 `.*` 代指各轨道的后缀。同一集的文件共用前缀，例如 `EP01.T02.eng DELAY 32ms - Commentary.ac3` 和 `EP01.chapters.txt`。文件名容纳不下的轨道信息保存在同编号的文本文件中。

分段音频可用单轨 MKA 保留片段之间的空档。文件名中的延迟只决定整条轨道的起点。若编辑时已把延迟写入轨道时间轴，导入后请将该轨道的延迟设为 0。

重新封装和压制的 Demux 来源共用轨道表，支持本程序、eac3to 和 DGDemux 的常见命名。各子目录分别匹配轨道、章节和封面，输出文件名相同的轨道按表格顺序封装。输出保留相对目录，复制附带文件，跳过未勾选的轨道。

## 有序章节与多版本

Matroska 的一个版本（Edition）描述一条播放顺序。有序章节允许回到同一文件的较早位置，也可以通过 Segment UID 引用另一个 MKV 的片段。例如两个版本分别播放 A–B–C 和 A–D–C，A、C 各存一份即可。容器显示的总时长可能长于任一版本。请用 mpv 等支持有序章节的播放器切换版本。忽略播放顺序的播放器可能在默认版结束后继续播放差异片段。

原盘 Remux 和压制的两种 MKV 模式都按每个输出区间检查已选轨道。若编码、声道布局、采样率或视频格式在播放项之间发生变化，程序会分开处理相应区间。处理后参数兼容时仍合并到一个文件。若差异仍在，请打开主文件 `Film.mkv`，并将 `Film.segments.01.mkv` 等编号文件与它放在同一目录。不支持有序章节的播放器可能只播放第一段。

在原盘 Remux 或压制中选择**多版本 MKV**，程序会自动合并识别出的画面版本。先选封装格式或先加载原盘都可以。程序会检查不同播放列表中共用的视频区间和不同的画面。若原盘菜单明确标出另一版完整单集，可用同卷其他集的共用区间确认两条列表的对应关系，输出仍只包含这一集。同一播放列表的不同角度也可以各自作为一个版本。第一条正片提供文件名和选轨，多角度原盘以“角度”列中选定的画面为默认版本。点击**选择版本…**可以取消某个版本或修改名称。

每个版本保留自己的章节。默认版完整存放，其他版本复用同一 M2TS、同一时钟上重叠的区间，也可以只使用长片段中的一部分。差异画面通常写入同一个文件。原盘 Remux 选中杜比视界增强层时，默认启用片段链接，避免部分播放器在同一文件内跳转播放 Profile 7 时跳帧。可在**选择版本…**中更改。启用片段链接后，差异画面写入同目录的 `<文件名>.segments.mkv`。移动时请带上两个文件。打开主文件可播放默认版，单独打开链接文件只能按存储顺序看到差异片段。

各版本须使用兼容的轨道。悬停正片文件名可以查看哪些默认轨道因无法共用而取消勾选。如果手动选轨与其他版本不兼容，请在开始前打开**选择版本…**核对。短片段内的静音或重复不能代表整条音轨，因此分组输出保留这些音轨。分组前请关闭音频间隙导出。

内封字幕随各版本的画面片段播放。多个版本时长一致，且所有共用片段在各版本中播放的时间相同时，可以共用一份字幕文件。请确认对白和画面文字也与各版相符。软字幕和硬字幕支持 SRT、ASS 和 SSA，跨过切点的字幕会在下一段继续显示。ASS 的定时特效可能在切点重新开始。压制选择外挂时，只在主文件旁复制一份字幕。不同时间轴的版本可使用原有内封字幕，或逐个展开后分别配字幕。

以原盘为来源压制时，程序按同一行的设置分别压制完整默认版和其余实际需要的片段。若原盘用另一条完整视频替换一集，则整集压制两次。程序不会在不同视频文件中查找相同帧。

原盘自带的完整 NC 版可以和正片共用评论音轨。请勾选正片的 LPCM 音轨，并在 SP 表中勾选对应的 LPCM 评论版。程序先检查单集时长、集内章节点和共用画面的位置，再逐采样核对差异片段与正片对应区间的正常音轨。核对通过后，差异片段取用原评论音轨在对应时段的采样。规划时无法匹配的独立评论版仍作为 SP。封装中若音频核对失败，则停止该输出，避免评论错位。程序不会用单独的特典替换 OP 或 ED。

以现有 MKV 为压制来源时，程序在同目录按 UID 查找链接文件并核对所选版本。UID 缺失或不唯一、轨道不兼容、嵌套引用其他版本都可能导致无法展开。普通 MKV 和 MP4 按所选顺序输出。切点不在可独立解码的帧上时，SDR 可能需要较大的无损临时文件。若展开会丢失 HDR 或 Dolby Vision 元数据，程序会报错。选择**多版本 MKV** 可以保留全部版本，并将链接片段收进同一文件。

## 字幕模型

字幕大体分为两类：

- **文本字幕**：容器保存文本、时间以及可选的样式指令；
- **位图字幕**：流提供图片、调色板、位置和显示合成信息。

### SRT

SubRip（`.srt`）由多个字幕块组成，块之间用空行分隔。一个普通字幕块包含：

1. 十进制序号；
2. 以 `-->` 分隔的开始和结束时间；
3. 一行或多行正文；
4. 表示该字幕块结束的空行。

```srt
1
00:00:01,000 --> 00:00:03,500
第一行字幕
第二行字幕

2
00:00:05,250 --> 00:00:07,000
下一条字幕
```

惯用时间格式为 `HH:MM:SS,mmm`，其中 `mmm` 是毫秒。序号表示文件顺序，不是呈现时间；裁切或拼接后，工具通常会重新编号。SRT 没有统一的复杂样式系统。部分渲染器接受少量类似 HTML 的标签，但支持并不一致，不能用它保证精确排版。

SRT 文件内部通常也不能可靠声明字符编码，交换时最安全的选择是 UTF-8。BluraySubtitle 的转换路径会尝试多种 Unicode 与旧式编码来读取已有文件，但新建文本应尽量使用 UTF-8。

SRT 作为 `S_TEXT/UTF8` 存入 Matroska 后，时间由容器 block 的时间戳和时长表示，block payload 只保存 UTF-8 字幕正文，而不是把完整 `.srt` 文件原样塞进轨道。

### ASS 与 SSA

Advanced SubStation Alpha（`.ass`）和 SubStation Alpha（`.ssa`）是支持复杂样式、定位、变换、绘图、卡拉 OK 和字体依赖的文本格式。正确渲染可能需要附件字体或已安装字体。

**生成合并字幕**会逐行显示 ASS 和 SSA 缺失的字体，包括压缩包内的字幕。点击**缺失字体**可查看并复制报告。检查使用系统字体和[原盘 DIY 的 ASS 附加字体目录](Blu-ray-DIY.zh-Hans.md#选择字幕格式)。补充字体后点击**重新检查字体**。缺少字体不影响文本合并。

ASS 文件由多个具名 section 组成，最重要的是：

| Section | 内容 |
| --- | --- |
| `[Script Info]` | 脚本类型、标题、脚本分辨率、换行方式等全局设置 |
| `[Aegisub Project Garbage]` | 可选编辑器状态，不属于呈现内容 |
| `[V4+ Styles]` | 一个 `Format:` 字段表，以及多条具名 `Style:` |
| `[Events]` | 一个 `Format:` 字段表，以及 `Dialogue:` 和可选 `Comment:` |

最小示例如下：

```ass
[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,60,&H00FFFFFF,&H00000000,&H80000000,0,0,1,3,1,2,60,60,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:04.50,Default,,0,0,0,,第一行\N第二行
```

`Format:` 声明字段顺序，所以解析器应按它读取，不能假设所有文件使用同一固定布局。最后一个 `Text` 字段本身可以包含逗号。ASS 时间通常使用 `h:mm:ss.cc`，精度是百分之一秒，而不是 SRT 的毫秒。`\N` 表示强制换行。花括号中的 override tag，例如 `{\i1}`、`{\pos(960,900)}` 或 `{\fad(200,200)}`，可以只对某段事件改变样式、位置、动画、绘图和卡拉 OK 效果。

`PlayResX` 与 `PlayResY` 定义脚本坐标系；只修改它们而不同比例调整样式和位置，会改变最终排版。样式的 `Fontname` 和行内 `\fn` 标签引用字体内部家族名称，它可能与字体文件名不同，因此分发所引用字体也是保留 ASS 呈现的一部分。

ASS/SSA 可以：

- 作为 Matroska 软字幕轨保存；
- 作为外挂字幕发布；
- 渲染到视频，或转换为位图字幕格式。

在 Matroska 中，`S_TEXT/ASS`／`S_TEXT/SSA` 的全局脚本和样式 section 保存在 codec private data 中，每个事件则存入带时间的 block。字体应作为普通 Matroska 附件保存，而不是使用旧式 uuencode `[Fonts]` 数据。

Linux 下播放时可参考[安装字幕字体](#安装字幕字体)。

### PGS / Presentation Graphics

PGS 是蓝光的位图呈现字幕系统。裸 PGS 流通常存储在 `.sup` 文件中。它不是文本，若没有 OCR 或手工重建就无法像文本一样编辑。

SUP 数据包通常以以下结构开始：

```text
"PG" magic
PTS（32-bit，90 kHz）
DTS（32-bit，90 kHz）
segment type
segment length
segment payload
```

重要 segment type 包括：

| 类型 | 名称 | 用途 |
| ---: | --- | --- |
| `0x14` | PDS | Palette Definition Segment，调色板定义 |
| `0x15` | ODS | Object Definition Segment，包含 RLE 位图 |
| `0x16` | PCS | Presentation Composition Segment，呈现合成 |
| `0x17` | WDS | Window Definition Segment，窗口定义 |
| `0x80` | END | 一个 display set 结束 |

一个渲染后的字幕事件由完整 display set 组合而成，不是单个独立图片数据包。合成状态可以获取、更新、复用或清除对象。因此，裁切或拼接 PGS 时必须调整时间戳，并保留渲染各 display set 所需的定义。

### IGS / Interactive Graphics

IGS 是交互菜单图形，不是普通 PGS 字幕；合成方式及图像提取限制见 [HDMV／BD-J 菜单](Blu-ray-Disc-Structure.zh-Hans.md#hdmvbd-j-菜单与-igs)。

### TextST

TextST 是 stream type `0x92` 对应的蓝光文本字幕格式。尽管 SRT、ASS 和 TextST 都与文本有关，它们仍是不同格式。

## 软字幕、硬字幕与外挂字幕

| 封装方式 | 结果 | 能否关闭？ | 播放时是否需要渲染器／字体？ |
| --- | --- | ---: | ---: |
| 外挂 | 独立字幕文件 | 是 | 通常需要 |
| 软字幕 | MKV 内的字幕轨 | 是 | 文本字幕通常需要 |
| 硬字幕 | 已编码进视频像素 | 否 | 编码完成后不需要 |

ASS 转 PGS 会保留字幕可选择性，但会按指定分辨率和帧率／时间模型栅格化外观。硬字幕则直接栅格化进视频，再参与视频编码。

## 原盘合并字幕播放

内置 mpv 会随播放列表切换合并字幕，返回原盘菜单时卸载自动添加的字幕。多个版本可在字幕菜单中切换，原盘字幕仍可选。手动指定的字幕和分集预览的偏移优先。

- **BDMV** 优先读取 `BDMV/PLAYLIST` 中与播放列表同名的字幕，例如 `00001.chs.ass` 和 `00001.cht.srt`。没有匹配文件时再查找原盘文件夹旁的副本。
- **蓝光 ISO** 在镜像旁查找字幕。例如 `Disc.iso` 的 `00001.mpls` 对应 `Disc_00001.chs.ass`。没有播放列表编号的 `Disc.chs.ass` 跟随程序中唯一勾选的正片。独立播放时按最长标题匹配，多版本原盘建议在文件名中带上播放列表编号。

独立安装的 Windows 版 mpv 可将 `bluray_subtitles.lua` 从打包版的 `_internal/mpv-defaults/scripts` 或源码的 `tools/mpv` 复制到 `%APPDATA%/mpv/scripts`。mpv-lazy 使用播放器目录下的 `portable_config/scripts`。重启播放器后生效。没有交互菜单支持的 mpv-lazy 版本可直接播放标题。

## 外挂章节与 MKV 章节

| 同名外挂 | 用途 |
| --- | --- |
| `EP01.pbf` | PotPlayer 书签，时间精度为毫秒。按 `H` 查看。装有 `bluray_chapters.lua` 的 mpv 和 mpv-lazy 也能读取。 |
| `EP01.chapters.ffmetadata` | 供 mpv 使用，保留原盘 90 kHz 时间轴上的章节点。 |
| `EP01.chapters.xml` | Matroska 章节，可用 MKVToolNix 封装，也可由装有配套脚本的 mpv 和 mpv-lazy 直接加载。 |

内置 mpv 已包含 `bluray_chapters.lua`。独立播放器可按[相同方法](#原盘合并字幕播放)安装该脚本。播放 `EP01.mkv` 时，脚本依次查找 `EP01.pbf`、`EP01.chapters.xml`、`EP01.xml`、`EP01.chapters.ffmetadata`、`EP01.ffmetadata`。手动指定的 [mpv 章节文件](https://mpv.io/manual/stable/#options-chapters-file)优先。

读取 XML 时，脚本优先选用默认的可见章节版本，否则取首个可见版本。嵌套章节在同一条时间轴上显示，每章取首个可用标题。

直接编辑 MKV 时，保留原有章节会把新章节设为默认版本，原有章节另存为独立版本。替换模式只写入新章节。撤销前核对文件标识、长度和改动区间，恢复时只写回这些区间。下一次直接编辑会覆盖撤销记录，生成外挂文件不影响该记录。

## mpv 界面语言

从 BluraySubtitle 启动播放时，可在[对比和编辑语言](../../README.zh-Hans.md#界面与设置)中选择 **mpv** 分组。右键菜单、播放控件和脚本提示共用一份播放器语言文件。每条文案占一行，翻译时保留 `%s` 占位符和 `&S` 等菜单快捷键标记。

直接翻译文件时，将内置语言目录中的 `mpv/English.txt` 复制到 `config.json` 旁的 `languages/mpv` 目录，文件名与界面语言一致，例如 `Français.txt`。uosc 优先使用自带的对应语言，可逐条覆盖。没有可用译文时显示英文。修改后重新启动播放即可生效，正在播放的窗口沿用原设置。

## mpv 进度条预览

随附的 uosc 和 thumbfast 支持普通视频、BDMV 和 ISO 的悬停预览。原盘预览跟随当前播放列表，交互菜单中暂停显示。MVC 片源预览单眼画面。已有自定义缩略图引擎的配置沿用原引擎。播放与输出的选轨差异见[原盘播放与预览](../development/media-pipeline-and-tool-selection.zh-Hans.md#mpv-原盘播放与预览)。

## Linux 桌面 mpv 播放

Linux 打包版自带 uosc、mpv-lazy 预设和着色器，以及中英文右键菜单。从源码运行时，先运行 [Linux 安装脚本](../../README.zh-Hans.md#setup_linux_environmentshlinux-运行环境脚本)，再重新打开 mpv。从 BluraySubtitle 启动播放时，右键菜单和 uosc 播放控件跟随当前界面语言。源码安装后直接打开 mpv 时，默认使用安装时选择的语言。默认菜单和控件根据当前显示器 DPI 缩放。

### 画质、字幕与着色器

- 右键打开 **mpv-lazy**，即可应用画质或字幕预设，也可以通过对应的**还原应用前**菜单项恢复。画质预设开启显示同步插值，并将着色器列表设为 QCOM 缩放锐化。字幕预设调整字号、描边、颜色和轨道偏好，沿用播放器当前字体。
- 在 **mpv-lazy → 着色器** 中，可逐项开关着色器或清空列表。放大类着色器在满足缩放条件时生效。k7 modernAnime 等计算着色器需要渲染后端和驱动支持对应的 GPU 功能。叠加多个开销较大的着色器可能导致掉帧。[mpv-lazy 着色器说明](https://github.com/hooke007/mpv_PlayKit/wiki/4_GLSL)
- 选择**保存为默认设置**，即可在下次启动时应用当前的画质、字幕和着色器设置。mpv 从 `bluray-defaults.conf` 读取这些设置。

[着色器来源和许可](../../third_party/mpv_lazy_shaders/COPYRIGHT.zh-Hans.md)

### 安装字幕字体

mpv 默认会读取 Matroska（MKV）中匹配的字体附件。拿到独立字体包后，先解压出 `.ttf`、`.otf` 和 `.ttc` 文件。[mpv 字幕选项](https://mpv.io/manual/stable/#subtitles)

- **仅供 mpv 使用**。把字体文件直接复制到当前 mpv 配置目录的 `fonts/` 子目录，通常为 `~/.config/mpv/fonts/`。目录可自行创建。[mpv 配置目录](https://mpv.io/manual/stable/#files)
- **供当前桌面用户使用**。把字体文件放到 `~/.local/share/fonts/` 下的子目录（若设置了 `XDG_DATA_HOME`，则使用 `$XDG_DATA_HOME/fonts/`），再运行 `fc-cache -f`。字体包较大时也适合用这个目录，因为 mpv 会把专用目录里的字体预先读入内存。[Fontconfig 用户指南](https://fontconfig.pages.freedesktop.org/fontconfig/fontconfig-user.html)

重新打开 mpv，加载匹配的 ASS 字幕。外挂字幕可以通过 `--sub-file` 指定。若要核对实际选中的字体，加上 `-v` 并在日志中查找 `fontselect`。

```sh
mpv --sub-file="/path/to/episode.ass" "/path/to/episode.mkv"
```

### VapourSynth 滤镜

Windows 标准版和 macOS 内置的 mpv 也提供以下预设。菜单只列出插件和模型齐全的预设。更新时会保留自行修改过的滤镜菜单。

- 在 **VapourSynth 滤镜**中，选择 MVTools 或 RIFE 补帧、CCD 抑制彩噪，或用 BM3D 进行 CPU 亮度降噪。再次选择已开启的滤镜即可关闭，选择另一项可直接切换。
- **补帧倍率**由 MVTools 和 RIFE 共用，默认 2×。自定义时可输入 `2.5` 或 `5/2` 等小数或分数。倍率须大于 1× 且不超过 10×，约分后分母最多为 100。选定的倍率立即保存，下次启动 mpv 时自动读取。
- RIFE 按片源原分辨率插帧。无桌面系统也会安装插件和模型，播放时需要可用的 Vulkan GPU 和驱动。

## Dolby Vision 基础

Dolby Vision 是把编码画面与动态呈现元数据结合起来的 HDR 系统，元数据用于让内容适配目标显示设备。与只提供静态 HDR 元数据的方式不同，Dolby Vision 元数据可以随时间变化。

常见术语：

- **BL — Base Layer**：可独立解码的基础画面；在 UHD Blu-ray 上通常与 HDR10 兼容；
- **EL — Enhancement Layer**：部分 Dolby Vision profile 使用的附加编码数据；
- **RPU — Reference Processing Unit metadata**：携带在 HEVC 流中的动态 Dolby Vision 元数据；
- **MEL — Minimum Enhancement Layer**：有效图像残差为零的增强层；
- **FEL — Full Enhancement Layer**：能够携带额外残差画面信息的增强层；
- **profile**：对编码、分层、兼容性和元数据约束的规定组合。

### UHD Blu-ray 上的 Dolby Vision

UHD Blu-ray Dolby Vision 通常使用 profile 7。原盘可以保存 HEVC 基础层和依赖增强表示，并携带 RPU 元数据。工具可能显示两个 HEVC 视频轨／PID，而 Matroska 表示也可能把 Dolby Vision 数据组合在一条 HEVC 轨内。

不要把“存在两条视频轨”当作唯一 Dolby Vision 判断条件。流 descriptor、HEVC NAL 单元内容和 Dolby Vision 元数据检查更可靠。

### 本项目中的 profile 8.1

Remux 前检查播放列表各片段的原始 RPU，识别失败按 FEL 处理。已确认的 MEL 使用 `dovi_tool -m 2 mux --discard` 转换为 profile 8.1；FEL 或无法识别的增强层保留 profile 7 的 BL、EL 和 RPU。同一播放列表的所有片段使用统一输出 profile。

压制还有独立的位深、裁剪、原生写入／注入及验证要求，统一见[自动 HDR 元数据处理](Video-Encoding-and-VapourSynth.zh-Hans.md#自动-hdr-元数据处理)。

## 格式识别清单

诊断一条轨道时，应记录：

1. 源所在层：MPLS、M2TS、MKV 或基本流；
2. 容器轨道 ID 和传输 PID（如适用）；
3. codec ID 和 transport stream type；
4. 语言、名称、默认和强制标记；
5. 时长和起始时间戳；
6. 视频像素格式／色彩元数据，或音频采样格式／声道布局；
7. core/extension 或 base/enhancement 关系；
8. 时间戳、延迟或空隙是否只存在于源容器；
9. 所选操作属于流复制、无损转换还是有损转码。
