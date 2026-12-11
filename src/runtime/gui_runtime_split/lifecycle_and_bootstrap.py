"""Target module for lifecycle/bootstrap methods of `BluraySubtitleGUI`."""

if __name__ == "__main__" and __package__ is None:
    import sys

    sys.stderr.write(
        "This file is a mixin, not an entry point. From the repository root run:\n"
        "  python -m src.main\n"
    )
    raise SystemExit(1)

import os
import sys
import time
from collections import deque
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QSize, Qt, QTimer, QCoreApplication, QThread
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget, QHBoxLayout, QLabel, QGroupBox, \
    QLineEdit, QTabBar, QRadioButton, QButtonGroup, QPushButton, QCheckBox, QSizePolicy, QScrollArea, \
    QFrame, QMenu, QStyle, QSystemTrayIcon

from src.core import APP_TITLE, BDMV_LABELS, SUBTITLE_LABELS, ENCODE_SP_LABELS
from src.core.app_config import (
    FUNCTION_PAGE_IDS, app_config_path, application_support_directory, default_app_config, load_app_config,
)
from src.runtime.vpy_templates import BUILTIN_VPY_TEMPLATE, VpyTemplateLibrary
from src.core.i18n import translate_text
from src.core.project_documentation import ProjectDocumentation, README_PAGES
from src.core.tool_paths import active_tool_paths, resolve_tool_paths
from src.core.video_format import OutputResolution
import src.core.settings as core_settings
from src.exports.utils import print_exc_terminal, third_party_notices_markdown_path
from src.runtime.application_log import ApplicationLog
from src.runtime.gui_runtime_classes.application_log_dialog import ApplicationLogDialog
from src.runtime.gui_runtime_classes.custom_box import CustomBox
from src.runtime.gui_runtime_classes.custom_table_widget import CustomTableWidget, SelectionTableWidget, StyledComboBox
from src.runtime.gui_runtime_classes.disc_table_widget import DiscTableWidget
from src.runtime.gui_runtime_classes.documentation_dialog import DocumentationDialog
from src.runtime.gui_runtime_classes.encode_devices import EncodeDeviceControls, GPU_PROBE_THREAD_TYPES
from src.runtime.gui_runtime_classes.execution_button import ExecutionButton
from src.runtime.gui_runtime_classes.file_dialog import choose_path
from src.runtime.gui_runtime_classes.opacity_slider import OpacitySlider
from src.runtime.gui_runtime_classes.startup_update_notice import StartupUpdateNotice
from src.runtime.gui_runtime_classes.scan_progress_dialog import ScanProgressDialog
from src.runtime.gui_runtime_classes.widget_animations import AnimatedMessageBox, animate_window_close, cancel_window_close
from src.runtime.gui_runtime_classes.window_background import WindowBackground
from src.runtime.gui_runtime_classes.window_caption import prepare_window_surface
from .gui_base import BluraySubtitleGuiBase


class _ToolbarPreferencesScroll(QScrollArea):
    """Keep toolbar actions visible when the appearance controls need to scroll."""

    def __init__(self, preferences: QWidget, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName('toolbarPreferencesScroll')
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setWidget(preferences)
        preferences.setAutoFillBackground(False)
        self.horizontalScrollBar().rangeChanged.connect(self.updateGeometry)

    def sizeHint(self) -> QSize:
        size = self.widget().sizeHint()
        scrollbar = self.horizontalScrollBar()
        if scrollbar.maximum() > 0:
            size.setHeight(size.height() + scrollbar.sizeHint().height())
        return size

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self.sizeHint().height())


