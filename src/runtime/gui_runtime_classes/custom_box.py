import os

from PyQt6.QtCore import QEvent, QPoint, QPointF, QSettings, QStandardPaths, Qt
from PyQt6.QtGui import QCursor, QDragEnterEvent, QDragMoveEvent, QDropEvent, QWindow
from PyQt6.QtWidgets import QApplication, QGroupBox, QLineEdit, QWidget

from src.core.i18n import translate_text


def _kwin_xwayland_scale() -> float:
    if (QApplication.platformName() != 'xcb' or not os.environ.get('WAYLAND_DISPLAY')
            or 'kde' not in os.environ.get('XDG_CURRENT_DESKTOP', '').lower().split(':')):
        return 1.0
    path = QStandardPaths.locate(QStandardPaths.StandardLocation.GenericConfigLocation, 'kwinrc')
    if not path:
        return 1.0
    try:
        return float(QSettings(path, QSettings.Format.IniFormat).value('Xwayland/Scale', 1))
    except (TypeError, ValueError):
        return 1.0


class FolderDragPositions:
    """Correct queued Wayland-to-X11 file drags before Qt picks the target widget."""

    def __init__(self) -> None:
        self._scale = 1.0
        self._previous = QPoint()

    def filter_move(self, window: QWidget, handle: QWindow, event: QDragMoveEvent, disc_drop_area) -> bool:
        point = event.position().toPoint()
        if event.type() == QEvent.Type.DragEnter:
            self._scale = _kwin_xwayland_scale() if event.source() is None and event.mimeData().hasUrls() else 1.0
            self._previous = point
            return False
        if not self._scale > 1.0:
            return False

        previous, self._previous = self._previous, point
        distance = (point - previous).manhattanLength()
        if distance <= QApplication.startDragDistance():
            return False

        # KWin's Xvisit::sendPosition can scale an already native, queued position again.
        # Undo that step about the X11 desktop origin, not the window or the active screen.
        origin = QPointF(handle.screen().geometry().topLeft())
        zero = handle.mapFromGlobal(origin) - origin / handle.devicePixelRatio()
        candidate = (zero + (QPointF(point) - zero) / self._scale).toPoint()
        # Keep ordinary moves unless undoing the extra scale at least halves the jump.
        if (candidate - previous).manhattanLength() * 2 >= distance:
            return False
        self._previous = candidate
        target = window.childAt(candidate)
        if target is None:
            return False
        if (not isinstance(target, _PathDrop) and not isinstance(target.parentWidget(), _PathDrop)
                and disc_drop_area(target) is None):
            return False

        # The replayed position now matches _previous. Qt handles enter, leave and drop normally.
        move = QDragMoveEvent(candidate, event.possibleActions(), event.mimeData(), event.buttons(), event.modifiers())
        QApplication.sendEvent(handle, move)
        event.setDropAction(move.dropAction())
        event.setAccepted(move.isAccepted())
        return True


def _accept_path_action(event: QDropEvent) -> bool:
    # Taking a path must never tell the file manager to move the source.
    actions = event.possibleActions()
    action = (actions & Qt.DropAction.CopyAction) or (actions & Qt.DropAction.LinkAction)
    if not action:
        event.ignore()
        return False
    event.setDropAction(action)
    event.accept()
    return True


class _PathDrop:
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        # Requesting the actual URLs here blocks the XWayland drag status reply.
        if not event.mimeData().hasUrls():
            event.ignore()
            return
        _accept_path_action(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        # A move can arrive unaccepted even after the drag entered the box.
        _accept_path_action(event)

    def dropEvent(self, event: QDropEvent) -> None:
        # XWayland updates the pointer on release. Confirm a corrected hit so a real
        # jump out of the box cannot write a path based on the previous move alone.
        if (not self.rect().contains(event.position().toPoint())
                and not self.visibleRegion().contains(self.mapFromGlobal(QCursor.pos()))):
            event.ignore()
            return
        urls = event.mimeData().urls()
        if len(urls) != 1 or not urls[0].isLocalFile():
            event.ignore()
            return
        target = self.edit if isinstance(self, CustomBox) else self
        path = os.path.normpath(urls[0].toLocalFile())
        if target.directory is not None and os.path.isdir(path) != target.directory:
            event.ignore()
            return
        if _accept_path_action(event):
            target.accept_path(path)


class PathEdit(_PathDrop, QLineEdit):
    """Replace the whole path on drop, preserving the native spelling of local URLs."""

    def __init__(self, parent=None, *, directory=True, hint='', on_drop=None):
        super().__init__(parent)
        self.directory = directory
        self.on_drop = on_drop
        self.setAcceptDrops(True)
        self.setPlaceholderText(translate_text(hint or ('Drop a folder here' if directory else 'Drop a file here')))

    def accept_path(self, path: str) -> None:
        if self.on_drop is not None:
            self.on_drop(path)
        else:
            self.setText(path)


class CustomBox(_PathDrop, QGroupBox):
    """Allow the entire path row, including the button area, to accept a drop."""

    def __init__(self, parent=None, *, directory=True, hint=''):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.edit = PathEdit(self, directory=directory, hint=hint)
        self.edit.setAcceptDrops(False)
