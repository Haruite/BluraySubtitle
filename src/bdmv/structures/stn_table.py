from ..core import InfoDict, unpack_bytes, pack_bytes
from .stream_entry import StreamEntry
from .stream_attributes import StreamAttributes


class STNTable(InfoDict):
    stream_names = [
        "PrimaryVideoStreamEntries",
        "PrimaryAudioStreamEntries",
        "PrimaryPGStreamEntries",
        "PrimaryIGStreamEntries",
        "SecondaryAudioStreamEntries",
        "SecondaryVideoStreamEntries",
        "SecondaryPGStreamEntries",
        "DVStreamEntries",
    ]

    # The counts put PiP PG after secondary video. Its entries follow primary PG.
    entry_order = (stream_names[0], stream_names[1], stream_names[2], stream_names[6],
                   stream_names[3], stream_names[4], stream_names[5], stream_names[7])

    @classmethod
    def from_bytes(cls, data, **kwargs):
        self = cls()
        self["Length"] = unpack_bytes(data, 0, 2)
        if self["Length"] == 0:
            return self
        self["reserved1"] = unpack_bytes(data, 2, 2)
        read_index = 4
        for name in self.stream_names:
            self[f"NumberOf{name}"] = unpack_bytes(data, read_index, 1)
            read_index += 1
        self["reserved2"] = unpack_bytes(data, 12, 4)
        read_index = 16
        # STN is the last field of the bounded PlayItem. Some tables omit
        # trailing streams from their byte length but include them in the counts.
        declared_end = self["Length"] + 2
        references = {"SecondaryAudioStreamEntries": 1, "SecondaryVideoStreamEntries": 2}
        for name in self.entry_order:
            self[name] = []
            for _ in range(self[f"NumberOf{name}"]):
                info_pair = InfoDict()
                stream_entry_length = unpack_bytes(data, read_index, 1)
                info_pair["StreamEntry"] = StreamEntry.from_bytes(data[read_index: read_index + stream_entry_length + 1])
                read_index += stream_entry_length + 1
                stream_attr_length = unpack_bytes(data, read_index, 1)
                info_pair["StreamAttributes"] = StreamAttributes.from_bytes(data[read_index: read_index + stream_attr_length + 1])
                read_index += stream_attr_length + 1
                # Secondary audio refers to primary audio. Secondary video has
                # separate reference lists for secondary audio and PiP subtitles.
                start = read_index
                refs = []
                for group in range(references.get(name, 0)):
                    count = unpack_bytes(data, read_index, 1)
                    offset = read_index + 2
                    read_index = offset + count + count % 2
                    if read_index > len(data):
                        raise ValueError("Truncated secondary stream reference list")
                    ids = tuple(data[offset:offset + count])
                    # PiP subtitles follow primary PG in the physical table. Some discs
                    # reference that combined table, others number the PiP entries locally.
                    if group == 1 and ids:
                        base = self["NumberOfPrimaryPGStreamEntries"]
                        size = self["NumberOfSecondaryPGStreamEntries"]
                        if max(ids) >= size and all(base <= n < base + size for n in ids):
                            info_pair["CombinedPGOffset"] = offset - start
                            ids = tuple(n - base for n in ids)
                    refs.append(ids)
                if read_index != start:
                    info_pair["References"] = data[start:read_index]
                    info_pair["StreamReferences"] = tuple(refs)
                self[name].append(info_pair)
        # Accept the additional entries only if they account for the entire
        # remaining item and reproduce the original table byte for byte.
        if read_index > declared_end and (read_index != len(data) or self.to_bytes() != data):
            raise ValueError("Invalid STN table length")
        return self

    def calculate_display_size(self):
        if self["Length"] == 0:
            return 0
        real_length = 16
        for name in self.stream_names:
            for i in self[name]:
                real_length += i["StreamEntry"].calculate_display_size() + 1 + i["StreamAttributes"].calculate_display_size() + 1
                real_length += len(i.get("References", b""))
        return real_length - 2

    def update_counts(self):
        if self["Length"] != 0:
            for name in self.stream_names:
                self[f"NumberOf{name}"] = len(self[name])

    def to_bytes(self):
        data = b""
        data += pack_bytes(self["Length"], 2)
        if self["Length"] == 0:
            return data
        data += pack_bytes(self["reserved1"], 2)
        for name in self.stream_names:
            data += pack_bytes(self[f"NumberOf{name}"], 1)
        data += pack_bytes(self["reserved2"], 4)
        for name in self.entry_order:
            for i in self[name]:
                data += i["StreamEntry"].to_bytes()
                data += i["StreamAttributes"].to_bytes()
                refs = i.get("References", b"")
                if "CombinedPGOffset" in i:
                    # Adding or removing a primary subtitle moves the PiP entries.
                    offset = i["CombinedPGOffset"]
                    ids = bytes(len(self["PrimaryPGStreamEntries"]) + n for n in i["StreamReferences"][1])
                    refs = refs[:offset] + ids + refs[offset + len(ids):]
                data += refs
        return data


__all__ = ["STNTable"]