class LifecycleBootstrapMixin(BluraySubtitleGuiBase):
    def __init__(self, application_log: ApplicationLog | None = None):
        super().__init__()
        prepare_window_surface(self)
        self.setObjectName('mainWindow')
        self._application_log = application_log
        self._log_dialog = None
        self._documentation = ProjectDocumentation(application_support_directory())
        self._documentation_dialog = None
        self._window_background = WindowBackground()
        self._app_config_path = app_config_path()
        self.vpy_templates = VpyTemplateLibrary(self._app_config_path)
        self._vpy_work = None
        self._vpy_scope = None
        self._vpy_batch_template = None
        self._vpy_rows = {}
        self._vpy_template_by_source = {}
        self._app_config_load_failed = False
        self._app_config_errors: list[Exception] = []
        try:
            self._app_config = load_app_config(self._app_config_path)
            self._resolved_tool_paths = resolve_tool_paths(self._app_config.tools, self._app_config_path.parent)
        except Exception as error:
            self._app_config = default_app_config()
            self._resolved_tool_paths = resolve_tool_paths(self._app_config.tools, self._app_config_path.parent)
            self._app_config_load_failed = True
            self._app_config_errors.append(error)
        if not self._app_config.encode.default_vpy_template_id:
            try:
                template_id = self.vpy_templates.default('').id
            except (OSError, RuntimeError, SyntaxError, ValueError) as error:
                template_id = BUILTIN_VPY_TEMPLATE
                self._app_config_errors.append(error)
            self._app_config = replace(
                self._app_config, encode=replace(self._app_config.encode, default_vpy_template_id=template_id),
            )
        active_tool_paths.set(self._resolved_tool_paths)
        self._input_folder_values: dict[int, tuple[str, str]] = {}
        self._output_folder_values = {
            3: self._app_config.paths.remux_output,
            4: self._app_config.paths.encode_output,
            5: '',
        }
        self._auto_output_folders = {3: '', 4: '', 5: ''}
        self._encode_device_by_source: dict[tuple[str, ...], str] = {}
        self._encode_resolution_by_source: dict[tuple[str, ...], OutputResolution] = {}
        self._encode_parameters_by_source: dict[tuple[str, ...], str] = {}
        self._bdmv_source_state_path = ''
        self._bdmv_load_pending = False
        self._bdmv_load_replaced = False
        self._bdmv_load_dialog = None
        self._bdmv_load_cancel_event = None
        self._bdmv_load_error = ''
        self._bdmv_table_updates = None
        self._bdmv_table_update_queue = deque()
        self._bdmv_inventory = {}
        self._disc_scan_worker = None
        self._bdmv_load_timer = QTimer(self)
        self._bdmv_load_timer.setSingleShot(True)
        self._bdmv_load_timer.setInterval(180)
        self._bdmv_load_timer.timeout.connect(self._start_bdmv_load)
        self._iso_playlist_temp = None
        self._iso_playlist_cache = {}
        self._window_geometry_restored = False
        self.altered = False
        self._sp_index_by_bdmv: dict[int, int] = {}
        self._chapter_checkbox_states: dict[str, list[bool]] = {}  # Save chapter checkbox states
        self._last_config_inputs: dict[str, object] = {}
        self._sp_scan_completed = True
        self._sp_scan_pending_function_id = None
        self._sp_scan_error = ''
        self._retired_sp_scans: list[tuple[QThread, object]] = []
        self._close_pending = False
        self._restart_for_ui_scale = False
        self.init_ui()

    def init_ui(self):
        self.setWindowTitle(APP_TITLE)
        self.setMinimumWidth(860)
        self.setMinimumHeight(600)
        self.resize(1120, 900)
        self._language_code = self._app_config.ui.language
        self._theme_mode = self._app_config.ui.theme
        core_settings.CURRENT_UI_LANGUAGE = self._language_code

        app = QApplication.instance()
        if app:
            self._default_style_name = app.style().name()
            self._default_ui_font = app.font()
            app.aboutToQuit.connect(self.cleanup_encode_vpys)

        outer_layout = QVBoxLayout()
        outer_layout.setContentsMargins(8, 8, 8, 8)
        outer_layout.setSpacing(8)
        self.content_scroll = QScrollArea(self)
        self.content_scroll.setObjectName('contentScroll')
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        if not self._app_config.ui.scale_percent:
            self.content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content_scroll.verticalScrollBar().setSingleStep(32)
        content = QWidget()
        content.setObjectName('scrollContent')
        self.layout = QVBoxLayout(content)
        self.layout.setContentsMargins(0, 0, 4, 0)
        self.layout.setSpacing(12)
        self.content_scroll.setWidget(content)

        language_row = QWidget(self)
        language_row.setObjectName('mainToolbar')
        toolbar_layout = QHBoxLayout(language_row)
        toolbar_layout.setContentsMargins(8, 0, 8, 0)
        toolbar_layout.setSpacing(6)
        toolbar_preferences = QWidget(language_row)
        language_layout = QHBoxLayout(toolbar_preferences)
        language_layout.setContentsMargins(0, 0, 0, 0)
        language_layout.setSpacing(6)
        self.language_label = QLabel('Language', language_row)
        self.language_combo = StyledComboBox(language_row)
        self.language_combo.addItem('English', 'en')
        self.language_combo.addItem(translate_text('Simplified Chinese', 'zh'), 'zh')
        self.language_combo.setCurrentIndex(0 if self._language_code == 'en' else 1)
        self.language_combo.currentIndexChanged.connect(lambda _=None: self._on_language_changed())
        language_layout.addWidget(self.language_label)
        language_layout.addWidget(self.language_combo)
        language_layout.addSpacing(12)
        self.theme_label = QLabel('Mode', language_row)
        self.theme_combo = StyledComboBox(language_row)
        self.theme_combo.addItem('Light', 'light')
        self.theme_combo.addItem('Dark', 'dark')
        self.theme_combo.addItem('Colorful', 'colorful')
        theme_index = {'light': 0, 'dark': 1, 'colorful': 2}.get(self._theme_mode, 0)
        self.theme_combo.setCurrentIndex(theme_index)
        self.theme_combo.currentIndexChanged.connect(lambda _=None: self._on_theme_changed())
        language_layout.addWidget(self.theme_label)
        language_layout.addWidget(self.theme_combo)
        language_layout.addSpacing(12)
        self.font_size_label = QLabel(self.t('UI font size'), language_row)
        self.font_size_combo = StyledComboBox(language_row)
        self.font_size_combo.addItem('6', 6)
        self.font_size_combo.addItem('7', 7)
        self.font_size_combo.addItem('8', 8)
        self.font_size_combo.addItem('9', 9)
        self.font_size_combo.addItem('10', 10)
        self.font_size_combo.addItem('11', 11)
        self.font_size_combo.addItem('12', 12)
        self.font_size_combo.addItem('13', 13)
        self.font_size_combo.addItem('14', 14)
        font_index = self.font_size_combo.findData(self._app_config.ui.font_size)
        self.font_size_combo.setCurrentIndex(font_index if font_index >= 0 else 4)
        self.font_size_combo.currentIndexChanged.connect(lambda _=None: self._on_font_size_changed())
        self._apply_ui_font_size(self._app_config.ui.font_size)
        language_layout.addWidget(self.font_size_label)
        language_layout.addWidget(self.font_size_combo)
        language_layout.addSpacing(12)
        self.opacity_label = QLabel(self.t('Opacity'), language_row)
        self.opacity_slider = OpacitySlider(Qt.Orientation.Horizontal, language_row)
        self.opacity_slider.setMinimumHeight(18)
        self.opacity_slider.setRange(60, 100)
        self.opacity_slider.setValue(self._app_config.ui.opacity)
        self.opacity_slider.setFixedWidth(140)
        self.opacity_slider.valueChanged.connect(lambda: self._apply_window_opacity())
        self.opacity_slider.sliderReleased.connect(
            lambda: self.opacity_slider.setValue(
                100 if self.opacity_slider.value() >= 99 else self.opacity_slider.value())
        )
        opacity_supported = self._window_opacity_supported()
        self.opacity_label.setVisible(opacity_supported)
        self.opacity_slider.setVisible(opacity_supported)
        self.opacity_label.setBuddy(self.opacity_slider)
        language_layout.addWidget(self.opacity_label)
        language_layout.addWidget(self.opacity_slider)
        self.third_party_notices_btn = QPushButton(self.t('Third-party notices'), language_row)
        self.third_party_notices_btn.clicked.connect(lambda _=None: self._open_third_party_notices_dialog())
        self.third_party_notices_btn.setVisible(
            (sys.platform == 'darwin' and bool(third_party_notices_markdown_path(self._language_code)))
            or bool(getattr(sys, '_bluray_freebsd_runtime', None))
            or (bool(getattr(sys, 'frozen', False)) and hasattr(sys, '_MEIPASS'))
        )
        language_layout.addWidget(self.third_party_notices_btn)
        language_layout.addStretch(1)
        toolbar_layout.addWidget(_ToolbarPreferencesScroll(toolbar_preferences, language_row), 1)
        self.documentation_button = QPushButton(self.t('Documentation'), language_row)
        self.documentation_button.clicked.connect(lambda: self.open_project_documentation())
        toolbar_layout.addWidget(self.documentation_button)
        self.view_log_button = QPushButton(self.t('View Log'), language_row)
        self.view_log_button.setEnabled(self._application_log is not None)
        self.view_log_button.clicked.connect(self._show_log_dialog)
        toolbar_layout.addWidget(self.view_log_button)
        self.settings_button = QPushButton(self.t('Settings'), language_row)
        self.settings_button.clicked.connect(lambda _=None: self._show_settings_dialog())
        toolbar_layout.addWidget(self.settings_button)
        self.exit_button = QPushButton(self.t('Exit'), language_row)
        self.exit_button.clicked.connect(self._exit_application)
        toolbar_layout.addWidget(self.exit_button)
        outer_layout.addWidget(language_row)
        self._startup_update_notice = StartupUpdateNotice(self._start_program_update, self)
        outer_layout.addWidget(self._startup_update_notice)
        outer_layout.addWidget(self.content_scroll, 1)

        tray_icon = self.windowIcon()
        if tray_icon.isNull():
            tray_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self._tray_icon = QSystemTrayIcon(tray_icon, self)
        self._tray_icon.setToolTip(APP_TITLE)
        tray_menu = QMenu(self)
        self._tray_show_action = tray_menu.addAction(self.t('Show main window'), self._restore_from_tray)
        self._tray_exit_action = tray_menu.addAction(self.t('Exit'), self._exit_application)
        self._tray_icon.setContextMenu(tray_menu)
        self._tray_icon.activated.connect(self._on_tray_activated)
        if self._application_log is not None:
            self._log_error_timer = QTimer(self)
            self._log_error_timer.timeout.connect(self._check_log_file_error)
            self._log_error_timer.start(500)

        self.subtitle_folder_path = QLineEdit()
        self.subtitle_folder_path.setMinimumWidth(200)

        self.function_tabbar = QTabBar(self)
        self.function_tabbar.setObjectName('functionTabbar')
        self.function_tabbar.setAccessibleName(self.t('Function'))
        self.function_tabbar.setExpanding(True)
        self.function_tabbar.setMovable(False)
        self.function_tabbar.setDocumentMode(True)
        self.function_tabbar.addTab(self.t("Blu-ray Remux"))
        self.function_tabbar.addTab(self.t("Blu-ray Encode"))
        self.function_tabbar.addTab(self.t("Blu-ray DIY"))
        self.function_tabbar.addTab(self.t("Merge Subtitles"))
        self.function_tabbar.addTab(self.t("Add Chapters To MKV"))
        self._function_id_order = [3, 4, 5, 1, 2]
        startup_function_id = FUNCTION_PAGE_IDS[self._app_config.startup.function_page]
        self.function_tabbar.setCurrentIndex(self._function_id_order.index(startup_function_id))
        self._selected_function_id = startup_function_id
        self.function_tabbar.currentChanged.connect(lambda _=None: self.on_select_function())
        self.layout.addWidget(self.function_tabbar)

        self.diy_mode_row = QWidget(self)
        self.diy_mode_row.setProperty("noMargin", True)
        diy_mode_layout = QHBoxLayout()
        diy_mode_layout.setContentsMargins(8, 0, 8, 0)
        diy_mode_layout.setSpacing(6)
        self.diy_mode_row.setLayout(diy_mode_layout)
        self.diy_mode_label = QLabel("Select:", self.diy_mode_row)
        self.diy_simple_radio = QRadioButton("Simple DIY", self.diy_mode_row)
        self.diy_advanced_radio = QRadioButton("Advanced DIY", self.diy_mode_row)
        self.diy_simple_radio.setChecked(True)
        diy_mode_layout.addWidget(self.diy_mode_label)
        diy_mode_layout.addWidget(self.diy_simple_radio)
        diy_mode_layout.addWidget(self.diy_advanced_radio)
        diy_mode_layout.addStretch(1)
        diy_mode_group = QButtonGroup(self.diy_mode_row)
        diy_mode_group.addButton(self.diy_simple_radio)
        diy_mode_group.addButton(self.diy_advanced_radio)
        self._diy_mode_group = diy_mode_group
        self.diy_simple_radio.toggled.connect(lambda _=None: self.on_select_function(force=True, keep_inputs=True, keep_state=True))
        self.diy_advanced_radio.toggled.connect(lambda _=None: self.on_select_function(force=True, keep_inputs=True, keep_state=True))
        self.diy_mode_row.setVisible(self.get_selected_function_id() == 5)
        self.layout.addWidget(self.diy_mode_row)

        mode_row = QWidget(self)
        mode_row.setProperty("noMargin", True)
        mode_layout = QHBoxLayout()
        mode_layout.setContentsMargins(8, 0, 8, 0)
        mode_layout.setSpacing(6)
        mode_row.setLayout(mode_layout)

        self.series_mode_radio = QRadioButton("Series mode", mode_row)
        self.movie_mode_radio = QRadioButton("Movie mode", mode_row)
        if self._app_config.startup.episode_mode == 'movie':
            self.movie_mode_radio.setChecked(True)
        else:
            self.series_mode_radio.setChecked(True)

        mode_layout.addWidget(self.series_mode_radio)

        self.episode_length_container = QWidget(mode_row)
        episode_length_layout = QHBoxLayout()
        episode_length_layout.setContentsMargins(0, 0, 0, 0)
        episode_length_layout.setSpacing(4)
        self.episode_length_container.setLayout(episode_length_layout)
        episode_length_layout.addWidget(QLabel("（", self.episode_length_container))
        episode_length_layout.addWidget(QLabel("Approx. episode length (minutes):", self.episode_length_container))
        self.approx_episode_minutes_combo = StyledComboBox(self.episode_length_container)
        self.approx_episode_minutes_combo.setEditable(True)
        self.approx_episode_minutes_combo.addItems(["3", "24", "50"])
        self.approx_episode_minutes_combo.setCurrentText("24")
        self.approx_episode_minutes_combo.setMinimumWidth(120)
        self._adjust_combo_width_to_contents(self.approx_episode_minutes_combo, padding=54, min_width=120,
                                             max_width=220)
        episode_length_layout.addWidget(self.approx_episode_minutes_combo)
        episode_length_layout.addWidget(QLabel("）", self.episode_length_container))
        mode_layout.addWidget(self.episode_length_container)

        mode_layout.addSpacing(8)
        mode_layout.addWidget(self.movie_mode_radio)
        mode_layout.addStretch(1)

        mode_group = QButtonGroup(mode_row)
        mode_group.addButton(self.series_mode_radio)
        mode_group.addButton(self.movie_mode_radio)
        self._mode_group = mode_group

        def update_episode_length_enabled_state():
            enabled = self.series_mode_radio.isChecked()
            self.approx_episode_minutes_combo.setEnabled(enabled)
            try:
                self._update_trim_copyright_tail_checkbox_for_episode_movie_mode()
            except Exception:
                pass
            self._apply_episode_mode_to_table2()
            if self.get_selected_function_id() in (3, 4, 5):
                try:
                    self._refresh_table1_remux_cmds()
                except Exception:
                    pass

        self.series_mode_radio.toggled.connect(update_episode_length_enabled_state)
        self.movie_mode_radio.toggled.connect(update_episode_length_enabled_state)
        update_episode_length_enabled_state()

        self.episode_mode_row = mode_row
        self.episode_mode_row.setVisible(self.get_selected_function_id() in (1, 3, 4, 5))
        self.approx_episode_minutes_combo.activated.connect(
            lambda _=None: self._rebuild_configuration_for_function_34())
        self.approx_episode_minutes_combo.lineEdit().editingFinished.connect(
            self._rebuild_configuration_for_function_34)
        self.layout.addWidget(self.episode_mode_row)

        bdmv = QWidget()
        bdmv_top = QVBoxLayout()
        bdmv_top.setContentsMargins(8, 2, 8, 6)
        bdmv_top.setSpacing(4)
        bdmv.setLayout(bdmv_top)

        self.bdmv_path_row = QWidget(self)
        self.bdmv_path_row.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        bdmv_path_outer = QHBoxLayout(self.bdmv_path_row)
        bdmv_path_outer.setContentsMargins(0, 0, 0, 0)
        bdmv_path_outer.setSpacing(4)
        self.bdmv_path_label = QLabel('Select the BDMV folder', self.bdmv_path_row)
        bdmv_path_outer.addWidget(self.bdmv_path_label, alignment=Qt.AlignmentFlag.AlignVCenter)

        bluray_path_box = CustomBox('Blu-ray', self)
        bluray_path_box.setProperty('sourcePathBox', True)
        self.bluray_path_box = bluray_path_box
        h_layout = QHBoxLayout()
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(4)
        bluray_path_box.setLayout(h_layout)
        self.bdmv_folder_path = QLineEdit()
        self.bdmv_folder_path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.bdmv_folder_path.setMinimumWidth(200)
        self.bdmv_folder_path.setAcceptDrops(False)
        button1 = QPushButton('Select')
        button1.clicked.connect(self.select_bdmv_folder)
        button1_open = QPushButton('Open')
        button1_open.clicked.connect(lambda _=None: self.open_folder_path(self.bdmv_folder_path.text()))
        h_layout.addWidget(self.bdmv_folder_path)
        h_layout.addWidget(button1)
        h_layout.addWidget(button1_open)
        bdmv_path_outer.addWidget(bluray_path_box, 1)
        self.layout.addWidget(self.bdmv_path_row)

        remux_path_box = CustomBox('Remux', self)
        remux_path_box.setProperty('sourcePathBox', True)
        remux_layout = QHBoxLayout()
        remux_layout.setContentsMargins(0, 0, 0, 0)
        remux_layout.setSpacing(4)
        remux_path_box.setLayout(remux_layout)
        self.remux_folder_path = QLineEdit()
        self.remux_folder_path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.remux_folder_path.setMinimumWidth(200)
        self.remux_folder_path.setAcceptDrops(False)
        self._remux_folder_revision = 0
        self._remux_folder_debounce = QTimer(self)
        self._remux_folder_debounce.setSingleShot(True)
        self._remux_folder_debounce.setInterval(150)
        self._remux_folder_debounce.timeout.connect(self._populate_encode_from_remux_folder)
        self.remux_folder_path.textChanged.connect(self._on_remux_folder_path_changed)
        remux_btn = QPushButton('Select')
        remux_btn.clicked.connect(self.select_remux_folder)
        remux_btn_open = QPushButton('Open')
        remux_btn_open.clicked.connect(lambda _=None: self.open_folder_path(self.remux_folder_path.text()))
        remux_layout.addWidget(self.remux_folder_path)
        remux_layout.addWidget(remux_btn)
        remux_layout.addWidget(remux_btn_open)
        self.remux_path_box = remux_path_box
        self.remux_path_box.setVisible(False)
        bdmv_path_outer.addWidget(remux_path_box, 1)

        label1_container = QWidget(self)
        self.label1_container = label1_container
        label1_layout = QVBoxLayout()
        label1_layout.setContentsMargins(0, 0, 0, 0)
        label1_layout.setSpacing(0)
        label1_container.setLayout(label1_layout)
        self.label1 = QLabel('Select folder', self)
        self.label1.setText(self.t('Select folder'))

        encode_source_row = QWidget(self)
        encode_source_layout = QHBoxLayout()
        encode_source_layout.setContentsMargins(0, 0, 0, 0)
        encode_source_layout.setSpacing(8)
        encode_source_row.setLayout(encode_source_layout)
        encode_source_layout.addWidget(self.label1)
        self.encode_source_bdmv_radio = QRadioButton('Blu-ray', encode_source_row)
        self.encode_source_remux_radio = QRadioButton('Remux', encode_source_row)
        self.encode_source_bdmv_radio.setChecked(True)
        encode_source_layout.addWidget(self.encode_source_bdmv_radio)
        encode_source_layout.addWidget(self.encode_source_remux_radio)
        encode_source_layout.addStretch(1)
        self.encode_source_row = encode_source_row
        self.encode_source_row.setVisible(self.get_selected_function_id() == 4)
        self._encode_input_mode = 'bdmv'

        def on_encode_source_changed(checked: bool):
            if not checked:
                return
            self._encode_input_mode = 'remux' if self.encode_source_remux_radio.isChecked() else 'bdmv'
            self._remux_folder_debounce.stop()
            self._cancel_subtitle_folder_scan()
            try:
                self._apply_encode_input_mode_ui()
                if self._encode_input_mode != 'remux':
                    self.on_subtitle_folder_path_change()
            except Exception:
                print_exc_terminal()

        self.encode_source_bdmv_radio.toggled.connect(on_encode_source_changed)
        self.encode_source_remux_radio.toggled.connect(on_encode_source_changed)
        label1_layout.addWidget(bdmv)

        bdmv_body = QWidget(bdmv)
        v_layout = QVBoxLayout(bdmv_body)
        v_layout.setContentsMargins(0, 0, 0, 0)
        v_layout.setSpacing(4)

        select_all_tracks_row = QWidget(self)
        select_all_tracks_layout = QHBoxLayout()
        select_all_tracks_layout.setContentsMargins(0, 0, 0, 0)
        select_all_tracks_layout.setSpacing(8)
        select_all_tracks_row.setLayout(select_all_tracks_layout)
        self.select_all_tracks_checkbox = QCheckBox(self.t('Select all tracks'), select_all_tracks_row)
        self.select_all_tracks_checkbox.setChecked(False)
        self.select_all_tracks_checkbox.toggled.connect(self._on_select_all_tracks_toggled)
        select_all_tracks_layout.addWidget(self.select_all_tracks_checkbox)
        self.trim_copyright_tail_checkbox = QCheckBox(self.t('Trim copyright bumper'), select_all_tracks_row)
        self.trim_copyright_tail_checkbox.setChecked(True)
        self.trim_copyright_tail_checkbox.toggled.connect(self._on_trim_copyright_tail_toggled)
        select_all_tracks_layout.addWidget(self.trim_copyright_tail_checkbox)
        self.mux_dolby_vision_checkbox = QCheckBox(self.t('Mux Dolby Vision'), select_all_tracks_row)
        self.mux_dolby_vision_checkbox.setChecked(True)
        select_all_tracks_layout.addWidget(self.mux_dolby_vision_checkbox)
        self.remux_flac_checkbox = QCheckBox(
            self.t('Convert lossless audio to FLAC'), select_all_tracks_row
        )
        self.remux_flac_checkbox.setChecked(True)
        self.remux_flac_checkbox.setVisible(self.get_selected_function_id() == 3)
        select_all_tracks_layout.addWidget(self.remux_flac_checkbox)
        select_all_tracks_layout.addStretch(1)
        self.select_all_tracks_row = select_all_tracks_row
        self.layout.addWidget(select_all_tracks_row)

        self.table1 = DiscTableWidget()
        self.table1.setObjectName('table1')
        self.table1.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table1.setColumnCount(len(BDMV_LABELS))
        self._set_table_headers(self.table1, BDMV_LABELS)
        self.table1.discsChanged.connect(self.on_disc_table_changed)
        self.bdmv_folder_path.textChanged.connect(self.on_bdmv_folder_path_change)
        self.table1_section, self.table1_description = self._create_table_section(
            self.table1, 'Sources and playlists',
            'Check the discs to process. Drag the row numbers or disc names to set episode order. '
            'Review regenerated outputs after changing the selection or order.',
            480,
        )
        v_layout.addWidget(self.table1_section)
        bdmv_top.addWidget(bdmv_body, 1)
        try:
            idx = self.layout.indexOf(self.episode_mode_row)
            if idx >= 0:
                self.layout.insertWidget(idx, self.encode_source_row)
            else:
                self.layout.insertWidget(1, self.encode_source_row)
        except Exception:
            self.layout.insertWidget(1, self.encode_source_row)

        subtitle = QWidget()
        subtitle_inner_layout = QVBoxLayout()
        subtitle_inner_layout.setContentsMargins(8, 2, 8, 6)
        subtitle_inner_layout.setSpacing(12)
        subtitle.setLayout(subtitle_inner_layout)

        label2_container = QWidget(self)
        self.label2_container = label2_container
        self._label2_outer_layout = QVBoxLayout()
        self._label2_outer_layout.setContentsMargins(0, 0, 0, 0)
        self._label2_outer_layout.setSpacing(0)
        label2_container.setLayout(self._label2_outer_layout)

        self.subtitle_hint_row = QWidget(label2_container)
        subtitle_hint_outer = QHBoxLayout(self.subtitle_hint_row)
        subtitle_hint_outer.setContentsMargins(8, 2, 8, 0)
        subtitle_hint_outer.setSpacing(4)
        self.subtitle_formats_hint_label = QLabel(self.t('Supports ass/ssa/srt/sup formats'), self.subtitle_hint_row)
        subtitle_hint_outer.addWidget(self.subtitle_formats_hint_label)
        self.subtitle_convert_checkbox = QCheckBox(self.t('Convert srt -> ass -> sup'), self.subtitle_hint_row)
        self.subtitle_convert_checkbox.setChecked(False)
        subtitle_hint_outer.addWidget(self.subtitle_convert_checkbox)
        self.subtitle_bluray_compat_checkbox = QCheckBox(self.t('Blu-ray compatible'), self.subtitle_hint_row)
        self.subtitle_bluray_compat_checkbox.setChecked(False)
        self.subtitle_bluray_compat_checkbox.toggled.connect(lambda _=None: self._save_simple_diy_subtitle_config())
        subtitle_hint_outer.addWidget(self.subtitle_bluray_compat_checkbox)
        subtitle_hint_outer.addStretch(1)

        self.subtitle_label_row = QWidget(label2_container)
        subtitle_label_outer = QHBoxLayout(self.subtitle_label_row)
        subtitle_label_outer.setContentsMargins(8, 2, 8, 0)
        subtitle_label_outer.setSpacing(4)
        self.label2 = QLabel('Select the subtitle folder', self)
        subtitle_label_outer.addWidget(self.label2)
        subtitle_label_outer.addStretch(1)

        self.subtitle_path_row = QWidget(label2_container)
        subtitle_path_outer = QHBoxLayout(self.subtitle_path_row)
        subtitle_path_outer.setContentsMargins(8, 2, 8, 2)
        subtitle_path_outer.setSpacing(4)

        subtitle_path_box = CustomBox('Subtitles', self)
        subtitle_path_box.setProperty('subtitlePathBox', True)
        h_layout = QHBoxLayout()
        h_layout.setContentsMargins(3, 3, 3, 3)
        h_layout.setSpacing(4)
        subtitle_path_box.setLayout(h_layout)
        self.subtitle_folder_path = QLineEdit()
        self.subtitle_folder_path.setMinimumWidth(200)
        self.subtitle_folder_path.setAcceptDrops(False)
        button2 = QPushButton('Select')
        button2.clicked.connect(self.select_subtitle_folder)
        button2_open = QPushButton('Open')
        button2_open.clicked.connect(lambda _=None: self.open_folder_path(self.subtitle_folder_path.text()))
        h_layout.addWidget(self.subtitle_folder_path)
        h_layout.addWidget(button2)
        h_layout.addWidget(button2_open)
        self.subtitle_path_box = subtitle_path_box
        subtitle_path_outer.addWidget(subtitle_path_box, 1)
        self.simple_diy_sub_lang_label = QLabel(self.t('Language'), self.subtitle_path_row)
        self.simple_diy_sub_lang_label.setVisible(False)
        subtitle_path_outer.addWidget(self.simple_diy_sub_lang_label)
        self.simple_diy_sub_lang_combo = StyledComboBox(self.subtitle_path_row)
        self.simple_diy_sub_lang_combo.addItems(['und', 'chi', 'eng', 'jpn'])
        self.simple_diy_sub_lang_combo.setEditable(True)
        self.simple_diy_sub_lang_combo.setCurrentText('eng')
        self.simple_diy_sub_lang_combo.setVisible(False)
        self.simple_diy_sub_lang_combo.currentIndexChanged.connect(
            lambda _=None: self._save_simple_diy_subtitle_config()
        )
        subtitle_path_outer.addWidget(self.simple_diy_sub_lang_combo)
        self.simple_diy_remove_sub_row_btn = QPushButton('-', self.subtitle_path_row)
        self.simple_diy_remove_sub_row_btn.setFixedWidth(28)
        self.simple_diy_remove_sub_row_btn.setVisible(False)
        subtitle_path_outer.addWidget(self.simple_diy_remove_sub_row_btn)
        self.simple_diy_add_sub_row_btn = QPushButton('+', self.subtitle_path_row)
        self.simple_diy_add_sub_row_btn.setFixedWidth(28)
        self.simple_diy_add_sub_row_btn.setVisible(False)
        subtitle_path_outer.addWidget(self.simple_diy_add_sub_row_btn)
        self.subtitle_formats_hint_label.setVisible(False)
        self.subtitle_convert_checkbox.setVisible(False)
        self.subtitle_hint_row.setVisible(False)

        self.simple_diy_extra_sub_rows = QWidget(label2_container)
        self.simple_diy_extra_sub_rows_layout = QVBoxLayout(self.simple_diy_extra_sub_rows)
        self.simple_diy_extra_sub_rows_layout.setContentsMargins(8, 0, 8, 0)
        self.simple_diy_extra_sub_rows_layout.setSpacing(4)
        self.simple_diy_extra_sub_rows.setVisible(False)
        self._simple_diy_sub_rows: list[dict[str, object]] = []

        def _default_diy_sub_lang() -> str:
            return 'chi' if getattr(self, '_language_code', 'en') == 'zh' else 'eng'

        def _refresh_simple_diy_sub_row_buttons():
            rows = [None] + list(self._simple_diy_sub_rows)
            last_idx = len(rows) - 1
            for i, row_info in enumerate(rows):
                if i == 0:
                    add_btn = self.simple_diy_add_sub_row_btn
                    del_btn = self.simple_diy_remove_sub_row_btn
                else:
                    add_btn = row_info.get('add_btn')
                    del_btn = row_info.get('del_btn')
                if add_btn:
                    add_btn.setVisible(i == last_idx)
                if del_btn:
                    del_btn.setVisible(i == last_idx and len(rows) > 1)

        def _add_simple_diy_sub_row():
            row = QWidget(self.simple_diy_extra_sub_rows)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(4)
            box = CustomBox('Subtitle', row)
            box.setProperty('subtitlePathBox', True)
            h = QHBoxLayout()
            h.setContentsMargins(3, 3, 3, 3)
            h.setSpacing(4)
            box.setLayout(h)
            edit = QLineEdit()
            edit.setMinimumWidth(200)
            btn_sel = QPushButton('Select')
            btn_open = QPushButton('Open')
            def _pick_folder(target_edit: QLineEdit):
                picked = choose_path(self, self.t('Select folder'), target_edit.text().strip())
                if picked:
                    target_edit.setText(os.path.normpath(picked))
            btn_sel.clicked.connect(lambda _=None, e=edit: _pick_folder(e))
            btn_open.clicked.connect(lambda _=None, e=edit: self.open_folder_path(e.text()))
            h.addWidget(edit)
            h.addWidget(btn_sel)
            h.addWidget(btn_open)
            lang_label = QLabel(self.t('Language'), row)
            lang = StyledComboBox(row)
            lang.addItems(['und', 'chi', 'eng', 'jpn'])
            lang.setEditable(True)
            lang.setCurrentText(_default_diy_sub_lang())
            lang.currentIndexChanged.connect(lambda _=None: self._save_simple_diy_subtitle_config())
            btn_del = QPushButton('-', row)
            btn_del.setFixedWidth(28)
            btn_add = QPushButton('+', row)
            btn_add.setFixedWidth(28)
            btn_add.clicked.connect(_add_simple_diy_sub_row)
            def _remove_this_row():
                try:
                    self.simple_diy_extra_sub_rows_layout.removeWidget(row)
                except Exception:
                    pass
                row.setParent(None)
                row.deleteLater()
                self._simple_diy_sub_rows = [x for x in self._simple_diy_sub_rows if x.get('row') is not row]
                _refresh_simple_diy_sub_row_buttons()
                self._save_simple_diy_subtitle_config()
            btn_del.clicked.connect(_remove_this_row)
            row_layout.addWidget(box, 1)
            row_layout.addWidget(lang_label)
            row_layout.addWidget(lang)
            row_layout.addWidget(btn_del)
            row_layout.addWidget(btn_add)
            self.simple_diy_extra_sub_rows_layout.addWidget(row)
            self._simple_diy_sub_rows.append({
                'row': row,
                'edit': edit,
                'lang': lang,
                'lang_label': lang_label,
                'add_btn': btn_add,
                'del_btn': btn_del,
            })
            edit.textChanged.connect(lambda _=None: self._save_simple_diy_subtitle_config())
            _refresh_simple_diy_sub_row_buttons()
            self._save_simple_diy_subtitle_config()

        self.simple_diy_add_sub_row_btn.clicked.connect(_add_simple_diy_sub_row)
        self.simple_diy_remove_sub_row_btn.clicked.connect(
            lambda _=None: (
                self._simple_diy_sub_rows and
                self._simple_diy_sub_rows[-1].get('del_btn') and
                self._simple_diy_sub_rows[-1]['del_btn'].click()
            )
        )
        self.subtitle_folder_path.textChanged.connect(lambda _=None: self._save_simple_diy_subtitle_config())
        self.simple_diy_sub_lang_combo.setCurrentText(_default_diy_sub_lang())
        _refresh_simple_diy_sub_row_buttons()

        self.track_scope_row = QWidget(label2_container)
        track_scope_outer = QHBoxLayout(self.track_scope_row)
        track_scope_outer.setContentsMargins(8, 0, 8, 2)
        track_scope_outer.setSpacing(4)
        self.track_scope_label = QLabel(self.t('Track edit scope:'), self.track_scope_row)
        self.track_scope_main_radio = QRadioButton(self.t('Main mpls'), self.track_scope_row)
        self.track_scope_all_radio = QRadioButton(self.t('All'), self.track_scope_row)
        self.track_scope_all_radio.setChecked(True)
        self.track_scope_main_radio.toggled.connect(
            lambda _=None: self.on_bdmv_folder_path_change() if self.get_selected_function_id() == 5 else None
        )
        self.track_scope_all_radio.toggled.connect(
            lambda _=None: self.on_bdmv_folder_path_change() if self.get_selected_function_id() == 5 else None
        )
        track_scope_outer.addWidget(self.track_scope_label)
        track_scope_outer.addWidget(self.track_scope_main_radio)
        track_scope_outer.addWidget(self.track_scope_all_radio)
        track_scope_outer.addStretch(1)
        self.track_scope_row.setVisible(False)

        self.table2 = CustomTableWidget(self, self.on_subtitle_drop)
        self.table2.setObjectName('table2')
        self.table2.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._set_compact_table(self.table2, row_height=22, header_height=22)
        self.table2.setColumnCount(len(SUBTITLE_LABELS))
        self._set_table_headers(self.table2, SUBTITLE_LABELS)
        self._set_table2_subtitle_column_order()
        self.table2.horizontalHeader().setSectionsClickable(False)
        self.table2.cellMenuCreated.connect(self.on_subtitle_menu)
        self.table2.cellMenuCreated.connect(lambda menu, index: self._add_encode_row_actions(self.table2, menu, index))
        self.table2.model().dataChanged.connect(self._on_main_output_name_changed)
        self.subtitle_folder_path.textChanged.connect(self.on_subtitle_folder_path_change)
        self._subtitle_scan_debounce = QTimer(self)
        self._subtitle_scan_debounce.setSingleShot(True)
        self._subtitle_scan_debounce.setInterval(250)
        self._subtitle_scan_debounce.timeout.connect(self._start_subtitle_folder_scan)
        self._pending_subtitle_folder = ''
        self._chapter_combo_debounce = QTimer(self)
        self._chapter_combo_debounce.setSingleShot(True)
        self._chapter_combo_debounce.setInterval(120)
        self._chapter_combo_debounce.timeout.connect(self._run_chapter_combo_update)
        self._pending_chapter_combo_index = -1
        self.table3 = SelectionTableWidget(self)
        self.table3.setObjectName('table3')
        self.table3.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._set_compact_table(self.table3, row_height=22, header_height=22)
        self.table3.setColumnCount(len(ENCODE_SP_LABELS))
        self._set_table_headers(self.table3, ENCODE_SP_LABELS)
        self.table3.horizontalHeader().setSectionsClickable(False)
        self.table3.horizontalHeader().setSectionsMovable(False)
        self._updating_sp_table = False
        self.table3.itemChanged.connect(self._on_table3_item_changed)
        self.table3.cellMenuCreated.connect(lambda menu, index: self._add_encode_row_actions(self.table3, menu, index))
        self.table2_section, self.table2_description = self._create_table_section(
            self.table2, 'Main outputs',
            'One row per main output. Adjust chapter ranges, output names and optional subtitles.',
            360,
        )
        self.table3_section, self.table3_description = self._create_table_section(
            self.table3, 'Bonus features (SP)',
            'Select the bonus features to output, then review their names and tracks. Encode also offers VPy editing and preview.',
            360,
        )
        self._sp_selection_row = QWidget(self.table3_section)
        self._sp_selection_row.setObjectName('spSelectionRow')
        sp_selection_layout = QHBoxLayout(self._sp_selection_row)
        sp_selection_layout.setContentsMargins(0, 0, 0, 0)
        for text, selected in (('Select all', True), ('Deselect all', False), ('Restore default selection', None)):
            button = QPushButton(self.t(text), self._sp_selection_row)
            button.clicked.connect(lambda _checked=False, selected=selected: self._set_sp_selection(selected))
            sp_selection_layout.addWidget(button)
        sp_selection_layout.addStretch()
        self.table3_section.layout().insertWidget(1, self._sp_selection_row)
        self.table3_section.setVisible(False)
        subtitle_inner_layout.addWidget(self.table2_section)
        subtitle_inner_layout.addWidget(self.table3_section)

        self._subtitle_tables_host = subtitle
        self._label2_outer_layout.addWidget(subtitle)

        label1_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        label2_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        bdmv.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        subtitle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.layout.addWidget(label1_container)
        self.layout.addWidget(label2_container)

        self.encode_box = QGroupBox('Encode', self)
        self.encode_box.setObjectName('encodeBox')
        self.encode_box.setProperty('workspaceSection', True)
        self.encode_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.encode_box.setVisible(False)
        self.init_encode_box()
        self.layout.addWidget(self.encode_box)

        self.checkbox1 = QCheckBox("Complete Blu-ray Folder")
        self.checkbox1.setChecked(True)
        merge_options_row = QWidget(self)
        merge_options_row.setProperty("noMargin", True)
        merge_options_layout = QHBoxLayout()
        merge_options_layout.setContentsMargins(8, 0, 8, 0)
        merge_options_layout.setSpacing(6)
        merge_options_row.setLayout(merge_options_layout)
        merge_options_layout.addWidget(self.checkbox1)
        merge_options_layout.addSpacing(12)

        self.subtitle_suffix_label = QLabel("Add suffix", merge_options_row)
        merge_options_layout.addWidget(self.subtitle_suffix_label)
        self.subtitle_suffix_combo = StyledComboBox(merge_options_row)
        self.subtitle_suffix_combo.setEditable(True)
        self.subtitle_suffix_combo.setMinimumWidth(160)
        merge_options_layout.addWidget(self.subtitle_suffix_combo)
        merge_options_layout.addStretch(1)
        self.merge_options_row = merge_options_row
        self.merge_options_row.setVisible(self.get_selected_function_id() == 1)
        self._refresh_subtitle_suffix_options()
        self.layout.addWidget(self.merge_options_row)
        output_path_row = QWidget(self)
        output_path_row.setProperty("noMargin", True)
        output_path_layout = QHBoxLayout()
        output_path_layout.setContentsMargins(8, 0, 8, 0)
        output_path_layout.setSpacing(4)
        output_path_row.setLayout(output_path_layout)
        output_path_layout.addWidget(QLabel("Output Folder", self))
        self.output_folder_path = QLineEdit()
        self.output_folder_path.setMinimumWidth(200)
        self.output_folder_path.setAcceptDrops(False)
        self.output_folder_path.setText(
            self._output_folder_values.get(self.get_selected_function_id(), '')
        )
        self._remux_cmd_refresh_timer = QTimer(self)
        self._remux_cmd_refresh_timer.setSingleShot(True)
        self._remux_cmd_refresh_timer.setInterval(300)
        self._remux_cmd_refresh_timer.timeout.connect(
            lambda: self._refresh_table1_remux_cmds()
            if not self._bdmv_load_pending and self.get_selected_function_id() in (3, 4, 5) else None)
        self.output_folder_path.textChanged.connect(lambda _=None: self._remux_cmd_refresh_timer.start())
        self._vpy_binding_timer = QTimer(self)
        self._vpy_binding_timer.setSingleShot(True)
        self._vpy_binding_timer.setInterval(120)
        self._vpy_binding_timer.timeout.connect(self._refresh_encode_vpy_bindings)
        self.output_folder_path.textChanged.connect(lambda _=None: self._vpy_binding_timer.start())

        def schedule_vpy_binding(table, item):
            labels = table.property('columnKeys') or ()
            column = item.column()
            if 0 <= column < len(labels) and labels[column] in ('output_name', 'sub_path'):
                self._vpy_binding_timer.start()

        for table in (self.table2, self.table3):
            table.itemChanged.connect(partial(schedule_vpy_binding, table))
        if hasattr(self, '_sub_pack_group'):
            self._sub_pack_group.buttonToggled.connect(lambda _button, checked: (
                self._vpy_binding_timer.start() if checked else None
            ))
        button_output = QPushButton("Select")
        button_output.clicked.connect(self.select_output_folder)
        button_output_open = QPushButton("Open")
        button_output_open.clicked.connect(lambda _=None: self.open_folder_path(self.output_folder_path.text()))
        output_path_layout.addWidget(self.output_folder_path)
        output_path_layout.addWidget(button_output)
        output_path_layout.addWidget(button_output_open)
        self.output_folder_row = output_path_row
        self.output_folder_row.setVisible(self.get_selected_function_id() in (3, 4, 5))
        self.layout.addWidget(self.output_folder_row)
        self.exe_button = ExecutionButton("Generate Subtitles")
        self.exe_button.setObjectName('primaryAction')
        self.exe_button.clicked.connect(self.main)
        outer_layout.addWidget(self.exe_button)
        self.bottom_message_label = QLabel('', self)
        self.bottom_message_label.setStyleSheet('color: #007BFF;')
        self.bottom_message_label.setVisible(False)
        self.layout.addWidget(self.bottom_message_label)

        self.setLayout(outer_layout)
        self._available_track_selection_config: dict[str, dict[str, list[str]]] = {}
        self._track_selection_config: dict[str, dict[str, list[str]]] = {}
        self._track_convert_config: dict[str, dict[str, str]] = {}
        self._track_lossless_audio_config: dict[str, dict[str, str]] = {}
        self._track_language_config: dict[str, dict[str, str]] = {}
        self._reposition_subtitle_path_box()
        self._apply_saved_ui_preferences()
        # Qt uses the widget palette when creating the native window frame.
        self.ensurePolished()
        self._apply_saved_encode_defaults()
        # Table2 is initially constructed for subtitle mode, so initialize the configured startup page explicitly.
        try:
            self.on_select_function(force=True, keep_inputs=True, keep_state=False)
        except Exception:
            pass
        try:
            self._restore_window_geometry()
        except Exception as error:
            self._app_config_load_failed = True
            self._app_config_errors.append(error)
        if self._app_config_errors:
            errors = '\n'.join(str(error) for error in self._app_config_errors)
            QTimer.singleShot(0, lambda: self._show_app_config_error('load', errors))

    def _show_log_dialog(self) -> None:
        if self._application_log is None:
            return
        if self._log_dialog is None:
            self._log_dialog = ApplicationLogDialog(self._application_log)
            self._log_dialog.setFont(self.font())
            self._apply_widget_font(self._log_dialog.output)
            ui = self._app_config.ui
            self._log_dialog.set_line_limit(ui.log_line_limit)
            self._apply_log_dialog_theme()
            self._log_dialog.set_background_image(ui.log_background_path, ui.log_background_opacity, ui.log_background_blur)
            self._log_dialog.finished.connect(self._save_log_window_geometry)
        cancel_window_close(self._log_dialog)
        if not self._log_dialog.isVisible():
            # Native moves do not suppress QDialog's automatic placement on show.
            self._restore_saved_window_geometry(self._log_dialog, self._app_config.window.log_geometry)
        self._apply_window_opacity(self._log_dialog)
        self._present_window(self._log_dialog)

    @staticmethod
    def _present_window(window: QWidget) -> None:
        if window.isMinimized():
            window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
        elif (QApplication.platformName().startswith('wayland') and window.isVisible()
              and not window.isActiveWindow()):
            # xdg-shell does not report minimization. Remap on an explicit request to reopen.
            window.hide()
        window.show()
        window.raise_()
        window.activateWindow()

    def _restore_from_tray(self) -> None:
        if self._close_pending:
            return
        cancel_window_close(self)
        self._present_window(self)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._restore_from_tray()

    def _exit_application(self) -> None:
        if not self._close_pending:
            self._close_pending = True
            self.close()

    def _check_log_file_error(self) -> None:
        error = self._application_log.take_file_error()
        if error is not None:
            warning = AnimatedMessageBox(
                AnimatedMessageBox.Icon.Warning, self.t('View Log'),
                self.t('Could not save the log file. {error}').format(error=error), parent=self,
            )
            warning.setModal(False)
            warning.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            warning.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
            warning.setTextFormat(Qt.TextFormat.PlainText)
            self._apply_window_opacity(warning)
            warning.show()

    def _reposition_subtitle_path_box(self):
        outer = getattr(self, '_label2_outer_layout', None)
        hint_row = getattr(self, 'subtitle_hint_row', None)
        label_row = getattr(self, 'subtitle_label_row', None)
        row = getattr(self, 'subtitle_path_row', None)
        extra_rows = getattr(self, 'simple_diy_extra_sub_rows', None)
        scope_row = getattr(self, 'track_scope_row', None)
        host = getattr(self, '_subtitle_tables_host', None)
        if outer is None or row is None or host is None:
            return
        if hint_row is not None and outer.indexOf(hint_row) >= 0:
            outer.removeWidget(hint_row)
        if label_row is not None and outer.indexOf(label_row) >= 0:
            outer.removeWidget(label_row)
        if outer.indexOf(row) >= 0:
            outer.removeWidget(row)
        if extra_rows is not None and outer.indexOf(extra_rows) >= 0:
            outer.removeWidget(extra_rows)
        if scope_row is not None and outer.indexOf(scope_row) >= 0:
            outer.removeWidget(scope_row)
        idx_host = outer.indexOf(host)
        if idx_host < 0:
            if hint_row is not None:
                outer.insertWidget(0, hint_row)
            insert_base = 1 if hint_row is not None else 0
            if label_row is not None:
                outer.insertWidget(insert_base, label_row)
                insert_base += 1
            outer.insertWidget(insert_base, row)
            if extra_rows is not None:
                outer.insertWidget(insert_base + 1, extra_rows)
            if scope_row is not None:
                outer.insertWidget(insert_base + (2 if extra_rows is not None else 1), scope_row)
            return
        if self.get_selected_function_id() in (3, 4, 5):
            if hint_row is not None:
                outer.insertWidget(idx_host + 1, hint_row)
                if label_row is not None:
                    outer.insertWidget(idx_host + 2, label_row)
                outer.insertWidget(idx_host + (3 if label_row is not None else 2), row)
                if extra_rows is not None:
                    outer.insertWidget(idx_host + (4 if label_row is not None else 3), extra_rows)
                if scope_row is not None:
                    offset = (5 if (label_row is not None and extra_rows is not None)
                              else 4 if (label_row is not None or extra_rows is not None) else 3)
                    outer.insertWidget(idx_host + offset, scope_row)
            else:
                if label_row is not None:
                    outer.insertWidget(idx_host + 1, label_row)
                outer.insertWidget(idx_host + (2 if label_row is not None else 1), row)
                if extra_rows is not None:
                    outer.insertWidget(idx_host + (3 if label_row is not None else 2), extra_rows)
                if scope_row is not None:
                    offset = (4 if (label_row is not None and extra_rows is not None)
                              else 3 if (label_row is not None or extra_rows is not None) else 2)
                    outer.insertWidget(idx_host + offset, scope_row)
        else:
            if hint_row is not None:
                outer.insertWidget(idx_host, hint_row)
                if label_row is not None:
                    outer.insertWidget(idx_host + 1, label_row)
                outer.insertWidget(idx_host + (2 if label_row is not None else 1), row)
                if extra_rows is not None:
                    outer.insertWidget(idx_host + (3 if label_row is not None else 2), extra_rows)
                if scope_row is not None:
                    offset = (4 if (label_row is not None and extra_rows is not None)
                              else 3 if (label_row is not None or extra_rows is not None) else 2)
                    outer.insertWidget(idx_host + offset, scope_row)
            else:
                if label_row is not None:
                    outer.insertWidget(idx_host, label_row)
                outer.insertWidget(idx_host + (1 if label_row is not None else 0), row)
                if extra_rows is not None:
                    outer.insertWidget(idx_host + (2 if label_row is not None else 1), extra_rows)
                if scope_row is not None:
                    offset = (3 if (label_row is not None and extra_rows is not None)
                              else 2 if (label_row is not None or extra_rows is not None) else 1)
                    outer.insertWidget(idx_host + offset, scope_row)

    def _save_simple_diy_subtitle_config(self):
        try:
            if self.get_selected_function_id() != 5:
                return
            if not (getattr(self, 'diy_simple_radio', None) and self.diy_simple_radio.isChecked()):
                return
            rows = []
            main_path = (self.subtitle_folder_path.text() or '').strip()
            main_lang = (self.simple_diy_sub_lang_combo.currentText() or 'und').strip() if getattr(
                self, 'simple_diy_sub_lang_combo', None) else 'und'
            bluray_compat = bool(
                getattr(self, 'subtitle_bluray_compat_checkbox', None)
                and self.subtitle_bluray_compat_checkbox.isChecked()
            )
            if main_path or main_lang:
                rows.append({
                    'path': main_path,
                    'language': main_lang or 'und',
                    'bluray_compatible': bluray_compat,
                })
            for row_info in getattr(self, '_simple_diy_sub_rows', []):
                edit = row_info.get('edit')
                combo = row_info.get('lang')
                p = (edit.text() or '').strip() if edit else ''
                l = (combo.currentText() or 'und').strip() if combo else 'und'
                if p or l:
                    rows.append({
                        'path': p,
                        'language': l or 'und',
                        'bluray_compatible': bluray_compat,
                    })
            self._simple_diy_subtitle_config = rows
        except Exception:
            pass

    def open_project_documentation(self, page: Path | None = None) -> None:
        if self._documentation_dialog is None:
            self._documentation_dialog = DocumentationDialog(self, self._documentation, self._theme_mode)
            if page is None:
                page = README_PAGES[self._language_code == 'zh']
        dialog = self._documentation_dialog
        if page is not None:
            dialog.open_page(page)
        self._apply_window_opacity(dialog)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def closeEvent(self, event):
        minimize_to_tray = (
            not self._close_pending
            and self._tray_icon.isVisible()
            and QSystemTrayIcon.isSystemTrayAvailable()
            and not QApplication.instance().isSavingSession()
        )
        if not minimize_to_tray:
            self._close_pending = True
            self.encode_assistant.close()
            for controls in self.findChildren(EncodeDeviceControls):
                controls.cancel_probe()
            self._bdmv_load_timer.stop()
            if self._bdmv_load_cancel_event is not None:
                self._bdmv_load_cancel_event.set()
            if self._bdmv_load_dialog is not None:
                self._finish_bdmv_load()
            active_threads = [thread for thread in self.findChildren(QThread) if thread.isRunning()]
            if active_threads:
                self.setEnabled(False)
                for name in (
                        '_current_cancel_event',
                        '_sp_scan_cancel_event',
                        '_subtitle_scan_cancel_event',
                ):
                    cancel_event = getattr(self, name, None)
                    if cancel_event is not None:
                        cancel_event.set()
                for thread in active_threads:
                    if isinstance(thread, GPU_PROBE_THREAD_TYPES):
                        thread.cancel.set()
                    thread.requestInterruption()
                    thread.quit()
                event.ignore()
                QTimer.singleShot(100, self.close)
                return

        if animate_window_close(self, self.close):
            if not minimize_to_tray and self._log_dialog is not None:
                self._log_dialog.close()
            event.ignore()
            return

        try:
            self._save_application_state()
        except Exception as error:
            self._show_app_config_error('save', error)
        if minimize_to_tray:
            event.ignore()
            self.hide()
            return

        self._tray_icon.hide()
        if self._documentation_dialog is not None:
            self._documentation_dialog.close()
        self.cleanup_encode_vpys()
        if self._iso_playlist_temp is not None:
            self._iso_playlist_temp.cleanup()
            self._iso_playlist_temp = None
            self._iso_playlist_cache.clear()
        if self._log_dialog is not None:
            self._log_dialog.close()
        event.accept()
        if not self.isVisible():
            if self._log_dialog is not None and self._log_dialog.isVisible():
                self._log_dialog.finished.connect(QCoreApplication.quit)
            else:
                QTimer.singleShot(0, QCoreApplication.quit)
        print('[BluraySubtitle] window close accepted', flush=True)
        return


    def _begin_delayed_busy(self, label_text: str, minimum_delay_sec: float = 2.0) -> dict[str, object]:
        return {
            'start': time.time(),
            'delay': float(minimum_delay_sec),
            'text': str(label_text or ''),
            'dialog': None,
        }

    def _tick_delayed_busy(
            self, state: Optional[dict[str, object]], text: Optional[str] = None, *, modal: bool = False,
    ):
        if not isinstance(state, dict):
            return
        if text:
            state['text'] = str(text)
        if self._bdmv_load_dialog is not None:
            if text:
                self._bdmv_load_dialog.setLabelText(text)
            return
        dlg = state.get('dialog')
        if dlg is None and (time.time() - float(state.get('start') or 0.0)) >= float(state.get('delay') or 2.0):
            dlg = ScanProgressDialog(self, str(state.get('text') or self.t('Loading...')), show_delay_ms=None)
            dlg.setWindowModality(Qt.WindowModality.ApplicationModal if modal else Qt.WindowModality.NonModal)
            self._apply_window_opacity(dlg)
            dlg.show()
            state['dialog'] = dlg
        elif dlg is not None and text:
            try:
                dlg.setLabelText(str(state.get('text') or ''))
            except Exception:
                pass
        try:
            QCoreApplication.processEvents()
        except Exception:
            pass

    def _end_delayed_busy(self, state: Optional[dict[str, object]]):
        if not isinstance(state, dict):
            return
        dlg = state.get('dialog')
        if dlg is not None:
            try:
                dlg.finish()
            except Exception:
                pass
