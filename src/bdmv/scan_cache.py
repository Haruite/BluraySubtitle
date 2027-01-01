"""Read-only indices shared by the workers of one source load."""

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

from src.core import disc_files


class ScanCache:
    def __init__(self):
        self.clips = {}
        self.clip_lock = Lock()
        self.jar_entries = {}
        self.branches = {}
        self.navigation_files = set()


current_scan = ContextVar("bdmv_scan", default=None)


@contextmanager
def disc_scan():
    # Blank-end probes inherit this context. A reload always sees a new snapshot.
    token = current_scan.set(ScanCache())
    try:
        yield
    finally:
        current_scan.reset(token)


def jar_entries(folder):
    scan = current_scan.get()
    if scan is None:
        return disc_files.listdir(folder)
    if folder not in scan.jar_entries:
        scan.jar_entries[folder] = tuple(disc_files.listdir(folder))
    return scan.jar_entries[folder]
