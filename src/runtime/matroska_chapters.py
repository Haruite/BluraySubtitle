"""Edit Matroska chapters without flattening editions, translations or nested atoms."""
from __future__ import annotations

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from src.core import mkvtoolnix_ui_language_arg
from src.core.i18n import translate_text as tr
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command

NS = 1_000_000_000


def time_ns(text: str) -> int:
    match = re.fullmatch(r'([0-9]+):([0-5][0-9]):([0-5][0-9])(?:[.,]([0-9]{1,9}))?', text.strip())
    if not match:
        raise ValueError(tr('Invalid chapter time: {time}. Use HH:MM:SS.mmm.').format(time=text))
    h, m, s, fraction = match.groups()
    return (int(h) * 3600 + int(m) * 60 + int(s)) * NS + int((fraction or '').ljust(9, '0'))


def clock_ns(ns: int) -> str:
    seconds, part = divmod(ns, NS)
    digits = f'{part:09d}'.rstrip('0').ljust(3, '0')
    return f'{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}.{digits}'


def mp4_chapters(rows):
    # MP4 presents a sequence of point chapters. Its inferred ends must follow edits to the next start.
    root = chapter_tree('')
    for chapter in rows:
        atom = ET.SubElement(root[0], 'ChapterAtom')
        ET.SubElement(atom, 'ChapterTimeStart').text = clock_ns(round(float(chapter['start_time']) * NS))
        display = ET.SubElement(atom, 'ChapterDisplay')
        ET.SubElement(display, 'ChapterString').text = chapter.get('tags', {}).get('title', '')
        ET.SubElement(display, 'ChapterLanguage').text = 'und'
    return chapter_xml(root)


def read_chapters(path, cancel=None) -> str:
    if Path(path).suffix.lower() == '.mp4':
        result = run_command([require_tool_path('FFPROBE_PATH'), '-v', 'error', '-show_chapters',
                              '-of', 'json', str(path)], capture_output=True, text=True, encoding='utf-8',
                             cancel_event=cancel)
        if result.returncode:
            raise ValueError(result.stderr or tr('Chapter extraction failed'))
        return mp4_chapters(json.loads(result.stdout)['chapters'])
    result = run_command([require_tool_path('MKV_EXTRACT_PATH'), str(path), 'chapters'],
                         capture_output=True, text=True, encoding='utf-8-sig', cancel_event=cancel)
    if result.returncode not in (0, 1) or not result.stdout.strip():
        raise ValueError(result.stderr or result.stdout or tr('Chapter extraction failed'))
    return result.stdout


def chapter_tree(xml: str) -> ET.Element:
    if not xml:
        root = ET.Element('Chapters')
        ET.SubElement(root, 'EditionEntry')
        return root
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as error:
        raise ValueError(tr('Invalid Matroska chapter document.') + ' ' + str(error)) from error
    if root.tag != 'Chapters' or not root.findall('EditionEntry'):
        raise ValueError(tr('Invalid Matroska chapter document.'))
    return root


def chapter_rows(parent, prefix=''):
    for i, atom in enumerate(parent.findall('ChapterAtom'), 1):
        number = f'{prefix}{i}'
        yield number, parent, atom
        yield from chapter_rows(atom, number + '.')


def set_field(node, tag, value):
    field = node.find(tag)
    if field is None:
        field = ET.SubElement(node, tag)
    field.text = value


def display_language(display):
    return display.findtext('ChapLanguageIETF') or display.findtext('ChapterLanguage') or 'eng'


def edit_display(atom, index: int, title: str, language: str):
    displays = atom.findall('ChapterDisplay')
    display = displays[index] if displays else ET.SubElement(atom, 'ChapterDisplay')
    set_field(display, 'ChapterString', title)
    language = language.strip() or 'und'
    if not displays or language != display_language(display):
        # MKVToolNix derives the companion legacy or IETF code. Do not keep a
        # stale tag that would take priority over the edited language.
        for tag in ('ChapterLanguage', 'ChapLanguageIETF'):
            old = display.find(tag)
            if old is not None:
                display.remove(old)
        tag = 'ChapterLanguage' if len(language) == 3 else 'ChapLanguageIETF'
        ET.SubElement(display, tag).text = language


def validate_chapters(root, duration_ns: int | None = None):
    for i, edition in enumerate(root.findall('EditionEntry'), 1):
        ordered = edition.findtext('EditionFlagOrdered') == '1'
        previous = {}
        bounds = {edition: (0, duration_ns)}
        for number, parent, atom in chapter_rows(edition):
            try:
                start = time_ns(atom.findtext('ChapterTimeStart', ''))
                text = atom.findtext('ChapterTimeEnd')
                end = time_ns(text) if text is not None else None
                # Ordered editions may revisit earlier material or link a different file.
                low, high = bounds[parent]
                if atom.find('ChapterSegmentUID') is not None:
                    low, high = 0, None
                if start < low or (high is not None and start >= high):
                    raise ValueError(tr('The chapter starts outside the file or parent chapter.'))
                if end is not None and (end <= start or (high is not None and end > high)):
                    raise ValueError(tr('The end must follow the start and stay inside the file or parent chapter.'))
                if not ordered and start <= previous.get(parent, -1):
                    raise ValueError(tr('Chapter starts must increase within the same level.'))
                previous[parent] = start
                bounds[atom] = start, end if end is not None else high
            except ValueError as error:
                raise ValueError(tr('Edition {edition}, chapter {chapter}: {error}').format(
                    edition=i, chapter=number, error=error)) from error


def chapter_xml(root):
    if root.find('.//ChapterAtom') is None:
        return ''
    ET.indent(root)
    return ET.tostring(root, encoding='unicode', xml_declaration=True) + '\n'


def check_chapter_file(content: str, duration_ns: int, cancel) -> str:
    """Use the installed muxer's chapter parser before encoding any video."""
    if not content.strip():
        raise ValueError(tr('Invalid Matroska chapter document.'))
    xml = content.lstrip().startswith('<')
    if xml:
        root = chapter_tree(content)
        validate_chapters(root, duration_ns)
        # mkvmerge uses the XML declaration to recognize the chapter format.
        content = chapter_xml(root)
        if not content:
            raise ValueError(tr('Invalid Matroska chapter document.'))
    with TemporaryDirectory(prefix='chapter-check-') as directory:
        folder = Path(directory)
        chapters = folder / ('chapters.xml' if xml else 'chapters.txt')
        chapters.write_text(content, encoding='utf-8-sig')
        # A single short subtitle supplies the track required by mkvmerge.
        cue = folder / 'check.srt'
        cue.write_text('1\n00:00:00,000 --> 00:00:00,001\n.\n', encoding='utf-8')
        sample = folder / 'check.mks'
        result = run_command([
            require_tool_path('MKV_MERGE_PATH'), *mkvtoolnix_ui_language_arg().split(), '--quiet',
            '-o', str(sample), '--chapters', str(chapters), str(cue),
        ], capture_output=True, text=True, encoding='utf-8', errors='replace', cancel_event=cancel)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().replace(str(chapters), chapters.name)
            raise ValueError(tr('Invalid Matroska chapter document.') + ' ' + detail)
        parsed = chapter_tree(read_chapters(sample, cancel))
        validate_chapters(parsed, duration_ns)
        return chapter_xml(parsed)
