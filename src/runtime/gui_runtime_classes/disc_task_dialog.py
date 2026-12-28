"""Edit one disc task without changing the live controls until Save."""

import os

from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QDialogButtonBox, QGridLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from src.core import disc_files
from src.runtime.output_files import validate_output_directory
from .custom_box import PathEdit
from .file_dialog import choose_disc_input, choose_path
from .widget_animations import AnimatedDialog, AnimatedMessageBox


class DiscTaskDialog(AnimatedDialog):
    def __init__(self, gui, name: str):
        super().__init__(gui)
        self.gui = gui
        self.setWindowTitle(gui.t('Task details'))
        self.setSizeGripEnabled(True)
        self.resize(800, 300)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(16)
        form = QGridLayout()
        form.setColumnStretch(1, 1)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(12)
        layout.addLayout(form)

        self.name = QLineEdit(name, self)
        self.name.setClearButtonEnabled(True)
        self.name.setPlaceholderText(gui.t('Use the input name'))
        name_label = QLabel(gui.t('Tab name'), self)
        name_label.setBuddy(self.name)
        form.addWidget(name_label, 0, 0)
        form.addWidget(self.name, 0, 1, 1, 3)

        self.source = PathEdit(self, directory=None, hint='Drop a folder or ISO here')
        self.subtitles = PathEdit(self)
        self.output = PathEdit(self, hint='Use the suggested output folder')
        self.source.setText(gui.bdmv_folder_path.text())
        self.subtitles.setText(gui.subtitle_folder_path.text())
        self.output.setText(gui.output_folder_path.text())
        self.original_paths = self.paths()
        self.manual_output = gui._output_context in gui._output_folder_values
        self.output.textChanged.connect(self._output_changed)
        self.source.textChanged.connect(self._source_changed)
        for row, (field, label) in enumerate((
            (self.source, gui.t('BDMV folder or ISO')),
            (self.subtitles, gui.t('Subtitle folder (optional)')),
            (self.output, gui.t('Output Folder')),
        ), 1):
            field.setClearButtonEnabled(True)
            field.setMinimumWidth(240)
            field.setAccessibleName(label)
            prompt = QLabel(label, self)
            prompt.setBuddy(field)
            form.addWidget(prompt, row, 0)
            form.addWidget(field, row, 1, 1, 1 if field is self.source else 2)
            browse = QPushButton(gui.t('Select folder'), self)
            browse.clicked.connect(lambda _, edit=field: self._browse(edit))
            form.addWidget(browse, row, 2 if field is self.source else 3)
        iso = QPushButton(gui.t('Select ISO'), self)
        iso.clicked.connect(lambda: self._browse(self.source, iso=True))
        form.addWidget(iso, 1, 3)

        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self._source_changed()
        layout.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, self)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText(gui.t('Save'))
        save.setProperty('dialogAction', 'primary')
        save.setDefault(True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(gui.t('Cancel'))
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        gui._apply_window_opacity(self)

    def paths(self) -> tuple[str, str, str]:
        return tuple(self.gui._normalize_path_input(edit.text()) for edit in (self.source, self.subtitles, self.output))

    def _browse(self, field: PathEdit, *, iso: bool = False):
        start = self.gui._normalize_path_input(field.text())
        if field is self.source:
            selected = choose_disc_input(self, start, iso=iso)
        else:
            title = 'Select Output Folder' if field is self.output else 'Select the subtitle folder'
            selected = choose_path(self, self.gui.t(title), start)
        if selected:
            field.setText(os.path.normpath(selected))

    def _output_changed(self, text: str):
        self.manual_output = bool(text.strip())

    def _source_changed(self):
        changed = self.gui._normalize_path_input(self.source.text()) != self.original_paths[0]
        if not self.manual_output:
            with QSignalBlocker(self.output):
                self.output.setText('' if changed else self.original_paths[2])
        self.hint.setText(self.gui.t(
            'Changing the input reloads this task and resets its disc selections and row edits.'
            if changed and self.original_paths[0] else
            'The tab name is for display only. Clear the output folder to use the suggested path.'
        ))

    def _save(self):
        source, subtitles, output = self.paths()
        try:
            if source != self.original_paths[0] and not (os.path.isdir(source) or disc_files.is_image(source)):
                raise ValueError(self.gui.t('Select a BDMV folder, a parent directory or an ISO image.'))
            if subtitles and subtitles != self.original_paths[1] and not os.path.isdir(subtitles):
                raise ValueError(self.gui.t('Select a folder: {path}').format(path=subtitles))
            if output and output != self.original_paths[2]:
                validate_output_directory(output)
        except (OSError, ValueError) as error:
            AnimatedMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.accept()
