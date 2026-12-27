"""Install LibreTranslate's native runtime beside the language files on first use."""

from contextlib import contextmanager
from hashlib import sha256
from importlib import import_module, invalidate_caches
import json
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import sys
import sysconfig
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

from .atomic_text import write_text_atomic
from .i18n import translate_text
from .translation_download import check_cancel, download


ENGINE_URL = "https://sbx.mysmy.top/tools/BluraySubtitle/LibreTranslate"

# Only install the dependencies used by the Argos tokenizer and translation backend.
COMPONENT_REQUIREMENTS = {"ctranslate2": ">=4,<5", "sentencepiece": ">=0.2,<0.3", "sacremoses": ">=0.0.53,<0.2"}


# Keep the cache across application updates. Native modules must match the interpreter ABI.
def engine_directory(models: Path) -> Path:
    machine = sysconfig.get_platform() if sys.platform == "win32" else platform.machine().lower()
    abi = sys.implementation.cache_tag + ("t" if sysconfig.get_config_var("Py_GIL_DISABLED") else "")
    return models.parent / "engine" / f"{sys.platform}-{machine}-{abi}"


def engine_installed(models: Path, route=()) -> bool:
    root = engine_directory(models)
    if _cached(root, "core", verify=False) is None:
        return False
    needs_bpe = any((models / f"{src}_{dst}/bpe.model").is_file() for src, dst in route)
    return not needs_bpe or _native_package().get("component") == "core" or _cached(root, "bpe", verify=False) is not None


def _wheel(project):
    from packaging.specifiers import SpecifierSet
    from packaging.tags import sys_tags
    from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename

    request = Request(f"https://pypi.org/pypi/{project}/json", headers={"User-Agent": "BluraySubtitle/1.0"})
    with urlopen(request, timeout=15) as response:
        metadata = json.load(response)
    tags = {tag: rank for rank, tag in enumerate(sys_tags())}
    candidates = []
    compatible = SpecifierSet(COMPONENT_REQUIREMENTS.get(project, ""))
    for files in metadata["releases"].values():
        for file in files:
            if file["packagetype"] != "bdist_wheel" or file.get("yanked"):
                continue
            if urlsplit(file["url"]).netloc != "files.pythonhosted.org" or not file["url"].startswith("https://"):
                continue
            try:
                name, version, _, supported = parse_wheel_filename(file["filename"])
            except InvalidWheelFilename:
                continue
            if name != canonicalize_name(project) or version.is_prerelease or version not in compatible:
                continue
            if file.get("requires_python") and not SpecifierSet(file["requires_python"]).contains(
                    platform.python_version(), prereleases=True):
                continue
            rank = min((tags[tag] for tag in supported if tag in tags), default=None)
            if rank is not None:
                candidates.append((version, -rank, file["url"], file["digests"]["sha256"]))
    if not candidates:
        raise ValueError(translate_text("No compatible LibreTranslate component was found for {name}.").format(name=project))
    return max(candidates)[2:]


def _native_package():
    # FreeBSD builds the complete runtime. Intel macOS only needs a separate SentencePiece extension.
    runtime = getattr(sys, "_bluray_freebsd_runtime", None) or getattr(sys, "_bluray_macos_runtime", None)
    if runtime:
        path = Path(runtime) / "translation-native.json"
        if path.is_file():
            return json.loads(path.read_bytes())
    return {}


