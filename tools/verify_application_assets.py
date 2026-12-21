"""Check shared assets and playlist extraction support in an assembled application."""

from hashlib import sha256
import json
import re
import subprocess
import sys
from pathlib import Path

from src.core.project_documentation import DOCS_DIRECTORY, ENCODE_GUIDES, README_PAGES
from tools.install_menu_ocr import MODELS


_SCRIPTS = (Path("resource/bluraysubtitle_mcp.py"), Path("resource/vpy/default.vpy"))


def verify_application_assets(support: Path) -> None:
    folder = support / "resource/menu-ocr"
    record = json.loads((folder / "models.json").read_bytes())
    for name in MODELS:
        if sha256((folder / name).read_bytes()).hexdigest() != record[name]:
            raise RuntimeError(f"Invalid packaged OCR model: {name}")
    project = Path(__file__).resolve().parents[1]
    docs = (path.relative_to(project) for path in (project / DOCS_DIRECTORY).rglob("*") if path.is_file())
    for relative in dict.fromkeys((*README_PAGES, *ENCODE_GUIDES.values(), *docs, *_SCRIPTS,
                                   "resource/menu-glyphs.json", "resource/menu-ocr/LICENSE")):
        asset = support / relative
        if not asset.is_file() or asset.stat().st_size == 0:
            raise RuntimeError(f"Missing or empty packaged application asset: {relative}")
    for relative in _SCRIPTS:
        compile((support / relative).read_bytes(), str(relative), "exec")


def verify_udfread(library: Path) -> None:
    # Release the DLL before Windows removes the unpacked test directory.
    script = (
        "from src.core.udf import load_udfread\n"
        "import sys\n"
        "lib = load_udfread(sys.argv[1])\n"
        "volume = lib.udfread_init()\n"
        "assert volume\n"
        "lib.udfread_close(volume)"
    )
    subprocess.run([sys.executable, "-B", "-S", "-c", script, library.resolve(strict=True)],
                   cwd=Path(__file__).resolve().parents[1], check=True)


def verify_tsmuxer(help_text: str, expected_commit: str | None = None) -> None:
    revision = re.search(r"\(git-([0-9a-f]{40})\)", help_text)
    required = ("--playlist-ranges=", "--demux-result=", "--check-pmt", "--check-bdmv-clip", "stn=audio:")
    if not revision or not all(option in help_text for option in required):
        raise RuntimeError("The packaged tsMuxeR lacks the Haruite/tsMuxer playlist interface or build revision")
    if expected_commit is not None and revision[1] != expected_commit:
        raise RuntimeError(f"Packaged tsMuxeR revision {revision[1]} does not match {expected_commit}")
