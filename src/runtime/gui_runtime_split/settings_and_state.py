"""Application settings and persistent window-state integration."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import asdict, replace
from pathlib import Path

from PyQt6.QtCore import QByteArray, QThread, QTimer
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QWidget

from src.core.app_config import AppConfig, UiPreferences, WindowPreferences, save_app_config
from src.core.tool_paths import active_tool_paths
from src.runtime.audio_conversion import AudioEncodingSettings
from src.runtime.gui_runtime_classes.encode_devices import GPU_PROBE_THREAD_TYPES
from src.runtime.gui_runtime_classes.settings_dialog import SettingsDialog
from src.runtime.gui_runtime_classes.widget_animations import AnimatedMessageBox
from src.runtime.program_update import UpdatePackage, start_program_update
from src.runtime.remux import remux_output_directory
from .gui_base import BluraySubtitleGuiBase


class SettingsStateMixin(BluraySubtitleGuiBase):
    def _captured_audio_encoding_settings(self) -> AudioEncodingSettings:
        return AudioEncodingSettings(**asdict(self._app_config.audio))

    def _apply_saved_encode_devices(self) -> None:
        encode = self._app_config.encode
        tool_text = {
            "x264": "x264",
            "x265": "x265",
            "svtav1": "SvtAv1",
        }[encode.encoder]
        self.encode_tool_combo.setCurrentText(tool_text)
        self._refill_encode_bit_depth_combo(tool_text)
        depth_index = self.encode_bit_depth_combo.findData(encode.bit_depth)
        if depth_index >= 0:
            self.encode_bit_depth_combo.setCurrentIndex(depth_index)
        preset_index = self.x265_preset_combo.findData(encode.preset)
        self.x265_preset_combo.blockSignals(True)
        try:
            self.x265_preset_combo.setCurrentIndex(
                preset_index if preset_index >= 0 else 0
            )
        finally:
            self.x265_preset_combo.blockSignals(False)
        self._encode_setting_updating = True
        try:
            self.x265_params_edit.setPlainText(
                encode.cpu_parameters if encode.cpu_parameters is not None
                else self._encode_preset_params.get(encode.preset, "")
            )
        finally:
            self._encode_setting_updating = False
        self.encode_device_controls.restore(encode)
        self._refresh_cpu_encode_command()

    def _apply_saved_encode_defaults(self, *, devices=None) -> None:
        self._apply_saved_encode_devices()
        encode = self._app_config.encode
        self._set_combo_value(
            self.encode_lossless_audio_combo,
            encode.lossless_audio_codec,
        )
        self.use_getnative_checkbox.setChecked(encode.use_getnative)
        self.auto_crop_black_borders_checkbox.setChecked(
            encode.auto_crop_black_borders
        )
        self.output_comparison_checkbox.setChecked(
            encode.output_comparison_images
        )
        self.hdr_to_sdr_checkbox.setChecked(encode.hdr_to_sdr)
        self.frame_check_checkbox.setChecked(
            encode.check_corrupted_frames
        )
        self.vpy_denoise_strength_spin.setValue(encode.vpy_denoise_strength)
        self.vpy_dehalo_strength_spin.setValue(encode.vpy_dehalo_strength)
        self.vpy_dering_strength_spin.setValue(encode.vpy_dering_strength)
        self.vpy_deband_strength_spin.setValue(encode.vpy_deband_strength)
        self.vpy_antialiasing_strength_spin.setValue(
            encode.vpy_antialiasing_strength
        )
        subtitle_radio = {
            "external": self.sub_pack_external_radio,
            "softsub": self.sub_pack_soft_radio,
            "hardsub": self.sub_pack_hard_radio,
        }[encode.subtitle_mode]
        subtitle_radio.setChecked(True)
        self.remux_flac_checkbox.setChecked(
            self._app_config.remux.convert_lossless_audio_to_flac
        )
        self.encode_device_controls.refresh(
            self._resolved_tool_paths.get("FFMPEG_PATH", ""),
            self._resolved_tool_paths.get("FFPROBE_PATH", ""), detected=devices,
        )

    def _sync_output_folder(self, parent: str = '', *, typing: bool = False) -> None:
        """Suggest the complete path only in the editor. Execution never adds another component."""
        page = self.get_selected_function_id()
        if page not in (3, 4):
            return
        field = self.bdmv_folder_path
        if page == 4:
            task = 'Encode'
            if self._encode_input_mode == 'remux':
                field = self.remux_folder_path
            elif self._encode_input_mode == 'demux':
                field = self.track_file_panel.folder
        elif self.mux_files_radio.isChecked():
            task = 'Mux'
            field = self.track_file_panel.folder
        else:
            task = 'Demux' if self.demux_radio.isChecked() else 'Remux'
        source = self._normalize_path_input(field.text())
        if source:
            source = os.path.abspath(source)
        key = (task, os.path.normcase(source))
        self._output_context = key
        self.output_folder_path.setToolTip('')
        if parent:
            self._output_parents[page] = os.path.abspath(parent)
            self._output_folder_values.pop((task, ''), None)
            if source:
                self._output_source_parents[key] = self._output_parents[page]
                self._output_folder_values.pop(key, None)
        elif source and (task, '') in self._output_folder_values:
            # Bind a destination entered first to the complete source, never to a partial keystroke.
            if typing:
                self.output_folder_path.setText(self._output_folder_values[(task, '')])
                return
            self._output_folder_values[key] = self._output_folder_values.pop((task, ''))
        if not parent and key in self._output_folder_values:
            self.output_folder_path.setText(self._output_folder_values[key])
            return
        # A chosen parent stays bound to its source. Only a typed full path overrides the rule.
        base = self._normalize_path_input(self._output_source_parents.get(key, self._output_parents[page]))
        destination = os.path.abspath(base) if base else ''
        if source:
            batch = None
            if field is self.bdmv_folder_path and self._bdmv_source_state_path == key[1]:
                batch = self.table1.batch_names()
                # A direct BDMV/PLAYLIST selection has a disc root above the chosen directory.
                if self.table1.rowCount() == 1:
                    disc = self.table1.disc_type(0)
                    if disc and Path(source).is_relative_to(os.path.abspath(disc.root)):
                        source = os.path.abspath(disc.root)
            try:
                destination = remux_output_directory(
                    destination or os.path.dirname(source), source, self._app_config.filenames, task=task, batch=batch)
            except ValueError as error:
                self.output_folder_path.setToolTip(str(error))
                destination = ''
        self.output_folder_path.setText(destination)

    def _edit_output_folder(self, text: str) -> None:
        self.output_folder_path.setToolTip('')
        if text or self._output_context[1]:
            self._output_folder_values[self._output_context] = text
        else:
            self._output_folder_values.pop(self._output_context, None)

    def _window_geometry_text(self, window: QWidget | None = None) -> str:
        target = self if window is None else window
        return bytes(target.saveGeometry().toBase64()).decode("ascii")

    @staticmethod
    def _restore_saved_window_geometry(window: QWidget, geometry: str) -> bool:
        encoded = QByteArray.fromBase64(geometry.encode("ascii"))
        # Qt may reject saved geometry after the screen layout or scale changes.
        return not encoded.isEmpty() and window.restoreGeometry(encoded)

    def _restore_window_geometry(self) -> bool:
        self._window_geometry_restored = self._restore_saved_window_geometry(
            self, self._app_config.window.geometry,
        )
        return self._window_geometry_restored

    def _current_window_preferences(self) -> WindowPreferences:
        log_geometry = self._app_config.window.log_geometry
        if self._log_dialog is not None:
            log_geometry = self._window_geometry_text(self._log_dialog)
        return WindowPreferences(geometry=self._window_geometry_text(), log_geometry=log_geometry)

    def _save_log_window_geometry(self) -> None:
        if self._close_pending or self._app_config_load_failed or self._log_dialog is None:
            return
        geometry = self._window_geometry_text(self._log_dialog)
        if geometry == self._app_config.window.log_geometry:
            return
        updated = replace(
            self._app_config,
            window=replace(self._app_config.window, log_geometry=geometry),
        )
        try:
            save_app_config(updated, self._app_config_path, preserve_tools=True)
        except Exception as error:
            self._show_app_config_error("save", error)
        else:
            self._app_config = updated

    @staticmethod
    def _set_combo_value(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _apply_saved_ui_preferences(self, previous: UiPreferences | None = None) -> None:
        ui = self._app_config.ui
        self._tray_icon.setVisible(ui.close_to_tray)
        if self._application_log is not None:
            self._application_log.set_line_limit(ui.log_line_limit)
            if self._log_dialog is not None:
                self._log_dialog.set_line_limit(ui.log_line_limit)
            self._application_log.set_log_directory(
                self._app_config_path.parent / "logs" if ui.save_log_to_file else None,
            )
        for combo, value in (
            (self.language_combo, ui.language),
            (self.theme_combo, ui.theme),
        ):
            combo.blockSignals(True)
            try:
                self._set_combo_value(combo, value)
            finally:
                combo.blockSignals(False)
        self.font_size_combo.blockSignals(True)
        try:
            index = self.font_size_combo.findData(ui.font_size)
            self.font_size_combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            self.font_size_combo.blockSignals(False)
        self.opacity_slider.blockSignals(True)
        try:
            self.opacity_slider.setValue(ui.opacity)
        finally:
            self.opacity_slider.blockSignals(False)
        if previous is None or ui.font_size != previous.font_size or ui.fonts != previous.fonts:
            self._apply_ui_font_size(ui.font_size)
        if previous is None or ui.tables != previous.tables:
            self.table1.playlist_rows = ui.tables.playlist_rows
            self.table1.fit_disc_rows()
            self.table1.height_handle.set_default_height(ui.tables.sources_height)
            self.table2.height_handle.set_default_height(ui.tables.main_height)
            self.disc_tasks.table.height_handle.set_default_height(ui.tables.main_height)
            self.table3.height_handle.set_default_height(ui.tables.sp_height)
        if previous is None or ui.theme != previous.theme:
            self._apply_theme(ui.theme)
        elif ui.log_theme != previous.log_theme:
            self._apply_log_dialog_theme()
        if previous is None or ui.opacity != previous.opacity:
            self._apply_window_opacity()
        if previous is None or ui.language != previous.language:
            self._apply_language(ui.language)
        if previous is not None and ui.unchecked_subtitle_suffixes != previous.unchecked_subtitle_suffixes:
            self.match_panels[1].rematch()
        self.set_background_image(ui.main_background_path, ui.main_background_opacity, ui.main_background_blur)
        if self._log_dialog is not None:
            self._log_dialog.set_background_image(ui.log_background_path, ui.log_background_opacity, ui.log_background_blur)
        self._startup_update_notice.set_check_enabled(ui.check_updates_on_startup)

    def _show_app_config_error(self, action: str, error: Exception | str) -> None:
        template = (
            "Could not load application settings: {error}"
            if action == "load"
            else "Could not save application settings: {error}"
        )
        AnimatedMessageBox.warning(
            self,
            self.t("Settings"),
            self.t(template).format(error=self.t(str(error))),
        )

    def _start_program_update(self, package: UpdatePackage) -> None:
        if self._close_pending or getattr(self, '_current_cancel_event', None) is not None or any(
            thread.isRunning() and not isinstance(thread, GPU_PROBE_THREAD_TYPES)
            for thread in self.findChildren(QThread)
        ):
            raise RuntimeError(self.t("Finish or cancel the running task before updating."))
        # The updater waits for process exit, so normal shutdown can cancel and drain probes.
        start_program_update(package)
        self._close_pending = True
        QTimer.singleShot(0, self.close)

    def _confirm_ui_scale_restart(self, dialog: SettingsDialog) -> bool:
        title = self.t("UI scale")
        if (getattr(self, "_current_cancel_event", None) is not None or self._bdmv_load_pending
                or any(thread.isRunning() for thread in self.findChildren(QThread))):
            AnimatedMessageBox.information(
                dialog, title, self.t("A task is running. The new UI scale will take effect on the next launch."),
            )
            return False
        prompt = AnimatedMessageBox(
            AnimatedMessageBox.Icon.Question, title,
            self.t("Restart the app now to apply the new UI scale? Restarting closes the currently open content."),
            parent=dialog,
        )
        restart = prompt.addButton(self.t("Restart now"), AnimatedMessageBox.ButtonRole.AcceptRole)
        later = prompt.addButton(self.t("Later"), AnimatedMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(later)
        prompt.exec()
        confirmed = prompt.clickedButton() == restart
        prompt.deleteLater()
        return confirmed

    def _show_settings_dialog(self) -> None:
        restart_requested = False

        def apply_config(config: AppConfig, resolved_tools: Mapping[str, str]) -> bool:
            nonlocal restart_requested
            previous = self._app_config
            previous_ui = self._current_ui_preferences()
            selected = replace(config, window=self._current_window_preferences())
            try:
                save_app_config(
                    selected, self._app_config_path,
                    preserve_tools=not self._app_config_load_failed and selected.tools == previous.tools,
                )
            except Exception as error:
                self._show_app_config_error("save", error)
                return False
            self._app_config = selected
            self._app_config_load_failed = False
            tools_changed = self._resolved_tool_paths != resolved_tools
            fonts_changed = (self._resolved_tool_paths.get("LIBASS_PATH") != resolved_tools.get("LIBASS_PATH")
                             or selected.diy.font_directory != previous.diy.font_directory)
            self._resolved_tool_paths = resolved_tools
            active_tool_paths.set(resolved_tools)
            if fonts_changed:
                self.match_panels[1].check_fonts()
            current_preset = self.x265_preset_combo.currentData()
            refresh_cpu_parameters = (
                selected.encode.custom_presets != previous.encode.custom_presets
                and self.x265_params_edit.toPlainText() == self._encode_preset_params.get(current_preset)
            )
            if selected.encode != previous.encode:
                self._reload_encode_preset_parameters()
            if selected.encode != previous.encode or tools_changed:
                self._refresh_encode_tool_dependent_ui(refresh_cpu_parameters)
            if any(getattr(selected.encode, name) != getattr(previous.encode, name) for name in (
                "encoder", "bit_depth", "preset", "chroma_format", "cpu_enabled", "cpu_parameters",
            )):
                self._apply_saved_encode_devices()
            elif selected.encode.gpu_devices != previous.encode.gpu_devices:
                self.encode_device_controls.restore(selected.encode)
            elif selected.encode.gpu_enabled != previous.encode.gpu_enabled:
                self.encode_device_controls.set_gpu_enabled(selected.encode.gpu_enabled)
            if selected.encode.hdr_to_sdr != previous.encode.hdr_to_sdr:
                self.hdr_to_sdr_checkbox.setChecked(selected.encode.hdr_to_sdr)
            ffmpeg, ffprobe = resolved_tools.get("FFMPEG_PATH", ""), resolved_tools.get("FFPROBE_PATH", "")
            detected = dialog.detected_gpu_devices(ffmpeg, ffprobe)
            if detected is not None or tools_changed or selected.encode.gpu_enabled != previous.encode.gpu_enabled:
                self.encode_device_controls.refresh(ffmpeg, ffprobe, detected=detected)
            for function_id, old_path, new_path in (
                (3, previous.paths.remux_output, selected.paths.remux_output),
                (4, previous.paths.encode_output, selected.paths.encode_output),
            ):
                if new_path != old_path:
                    self._output_parents[function_id] = new_path
                    if self.get_selected_function_id() == function_id:
                        self._sync_output_folder()
            if selected.remux.video_container != previous.remux.video_container:
                self._set_combo_value(self.video_container_combo, selected.remux.video_container)
            elif tools_changed or selected.remux.save_audio_gaps != previous.remux.save_audio_gaps:
                from src.runtime.gui_runtime_classes.video_container import refresh_containers
                refresh_containers(self)
            if selected.diy != previous.diy:
                self.diy_page.author.apply_defaults(previous.diy, selected.diy)
            if (selected.remux.disc_title_source != previous.remux.disc_title_source
                    or selected.remux.disc_cover_source != previous.remux.disc_cover_source
                    or selected.remux.disc_title_language != previous.remux.disc_title_language
                    or selected.remux.ocr_confidence_threshold != previous.remux.ocr_confidence_threshold
                    or selected.filenames != previous.filenames
                    or (selected.filenames.uses_media_names and selected.remux.convert_immersive_audio_to_flac
                        != previous.remux.convert_immersive_audio_to_flac)):
                self._apply_filename_preferences()
            rules_changed = (selected.disc_selection != previous.disc_selection
                             or selected.remux.keep_sp_by_default != previous.remux.keep_sp_by_default
                             or selected.remux.ocr_confidence_threshold != previous.remux.ocr_confidence_threshold)
            if selected.remux.trim_opening_logos != previous.remux.trim_opening_logos:
                self._on_auto_trim_toggled()
            changed_mains = False
            loaded_disc = (self._bdmv_source_state_path and self.get_selected_function_id() in (3, 4)
                           and not (self.get_selected_function_id() == 4 and self._encode_input_mode != 'bdmv'))
            if loaded_disc and selected.remux.bonus_episodes_as_sp != previous.remux.bonus_episodes_as_sp:
                for row in range(self.table1.rowCount()):
                    if source := self.table1.disc_type(row):
                        changed_mains |= source.apply_bonus_episodes(selected.remux.bonus_episodes_as_sp)
            if changed_mains:
                self._refresh_track_selection_config_for_selected_main()
                self._resync_episode_tables_from_main_mpls_selection()
            elif rules_changed and loaded_disc:
                self.refresh_sp_table()
            elif loaded_disc and (tools_changed or selected.ui.mpls_player != previous.ui.mpls_player
                                  or selected.ui.video_player != previous.ui.video_player):
                self._refresh_sp_play_buttons()
            self._apply_saved_ui_preferences(previous_ui)
            self._apply_window_opacity(dialog)
            if selected.ui.scale_percent != previous.ui.scale_percent:
                active_scale = QApplication.instance().property("uiScalePercent") or 0
                if selected.ui.scale_percent != active_scale and self._confirm_ui_scale_restart(dialog):
                    restart_requested = True
                    QTimer.singleShot(0, lambda: dialog.done(QDialog.DialogCode.Accepted))
            return True

        dialog = SettingsDialog(
            replace(self._app_config, ui=self._current_ui_preferences()),
            self.t,
            self,
            config_path=self._app_config_path,
            resolved_tools=self._resolved_tool_paths,
            apply_config=apply_config,
            start_update=self._start_program_update,
        )
        dialog.translations_changed.connect(lambda: self._apply_language(self._language_code))
        dialog.encode_device_controls.set_devices(self.encode_device_controls.devices)
        self.encode_device_controls.devices_changed.connect(dialog.encode_device_controls.set_devices)
        self._apply_window_opacity(dialog)
        dialog.exec()
        dialog.deleteLater()
        self._reload_encode_vpy_templates()
        if restart_requested:
            self._restart_for_ui_scale = True
            self._exit_application()

    def _current_ui_preferences(self) -> UiPreferences:
        font_size = int(getattr(self, "_ui_font_point_size", 10) or 10)
        return replace(
            self._app_config.ui,
            language=str(self.language_combo.currentData() or "en"),
            theme=str(self.theme_combo.currentData() or "light"),
            font_size=max(6, min(14, font_size)),
            opacity=self.opacity_slider.value(),
        )

    def _save_application_state(self) -> None:
        if getattr(self, "_app_config_load_failed", False):
            return
        updated = replace(
            self._app_config,
            window=self._current_window_preferences(),
            ui=self._current_ui_preferences(),
        )
        save_app_config(updated, self._app_config_path, preserve_tools=True)
        self._app_config = updated


__all__ = ["SettingsStateMixin"]
