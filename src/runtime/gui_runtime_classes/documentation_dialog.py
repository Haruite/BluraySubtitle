"""Read and navigate the bundled project documentation in Qt."""

from dataclasses import dataclass
from pathlib import Path
from unicodedata import category

from PyQt6.QtCore import QSignalBlocker, Qt, QUrl
from PyQt6.QtGui import (
    QColor, QDesktopServices, QImage, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, QTextFormat,
    QTextTable,
)
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSplitter, QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from src.core.project_documentation import ProjectDocumentation
from .document_translation import DocumentTranslationDialog, TranslatedPage
from .widget_animations import AnimatedDialog, AnimatedMessageBox


REPOSITORY_FILES = 'https://github.com/Haruite/BluraySubtitle/blob/main/'
_ITEM_PATH = Qt.ItemDataRole.UserRole


@dataclass
class _Visit:
    page: Path
    fragment: str
    language: str = ""
    scroll: int | None = None


@dataclass(frozen=True)
class _ReadingColors:
    paper: str
    shade: str
    edge: str
    text: str
    muted: str
    heading: str
    link: str
    inset: str
    table_header: str


_READING_COLORS = {
    'light': _ReadingColors('#f8fbff', '#edf4fd', '#cbd9eb', '#26384e', '#526880',
                            '#183e68', '#195c9f', '#edf4fc', '#e1edfa'),
    'dark': _ReadingColors('#293143', '#232b3b', '#45526a', '#e3eaf6', '#aebad0',
                           '#d0dfff', '#a9c5ff', '#202a3a', '#354560'),
    'colorful': _ReadingColors('#faf6ff', '#f2f7fd', '#dad0e7', '#30344c', '#665b7a',
                               '#49306d', '#6a38ad', '#f3edf9', '#eae1f4'),
}


def _heading_anchors(document: QTextDocument) -> dict[str, int]:
    anchors = {}
    block = document.firstBlock()
    while block.isValid():
        if block.blockFormat().headingLevel():
            # GitHub fragments keep Unicode letters, digits and marks together with hyphens and underscores.
            heading = block.text().strip().lower()
            base = ''.join(
                '-' if char.isspace() else char for char in heading
                if char.isspace() or char in '-_' or category(char)[0] in 'LMN'
            )
            slug, number = base, 0
            while slug in anchors:
                number += 1
                slug = f'{base}-{number}'
            anchors[slug] = block.position()
        block = block.next()
    return anchors


