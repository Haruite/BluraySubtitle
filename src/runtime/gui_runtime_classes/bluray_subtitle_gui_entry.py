"""New external GUI entry class.

All external imports should use this module instead of the legacy
`bluray_subtitle_gui.py` directly. The legacy file is kept for debugging.
"""

from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtGui import QPaintEvent, QPalette
from PyQt6.QtWidgets import QApplication, QAbstractSpinBox, QComboBox, QMenu, QWidget

from ..application_log import ApplicationLog
from ..gui_runtime_split.lifecycle_and_bootstrap import LifecycleBootstrapMixin
from ..gui_runtime_split.settings_and_state import SettingsStateMixin
from ..gui_runtime_split.configuration_and_modes import ConfigurationModesMixin
from ..gui_runtime_split.output_and_tracks import OutputTracksMixin
from ..gui_runtime_split.playback_and_paths import PlaybackPathsMixin
from ..gui_runtime_split.remux_and_episode_layout import RemuxEpisodeLayoutMixin
from ..gui_runtime_split.scan_and_worker_hooks import ScanWorkerHooksMixin
from ..gui_runtime_split.actions_and_file_dialogs import ActionsAndDialogsMixin
from ..gui_runtime_split.sp_chapter_segment_logic import SpChapterSegmentLogicMixin
from ..gui_runtime_split.table_layout_and_headers import TableLayoutHeadersMixin
from ..gui_runtime_split.theme_and_i18n import ThemeI18nMixin
from ..gui_runtime_split.track_and_attachment_editing import TrackAttachmentEditingMixin
from ..gui_runtime_split.vpy_edit_and_preview import VpyEditPreviewMixin
from ..gui_runtime_split.gui_base import BluraySubtitleGuiBase
from .custom_box import FolderDragPositions
from .desktop_appearance import apply_title_bar_theme, desktop_appearance
from .widget_animations import DialogFade, animate_window_open, set_window_opacity, window_is_fading_out, window_opacity
from .window_caption import prepare_window_surface, refresh_window_caption
from .window_background import background_panel_colors


_BACKGROUND_CONTENT_STYLE = (
    'QWidget#mainToolbar QLabel,'
    'QScrollArea#contentScroll,QScrollArea#contentScroll .QWidget,'
    'QWidget#scrollContent QTableWidget,QWidget#scrollContent QLabel,'
    'QWidget#scrollContent QCheckBox,QWidget#scrollContent QRadioButton{background:transparent;}'
)


def _follows_owner_opacity(widget: QWidget) -> bool:
    return widget.windowType() == Qt.WindowType.ToolTip or (
        widget.windowType() == Qt.WindowType.Popup
        and (isinstance(widget.parentWidget(), QComboBox) or isinstance(widget, QMenu))
    )


