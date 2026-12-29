"""Target module for lifecycle/bootstrap methods of `BluraySubtitleGUI`."""

if __name__ == "__main__" and __package__ is None:
    import sys

    sys.stderr.write(
        "This file is a mixin, not an entry point. From the repository root run:\n"
        "  python -m src.main\n"
    )
    raise SystemExit(1)

import sys
import time
from collections import deque
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, QCoreApplication, QThread
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget, QHBoxLayout, QLabel, \
    QTabBar, QRadioButton, QPushButton, QCheckBox, QSizePolicy, QScrollArea, \
    QFrame, QMenu, QStyle, QSystemTrayIcon

from src.core import APP_TITLE, BDMV_LABELS, EPISODE_LABELS, ENCODE_SP_LABELS
from src.core.app_config import (
    FUNCTION_PAGES, app_config_path, application_support_directory, default_app_config, load_app_config,
)
from src.runtime.vpy_templates import BUILTIN_VPY_TEMPLATE, VpyTemplateLibrary
from src.core.project_documentation import ProjectDocumentation, README_PAGES
from src.core.tool_paths import active_tool_paths, resolve_tool_paths
import src.core.settings as core_settings
from src.exports.utils import print_exc_terminal, third_party_notices_markdown_path
from src.runtime.application_log import ApplicationLog
from src.runtime.chapter_files import ChapterMode, SidecarFormat
from src.runtime.gui_runtime_classes.application_log_dialog import ApplicationLogDialog
from src.runtime.gui_runtime_classes.custom_box import CustomBox, PathEdit
from src.runtime.gui_runtime_classes.custom_table_widget import (
    CustomTableWidget, SelectionTableWidget, StyledComboBox, UiLanguageCombo,
)
from src.runtime.gui_runtime_classes.disc_table_widget import DiscTableWidget
from src.runtime.gui_runtime_classes.disc_tasks import DiscTasks, init_source_state
from src.runtime.gui_runtime_classes.encode_assistant import EncodeAssistant
from src.runtime.gui_runtime_classes.file_matching import FileMatching
from src.runtime.gui_runtime_classes.diy_page import DiyPage, DiyTabs
from src.runtime.gui_runtime_classes.documentation_dialog import DocumentationDialog
from src.runtime.gui_runtime_classes.encode_devices import EncodeDeviceControls, GPU_PROBE_THREAD_TYPES
from src.runtime.gui_runtime_classes.execution_button import ExecutionButton
from src.runtime.gui_runtime_classes.opacity_slider import OpacitySlider
from src.runtime.gui_runtime_classes.wrapping_layout import WrappingLayout
from src.runtime.gui_runtime_classes.startup_update_notice import StartupUpdateNotice
from src.runtime.gui_runtime_classes.track_file_panel import TrackFilePanel
from src.runtime.gui_runtime_classes.scan_progress_dialog import ScanProgressDialog
from src.runtime.gui_runtime_classes.widget_animations import AnimatedMessageBox, animate_window_close, cancel_window_close
from src.runtime.gui_runtime_classes.window_background import WindowBackground
from src.runtime.gui_runtime_classes.window_caption import prepare_window_surface
from .gui_base import BluraySubtitleGuiBase


