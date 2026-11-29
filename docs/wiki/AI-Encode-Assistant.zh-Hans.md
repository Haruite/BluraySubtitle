# AI 压制助手

## 打开会话

Windows 7 不支持 AI 压制助手。

在压制页打开 **AI 压制助手**，选择设计 VPy 和压制参数、检查主播放列表和分集，或推荐压制设置。若只处理一个正片或独立 SP，右键单击对应行并选择**此视频的 AI 压制助手**。单视频会话将 VPy 和压制参数应用到该行。

**AI 客户端**下拉框显示已通过 MCP 连接这个助手的客户端。选中一个客户端后，点**开始对话**发送开场提示。输入后续消息后按 **Ctrl+Enter** 或点**发送**。**继续对话**会重新打开该片源、工作流、视频范围和客户端对应的对话。客户端提交方案、报告或对比图时，会显示方案区。点**使用说明**可在主窗口**文档**入口对应的浏览器里打开本页。

要新建对话，打开 **AI 客户端**旁的 **…** 菜单，选择**解除对话绑定**，再点**开始对话**。助手解除当前片源、工作流、视频范围和客户端的绑定，并将之前保存的对话 ID 和消息归档到配置目录下的 `encode-chats` 文件夹。

在项目级助手中打开**要求预设**旁的 **…** 菜单，可新建、编辑或删除预设。客户端通过 `get_encode_context` 读取所选预设。选择**不使用预设**时，客户端会参考当前压制设置和对话里提出的要求。

## 连接 MCP 客户端

安装脚本会安装 MCP 依赖。常规打包版可用自带的运行环境启动桥接进程。桥接进程和打开的程序在同一系统运行。程序在 WSL 中运行时，Windows 客户端可以在 WSL 中启动桥接进程。

### 从助手发送消息

| 客户端 | 对话接口 |
| --- | --- |
| Codex | 使用所选连接显示的可执行文件。有匹配的共享 App Server 时，助手会复用它。[Codex App Server](https://learn.chatgpt.com/docs/app-server) |
| OpenCode | 使用桌面版自带或单独安装的 OpenCode CLI。[OpenCode ACP](https://opencode.ai/docs/cli/acp/) |
| DeepSeek Harness | 使用 `dsh` 开始和继续对话。助手保存从这个窗口收发的消息。[DeepSeek Harness ACP](https://github.com/deepseek-ai/deepseek-harness/tree/master/packages/acp/acp) |
| VS Code / GitHub Copilot | 需要安装 GitHub Copilot CLI。[Copilot CLI ACP](https://docs.github.com/en/copilot/reference/copilot-cli-reference/acp-server) |
| Cursor | 需要安装 Cursor Agent CLI。[Cursor ACP](https://cursor.com/docs/cli/acp) |
| Claude Code | 需要安装并登录 Claude Code。[Claude Code CLI](https://code.claude.com/docs/en/cli-reference) |

客户端已通过 MCP 连接但缺少此窗口所需的对话接口时，请在客户端内开始或继续对话。在 Orca 中，给实际运行对话的代理配置 MCP。列表会显示代理报告的客户端名称。[Orca 聊天界面](https://orca.dev/docs/agents/native-chat)

### 从客户端发起对话

1. 在压制页加载片源，打开对应的 **AI 压制助手**，点**复制 MCP 配置**并等待复制成功提示。
2. 在支持本机命令的客户端中添加 `stdio` 服务。把复制的 `command` 填入命令栏，逐项填入 `args`。ChatGPT 桌面本机会话可用**设置 → MCP 服务器 → 添加服务器**，保存后重启 MCP 连接。[ChatGPT 桌面端 MCP 配置](https://learn.chatgpt.com/docs/extend/mcp#configure-in-the-chatgpt-desktop-app)
3. 保持助手打开，在客户端对话里发送**复制开场提示**得到的文本。要验证连接，可以先让客户端调用 `get_encode_context`，报出已选流程和视频数量。需要参考文档时再调用 `list_documents` 和 `read_document`。

要在助手中显示已有对话，选择对应客户端，在 **AI 客户端**旁的 **…** 菜单中选择**绑定已有对话**，然后粘贴对话 ID。Windows 上可在 ChatGPT 桌面对话中用 `Ctrl+Alt+L` 复制可直接粘贴的链接。在客户端收到回复后，点**继续对话**可刷新已保存的消息。[ChatGPT 桌面端命令](https://learn.chatgpt.com/docs/app/commands#chats)

客户端握手或发现工具时会出现在 **AI 客户端**下拉框中，断开后会移除。桥接能读取路径时，每个已连接的 Codex 可执行文件各占一项，并显示其路径。悬停在下拉框上可查看配置目录和所选 Codex 的路径。如果助手提示需要识别所选 Codex 的可执行文件，请重启该客户端的 MCP 桥接。如果客户端能列出工具，却读不到压制会话，请打开使用该配置目录的助手，或从想连接的实例重新复制配置。

为桥接进程单独配置 Python 环境时，安装 [README 中的依赖](../../README.zh-Hans.md#python-依赖)。将解释器加入 `PATH`，或在启动 BluraySubtitle 前用 `BLURAYSUBTITLE_MCP_PYTHON` 指定其可执行文件。程序也可以复用 Codex 中已注册的 BluraySubtitle MCP 所用的 Python。

## 审阅方案

设计方案时，客户端默认从正片和独立 SP 各抽查一个可用视频，也可指定帧号补取画面。点**打开对比图文件夹**可查看同帧的原画和 VPy 输出，以及客户端记录的观察结果。客户端为某个视频提交脚本后，可审阅并点击**生成 VPy 对比图**。点**应用**将对比完成的脚本保存到该视频的当前 VPy，并应用方案中的参数。正式压制从压制页启动。

客户端可以列出和读取模板、新增模板，也可以将视频的当前 VPy 另存为模板。按视频行读取当前脚本，项目会话提交脚本时也要指定目标行。已有模板和默认模板可在设置中管理。[VPy 模板](Video-Encoding-and-VapourSynth.zh-Hans.md#vpy-模板)

播放列表检查会返回候选、已选播放列表和分集章节范围。压制推荐依据已安装的 CPU 编码器，以及应用已探测到的 GPU 编码格式和位深。在压制区选择推荐的设备和格式。
