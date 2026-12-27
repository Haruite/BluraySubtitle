"""Build a new pair of language files without changing the open editor until translation succeeds."""

from pathlib import Path

from PyQt6.QtCore import QSignalBlocker

from src.core.i18n import CHINESE_FILES, catalogs, mpv_catalogs
from src.core.tool_paths import default_mpv_config_directory, tool_path
from src.core.translation import TranslationRequest
from src.runtime.mpv_menu import player_text, uosc_locale
from .custom_table_widget import StyledComboBox
from .translation_dialog import TranslationDialog
from .widget_animations import AnimatedMessageBox


class AddLanguageDialog(TranslationDialog):
    def __init__(self, drafts, source, translate, parent):
        super().__init__(translate, parent)
        self.drafts = drafts
        self.setWindowTitle(self.t("Add language"))
        self.config = Path(tool_path("MPV_CONFIG_PATH") or default_mpv_config_directory())
        self.source = StyledComboBox(self.options)
        self.source_language = StyledComboBox(self.options)
        self.form.insertRow(0, self.t("Source language"), self.source)
        self.form.insertRow(1, self.t("Language of this file"), self.source_language)
        for code in drafts["ui"]:
            self.source.addItem(catalogs().languages.get(code, code), code)
        self.source.setCurrentIndex(max(0, self.source.findData(source)))
        self.taken = {self._detect(code) for lines in drafts.values() for code in lines}
        self.existing = {self._detect(code): code for code in drafts["ui"]}
        for code, name in sorted(self.names.items(), key=lambda item: item[1].casefold()):
            self.source_language.addItem(f"{name} ({code})", code)
        self.source.currentIndexChanged.connect(self._select_source)
        self.source_language.currentIndexChanged.connect(self._targets)
        self.target.currentIndexChanged.connect(self._preview)
        self._select_source()

    def _select_source(self):
        code = self._detect(self.source.currentData())
        self.form.setRowVisible(self.source_language, code is None)
        with QSignalBlocker(self.source_language):
            self.source_language.setCurrentIndex(self.source_language.findData(code) if code else -1)
        self._targets()

    def _targets(self):
        source = self.source_language.currentData()
        chinese = source in CHINESE_FILES
        selected = self.target.currentData()
        with QSignalBlocker(self.target):
            self.target.clear()
            if chinese:
                for code in sorted(CHINESE_FILES, key=lambda item: item in self.taken):
                    if code == source:
                        continue
                    if code not in self.taken:
                        self.target.addItem(self.names[code], code)
                    elif code in self.existing:
                        original = self.existing[code]
                        name = catalogs().languages.get(original, original)
                        self.target.addItem(self.t("{language} (existing)").format(language=name), code)
            for index in range(self.source_language.count()):
                code = self.source_language.itemData(index)
                if code != source and code not in self.taken and not (chinese and code in CHINESE_FILES):
                    self.target.addItem(self.source_language.itemText(index), code)
            if selected and self.target.findData(selected) >= 0:
                self.target.setCurrentIndex(self.target.findData(selected))
        self._preview()

    def _request(self):
        name = self.source.currentData()
        source = self.source_language.currentData()
        target = self.target.currentData()
        if not target:
            raise ValueError(self.t("All supported languages have already been added."))
        if not source or source == target:
            raise ValueError(self.t("Choose two different supported languages."))
        groups = {"ui": self.drafts["ui"][name].copy()}
        english = {"ui": catalogs().originals["en"]}
        native = {}
        if "mpv" in self.drafts:
            english["mpv"] = mpv_catalogs().originals["en"]
            _, player_native, _ = uosc_locale(name, self.config)
            if target not in CHINESE_FILES:
                _, native, _ = uosc_locale(self.names[target], self.config)
            groups["mpv"] = [player_text(name, row, player_native, text)
                             for row, text in enumerate(self.drafts["mpv"][name])]
        return TranslationRequest(self.directory, source, target, groups, english, native)

    def _preview(self):
        self.hint.setText(self.t(
            "LibreTranslate translates text on this computer. The engine and models are downloaded only when needed."
        ))
        self.start.setText(self.t("Translate"))
        try:
            request = self._request()
        except ValueError as error:
            self.details.setText(str(error))
            self.start.setEnabled(False)
            return
        filename = self.t("New language file: {name}.txt").format(name=self.names[request.target])
        if request.chinese_conversion:
            self.hint.setText(self.t("OpenCC converts the interface and mpv offline. No model download is needed."))
            self.start.setText(self.t("Preview conversion"))
            if request.target in self.existing:
                filename = self.t("Conversion replaces the right-hand draft. Saving writes a personal copy only.")
            self.details.setText(filename)
        else:
            self.details.setText(filename + "\n" + self._download_details(request))
        self.start.setEnabled(True)

    def _translate(self):
        try:
            request = self._request()
            self.name = self.existing.get(request.target, self.names[request.target])
            for group, texts in request.groups.items():
                catalog = catalogs() if group == "ui" else mpv_catalogs()
                if self.name not in self.drafts[group]:
                    catalog.check_addition(self.name)
                for row in catalog.line_numbers.values():
                    if not catalog.valid(row, texts[row], self.source.currentData()):
                        raise ValueError(self.t("Check the source text in {group} on line {line}.").format(
                            group=self.t("Application interface") if group == "ui" else self.t("mpv"), line=row + 1))
        except (OSError, ValueError) as error:
            AnimatedMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self._begin_translation(request)
