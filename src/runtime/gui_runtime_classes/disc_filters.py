"""Controls for automatic SP and Blu-ray track selection."""
from functools import lru_cache

import pycountry
from PyQt6.QtCore import Qt, QStringListModel
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QListView, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget,
)

from src.core.disc_options import CATEGORIES, PLAYER_FIELDS, DiscSelection, PlayerPreferences, language_code
from .custom_table_widget import StyledComboBox
from .spin_box import StyledDoubleSpinBox


@lru_cache(maxsize=1)
def _languages():
    return sorted((lang.name, lang.alpha_3, getattr(lang, 'alpha_2', '')) for lang in pycountry.languages)


class LanguageList(QWidget):
    """Use ISO codes as data, including when the labels are translated."""
    def __init__(self, t, model, labels, by_name):
        super().__init__()
        self.labels = labels
        self.by_name = by_name
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.every = QCheckBox(t("All languages"), self)
        layout.addWidget(self.every)
        self.selection = QListWidget(self)
        self.selection.setFlow(QListView.Flow.LeftToRight)
        self.selection.setWrapping(True)
        self.selection.setResizeMode(QListView.ResizeMode.Adjust)
        self.selection.setSpacing(3)
        self.selection.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.selection.setFixedHeight(self.fontMetrics().height() * 4 + 8)
        layout.addWidget(self.selection)
        self.search = StyledComboBox(self)
        self.search.setEditable(True)
        self.search.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        # Single-line entries share a height. Laying out the entire ISO catalogue on each tab change is costly.
        self.search.view().setUniformItemSizes(True)
        self.search.setModel(model)
        self.search.setCurrentIndex(-1)
        self.search.lineEdit().setPlaceholderText(t("Search by language or ISO code"))
        self.search.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.search.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.search.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        add = QPushButton(t("Add"), self)
        remove = QPushButton(t("Remove"), self)
        row = QHBoxLayout()
        row.addWidget(self.search, 1)
        row.addWidget(add)
        row.addWidget(remove)
        layout.addLayout(row)
        self.add = add
        self.remove = remove
        add.clicked.connect(self._add_language)
        remove.clicked.connect(self._remove_languages)
        self.every.toggled.connect(self._update)
        self.selection.itemSelectionChanged.connect(self._update)
        self.search.currentTextChanged.connect(self._update)
        self._update()

    def _candidate(self):
        text = self.search.currentText().strip()
        if not text:
            return ''
        code = text.split(' · ', 1)[0].lower()
        if code in self.labels:
            return code
        if len(code) in (2, 3) and code.isascii():
            if result := language_code(code):
                return result
        if text.casefold() in self.by_name:
            return self.by_name[text.casefold()]
        matches = self.search.model().match(self.search.model().index(0, 0), Qt.ItemDataRole.DisplayRole,
                                             text, 2, Qt.MatchFlag.MatchContains)
        return matches[0].data().split(' · ', 1)[0] if len(matches) == 1 else ''

    def _update(self):
        enabled = not self.every.isChecked()
        self.selection.setEnabled(enabled)
        self.search.setEnabled(enabled)
        code = self._candidate()
        self.add.setEnabled(enabled and bool(code) and code not in self.codes())
        self.remove.setEnabled(enabled and bool(self.selection.selectedItems()))

    def _insert(self, code):
        item = QListWidgetItem(self.labels.get(code, code))
        item.setData(Qt.ItemDataRole.UserRole, code)
        self.selection.addItem(item)

    def _add_language(self):
        code = self._candidate()
        if code and code not in self.codes():
            self._insert(code)
            self.search.setCurrentIndex(-1)
            self.search.clearEditText()
            self._update()

    def _remove_languages(self):
        for item in self.selection.selectedItems():
            self.selection.takeItem(self.selection.row(item))
        self._update()

    def restore(self, codes, every):
        self.selection.clear()
        for code in codes:
            self._insert(code)
        self.every.setChecked(every)
        self.search.setCurrentIndex(-1)
        self.search.clearEditText()
        self._update()

    def codes(self):
        return tuple(self.selection.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.selection.count()))


