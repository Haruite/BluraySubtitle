import os
from typing import Optional

from PyQt6.QtCore import QEvent, QPoint, QPointF, QSettings, QStandardPaths, Qt
from PyQt6.QtGui import QCursor, QDragEnterEvent, QDragMoveEvent, QDropEvent, QWindow
from PyQt6.QtWidgets import QApplication, QGroupBox, QWidget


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

    def filter_move(self, window: QWidget, handle: QWindow, event: QDragMoveEvent) -> bool:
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
        if not isinstance(target, CustomBox) and not (target and isinstance(target.parentWidget(), CustomBox)):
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


class CustomBox(QGroupBox):  # Drag-and-drop folder input helper for boxed rows.
    def __init__(self, title: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.box_title = title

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
        if not urls or not urls[0].isLocalFile():
            event.ignore()
            return
        w: Optional[QWidget] = self
        while w and not hasattr(w, 'bdmv_folder_path'):
            w = w.parentWidget()
        if not w:
            w = self.window()
        if not w:
            return

        if self.box_title == 'Blu-ray' and hasattr(w, 'bdmv_folder_path'):
            target = w.bdmv_folder_path
        elif self.box_title == 'Subtitles' and hasattr(w, 'subtitle_folder_path'):
            target = w.subtitle_folder_path
        elif self.box_title == 'Remux' and hasattr(w, 'remux_folder_path'):
            target = w.remux_folder_path
        else:
            event.ignore()
            return
        if _accept_path_action(event):
            target.setText(os.path.normpath(urls[0].toLocalFile()))
