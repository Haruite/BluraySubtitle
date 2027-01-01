"""Read disc files using their original folder or image.iso/BDMV/... paths."""

from contextlib import contextmanager
import os
from pathlib import Path
import struct
import threading

from .i18n import translate_text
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


def sources(folder, check_cancel=None, *, include_images=True, allow_playlists=False):
    """Find each disc once, retaining the ISO filename as the disc root."""
    if not folder:
        return
    if is_image(folder):
        if include_images:
            yield os.fspath(folder)
        return
    folder = os.path.normpath(folder)
    if allow_playlists and os.path.basename(folder).upper() == 'PLAYLIST' and os.path.isdir(folder):
        parent = Path(folder).parent
        if parent.name.upper() == 'BACKUP' and parent.parent.name.upper() == 'BDMV':
            parent = parent.parent
        yield str(parent.parent) if parent.name.upper() == 'BDMV' else folder
        return

    def has_playlists(path):
        return os.path.isdir(os.path.join(path, "PLAYLIST")) or os.path.isdir(os.path.join(path, "BACKUP", "PLAYLIST"))

    if os.path.basename(folder).upper() == "BDMV" and has_playlists(folder):
        yield os.path.dirname(folder) or "."
        return

    def raise_error(error):
        raise error

    for base, dirs, files in os.walk(folder, onerror=raise_error):
        if check_cancel:
            check_cancel()
        dirs.sort()
        if "BDMV" in dirs and has_playlists(os.path.join(base, "BDMV")):
            yield base
            dirs.remove("BDMV")
        elif allow_playlists and "PLAYLIST" in dirs and os.path.basename(base).upper() != 'BACKUP':
            yield os.path.join(base, "PLAYLIST")
            dirs.remove("PLAYLIST")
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


def structure_entries(bdmv: Path, image: UdfImage | None, check_cancel):
    """Walk the authored tree, including empty directories and optional certificates."""
    def visit(folder):
        check_cancel()
        if image:
            children = image.entries(folder)
        else:
            children = ((path, path.is_dir()) for path in folder.iterdir())
        for path, directory in children:
            check_cancel()
            if not image and (path.is_symlink() or not (directory or path.is_file())):
                raise ValueError(translate_text("Unsupported disc entry: {path}").format(path=path))
            yield path, directory
            if directory:
                yield from visit(path)

    for folder in (bdmv, bdmv.parent / "CERTIFICATE"):
        if not image and folder.is_symlink():
            raise ValueError(translate_text("Unsupported disc entry: {path}").format(path=folder))
        if isdir(folder):
            yield folder, True
            yield from visit(folder)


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


def backup_path(path):
    """Only authored controls and menu assets have a mirror, never media or user files."""
    path = Path(path)
    folder = path.parent
    if (path.suffix.lower() == '.png' and folder.parent.name.upper() == 'JAR'
            and folder.parent.parent.name.upper() == 'BDMV'):
        return folder.parent.parent / 'BACKUP' / 'JAR' / folder.name / path.name
    if path.name.lower() not in ('index.bdmv', 'movieobject.bdmv', 'sound.bdmv') and path.suffix.lower() not in (
            '.mpls', '.clpi', '.bdjo'):
        return None
    if folder.name.upper() in ('PLAYLIST', 'CLIPINF', 'BDJO', 'AUXDATA'):
        base = folder.parent
    else:
        base = folder
    if base.name.upper() == 'BDMV':
        return base / 'BACKUP' / path.relative_to(base)
    return None


def navigation_path(path):
    """Prefer the exact spelling and accept only an unambiguous case variant."""
    if isfile(path):
        return path
    try:
        matches = [n for n in listdir(path.parent) if n.casefold() == path.name.casefold()
                   and isfile(path.parent / n)]
    except OSError:
        return None
    return path.parent / matches[0] if len(matches) == 1 else None


def read_control(path, parse):
    """Keep the logical disc path for associations, returning the actual source for extraction."""
    path = Path(path)
    errors = (OSError, ValueError, TypeError, KeyError, IndexError, struct.error, AssertionError)
    try:
        return parse(read_bytes(path)), path
    except errors as primary:
        backup = backup_path(path)
        if backup is not None and path.name.lower() in ("index.bdmv", "movieobject.bdmv"):
            backup = navigation_path(backup)
        if backup is None or not isfile(backup):
            raise
        try:
            return parse(read_bytes(backup)), backup
        except errors as error:
            raise primary from error


def control_exists(path):
    return isfile(path) or bool((backup := backup_path(path)) and isfile(backup))


def playlist_names(folder):
    folder = Path(folder)
    names = set()
    for location in (folder, folder.parent / 'BACKUP' / 'PLAYLIST'):
        if isdir(location):
            names.update(name for name in listdir(location) if name.lower().endswith('.mpls'))
    return sorted(names)


def signature(path) -> tuple[int, int]:
    """Invalidate cached parsers for all members when their container changes."""
    stat = os.stat(image_path(path) or path)
    return stat.st_size, stat.st_mtime_ns
