"""Localized disc, title and playlist metadata independent of menu images."""
from dataclasses import dataclass
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from src.core import disc_files
from src.core.media_language import normalize_track_language


def language(code):
    key = code.strip().lower().split("_")[0]
    return normalize_track_language({"english": "eng", "chinese": "zho", "japanese": "jpn"}.get(key, key))


@dataclass(frozen=True)
class DiscLabel:
    filename: str
    language: str
    name: str
    alternative: str
    volume: int
    volumes: int
    thumbnails: tuple[str, ...]
    titles: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class Catalog:
    labels: tuple[DiscLabel, ...] = ()
    chapters: tuple[tuple[str, str, tuple[str, ...]], ...] = ()

    def titles(self, preferred):
        result = {}
        for label in sorted(self.labels, key=lambda x: (x.language != preferred, x.language != "eng")):
            for number, name in label.titles:
                if not re.fullmatch(r"(?:title[ #_-]*\d+|first[ _]?playback|top[ _]?menu)", name, re.I):
                    result.setdefault(number, name)
        return result


def _xml(folder):
    if disc_files.isdir(folder):
        for filename in sorted(disc_files.listdir(folder), key=str.casefold):
            if not filename.lower().endswith(".xml"):
                continue
            try:
                path = folder / filename
                if disc_files.getsize(path) <= 2 * 1024 * 1024:
                    yield filename, ET.fromstring(disc_files.read_bytes(path))
            except (OSError, ET.ParseError, LookupError, ValueError):
                continue


def _number(value):
    return int(value) if value and len(value) <= 5 and value.isdecimal() else 0


def read_catalog(bdmv):
    labels = []
    chapters = []
    for filename, xml in _xml(bdmv / "META" / "DL"):
        name = xml.findtext(".//{*}title/{*}name") or xml.findtext(".//{*}name") or ""
        lang = language(xml.findtext(".//{*}language") or Path(filename).stem.rsplit("_", 1)[-1])
        images = tuple(Path(n.get("href", "")).name.casefold() for n in xml.findall(".//{*}thumbnail"))
        titles = tuple((int(n.get("titleNumber")), n.text.strip()) for n in xml.findall(
            ".//{*}tableOfContents/{*}titleName") if (n.text or "").strip() and
            re.fullmatch(r"[0-9]{1,5}", n.get("titleNumber", "")))
        labels.append(DiscLabel(filename, lang, name, (xml.findtext(".//{*}title/{*}alternative") or "").strip(),
                                _number(xml.findtext(".//{*}title/{*}setNumber")),
                                _number(xml.findtext(".//{*}title/{*}numSets")), images, titles))
    for filename, xml in _xml(bdmv / "META" / "TN"):
        if match := re.fullmatch(r"tnmt_([a-z]{3})_([0-9]{5})\.xml", filename, re.I):
            names = tuple((n.text or "").strip() for section in xml.iter()
                          if section.tag.rsplit("}", 1)[-1] == "chapters" for n in section.findall("{*}name"))
            if names:
                chapters.append((match[2], language(match[1]), names))
    return Catalog(tuple(labels), tuple(chapters))
