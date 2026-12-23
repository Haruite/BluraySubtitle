"""Optional, process-local BD-J session. Only byte messages cross the GUI boundary."""
import ctypes as c
import ctypes.util
import os
from pathlib import Path
import shutil
import struct
import sys
import time

from src.core.bdj_paths import NO_JAVA, jar_directory, java_home


# Public libbluray 1.x ABI, bluray.h and decoders/overlay.h.
class _Disc(c.Structure):
    _fields_ = [
        ("detected", c.c_uint8), ("name", c.c_void_p), ("udf", c.c_void_p), ("id", c.c_uint8 * 20),
        ("unsupported", c.c_uint8), ("first", c.c_uint8), ("top", c.c_uint8), ("count", c.c_uint32),
        ("titles", c.c_void_p), ("intro", c.c_void_p), ("menu", c.c_void_p), ("counts", c.c_uint32 * 3),
        ("java", c.c_uint8), ("legacy", c.c_uint8), ("jvm", c.c_uint8), ("handled", c.c_uint8),
    ]


class _Overlay(c.Structure):
    _fields_ = [
        ("pts", c.c_int64), ("plane", c.c_uint8), ("cmd", c.c_uint8),
        ("x", c.c_uint16), ("y", c.c_uint16), ("w", c.c_uint16), ("h", c.c_uint16),
        ("stride", c.c_uint16), ("pixels", c.c_void_p),
    ]


_CALLBACK = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(_Overlay))
MESSAGE = struct.Struct(">II")
STILL_TIME = 26  # BD_EVENT_STILL_TIME
END_STILL = 18  # Dialog command outside the supported BD_VK key range.
FRAME = 1000
STATUS = 1001
KEY = 1002
REJECTED = 1003
STILL_ENDED = 1004
MAX_FRAME = 3840 * 2160 * 4
MISSING = "Could not load libbluray with BD-J support. Check LIBBLURAY_PATH."
NO_JARS = "Java was found, but the matching libbluray BD-J and AWT JARs are missing. Check LIBBLURAY_CP."
NO_BDJ = "This disc has no BD-J titles."
NO_MENU = "The BD-J application did not start."
READ_ERROR = "The disc could not be read during menu analysis."


class _Canvas:
    """Copy dirty rectangles during the callback. The VM owns the original buffer."""
    def __init__(self):
        self.width = self.height = 0
        self.data = bytearray()
        self.changed = False

    def update(self, _, address):
        if not address:
            return
        event = address.contents
        w, h = event.w, event.h
        if event.cmd in (0, 1):
            self.width = w if event.cmd == 0 and w <= 3840 and h <= 2160 else 0
            self.height = h if self.width else 0
            self.data = bytearray(self.width * self.height * 4)
            self.changed = True
        elif event.cmd == 3 and event.pixels and event.x + w <= self.width and event.y + h <= self.height:
            if w > event.stride or event.stride > 3840:
                return
            for row in range(h):
                start = ((event.y + row) * self.width + event.x) * 4
                self.data[start:start + w * 4] = c.string_at(event.pixels + row * event.stride * 4, w * 4)
        elif event.cmd == 6:
            self.changed = True


def _runtime(player_dir=None):
    from src.core.tool_paths import bundle_directory, mpv_runtime_directory, tool_path

    home = java_home()
    os.environ["JAVA_HOME"] = str(home)
    library = os.environ.get("LIBBLURAY_PATH")
    if library and not Path(library).is_absolute():
        raise RuntimeError(MISSING)
    root = player_dir or bundle_directory()
    if not library and sys.platform == "win32":
        names = ("libbluray-4.dll", "libbluray.dll", "libbluray-3.dll", "libbluray-2.dll")
        root = root or mpv_runtime_directory(tool_path("MPV_PATH"))
        if root:
            library = next((str(root / name) for name in names if (root / name).is_file()), None)
        if not library:
            library = next((str(Path(path).resolve()) for name in names if (path := shutil.which(name))), None)
    elif not library and root:
        if sys.platform == "darwin":
            patterns = ("lib/libbluray*.dylib",)
        elif sys.platform.startswith("freebsd"):
            patterns = ("lib/libbluray.so.*",)
        else:
            patterns = ("linux/lib/libbluray.so.*", "libbluray.so.*")
        library = next((str(path) for pattern in patterns for path in root.glob(pattern) if path.is_file()), None)
    if not library:
        library = c.util.find_library("bluray")
    if not library:
        raise RuntimeError(MISSING)
    ptr, uint, string = c.c_void_p, c.c_uint32, c.c_char_p
    if sys.platform == "win32" and os.path.isabs(library):
        os.add_dll_directory(str(Path(library).parent))
    api = c.CDLL(library)
    if not os.environ.get("LIBBLURAY_CP"):
        version = [c.c_int() for _ in range(3)]
        api.bd_get_version(*(c.byref(part) for part in version))
        directory = jar_directory(".".join(str(part.value) for part in version), root)
        if directory:
            os.environ["LIBBLURAY_CP"] = str(directory) + os.sep

    def bind(name, result, *args):
        fn = getattr(api, "bd_" + name)
        fn.argtypes, fn.restype = list(args), result

    bind("init", ptr)
    bind("open_disc", c.c_int, ptr, string, string)
    bind("get_disc_info", c.POINTER(_Disc), ptr)
    bind("set_player_setting", c.c_int, ptr, uint, uint)
    bind("set_player_setting_str", c.c_int, ptr, uint, string)
    bind("register_argb_overlay_proc", None, ptr, ptr, _CALLBACK, ptr)
    bind("get_event", c.c_int, ptr, ptr)
    bind("play", c.c_int, ptr)
    bind("read_ext", c.c_int, ptr, ptr, c.c_int, ptr)
    bind("menu_call", c.c_int, ptr, c.c_int64)
    bind("user_input", c.c_int, ptr, c.c_int64, uint)
    bind("read_skip_still", c.c_int, ptr)
    bind("tell_time", c.c_uint64, ptr)
    bind("close", None, ptr)
    return api


