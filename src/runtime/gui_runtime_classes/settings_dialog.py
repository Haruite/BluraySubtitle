"""Application settings dialog."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import replace
from html import escape
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFontDatabase, QImageReader, QShowEvent
from PyQt6.QtNetwork import QNetworkReply
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QCheckBox,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QDoubleSpinBox,
    QStyle,
    QTabWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.core.filenames import FilenamePreferences, filename_example
from src.core.app_config import (
    FUNCTION_PAGES,
    GETNATIVE_HEIGHT_RANGE,
    MAX_BACKGROUND_BLUR,
    MAX_LOG_LINE_LIMIT,
    MIN_OCR_CONFIDENCE,
    PLAYLIST_ROWS_RANGE,
    TABLE_HEIGHT_RANGE,
    TablePreferences,
    UI_SCALE_PERCENTAGES,
    AppConfig,
    AudioPreferences,
    DiyPreferences,
    EncodePreferences,
    FontPreferences,
    PathPreferences,
    RemuxPreferences,
    StartupPreferences,
    UiPreferences,
    default_app_config,
)
from src.core.encode_presets import (
    ENCODE_PRESET_NAMES,
    encode_presets_for_encoder,
)
from src.core.i18n import catalogs
from src.core.tool_paths import (
    ENCODER_PATH_NAMES, MKVTOOLNIX_TOOLS, TOOL_DIRECTORY_NAMES, TOOL_PATH_NAMES,
    bundle_directory, resolve_tool_paths, tool_path_exists, using_tool_paths,
)
from src.core.version import (
    APP_VERSION,
    CommitInfo,
    current_commit,
    is_newer_release,
    parse_commit_record,
    release_version,
)
from src.runtime.audio_conversion import require_aac_encoder
from src.runtime.desktop_integration import create_launch_shortcut, supports_desktop_entries
from src.runtime.encode_source import probe_svt_av1_bit_depths
from src.runtime.hardware_encode import GpuEncodeDevice, gpu_detection_supported, gpu_presets, hardware_encoder_parameters
from src.runtime.update_check import request_update_info, update_network_manager
from src.runtime.vpy_templates import VpyTemplateLibrary
from src.runtime.program_update import (
    DIRECT_UPDATE_REQUIREMENT,
    GITHUB_LATEST_RELEASE_API,
    SERVER_PACKAGE_LABEL,
    SERVER_PACKAGE_METADATA_URL,
    UpdatePackage,
    github_update_package,
    server_update_package,
    update_executable,
)

from .custom_box import PathEdit
from .custom_table_widget import PathCellDelegate, SelectionTableWidget, StyledComboBox, UiLanguageCombo
from .encode_devices import EncodeDeviceControls, GpuProbeThread
from .encode_preset_editor import validate_custom_preset_names
from .language_editor import LanguageEditor
from .vpy_template_editor import VpyTemplateEditor
from .file_dialog import choose_path
from .disc_filters import DiscFilters
from .spin_box import StyledDoubleSpinBox, StyledSpinBox
from .widget_animations import (
    AnimatedDialog, AnimatedMessageBox, set_window_opacity, supports_window_opacity, window_is_fading_out, window_opacity,
)


class SettingsDialog(AnimatedDialog):
    translations_changed = pyqtSignal()

    def __init__(
            self,
            config: AppConfig,
            translate: Callable[[str], str],
            parent: QWidget | None = None,
            *,
            config_path: Path,
            resolved_tools: Mapping[str, str],
            apply_config: Callable[[AppConfig, Mapping[str, str]], bool] | None = None,
            start_update: Callable[[UpdatePackage], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._apply_config = apply_config
        self._start_update = start_update
        self.t = translate
        self._config_path = config_path
        self._configured_tools = config.tools
        self._resolved_tools = resolved_tools
        self._qaac_discovery = config.encode.check_qaac or config.audio.aac_encoder == "qaac"
        self._current_commit = current_commit()
        self._update_network_manager = update_network_manager(self)
        self._update_replies: tuple[QNetworkReply, ...] | None = None
        self._gpu_diagnostic_thread: GpuProbeThread | None = None
        self._gpu_detection_result: tuple[tuple[str, str], tuple[GpuEncodeDevice, ...]] | None = None
        self.finished.connect(self._cancel_update_check)
        self.finished.connect(self._cancel_gpu_diagnostic)
        self.setWindowTitle(self.t("Settings"))
        self.setMinimumWidth(680)
        self._initial_size_set = False

        layout = QVBoxLayout(self)
        tabs = QTabWidget(self)
        self._vpy_template_editor = VpyTemplateEditor(VpyTemplateLibrary(config_path), self.t, tabs)
        for name, build_page in (
            ("General", self._build_general_tab),
            ("Interface", self._build_interface_tab),
            ("Disc parsing", self._build_disc_parsing_tab),
            ("Filenames", self._build_filenames_tab),
            ("Blu-ray DIY", self._build_diy_tab),
            ("Advanced", self._build_advanced_tab),
            ("VPy templates", lambda: self._vpy_template_editor),
            ("Tools", self._build_tools_tab),
            ("External tools", self._build_external_tools_tab),
        ):
            page = build_page()
            scroll = QScrollArea(tabs)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            page.setAutoFillBackground(False)
            if tabs.addTab(scroll, self.t(name)) == 0:
                self._general_scroll = scroll
        self._tab_bar = tabs.tabBar()
        layout.addWidget(tabs)
        self._add_settings_buttons(layout)
        self._set_controls(config)

    def _add_settings_buttons(self, layout: QVBoxLayout) -> None:
        save = QPushButton(self.t("Save"), self)
        apply = QPushButton(self.t("Apply"), self)
        cancel = QPushButton(self.t("Cancel"), self)
        restore = QPushButton(self.t("Restore defaults"), self)
        save.clicked.connect(self.accept)
        apply.clicked.connect(self._apply_settings)
        cancel.clicked.connect(self.reject)
        restore.clicked.connect(lambda _=None: self._set_controls(default_app_config()))
        if sys.platform == "win32":
            row = QHBoxLayout()
            row.addWidget(restore)
            row.addStretch()
            for button in (save, apply, cancel):
                row.addWidget(button)
            save.setDefault(True)
            layout.addLayout(row)
        else:
            box = QDialogButtonBox(self)
            box.addButton(save, QDialogButtonBox.ButtonRole.AcceptRole)
            box.addButton(apply, QDialogButtonBox.ButtonRole.ApplyRole)
            box.addButton(cancel, QDialogButtonBox.ButtonRole.RejectRole)
            box.addButton(restore, QDialogButtonBox.ButtonRole.ResetRole)
            layout.addWidget(box)

    def showEvent(self, event: QShowEvent) -> None:
        first_show = not event.spontaneous() and not self._initial_size_set
        if first_show:
            self._initial_size_set = True
            self._fit_general_tab_height()
        super().showEvent(event)
        if first_show and not QApplication.platformName().startswith("wayland"):
            screen = self.screen()
            if screen is None:
                return
            available = screen.availableGeometry()
            frame = self.frameGeometry()
            left = max(available.left(), min(frame.left(), available.right() - frame.width() + 1))
            top = max(available.top(), min(frame.top(), available.bottom() - frame.height() + 1))
            if left != frame.left() or top != frame.top():
                self.move(left, top)

    def _fit_general_tab_height(self) -> None:
        screen = self.screen()
        if screen is None:
            return
        scroll = self._general_scroll
        available = screen.availableGeometry()
        style = self.style()
        frame_width = max(
            self.frameGeometry().width() - self.width(),
            2 * style.pixelMetric(QStyle.PixelMetric.PM_DefaultFrameWidth, widget=self),
        )
        available_width = available.width() - frame_width
        self.setMinimumWidth(min(self.minimumWidth(), available_width))
        # Keep all settings pages visible when the translated tab labels fit on screen.
        tab_width = self._tab_bar.sizeHint().width() + self.layout().contentsMargins().left() * 2 + 8
        self.resize(min(available_width, max(self.width(), tab_width)), self.height())
        viewport = scroll.maximumViewportSize()
        general = scroll.widget()
        content_height = general.heightForWidth(viewport.width())
        if content_height < 0:
            content_height = general.sizeHint().height()
        controls_height = self.height() - viewport.height()
        # The window manager may supply the frame margins only after mapping.
        frame_height = max(
            self.frameGeometry().height() - self.height(),
            style.pixelMetric(QStyle.PixelMetric.PM_TitleBarHeight, widget=self)
            + 2 * style.pixelMetric(QStyle.PixelMetric.PM_DefaultFrameWidth, widget=self),
        )
        available_height = available.height() - frame_height
        self.resize(self.width(), min(content_height + controls_height, available_height))

    def _edit_languages(self):
        catalog = catalogs()
        if not catalog.messages["en"]:
            AnimatedMessageBox.warning(self, self.t("Compare and edit languages"), catalog.errors[0])
            return
        previous = catalog.messages
        editor = LanguageEditor(self.language_combo.currentData(), self.t, self)
        set_window_opacity(editor, window_opacity(self))
        if editor.exec() == AnimatedDialog.DialogCode.Accepted and previous is not catalog.messages:
            self.language_combo.refresh_languages()
            self.translations_changed.emit()
            self.setWindowTitle(self.t("Settings"))
        editor.deleteLater()

    def _build_general_tab(self) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)

        self.function_page_combo = StyledComboBox(tab)
        for key, _, title in FUNCTION_PAGES:
            self.function_page_combo.addItem(self.t(title), key)
        form.addRow(self.t("Startup function page"), self.function_page_combo)

        self.episode_mode_combo = StyledComboBox(tab)
        self.episode_mode_combo.addItem(self.t("Auto-detect"), "auto")
        self.episode_mode_combo.addItem(self.t("Series mode"), "series")
        self.episode_mode_combo.addItem(self.t("Movie mode"), "movie")
        form.addRow(self.t("Default disc type"), self.episode_mode_combo)

        remux_row, self.remux_output_edit = self._path_row(tab)
        encode_row, self.encode_output_edit = self._path_row(tab)
        diy_row, self.diy_output = self._path_row(tab)
        form.addRow(self.t("Remux default parent folder"), remux_row)
        form.addRow(self.t("Encode default parent folder"), encode_row)
        form.addRow(self.t("DIY output parent folder"), diy_row)
        self.save_disc_error_log_checkbox = QCheckBox(self.t("Save a Blu-ray error log"), tab)
        self.save_disc_error_log_checkbox.setToolTip(self.t(
            "Create disc-errors-*.log only for errors. Save it in the Remux or Encode output folder or beside the DIY destination. "
            "Checking selected audio tracks that would otherwise be copied takes extra time."
        ))
        form.addRow(self.save_disc_error_log_checkbox)

        language_row = QHBoxLayout()
        self.language_combo = UiLanguageCombo(tab)
        language_row.addWidget(self.language_combo, 1)
        self.edit_languages = QPushButton(self.t("Compare and edit languages"), tab)
        self.edit_languages.clicked.connect(self._edit_languages)
        language_row.addWidget(self.edit_languages)
        form.addRow(self.t("UI language"), language_row)

        self.theme_combo = StyledComboBox(tab)
        self.theme_combo.addItem(self.t("Light"), "light")
        self.theme_combo.addItem(self.t("Dark"), "dark")
        self.theme_combo.addItem(self.t("Colorful"), "colorful")
        form.addRow(self.t("Theme"), self.theme_combo)

        self.ui_scale_combo = StyledComboBox(tab)
        for percent in UI_SCALE_PERCENTAGES:
            self.ui_scale_combo.addItem(f"{percent}%" if percent else self.t("Follow system"), percent)
        scale_label = QLabel(self.t("UI scale"), tab)
        scale_label.setBuddy(self.ui_scale_combo)
        scale_hint = self.t("Scale the entire interface relative to the system scale. Takes effect after restarting the app.")
        self.ui_scale_combo.setToolTip(scale_hint)
        scale_label.setToolTip(scale_hint)
        form.addRow(scale_label, self.ui_scale_combo)

        self.opacity_spin = StyledSpinBox(tab)
        self.opacity_spin.setRange(60, 100)
        self.opacity_spin.setSuffix("%")
        opacity_label = QLabel(self.t("Window opacity"), tab)
        opacity_label.setBuddy(self.opacity_spin)
        form.addRow(opacity_label, self.opacity_spin)
        if not supports_window_opacity():
            self.opacity_spin.setEnabled(False)
            help_text = self.t("Window opacity requires macOS, Windows, Wayland or a composited X11 session.")
            self.opacity_spin.setToolTip(help_text)
            opacity_label.setToolTip(help_text)

        self.close_to_tray_checkbox = QCheckBox(
            self.t("Minimize to the system tray when closing the main window"), tab,
        )
        form.addRow(self.close_to_tray_checkbox)
        self.save_log_checkbox = QCheckBox(self.t("Save log to file"), tab)
        form.addRow(self.save_log_checkbox)
        self.suppress_mpv_output_checkbox = QCheckBox(self.t("Suppress mpv playback output"), tab)
        form.addRow(self.suppress_mpv_output_checkbox)
        self.log_line_limit_spin = StyledSpinBox(tab)
        self.log_line_limit_spin.setRange(1, MAX_LOG_LINE_LIMIT)
        form.addRow(self.t("Log line limit"), self.log_line_limit_spin)
        self.log_theme_combo = StyledComboBox(tab)
        self.log_theme_combo.addItem(self.t("Follow main window"), "follow")
        for index in range(self.theme_combo.count()):
            self.log_theme_combo.addItem(self.theme_combo.itemText(index), self.theme_combo.itemData(index))
        form.addRow(self.t("Log window theme"), self.log_theme_combo)
        return tab

    def _build_tools_tab(self) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        update_row = QWidget(tab)
        update_layout = QVBoxLayout(update_row)
        update_layout.setContentsMargins(0, 0, 0, 0)
        self.current_version_label = QLabel(self._current_build_summary(), update_row)
        self.current_version_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.startup_update_checkbox = QCheckBox(self.t("Check for updates at startup"), update_row)
        self.check_updates_button = QPushButton(
            self.t("Check for updates"),
            update_row,
        )
        self.check_updates_button.clicked.connect(
            lambda _=None: self._check_for_updates()
        )
        update_layout.addWidget(self.current_version_label)
        update_layout.addWidget(self.startup_update_checkbox)
        self.startup_update_checkbox.setVisible(bool(SERVER_PACKAGE_METADATA_URL))
        update_layout.addWidget(self.check_updates_button, alignment=Qt.AlignmentFlag.AlignLeft)
        form.addRow(self.t("Application updates"), update_row)

        if sys.platform in ("win32", "darwin") or supports_desktop_entries():
            shortcuts = QWidget(tab)
            shortcut_layout = QHBoxLayout(shortcuts)
            shortcut_layout.setContentsMargins(0, 0, 0, 0)
            desktop_button = QPushButton(self.t("Add desktop shortcut"), shortcuts)
            menu_button = QPushButton(self.t("Add to Applications" if sys.platform == "darwin" else "Add to application menu"), shortcuts)
            desktop_button.clicked.connect(lambda _=False: self._add_launch_shortcut(menu=False))
            menu_button.clicked.connect(lambda _=False: self._add_launch_shortcut(menu=True))
            shortcut_layout.addWidget(desktop_button)
            shortcut_layout.addWidget(menu_button)
            shortcut_layout.addStretch()
            form.addRow(self.t("Launch shortcuts"), shortcuts)
            self._shortcut_status = QLabel(tab)
            self._shortcut_status.setTextFormat(Qt.TextFormat.PlainText)
            self._shortcut_status.setWordWrap(True)
            self._shortcut_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._shortcut_status.hide()
            form.addRow(self._shortcut_status)
        return tab

    def _add_launch_shortcut(self, *, menu: bool) -> None:
        try:
            path = create_launch_shortcut(menu=menu)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            message = self.t("Could not create the shortcut. {error}").format(error=error)
        else:
            template = "Available in Applications at {path}." if menu and sys.platform == "darwin" else "Shortcut created at {path}."
            message = self.t(template).format(path=path)
        self._shortcut_status.setText(message)
        self._shortcut_status.show()

    def _build_disc_parsing_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        recognition = QGroupBox(self.t("Menu recognition and trimming"), tab)
        form = QFormLayout(recognition)
        self.trim_logos = QCheckBox(self.t("Trim recognized opening distributor logos"), tab)
        form.addRow(self.trim_logos)
        self.filter_blank_end_chapters = QCheckBox(self.t("Automatically filter blank final chapters"), tab)
        self.filter_blank_end_chapters.setToolTip(self.t(
            "Reload the disc to apply. Remove only the last chapter mark if the chapter is at most 2 seconds long, "
            "black or nearly black, and silent. Audio and video stay intact."
        ))
        form.addRow(self.filter_blank_end_chapters)
        self.bonus_episodes = QCheckBox(self.t("List separate OVAs and bonus episodes under SP"), tab)
        self.bonus_episodes.setToolTip(self.t(
            "Only applies to explicitly labelled extras alongside regular episodes. Manual playlist choices take priority."
        ))
        form.addRow(self.bonus_episodes)

        self.ocr_confidence_spin = StyledDoubleSpinBox(tab)
        self.ocr_confidence_spin.setDecimals(2)
        self.ocr_confidence_spin.setRange(MIN_OCR_CONFIDENCE, 100)
        self.ocr_confidence_spin.setSuffix("%")
        ocr_label = QLabel(self.t("OCR confidence threshold"), tab)
        ocr_label.setBuddy(self.ocr_confidence_spin)
        ocr_hint = self.t(
            "Use menu text at or above this confidence for filenames and chapter titles. "
            "Applying the setting preserves manual edits and menu previews."
        )
        ocr_label.setToolTip(ocr_hint)
        self.ocr_confidence_spin.setToolTip(ocr_hint)
        form.addRow(ocr_label, self.ocr_confidence_spin)
        layout.addWidget(recognition)

        metadata = QGroupBox(self.t("Title and cover"), tab)
        form = QFormLayout(metadata)
        self.title_source_combo = StyledComboBox(tab)
        self.title_source_combo.addItem(self.t("Prefer disc metadata"), "auto")
        self.title_source_combo.addItem(self.t("Folder or ISO filename"), "folder")
        form.addRow(self.t("Title source"), self.title_source_combo)
        self.title_language_combo = StyledComboBox(tab)
        for language, caption in (("auto", "First primary audio language"), ("zho", "Chinese"),
                                  ("jpn", "Japanese"), ("eng", "English")):
            self.title_language_combo.addItem(self.t(caption), language)
        form.addRow(self.t("Disc title language"), self.title_language_combo)
        self.title_source_combo.currentIndexChanged.connect(
            lambda: self.title_language_combo.setEnabled(self.title_source_combo.currentData() == "auto")
        )
        self.cover_source_combo = StyledComboBox(tab)
        for source, caption in (("auto", "Prefer disc artwork"), ("external", "Prefer external images"),
                                ("disc", "Disc artwork only"), ("none", "No cover")):
            self.cover_source_combo.addItem(self.t(caption), source)
        form.addRow(self.t("Cover source"), self.cover_source_combo)
        hint = QLabel(self.t(
            "External images include cover or folder images in the disc folder and images named after the ISO. "
            "Per-disc edits take priority."
        ), metadata)
        hint.setWordWrap(True)
        form.addRow(hint)
        layout.addWidget(metadata)
        layout.addStretch()
        pages = QTabWidget(self)
        pages.addTab(tab, self.t("Menu and metadata"))
        self.keep_sp_checkbox = QCheckBox(self.t("Automatically select bonus features (SP)"), pages)
        self.keep_sp_checkbox.setToolTip(self.t(
            "Turn this off to load discs with the SP table unchecked in Blu-ray Remux and Blu-ray Encode."
        ))
        self.disc_filters = DiscFilters(pages, self.t, self.keep_sp_checkbox)
        return pages

    def _build_interface_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        fonts = QGroupBox(self.t("Fonts"), tab)
        form = QFormLayout(fonts)
        self.font_size_spin = StyledSpinBox(tab)
        self.font_size_spin.setRange(6, 14)
        form.addRow(self.t("UI font size"), self.font_size_spin)

        self.font_families = sorted(QFontDatabase.families(), key=str.casefold)
        self.font_family_combos: dict[str, QComboBox] = {}
        for role, label, default_label in (
            ("interface", "Interface font", "System default font"),
            ("table", "Table font", "Follow interface font"),
            ("log", "Log output font", "Follow interface font"),
            ("editor", "Text editor font", "Default editor font"),
        ):
            combo = StyledComboBox(tab, compact_popup=True)
            combo.view().setUniformItemSizes(True)
            combo.setProperty("fontDefaultLabel", default_label)
            combo.addItem(self.t(default_label), "")
            for family in self.font_families:
                combo.addItem(family, family)
            self.font_family_combos[role] = combo
            form.addRow(self.t(label), combo)
        layout.addWidget(fonts)

        backgrounds = QGroupBox(self.t("Background images"), tab)
        grid = QGridLayout(backgrounds)
        grid.setColumnStretch(1, 1)
        grid.addWidget(QLabel(self.t("Opacity")), 0, 2)
        grid.addWidget(QLabel(self.t("Blur strength")), 0, 3)

        def background_row(row, title, opacity_name, blur_name):
            path, edit = self._path_row(backgrounds, image=True)
            label = QLabel(title)
            label.setBuddy(edit)
            opacity = StyledSpinBox(backgrounds)
            opacity.setAccessibleName(opacity_name)
            opacity.setRange(0, 100)
            opacity.setSuffix("%")
            blur = StyledSpinBox(backgrounds)
            blur.setAccessibleName(blur_name)
            blur.setRange(0, MAX_BACKGROUND_BLUR)
            blur.setToolTip(self.t("Blur strength ranges from 0 to 40. Set it to 0 to keep the background image sharp."))
            for column, widget in enumerate((label, path, opacity, blur)):
                grid.addWidget(widget, row, column)
            return edit, opacity, blur

        self.main_background_edit, self.main_background_opacity_spin, self.main_background_blur_spin = background_row(
            1, self.t("Main window background image"), self.t("Main background image opacity"),
            self.t("Main background image blur strength"),
        )
        self.log_background_edit, self.log_background_opacity_spin, self.log_background_blur_spin = background_row(
            2, self.t("Log window background image"), self.t("Log background image opacity"),
            self.t("Log background image blur strength"),
        )
        layout.addWidget(backgrounds)

        heights = QGroupBox(self.t("Default table heights"), tab)
        form = QFormLayout(heights)
        self.table_spins = {}
        for key, label in (("sources_height", "Sources and playlists"), ("main_height", "Main outputs"),
                           ("sp_height", "Bonus features (SP)"), ("playlist_rows", "Playlist rows per disc")):
            spin = StyledSpinBox(heights)
            if key == "playlist_rows":
                spin.setRange(*PLAYLIST_ROWS_RANGE)
            else:
                spin.setRange(*TABLE_HEIGHT_RANGE)
                spin.setSuffix(" px")
            self.table_spins[key] = spin
            form.addRow(self.t(label), spin)
        hint = QLabel(self.t(
            "Tables shrink to fit after loading discs. Double-click a resize handle to restore the default height."
        ), heights)
        hint.setWordWrap(True)
        form.addRow(hint)
        layout.addWidget(heights)
        layout.addStretch()
        return tab

    def _commit_lines(self, commit: CommitInfo | None) -> tuple[str, str]:
        if commit is None:
            commit_hash = commit_time = self.t("unknown")
        else:
            commit_hash = commit.commit_hash
            commit_time = commit.committed_at.isoformat(sep=" ", timespec="seconds")
        return (
            self.t("Commit hash: {hash}").format(hash=commit_hash),
            self.t("Commit time: {time}").format(time=commit_time),
        )

    def _current_build_summary(self) -> str:
        return "\n".join((
            self.t("Current version: {version}").format(version=APP_VERSION),
            *self._commit_lines(self._current_commit),
        ))

    def _set_update_check_busy(self, busy: bool) -> None:
        self.check_updates_button.setEnabled(not busy)
        text = "Checking for updates..." if busy else "Check for updates"
        self.check_updates_button.setText(self.t(text))

    def _check_for_updates(self) -> None:
        if self._update_replies is not None:
            return
        self._set_update_check_busy(True)
        manager = self._update_network_manager
        replies = [request_update_info(manager, GITHUB_LATEST_RELEASE_API, b"application/vnd.github+json")]
        if SERVER_PACKAGE_METADATA_URL:
            replies.append(request_update_info(manager, SERVER_PACKAGE_METADATA_URL, b"text/plain"))
        self._update_replies = tuple(replies)
        for reply in self._update_replies:
            reply.finished.connect(self._finish_update_check)

    def _cancel_update_check(self) -> None:
        replies = self._update_replies
        if replies is None:
            return
        self._update_replies = None
        for reply in replies:
            reply.abort()
            reply.deleteLater()
        self._set_update_check_busy(False)

    def _finish_update_check(self) -> None:
        replies = self._update_replies
        if replies is None or not all(reply.isFinished() for reply in replies):
            return
        self._update_replies = None
        self._set_update_check_busy(False)
        release_reply, *package_replies = replies
        release_result = self._read_update_reply(
            release_reply,
            self._release_update_result,
            "GitHub did not return a valid release version.",
        )
        package_result = None
        if package_replies:
            package_result = self._read_update_reply(
                package_replies[0],
                self._server_package_update_result,
                "The server did not return valid package commit information.",
            )
        self._show_update_results(release_result, package_result)

    def _read_update_reply(
            self,
            reply: QNetworkReply,
            render: Callable[[str], tuple[str, UpdatePackage | None]],
            invalid_reply_message: str,
    ) -> tuple[str, UpdatePackage | None]:
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                message = self.t("Could not check for updates: {error}").format(
                    error=reply.errorString()
                )
                return escape(message), None
            return render(bytes(reply.readAll()).decode("utf-8"))
        except ValueError:
            return escape(self.t(invalid_reply_message)), None
        finally:
            reply.deleteLater()

    def _release_update_result(self, response: str) -> tuple[str, UpdatePackage | None]:
        payload = json.loads(response)
        if not isinstance(payload, dict):
            raise ValueError("GitHub release response must be an object")
        latest_version = release_version(payload)
        if not is_newer_release(latest_version):
            status = self.t("Latest Release version is {version}. Your version is up to date.")
            return escape(status.format(version=latest_version)), None
        status = escape(self.t("Version {version} is available.").format(version=latest_version))
        package = github_update_package(payload)
        if package is None and SERVER_PACKAGE_METADATA_URL:
            status += "<br>" + escape(self.t("The update source did not provide a verified package for this platform."))
        return status, package

    def _server_package_update_result(self, response: str) -> tuple[str, UpdatePackage | None]:
        server_commit = parse_commit_record(response)
        installed_commit = self._current_commit
        offer_package = True
        if installed_commit is None:
            status = self.t("Your current commit is unknown. A server package is available.")
        elif server_commit.commit_hash == installed_commit.commit_hash:
            status = self.t("The server package matches your current commit.")
            offer_package = False
        elif server_commit.committed_at > installed_commit.committed_at:
            status = self.t("A newer server package is available.")
        elif server_commit.committed_at < installed_commit.committed_at:
            status = self.t("The server package is from an older commit.")
            offer_package = False
        else:
            status = self.t("The server package has a different commit with the same commit time.")
        lines = [escape(line) for line in (*self._commit_lines(server_commit), status)]
        package = server_update_package(response) if offer_package else None
        if offer_package and package is None:
            lines.append(escape(self.t("The update source did not provide a verified package for this platform.")))
        return "<br>".join(lines), package

    def _show_update_results(
            self,
            release_result: tuple[str, UpdatePackage | None],
            package_result: tuple[str, UpdatePackage | None] | None,
    ) -> None:
        release_text, github_package = release_result
        current_build = "<br>".join(escape(line) for line in self._current_build_summary().splitlines())
        sections = [
            (self.t("Current build"), current_build),
            (self.t("GitHub Release"), release_text),
        ]
        server_package = None
        if package_result is not None:
            server_text, server_package = package_result
            sections.append((self.t(SERVER_PACKAGE_LABEL), server_text))
        message = "".join(f"<p><b>{escape(title)}</b><br>{body}</p>" for title, body in sections)
        start_update = self._start_update
        can_update = start_update is not None and update_executable() is not None
        if github_package is not None or server_package is not None:
            reminder = (
                self.t("The program will close and reopen automatically after the update.") if can_update
                else self.t(DIRECT_UPDATE_REQUIREMENT)
            )
            message += f"<p>{escape(reminder)}</p>"
        message_box = AnimatedMessageBox(self)
        message_box.setOption(QMessageBox.Option.DontUseNativeDialog)
        opacity = window_opacity(self)
        if opacity < 1.0:
            set_window_opacity(message_box, opacity)
        message_box.setWindowTitle(self.t("Check for updates"))
        message_box.setIcon(QMessageBox.Icon.Information)
        message_box.setTextFormat(Qt.TextFormat.RichText)
        message_box.setText(message)
        message_box.setStandardButtons(QMessageBox.StandardButton.Ok)
        message_box.setDefaultButton(QMessageBox.StandardButton.Ok)
        updates = {}
        if can_update:
            for label, package in (
                ("Update from GitHub", github_package),
                ("Update from server", server_package),
            ):
                if package is not None:
                    button = message_box.addButton(self.t(label), QMessageBox.ButtonRole.ActionRole)
                    updates[button] = package
        for label in message_box.findChildren(QLabel):
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        message_box.exec()
        selected = updates.get(message_box.clickedButton())
        if selected is None or start_update is None:
            return
        try:
            start_update(selected)
        except (OSError, RuntimeError, ValueError) as error:
            AnimatedMessageBox.warning(self, self.t("Check for updates"), self.t("Could not start the update. {error}").format(error=error))
        else:
            self.reject()

    def _path_row(self, parent: QWidget, *, image: bool = False) -> tuple[QWidget, QLineEdit]:
        row = QWidget(parent)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        edit = PathEdit(row, directory=not image)
        edit.setClearButtonEnabled(image)
        select_button = QPushButton(self.t("Select"), row)

        def select_path() -> None:
            start = edit.text().strip()
            if image:
                patterns = " ".join(
                    f"*.{bytes(extension).decode('ascii')}" for extension in QImageReader.supportedImageFormats()
                )
                path = choose_path(
                    self, self.t("Select background image"), start,
                    directory=False, name_filter=f'{self.t("Image files")} ({patterns})',
                )
            else:
                path = choose_path(self, self.t("Select folder"), start)
            if path:
                edit.setText(os.path.normpath(path))

        select_button.clicked.connect(select_path)
        layout.addWidget(edit, 1)
        layout.addWidget(select_button)
        return row, edit

    def _build_filenames_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        hint = QLabel(self.t(
            "Enter filenames without a folder or extension. {disc} is the disc title, {vol} its number, "
            "{mpls} the playlist and {title} the menu title. Main outputs support {name} for the suggested "
            "name, {index} for the number on the disc and {ep} for the episode (e.g. {ep:02d}). "
            "For SPs, {main} is the movie filename or disc title, {sp} the suggested SP name and {number} "
            "the SP number. Mixed input means multiple series, multiple movies or both."
        ), tab)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        layout.addLayout(form)
        self.filename_edits = {}
        previews = {}
        labels = {
            "series": self.t("Series main"),
            "mixed_series": self.t("Series main (mixed)"),
            "movie": self.t("Movie main"),
            "mixed_movie": self.t("Movie main (mixed)"),
            "series_sp": self.t("Series SP"),
            "movie_sp": self.t("Movie SP"),
            "mixed_series_sp": self.t("Series SP (mixed)"),
            "mixed_movie_sp": self.t("Movie SP (mixed)"),
        }

        def template_fields(key):
            edit = QLineEdit(tab)
            self.filename_edits[key] = edit
            preview = QLabel(tab)
            preview.setTextFormat(Qt.TextFormat.PlainText)
            preview.setWordWrap(True)
            previews[key] = preview
            return edit, preview

        for key, label in labels.items():
            edit, preview = template_fields(key)
            form.addRow(label, edit)
            form.addRow("", preview)

        grid = QGridLayout()
        layout.addLayout(grid)
        for column, heading in enumerate((self.t("With menu title"), self.t("Without menu title")), 1):
            grid.setColumnStretch(column, 1)
            grid.addWidget(QLabel(heading, tab), 0, column)
        for row, (key, label) in enumerate((
            ("chapter_title", self.t("Chapter title naming")),
            ("gallery_image", self.t("Gallery images")),
            ("menu_image", self.t("Menu images")),
        )):
            grid.addWidget(QLabel(label, tab), 2 * row + 1, 0)
            for column, field in enumerate((key, key + "_untitled"), 1):
                edit, preview = template_fields(field)
                grid.addWidget(edit, 2 * row + 1, column)
                grid.addWidget(preview, 2 * row + 2, column)

        for text in (
            self.t("{index} starts at 1 in each file or image folder. Use {index:02d} for two digits. "
                   "{title} inserts recognized text. Manual chapter titles take priority."),
            self.t("Menu images also support {page}, {state} and {pid} (hexadecimal IGS PID). "
                   "Keep {index} to distinguish images with the same title."),
        ):
            hint = QLabel(text, tab)
            hint.setWordWrap(True)
            layout.addWidget(hint)

        def update_examples():
            for key, edit in self.filename_edits.items():
                try:
                    previews[key].setText(filename_example(key, edit.text()))
                except ValueError as error:
                    previews[key].setText(str(error))

        def reset():
            for key, value in vars(FilenamePreferences()).items():
                self.filename_edits[key].setText(value)

        for edit in self.filename_edits.values():
            edit.textChanged.connect(update_examples)
        restore = QPushButton(self.t("Restore filename defaults"), tab)
        restore.clicked.connect(reset)
        layout.addWidget(restore, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        return tab

    def _build_diy_tab(self) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        self.diy_text = QCheckBox(self.t("Prefer TextST for SRT subtitles"))
        form.addRow(self.diy_text)
        self.diy_font = StyledComboBox(tab, compact_popup=True)
        self.diy_font.view().setUniformItemSizes(True)
        self.diy_font.addItem(self.t("System default font"), "")
        for family in self.font_families:
            self.diy_font.addItem(family, family)
        form.addRow(self.t("TextST font"), self.diy_font)
        hint = QLabel(self.t("The selected font is embedded in AUXDATA. Choose a font covering your subtitles."))
        hint.setWordWrap(True)
        form.addRow(hint)
        self.diy_compatible = QCheckBox(self.t("Blu-ray player compatibility"))
        form.addRow(self.diy_compatible)
        hint = QLabel(self.t("Disable only for software playback. The transport rate may exceed Blu-ray player limits."))
        hint.setWordWrap(True)
        form.addRow(hint)
        row, self.diy_ass_fonts = self._path_row(tab)
        form.addRow(self.t("Extra ASS font folder"), row)
        self.diy_step = StyledSpinBox(tab)
        self.diy_step.setRange(1, 12)
        form.addRow(self.t("ASS animation step (frames)"), self.diy_step)
        hint = QLabel(self.t("1 keeps every frame. A larger interval reduces the bitrate of consecutive animated frames."))
        hint.setWordWrap(True)
        form.addRow(hint)
        return tab

    def _build_advanced_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)

        subtitle_group = QGroupBox(self.t("Merge Subtitles"), tab)
        subtitle_form = QFormLayout(subtitle_group)
        self.unchecked_subtitle_suffixes = QLineEdit(subtitle_group)
        self.unchecked_subtitle_suffixes.setClearButtonEnabled(True)
        self.unchecked_subtitle_suffixes.setPlaceholderText(self.t("e.g. .cht, .tc, .chs&jpn"))
        subtitle_form.addRow(self.t("Subtitle suffixes to leave unchecked"), self.unchecked_subtitle_suffixes)
        suffix_hint = QLabel(self.t(
            "Separate language or version suffixes with commas or spaces. Matching is case-insensitive."
        ), subtitle_group)
        suffix_hint.setWordWrap(True)
        subtitle_form.addRow(suffix_hint)
        layout.addWidget(subtitle_group)

        audio_group = QGroupBox(self.t("Audio encoding"), tab)
        audio_form = QFormLayout(audio_group)
        self.flac_compression_spin = StyledSpinBox(audio_group)
        self.flac_compression_spin.setRange(0, 8)
        audio_form.addRow(
            self.t("FLAC compression level"),
            self.flac_compression_spin,
        )
        self.ffmpeg_flac_compression_spin = StyledSpinBox(audio_group)
        self.ffmpeg_flac_compression_spin.setRange(0, 12)
        audio_form.addRow(
            self.t("FFmpeg FLAC compression level"),
            self.ffmpeg_flac_compression_spin,
        )
        ffmpeg_level_hint = QLabel(
            self.t(
                "Higher FFmpeg FLAC compression levels can significantly "
                "increase Remux time."
            ),
            audio_group,
        )
        ffmpeg_level_hint.setWordWrap(True)
        audio_form.addRow(ffmpeg_level_hint)
        self.aac_encoder_combo = StyledComboBox(audio_group)
        self.aac_encoder_combo.addItem("FDK-AAC (fdkaac)", "fdkaac")
        if sys.platform == "win32" or self._config.audio.aac_encoder == "qaac":
            self.aac_encoder_combo.addItem("qaac (Windows)", "qaac")
        self.aac_encoder_combo.addItem(self.t("FFmpeg native AAC (9.1+)"), "ffmpeg")
        audio_form.addRow(self.t("AAC encoder"), self.aac_encoder_combo)
        self.aac_encoder_status = QLabel(audio_group)
        self.aac_encoder_status.setWordWrap(True)
        audio_form.addRow(self.aac_encoder_status)
        self.aac_bitrate_spin = StyledSpinBox(audio_group)
        self.aac_bitrate_spin.setRange(0, 1024)
        self.aac_bitrate_spin.setSpecialValueText(self.t("Auto"))
        self.aac_bitrate_spin.setSuffix(" kbps")
        audio_form.addRow(self.t("AAC bitrate"), self.aac_bitrate_spin)
        self.opus_bitrate_spin = StyledSpinBox(audio_group)
        self.opus_bitrate_spin.setRange(0, 1024)
        self.opus_bitrate_spin.setSpecialValueText(self.t("Auto"))
        self.opus_bitrate_spin.setSuffix(" kbps")
        audio_form.addRow(
            self.t("Opus bitrate"),
            self.opus_bitrate_spin,
        )
        self.audio_duration_loss_threshold_spin = StyledDoubleSpinBox(audio_group)
        self.audio_duration_loss_threshold_spin.setRange(0.1, 60.0)
        self.audio_duration_loss_threshold_spin.setDecimals(1)
        self.audio_duration_loss_threshold_spin.setSingleStep(0.1)
        self.audio_duration_loss_threshold_spin.setSuffix(self.t(" seconds"))
        audio_form.addRow(
            self.t("AAC / Opus duration-loss fallback threshold"),
            self.audio_duration_loss_threshold_spin,
        )
        bitrate_hint = QLabel(
            self.t(
                "Auto selects 80 kbps for mono AAC, 160 for stereo, 384 for 5.1 and 512 for 7.1. "
                "Opus uses 128 kbps for mono or stereo and 256 kbps for multichannel audio. "
                "A manual bitrate applies to the entire track."
            ),
            audio_group,
        )
        bitrate_hint.setWordWrap(True)
        audio_form.addRow(bitrate_hint)
        self.remove_silent_tracks = QCheckBox(self.t("Detect and remove silent audio tracks"), audio_group)
        self.remove_duplicate_tracks = QCheckBox(self.t("Detect and remove duplicate audio tracks"), audio_group)
        audio_form.addRow(self.remove_silent_tracks)
        audio_form.addRow(self.remove_duplicate_tracks)
        self.remux_flac_default_checkbox = QCheckBox(
            self.t("Convert lossless audio to FLAC by default"),
            audio_group,
        )
        audio_form.addRow(self.remux_flac_default_checkbox)
        self.remux_immersive_flac_checkbox = QCheckBox(
            self.t("Convert DTS:X and TrueHD Atmos to FLAC during Remux"),
            audio_group,
        )
        audio_form.addRow(self.remux_immersive_flac_checkbox)
        immersive_audio_hint = QLabel(
            self.t(
                "Converting DTS:X or TrueHD Atmos to FLAC permanently removes "
                "immersive object metadata and keeps only decoded channels."
            ),
            audio_group,
        )
        immersive_audio_hint.setWordWrap(True)
        audio_form.addRow(immersive_audio_hint)
        self.save_audio_gaps_checkbox = QCheckBox(
            self.t("Save .audio-gaps.json during Remux"),
            audio_group,
        )
        audio_form.addRow(self.save_audio_gaps_checkbox)
        audio_gaps_hint = QLabel(
            self.t(
                "Enable this if you plan to encode the Remux output later so Encode "
                "can reuse the audio gap information."
            ),
            audio_group,
        )
        audio_gaps_hint.setWordWrap(True)
        audio_form.addRow(audio_gaps_hint)
        self.allow_partial_missing_non_video_tracks_checkbox = QCheckBox(
            self.t("Allow partially missing non-video tracks"),
            audio_group,
        )
        self.allow_partial_missing_non_video_tracks_checkbox.setToolTip(
            self.t(
                "Retry failed audio or subtitle parts by PlayItem. Leave gaps where "
                "extraction still fails. A completely missing track or any missing video stops the task."
            )
        )
        audio_form.addRow(self.allow_partial_missing_non_video_tracks_checkbox)
        layout.addWidget(audio_group)

        mux_group = QGroupBox(self.t("Matroska muxing"), tab)
        mux_layout = QVBoxLayout(mux_group)
        self.compress_pgs_checkbox = QCheckBox(self.t("Compress PGS subtitles with zlib"), mux_group)
        self.compress_pgs_checkbox.setToolTip(
            self.t("Remux and Encode can mux PGS subtitles faster without compression. Compression reduces file size.")
        )
        mux_layout.addWidget(self.compress_pgs_checkbox)
        layout.addWidget(mux_group)

        device_group = QGroupBox(self.t("Video encoding devices"), tab)
        layout.addWidget(device_group)
        self.encode_device_controls = EncodeDeviceControls(self.t, device_group, manage_presets=True)
        device_layout = QVBoxLayout(device_group)
        self.gpu_enable_checkbox = QCheckBox(self.t("Enable GPU encoding"), device_group)
        self.gpu_enable_checkbox.setVisible(gpu_detection_supported())
        self.gpu_enable_checkbox.toggled.connect(self._gpu_encoding_toggled)
        device_layout.addWidget(self.gpu_enable_checkbox)
        device_layout.addWidget(self.encode_device_controls)
        if gpu_detection_supported():
            controls = QHBoxLayout()
            self.gpu_detection_button = QPushButton(self.t("Detect GPUs"), device_group)
            self.gpu_detection_button.setAutoDefault(False)
            self.gpu_detection_button.clicked.connect(self._detect_gpus)
            controls.addWidget(self.gpu_detection_button)
            self.gpu_report_copy_button = QPushButton(self.t("Copy report"), device_group)
            self.gpu_report_copy_button.setAutoDefault(False)
            self.gpu_report_copy_button.hide()
            self.gpu_report_copy_button.clicked.connect(self._copy_gpu_report)
            controls.addWidget(self.gpu_report_copy_button)
            controls.addStretch()
            device_layout.addLayout(controls)
            self.gpu_detection_report = QPlainTextEdit(device_group)
            self.gpu_detection_report.setAccessibleName(self.t("GPU detection report"))
            self.gpu_detection_report.setReadOnly(True)
            self.gpu_detection_report.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.gpu_detection_report.setMinimumHeight(170)
            self.gpu_detection_report.hide()
            device_layout.addWidget(self.gpu_detection_report)
        cpu_box = self.encode_device_controls.cpu_box
        self.default_encoder_combo = cpu_box.codec
        self.default_encoder_combo.addItem("x264", "x264")
        self.default_encoder_combo.addItem("x265", "x265")
        self.default_encoder_combo.addItem("SVT-AV1", "svtav1")
        self.default_bit_depth_combo = cpu_box.bit_depth
        self._cpu_preset_editor = cpu_box.preset_editor
        encode_group = QGroupBox(self.t("Default encode settings"), tab)
        encode_form = QFormLayout(encode_group)
        self.default_lossless_audio_combo = StyledComboBox(encode_group)
        self.default_lossless_audio_combo.addItem("FLAC", "flac")
        self.default_lossless_audio_combo.addItem("AAC", "aac")
        self.default_lossless_audio_combo.addItem("Opus", "opus")
        encode_form.addRow(
            self.t("Default lossless audio target"),
            self.default_lossless_audio_combo,
        )
        self.default_subtitle_mode_combo = StyledComboBox(encode_group)
        self.default_subtitle_mode_combo.addItem(self.t("External"), "external")
        self.default_subtitle_mode_combo.addItem(self.t("Softsub"), "softsub")
        self.default_subtitle_mode_combo.addItem(self.t("Hardsub"), "hardsub")
        encode_form.addRow(
            self.t("Default subtitle packaging"),
            self.default_subtitle_mode_combo,
        )
        self.default_getnative_checkbox = QCheckBox(
            self.t("Enable getnative by default"),
            encode_group,
        )
        encode_form.addRow(self.default_getnative_checkbox)
        self.getnative_max_height_spin = StyledSpinBox(encode_group)
        self.getnative_max_height_spin.setRange(*GETNATIVE_HEIGHT_RANGE)
        self.getnative_max_height_spin.setSpecialValueText(self.t("No limit"))
        self.getnative_max_height_spin.setSuffix(" px")
        self.getnative_max_height_spin.setToolTip(self.t(
            "Skip automatic getnative when the source height before cropping or scaling exceeds this value. "
            "Set it to 0 for no limit."
        ))
        encode_form.addRow(self.t("Maximum source height for getnative"), self.getnative_max_height_spin)
        self.default_auto_crop_checkbox = QCheckBox(
            self.t("Automatically crop detected black borders by default"),
            encode_group,
        )
        self.default_auto_crop_checkbox.setToolTip(self.t(
            "Automatic black-border detection can be wrong; verify the encoded picture."
        ))
        encode_form.addRow(self.default_auto_crop_checkbox)
        self.default_output_comparison_checkbox = QCheckBox(
            self.t("Output comparison images by default"),
            encode_group,
        )
        encode_form.addRow(self.default_output_comparison_checkbox)
        self.default_hdr_to_sdr_checkbox = QCheckBox(self.t("Convert HDR to SDR by default"), encode_group)
        encode_form.addRow(self.default_hdr_to_sdr_checkbox)
        self.default_frame_check_checkbox = QCheckBox(
            self.t("Check corrupted frames by default"),
            encode_group,
        )
        self.default_frame_check_checkbox.setToolTip(self.t(
            "After encoding, rerun the VPy and check the output frame by frame; "
            "this significantly increases processing time."
        ))
        encode_form.addRow(self.default_frame_check_checkbox)

        def create_frame_check_threshold_spin(tooltip: str) -> QDoubleSpinBox:
            spin = StyledDoubleSpinBox(encode_group)
            spin.setRange(0.0, 100.0)
            spin.setDecimals(2)
            spin.setSingleStep(1.0)
            spin.setSuffix(" dB")
            spin.setKeyboardTracking(False)
            spin.setToolTip(self.t(tooltip))
            return spin

        self.frame_check_luma_psnr_threshold_spin = (
            create_frame_check_threshold_spin(
                "Frames below this luma PSNR threshold are suspicious; "
                "raising it increases sensitivity."
            )
        )
        encode_form.addRow(
            self.t("Frame check luma PSNR threshold"),
            self.frame_check_luma_psnr_threshold_spin,
        )
        self.frame_check_chroma_psnr_threshold_spin = (
            create_frame_check_threshold_spin(
                "Frames below this chroma PSNR threshold on U or V are suspicious; "
                "raising it increases sensitivity."
            )
        )
        encode_form.addRow(
            self.t("Frame check chroma PSNR threshold"),
            self.frame_check_chroma_psnr_threshold_spin,
        )

        def create_vpy_strength_spin(maximum: float, tooltip: str) -> QDoubleSpinBox:
            spin = StyledDoubleSpinBox(encode_group)
            spin.setRange(0.0, maximum)
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setKeyboardTracking(False)
            spin.setToolTip(self.t(tooltip))
            return spin

        self.default_vpy_denoise_strength_spin = create_vpy_strength_spin(
            3.0,
            "Default VPy denoise strength; 0 disables it. Lower values preserve more grain and texture.",
        )
        encode_form.addRow(
            self.t("Default VPy denoise strength"),
            self.default_vpy_denoise_strength_spin,
        )
        self.default_vpy_dehalo_strength_spin = create_vpy_strength_spin(
            1.0,
            "Default VPy dehalo starts disabled. For visible sharpening halos, start around 0.15-0.25.",
        )
        encode_form.addRow(
            self.t("Default VPy dehalo strength"),
            self.default_vpy_dehalo_strength_spin,
        )
        self.default_vpy_dering_strength_spin = create_vpy_strength_spin(
            1.0,
            "Default VPy dering starts disabled. For visible ringing, start around 0.15-0.25.",
        )
        encode_form.addRow(
            self.t("Default VPy dering strength"),
            self.default_vpy_dering_strength_spin,
        )
        self.default_vpy_deband_strength_spin = create_vpy_strength_spin(
            1.0,
            "Default VPy deband blend; 0 disables it, 0.5 is the moderate default, and 1 applies the full adaptively masked result.",
        )
        encode_form.addRow(
            self.t("Default VPy deband strength"),
            self.default_vpy_deband_strength_spin,
        )
        self.default_vpy_antialiasing_strength_spin = create_vpy_strength_spin(
            1.0,
            "Default VPy anti-aliasing blend; 0 disables it, 0.5 is the moderate default, and 1 applies the full limited EEDI2 result.",
        )
        encode_form.addRow(
            self.t("Default VPy anti-aliasing strength"),
            self.default_vpy_antialiasing_strength_spin,
        )
        self.default_encoder_combo.currentIndexChanged.connect(
            lambda _=None: self._refresh_advanced_encode_options(True)
        )
        layout.addWidget(encode_group)
        layout.addStretch(1)
        return tab

    def _refresh_advanced_encode_options(self, refresh_presets: bool) -> None:
        encoder = str(self.default_encoder_combo.currentData() or "x265")
        previous_depth = str(self.default_bit_depth_combo.currentData() or "10")
        supports_12_bit = encoder == "x265"
        if encoder == "svtav1":
            executable = self._resolved_tools[ENCODER_PATH_NAMES[encoder]]
            supports_12_bit = "12" in probe_svt_av1_bit_depths(executable)
        depths = ("8", "10", "12") if supports_12_bit else ("8", "10")
        self.default_bit_depth_combo.blockSignals(True)
        try:
            self.default_bit_depth_combo.clear()
            for depth in depths:
                self.default_bit_depth_combo.addItem(
                    self.t({
                        "8": "8-bit",
                        "10": "10-bit",
                        "12": "12-bit",
                    }[depth]),
                    depth,
                )
            index = self.default_bit_depth_combo.findData(previous_depth)
            if index < 0:
                index = self.default_bit_depth_combo.findData("10")
            self.default_bit_depth_combo.setCurrentIndex(max(0, index))
        finally:
            self.default_bit_depth_combo.blockSignals(False)
        self.encode_device_controls.set_cpu_chroma_formats(encoder)
        if refresh_presets:
            self._cpu_preset_editor.set_mode(encoder, encode_presets_for_encoder(encoder))

    def _build_external_tools_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        description = QLabel(
            self.t("Relative paths are based on the directory containing {path}.").format(path=self._config_path)
            + "\n" + self.t("Leave a tool path empty for automatic discovery."),
            tab,
        )
        description.setWordWrap(True)
        description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(description)

        players = QHBoxLayout()
        players.setSpacing(12)
        self.mpls_player_combo = StyledComboBox(tab)
        self.video_player_combo = StyledComboBox(tab)
        self.mpls_player_combo.setToolTip(self.t(
            "System association opens the whole MPLS file without range, angle or external subtitle options. "
            "Files inside ISO images use mpv."
        ))
        self.video_player_combo.setToolTip(self.t(
            "Applies to individual MKV, MKA and M2TS files. Files inside ISO images use mpv."
        ))
        for title, combo in ((self.t("MPLS player"), self.mpls_player_combo),
                             (self.t("Single video player"), self.video_player_combo)):
            label = QLabel(title, tab)
            label.setBuddy(combo)
            label.setToolTip(combo.toolTip())
            combo.addItem("mpv", "mpv")
            combo.addItem(self.t("System association"), "system")
            players.addWidget(label)
            players.addWidget(combo, 1)
        layout.addLayout(players)

        checks = QHBoxLayout()
        self.check_vs_scripts_checkbox = QCheckBox(self.t("Automatically check for VS scripts"), tab)
        self.check_qaac_checkbox = QCheckBox(self.t("Automatically check for qaac"), tab)
        self.check_qaac_checkbox.setVisible(sys.platform == "win32")
        self.check_qaac_checkbox.clicked.connect(lambda: self._refresh_external_tool_detection())
        checks.addWidget(self.check_vs_scripts_checkbox)
        checks.addWidget(self.check_qaac_checkbox)
        checks.addStretch()
        layout.addLayout(checks)

        table = SelectionTableWidget(tab)
        table.setRowCount(len(TOOL_PATH_NAMES))
        table.setColumnCount(3)
        table.setItemDelegateForColumn(2, PathCellDelegate(table))
        self.external_tools_table = table
        table.setHorizontalHeaderLabels([
            self.t("Tool name"), self.t("Configured path"), self.t("Resolved path"),
        ])
        table.verticalHeader().hide()
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._tool_path_edits: dict[str, QLineEdit] = {}
        for row, name in enumerate(TOOL_PATH_NAMES):
            table.setItem(row, 0, QTableWidgetItem(name))
            table.setItem(row, 2, QTableWidgetItem())
            cell = QWidget(table)
            cell.setObjectName("toolPathCell")
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(3, 2, 3, 2)
            cell_layout.setSpacing(3)
            edit = PathEdit(cell, directory=name in TOOL_DIRECTORY_NAMES)
            edit.setToolTip(self.t("Edit the path directly or use Browse."))
            edit.editingFinished.connect(lambda name=name: self._tool_path_edited(name))
            self._tool_path_edits[name] = edit
            button = QPushButton(self.t("Browse"), cell)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, name=name: self._browse_tool_path(name))
            cell_layout.addWidget(edit, 1)
            cell_layout.addWidget(button)
            table.setCellWidget(row, 1, cell)
        layout.addWidget(table, 1)

        self.external_tools_status_label = QLabel(tab)
        self.external_tools_status_label.setWordWrap(True)
        layout.addWidget(self.external_tools_status_label)
        check = QPushButton(self.t("Check tool paths"), tab)
        check.clicked.connect(lambda: self._refresh_external_tool_detection(force=True, check_qaac=True))
        layout.addWidget(check, alignment=Qt.AlignmentFlag.AlignLeft)
        return tab

    def _browse_tool_path(self, name: str) -> None:
        path = choose_path(
            self, self.t("Select tool path"), self._resolved_tools[name] or str(self._config_path.parent),
            directory=name in TOOL_DIRECTORY_NAMES,
        )
        if path:
            self._tool_path_edits[name].setText(path)
            self._tool_path_edited(name)

    def _refresh_external_tool_detection(self, *, force: bool = False, check_qaac: bool = False) -> bool:
        table = self.external_tools_table
        configured = {name: edit.text() for name, edit in self._tool_path_edits.items()}
        check_qaac = check_qaac or self.check_qaac_checkbox.isChecked()
        discover_qaac = check_qaac or self.aac_encoder_combo.currentData() == "qaac"
        try:
            if force or configured != self._configured_tools or discover_qaac != self._qaac_discovery:
                self._resolved_tools = resolve_tool_paths(
                    configured, self._config_path.parent, discover_qaac=discover_qaac,
                )
                self._configured_tools = configured
                self._qaac_discovery = discover_qaac
        except ValueError as error:
            self.external_tools_status_label.setText(str(error))
            return False
        with using_tool_paths(self._resolved_tools):
            self._aac_encoder_errors = {}
            for index in range(1, self.aac_encoder_combo.count()):
                encoder = self.aac_encoder_combo.itemData(index)
                problem = ""
                if encoder != "qaac" or check_qaac:
                    try:
                        require_aac_encoder(encoder, refresh=force)
                    except (OSError, ValueError) as error:
                        problem = str(error)
                        self._aac_encoder_errors[encoder] = problem
                item = self.aac_encoder_combo.model().item(index)
                item.setEnabled(not problem)
                item.setToolTip(problem)
            self.aac_encoder_status.setText("\n".join(self._aac_encoder_errors.values()))
            self.aac_encoder_status.setVisible(bool(self._aac_encoder_errors))
            self.encode_device_controls.set_chroma_tool_paths(
                self._resolved_tools["FFMPEG_PATH"], self._resolved_tools["FFPROBE_PATH"],
            )
        missing = []
        optional = {"MPV_CONFIG_PATH", "MPV_PATH", "LIBASS_PATH", "LIBUDFREAD_PATH", "QAAC_PATH"}
        if sys.platform == "win32" or bundle_directory() is None:
            optional.add("PLUGIN_PATH")
        for row, name in enumerate(self._tool_path_edits):
            path = self._resolved_tools[name]
            item = table.item(row, 2)
            item.setText(path)
            item.setToolTip(path)
            if name == "QAAC_PATH" and not check_qaac:
                continue
            checked_tools = MKVTOOLNIX_TOOLS if name == "MKVTOOLNIX_PATH" else (name,)
            if (name not in optional or configured[name]) and not all(
                    tool_path_exists(tool, self._resolved_tools[tool]) for tool in checked_tools
            ):
                missing.append(name)
        self.external_tools_status_label.setText(
            self.t("The following tools could not be found or used: {tools}").format(tools=", ".join(missing))
            if missing else self.t("All configured tool paths were found.")
        )
        return True

    def _tool_path_edited(self, name: str) -> None:
        if self._refresh_external_tool_detection() and name == "SVT_AV1_PATH":
            self._refresh_advanced_encode_options(refresh_presets=False)

    def _gpu_encoding_toggled(self, enabled: bool) -> None:
        self.encode_device_controls.set_gpu_enabled(enabled)
        if not self.encode_device_controls.gpu_enabled:
            thread = self._gpu_diagnostic_thread
            if thread is not None and not thread.diagnostics:
                thread.cancel.set()
        elif not self.encode_device_controls.devices:
            self._start_gpu_detection(diagnostics=False)

    def _detect_gpus(self) -> None:
        self._start_gpu_detection(diagnostics=True)

    def _start_gpu_detection(self, *, diagnostics: bool) -> None:
        if self._gpu_diagnostic_thread is not None or getattr(self.parentWidget(), '_close_pending', False):
            return
        report = self.gpu_detection_report
        if diagnostics:
            report.clear()
            report.show()
            self.gpu_report_copy_button.show()
        if not self._refresh_external_tool_detection(force=True):
            if diagnostics:
                report.setPlainText(self.external_tools_status_label.text())
            return
        self.gpu_detection_button.setEnabled(False)
        self.gpu_detection_button.setText(self.t("Detecting GPUs..."))
        # The parent window keeps the thread alive during cancellation if Settings closes.
        with using_tool_paths(self._resolved_tools):
            thread = GpuProbeThread(
                self._resolved_tools["FFMPEG_PATH"], self._resolved_tools["FFPROBE_PATH"],
                self.parentWidget() or QApplication.instance(), diagnostics=diagnostics,
            )
        self._gpu_diagnostic_thread = thread
        thread.detail.connect(report.appendPlainText)
        thread.found.connect(self._accept_gpu_detection)
        thread.finished.connect(self._finish_gpu_diagnostic)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _accept_gpu_detection(self, devices: tuple[GpuEncodeDevice, ...]) -> None:
        thread = self._gpu_diagnostic_thread
        if thread is not None and not thread.cancel.is_set():
            self._gpu_detection_result = ((thread.ffmpeg, thread.ffprobe), devices)
            self.encode_device_controls.set_devices(devices)

    def detected_gpu_devices(self, ffmpeg: str, ffprobe: str) -> tuple[GpuEncodeDevice, ...] | None:
        if self._gpu_detection_result and self._gpu_detection_result[0] == (ffmpeg, ffprobe):
            return self._gpu_detection_result[1]
        return None

    def _finish_gpu_diagnostic(self) -> None:
        thread = self._gpu_diagnostic_thread
        self._gpu_diagnostic_thread = None
        self.gpu_detection_button.setText(self.t("Detect GPUs"))
        self.gpu_detection_button.setEnabled(True)
        if (thread is not None and thread.cancel.is_set() and self.isVisible()
                and self.encode_device_controls.gpu_enabled and not self.encode_device_controls.devices):
            self._start_gpu_detection(diagnostics=False)

    def _cancel_gpu_diagnostic(self) -> None:
        self.encode_device_controls.cancel_probe()
        if self._gpu_diagnostic_thread is not None:
            self._gpu_diagnostic_thread.cancel.set()

    def _copy_gpu_report(self) -> None:
        QApplication.clipboard().setText(self.gpu_detection_report.toPlainText())

    def accept(self) -> None:
        if not window_is_fading_out(self) and self._apply_settings():
            super().accept()

    def _apply_settings(self) -> bool:
        try:
            FilenamePreferences(**{k: e.text() for k, e in self.filename_edits.items()}).validate()
            validate_custom_preset_names(
                self._cpu_preset_editor.custom_presets, lambda _: ENCODE_PRESET_NAMES, self.t,
            )
            parameters = {choice.parameters for choice in self.encode_device_controls.gpu_choices().values()}
            devices = {device.key: device for device in self.encode_device_controls.devices}
            for saved in self.encode_device_controls.gpu_preferences():
                device = devices.get(saved.device)
                validate_custom_preset_names(
                    saved.custom_presets,
                    lambda scope: gpu_presets(device, *scope, available_only=False) if device is not None else (),
                    self.t,
                )
                parameters.update(preset.parameters.strip() for preset in saved.custom_presets)
            for value in parameters:
                hardware_encoder_parameters(value)
        except ValueError as error:
            AnimatedMessageBox.warning(self, self.t("Settings"), str(error))
            return False
        for edit, saved_path in (
            (self.main_background_edit, self._config.ui.main_background_path),
            (self.log_background_edit, self._config.ui.log_background_path),
        ):
            path = edit.text().strip()
            if not path or path == saved_path:
                continue
            path = os.path.abspath(os.path.expanduser(path))
            reader = QImageReader(path)
            reader.setAutoTransform(True)
            if reader.read().isNull():
                AnimatedMessageBox.warning(
                    self,
                    self.t("Settings"),
                    self.t("Could not read background image {path}. {error}").format(
                        path=path, error=reader.errorString(),
                    ),
                )
                edit.setFocus()
                return False
            edit.setText(path)
        if not self._refresh_external_tool_detection(check_qaac=self.aac_encoder_combo.currentData() == "qaac"):
            AnimatedMessageBox.warning(self, self.t("Settings"), self.external_tools_status_label.text())
            return False
        selected = self.selected_config()
        if problem := self._aac_encoder_errors.get(selected.audio.aac_encoder):
            AnimatedMessageBox.warning(self, self.t("Settings"), problem)
            return False
        if self._apply_config is not None and not self._apply_config(selected, self._resolved_tools):
            return False
        self._config = selected
        self.setWindowTitle(self.t("Settings"))
        return True

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: str | int | float) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _set_controls(self, config: AppConfig) -> None:
        self._vpy_template_editor.set_default(config.encode.default_vpy_template_id)
        self.check_vs_scripts_checkbox.setChecked(config.encode.check_vs_scripts)
        self.check_qaac_checkbox.setChecked(config.encode.check_qaac)
        self._set_combo_data(self.aac_encoder_combo, config.audio.aac_encoder)
        for name, edit in self._tool_path_edits.items():
            edit.setText(config.tools[name])
        self._refresh_external_tool_detection()
        self._set_combo_data(self.function_page_combo, config.startup.function_page)
        self._set_combo_data(self.episode_mode_combo, config.startup.episode_mode)
        for key, template in vars(config.filenames).items():
            self.filename_edits[key].setText(template)
        self._set_combo_data(self.language_combo, config.ui.language)
        self._set_combo_data(self.theme_combo, config.ui.theme)
        self._set_combo_data(self.ui_scale_combo, config.ui.scale_percent)
        self.font_size_spin.setValue(config.ui.font_size)
        for key, spin in self.table_spins.items():
            spin.setValue(getattr(config.ui.tables, key))
        for role, combo in self.font_family_combos.items():
            family = getattr(config.ui.fonts, role)
            if family and combo.findData(family) < 0:
                combo.addItem(family, family)
            self._set_combo_data(combo, family)
        self.opacity_spin.setValue(config.ui.opacity)
        self.close_to_tray_checkbox.setChecked(config.ui.close_to_tray)
        self.startup_update_checkbox.setChecked(config.ui.check_updates_on_startup)
        self.save_log_checkbox.setChecked(config.ui.save_log_to_file)
        self.suppress_mpv_output_checkbox.setChecked(config.ui.suppress_mpv_output)
        self._set_combo_data(self.mpls_player_combo, config.ui.mpls_player)
        self._set_combo_data(self.video_player_combo, config.ui.video_player)
        self.log_line_limit_spin.setValue(config.ui.log_line_limit)
        self._set_combo_data(self.log_theme_combo, config.ui.log_theme)
        self.diy_output.setText(config.diy.output)
        self.diy_text.setChecked(config.diy.text_srt)
        family = config.diy.text_font
        if family and self.diy_font.findData(family) < 0:
            self.diy_font.addItem(Path(family).name, family)
        self._set_combo_data(self.diy_font, family)
        self.diy_compatible.setChecked(config.diy.compatible)
        self.diy_ass_fonts.setText(config.diy.font_directory)
        self.diy_step.setValue(config.diy.animation_step)
        self.unchecked_subtitle_suffixes.setText(config.ui.unchecked_subtitle_suffixes)
        self.remux_output_edit.setText(config.paths.remux_output)
        self.encode_output_edit.setText(config.paths.encode_output)
        self.main_background_edit.setText(config.ui.main_background_path)
        self.main_background_opacity_spin.setValue(config.ui.main_background_opacity)
        self.main_background_blur_spin.setValue(config.ui.main_background_blur)
        self.log_background_edit.setText(config.ui.log_background_path)
        self.log_background_opacity_spin.setValue(config.ui.log_background_opacity)
        self.log_background_blur_spin.setValue(config.ui.log_background_blur)
        self.flac_compression_spin.setValue(config.audio.flac_compression_level)
        self.ffmpeg_flac_compression_spin.setValue(
            config.audio.ffmpeg_flac_compression_level
        )
        self.aac_bitrate_spin.setValue(config.audio.aac_bitrate_kbps)
        self.opus_bitrate_spin.setValue(config.audio.opus_bitrate_kbps)
        self.audio_duration_loss_threshold_spin.setValue(
            config.audio.duration_loss_fallback_threshold_seconds
        )
        self.remove_silent_tracks.setChecked(config.audio.remove_silent_tracks)
        self.remove_duplicate_tracks.setChecked(config.audio.remove_duplicate_tracks)
        self.remux_flac_default_checkbox.setChecked(
            config.remux.convert_lossless_audio_to_flac
        )
        self.remux_immersive_flac_checkbox.setChecked(
            config.remux.convert_immersive_audio_to_flac
        )
        self.allow_partial_missing_non_video_tracks_checkbox.setChecked(
            config.remux.allow_partial_missing_non_video_tracks
        )
        self.save_audio_gaps_checkbox.setChecked(config.remux.save_audio_gaps)
        self.save_disc_error_log_checkbox.setChecked(config.remux.save_disc_error_log)
        self.compress_pgs_checkbox.setChecked(config.remux.compress_pgs)
        self.keep_sp_checkbox.setChecked(config.remux.keep_sp_by_default)
        self.disc_filters.restore(config.disc_selection)
        self.disc_filters.player.restore(config.player)
        self._set_combo_data(self.title_source_combo, config.remux.disc_title_source)
        self._set_combo_data(self.title_language_combo, config.remux.disc_title_language)
        self._set_combo_data(self.cover_source_combo, config.remux.disc_cover_source)
        self.trim_logos.setChecked(config.remux.trim_opening_logos)
        self.filter_blank_end_chapters.setChecked(config.remux.filter_blank_end_chapters)
        self.bonus_episodes.setChecked(config.remux.bonus_episodes_as_sp)
        self.ocr_confidence_spin.setValue(config.remux.ocr_confidence_threshold)
        self.default_encoder_combo.blockSignals(True)
        try:
            self._set_combo_data(
                self.default_encoder_combo,
                config.encode.encoder,
            )
        finally:
            self.default_encoder_combo.blockSignals(False)
        self._refresh_advanced_encode_options(False)
        self._set_combo_data(
            self.default_bit_depth_combo,
            config.encode.bit_depth,
        )
        self._cpu_preset_editor.custom_presets = list(config.encode.custom_presets)
        self._cpu_preset_editor.set_mode(
            config.encode.encoder, encode_presets_for_encoder(config.encode.encoder),
            selected=config.encode.preset,
        )
        if config.encode.cpu_parameters is not None:
            self._cpu_preset_editor.set_parameter_override(config.encode.cpu_parameters)
        self.gpu_enable_checkbox.blockSignals(True)
        self.gpu_enable_checkbox.setChecked(config.encode.gpu_enabled)
        self.gpu_enable_checkbox.blockSignals(False)
        self.encode_device_controls.restore(config.encode)
        self._set_combo_data(
            self.default_lossless_audio_combo,
            config.encode.lossless_audio_codec,
        )
        self._set_combo_data(
            self.default_subtitle_mode_combo,
            config.encode.subtitle_mode,
        )
        self.default_getnative_checkbox.setChecked(config.encode.use_getnative)
        self.getnative_max_height_spin.setValue(config.encode.getnative_max_height)
        self.default_auto_crop_checkbox.setChecked(
            config.encode.auto_crop_black_borders
        )
        self.default_output_comparison_checkbox.setChecked(
            config.encode.output_comparison_images
        )
        self.default_hdr_to_sdr_checkbox.setChecked(config.encode.hdr_to_sdr)
        self.default_frame_check_checkbox.setChecked(
            config.encode.check_corrupted_frames
        )
        self.frame_check_luma_psnr_threshold_spin.setValue(
            config.encode.frame_check_luma_psnr_threshold_db
        )
        self.frame_check_chroma_psnr_threshold_spin.setValue(
            config.encode.frame_check_chroma_psnr_threshold_db
        )
        self.default_vpy_denoise_strength_spin.setValue(
            config.encode.vpy_denoise_strength
        )
        self.default_vpy_dehalo_strength_spin.setValue(
            config.encode.vpy_dehalo_strength
        )
        self.default_vpy_dering_strength_spin.setValue(
            config.encode.vpy_dering_strength
        )
        self.default_vpy_deband_strength_spin.setValue(
            config.encode.vpy_deband_strength
        )
        self.default_vpy_antialiasing_strength_spin.setValue(
            config.encode.vpy_antialiasing_strength
        )

    def selected_config(self) -> AppConfig:
        cpu_editor = self._cpu_preset_editor
        return replace(
            self._config,
            ui=UiPreferences(
                language=str(self.language_combo.currentData()),
                theme=str(self.theme_combo.currentData()),
                font_size=self.font_size_spin.value(),
                scale_percent=self.ui_scale_combo.currentData(),
                opacity=self.opacity_spin.value(),
                save_log_to_file=self.save_log_checkbox.isChecked(),
                suppress_mpv_output=self.suppress_mpv_output_checkbox.isChecked(),
                mpls_player=self.mpls_player_combo.currentData(),
                video_player=self.video_player_combo.currentData(),
                unchecked_subtitle_suffixes=self.unchecked_subtitle_suffixes.text().strip(),
                log_line_limit=self.log_line_limit_spin.value(),
                log_theme=str(self.log_theme_combo.currentData()),
                close_to_tray=self.close_to_tray_checkbox.isChecked(),
                check_updates_on_startup=self.startup_update_checkbox.isChecked(),
                main_background_path=self.main_background_edit.text().strip(),
                main_background_opacity=self.main_background_opacity_spin.value(),
                main_background_blur=self.main_background_blur_spin.value(),
                log_background_path=self.log_background_edit.text().strip(),
                log_background_opacity=self.log_background_opacity_spin.value(),
                log_background_blur=self.log_background_blur_spin.value(),
                tables=TablePreferences(**{key: spin.value() for key, spin in self.table_spins.items()}),
                fonts=FontPreferences(**{
                    role: str(combo.currentData() or "") for role, combo in self.font_family_combos.items()
                }),
            ),
            filenames=FilenamePreferences(**{k: e.text() for k, e in self.filename_edits.items()}),
            startup=StartupPreferences(
                function_page=str(self.function_page_combo.currentData()),
                episode_mode=str(self.episode_mode_combo.currentData()),
            ),
            diy=DiyPreferences(
                output=self.diy_output.text().strip(),
                text_font=str(self.diy_font.currentData() or ""),
                compatible=self.diy_compatible.isChecked(),
                font_directory=self.diy_ass_fonts.text().strip(),
                text_srt=self.diy_text.isChecked(),
                animation_step=self.diy_step.value(),
            ),
            paths=PathPreferences(
                remux_output=self.remux_output_edit.text().strip(),
                encode_output=self.encode_output_edit.text().strip(),
            ),
            tools=self._configured_tools.copy(),
            audio=AudioPreferences(
                remove_silent_tracks=self.remove_silent_tracks.isChecked(),
                remove_duplicate_tracks=self.remove_duplicate_tracks.isChecked(),
                flac_compression_level=self.flac_compression_spin.value(),
                ffmpeg_flac_compression_level=(
                    self.ffmpeg_flac_compression_spin.value()
                ),
                aac_encoder=str(self.aac_encoder_combo.currentData()),
                aac_bitrate_kbps=self.aac_bitrate_spin.value(),
                opus_bitrate_kbps=self.opus_bitrate_spin.value(),
                duration_loss_fallback_threshold_seconds=(
                    self.audio_duration_loss_threshold_spin.value()
                ),
            ),
            disc_selection=self.disc_filters.selected(),
            player=self.disc_filters.player.selected(),
            remux=RemuxPreferences(
                convert_lossless_audio_to_flac=(
                    self.remux_flac_default_checkbox.isChecked()
                ),
                convert_immersive_audio_to_flac=(
                    self.remux_immersive_flac_checkbox.isChecked()
                ),
                allow_partial_missing_non_video_tracks=(
                    self.allow_partial_missing_non_video_tracks_checkbox.isChecked()
                ),
                save_audio_gaps=self.save_audio_gaps_checkbox.isChecked(),
                save_disc_error_log=self.save_disc_error_log_checkbox.isChecked(),
                compress_pgs=self.compress_pgs_checkbox.isChecked(),
                keep_sp_by_default=self.keep_sp_checkbox.isChecked(),
                disc_title_language=self.title_language_combo.currentData(),
                disc_title_source=self.title_source_combo.currentData(),
                disc_cover_source=self.cover_source_combo.currentData(),
                trim_opening_logos=self.trim_logos.isChecked(),
                filter_blank_end_chapters=self.filter_blank_end_chapters.isChecked(),
                bonus_episodes_as_sp=self.bonus_episodes.isChecked(),
                ocr_confidence_threshold=self.ocr_confidence_spin.value(),
            ),
            encode=EncodePreferences(
                default_vpy_template_id=self._vpy_template_editor.default_id(),
                check_vs_scripts=self.check_vs_scripts_checkbox.isChecked(),
                check_qaac=self.check_qaac_checkbox.isChecked(),
                encoder=str(self.default_encoder_combo.currentData()),
                bit_depth=str(self.default_bit_depth_combo.currentData()),
                chroma_format=self.encode_device_controls.cpu_box.chroma.currentData() or "yuv420",
                preset=cpu_editor.selected_name.strip(),
                custom_presets=tuple(
                    replace(preset, name=preset.name.strip(), parameters=preset.parameters.strip())
                    for preset in cpu_editor.custom_presets
                ),
                cpu_enabled=self.encode_device_controls.cpu_preference(),
                cpu_parameters=cpu_editor.parameter_override,
                gpu_enabled=self.gpu_enable_checkbox.isChecked(),
                gpu_devices=tuple(
                    replace(
                        device,
                        preset=device.preset.strip(),
                        custom_presets=tuple(
                            replace(preset, name=preset.name.strip(), parameters=preset.parameters.strip())
                            for preset in device.custom_presets
                        ),
                    )
                    for device in self.encode_device_controls.gpu_preferences()
                ),
                lossless_audio_codec=str(
                    self.default_lossless_audio_combo.currentData()
                ),
                subtitle_mode=str(
                    self.default_subtitle_mode_combo.currentData()
                ),
                use_getnative=self.default_getnative_checkbox.isChecked(),
                getnative_max_height=self.getnative_max_height_spin.value(),
                auto_crop_black_borders=(
                    self.default_auto_crop_checkbox.isChecked()
                ),
                output_comparison_images=(
                    self.default_output_comparison_checkbox.isChecked()
                ),
                hdr_to_sdr=self.default_hdr_to_sdr_checkbox.isChecked(),
                check_corrupted_frames=(
                    self.default_frame_check_checkbox.isChecked()
                ),
                frame_check_luma_psnr_threshold_db=(
                    self.frame_check_luma_psnr_threshold_spin.value()
                ),
                frame_check_chroma_psnr_threshold_db=(
                    self.frame_check_chroma_psnr_threshold_spin.value()
                ),
                vpy_denoise_strength=(
                    self.default_vpy_denoise_strength_spin.value()
                ),
                vpy_dehalo_strength=(
                    self.default_vpy_dehalo_strength_spin.value()
                ),
                vpy_dering_strength=(
                    self.default_vpy_dering_strength_spin.value()
                ),
                vpy_deband_strength=(
                    self.default_vpy_deband_strength_spin.value()
                ),
                vpy_antialiasing_strength=(
                    self.default_vpy_antialiasing_strength_spin.value()
                ),
            ),
        )


__all__ = ["SettingsDialog"]
