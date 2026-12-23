"""Fetch public, checksum-pinned GitHub release assets for the GUI and Desktop setup."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
import hashlib
from http.client import HTTPException
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.core.i18n import translate_text


MIRRORS = ("https://edgeone.gh-proxy.org/", "https://hk.gh-proxy.org/")
_NETWORK_ERRORS = (OSError, HTTPException, ValueError)


def _open_asset(url: str, *, api=False):
    # Time the first real block, then continue on the same connection.
    headers = {"Accept": "application/octet-stream"} if api else {}
    with ExitStack() as stack:
        response = stack.enter_context(urlopen(Request(url, headers=headers), timeout=45 if api else 12))
        block = response.read(128 * 1024)
        if not block.startswith((b"PK\x03\x04", b"7z\xbc\xaf\x27\x1c")):
            raise ValueError(translate_text("Invalid download from {host}.").format(host=urlsplit(url).hostname))
        stack.pop_all()
        return response, block


def _close_unused(future):
    if not future.cancelled() and future.exception() is None:
        future.result()[0].close()


def download_asset(direct: str, api: str, digest: str, size: int, target: Path, progress=None, canceled=lambda: False) -> str:
    """Only the calling thread reports progress or writes the verified file."""
    if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError(translate_text("Checksum mismatch for {name}.").format(name=target.name))
    if canceled():
        raise InterruptedError
    urls = [direct, *(mirror + direct for mirror in MIRRORS)]
    errors = []

    def receive(connection, url):
        host = urlsplit(url).hostname
        response, first = connection
        with response:
            data = bytearray(first)
            limit = size or 64 * 1024 * 1024
            while len(data) <= limit:
                if canceled():
                    raise InterruptedError
                if progress:
                    progress(f"{target.name}  {host}  {len(data) / 1048576:.1f} MiB")
                chunk = response.read(min(256 * 1024, limit + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
        if (size and len(data) != size) or hashlib.sha256(data).hexdigest() != digest.lower():
            raise ValueError(translate_text("Checksum mismatch for {name}.").format(name=target.name))
        return data, host

    pool = ThreadPoolExecutor(max_workers=len(urls))
    pending = {pool.submit(_open_asset, url): url for url in urls}
    try:
        for future in as_completed(pending):
            url = pending.pop(future)
            try:
                data, host = receive(future.result(), url)
                break
            except InterruptedError:
                raise
            except _NETWORK_ERRORS as exc:
                errors.append(f"{urlsplit(url).hostname}: {exc}")
        else:
            # The release page fallback in Windows setup has no separate API URL.
            if canceled():
                raise InterruptedError
            if api == direct:
                raise OSError("\n".join(errors))
            try:
                data, host = receive(_open_asset(api, api=True), api)
            except InterruptedError:
                raise
            except _NETWORK_ERRORS as exc:
                raise OSError("\n".join([*errors, f"api.github.com: {exc}"])) from exc
    finally:
        for future in pending:
            future.add_done_callback(_close_unused)
        pool.shutdown(wait=False, cancel_futures=True)
    if canceled():
        raise InterruptedError
    with target.open("xb") as output:
        output.write(data)
    return host


if __name__ == "__main__":
    from src.core import settings

    _, settings.CURRENT_UI_LANGUAGE, direct, api, digest, size, destination = sys.argv
    target = Path(destination)
    try:
        selected = download_asset(direct, api, digest, int(size), target)
        print(target.name, selected)
    except _NETWORK_ERRORS as error:
        sys.exit(str(error))
