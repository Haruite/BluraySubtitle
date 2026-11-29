"""Drive saved conversations through ACP, Codex App Server, and Claude Code."""

from collections import deque
from contextlib import ExitStack
import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
from time import monotonic
from uuid import uuid4

from src.core.i18n import translate_text
from src.exports.utils import run_command
from src.runtime import TaskCancelled
from src.runtime.encode_codex import SERVER_NAME


_ENCODE_MCP_TOOLS = {
    'get_encode_context', 'read_encode_guide', 'list_documents', 'read_document', 'list_requirements',
    'save_requirements', 'check_playlists', 'get_encoder_options', 'submit_report', 'capture_frames',
    'preview_encode_plan', 'get_preview_result', 'cancel_preview', 'stage_encode_report',
    'list_vpy_templates', 'read_vpy_template', 'add_vpy_template', 'read_current_vpy', 'save_current_vpy_as_template',
}


class ChatProtocolError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class _ChatProcess:
    """Keep protocol reads interruptible even while the client waits on a model."""

    def __init__(self, command, directory, environment, cancelled, *, jsonrpc=False):
        self.command = command
        self.cancelled = cancelled
        self.jsonrpc = jsonrpc
        self.encode_session_id = ''
        self.incoming = Queue()
        self.stderr = deque(maxlen=8)
        self.request_id = 0
        self.process = run_command(
            command, wait=False, cwd=directory, env=environment, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            system_dll_search=sys.platform == 'win32' and getattr(sys, 'frozen', False),
        )
        self.readers = (
            Thread(target=self._read_stdout, daemon=True),
            Thread(target=self._read_stderr, daemon=True),
        )
        for reader in self.readers:
            reader.start()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        for reader in self.readers:
            reader.join(timeout=1)

    def _read_stdout(self):
        try:
            with self.process.stdout as output:
                for line in output:
                    self.incoming.put(line)
        finally:
            self.incoming.put(None)

    def _read_stderr(self):
        with self.process.stderr as output:
            for line in output:
                if line.strip():
                    self.stderr.append(line.strip())

    def events(self, *, timeout=None):
        deadline = monotonic() + timeout if timeout is not None else None
        while True:
            if self.cancelled():
                raise TaskCancelled()
            if deadline is not None and monotonic() >= deadline:
                raise ChatProtocolError(translate_text('The AI client did not answer in time.'))
            try:
                line = self.incoming.get(timeout=0.15)
            except Empty:
                continue
            if line is None:
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event
        self.process.wait(timeout=2)
        if self.process.returncode:
            self.readers[1].join(timeout=0.2)
            details = '\n'.join(self.stderr.copy())[-2000:]
            raise ChatProtocolError(translate_text('The AI client exited with code {code}. {details}').format(
                code=self.process.returncode, details=details,
            ))

    def write(self, data):
        message = {'jsonrpc': '2.0', **data} if self.jsonrpc else data
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + '\n')
        self.process.stdin.flush()

    def call(self, method, params, observe=None, *, timeout=30):
        self.request_id += 1
        request_id = self.request_id
        self.write({'id': request_id, 'method': method, 'params': params})
        for event in self.events(timeout=timeout):
            if 'method' in event:
                self.handle_event(event, observe)
            elif event.get('id') == request_id:
                if error := event.get('error'):
                    raise ChatProtocolError(error['message'], error.get('code'))
                return event.get('result') or {}
        raise ChatProtocolError(translate_text('The AI client closed the connection before replying.'))

    def handle_event(self, event, observe=None):
        if 'id' in event:
            if event['method'] == 'session/request_permission':
                params = event.get('params') or {}
                tool = params.get('toolCall') or {}
                prefix = SERVER_NAME + '-'
                title = tool.get('title') or ''
                outcome = {'outcome': 'cancelled'}
                if (self.encode_session_id and params.get('sessionId') == self.encode_session_id
                        and tool.get('kind') == 'other' and title.startswith(prefix)
                        and title[len(prefix):].partition(':')[0] in _ENCODE_MCP_TOOLS):
                    # Cursor identifies the injected MCP server and tool in this permission title.
                    choice = next((option for option in params.get('options', ()) if option['kind'] == 'allow_once'),
                                  None)
                    if choice is not None:
                        outcome = {'outcome': 'selected', 'optionId': choice['optionId']}
                self.write({'id': event['id'], 'result': {'outcome': outcome}})
            else:
                self.write({'id': event['id'], 'error': {
                    'code': -32601, 'message': 'This request requires the native client.',
                }})
        elif observe is not None:
            observe(event.get('method'), event.get('params') or {})


def _message_text(content):
    if isinstance(content, str):
        return content
    return '\n'.join(part['text'] for part in (content or ()) if part.get('type') == 'text' and part.get('text'))


