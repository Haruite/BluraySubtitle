"""Chapter marks on the playlist clock, Matroska chapters and playback sidecars."""

import os
from bisect import bisect_right
from dataclasses import dataclass
from enum import Enum
from math import isfinite
from pathlib import Path
from xml.etree import ElementTree as ET

from src.bdmv.chapter import PTS_HZ, PlaylistTimeline
from src.core.filenames import ChapterNames
from src.core.i18n import translate_text
from src.exports.utils import append_ogm_chapter_lines

ChapterEntries = tuple[tuple[int, str], ...]


class ChapterMode(Enum):
    EXTERNAL = 'external'
    KEEP = 'keep'
    REPLACE = 'replace'


class SidecarFormat(Enum):
    PBF = '.pbf'
    FFMETADATA = '.chapters.ffmetadata'
    XML = '.chapters.xml'


@dataclass(frozen=True)
class ChapterTarget:
    source: str
    output: str
    duration: float
    entries: ChapterEntries
    omitted: int = 0


def chapter_sidecar(source: str, fmt: SidecarFormat = SidecarFormat.PBF) -> Path:
    return Path(source).with_suffix(fmt.value)


def check_chapter_outputs(targets, mode):
    """Check the complete captured plan before starting the worker and again before writing."""
    if not isinstance(mode, ChapterMode):
        raise ValueError(translate_text('Select a chapter output mode.'))
    seen = set()
    for target in targets:
        output = Path(target.output)
        allowed = ({chapter_sidecar(target.source, fmt) for fmt in SidecarFormat}
                   if mode == ChapterMode.EXTERNAL else {Path(target.source)})
        if output not in allowed:
            raise ValueError(translate_text('Invalid chapter file path: {path}').format(path=output))
        key = output.resolve()
        if key in seen:
            raise ValueError(translate_text('Duplicate output path: {path}').format(path=output))
        if mode == ChapterMode.EXTERNAL and os.path.lexists(output):
            raise FileExistsError(translate_text('Output file already exists: {path}').format(path=output))
        seen.add(key)


def _ffmetadata(target: ChapterTarget) -> bytes:
    """Use the native 90 kHz clock. mpv accepts FFmetadata via --chapters-file."""
    lines = [';FFMETADATA1']
    end = max(round(target.duration * PTS_HZ), target.entries[-1][0] + 1)
    for i, (start, title) in enumerate(target.entries):
        stop = target.entries[i + 1][0] if i + 1 < len(target.entries) else end
        title = title or f'Chapter {i + 1:02}'
        title = title.replace('\r\n', '\n').replace('\r', '\n')
        escaped = ''.join(('\\' + c) if c in '\\=;#\n' else c for c in title)
        lines.extend(('[CHAPTER]', f'TIMEBASE=1/{PTS_HZ}', f'START={start}', f'END={stop}', f'title={escaped}'))
    return ('\r\n'.join(lines) + '\r\n').encode('utf-8')


