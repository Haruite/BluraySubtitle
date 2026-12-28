"""Localized volume titles and cover art shared by scanning and mux planning."""
from dataclasses import dataclass
from io import BytesIO
import locale
from pathlib import Path
import re

from PIL import Image

from src.core import disc_files
from .catalog import language as _lang, read_catalog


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
    # A folder-derived display title may have a separate, possibly empty, on-disc label.
    disc_label: str | None = None

    @property
    def disc_text(self):
        return self.text if self.disc_label is None else self.disc_label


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


def folder_name(root):
    """The source name as displayed in filenames, without the ISO extension."""
    path = Path(root)
    return path.stem if path.suffix.lower() == ".iso" else path.name


def volume_title(text):
    text = " ".join(text.split())
    if text and not text.strip(". "):
        text = text.replace(".", "．")
    return text.translate(str.maketrans('?*<>:"/\\|', "？★《》：'／＼￨"))


def _generic(name):
    return bool(re.fullmatch(r"(?:bd(?:mv|[\s_-]?(?:rom|video))?|blu[\s-]?ray|dis[ck]|vol\.?)"
                             r"(?:[\s_-]*\d+)?", name, re.I))


_CATALOG_NUMBER = re.compile(r"[A-Z]{2,6}[-_]?\d{3,}(?:[~-]\d+|_\d{1,3}|\(.*\))?", re.I)


def _release_name(name):
    # Release folders can have a plain title between tags, or use tags for every field.
    plain = re.sub(r"\[[^][]+\]", " ", name).strip()
    if plain:
        return plain
    labels = [s for s in re.findall(r"\[([^][]+)\]", name)
              if not _generic(s) and not _CATALOG_NUMBER.fullmatch(s) and not re.fullmatch(
                  r"\d{6,8}|\d{3,4}[pi]|[A-Z]{2,6}-\d+(?:[~-]\d+)?|JP|JPN|USA|EAC|XLD|ALBUM|SINGLE|EP|"
                  r".*(?:LPCM|FLAC|BDMV|[-_]RAWS|@).*", s, re.I)]
    return " - ".join(labels)


def _directory_title(root, disc_label):
    name = root.stem if disc_files.is_image(root) else root.name
    if _generic(name) or (disc_label and _CATALOG_NUMBER.fullmatch(name)):
        for parent in root.parents:
            if not parent.name or parent.name.lower() in ("movies", "downloads"):
                break
            if _generic(parent.name) or _CATALOG_NUMBER.fullmatch(parent.name):
                continue
            base = _release_name(parent.name)
            if not base:
                continue
            label = disc_label or name
            name = f"{base} {label}" if any(c.isdigit() for c in label) else base
            break
    return volume_title(name)


def _disc_identifier(text):
    if not text or _generic(text) or _CATALOG_NUMBER.fullmatch(text):
        return True
    return bool(re.fullmatch(
        r"(?:special|bonus|extras?|movie)\s*dis[ck]|disc\s*\d+\s*(?:-\s*BD.*|\[Blu-ray\])|"
        r"[a-z]{2,6}_(?:tokuten_)?bd_\d+|[a-z]{2,6} \d{3,}-\d+|music[ _-]video|"
        r".+_\d{8}_bd_.+", text, re.I))


def work_label(title, root):
    """Use a descriptive release folder when the disc only supplies an identifier."""
    folder = Path(root)
    name = folder_name(folder)
    text = volume_title(title)
    # Short catalog IDs are ambiguous unless the enclosing box lists the same prefix.
    if re.fullmatch(r"[A-Z]{2,6}-\d{1,2}", text) and f"[{text.split('-')[0]}-" in folder.parent.name:
        text = name = ""
    if not _disc_identifier(text) and not (text.startswith("[") and text == volume_title(name)):
        return re.sub(r"(?: - | )[A-Z]{2,6}-\d{3,}(?:[~\uff5e-]\d+)?(?: BDMV)?$", "", text)
    for candidate in (name, *(parent.name for parent in folder.parents)):
        if candidate.lower() in ("movies", "downloads"):
            break
        if _disc_identifier(candidate):
            continue
        # Some releases list the same title in several languages as consecutive tags.
        labels = re.findall(r"\[([^][]+)\]", candidate)
        if len(labels) >= 2 and len(set(labels[0].split()).intersection(labels[1].split())) > 1:
            return volume_title(labels[0])
        label = _release_name(candidate)
        if not _disc_identifier(label):
            return volume_title(label)
    return ""


def feature_language(playlists):
    """Choose the title language from the already parsed primary audio track."""
    return next((t.stream.language for playlist in playlists if playlist for item in playlist.items for t in item.tracks
                 if t.slot == "A1" and t.stream.language not in ("", "und")), "")


def feature_metadata(root, playlist, catalog, *, artwork):
    language = feature_language((playlist,))
    return read_metadata(root, language, artwork=artwork, catalog=catalog)


def read_metadata(root, audio_language="", *, artwork=True, catalog=None):
    root = Path(root)
    folder = root / "BDMV" / "META" / "DL"
    files = sorted(disc_files.listdir(folder), key=str.casefold) if artwork and disc_files.isdir(folder) else []
    entries = []
    referenced = set()
    disc_label = ""
    for label in (catalog or read_catalog(root / "BDMV")).labels:
        referenced.update(label.thumbnails)
        for value in dict.fromkeys((label.name, label.alternative)):
            text = volume_title(value)
            if _generic(text):
                if any(c.isdigit() for c in text):
                    disc_label = text
            elif text:
                entries.append(Title(text, label.filename, label.language, label.thumbnails))
    try:
        system = _lang(locale.getlocale()[0] or "")
    except (ValueError, locale.Error):
        system = ""
    order = [code for code in (_lang(audio_language), system, "eng") if code and code != "und"]
    entries.sort(key=lambda t: order.index(t.language) if t.language in order else len(order))
    volume = entries[0].text if entries else disc_label
    entries.append(Title(_directory_title(root, disc_label), root.name, disc_label=volume))
    # Keep the literal folder or ISO name available even when the inferred title includes a parent.
    literal = volume_title(root.stem if disc_files.is_image(root) else root.name)
    if entries[-1].text != literal:
        entries.append(Title(literal, root.name, disc_label=volume))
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