def _session(channel, root, preferences, scratch, player_dir):
    api = _runtime(player_dir)
    canvas = _Canvas()
    callback = _CALLBACK(canvas.update)
    bd = api.bd_init()
    if not bd:
        raise RuntimeError(MISSING)
    try:
        for key, field in enumerate(("audio", "subtitle", "menu", "country"), 16):
            if value := preferences.get(field):
                api.bd_set_player_setting_str(bd, key, value.encode("ascii"))
        if region := preferences.get("region"):
            api.bd_set_player_setting(bd, 20, {"A": 1, "B": 2, "C": 4}[region])
        api.bd_set_player_setting(bd, 0x101, 0)
        for key, name in ((0x200, "storage"), (0x201, "cache")):
            api.bd_set_player_setting_str(bd, key, str(Path(scratch) / name).encode())
        if not api.bd_open_disc(bd, root.encode(), None):
            raise RuntimeError(READ_ERROR)
        info = api.bd_get_disc_info(bd).contents
        if not info.java:
            raise RuntimeError(NO_BDJ)
        if not info.handled:
            raise RuntimeError(NO_JARS if info.jvm else NO_JAVA)
        api.bd_register_argb_overlay_proc(bd, None, callback, None)
        api.bd_get_event(bd, None)
        if not api.bd_play(bd):
            raise RuntimeError(NO_MENU)
        channel.send_bytes(MESSAGE.pack(STATUS, 1))
        event = (c.c_uint32 * 2)()
        buf = c.create_string_buffer(192 * 512)
        now = time.monotonic()
        next_frame = resume = now
        origin = None
        still_seconds = None
        still_deadline = 0.0
        while True:
            now = time.monotonic()
            if channel.poll():
                key = int.from_bytes(channel.recv_bytes(4), "big")
                if key == 0:
                    return
                if key == 10:
                    ok = api.bd_menu_call(bd, -1) > 0
                elif key == END_STILL:
                    ok = bool(still_seconds) and api.bd_read_skip_still(bd) > 0
                    if ok:
                        still_seconds = None
                        origin = None
                else:
                    ok = api.bd_user_input(bd, -1, key) >= 0
                channel.send_bytes(MESSAGE.pack(KEY if ok else REJECTED, key))
                resume = now
            if canvas.changed and now >= next_frame:
                canvas.changed = False
                channel.send_bytes(MESSAGE.pack(FRAME, canvas.width) + canvas.data)
                next_frame = now + .2
            if api.bd_get_event(bd, event):
                size = 0
            elif now < resume:
                time.sleep(.01)
                continue
            else:
                size = api.bd_read_ext(bd, buf, len(buf), event)
            kind, value = event
            if size < 0 or kind in (1, 2, 3):
                raise RuntimeError(READ_ERROR)
            if kind == STILL_TIME:
                # libbluray repeats this event on every read of the same still.
                # Zero is an indefinite wait that only disc navigation can end.
                if value != still_seconds:
                    still_seconds = value
                    still_deadline = now + value
                    channel.send_bytes(MESSAGE.pack(STILL_TIME, value))
                if value and now >= still_deadline:
                    api.bd_read_skip_still(bd)
                    channel.send_bytes(MESSAGE.pack(STILL_ENDED, 0))
                    still_seconds = None
                origin = None
                resume = now + .04
                continue
            if kind in (5, 6, 7, 10, 22, 23, 24) or (kind == 25 and not value) or (size > 0 and still_seconds is not None):
                if still_seconds:
                    channel.send_bytes(MESSAGE.pack(STILL_ENDED, 0))
                still_seconds = None
                origin = None
            # Some BD-J transitions emit END_OF_TITLE repeatedly until the next locator opens.
            if kind in (4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 29, 30):
                channel.send_bytes(MESSAGE.pack(kind, value))
            # Drive presentation time without decoding video or racing through a feature.
            if size > 0:
                pts = api.bd_tell_time(bd) / 90000
                if origin is None:
                    origin = now - pts
                resume = max(now + .002, min(now + .25, origin + pts))
            elif kind in (0, 10, 28):
                resume = now + .04
    finally:
        api.bd_close(bd)


def analyze(channel, root, preferences, scratch, player_dir=None):
    """Spawn target. Never import Java or the native navigation library in the GUI."""
    try:
        os.chdir(scratch)
        for key in ("CLASSPATH", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"):
            os.environ.pop(key, None)
        _session(channel, root, preferences, scratch, player_dir)
    except (BrokenPipeError, EOFError):
        pass
    except (OSError, AttributeError, RuntimeError, ValueError) as error:
        message = str(error) if isinstance(error, RuntimeError) else MISSING
        channel.send_bytes(MESSAGE.pack(STATUS, 0) + message.encode())
    finally:
        channel.close()
