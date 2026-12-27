"""Check shared assets and playlist extraction support in an assembled application."""

from hashlib import sha256
import json
import re
import subprocess
import sys
from pathlib import Path

from src.core.bdj_paths import java_archives
from src.core.i18n import Catalogs, LANGUAGE_DIRECTORY, MPV_LANGUAGE_DIRECTORY
from src.core.project_documentation import DOCS_DIRECTORY, ENCODE_GUIDES, README_PAGES
from src.core.translation import FROM_SIMPLIFIED, TO_SIMPLIFIED
from src.core.vs_scripts import SCRIPTS
from tools.build_bdj import verify_jars
from tools.install_menu_ocr import MODELS


_SCRIPTS = (Path("resource/bluraysubtitle_mcp.py"), Path("resource/vpy/default.vpy"))


def verify_application_assets(support: Path) -> None:
    runtime = support.parent if support.name == "app" else support
    legal = runtime / "legal"
    inputs = json.loads((legal / "source-index.json").read_text(encoding="utf-8"))
    if not inputs["plugins"] or not all(inputs["versions"].get(component) for component in
                                        ("ffmpeg", "fdk_aac", "x264", "x265", "mkvtoolnix", "pyqt")):
        raise ValueError("Missing corresponding source versions")
    if inputs["platform"] != "windows" or (runtime / "mpv.exe").is_file():
        verify_jars(java_archives(inputs["versions"]["libbluray"], runtime / "share/java"))
    for name in ("GPL-3.0.txt", "getnative-MIT.txt", "THIRD_PARTY_NOTICES.md", "THIRD_PARTY_NOTICES.zh-Hans.md"):
        if not (legal / name).stat().st_size:
            raise ValueError(f"Missing license material: {name}")
    if not any((legal / name).is_file() for name in ("LICENSE", "BluraySubtitle-LICENSE.txt")):
        raise ValueError("Missing BluraySubtitle license")
    notices = {"windows": "FDK-AAC-NOTICE.txt", "linux": "FDK-AAC-NOTICE.txt",
               "macos": "fdk-aac/NOTICE", "freebsd": "ports/fdk-aac-*/FRAUNHOFER_FDK_AAC"}
    if not any("You must retain the complete text" in path.read_text(encoding="utf-8", errors="replace")
               for path in legal.glob(notices[inputs["platform"]])):
        raise ValueError("Missing FDK-AAC license")
    for path in runtime.rglob("*.py"):
        if path.stem in SCRIPTS:
            raise ValueError(f"Unexpected downloadable VapourSynth script: {path}")
    folder = support / "resource/menu-ocr"
    record = json.loads((folder / "models.json").read_bytes())
    for name in MODELS:
        if sha256((folder / name).read_bytes()).hexdigest() != record[name]:
            raise RuntimeError(f"Invalid packaged OCR model: {name}")
    project = Path(__file__).resolve().parents[1]
    python_paths = list((runtime / "python/lib").glob("python*/site-packages")) if support.name == "app" else [runtime]
    for site in python_paths:
        for package in ("ctranslate2", "sentencepiece", "argostranslate", "sacremoses", "unidic", "unidic_lite"):
            if (site / package).exists():
                raise RuntimeError(f"On-demand translation component found in application package: {package}")
    if not any((site / "cutlet/exceptions.tsv").is_file() for site in python_paths):
        raise RuntimeError("Missing Cutlet spelling exceptions")
    for module in ("fugashi/fugashi", "mojimoji"):
        if not any(path.suffix in (".pyd", ".so") for site in python_paths for path in site.glob(module + ".*")):
            raise RuntimeError(f"Missing Cutlet dependency: {module}")
    for profile in (*FROM_SIMPLIFIED.values(), *TO_SIMPLIFIED.values()):
        paths = (site / "opencc/clib/share/opencc" / (profile + ".json") for site in python_paths)
        config = next((path for path in paths if path.is_file()), None)
        if config is None:
            raise RuntimeError(f"Missing OpenCC conversion profile: {profile}")
        sections = [json.loads(config.read_bytes())]
        while sections:
            section = sections.pop()
            if isinstance(section, list):
                sections.extend(section)
            elif isinstance(section, dict):
                if section.get("type") == "ocd2" and not (config.parent / section["file"]).is_file():
                    raise RuntimeError(f"Missing OpenCC dictionary: {section['file']}")
                sections.extend(section.values())
    for folder in (LANGUAGE_DIRECTORY, MPV_LANGUAGE_DIRECTORY):
        languages = Catalogs(support / folder, player=folder == MPV_LANGUAGE_DIRECTORY)
        if languages.errors or "zh" not in languages.languages:
            raise RuntimeError(f"Invalid packaged languages in {folder}: {languages.errors or 'missing Simplified Chinese'}")
    for catalog in (project / LANGUAGE_DIRECTORY).rglob("*.txt"):
        packaged = support / catalog.relative_to(project)
        if not packaged.is_file() or packaged.read_bytes() != catalog.read_bytes():
            raise RuntimeError(f"Missing or outdated packaged language file: {catalog.name}")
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
