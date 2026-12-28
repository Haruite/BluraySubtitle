"""Match subtitle and MKV rows to the same ordered chapter windows as disc Remux."""
from collections import Counter
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QTableWidgetItem

from src.bdmv.chapter import PTS_HZ
from src.core import EPISODE_LABELS
from src.core.episode_files import episode_id
from src.exports.utils import get_time_str
from src.runtime.matching_files import Episode


@dataclass(frozen=True)
class MainOutput:
    """One checked disc output and its original table position."""
    row: int
    configuration: dict[str, int | str]
    name: str
    subtitle: str
    language: str


def episode_numbers(gui, rows):
    """Keep movies and verified inserts out of numbered episode matching."""
    numbers = []
    for index, entry in enumerate(rows, 1):
        table = gui.table1.playlists(entry['bdmv_index'] - 1)
        titles = table.menu_titles.get(Path(entry['selected_mpls']).name, ())
        caption = next((t for t in titles if t.start in (0, entry['chapter_index'])
                        and (t.output_ordinal or t.unnumbered_insert)), None)
        if entry.get('movie') or (caption and caption.unnumbered_insert):
            numbers.append(None)
        else:
            numbers.append((episode_id(caption.output_ordinal) if caption else None) or index)
    return numbers


def set_file_time(gui, row, start, end):
    table = gui.table2
    source = table.item(row, EPISODE_LABELS.index('bdmv_index'))
    source.setData(Qt.ItemDataRole.UserRole + 1, (start, end))
    offset = get_time_str(start / PTS_HZ) if start else '0'
    table.setItem(row, EPISODE_LABELS.index('offset'), QTableWidgetItem(offset))
    table.setItem(row, EPISODE_LABELS.index('ep_duration'), QTableWidgetItem(get_time_str((end - start) / PTS_HZ)))


def read_episodes(gui):
    """Read only the visible disc ranges. Several files can share one range."""
    table = gui.table2
    episodes = []
    for row in range(table.rowCount()):
        source = table.item(row, EPISODE_LABELS.index('bdmv_index'))
        path = source.data(Qt.ItemDataRole.UserRole)
        timeline = gui._loaded_playlist(path + '.mpls').chapter.timeline
        first = table.cellWidget(row, EPISODE_LABELS.index('start_at_chapter')).currentData()
        after = table.cellWidget(row, EPISODE_LABELS.index('end_at_chapter')).currentData()
        window = source.data(Qt.ItemDataRole.UserRole + 1)
        number = table.item(row, EPISODE_LABELS.index('episode')).text().strip()
        disc = int(source.text())
        episodes.append(Episode(path, source.ordinal, episode_id(number),
                                disc, first, after, timeline, window, gui._is_movie_mode(disc),
                                unnumbered_insert=source.unnumbered_insert and not number))
    return episodes


def bind_disc_files(gui, configuration=None):
    """Build the complete Remux episode table independently of the files dropped below it."""
    table = gui.table2
    if table.property('columnKeys') != EPISODE_LABELS:
        return
    panel = gui.match_panels[gui.get_selected_function_id()]
    if configuration is None:
        configuration = gui._disc_episode_configuration()
    rows = list(configuration.values())
    keys = EPISODE_LABELS

    def change(index, reason, first, after):
        entry = rows[index]
        path = entry['selected_mpls']
        if entry.get('movie'):
            info = gui.table1.playlists(entry['bdmv_index'] - 1)
            info.movie_ranges[path] = (first, after)
            updated = dict(configuration)
            updated[index] = dict(entry, chapter_index=first, start_at_chapter=first, end_at_chapter=after)
        else:
            if reason == 'start' and first > entry['start_at_chapter']:
                gui._set_segment_states_for_range(path, entry['start_at_chapter'], first - 1, False)
            updated = gui._disc_episode_configuration(gui._collect_config_inputs(), rebuild=set(), edit=(reason, index))
        bind_disc_files(gui, updated)

    ordinals = Counter()
    numbers = episode_numbers(gui, rows)
    with QSignalBlocker(table):
        table.setRowCount(0)
        table.setRowCount(len(rows))
        for row, entry in enumerate(rows):
            path = entry['selected_mpls']
            playlist = gui._loaded_playlist(path + '.mpls')
            first, after = entry['start_at_chapter'], entry['end_at_chapter']
            info = QTableWidgetItem(str(entry['bdmv_index']))
            info.setData(Qt.ItemDataRole.UserRole, path)
            info.setToolTip(path + '.mpls')
            info.ordinal = ordinals[path]
            info.unnumbered_insert = numbers[row] is None and not entry.get('movie')
            ordinals[path] += 1
            table.setItem(row, keys.index('bdmv_index'), info)
            default = row + 1 if entry.get('movie') else numbers[row] or ''
            number = panel.number_edits.get((path, info.ordinal), default)
            table.setItem(row, keys.index('episode'), QTableWidgetItem(str(number)), editable=True)
            gui._set_output_chapter_widgets(row, keys, playlist.chapter, first, after,
                                            range_changed=partial(change, row))
            gui._set_output_time(row, keys, playlist.chapter, first, after)
        gui._sync_end_chapter_min_constraints(keys)
        gui._apply_start_chapter_constraints(keys)
    table.setColumnHidden(keys.index('adjust_time'), not rows)
    gui._resize_table_columns_for_language(table)
    table.height_handle.fit_height()
    panel.rematch()
