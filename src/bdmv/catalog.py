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
    details: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Catalog:
    labels: tuple[DiscLabel, ...] = ()
    chapters: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    organization: str = ""
    disc_id: str = ""

    def titles(self, preferred):
        result = {}
        for label in sorted(self.labels, key=lambda x: (x.language != preferred, x.language != "eng")):
            for number, name in label.titles:
                if not re.fullmatch(r"(?:title[ #_-]*\d+|first[ _]?playback|top[ _]?menu)", name, re.I):
                    result.setdefault(number, name)
        return result


def _xml(folder, suffix):
    if disc_files.isdir(folder):
        entries = set(disc_files.listdir(folder))
        for filename in sorted(entries, key=str.casefold):
            logical = filename
            if not filename.lower().endswith(".xml"):
                logical = filename.removesuffix(suffix)
                if not logical.lower().endswith(".xml") or logical in entries:
                    continue
            try:
                path = folder / filename
                if logical != filename and not disc_files.image_path(path) and path.is_symlink():
                    continue
                if disc_files.getsize(path) <= 2 * 1024 * 1024:
                    yield logical, ET.fromstring(disc_files.read_bytes(path))
            except (OSError, ET.ParseError, LookupError, ValueError):
                continue


def _number(value):
    return int(value) if value and len(value) <= 5 and value.isdecimal() else 0


_TITLE_FIELDS = {
    "organization": "Organization", "producer": "Producer", "execProducer": "Executive producer",
    "performer": "Performer", "actor": "Actor", "editor": "Editor", "titleType": "Title type",
    "contentType": "Content type", "aspectRatio": "Aspect ratio", "runTime": "Declared runtime",
}


def _title_details(xml):
    # An authoring template can repeat the same credits for every navigation entry.
    sections = xml.findall(".//{*}titleinfo")
    main = [s for s in sections if s.find("{*}title[@repTitle='true']") is not None]
    for section in main or sections:
        for item in section.iter():
            key = item.tag.rsplit("}", 1)[-1]
            value = (item.text or "").strip()
            if key in _TITLE_FIELDS and value.strip("_- ") and len(value) <= 256:
                yield _TITLE_FIELDS[key], value


def _identifiers(bdmv):
    try:
        with disc_files.open_binary(bdmv.parent / "CERTIFICATE" / "id.bdmv") as stream:
            raw = stream.read(60)
        if len(raw) == 60 and raw.startswith(b"BDID"):
            return tuple(part.hex().upper() if any(part) else "" for part in (raw[40:44], raw[44:60]))
    except OSError:
        pass
    return "", ""


def read_catalog(bdmv, suffix=""):
    labels = []
    chapters = []
    for filename, xml in _xml(bdmv / "META" / "DL", suffix):
        name = xml.findtext(".//{*}title/{*}name") or xml.findtext(".//{*}name") or ""
        lang = language(xml.findtext(".//{*}language") or Path(filename).stem.rsplit("_", 1)[-1])
        images = tuple(Path(n.get("href", "")).name.casefold() for n in xml.findall(".//{*}thumbnail"))
        titles = tuple((int(n.get("titleNumber")), n.text.strip()) for n in xml.findall(
            ".//{*}tableOfContents/{*}titleName") if (n.text or "").strip() and
            re.fullmatch(r"[0-9]{1,5}", n.get("titleNumber", "")))
        labels.append(DiscLabel(filename, lang, name, (xml.findtext(".//{*}title/{*}alternative") or "").strip(),
                                _number(xml.findtext(".//{*}title/{*}setNumber")),
                                _number(xml.findtext(".//{*}title/{*}numSets")), images, titles,
                                tuple(dict.fromkeys(_title_details(xml)))))
    for filename, xml in _xml(bdmv / "META" / "TN", suffix):
        if match := re.fullmatch(r"tnmt_([a-z]{3})_([0-9]{5})\.xml", filename, re.I):
            names = tuple((n.text or "").strip() for section in xml.iter()
                          if section.tag.rsplit("}", 1)[-1] == "chapters" for n in section.findall("{*}name"))
            if names:
                chapters.append((match[2], language(match[1]), names))
    return Catalog(tuple(labels), tuple(chapters), *_identifiers(bdmv))
