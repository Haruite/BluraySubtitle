"""User-defined formats for filenames and chapter titles."""

from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import accumulate
from string import Formatter
from unicodedata import normalize

from .disc_translation import DiscTranslation
from .i18n import translate_text
from .media_naming import MEDIA_FIELDS, MediaNaming
from .naming_text import NUMBER_FORMATS, default_label, label_example, reserved_basename, text_template


@dataclass(frozen=True)
class FilenamePreferences:
    series: str = "EP{ep} {disc} - {title}"
    series_untitled: str = "EP{ep} {folder}_BD_Vol_{vol}-{index}"
    mixed_series: str = "{disc} - {title}"
    mixed_series_untitled: str = "{folder}_BD_Vol_{vol}-{index}"
    movie: str = "{work}"
    movie_untitled: str = "{folder}"
    mixed_movie: str = movie
    mixed_movie_untitled: str = movie_untitled
    series_sp: str = "BD_Vol_{vol}_{sp}"
    series_sp_untitled: str = series_sp
    movie_sp: str = "{sp}"
    movie_sp_untitled: str = movie_sp
    mixed_series_sp: str = "{disc}_{sp}"
    mixed_series_sp_untitled: str = "{folder}_BD_Vol_{vol}_{sp}"
    mixed_movie_sp: str = "{main}_{sp}"
    mixed_movie_sp_untitled: str = mixed_movie_sp
    chapter_title: str = "{title}"
    chapter_title_untitled: str = "Chapter {index:02d}"
    gallery_image: str = "{index:02d} {title}"
    gallery_image_untitled: str = "{index:02d}"
    menu_image: str = "{index:02d} {title} {state}"
    menu_image_untitled: str = "{index:02d} {state}"
    output_folder: str = "{folder}"
    output_folder_untitled: str = output_folder
    diy_folder: str = "{folder}_DIY"
    diy_folder_untitled: str = diy_folder
    video_track: str = "{title}"
    video_track_untitled: str = ""
    audio_track: str = "{title}"
    audio_track_untitled: str = ""
    subtitle_track: str = "{title}"
    subtitle_track_untitled: str = ""
    labels: dict[str, str] = field(default_factory=dict, hash=False)
    media: MediaNaming = field(default_factory=MediaNaming)
    translation: DiscTranslation = DiscTranslation()

    @property
    def uses_media_names(self):
        return any("{" + name + "}" in template for key, template in vars(self).items()
                   if key.endswith(("series", "movie", "_sp")) for name in MEDIA_FIELDS)

    @property
    def uses_track_parameters(self):
        return any("{" + name + "}" in template for key, template in vars(self).items()
                   if "_track" in key for name in ("params", "output_codec", "chroma", "depth", "hdr",
                                                   "resolution", "fps", "objects", "rate", "channels"))

    def needs_stream_samples(self, *, extras=False):
        # Subtitle formats are known from the stream table, without inspecting a representative clip.
        suffix = ("_sp",) if extras else ("series", "movie")
        for key, template in vars(self).items():
            if key.endswith(suffix):
                fields = ("media", "video", "audio")
            elif key.startswith("video_track"):
                fields = ("params", "chroma", "depth", "hdr", "resolution", "fps")
            elif key.startswith("audio_track"):
                fields = ("params", "output_codec", "objects", "channels", "rate", "depth")
            else:
                continue
            if any("{" + name + "}" in template for name in fields):
                return True
        return False

    def validate(self) -> None:
        self.media.validate()
        self.translation.validate()
        for key, template in self.labels.items():
            label_example(key, template)
        for key, template in vars(self).items():
            if isinstance(template, str):
                filename_example(key, template, self)

    def label(self, key, **values):
        template = self.labels[key] if key in self.labels else default_label(key)
        return text_template(template, values, strip=key != "SP prefix")

    def sp_label(self, content, *, menu=False):
        if menu or content == "Interactive menu":
            return self.label("Menu")
        return self.label(content) if content else ""

    def segment_suffix(self, first, after):
        start = self.label("Chapter boundary", number=first) if first else self.label("Segment start")
        end = self.label("Chapter boundary", number=after) if after else self.label("Segment end")
        return self.label("Segment suffix", start=start, end=end)

    def track_name(self, kind, **fields):
        key = kind + "_track"
        template = getattr(self, key)
        if not all(fields.get(name) for name in _required_fields(key, template)):
            template = getattr(self, key + "_untitled")
        return text_template(template, fields)

    def directory_name(self, folder: str, task: str, *, work="", disc="") -> str:
        """A batch has one destination, so only unambiguous disc fields are usable."""
        key = "diy_folder" if task == "DIY" else "output_folder"
        template = getattr(self, key)
        fields = {"work": work, "disc": disc}
        required = {name for _, name, _, _ in Formatter().parse(template) if name in fields}
        fixed = {"folder": folder}
        if task != "DIY":
            fixed["task"] = task
        if (work or disc) and all(fields[name] for name in required):
            try:
                return _directory_name(template, **fields, **fixed)
            except ValueError:
                # Even a valid template can produce a reserved or oversized name from disc metadata.
                pass
        return _directory_name(getattr(self, key + "_untitled"), **fixed)

    def image_name(self, index: int, title: str, *, page: int | None = None, state="", pid="") -> str:
        """Each gallery or menu directory owns its own image sequence."""
        title = safe_menu_text(title)
        if page is None:
            template = self.gallery_image if title else self.gallery_image_untitled
        else:
            # A standalone menu background has a page and state but no IGS stream.
            required = _required_fields("menu_image", self.menu_image)
            available = {"title": title, "pid": pid}
            template = self.menu_image if all(available[k] for k in required) else self.menu_image_untitled
        if page is not None and state in self.labels:
            state = self.label(state)
        return _image_filename(template, index, title, page, state, pid)


