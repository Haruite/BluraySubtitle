"""Read disc files using their original folder or image.iso/BDMV/... paths."""

from contextlib import contextmanager
import os
from pathlib import Path
import threading

from .udf import UdfImage


def is_image(path) -> bool:
    return bool(path) and os.fspath(path).lower().endswith(".iso") and os.path.isfile(path)


def image_path(path) -> Path | None:
    """Return the host file for a virtual member, keeping ordinary .iso directories usable."""
    if path and ".iso" in os.fspath(path).lower():
        member = Path(path)
        for parent in member.parents:
            if is_image(parent):
                if member.relative_to(parent).parts[0].upper() in ("BDMV", "CERTIFICATE"):
                    return parent
                break
    return None


def sources(folder, check_cancel=None, *, include_images=True):
    """Find each disc once, retaining the ISO filename as the disc root."""
    if not folder:
        return
    if is_image(folder):
        if include_images:
            yield os.fspath(folder)
        return
    folder = os.path.normpath(folder)
    if os.path.basename(folder).upper() == "BDMV" and os.path.isdir(os.path.join(folder, "PLAYLIST")):
        yield os.path.dirname(folder) or "."
        return

    def raise_error(error):
        raise error

    for base, dirs, files in os.walk(folder, onerror=raise_error):
        if check_cancel:
            check_cancel()
        dirs.sort()
        if "BDMV" in dirs and os.path.isdir(os.path.join(base, "BDMV", "PLAYLIST")):
            yield base
            dirs.remove("BDMV")
        if include_images:
            for name in sorted(files):
                if check_cancel:
                    check_cancel()
                if name.lower().endswith(".iso"):
                    yield os.path.join(base, name)


# Native UDF handles belong to one thread. Reuse the volume for a scan,
# then close it even when a reader is canceled. Individual probes work too.
_local = threading.local()


@contextmanager
def session(root):
    previous = getattr(_local, "image", None)
    if not is_image(root):
        yield None
        return
    root = Path(root).absolute()
    if previous and previous.path == root:
        yield previous
        return
    with UdfImage(root) as image:
        _local.image = image
        try:
            yield image
        finally:
            _local.image = previous


@contextmanager
def open_binary(path, *, buffering=-1):
    image = image_path(path)
    if image is None:
        with open(path, "rb", buffering=buffering) as stream:
            yield stream
    else:
        with session(image) as volume, volume.open(Path(path).absolute()) as stream:
            yield stream


def read_bytes(path) -> bytes:
    with open_binary(path) as stream:
        return stream.read()


def listdir(path) -> list[str]:
    image = image_path(path)
    if image is None:
        return os.listdir(path)
    with session(image) as volume:
        return [p.name for p, _ in volume.entries(Path(path).absolute())]


def isdir(path) -> bool:
    image = image_path(path)
    if image is None:
        return os.path.isdir(path)
    try:
        with session(image) as volume, volume.directory(Path(path).absolute()):
            return True
    except FileNotFoundError:
        return False


def isfile(path) -> bool:
    image = image_path(path)
    if image is None:
        return os.path.isfile(path)
    try:
        with session(image) as volume, volume.open(Path(path).absolute()):
            return True
    except FileNotFoundError:
        return False


def getsize(path) -> int:
    image = image_path(path)
    if image is None:
        return os.path.getsize(path)
    with session(image) as volume, volume.open(Path(path).absolute()) as stream:
        return stream.size


def signature(path) -> tuple[int, int]:
    """Invalidate cached parsers for all members when their container changes."""
    stat = os.stat(image_path(path) or path)
    return stat.st_size, stat.st_mtime_ns
