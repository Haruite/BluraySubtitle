"""Check shared assets and playlist extraction support in an assembled application."""

import re
from pathlib import Path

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


def verify_tsmuxer(help_text: str, expected_commit: str | None = None) -> None:
    revision = re.search(r"\(git-([0-9a-f]{40})\)", help_text)
    required = ("--playlist-ranges=", "--demux-result=", "--check-pmt", "stn=audio:")
    if not revision or not all(option in help_text for option in required):
        raise RuntimeError("The packaged tsMuxeR lacks the Haruite/tsMuxer playlist interface or build revision")
    if expected_commit is not None and revision[1] != expected_commit:
        raise RuntimeError(f"Packaged tsMuxeR revision {revision[1]} does not match {expected_commit}")
