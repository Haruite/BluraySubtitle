import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QTableWidgetItem

from src.runtime.stream_naming import disc_track_name


class FilePathTableWidgetItem(QTableWidgetItem):
    def __lt__(self, other):
        if isinstance(other, QTableWidgetItem):
            left = os.path.basename(self.text()).lower() if self.text() else ''
            right = os.path.basename(other.text()).lower() if other.text() else ''
            return left < right
        return super().__lt__(other)


class RelativeOutputItem(QTableWidgetItem):
    """Display the fixed relative folder while keeping only the editable leaf in the model."""

    def __init__(self, name: str, relative_source):
        self.folder = os.path.dirname(relative_source)
        self.video_suffix = ''
        super().__init__(name)

    def data(self, role):
        value = super().data(role)
        if role == Qt.ItemDataRole.DisplayRole and value and self.folder:
            return os.path.join(self.folder, value)
        return value

    def setData(self, role, value):
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole) and value and self.folder:
            if os.path.normcase(os.path.dirname(value)) == os.path.normcase(self.folder):
                value = os.path.basename(value)
        if role == Qt.ItemDataRole.EditRole and value and self.video_suffix:
            value = disc_track_name(value, self.video_suffix)
        super().setData(role, value)

    def filename(self):
        return super().data(Qt.ItemDataRole.EditRole) or ''
