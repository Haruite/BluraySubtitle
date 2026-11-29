# AI encode assistant

## Open a session

The AI encode assistant is unavailable on Windows 7.

On the Encode page, open **AI encode assistant** and select VPy and parameter design, main-playlist and episode inspection, or an encoder recommendation. To work on one main or independent SP video, right-click its row and choose **AI for this video**. The per-video session applies a VPy and encoder parameters to that row.

The **AI client** list shows the clients connected to this assistant over MCP. Select a connected client and click **Start conversation** to send the opening request. Type a follow-up in the message box and press **Ctrl+Enter** or click **Send**. **Continue conversation** reopens the saved conversation for that source, workflow, video scope, and client. The proposal panel appears as the client submits plans, reports, or frame comparisons. **Usage guide** opens this page in the same viewer as **Documentation** on the main toolbar.

To start a new conversation, open the **…** menu beside **AI client**, choose **Unlink conversation**, then click **Start conversation**. The assistant clears the binding for the current source, workflow, video scope, and client and archives the saved ID and messages in the `encode-chats` folder under the configuration directory.

Open the **…** menu beside **Requirements profile** in the project assistant to create, edit, or delete a profile. The selected requirements are available through `get_encode_context`. **Use without a profile** lets the assistant use the current Encode settings and requirements supplied in the conversation.

## Connect an MCP client

The setup scripts install the MCP dependencies. Standard packages can start the bridge with their bundled runtime. The bridge and the open application run on the same system. A Windows client can launch the bridge in WSL for a BluraySubtitle window running there.

### Send from the assistant

| Client | Conversation interface |
| --- | --- |
| Codex | Uses the executable shown for the selected connection. The assistant reuses a matching shared App Server when available. [Codex App Server](https://learn.chatgpt.com/docs/app-server) |
| OpenCode | Uses the OpenCode CLI supplied with the desktop app or installed separately. [OpenCode ACP](https://opencode.ai/docs/cli/acp/) |
| DeepSeek Harness | Uses `dsh` to start and resume conversations. The assistant retains the messages exchanged here. [DeepSeek Harness ACP](https://github.com/deepseek-ai/deepseek-harness/tree/master/packages/acp/acp) |
| VS Code / GitHub Copilot | Requires the GitHub Copilot CLI. [Copilot CLI ACP](https://docs.github.com/en/copilot/reference/copilot-cli-reference/acp-server) |
| Cursor | Requires the Cursor Agent CLI. [Cursor ACP](https://cursor.com/docs/cli/acp) |
| Claude Code | Requires a Claude Code installation and sign-in. [Claude Code CLI](https://code.claude.com/docs/en/cli-reference) |

When a connected client provides MCP tools but lacks a conversation interface for this window, start or continue the chat in that client. In Orca, configure MCP for the agent running the chat. The list shows the identity reported by that agent. [Orca native chat](https://orca.dev/docs/agents/native-chat)

### Use a conversation started in the client

1. Load the source on the Encode page. Open **AI encode assistant** for that source and click **Copy MCP configuration**. Wait for the confirmation.
2. In a client that supports local MCP commands, add a `stdio` server. Use the copied `command` for the executable and enter the copied `args` as its arguments. In the ChatGPT desktop app's local environment, open **Settings → MCP servers → Add server**, then save and restart the MCP connection. [ChatGPT desktop MCP configuration](https://learn.chatgpt.com/docs/extend/mcp#configure-in-the-chatgpt-desktop-app)
3. Keep the assistant open and send the text from **Copy starter prompt** in the client chat. To test the connection, ask the client to call `get_encode_context` and report the selected workflow and number of videos. For a reference, the client can use `list_documents` and `read_document` on demand.

To view a conversation started in a supported client, select the client and choose **Link conversation** from the **…** menu beside **AI client**. Paste its conversation ID. On Windows, use `Ctrl+Alt+L` in a ChatGPT desktop conversation to copy a link you can paste here. Use **Continue conversation** to refresh its saved messages after a reply in the client. [ChatGPT desktop commands](https://learn.chatgpt.com/docs/app/commands#chats)

Connections appear in **AI client** during the MCP handshake or tool discovery and disappear on disconnect. Each connected Codex executable has its own entry with its path when the bridge can retrieve it. Hover over the selector to see the configuration directory and the selected Codex path. If the assistant asks to identify the selected Codex executable, restart that client's MCP bridge. If a tool can be listed but cannot access the Encode session, open the assistant in the instance using that directory or copy the configuration again from the intended instance.

To configure a separate Python environment for the bridge, install the [dependencies in the README](../../README.md#python-packages). Put its interpreter on `PATH` or set `BLURAYSUBTITLE_MCP_PYTHON` to its executable path before starting BluraySubtitle. The application can also reuse the interpreter from an existing BluraySubtitle MCP registration in Codex.

## Review a proposal

For a design, the client can sample one main video and one independent SP by default, or request specific frames. **Open comparison folder** opens the aligned source and VPy output images and the client's observations. When the client proposes a script for a video, review it and click **Render VPy comparison**. Click **Apply** to save the compared script to that video's current VPy and apply the proposed parameters. Start the complete encode from the Encode page.

The client can list and read templates, add a new template, and save a video's current VPy as a template. The current script can be read by its video row, and a script proposal in a project session identifies that row. Manage existing templates and the default in Settings. [VPy templates](Video-Encoding-and-VapourSynth.md#vpy-templates)

Playlist inspection returns candidates, selected playlists, and episode chapter ranges. Encoder recommendations use the installed CPU encoders and the GPU codec and bit-depth pairs already probed by the application. Choose the recommended device and format in the Encode controls.
