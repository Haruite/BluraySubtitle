"""Find the font families used by visible ASS text and check libass substitutions."""

from dataclasses import dataclass, field
import re

from src.core.ass_style import SrtStyle
from src.core.i18n import translate_text
from .ass2sup import ass_renderer, sample_frame
from .ass_model import event_batches
from .disc_subtitles import _ass_time


@dataclass
class FontUse:
    styles: set[str] = field(default_factory=set)
    count: int = 0
    first: int = 0

    def describe(self, font):
        return translate_text("{font} · Styles {styles} · {count} cues · First at {time}").format(
            font=font, styles=", ".join(sorted(self.styles)), count=self.count, time=_ass_time(self.first))


def font_summaries(groups):
    """Each group contains one font usage record per distinct subtitle file."""
    for font in sorted(groups, key=str.casefold):
        uses = groups[font]
        # An inline override is a use of the same style, not a separate style.
        styles = sorted({style.removesuffix(r" (\fn)") for use in uses for style in use.styles}, key=str.casefold)
        label = ", ".join(styles[:3])
        if len(styles) > 3:
            label += f" (+{len(styles) - 3})"
        yield translate_text("{font} · Subtitle files {files} · Cues {count} · Styles {styles}").format(
            font=font, files=len(uses), count=sum(use.count for use in uses), styles=label)


def ass_dialogues(script, cancel, *, collect_times=True):
    """Ignore unused styles, comments, vector drawings and overridden empty spans."""
    styles = {}
    for row in script.styles:
        fields = {key.casefold(): value.strip() for key, value in vars(row).items()}
        if fields.get("name") and fields.get("fontname"):
            styles[fields["name"].casefold()] = fields["fontname"]
    keys = {name.casefold(): name for name in script.event_attrs}
    events = []
    result = {}
    for start, end in event_batches(len(script.events), cancel):
        for event in script.events[start:end]:
            if getattr(event, keys["format"]).casefold() != "dialogue":
                continue
            first, after = getattr(event, keys["start"]), getattr(event, keys["end"])
            if after <= first:
                continue
            pts = round(first.total_seconds() * 90000)
            if collect_times:
                events.append((pts, round(after.total_seconds() * 90000)))
            base = getattr(event, keys.get("style", "Style"), "").strip().lstrip("*") or "Default"
            style = base
            family = styles.get(style.casefold(), styles.get("default", ""))
            drawing = inline = False
            seen = set()
            # The current style survives a bare \fn, while \r resets all overrides.
            for part in re.split(r"(\{[^}]*\})", getattr(event, keys["text"])):
                if part.startswith("{") and part.endswith("}"):
                    for tag in part[1:-1].split("\\")[1:]:
                        if tag.startswith("fn"):
                            name = tag[2:].strip()
                            inline = name not in ("", "0")
                            family = name if inline else styles.get(style.casefold(), "")
                        elif tag.startswith("r"):
                            style = tag[1:].strip() or base
                            family = styles.get(style.casefold(), styles.get(base.casefold(), ""))
                            drawing = inline = False
                        elif tag.startswith("p") and tag[1:].strip().isdigit():
                            drawing = int(tag[1:].strip()) > 0
                    continue
                if drawing or not family or not re.sub(r"\\[Nnh]", "", part).strip():
                    continue
                font = family.lstrip("@").strip()
                if font not in result:
                    result[font] = FontUse()
                use = result[font]
                use.styles.add(style + (r" (\fn)" if inline else ""))
                if font not in seen:
                    use.first = min(use.first, pts) if use.count else pts
                    use.count += 1
                    seen.add(font)
    return events, result


def missing_fonts(families, font_directory, cancel):
    """Probe each family once, using the same provider and extra fonts as SUP rendering."""
    missing = set()
    messages = []
    with ass_renderer(384, 288, font_directory, font_messages=messages) as renderer:
        for family in sorted(families, key=str.casefold):
            cancel()
            messages.clear()
            if not family or any(char in family for char in ",\n\r\0"):
                missing.add(family)
                continue
            script = SrtStyle(font=family, bold=False).header() + "\nDialogue: 0,0:00:00.00,0:00:01.00,SubStyle,,0,0,0,,A\n"
            with sample_frame(renderer, script) as image:
                # Later substitutions may just mean the probe glyph is absent.
                if not image or (messages and messages[0].startswith(b"fontselect: Using default font")):
                    missing.add(family)
    return missing
