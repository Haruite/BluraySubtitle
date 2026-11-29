"""Start the BluraySubtitle MCP bridge as a local stdio server."""

import argparse
import asyncio
import base64
from contextlib import asynccontextmanager
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from PyQt6.QtCore import QCoreApplication
from PyQt6.QtNetwork import QLocalSocket


INSTRUCTIONS = (
    'For Encode workflows, start with get_encode_context and follow its workflow. A requirements profile is optional. '
    'If none is selected, use the user’s request and the active Encode settings. For design, sample the selected '
    'main and SP by default, inspect the images, and preview a VPy/parameter plan. Report observed changes from '
    'the before/after images before asking the user to apply the plan. For checks and recommendations, inspect '
    'the available evidence and submit a report. Each video has its own VPy. Read it with read_current_vpy and '
    'pass its row_id when proposing a script change. The user applies changes inside BluraySubtitle.'
)


def _read_connection(connection_file: Path) -> dict:
    try:
        return json.loads(connection_file.read_text(encoding='utf-8'))
    except FileNotFoundError as error:
        raise RuntimeError(
            f'Open the AI encode assistant in the BluraySubtitle instance using {connection_file.parent} as its '
            'configuration directory. Keep the assistant open or copy the MCP configuration from the intended instance.'
        ) from error


def _exchange(socket: QLocalSocket, connection: dict, request: dict, timeout_ms: int = 10000) -> dict:
    socket.connectToServer(connection['socket'])
    if not socket.waitForConnected(min(3000, timeout_ms)):
        raise RuntimeError('Unable to connect to the active BluraySubtitle window. Reopen the assistant.')
    message = json.dumps({'token': connection['token'], **request}, ensure_ascii=False).encode('utf-8') + b'\n'
    socket.write(message)
    socket.flush()
    while not socket.canReadLine():
        if not socket.waitForReadyRead(timeout_ms) and not socket.canReadLine():
            raise RuntimeError('The BluraySubtitle window did not answer. Retry when loading is complete.')
    reply = json.loads(bytes(socket.readLine()))
    if 'error' in reply:
        raise RuntimeError(reply['error'])
    return reply['result']


def _request(connection_file: Path, tool: str, arguments: dict) -> dict:
    connection = _read_connection(connection_file)
    socket = QLocalSocket()
    try:
        return _exchange(socket, connection, {'tool': tool, 'arguments': arguments})
    finally:
        socket.abort()


def _windows_process_executable(pid: int) -> str:
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32')
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL

    process = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return ''
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(buffer))
        return buffer.value if kernel.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(length)) else ''
    finally:
        kernel.CloseHandle(process)


def _parent_executable() -> str:
    pid = os.getppid()
    try:
        if sys.platform == 'win32':
            return _windows_process_executable(pid)
        if sys.platform == 'darwin':
            buffer = ctypes.create_string_buffer(4096)
            size = ctypes.CDLL('/usr/lib/libproc.dylib').proc_pidpath(pid, buffer, len(buffer))
            return os.fsdecode(buffer.value) if size > 0 else ''
        if sys.platform.startswith('freebsd'):
            value = subprocess.check_output(['/sbin/sysctl', '-n', f'kern.proc.pathname.{pid}'],
                                            stderr=subprocess.DEVNULL, timeout=1)
            return os.fsdecode(value.rstrip(b'\n'))
        return os.readlink(f'/proc/{pid}/exe')
    except (AttributeError, OSError, subprocess.SubprocessError):
        return ''


class _ClientPresence:
    """Keep a local socket open while the stdio client is available."""

    def __init__(self, connection_file: Path):
        self.connection_file = connection_file
        self.identity = ('', '', '')
        self.stopping = Event()
        self.thread = None

    async def observe(self, context, call_next):
        result = await call_next(context)
        params = context.session.client_params
        if params is not None:
            info = params.client_info
            self.identity = info.name, info.title or '', info.version
        if self.thread is None and (params is not None or context.method in ('server/discover', 'tools/list', 'tools/call')):
            self.thread = Thread(target=self._watch, daemon=True)
            self.thread.start()
        return result

    @asynccontextmanager
    async def lifespan(self, _server):
        try:
            yield
        finally:
            self.stopping.set()
            if self.thread is not None:
                await asyncio.to_thread(self.thread.join)

    def _watch(self):
        executable = _parent_executable()
        while not self.stopping.is_set():
            try:
                connection = _read_connection(self.connection_file)
                if connection.get('client_presence') is True:
                    identity = self.identity
                    socket = QLocalSocket()
                    try:
                        _exchange(socket, connection, {
                            'operation': 'client_presence', 'name': identity[0], 'title': identity[1],
                            'version': identity[2], 'executable': executable,
                        }, timeout_ms=1000)
                        while (socket.state() == QLocalSocket.LocalSocketState.ConnectedState
                               and not self.stopping.is_set() and self.identity == identity):
                            socket.waitForDisconnected(1000)
                    finally:
                        socket.abort()
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
                # The assistant can be closed or replaced independently of the MCP client.
                pass
            self.stopping.wait(1)


