"""Read only the playlist metadata needed to merge subtitles beside an ISO."""

from pathlib import Path
import re
import threading

from src.core.i18n import translate_text
from src.core.udf import UdfImage
from src.runtime import TaskCancelled


def extract_iso_playlists(iso_path: str, destination: str, cancel_event: threading.Event) -> None:
    """Copy just the MPLS files to the caller's temporary disc root."""
    if cancel_event.is_set():
        raise TaskCancelled()
    folder = Path(destination) / "BDMV" / "PLAYLIST"
    folder.mkdir(parents=True)
    try:
        with UdfImage(Path(iso_path)) as image:
            for path, directory in image.entries(image.path / "BDMV" / "PLAYLIST"):
                if cancel_event.is_set():
                    raise TaskCancelled()
                if directory or not re.fullmatch(r"[0-9]{5}\.mpls", path.name, re.IGNORECASE):
                    continue
                with (folder / path.name.lower()).open("xb") as output:
                    output.write(image.read_bytes(path))
        if not any(folder.iterdir()):
            raise ValueError(translate_text("The ISO contains no BDMV playlists"))
    except (OSError, ValueError) as error:
        raise OSError(translate_text("Failed to read ISO playlists: {path}\n{error}").format(
            path=iso_path, error=error,
        )) from error
