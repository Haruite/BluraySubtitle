"""Manage the VPy template library from Settings."""

from keyword import kwlist
from pathlib import Path

from PyQt6.QtCore import QEvent, QRegularExpression, QSignalBlocker, Qt
from PyQt6.QtGui import QColor, QPalette, QSyntaxHighlighter
from PyQt6.QtWidgets import (
    QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget,
)

from src.runtime.vpy_templates import BUILTIN_VPY_TEMPLATE, VpyTemplateLibrary
from .file_dialog import choose_path
from .widget_animations import (
    AnimatedDialog, AnimatedMessageBox, set_window_opacity, supports_window_opacity, window_opacity,
)


_PYTHON_TOKENS = QRegularExpression(
    r'''(?<comment>\#.*)|(?<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|'''
    rf'(?<keyword>\b(?:{"|".join(kwlist)})\b)|(?<number>\b[0-9]+(?:\.[0-9]+)?\b)'
)


class _PythonHighlight(QSyntaxHighlighter):
    def __init__(self, editor: QPlainTextEdit):
        super().__init__(editor.document())
        self.dark = None
        self.colors = {}
        self.update_colors(editor.palette())

    def update_colors(self, palette: QPalette) -> None:
        dark = palette.color(QPalette.ColorRole.Base).lightness() < 128
        if dark == self.dark:
            return
        self.dark = dark
        scheme = ('#92a5b7', '#9ddbb6', '#c5acff', '#f1c485') if dark else (
            '#546b7b', '#1d714f', '#6542a6', '#895619',
        )
        self.colors = dict(zip(('comment', 'string', 'keyword', 'number'), map(QColor, scheme)))
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        matches = _PYTHON_TOKENS.globalMatch(text)
        while matches.hasNext():
            match = matches.next()
            for token, color in self.colors.items():
                if match.capturedLength(token):
                    self.setFormat(match.capturedStart(), match.capturedLength(), color)
                    break


class _TemplateCode(QPlainTextEdit):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName('vpyTemplateCode')
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.document().setDocumentMargin(9)
        self._highlight = _PythonHighlight(self)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange) and hasattr(self, '_highlight'):
            self._highlight.update_colors(self.palette())


