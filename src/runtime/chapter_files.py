"""Chapter marks on the playlist clock and standalone Matroska chapter files."""

from bisect import bisect_right
from pathlib import Path
from xml.etree import ElementTree as ET

from src.bdmv.chapter import PTS_HZ, PlaylistTimeline
from src.core.filenames import ChapterNames
from src.core.i18n import translate_text
from src.exports.utils import append_ogm_chapter_lines

ChapterEntries = tuple[tuple[int, str], ...]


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
        if end - start - offset < PTS_HZ // 1000 or marks and marks[-1][0] == offset:
            continue
        number = bisect_right(timeline.marks, start + offset) if names else 0
        marks.append((offset, number))
    return named_marks(marks, names, omit_empty=omit_empty)


def chapter_document(entries: ChapterEntries, fmt: str, shift: int = 0) -> str:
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