def _digest(file):
    digest = sha256()
    with file.open("rb") as data:
        for chunk in iter(lambda: data.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unpack(archive, expected, target, files, cancelled):
    if _digest(archive) != expected:
        raise ValueError(translate_text("The LibreTranslate engine download failed verification."))
    with ZipFile(archive) as package:
        for entry in package.infolist():
            check_cancel(cancelled)
            path = PurePosixPath(entry.filename)
            if entry.is_dir():
                continue
            if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in entry.filename or ":" in entry.filename:
                raise ValueError(translate_text("The LibreTranslate engine download failed verification."))
            # Wheels can put importable files under .data/{purelib,platlib}. Do not install scripts or .pth files.
            if path.parts[0].endswith(".data"):
                if len(path.parts) < 3 or path.parts[1] not in ("purelib", "platlib"):
                    continue
                path = PurePosixPath(*path.parts[2:])
            if path.suffix in (".pth", ".pyc"):
                continue
            output = target / path
            output.parent.mkdir(parents=True, exist_ok=True)
            digest = sha256()
            with package.open(entry) as data, output.open("xb") as stream:
                while chunk := data.read(256 * 1024):
                    check_cancel(cancelled)
                    stream.write(chunk)
                    digest.update(chunk)
            files[path.as_posix()] = digest.hexdigest()


def _cached(root, component, *, verify):
    try:
        record = json.loads((root / f"{component}.json").read_bytes())
        name = record["directory"]
        if not re.fullmatch(component + r"-[\w-]+", name) or not record["files"]:
            return None
        directory = (root / name).resolve()
        if directory.parent != root.resolve():
            return None
        for relative, digest in record["files"].items():
            path = directory / relative
            if not path.is_file() or (verify and (not path.resolve().is_relative_to(directory) or _digest(path) != digest)):
                return None
        return directory
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return None


def _install(root, component, native, progress, cancelled):
    projects = ("core",) if native.get("component") == "core" else ("ctranslate2", "sentencepiece", "argos-translate-lt")
    if component == "bpe":
        projects = ("sacremoses", "regex", "click", "joblib", "cloudpickle", "tqdm")
        if sys.platform == "win32":
            projects += ("colorama",)
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as temporary:
        stage = Path(temporary) / "site"
        archive = Path(temporary) / "download.zip"
        files = {}
        for i, project in enumerate(projects, 1):
            check_cancel(cancelled)

            def report(done, total):
                progress(translate_text("Downloading LibreTranslate ({step}/{count}) · {name} · {size:.1f} MiB").format(
                    step=i, count=len(projects), name=project, size=done / 1048576), done, total)

            report(0, 0)
            if project == native.get("component"):
                digest = native["sha256"]
                if not re.fullmatch("[a-f0-9]{64}", digest):
                    raise ValueError(translate_text("The LibreTranslate engine download failed verification."))
                local = native.get("local")
                if local and Path(local).is_file():
                    _unpack(Path(local), digest, stage, files, cancelled)
                    continue
                url = f"{ENGINE_URL}/{digest}.zip" if native.get("version") else f"{ENGINE_URL}-{digest}.zip"
            else:
                url, digest = _wheel(project)
            download(url, archive, report, cancelled)
            _unpack(archive, digest, stage, files, cancelled)
        check_cancel(cancelled)
        if component == "core" and sys.platform == "win32" and sysconfig.get_platform() == "win-arm64":
            # CTranslate2 imports the standard DLL name. SentencePiece ships this same
            # ARM64 OpenMP runtime under a wheel-specific name.
            runtime = stage / "ctranslate2/vcomp140.dll"
            supplied = next((stage / "sentencepiece.libs").glob("vcomp140-*.dll"), None)
            if supplied and not runtime.exists():
                shutil.copyfile(supplied, runtime)
                files["ctranslate2/vcomp140.dll"] = files[supplied.relative_to(stage).as_posix()]
        directory = root / f"{component}-{Path(temporary).name}"
        stage.rename(directory)
    return directory, files


@contextmanager
def _search_path(directory):
    sys.path.insert(0, str(directory))
    try:
        invalidate_caches()
        yield
    finally:
        sys.path.remove(str(directory))


_LOAD_LOCK = Lock()
_LOADED = {}


def _activate(root, component, native, progress, cancelled):
    # Verify once per process. The files must be in their final location before loading a Windows DLL.
    if (root, component) in _LOADED:
        return _LOADED[root, component]
    progress(translate_text("Checking the LibreTranslate engine…"), 0, 0)
    directory = _cached(root, component, verify=True)
    files = None
    if directory is None:
        directory, files = _install(root, component, native, progress, cancelled)
    modules = None
    try:
        with _search_path(directory):
            if component == "core":
                from ctranslate2 import Translator
                from argostranslate import tokenizer
                from sentencepiece import SentencePieceProcessor

                modules = (Translator, tokenizer, SentencePieceProcessor)
            if component == "bpe" or native.get("component") == "core":
                import_module("sacremoses.normalize")
                import_module("sacremoses.tokenize")
                import_module("argostranslate.apply_bpe")
        if files is not None:
            write_text_atomic(root / f"{component}.json", json.dumps(
                {"directory": directory.name, "files": files}, sort_keys=True))
    except (ImportError, OSError, AttributeError, RuntimeError):
        if files is not None:
            # An unimportable new install must not replace a previous working cache.
            shutil.rmtree(directory, ignore_errors=True)
        raise
    _LOADED[root, component] = modules
    return modules


def load_engine(models: Path, progress, cancelled, *, bpe=False):
    """Only put the verified packages on the import path while loading their modules."""
    root = engine_directory(models)
    with _LOAD_LOCK:
        check_cancel(cancelled)
        try:
            native = _native_package()
            modules = _activate(root, "core", native, progress, cancelled)
            if bpe and native.get("component") != "core":
                _activate(root, "bpe", native, progress, cancelled)
            return modules
        except (ImportError, OSError, BadZipFile, AttributeError) as error:
            raise RuntimeError(translate_text("LibreTranslate is unavailable. {error}").format(error=error)) from error
