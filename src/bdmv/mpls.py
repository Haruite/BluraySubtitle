from collections import Counter
import os
from struct import pack
from typing import Optional

from src.core import disc_files
from src.core.i18n import translate_text
from .core import InfoDict
from .m2ts import M2TS, unsupported_disc_stream
from .structures import StreamAttributes, StreamEntry, SubPath
from .structures.mpls_header import MPLSHeader
from .structures.stn_table import STNTable


def selectable_track(row):
    """A supported STN slot can span several independently muxed MKV segments."""
    if row.get('_mpls_append_compatible') is not False:
        return True
    if row.get('_mpls_unsupported_reason') or not row.get('_mpls_incompatible_fields'):
        return False
    occurrences = row.get('_mpls_occurrences')
    return bool(occurrences) and all(
        part.get('codec_type') == row.get('codec_type') and not unsupported_disc_stream(part['codec_name'])
        for part in occurrences if part
    )


def parameter_boundaries(rows, timeline, start, end):
    """Return PlayItem cuts only where a selected slot changes a known parameter."""
    cuts = set()
    for row in rows:
        fields = row.get('_mpls_incompatible_fields')
        if not fields:
            continue
        previous = {}
        for item, occurrence in zip(timeline.items, row['_mpls_occurrences'], strict=True):
            if not occurrence or item.end <= start or item.start >= end:
                continue
            for key in fields:
                value = occurrence.get(key)
                if value is None:
                    continue
                if key in previous and value != previous[key]:
                    cuts.add(item.start)
                previous[key] = value
    return cuts


def tracks_for_windows(rows, timeline, windows):
    """Preserve slot identity. Ignore format changes confined to excluded PlayItems."""
    if not windows or not any(row.get('_mpls_incompatible_fields') for row in rows):
        return rows
    groups = [tuple(i for i, item in enumerate(timeline.items) if item.start < end and start < item.end)
              for start, end in windows]
    result = []
    for row in rows:
        conflicts = row.get('_mpls_incompatible_fields')
        occurrences = row.get('_mpls_occurrences', ())
        if conflicts and len(occurrences) == len(timeline.items) and not row.get('_mpls_unsupported_reason'):
            parts = [[occurrences[i] for i in indices if occurrences[i]] for indices in groups]
            active = [item for part in parts for item in part]
            # A single tsMuxer selector has one codec. Resolve it again after
            # splitting the output at any remaining parameter changes.
            if active and len({s['codec_name'] for s in active}) == 1:
                fields = tuple(key for key in conflicts
                               if any(len({s[key] for s in part if s.get(key) is not None}) > 1 for part in parts))
                first = active[0]
                codec = first['codec_name']
                unsupported = unsupported_disc_stream(codec)
                row = dict(row, codec_name=codec, stream_type=first['stream_type'],
                           language=first['language'], lang=first['language'],
                           _mpls_append_compatible=not fields and not unsupported,
                           _mpls_unsupported_reason=unsupported, _mpls_incompatible_fields=fields,
                           _mpls_excluded_fields=tuple(k for k in conflicts if k not in fields))
        result.append(row)
    return result


