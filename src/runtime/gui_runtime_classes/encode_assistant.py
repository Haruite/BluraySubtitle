"""Project and per-video entry points for the local MCP encode assistant."""

from contextlib import contextmanager
from contextvars import copy_context
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import compare_digest, token_hex
from subprocess import SubprocessError
from threading import Event
from uuid import uuid4

from PyQt6.QtCore import QLockFile, QObject, QPoint, QRectF, QSignalBlocker, QThread, QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QColor, QDesktopServices, QImage, QPainter, QPalette, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument,
    QTextDocumentFragment, QTextFormat, QTextFrameFormat, QTextTable,
)
from PyQt6.QtNetwork import QLocalServer
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialogButtonBox, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QMenu, QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QTextBrowser, QToolButton,
    QVBoxLayout,
)

from src.core import disc_files
from src.core.i18n import translate_text
from src.core.project_documentation import ENCODE_GUIDES
from src.core.settings import MPLS_INFO_LABELS
from src.core.tool_paths import ENCODER_PATH_NAMES, tool_path
from src.core.video_format import cpu_chroma_formats
from src.runtime import TaskCancelled
from src.runtime.encode_assistant import (
    CONNECTION_FILE, AssistantSample, render_assistant_sample, script_filter_values,
    set_filter_scope, validated_filter_values, write_assistant_text,
)
from src.runtime.encode_chat import (
    MCP_CLIENT_DISPLAY_NAMES, ChatRecord, chat_client, chat_task_path, exchange_encode_chat, mcp_chat_client_key,
    parse_chat_id, read_chat_record, unlink_chat_record,
)
from src.runtime.encode_codex import SERVER_NAME, encode_mcp_supported, prepare_encode_mcp_configuration
from src.runtime.encode_command import capture_cpu_encode_command
from src.runtime.hardware_encode import hardware_encoder_parameters
from src.runtime.sp import parse_m2ts_file_detail_segments
from src.runtime.vpy_templates import bind_vpy_paths, vpy_source_path, vpy_subtitle_path
from .custom_table_widget import StyledComboBox
from .widget_animations import AnimatedDialog, AnimatedMessageBox, exec_popup_menu


class _ComparisonWorker(QThread):
    def __init__(self, gui, samples: tuple[AssistantSample, ...], folder: Path, input_mode: str):
        super().__init__(gui)
        self.context = copy_context()
        self.cancel = Event()
        self.samples = samples
        self.folder = folder
        self.input_mode = input_mode
        self.result: dict | None = None

    def requestInterruption(self):
        self.cancel.set()
        super().requestInterruption()

    def run(self):
        try:
            self.folder.mkdir(parents=True)
            rendered, errors = [], []
            for index, sample in enumerate(self.samples, 1):
                if self.cancel.is_set():
                    raise TaskCancelled()
                try:
                    rendered.append(self.context.run(
                        render_assistant_sample, sample, self.folder / str(index),
                        input_mode=self.input_mode, cancel_event=self.cancel,
                    ))
                except (OSError, RuntimeError, SubprocessError, ValueError) as error:
                    errors.append({'row_id': sample.row_id, 'name': sample.name, 'error': str(error)})
            self.result = {'status': 'complete' if rendered else 'failed', 'folder': str(self.folder),
                           'samples': rendered, 'errors': errors}
        except TaskCancelled:
            self.result = {'status': 'cancelled'}
        except (OSError, RuntimeError, ValueError) as error:
            self.result = {'status': 'failed', 'error': str(error)}


@contextmanager
def _lock_chat_record(path: Path | None):
    if path is None:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(path.with_suffix('.lock')))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise RuntimeError(translate_text('Another BluraySubtitle window is using this conversation.'))
    try:
        yield
    finally:
        lock.unlock()


class _McpClientTask(QThread):
    changed = pyqtSignal(object)

    def __init__(self, assistant, operation, *, chat_path=None, prompt='', sends_message=False):
        super().__init__(assistant)
        self.context = copy_context()
        self.session = assistant.session
        self.operation = operation
        self.chat_path = chat_path
        self.prompt = prompt
        self.sends_message = sends_message
        self.result = None
        self.error = ''

    def run(self):
        def execute():
            with _lock_chat_record(self.chat_path):
                return self.operation(self.isInterruptionRequested, self.changed.emit)

        try:
            self.result = self.context.run(execute)
        except TaskCancelled:
            pass
        except Exception as error:
            self.error = str(error)


