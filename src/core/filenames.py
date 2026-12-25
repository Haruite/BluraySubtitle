"""User-defined formats for filenames and chapter titles."""

from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import accumulate
from string import Formatter
from unicodedata import normalize

from .i18n import translate_text


@dataclass(frozen=True)
class FilenamePreferences:
    series: str = "EP{ep} {name}"
    mixed_series: str = "{name}"
    movie: str = "{name}"
    mixed_movie: str = "{name}"
    series_sp: str = "BD_Vol_{vol}_{sp}"
    movie_sp: str = "{sp}"
    mixed_series_sp: str = "{disc}_{sp}"
    mixed_movie_sp: str = "{main}_{sp}"
    chapter_title: str = "{title}"
    chapter_title_untitled: str = "Chapter {index:02d}"
    gallery_image: str = "{index:02d} {title}"
    gallery_image_untitled: str = "{index:02d}"
    menu_image: str = "{index:02d} {title} {state}"
    menu_image_untitled: str = "{index:02d} {state}"

    def validate(self) -> None:
        for key, template in vars(self).items():
            filename_example(key, template)

    def image_name(self, index: int, title: str, *, page: int | None = None, state="", pid="") -> str:
        """Each gallery or menu directory owns its own image sequence."""
        title = safe_menu_text(title)
        if page is None:
            template = self.gallery_image if title else self.gallery_image_untitled
        else:
            template = self.menu_image if title else self.menu_image_untitled
        return _image_filename(template, index, title, page, state, pid)


_NUMBER_FORMATS = ("d", "01d", "02d", "03d", "04d", "05d", "06d")


def chapter_title(template: str, index: int, title: str) -> str:
    """Keep original punctuation and format only the per-output number and recognized text."""
    try:
        if not template.strip() or any(ord(c) < 32 for c in template):
            raise ValueError
        parts = []
        missing = False
        for literal, key, spec, conversion in Formatter().parse(template):
            parts.append(literal)
            if key is None:
                continue
            if conversion is not None:
                raise ValueError
            if key == "index" and (not spec or spec in _NUMBER_FORMATS):
                parts.append(format(index, spec))
            elif key == "title" and not spec:
                parts.append(title)
                missing = not title
            else:
                raise ValueError
        text = "".join(parts).strip()
        if missing:
            text = text.strip(" -_:|·–—")
        return text or f"Chapter {index:02d}"
    except ValueError:
        raise ValueError(translate_text("Invalid chapter title format: {template}").format(template=template)) from None


@dataclass(frozen=True)
class ChapterNames:
    """Source-indexed titles and optional chapter positions in playlist ticks."""
    template: str
    recognized: dict[int, str]
    edits: dict[int, str] = field(default_factory=dict)
    untitled_template: str = ""
    times: dict[int, int] = field(default_factory=dict)
    blank_end: tuple[int, int] | None = None

    def for_timing(self):
        """Keep edited and recognized titles independent of the output naming templates."""
        return replace(self, template="{title}", untitled_template="{index}")

    def resolve(self, source: int, index: int) -> str:
        if source in self.edits:
            return self.edits[source]
        title = self.recognized.get(source, "")
        template = self.template if title else self.untitled_template or self.template
        return chapter_title(template, index, title)


def filename_stem(template: str, **values) -> str:
    """Only substitute named fields, never Python attribute lookups or arbitrary format specs."""
    try:
        parts = []
        for literal, field, spec, conversion in Formatter().parse(template):
            parts.append(literal)
            if field is None:
                continue
            if conversion or field not in values:
                raise ValueError
            value = str(values[field])
            if spec:
                if field not in ("vol", "ep", "index", "number", "page") or spec not in _NUMBER_FORMATS:
                    raise ValueError
                whole, dot, fraction = value.partition(".") if field == "ep" else (value, "", "")
                value = format(int(whole), spec) + dot + fraction
            # A manually edited main filename can still be incomplete while SP names update.
            parts.append("".join(chr(ord(c) + 0xfee0) if c in '<>:"/\\|?*' else c
                                 for c in value if ord(c) >= 32))
        stem = "".join(parts).strip()
        if (not stem.strip(" .") or template.lower().endswith(".mkv")
                or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in stem)):
            raise ValueError
        return stem
    except ValueError:
        raise ValueError(translate_text("Invalid filename format: {template}").format(template=template)) from None


def safe_menu_text(text):
    # Disc text is a filename component. It must never supply a directory or extension.
    text = ' '.join(text.split())
    safe = ''.join(chr(ord(c) + 0xfee0) if c in '<>:"/\\|?*' else c for c in text if c.isprintable())
    # A punctuation-only title may follow an episode label containing a decimal point.
    prefix, space, last = safe.rpartition(' ')
    if not any(c.isalnum() for c in last):
        return prefix + space + last.replace('.', chr(0xff0e))
    return safe.strip(' .')