def create_server(config_dir: Path) -> MCPServer:
    connection_file = config_dir / 'encode-mcp-connection.json'
    presence = _ClientPresence(connection_file)
    server = MCPServer('BluraySubtitle', instructions=INSTRUCTIONS,
                       middleware=[presence.observe], lifespan=presence.lifespan)

    async def call(tool: str, **arguments):
        try:
            return await asyncio.to_thread(_request, connection_file, tool, arguments)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as error:
            raise ToolError(str(error)) from error

    @server.prompt()
    def encode_assistant(requirements: str = '') -> str:
        """Start the workflow currently selected in the BluraySubtitle assistant."""
        return f'{INSTRUCTIONS}\nCurrent request: {requirements}' if requirements else INSTRUCTIONS

    @server.tool()
    async def get_encode_context() -> dict:
        """Read the workflow, requirements, video rows, devices and template assignments."""
        return await call('get_encode_context')

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def list_vpy_templates() -> dict:
        """List built-in and user VPy templates by name and ID."""
        return await call('list_vpy_templates')

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def read_vpy_template(template_id: str) -> dict:
        """Read a reusable VPy template by its ID."""
        return await call('read_vpy_template', template_id=template_id)

    @server.tool()
    async def add_vpy_template(name: str, vpy_script: str) -> dict:
        """Add a new reusable VPy template with a top-level a assignment."""
        return await call('add_vpy_template', name=name, vpy_script=vpy_script)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def read_current_vpy(revision: str, row_id: str = '') -> dict:
        """Read a video's current VPy file. In a single-video session, row_id may be omitted."""
        return await call('read_current_vpy', revision=revision, row_id=row_id)

    @server.tool()
    async def save_current_vpy_as_template(revision: str, name: str, row_id: str = '') -> dict:
        """Save the current VPy as a new reusable template without the video's runtime paths."""
        return await call('save_current_vpy_as_template', revision=revision, name=name, row_id=row_id)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def read_encode_guide(language: Literal['en', 'zh'] | None = None) -> dict[str, str]:
        """Read the Encode assistant usage guide on demand. Defaults to the application's language."""
        return await call('read_encode_guide', language=language)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def list_documents() -> dict:
        """List the bundled README pages and documentation when the user needs a reference."""
        return await call('list_documents')

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def read_document(path: str) -> dict[str, str]:
        """Read one bundled Markdown page on request by its relative path, such as README.md."""
        return await call('read_document', path=path)

    @server.tool()
    async def list_requirements() -> dict:
        """List remembered requirements and the profile selected in the application."""
        return await call('list_requirements')

    @server.tool()
    async def save_requirements(name: str, requirements: str) -> dict:
        """Save or update a named requirements profile in a project session. Select it for this session."""
        return await call('save_requirements', name=name, requirements=requirements)

    @server.tool()
    async def check_playlists(revision: str) -> dict:
        """Inspect main-playlist candidates and detect missing, invalid, or overlapping episode ranges."""
        return await call('check_playlists', revision=revision)

    @server.tool()
    async def get_encoder_options(revision: str) -> dict:
        """Get installed CPU encoders and probed GPU codec/bit-depth pairs for a recommendation."""
        return await call('get_encoder_options', revision=revision)

    @server.tool()
    async def submit_report(revision: str, report: str) -> dict:
        """Show a playlist assessment or encoder recommendation, with reasons, in the project dialog."""
        return await call('submit_report', revision=revision, report=report)

    @server.tool()
    async def capture_frames(revision: str, row_id: str = '', frames: list[int] | None = None) -> dict:
        """Sample one main and one independent SP by default. Explicit frame numbers target one row."""
        return await call('capture_frames', revision=revision, row_id=row_id, frames=frames or [])

    @server.tool()
    async def preview_encode_plan(
        revision: str, rationale: str, filter_values: dict[str, float] | None = None,
        encoder_parameters: dict[str, str] | None = None, vpy_script: str = '', row_id: str = '',
    ) -> dict:
        """Compare a draft with the original frames. Pass the video's row_id for script edits in a project session.
        Read filter names with read_current_vpy. Parameter keys are device IDs."""
        return await call('preview_encode_plan', revision=revision, rationale=rationale,
                          filter_values=filter_values or {}, encoder_parameters=encoder_parameters or {},
                          vpy_script=vpy_script, row_id=row_id)

    @server.tool()
    async def get_preview_result(revision: str, job_id: str) -> CallToolResult:
        """Read comparison status and frames as image content. Pass an empty job ID for the current job."""
        result = await call('get_preview_result', revision=revision, job_id=job_id)
        blocks = []
        for sample in result.get('samples', ()):
            for frame in sample['frames']:
                for label in ('before', 'after'):
                    path = frame.get(label)
                    if path:
                        blocks.append(TextContent(text=f"{sample['name']} · frame {frame['frame']} · {label}"))
                        blocks.append(ImageContent(
                            data=base64.b64encode(Path(path).read_bytes()).decode('ascii'), mimeType='image/png',
                        ))
        return CallToolResult(content=[TextContent(text=json.dumps(result, ensure_ascii=False)), *blocks])

    @server.tool()
    async def cancel_preview(revision: str, job_id: str) -> dict:
        """Cancel the active frame render."""
        return await call('cancel_preview', revision=revision, job_id=job_id)

    @server.tool()
    async def stage_encode_report(revision: str, draft_id: str, observations: str) -> dict:
        """Record what the compared frames show, which issue improved and any trade-off. Include frame references."""
        return await call('stage_encode_report', revision=revision, draft_id=draft_id, observations=observations)

    return server


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config-dir', required=True, type=Path)
    arguments = parser.parse_args()
    app = QCoreApplication([sys.argv[0]])
    create_server(arguments.config_dir.resolve()).run(transport='stdio')
