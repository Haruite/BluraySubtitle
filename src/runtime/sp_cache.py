"""Persistent, best-effort cache of SP picture evidence, independent of output choices."""
from hashlib import sha256
import json
import os
import re
import sqlite3

from src.bdmv.extra_content import ExtraContent
from src.bdmv.menu_ocr import recognition_cache_directory
from src.bdmv.menu_text import menu_vocabulary
from src.core import disc_files
from src.core.tool_paths import tool_path


class ExtraCache:
    """Use a separate database so thumbnail eviction never removes menu OCR results."""

    def __init__(self, ocr):
        self.ocr = ocr
        self.db = None
        self.writes = []
        self.changed = False

    def __enter__(self):
        try:
            ffmpeg = tool_path("FFMPEG_PATH")
            if not ffmpeg:
                return self
            # Bump the revision when the sampling or interpretation rules change.
            version = json.dumps([1, ffmpeg, disc_files.signature(ffmpeg), menu_vocabulary()], sort_keys=True)
            self.version = sha256(version.encode() + getattr(self.ocr, "version", b"")).digest()
            folder = recognition_cache_directory()
            folder.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(folder / "sp-content.sqlite", timeout=.2)
            self.db.execute("CREATE TABLE IF NOT EXISTS clips (key BLOB PRIMARY KEY, evidence BLOB NOT NULL)")
        except (OSError, sqlite3.Error):
            self.close()
        return self

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def _flush(self):
        if not self.db or not self.writes:
            return
        try:
            with self.db:
                self.db.executemany("INSERT OR REPLACE INTO clips VALUES (?, ?)", self.writes)
            self.changed = True
        except sqlite3.Error:
            self.close()
        self.writes.clear()

    def __exit__(self, exc_type, *_):
        try:
            if exc_type is None:
                self._flush()
            if self.db and self.changed:
                # SQLite can measure BLOBs without reading the thumbnail data.
                with self.db:
                    self.db.execute("""
                        DELETE FROM clips WHERE rowid IN (
                            SELECT rowid FROM (
                                SELECT rowid, sum(length(evidence)) OVER (ORDER BY rowid DESC) AS bytes
                                FROM clips
                            ) WHERE bytes > ?
                        )
                    """, (96 * 1024 * 1024,))
        except sqlite3.Error:
            pass
        finally:
            self.close()

    def key(self, request):
        if not self.db or request.recognize and not self.ocr.enabled:
            return None
        try:
            # Virtual ISO paths share the container stamp but not the member name.
            path = os.path.normcase(os.path.abspath(request.path))
            signature = disc_files.signature(request.path)
        except OSError:
            return None
        source = sha256(self.version + json.dumps([path, signature, request.still_check]).encode()).digest()
        parameters = [request.seconds, request.startup, request.card_time]
        if request.patch_channel is not None:
            parameters.append(request.patch_channel)
        if request.patch_series:
            parameters.append("patch series")
        sampling = json.dumps(parameters).encode()
        return source, sha256(source + sampling).digest() if request.recognize else source

    def lookup(self, key):
        if key is None or not self.db:
            return None
        try:
            row = self.db.execute("SELECT evidence FROM clips WHERE key=?", (key[1],)).fetchone()
            if row:
                still, black, label, omit, preview, title, score = json.loads(row[0])
                if (all(isinstance(v, bool) for v in (still, black, omit))
                        and all(isinstance(v, str) for v in (label, preview, title))
                        and re.fullmatch(r"[A-Za-z0-9+/]*={0,2}", preview)
                        and isinstance(score, (float, int)) and 0 <= score <= 1):
                    return still, black, ExtraContent(label, omit, preview, title, score)
        except (ValueError, TypeError):
            pass
        except sqlite3.Error:
            self.close()
        return None

    def store(self, key, request, result):
        if key is None or key != self.key(request):
            return
        still, black, content = result
        evidence = (still, black, content.label, content.omit, content.preview, content.title, content.confidence)
        self.writes.append((key[1], json.dumps(evidence).encode()))
        if request.recognize and request.still_check:
            self.writes.append((key[0], json.dumps((still, black, "", False, "", "", 0)).encode()))
        # Keep only a small batch of thumbnails pending during a large folder scan.
        if len(self.writes) >= 64:
            self._flush()
