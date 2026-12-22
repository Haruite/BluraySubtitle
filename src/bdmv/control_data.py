"""Read-only Blu-ray control data. BD-J applications are never loaded or executed."""
from dataclasses import dataclass
import struct


class Reader:
    def __init__(self, data, offset=0):
        self.data = data
        self.pos = offset

    def take(self, size):
        end = self.pos + size
        if end > len(self.data):
            raise ValueError("Truncated control data")
        result = self.data[self.pos:end]
        self.pos = end
        return result

    def number(self, size=1):
        return int.from_bytes(self.take(size), "big")

    def text(self, size):
        return self.take(size).decode("utf-8", errors="replace").rstrip("\0")

    def aligned(self, width=1):
        length = self.number(width)
        data = self.take(length)
        if (length + width) % 2:
            self.take(1)
        return data


@dataclass(frozen=True)
class Application:
    control: int
    kind: int
    organization: int
    app_id: int
    profiles: tuple
    priority: int
    binding: int
    visibility: int
    names: tuple
    icon: str
    icon_flags: int
    base: str
    classpath: str
    entry: str
    parameters: tuple[str, ...]


@dataclass(frozen=True)
class JavaObject:
    identifier: str
    version: str
    font: str
    resolution: int
    menu_mask: bool
    title_mask: bool
    cache: tuple
    access_all: bool
    auto_start: bool
    playlists: tuple[str, ...]
    apps: tuple[Application, ...]
    keys: int
    file_access: str


def _application(reader):
    control, kind, org, app = struct.unpack(">BBIH", reader.take(8))
    reader.take(10)
    count = reader.number(2) >> 12
    profiles = tuple(struct.unpack(">HBBBx", reader.take(6)) for _ in range(count))
    priority, flags = reader.take(2)
    names = Reader(reader.aligned(2))
    labels = []
    while names.pos < len(names.data):
        labels.append((names.text(3), names.text(names.number())))
    icon = reader.aligned().decode("utf-8", "replace")
    icon_flags = reader.number(2)
    base, extra, entry = (reader.aligned().decode("utf-8", "replace") for _ in range(3))
    params = Reader(reader.aligned())
    args = []
    while params.pos < len(params.data):
        args.append(params.text(params.number()))
    return Application(control, kind >> 4, org, app, profiles, priority, flags >> 6, flags >> 4 & 3,
                       tuple(labels), icon, icon_flags, base, extra, entry, tuple(args))


def parse_bdjo(data, name):
    if data[:4] != b"BDJO" or len(data) < 48:
        raise ValueError("Invalid BDJO header")
    offsets = struct.unpack_from(">6I", data, 8)
    if offsets[0] < 48 or list(offsets) != sorted(offsets):
        raise ValueError("Invalid BDJO address table")
    sections = []
    for start, end in zip(offsets[:4], offsets[1:]):
        section = Reader(data[start:end])
        sections.append(Reader(section.take(section.number(4))))
    terminal, cache, access, table = sections
    font = terminal.text(5)
    flags = terminal.number()
    count = cache.number(2) >> 8
    resources = tuple((kind, ref.decode("ascii"), lang.decode("ascii"))
                      for kind, ref, lang in (struct.unpack(">B5s3s3x", cache.take(12)) for _ in range(count)))
    playlist_flags = access.number(4)
    playlists = tuple(access.take(6)[:5].decode("ascii") for _ in range(playlist_flags >> 21))
    if any(not pl.isdigit() for pl in playlists):
        raise ValueError("Invalid BDJO playlist reference")
    apps = tuple(_application(table) for _ in range(table.number(2) >> 8))
    keys = Reader(data, offsets[4]).number(4) >> 21
    paths = Reader(data, offsets[5])
    return JavaObject(name, data[4:8].decode("ascii"), font, flags >> 4, bool(flags & 8), bool(flags & 4),
                      resources, bool(playlist_flags & 0x100000), bool(playlist_flags & 0x80000), playlists,
                      apps, keys, paths.text(paths.number(2)))


def extensions(raw, offset=0):
    size, = struct.unpack_from(">I", raw, offset)
    if not size:
        return
    if size < 8 or offset + 4 + size > len(raw):
        raise ValueError("ExtensionData")
    count = raw[offset + 11]
    if 8 + 12 * count > size:
        raise ValueError("ExtensionData")
    for i in range(count):
        group, kind, location, length = struct.unpack_from(">HHII", raw, offset + 12 + 12 * i)
        if location + length > size + 4:
            raise ValueError("ExtensionData")
        yield group, kind, raw[offset + location:offset + location + length]


@dataclass(frozen=True)
class StaticHDR:
    dynamic_range: int
    primaries: tuple
    white: tuple
    maximum: int
    minimum: int
    max_cll: int
    max_fall: int


@dataclass(frozen=True)
class PiP:
    item: int
    video: int
    timeline: int
    luma: int | None
    trick_play: bool
    positions: tuple


def playlist_extensions(data):
    hdr, pip = [], []
    if raw := data.get((3, 5)):
        if len(raw) >= 8 and 8 + raw[4] * 28 <= len(raw):
            for i in range(raw[4]):
                kind, *fields = struct.unpack_from(">B3x12H", raw, 8 + 28 * i)
                hdr.append(StaticHDR(kind >> 4, tuple(fields[:6]), tuple(fields[6:8]), *fields[8:]))
    if raw := data.get((1, 1)):
        reader = Reader(raw, 4)
        remaining = len(raw) // 8
        for _ in range(reader.number(2)):
            item, video, flags, luma, addr = struct.unpack(">HBxB2xB2xI", reader.take(14))
            points = Reader(raw, addr)
            count = points.number(2)
            if count > remaining:
                raise ValueError("Invalid PiP table size")
            remaining -= count
            positions = []
            for _ in range(count):
                time, position = struct.unpack(">II", points.take(8))
                positions.append((time, position >> 20, position >> 8 & 4095, position >> 4 & 15))
            pip.append(PiP(item, video, flags >> 4, luma if flags & 8 else None, bool(flags & 4), tuple(positions)))
    return tuple(hdr), tuple(pip)


def sound_index(raw):
    """Read PCM descriptors, retaining no samples."""
    if raw[:4] != b"BCLK":
        raise ValueError("Invalid sound header")
    start = int.from_bytes(raw[8:12], "big")
    index = Reader(raw, 45)
    sounds = []
    for _ in range(index.number()):
        fmt, bits, position, length = struct.unpack(">BBII", index.take(10))
        channels = {1: 1, 3: 2}.get(fmt >> 4)
        if not channels or fmt & 15 != 1 or bits >> 6 != 1 or start + position + length > len(raw):
            raise ValueError("Invalid sound index")
        sounds.append((channels, length // (2 * channels)))
    return tuple(sounds)
