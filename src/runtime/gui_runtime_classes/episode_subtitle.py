"""External subtitle picker for a single main output."""

import os

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QStyle

from src.domain.subtitles import SUBTITLE_EXTENSIONS
from .custom_box import PathEdit
from .file_dialog import SUBTITLE_FILTER, choose_path
from .file_path_table_widget_item import FilePathTableWidgetItem
from .widget_animations import exec_popup_menu


class EpisodeSubtitleEdit(PathEdit):
    """Keep the table item used by previews and workers in sync with the visible field."""

    def __init__(self, gui, key, row, column, language, matched):
        super().__init__(gui.table2, directory=False, hint='Drop a subtitle file here')
        self.gui = gui
        self.key = key
        self.language = language
        self.matched = matched
        self.item = FilePathTableWidgetItem('')
        gui.table2.setItem(row, column, self.item)
        self.setReadOnly(True)
        self.setAcceptDrops(True)
        self.setProperty('tableValueEditor', True)
        self.remove_file = self.addAction(
            self.style().standardIcon(QStyle.StandardPixmap.SP_LineEditClearButton), self.ActionPosition.TrailingPosition)
        self.remove_file.triggered.connect(lambda: self.assign(''))
        self.browse = self.addAction(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton), self.ActionPosition.TrailingPosition)
        self.browse.triggered.connect(self.choose)
        self.retranslate()
        choice = gui._episode_subtitle_edits.get(key)
        if choice and choice[1]:
            language.setCurrentText(choice[1])
        self._display(choice[0] if choice else matched)
        language.currentTextChanged.connect(self._remember_language)

    def retranslate(self):
        select = self.gui.t('Select subtitle file')
        self.setPlaceholderText(self.gui.t('Drop a subtitle file here'))
        self.setAccessibleName(select)
        self.browse.setToolTip(select)
        self.remove_file.setToolTip(self.gui.t('Clear this episode’s subtitle'))
        self.setToolTip(self.item.text() or select)

    def _remember_language(self, language):
        if self.key in self.gui._episode_subtitle_edits and self.text():
            self.gui._episode_subtitle_edits[self.key] = (self.item.text(), language)

    def _display(self, path):
        self.setText(os.path.basename(path))
        self.setToolTip(path or self.placeholderText())
        self.remove_file.setVisible(bool(path))
        self.item.setText(path)

    def match(self, path):
        self.matched = path
        if self.key not in self.gui._episode_subtitle_edits:
            self._display(path)

    def assign(self, path: str | None):
        # None restores the folder match. An explicit empty choice survives rescans.
        if path is None:
            self.gui._episode_subtitle_edits.pop(self.key, None)
            path = self.matched
        else:
            self.gui._episode_subtitle_edits[self.key] = (path, self.language.currentText() if path else '')
        self._display(path)
        self.gui._update_language_combo_enabled_state()
        if 'bdmv_index' in self.gui.table2.property('columnKeys'):
            self.gui._refresh_media_names()

    def choose(self):
        start = self.item.text() or self.gui.subtitle_folder_path.text().strip()
        path = choose_path(self.gui, self.gui.t('Select subtitle file'), start, directory=False,
                           name_filter=SUBTITLE_FILTER)
        if not path or sip.isdeleted(self):
            return
        self.accept_path(os.path.normpath(path))

    def accept_path(self, path: str) -> None:
        if not path.lower().endswith(SUBTITLE_EXTENSIONS):
            self.gui._show_error_dialog(self.gui.t('Unsupported subtitle format: {path}').format(path=path))
            return
        if not os.path.isfile(path):
            self.gui._show_error_dialog(self.gui.t('Subtitle file does not exist: {path}').format(path=path))
            return
        self.assign(path)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.choose()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.choose()
        elif event.key() == Qt.Key.Key_Delete and self.text():
            self.assign('')
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu()
        menu.addSeparator()
        pick = menu.addAction(self.gui.t('Select subtitle file'))
        clear = menu.addAction(self.gui.t('Clear this episode’s subtitle'))
        clear.setEnabled(bool(self.text()))
        reset = menu.addAction(self.gui.t('Use the subtitle matched from the folder'))
        reset.setEnabled(self.key in self.gui._episode_subtitle_edits)
        action = exec_popup_menu(menu, event.globalPos())
        if sip.isdeleted(self):
            return
        menu.deleteLater()
        if action == pick:
            self.choose()
        elif action == clear:
            self.assign('')
        elif action == reset:
            self.assign(None)
