"""Plan MKV chapter edits on metadata only. Media and attachments stay in the source file."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from src.core.i18n import translate_text
from .mkv_container import MKV, read_vint


@dataclass(frozen=True)
class ByteChange:
    offset: int
    before: bytes
    after: bytes


def _media_regions(stream, check_canceled):
    """Walk level-one EBML headers. Unknown Segment size means the end of the file."""
    size = os.fstat(stream.fileno()).st_size
    stream.seek(0)
    inside_segment = False
    media = []
    while stream.tell() < size:
        check_canceled()
        element, id_length = read_vint(stream, True)
        length, size_length = read_vint(stream, False)
        start = stream.tell()
        if not id_length or not size_length:
            raise ValueError
        if element == 0x18538067:  # Segment
            if inside_segment or (length is not None and start + length != size):
                raise ValueError
            inside_segment = True
            continue
        if length is None or start + length > size:
            raise ValueError
        if inside_segment:
            if element in (0x1F43B675, 0x1941A469):  # Cluster, Attachments
                media.append((start, start + length, element))
            elif element == 0xBF:
                # A Segment CRC would cover the omitted media in the sparse working file.
                raise ValueError
        stream.seek(start + length)
    if not inside_segment or not any(kind == 0x1F43B675 for _, _, kind in media):
        raise ValueError
    return media


def _make_sparse(stream):
    # NTFS requires an explicit sparse attribute before seeking past omitted payloads.
    if os.name == 'nt':
        import ctypes
        import msvcrt

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
        returned = ctypes.c_uint32()
        if not kernel.DeviceIoControl(handle, 0x000900C4, None, 0, None, 0, ctypes.byref(returned), None):
            raise ctypes.WinError(ctypes.get_last_error())


def _metadata_blocks(stream, media, size, check_canceled):
    """Yield just the gaps between payloads, including the EBML headers at each boundary."""
    offset = 0
    for end, following, _ in (*media, (size, size, None)):
        stream.seek(offset)
        while offset < end:
            check_canceled()
            block = stream.read(min(end - offset, 1024 * 1024))
            if not block:
                raise ValueError
            yield offset, block
            offset += len(block)
        offset = following


def _changed_bytes(offset, before, after):
    if before == after:
        return
    start = None
    for i, (a, b) in enumerate(zip(before, after)):
        if a != b and start is None:
            start = i
        elif a == b and start is not None:
            yield ByteChange(offset + start, before[start:i], after[start:i])
            start = None
    if start is not None:
        yield ByteChange(offset + start, before[start:], after[start:])


def chapter_changes(source: str, document: str, check_canceled) -> list[ByteChange]:
    """Let MKVToolNix plan all index, padding, segment length and chapter changes before any write."""
    with TemporaryDirectory(prefix='bluray-chapter-plan-') as directory, open(source, 'rb') as original:
        view = Path(directory) / 'metadata.mkv'
        try:
            media = _media_regions(original, check_canceled)
            size = os.fstat(original.fileno()).st_size
            with view.open('xb') as staged:
                _make_sparse(staged)
                for offset, block in _metadata_blocks(original, media, size, check_canceled):
                    staged.seek(offset)
                    staged.write(block)
                staged.truncate(size)
            check_canceled()
            MKV(str(view)).edit_chapters(document)
            with view.open('rb') as edited:
                if _media_regions(edited, check_canceled) != media:
                    raise ValueError
                changes = []
                output_size = os.fstat(edited.fileno()).st_size
                shared = min(size, output_size)
                for offset, before in _metadata_blocks(original, media, shared, check_canceled):
                    edited.seek(offset)
                    after = edited.read(len(before))
                    if len(after) != len(before):
                        raise ValueError
                    changes.extend(_changed_bytes(offset, before, after))
                # A change in length affects only the tail beyond the shared prefix.
                if output_size != size:
                    original.seek(shared)
                    edited.seek(shared)
                    changes.append(ByteChange(shared, original.read(), edited.read()))
                return changes
        except (ValueError, OSError, RuntimeError) as error:
            raise ValueError(translate_text('Cannot safely plan chapter changes for {path}.').format(
                path=source) + ' ' + str(error)) from error