class BluraySubtitleGUI(
    LifecycleBootstrapMixin,
    SettingsStateMixin,
    ConfigurationModesMixin,
    ThemeI18nMixin,
    TableLayoutHeadersMixin,
    VpyEditPreviewMixin,
    PlaybackPathsMixin,
    RemuxEpisodeLayoutMixin,
    OutputTracksMixin,
    TrackAttachmentEditingMixin,
    SpChapterSegmentLogicMixin,
    ActionsAndDialogsMixin,
    ScanWorkerHooksMixin,
    BluraySubtitleGuiBase,
):
    """Split GUI class composed from all migration mixins."""

    def __init__(self, application_log: ApplicationLog | None = None):
        super().__init__(application_log)
        # Paint the stylesheet background when the opacity effect renders this QWidget subclass.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._appearance_refresh = QTimer(self)
        self._appearance_refresh.setSingleShot(True)
        self._appearance_refresh.timeout.connect(self._check_platform_appearance)
        self._folder_drag = FolderDragPositions()
        QApplication.instance().installEventFilter(self)
        # Qt can polish the toolbar's popup lists while the main window is being constructed.
        for widget in QApplication.topLevelWidgets():
            if _follows_owner_opacity(widget):
                prepare_window_surface(widget)
        appearance = desktop_appearance()
        if appearance is not None:
            appearance.accent_changed.connect(self._refresh_desktop_accent)

    def _refresh_desktop_accent(self) -> None:
        if self._theme_mode != 'light':
            return
        accent = desktop_appearance().accent()
        if not accent.isValid() or accent.rgb() != QApplication.palette().color(QPalette.ColorRole.Accent).rgb():
            self._apply_theme('light')

    def _check_platform_appearance(self) -> None:
        # Platform themes can install their new palette after the desktop settings notification.
        expected = getattr(self, '_selected_palette', None)
        actual = QApplication.palette()
        roles = (QPalette.ColorRole.Accent, QPalette.ColorRole.Highlight, QPalette.ColorRole.Window)
        if expected is not None and any(actual.color(role) != expected.color(role) for role in roles):
            self._apply_theme(self._theme_mode)
            return
        font = self._content_fonts['interface']
        for current in (QApplication.font(), self.font()):
            if current.pointSizeF() != font.pointSizeF() or current.families() != font.families():
                self._apply_ui_font_size(self._ui_font_point_size)
                break

    def set_background_image(self, path: str, opacity: int, blur: int = 0) -> None:
        self._window_background.set_image(path, opacity, blur)
        self._refresh_background_panels()
        self.update()

    def _refresh_background_panels(self) -> None:
        stylesheet = ''
        if self._window_background.active:
            toolbar, panel = background_panel_colors(self._theme_mode == 'dark')
            stylesheet = _BACKGROUND_CONTENT_STYLE + (
                f'QWidget#mainToolbar{{background:{toolbar};border-radius:6px;}}'
                f'QWidget#scrollContent QGroupBox[workspaceSection="true"]{{background:{panel};}}'
            )
        if stylesheet != self.styleSheet():
            self.setStyleSheet(stylesheet)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        self._window_background.paint(self)

    def eventFilter(self, watched, event):
        event_type = event.type()
        if event_type in (QEvent.Type.DragEnter, QEvent.Type.DragMove) and watched is self.windowHandle():
            return self._folder_drag.filter_move(self, watched, event, self.disc_tasks.drop_area)
        if (event_type in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop)
                and self.disc_tasks.drop_event(watched, event)):
            return True
        if (event_type in (QEvent.Type.ApplicationPaletteChange, QEvent.Type.ApplicationFontChange, QEvent.Type.FontChange)
                and (watched is self or watched is QApplication.instance())):
            self._appearance_refresh.start(0)
        if (
            event_type in (
                QEvent.Type.KeyPress, QEvent.Type.Shortcut,
                QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
                QEvent.Type.Wheel,
            )
            and isinstance(watched, QWidget) and window_is_fading_out(watched.window())
        ):
            return True
        if (event_type in (QEvent.Type.Polish, QEvent.Type.Show, QEvent.Type.WindowTitleChange, QEvent.Type.FontChange)
                and isinstance(watched, QWidget) and getattr(watched, '_app_caption_enabled', False)):
            refresh_window_caption(watched)
        if event_type in (QEvent.Type.Polish, QEvent.Type.Show) and isinstance(watched, QWidget):
            self._apply_widget_font(watched)
            if _follows_owner_opacity(watched):
                if event_type == QEvent.Type.Polish:
                    prepare_window_surface(watched)
                elif self._window_opacity_supported():
                    parent = watched.parentWidget()
                    owner = parent.window() if parent is not None else self
                    set_window_opacity(watched, window_opacity(owner))
            elif event_type == QEvent.Type.Show and watched.isWindow() and not event.spontaneous():
                apply_title_bar_theme(watched, (watched.property('logWindowTheme') or self._theme_mode) == 'dark')
                if watched is self or isinstance(watched, DialogFade):
                    animate_window_open(watched)
        if event_type == QEvent.Type.Wheel and isinstance(watched, (QComboBox, QAbstractSpinBox)):
            # Pass wheel input to the enclosing scroll area. Popup lists scroll independently.
            event.ignore()
            return True
        return super().eventFilter(watched, event)

    def __getattribute__(self, name: str):
        """Hide base stub methods when no parent provides implementation."""
        value = super().__getattribute__(name)
        if callable(value):
            func = getattr(value, "__func__", value)
            if getattr(func, "__gui_base_stub__", False):
                raise AttributeError(f"{type(self).__name__!s} has no implemented method: {name!s}")
        return value


