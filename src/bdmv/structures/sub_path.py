from ..core import InfoDict, unpack_bytes, pack_bytes


class SubPath(InfoDict):
    @classmethod
    def from_bytes(cls, data, **kwargs):
        self = cls()
        self["Length"] = unpack_bytes(data, 0, 4)
        self["raw"] = data[4:4 + self["Length"]]
        return self

    def clip_windows(self):
        """Yield clip name, in/out, sync PlayItem and sync start in the 45 kHz source clock."""
        raw = self["raw"]
        offset = 6
        for _ in range(raw[5]):
            size = unpack_bytes(raw, offset, 2)
            if size < 28 or offset + 2 + size > len(raw):
                raise ValueError("Invalid MPLS SubPlayItem")
            name = raw[offset + 2:offset + 7].decode("ascii")
            if not name.isdigit():
                raise ValueError("Invalid MPLS subclip name")
            yield (name, unpack_bytes(raw, offset + 16, 4), unpack_bytes(raw, offset + 20, 4),
                   unpack_bytes(raw, offset + 24, 2), unpack_bytes(raw, offset + 26, 4))
            offset += size + 2

    def calculate_display_size(self):
        return len(self.get("raw", b""))

    def to_bytes(self):
        return pack_bytes(self["Length"], 4) + self.get("raw", b"")


__all__ = ["SubPath"]