def _codex_history(client, thread_id):
    params = {'threadId': thread_id, 'sortDirection': 'asc', 'limit': 40, 'itemsView': 'full'}
    turns = []
    try:
        while True:
            page = client.call('thread/turns/list', params)
            turns.extend(page['data'])
            if not (cursor := page.get('nextCursor')):
                break
            params['cursor'] = cursor
    except ChatProtocolError as error:
        if error.code != -32601:
            raise
        turns = client.call('thread/read', {'threadId': thread_id, 'includeTurns': True})['thread']['turns']
    messages = []
    for turn in turns:
        for item in turn['items']:
            if item['type'] == 'userMessage' and (text := _message_text(item['content'])):
                messages.append(('user', text))
            elif item['type'] == 'agentMessage' and item.get('text'):
                messages.append(('assistant', item['text']))
    return messages


def _shared_codex_matches(command, directory, env, control_socket: Path) -> bool:
    if not control_socket.exists():
        return False
    try:
        result = run_command(
            [*command, 'app-server', 'daemon', 'version'], cwd=directory, env=env,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            system_dll_search=sys.platform == 'win32' and getattr(sys, 'frozen', False),
        )
        if result.returncode != 0:
            return False
        status = json.loads(result.stdout)
        version = status['cliVersion']
        return (status['status'] == 'running' and bool(version)
                and version == status['managedCodexVersion'] == status['appServerVersion']
                and Path(status['managedCodexPath']).samefile(command[0])
                and Path(status['socketPath']).samefile(control_socket))
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        return False


def codex_conversation(command, directory, env, bridge, chat_id, prompt, ready, update, cancelled):
    identity = {'clientInfo': {'name': 'bluraysubtitle', 'title': 'BluraySubtitle', 'version': '1'}}
    codex_home = Path(env.get('CODEX_HOME') or Path.home() / '.codex').expanduser()
    control_socket = codex_home / 'app-server-control' / 'app-server-control.sock'
    use_shared = _shared_codex_matches(command, directory, env, control_socket)
    if cancelled():
        raise TaskCancelled()
    with ExitStack() as stack:
        client = None
        if use_shared:
            try:
                with ExitStack() as proxy:
                    shared = proxy.enter_context(_ChatProcess(
                        [*command, 'app-server', 'proxy'], directory, env, cancelled,
                    ))
                    shared.call('initialize', identity, timeout=5)
                    stack.enter_context(proxy.pop_all())
                    client = shared
            except (OSError, ChatProtocolError, subprocess.SubprocessError):
                pass
        if client is None:
            client = stack.enter_context(_ChatProcess([*command, 'app-server'], directory, env, cancelled))
            client.call('initialize', identity)
        client.write({'method': 'initialized'})
        history = _codex_history(client, chat_id) if chat_id else []
        if prompt is None:
            ready(chat_id, history)
            return

        # A turn sent by the assistant is authorized to use its own MCP tools. The
        # App Server still owns approvals for other tools and the GUI owns Apply.
        config = {'mcp_servers': {SERVER_NAME: {
            **bridge, 'enabled': True, 'required': True, 'enabled_tools': sorted(_ENCODE_MCP_TOOLS),
            'default_tools_approval_mode': 'approve',
        }}}
        if chat_id:
            client.call('thread/resume', {'threadId': chat_id, 'config': config, 'excludeTurns': True}, timeout=60)
        else:
            thread = client.call('thread/start', {'cwd': str(directory), 'config': config}, timeout=60)['thread']
            chat_id = thread['id']
        ready(chat_id, history)
        replies = {}
        completed = None

        def observe(method, params):
            nonlocal completed
            target_turn = params.get('turn', {}).get('id') if method == 'turn/completed' else params.get('turnId')
            if params.get('threadId') != chat_id or target_turn != turn['id']:
                return
            if method == 'item/agentMessage/delta':
                item_id = params['itemId']
                replies[item_id] = replies.get(item_id, '') + params['delta']
            elif method == 'item/completed' and params['item']['type'] == 'agentMessage':
                item = params['item']
                replies[item['id']] = item['text']
            elif method == 'turn/completed':
                completed = params['turn']
            else:
                return
            update(list(replies.values()))

        early = []
        turn = client.call('turn/start', {'threadId': chat_id, 'input': [{'type': 'text', 'text': prompt}]},
                           lambda method, params: early.append((method, params)))['turn']
        try:
            for method, params in early:
                observe(method, params)
            if completed is None:
                for event in client.events():
                    client.handle_event(event, observe)
                    if completed is not None:
                        break
        except TaskCancelled:
            try:
                client.write({'id': client.request_id + 1, 'method': 'turn/interrupt',
                              'params': {'threadId': chat_id, 'turnId': turn['id']}})
            except OSError:
                pass
            raise
        status = (completed or {}).get('status')
        if status == 'interrupted':
            raise TaskCancelled()
        if status != 'completed':
            error = (completed or {}).get('error') or {}
            raise ChatProtocolError(error.get('message') or translate_text('The AI response did not complete.'))


