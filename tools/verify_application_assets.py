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


def verify_tsmuxer(help_text: str) -> None:
    if (not re.search(r"\(git-[0-9a-f]{40}\)", help_text)
            or not all(option in help_text for option in ("--playlist-ranges=", "--demux-result=", "--check-pmt", "stn=audio:"))):
        raise RuntimeError("The packaged tsMuxeR lacks the Haruite/tsMuxer playlist interface or build revision")
