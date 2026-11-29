"""Select an AI client and keep its conversation associated with an Encode task."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import which
import sys
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from src.core.i18n import translate_text
from src.exports.utils import system_tool_environment
from src.runtime import TaskCancelled
from src.runtime.encode_assistant import write_assistant_text
from src.runtime.encode_chat_protocol import acp_conversation, claude_conversation, codex_conversation
from src.runtime.encode_codex import codex_command, prepare_encode_mcp_configuration


MCP_CLIENT_FAMILIES = {
    'codex': 'chatgpt',
    'codex cli': 'chatgpt',
    'codex desktop': 'chatgpt',
    'codex mcp client': 'chatgpt',
    'chatgpt': 'chatgpt',
    'chatgpt desktop': 'chatgpt',
    'opencode': 'opencode',
    'copilot': 'vscode',
    'copilot cli': 'vscode',
    'github copilot cli': 'vscode',
    'visual studio code': 'vscode',
    'vscode': 'vscode',
    'deepseek harness': 'deepseek',
    'dsh mcp client': 'deepseek',
    'cursor': 'cursor',
    'cursor agent': 'cursor',
    'cursor cli': 'cursor',
    'cursor vscode': 'cursor',
    'claude': 'claude',
    'claude code': 'claude',
}

MCP_CLIENT_DISPLAY_NAMES = {
    'chatgpt': 'Codex',
    'opencode': 'OpenCode',
    'vscode': 'VS Code / GitHub Copilot',
    'deepseek': 'DeepSeek Harness',
    'cursor': 'Cursor',
    'claude': 'Claude Code',
}


@dataclass(frozen=True)
class ChatClient:
    key: str
    command: tuple[str, ...] = ()
    unavailable: str = ''
    replay: bool = True


@dataclass(frozen=True)
class ChatRecord:
    chat_id: str = ''
    messages: tuple[tuple[str, str], ...] = ()


def mcp_chat_client_key(name: str, title: str = '') -> str:
    for value in (name, title):
        identity = ' '.join(value.casefold().replace('-', ' ').replace('_', ' ').split())
        if identity in MCP_CLIENT_FAMILIES:
            return MCP_CLIENT_FAMILIES[identity]
    return ''


def _cli(names, search_path, *, npm_package='', installed=()):
    for name in (*names, *installed):
        if not (executable := which(str(name), path=search_path)):
            continue
        path = Path(executable)
        if sys.platform != 'win32' or path.suffix.lower() not in ('.cmd', '.bat'):
            return (executable,)
        if not npm_package or not (node := which('node', path=f'{path.parent}{os.pathsep}{search_path}')):
            continue
        package = path.parent / 'node_modules' / npm_package
        try:
            entry = json.loads((package / 'package.json').read_text(encoding='utf-8'))['bin']
            script = package / (entry if isinstance(entry, str) else entry[path.stem])
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if script.is_file():
            return (node, str(script))
    return ()


def chat_client(key: str) -> ChatClient:
    env = system_tool_environment()
    search_path = env.get('PATH', '')
    user_dir = Path.home()
    native_app_data = user_dir / 'AppData/Local'
    app_data = Path(env.get('LOCALAPPDATA') or native_app_data)
    local_bin = user_dir / '.local/bin'
    command = ()
    replay = True
    if key == 'chatgpt':
        if (which('codex', path=search_path) or which('chatgpt-desktop', path=search_path)
                or (app_data / 'Microsoft/WindowsApps/chatgpt-desktop.exe').exists()):
            command = ('codex',)
        unavailable = 'Install ChatGPT desktop or Codex CLI to send messages to a local Codex chat.'
    elif key == 'opencode':
        command = _cli(('opencode', 'opencode-cli'), search_path, npm_package='opencode-ai', installed=(
            app_data / 'Programs/ai.opencode.desktop/resources/opencode-cli.exe',
            user_dir / 'AppData/Local/Programs/ai.opencode.desktop/resources/opencode-cli.exe',
            user_dir / '.opencode/bin/opencode',
            Path('/Applications/OpenCode.app/Contents/Resources/opencode-cli'),
        ))
        if command:
            command += ('acp',)
        unavailable = 'Install OpenCode or make its opencode CLI available on PATH.'
    elif key == 'vscode':
        command = _cli((
            app_data / 'GitHubCopilotCLI/copilot.exe',
            native_app_data / 'GitHubCopilotCLI/copilot.exe',
            'copilot',
            local_bin / 'copilot',
        ), search_path, npm_package='@github/copilot')
        if command and Path(command[0]).parent.name.lower() == 'copilot-shim':
            command = _cli((local_bin / 'copilot',), search_path)
        if command:
            command += ('--acp', '--stdio')
        unavailable = 'VS Code can open a chat. Continuing and reading Copilot conversations requires the GitHub Copilot CLI.'
    elif key == 'deepseek':
        command = _cli(('dsh',), search_path, npm_package='@deepseek-ai/dsh', installed=(local_bin / 'dsh',))
        if not command:
            wrappers = (
                app_data / 'Programs/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd',
                user_dir / 'AppData/Local/Programs/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd',
                Path('/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh'),
            )
            # The desktop bundle supplies this launcher. All chat text travels over ACP stdin.
            wrapper = next((path for path in wrappers if path.is_file()), None)
            if wrapper is not None:
                command = (str(wrapper),)
        if command:
            command += ('--profile', 'acp')
        unavailable = 'Install DeepSeek Harness or make its dsh CLI available on PATH.'
        replay = False
    elif key == 'cursor':
        command = _cli(('cursor-agent', 'agent'), search_path, installed=(
            local_bin / 'agent', user_dir / '.cursor/bin/agent.exe',
        ))
        if not command and sys.platform == 'win32':
            # The official Windows package supplies this launcher. It only receives the ACP subcommand.
            launcher = next((directory / 'cursor-agent/agent.cmd' for directory in (app_data, native_app_data)
                             if (directory / 'cursor-agent/agent.cmd').is_file()), None)
            if launcher is not None:
                command = (str(launcher),)
        if command:
            command += ('acp',)
        unavailable = 'Install the Cursor Agent CLI to start and continue Cursor conversations here.'
    elif key == 'claude':
        command = _cli(('claude',), search_path, npm_package='@anthropic-ai/claude-code', installed=(
            local_bin / 'claude', local_bin / 'claude.exe',
        ))
        unavailable = 'Install and sign in to Claude Code to send messages from this window.'
    else:
        unavailable = 'This client is connected through MCP. Start or continue its conversation in the client.'
    return ChatClient(key, command, '' if command else translate_text(unavailable), replay)


def chat_task_path(directory: Path, source_scope: tuple, row_key, workflow: str, client: str) -> Path:
    mode, source, movie = source_scope
    key = (mode, os.path.normcase(os.path.abspath(source)) if source else '', movie, row_key, workflow, client)
    identity = sha256(json.dumps(key).encode('utf-8')).hexdigest()
    return directory / 'encode-chats' / (identity + '.json')


def parse_chat_id(client: str, value: str) -> str:
    value = value.strip()
    if value.startswith('codex://') and client == 'chatgpt':
        link = urlsplit(value)
        if link.netloc == 'threads':
            value = link.path.removeprefix('/')
    if client == 'claude':
        try:
            return str(UUID(value))
        except ValueError as error:
            raise ValueError(translate_text('Enter a valid conversation ID or a ChatGPT local chat link.')) from error
    if not 1 <= len(value) <= 160 or any(not (c.isascii() and (c.isalnum() or c in '-_')) for c in value):
        raise ValueError(translate_text('Enter a valid conversation ID or a ChatGPT local chat link.'))
    return value


def read_chat_record(path: Path) -> ChatRecord:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return ChatRecord()
    if not isinstance(data['id'], str):
        raise ValueError(translate_text('Enter a valid conversation ID or a ChatGPT local chat link.'))
    messages = tuple((role, value) for role, value in data['messages']
                     if role in ('user', 'assistant') and isinstance(value, str))
    return ChatRecord(data['id'], messages)


def unlink_chat_record(path: Path, chat_id: str) -> None:
    saved_id = read_chat_record(path).chat_id
    if not saved_id:
        return
    if saved_id != chat_id:
        raise ValueError(translate_text('The conversation binding changed. Review the current conversation.'))
    # Preserve the transcript for clients that cannot replay it.
    path.rename(path.with_name(f'unlinked-{uuid4().hex}{path.suffix}'))


def exchange_encode_chat(client: ChatClient, directory: Path, path: Path, prompt: str | None,
                         attached_id: str, cancelled, changed) -> ChatRecord:
    """Send a turn or read a specific chat and save each resolved conversation ID."""
    if not client.command:
        raise RuntimeError(client.unavailable)
    current = read_chat_record(path)
    chat_id = attached_id or current.chat_id
    if chat_id:
        chat_id = parse_chat_id(client.key, chat_id)
    if prompt is None and (not chat_id or not client.replay):
        return current

    env = system_tool_environment()
    command = client.command
    if client.key == 'chatgpt':
        command = codex_command(env.get('PATH', ''))
    bridge = prepare_encode_mcp_configuration(directory, cancelled) if prompt is not None else None
    if cancelled() or (prompt is not None and bridge is None):
        raise TaskCancelled()
    history = current.messages if chat_id == current.chat_id else ()
    replies = ()
    opened = False

    def save(new_id, messages):
        nonlocal current
        record = ChatRecord(new_id, messages)
        if record != current:
            write_assistant_text(path, json.dumps({'id': record.chat_id, 'messages': record.messages}, ensure_ascii=False))
        current = record

    def ready(found_id, messages):
        nonlocal opened, history
        found_id = parse_chat_id(client.key, found_id)
        if chat_id and found_id != chat_id:
            raise RuntimeError(translate_text('The AI client returned a different conversation ID.'))
        opened = True
        if messages is not None:
            history = tuple(messages)
        save(found_id, history)
        changed(ChatRecord(found_id, history + (('user', prompt),) if prompt else history))

    def answer(messages):
        nonlocal replies
        replies = tuple(('assistant', text) for text in messages if text)
        changed(ChatRecord(current.chat_id, history + (('user', prompt),) + replies))

    conversation = {'chatgpt': codex_conversation, 'claude': claude_conversation}.get(client.key, acp_conversation)
    try:
        conversation(command, directory, env, bridge, chat_id, prompt, ready, answer, cancelled)
        if not opened:
            raise RuntimeError(translate_text('The AI client did not return a conversation ID.'))
    finally:
        if prompt is not None and replies and opened:
            save(current.chat_id, history + (('user', prompt),) + replies)
    if prompt is not None and not replies:
        save(current.chat_id, history + (('user', prompt),))
    return current
