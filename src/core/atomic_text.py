"""Write application-owned text without publishing a partially written file."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.write-', dir=path.parent) as directory:
        pending = Path(directory) / path.name
        pending.write_text(text.replace('\r\n', '\n'), encoding='utf-8', newline='\r\n')
        if os.name != 'nt':
            pending.chmod(0o600)
        pending.replace(path)
