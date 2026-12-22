"""Localized volume titles and cover art shared by scanning and mux planning."""
from dataclasses import dataclass
from io import BytesIO
import locale
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from PIL import Image

from src.core import disc_files
from src.core.media_language import normalize_track_language


@dataclass(frozen=True)
class Cover:
    path: str
    size: tuple[int, int]
    format: str
    preview: bytes
    signature: tuple[int, int]
    from_disc: bool = False


@dataclass(frozen=True)
class Title:
    text: str
    source: str
    language: str = ""
    thumbnails: tuple[str, ...] = ()


@dataclass(frozen=True)
class DiscMetadata:
    titles: tuple[Title, ...]
    covers: tuple[Cover, ...] = ()

    def preferred(self, language="auto", source="auto"):
        if source == "folder":
            return self.titles[-1]
        return next((t for t in self.titles if t.language == language), self.titles[0])

    def artwork(self, title, source="auto"):
        if source == "none":
            return None
        external = next((image for image in self.covers if not image.from_disc), None)
        if source == "external" and external:
            return external
        disc = [image for image in self.covers if image.from_disc]
        for image in disc:
            if Path(image.path).name.casefold() in title.thumbnails:
                return image
        if disc:
            return disc[0]
        return None if source == "disc" else external


def read_cover(path, *, from_disc=False):
    """Decode once to reject broken images and keep a small preview for the GUI."""
    try:
        with disc_files.open_binary(path) as stream, Image.open(stream) as image:
            if image.format not in ("PNG", "JPEG") or image.width * image.height > 32_000_000:
                return None
            size = image.size
            image.thumbnail((480, 270))
            preview = BytesIO()
            image.convert("RGBA").save(preview, "PNG")
            return Cover(str(path), size, image.format, preview.getvalue(), disc_files.signature(path), from_disc)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def volume_title(text):
    text = " ".join(text.split())
    if text and not text.strip(". "):
        text = text.replace(".", "．")
    return text.translate(str.maketrans('?*<>:"/\\|', "？★《》：'／＼￨"))


def _generic(name):
    return bool(re.fullmatch(r"(?:bd(?:mv|[\s_-]?(?:rom|video))?|blu[\s-]?ray|dis[ck]|vol\.?)"
                             r"(?:[\s_-]*\d+)?", name, re.I))


def _directory_title(root, disc_label):
    name = root.stem if disc_files.is_image(root) else root.name
    catalog = re.compile(r"[A-Z]{2,6}[-_]?\d{3,}(?:[~-]\d+|\(.*\))?", re.I)
    if _generic(name) or (disc_label and catalog.fullmatch(name)):
        for parent in root.parents:
            if not parent.name or parent.name.lower() in ("movies", "downloads"):
                break
            if _generic(parent.name) or catalog.fullmatch(parent.name):
                continue
            # Release folders can have a plain title between tags, or use tags for every field.
            plain = re.sub(r"\[[^][]+\]", " ", parent.name).strip()
            parts = re.findall(r"\[([^][]+)\]", parent.name)
            labels = [s for s in parts if not _generic(s) and not catalog.fullmatch(s) and not re.fullmatch(
                r"\d{6,8}|\d{3,4}[pi]|[A-Z]{2,6}-\d+(?:[~-]\d+)?|JP|JPN|USA|EAC|XLD|ALBUM|SINGLE|"
                r".*(?:LPCM|FLAC|BDMV|[-_]RAWS|@).*", s, re.I)]
            base = plain or " - ".join(labels)
            if not base:
                continue
            label = disc_label or name
            name = f"{base} {label}" if any(c.isdigit() for c in label) else base
            break
    return volume_title(name)


def _lang(code):
    key = code.strip().lower().split("_")[0]
    return normalize_track_language({"english": "eng", "chinese": "zho", "japanese": "jpn"}.get(key, key))


def read_metadata(root, audio_language="", *, artwork=True):
    root = Path(root)
    folder = root / "BDMV" / "META" / "DL"
    files = sorted(disc_files.listdir(folder), key=str.casefold) if disc_files.isdir(folder) else []
    entries = []
    referenced = set()
    disc_label = ""
    for name in files:
        if not name.lower().endswith(".xml"):
            continue
        try:
            xml = ET.fromstring(disc_files.read_bytes(folder / name))
        except (OSError, ET.ParseError, LookupError, ValueError):
            continue
        text = volume_title(xml.findtext(".//{*}title/{*}name") or xml.findtext(".//{*}name") or "")
        language = _lang(xml.findtext(".//{*}language") or Path(name).stem.rsplit("_", 1)[-1])
        # Only match files in META/DL. A disc must never supply an arbitrary host path.
        names = tuple(Path(node.get("href", "")).name.casefold() for node in xml.findall(".//{*}thumbnail"))
        referenced.update(names)
        if _generic(text):
            if any(c.isdigit() for c in text):
                disc_label = text
        elif text:
            entries.append(Title(text, name, language, names))
    try:
        system = _lang(locale.getlocale()[0] or "")
    except (ValueError, locale.Error):
        system = ""
    order = [code for code in (_lang(audio_language), system, "eng") if code and code != "und"]
    entries.sort(key=lambda t: order.index(t.language) if t.language in order else len(order))
    entries.append(Title(_directory_title(root, disc_label), root.name))
    # Keep the literal folder or ISO name available even when the inferred title includes a parent.
    literal = volume_title(root.stem if disc_files.is_image(root) else root.name)
    if entries[-1].text != literal:
        entries.append(Title(literal, root.name))
    covers = []
    if artwork:
        paths = [folder / f for f in files if f.lower().endswith((".jpg", ".jpeg", ".png"))]
        if disc_files.is_image(root):
            paths.extend(root.with_suffix(ext) for ext in (".jpg", ".jpeg", ".png"))
        elif root.is_dir():
            paths.extend(path for path in sorted(root.iterdir()) if path.stem.lower() in ("cover", "folder")
                         and path.suffix.lower() in (".jpg", ".jpeg", ".png"))
        for path in paths:
            if disc_files.isfile(path) and (cover := read_cover(path, from_disc=path.parent == folder)):
                covers.append(cover)

        def rank(cover):
            path = Path(cover.path)
            w, h = cover.size
            return (cover.from_disc, cover.from_disc and path.name.casefold() in referenced, w * h)

        covers.sort(key=rank, reverse=True)
    return DiscMetadata(tuple(entries), tuple(covers))
