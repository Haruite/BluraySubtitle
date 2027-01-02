"""libbluray interactive graphics. Only copied pixels may outlive an overlay callback."""
import ctypes as c
from functools import lru_cache
import struct
import threading


# Public libbluray overlay.h layouts. The two DRAW commands have different payloads.
class _ARGB(c.Structure):
    _fields_ = [
        ("pts", c.c_int64), ("plane", c.c_uint8), ("cmd", c.c_uint8),
        ("x", c.c_uint16), ("y", c.c_uint16), ("w", c.c_uint16), ("h", c.c_uint16),
        ("stride", c.c_uint16), ("pixels", c.c_void_p),
    ]


class _HDMV(c.Structure):
    _fields_ = [
        ("pts", c.c_int64), ("plane", c.c_uint8), ("cmd", c.c_uint8), ("palette_update", c.c_uint8),
        ("x", c.c_uint16), ("y", c.c_uint16), ("w", c.c_uint16), ("h", c.c_uint16),
        ("palette", c.c_void_p), ("runs", c.POINTER(c.c_uint16 * 2)),
    ]


ARGB_CALLBACK = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(_ARGB))
HDMV_CALLBACK = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(_HDMV))
MAX_FRAME = 3840 * 2160 * 4


@lru_cache(maxsize=8)
def _palette(entries, sd):
    # Limited-range Y, Cr, Cb, transparency -> straight, native-endian QImage ARGB32.
    kr, kb = (.299, .114) if sd else (.2126, .0722)
    kg = 1 - kr - kb
    colors = []
    for y, cr, cb, alpha in struct.iter_unpack("4B", entries):
        y = (y - 16) * 255 / 219
        red = (cr - 128) * (1 - kr) * 255 / 112
        blue = (cb - 128) * (1 - kb) * 255 / 112
        rgb = (y + red, y - (kr * red + kb * blue) / kg, y + blue)
        r, g, b = (max(0, min(255, round(v))) for v in rgb)
        colors.append(struct.pack("=I", alpha << 24 | r << 16 | g << 8 | b))
    colors[255] = bytes(4)
    return colors


def _bitmap(event, sd):
    if not event.palette or not event.runs:
        return
    palette = _palette(c.string_at(event.palette, 256 * 4), sd)
    # libbluray validates the total pixel count. Runs may cross rows and a
    # zero-length element marks a line end. No array length accompanies img.
    remaining = event.w * event.h
    data = bytearray()
    for i in range(remaining + event.h):
        count, index = event.runs[i]
        if count > remaining or index > 255:
            return
        data.extend(palette[index] * count)
        remaining -= count
        if not remaining:
            return data


class MenuCanvas:
    def __init__(self):
        # The Java graphics thread can update its plane during a navigation read.
        self.lock = threading.Lock()
        self.width = self.height = 0
        self.data = bytearray()
        self.java = None
        self.visible = self.changed = False

    def frame(self):
        with self.lock:
            if self.changed:
                self.changed = False
                return (self.width, bytes(self.data)) if self.visible else (0, b"")

    def update(self, _, address):
        if not address or address.contents.plane != 1:  # IG only. Ignore subtitle graphics.
            return
        event = address.contents
        java = isinstance(event, _ARGB)
        w, h = event.w, event.h
        with self.lock:
            if event.cmd == 0:  # INIT
                self.java = java
                self.width = w if 0 < w <= 3840 and 0 < h <= 2160 else 0
                self.height = h if self.width else 0
                self.data = bytearray(self.width * self.height * 4)
                self.visible = False
                self.changed = True
            elif java != self.java:
                return  # A late CLOSE from the previous title must not hide the new menu.
            elif event.cmd in (1, 5):  # CLOSE, HIDE
                if event.cmd == 1:
                    self.java = None
                    self.data.clear()
                self.visible = False
                self.changed = True
            elif event.cmd == 2:  # CLEAR
                self.data[:] = bytes(len(self.data))
            elif event.cmd in (3, 4):  # DRAW, WIPE
                if not w or not h or event.x + w > self.width or event.y + h > self.height:
                    return
                if java:
                    if not event.pixels or not w <= event.stride <= 3840:
                        return
                elif event.cmd == 3:
                    pixels = _bitmap(event, self.height <= 576)
                    if not pixels:
                        return
                for row in range(h):
                    start = ((event.y + row) * self.width + event.x) * 4
                    if java:
                        line = c.string_at(event.pixels + row * event.stride * 4, w * 4)
                    elif event.cmd == 4:
                        line = bytes(w * 4)
                    else:
                        line = pixels[row * w * 4:(row + 1) * w * 4]
                    self.data[start:start + w * 4] = line
            elif event.cmd == 6:  # FLUSH
                self.visible = bool(self.width)
                self.changed = True
