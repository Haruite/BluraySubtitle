"""Target language selection and cancellable local translation for UI text and documentation."""

from pathlib import Path

from PyQt6.QtCore import QLocale, QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from src.core.app_config import app_config_path
from src.core.i18n import CHINESE_FILES, catalogs
from src.core.translation import LANGUAGES, TranslationCancelled, translate_groups
from src.core.translation_engine import engine_installed
from src.runtime.mpv_menu import locale_code
from .custom_table_widget import StyledComboBox
from .widget_animations import AnimatedDialog


def language_names():
    names = {}
    for code in LANGUAGES:
        if code in CHINESE_FILES:
            names[code] = Path(CHINESE_FILES[code]).stem
            continue
        tag = {"pt": "pt_PT", "pb": "pt_BR", "tl": "fil"}.get(code, code)
        locale = QLocale(tag)
        name = locale.nativeLanguageName() or QLocale.languageToString(locale.language())
        if code == "pb":
            name += f" ({locale.nativeTerritoryName()})"
        names[code] = name[:1].upper() + name[1:]
    names.update({key: catalogs().languages[key] for key in ("en", "zh") if key in catalogs().languages})
    return names


class TranslationWorker(QThread):
    progress = pyqtSignal(str, int, int)

    def __init__(self, request, parent, *, operation=translate_groups):
        super().__init__(parent)
        self.request = request
        self.operation = operation
        self.result = self.error = None

    def run(self):
        try:
            self.result = self.operation(self.request, self.progress.emit, self.isInterruptionRequested)
        except TranslationCancelled:
            pass
        except Exception as error:
            self.error = str(error) or type(error).__name__


class TranslationDialog(AnimatedDialog):
    def __init__(self, translate, parent):
        super().__init__(parent)
        self.t = translate
        self.setMinimumWidth(470)
        self.worker = self.result_groups = None
        self.names = language_names()
        self.directory = app_config_path().parent / "languages/models"
        layout = QVBoxLayout(self)
        self.options = QWidget(self)
        self.form = QFormLayout(self.options)
        self.form.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.options)
        self.target = StyledComboBox(self.options)
        self.form.addRow(self.t("Target language"), self.target)
        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.hint)
        self.details = QLabel(self)
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.details)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.progress = QProgressBar(self)
        self.progress.hide()
        layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addStretch()
        self.start = QPushButton(self.t("Translate"), self)
        self.start.clicked.connect(self._translate)
        buttons.addWidget(self.start)
        self.cancel = QPushButton(self.t("Cancel"), self)
        self.cancel.clicked.connect(self.reject)
        buttons.addWidget(self.cancel)
        self.codes = {name.casefold(): code for code, name in self.names.items()}

    def _translate(self):
        raise NotImplementedError

    def _preview(self):
        raise NotImplementedError

    def _detect(self, name):
        tag = name.casefold().replace("_", "-")
        if tag in self.codes:
            return self.codes[tag]
        if tag in ("pt-br", "pb"):
            return "pb"
        code = locale_code(tag)
        code = {"zh-hans": "zh", "zh-hant": "zt", "fil": "tl"}.get(code, code)
        return code if code in LANGUAGES else None

    def _download_details(self, request):
        route = request.route()
        pairs = [f"{a} → {b}" for a, b in route if not (request.directory / f"{a}_{b}").is_dir()]
        details = []
        if not engine_installed(request.directory, route):
            details.append(self.t("Engine to download: LibreTranslate"))
        if pairs:
            details.append(self.t("Models to download: {pairs}").format(pairs=", ".join(pairs)))
        return "\n".join(details) or self.t("The engine and models are ready for offline translation.")

    def _begin_translation(self, request):
        self.options.setEnabled(False)
        self.start.setEnabled(False)
        self.progress.show()
        self._progress(self.t("Converting Chinese with OpenCC…") if request.chinese_conversion
                       else self.t("Preparing LibreTranslate…"), 0, 0)
        self.worker = TranslationWorker(request, self)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _progress(self, label, done, total):
        if self.cancel.isEnabled():
            self.status.setText(label)
            self.progress.setRange(0, total)
            self.progress.setValue(done)

    def reject(self):
        if self.worker is not None:
            self.cancel.setEnabled(False)
            self.status.setText(self.t("Cancelling…"))
            self.worker.requestInterruption()
            return
        super().reject()

    def _finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        if not self.cancel.isEnabled():
            self.reject()
        elif worker.error:
            self.status.setText(self.t("Translation failed. {error}").format(error=worker.error))
            self.progress.hide()
            self.options.setEnabled(True)
            self.start.setEnabled(True)
            self._preview()
        elif worker.result is not None:
            self.result_groups = worker.result
            self.accept()
        else:
            self.reject()