def filename_fields(key: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Disc-dependent and guaranteed placeholders for this specific template."""
    kind = key.removesuffix("_untitled")
    optional = ("title", "pid") if kind == "menu_image" else ("title",)
    if kind.endswith("_track"):
        optional = ("title", "slot", "mpls")
        if kind == "audio_track":
            optional += ("role", "channels", "rate", "depth", "objects")
        elif kind == "video_track":
            optional += ("chroma", "depth", "hdr", "resolution", "fps")
        fixed = ("language", "codec", "output_codec", "params", "pid", "index")
    elif kind in ("output_folder", "diy_folder"):
        optional = ("work", "disc")
        fixed = ("folder", "task") if kind == "output_folder" else ("folder",)
    elif kind in ("chapter_title", "gallery_image"):
        fixed = ("index",)
    elif kind == "menu_image":
        fixed = ("index", "page", "state")
    elif kind.endswith("_sp"):
        optional = ("work", "disc", "title", "mpls", *MEDIA_FIELDS)
        fixed = ("sp", "number", "main", "folder", "vol", "source")
    else:
        optional = ("work", "disc", "title", *MEDIA_FIELDS)
        fixed = ("folder", "index", "vol", "mpls")
        if kind.endswith("series"):
            fixed = ("ep", *fixed)
    return (optional if key == kind else ()), fixed


def _required_fields(kind, template):
    # With no explicit disc fields, a usable menu caption selects the first format.
    optional, _ = filename_fields(kind)
    return {field for _, field, _, _ in Formatter().parse(template) if field in optional} or {"title"}


def _replace_fields(template, substitutions):
    """Migrate placeholders while preserving literal braces and number padding."""
    parts = []
    changed = False
    for literal, field, spec, conversion in Formatter().parse(template):
        parts.append(literal.replace("{", "{{").replace("}", "}}"))
        if field is None:
            continue
        if field in substitutions and not spec and conversion is None:
            parts.append(substitutions[field])
            changed = True
        else:
            parts.append("{" + field + ("!" + conversion if conversion else "") + (":" + spec if spec else "") + "}")
    return "".join(parts) if changed else template


def migrate_filename_templates(templates, settings):
    """Upgrade the original single templates and the former composite main name."""
    paired = [k for k in templates if k.endswith(("series", "movie", "_sp"))]
    for key in paired:
        fallback = key + "_untitled"
        series = key.endswith("series")
        old_default = getattr(FilenamePreferences, key) if key.endswith("_sp") else (
            "EP{ep} {name}" if key == "series" else "{name}")
        original = templates[key]
        if original == old_default:
            templates[key] = getattr(FilenamePreferences, key)
        elif key in settings and not key.endswith("_sp"):
            templates[key] = _replace_fields(original, {"name": "{disc} - {title}" if series else "{work}"})
        if fallback not in settings and (key not in settings or original == old_default):
            continue
        previous = settings.get(fallback, original)
        if previous == old_default:
            templates[fallback] = getattr(FilenamePreferences, fallback)
            continue
        substitutions = {"disc": "{folder}"}
        if not key.endswith("_sp"):
            substitutions["name"] = "{folder}_BD_Vol_{vol}-{index}" if series else "{folder}"
        if fallback not in settings:
            substitutions.update(work="{folder}", title="{sp}" if key.endswith("_sp") else "{folder}")
            if key.endswith("_sp"):
                substitutions["mpls"] = "{source}"
        templates[fallback] = _replace_fields(previous, substitutions)
    if not any(key + "_untitled" in settings for key in paired):
        for key, field in (("chapter_title_untitled", "title"), ("menu_image_untitled", "pid")):
            value = _replace_fields(templates[key], {field: ""})
            if value != templates[key]:
                templates[key] = value.strip(" -_:|·–—") or getattr(FilenamePreferences, key)


def chapter_title(template: str, index: int, title: str | None) -> str:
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
            if key == "index" and (not spec or spec in NUMBER_FORMATS):
                parts.append(format(index, spec))
            elif key == "title" and not spec and title is not None:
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
                if field not in ("vol", "ep", "index", "number", "page") or spec not in NUMBER_FORMATS:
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


def _directory_name(template: str, **values) -> str:
    try:
        name = filename_stem(template, **values)
        if name.endswith(".") or reserved_basename(name) or len(name.encode("utf-8")) > 255:
            raise ValueError
        return name
    except ValueError:
        raise ValueError(translate_text("Invalid folder name format: {template}").format(template=template)) from None


def safe_menu_text(text):
    # Disc text is a filename component. It must never supply a directory or extension.
    text = ' '.join(text.split())
    safe = ''.join(chr(ord(c) + 0xfee0) if c in '<>:"/\\|?*' else c for c in text if c.isprintable())
    # A punctuation-only title may follow an episode label containing a decimal point.
    prefix, space, last = safe.rpartition(' ')
    if not any(c.isalnum() for c in last):
        return prefix + space + last.replace('.', chr(0xff0e))
    return safe.strip(' .')


def episode_prefixes(ordinals: list[str | None], *, mixed: bool) -> list[str]:
    """An empty reading needs a number. None marks a verified unnumbered insert."""
    positions = list(accumulate(value is not None and "." not in value for value in ordinals))
    # Fill missing titles from a common numbering offset only within one series.
    offset = 0
    if not mixed and any(value and value.isdecimal() for value in ordinals):
        offsets = {int(value.partition(".")[0]) - pos for value, pos in zip(ordinals, positions) if value}
        if len(offsets) == 1:
            offset = max(0, offsets.pop())
    numbers = [value or str(i if value is None else pos + offset)
               for i, (value, pos) in enumerate(zip(ordinals, positions), 1)]
    parts = [number.partition(".") for number in numbers]
    width = max(len(str(len(numbers))), max((len(whole) for whole, _, _ in parts), default=0))
    return [whole.zfill(width) + dot + fraction for whole, dot, fraction in parts]


def _image_filename(template, index, title, page, state, pid):
    values = {"index": index}
    if title:
        values["title"] = title
    if page is not None:
        values.update(page=page, state=state)
        if pid:
            values["pid"] = pid
    if template.rstrip().lower().endswith(".png"):
        raise ValueError(translate_text("Invalid filename format: {template}").format(template=template))
    return filename_stem(template, **values) + ".png"


def filename_example(key: str, template: str, formats: FilenamePreferences | None = None) -> str:
    kind = key.removesuffix("_untitled")
    optional, fixed = filename_fields(key)
    formats = formats or FilenamePreferences()
    if kind.endswith("_track"):
        slot, codec, pid, caption = {
            "video_track": ("V1", "hevc", "1011", "Feature"),
            "audio_track": ("A2", "truehd", "1101", "Director commentary"),
            "subtitle_track": ("PG2", "pgs", "1201", "English SDH"),
        }[kind]
        track = kind.removesuffix("_track")
        fields = dict(codec=codec, output_codec=codec, channels="5.1",
                      rate="48kHz", objects="atmos", depth="p24" if track == "audio" else "p10",
                      hdr="dovi", chroma="yuv420", resolution="2160p", fps="23.976fps")
        values = dict(title=caption, language="eng", slot=slot, pid=pid, index=int(slot[-1]), mpls="00001",
                      role=formats.label("Audio commentary"), **formats.media.track(track, fields))
        try:
            return text_template(template, {name: values[name] for name in (*optional, *fixed)})
        except ValueError:
            raise ValueError(translate_text("Invalid track name format: {template}").format(template=template)) from None
    if kind in ("output_folder", "diy_folder"):
        values = dict(folder="Film.2024", work="Film", disc="Film UHD", task="Remux")
        return _directory_name(template, **{name: values[name] for name in (*optional, *fixed)})
    title = "Opening" if optional else ""
    if kind == "chapter_title":
        return chapter_title(template, 2, title or None)
    if kind == "gallery_image":
        return _image_filename(template, 2, title, None, "", "")
    if kind == "menu_image":
        state = formats.label("normal_start")
        return _image_filename(template, 2, title, 1, state, "1400" if optional else "")
    movie = "movie" in kind
    sp = formats.label("SP prefix") + "01"
    values = dict(work="Film" if movie else "Series", disc="Film UHD" if movie else "Series Vol.2",
                  folder="Film.2024" if movie else "Series.Disc2", vol="002", mpls="00001", source="00001",
                  title=title, ep="04", index="1" if movie else "001", main="Film" if movie else "Series Vol.2",
                  sp=f"{sp} Opening" if title else sp, number="01")
    values.update(formats.media.example())
    stem = filename_stem(template, **{field: values[field] for field in (*optional, *fixed)})
    if kind.endswith("_sp"):
        stem = formats.label("SP folder") + "/" + stem
    return stem + ".mkv"


@dataclass(frozen=True)
class DiscBatchNames:
    """Use checked main discs to distinguish a single work from a mixed library."""
    titles: dict[int, str]
    movies: frozenset[int]
    mixed: bool
    duplicate_titles: frozenset[tuple[str, str]]
    works: dict[int, str] = field(default_factory=dict)
    series: dict[int, str] = field(default_factory=dict)
    folders: dict[int, str] = field(default_factory=dict)

    @classmethod
    def from_volumes(cls, volumes, *, works=None, folders=None):
        titles = {}
        movies = set()
        series = {}
        for index, title, kind, identity in volumes:
            titles[index] = title
            if kind == "movie":
                movies.add(index)
            elif kind == "series":
                series[index] = identity
        works = works or {}
        folders = folders or {}
        counts = Counter(("movie", (works.get(i) or folders.get(i, "")).casefold()) for i in movies)
        counts.update(("disc", title.casefold()) for title in titles.values() if title)
        # A folder used for a missing series label must not rename an already labelled disc or its SPs.
        counts.update(("series", (titles[i] or folders.get(i, "")).casefold()) for i in series)
        return cls(titles, frozenset(movies), len(set(series.values())) + len(movies) > 1,
                   frozenset(pair for pair, count in counts.items() if count > 1), works, series, folders)

    def directory_titles(self) -> tuple[str, str]:
        """Only a single disc supplies a volume title. A multi-disc film can share a work."""
        if not self.titles:
            return "", ""
        first = next(iter(self.titles))
        work = self.works.get(first, "")
        if len(self.titles) == 1:
            return work, self.titles[first]
        names = {normalize("NFKC", self.works.get(i, "")).casefold() for i in self.titles}
        if len(names) == 1 and len(set(self.series.values())) <= 1:
            return work, ""
        return "", ""

    def _names(self, formats, key, volume, title, *, cuts=1, sp_stem="", **values):
        """Keep both suggestions so changing the OCR threshold needs no new disc reads."""
        sp = key.endswith("_sp")
        values.update(work=self.works.get(volume, ""), vol=f"{volume:03d}")
        template = getattr(formats, key)
        required = _required_fields(key, template)

        def render(pattern):
            stem = filename_stem(pattern, **values)
            # Disambiguate identical default names from different discs without
            # changing the actual value of any individual placeholder.
            if key == "mixed_movie" and pattern in ("{work}", "{folder}"):
                if ("movie", stem.casefold()) in self.duplicate_titles:
                    stem += f"_BD_Vol_{volume:03d}"
            elif key.startswith("mixed_series") and pattern == getattr(FilenamePreferences, key):
                field = "disc" if self.titles.get(volume) else "series"
                if (field, values["disc"].casefold()) in self.duplicate_titles:
                    stem += f"_BD_Vol_{volume:03d}"
            if cuts > 1 and not any(k == "index" for _, k, _, _ in Formatter().parse(pattern)):
                stem += f"_{values['index']}"
            return stem

        fallback = render(getattr(formats, key + "_untitled"))
        if all(values.get(k) for k in required - {"title"}):
            if "title" not in required:
                plain = render(template)
                if len(plain.encode("utf-8")) <= 251:
                    fallback = plain
            if title:
                values["title"] = title
                if sp:
                    values["sp"] = f"{sp_stem} {title}"
                named = render(template)
                if len(named.encode("utf-8")) <= 251:
                    return fallback, named
        return fallback, fallback

    def main_names(self, formats, volume, source, mpls, movie, episode, index, cuts, title, *, media=None,
                   unnumbered=False):
        key = ("mixed_" if self.mixed else "") + ("movie" if movie else "series")
        values = dict(index=index) if movie else dict(index=f"{index:03d}", ep=episode)
        folder = self.folders.get(volume) or source
        disc = self.titles.get(volume, source)
        # Only the built-in episode formats can substitute the folder for a missing volume label.
        if not movie and getattr(formats, key) == getattr(FilenamePreferences, key):
            disc = disc or folder
            if unnumbered and not self.mixed:
                formats = replace(formats, series=FilenamePreferences.mixed_series)
        fallback, named = self._names(
            formats, key, volume, title, cuts=cuts if movie else 1, mpls=mpls,
            disc=disc, folder=folder, **values, **(media or {}),
        )
        return fallback + ".mkv", named + ".mkv"

    def sp_names(self, formats, volume, main, mpls, number, stem, fallback_title, title, *, media=None):
        key = ("mixed_" if self.mixed else "") + ("movie_sp" if volume in self.movies else "series_sp")
        disc = self.titles.get(volume, "")
        folder = self.folders.get(volume) or f"BD_Vol_{volume:03d}"
        base = f"{stem} {fallback_title}" if fallback_title else stem
        return self._names(formats, key, volume, title, sp_stem=stem, sp=base, disc=disc, folder=folder,
                           main=main or disc or folder, mpls=mpls, source=mpls or stem, number=number,
                           **(media or {}))