def acp_conversation(command, directory, env, bridge, chat_id, prompt, ready, update, cancelled):
    with _ChatProcess(command, directory, env, cancelled, jsonrpc=True) as client:
        capabilities = client.call('initialize', {
            'protocolVersion': 1, 'clientCapabilities': {},
            'clientInfo': {'name': 'bluraysubtitle', 'title': 'BluraySubtitle', 'version': '1'},
        }).get('agentCapabilities', {})
        servers = [{'name': SERVER_NAME, **bridge, 'env': []}] if bridge else []
        params = {'cwd': str(directory), 'mcpServers': servers}
        history = []
        replies = []

        def observe(method, data):
            if method != 'session/update' or data.get('sessionId') != chat_id:
                return
            change = data['update']
            if change['sessionUpdate'] != 'agent_message_chunk':
                return
            content = change.get('content') or {}
            if content.get('type') != 'text' or not (text := content.get('text')):
                return
            replies.append(text)
            update([''.join(replies)])

        def replay(method, data):
            if method != 'session/update' or data.get('sessionId') != chat_id:
                return
            change = data['update']
            role = {'user_message_chunk': 'user', 'agent_message_chunk': 'assistant'}.get(change['sessionUpdate'])
            content = change.get('content') or {}
            if role and content.get('type') == 'text' and (value := content.get('text')):
                if history and history[-1][0] == role:
                    history[-1] = (role, history[-1][1] + value)
                else:
                    history.append((role, value))

        if chat_id:
            params['sessionId'] = chat_id
            if capabilities.get('loadSession'):
                client.call('session/load', params, replay, timeout=60)
            elif prompt is not None:
                client.call('session/resume', params, timeout=60)
                history = None
            else:
                raise ChatProtocolError(translate_text('This AI client cannot read a saved conversation.'))
        else:
            chat_id = client.call('session/new', params, timeout=60)['sessionId']
        ready(chat_id, history)
        if prompt is not None:
            if bridge:
                client.encode_session_id = chat_id
            try:
                result = client.call('session/prompt', {
                    'sessionId': chat_id, 'prompt': [{'type': 'text', 'text': prompt}],
                }, observe, timeout=None)
            except TaskCancelled:
                try:
                    client.write({'method': 'session/cancel', 'params': {'sessionId': chat_id}})
                except OSError:
                    pass
                raise
            stop_reason = result.get('stopReason')
            if stop_reason == 'cancelled':
                raise TaskCancelled()
            if stop_reason == 'refusal' and not replies:
                raise ChatProtocolError(translate_text('The AI response did not complete.'))


def claude_conversation(command, directory, env, bridge, chat_id, prompt, ready, update, cancelled):
    history = []
    if chat_id:
        claude_dir = Path(env.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
        transcript = next((claude_dir / 'projects').glob(f'*/{chat_id}.jsonl'), None)
        if transcript is None:
            raise ChatProtocolError(translate_text('The saved Claude Code conversation could not be found.'))
        with transcript.open(encoding='utf-8') as source:
            for line in source:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                role = event.get('type')
                if role in ('user', 'assistant') and not event.get('isSidechain') and not event.get('isMeta'):
                    if text := _message_text(event.get('message', {}).get('content')):
                        history.append((role, text))
    if prompt is None:
        ready(chat_id, history)
        return

    target = ['--resume', chat_id] if chat_id else ['--session-id', str(uuid4())]
    options = ['--print', '--verbose', '--output-format', 'stream-json', '--mcp-config',
               json.dumps({'mcpServers': {SERVER_NAME: bridge}}, ensure_ascii=False)]
    with _ChatProcess([*command, *options, *target], directory, env, cancelled) as client:
        client.process.stdin.write(prompt)
        client.process.stdin.close()
        replies = []
        outcome = None
        for event in client.events():
            kind = event.get('type')
            if kind == 'system' and event.get('subtype') == 'init':
                ready(event['session_id'], history)
            elif kind == 'assistant' and (text := _message_text(event['message']['content'])):
                replies.append(text)
                update(replies)
            elif kind == 'result':
                outcome = event
        if outcome is None or outcome.get('is_error'):
            details = '\n'.join((outcome or {}).get('errors') or ())
            raise ChatProtocolError(details or translate_text('The AI response did not complete.'))
        if not replies and outcome.get('result'):
            update([outcome['result']])
