"""Target module for VPy edit/preview methods of `BluraySubtitleGUI`."""

import os
import re
import sys
import tempfile
from contextlib import ExitStack, suppress
from contextvars import copy_context
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from typing import Optional
from uuid import uuid4

from PyQt6.QtCore import QProcess, QProcessEnvironment, QSignalBlocker, QThread, Qt
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLineEdit, QPushButton, QTableWidget, QVBoxLayout, QWidget,
)

from src.core import disc_files
from src.core.disc_stream import media_input
from src.core.atomic_text import write_text_atomic
from src.core.settings import ENCODE_SP_LABELS
from src.core.tool_paths import bundle_directory, is_bundled_tool, require_tool_path, tool_path
from src.core.video_format import OutputResolution
from src.exports.utils import get_vspipe_environment, system_tool_environment
from src.runtime import TaskCancelled
from src.runtime.encode_source import hdr_to_sdr_source, probe_actual_encode_source
from src.runtime.gui_runtime_classes.custom_box import PathEdit
from src.runtime.gui_runtime_classes.custom_table_widget import StyledComboBox
from src.runtime.gui_runtime_classes.file_dialog import choose_path
from src.runtime.gui_runtime_classes.scan_progress_dialog import ScanProgressDialog
from src.runtime.hdr_to_sdr import HdrToSdrSource
from src.runtime.track_files import demux_video_options
from src.runtime.video_crop import VideoCropPlan, detect_black_borders, remove_vapoursynth_crop, write_vapoursynth_crop
from src.runtime.gui_runtime_classes.widget_animations import AnimatedDialog, AnimatedMessageBox
from src.runtime.vpy_output import vpy_with_output_format
from src.runtime.vpy_templates import BUILTIN_VPY_TEMPLATE, VpyTemplate, bind_vpy_paths, bind_vpy_source, vpy_source_path, vpy_subtitle_path
from .gui_base import BluraySubtitleGuiBase


@dataclass(frozen=True)
class _LoadedVpy:
    path: Path
    template_id: str
    source: str
    subtitle: str


class _PreviewSourceThread(QThread):
    def __init__(
            self, source: str, parent: QWidget, *, input_mode: str, analyze_crop: bool, hdr_to_sdr: bool,
            demux_options: dict[str, str],
    ) -> None:
        super().__init__(parent)
        self.source = source
        self.context = copy_context()
        self.cancel = Event()
        self.input_mode = input_mode
        self.demux_options = demux_options
        self.analyze_crop = analyze_crop
        self.hdr_to_sdr = hdr_to_sdr
        self.crop_plan: VideoCropPlan | None = None
        self.hdr_source: HdrToSdrSource | None = None
        self.error: Exception | None = None

    def requestInterruption(self) -> None:
        self.cancel.set()
        super().requestInterruption()

    def run(self) -> None:
        try:
            source = None
            if self.hdr_to_sdr:
                source = self.context.run(probe_actual_encode_source, self.source, cancel_event=self.cancel)
                self.hdr_source = hdr_to_sdr_source(source, input_mode=self.input_mode)
            if self.analyze_crop:
                environment = None
                if self.demux_options:
                    environment = get_vspipe_environment(
                        self.context.run(require_tool_path, 'VSPIPE_PATH'), self.context.run(tool_path, 'PLUGIN_PATH'),
                    )
                    environment.update(self.demux_options)
                self.crop_plan = self.context.run(
                    detect_black_borders, self.source, cancel_event=self.cancel, source_probe=source,
                    demux_env=environment,
                )
        except TaskCancelled:
            pass
        except Exception as error:
            self.error = error


