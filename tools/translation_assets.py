"""Build a separately downloadable engine component for targets without upstream wheels."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def verify_engine_site(site: Path, runtime: Path, component: str) -> None:
    # The separate download is outside the regular application binary checks.
    imports = ["from sentencepiece import SentencePieceProcessor"]
    if component == "sentencepiece":
        from tools.macos_macho import inspect_macho

        python = runtime / "python/bin/python3"
        for extension in site.rglob("*.so"):
            info = inspect_macho(extension, "x86_64")
            if not info or info.minimum > (11, 0, 0):
                raise ValueError(f"Expected a macOS 11 Intel extension: {extension}")
            for dependency in info.loads:
                if not dependency.startswith(("/usr/lib/", "/System/Library/")):
                    raise ValueError(f"External dependency {dependency} in {extension}")
    else:
        python = runtime / "bin/python3"
        imports.extend(("from ctranslate2 import Translator", "from argostranslate import tokenizer, apply_bpe",
                        "import sacremoses.normalize, sacremoses.tokenize"))
    script = "\n".join(("import sys", "sys.path.insert(0, sys.argv[1])", *imports))
    subprocess.run([python, "-I", "-B", "-c", script, site.resolve()], check=True, timeout=90)


def write_engine_asset(site: Path, archive: Path, runtime: Path, component: str, *, desktop=False) -> None:
    verify_engine_site(site, runtime, component)
    # A stable digest lets the website keep one copy across builds with identical libraries.
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as output:
        for path in sorted(site.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            entry = ZipInfo(path.relative_to(site).as_posix())
            entry.compress_type = ZIP_DEFLATED
            output.writestr(entry, path.read_bytes())
    record = {"component": component, "sha256": sha256(archive.read_bytes()).hexdigest()}
    if desktop:
        record["local"] = str(archive.resolve())
    (runtime / "translation-native.json").write_text(json.dumps(record) + "\n", encoding="utf-8")
