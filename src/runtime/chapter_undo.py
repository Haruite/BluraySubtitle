"""Byte-exact undo of the most recent batch of in-place Matroska chapter edits."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from src.core.atomic_text import write_text_atomic
from src.core.i18n import translate_text
from src.domain import MKV
from src.domain.media.mkv_chapter_patch import ByteChange, chapter_changes
from src.runtime import TaskCancelled


def file_signature(path):
    info = os.stat(path)
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def _changed(source):
    return ValueError(translate_text('The MKV has changed. Chapter editing stopped: {path}').format(path=source))


def _check_cancel(event):
    if event is not None and event.is_set():
        raise TaskCancelled()


def _range_digest(size, changes, *, after=False):
    """Include the length and each offset so a damaged record cannot redirect a write."""
    digest = hashlib.sha256(pack('>Q', size))
    for part in changes:
        data = part.after if after else part.before
        if data:
            digest.update(pack('>QQ', part.offset, len(data)))
            digest.update(data)
    return digest.hexdigest()


def _verify_ranges(stream, changes, size, *, after=False):
    if os.fstat(stream.fileno()).st_size != size:
        raise _changed(stream.name)
    for part in changes:
        data = part.after if after else part.before
        if data:
            stream.seek(part.offset)
            if stream.read(len(data)) != data:
                raise _changed(stream.name)


def _write_ranges(stream, changes, size, *, reverse=False):
    for part in changes:
        data = part.before if reverse else part.after
        if data:
            stream.seek(part.offset)
            if stream.write(data) != len(data):
                raise OSError(translate_text('Incomplete MKV write: {path}').format(path=stream.name))
    if size != os.fstat(stream.fileno()).st_size:
        stream.truncate(size)
    stream.flush()
    os.fsync(stream.fileno())


@dataclass
class ChapterEdit:
    source: str
    signature: list[int]
    changes: list[ByteChange]

    @property
    def output_size(self):
        return self.signature[2] + sum(len(c.after) - len(c.before) for c in self.changes)

    def record(self):
        # Appended bytes only require the old file length. Never store new data or unchanged media.
        return dict(source=self.source, signature=self.signature, size=self.output_size,
                    before=_range_digest(self.signature[2], self.changes),
                    after=_range_digest(self.output_size, self.changes, after=True),
                    ranges=[[c.offset, base64.b64encode(c.before).decode('ascii')]
                            for c in self.changes if c.before])

    def apply(self, *, checkpoint=None, restore_mtime=None):
        with open(self.source, 'r+b', buffering=0) as stream:
            if file_signature(stream.fileno()) != self.signature:
                raise _changed(self.source)
            _verify_ranges(stream, self.changes, self.signature[2])
            # An inaccessible target must not replace the previous undo record.
            if checkpoint is not None:
                checkpoint()
            try:
                _write_ranges(stream, self.changes, self.output_size)
                _verify_ranges(stream, self.changes, self.output_size, after=True)
            except (OSError, ValueError):
                _write_ranges(stream, self.changes, self.signature[2], reverse=True)
                raise
        if restore_mtime is not None:
            os.utime(self.source, ns=(os.stat(self.source).st_atime_ns, restore_mtime))


def prepare_edit(source, document, signature, cancel_event):
    changes = chapter_changes(source, document, lambda: _check_cancel(cancel_event))
    if not changes:
        return None
    with open(source, 'r+b') as stream:
        _verify_ranges(stream, changes, signature[2])
        if file_signature(stream.fileno()) != signature:
            raise _changed(source)
    return ChapterEdit(source, signature, changes)


def _checkpoint(path, records):
    write_text_atomic(path, json.dumps({'version': 3, 'files': records}, ensure_ascii=False, separators=(',', ':')))


def apply_edits(path, edits, cancel_event, progress):
    """Publish the inverse before each write. Never cancel halfway through a file."""
    records = []
    for index, edit in enumerate(edits, 1):
        _check_cancel(cancel_event)
        records.append(edit.record())
        edit.apply(checkpoint=lambda: _checkpoint(path, records))
        records[-1]['edited_mtime'] = os.stat(edit.source).st_mtime_ns
        if index == len(edits):
            _checkpoint(path, records)
        progress(900 + int(index / len(edits) * 100), 'Writing Chapters')


def _prepare_restore(record, cancel_event):
    source = record['source']
    initial = record['signature']
    signature = file_signature(source)
    if signature[:2] != initial[:2] or signature[2] not in (initial[2], record['size']):
        raise _changed(source)
    changes = []
    with open(source, 'rb', buffering=0) as stream:
        end = 0
        for offset, encoded in record['ranges']:
            _check_cancel(cancel_event)
            data = base64.b64decode(encoded, validate=True)
            if offset < end or not data or offset + len(data) > initial[2]:
                raise _changed(source)
            end = offset + len(data)
            stream.seek(offset)
            changes.append(ByteChange(offset, stream.read(len(data)), data))
        if _range_digest(initial[2], changes, after=True) != record['before']:
            raise _changed(source)
        if signature[2] > initial[2]:
            # Only the bytes appended by the edit can be truncated on undo.
            stream.seek(initial[2])
            changes.append(ByteChange(initial[2], stream.read(signature[2] - initial[2]), b''))
    current = _range_digest(signature[2], changes)
    if current == record['before']:
        # A checkpoint can outlive an interrupted launch or a completed restore.
        return None
    if current != record['after'] or file_signature(source) != signature:
        raise _changed(source)
    return ChapterEdit(source, signature, changes)


def restore_chapters(path: Path, cancel_event, progress):
    """Verify both sides of all pending changes before writing the first byte."""
    data = json.loads(path.read_text(encoding='utf-8'))
    if 'chapters' in data:
        _restore_xml(path, data['chapters'], cancel_event, progress)
        return
    if data.get('version') == 2:
        raise ValueError(translate_text('This undo record has no range checksums. Restore it with the version that created it.'))
    if data.get('version') != 3 or not data.get('files'):
        raise ValueError(translate_text('No chapter changes to undo.'))
    records = data['files']
    total = len(records)
    plans = []
    for index, record in enumerate(records, 1):
        _check_cancel(cancel_event)
        plans.append(_prepare_restore(record, cancel_event))
        progress(int(index / total * 500), translate_text('Checking chapter changes'))
    while records:
        _check_cancel(cancel_event)
        plan = plans.pop()
        if plan:
            # Keep the timestamp of unrelated edits outside the restored ranges.
            mtime = records[-1]['signature'][3] if records[-1].get('edited_mtime') == plan.signature[3] else None
            plan.apply(restore_mtime=mtime)
        records.pop()
        if records:
            _checkpoint(path, records)
        else:
            path.unlink()
        progress(500 + int((total - len(records)) / total * 500), translate_text('Restoring chapters'))


def _restore_xml(path, entries, cancel_event, progress):
    """Older sessions only saved XML and cannot reconstruct the original container bytes."""
    rows = [entry for entry in entries if entry['edited']]
    if not rows:
        raise ValueError(translate_text('No chapter changes to undo.'))
    for row in rows:
        if file_signature(row['source']) != row['signature']:
            raise _changed(row['source'])
        if row['xml'] and ET.fromstring(row['xml']).tag != 'Chapters':
            raise ValueError(translate_text('Invalid Matroska chapter document.'))
    total = len(rows)
    with TemporaryDirectory(prefix='bluray-chapter-undo-') as directory:
        document = Path(directory) / 'original.xml'
        while rows:
            _check_cancel(cancel_event)
            row = rows[-1]
            if file_signature(row['source']) != row['signature']:
                raise _changed(row['source'])
            if row['xml']:
                document.write_text(row['xml'], encoding='utf-8')
            MKV(row['source']).edit_chapters(str(document) if row['xml'] else '')
            rows.pop()
            if rows:
                write_text_atomic(path, json.dumps({'chapters': rows}, ensure_ascii=False))
            else:
                path.unlink()
            progress(int((total - len(rows)) / total * 1000), translate_text('Restoring chapters'))
