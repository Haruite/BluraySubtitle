"""Read a UDF image without mounting it or extracting transport streams."""

from contextlib import contextmanager
import ctypes as c
from functools import lru_cache
import os
from pathlib import Path

from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path


class _Entry(c.Structure):
    _fields_ = [("kind", c.c_uint), ("name", c.c_char_p)]


@lru_cache(maxsize=4)
def load_udfread(path: str):
    # Only the immutable ABI is shared. Each reader owns its volume and file handles.
    lib = c.CDLL(path)
    handle = c.c_void_p
    for name, result, args in (
        ("init", handle, ()),
        ("open", c.c_int, (handle, c.c_char_p)),
        ("close", None, (handle,)),
        ("opendir", handle, (handle, c.c_char_p)),
        ("readdir", c.POINTER(_Entry), (handle, c.POINTER(_Entry))),
        ("closedir", None, (handle,)),
        ("file_open", handle, (handle, c.c_char_p)),
        ("file_size", c.c_int64, (handle,)),
        ("file_read", c.c_ssize_t, (handle, handle, c.c_size_t)),
        ("file_seek", c.c_int64, (handle, c.c_int64, c.c_int)),
        ("file_tell", c.c_int64, (handle,)),
        ("file_close", None, (handle,)),
    ):
        fn = getattr(lib, "udfread_" + name)
        fn.restype = result
        fn.argtypes = args
    return lib


class _File:
    def __init__(self, lib, handle, path):
        self.lib = lib
        self.handle = handle
        self.path = path
        self.size = lib.udfread_file_size(handle)
        if self.size < 0:
            raise OSError(str(path))

    def seekable(self):
        return True

    def tell(self):
        position = self.lib.udfread_file_tell(self.handle)
        if position < 0:
            raise OSError(str(self.path))
        return position

    def seek(self, offset, whence=os.SEEK_SET):
        position = self.lib.udfread_file_seek(self.handle, offset, whence)
        if position < 0:
            raise OSError(str(self.path))
        return position

    def read(self, size=-1):
        remaining = self.size - self.tell()
        count = remaining if size < 0 else min(remaining, size)
        if count <= 0:
            return b""
        data = c.create_string_buffer(count)
        if self.lib.udfread_file_read(self.handle, data, count) != count:
            raise OSError(translate_text("Incomplete ISO read for {path}").format(path=self.path))
        return data.raw


class UdfImage:
    """Virtual paths use the same image.iso/BDMV/... syntax as tsMuxeR."""

    def __init__(self, path: Path):
        self.path = path
        library = require_tool_path("LIBUDFREAD_PATH")
        try:
            self.lib = load_udfread(library)
        except (AttributeError, OSError) as exc:
            raise OSError(translate_text("Cannot load libudfread from {path}. {error}").format(
                path=library, error=exc)) from exc

    def __enter__(self):
        self.volume = self.lib.udfread_init()
        if not self.volume or self.lib.udfread_open(self.volume, os.fsencode(self.path)) != 0:
            if self.volume:
                self.lib.udfread_close(self.volume)
            raise OSError(translate_text("Cannot open UDF image {path}").format(path=self.path))
        return self

    def __exit__(self, *_):
        self.lib.udfread_close(self.volume)

    def _name(self, path):
        name = path.relative_to(self.path).as_posix()
        return b"/" if name == "." else name.encode("utf-8", "surrogatepass")

    @contextmanager
    def directory(self, folder):
        directory = self.lib.udfread_opendir(self.volume, self._name(folder))
        if not directory:
            raise FileNotFoundError(str(folder))
        try:
            yield directory
        finally:
            self.lib.udfread_closedir(directory)

    def entries(self, folder):
        entries = []
        with self.directory(folder) as directory:
            entry = _Entry()
            while self.lib.udfread_readdir(directory, c.byref(entry)):
                name = entry.name.decode("utf-8", "surrogatepass")
                if name in (".", ".."):
                    continue
                # UDF names can contain separators. Never interpret them as host paths.
                if not name or "/" in name or "\\" in name or Path(name).drive:
                    raise ValueError(translate_text("Invalid ISO directory entry in {path}").format(path=folder))
                entries.append((folder / name, entry.kind == 1))
        return entries

    @contextmanager
    def open(self, path):
        handle = self.lib.udfread_file_open(self.volume, self._name(path))
        if not handle:
            raise FileNotFoundError(str(path))
        try:
            yield _File(self.lib, handle, path)
        finally:
            self.lib.udfread_file_close(handle)

    def walk(self, root, check_cancel):
        pending = [root]
        while pending:
            folder = pending.pop()
            check_cancel()
            for path, is_directory in self.entries(folder):
                check_cancel()
                if is_directory:
                    pending.append(path)
                else:
                    with self.open(path) as stream:
                        size = stream.size
                    yield path, size