class _MarkdownView(QTextBrowser):
    def __init__(self, documentation, parent):
        super().__init__(parent)
        self.documentation = documentation
        self.images = {}
        self.network = QNetworkAccessManager(self)
        self.setOpenLinks(False)
        self.setUndoRedoEnabled(False)
        self.setObjectName('projectDocumentationReader')
        self.document().setDocumentMargin(28)

    def style_page(self, colors: _ReadingColors):
        document = self.document()
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        block = document.firstBlock()
        line_height = QTextBlockFormat.LineHeightTypes.ProportionalHeight
        code_property = QTextFormat.Property.BlockCodeFence
        previous_is_code = False
        heading = QTextCharFormat()
        heading.setForeground(QColor(colors.heading))
        link = QTextCharFormat()
        link.setForeground(QColor(colors.link))
        link.setFontUnderline(True)
        while block.isValid():
            cursor.setPosition(block.position())
            block_format = block.blockFormat()
            level = block_format.headingLevel()
            is_code = block_format.hasProperty(code_property)
            block_format.setLineHeight(100 if is_code else 144, line_height.value)
            if level:
                block_format.setTopMargin(20 if level > 1 else 0)
                block_format.setBottomMargin(8)
            elif is_code:
                block_format.setBackground(QColor(colors.inset))
                block_format.setTextIndent(12)
                block_format.setTopMargin(0 if previous_is_code else 8)
                next_block = block.next()
                next_is_code = next_block.isValid() and next_block.blockFormat().hasProperty(code_property)
                block_format.setBottomMargin(0 if next_is_code else 8)
            elif cursor.currentTable() is not None:
                block_format.setTopMargin(0)
                block_format.setBottomMargin(0)
            cursor.setBlockFormat(block_format)
            # Preserve links and inline Markdown emphasis while adjusting the reading palette.
            spans = []
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.charFormat().isAnchor():
                    spans.append((fragment.position(), fragment.length(), link))
                elif level:
                    spans.append((fragment.position(), fragment.length(), heading))
                iterator += 1
            for start, length, char_format in spans:
                cursor.setPosition(start)
                cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
                cursor.mergeCharFormat(char_format)
            previous_is_code = is_code
            block = block.next()

        for table in document.rootFrame().childFrames():
            if not isinstance(table, QTextTable):
                continue
            table_format = table.format()
            table_format.setBorderBrush(QColor(colors.edge))
            table_format.setBorder(1)
            table_format.setBorderCollapse(True)
            table_format.setCellPadding(7)
            table_format.setHeaderRowCount(1)
            table.setFormat(table_format)
            header_text = QTextCharFormat()
            header_text.setFontWeight(600)
            for row in range(table.rows()):
                background = colors.inset if row % 2 == 0 else colors.paper
                if row == 0:
                    background = colors.table_header
                for column in range(table.columns()):
                    cell = table.cellAt(row, column)
                    cell_format = cell.format().toTableCellFormat()
                    cell_format.setBackground(QColor(background))
                    cell.setFormat(cell_format)
                    if row == 0:
                        header = cell.firstCursorPosition()
                        # Qt can insert an empty first paragraph after a fenced code block.
                        if not header.block().text() and header.position() < cell.lastCursorPosition().position():
                            header.deleteChar()
                        header.setPosition(cell.lastCursorPosition().position(), QTextCursor.MoveMode.KeepAnchor)
                        header.mergeCharFormat(header_text)
        cursor.endEditBlock()

    def loadResource(self, resource_type, url):
        if resource_type != QTextDocument.ResourceType.ImageResource:
            return None
        source = self.document().baseUrl().resolved(url)
        if source.isLocalFile():
            try:
                relative = Path(source.toLocalFile()).resolve().relative_to(self.documentation.root)
                return QImage(str(self.documentation.file(relative)))
            except (OSError, ValueError):
                return None
        if source.scheme() not in ('http', 'https'):
            return None
        if source not in self.images:
            self.images[source] = QImage()
            request = QNetworkRequest(source)
            request.setTransferTimeout(10000)
            reply = self.network.get(request)
            reply.finished.connect(lambda: self._image_ready(source, reply))
        return self.images[source]

    def _image_ready(self, source, reply):
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                return
            image = QImage.fromData(bytes(reply.readAll()))
            width = max(160, self.viewport().width() - round(2 * self.document().documentMargin()))
            if not image.isNull():
                if image.width() > width:
                    image = image.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
                self.images[source] = image
                document = self.document()
                document.addResource(QTextDocument.ResourceType.ImageResource, source, image)
                document.markContentsDirty(0, document.characterCount())
        finally:
            reply.deleteLater()


