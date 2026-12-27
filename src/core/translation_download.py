"""Resumable downloads shared by LibreTranslate engine and model installation."""

from http.client import HTTPException
from urllib.request import Request, urlopen

from .i18n import translate_text


class TranslationCancelled(Exception):
    """Cancelled by the editor before any language file was published."""


def check_cancel(cancelled):
    if cancelled():
        raise TranslationCancelled()


def download(url, destination, progress, cancelled):
    # Keep a partial response only within this job. Never treat an interrupted archive as an installed component.
    received = 0
    for attempt in range(3):
        check_cancel(cancelled)
        # The public model host rejects urllib's default user agent.
        headers = {"User-Agent": "BluraySubtitle/1.0"}
        if received:
            headers["Range"] = f"bytes={received}-"
        try:
            with urlopen(Request(url, headers=headers), timeout=15) as stream:
                if stream.status == 200:
                    received = 0
                elif stream.status != 206 or not stream.headers.get("Content-Range", "").startswith(f"bytes {received}-"):
                    raise OSError(translate_text("Unexpected download response from {url}.").format(url=url))
                length = stream.headers.get("Content-Length")
                total = received + int(length) if length else 0
                with destination.open("ab" if received else "wb") as output:
                    while chunk := stream.read(128 * 1024):
                        check_cancel(cancelled)
                        output.write(chunk)
                        received += len(chunk)
                        progress(received, total)
                if total and received != total:
                    raise OSError(translate_text("Incomplete download."))
                return
        except (OSError, HTTPException):
            if attempt == 2:
                raise
