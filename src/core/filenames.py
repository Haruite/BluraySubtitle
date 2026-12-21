"""Filename stems for main outputs and standalone bonus features."""

from collections import Counter
from dataclasses import dataclass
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

    def validate(self) -> None:
        for key, template in vars(self).items():
            filename_example(key, template)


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
                if field not in ("vol", "ep", "index", "number") or spec not in (
                        "d", "01d", "02d", "03d", "04d", "05d", "06d"):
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


def episode_prefixes(ordinals: list[str], *, mixed: bool) -> list[str]:
    """Count regular outputs in playback order and keep unique fractional inserts."""
    counts = Counter(ordinals)
    inserts = {i: value for i, value in enumerate(ordinals) if "." in value and counts[value] == 1}
    # Shift the starting number only if printed ordinals agree on the same
    # offset throughout the selection, including at least one regular episode.
    positions = list(accumulate(i not in inserts for i in range(len(ordinals))))
    offset = 0
    if inserts and not mixed and any(value.isdecimal() for value in ordinals):
        offsets = {int(value.partition(".")[0]) - pos for value, pos in zip(ordinals, positions) if value}
        if len(offsets) == 1:
            offset = max(0, offsets.pop())
    width = len(str(max(len(ordinals), offset + len(ordinals) - len(inserts))))
    numbers = []
    for i, pos in enumerate(positions):
        whole, dot, fraction = inserts.get(i, str(pos + offset)).partition(".")
        numbers.append(whole.zfill(width) + dot + fraction)
    return numbers


def filename_example(key: str, template: str) -> str:
    movie = "movie" in key
    values = dict(disc="Film" if movie else "Series Vol.2", vol="002", mpls="00001", title="Opening")
    if key.endswith("_sp"):
        values.update(main="Film" if movie else values["disc"], sp="SP01 Opening", number="01")
    elif movie:
        values.update(name="Film", index="1")
    else:
        values.update(name="Series Vol.2 - Opening", ep="04", index="001")
    return filename_stem(template, **values)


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