class VpyTemplateEditor(QWidget):
    def __init__(self, library: VpyTemplateLibrary, translate, parent):
        super().__init__(parent)
        self.library = library
        self.t = translate
        self.templates = {}
        self._default_id = BUILTIN_VPY_TEMPLATE
        layout = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)
        layout.addWidget(splitter)

        sidebar = QFrame(splitter)
        sidebar.setObjectName('vpyTemplateSidebar')
        sidebar.setMinimumWidth(160)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(8, 8, 8, 6)
        self.selector = QListWidget(sidebar)
        self.selector.setObjectName('vpyTemplateList')
        self.selector.setAccessibleName(self.t('VPy templates'))
        self.selector.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        library_actions = QHBoxLayout()
        for caption, description, callback in (
            ('New', 'New VPy template', self._create),
            ('Import', 'Import VPy template', self._import),
        ):
            button = QPushButton(self.t(caption), sidebar)
            button.setProperty('dialogAction', 'quiet')
            button.setToolTip(self.t(description))
            button.clicked.connect(callback)
            if caption == 'New':
                button.setText(f'+ {button.text()}')
            library_actions.addWidget(button)
        side_layout.addLayout(library_actions)
        side_layout.addWidget(self.selector, 1)
        splitter.addWidget(sidebar)

        panel = QFrame(splitter)
        panel.setObjectName('vpyTemplatePanel')
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(10, 9, 10, 10)
        heading = QHBoxLayout()
        self.template_name = QLabel(panel)
        self.template_name.setObjectName('vpyTemplateName')
        self.template_name.setTextFormat(Qt.TextFormat.PlainText)
        self.template_name.setWordWrap(True)
        heading.addWidget(self.template_name, 1)
        self.builtin_label = QLabel(self.t('Read-only'), panel)
        self.builtin_label.setObjectName('vpyTemplateStatus')
        heading.addWidget(self.builtin_label)
        self.default_button = QPushButton(self.t('Set as default'), panel)
        self.default_button.setProperty('dialogAction', 'quiet')
        self.default_button.clicked.connect(self._select_default)
        heading.addWidget(self.default_button)
        panel_layout.addLayout(heading)

        self.preview = _TemplateCode(panel)
        self.preview.setAccessibleName(self.t('VPy script'))
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(245)
        panel_layout.addWidget(self.preview, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        self.delete_button = QPushButton(self.t('Delete'), panel)
        self.delete_button.setProperty('dialogAction', 'quiet')
        self.delete_button.clicked.connect(self._delete)
        actions.addWidget(self.delete_button)
        self.edit_button = QPushButton(self.t('Edit template'), panel)
        self.edit_button.setProperty('dialogAction', 'primary')
        self.edit_button.clicked.connect(self._edit)
        actions.addWidget(self.edit_button)
        panel_layout.addLayout(actions)
        splitter.addWidget(panel)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([185, 485])
        self.selector.currentRowChanged.connect(self._show_template)

    def set_default(self, template_id: str) -> None:
        try:
            selected = self.library.default(template_id).id
            self._refresh(selected, selected)
        except (OSError, RuntimeError, SyntaxError, ValueError) as error:
            self._show_error(error)

    def default_id(self) -> str:
        return self._default_id

    def _refresh(self, default: str, selected: str) -> None:
        templates = sorted(self.library.list(), key=lambda template: (not template.builtin, template.name.casefold()))
        self.templates = {template.id: template for template in templates}
        self._default_id = default if default in self.templates else BUILTIN_VPY_TEMPLATE
        with QSignalBlocker(self.selector):
            self.selector.clear()
            for index, template in enumerate(templates):
                item = QListWidgetItem(self.selector)
                item.setData(Qt.ItemDataRole.UserRole, template.id)
                if template.id == selected:
                    self.selector.setCurrentRow(index)
            if self.selector.currentItem() is None:
                self.selector.setCurrentRow(0)
        self._mark_default()
        self._show_template()

    def _selected_template(self):
        item = self.selector.currentItem()
        return self.templates.get(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    def _mark_default(self) -> None:
        for index in range(self.selector.count()):
            item = self.selector.item(index)
            template = self.templates[item.data(Qt.ItemDataRole.UserRole)]
            label = self.t('{name} (default)').format(name=template.name) if template.id == self._default_id else template.name
            item.setText(label)
            item.setToolTip(label)

    def _select_default(self) -> None:
        template = self._selected_template()
        if template is not None:
            self._default_id = template.id
            self._mark_default()
            self.default_button.hide()
            self.selector.setFocus()

    def _show_template(self) -> None:
        template = self._selected_template()
        editable = template is not None and not template.builtin
        self.template_name.setText(template.name if template else '')
        self.builtin_label.setVisible(bool(template and template.builtin))
        self.default_button.setVisible(bool(template and template.id != self._default_id))
        self.edit_button.setVisible(editable)
        self.delete_button.setVisible(editable)
        self.preview.setPlainText(template.script if template else '')

    def _show_error(self, error) -> None:
        AnimatedMessageBox.warning(self, self.t('VPy templates'), str(error))

    def _create(self) -> None:
        selected = self._selected_template()
        self._edit_text('', selected.script if selected else '')

    def _import(self) -> None:
        path = choose_path(self, self.t('Import VPy template'), str(self.library.directory), directory=False,
                           name_filter='Python/VapourSynth (*.py *.vpy)')
        if path:
            try:
                source = Path(path)
                self._edit_text(source.stem, source.read_text(encoding='utf-8-sig'))
            except (OSError, ValueError) as error:
                self._show_error(error)

    def _edit(self) -> None:
        template = self._selected_template()
        if template is not None and not template.builtin:
            self._edit_text(template.name, template.script, template.id)

    def _edit_text(self, name: str, script: str, template_id: str | None = None) -> None:
        dialog = AnimatedDialog(self)
        dialog.setWindowTitle(self.t('VPy template'))
        dialog.resize(700, 550)
        layout = QFormLayout(dialog)
        name_edit = QLineEdit(name, dialog)
        layout.addRow(self.t('Name'), name_edit)
        editor = _TemplateCode(dialog)
        editor.setAccessibleName(self.t('VPy script'))
        editor.setPlainText(script)
        layout.addRow(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, dialog)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(self.t('Save'))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.t('Cancel'))
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)

        def save():
            try:
                template = self.library.save(name_edit.text(), editor.toPlainText(), template_id=template_id)
                self._refresh(self.default_id(), template.id)
            except (OSError, RuntimeError, SyntaxError, ValueError) as error:
                AnimatedMessageBox.warning(dialog, self.t('VPy templates'), str(error))
                return
            dialog.accept()

        buttons.accepted.connect(save)
        dialog.exec()
        dialog.deleteLater()

    def _delete(self) -> None:
        template = self._selected_template()
        if template is None or template.builtin:
            return
        prompt = AnimatedMessageBox(
            AnimatedMessageBox.Icon.Question, self.t('VPy templates'),
            self.t('Delete the VPy template {name}?').format(name=template.name), parent=self,
        )
        delete = prompt.addButton(self.t('Delete'), AnimatedMessageBox.ButtonRole.DestructiveRole)
        cancel = prompt.addButton(self.t('Cancel'), AnimatedMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(cancel)
        if supports_window_opacity():
            set_window_opacity(prompt, window_opacity(self.window()))
        prompt.exec()
        if prompt.clickedButton() == delete:
            try:
                self.library.delete(template.id)
                self._refresh(self.default_id(), BUILTIN_VPY_TEMPLATE)
            except (OSError, ValueError) as error:
                self._show_error(error)
        prompt.deleteLater()
