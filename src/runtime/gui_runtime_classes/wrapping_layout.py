"""Wrap controls as units and keep trailing toolbar actions together where possible."""

from PyQt6.QtCore import QRect, QSize
from PyQt6.QtWidgets import QHBoxLayout, QLayout


class WrappingLayout(QLayout):
    """Keep each label beside its selector when a narrow window wraps the row."""

    def __init__(self):
        super().__init__()
        self._items = []
        self.actions_at = None
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(16)

    def addItem(self, item) -> None:
        self._items.append(item)
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if self.itemAt(index) is not None else None

    def minimumSize(self) -> QSize:
        minimum = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                minimum = minimum.expandedTo(item.minimumSize())
        return minimum

    def sizeHint(self) -> QSize:
        sizes = [item.sizeHint() for item in self._items if not item.isEmpty()]
        width = sum(size.width() for size in sizes) + max(0, len(sizes) - 1) * self.spacing()
        return QSize(width, max((size.height() for size in sizes), default=0))

    def add_pair(self, label, control) -> None:
        pair = QHBoxLayout()
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(6)
        pair.addWidget(label)
        pair.addWidget(control)
        self.addChildLayout(pair)
        self.addItem(pair)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(width)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect.width(), rect)

    def _arrange(self, width: int, rect: QRect | None = None) -> int:
        spacing = self.spacing()
        split = self.actions_at if self.actions_at is not None else len(self._items)
        actions = [item for item in self._items[split:] if not item.isEmpty()]
        action_width = sum(item.sizeHint().width() + spacing for item in actions) - spacing
        height = self.sizeHint().height()
        x = y = 0
        for item in self._items:
            if item.isEmpty():
                continue
            length = min(item.sizeHint().width(), width)
            first_action = bool(actions) and item is actions[0]
            if x and x + (action_width if first_action else length) > width:
                x = 0
                y += height + 7
            if first_action:
                x = max(x, width - action_width)
            if rect is not None:
                item.setGeometry(QRect(rect.x() + x, rect.y() + y, length, height))
            x += length + spacing
        return y + height
