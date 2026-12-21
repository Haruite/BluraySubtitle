# 界面展示及说明

[English](Interface-Guide.md) | 简体中文

> 截图使用示例原盘说明操作；不同版本的布局和默认值可能不同，实际以当前界面为准。

## 主窗口的内容分区

顶部设置栏和底部执行按钮保持固定。使用页面右侧的滚动条可在各张表之间移动，表内滚动条用于查看更多行或列。拖动列边界可以调整列宽，拖动表格下方的调节条可以调整表格高度。

《魔女的使命》示例只勾选前两碟，得到 12 集 TV，特典碟另行处理。应按实际内容检查估算的分集边界：这里 EP05、EP11 的结束章节设为 31，相邻下一集的起始章节也随之变为 31。SP 表同时列出短片和 `igs_menu`；交互菜单图形不能作为普通 Matroska 字幕轨道混流。

[![《魔女的使命》连体盘界面](https://sbx.mysmy.top/pictures/interface-20260910-joined-disc-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-joined-disc-zh.jpg)

## 界面缩放

**设置 → 常规 → 界面缩放**默认跟随系统。可选 **62.5%** 到 **200%**，在系统缩放基础上调整文字、控件、表格和对话框。保存或应用后可选择**立即重启**或**稍后**。如果有任务正在运行，新的比例将在下次启动时生效。由桌面系统绘制的标题栏沿用系统的缩放设置。

## 窗口背景

在**设置 → 路径**中为主窗口和日志窗口选择背景图，在**设置 → 常规**中调整图片的不透明度和模糊强度。图片会居中裁剪以填满窗口。清空图片路径可恢复默认背景。

## 运行日志

在**设置 → 常规**开启**保存日志为文件**，可在 `config.json` 同目录的 `logs/` 中找到日志。行数上限只限制日志窗口及其缓存。在日志窗口按 **Ctrl+F** 可定位到搜索框。找到匹配时会暂停滚动，重新勾选**自动滚动到末尾**即可继续跟随输出。

在使用 X11 或 XWayland 的 Linux 桌面上，点击任务栏中的日志专用图标即可恢复日志窗口。

## 更新与快捷方式

所有打包版均可在**设置 → 工具 → 检查更新**中选择通过校验的版本。安装后会自动重启，并保留外部工具设置、应用配置和已保存的日志。新版启动失败时会恢复旧版。如果 Linux 桌面拦截新建的桌面快捷方式，可将启动器标记为可信。

## 原盘选择与顺序

通过原盘路径旁的勾选框选择要处理的卷。将路径行拖到另一行之前或之后调整顺序，点击列标题可按该列排序。未勾选的原盘仍保留在列表中，但其正片和 SP 不参与输出。

更改原盘选择或顺序后，下方输出表会重新生成。原盘序号对应当前来源表中的行号，包含未勾选行。分集编号按已选择的内容排列。执行前请检查文件名、章节范围和外挂字幕。

来源表按文件名排列 MPLS。每集单独使用一条 MPLS 时，如果能从菜单识别播放顺序，**提示**列会标出**盘内顺序**。Remux 和压制按此顺序为已选分集编号，其他勾选项按文件名顺序排在后面。例如，选中《Hero Mask》全部三卷时，第二卷从 `00021.mpls`（`EP08`）开始，第三卷从 `00075.mpls`（`EP16`）开始。取消勾选前面的播放列表后，手动修改的文件名仍对应原来那一集。

对于支持的 HDMV 菜单，**提示**列会标出**总集篇**、**无字幕 OP**、**无字幕 ED**、**OVA**、宣传片和音乐视频。原盘连播顺序可能包含 OVA。只需要电视播出集数时，请在匹配字幕前核对勾选项。

**原盘与播放列表**会根据内容收缩，每卷默认最多显示 10 条 MPLS。拖动左侧行号的下边缘可以单独调整这一卷的高度，双击边缘恢复自动适配。双击表格下方的调节条可恢复整张表的自动高度。

悬停在**提示**列可以查看菜单原文和章节范围。**分集标题**旁的数字表示该播放列表识别到的标题数。在 Remux 和压制中，将鼠标悬停在输出文件名上，可对照原盘菜单中的标题图像。只要能确定图像对应哪一项输出，即使 OCR 没读出标题也能预览。双击文件名即可手动修改。播放列表的悬浮提示中会显示各标题的 OCR 置信度（如有）。

在**设置 → 常规 → OCR 置信度阈值**中，可调整正片和 SP 自动命名所需的最低置信度。默认值为 **92%**，可输入 50% 到 100% 之间的数值，最多保留两位小数。标题的置信度等于阈值时也可用于命名。点击**应用**或**保存**后，自动文件名立即更新，保留手动修改的文件名和原图预览。低于阈值的标题会在播放列表的悬浮提示中标为 **OCR 待核对**。调整阈值不影响主播放列表选择和 NC 版本的分集范围。

匹配到菜单标题时，文件名会同时保留输出顺序编号和识别到的原盘话数，例如 `EP01 剧名 - 第1話 初遇.mkv`。可对照两者检查自动分集是否准确。未匹配到标题的分集仍保留 `_BD_Vol_001-001` 形式的后缀。独立 SP 保留自己的编号。主菜单作为 SP 导出时，默认名称带有 `Menu`。手动修改的文件名优先。

《狼与香辛料》的文件夹按名称排列为第 2 卷、第 4 卷、DISC 1、第 3 卷；截图展示手动调整前 DISC 1 位于来源表第 3 行的情况。拖动路径排成剧情顺序后，检查重新生成的分集编号和文件名，并逐卷确认章节边界及 SP 选择。

[![《狼与香辛料》多卷界面](https://sbx.mysmy.top/pictures/interface-20260910-disc-order-input-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-disc-order-input-zh.jpg)

### 原盘目录与 ISO 混合输入

在**生成合并字幕**、**原盘 Remux** 和**原盘压制**的蓝光输入模式下，选择上级目录即可一起加载已解压的原盘和 UDF 镜像。单独打开镜像时，可以点击**选择 ISO**，也可以将镜像拖到蓝光路径框。成功加载的镜像各占一行。如果缺卷，点击**查看日志**可核对扫描时跳过的路径和原因。下图以《钢之炼金术师 FULLMETAL ALCHEMIST》为例，第 11 卷是 ISO，第 12 卷是目录。匹配字幕前请先核对卷号和顺序。

- 程序直接读取播放列表和片段。`Disc.iso/BDMV/PLAYLIST/00800.mpls` 表示镜像内编号为 00800 的播放列表。Remux 和压制会将这个路径直接交给 [Haruite 版 tsMuxeR](https://github.com/Haruite/tsMuxer)。
- 以 `Disc.iso` 为例，单个播放列表的合并字幕可命名为 `Disc.en.srt`。同一镜像选中多个播放列表时，预览会查找 `Disc_00800.en.srt` 这样的文件。如果同名的 `Disc` 目录和 `Disc.iso` 会生成相同的字幕文件，请只勾选其中一份。
- 播放列表预览需要支持蓝光的 mpv。[调整时间](#调整时间)支持跨片段查看画面。预览单个 M2TS、取帧和裁边时，程序通过 `127.0.0.1` 上的临时只读地址提供当前片段。请允许媒体工具访问本机回环地址，并在预览或任务结束前保持镜像可读。

[![钢炼 ISO 与目录混合输入](https://sbx.mysmy.top/pictures/interface-20260910-mixed-iso-subtitles-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-mixed-iso-subtitles-zh.jpg)

## 示例：同盘包含两个电影版本

《黑鹰坠落》在电影模式下选中 `00501.mpls` 和 `00503.mpls`，时长分别为 02:24:18.649、02:31:50.601，输出表使用不同的 `_1`、`_2` 文件名。未勾选的 `00502.mpls`、`00504.mpls` 分别与这两个版本的视频时间线相同，但引用的英文字幕 PID 不同。

[![黑鹰坠落的两个主电影版本](https://sbx.mysmy.top/pictures/interface-20260910-movie-two-versions-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-movie-two-versions-zh.jpg)

遇到时长相同的播放列表，可在**提示**列查看画面文字语言或**口述影像**标记。**完全相同**表示两个 MPLS 文件逐字节一致。**无弹出菜单**表示与所指列表的视频、音轨、字幕和章节点一致，但少了弹出菜单的交互图形。**时间线相同**只表示片段、顺序、起止时间、时钟序列和角度一致，各播放列表可以开放这些片段中的不同轨道。

将鼠标悬停在**提示**列的任意单元格上，包括空白单元格，即可查看视频格式、章节数、片段数、音轨数、字幕数、语言代码和同时间线的其他列表。遇到多角度、画中画、片段重复、静帧、部分播放项缺少轨道、PID 变化或播放操作受限等情况，提示中也会列出详情。语言数量按每条轨道首个有效的语言标记统计。不同播放项的语言标记不一致时，会单独提示。

**原盘播放限制 (UO)** 显示有多少个播放项限制了某项播放器操作。例如，6 个播放项中有 2 个限制切换角度，播放到这两段时，播放器可能不响应切换角度的按键。Remux 和压制仍可正常选轨。

以《疯狂动物城 2》的一个 UHD 版本为例，四种画面的第一条主音轨都是英语。预览 00:32:00 附近的手机短信，`00800` 显示英文，`00801` 显示法文，`00803` 显示西班牙文，`00804` 显示日文。菜单另有一条口述影像播放列表 `01309`，沿用 `00800` 的画面，只开放一条带有画面描述旁白的英语音轨。在 `00800` 中也可以同时选取这条音轨、其他音轨和字幕。不同发行版本的播放列表编号可能不同。

## 查看 MPLS 的章节、播放项和轨道

**查看章节**用于选择正片范围，**查看时间**用于核对 M2TS 分界点，**编辑轨道**用于选择要保留的轨道。

### 查看章节

“查看章节”按输出时间轴列出章节区间及其所在 M2TS。在 Remux／Encode 中，取消已选主 MPLS 的某个区间，会把它排除在对应正片输出之外，生成的 SP 行应另行检查。非主播放列表的章节窗口只读；需要修改章节选择时，先将该列表勾选为主 MPLS。

[![《疯狂动物城 2》查看章节](https://sbx.mysmy.top/pictures/interface-20260910-movie-chapters-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-movie-chapters-zh.jpg)

#### 排除与正片交替排列的广播剧

《ODDTAXI》两卷的 `00000.mpls` 都交替串联正片与广播剧。保留这两条主列表，在“查看章节”中取消广播剧区间的勾选：

- 第一卷：Chapter 6、12、18、24、30、35、41。
- 第二卷：Chapter 5、11、17、22、28、31。

这样得到 7＋6 集 TV 范围；被排除的广播剧成为独立的章节片段 SP，可在 SP 表中决定是否保留。下图展示第一卷章节选择的前半部分。

[![ODDTAXI 取消广播剧章节勾选](https://sbx.mysmy.top/pictures/interface-20260910-audio-drama-chapters-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-audio-drama-chapters-zh.jpg)

### 查看 M2TS 时间

**查看时间**列出每个播放项引用的 M2TS 文件、源区间（`INTime` 和 `OUTTime`，单位为 45 kHz 刻度）、时长及其在 MPLS 时间轴上的起止时间。

[![《疯狂动物城 2》查看 M2TS 时间](https://sbx.mysmy.top/pictures/interface-20260910-movie-playitems-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-movie-playitems-zh.jpg)

### 调整时间

在正片输出行点击**调整时间**，拖动端点或输入从 MPLS 开头算起的时间。切点默认吸附到最近的章节点或 M2TS 分界点，也可选用 IDR 帧或所有关键帧。切割时不重编码，非 IDR 切点附近可能丢帧。

拖动上下两排预览图可核对保留的首尾帧及相邻画面。手动切点优先于[自动裁剪](Blu-ray-Disc-Structure.zh-Hans.md#分集自动裁剪)。点击**重置范围**并**应用**可恢复默认范围。

### 编辑轨道

在**编辑轨道**中勾选所需行，悬停状态查看逐 PlayItem 明细；逻辑轨道身份及格式限制见 [STN 模型](Blu-ray-Disc-Structure.zh-Hans.md#stn-表)。

悬停在带标注的逻辑轨道上可查看识别依据。**口述影像**表示原盘菜单指定了这条音轨，或该轨道在同盘所有对应片段上的音轨 PID 均与已识别的口述影像一致。**疑似评论音轨**表示一条独立播放列表复用正片中某一集的画面和章节点，同时换用了另一条同语言音轨，可预览该列表确认。标注不改变勾选状态。

《疯狂动物城 2》的示例中，音频和字幕状态会直接显示 `eng → zho → eng`，提示信息进一步列出各 PlayItem 的语言和 PID。语言变化是提示，不会把一条逻辑轨道拆成多条。

[![《疯狂动物城 2》编辑轨道](https://sbx.mysmy.top/pictures/interface-20260910-movie-tracks-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-movie-tracks-zh.jpg)

《阿凡达：水之道》`00150.mpls` 中标为**部分片段缺失**的音轨未覆盖全部 PlayItem；实际 M2TS 中的缺轨遵循[部分缺失选项](../../README.zh-Hans.md#remux-控制)。

[![《阿凡达：水之道》部分片段缺失轨道](https://sbx.mysmy.top/pictures/interface-20260910-missing-track-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-missing-track-zh.jpg)

## 示例：避免重复片段让 Remux 体积膨胀

部分原盘通过菜单开关控制某一集的演职员表。以《WIND BREAKER》第二季第 2 卷为例，`00001.mpls` 和 `00002.mpls` 都包含第 16、17 话。**提示**列显示第 17 话的普通版和 NC 版（无演职员署名版）。使用剧集模式的默认选择时，正片保留两集普通版，SP 只取另一条播放列表中第 8 章开始的 `00003.m2ts` 区间，排除共用的第 16 话和末尾版权卡。NC 版不占正片编号。要保留它，请确认 SP 行已勾选。

若手动改选 NC 播放列表作为唯一主播放列表，普通版的对应单集会出现在 SP 表中。两条都选为主播放列表时，正片表会按手动选择列出两套内容。没有明确的单集版本标记时，可按以下方法手动选择章节。

《花样少年少女》的正片共 12 集，BD 还额外收录三集 Non Credit（NC）版本，前三卷各有一集。部分 MPLS 之间存在内容重叠；如果把它们全部作为独立内容 Remux，同一物理片段会进入多个输出，最终总大小可能超过原盘中唯一数据的体积。这是 README FAQ 中“为什么 remux 出来的体积比原盘大”的一种典型情况。

以第二卷为例，`00000.mpls` 和 `00001.mpls` 都覆盖三集内容，其中 `00001.m2ts` 和 `00003.m2ts` 是重复引用，`00005.m2ts` 则是 `00004.m2ts` 对应剧集的 NC 版本。将两条播放列表都勾选为主 MPLS；`00000.mpls` 保留全部正常章节区间：

[![《花样少年少女》第二卷 00000.mpls](https://sbx.mysmy.top/pictures/interface-20260910-hana-regular-chapters-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-hana-regular-chapters-zh.jpg)

在 `00001.mpls` 中取消前 12 个重复章节区间，只保留从 Chapter 13 开始的 NC 内容。这样既保留普通三集和额外 NC 版本，又不会把重复剧集再次写入输出。

[![《花样少年少女》第二卷 00001.mpls 章节选择](https://sbx.mysmy.top/pictures/interface-20260910-hana-nc-chapters-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-hana-nc-chapters-zh.jpg)

第二卷的输出行现在包含三个普通版和一个 NC 版。额外的主输出也会占用分集编号，执行前应核对它的文件名及后续编号，并检查 SP 表中是否还有不希望导出的重叠内容。

[![《花样少年少女》剧集 Remux 界面](https://sbx.mysmy.top/pictures/interface-20260910-hana-outputs-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-hana-outputs-zh.jpg)

## 示例：为什么必须遵守 INTime 和 OUTTime

《转生七王子》第二季第一卷的 `00004.mpls` 是第一集的 NC 版本，主体内容取自第一集对应的 `00002.m2ts`，`00009.m2ts` 和 `00010.m2ts` 则是 NC 片段。章节界面显示的是组合完成后的 MPLS 时间轴：

[![《转生七王子》第二季第一卷 00004.mpls 章节](https://sbx.mysmy.top/pictures/interface-20260910-nc-splice-chapters-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-nc-splice-chapters-zh.jpg)

M2TS 时间界面可以看到 `00002.m2ts` 被分成不同区间，并与 `00009.m2ts`、`00010.m2ts` 依次组合。如果忽略 `INTime` 和 `OUTTime` 而整段复制 M2TS，就会带入播放列表没有引用的内容，也无法还原制作方编排的 NC 版本。

[![《转生七王子》第二季第一卷 00004.mpls 播放项](https://sbx.mysmy.top/pictures/interface-20260910-nc-splice-playitems-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-nc-splice-playitems-zh.jpg)

## 示例：完整匹配 MPLS 提供额外轨道

《Re:Zero》第三季第一卷中，`00001.mpls` 和完整时间线匹配的 `00002.mpls` 分别暴露一条 PCM 音轨。程序把它们显示在同一个“编辑轨道”界面中，并标明各自的来源 MPLS；只要物理 M2TS/PID 对应关系不重复，两条音轨都可以加入同一个主输出。IGS 行保持可见但置灰，因为 Matroska 不支持把交互图形作为普通字幕轨道混流。

[![《Re:Zero》第三季第一卷完整 MPLS 轨道附加](https://sbx.mysmy.top/pictures/interface-20260910-whole-playlist-tracks-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-whole-playlist-tracks-zh.jpg)

这个行为的完整规则见[蓝光原盘结构：SP 轨道和被 MPLS 隐藏的轨道](Blu-ray-Disc-Structure.zh-Hans.md#sp-轨道和被-mpls-隐藏的轨道)。

## 示例：同一集附加两个评论轨提供者

《葬送的芙莉莲》第二季第三卷中，`00004.mpls`、`00005.mpls` 都匹配该卷第一集，并分别提供 PID 4353、4354 的评论音轨。三卷全部勾选时，两条 SP 行都指向 EP08 输出，各自选中的轨道都会追加到这一集；可分别打开“编辑轨道”检查。

[![芙莉莲两个评论播放列表附加到 EP08](https://sbx.mysmy.top/pictures/interface-20260910-episode-commentary-providers-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-episode-commentary-providers-zh.jpg)

时长列显示来源播放列表的时长。循环菜单因此可能显示远长于实际保留片段的时间；执行时会按菜单处理规则缩短，检查这类行时可查看其 PlayItem 结构。

## 示例：特典盘不设置正片

《Sonny Boy》的 BONUS 盘在来源表中保持勾选，只取消其 `00035.mpls` 的“主播放列表”按钮。前两碟提供 12 集 TV，特典盘的内容进入 SP 表。

[![Sonny Boy 特典盘保持勾选但不选择主列表](https://sbx.mysmy.top/pictures/interface-20260910-bonus-disc-no-main-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-bonus-disc-no-main-zh.jpg)

完整的 48:52.805 花絮以现有章节范围输出为 `BD_Vol_003_SP06.mkv`。表中还可看到静态内容对应的 PNG 和图片目录；按 [SP 输出规则](Blu-ray-Disc-Structure.zh-Hans.md#sp-选择与输出)检查选择与名称。

[![Sonny Boy 完整花絮及静态图片 SP 输出](https://sbx.mysmy.top/pictures/interface-20260910-bonus-disc-sp-zh.jpg)](https://sbx.mysmy.top/pictures/interface-20260910-bonus-disc-sp-zh.jpg)

## 操作建议

1. 先根据时长和播放结果确定主 MPLS，不要只看编号。
2. 用“查看章节”决定正片或分集的输出范围。
3. 用“查看时间”核对重复片段、片段顺序和 `INTime`／`OUTTime`。
4. 在“编辑轨道”中确认最终视频、音频和字幕选择，并阅读异常状态的提示。
5. 最后检查 SP 表，取消重复、无用或不希望单独输出的项目。