class LifecycleBootstrapMixin(BluraySubtitleGuiBase):
    def __init__(self, application_log: ApplicationLog | None = None):
        super().__init__()
        prepare_window_surface(self)
        self.setObjectName('mainWindow')
        self._application_log = application_log
        self._displayed_messages = None
        self._log_dialog = None
        self._documentation = ProjectDocumentation(application_support_directory())
        self._documentation_dialog = None
        self._window_background = WindowBackground()
        self._app_config_path = app_config_path()
        self.vpy_templates = VpyTemplateLibrary(self._app_config_path)
        self._vpy_work = None
        init_source_state(self)
        self._vpy_batch_template = None
        self._app_config_load_failed = False
        self._app_config_errors: list[Exception] = []
        try:
            self._app_config = load_app_config(self._app_config_path)
            self._resolved_tool_paths = resolve_tool_paths(
                self._app_config.tools, self._app_config_path.parent,
                discover_qaac=self._app_config.encode.check_qaac or self._app_config.audio.aac_encoder == "qaac",
            )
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
        self._output_parents = {
            3: self._app_config.paths.remux_output,
            4: self._app_config.paths.encode_output,
        }
        self._output_context = None
        self._bdmv_load_pending = False
        self._bdmv_load_replaced = False
        self._bdmv_load_dialog = None
        self._bdmv_load_cancel_event = None
        self._bdmv_load_error = ''
        self._bdmv_table_updates = None
        self._bdmv_table_update_queue = deque()
        self._disc_scan_worker = None
        self._bdmv_load_timer = QTimer(self)
        self._bdmv_load_timer.setSingleShot(True)
        self._bdmv_load_timer.setInterval(180)
        self._bdmv_load_timer.timeout.connect(self._start_bdmv_load)
        self._window_geometry_restored = False
        self._pending_chapter_edit = None
        self._sp_scan_pending_function_id = None
        self._retired_sp_scans: list[tuple[QThread, object]] = []
        self._close_pending = False
        self._restart_for_ui_scale = False
        self.init_ui()

    def init_ui(self):
        self.setWindowTitle(APP_TITLE)
        self.setMinimumWidth(860)
        self.setMinimumHeight(600)
        self.resize(1120, 900)
        # Capture the original labels before applying the saved language to the completed window.
        self._language_code = 'en'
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
        toolbar = QVBoxLayout(language_row)
        toolbar.setContentsMargins(8, 0, 8, 0)
        toolbar_layout = WrappingLayout()
        toolbar_layout.setSpacing(9)
        toolbar.addLayout(toolbar_layout)
        self.language_label = QLabel('Language', language_row)
        self.language_combo = UiLanguageCombo(language_row)
        self.language_combo.currentIndexChanged.connect(lambda _=None: self._on_language_changed())
        toolbar_layout.add_pair(self.language_label, self.language_combo)
        self.theme_label = QLabel('Mode', language_row)
        self.theme_combo = StyledComboBox(language_row)
        self.theme_combo.addItem('Light', 'light')
        self.theme_combo.addItem('Dark', 'dark')
        self.theme_combo.addItem('Colorful', 'colorful')
        theme_index = {'light': 0, 'dark': 1, 'colorful': 2}.get(self._theme_mode, 0)
        self.theme_combo.setCurrentIndex(theme_index)
        self.theme_combo.currentIndexChanged.connect(lambda _=None: self._on_theme_changed())
        toolbar_layout.add_pair(self.theme_label, self.theme_combo)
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
        toolbar_layout.add_pair(self.font_size_label, self.font_size_combo)
        self.opacity_label = QLabel(self.t('Opacity'), language_row)
        self.opacity_slider = OpacitySlider(Qt.Orientation.Horizontal, language_row)
        self.opacity_slider.setMinimumHeight(18)
        self.opacity_slider.setRange(60, 100)
        self.opacity_slider.setValue(self._app_config.ui.opacity)
        self.opacity_slider.setMinimumWidth(76)
        self.opacity_slider.setMaximumWidth(140)
        self.opacity_slider.valueChanged.connect(lambda: self._apply_window_opacity())
        self.opacity_slider.sliderReleased.connect(
            lambda: self.opacity_slider.setValue(
                100 if self.opacity_slider.value() >= 99 else self.opacity_slider.value())
        )
        opacity_supported = self._window_opacity_supported()
        self.opacity_label.setVisible(opacity_supported)
        self.opacity_slider.setVisible(opacity_supported)
        self.opacity_label.setBuddy(self.opacity_slider)
        toolbar_layout.add_pair(self.opacity_label, self.opacity_slider)
        toolbar_layout.actions_at = toolbar_layout.count()
        self.third_party_notices_btn = QPushButton(self.t('Third-party notices'), language_row)
        self.third_party_notices_btn.clicked.connect(lambda _=None: self._open_third_party_notices_dialog())
        self.third_party_notices_btn.setVisible(
            (sys.platform == 'darwin' and bool(third_party_notices_markdown_path(self._language_code)))
            or bool(getattr(sys, '_bluray_freebsd_runtime', None))
            or (bool(getattr(sys, 'frozen', False)) and hasattr(sys, '_MEIPASS'))
        )
        toolbar_layout.addWidget(self.third_party_notices_btn)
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

        self.function_tabbar = QTabBar(self)
        self.function_tabbar.setObjectName('functionTabbar')
        self.function_tabbar.setAccessibleName(self.t('Function'))
        self.function_tabbar.setExpanding(True)
        self.function_tabbar.setMovable(False)
        self.function_tabbar.setDocumentMode(True)
        for key, function_id, title in FUNCTION_PAGES:
            index = self.function_tabbar.addTab(self.t(title))
            self.function_tabbar.setTabData(index, function_id)
            if key == self._app_config.startup.function_page:
                self.function_tabbar.setCurrentIndex(index)
        self._selected_function_id = self.get_selected_function_id()
        self.function_tabbar.currentChanged.connect(lambda _=None: self.on_select_function())
        self.layout.addWidget(self.function_tabbar)

        self.remux_mode_row = QWidget(self)
        self.remux_mode_row.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        modes = QHBoxLayout(self.remux_mode_row)
        modes.setContentsMargins(8, 0, 8, 0)
        direct = QRadioButton('Remux', self.remux_mode_row)
        direct.setChecked(True)
        self.demux_radio = QRadioButton('Demux', self.remux_mode_row)
        self.mux_files_radio = QRadioButton(self.t('Mux track files'), self.remux_mode_row)
        for radio in (direct, self.demux_radio, self.mux_files_radio):
            modes.addWidget(radio)
            radio.toggled.connect(lambda checked: self._apply_remux_mode(switched=True) if checked else None)
        self.export_chapters_checkbox = QCheckBox(self.t('Export chapters'), self.remux_mode_row)
        self.export_chapters_checkbox.setChecked(True)
        self.export_chapters_checkbox.toggled.connect(lambda _: self._recompute_sp_output_names())
        modes.addWidget(self.export_chapters_checkbox)
        self.preserve_mvc_checkbox = QCheckBox(self.t('Preserve native 3D (MVC)'), self.remux_mode_row)
        self.preserve_mvc_checkbox.setChecked(True)
        self.preserve_mvc_checkbox.hide()
        modes.addWidget(self.preserve_mvc_checkbox)
        modes.addStretch(1)
        self.layout.addWidget(self.remux_mode_row)

        self.episode_length_row = QWidget(self)
        self.episode_length_row.setProperty("noMargin", True)
        length_layout = QHBoxLayout(self.episode_length_row)
        length_layout.setContentsMargins(8, 0, 8, 0)
        length_layout.setSpacing(6)
        length_layout.addWidget(QLabel("Approx. episode length (minutes):", self.episode_length_row))
        self.approx_episode_minutes_combo = StyledComboBox(self.episode_length_row)
        self.approx_episode_minutes_combo.setEditable(True)
        self.approx_episode_minutes_combo.setInsertPolicy(StyledComboBox.InsertPolicy.NoInsert)
        self.approx_episode_minutes_combo.setCompleter(None)
        self.approx_episode_minutes_combo.setToolTip(self.t(
            'Auto-detect uses the disc menu and chapter structure. Enter minutes, such as 11.2, to override it.'))
        self.approx_episode_minutes_combo.addItems([self.t("Auto-detect"), "3", "24", "50"])
        self.approx_episode_minutes_combo.setMinimumWidth(120)
        self._adjust_combo_width_to_contents(self.approx_episode_minutes_combo, padding=54, min_width=120,
                                             max_width=220)
        length_layout.addWidget(self.approx_episode_minutes_combo)
        length_layout.addStretch(1)
        self.approx_episode_minutes_combo.activated.connect(
            lambda _=None: self._rebuild_configuration_for_function_34())
        self.approx_episode_minutes_combo.lineEdit().editingFinished.connect(
            self._rebuild_configuration_for_function_34)
        self.layout.addWidget(self.episode_length_row)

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

        bluray_path_box = CustomBox(self, directory=None, hint='Drop a folder or ISO here')
        bluray_path_box.setProperty('sourcePathBox', True)
        self.bluray_path_box = bluray_path_box
        h_layout = QHBoxLayout()
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(4)
        bluray_path_box.setLayout(h_layout)
        self.bdmv_folder_path = bluray_path_box.edit
        self.bdmv_folder_path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.bdmv_folder_path.setMinimumWidth(200)
        button1 = QPushButton('Select')
        button1.clicked.connect(self.select_bdmv_folder)
        self.iso_button = QPushButton(self.t("Select ISO"))
        self.iso_button.clicked.connect(lambda: self.select_bdmv_folder(iso=True))
        button1_open = QPushButton('Open')
        button1_open.clicked.connect(lambda _=None: self.open_folder_path(self.bdmv_folder_path.text()))
        h_layout.addWidget(self.bdmv_folder_path)
        h_layout.addWidget(button1)
        h_layout.addWidget(self.iso_button)
        h_layout.addWidget(button1_open)
        bdmv_path_outer.addWidget(bluray_path_box, 1)
        self.layout.addWidget(self.bdmv_path_row)

        remux_path_box = CustomBox(self)
        remux_path_box.setProperty('sourcePathBox', True)
        remux_layout = QHBoxLayout()
        remux_layout.setContentsMargins(0, 0, 0, 0)
        remux_layout.setSpacing(4)
        remux_path_box.setLayout(remux_layout)
        self.remux_folder_path = remux_path_box.edit
        self.remux_folder_path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.remux_folder_path.setMinimumWidth(200)
        self._matroska_scan = None
        self._matroska_inputs = {}
        self._matroska_edits = {}
        self._matroska_error = ''
        self.remux_folder_path.on_drop = self._set_remux_folder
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
        self.encode_source_demux_radio = QRadioButton('Demux', encode_source_row)
        self.encode_source_bdmv_radio.setChecked(True)
        encode_source_layout.addWidget(self.encode_source_bdmv_radio)
        encode_source_layout.addWidget(self.encode_source_remux_radio)
        encode_source_layout.addWidget(self.encode_source_demux_radio)
        encode_source_layout.addStretch(1)
        self.encode_source_row = encode_source_row
        self.encode_source_row.setVisible(self.get_selected_function_id() == 4)
        self._encode_input_mode = 'bdmv'

        def on_encode_source_changed(checked: bool):
            if not checked:
                return
            self.disc_tasks.leave()
            self._encode_input_mode = ('demux' if self.encode_source_demux_radio.isChecked()
                                       else 'remux' if self.encode_source_remux_radio.isChecked() else 'bdmv')
            self._sync_output_folder()
            self._remux_folder_debounce.stop()
            self._cancel_subtitle_folder_scan()
            try:
                self._apply_encode_input_mode_ui()
                if self._encode_input_mode == 'bdmv':
                    self.disc_tasks.enter()
            except Exception:
                print_exc_terminal()

        self.encode_source_bdmv_radio.toggled.connect(on_encode_source_changed)
        self.encode_source_remux_radio.toggled.connect(on_encode_source_changed)
        self.encode_source_demux_radio.toggled.connect(on_encode_source_changed)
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
        self.auto_trim_checkbox = QCheckBox(self.t('Automatically trim extra content'), select_all_tracks_row)
        self.auto_trim_checkbox.setChecked(True)
        self.auto_trim_checkbox.toggled.connect(self._on_auto_trim_toggled)
        select_all_tracks_layout.addWidget(self.auto_trim_checkbox)
        self.mux_dolby_vision_checkbox = QCheckBox(self.t('Mux Dolby Vision'), select_all_tracks_row)
        self.mux_dolby_vision_checkbox.setChecked(True)
        select_all_tracks_layout.addWidget(self.mux_dolby_vision_checkbox)
        self.stereo_label = QLabel(self.t('3D output'), select_all_tracks_row)
        self.stereo_combo = StyledComboBox(select_all_tracks_row)
        self.stereo_label.hide()
        self.stereo_combo.hide()
        self.stereo_combo.addItem('2D', '2d')
        self.stereo_combo.addItem(self.t('Side by side'), 'sbs')
        self.stereo_combo.addItem(self.t('Top and bottom'), 'tab')
        self.stereo_combo.setToolTip(self.t(
            'Applies to MVC sources only. Each eye keeps the selected resolution. The left eye comes first.'
        ))
        self.stereo_label.setBuddy(self.stereo_combo)
        select_all_tracks_layout.addWidget(self.stereo_label)
        select_all_tracks_layout.addWidget(self.stereo_combo)
        self.remux_flac_checkbox = QCheckBox(
            self.t('Convert lossless audio to FLAC'), select_all_tracks_row
        )
        self.remux_flac_checkbox.setChecked(True)
        self.remux_flac_checkbox.setVisible(self.get_selected_function_id() == 3)
        select_all_tracks_layout.addWidget(self.remux_flac_checkbox)
        select_all_tracks_layout.addStretch(1)
        self.select_all_tracks_row = select_all_tracks_row
        self.layout.addWidget(select_all_tracks_row)

        self._init_disc_tables(EPISODE_LABELS)
        self.bdmv_folder_path.textChanged.connect(self.on_bdmv_folder_path_change)
        v_layout.addWidget(self.table1_section)
        bdmv_top.addWidget(bdmv_body, 1)
        try:
            idx = self.layout.indexOf(self.episode_length_row)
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

        subtitle_label_row = QWidget(label2_container)
        subtitle_label_outer = QHBoxLayout(subtitle_label_row)
        subtitle_label_outer.setContentsMargins(8, 2, 8, 0)
        subtitle_label_outer.setSpacing(4)
        self.label2 = QLabel('Select the subtitle folder', self)
        subtitle_label_outer.addWidget(self.label2)
        subtitle_label_outer.addStretch(1)

        subtitle_path_row = QWidget(label2_container)
        subtitle_path_outer = QHBoxLayout(subtitle_path_row)
        subtitle_path_outer.setContentsMargins(8, 2, 8, 2)
        subtitle_path_outer.setSpacing(4)

        subtitle_path_box = CustomBox(self)
        subtitle_path_box.setProperty('subtitlePathBox', True)
        h_layout = QHBoxLayout()
        h_layout.setContentsMargins(3, 3, 3, 3)
        h_layout.setSpacing(4)
        subtitle_path_box.setLayout(h_layout)
        self.subtitle_folder_path = subtitle_path_box.edit
        self.subtitle_folder_path.setMinimumWidth(200)
        button2 = QPushButton('Select')
        button2.clicked.connect(self.select_subtitle_folder)
        button2_open = QPushButton('Open')
        button2_open.clicked.connect(lambda _=None: self.open_folder_path(self.subtitle_folder_path.text()))
        h_layout.addWidget(self.subtitle_folder_path)
        h_layout.addWidget(button2)
        h_layout.addWidget(button2_open)
        subtitle_path_outer.addWidget(subtitle_path_box, 1)

        self.subtitle_path_rows = (subtitle_label_row, subtitle_path_row)
        self._label2_outer_layout.addWidget(subtitle_label_row)
        self._label2_outer_layout.addWidget(subtitle_path_row)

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
        subtitle_inner_layout.addWidget(self.table2_section)
        subtitle_inner_layout.addWidget(self.table3_section)

        self._subtitle_tables_host = subtitle
        self._label2_outer_layout.addWidget(subtitle)

        label1_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        label2_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        bdmv.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        subtitle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.layout.addWidget(label1_container)
        self.track_file_panel = TrackFilePanel(self)
        self.layout.addWidget(self.track_file_panel, 1)
        self.layout.addWidget(label2_container)

        self.encode_assistant = EncodeAssistant(self)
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
        self.chapter_modes = {
            ChapterMode.EXTERNAL: QRadioButton(self.t('Create external chapter file'), merge_options_row),
            ChapterMode.KEEP: QRadioButton(self.t('Edit file, keep existing chapters'), merge_options_row),
            ChapterMode.REPLACE: QRadioButton(self.t('Edit file, replace existing chapters'), merge_options_row),
        }
        external = self.chapter_modes[ChapterMode.EXTERNAL]
        external.setChecked(True)
        self.chapter_format = StyledComboBox(merge_options_row)
        self.chapter_format.addItem('PBF (mpv / PotPlayer)', SidecarFormat.PBF)
        self.chapter_format.addItem('FFmetadata (mpv)', SidecarFormat.FFMETADATA)
        self.chapter_format.addItem('Matroska XML (mpv)', SidecarFormat.XML)
        self.chapter_format.setAccessibleName(self.t('External chapter format'))
        self.chapter_format.setSizeAdjustPolicy(StyledComboBox.SizeAdjustPolicy.AdjustToContents)
        self.chapter_format.hide()
        external.toggled.connect(self.chapter_format.setEnabled)
        external.setToolTip(self.t(
            'PotPlayer reads PBF bookmarks. With the supplied script, mpv and mpv-lazy load PBF, FFmetadata or Matroska XML.'
        ))
        self.chapter_modes[ChapterMode.KEEP].setToolTip(self.t(
            'Use the new chapters by default and keep existing editions.'))
        for option in self.chapter_modes.values():
            option.hide()
            merge_options_layout.addWidget(option)
            if option is external:
                merge_options_layout.addWidget(self.chapter_format)
        merge_options_layout.addSpacing(10)
        self.chapter_undo_path = self._app_config_path.with_name('chapter-undo.json')
        self.undo_chapters_button = QPushButton(self.t('Undo last chapter edit'))
        self.undo_chapters_button.setToolTip(self.t('Restore chapters in the last batch edited in place.'))
        self.undo_chapters_button.setEnabled(self.chapter_undo_path.is_file())
        self.undo_chapters_button.clicked.connect(self.undo_chapters)
        self.undo_chapters_button.hide()
        merge_options_layout.addWidget(self.undo_chapters_button)
        merge_options_layout.addSpacing(12)

        self.subtitle_suffix_label = QLabel(self.t('Suffix for untagged files'), merge_options_row)
        merge_options_layout.addWidget(self.subtitle_suffix_label)
        self.subtitle_suffix_combo = StyledComboBox(merge_options_row)
        self.subtitle_suffix_combo.setEditable(True)
        self.subtitle_suffix_combo.setMinimumWidth(160)
        merge_options_layout.addWidget(self.subtitle_suffix_combo)
        merge_options_layout.addStretch(1)
        self.merge_options_row = merge_options_row
        self.merge_options_row.setVisible(self.get_selected_function_id() == 1)
        self._refresh_subtitle_suffix_options()
        self.match_panels = {mode: FileMatching(self, mode) for mode in (1, 2)}
        for panel in self.match_panels.values():
            subtitle_inner_layout.addWidget(panel.section)
        self.subtitle_suffix_combo.currentTextChanged.connect(self.match_panels[1].rematch)
        self.layout.addWidget(self.merge_options_row)
        output_path_row = QWidget(self)
        output_path_row.setProperty("noMargin", True)
        output_path_layout = QHBoxLayout()
        output_path_layout.setContentsMargins(8, 0, 8, 0)
        output_path_layout.setSpacing(4)
        output_path_row.setLayout(output_path_layout)
        output_path_layout.addWidget(QLabel("Output Folder", self))
        self.output_folder_path = PathEdit(
            hint='Enter the full output path or drop a parent folder here', on_drop=self._sync_output_folder,
        )
        self.output_folder_path.setMinimumWidth(200)
        self.output_folder_path.textEdited.connect(self._edit_output_folder)
        for option in (self.mux_dolby_vision_checkbox, self.remux_flac_checkbox):
            option.toggled.connect(self._refresh_media_names)
        for source in (self.bdmv_folder_path, self.remux_folder_path, self.track_file_panel.folder):
            source.textChanged.connect(lambda _text, field=source: self._sync_output_folder(typing=field.isModified()))
            source.editingFinished.connect(self._sync_output_folder)
        self._vpy_binding_timer = QTimer(self)
        self._vpy_binding_timer.setSingleShot(True)
        self._vpy_binding_timer.setInterval(120)
        self._vpy_binding_timer.timeout.connect(self._refresh_encode_vpy_bindings)
        self.output_folder_path.textChanged.connect(lambda _=None: self._vpy_binding_timer.start())

        button_output = QPushButton(self.t('Select parent folder'))
        button_output.clicked.connect(self.select_output_folder)
        button_output_open = QPushButton("Open")
        button_output_open.clicked.connect(self._open_output_folder)
        output_path_layout.addWidget(self.output_folder_path)
        output_path_layout.addWidget(button_output)
        output_path_layout.addWidget(button_output_open)
        from src.runtime.gui_runtime_classes.video_container import refresh_containers
        self.video_container_row = QWidget(self)
        self.video_container_row.setProperty("noMargin", True)
        container_layout = QHBoxLayout(self.video_container_row)
        container_layout.setContentsMargins(8, 0, 8, 0)
        container_layout.setSpacing(4)
        container_layout.addWidget(QLabel(self.t('Video container')))
        self.video_container_combo = StyledComboBox(self.video_container_row)
        self.video_container_combo.addItem('MKV', 'mkv')
        self.video_container_combo.addItem('MP4', 'mp4')
        self.video_container_combo.addItem(self.t('Multi-edition MKV'), 'editions')
        self.video_container_combo.setCurrentIndex(
            self.video_container_combo.findData(self._app_config.remux.video_container))
        self.video_container_combo.setToolTip(self.t(
            'Applies to all video outputs. Hover over an MKV filename to see why MP4 is unavailable.'))
        self.video_container_combo.currentIndexChanged.connect(lambda: refresh_containers(self))
        container_layout.addWidget(self.video_container_combo)
        from src.runtime.gui_runtime_classes.edition_selection import select_editions
        self.editions_button = QPushButton(self.t('Editions…'), self.video_container_row)
        self.editions_button.hide()
        self.editions_button.clicked.connect(lambda: select_editions(self))
        container_layout.addWidget(self.editions_button)
        container_layout.addStretch(1)
        self.layout.addWidget(self.video_container_row)
        self.preserve_mvc_checkbox.toggled.connect(self._refresh_media_names)
        self.output_folder_row = output_path_row
        self.output_folder_row.setVisible(self.get_selected_function_id() in (3, 4))
        self.layout.addWidget(self.output_folder_row)
        self.exe_button = ExecutionButton("Generate Subtitles")
        self.exe_button.setObjectName('primaryAction')
        self.exe_button.clicked.connect(self.main)
        outer_layout.addWidget(self.exe_button)
        self.diy_tabs = DiyTabs(self)
        self.diy_tabs.setDocumentMode(True)
        self.diy_tabs.tabBar().setExpanding(False)
        self.diy_page = DiyPage(self, (v_layout, subtitle_inner_layout))
        self.diy_tabs.addTab(self.diy_page, self.t("Disc preflight"))
        self.diy_tabs.addTab(self.diy_page.author.episodes, self.t("Disc episodes"))
        self.diy_tabs.addTab(self.diy_page.author, self.t("Subtitle DIY"))
        self.diy_tabs.addTab(self.diy_page.author.audio, self.t("Audio DIY"))
        self.diy_tabs.currentChanged.connect(self._refresh_function_page_colors)
        self.layout.insertWidget(self.layout.indexOf(self.bdmv_path_row) + 1, self.diy_tabs)
        self.layout.addWidget(self.diy_page.author.footer)
        self.bottom_message_label = QLabel('', self)
        self.bottom_message_label.setStyleSheet('color: #007BFF;')
        self.bottom_message_label.setVisible(False)
        self.layout.addWidget(self.bottom_message_label)

        self.setLayout(outer_layout)
        self.disc_tasks = DiscTasks(self)
        self.layout.insertWidget(self.layout.indexOf(self.episode_length_row), self.disc_tasks)
        self._apply_saved_ui_preferences()
        # Qt uses the widget palette when creating the native window frame.
        self.ensurePolished()
        self._apply_saved_encode_defaults()
        # Build the configured page after the shared controls and defaults are ready.
        self.on_select_function(force=True, keep_inputs=True, keep_state=False)
        try:
            self._restore_window_geometry()
        except Exception as error:
            self._app_config_load_failed = True
            self._app_config_errors.append(error)
        if self._app_config_errors:
            errors = '\n'.join(str(error) for error in self._app_config_errors)
            QTimer.singleShot(0, lambda: self._show_app_config_error('load', errors))

    def _init_disc_tables(self, labels: list[str]) -> None:
        self.table1 = DiscTableWidget(ocr_threshold=self._app_config.remux.ocr_confidence_threshold)
        self.table1.filenames = self._app_config.filenames
        self.table1.setObjectName('table1')
        self.table1.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table1.setColumnCount(len(BDMV_LABELS))
        self._set_table_headers(self.table1, BDMV_LABELS)
        self.table1.discsChanged.connect(self.on_disc_table_changed)
        self.table1.playDiscRequested.connect(self._play_disc_root)
        self.table1_section, self.table1_description = self._create_table_section(
            self.table1, 'Sources and playlists',
            'Check the discs to process. Drag the row numbers or disc paths to set episode order. '
            'Review regenerated outputs after changing the selection or order.',
            self._app_config.ui.tables.sources_height,
        )
        self.table2 = CustomTableWidget(self, self.on_episode_rows_moved)
        self.table2.setObjectName('table2')
        self.table2.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._set_compact_table(self.table2, row_height=22, header_height=22)
        self.table2.setColumnCount(len(labels))
        self._set_table_headers(self.table2, labels)
        self.table2.horizontalHeader().setSectionsClickable(False)
        self.table2.cellMenuCreated.connect(lambda menu, index: self._add_encode_row_actions(self.table2, menu, index))
        self.table2.model().dataChanged.connect(self._on_main_output_name_changed)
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
            'Skipping a main output keeps episode numbering and ranges. Selected SPs then export separately.',
            self._app_config.ui.tables.main_height,
        )
        self.table3_section, self.table3_description = self._create_table_section(
            self.table3, 'Bonus features (SP)',
            'Select the bonus features to output, then review their names and tracks. Encode also offers VPy editing and preview.',
            self._app_config.ui.tables.sp_height,
        )

        def selection_row(section, handler, *, restore=False):
            row = QWidget(section)
            row.setObjectName('outputSelectionRow')
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            actions = [('Select all', True), ('Deselect all', False)]
            if restore:
                actions.append(('Restore default selection', None))
            for text, selected in actions:
                button = QPushButton(self.t(text), row)
                button.clicked.connect(lambda _checked=False, selected=selected: handler(selected))
                layout.addWidget(button)
            layout.addStretch()
            section.layout().insertWidget(1, row)
            return row

        if 'select' in labels:
            self.table2.itemChanged.connect(self._on_main_selection_changed)
            selection_row(self.table2_section, self._set_main_selection)
        self._sp_selection_row = selection_row(self.table3_section, self._set_sp_selection, restore=True)
        self.table3_section.setVisible(False)

        def schedule_vpy_binding(table, item):
            labels = table.property('columnKeys') or ()
            column = item.column()
            if 0 <= column < len(labels) and labels[column] in ('output_name', 'sub_path'):
                self._vpy_binding_timer.start()

        def schedule_resolution_refresh():
            # Replacing a disc creates new models but keeps the task's encoder controls.
            self.encode_resolution_row.schedule_source_refresh()

        for table in (self.table2, self.table3):
            table.itemChanged.connect(partial(schedule_vpy_binding, table))
            model = table.model()
            for changed in (model.dataChanged, model.rowsInserted, model.rowsRemoved, model.modelReset):
                changed.connect(schedule_resolution_refresh)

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
        outer = self._label2_outer_layout
        outer.removeWidget(self._subtitle_tables_host)
        if self.get_selected_function_id() in (3, 4):
            outer.insertWidget(0, self._subtitle_tables_host)
        else:
            outer.addWidget(self._subtitle_tables_host)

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
            self.diy_page.cancel()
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
        for panel in self.match_panels.values():
            panel.release()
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