class DocumentationDialog(AnimatedDialog):
    def __init__(self, parent, documentation: ProjectDocumentation, mode: str = 'light'):
        super().__init__(parent)
        self.translate = parent.t
        self.documentation = documentation
        self.pages = documentation.index()
        self.items = {}
        self.history: list[_Visit] = []
        self.translations: dict[tuple[Path, str], TranslatedPage] = {}
        self.current_language = ""
        self.preferred_language = ""
        self.history_index = -1
        self.current_page: Path | None = None
        self.anchors = {}
        self.setWindowTitle(self.translate('Project documentation'))
        self.resize(1160, 740)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        workspace = QFrame(self)
        workspace.setObjectName('projectDocumentationWorkspace')
        layout.addWidget(workspace)
        panels = QVBoxLayout(workspace)
        panels.setContentsMargins(12, 12, 12, 12)
        panels.setSpacing(10)

        self.header = QFrame(workspace)
        self.header.setObjectName('projectDocumentationHeader')
        navigation = QHBoxLayout(self.header)
        navigation.setContentsMargins(12, 8, 12, 8)
        navigation.setSpacing(8)
        self.back = QPushButton(self.translate('Back'), self.header)
        self.forward = QPushButton(self.translate('Forward'), self.header)
        self.back.clicked.connect(lambda: self._move_history(-1))
        self.forward.clicked.connect(lambda: self._move_history(1))
        self.back.setEnabled(False)
        self.forward.setEnabled(False)
        self.page_title = QLabel(self.header)
        self.page_title.setObjectName('projectDocumentationTitle')
        self.page_title.setTextFormat(Qt.TextFormat.PlainText)
        self.page_title.setWordWrap(True)
        self.location = QLabel(self.header)
        self.location.setObjectName('projectDocumentationPath')
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.location.setWordWrap(True)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(self.page_title)
        heading.addWidget(self.location)
        navigation.addWidget(self.back)
        navigation.addWidget(self.forward)
        navigation.addSpacing(6)
        navigation.addLayout(heading, 1)
        self.original_button = QPushButton(self.translate('Show original'), self.header)
        self.original_button.clicked.connect(lambda: self._switch_language(""))
        self.original_button.hide()
        navigation.addWidget(self.original_button)
        self.translate_button = QPushButton(self.translate('Translate'), self.header)
        self.translate_button.setEnabled(False)
        self.translate_button.clicked.connect(self._translate_page)
        navigation.addWidget(self.translate_button)
        panels.addWidget(self.header)

        splitter = QSplitter(Qt.Orientation.Horizontal, workspace)
        splitter.setHandleWidth(10)
        self.tree = QTreeWidget(splitter)
        self.tree.setHeaderHidden(True)
        self.tree.setAccessibleName(self.translate('Document pages'))
        groups = {}
        captions = {'wiki': 'Wiki', 'development': 'Development', 'refactoring': 'Refactoring', 'testing': 'Testing'}
        for page, title in self.pages.items():
            container = None
            if page.parts[0] == 'docs':
                for index in range(1, len(page.parts) - 1):
                    group = page.parts[1:index + 1]
                    if group not in groups:
                        caption = self.translate(captions[group[-1]]) if len(group) == 1 and group[-1] in captions else group[-1]
                        groups[group] = QTreeWidgetItem(container or self.tree, [caption])
                    container = groups[group]
            item = QTreeWidgetItem(container or self.tree, [title])
            item.setToolTip(0, f'{title}\n{page.as_posix()}')
            item.setData(0, _ITEM_PATH, page.as_posix())
            self.items[page] = item
        self.tree.expandAll()
        self.tree.currentItemChanged.connect(self._select_page)
        self.reader = _MarkdownView(documentation, splitter)
        self.reader.anchorClicked.connect(self._follow_link)
        splitter.addWidget(self.tree)
        splitter.addWidget(self.reader)
        splitter.setSizes([300, 840])
        panels.addWidget(splitter, 1)
        self.set_theme(mode)

    def set_theme(self, mode: str) -> None:
        self.colors = colors = _READING_COLORS[mode]
        gradient = f'qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 {colors.paper},stop:1 {colors.shade})'
        self.header.setStyleSheet(
            f'QFrame#projectDocumentationHeader{{background:{colors.paper};border:1px solid {colors.edge};border-radius:8px;}}'
            f'QLabel#projectDocumentationTitle{{background:transparent;color:{colors.heading};font-weight:700;}}'
            f'QLabel#projectDocumentationPath{{background:transparent;color:{colors.muted};}}'
        )
        self.reader.setStyleSheet(
            f'QTextBrowser{{background:{gradient};color:{colors.text};border:1px solid {colors.edge};border-radius:9px;}}'
            'QTextBrowser > QWidget#qt_scrollarea_viewport{background:transparent;}'
        )
        self.tree.setStyleSheet(
            f'QTreeWidget{{background:{colors.paper};color:{colors.text};border:1px solid {colors.edge};'
            'border-radius:9px;outline:0;}'
            'QTreeWidget > QWidget#qt_scrollarea_viewport{background:transparent;}'
            'QTreeWidget::item{padding:3px 6px;}'
            f'QTreeWidget::item:hover{{background:{colors.inset};}}'
            f'QTreeWidget::item:selected{{background:{colors.table_header};color:{colors.heading};}}'
        )
        if self.current_page is not None:
            scroll = self.reader.verticalScrollBar()
            position = scroll.value()
            self.reader.style_page(colors)
            scroll.setValue(position)

    def _select_page(self, item, _previous):
        if item is not None and (path := item.data(0, _ITEM_PATH)):
            self.open_page(Path(path))

    def _translate_page(self):
        preferred = self.preferred_language or getattr(self.parent(), "_language_code", "en")
        dialog = DocumentTranslationDialog(self, preferred)
        dialog.setWindowOpacity(self.windowOpacity())
        if dialog.exec() == AnimatedDialog.DialogCode.Accepted:
            self.preferred_language = dialog.target.currentData()
            self._switch_language(self.preferred_language)
        dialog.deleteLater()

    def _switch_language(self, language):
        if self.current_language == language:
            return
        bar = self.reader.verticalScrollBar()
        fraction = bar.value() / max(1, bar.maximum())
        self.open_page(self.current_page, language=language)
        bar.setValue(round(fraction * bar.maximum()))

    def open_page(self, page: Path, fragment: str = '', *, language: str = '') -> None:
        visit = _Visit(page, fragment, language)
        if self.history_index >= 0:
            current = self.history[self.history_index]
            if (current.page, current.fragment, current.language) == (page, fragment, language):
                return
        try:
            self._save_scroll()
            self._display(visit)
        except (OSError, ValueError) as error:
            AnimatedMessageBox.warning(self, self.translate('Project documentation'), str(error))
            return
        self.history[self.history_index + 1:] = [visit]
        self.history_index += 1
        self._update_history_buttons()

    def _save_scroll(self):
        if self.history_index >= 0:
            self.history[self.history_index].scroll = self.reader.verticalScrollBar().value()

    def _move_history(self, step: int):
        position = self.history_index + step
        if 0 <= position < len(self.history):
            try:
                self._save_scroll()
                self._display(self.history[position])
            except (OSError, ValueError) as error:
                AnimatedMessageBox.warning(self, self.translate('Project documentation'), str(error))
                return
            self.history_index = position
            self._update_history_buttons()

    def _update_history_buttons(self):
        self.back.setEnabled(self.history_index > 0)
        self.forward.setEnabled(self.history_index + 1 < len(self.history))

    def _display(self, visit: _Visit):
        page, fragment, scroll = visit.page, visit.fragment, visit.scroll
        translation = self.translations.get((page, visit.language))
        source = translation.source if translation else page
        if page != self.current_page or visit.language != self.current_language:
            markdown = translation.markdown if translation else self.documentation.read(source)
            path = self.documentation.file(source)
            document = self.reader.document()
            document.setBaseUrl(QUrl.fromLocalFile(str(path)))
            self.reader.setMarkdown(markdown)
            original_anchors = ()
            if translation and translation.replacements:
                original_anchors = tuple(_heading_anchors(document))
                translation.apply(document)
            self.reader.style_page(self.colors)
            self.anchors = _heading_anchors(document)
            if original_anchors:
                # Keep links to the original Markdown headings working after translating their captions.
                self.anchors.update(zip(original_anchors, list(self.anchors.values())))
            self.current_page = page
            self.current_language = visit.language
            self.original_button.setVisible(bool(translation))
            self.translate_button.setEnabled(True)
            title = self.pages[source]
            if translation:
                first = document.firstBlock()
                if first.blockFormat().headingLevel():
                    title = first.text()
                title = f'{title} · {translation.language}'
            self.page_title.setText(title)
            with QSignalBlocker(self.tree):
                item = self.items[page]
                self.tree.setCurrentItem(item)
                self.tree.scrollToItem(item)
        location = source.as_posix()
        if fragment:
            location += '#' + fragment
        self.location.setText(location)
        bar = self.reader.verticalScrollBar()
        if scroll is not None:
            bar.setValue(scroll)
        elif fragment in self.anchors:
            cursor = QTextCursor(self.reader.document())
            cursor.setPosition(self.anchors[fragment])
            self.reader.setTextCursor(cursor)
            bar.setValue(bar.value() + self.reader.cursorRect().top())
        else:
            bar.setValue(0)

    def _follow_link(self, target: QUrl):
        if self.current_page is None:
            return
        url = self.reader.document().baseUrl().resolved(target)
        fragment = url.fragment()
        if url.isLocalFile():
            try:
                page = Path(url.toLocalFile()).resolve().relative_to(self.documentation.root)
            except (OSError, ValueError):
                return
            if page in self.pages:
                version = self.translations.get((self.current_page, self.current_language))
                if version and page == version.source and fragment:
                    self.open_page(self.current_page, fragment, language=self.current_language)
                else:
                    self.open_page(page, fragment)
                return
            # Repository links to scripts and other source files still have a destination in extracted packages.
            url = QUrl(REPOSITORY_FILES).resolved(QUrl(page.as_posix()))
            url.setFragment(fragment)
        if url.scheme() in ('https', 'http', 'mailto'):
            QDesktopServices.openUrl(url)
