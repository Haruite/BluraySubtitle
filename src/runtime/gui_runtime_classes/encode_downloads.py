"""Install optional encode dependencies from the Encode page."""

from __future__ import annotations

from contextvars import copy_context
from pathlib import Path
import sys
from types import MappingProxyType

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from src.core.i18n import translate_text
from src.core.tool_paths import active_tool_paths, user_qaac_path
from src.core.vs_scripts import install_script, missing_scripts, scripts_directory
from src.runtime.gui_runtime_classes.widget_animations import AnimatedDialog, AnimatedMessageBox
from src.runtime.qaac_install import install_qaac


class _Download(QThread):
    progress = pyqtSignal(str)

    def __init__(self, scripts, target, seven_zip, parent):
        super().__init__(parent)
        self.scripts = scripts
        self.target = target
        self.seven_zip = seven_zip
        self.errors = []
        self.context = copy_context()

    def run(self):
        self.context.run(self._install)

    def _install(self):
        if not self.scripts:
            try:
                install_qaac(self.target, self.seven_zip, self.progress.emit, self.isInterruptionRequested)
            except InterruptedError:
                return
            except Exception as error:
                self.errors.append(str(error))
            return
        preferred = {}
        for index, module in enumerate(self.scripts, 1):
            if self.isInterruptionRequested():
                break
            self.progress.emit(f"{index}/{len(self.scripts)}   {module}")
            try:
                install_script(module, self.target, preferred=preferred)
            except Exception as error:
                self.errors.append(f"{module} — {error}")


class _Progress(AnimatedDialog):
    def __init__(self, scripts, target, seven_zip, parent):
        super().__init__(parent)
        self.setWindowTitle(translate_text("Download components"))
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        label = QLabel(self)
        layout.addWidget(label)
        bar = QProgressBar(self)
        bar.setRange(0, 0)
        layout.addWidget(bar)
        self.cancel = QPushButton(translate_text("Cancel"), self)
        layout.addWidget(self.cancel)
        self.worker = _Download(scripts, target, seven_zip, self)
        self.worker.progress.connect(label.setText)
        self.worker.finished.connect(self.accept)
        self.cancel.clicked.connect(self.reject)

    def reject(self):
        if self.worker.isRunning():
            self.worker.requestInterruption()
            self.cancel.setEnabled(False)
            return
        super().reject()


class EncodeDownloads(QWidget):
    def __init__(self, gui, parent):
        super().__init__(parent)
        self.gui = gui
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.scripts = QPushButton(self)
        self.qaac = QPushButton(self)
        self.scripts.clicked.connect(lambda: self._download(True))
        self.qaac.clicked.connect(lambda: self._download(False))
        layout.addWidget(self.scripts)
        layout.addWidget(self.qaac)

    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)

    def refresh(self):
        preferences = self.gui._app_config.encode
        missing = missing_scripts(scripts_directory()) if preferences.check_vs_scripts else []
        self.scripts.setVisible(bool(missing))
        if missing:
            self.scripts.setText(self.gui.t("Download VS scripts ({count})").format(count=len(missing)))
            self.scripts.setToolTip(self.gui.t(
                "Download and verify missing scripts in {path}. vsmlrt requires a separate inference plugin."
            ).format(path=scripts_directory()) + "\n" + ", ".join(missing))
        path = self.gui._resolved_tool_paths.get("QAAC_PATH", "")
        self.qaac.setVisible(sys.platform == "win32" and preferences.check_qaac and not Path(path).is_file())
        self.qaac.setText(self.gui.t("Download qaac"))
        self.qaac.setToolTip(self.gui.t(
            "Download qaac64 from GitHub or a mirror and verify its SHA-256 against GitHub. "
            "If needed, download and extract CoreAudioToolbox from Apple."
        ))

    def _download(self, scripts):
        paths = self.gui._resolved_tool_paths
        if scripts:
            target = scripts_directory()
            names = missing_scripts(target)
            if not names:
                self.refresh()
                return
        else:
            names = []
            target = Path(paths.get("QAAC_PATH") or user_qaac_path())
        dialog = _Progress(names, target, paths.get("SEVEN_ZIP_PATH", ""), self)
        dialog.worker.start()
        dialog.exec()
        dialog.worker.wait()
        if dialog.worker.errors:
            AnimatedMessageBox.warning(self, self.gui.t("Download failed"), "\n".join(dialog.worker.errors))
        elif not scripts and target.is_file():
            self.gui._resolved_tool_paths = MappingProxyType({**paths, "QAAC_PATH": str(target)})
            active_tool_paths.set(self.gui._resolved_tool_paths)
        dialog.deleteLater()
        self.refresh()