def _potplayer_bookmarks(target: ChapterTarget) -> bytes:
    """PBF uses zero-based bookmark IDs and integer milliseconds. The thumbnail field is optional."""
    lines = ['[Bookmark]']
    for index, (tick, title) in enumerate(target.entries):
        milliseconds = (tick * 1000 + PTS_HZ // 2) // PTS_HZ
        # The bookmark name is one field with no escaping for asterisks or line breaks.
        title = ' '.join(title.splitlines()).replace('*', '\uff0a') or f'Chapter {index + 1:02}'
        lines.append(f'{index}={milliseconds}*{title}*')
    return b'\xff\xfe' + ('\r\n'.join(lines) + '\r\n').encode('utf-16-le')


def write_chapter_sidecar(target: ChapterTarget):
    output = Path(target.output)
    if output == chapter_sidecar(target.source, SidecarFormat.XML):
        content = chapter_document(target.entries, 'xml').replace('\r\n', '\n').replace('\n', '\r\n').encode('utf-8')
    elif output == chapter_sidecar(target.source, SidecarFormat.PBF):
        content = _potplayer_bookmarks(target)
    else:
        content = _ffmetadata(target)
    file = output.open('xb')
    try:
        with file:
            file.write(content)
    except OSError:
        output.unlink(missing_ok=True)
        raise


def chapter_target(source: str, output: str, duration: float, timeline: PlaylistTimeline,
                   first: int, after: int, names: ChapterNames | None = None, *,
                   window: tuple[int, int] | None = None, times: dict[int, int] | None = None) -> ChapterTarget:
    """Keep the selected episode clock and omit only chapter starts outside the target MKV."""
    if not isfinite(duration) or duration <= 0:
        raise ValueError(translate_text('Cannot determine duration: {path}').format(path=source))
    if not 1 <= first < after <= max(1, len(timeline.marks)) + 1:
        raise ValueError(translate_text('Invalid chapter range.'))
    bounds = timeline.chapter_range(first, after)
    left, right = window or bounds
    if not bounds[0] <= left < right <= bounds[1]:
        raise ValueError(translate_text('Invalid chapter range.'))
    chapters = chapter_entries(timeline, left, right, names)
    retained = [(tick, name) for tick, name in chapters if tick < duration * PTS_HZ]
    if times:
        retained = [(times.get(i, tick), name) for i, (tick, name) in enumerate(retained)]
    if (not retained or retained[0][0] < 0 or retained[-1][0] >= duration * PTS_HZ
            or any(a[0] >= b[0] for a, b in zip(retained, retained[1:]))):
        raise ValueError(translate_text('Invalid chapter times for {path}.').format(path=source))
    return ChapterTarget(source, output, duration, tuple(retained), len(chapters) - len(retained))


def named_marks(marks, names: ChapterNames | None, *, omit_empty: bool) -> ChapterEntries:
    """Render after splitting, keeping source-indexed manual edits intact."""
    if omit_empty and len(marks) == 1 and marks[0][0] == 0:
        # A generic index alone must not turn an empty playlist into a chapter file.
        number = marks[0][1]
        if not names or number not in names.edits and number not in names.recognized:
            return ()
    return tuple((offset, names.resolve(number, index) if names else "")
                 for index, (offset, number) in enumerate(marks, 1))


def chapter_entries(timeline: PlaylistTimeline, start: int, end: int, names: ChapterNames | None = None,
                    *, omit_empty: bool = False) -> ChapterEntries:
    """Use source chapter numbers before rebasing the kept interval to zero."""
    marks = []
    for offset in timeline.chapter_offsets(start, end):
        if end - start - offset < PTS_HZ // 1000:
            continue
        number = bisect_right(timeline.marks, start + offset) if names else 0
        # Membership and titles follow the source mark, even when the marker moves to another frame.
        if names and number in names.times and timeline.marks[number - 1] == start + offset:
            offset = max(0, names.times[number] - start)
            if offset >= end - start:
                continue
        if marks and offset <= marks[-1][0]:
            continue
        marks.append((offset, number))
    return named_marks(marks, names, omit_empty=omit_empty)


def chapter_document(entries: ChapterEntries, fmt: str, shift: int = 0, *, original: str = '') -> str:
    """Serialize point chapters. The next timestamp or the media end closes each chapter."""
    if fmt == "txt":
        lines = []
        for index, (offset, title) in enumerate(entries, 1):
            append_ogm_chapter_lines(lines, index, (offset + shift) / PTS_HZ, title)
        return "\n".join(lines) + "\n"
    if fmt != "xml":
        raise ValueError(fmt)
    root = ET.Element("Chapters")
    edition = ET.SubElement(root, "EditionEntry")
    if original:
        previous = ET.fromstring(original)
        if previous.tag != 'Chapters' or not previous.findall('EditionEntry'):
            raise ValueError(translate_text('Invalid Matroska chapter document.'))
        # Preserve each original edition as a distinct timeline. Play the new edition by default.
        ET.SubElement(edition, 'EditionFlagDefault').text = '1'
        for old in previous.findall('EditionEntry'):
            if (default := old.find('EditionFlagDefault')) is not None:
                default.text = '0'
            root.append(old)
    for index, (offset, title) in enumerate(entries, 1):
        atom = ET.SubElement(edition, "ChapterAtom")
        seconds, remainder = divmod(offset + shift, PTS_HZ)
        nanos = round(remainder * 1_000_000_000 / PTS_HZ)
        ET.SubElement(atom, "ChapterTimeStart").text = (
            f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}.{nanos:09}"
        )
        display = ET.SubElement(atom, "ChapterDisplay")
        ET.SubElement(display, "ChapterString").text = title or f"Chapter {index:02}"
        ET.SubElement(display, "ChapterLanguage").text = "und"
    ET.indent(root)
    return ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n"


def plan_chapter_files(folder, fmt, outputs, *, destination=None):
    """Check the complete batch before creating any output directories or files."""
    if fmt not in ("txt", "xml"):
        raise ValueError(fmt)
    if not folder:
        raise ValueError(translate_text("Output folder is not selected"))
    root = Path(folder).resolve()
    if not root.is_dir():
        raise FileNotFoundError(translate_text("Output folder does not exist"))
    directory = Path(destination).resolve() if destination else root
    if not directory.is_relative_to(root):
        raise ValueError(translate_text("Invalid chapter file path: {path}").format(path=directory))
    planned = {}
    for relative, entries in outputs:
        if not entries or entries == ((0, ""),):
            continue
        path = (directory / Path(relative).with_suffix("." + fmt)).resolve()
        if (not path.is_relative_to(directory) or path == directory
                or any(not p.is_dir() and p.exists() for p in path.parents if p.is_relative_to(root))):
            raise ValueError(translate_text("Invalid chapter file path: {path}").format(path=path))
        if path in planned:
            raise ValueError(translate_text("Duplicate output path: {path}").format(path=path))
        if path.exists():
            raise FileExistsError(translate_text("Output file already exists: {path}").format(path=path))
        planned[path] = entries
    return planned


def write_chapter_files(planned, fmt):
    """Create each validated path exclusively and report only completed files."""
    for path, entries in planned.items():
        content = chapter_document(entries, fmt)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8-sig" if fmt == "txt" else "utf-8", newline="\r\n") as file:
            file.write(content)
        yield path
