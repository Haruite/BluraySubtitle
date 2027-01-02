"""Optional, process-local BD-J session. Only byte messages cross the GUI boundary."""
from collections import deque
import ctypes as c
import ctypes.util
import os
from pathlib import Path
import shutil
import struct
import sys
import time

from src.core.bdj_paths import NO_JAVA, jar_environment, java_home

from .menu_overlay import ARGB_CALLBACK, HDMV_CALLBACK, MAX_FRAME, MenuCanvas


# Public libbluray 1.x ABI, bluray.h.
class _Title(c.Structure):
    _fields_ = [
        ("name", c.c_void_p), ("interactive", c.c_uint8), ("accessible", c.c_uint8),
        ("hidden", c.c_uint8), ("java", c.c_uint8), ("id", c.c_uint32),
    ]


_TitlePtr = c.POINTER(_Title)


class _Disc(c.Structure):
    _fields_ = [
        ("detected", c.c_uint8), ("name", c.c_void_p), ("udf", c.c_void_p), ("id", c.c_uint8 * 20),
        ("unsupported", c.c_uint8), ("first", c.c_uint8), ("top", c.c_uint8), ("count", c.c_uint32),
        ("titles", c.POINTER(_TitlePtr)), ("intro", _TitlePtr), ("menu", _TitlePtr), ("counts", c.c_uint32 * 3),
        ("java", c.c_uint8), ("legacy", c.c_uint8), ("jvm", c.c_uint8), ("handled", c.c_uint8),
    ]


MESSAGE = struct.Struct(">II")
STILL_TIME = 26  # BD_EVENT_STILL_TIME
END_STILL = 18  # Dialog command outside the supported BD_VK key range.
FRAME = 1000
STATUS = 1001
KEY = 1002
REJECTED = 1003
CONTROLS = 1004
WARNING = 1005
KEYS = (10, 11, 12, 13, 14, 15, 16, END_STILL)
AVAILABLE, WAITING, MASKED, NO_TOP, AT_TOP, NO_POPUP, NO_STILL, UNHANDLED, JAVA_UNHANDLED = range(9)
# BD_EVENT_UO_MASK_CHANGED uses libbluray's compressed BLURAY_UO_* flags.
MENU_CALL, STILL_OFF = 0x1, 0x100
MOVE_AND_ACTIVATE = (0x1000, 0x2000, 0x4000, 0x8000, 0x20000)
POPUP_ON, POPUP_OFF = 0x200000, 0x400000
# Each failed aligned read advances by 6144 bytes. Bound work on a sparse or
# damaged copy without treating one bad unit as the end of the session.
MAX_BAD_UNITS = (32 * 1024 * 1024) // 6144
MISSING = "Could not load libbluray with BD-J support. Check LIBBLURAY_PATH."
NO_JARS = "Java was found, but the matching libbluray BD-J and AWT JARs are missing. Check LIBBLURAY_CP."
NO_BDJ = "This disc has no BD-J titles."
NO_MENU = "The BD-J application did not start."


