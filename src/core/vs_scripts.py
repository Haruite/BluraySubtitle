"""Download and verify per-user VapourSynth filter scripts."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
from http.client import HTTPException
import io
from pathlib import Path
import tarfile
from urllib.parse import urlsplit
from urllib.request import urlopen
import zipfile

from src.core.atomic_text import write_text_atomic
from src.core.i18n import translate_text


# Verify downloaded source before and after applying compatibility edits.
SCRIPTS = {
    "mvsfunc": (
        "AmusementClub/mvsfunc/1b913ba5e59c12bab4649dae2779c2ed6633ca3d/mvsfunc.py",
        "2b8707752d09b3fe62d5217b58fbec65e64e44575ee107920362dfd341a3e640",
    ),
    "muvsfunc": (
        "WolframRhodium/muvsfunc/634d58c0f6464b1454813153aba85c78e17ab3a0/muvsfunc.py",
        "a4a286a012e2eda49d15c8fb1b7fc1ae337b121dd5a5bb4d7d3c7226a323e141",
    ),
    "mirvsfunc": (
        "AmusementClub/vapoursynth-script/562a42b2e455f72e9528d009825b39aaf80be9fc/mirvsfunc.py",
        "eac111d6a2ae17fba1a3980dee7f18691bc4347269b129d55d46daf4b0cef83b",
    ),
    "muvsfunc_numpy": (
        "WolframRhodium/muvsfunc/2cabbe4a920919a4d8ee1417afcd3e95318dd603/Collections/muvsfunc_numpy.py",
        "291b5fc08a13dcea2ab75503628601e09451738561884d6195625d0ac2a14b96",
    ),
    "nnedi3_resample": (
        "HomeOfVapourSynthEvolution/nnedi3_resample/35580975d83bf89dabee4c620439d5d833bc212a/nnedi3_resample.py",
        "09df2b59d0a8c8f88f6208310d3b4da588895365e71685277a8f32d3f0fe74a0",
        "b2bd0d2f857ce8935e9d7804335b53bdf3028b39cebffefd4d5c0a55997eb8b1",
    ),
    "vsTAAmbk": (
        "HomeOfVapourSynthEvolution/vsTAAmbk/280dc3d69b640a62421c8a9c79a1070c69f5b4eb/vsTAAmbk.py",
        "0f3bc23380cd9d41155a64f6d9ab24c4aa67eca629d2d5f297408dcc637edf27",
        "971c512d317a79c9bcb2b6dba13aba223f14f123e617882e6b9ef23474322998",
    ),
    "adjust": (
        "dubhatervapoursynth/vapoursynth-adjust/a3af7cb57cb37747b0667346375536e65b1fed17/adjust.py",
        "085c340b9f066591eba39e51d1749f15f24028a4eb62fbd9aa69967552a59828",
    ),
    "dfttest2": (
        "AmusementClub/vs-dfttest2/f7b94134bc8b93edc4d3364d73f8625e3422a849/dfttest2.py",
        "58514fb2b049f7bdf18ef55c7f40384e3c6b58e012c857d46460106bdf5dd672",
    ),
    "vsmlrt": (
        "AmusementClub/vs-mlrt/ffddebe7ce0d46ed206c792f2abbe6ac3b2b1774/scripts/vsmlrt.py",
        "eeb3b20d70514b3c3357e68a83c342abc5db1e7281b130134e14928d7829d730",
        "6d5beaf82f795c2bcd83e557201ae0c82a18ec9dccc1cd5f05007a75e5ef6fc4",
    ),
    "MCDenoise": (
        "https://www.deb-multimedia.org/pool/main/t/templinearapproximate-dmo/templinearapproximate-dmo_3.orig.tar.xz",
        "5ef60df630dbb09fddd48ccc1b7fe0ebc5296e7736ee69bcca2fd56c78d3eab7",
        "2f5a364de2b2f83b9ed077c2d324c0870e8e12968d2d17e5d96ae32a8f47745c",
    ),
    # Legacy API used by vsTAAmbk (Toon and LSFmod), before the package rewrite.
    "havsfunc": (
        "HomeOfVapourSynthEvolution/havsfunc/7f0a9a7a37b60a05b9f408024d203e511e544a61/havsfunc.py",
        "6bf04bb611a155c1cc2b2c039cfb85fced20d10c62a109be1ee31fc320af7d37",
    ),
}
_VSUTIL_FILES = tuple(f"vsutil/{name}.py" for name in ("__init__", "_metadata", "clips", "func", "info", "types"))
_VSUTIL_WHEEL = (
    "https://files.pythonhosted.org/packages/35/89/daadc3c87b3c0f1f5ca36fd900222ea4c023af6a4acefd033ef7f55df3b5/"
    "vsutil-0.8.0-py3-none-any.whl"
)


def scripts_directory() -> Path:
    # Outside the replaceable app/runtime, also for portable updates and VSEdit.
    return Path.home() / ".bluraysubtitle" / "VapourSynthScripts"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _missing_vsutil_files(directory: Path) -> list[str]:
    return [path for path in _VSUTIL_FILES if not (directory / path).is_file()]


def missing_scripts(directory: Path) -> list[str]:
    missing = [name for name in SCRIPTS if not (directory / f"{name}.py").is_file()]
    # A new havsfunc install includes vsutil. Repair its dependency separately for an existing script.
    if "havsfunc" in SCRIPTS and "havsfunc" not in missing and _missing_vsutil_files(directory):
        missing.append("vsutil")
    return missing


def _patch(name: str, text: str) -> str:
    if name == "MCDenoise":
        return text.replace("vs.get_core()", "vs.core")
    if name == "nnedi3_resample":
        return text.replace("core.get_format(csp)", "core.get_video_format(csp)")
    if name == "vsTAAmbk":
        # The input hash fixes the two obsolete GRAY10 registration lines.
        lines = text.splitlines()
        del lines[23:25]
        return "\n".join(lines).replace(
            "eval('vs.GRAY' + str(bps))", "core.query_video_format(vs.GRAY, vs.INTEGER, bps, 0, 0).id",
        )
    if name == "vsmlrt":
        # R79 returns str where Classic used bytes.
        text = text.replace('path = b""', 'path = ""', 1).replace('if path == b"":', 'if not path:')
        text = text.replace("os.path.dirname(path).decode()", "os.path.dirname(os.fsdecode(path))")
        for expression in ('core.migx.Version()["migraphx_version_build"]', *(
                f'core.{backend}.DeviceProperties(device_id)["name"]' for backend in ("trt", "migx", "trt_rtx"))):
            text = text.replace(expression + ".decode()", f"os.fsdecode({expression})")
    return text


def _mirror(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname == "raw.githubusercontent.com":
        parts = parsed.path.lstrip("/").split("/", 3)
        if len(parts) == 4:
            owner, project, commit, path = parts
            return f"https://cdn.jsdmirror.com/gh/{owner}/{project}@{commit}/{path}"
    if parsed.hostname == "files.pythonhosted.org":
        return "https://mirrors.tuna.tsinghua.edu.cn/pypi/web" + parsed.path
    if parsed.hostname == "www.deb-multimedia.org":
        return "https://mirrors.ustc.edu.cn/deb-multimedia" + parsed.path
    return ""


def _download(url: str, timeout: int) -> bytes:
    with urlopen(url, timeout=timeout) as response:
        data = response.read(1024 * 1024)
    if len(data) == 1024 * 1024:
        raise ValueError(translate_text("Checksum mismatch for {name}.").format(name=url.rsplit("/", 1)[1]))
    return data


def _script_bytes(data: bytes) -> bytes:
    text = "\n".join(line.rstrip() for line in data.decode("utf-8-sig").splitlines()).strip("\n")
    return text.encode("utf-8")


def _fetch(url: str, digest: str, preferred: dict[str, int], *, script=False) -> bytes:
    """Race only the first pinned file per host, then reuse the verified winner for this batch."""
    urls = (url, _mirror(url))
    host = urlsplit(url).netloc

    def read(index, timeout):
        data = _download(urls[index], timeout)
        if script:
            data = _script_bytes(data)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(translate_text("Checksum mismatch for {name}.").format(name=url.rsplit("/", 1)[1]))
        return data

    if not urls[1]:
        return read(0, 45)
    errors = (OSError, ValueError, HTTPException)
    if host in preferred:
        index = preferred[host]
        try:
            return read(index, 8)
        except errors:
            preferred.pop(host)
            data = read(1 - index, 45)
            preferred[host] = 1 - index
            return data

    pool = ThreadPoolExecutor(max_workers=2)
    try:
        pending = {pool.submit(read, i, 12): i for i in (0, 1)}
        for future in as_completed(pending):
            index = pending.pop(future)
            try:
                data = future.result()
            except errors:
                if not pending:
                    raise
                continue
            preferred[host] = index
            return data
    finally:
        # A slow request can finish in the background. Only the caller writes files.
        pool.shutdown(wait=False, cancel_futures=True)


def _install_vsutil(directory: Path, preferred: dict[str, int]) -> None:
    missing = _missing_vsutil_files(directory)
    if not missing:
        return
    data = _fetch(_VSUTIL_WHEEL, "b14751680f1aa47a8671a943932e160fc3b6029b3e60227875fd73d7a47dac86", preferred)
    with zipfile.ZipFile(io.BytesIO(data)) as wheel:
        write_text_atomic(directory / "licenses/vsutil-MIT.txt", wheel.read("vsutil-0.8.0.dist-info/LICENSE").decode())
        for path in missing:
            write_text_atomic(directory / path, wheel.read(path).decode())


def install_script(name: str, directory: Path, *, preferred: dict[str, int] | None = None) -> None:
    if preferred is None:
        preferred = {}
    if name == "vsutil":
        _install_vsutil(directory, preferred)
        return
    url, expected, *_ = SCRIPTS[name]
    if not url.startswith("https://"):
        url = "https://raw.githubusercontent.com/" + url
    if name == "MCDenoise":
        data = _fetch(url, "635fbca7c28fde25dd6657ad7b2285d80381c9f6bea254092f29ca90e914f809", preferred)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as source:
            data = source.extractfile("templinearapproximate-3/MCDenoise.py").read()
            notice = source.extractfile("templinearapproximate-3/LICENSE").read().decode("utf-8")
        data = _script_bytes(data)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(translate_text("Checksum mismatch for {name}.").format(name=name))
        write_text_atomic(directory / "licenses/MCDenoise-MIT.txt", notice)
    else:
        data = _fetch(url, expected, preferred, script=True)
    text = data.decode("utf-8")
    text = _patch(name, text)
    if _digest(text) != SCRIPTS[name][-1]:
        raise ValueError(translate_text("Compatibility patch failed for {name}.").format(name=name))
    if name == "havsfunc":
        _install_vsutil(directory, preferred)
    compile(text, name + ".py", "exec")
    write_text_atomic(directory / (name + ".py"), text)


def with_script_path(script: str) -> str:
    """VSScript can ignore PYTHONPATH. Resolve the user directory in the host process."""
    if "# BluraySubtitle VS scripts" in script:
        return script
    lines = script.splitlines(keepends=True)
    for node in ast.parse(script).body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", ())]) - 1
        lines.insert(start, (
            "# BluraySubtitle VS scripts\n"
            "import os as _bs_os, sys as _bs_sys\n"
            "_bs_scripts = _bs_os.path.expanduser('~/.bluraysubtitle/VapourSynthScripts')\n"
            "if _bs_scripts not in _bs_sys.path:\n"
            "    _bs_sys.path.insert(0, _bs_scripts)\n"
        ))
        break
    return "".join(lines)
