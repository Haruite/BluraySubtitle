"""ASS style used when rendering SRT subtitles as graphics."""

from dataclasses import dataclass

from .i18n import translate_text


@dataclass(frozen=True)
class SrtStyle:
    # ASS stores colors as AABBGGRR, with 00 for fully opaque.
    font: str = "Arial"
    size: int = 20
    bold: bool = True
    italic: bool = False
    underline: bool = False
    primary: int = 0x0300FFFF
    outline_color: int = 0
    shadow_color: int = 0x02000000
    opaque: bool = True
    outline: float = 2
    shadow: float = 0
    alignment: int = 2
    margin_left: int = 10
    margin_right: int = 10
    margin_vertical: int = 10

    def __post_init__(self):
        if not self.font.strip() or any(c in self.font for c in ",\n\r\0"):
            raise ValueError(translate_text("Enter an ASS font name without commas or line breaks."))

    def header(self):
        return f"""[Script Info]
; This is an Advanced Sub Station Alpha v4+ script.
Title:
ScriptType: v4.00+
Collisions: Normal
PlayDepth: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: SubStyle,{self.font},{self.size},&H{self.primary:08X},&H00FFFFFF,&H{self.outline_color:08X},&H{self.shadow_color:08X},{-int(self.bold)},{-int(self.italic)},{-int(self.underline)},0,100,100,0,0,{3 if self.opaque else 1},{self.outline:g},{self.shadow:g},{self.alignment},{self.margin_left},{self.margin_right},{self.margin_vertical},1

[Events]
Format: Layer, Start, End, Style, Actor, MarginL, MarginR, MarginV, Effect, Text"""