class _Navigation:
    """Track libbluray events, including restrictions that can change within a title."""

    def __init__(self, info):
        self.info = info
        self.title = self.playlist = self.item = None
        self.angle = 1
        self.java = self.menu = self.popup = False
        self.mask = 0
        self.still = None
        self.bad_units = 0
        self.warned = False

    def event(self, kind, value):
        if kind == 4:
            self.angle = value
        elif kind == 5:
            self.title = value
            if value == 65535:
                title = self.info.intro
            elif not value:
                title = self.info.menu
            elif value <= self.info.count and self.info.titles:
                title = self.info.titles[value]
            else:
                title = None
            java = bool(title and title.contents.java)
            if java != self.java:
                self.menu = self.popup = False
            self.java = java
            self.playlist = self.item = None
        elif kind == 6:
            self.playlist = value
            self.item = None
        elif kind == 7:
            self.item = value
        elif kind in (10, 22):  # END_OF_TITLE, PLAYLIST_STOP
            self.item = None
        elif kind == 29:
            self.popup = bool(value)
        elif kind == 30:
            self.menu = bool(value)
        elif kind == 33:
            self.mask = value
        if kind in (5, 6, 7):
            self.warned = False
            self.bad_units = 0

    def controls(self, drawn):
        # BD_EVENT_MENU describes an open graphics plane, not permission to
        # call the top menu. BD_EVENT_POPUP comes from the HDMV controller.
        visible = self.menu and drawn
        ready = AVAILABLE if visible or self.item is not None else WAITING
        if not self.info.top:
            top = NO_TOP
        elif self.title == 0:
            top = AT_TOP
        else:
            top = MASKED if self.mask & MENU_CALL else ready

        if self.java:
            # An open Java plane alone cannot tell us whether a pop-up is
            # already open. Keep a possible close action available.
            blocked = self.mask & POPUP_ON and (not visible or self.mask & POPUP_OFF)
            popup = MASKED if blocked else ready
        elif self.popup:
            popup = MASKED if self.mask & (POPUP_OFF if self.menu else POPUP_ON) else AVAILABLE
        else:
            popup = NO_POPUP if self.menu else WAITING

        # Java dispatches raw remote keys to the application. An MPEG
        # playlist can mask every HDMV button while a Java menu is live.
        if self.java and visible:
            buttons = [AVAILABLE] * 5
        else:
            action = AVAILABLE if visible or self.java and self.still == 0 else WAITING
            buttons = [MASKED if self.mask & bit else action for bit in MOVE_AND_ACTIVATE]
        end = MASKED if self.mask & STILL_OFF else AVAILABLE
        return bytes((top, popup, *buttons, end if self.still else NO_STILL))

    def press(self, api, bd, key):
        if key == 10:
            ok = api.bd_menu_call(bd, -1) > 0
        elif key == END_STILL:
            ok = api.bd_read_skip_still(bd) > 0
            if ok:
                self.still = None
        else:
            ok = api.bd_user_input(bd, -1, key) >= 0
            if not ok and self.java:
                return JAVA_UNHANDLED
        return AVAILABLE if ok else UNHANDLED

    def issue(self, channel, root, kind, value, size):
        if kind == 1:
            message = {1: "HDMV navigation failed.", 2: "BD-J navigation failed."}.get(value, "Disc navigation failed.")
        elif kind == 3:
            message = {3: "AACS-protected stream cannot be played.",
                       4: "BD+ protected stream cannot be played."}.get(value, "Encrypted stream cannot be played.")
        elif kind == 2 and size >= 0:
            self.bad_units += 1
            if self.bad_units <= MAX_BAD_UNITS:
                if not self.warned:
                    self.warned = True
                    source = self.source(root)[0]
                    _notice(channel, WARNING, "Skipping unreadable stream blocks.", source)
                return True
            message = "Too many consecutive unreadable stream blocks."
        else:
            message = "libbluray could not read the current stream."
        source, problem = self.source(root, check_open=size < 0 and kind not in (1, 3))
        _notice(channel, STATUS, problem or message, source)
        return False

    def source(self, root, check_open=False):
        if self.playlist is None:
            return root, ""
        # Resolve only the failing playlist. A failed open does not produce
        # PLAYITEM, so the last confirmed item may still be its predecessor.
        from src.core import disc_files
        from .mpls import MPLS

        bdmv = Path(root) / "BDMV"
        playlist = f"{self.playlist:05d}.mpls"
        try:
            items = MPLS(bdmv / "PLAYLIST" / playlist, strict=False).data["PlayList"]["PlayItems"]
        except (OSError, ValueError, TypeError, KeyError, IndexError, struct.error, AssertionError):
            return playlist, ""
        source = playlist
        first = self.item or 0
        count = 2 if check_open and self.item is not None else 1
        for number in range(first, min(first + count, len(items))):
            item = items[number]
            if 1 < self.angle <= len(item["Angles"]) + 1:
                item = item["Angles"][self.angle - 2]
            name = item["ClipInformationFileName"]
            if len(name) != 5 or not name.isascii() or not name.isalnum():
                continue
            path = bdmv / "STREAM" / (name + ".m2ts")
            location = f"{playlist} · PlayItem {number + 1} · {path.name}"
            if number == first:
                source = location
            if check_open:
                try:
                    if not disc_files.getsize(path):
                        return location, "The stream file is empty."
                except FileNotFoundError:
                    return location, "The stream file is missing."
                except OSError:
                    return location, "The stream file is inaccessible."
                except ValueError:
                    break
        return source, ""