class MPLS:
    _TRACK_PARAMETER_FIELDS = {
        "video": (
            "StreamCodingType",
            "VideoFormat",
            "FrameRate",
            "DynamicRangeType",
            "ColorSpace",
            "CRFlag",
            "HDRPlusFlag",
        ),
        "audio": ("StreamCodingType", "AudioFormat", "SampleRate"),
        "subtitle": ("StreamCodingType", "CharacterCode"),
    }

    def __init__(self, filename=None, strict=True):
        self.filename: Optional[str] = None
        self.strict = strict
        self.data = MPLSHeader() if not filename else None
        if filename:
            self.load(filename, strict)

    def load(self, filename, strict):
        self.filename = os.path.abspath(filename)
        def parse(data):
            if data[:4] != b'MPLS' or len(data) < 44:
                raise ValueError("Invalid MPLS header")
            return MPLSHeader.from_bytes(data, strict=strict)

        self.data, source = disc_files.read_control(filename, parse)
        self.data.backup = str(source) if os.path.abspath(source) != self.filename else ''

    def save(self, destination, overwrite=False):
        self.data.update_constants()
        self.data.update_addresses()
        if os.path.exists(destination) and not overwrite:
            raise FileExistsError()
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        with open(destination, "wb") as f:
            f.write(self.data.to_bytes())

    def get_tracks_info(self) -> list[dict[str, object]]:
        """Return logical playlist tracks assembled from every PlayItem STN table.

        A logical track is identified by its STN bucket and position within that bucket.
        Its transport PID may therefore change between PlayItems, and an absent occurrence
        represents a timeline gap rather than a different track. Loading remains MPLS-only:
        transport streams are deliberately not opened here.
        """
        try:
            play_items = list(self.data["PlayList"]["PlayItems"] or [])
        except (KeyError, TypeError):
            return []
        if not play_items:
            return []

        logical_slots: dict[tuple[str, int], list[Optional[dict[str, object]]]] = {}
        subclips = {}
        clip_names = [
            str(play_item.get("ClipInformationFileName") or '').strip()
            for play_item in play_items
        ]
        for play_item_index, play_item in enumerate(play_items):
            try:
                stn = play_item["STNTable"]
            except (KeyError, TypeError):
                stn = None
            if not stn:
                continue
            for bucket_name in STNTable.stream_names:
                for slot_index, pair in enumerate(stn.get(bucket_name) or []):
                    try:
                        stream_entry = pair["StreamEntry"]
                        attributes = pair["StreamAttributes"]
                        pid = int(stream_entry["RefToStreamPID"])
                        stream_type = int(attributes["StreamCodingType"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    codec_type, codec_name = M2TS._codec_from_stream_type(stream_type)
                    if codec_type not in {"video", "audio", "subtitle"}:
                        if "Video" in bucket_name or bucket_name == "DVStreamEntries":
                            codec_type = "video"
                        elif "Audio" in bucket_name:
                            codec_type = "audio"
                        elif "PG" in bucket_name or "IG" in bucket_name:
                            codec_type = "subtitle"
                        else:
                            continue
                    key = (bucket_name, slot_index)
                    occurrences = logical_slots.setdefault(key, [None] * len(play_items))
                    language = str(attributes.get("LanguageCode") or "und").strip() or "und"
                    occurrence: dict[str, object] = {
                        "play_item_index": play_item_index,
                        "bucket": bucket_name,
                        "slot_index": slot_index,
                        "pid": pid,
                        "codec_type": codec_type,
                        "codec_name": codec_name,
                        "language": language,
                        "stream_type": stream_type,
                    }
                    if "RefToSubPathID" in stream_entry:
                        subpath = stream_entry["RefToSubPathID"]
                        subclip = stream_entry.get("RefToSubClipID", 0)
                        occurrence.update(subpath=subpath, subclip=subclip)
                        key = subpath, subclip
                        try:
                            path = self.data["PlayList"]["SubPaths"][subpath]
                            # In-mux PiP and DV use the main PlayItem clock and selected angle.
                            if stream_entry["StreamType"] == 2 or path["raw"][1] in (4, 5, 6):
                                if key not in subclips:
                                    subclips[key] = tuple(path.clip_windows(subclip))
                                occurrence["subclips"] = subclips[key]
                        except (IndexError, KeyError, ValueError):
                            occurrence["subclips"] = ()
                    if "StreamReferences" in pair:
                        occurrence["references"] = pair["StreamReferences"]
                    for field in self._TRACK_PARAMETER_FIELDS[codec_type]:
                        if field in attributes:
                            occurrence[field] = attributes[field]
                    occurrences[play_item_index] = occurrence

        tracks: list[dict[str, object]] = []
        for (bucket_name, slot_index), occurrences in logical_slots.items():
            present = [occurrence for occurrence in occurrences if occurrence is not None]
            if not present:
                continue
            first = present[0]
            codec_type = str(first["codec_type"])
            # A localized insert or a short logo can carry a different tag.
            # Use the language covering most of the actual playback window.
            languages = Counter()
            for occurrence in present:
                code = occurrence["language"]
                if code.lower() != "und":
                    item = play_items[occurrence["play_item_index"]]
                    languages[code] += max(0, item.get("OUTTime", 0) - item.get("INTime", 0))
            language = max(languages, key=languages.get, default="und")
            incompatible_fields: list[str] = []
            for field in self._TRACK_PARAMETER_FIELDS.get(codec_type, ("StreamCodingType",)):
                values = {
                    occurrence[field]
                    for occurrence in present
                    if field in occurrence and occurrence[field] is not None
                }
                if len(values) > 1:
                    incompatible_fields.append(field)
            codec_types = {str(occurrence["codec_type"]) for occurrence in present}
            if len(codec_types) > 1 and "StreamCodingType" not in incompatible_fields:
                incompatible_fields.insert(0, "StreamCodingType")
            unsupported_reason = unsupported_disc_stream(str(first["codec_name"]))
            if any(occ.get("subclips") == () for occ in present):
                unsupported_reason = "tsMuxer cannot extract this Blu-ray stream type."
            pairs = []
            for occ in present:
                names = [item[0] for item in occ["subclips"]] if "subclips" in occ else [clip_names[occ["play_item_index"]]]
                pairs.extend((name, int(occ["pid"])) for name in names if name)
            pid = int(first["pid"])
            tracks.append({
                "index": str(pid),
                "pid": pid,
                "codec_type": codec_type,
                "codec_name": str(first["codec_name"]),
                "language": language,
                "lang": language,
                "stream_type": int(first["stream_type"]),
                "_mpls_pid_row": True,
                "_mpls_bucket": bucket_name,
                "_mpls_slot_index": slot_index,
                "_mpls_slot_key": (bucket_name, slot_index),
                "_mpls_occurrences": tuple(occurrences),
                "_mpls_pid_by_play_item": tuple(
                    int(occurrence["pid"]) if occurrence is not None else None
                    for occurrence in occurrences
                ),
                "_mpls_m2ts_pid_pairs": tuple(pairs),
                "_mpls_source_path": os.path.normpath(self.filename or ''),
                "_mpls_backup_path": getattr(self.data, 'backup', ''),
                "_mpls_append_compatible": not incompatible_fields and not unsupported_reason,
                "_mpls_incompatible_fields": tuple(incompatible_fields),
                "_mpls_unsupported_reason": unsupported_reason,
            })
        # A player selects a one-based position in each STN group. PIDs can
        # be permuted between clips or a slot can first appear after an intro.
        tracks.sort(key=lambda t: (STNTable.stream_names.index(t["_mpls_bucket"]), t["_mpls_slot_index"]))
        return tracks

    @staticmethod
    def with_subtitle_order(original: bytes, order: tuple[int, ...]) -> bytes:
        """Permute whole primary PG entries, leaving their PIDs and SubPath references intact."""
        header = MPLSHeader.from_bytes(original)
        items = header["PlayList"]["PlayItems"]
        if not items or sorted(order) != list(range(1, len(order) + 1)):
            raise ValueError(translate_text("Invalid subtitle order."))
        for item in items:
            stn = item["STNTable"]
            entries = stn["PrimaryPGStreamEntries"]
            if len(entries) != len(order):
                raise ValueError(translate_text("Inconsistent PG slot"))
            stn["PrimaryPGStreamEntries"] = [entries[slot - 1] for slot in order]
        # The permutation changes no lengths. Undo it on a fresh parse to
        # protect opaque extensions and all other STN categories byte for byte.
        result = header.to_bytes()
        check = MPLSHeader.from_bytes(result)
        inverse = [order.index(i + 1) for i in range(len(order))]
        for item in check["PlayList"]["PlayItems"]:
            stn = item["STNTable"]
            stn["PrimaryPGStreamEntries"] = [stn["PrimaryPGStreamEntries"][i] for i in inverse]
        if check.to_bytes() != original:
            raise ValueError(translate_text("Unexpected playlist changes"))
        return result

    @staticmethod
    def with_audio(original: bytes, changes, order: tuple[int, ...]) -> bytes:
        """Apply edits to original primary audio ordinals, then order the surviving slots."""
        header = MPLSHeader.from_bytes(original)
        items = header["PlayList"]["PlayItems"]
        if not items or header.to_bytes() != original:
            raise ValueError(translate_text("Unexpected playlist changes"))
        before, expected = [], []
        for item in items:
            stn = item["STNTable"]
            entries = list(stn["PrimaryAudioStreamEntries"])
            before.append(stn["PrimaryAudioStreamEntries"])
            if stn["SecondaryAudioStreamEntries"]:
                raise ValueError(translate_text("Secondary audio references the primary audio table."))
            for slot, source, stream, clip_pids in changes:
                clip = item["ClipInformationFileName"]
                pid = source.get(clip) if isinstance(source, dict) else source
                if slot and (not 1 <= slot <= len(entries)
                             or entries[slot - 1]["StreamEntry"]["StreamType"] != 1
                             or entries[slot - 1]["StreamEntry"]["RefToStreamPID"] != pid):
                    raise ValueError(translate_text("Inconsistent primary audio slot."))
                if stream is None:
                    entries.pop(slot - 1)
                    continue
                dest = clip_pids[item["ClipInformationFileName"]] if clip_pids else pid
                pair = InfoDict(
                    StreamEntry=StreamEntry(Length=9, StreamType=1, RefToStreamPID=dest),
                    StreamAttributes=StreamAttributes(Length=5, StreamCodingType=stream.coding,
                                                      AudioFormat=stream.audio_format, SampleRate=stream.sample_rate,
                                                      LanguageCode=stream.language))
                if slot:
                    entries[slot - 1] = pair
                else:
                    entries.append(pair)
            if not entries or len(entries) > 32 or (order and sorted(order) != list(range(1, len(entries) + 1))):
                raise ValueError(translate_text("Invalid primary audio order or track count."))
            if order:
                entries = [entries[i - 1] for i in order]
            stn["PrimaryAudioStreamEntries"] = entries
            expected.append(entries)

        def encode(value):
            value.update_constants()
            value.update_addresses()
            return value.to_bytes()

        result = encode(header)
        check = MPLSHeader.from_bytes(result)
        for item, old, output in zip(check["PlayList"]["PlayItems"], before, expected):
            stn = item["STNTable"]
            if stn["PrimaryAudioStreamEntries"] != output:
                raise ValueError(translate_text("Inconsistent primary audio slot."))
            stn["PrimaryAudioStreamEntries"] = old
        if encode(check) != original:
            raise ValueError(translate_text("Unexpected playlist changes"))
        return result

    @staticmethod
    def valid_pgs_pid(pid: int) -> bool:
        return 0x1200 <= pid < 0x1220 or 0x12a0 <= pid < 0x12c0

    @staticmethod
    def with_subtitle(original: bytes, pid: int, language: str, *, text_clip: str = '',
                      replace_slot: int = 0, delete_slot: int = 0, clip_pids=None, source_pids=None) -> bytes:
        """Change only the specified PG slot and, for TextST, append its subpath."""
        header = MPLSHeader.from_bytes(original)
        playlist = header["PlayList"]
        items = playlist["PlayItems"]
        if not items or header.to_bytes() != original or len(language) != 3 or not language.isascii() or not language.isalpha():
            raise ValueError(translate_text("Invalid playlist or subtitle language"))
        if delete_slot and (text_clip or replace_slot):
            raise ValueError(translate_text("Inconsistent PGS replacement"))
        paths = playlist["SubPaths"]
        path_id = len(paths)
        original_path = None
        if pid == 0x1800 and (replace_slot or delete_slot):
            if not paths or (replace_slot and not text_clip):
                raise ValueError(translate_text("Invalid TextST subpath"))
            path_id -= 1
            original_path = paths.pop()
            if original_path["raw"][1] != 4:
                raise ValueError(translate_text("Invalid TextST subpath"))
        if text_clip:
            if (pid != 0x1800 or path_id >= 255 or len(text_clip) != 5
                    or not text_clip.isascii() or not text_clip.isdigit()):
                raise ValueError(translate_text("Invalid TextST subpath"))
            start = items[0]["INTime"]
            end = start + sum(item["OUTTime"] - item["INTime"] for item in items)
            raw = pack(">xB3xBH5s4sIBIIHI", 4, 1, 28, text_clip.encode("ascii"), b"M2TS",
                       2, 0, start, end, 0, start)
            paths.append(SubPath(Length=len(raw), raw=raw))
        elif original_path is None and not MPLS.valid_pgs_pid(pid):
            raise ValueError(translate_text("Invalid PGS PID"))
        removed, expected = [], []
        ordinal = replace_slot or delete_slot or len(items[0]["STNTable"]["PrimaryPGStreamEntries"]) + 1
        for item in items:
            entries = item["STNTable"]["PrimaryPGStreamEntries"]
            dest = clip_pids[item["ClipInformationFileName"]] if clip_pids else pid
            if clip_pids and not MPLS.valid_pgs_pid(dest):
                raise ValueError(translate_text("Invalid PGS PID"))
            entry = StreamEntry(Length=9, StreamType=1, RefToStreamPID=dest)
            expected.append(entry)
            attributes = StreamAttributes(Length=5, StreamCodingType=0x90, LanguageCode=language)
            if text_clip:
                entry.update(StreamType=2, RefToSubPathID=path_id, RefToSubClipID=0)
                attributes.update(StreamCodingType=0x92, CharacterCode=1)
            pair = InfoDict(StreamEntry=entry, StreamAttributes=attributes)
            if replace_slot or delete_slot:
                if not 1 <= ordinal <= len(entries):
                    raise ValueError(translate_text("Unknown PG slot"))
                old = entries[ordinal - 1]
                source = old["StreamEntry"]
                original_pid = pid if original_path or not source_pids else source_pids[item["ClipInformationFileName"]]
                if (source["RefToStreamPID"] != original_pid or source["StreamType"] != (2 if original_path else 1)
                        or original_path and source["RefToSubPathID"] != path_id
                        or old["StreamAttributes"]["StreamCodingType"] != (0x92 if original_path else 0x90)):
                    raise ValueError(translate_text("Inconsistent PGS replacement"))
                removed.append(old)
                if delete_slot:
                    entries.pop(ordinal - 1)
                else:
                    entries[ordinal - 1] = pair
            else:
                if len(entries) + 1 != ordinal or ordinal > 255:
                    raise ValueError(translate_text("Inconsistent PG slot"))
                entries.append(pair)

        def encode(value):
            value.update_constants()
            value.update_addresses()
            return value.to_bytes()

        result = encode(header)
        # Undo just the intended edit on a fresh parse. This also protects opaque
        # extensions, angles, hidden tracks, original IN/OUT times and chapters.
        check = MPLSHeader.from_bytes(result)
        for n, item in enumerate(check["PlayList"]["PlayItems"]):
            entries = item["STNTable"]["PrimaryPGStreamEntries"]
            if delete_slot:
                entries.insert(ordinal - 1, removed[n])
                continue
            actual = entries.pop(ordinal - 1)
            if (actual["StreamEntry"].to_bytes() != expected[n].to_bytes()
                    or actual["StreamAttributes"].to_bytes() != attributes.to_bytes()):
                raise ValueError(translate_text("Invalid output subtitle entry"))
            if replace_slot:
                entries.insert(ordinal - 1, removed[n])
        if text_clip and check["PlayList"]["SubPaths"].pop()["raw"] != raw:
            raise ValueError(translate_text("Invalid output TextST subpath"))
        if original_path:
            check["PlayList"]["SubPaths"].append(original_path)
        if encode(check) != original:
            raise ValueError(translate_text("Unexpected playlist changes"))
        return result


__all__ = ["MPLS"]
