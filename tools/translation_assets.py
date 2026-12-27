"""Build a separately downloadable engine component for targets without upstream wheels."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sysconfig
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from tools.macos_build_support import digest, download, fingerprint, message


def engine_version(ctx, component, sources):
    # A patch update of Python or a new build directory does not change the extension ABI.
    target = [component, ctx.arch, sysconfig.get_config_var("SOABI")]
    if component == "core":
        ports = {name: version for name, version in ctx.system_packages.items()
                 if name.endswith("-sentencepiece") or re.fullmatch(r"gcc[0-9]+", name)
                 or name in ("sentencepiece", "openblas", "protobuf", "abseil", "libyaml")}
        target.extend([ctx.version, ports])
    else:
        target.append("macOS 11")
    return fingerprint([target, sources])


def published_digest(version):
    # Only the authenticated publishing step supplies this index. Never take the
    # expected hash of executable code from an unauthenticated directory listing.
    path = os.environ.get("BLURAY_TRANSLATION_INDEX")
    if not path:
        return None
    entries = {}
    for line in Path(path).read_text(encoding="ascii").splitlines():
        if not re.fullmatch(r"[a-f0-9]{64} [a-f0-9]{64}", line):
            raise ValueError(message("Invalid component cache {path}.", path=path))
        key, checksum = line.split()
        if key in entries:
            raise ValueError(message("Invalid component cache {path}.", path=path))
        entries[key] = checksum
    return entries.get(version)


def published_engine(ctx, checksum, site):
    from src.core.translation_engine import ENGINE_URL, _unpack

    print(message("Restoring {name} {revision}", name="LibreTranslate", revision=checksum), flush=True)
    archive = download(f"{ENGINE_URL}/{checksum}.zip", ctx.downloads, checksum)
    _unpack(archive, checksum, site, {}, lambda: False)
    return archive


def verify_engine_site(site: Path, runtime: Path, component: str) -> None:
    # The separate download is outside the regular application binary checks.
    imports = ["from sentencepiece import SentencePieceProcessor"]
    if component == "sentencepiece":
        from tools.macos_python_runtime import verify_translation_extensions

        python = runtime / "python/bin/python3"
        verify_translation_extensions(site, "x86_64")
    else:
        python = runtime / "bin/python3"
        imports.extend(("from ctranslate2 import Translator", "from argostranslate import tokenizer, apply_bpe",
                        "import sacremoses.normalize, sacremoses.tokenize"))
    script = "\n".join(("import sys", "sys.path.insert(0, sys.argv[1])", *imports))
    subprocess.run([python, "-I", "-B", "-c", script, site.resolve()], check=True, timeout=90)


def write_engine_asset(ctx, site: Path, archive: Path, runtime: Path, component: str, *, desktop=False) -> None:
    verify_engine_site(site, runtime, component)
    # A stable digest lets the website keep one copy across builds with identical libraries.
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as output:
        for path in sorted(site.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            entry = ZipInfo(path.relative_to(site).as_posix())
            entry.compress_type = ZIP_DEFLATED
            output.writestr(entry, path.read_bytes())
    checksum = digest(archive)
    previous = published_digest(ctx.engine_version)
    if previous and checksum != previous:
        # Rebuilding identical sources can change debug paths or the ZIP encoding.
        # Keep the exact bytes that clients of this version already verify.
        with TemporaryDirectory(dir=archive.parent) as tmp:
            restored = Path(tmp)
            original = published_engine(ctx, previous, restored)
            verify_engine_site(restored, runtime, component)
            shutil.copyfile(original, archive)
        checksum = previous
    record = {"component": component, "version": ctx.engine_version, "sha256": checksum}
    if desktop:
        record["local"] = str(archive.resolve())
    (runtime / "translation-native.json").write_text(json.dumps(record) + "\n", encoding="utf-8")
