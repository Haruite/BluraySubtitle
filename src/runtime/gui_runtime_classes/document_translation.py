"""Translate the prose in a Markdown page without rewriting its markup or source file."""

from dataclasses import dataclass
from pathlib import Path
import re

from PyQt6.QtGui import QTextCursor, QTextDocument, QTextFormat

from src.core.i18n import CHINESE_FILE, CHINESE_FILES
from src.core.translation import TranslationRequest
from .translation_dialog import TranslationDialog
from .widget_animations import AnimatedMessageBox


_LANGUAGE_LINKS = "English | " + Path(CHINESE_FILE).stem
_LITERAL = re.compile(r"(BluraySubtitle|(?:https?://|mailto:)\S+|[\u2028\u2029])")


def _language(page: Path) -> str:
    return "zh" if page.name.endswith(".zh-Hans.md") else "en"


def _prose(document):
    """Qt positions use UTF-16 units. Retain each fragment's position and length together."""
    block = document.firstBlock()
    while block.isValid():
        if not block.blockFormat().hasProperty(QTextFormat.Property.BlockCodeFence) and block.text() != _LANGUAGE_LINKS:
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                iterator += 1
                style = fragment.charFormat()
                if style.isImageFormat() or style.fontFixedPitch() or "monospace" in (style.fontFamilies() or ()):
                    continue
                text = fragment.text()
                if text.strip() == style.anchorHref():
                    continue
                start = fragment.position()
                for index, part in enumerate(_LITERAL.split(text)):
                    length = len(part.encode("utf-16-le")) // 2
                    if index % 2 == 0 and any(char.isalpha() for char in part):
                        yield start, length, part
                    start += length
        block = block.next()


@dataclass
class TranslatedPage:
    source: Path
    language: str
    markdown: str
    replacements: list[tuple[int, int, str]]

    def apply(self, document: QTextDocument):
        # Replace text from the end so the positions stay valid. Keep the original link and font formats.
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        for start, length, text in reversed(self.replacements):
            cursor.setPosition(start)
            cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(text, cursor.charFormat())
        cursor.endEditBlock()


class DocumentTranslationDialog(TranslationDialog):
    def __init__(self, reader, preferred):
        super().__init__(reader.translate, reader)
        self.setWindowTitle(self.t("Translate page"))
        self.page = reader.current_page
        self.pages = reader.pages
        self.documentation = reader.documentation
        self.translations = reader.translations
        source = _language(self.page)
        choices = ["en", *CHINESE_FILES]
        choices.extend(sorted(set(self.names) - set(choices), key=self.names.get))
        for code in choices:
            if code != source:
                self.target.addItem(self.names[code], code)
        selected = self._detect(preferred)
        if selected == source or self.target.findData(selected) < 0:
            selected = "en" if source == "zh" else "zh"
        self.target.setCurrentIndex(self.target.findData(selected))
        self.target.currentIndexChanged.connect(self._preview)
        self._preview()

    def _edition(self, target):
        # Prefer an authored translation, including the Simplified Chinese source for regional variants.
        name = self.page.name.removesuffix(".zh-Hans.md").removesuffix(".md")
        suffix = ".zh-Hans.md" if target in CHINESE_FILES else ".md"
        edition = self.page.with_name(name + suffix)
        return edition if edition in self.pages else self.page

    def _request(self, texts):
        groups = {"document": texts}
        return TranslationRequest(self.directory, _language(self.source), self.target.currentData(), groups, groups, {})

    def _preview(self):
        target = self.target.currentData()
        self.source = self._edition(target)
        self.start.setText(self.t("Translate"))
        self.details.setText(self.t("Source page: {page}").format(page=self.source.as_posix()))
        if (self.page, target) in self.translations:
            self.hint.setText(self.t("This translation is ready to view."))
            self.start.setText(self.t("View translation"))
        elif _language(self.source) == target:
            self.hint.setText(self.t("This page has a bundled translation. No download is needed."))
            self.start.setText(self.t("View translation"))
        else:
            request = self._request([])
            if request.chinese_conversion:
                self.hint.setText(self.t("OpenCC converts this page offline. No model download is needed."))
            else:
                self.hint.setText(self.t("LibreTranslate translates this page on your computer."))
                self.details.setText(self.details.text() + "\n" + self._download_details(request))

    def _translate(self):
        target = self.target.currentData()
        self.key = self.page, target
        if self.key in self.translations:
            self.accept()
            return
        try:
            self.markdown = self.documentation.read(self.source)
        except (OSError, ValueError) as error:
            AnimatedMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.runs = []
        if _language(self.source) != target:
            document = QTextDocument()
            document.setMarkdown(self.markdown)
            self.runs = list(_prose(document))
        if not self.runs:
            self.accept()
            return
        self._begin_translation(self._request([text for _, _, text in self.runs]))

    def accept(self):
        if self.key not in self.translations:
            replacements = []
            if self.runs:
                for (start, length, text), translated in zip(self.runs, self.result_groups["document"], strict=True):
                    if translated != text:
                        replacements.append((start, length, translated))
            self.translations[self.key] = TranslatedPage(
                self.source, self.names[self.target.currentData()], self.markdown, replacements)
        super().accept()
