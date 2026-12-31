from dataclasses import dataclass

from ..core import InfoDict, unpack_bytes, pack_bytes


@dataclass(frozen=True)
class SubPlayItem:
    clips: tuple[tuple[str, int], ...]
    start: int
    end: int
    sync_item: int
    sync_pts: int

    def window(self, clip=0):
        return self.clips[clip][0], self.start, self.end, self.sync_item, self.sync_pts

    def interval(self, timeline):
        anchor = timeline.items[self.sync_item]
        start = anchor.start + 2 * self.sync_pts - anchor.source_in
        return start, start + 2 * (self.end - self.start)


class SubPath(InfoDict):
    @classmethod
    def from_bytes(cls, data, **kwargs):
        self = cls()
        self["Length"] = unpack_bytes(data, 0, 4)
        self["raw"] = data[4:4 + self["Length"]]
        return self

    def clip_windows(self, clip=0):
        for item in self.play_items():
            yield item.window(clip)

    def play_items(self, *, exact=False):
        raw = self["raw"]
        offset = 6
        for _ in range(raw[5]):
            size = unpack_bytes(raw, offset, 2)
            if size < 28 or offset + 2 + size > len(raw):
                raise ValueError("Invalid MPLS SubPlayItem")
            # A type 2 STN entry indexes one clip inside every SubPlayItem.
            multi = raw[offset + 14] & 1
            if multi and size < 29:
                raise ValueError("Truncated SubPlayItem clip count")
            count = max(1, raw[offset + 30]) if multi else 1
            if multi and 29 + 10 * (count - 1) > size:
                raise ValueError("Truncated SubPlayItem clip table")
            clips = []
            for i in range(count):
                pos = offset + (2 if not i else 31 + 10 * (i - 1))
                name = raw[pos:pos + 5].decode("ascii")
                if not name.isdigit():
                    raise ValueError("Invalid MPLS subclip name")
                clips.append((name, raw[pos + (9 if i else 13)]))
            yield SubPlayItem(tuple(clips), unpack_bytes(raw, offset + 16, 4), unpack_bytes(raw, offset + 20, 4),
                              unpack_bytes(raw, offset + 24, 2), unpack_bytes(raw, offset + 26, 4))
            offset += size + 2
        if exact and offset != len(raw):
            raise ValueError("Invalid recovered subpath length")

    def calculate_display_size(self):
        return len(self.get("raw", b""))

    def to_bytes(self):
        return pack_bytes(self["Length"], 4) + self.get("raw", b"")


__all__ = ["SubPath", "SubPlayItem"]
