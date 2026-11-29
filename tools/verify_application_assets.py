"""Check the documentation, VPy template, and MCP bridge in an assembled application."""

import json
from pathlib import Path
import subprocess

from src.core.project_documentation import DOCS_DIRECTORY, ENCODE_GUIDES, README_PAGES


_SCRIPTS = (Path("resource/bluraysubtitle_mcp.py"), Path("resource/vpy/default.vpy"))


def verify_application_assets(support: Path) -> None:
    project = Path(__file__).resolve().parents[1]
    docs = (path.relative_to(project) for path in (project / DOCS_DIRECTORY).rglob("*") if path.is_file())
    for relative in dict.fromkeys((*README_PAGES, *ENCODE_GUIDES.values(), *docs, *_SCRIPTS)):
        asset = support / relative
        if not asset.is_file() or asset.stat().st_size == 0:
            raise RuntimeError(f"Missing or empty packaged application asset: {relative}")
    for relative in _SCRIPTS:
        compile((support / relative).read_bytes(), str(relative), "exec")


def verify_mcp_bridge(launcher: Path, work: Path, environment: dict[str, str]) -> None:
    requests = (
        {"id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "package-verifier", "version": "1"},
        }},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
    )
    result = subprocess.run(
        [launcher, "--mcp-bridge", "--config-dir", str(work / "mcp-check")],
        cwd=work, env=environment, capture_output=True, timeout=30, encoding="utf-8", errors="replace",
        input="".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in requests),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(f"Packaged MCP bridge exited with {result.returncode}: {result.stderr[-4000:]}")
    replies = {reply.get("id"): reply.get("result", {}) for reply in map(json.loads, result.stdout.splitlines())}
    tools = {tool["name"] for tool in replies.get(2, {}).get("tools", [])}
    if (replies.get(1, {}).get("serverInfo", {}).get("name") != "BluraySubtitle"
            or not {"get_encode_context", "read_document", "list_vpy_templates"} <= tools):
        raise RuntimeError(f"Packaged MCP bridge failed to initialize and list its tools: {result.stderr[-4000:]}")
