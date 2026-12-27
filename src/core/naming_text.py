"""Editable text used in output names, independent of disc evidence and UI labels."""

import re
from string import Formatter

from .i18n import translate_text


NUMBER_FORMATS = ("d", "01d", "02d", "03d", "04d", "05d", "06d")

# Keys are the existing classification labels. Never substitute custom text into detection.
CONTENT_LABELS = (
    "Clean opening", "Clean ending", "Recap", "Promotional video", "Music video", "OVA",
    "Alternate menu version", "Separate program", "Combined program", "Likely top menu",
    "Copyright notice", "Playback notice", "Distributor logo", "Dub credits", "Test patterns",
    "Main feature segment", "Alternate feature version",
)
MENU_STATES = ("normal_start", "normal_stop", "selected_start", "selected_stop",
               "activated_start", "activated_stop", "background")
LABEL_GROUPS = (
    ("Audio description", "Audio commentary", "SubPath track", "Cover attachment", "SP folder", "SP prefix",
     "Menu", "Top menu", "Pop-up menu", "Script gallery"),
    CONTENT_LABELS[:8], CONTENT_LABELS[8:],
    ("Angle {number}", "Difference {number}", "Full playlist", "Credits on", "NC",
     "Episode {number}", "Ch. {number}", "Chapters {first}–{last}"),
    ("Segment start", "Segment end", "Chapter boundary", "Segment suffix"),
    MENU_STATES,
)
LABEL_KEYS = frozenset(key for group in LABEL_GROUPS for key in group)

# Historically some output strings use the interface language, while others have
# a fixed spelling. Explicit overrides (including empty strings) always win.
_FIXED = {
    "Menu": "Menu", "Top menu": "Top Menu", "Pop-up menu": "Pop-up Menu",
    "Script gallery": "Script", "SP prefix": "SP", "SP folder": "SPs",
    "NC": "NC", "OVA": "OVA", "SubPath track": "{slot}", "Cover attachment": "Cover",
    "Segment start": "beginning", "Segment end": "ending",
    "Chapter boundary": "chapter_{number}", "Segment suffix": "_{start}_to_{end}",
    **{name: name for name in MENU_STATES},
}


def default_label(key, translate=translate_text):
    return _FIXED[key] if key in _FIXED else translate(key)


def reserved_basename(name: str) -> bool:
    return bool(re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", name.split(".")[0].rstrip(), re.I))


def text_template(template, fields, *, strip=True):
    """Format metadata without applying filename character substitutions."""
    parts = []
    if any(ord(char) < 32 for char in template):
        raise ValueError
    for literal, name, spec, conversion in Formatter().parse(template):
        parts.append(literal)
        if name is None:
            continue
        if name not in fields or conversion is not None:
            raise ValueError
        value = fields[name]
        if spec and (not isinstance(value, int) or spec not in NUMBER_FORMATS):
            raise ValueError
        parts.append(format(value, spec))
    text = "".join(parts)
    return text.strip() if strip else text


def label_example(key, template):
    fields = {"number": 2, "first": 2, "last": 4, "start": "beginning", "end": "chapter_4", "slot": "SA1"}
    try:
        if key not in LABEL_KEYS:
            raise ValueError
        pattern = _FIXED.get(key, key)
        values = {name: fields[name] for _, name, _, _ in Formatter().parse(pattern) if name}
        value = text_template(template, values, strip=key != "SP prefix")
        if key not in ("Audio description", "Audio commentary", "SubPath track"):
            if any(c in '<>:"/\\|?*' for c in value) or value in (".", ".."):
                raise ValueError
        if key in ("SP folder", "Cover attachment"):
            if not value or value.endswith(".") or reserved_basename(value) or len(value.encode("utf-8")) > 251:
                raise ValueError
        if not value and key in MENU_STATES:
            raise ValueError
        return value
    except ValueError:
        raise ValueError(translate_text("Invalid naming text: {template}").format(template=template)) from None