def episode_prefixes(ordinals: list[str], *, mixed: bool) -> list[str]:
    """Use printed episode numbers, counting fractional inserts outside the regular sequence."""
    positions = list(accumulate("." not in value for value in ordinals))
    # Fill missing titles from a common numbering offset only within one series.
    offset = 0
    if not mixed and any(value.isdecimal() for value in ordinals):
        offsets = {int(value.partition(".")[0]) - pos for value, pos in zip(ordinals, positions) if value}
        if len(offsets) == 1:
            offset = max(0, offsets.pop())
    numbers = [value or str(pos + offset) for value, pos in zip(ordinals, positions)]
    parts = [number.partition(".") for number in numbers]
    width = max(len(str(len(numbers))), max((len(whole) for whole, _, _ in parts), default=0))
    return [whole.zfill(width) + dot + fraction for whole, dot, fraction in parts]


def _image_filename(template, index, title, page, state, pid):
    values = {"index": index}
    if title:
        values["title"] = title
    if page is not None:
        values.update(page=page, state=state, pid=pid)
    if template.rstrip().lower().endswith(".png"):
        raise ValueError(translate_text("Invalid filename format: {template}").format(template=template))
    return filename_stem(template, **values) + ".png"


def filename_example(key: str, template: str) -> str:
    kind = key.removesuffix("_untitled")
    title = "Opening" if key == kind else ""
    if kind == "chapter_title":
        return chapter_title(template, 2, title)
    if kind == "gallery_image":
        return _image_filename(template, 2, title, None, "", "")
    if kind == "menu_image":
        return _image_filename(template, 2, title, 1, "normal_start", "1400")
    movie = "movie" in key
    values = dict(disc="Film" if movie else "Series Vol.2", vol="002", mpls="00001", title="Opening")
    if key.endswith("_sp"):
        values.update(main="Film" if movie else values["disc"], sp="SP01 Opening", number="01")
    elif movie:
        values.update(name="Film", index="1")
    else:
        values.update(name="Series Vol.2 - Opening", ep="04", index="001")
    return ("SPs/" if key.endswith("_sp") else "") + filename_stem(template, **values) + ".mkv"


@dataclass(frozen=True)
class DiscBatchNames:
    """Use checked main discs to distinguish a single work from a mixed library."""
    titles: dict[int, str]
    movies: frozenset[int]
    mixed: bool
    duplicate_titles: frozenset[str]

    @classmethod
    def from_volumes(cls, volumes):
        titles = {}
        movies = set()
        series = set()
        for index, title, kind, identity in volumes:
            titles[index] = title
            if kind == "movie":
                movies.add(index)
            elif kind == "series":
                series.add(identity)
        counts = Counter(title.casefold() for title in titles.values())
        return cls(titles, frozenset(movies), len(series) + len(movies) > 1,
                   frozenset(title for title, count in counts.items() if count > 1))

    def volume_name(self, index, fallback):
        title = self.titles.get(index, fallback)
        if self.mixed and title.casefold() in self.duplicate_titles:
            return f"{title}_BD_Vol_{index:03d}"
        return title

    def main_names(self, formats, volume, disc, mpls, movie, episode, index, cuts, title):
        if movie:
            template = formats.mixed_movie if self.mixed else formats.movie
            base = self.volume_name(volume, disc)
            if cuts > 1:
                base += f"_{index}"
            values = dict(index=index)
        else:
            template = formats.mixed_series if self.mixed else formats.series
            base = f"{disc}_BD_Vol_{volume:03d}-{index:03d}"
            values = dict(ep=episode, index=f"{index:03d}")
        values.update(disc=disc, vol=f"{volume:03d}", mpls=mpls)
        fallback = filename_stem(template, name=base, title=base, **values) + ".mkv"
        if not title:
            return fallback, fallback
        stem = base if movie else disc
        # A volume name can already contain its only episode's subtitle after a slash.
        if title != disc and normalize("NFKC", disc).rpartition("/")[-1].strip() != normalize("NFKC", title):
            stem = f"{stem} - {title}" if stem else title
        named = filename_stem(template, name=stem, title=title, **values) + ".mkv"
        return fallback, named if len(named.encode("utf-8")) <= 255 else fallback

    def sp_names(self, formats, volume, main, mpls, number, stem, fallback_title, title):
        disc = self.volume_name(volume, f"BD_Vol_{volume:03d}")
        if volume in self.movies:
            template = formats.mixed_movie_sp if self.mixed else formats.movie_sp
        else:
            template = formats.mixed_series_sp if self.mixed else formats.series_sp

        def render(caption):
            return filename_stem(template, disc=disc, vol=f"{volume:03d}", main=main or disc, mpls=mpls,
                                 number=number, sp=f"{stem} {caption}" if caption else stem, title=caption or stem)

        fallback = render(fallback_title)
        named = render(title) if title else fallback
        return fallback, named if len(named.encode("utf-8")) <= 251 else fallback
