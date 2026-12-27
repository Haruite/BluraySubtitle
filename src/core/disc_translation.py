"""Translate only authored Blu-ray text, independently of filename templates and stream selection."""

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re

from .i18n import translate_text
from .romaji import romanizer
from .translation import LANGUAGES, TranslationRequest, translate_groups
from .translation_download import check_cancel


@dataclass(frozen=True)
class DiscTranslation:
    enabled: bool = False
    romaji: bool = False
    source: str = "auto"
    target: str = "zh"
    disc: bool = True
    titles: bool = True
    tracks: bool = True
    chapters: bool = True
    images: bool = True
    readings: str = ""

    @property
    def active(self):
        return self.enabled or self.romaji

    def overrides(self):
        pairs = {}
        for number, line in enumerate(self.readings.splitlines(), 1):
            if not line.strip():
                continue
            key, _, value = line.partition("=")
            if not key.strip() or not value.strip() or key.strip() in pairs:
                raise ValueError(translate_text("Check romaji correction on line {line}. Use a unique name=reading.").format(
                    line=number))
            pairs[key.strip()] = value.strip()
        return pairs

    def validate(self):
        self.overrides()
        if self.source not in ("auto", *LANGUAGES) or self.target not in LANGUAGES:
            raise ValueError(translate_text("Unsupported disc text language."))


_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\uff66-\uff9d]")
_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f]")


@lru_cache(maxsize=128)
def language_hint(language):
    if not language or language in ("und", "auto"):
        return ""
    if language in LANGUAGES:
        return language
    import pycountry
    label = pycountry.languages.get(alpha_3=language) or pycountry.languages.get(bibliographic=language)
    code = getattr(label, "alpha_2", "")
    return code if code in LANGUAGES else ""


def text_language(text, source, hint=""):
    """Use script evidence first. Han alone cannot distinguish Japanese and Chinese."""
    if _KANA.search(text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if _HAN.search(text):
        if source != "auto":
            return source
        return hint if hint in ("ja", "zh", "zh-tw", "zh-hk", "zt") else "zh"
    if source != "auto":
        return source
    if re.search(r"[\u0400-\u04ff]", text):
        return hint if hint in ("bg", "ru", "uk") else "ru"
    if _LATIN.search(text):
        return hint if hint and hint not in ("zh", "zh-tw", "zh-hk", "zt", "ja", "ko") else "en"
    return hint


def _romanize(converter, text, *, continuation=False):
    # Leave embedded technical tokens, punctuation, episode numbers and Latin names intact.
    def convert(match):
        value = match[0]
        return converter.romaji(value, title=True, capitalize=not continuation or match.start() > 0) or value

    return re.sub(r"[\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff\uff66-\uff9f"
                  r"\u3400-\u9fff\uf900-\ufaff\u3005\u3006\u3007]+", convert, text)


class DiscTextBatch:
    """A single worker takes plain text snapshots and shares results across all volumes and fields."""

    def __init__(self, settings: DiscTranslation, directory: Path):
        self.settings = settings
        self.directory = directory
        self.pending = defaultdict(dict)
        self.results = defaultdict(dict)
        self.cache = {}
        self.corrections = settings.overrides() if settings.romaji else {}
        self.pattern = None
        if self.corrections:
            keys = sorted(self.corrections, key=len, reverse=True)
            self.pattern = re.compile("(" + "|".join(map(re.escape, keys)) + ")")

    def add(self, volume, field, value, language=""):
        options = self.settings
        if not options.active or not getattr(options, field) or not value or not value.strip():
            return
        text = value.strip()
        if not any(c.isalpha() for c in text):
            return
        source = text_language(text, options.source, language_hint(language))
        corrected = options.source == "auto" and self.pattern and self.pattern.search(text)
        if options.romaji and (source == "ja" or corrected):
            if text in self.corrections:
                self.results[volume][field, value] = self.corrections[text]
                return
            if not (_KANA.search(text) or _HAN.search(text)):
                return
            route = "romaji"
        elif options.enabled and source and source != options.target:
            route = source
        else:
            return
        key = (route, text)
        if key in self.cache:
            self.results[volume][field, value] = self.cache[key]
        else:
            self.pending[route].setdefault(text, []).append((volume, field, value))

    def _reading(self, converter, text):
        if not self.pattern:
            return _romanize(converter, text)
        pieces = []
        for index, part in enumerate(self.pattern.split(text)):
            if not part:
                continue
            join = bool(pieces and pieces[-1][-1].isalnum() and part[0].isalnum())
            value = self.corrections[part] if index % 2 else _romanize(converter, part, continuation=join)
            if join and value[0].isalnum():
                pieces.append(" ")
            pieces.append(value)
        return "".join(pieces)

    def translate(self, progress, cancelled, *, models=None):
        for route in sorted(self.pending, key=lambda code: code != "romaji"):
            check_cancel(cancelled)
            inputs = self.pending[route]
            if route == "romaji":
                converter = romanizer(self.directory, progress, cancelled)
                outputs = []
                label = translate_text("Converting Japanese to romaji…")
                for i, text in enumerate(inputs):
                    check_cancel(cancelled)
                    if i % 16 == 0:
                        progress(label, i, len(inputs))
                    outputs.append(self._reading(converter, text))
                progress(label, len(inputs), len(inputs))
            else:
                group = {"disc": list(inputs)}
                request = TranslationRequest(self.directory, route, self.settings.target, group, group, {})
                outputs = translate_groups(request, progress, cancelled, models=models)["disc"]
            for (text, targets), output in zip(inputs.items(), outputs, strict=True):
                converted = " ".join(output.split()) or text
                self.cache[route, text] = converted
                for volume, field, original in targets:
                    self.results[volume][field, original] = converted
        check_cancel(cancelled)
        self.pending.clear()
        return self.results
