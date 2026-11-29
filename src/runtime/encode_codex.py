"""Resolve the active Encode MCP bridge and the Codex executable."""

import json
from importlib.util import find_spec
from pathlib import Path
from shutil import which
import subprocess
import sys
from typing import Callable, Sequence

from src.core.app_config import application_support_directory, macos_application_bundle
from src.core.i18n import translate_text
from src.exports.utils import run_command, system_tool_environment
from src.runtime.windows_shell import launch_system_powershell


BRIDGE_FILENAME = 'bluraysubtitle_mcp.py'
SERVER_NAME = 'bluraysubtitle'
MCP_WINDOWS_UNAVAILABLE = 'The AI encode assistant is unavailable on Windows 7.'


def encode_mcp_supported() -> bool:
    return sys.platform != 'win32' or sys.getwindowsversion().platform_version[:2] > (6, 1)


def _encode_mcp_configuration(directory: Path, python: str) -> dict:
    script = application_support_directory() / 'resource' / BRIDGE_FILENAME
    return {'command': python, 'args': [str(script), '--config-dir', str(directory)]}


def _managed_bridge_launcher() -> Path | None:
    if runtime := getattr(sys, '_bluray_freebsd_runtime', None):
        if (Path(runtime) / 'mcp/mcp').is_dir():
            return Path(runtime).parent / 'BluraySubtitle'
        return None
    if getattr(sys, 'frozen', False):
        return Path(sys.executable) if find_spec('mcp') is not None else None
    if (runtime := getattr(sys, '_bluray_macos_runtime', None)) and find_spec('mcp') is not None:
        if app := macos_application_bundle():
            return app / 'Contents/MacOS/BluraySubtitle'
        return Path(runtime) / 'bin/BluraySubtitle'
    return None


def _windows_desktop_codex() -> str | None:
    command = ('[Console]::OutputEncoding = [Text.Encoding]::UTF8; '
               'Get-AppxPackage -Name OpenAI.Codex | Select-Object -ExpandProperty InstallLocation')
    try:
        with launch_system_powershell(['-Command', command], stdout=subprocess.PIPE) as process:
            try:
                output, _ = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                return None
            if process.returncode:
                return None
    except OSError:
        return None
    for directory in filter(None, output.decode('utf-8-sig', errors='replace').splitlines()):
        program = Path(directory) / 'app/resources/codex.exe'
        if program.is_file():
            return str(program)
    return None


def codex_command(path: str) -> list[str]:
    codex = which('codex', path=path)
    if not codex and sys.platform == 'win32':
        codex = _windows_desktop_codex()
    if not codex:
        raise FileNotFoundError(translate_text('Install Codex CLI and make the codex command available on PATH.'))
    if sys.platform == 'win32' and Path(codex).suffix.lower() in ('.cmd', '.bat'):
        # Invoke the npm entry point directly so TOML and file paths do not go through cmd.exe.
        npm_root = Path(codex).parent
        script = npm_root / 'node_modules' / '@openai' / 'codex' / 'bin' / 'codex.js'
        node = which('node', path=f'{npm_root};{path}')
        if node and script.is_file():
            return [node, str(script)]
        raise FileNotFoundError(translate_text('Codex CLI requires its executable or its npm installation with Node.js.'))
    return [codex]


def _bridge_python(codex: Sequence[str], directory: Path, environment: dict[str, str],
                   cancelled: Callable[[], bool]) -> str:
    path = environment.get('PATH', '')
    options = {
        'cwd': directory, 'env': environment, 'stdin': subprocess.DEVNULL,
        'capture_output': True, 'timeout': 5, 'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        'system_dll_search': sys.platform == 'win32' and getattr(sys, 'frozen', False),
    }
    configured = environment.get('BLURAYSUBTITLE_MCP_PYTHON')
    candidates = [configured] if configured else []
    if not configured:
        if codex:
            try:
                result = run_command([*codex, 'mcp', 'get', SERVER_NAME, '--json'], **options)
                if result.returncode == 0:
                    transport = json.loads(result.stdout)['transport']
                    if (transport['type'] == 'stdio' and Path(transport['command']).stem.lower().startswith('python')
                            and any(Path(arg).name == BRIDGE_FILENAME for arg in transport.get('args', ()))):
                        candidates.append(transport['command'])
            except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError):
                pass
        if not getattr(sys, 'frozen', False):
            candidates.append(sys.executable)
        candidates.extend(('python3', 'python'))
    for candidate in dict.fromkeys(which(item, path=path) for item in candidates):
        if cancelled():
            return ''
        if not candidate:
            continue
        try:
            result = run_command([candidate, '-B', '-c',
                                  'from mcp.server import MCPServer; from PyQt6.QtNetwork import QLocalSocket'], **options)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return candidate
    raise RuntimeError(translate_text('Install the MCP bridge dependencies in a Python environment. See Usage guide.'))


def prepare_encode_mcp_configuration(directory: Path, cancelled: Callable[[], bool], *,
                                     codex: Sequence[str] | None = None) -> dict | None:
    if cancelled():
        return None
    if not encode_mcp_supported():
        raise RuntimeError(translate_text(MCP_WINDOWS_UNAVAILABLE))
    environment = system_tool_environment()
    if not environment.get('BLURAYSUBTITLE_MCP_PYTHON'):
        launcher = _managed_bridge_launcher()
        if launcher is not None and launcher.is_file():
            return {'command': str(launcher), 'args': ['--mcp-bridge', '--config-dir', str(directory)]}
    if codex is None:
        try:
            codex = codex_command(environment.get('PATH', ''))
        except FileNotFoundError:
            codex = ()
    python = _bridge_python(codex, directory, environment, cancelled)
    return _encode_mcp_configuration(directory, python) if python else None