class _ChatTranscript(QTextBrowser):
    def __init__(self, parent):
        super().__init__(parent)
        self._fragments = {}
        self._user_frames = []
        self.setOpenLinks(False)
        self.setUndoRedoEnabled(False)
        self.document().setDocumentMargin(18)

    def paintEvent(self, event) -> None:
        if self._user_frames:
            tint = QApplication.palette().color(QPalette.ColorRole.Accent)
            tint.setAlpha(27)
            layout = self.document().documentLayout()
            dirty = QRectF(event.rect())
            horizontal = self.horizontalScrollBar().value()
            vertical = self.verticalScrollBar().value()
            # Draw the message background beneath Qt's normal text and selection painting.
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setClipRegion(event.region())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            for frame in self._user_frames:
                format_ = frame.frameFormat()
                rect = layout.frameBoundingRect(frame).adjusted(
                    format_.leftMargin(), format_.topMargin(), -format_.rightMargin(), -format_.bottomMargin(),
                ).translated(-horizontal, -vertical)
                if dirty.intersects(rect):
                    painter.drawRoundedRect(rect, 9, 9)
            painter.end()
        super().paintEvent(event)

    def loadResource(self, _resource_type, _url):
        # A valid image variant prevents Qt from falling back to files named in the transcript.
        return QImage()

    @staticmethod
    def _markdown_fragment(text):
        document = QTextDocument()
        document.setMarkdown(text, QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                             | QTextDocument.MarkdownFeature.MarkdownNoHTML)
        cursor = QTextCursor(document)
        code_property = QTextFormat.Property.BlockCodeFence
        code_background = QColor(127, 127, 127, 30)
        previous_is_code = False
        block = document.firstBlock()
        while block.isValid():
            block_format = block.blockFormat()
            is_code = block_format.hasProperty(code_property)
            next_block = block.next()
            if is_code:
                block_format.setBackground(code_background)
                block_format.setTextIndent(8)
                block_format.setTopMargin(0 if previous_is_code else 8)
                next_is_code = next_block.isValid() and next_block.blockFormat().hasProperty(code_property)
                block_format.setBottomMargin(0 if next_is_code else 8)
                cursor.setPosition(block.position())
                cursor.setBlockFormat(block_format)
            previous_is_code = is_code
            block = next_block

        heading = QTextCharFormat()
        heading.setFontWeight(700)
        for table in document.rootFrame().childFrames():
            if not isinstance(table, QTextTable):
                continue
            table_format = table.format()
            table_format.setHeaderRowCount(1)
            table_format.setBorderBrush(QColor(122, 127, 140, 105))
            table_format.setCellPadding(6)
            table.setFormat(table_format)
            for column in range(table.columns()):
                cell = table.cellAt(0, column)
                cell_format = cell.format()
                cell_format.setBackground(QColor(122, 127, 140, 28))
                cell.setFormat(cell_format)
                header = cell.firstCursorPosition()
                # Qt can leave an empty paragraph at the start of a header after fenced code.
                if not header.block().text() and header.position() < cell.lastCursorPosition().position():
                    header.setBlockFormat(header.block().next().blockFormat())
                    header.deleteChar()
                header_format = header.blockFormat()
                header_format.setTopMargin(0)
                header_format.setBottomMargin(0)
                header.setBlockFormat(header_format)
                header.setPosition(cell.lastCursorPosition().position(), QTextCursor.MoveMode.KeepAnchor)
                header.mergeCharFormat(heading)

        # Insertion uses the recipient's first block format. Merge an empty block into the role label.
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.insertBlock(cursor.blockFormat(), cursor.blockCharFormat())
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.setBlockFormat(QTextBlockFormat())
        return QTextDocumentFragment(document)

    def show_messages(self, messages, roles):
        scroll = self.verticalScrollBar()
        previous = scroll.value()
        follow = previous >= scroll.maximum() - 12
        document = self.document()
        self._user_frames.clear()
        document.clear()
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        label_block = QTextBlockFormat()
        label_block.setTopMargin(6)
        label_block.setBottomMargin(6)
        label_text = QTextCharFormat()
        label_text.setFontWeight(700)
        user_note = QTextFrameFormat()
        user_note.setLeftMargin(14)
        user_note.setBottomMargin(5)
        user_note.setPadding(11)
        fragments = {}
        previous_role = None
        for role, text in messages:
            if role != previous_role:
                cursor.movePosition(QTextCursor.MoveOperation.End)
                if role == 'user':
                    if previous_role is None:
                        spacer = QTextBlockFormat()
                        spacer.setLineHeight(1, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
                        cursor.setBlockFormat(spacer)
                    frame = cursor.insertFrame(user_note)
                    self._user_frames.append(frame)
                    cursor.setPosition(frame.firstPosition())
                elif previous_role is not None and cursor.block().text():
                    cursor.insertBlock()
                cursor.setBlockFormat(label_block)
                cursor.insertText(roles[role], label_text)
            # Parse turns independently so a streaming fence ends at its own message boundary.
            fragment = fragments.get(text) or self._fragments.get(text)
            if fragment is None:
                fragment = self._markdown_fragment(text)
            fragments[text] = fragment
            cursor.insertFragment(fragment)
            previous_role = role
        cursor.endEditBlock()
        self._fragments = fragments
        scroll.setValue(scroll.maximum() if follow else previous)


class _ChatComposer(QPlainTextEdit):
    submitted = pyqtSignal()

    def keyPressEvent(self, event):
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if (modifiers == Qt.KeyboardModifier.ControlModifier
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            event.accept()
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class EncodeAssistant(QObject):
    def __init__(self, gui):
        super().__init__(gui)
        self.gui = gui
        self.directory = gui._app_config_path.parent
        self.connection_path = self.directory / CONNECTION_FILE
        self.profiles_path = self.directory / 'encode-requirements.json'
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._accept_connection)
        self.client_peers = {}
        self.dialog = None
        self.worker = None
        self.client_task = None
        self.preferred_client = None
        self.chat_update_timer = QTimer(self)
        self.chat_update_timer.setSingleShot(True)
        self.chat_update_timer.setInterval(60)
        self.chat_update_timer.timeout.connect(self._flush_chat)
        self.chat_update = None
        self.job: dict | None = None
        self.pending: dict | None = None
        self.report = ''
        self.session = ''
        self.token = ''
        self.row_key = None
        self.source_scope = None

    def open(self, row_key: tuple[str, ...] | None = None):
        if not encode_mcp_supported() or self.gui.get_selected_function_id() != 4 or self.gui._close_pending:
            return
        if self.dialog is not None and self.row_key == row_key and self.source_scope == self._source_scope():
            self.dialog.show()
            self.dialog.raise_()
            return
        self.close()
        self.session = uuid4().hex
        self.token = token_hex(32)
        self.row_key = row_key
        self.source_scope = self._source_scope()
        profiles_error = ''
        try:
            profiles = self._profiles()
        except (OSError, ValueError) as error:
            profiles, profiles_error = {}, str(error)
        try:
            if not self.server.listen('bluraysubtitle-' + self.session):
                raise OSError(self.server.errorString())
            write_assistant_text(self.connection_path, json.dumps({
                'socket': self.server.serverName(), 'token': self.token, 'client_presence': True,
            }))
        except (OSError, ValueError) as error:
            self.close()
            AnimatedMessageBox.warning(self.gui, self.gui.t('AI encode assistant'), str(error))
            return

        dialog = AnimatedDialog(self.gui)
        dialog.setObjectName('encodeAssistantDialog')
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.dialog = dialog
        dialog.setWindowTitle(self.gui.t('AI encode assistant' if row_key is None else 'AI for this video'))
        dialog.resize(900, 680)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(9)
        layout.addWidget(self._build_session_controls(dialog, profiles))
        body = QSplitter(Qt.Orientation.Vertical, dialog)
        self.transcript = _ChatTranscript(body)
        self.transcript.setObjectName('encodeChatTranscript')
        self.transcript.setAccessibleName(self.gui.t('Conversation'))
        self.transcript.setPlaceholderText(self.gui.t('Start a conversation or link one from your AI client.'))
        body.addWidget(self.transcript)
        self.result_panel = QGroupBox(self.gui.t('Encode proposal'), body)
        self.result_panel.setProperty('workspaceSection', True)
        result_layout = QVBoxLayout(self.result_panel)
        self.result_view = QPlainTextEdit(self.result_panel)
        self.result_view.setReadOnly(True)
        self.result_view.setAccessibleName(self.gui.t('Assistant results'))
        result_layout.addWidget(self.result_view)
        review_actions = QHBoxLayout()
        self.comparisons_button = QPushButton(self.gui.t('Open comparison folder'), dialog)
        self.comparisons_button.setToolTip(self.gui.t('View the sampled frames, comparison images and report files.'))
        self.comparisons_button.clicked.connect(self._open_comparisons)
        review_actions.addWidget(self.comparisons_button)
        review_actions.addStretch()
        self.preview_button = QPushButton(self.gui.t('Render VPy comparison'), dialog)
        self.preview_button.setToolTip(self.gui.t('Run a proposed complete VPy script on sampled frames for review.'))
        self.preview_button.clicked.connect(self._render_staged_script)
        review_actions.addWidget(self.preview_button)
        self.apply_button = QPushButton(self.gui.t('Apply'), dialog)
        self.apply_button.setToolTip(self.gui.t('Write the reviewed VPy and encoder parameters to the current Encode settings.'))
        self.apply_button.clicked.connect(self._apply_draft)
        review_actions.addWidget(self.apply_button)
        result_layout.addLayout(review_actions)
        body.addWidget(self.result_panel)
        body.setChildrenCollapsible(False)
        body.setStretchFactor(0, 3)
        body.setStretchFactor(1, 2)
        layout.addWidget(body, 1)

        activity_row = QHBoxLayout()
        self.chat_activity = QProgressBar(dialog)
        self.chat_activity.setObjectName('encodeChatActivity')
        self.chat_activity.setRange(0, 0)
        self.chat_activity.setTextVisible(False)
        self.chat_activity.setFixedSize(56, 7)
        self.chat_activity.setAccessibleName(self.gui.t('Conversation status'))
        activity_row.addWidget(self.chat_activity, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.chat_status = QLabel(dialog)
        self.chat_status.setObjectName('encodeChatStatus')
        self.chat_status.setTextFormat(Qt.TextFormat.PlainText)
        self.chat_status.setWordWrap(True)
        activity_row.addWidget(self.chat_status, 1)
        layout.addLayout(activity_row)

        composer = QFrame(dialog)
        composer.setObjectName('encodeChatComposer')
        composer_row = QHBoxLayout(composer)
        composer_row.setContentsMargins(10, 7, 9, 8)
        self.composer = _ChatComposer(composer)
        self.composer.setObjectName('encodeChatInput')
        self.composer.setPlaceholderText(self.gui.t('Message the AI client'))
        self.composer.setAccessibleName(self.gui.t('Message the AI client'))
        self.composer.setFixedHeight(max(56, 3 * self.composer.fontMetrics().lineSpacing() + 8))
        composer_row.addWidget(self.composer, 1)
        self.send_button = QPushButton(self.gui.t('Send'), composer)
        self.send_button.setToolTip(self.gui.t('Send with Ctrl+Enter'))
        self.send_button.clicked.connect(self._send_chat_message)
        composer_row.addWidget(self.send_button, alignment=Qt.AlignmentFlag.AlignBottom)
        self.composer.textChanged.connect(self._update_chat_controls)
        self.composer.submitted.connect(self._send_chat_message)
        layout.addWidget(composer)

        buttons = QHBoxLayout()
        self.copy_configuration_button = QPushButton(self.gui.t('Copy MCP configuration'), dialog)
        self.copy_configuration_button.setEnabled(self.client_task is None)
        self.copy_configuration_button.clicked.connect(self._copy_configuration)
        buttons.addWidget(self.copy_configuration_button)
        prompt_button = QPushButton(self.gui.t('Copy starter prompt'), dialog)
        prompt_button.clicked.connect(self._copy_starter_prompt)
        buttons.addWidget(prompt_button)
        buttons.addStretch()
        close_button = QPushButton(self.gui.t('Close'), dialog)
        close_button.clicked.connect(dialog.close)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        self.chat_clients.currentIndexChanged.connect(self._refresh_chat)
        self._refresh_chat()
        self._show_result()
        if profiles_error:
            self.status.setText(self.status.text() + '\n' + self.gui.t(
                'Could not read requirements profiles. {error}',
            ).format(error=profiles_error))
            self.status.show()
        dialog.finished.connect(self.close)
        self.gui._apply_window_opacity(dialog)
        dialog.setFocus()
        dialog.show()

    def _build_session_controls(self, parent, profiles):
        panel = QFrame(parent)
        panel.setObjectName('encodeAssistantHeader')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(9)

        task_row = QHBoxLayout()
        self.workflow = StyledComboBox(panel)
        self.workflow.addItem(self.gui.t('Design VPy and encoder parameters'), 'design')
        if self.row_key is None:
            self.workflow.addItem(self.gui.t('Check main playlists and episodes'), 'check')
            self.workflow.addItem(self.gui.t('Recommend encoder settings'), 'recommend')
        self.workflow.currentIndexChanged.connect(self._invalidate_draft)
        self.workflow.currentIndexChanged.connect(self._refresh_chat)
        task_row.addWidget(self.workflow)
        task_row.addStretch()
        self.chat_button = QPushButton(panel)
        self.chat_button.clicked.connect(self._start_or_continue_chat)
        task_row.addWidget(self.chat_button)
        guide = QPushButton(self.gui.t('Usage guide'), panel)
        guide.clicked.connect(self._show_guide)
        task_row.addWidget(guide)
        layout.addLayout(task_row)

        def action_menu(label):
            button = QToolButton(panel)
            button.setObjectName('encodeAssistantMenuButton')
            button.setText('\u2026')
            button.setAccessibleName(self.gui.t(label))
            button.setToolTip(self.gui.t(label))
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            popup = QMenu(button)
            button.clicked.connect(lambda: exec_popup_menu(popup, button.mapToGlobal(QPoint(0, button.height()))))
            return button, popup

        options = QHBoxLayout()
        options.addWidget(QLabel(self.gui.t('Requirements profile'), panel))
        self.profile = StyledComboBox(panel)
        self.profile.setAccessibleName(self.gui.t('Requirements profile'))
        options.addWidget(self.profile, 1)
        self.profile_actions = []
        if self.row_key is None:
            profile_menu, actions = action_menu('Manage requirements profiles')
            actions.addAction(self.gui.t('New profile'), lambda: self._edit_profile(''))
            self.profile_actions = [
                actions.addAction(self.gui.t('Edit profile'), lambda: self._edit_profile(self.profile.currentData())),
                actions.addAction(self.gui.t('Delete'), self._delete_profile),
            ]
            options.addWidget(profile_menu)
        self._refresh_profiles(profiles, '')
        self.profile.currentIndexChanged.connect(self._requirements_changed)

        options.addSpacing(9)
        options.addWidget(QLabel(self.gui.t('AI client'), panel))
        self.chat_clients = StyledComboBox(panel)
        self.chat_clients.setAccessibleName(self.gui.t('AI client'))
        self.chat_clients.setPlaceholderText(self.gui.t('No connected MCP clients'))
        self.chat_clients.view().setTextElideMode(Qt.TextElideMode.ElideMiddle)
        for selector in (self.profile, self.chat_clients):
            selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            selector.setMinimumContentsLength(12)
        options.addWidget(self.chat_clients, 1)
        self.chat_menu_button, actions = action_menu('Conversation actions')
        self.link_chat_action = actions.addAction(self.gui.t('Link conversation'), self._link_chat)
        self.unlink_chat_action = actions.addAction(self.gui.t('Unlink conversation'), self._unlink_chat)
        options.addWidget(self.chat_menu_button)
        layout.addLayout(options)

        self.status = QLabel(panel)
        self.status.setObjectName('encodeChatStatus')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        return panel

    def close(self, *_args):
        dialog, self.dialog = self.dialog, None
        self.chat_update_timer.stop()
        self.chat_update = None
        if dialog is not None:
            dialog.finished.disconnect(self.close)
            dialog.close()
            dialog.deleteLater()
        if self.worker is not None:
            self.worker.requestInterruption()
        if self.client_task is not None:
            self.client_task.requestInterruption()
        self.server.close()
        peers = tuple(self.client_peers)
        self.client_peers.clear()
        for peer in peers:
            peer.abort()
        if self.token:
            try:
                record = json.loads(self.connection_path.read_text(encoding='utf-8'))
                if record.get('token') == self.token:
                    self.connection_path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
        self.session = self.token = self.report = ''
        self.pending = self.job = None

    def _invalidate_draft(self):
        if self.worker is not None:
            self.worker.requestInterruption()
        self.pending = self.job = None
        self.report = ''
        self._show_result()

    def _read_guide(self, language: str | None = None) -> dict[str, str]:
        language = language or self.gui._language_code
        if language not in ENCODE_GUIDES:
            language = 'en'
        guide = ENCODE_GUIDES[language]
        return {'language': language, 'path': guide.as_posix(), 'markdown': self.gui._documentation.read(guide)}

    def _show_guide(self):
        self.gui.open_project_documentation(ENCODE_GUIDES.get(self.gui._language_code, ENCODE_GUIDES['en']))

    def _copy_configuration(self):
        directory = self.directory
        client = self.selected_client
        codex = client.command if client.key == 'chatgpt' and client.command else None
        self._start_client_task(
            lambda cancelled, _changed: prepare_encode_mcp_configuration(directory, cancelled, codex=codex),
            self.gui.t('Checking the MCP Python environment...'),
        )

    def _starter_prompt(self):
        return self.gui.t(
            'Use the BluraySubtitle MCP tool get_encode_context. Follow the selected workflow, requirements profile '
            'and current Encode settings. Use only the current settings and my request when no profile is selected.'
        )

    def _copy_starter_prompt(self):
        QApplication.clipboard().setText(self._starter_prompt())
        self.status.setText(self.gui.t('Starter prompt copied. Paste it into your AI client chat.'))
        self.status.show()

    def _chat_path(self, key=None):
        return chat_task_path(self.directory, self.source_scope, self.row_key, self.workflow.currentData(),
                              key or self.selected_client.key)

    def _refresh_chat(self):
        self._set_chat_status('')
        client = self.chat_clients.currentData()
        if client is not None:
            self.preferred_client = client
        key = client[0] if client else ''
        executable = client[2] if client else ''
        self.chat_clients.setToolTip('\n'.join(filter(None, (
            self.gui.t('Connect the BluraySubtitle MCP server in your AI client to show it here.'),
            self.gui.t('MCP configuration directory: {path}').format(path=self.directory),
            executable,
        ))))
        self.selected_client = chat_client(key, executable)
        error = ''
        try:
            record = read_chat_record(self._chat_path()) if key else ChatRecord()
        except (KeyError, OSError, TypeError, ValueError) as failure:
            record = ChatRecord()
            error = str(failure)
        self._show_chat(record)
        hint = self.selected_client.unavailable
        if client is None:
            hint = self.gui.t('Connect the BluraySubtitle MCP server in your AI client to show it here.')
        elif not hint and not self.source_scope[1]:
            hint = self.gui.t('Load video sources in Encode to start an AI conversation.')
        elif not hint and not self.selected_client.replay:
            hint = self.gui.t('This client resumes conversations started here. It cannot import their history.')
        self.status.setText(error or hint)
        self.status.setVisible(bool(error or hint))

    def _show_chat(self, record):
        self.chat_record = record
        roles = {'user': self.gui.t('You'), 'assistant': self.gui.t('AI')}
        self.transcript.show_messages(record.messages, roles)
        self._update_chat_controls()

    def _set_chat_status(self, text: str, *, active=False):
        self.chat_status.setText(text)
        self.chat_status.setVisible(bool(text))
        self.chat_activity.setVisible(active)

    def _update_chat_controls(self):
        busy = self.client_task is not None
        chat_busy = busy and self.client_task.chat_path is not None and self.client_task.session == self.session
        available = bool(self.selected_client.command and self.source_scope[1])
        self.chat_clients.setEnabled(not busy and bool(self.chat_clients.count()))
        self.workflow.setEnabled(not busy)
        self.profile.setEnabled(not busy)
        self.chat_button.setText(self.gui.t('Continue conversation' if self.chat_record.chat_id else 'Start conversation'))
        self.chat_button.setEnabled(available and not busy)
        self.chat_button.setToolTip(self.selected_client.unavailable)
        can_link = available and self.selected_client.replay and not busy
        can_unlink = bool(self.chat_record.chat_id) and not busy
        self.link_chat_action.setEnabled(can_link)
        self.unlink_chat_action.setEnabled(can_unlink)
        self.chat_menu_button.setEnabled(can_link or can_unlink)
        self.copy_configuration_button.setEnabled(not busy)
        self.composer.setEnabled(available and not busy)
        self.send_button.setText(self.gui.t('Stop reply' if chat_busy else 'Send'))
        self.send_button.setEnabled((chat_busy and not self.client_task.isInterruptionRequested()) or (
            available and not busy and bool(self.composer.toPlainText().strip()))
        )

    def _start_or_continue_chat(self):
        if not self.chat_button.isEnabled():
            return
        if self.chat_record.chat_id and not self.selected_client.replay:
            self.composer.setFocus()
            return
        prompt = None if self.chat_record.chat_id else self._starter_prompt()
        self._request_chat(prompt)

    def _link_chat(self):
        value, accepted = QInputDialog.getText(
            self.dialog, self.gui.t('Link conversation'), self.gui.t('Conversation ID or ChatGPT local chat link'),
            text=self.chat_record.chat_id,
        )
        if not accepted:
            return
        try:
            chat_id = parse_chat_id(self.selected_client.key, value)
        except ValueError as error:
            self.status.setText(str(error))
            self.status.show()
            return
        self._request_chat(None, attached_id=chat_id)

    def _unlink_chat(self):
        if not self.unlink_chat_action.isEnabled():
            return
        path = self._chat_path()
        try:
            with _lock_chat_record(path):
                unlink_chat_record(path, self.chat_record.chat_id)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as error:
            status = self.gui.t('Could not unlink the conversation. {error}').format(error=error)
        else:
            status = self.gui.t('Conversation unlinked.')
        self._refresh_chat()
        self._set_chat_status(status)

    def _send_chat_message(self):
        if not self.send_button.isEnabled():
            return
        if self.client_task is not None:
            self.client_task.requestInterruption()
            self._set_chat_status(self.gui.t('Stopping...'), active=True)
            self._update_chat_controls()
            return
        text = self.composer.toPlainText().strip()
        prompt = text if self.chat_record.chat_id else self._starter_prompt() + '\n\n' + text
        self._request_chat(prompt, typed=text)

    def _request_chat(self, prompt, *, attached_id='', typed=''):
        if self.source_scope != self._source_scope() or self.gui.get_selected_function_id() != 4:
            self.status.setText(self.gui.t('Reopen the AI encode assistant for the current source.'))
            self.status.show()
            return
        client, directory, path = self.selected_client, self.directory, self._chat_path()
        self._start_client_task(lambda cancelled, changed: exchange_encode_chat(
            client, directory, path, prompt, attached_id, cancelled, changed,
        ), self.gui.t('Waiting for the AI reply...' if prompt else 'Reading the conversation...'),
            chat_path=path, prompt=typed, sends_message=prompt is not None)
        if typed:
            self.composer.clear()

    def _start_client_task(self, operation, status: str, **options):
        if self.client_task is not None:
            return
        worker = self.client_task = _McpClientTask(self, operation, **options)
        if worker.chat_path is not None:
            self.status.hide()
            self._set_chat_status(status, active=True)
        else:
            self.status.setText(status)
            self.status.show()
        worker.changed.connect(self._chat_changed)
        worker.finished.connect(self._client_task_done)
        worker.finished.connect(worker.deleteLater)
        self._update_chat_controls()
        worker.start()

    def _chat_changed(self, record):
        if self.dialog is not None and self.client_task and self.client_task.session == self.session:
            self.chat_update = record
            if not self.chat_update_timer.isActive():
                self.chat_update_timer.start()

    def _flush_chat(self):
        record, self.chat_update = self.chat_update, None
        if self.dialog is None or record is None:
            return
        worker = self.client_task
        if (worker.sends_message and worker.isRunning() and not worker.isInterruptionRequested()
                and record.messages and record.messages[-1][0] == 'assistant'):
            self._set_chat_status(self.gui.t('AI is replying...'), active=True)
        self._show_chat(record)

    def _client_task_done(self):
        worker, self.client_task = self.client_task, None
        self.chat_update_timer.stop()
        self.chat_update = None
        if self.dialog is None:
            return
        if worker.session != self.session:
            self._refresh_connected_clients()
            self._update_chat_controls()
            return
        status = ''
        if worker.error:
            status = worker.error
        elif isinstance(worker.result, ChatRecord):
            self._show_chat(worker.result)
        elif worker.result is not None:
            configuration = {'mcpServers': {SERVER_NAME: worker.result}}
            QApplication.clipboard().setText(json.dumps(configuration, ensure_ascii=False, indent=2))
            status = self.gui.t('MCP configuration copied.')
        if worker.chat_path is not None and worker.result is None:
            self._refresh_chat()
            if worker.prompt:
                self.composer.setPlainText(worker.prompt)
        selection_changed = self._refresh_connected_clients()
        if status or not selection_changed:
            self.status.setText(status)
            self.status.setVisible(bool(status))
        if worker.chat_path is not None:
            if worker.error:
                chat_status = self.gui.t('AI reply failed.' if worker.sends_message else 'Could not read the conversation.')
            elif worker.result is None:
                chat_status = self.gui.t('AI reply stopped.' if worker.sends_message else 'Conversation loading cancelled.')
            else:
                chat_status = self.gui.t('AI reply finished.' if worker.sends_message else 'Conversation loaded.')
            self._set_chat_status(chat_status)
        self._update_chat_controls()

    def _open_comparisons(self):
        folder = (self.job or {}).get('folder')
        if folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _accept_connection(self):
        while self.server.hasPendingConnections():
            client = self.server.nextPendingConnection()
            client.setReadBufferSize(1024 * 1024)
            client.readyRead.connect(lambda peer=client: self._answer(peer))
            client.disconnected.connect(lambda peer=client: self._disconnect_client(peer))
            self._answer(client)

    def _answer(self, client):
        if client in self.client_peers:
            client.abort()
            return
        if not client.canReadLine() and client.bytesAvailable() < 1024 * 1024:
            return
        try:
            request = json.loads(bytes(client.readLine(1024 * 1024)))
            supplied = request.get('token')
            if not self.token or not isinstance(supplied, str) or not compare_digest(
                    self.token.encode(), supplied.encode()
            ):
                raise PermissionError(self.gui.t('The Encode MCP session has closed.'))
            if request.get('operation') == 'client_presence':
                name = ' '.join(request['name'].split())[:128]
                title = ' '.join(request.get('title', '').split())[:128]
                version = ' '.join(request['version'].split())[:48]
                executable = request.get('executable', '')
                if not isinstance(executable, str) or not os.path.isabs(executable):
                    executable = ''
                self.client_peers[client] = (name, title, version, executable)
                self._refresh_connected_clients()
                result = {}
            else:
                result = self._dispatch(request['tool'], request.get('arguments', {}))
            response = {'result': result}
        except (AttributeError, KeyError, OSError, RuntimeError, SyntaxError, TypeError, ValueError) as error:
            response = {'error': str(error)}
        client.write(json.dumps(response, ensure_ascii=False).encode('utf-8') + b'\n')
        if client not in self.client_peers:
            client.disconnectFromServer()

    def _disconnect_client(self, client):
        if self.client_peers.pop(client, None) is not None and self.dialog is not None:
            self._refresh_connected_clients()
        client.deleteLater()

    def _refresh_connected_clients(self):
        if self.dialog is None or self.client_task is not None:
            return False
        combo = self.chat_clients
        previous = combo.currentData()
        clients = {}
        for name, title, version, executable in self.client_peers.values():
            key = mcp_chat_client_key(name, title)
            label = MCP_CLIENT_DISPLAY_NAMES[key] if key else ' '.join(filter(None, (title or name, version)))
            label = label or self.gui.t('Unnamed MCP client')
            if key == 'chatgpt' and (detail := executable or version):
                label = f'{label} ({detail})'
            executable = executable if key == 'chatgpt' else ''
            identity = (key, os.path.normcase(executable)) if executable else label
            # Prefer a known chat adapter when multiple connections report the same label.
            if identity not in clients or (key and not clients[identity][0]):
                clients[identity] = (key, label, executable)
        options = list(clients.values())
        if options == [combo.itemData(index) for index in range(combo.count())]:
            return False
        preferred = previous if previous in options else self.preferred_client
        if preferred in options:
            selected = options.index(preferred)
        else:
            selected = next(
                (index for index, (key, _, _) in enumerate(options) if key and self._chat_path(key).is_file()),
                0 if options else -1,
            )
        with QSignalBlocker(combo):
            combo.clear()
            for key, label, executable in options:
                combo.addItem(label, (key, label, executable))
                if executable:
                    combo.setItemData(combo.count() - 1, executable, Qt.ItemDataRole.ToolTipRole)
            combo.setCurrentIndex(selected)
        if previous != combo.currentData():
            self._refresh_chat()
            return True
        return False

    def _profiles(self) -> dict[str, str]:
        if not self.profiles_path.exists():
            return {}
        profiles = json.loads(self.profiles_path.read_text(encoding='utf-8'))
        if not isinstance(profiles, dict) or any(not isinstance(value, str) for value in profiles.values()):
            raise ValueError(self.gui.t('Invalid Encode requirements file.'))
        return profiles

    def _refresh_profiles(self, profiles: dict[str, str], selected: str):
        with QSignalBlocker(self.profile):
            self.profile.clear()
            self.profile.addItem(self.gui.t('Use without a profile'), '')
            for name, requirements in profiles.items():
                self.profile.addItem(name, name)
                self.profile.setItemData(self.profile.count() - 1, requirements, Qt.ItemDataRole.ToolTipRole)
            self.profile.setCurrentIndex(max(0, self.profile.findData(selected)))
        for button in self.profile_actions:
            button.setEnabled(bool(self.profile.currentData()))

    def _requirements_changed(self):
        for button in self.profile_actions:
            button.setEnabled(bool(self.profile.currentData()))
        self._invalidate_draft()

    def _store_profiles(self, profiles: dict[str, str], selected: str):
        write_assistant_text(self.profiles_path, json.dumps(profiles, ensure_ascii=False, indent=2) + '\n')
        self._refresh_profiles(profiles, selected)
        self._invalidate_draft()

    def _save_profile(self, name: str, requirements: str, *, previous: str | None = None) -> str:
        name, requirements = name.strip(), requirements.strip()
        if not name or not requirements:
            raise ValueError(self.gui.t('Enter a name and requirements.'))
        profiles = self._profiles()
        if previous is not None and name != previous and name in profiles:
            raise ValueError(self.gui.t('A requirements profile named {name} already exists.').format(name=name))
        if previous and name != previous:
            profiles.pop(previous, None)
        profiles[name] = requirements
        self._store_profiles(profiles, name)
        return name

    def _edit_profile(self, previous: str):
        title = self.gui.t('Edit profile' if previous else 'New profile')
        try:
            requirements = self._profiles().get(previous, '')
        except (OSError, ValueError) as error:
            AnimatedMessageBox.warning(self.dialog, title, str(error))
            return
        editor = AnimatedDialog(self.dialog)
        editor.setWindowTitle(title)
        editor.resize(490, 290)
        layout = QFormLayout(editor)
        name = QLineEdit(previous, editor)
        text = QPlainTextEdit(requirements, editor)
        text.setPlaceholderText(self.gui.t('For example, preserve the original resolution and fine detail.'))
        layout.addRow(self.gui.t('Preset name'), name)
        layout.addRow(self.gui.t('Encode requirements'), text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, editor)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(self.gui.t('Save'))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.gui.t('Cancel'))
        layout.addRow(buttons)

        def save():
            try:
                self._save_profile(name.text(), text.toPlainText(), previous=previous)
            except (OSError, ValueError) as error:
                AnimatedMessageBox.warning(editor, title, str(error))
                return
            editor.accept()

        buttons.accepted.connect(save)
        buttons.rejected.connect(editor.reject)
        self.gui._apply_window_opacity(editor)
        editor.exec()
        editor.deleteLater()

    def _delete_profile(self):
        name = self.profile.currentData()
        if not name:
            return
        title = self.gui.t('Delete')
        confirm = AnimatedMessageBox(
            AnimatedMessageBox.Icon.Question, title,
            self.gui.t('Delete requirements profile {name}?').format(name=name),
            AnimatedMessageBox.StandardButton.Yes | AnimatedMessageBox.StandardButton.Cancel, self.dialog,
        )
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.button(AnimatedMessageBox.StandardButton.Yes).setText(title)
        confirm.button(AnimatedMessageBox.StandardButton.Cancel).setText(self.gui.t('Cancel'))
        confirm.setDefaultButton(AnimatedMessageBox.StandardButton.Cancel)
        if confirm.exec() != AnimatedMessageBox.StandardButton.Yes:
            return
        try:
            profiles = self._profiles()
            profiles.pop(name, None)
            self._store_profiles(profiles, '')
        except (OSError, ValueError) as error:
            AnimatedMessageBox.warning(self.dialog, title, str(error))

    def _source_scope(self) -> tuple:
        gui = self.gui
        path = {'remux': gui.remux_folder_path, 'demux': gui.track_file_panel.folder}.get(
            gui._encode_input_mode, gui.bdmv_folder_path)
        return gui._encode_input_mode, path.text().strip(), gui._encode_input_mode == 'bdmv' and gui._is_movie_mode()

    def _rows(self, choices) -> dict[str, dict]:
        gui = self.gui
        rows = {}
        for table, kind in ((gui.table2, 'main'), (gui.table3, 'sp')):
            columns = table.property('columnKeys') or ()
            for index in range(table.rowCount()):
                if kind == 'sp' and not gui._is_independent_sp_video_row(index):
                    continue
                if kind == 'main' and 'select' in columns:
                    selection = table.item(index, columns.index('select'))
                    if selection is None or selection.checkState() != Qt.CheckState.Checked:
                        continue
                key = gui._encode_row_source_key(table, index)
                if not key or (self.row_key is not None and key != self.row_key):
                    continue
                choice = gui._encode_row_video_choice(table, index, choices)
                parameter_key = gui._encode_parameters_key(table, index, choice) if choice is not None else None
                vpy = gui.get_sp_vpy_path_from_row(index) if kind == 'sp' else gui.get_vpy_path_from_row(index)
                vpy_widget = table.cellWidget(index, columns.index('vpy_path'))
                template_id = vpy_widget.property('vpyTemplateId') if vpy_widget is not None else ''
                output = table.item(index, columns.index('output_name'))
                duration_key = 'duration' if kind == 'sp' else 'ep_duration'
                duration = table.item(index, columns.index(duration_key)) if duration_key in columns else None
                row_id = sha256(json.dumps(key).encode()).hexdigest()[:20]
                rows[row_id] = {
                    'table': table, 'index': index, 'key': key, 'choice': choice, 'parameter_key': parameter_key,
                    'view': {
                        'row_id': row_id, 'kind': kind, 'row': index + 1,
                        'name': output.text() if output is not None else '',
                        'duration': duration.text() if duration is not None else '',
                        'vpy': vpy, 'vpy_template_id': template_id or '',
                        'device': choice.device.key if choice and choice.device else 'cpu' if choice else None,
                        'parameters_override': gui._encode_parameters_by_source.get(parameter_key),
                        'output_resolution': repr(gui._encode_row_resolution(table, index) or
                                                  gui.encode_resolution_row.selected_resolution()),
                    },
                }
        return rows

    def _context(self) -> tuple[dict, dict, dict]:
        gui = self.gui
        if self.dialog is None or gui.get_selected_function_id() != 4 or self._source_scope() != self.source_scope:
            raise ValueError(gui.t('Reopen the AI encode assistant for the current source.'))
        choices = gui._current_encode_device_choices()
        rows = self._rows(choices)
        if self.row_key is not None and not rows:
            raise ValueError(gui.t('This video is no longer selected for encoding.'))
        devices = [{
            'device': key, 'encoder': choice.encoder, 'bit_depth': choice.bit_depth,
            'chroma_format': choice.output_chroma_format if choice.chroma_format else '',
            'parameters': choice.parameters,
        } for key, choice in choices.items()]
        name = self.profile.currentData()
        requirements = self._profiles().get(name, '') if name else ''
        context = {
            'session': self.session, 'scope': 'video' if self.row_key is not None else 'project',
            'workflow': self.workflow.currentData(), 'source_mode': self.source_scope[0],
            'movie_mode': self.source_scope[2], 'profile': name, 'requirements': requirements,
            'rows': [row['view'] for row in rows.values()], 'encoding_devices': devices,
            'default_vpy_template_id': gui.vpy_templates.default(gui._app_config.encode.default_vpy_template_id).id,
            'batch_vpy_template_id': gui.encode_vpy_template_combo.currentData() or '',
            'hdr_to_sdr': gui.hdr_to_sdr_checkbox.isChecked(),
            'auto_crop': gui.auto_crop_black_borders_checkbox.isChecked(),
        }
        fingerprint = {**context, 'source_scope': self.source_scope, 'cpu_command': gui.encode_command_edit.toPlainText()}
        context['revision'] = sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        return context, rows, choices

    def _vpy_row(self, rows, row_id: str = '') -> tuple[str, dict]:
        if not row_id:
            if len(rows) != 1:
                raise ValueError(self.gui.t('Select a video row for the VPy script.'))
            row_id = next(iter(rows))
        row = rows.get(row_id)
        if row is None or not row['view']['vpy']:
            raise ValueError(self.gui.t('This video has no current VPy script.'))
        return row_id, row

    def _dispatch(self, name: str, args: dict) -> dict:
        if name == 'read_encode_guide':
            return self._read_guide(args.get('language'))
        if name == 'list_documents':
            return {'documents': [{'path': path.as_posix(), 'title': title}
                                  for path, title in self.gui._documentation.index().items()]}
        if name == 'read_document':
            path = args['path']
            return {'path': path, 'markdown': self.gui._documentation.read(path)}
        templates = self.gui.vpy_templates
        if name == 'list_vpy_templates':
            return {'templates': [{'id': item.id, 'name': item.name, 'built_in': item.builtin}
                                  for item in templates.list()]}
        if name == 'read_vpy_template':
            item = templates.read(args['template_id'])
            return {'id': item.id, 'name': item.name, 'vpy_script': item.script}
        if name == 'add_vpy_template':
            item = templates.save(args['name'], args['vpy_script'])
            self.gui._reload_encode_vpy_templates()
            return {'id': item.id, 'name': item.name}
        context, rows, choices = self._context()
        if name == 'get_encode_context':
            return context
        if name == 'list_requirements':
            return {'profiles': self._profiles(), 'selected': self.profile.currentData()}
        if name == 'save_requirements' and self.row_key is None:
            return {'saved': self._save_profile(args['name'], args['requirements'])}
        if args.get('revision') != context['revision']:
            raise ValueError(self.gui.t('The Encode settings changed. Read the active session again.'))
        if name in ('read_current_vpy', 'save_current_vpy_as_template'):
            row_id, row = self._vpy_row(rows, args.get('row_id', ''))
            path = Path(row['view']['vpy'])
            script = path.read_text(encoding='utf-8-sig')
            if name == 'read_current_vpy':
                return {'row_id': row_id, 'path': str(path), 'vpy_script': script,
                        'filter_values': script_filter_values(script)}
            item = templates.save(args['name'], set_filter_scope(script, row_scope=False))
            self.gui._reload_encode_vpy_templates()
            return {'id': item.id, 'name': item.name}
        if name == 'check_playlists' and self.row_key is None:
            return self._check_playlists()
        if name == 'get_encoder_options' and self.row_key is None:
            return self._encoder_options()
        if name == 'submit_report' and self.row_key is None:
            self.report = args['report'].strip()
            self._show_result()
            return {'shown': True}
        if name == 'capture_frames':
            return self._start_comparisons(context, rows, args.get('row_id', ''), args.get('frames', []))
        if name == 'preview_encode_plan' and context['workflow'] == 'design':
            draft = self._draft(context, rows, choices, args)
            if draft['full_script']:
                self.pending = draft
                self.job = None
                self._show_result()
                return {'status': 'awaiting_preview', 'draft_id': draft['id']}
            preview = self._start_comparisons(context, rows, '', [], draft=draft)
            self.pending = draft
            self._show_result()
            return preview
        if name == 'get_preview_result':
            if self.job is None or args['job_id'] not in ('', self.job['id']):
                raise ValueError(self.gui.t('Unknown comparison job.'))
            return self.job
        if name == 'cancel_preview':
            if self.worker is not None and self.job is not None and self.job['id'] == args['job_id']:
                self.worker.requestInterruption()
                return {'status': 'cancelling'}
            return {'status': 'finished'}
        if name == 'stage_encode_report' and self.pending and self.pending['id'] == args['draft_id']:
            self.pending['observations'] = args['observations'].strip()
            if self.job and self.job.get('draft_id') == self.pending['id'] and self.job['status'] == 'complete':
                write_assistant_text(Path(self.job['folder']) / 'report.txt',
                                     self.pending['rationale'] + '\n\n' + self.pending['observations'] + '\n')
            self._show_result()
            return {'shown': True}
        raise ValueError(self.gui.t('This action is unavailable in the active Encode session.'))

    def _check_playlists(self) -> dict:
        gui = self.gui
        if gui._encode_input_mode != 'bdmv':
            return {'source_mode': gui._encode_input_mode, 'playlists': [], 'episodes': [],
                    'issues': [gui.t('Load a Blu-ray source to check playlists and episodes.')]}
        inputs = gui._collect_config_inputs()
        selected = {os.path.normcase(os.path.normpath(path)): path for path in inputs['segments']}
        selected_by_disc = {}
        playlists, episodes, issues = [], [], []
        if not selected:
            issues.append(gui.t('Main MPLS file not selected'))
        for index in range(gui.table1.rowCount()):
            disc = gui.table1.item(index, 0)
            table = gui.table1.playlists(index)
            if table is None or disc is None:
                continue
            selected_for_disc = [path for folder, path in inputs['selected_mpls']
                                 if os.path.normcase(os.path.normpath(folder)) == os.path.normcase(os.path.normpath(disc.text()))]
            selected_by_disc[index + 1] = selected_for_disc
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                duration = table.item(row, MPLS_INFO_LABELS.index('duration'))
                chapters = table.item(row, MPLS_INFO_LABELS.index('chapters'))
                main = table.cellWidget(row, MPLS_INFO_LABELS.index('main'))
                if item is None:
                    continue
                playlists.append({
                    'disc': index + 1, 'playlist': item.text(),
                    'duration': duration.text() if duration else '',
                    'chapter_count': chapters.text() if chapters else '',
                    'selected': bool(main and main.isChecked() and disc.checkState() == Qt.CheckState.Checked),
                })
        movies = gui._movie_playlists(inputs['selected_mpls'])
        seen = {}
        columns = gui.table2.property('columnKeys')
        for row, playlist in inputs['row_mpls'].items():
            disc_index = inputs['row_bdmv'][row]
            stub = playlist[:-5] if playlist.lower().endswith('.mpls') else playlist
            candidates = selected_by_disc.get(disc_index, ())
            if os.path.isabs(stub):
                playlist = selected.get(os.path.normcase(os.path.normpath(stub)), '')
                if playlist not in candidates:
                    playlist = ''
            elif stub:
                playlist = next((p for p in candidates if Path(p).name.lower() == Path(stub).name.lower()), '')
            else:
                playlist = candidates[0] if len(candidates) == 1 else ''
            start, end = inputs['start'][row], inputs['end'][row]
            enabled = inputs['segments'].get(playlist, [])
            title = gui.table2.item(row, columns.index('output_name'))
            duration = gui.table2.item(row, columns.index('ep_duration'))
            episodes.append({
                'row': row + 1, 'disc': disc_index, 'playlist': Path(playlist or stub).name,
                'start_chapter': start, 'end_chapter_exclusive': end,
                'name': title.text() if title else '', 'duration': duration.text() if duration else '',
            })
            if not playlist:
                issues.append(gui.t('Episode {row} has no selected main playlist.').format(row=row + 1))
            elif playlist not in movies:
                if not 0 <= start < end <= len(enabled) + 1:
                    issues.append(gui.t('Episode {row} has an invalid chapter range.').format(row=row + 1))
                elif any(start < previous_end and end > previous_start
                         for previous_start, previous_end in seen.get(playlist, ())):
                    issues.append(gui.t('Episode {row} overlaps another episode.').format(row=row + 1))
                seen.setdefault(playlist, []).append((start, end))
        if not gui._is_movie_mode():
            for playlist, enabled in inputs['segments'].items():
                if playlist in movies:
                    continue
                missing = [chapter for chapter, checked in enumerate(enabled, 1) if checked and
                           not any(start <= chapter < end for start, end in seen.get(playlist, ()))]
                if missing:
                    issues.append(gui.t('Selected chapters in {playlist} are outside all episodes: {chapters}').format(
                        playlist=Path(playlist).name, chapters=', '.join(map(str, missing)),
                    ))
        return {'playlists': playlists, 'episodes': episodes, 'issues': issues,
                'approximate_episode_seconds': inputs['approx_episode_seconds']}

    def _encoder_options(self) -> dict:
        controls = self.gui.encode_device_controls
        cpu = []
        for encoder, variable in ENCODER_PATH_NAMES.items():
            executable = tool_path(variable)
            if not executable or not Path(executable).is_file():
                continue
            depths = ['8', '10', '12'] if encoder == 'x265' else ['8', '10']
            # The CPU selector has already probed SVT-AV1 when it is selected.
            if encoder == 'svtav1' and self.gui._current_encode_tool_and_depth()[0].lower() == encoder:
                depths = [self.gui.encode_bit_depth_combo.itemData(i)
                          for i in range(self.gui.encode_bit_depth_combo.count())]
            cpu.append({'encoder': encoder, 'bit_depths': depths, 'chroma_formats': cpu_chroma_formats(encoder)})
        return {'cpu': cpu, 'gpu': [
            {'device': device.key, 'label': controls.device_label(device), 'backend': device.backend,
             'verified_codec_depth_pairs': device.formats}
            for device in controls.devices
        ]}

    def _draft(self, context, rows, choices, args) -> dict:
        if self.worker is not None:
            raise ValueError(self.gui.t('A frame comparison is already running.'))
        strengths = validated_filter_values(args.get('filter_values') or {})
        supplied = args.get('vpy_script') or ''
        device_parameters = args.get('encoder_parameters') or {}
        if not strengths and not supplied and not device_parameters:
            raise ValueError(self.gui.t('The Encode plan has no changes.'))
        row_id = args.get('row_id') or ''
        target = None
        if self.row_key is not None or row_id or strengths or supplied:
            row_id, target = self._vpy_row(rows, row_id)
        if target is not None:
            active = target['view']['device']
            if any(key != active for key in device_parameters):
                raise ValueError(self.gui.t('Change parameters only for this video’s selected device.'))
        for key, parameters in device_parameters.items():
            choice = choices.get(key)
            if choice is None:
                raise ValueError(self.gui.t('Select a video encoding device in row {row}').format(row='?'))
            if choice.device is not None:
                hardware_encoder_parameters(parameters)
            else:
                command = capture_cpu_encode_command(
                    self.gui.encode_command_edit.toPlainText(), choice.parameters,
                    bit_depth=choice.bit_depth, chroma_format=choice.chroma_format,
                )
                command.with_parameters(parameters, bit_depth=choice.bit_depth, chroma_format=choice.chroma_format)
        script = original = ''
        if strengths or supplied:
            original = Path(target['view']['vpy']).read_text(encoding='utf-8-sig')
            script = supplied or original
            available = script_filter_values(script)
            for key in strengths:
                if key not in available:
                    raise ValueError(self.gui.t('VPy does not expose the filter value: {name}').format(name=key))
            script = set_filter_scope(script, row_scope=False)
            script = '\n'.join(self.gui._patch_vpy_processing_value_in_text(line, strengths)
                               for line in script.splitlines()) + '\n'
            script = bind_vpy_paths(script, vpy_source_path(original), vpy_subtitle_path(original))
            compile(script, '<assistant VPy>', 'exec')
        return {'id': uuid4().hex, 'revision': context['revision'], 'script': script, 'full_script': bool(supplied),
                'row_id': row_id, 'original_script': original,
                'change_script': bool(strengths or supplied), 'strengths': strengths, 'parameters': device_parameters,
                'rationale': args.get('rationale', '').strip(), 'observations': ''}

    def _start_comparisons(self, context, rows, row_id, frames, *, draft=None) -> dict:
        if self.worker is not None:
            raise ValueError(self.gui.t('A frame comparison is already running.'))
        if (frames and not row_id) or len(frames) > 4 or any(type(n) is not int or n < 0 for n in frames):
            raise ValueError(self.gui.t('Provide up to four frame numbers for a single video.'))
        if draft and draft['row_id']:
            row_id = draft['row_id']
        if row_id:
            if row_id not in rows:
                raise ValueError(self.gui.t('This video is no longer selected for encoding.'))
            selected = [rows[row_id]]
        else:
            selected = []
            for kind in ('main', 'sp'):
                candidates = [row for row in rows.values() if row['view']['kind'] == kind]
                if candidates:
                    selected.append(candidates[len(candidates) // 2])
        gui = self.gui
        samples = []
        for row in selected:
            table, index, view = row['table'], row['index'], row['view']
            columns = table.property('columnKeys')
            source = gui._encode_row_video_path(table, index)
            media_range = None
            if 'm2ts_file_detail' in columns:
                detail = table.item(index, columns.index('m2ts_file_detail'))
                segments = parse_m2ts_file_detail_segments(detail.text() if detail is not None else '')
                if segments and source:
                    clip, start, end = max(segments, key=lambda segment: segment[2] - segment[1])
                    source = str(Path(source).with_name(clip))
                    media_range = start, end
            if not source or not disc_files.isfile(source):
                raise FileNotFoundError(gui.t('Video source unavailable for {name}.').format(name=view['name']))
            choice = row['choice']
            resolution = gui._encode_row_resolution(table, index) or gui.encode_resolution_row.selected_resolution()
            subtitle = table.item(index, columns.index('sub_path')) if 'sub_path' in columns else None
            vpy_text, vpy_path = None, view['vpy']
            if draft:
                if draft['change_script']:
                    vpy_text = draft['script']
                else:
                    vpy_text = Path(vpy_path).read_text(encoding='utf-8')
            samples.append(AssistantSample(
                view['row_id'], view['name'], source, media_range, tuple(dict.fromkeys(frames)),
                vpy_text=vpy_text, vpy_directory=str(Path(vpy_path).resolve().parent),
                subtitle_path=subtitle.text() if subtitle and gui.sub_pack_hard_radio.isChecked() else '',
                bit_depth=choice.bit_depth if choice else '10',
                chroma_format=choice.output_chroma_format if choice and choice.chroma_format else 'yuv420',
                resolution=resolution, hdr_to_sdr=context['hdr_to_sdr'],
                auto_crop=context['auto_crop'] and (
                    resolution.enabled or context['hdr_to_sdr'] or context['source_mode'] == 'demux'
                ),
            ))
        if not samples:
            raise ValueError(gui.t('No selected video is available for sampling.'))
        job_id = uuid4().hex
        folder = self.directory / 'ai-encode-previews' / job_id
        self.job = {'id': job_id, 'status': 'running', 'draft_id': draft['id'] if draft else None}
        self.worker = _ComparisonWorker(gui, tuple(samples), folder, context['source_mode'])
        self.worker.finished.connect(self._comparison_finished)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker.start()
        return self.job

    def _comparison_finished(self):
        worker, self.worker = self.worker, None
        if self.job is not None:
            self.job.update(worker.result or {'status': 'failed'})
            self._show_result()

    def _render_staged_script(self):
        try:
            context, rows, _ = self._context()
            if self.pending is None or self.pending['revision'] != context['revision']:
                raise ValueError(self.gui.t('The Encode settings changed. Read the active session again.'))
            self._start_comparisons(context, rows, '', [], draft=self.pending)
            self._show_result()
        except (OSError, RuntimeError, ValueError) as error:
            AnimatedMessageBox.warning(self.gui, self.gui.t('AI encode assistant'), str(error))

    def _show_result(self):
        if self.dialog is None:
            return
        lines = [self.report] if self.report else []
        draft = self.pending
        comparison = self.job or {}
        if draft is not None:
            lines.extend(filter(None, (draft['rationale'], draft['observations'])))
            lines.extend(f'{name} = {value}' for name, value in draft['strengths'].items())
            lines.extend(f'{device}  {parameters}' for device, parameters in draft['parameters'].items())
            if draft['full_script']:
                lines.extend(('', draft['script']))
        if comparison:
            status = {
                'running': 'Rendering sampled video frames...',
                'complete': 'Frame comparison is ready.',
                'cancelled': 'Frame comparison cancelled.',
                'failed': 'Frame comparison failed.',
            }[comparison['status']]
            lines.append(self.gui.t(status))
            if comparison.get('folder'):
                lines.append(comparison['folder'])
            if comparison.get('error'):
                lines.append(comparison['error'])
            lines.extend(f"{item['name']}  {item['error']}" for item in comparison.get('errors', ()))
        self.result_view.setPlainText('\n\n'.join(lines))
        self.result_panel.setVisible(bool(lines))
        self.comparisons_button.setEnabled(bool(comparison.get('folder')))
        self.comparisons_button.setVisible(bool(comparison.get('folder')))
        self.preview_button.setEnabled(bool(draft and draft['full_script'] and self.worker is None))
        self.preview_button.setVisible(bool(draft and draft['full_script']))
        self.apply_button.setVisible(draft is not None)
        self.apply_button.setEnabled(bool(
            draft and comparison.get('draft_id') == draft['id'] and comparison.get('status') == 'complete'
            and (not draft['change_script'] or not comparison.get('errors'))
        ))

    def _apply_draft(self):
        gui, draft = self.gui, self.pending
        try:
            context, rows, _ = self._context()
            if draft is None or draft['revision'] != context['revision']:
                raise ValueError(gui.t('The Encode settings changed. Read the active session again.'))
            if not self.apply_button.isEnabled():
                return
            if getattr(gui, '_encode_thread', None) is not None:
                raise ValueError(gui.t('Wait for the current Encode task to finish.'))
            if not draft['row_id']:
                for device, parameters in draft['parameters'].items():
                    gui.encode_device_controls.set_encode_parameters(device, parameters)
            else:
                _, row = self._vpy_row(rows, draft['row_id'])
                if draft['change_script']:
                    path = Path(row['view']['vpy'])
                    if path.read_text(encoding='utf-8-sig') != draft['original_script']:
                        raise ValueError(gui.t('The current VPy changed. Read it again before applying.'))
                    write_assistant_text(path, draft['script'])
                if draft['parameters']:
                    gui._encode_parameters_by_source[row['parameter_key']] = next(iter(draft['parameters'].values()))
            self.report = '\n\n'.join(filter(None, (
                gui.t('Encode plan applied to the visible controls.'), draft['rationale'], draft['observations'],
            )))
            self.pending = None
            self._show_result()
        except (OSError, RuntimeError, ValueError) as error:
            AnimatedMessageBox.warning(gui, gui.t('AI encode assistant'), str(error))
