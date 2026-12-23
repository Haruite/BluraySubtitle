"""Optional, process-local BD-J session. Only byte messages cross the GUI boundary."""
import ctypes as c
import ctypes.util
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import time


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
FRAME = 1000
STATUS = 1001
KEY = 1002
REJECTED = 1003
MAX_FRAME = 3840 * 2160 * 4
MISSING = "Install a BD-J enabled libbluray and its matching Java archives."
NO_JAVA = "Set JAVA_HOME to a Java 17 or 21 installation with desktop support."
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


def _java_home():
    homes = []
    if home := os.environ.get("JAVA_HOME"):
        homes.append(Path(home))
    if java := shutil.which("java"):
        homes.append(Path(java).resolve().parent.parent)
    if sys.platform == "win32":
        programs = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        for folder in ("Eclipse Adoptium", "Java", "Microsoft"):
            homes.extend(sorted((programs / folder).glob("*"), reverse=True))
    elif sys.platform == "darwin":
        homes.extend(Path("/Library/Java/JavaVirtualMachines").glob("*/Contents/Home"))
        for root in ("/opt/homebrew", "/usr/local"):
            homes.append(Path(root) / "opt/openjdk@17/libexec/openjdk.jdk/Contents/Home")
    else:
        homes.extend(sorted(Path("/usr/lib/jvm").glob("java-*-openjdk*")))
        homes.extend(Path("/usr/local").glob("openjdk*"))
    for home in homes:
        try:
            release = (home / "release").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if re.search(r'(?m)^JAVA_VERSION="(?:17|21)(?:\.|")', release):
            return home.resolve()
    raise RuntimeError(NO_JAVA)


def _runtime():
    home = _java_home()
    os.environ["JAVA_HOME"] = str(home)
    library = os.environ.get("LIBBLURAY_PATH")
    if library and not Path(library).is_absolute():
        raise RuntimeError(MISSING)
    if not library and sys.platform == "win32":
        library = next((str(Path(path).resolve()) for name in ("libbluray.dll", "libbluray-3.dll", "libbluray-2.dll")
                        if (path := shutil.which(name))), None)
    if not library:
        library = c.util.find_library("bluray")
    if not library:
        raise RuntimeError(MISSING)
    ptr, uint, string = c.c_void_p, c.c_uint32, c.c_char_p
    if sys.platform == "win32" and os.path.isabs(library):
        os.add_dll_directory(str(Path(library).parent))
    api = c.CDLL(library)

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


def _session(channel, root, preferences, scratch):
    api = _runtime()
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
        if not info.java or not info.handled:
            raise RuntimeError(MISSING if info.jvm or not info.java else NO_JAVA)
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
        while True:
            now = time.monotonic()
            if channel.poll():
                key = int.from_bytes(channel.recv_bytes(4), "big")
                if key == 0:
                    return
                if key == 10:
                    ok = api.bd_menu_call(bd, -1) > 0
                elif key == 18:
                    ok = api.bd_read_skip_still(bd) > 0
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
            if kind in (5, 6, 7, 22, 23, 24):
                origin = None
            # Some BD-J transitions emit END_OF_TITLE repeatedly until the next locator opens.
            if kind in (4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 26, 29, 30):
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


def analyze(channel, root, preferences, scratch):
    """Spawn target. Never import Java or the native navigation library in the GUI."""
    try:
        os.chdir(scratch)
        for key in ("CLASSPATH", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"):
            os.environ.pop(key, None)
        _session(channel, root, preferences, scratch)
    except (BrokenPipeError, EOFError):
        pass
    except (OSError, AttributeError, RuntimeError, ValueError) as error:
        message = str(error) if isinstance(error, RuntimeError) else MISSING
        channel.send_bytes(MESSAGE.pack(STATUS, 0) + message.encode())
    finally:
        channel.close()
