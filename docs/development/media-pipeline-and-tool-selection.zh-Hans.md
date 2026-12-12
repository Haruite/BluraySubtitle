# 媒体处理流程设计与工具选型

[English](media-pipeline-and-tool-selection.md) | 简体中文

## 设计目标

原盘 Remux 与压制共用跨平台的选轨、分集和提取流程。每个输出使用“编辑轨道”中选定的轨道和正片表中的时间范围。任务检查和失败处理遵循[代码规范](code-standards.zh-Hans.md#5-预检查与失败处理)。

## 当前处理流程

### 1. 程序内解析媒体信息

载入原盘时，[MPLS 解析器](../../src/bdmv/mpls.py)读取整个播放列表的 PlayItem、章节和 STN。每条逻辑轨道由来源 MPLS、STN 类别及槽位确定，每个 PlayItem 单独记录实际 PID。用户可以区分同一槽位换 PID、某段没有声明和参数不兼容。提取器不支持的类型和参数冲突的行置灰，详见 [STN 表](../wiki/Blu-ray-Disc-Structure.zh-Hans.md#stn-表)。

开始处理时，[M2TS 解析器](../../src/bdmv/m2ts.py)核对目标区间内的 PAT/PMT。tsMuxer `--json` 列出每个相关文件能识别的轨道，结果在同一任务中复用。预检省去 `--scan` 的全片读取。列表能反映某个 PID 是否被识别，无法证明中途每个音频帧都可解码。

### 2. 为什么先用 tsMuxer 提取轨道

音频经常需要清理、转换或检查时长。直接用 MKVToolNix 重混流整片再提取音频，会增加一轮大文件读写和封装。tsMuxer 可以提取绝大多数蓝光轨道，独立音频可直接进入处理流程，压制也能直接读取视频裸流。MKVToolNix 负责最终封装、写入章节和附件，以及验证轨道。

选用 [teaching-droid/tsMuxer](https://github.com/teaching-droid/tsMuxer)，是因为它修复了原版对 PlayItem 时间窗口和 TrueHD 提取的处理。原版在同一 M2TS 被多次引用、每次只播放一段时可能重复读入整段内容。新版的 `--playlist-clips=played` 按播放区间处理引用，并能分离带 AC-3 兼容流的 TrueHD。相关实现见上游 [metaDemuxer.cpp](https://github.com/teaching-droid/tsMuxer/blob/v4.0.0/tsMuxer/metaDemuxer.cpp) 和 [main.cpp](https://github.com/teaching-droid/tsMuxer/blob/v4.0.0/tsMuxer/main.cpp)。

[提取流程](../../src/runtime/disc_demux.py)对整片且 PID 稳定的选轨合用一次 MPLS demux。分集和裁剪先求目标区间与各 PlayItem 的交集，生成只引用相交片段的临时 MPLS。首尾按原盘时钟写入 IN/OUT，必要时相对缩短后的列表裁切关键帧外扩部分。原盘文件保持原样。无重编码切割仍受随机访问点限制，非 IDR 边界可能丢帧。

当 PlayItem 与 CLPI 的时间窗口完全错开时，只有两者时长一致且码流首个 PTS 印证 CLPI 起点，程序才在临时列表中对齐时钟。对包含 DTS 的完整片段拼接，tsMuxer 已按 PTS 处理重叠，临时列表把连接条件 5 改为 6，避免再按累计时长删帧。

### 3. 轨道对齐的 Remux 回退

| 检查或提取结果 | 处理 |
| --- | --- |
| STN 中的 PID 改变 | 沿用同一逻辑轨道，相邻且 PID 与编码相同的片段合并提取 |
| STN 未声明某段音频或字幕 | 保留编排空档 |
| PAT/PMT 有对应 PID，tsMuxer 未识别 | 按声明的编码和 PID 单独尝试该段 |
| 成组提取缺少产物或失败 | 只重试缺少产物的轨道。整组失败且无法定位 PID 时先分离视频，再按需拆分其余轨道，最后逐个 M2TS 重试 |
| 声明的非视频片段缺失或仍无法提取 | 默认失败。开启**允许非视频轨道部分缺失**后，将失败片段保留为空档 |
| 整条所选轨道无数据、视频缺段或传输格式冲突 | 终止该输出 |

连续片段按实际码流长度拼接，只在轨道起点及已知空档处处理时间差。字幕使用自身的提示时间，保留最后一条字幕到下一段之间的留白。不会通过逐段重设音频起点来修补损坏。仅载荷中可见的不兼容仍可能在封装时失败。

### 4. 轨道处理和输出

[输出计划](../../src/runtime/disc_pipeline.py)先确定每个成品的来源。匹配单集的 SP 只提取所选的附加音频和字幕，与正片共同处理。来源按实际 M2TS 路径与 PID 去重。多个播放列表引用同一组片段且播放范围一致时，正片和附加轨道共用一次提取。每个单轨输入使用自己的轨道 ID，写入选定语言、重算后的章节和封面，校验轨道布局后发布成品。

- TrueHD 选择只产生一条无损流。即使预检把交错轨列为 `A_AC3`，也用 `A_MLP` 读取 TrueHD，以免损坏处重新同步后把 AC-3 数据留在裸流中。单独选中的 AC-3 轨道独立处理。
- PGS 保留原轨中的强制显示标记。TextST 通过 `keep-text` 和 `keep-textst` 写入原生 `S_HDMV/TEXTST` 的 MKS，校验格式后使用。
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

## TrueHD 与 Atmos 处理

### 当前限制：不修复损坏的 TrueHD

成功提取 TrueHD 与修复帧损坏是两件事。传输包丢失或读取器重新同步时可能跳过数据，裸 `.thd` 只保留实际交付的帧，无法表示丢失的时间。原盘预检不会逐帧解码。即使 `--json` 能列出该 PID、demux 返回成功，也可能在解码时发现错误或时长不足。

历史样本中，tsMuxeR 2.7.0 在 50.053 秒的 Avatar `00096.m2ts` 上报告提取完成，两个 TrueHD PID 的解码时长却只有 6.587 秒和 10.047 秒，并伴随解码错误。这些数据只适用于当时的版本和素材，不能用于推算 4.0 的时长损失。

时长检查可以阻止明显缩短的转换结果替换已提取的轨道。它无法恢复提取前已经丢失的样本，也不会修正中途损坏之后的音画偏移。“允许非视频轨道部分缺失”只处理整段无法提取的情况。

### 为什么暂不集成 DGDemux

对测试过的损坏 TrueHD 轨道，DGDemux 的结果明显更好。它的 file-gap 处理能够填充损坏或缺失区间，使 demux 后的 TrueHD 时长接近视频。

但是，DGDemux 附带许可证说明最终用户可以直接运行其可执行文件，而第三方软件使用或集成必须得到 Donald A. Graft 的明确书面许可，并且禁止重新分发。因此，BluraySubtitle 在未获得许可时不能调用、捆绑或集成 DGDemux。

即使取得许可，引入 DGDemux 也会增加一次完整原盘 demux 阶段、延长 Remux 时间、增加平台专用打包和命令处理，还需要维护第二套轨道顺序映射流程。目前这些维护成本并不合理。

## 音频处理

### 音轨清理

最终 Matroska 输出清理解码最大音量低于 `-60 dB` 的静音轨道，以及同编码家族、同声道数内解码后完全重复的轨道。已知语言不同则保留，重复时保留源顺序最早的一条，并报告每次移除。独立单轨音频不执行此清理。

### 音频转换规则

FFmpeg 负责解码 TrueHD 与 DTS。FLAC 不能表示 DTS:X 或 TrueHD Atmos 的对象元数据，因此 Remux 只有在单独启用高级选项时才转换这些码流。FLAC、AAC 和 Opus 目标共用一套转换事务：任一连续区间解码、分析、编码、时间线重建或时长验证失败，都会保留完整原音轨。

转换只处理实际包含音频的区间，再通过 Matroska 时间戳恢复开头和中间的空档，不生成静音。程序逐区间检查时长，取最大缩短量判断是否回退。原盘压缩音轨转 FLAC 时，先读取解码后的 Wave64 文件头，若已超限就跳过编码。计算方法与实盘示例见 [FLAC 时长损失](../wiki/Media-Formats-and-Dolby-Vision.zh-Hans.md#转换为-flac-时如何计算时长损失)。

## 音频编码器选择

### 使用 FDK-AAC 而不是 qaac

FDK-AAC 适合跨平台部署，项目安装脚本可直接构建 `fdkaac`。指定正数时使用目标码率，自动模式使用 FDK-AAC VBR 5。

### FLAC 与中间 PCM

原盘流程直接复用 tsMuxer 提取的 LPCM Wave64。其他需要清理或转换的原盘音轨按实际连续区间解码为 24-bit PCM。Remux 来源压制使用 FFmpeg 批量解码为 32-bit PCM，批量提取失败时逐轨重试。Wave64 可以避开 RIFF WAV 的 4 GiB 限制。

分析与编码复用这些解码文件。FLAC 输出采用整条逻辑轨道所有区间中最大的 16、24 或 32-bit 有效位深，而不是中间容器位深。连续输入位深匹配时使用独立多线程编码器；FFmpeg 负责移除零填充并提供 16/24-bit 回退。真正的 32-bit 输出必须使用独立编码器，因为 FFmpeg 的 FLAC 编码器最多支持 24 bit；因此真正 32-bit 的稀疏轨道会保持原样，不会降位深转换。

有空档的 AAC 和 Opus 按连续区间分别编码，再用一次轨道追加重建 Matroska 时间线。AAC 先逐段封装为 MKA 以应用 MP4 编辑列表。Opus 直接追加 Ogg 文件，计算间距时计入解码预跳过量。时间偏移按累计值取整到毫秒。MKVToolNix 无法安全追加分别编码的 FLAC 码流，因此稀疏 FLAC 使用一个 FFmpeg 编码流保留时间戳间断。程序随后一次解码重建结果中的全部编排窗口，并按上述规则逐区间验证时长。独立音频格式无法在不插入样本的情况下表示播放列表空档，因此稀疏独立音频任务会失败，不会隐藏空档或添加静音。

## 工具职责汇总

| 组件 | 职责 |
| --- | --- |
| MPLS、CLPI、M2TS 解析器 | 选轨身份、片段窗口、时钟与传输类型 |
| teaching-droid/tsMuxer | JSON 预检、整片或区间提取、原生 TextST 输出 |
| FFmpeg、ffprobe | 音频探测、解码、分析、转换与时长验证 |
| FLAC、fdkaac、Opus | 按所选目标编码音频 |
| BestSource、LWLibavSource | 为默认 VPy 分别读取裸流和容器 |
| dovi_tool、hdr10plus_tool | 动态元数据提取、处理、注入和验证 |
| MKVToolNix | 最终封装、章节、附件、轨道验证和已有 MKV 的处理 |