class NavigationSettings(QWidget):
    """PSR preferences only apply while reading a new disc."""

    def __init__(self, t, common):
        super().__init__()
        layout = QVBoxLayout(self)
        group = QGroupBox(t("Simulated player preferences"))
        form = QFormLayout(group)
        layout.addWidget(group)
        self.fields = {}
        languages = [(code, common.get(code, name)) for name, code, short in _languages() if short or code in common]
        languages.sort(key=lambda item: item[0] not in common)
        countries = sorted((c.alpha_2, c.name) for c in pycountry.countries)
        for key, label in PLAYER_FIELDS:
            choices = {"region": [(code, "") for code in "ABC"], "country": countries}.get(key, languages)
            combo = StyledComboBox(self)
            combo.view().setUniformItemSizes(True)
            combo.addItem(t("Unspecified"), "")
            for code, name in choices:
                combo.addItem(f"{code} · {name}" if name else code, code)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(22)
            form.addRow(t(label), combo)
            self.fields[key] = combo
        hint = QLabel(t("Reload the disc to apply these preferences. Menu language also prefers a matching picture "
                        "version when the disc identifies one. Audio and subtitle filters are independent."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch()

    def restore(self, options):
        for key, combo in self.fields.items():
            code = getattr(options, key)
            if combo.findData(code) < 0:
                combo.addItem(code, code)
            combo.setCurrentIndex(combo.findData(code))

    def selected(self):
        return PlayerPreferences(**{key: combo.currentData() for key, combo in self.fields.items()})


class DiscFilters:
    def __init__(self, tabs, t, keep_sp):
        self.t = t
        self.checks = {}
        self.groups = {}
        self.languages = {}
        self.best = {}
        sp = QWidget()
        layout = QVBoxLayout(sp)
        layout.addWidget(keep_sp)
        self.recognize_content = QCheckBox(t("Recognize bonus content"), sp)
        self.recognize_content.setToolTip(t(
            "Sample short clips for notices, black screens and still titles. Turn off for faster loading. "
            "Menu labels, track selection and still image export remain available."
        ))
        layout.addWidget(self.recognize_content)
        categories = self._choices('sp_categories', t('SP categories'), 3)
        keep_sp.toggled.connect(categories.setEnabled)
        categories.setEnabled(keep_sp.isChecked())
        layout.addWidget(categories)
        self.minimum = StyledDoubleSpinBox(sp)
        self.minimum.setRange(0, 86400)
        self.minimum.setDecimals(2)
        self.minimum.setSuffix(' s')
        duration = QFormLayout()
        duration.addRow(t("Minimum duration for unclassified clips"), self.minimum)
        layout.addLayout(duration)
        def enable_duration():
            self.minimum.setEnabled(keep_sp.isChecked() and self.checks['sp_categories']['unknown'].isChecked())
        keep_sp.toggled.connect(enable_duration)
        self.checks['sp_categories']['unknown'].toggled.connect(enable_duration)
        self._hint(layout, t("Recognized items follow their category regardless of duration. "
                             "Matching commentary tracks are added to checked movies or episodes."))
        layout.addStretch()
        tabs.addTab(sp, t("Bonus features (SP)"))

        # Share the completion catalogue between audio and subtitles.
        common = {'zho': t("Chinese"), 'eng': t("English"), 'jpn': t("Japanese"), 'kor': t("Korean"),
                  'fra': t("French"), 'deu': t("German"), 'spa': t("Spanish"), 'ita': t("Italian"),
                  'rus': t("Russian"), 'und': t("Undetermined")}
        labels = {}
        by_name = {}
        entries = []
        for name, code, short in _languages():
            if code in ('cmn', 'yue', 'nan', 'chs', 'cht'):
                continue
            label = f"{code} · {common.get(code, name)}"
            labels[code] = label
            by_name[name.casefold()] = code
            if code in common:
                by_name[common[code].casefold()] = code
            entries.append(label + (f" ({name})" if code in common and name != common[code] else "")
                           + (f" · {short}" if short else ""))
        entries.sort(key=lambda entry: entry[:3] not in common)
        catalogue = QStringListModel(entries, tabs)
        self.player = NavigationSettings(t, common)
        tabs.insertTab(1, self.player, t("Disc navigation"))
        for kind, caption in (('audio', t('Audio tracks')), ('subtitle', t('Subtitle tracks'))):
            page = QWidget()
            layout = QVBoxLayout(page)
            group = QGroupBox(t('Keep matching audio') if kind == 'audio' else t('Keep matching subtitles'))
            self.groups[kind] = group
            group.setCheckable(True)
            box = QVBoxLayout(group)
            languages = LanguageList(t, catalogue, labels, by_name)
            self.languages[kind] = languages
            box.addWidget(languages)
            if kind == 'audio':
                self.primary = QCheckBox(t("Also keep the first main audio language"))
                box.addWidget(self.primary)
            best = QCheckBox(t("Keep only the highest-ranked track per language"))
            self.best[kind] = best
            box.addWidget(best)
            box.addWidget(self._choices(kind + '_roles', t('Track purpose'), 3))
            box.addWidget(self._choices(kind + '_formats', t('Track format'), 4))
            if kind == 'audio':
                box.addWidget(self._choices('audio_layouts', t('Channel layout'), 4))
                self._hint(box, t("Ranking favors the main soundtrack, then lossless and immersive audio, "
                                  "channel count, bit depth, sample rate and bitrate."))
            else:
                self._hint(box, t("Ranking favors regular subtitles, then hearing-impaired subtitles. "
                                  "Unmarked subtitles are treated as regular."))
            layout.addWidget(group)
            layout.addStretch()
            tabs.addTab(page, caption)

    @staticmethod
    def _hint(layout, text):
        hint = QLabel(text)
        hint.setWordWrap(True)
        layout.addWidget(hint)

    def _choices(self, key, label, columns):
        group = QGroupBox(label)
        grid = QGridLayout(group)
        self.checks[key] = {}
        for i, (code, text) in enumerate(CATEGORIES[key].items()):
            checkbox = QCheckBox(self.t(text))
            self.checks[key][code] = checkbox
            grid.addWidget(checkbox, i // columns, i % columns)
        return group

    def restore(self, options):
        self.recognize_content.setChecked(options.recognize_sp_content)
        self.minimum.setValue(options.minimum_seconds)
        self.primary.setChecked(options.primary_audio_language)
        for key, checks in self.checks.items():
            for code, widget in checks.items():
                widget.setChecked(code in getattr(options, key))
        for kind, picker in self.languages.items():
            self.groups[kind].setChecked(getattr(options, kind + '_enabled'))
            self.best[kind].setChecked(getattr(options, 'best_' + kind))
            picker.restore(getattr(options, kind + '_languages'), getattr(options, 'all_' + kind + '_languages'))

    def selected(self):
        values = {key: tuple(code for code, box in checks.items() if box.isChecked())
                  for key, checks in self.checks.items()}
        for kind, picker in self.languages.items():
            values[kind + '_enabled'] = self.groups[kind].isChecked()
            values[kind + '_languages'] = picker.codes()
            values['all_' + kind + '_languages'] = picker.every.isChecked()
            values['best_' + kind] = self.best[kind].isChecked()
        return DiscSelection(recognize_sp_content=self.recognize_content.isChecked(),
                             minimum_seconds=self.minimum.value(), primary_audio_language=self.primary.isChecked(),
                             **values)
