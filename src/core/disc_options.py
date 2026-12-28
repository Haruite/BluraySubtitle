"""Persistent automatic selections for Blu-ray sources. Keys never depend on UI language."""
from dataclasses import dataclass
from importlib.util import find_spec


SP_CATEGORIES = {
    "opening": "Clean opening", "ending": "Clean ending", "episode": "OVA and bonus episodes",
    "variant": "Alternate episodes and NC versions", "recap": "Recap", "trailer": "Trailers and promos",
    "program": "Separate program", "music": "Music and live performances", "featurette": "Interviews and behind the scenes",
    "commentary": "Commentary presentations", "description": "Audio description", "named": "Other menu extras",
    "menu": "Top menu", "gallery": "Image gallery", "still": "Still image",
    "audio": "Audio only", "subtitle": "Subtitles only", "segment": "Excluded chapters and closing notices",
    "feature_segment": "Main feature segment", "feature_version": "Alternate feature version",
    "unknown": "Unclassified clips", "interactive": "Interactive menu", "igs": "IGS menu",
    "credits": "Dub credits", "test": "Test patterns", "part": "Individual segments", "compilation": "Play-all compilations",
    "loop": "Looping video backgrounds", "startup": "First play", "notice": "Notices and distributor logos", "black": "Black screen",
}
AUDIO_FORMATS = {
    "truehd": "TrueHD", "dts_hd_ma": "DTS-HD MA", "pcm_bluray": "LPCM", "dts_hd": "DTS-HD HR",
    "eac3": "E-AC-3", "dts": "DTS", "ac3": "AC-3", "other": "Other formats",
}
AUDIO_LAYOUTS = {"mono": "Mono", "stereo": "Stereo", "surround": "Multichannel", "unknown": "Unknown layout"}
AUDIO_ROLES = {"main": "Main soundtrack", "commentary": "Audio commentary",
               "description": "Audio description", "secondary": "Secondary audio"}
SUBTITLE_FORMATS = {"pgs": "PGS", "textst": "TextST", "other": "Other formats"}
SUBTITLE_ROLES = {"main": "Regular subtitles", "forced": "Forced subtitles",
                  "sdh": "Hearing impaired", "commentary": "Commentary subtitles", "secondary": "Secondary subtitles"}


PLAYER_FIELDS = (("menu", "Menu language"), ("audio", "Audio language"), ("subtitle", "Subtitle language"),
                 ("country", "Player country"), ("region", "Blu-ray region"))


@dataclass(frozen=True)
class PlayerPreferences:
    menu: str = ""
    audio: str = ""
    subtitle: str = ""
    country: str = ""
    region: str = ""

    @classmethod
    def from_config(cls, values):
        if not isinstance(values, dict):
            return cls()

        def code(key, length):
            value = values.get(key)
            if isinstance(value, str) and len(value.strip()) == length and value.strip().isascii() and value.strip().isalpha():
                return value.strip().lower()
            return ""

        region = code("region", 1).upper()
        return cls(*(code(key, 3) for key in ("menu", "audio", "subtitle")),
                   code("country", 2).upper(), region if region in ("A", "B", "C") else "")


@dataclass(frozen=True)
class DiscSelection:
    sp_categories: tuple[str, ...] = tuple(
        key for key in SP_CATEGORIES if key not in (
            "feature_segment", "feature_version", "credits", "test", "compilation", "interactive", "igs", "loop", "startup", "notice", "black")
    )
    minimum_seconds: float = 30.0
    audio_enabled: bool = True
    subtitle_enabled: bool = True
    audio_languages: tuple[str, ...] = ("jpn", "eng", "zho")
    subtitle_languages: tuple[str, ...] = ("eng", "zho")
    all_audio_languages: bool = False
    all_subtitle_languages: bool = False
    primary_audio_language: bool = True
    best_audio: bool = False
    best_subtitle: bool = False
    audio_formats: tuple[str, ...] = tuple(AUDIO_FORMATS)
    audio_layouts: tuple[str, ...] = tuple(AUDIO_LAYOUTS)
    audio_roles: tuple[str, ...] = ("main", "commentary")
    subtitle_formats: tuple[str, ...] = tuple(SUBTITLE_FORMATS)
    subtitle_roles: tuple[str, ...] = tuple(SUBTITLE_ROLES)
    recognize_sp_content: bool = True


CATEGORIES = {
    "sp_categories": SP_CATEGORIES, "audio_formats": AUDIO_FORMATS, "audio_roles": AUDIO_ROLES,
    "audio_layouts": AUDIO_LAYOUTS, "subtitle_formats": SUBTITLE_FORMATS, "subtitle_roles": SUBTITLE_ROLES,
}


def sp_default(category, options, seconds):
    if category not in options.sp_categories:
        return False, 'This SP category is disabled in Settings.'
    if category == 'unknown':
        return (seconds > 0 and seconds >= options.minimum_seconds,
                'Unclassified clips use the minimum duration in Settings.')
    return True, 'This SP category is enabled in Settings.'


def language_code(value):
    import pycountry
    from .media_language import normalize_track_language

    code = normalize_track_language(value)
    return code if value.strip() and pycountry.languages.get(alpha_3=code) else ""


def selection_keys(name, values):
    if not isinstance(values, (tuple, list)) or not all(isinstance(v, str) for v in values):
        raise ValueError(f"Expected a list of codes for {name}")
    if name in CATEGORIES:
        if not set(values) <= CATEGORIES[name].keys():
            raise ValueError(f"Invalid selection in {name}")
    else:
        # Desktop setup reads and may save an existing config before installing
        # runtime packages. Preserve its codes until the language database is available.
        if find_spec("pycountry") is not None:
            values = [language_code(value) for value in values]
        if not all(value.strip() for value in values):
            raise ValueError(f"Invalid language in {name}")
    return tuple(dict.fromkeys(values))
