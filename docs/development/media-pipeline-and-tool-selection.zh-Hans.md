# 媒体处理流程设计与工具选型

[English](media-pipeline-and-tool-selection.md) | 简体中文

## 设计目标

原盘 Remux 与压制共用跨平台的选轨、分集和提取流程。每个输出使用“编辑轨道”中选定的轨道和正片表中的时间范围。任务检查和失败处理遵循[代码规范](code-standards.zh-Hans.md#5-预检查与失败处理)。

## 当前处理流程

### 1. 程序内解析媒体信息

载入原盘时，[MPLS 解析器](../../src/bdmv/mpls.py)读取整个播放列表的 PlayItem、章节和 STN。每条逻辑轨道由来源 MPLS、STN 类别及槽位确定，每个 PlayItem 单独记录实际 PID。用户可以区分同一槽位换 PID、某段没有声明和参数不兼容。提取器不支持的类型和参数冲突的行置灰，详见 [STN 表](../wiki/Blu-ray-Disc-Structure.zh-Hans.md#stn-表)。

独立 M2TS 的选轨列表由 [M2TS 解析器](../../src/bdmv/m2ts.py)读取。提取时，tsMuxer 按 `--check-pmt` 检查 PAT/PMT 中声明的 PID 和码流类型，同一请求内复用每个文件的检查结果。

### 2. 用 tsMuxer 提取播放列表区间

安装脚本查询 [Haruite/tsMuxer](https://github.com/Haruite/tsMuxer) 的 `master` 分支，按最新提交编译命令行程序。打包检查会验证程序内的 Git 提交号和播放列表接口。源码运行时，将 `TS_MUXER_PATH` 指向该分支编译的程序。

[提取器](../../src/runtime/disc_demux.py)将原始 MPLS 交给 tsMuxer。`--playlist-ranges` 使用从播放列表起点算起的 90 kHz 时间戳，每个区间包含起点、不含终点。例如，`0:5400000,5400000:10800000` 会分别输出第一分钟和第二分钟的内容。连续的 Remux 输出行若使用相同的主播放列表、选轨和编码格式，会合并为一次提取请求。tsMuxer 可以合并同一次访问中重叠的读取区间。播放列表再次播放同一片段时，仍可能需要重新读取。

例如，`stn=audio:1` 选择各 PlayItem 的第一条主音轨。tsMuxer 按槽位解析实际 PID，处理片段的播放区间和衔接。独立 M2TS 使用 `track=` 选择物理 PID，整段提取，与 MPLS 共用 JSON 报告。缺少 CLPI 时，tsMuxer 根据首个显示时间戳和 PCR 跨度估算时长。估算值不用于片尾补静音或统计提取损失。

程序核对 `--demux-result` JSON 报告中的来源、时基、区间和轨道选择，再校验文件、编码格式和字节数。视频切点可能提前到上一个随机访问点。每个文件相对所选起点的位置为 `outputStart + fileOffset − 所选起点`。若有轨道提前开始，程序统一平移轨道和章节，使最早的轨道从零开始。字幕保留文件内的显示时间。

### 3. 轨道对齐的 Remux 回退

| 检查或提取结果 | 处理 |
| --- | --- |
| STN 槽位更换 PID | 沿用同一条逻辑轨道 |
| STN 未声明某段音频或字幕 | 保留原盘编排的空档 |
| 已声明的音频或字幕片段提取失败 | 默认停止。开启**允许非视频轨道部分缺失**后，只把失败轨道按 PlayItem 划分区间重试，复用已成功提取的文件 |
| 单段重试仍失败 | 同一输出中该轨道还有可用片段时，报告片段和 PID，在原位置留空 |
| 整条所选轨道无数据、视频缺段、传输格式冲突或报告无效 | 终止该输出 |

原盘编排有空档时，即使提取成功，轨道状态也可能是 `partial`。若 tsMuxer 返回非零退出码，只有报告能定位失败片段时才可选择性重试。多个音频文件拼接时，封装程序根据前一个文件的样本数和采样率定位下一段。

### 4. 轨道处理和输出

[输出计划](../../src/runtime/disc_pipeline.py)对正片和单集关联 SP 的选轨去重。附加轨道若与正片使用完全相同的片段和时间范围，且 PID 全程稳定，就可以按物理 PID 与正片一起提取。依赖另一播放列表的 PID 变化、缺失槽位或 TextST 子路径的轨道，仍从各自的播放列表提取。MKVToolNix 封装裸流、处理后的音频、章节和附件，每个输入使用自己的轨道 ID。程序校验最终轨道布局后发布成品。

- `A_MLP` 从交错存储 TrueHD 和 AC-3 的 PID 中提取无损 TrueHD。单独选中的 AC-3 PID 独立处理。
- PGS 保留原轨中的强制显示标记。tsMuxer 沿 SubPath 提取 TextST，写入原生 `S_HDMV/TEXTST` 的 MKS 文件。程序验证编码格式，按播放列表时间拼接字幕。若不同子片段使用不同样式，完成报告会提示合并后的轨道采用首段样式。
- Remux 直接处理已提取的音频。压制将视频交给默认 VPy，裸流使用 BestSource，容器使用 LWLibavSource。自动裁边按选定范围和视频 PID 定位原盘采样点。双层 Dolby Vision 压制读取 BL，从 EL 提取 RPU，在编码完成后注入兼容的 HEVC 输出。详见[压制管线](../wiki/Video-Encoding-and-VapourSynth.zh-Hans.md#bluraysubtitle-压制管线)。

开启**Remux 时保存 .audio-gaps.json**后，程序按最终轨道 UID 记录已知空档。连续音频对应空列表。Remux 来源压制按来源大小与 UID 验证记录，缺失或无效时由 FFmpeg 在解码期间检测时间戳间断。

## 为什么不使用 eac3to 作为主要 demux 工具

eac3to 缺少原生跨平台支持。兼容层会增加部署依赖，且不能解决下面的播放列表计时问题。

### Avatar UHD 播放列表上的实测时间错误

2026-07-26，eac3to 3.63 列出 `00800.mpls` 的标题 3 时报告：

```text
M2TS, 1 video track, 8 audio tracks, 8 subtitle tracks, 2:42:03
TrueHD/AC3 (Atmos), [eng], 7.1 channels, 48kHz, ... -1001ms
DTS-HD Master Audio, [eng], ... -1000ms
...
TrueHD/AC3 (Atmos), [zho], 7.1 channels, 48kHz, ... -1000ms
```

所有音轨都被赋予约一秒的负延迟，而播放列表实际约为 `2:42:02`。同一来源的完整 demux 输出比源视频少 24 帧；以 24000/1001 fps 计算约为 1.001 秒，与分析中多出的延迟一致。

这是该来源与 eac3to 版本中已经确认的兼容性问题，并不表示所有 eac3to 操作都会产生一秒误差。

## 音频修复与编排空档

程序会将已配置的 FFmpeg 路径传给 tsMuxer。每个连续区间自动启用[音频修复](https://github.com/Haruite/tsMuxer/blob/master/docs/USAGE.md#repairing-blu-ray-audio-during-extraction)。tsMuxer 会尝试修复受损的帧头或帧边界，从同一原盘的其他片段找回匹配的原音。对于支持的 TrueHD、DTS、DTS-HD、AC-3 和 E-AC-3 格式，还可使用经 FFmpeg 验证的兼容静音帧。LPCM 截断时可保留完整的样本组，将剩余部分补零。

完成报告按输出文件和受影响的轨道列出修复、找回原音、补静音和未补齐的单元数。每个单元的时长取决于编码格式。补静音有助于维持同步，无法还原丢失的对白。缺损超过十秒或找不到兼容的静音数据时，仍可能有未补齐的部分，影响后续同步。提取成功也要检查报告。

例如，若播放列表在第 4 到第 12 秒之间没有声明某条音轨，下一段仍从第 12 秒开始。提取和转换都会保留这段空档。允许非视频轨道部分缺失的选项只控制失败片段的重试和留空，音频修复独立生效。

## 音频处理

### 音轨清理

最终 Matroska 输出清理解码最大音量低于 `-60 dB` 的静音轨道，以及同编码家族、同声道数内解码后完全重复的轨道。已知语言不同则保留，重复时保留源顺序最早的一条，并报告每次移除。独立单轨音频不执行此清理。

### 音频转换规则

FFmpeg 负责解码 TrueHD 和 DTS。FLAC 无法保留 DTS:X 或 TrueHD Atmos 的对象元数据，Remux 只有在单独启用高级选项时才转换这些码流。若任一连续区间的解码、分析、编码、时间线重建或校验失败，成品保留整条原音轨。

转换只处理实际包含音频的区间，通过 Matroska 时间戳恢复开头和中间的空档。提取和解码损失单独报告。FLAC 逐段核对实际输入 PCM 与输出的采样率、声道数和每声道样本数。AAC 和 Opus 按单段相对 PCM 的最大缩短量判断是否回退。详见[提取损失与转换校验](../wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#提取损失与转换校验)。

## 音频编码器选择

### 使用 FDK-AAC 而不是 qaac

FDK-AAC 适合跨平台部署，项目安装脚本可直接构建 `fdkaac`。指定正数时使用目标码率，自动模式使用 FDK-AAC VBR 5。

### FLAC 与中间 PCM

原盘流程直接复用 tsMuxer 提取的 LPCM Wave64。其他需要清理或转换的原盘音轨按实际连续区间解码为 24-bit PCM。Remux 来源压制使用 FFmpeg 批量解码为 32-bit PCM，批量提取失败时逐轨重试。Wave64 可以避开 RIFF WAV 的 4 GiB 限制。

分析与编码复用这些解码文件。FLAC 输出采用整条逻辑轨道所有区间中最大的 16、24 或 32-bit 有效位深，而不是中间容器位深。连续输入位深匹配时使用独立多线程编码器；FFmpeg 负责移除零填充并提供 16/24-bit 回退。真正的 32-bit 输出必须使用独立编码器，因为 FFmpeg 的 FLAC 编码器最多支持 24 bit；因此真正 32-bit 的稀疏轨道会保持原样，不会降位深转换。

有空档的 AAC 和 Opus 按连续区间分别编码，再用一次追加重建 Matroska 时间线。AAC 先逐段封装为 MKA 以应用 MP4 编辑列表。Opus 直接追加 Ogg 文件，计算间距时计入预跳过量。累计偏移量取整到毫秒。

带空档的 FLAC 使用一个编码流，按实际输入样本数选择能对齐每个空档的块大小。找不到合适的块大小时保留原轨。重建后的轨道由 ffprobe 一次读取各帧的时间戳和样本数，逐段核对。独立音频文件无法用时间戳表示播放列表空档，遇到这类任务会报错。

## 工具职责汇总

| 组件 | 职责 |
| --- | --- |
| MPLS、CLPI、M2TS 解析器 | 选轨身份、片段窗口、时钟与传输类型 |
| Haruite/tsMuxer | 传输类型检查、STN 和 PID 选轨、区间提取、音频修复、原生 TextST 和提取报告 |
| FFmpeg、ffprobe | 音频探测、解码、分析、转换与时长验证 |
| FLAC、fdkaac、Opus | 按所选目标编码音频 |
| BestSource、LWLibavSource | 为默认 VPy 分别读取裸流和容器 |
| dovi_tool、hdr10plus_tool | 动态元数据提取、处理、注入和验证 |
| MKVToolNix | 最终封装、章节、附件、轨道验证和已有 MKV 的处理 |