class VpyEditPreviewMixin(BluraySubtitleGuiBase):
    def _current_vpy_processing_values(self) -> dict[str, float]:
        controls = (
            ('denoise_strength', 'vpy_denoise_strength_spin', 0.6),
            ('dehalo_strength', 'vpy_dehalo_strength_spin', 0.0),
            ('dering_strength', 'vpy_dering_strength_spin', 0.0),
            ('deband_strength', 'vpy_deband_strength_spin', 0.5),
            (
                'antialiasing_strength',
                'vpy_antialiasing_strength_spin',
                0.5,
            ),
        )
        values: dict[str, float] = {}
        for script_name, attribute_name, default in controls:
            control = getattr(self, attribute_name, None)
            values[script_name] = float(control.value()) if control is not None else default
        return values

    @staticmethod
    def _patch_vpy_processing_value_in_text(
            text: str,
            values: dict[str, float],
    ) -> str:
        for name, value in values.items():
            match = re.match(
                rf'^({re.escape(name)}\s*=\s*)'
                rf'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?'
                rf'(\s*(#.*)?)$',
                text,
            )
            if match:
                return f'{match.group(1)}{format(value, ".6g")}{match.group(2)}'
        return text

    def _selected_output_bits_for_vpy(self) -> int:
        """Bits for ``fmtc.bitdepth(..., bits=N)``: follows Encode UI / BD encode constraints."""
        try:
            fn = getattr(self, '_current_encode_tool_and_depth', None)
            if callable(fn):
                _t, depth = fn()
                if str(depth).isdigit():
                    return int(depth)
        except Exception:
            pass
        try:
            bdc = getattr(self, 'encode_bit_depth_combo', None)
            if bdc is not None:
                d = bdc.currentData()
                if d is not None and str(d).isdigit():
                    return int(d)
        except Exception:
            pass
        return 10

    @staticmethod
    def _patch_fmtc_output_bits_in_text(raw_line: str, bits: int) -> str:
        """Rewrite only final-output fmtc lines (LHS ``res``), not intermediates like ``src16 = fmtc(src8,…)``."""
        s = raw_line.lstrip()
        if re.match(r"res\s*=\s*core\.fmtc\.bitdepth\s*\(\s*src8\s*,", s):
            return re.sub(
                r"(core\.fmtc\.bitdepth\(\s*src8\s*,\s*bits\s*=\s*)\d+",
                lambda m: m.group(1) + str(int(bits)),
                raw_line,
                count=1,
            )
        if re.match(r"res\s*=\s*core\.fmtc\.bitdepth\s*\(\s*res\s*,", s):
            return re.sub(
                r"(core\.fmtc\.bitdepth\(\s*res\s*,\s*bits\s*=\s*)\d+",
                lambda m: m.group(1) + str(int(bits)),
                raw_line,
                count=1,
            )
        return raw_line

    def _sync_encode_row_vpy(
            self, table: QTableWidget, row: int, *, template_id: str | None = None, imported: str | None = None,
    ) -> None:
        if self.get_selected_function_id() != 4:
            return
        labels = table.property('columnKeys') or ()
        if 'vpy_path' not in labels:
            return
        widget = table.cellWidget(row, labels.index('vpy_path'))
        if widget is None:
            return
        editor = widget.findChild(QLineEdit)
        identity = self._encode_row_source_key(table, row)
        if identity is None or (table is self.table3 and not self._is_independent_sp_video_row(row)):
            editor.clear()
            return

        if self._encode_input_mode == 'bdmv':
            root = self.bdmv_folder_path.text().strip()
            if not root:
                return
            if table is self.table2:
                name_item = table.item(row, labels.index('output_name'))
                if name_item is None:
                    return
                # Distinguish duplicate spans without tying edited scripts to OCR preferences.
                menu_name = getattr(name_item, 'menu_filename', None)
                identity += (menu_name.fallback if menu_name else str(name_item.data(Qt.ItemDataRole.UserRole) or row),)
            source_path = ''  # The worker binds the demuxed stream when it exists.
        else:
            root = (self.track_file_panel.folder if self._encode_input_mode == 'demux'
                    else self.remux_folder_path).text().strip()
            source_path = self._encode_row_video_path(table, row)
            if not source_path:
                return
            source_path = os.path.abspath(source_path)

        scope = (self._encode_input_mode, os.path.normcase(os.path.abspath(root)))
        if scope != self._vpy_scope:
            self._vpy_scope = scope
            self._vpy_rows.clear()

        subtitle = ''
        if self.sub_pack_hard_radio.isChecked() and 'sub_path' in labels:
            item = table.item(row, labels.index('sub_path'))
            if item is not None and item.text().strip():
                subtitle = os.path.abspath(item.text().strip())
        existing = self._vpy_rows.get(identity)
        if existing is None or template_id is not None or imported is not None:
            template = self._vpy_batch_template or self.vpy_templates.default(
                self._app_config.encode.default_vpy_template_id,
            )
            remembered = self._vpy_template_by_source.get(identity) if template_id is None else template_id
            if imported is None:
                if remembered:
                    try:
                        template = self.vpy_templates.read(remembered)
                    except FileNotFoundError:
                        if template_id is not None:
                            raise
                        self._vpy_template_by_source.pop(identity, None)
            selected_id = template.id if imported is None else ''
            script = self._encode_vpy_template_script(template) if imported is None else imported
            if self._vpy_work is None:
                root_dir = self._app_config_path.parent / 'vpy'
                root_dir.mkdir(parents=True, exist_ok=True)
                self._vpy_work = tempfile.TemporaryDirectory(prefix='rows-', dir=root_dir, ignore_cleanup_errors=True)
            path = existing.path if existing is not None else Path(self._vpy_work.name) / f'{uuid4().hex}.vpy'
            write_text_atomic(path, bind_vpy_paths(script, source_path, subtitle))
            existing = _LoadedVpy(path, selected_id, source_path, subtitle)
            if template_id:
                self._vpy_template_by_source[identity] = template_id
            elif template_id == '' or imported is not None:
                self._vpy_template_by_source.pop(identity, None)
        elif (existing.source, existing.subtitle) != (source_path, subtitle):
            script = existing.path.read_text(encoding='utf-8-sig')
            write_text_atomic(existing.path, bind_vpy_paths(script, source_path, subtitle))
            existing = replace(existing, source=source_path, subtitle=subtitle)
        self._vpy_rows[identity] = existing
        editor.setText(str(existing.path))
        widget.setProperty('vpyTemplateId', existing.template_id)
        widget.setProperty('vpyTemplateOverrideId', self._vpy_template_by_source.get(identity, ''))

    def _encode_vpy_template_script(self, template: VpyTemplate) -> str:
        if not template.builtin:
            return template.script
        values = self._current_vpy_processing_values()
        return '\n'.join(self._patch_vpy_processing_value_in_text(line, values) for line in template.script.splitlines())

    def _reload_encode_vpy_templates(self) -> None:
        try:
            templates = self.vpy_templates.list()
        except (OSError, RuntimeError, SyntaxError, ValueError) as error:
            self._show_error_dialog(str(error))
            return
        combo = self.encode_vpy_template_combo
        previous = self._vpy_batch_template
        with QSignalBlocker(combo):
            combo.clear()
            for template in templates:
                combo.addItem(template.name, template.id)
            index = combo.findData(previous.id) if previous is not None else -1
            if index < 0:
                index = combo.findData(self._app_config.encode.default_vpy_template_id)
            combo.setCurrentIndex(max(0, index))
        if previous is not None and combo.currentData() == previous.id:
            self._vpy_batch_template = templates[combo.currentIndex()]
        else:
            self._apply_encode_batch_vpy_template()

    def _apply_encode_batch_vpy_template(self) -> None:
        combo = self.encode_vpy_template_combo
        previous = self._vpy_batch_template
        selected = combo.currentData()
        if not selected or (previous is not None and selected == previous.id):
            return
        replacements = {}
        try:
            template = self.vpy_templates.read(selected)
            script = self._encode_vpy_template_script(template)
            for identity, row in self._vpy_rows.items():
                if not row.template_id or identity in self._vpy_template_by_source:
                    continue
                # Keep the previous scripts available to any Encode job that already captured their paths.
                path = row.path.with_name(f'{uuid4().hex}.vpy')
                write_text_atomic(path, bind_vpy_paths(script, row.source, row.subtitle))
                replacements[identity] = replace(row, path=path, template_id=template.id)
        except (OSError, RuntimeError, SyntaxError, ValueError) as error:
            for row in replacements.values():
                with suppress(OSError):
                    row.path.unlink()
            with QSignalBlocker(combo):
                index = combo.findData(previous.id) if previous is not None else -1
                if previous is not None and index < 0:
                    combo.addItem(previous.name, previous.id)
                    index = combo.count() - 1
                combo.setCurrentIndex(index)
            self._show_error_dialog(str(error))
            return

        self._vpy_batch_template = template
        if not replacements:
            return
        by_path = {str(self._vpy_rows[key].path): row for key, row in replacements.items()}
        self._vpy_rows.update(replacements)
        for table in (self.table2, self.table3):
            labels = table.property('columnKeys') or ()
            if 'vpy_path' not in labels:
                continue
            column = labels.index('vpy_path')
            for index in range(table.rowCount()):
                widget = table.cellWidget(index, column)
                if widget is None:
                    continue
                editor = widget.findChild(QLineEdit)
                if row := by_path.get(editor.text()):
                    widget.setProperty('vpyTemplateId', row.template_id)
                    editor.setText(str(row.path))

    def _refresh_encode_vpy_bindings(self) -> None:
        if self.get_selected_function_id() != 4 or self._bdmv_load_pending or self._close_pending:
            return
        try:
            for table in (self.table2, self.table3):
                for row in range(table.rowCount()):
                    self._sync_encode_row_vpy(table, row)
        except (OSError, RuntimeError, SyntaxError, ValueError) as error:
            self._show_error_dialog(str(error))

    def _update_builtin_vpy_strength(self, name: str, value: float) -> None:
        try:
            for row in self._vpy_rows.values():
                if row.template_id != BUILTIN_VPY_TEMPLATE:
                    continue
                original = row.path.read_text(encoding='utf-8-sig')
                script = '\n'.join(self._patch_vpy_processing_value_in_text(line, {name: value})
                                   for line in original.splitlines()) + '\n'
                if script != original:
                    write_text_atomic(row.path, script)
        except OSError as error:
            self._show_error_dialog(str(error))

    def choose_encode_vpy_template(self, table: QTableWidget, row: int) -> None:
        try:
            widget = table.cellWidget(row, table.property('columnKeys').index('vpy_path'))
            if widget is None:
                return
            current = widget.property('vpyTemplateOverrideId') or ''
            has_template = bool(widget.property('vpyTemplateId'))
            templates = self.vpy_templates.list()
            dialog = AnimatedDialog(self)
            title = self.t('VPy template')
            dialog.setWindowTitle(title)
            layout = QVBoxLayout(dialog)
            selector = StyledComboBox(dialog)
            selector.setAccessibleName(title)
            selector.addItem(self.t('Follow batch setting'), '')
            for template in templates:
                selector.addItem(template.name, template.id)
            if not has_template and widget.findChild(QLineEdit).text():
                selector.addItem(self.t('Keep the current VPy script'))
                selector.setCurrentIndex(selector.count() - 1)
            else:
                selector.setCurrentIndex(max(0, selector.findData(current)))
            layout.addWidget(selector)
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, parent=dialog,
            )
            buttons.button(QDialogButtonBox.StandardButton.Ok).setText(self.t('OK'))
            buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.t('Cancel'))
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            self._apply_window_opacity(dialog)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            selected = selector.currentData()
            dialog.deleteLater()
            if accepted and selected is not None and (selected != current or not has_template):
                self._sync_encode_row_vpy(table, row, template_id=selected)
        except (OSError, RuntimeError, SyntaxError, ValueError) as error:
            self._show_error_dialog(str(error))

    def cleanup_encode_vpys(self) -> None:
        if self._vpy_work is not None:
            self._vpy_work.cleanup()
            self._vpy_work = None

    def create_vpy_path_widget(self, initial_path: Optional[str] = None, parent: Optional[QWidget] = None) -> QWidget:
        widget = QWidget(parent or self.table2)
        widget.setObjectName('vpyPathCell')
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        widget.setLayout(layout)

        def import_script(path):
            table = parent if isinstance(parent, QTableWidget) else self.table2
            index = table.indexAt(widget.pos())
            if index.isValid():
                try:
                    if Path(path).suffix.lower() not in ('.py', '.vpy'):
                        raise ValueError(self.t('Select a .py or .vpy file.'))
                    self._sync_encode_row_vpy(table, index.row(), imported=Path(path).read_text(encoding='utf-8-sig'))
                except (OSError, RuntimeError, SyntaxError, ValueError) as error:
                    self._show_error_dialog(str(error))

        line_edit = PathEdit(widget, directory=False, hint='Drop a VPy file here', on_drop=import_script)
        line_edit.textChanged.connect(line_edit.setToolTip)
        line_edit.setReadOnly(True)
        line_edit.setAcceptDrops(True)
        line_edit.setText(initial_path or '')

        button = QPushButton(self.t('Select'), widget)

        def select_file():
            path = choose_path(
                self,
                self.t("Select VPy File"),
                line_edit.text() or os.getcwd(),
                directory=False,
                name_filter="Python/VapourSynth (*.py *.vpy)",
            )
            if path:
                import_script(path)

        button.clicked.connect(select_file)
        layout.addWidget(line_edit)
        layout.addWidget(button)
        return widget

    def get_vpy_path_from_row(self, row_index: int) -> str:
        if self.get_selected_function_id() != 4:
            return ''
        labels = self._table2_labels_for_current_mode()
        vpy_col = labels.index('vpy_path')
        w = self.table2.cellWidget(row_index, vpy_col)
        if w:
            line_edit = w.findChild(QLineEdit)
            if line_edit:
                return line_edit.text().strip()
        item = self.table2.item(row_index, vpy_col)
        return item.text().strip() if item else ''

    def open_vpy_in_editor(self, path: str):
        if not path:
            AnimatedMessageBox.information(self, self.t('Prompt'), self.t('VPy path is empty'))
            return
        self.open_file_path(path)

    def open_vpy_in_vsedit(self, path: str, *, demux_options: dict[str, str] | None = None) -> Optional[QProcess]:
        path = str(path or '').strip()
        if not path:
            AnimatedMessageBox.information(self, self.t('Prompt'), self.t('VPy path is empty'))
            return None
        if not os.path.exists(path):
            AnimatedMessageBox.information(self, self.t('Prompt'), self.t('File does not exist: {path}').format(path=path))
            return None

        try:
            vsedit_exe = require_tool_path("VSEDIT_PATH")
            proc = QProcess(self)
            environment = QProcessEnvironment()
            inherited = os.environ if is_bundled_tool(vsedit_exe) else system_tool_environment()
            for name, value in inherited.items():
                environment.insert(name, value)
            if is_bundled_tool(vsedit_exe):
                for variable in ('QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'QML2_IMPORT_PATH', 'QML_IMPORT_PATH'):
                    environment.remove(variable)
            plugin_path = tool_path("PLUGIN_PATH")
            if sys.platform == 'win32':
                vspipe = tool_path("VSPIPE_PATH")
                runtime = bundle_directory() if is_bundled_tool(vsedit_exe) else (Path(vspipe).parent if vspipe else None)
                if runtime:
                    script_library = runtime / 'VSScript.dll'
                    packaged_script = runtime / 'Lib/site-packages/vapoursynth/vsscript.dll'
                    if packaged_script.is_file():
                        script_library = packaged_script
                    if script_library.is_file():
                        environment.insert('VSSCRIPT_PATH', str(script_library))
                        environment.insert('PATH', str(runtime) + os.pathsep + environment.value('PATH'))
            environment.insert('BLURAYSUB_PLUGIN_PATH', plugin_path)
            if plugin_path:
                environment.insert('VAPOURSYNTH_EXTRA_PLUGIN_PATH', plugin_path)
            for name, value in (demux_options or {}).items():
                environment.insert(name, value)
            proc.setProcessEnvironment(environment)
            proc.setProgram(vsedit_exe)
            proc.setArguments([os.path.normpath(path)])
            proc.start()
            if not proc.waitForStarted(2000):
                AnimatedMessageBox.warning(self, self.t('Prompt'), self.t('Failed to launch vsedit'))
                try:
                    proc.kill()
                except Exception:
                    pass
                proc.deleteLater()
                return None
            return proc
        except Exception as e:
            AnimatedMessageBox.warning(self, self.t('Prompt'), self.t('Failed to open vsedit: {error}').format(error=e))
            return None

    def _launch_row_preview(self, path: Path, source_path: str, subtitle_path: str, *,
                            bit_depth: str, chroma_format: str, resolution: OutputResolution,
                            crop_plan: VideoCropPlan | None, hdr_source: HdrToSdrSource | None,
                            streams: ExitStack, demux_options: dict[str, str]) -> None:
        original = path.read_text(encoding='utf-8-sig')
        if not disc_files.isfile(source_path):
            raise FileNotFoundError(source_path)
        descriptor, temporary = tempfile.mkstemp(prefix='.preview-', suffix='.vpy', dir=path.parent)
        os.close(descriptor)
        preview = Path(temporary)
        try:
            script = bind_vpy_paths(original, source_path, subtitle_path)
            if disc_files.image_path(source_path):
                # Bind a transient seekable URL only in the editor copy.
                script = bind_vpy_source(script, streams.enter_context(media_input(source_path)))
            bits = max(int(bit_depth), 10) if hdr_source is not None and hdr_source.is_hdr else int(bit_depth)
            script = '\n'.join(self._patch_fmtc_output_bits_in_text(line, bits) for line in script.splitlines())
            preview.write_text(vpy_with_output_format(script, bit_depth, chroma_format, resolution,
                                                      hdr_to_sdr=hdr_source), encoding='utf-8', newline='\r\n')
            if crop_plan is not None:
                write_vapoursynth_crop(str(preview), crop_plan)
            opened_text = preview.read_text(encoding='utf-8-sig')
            process = self.open_vpy_in_vsedit(str(preview), demux_options=demux_options)
            if process is None:
                streams.close()
                preview.unlink(missing_ok=True)
                return
        except Exception:
            streams.close()
            preview.unlink(missing_ok=True)
            raise

        process.destroyed.connect(lambda *_: streams.close())

        def finish():
            streams.close()
            preserve_preview = False
            try:
                edited = preview.read_text(encoding='utf-8-sig')
                if edited != opened_text:
                    if path.read_text(encoding='utf-8-sig') != original:
                        preserve_preview = True
                        raise ValueError(self.t('The source VPy changed while previewing. The edited copy is at {path}.')
                                         .format(path=preview))
                    # The base file always uses the planned Encode source, even after previewing an M2TS.
                    base_source = vpy_source_path(original)
                    base_subtitle = vpy_subtitle_path(original)
                    edited = remove_vapoursynth_crop(edited, str(preview))
                    write_text_atomic(path, bind_vpy_paths(edited, base_source, base_subtitle))
            except (OSError, RuntimeError, SyntaxError, ValueError) as error:
                preserve_preview = True
                if not self._close_pending:
                    self._show_error_dialog(str(error))
            finally:
                if not preserve_preview:
                    with suppress(OSError):
                        preview.unlink(missing_ok=True)
                process.deleteLater()

        process.finished.connect(finish)


    def _preview_script_for_row(
            self, vpy_path: str, video_path: str, subtitle_path: str, *, table: QTableWidget, row: int,
    ):
        if not video_path:
            AnimatedMessageBox.information(self, self.t('Prompt'), self.t('Cannot determine video file path'))
            return

        controls = self.encode_device_controls
        bit_depth = str(self._selected_output_bits_for_vpy())
        chroma_format = controls.cpu_box.chroma.currentData() or 'yuv420'
        columns = table.property('columnKeys') or ()
        if controls.gpu_enabled and 'video_encode_device' in columns:
            combo = table.cellWidget(row, columns.index('video_encode_device'))
            choice = controls.gpu_choices().get(combo.currentData()) if isinstance(combo, QComboBox) else None
            if choice is not None:
                bit_depth, chroma_format = choice.bit_depth, choice.output_chroma_format
                if not chroma_format:
                    AnimatedMessageBox.information(self, self.t('Prompt'), self.t(
                        'Select a verified chroma format for {device} in row {row}.'
                    ).format(device=controls.device_label(choice.device), row=row + 1))
                    return

        if not vpy_path:
            AnimatedMessageBox.information(self, self.t('Prompt'), self.t('VPy path is empty'))
            return
        hdr_to_sdr = self.hdr_to_sdr_checkbox.isChecked()
        streams = ExitStack()
        demux_options = {}
        try:
            resolution = self._encode_row_resolution(table, row) or self.encode_resolution_row.selected_resolution()
            if self._encode_input_mode == 'demux':
                folder = streams.enter_context(tempfile.TemporaryDirectory(prefix='vpy-preview-'))
                demux_options = demux_video_options(video_path, Path(folder))
        except (OSError, ValueError) as error:
            streams.close()
            AnimatedMessageBox.warning(self, self.t('Prompt'), self.t('Preview script failed: {error}').format(error=error))
            return
        analyze_crop = self.auto_crop_black_borders_checkbox.isChecked() and (
            resolution.enabled or hdr_to_sdr or bool(demux_options)
        )

        def preview(crop_plan: VideoCropPlan | None = None, hdr_source: HdrToSdrSource | None = None) -> None:
            try:
                self._launch_row_preview(
                    Path(vpy_path), video_path, subtitle_path, bit_depth=bit_depth, chroma_format=chroma_format,
                    resolution=resolution, crop_plan=crop_plan, hdr_source=hdr_source,
                    streams=streams, demux_options=demux_options,
                )
            except (OSError, RuntimeError, SyntaxError, ValueError) as error:
                streams.close()
                AnimatedMessageBox.warning(
                    self, self.t('Prompt'), self.t('Preview script failed: {error}').format(error=error),
                )

        if not (analyze_crop or hdr_to_sdr):
            preview()
            return

        message = 'Analyzing black borders: {name}' if analyze_crop else 'Analyzing video source metadata: {name}'
        dialog = ScanProgressDialog(self, self.t(message).format(name=os.path.basename(video_path)), self.t('Cancel'))
        self._apply_window_opacity(dialog)
        worker = _PreviewSourceThread(
            video_path, self, input_mode=self._encode_input_mode, analyze_crop=analyze_crop, hdr_to_sdr=hdr_to_sdr,
            demux_options=demux_options,
        )
        dialog.cancel_requested.connect(worker.requestInterruption)

        def analysis_ready():
            dialog.finish()
            worker.deleteLater()
            if worker.cancel.is_set() or self._close_pending:
                streams.close()
                return
            if worker.error is not None:
                streams.close()
                AnimatedMessageBox.warning(
                    self, self.t('Prompt'), self.t('Preview script failed: {error}').format(error=worker.error),
                )
                return
            preview(worker.crop_plan, worker.hdr_source)

        worker.finished.connect(analysis_ready)
        worker.start()

    def _encode_row_video_path(self, table: QTableWidget, row: int, *, choose_clip: bool = False) -> str:
        labels = table.property('columnKeys') or ()
        if 'vpy_path' not in labels:
            return ''
        if 'bdmv_index' not in labels:
            return self._get_remux_source_path_from_table2_row(row)
        disc = table.item(row, labels.index('bdmv_index'))
        clips = table.item(row, labels.index('m2ts_file'))
        if disc is None or clips is None:
            return ''
        try:
            bdmv_index = int(disc.text())
        except ValueError:
            return ''
        return self._select_video_path(bdmv_index, self._split_m2ts_files(clips.text()), choose_clip=choose_clip)

    def on_edit_vpy_clicked(self):
        if self.get_selected_function_id() != 4:
            return
        sender = self.sender()
        if not sender:
            return
        try:
            row_index = self.table2.indexAt(sender.pos()).row()
        except Exception:
            row_index = -1
        if row_index < 0:
            return
        path = self.get_vpy_path_from_row(row_index)
        self.open_vpy_in_editor(path)

    def on_preview_script_clicked(self):
        if self.get_selected_function_id() != 4:
            return
        sender = self.sender()
        if not sender:
            return
        try:
            row_index = self.table2.indexAt(sender.pos()).row()
        except Exception:
            row_index = -1
        if row_index < 0:
            return

        video_path = self._encode_row_video_path(self.table2, row_index, choose_clip=True)
        labels = self.table2.property('columnKeys') or ()
        subtitle_path = ''
        if self.sub_pack_hard_radio.isChecked() and 'sub_path' in labels:
            item = self.table2.item(row_index, labels.index('sub_path'))
            if item is not None:
                subtitle_path = item.text().strip()
        vpy_path = self.get_vpy_path_from_row(row_index)
        self._preview_script_for_row(vpy_path, video_path, subtitle_path, table=self.table2, row=row_index)

    def get_sp_vpy_path_from_row(self, row_index: int) -> str:
        if self.get_selected_function_id() != 4:
            return ''
        labels = ENCODE_SP_LABELS
        vpy_col = labels.index('vpy_path')
        w = self.table3.cellWidget(row_index, vpy_col)
        if w:
            line_edit = w.findChild(QLineEdit)
            if line_edit:
                return line_edit.text().strip()
        item = self.table3.item(row_index, vpy_col)
        return item.text().strip() if item else ''

    def on_edit_sp_vpy_clicked(self):
        if self.get_selected_function_id() != 4:
            return
        sender = self.sender()
        if not sender:
            return
        try:
            row_index = self.table3.indexAt(sender.pos()).row()
        except Exception:
            row_index = -1
        if row_index < 0:
            return
        path = self.get_sp_vpy_path_from_row(row_index)
        self.open_vpy_in_editor(path)

    def on_preview_sp_scripts_clicked(self):
        if self.get_selected_function_id() != 4:
            return
        sender = self.sender()
        if not sender:
            return
        try:
            row_index = self.table3.indexAt(sender.pos()).row()
        except Exception:
            row_index = -1
        if row_index < 0:
            return

        video_path = self._encode_row_video_path(self.table3, row_index, choose_clip=True)
        vpy_path = self.get_sp_vpy_path_from_row(row_index)
        self._preview_script_for_row(vpy_path, video_path, '', table=self.table3, row=row_index)
