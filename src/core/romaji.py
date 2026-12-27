"""Load Cutlet with a private, verified UniDic Lite dictionary only for Japanese names."""

from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import shlex
import tarfile
from tempfile import TemporaryDirectory
from threading import Lock, local
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .atomic_text import write_text_atomic
from .i18n import translate_text
from .translation_download import check_cancel, download
from .translation_engine import _cached, _digest


_REQUIRED = {"char.bin", "dicrc", "matrix.bin", "mecabrc", "sys.dic", "unk.dic"}
_LOCK = Lock()
_READY = {}
_LOCAL = local()


def _install(models, progress, cancelled):
    def report(done, total):
        progress(translate_text("Downloading UniDic Lite · {size:.1f} MiB").format(size=done / 1048576), done, total)

    report(0, 0)
    request = Request("https://pypi.org/pypi/unidic-lite/json", headers={"User-Agent": "BluraySubtitle/1.0"})
    with urlopen(request, timeout=15) as response:
        archive, = (f for f in json.load(response)["urls"] if f["packagetype"] == "sdist" and not f["yanked"])
    link = urlsplit(archive["url"])
    invalid = translate_text("UniDic Lite dictionary verification failed.")
    if link.scheme != "https" or link.netloc != "files.pythonhosted.org":
        raise ValueError(invalid)
    models.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=models) as tmp:
        path = Path(tmp) / "dictionary.tar.gz"
        download(archive["url"], path, report, cancelled)
        check_cancel(cancelled)
        progress(translate_text("Checking the UniDic Lite dictionary…"), 0, 0)
        if _digest(path) != archive["digests"]["sha256"]:
            raise ValueError(invalid)
        stage = Path(tmp) / "dictionary"
        stage.mkdir()
        files = {}
        with tarfile.open(path, "r|gz") as package:
            for entry in package:
                check_cancel(cancelled)
                name = PurePosixPath(entry.name)
                if (not entry.isfile() or name.parts[1:-1] != ("unidic_lite", "dicdir")
                        or name.name not in _REQUIRED | {"BSD", "COPYING", "AUTHORS", "version"}):
                    continue
                digest = sha256()
                with package.extractfile(entry) as data, (stage / name.name).open("xb") as out:
                    while block := data.read(262144):
                        check_cancel(cancelled)
                        out.write(block)
                        digest.update(block)
                files[name.name] = digest.hexdigest()
        if not _REQUIRED <= files.keys():
            raise ValueError(invalid)
        check_cancel(cancelled)
        installed = models / f"unidic-{Path(tmp).name}"
        stage.rename(installed)
        write_text_atomic(models / "unidic.json", json.dumps({"directory": installed.name, "files": files}))
    return installed


def romanizer(models: Path, progress, cancelled):
    check_cancel(cancelled)
    try:
        from cutlet import Cutlet
    except (ImportError, OSError) as error:
        raise RuntimeError(translate_text("Cutlet is unavailable. {error}").format(error=error)) from error
    with _LOCK:
        check_cancel(cancelled)
        directory = _READY.get(models)
        if not directory:
            progress(translate_text("Checking the UniDic Lite dictionary…"), 0, 0)
            directory = _cached(models, "unidic", verify=True)
            if directory is None or any(not (directory / name).is_file() for name in _REQUIRED):
                directory = _install(models, progress, cancelled)
            _READY[models] = directory
    # Each thread owns its MeCab tagger. Preserve unknown names, digits and existing Latin text.
    if getattr(_LOCAL, "directory", None) != directory:
        args = shlex.join(["-r", (directory / "mecabrc").as_posix(), "-d", directory.as_posix()])
        _LOCAL.converter = Cutlet("hepburn", use_foreign_spelling=False, ensure_ascii=False, mecab_args=args)
        _LOCAL.directory = directory
    return _LOCAL.converter