def _notice(channel, kind, message, source):
    channel.send_bytes(MESSAGE.pack(kind, 0) + message.encode() + b"\0" + source.encode())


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
    # An explicit LIBBLURAY_PATH can select a different version from the player's.
    version = [c.c_int() for _ in range(3)]
    api.bd_get_version(*(c.byref(part) for part in version))
    os.environ.update(jar_environment(".".join(str(part.value) for part in version), root))

    def bind(name, result, *args):
        fn = getattr(api, "bd_" + name)
        fn.argtypes, fn.restype = list(args), result

    bind("init", ptr)
    bind("open_disc", c.c_int, ptr, string, string)
    bind("get_disc_info", c.POINTER(_Disc), ptr)
    bind("set_player_setting", c.c_int, ptr, uint, uint)
    bind("set_player_setting_str", c.c_int, ptr, uint, string)
    bind("set_debug_handler", None, ptr)
    bind("register_overlay_proc", None, ptr, ptr, HDMV_CALLBACK)
    bind("register_argb_overlay_proc", None, ptr, ptr, ARGB_CALLBACK, ptr)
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
    canvas = MenuCanvas()
    argb = ARGB_CALLBACK(canvas.update)
    hdmv = HDMV_CALLBACK(canvas.update)
    # A failed Xlet can leave the title running with no BD_EVENT_ERROR.
    # Keep one diagnostic from the application manager, never use log text
    # to drive playback or write to the GUI pipe from a Java thread.
    diagnostics = deque(maxlen=1)
    stderr = sys.stderr if not os.environ.get("BD_DEBUG_FILE") else None

    @c.CFUNCTYPE(None, c.c_char_p)
    def log(line):
        if line.startswith(b"org.videolan.BDJAppProxy:"):
            detail = line.partition(b": ERROR: ")[2].partition(b"\n")[0]
            if detail:
                diagnostics.append(detail[:512].decode("utf-8", "replace"))
        if stderr:
            try:
                stderr.write(line.decode("utf-8", "replace"))
            except (OSError, ValueError):
                pass  # The launching terminal may have been closed.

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
            _notice(channel, STATUS, "libbluray could not open the disc.", root)
            return
        info = api.bd_get_disc_info(bd).contents
        if not info.java:
            raise RuntimeError(NO_BDJ)
        if not info.handled:
            raise RuntimeError(NO_JARS if info.jvm else NO_JAVA)
        api.bd_set_debug_handler(log)
        api.bd_register_overlay_proc(bd, None, hdmv)
        api.bd_register_argb_overlay_proc(bd, None, argb, None)
        api.bd_get_event(bd, None)
        if not api.bd_play(bd):
            raise RuntimeError(NO_MENU)
        channel.send_bytes(MESSAGE.pack(STATUS, 1))
        event = (c.c_uint32 * 2)()
        buf = c.create_string_buffer(192 * 512)
        now = time.monotonic()
        next_frame = resume = now
        origin = None
        state = _Navigation(info)
        controls = last_diagnostic = None
        still_deadline = 0.0
        while True:
            now = time.monotonic()
            if diagnostics:
                detail = diagnostics.popleft()
                if detail != last_diagnostic:
                    _notice(channel, WARNING, "BD-J application error.", detail)
                    last_diagnostic = detail
            if api.bd_get_event(bd, event):
                size = 0
            else:
                # Drain title / mask changes before both advertising and
                # dispatching keys. A click may be queued across a transition.
                current = state.controls(canvas.visible)
                if controls != current:
                    channel.send_bytes(MESSAGE.pack(CONTROLS, 0) + current)
                    controls = current
                if channel.poll():
                    key = int.from_bytes(channel.recv_bytes(4), "big")
                    if key == 0:
                        return
                    if key not in KEYS:
                        continue
                    reason = controls[KEYS.index(key)] or state.press(api, bd, key)
                    if reason:
                        channel.send_bytes(MESSAGE.pack(REJECTED, key) + bytes((reason,)))
                    else:
                        channel.send_bytes(MESSAGE.pack(KEY, key))
                        if key == END_STILL:
                            origin = None
                        resume = now
                    continue
                if now >= next_frame and (frame := canvas.frame()) is not None:
                    width, data = frame
                    channel.send_bytes(MESSAGE.pack(FRAME, width) + data)
                    next_frame = now + .2
                if now < resume:
                    time.sleep(.01)
                    continue
                size = api.bd_read_ext(bd, buf, len(buf), event)
            kind, value = event
            if size > 0:
                state.bad_units = 0
            state.event(kind, value)
            # libbluray may queue the fatal event behind a position change.
            while size < 0 and kind not in (1, 3) and api.bd_get_event(bd, event):
                kind, value = event
                state.event(kind, value)
            if size < 0 or kind in (1, 2, 3):
                if not state.issue(channel, root, kind, value, size):
                    return
            if kind == STILL_TIME:
                # libbluray repeats this event on every read of the same still.
                # Zero is an indefinite wait that only disc navigation can end.
                if value != state.still:
                    state.still = value
                    still_deadline = now + value
                    channel.send_bytes(MESSAGE.pack(STILL_TIME, value))
                if value and now >= still_deadline and api.bd_read_skip_still(bd) > 0:
                    state.still = None
                origin = None
                resume = now + .04
                continue
            if kind in (5, 6, 7, 10, 22, 23, 24) or (kind == 25 and not value) or (size > 0 and state.still is not None):
                state.still = None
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
        api.bd_set_debug_handler(None)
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
