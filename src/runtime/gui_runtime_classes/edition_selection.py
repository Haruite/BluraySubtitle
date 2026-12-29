"""Choose alternative video playlists for the actual checked movie and episode windows."""

from dataclasses import dataclass, replace
from pathlib import Path
import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QDialogButtonBox, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from src.bdmv.audio_roles import episode_commentary_window
from src.bdmv.chapter import PTS_HZ
from src.bdmv.mpls import parameter_boundaries
from src.core.settings import MPLS_INFO_LABELS
from src.runtime.disc_editions import (
    DiscEditions, Version, aligned_episode, common_windows, episode_track_windows, match_tracks, reserve_segments, segment_paths, windows,
)
from src.runtime.sp import media_track_key
from src.runtime.stream_naming import selected_streams
from .widget_animations import AnimatedDialog


@dataclass(frozen=True)
class Choice:
    main: Version
    alternate: Version
    shared: tuple
    checked: bool


def enabled(gui):
    page = gui.get_selected_function_id()
    return gui.video_container_combo.currentData() == 'editions' and (
        (page == 3 and not gui.demux_radio.isChecked() and not gui.mux_files_radio.isChecked())
        or (page == 4 and gui._encode_input_mode == 'bdmv'))


def _identity(version):
    return version.path, version.start, version.end


def _buttons(info):
    for row in range(info.rowCount()):
        item = info.item(row, 0)
        button = info.cellWidget(row, MPLS_INFO_LABELS.index('main'))
        if item and button:
            yield os.path.normpath(item.data(Qt.ItemDataRole.UserRole)), button


def _version(info, path, start, end, threshold=None):
    note = info.playlist_notes[Path(path).name]
    name = 'MPLS ' + Path(path).stem
    if note.picture_language:
        name += ' · ' + note.picture_language.upper()
    elif note.variant and note.variant.alternate == Path(path).stem:
        name += ' · NC'
    elif threshold is not None:
        titles = {t.heading for t in note.titles if not t.start and t.heading and t.can_name(threshold)}
        if len(titles) == 1:
            name += ' · ' + titles.pop()
    return Version(path, start, end, name)


def _main_rows(gui, *, include_unchecked=False):
    labels = gui.table2.property('columnKeys') or ()
    if 'm2ts_file_detail' not in labels:
        return
    for row in range(gui.table2.rowCount()):
        volume = gui.table2.item(row, labels.index('bdmv_index'))
        detail = gui.table2.item(row, labels.index('m2ts_file_detail'))
        check = gui.table2.item(row, labels.index('select'))
        if not (volume and detail and check):
            continue
        if not include_unchecked and check.checkState() != Qt.CheckState.Checked:
            continue
        path = volume.data(Qt.ItemDataRole.UserRole) + '.mpls'
        window = detail.data(Qt.ItemDataRole.UserRole)
        if window:
            yield row, int(volume.text()), path, *window


def _same_episode(first, second, shared, start, other_start):
    # A shared intro or ending from another episode must not create an edition.
    for i, j, _ in shared:
        a, b = first.items[i], second.items[j]
        if abs((a.start - start - a.source_in) - (b.start - other_start - b.source_in)) <= PTS_HZ / 12:
            return True
    return False


def choices(gui):
    """Use only the loaded inventory. Never infer a version from a similar duration or a title."""
    result = {}
    claimed = set()
    rows = list(_main_rows(gui))
    # Do not group independently selected episodes just because their OP or ED uses a common clip.
    selected = {path for _, _, path, _, _ in rows}
    for _, disc, path, start, end in rows:
        if path in claimed:
            continue
        info = gui.table1.playlists(disc - 1)
        chapter = info.playlist_notes[Path(path).name].chapter
        first = chapter.timeline
        base = windows(first, start, end)
        current = getattr(info, 'edition_groups', {}).get((path, start, end))
        if chapter.angle_count > 1:
            saved = {v.angle: v for v in (current.main, *current.others)} if current else {}
            def angle_version(number):
                return saved.get(number) or Version(
                    path, start, end, gui.t('Angle {number}').format(number=number), number)

            main = angle_version(chapter.angle)
            seen = {tuple(w[:3] for w in base)}
            for number in range(1, chapter.angle_count + 1):
                alt = windows(chapter.for_angle(number).timeline, start, end)
                signature = tuple(w[:3] for w in alt)
                if signature not in seen:
                    seen.add(signature)
                    result.setdefault(disc, []).append(Choice(
                        main, angle_version(number), common_windows(base, alt), number in saved))
            continue
        main = current.main if current else _version(info, path, start, end)
        seen = {tuple(w[:3] for w in base)}
        movie = gui._is_movie_mode(disc)
        available = []
        for other, button in _buttons(info):
            if other == path or other in claimed or (
                    not movie and other in selected and start == 0 and end == first.duration):
                continue
            note = info.playlist_notes[Path(other).name]
            if note.chapter.angle_count != 1 or note.menu or note.random_menu:
                continue
            second = note.chapter.timeline
            switch = info.episode_variant
            if (not movie and switch and (start, end) == switch.window and note.variant_selection is None
                    and {Path(path).stem, Path(other).stem} == {switch.regular, switch.alternate}):
                other_version = _version(info, other, start, end)
                if episode_track_windows(main, first, other_version, second):
                    saved = next((v for v in current.others if v.path == other), None) if current else None
                    available.append((tuple(w[:3] for w in windows(second, start, end)),
                                      Choice(main, saved or other_version, (), bool(saved or button.isChecked()))))
                continue
            lo, hi = second.chapter_range(*info.movie_ranges[other[:-5]]) if movie else (0, second.duration)
            if hi <= lo or abs(hi - lo - (end - start)) > (end - start) * (0.25 if movie else 0.1):
                continue
            alt = windows(second, lo, hi)
            key = tuple(w[:3] for w in alt)
            if key in seen:
                continue
            shared = common_windows(base, alt)
            overlap = sum(n for _, _, n in shared)
            if not (0 < overlap < hi - lo) or not any(
                    not any(c == clip and x <= a and b <= y for c, x, y, _ in base) for clip, a, b, _ in alt):
                continue
            if not movie:
                if not _same_episode(first, second, shared, start, lo):
                    continue
                unrelated = (gui._loaded_playlist(p).chapter.timeline for _, d, p, a, b in rows
                             if d == disc and p not in (path, other))
                if any(sum(n for _, _, n in common_windows(windows(t, 0, t.duration), alt)) >= overlap
                       for t in unrelated):
                    continue
            previous = next((v for v in current.others if v.path == other), None) if current else None
            alternate = previous or _version(info, other, lo, hi, gui.table1.ocr_threshold)
            available.append((key, Choice(main, alternate, shared, bool(previous or button.isChecked()))))
        for key, choice in sorted(available, key=lambda pair: not pair[1].checked):
            if key in seen:
                continue
            seen.add(key)
            claimed.add(choice.alternate.path)
            result.setdefault(disc, []).append(choice)
    return result


def _release(gui, info):
    for _, button in _buttons(info):
        if button.property('editionMember'):
            button.setChecked(bool(button.property('wasMain')))
            button.setEnabled(True)
            button.setProperty('editionMember', False)
            button.setToolTip(button.accessibleName())
    for key, (original, limited, previous) in getattr(info, 'edition_tracks', {}).items():
        if gui._track_selection_config.get(key) == limited:
            gui._track_selection_config[key] = original
        if gui._manual_main_tracks.get(key) is limited:
            if previous is None:
                gui._manual_main_tracks.pop(key, None)
            else:
                gui._manual_main_tracks[key] = previous
    info.edition_groups = {}
    info.edition_tracks = {}


def release_groups(gui, path=None):
    changed = False
    for index in range(gui.table1.rowCount()):
        info = gui.table1.playlists(index)
        groups = getattr(info, 'edition_groups', {})
        if groups and (path is None or any(g.main.path == path for g in groups.values())):
            _release(gui, info)
            changed = True
    return changed


def _track_windows(gui, pick):
    return pick.shared or episode_track_windows(
        pick.main, gui._loaded_playlist(pick.main.path).chapter.timeline,
        pick.alternate, gui._loaded_playlist(pick.alternate.path).chapter.timeline)


def _common_selection(gui, chosen, *, reviewing=False):
    removed = {}
    saved = {k: before for i in range(gui.table1.rowCount())
             for k, (before, current, _) in getattr(gui.table1.playlists(i), 'edition_tracks', {}).items()
             if reviewing and gui._track_selection_config.get(k) == current}
    for pick in chosen:
        if pick.main.path == pick.alternate.path:
            continue
        key = media_track_key('main', pick.main.path)
        slots = gui._streams_for_track_config_key(key)
        selected = {i for ids in saved.get(key, gui._track_selection_config.get(key, {})).values() for i in ids}
        others = gui._loaded_playlist(pick.alternate.path).tracks
        for slot, match in zip(slots, match_tracks(slots, others, _track_windows(gui, pick)), strict=True):
            if slot['index'] not in selected:
                continue
            if match and not slot.get('_whole_main_alternate_track'):
                continue
            if not reviewing:
                raise ValueError(gui.t('Track {track} is not shared with {name}. Select common tracks.').format(
                    track=slot['pid'], name=pick.alternate.name))
            if slot['codec_type'] == 'video':
                raise ValueError(gui.t('No common video track for {name}.').format(name=pick.alternate.name))
            removed.setdefault(key, {})[slot['index']] = (
                f"{Path(pick.main.path).name} · {slot['pid']} · {slot['codec_name']} · {slot.get('language', '')}")
    return removed


def track_owner(gui, path):
    for index in range(gui.table1.rowCount()):
        info = gui.table1.playlists(index)
        for group in getattr(info, 'edition_groups', {}).values():
            if any(path == v.path for v in group.others):
                return group.main.path
    return path


def _refresh_main_rows(gui, before):
    if gui.get_selected_mpls_no_ext() == before:
        return
    gui._refresh_track_selection_config_for_selected_main()
    inputs = gui._collect_config_inputs()
    existing = set(inputs['row_mpls'].values())
    rebuild = {path for _, path in inputs['selected_mpls'] if path not in existing}
    gui.on_configuration(gui._disc_episode_configuration(inputs, rebuild=rebuild), update_sp_table=False)


def _prefer_link(gui, path):
    # mpv can skip the first HEVC access unit on an in-file seek when a Profile 7
    # enhancement layer is exposed as a dependent video stream.
    if gui.get_selected_function_id() != 3 or not gui.mux_dolby_vision_checkbox.isChecked():
        return False
    key = media_track_key('main', path)
    selected = gui._track_selection_config.get(key, {}).get('video', ())
    layers = gui._available_track_selection_config.get(key, {}).get('enhancement', ())
    return any(layer in selected for layer in layers)


def apply_choices(gui, chosen, linked, *, automatic=False):
    before = gui.get_selected_mpls_no_ext()
    removed = _common_selection(gui, (entry for batch in chosen.values() for entry in batch), reviewing=True)
    if removed and not automatic and not gui._show_task_summary(
            gui.t('Tracks unavailable in other editions'),
            '\n'.join(label for tracks in removed.values() for label in tracks.values()),
            hint=gui.t('These tracks will be unchecked for the main playlist. All editions use its remaining tracks.'),
            confirm=gui.t('Use common tracks')):
        return False
    release_groups(gui)
    for disc, batch in chosen.items():
        info = gui.table1.playlists(disc - 1)
        info.edition_groups = {}
        info.edition_tracks = {}
        info.auto_link = linked is None
        buttons = dict(_buttons(info))
        for pick in batch:
            main, other = pick.main, pick.alternate
            group = info.edition_groups.get(_identity(main))
            if group is None:
                group = DiscEditions(main, (), _prefer_link(gui, main.path) if linked is None else linked)
            info.edition_groups[_identity(main)] = replace(group, others=(*group.others, other))
            if other.path == main.path:
                continue
            button = buttons[other.path]
            button.setProperty('wasMain', button.isChecked())
            button.setProperty('editionMember', True)
            button.setChecked(True)
            button.setEnabled(False)
            button.setToolTip(gui.t('Included in {name}. Change it in Editions.').format(name=main.name))
            key = media_track_key('main', main.path)
            if key in removed and key not in info.edition_tracks:
                # Explicit user selections survive an automatic regroup. Capture will
                # flag incompatible tracks until the user accepts a common set.
                if automatic and (key in gui._manual_main_tracks or gui.select_all_tracks_checkbox.isChecked()):
                    continue
                original = gui._track_selection_config[key]
                limited = {kind: [i for i in ids if i not in removed[key]] for kind, ids in original.items()}
                info.edition_tracks[key] = original, limited, gui._manual_main_tracks.get(key)
                gui._manual_main_tracks[key] = limited
                gui._track_selection_config[key] = limited
        info.edition_excluded = {k: tuple(removed[k].values()) for k in removed if k in info.edition_tracks}
    _refresh_main_rows(gui, before)
    if automatic and removed:
        gui._show_bottom_message(gui.t('Some tracks are unavailable across editions. Review the main filename or Editions.'))
    if not automatic:
        gui._recompute_sp_output_names()
    return True


def synchronize(gui):
    """Apply the shared container choice once per loaded task. Keep manual overrides until it changes."""
    active = enabled(gui)
    if active == getattr(gui.table1, 'editions_active', False):
        if active:
            for index in range(gui.table1.rowCount()):
                info = gui.table1.playlists(index)
                if getattr(info, 'auto_link', False):
                    for key, group in info.edition_groups.items():
                        linked = _prefer_link(gui, group.main.path)
                        if linked != group.linked:
                            info.edition_groups[key] = replace(group, linked=linked)
        return
    if not active:
        gui.table1.editions_active = False
        before = gui.get_selected_mpls_no_ext()
        if release_groups(gui):
            _refresh_main_rows(gui, before)
        return
    if not gui.table2.rowCount() or not gui._bdmv_inventory:
        return
    gui.table1.editions_active = True
    chosen = {}
    for disc, batch in choices(gui).items():
        for option in batch:
            main, other = option.main, option.alternate
            shared = sum(n for _, _, n in option.shared)
            # Ignore incidental reuse, e.g. a logo or the same opening on different episodes.
            if main.path != other.path:
                length = min(main.end - main.start, other.end - other.start)
                if shared and (shared >= length or shared * (2 if gui._is_movie_mode(disc) else 3) < length):
                    continue
                slots = gui._loaded_playlist(main.path).tracks
                video = [s for s in slots if s.get('_mpls_bucket') == 'PrimaryVideoStreamEntries']
                evidence = _track_windows(gui, option)
                if not video or not all(match_tracks(video, gui._loaded_playlist(other.path).tracks, evidence)):
                    continue
            chosen.setdefault(disc, []).append(option)
    if chosen:
        apply_choices(gui, chosen, None, automatic=True)


def reserve_parameter_outputs(gui, request, entries, occupied):
    """Catch companion collisions across the batch using the already scanned playlists."""
    from src.runtime.remux import RemuxRequest, disc_output_name

    if isinstance(request, RemuxRequest):
        rows = ((config, os.path.join(request.output_folder, disc_output_name(name, i)))
                for i, (config, name) in enumerate(zip(request.configuration.values(), request.episode_output_names), 1))
    else:
        rows = ((r.configuration, r.output_path) for r in request.main_rows)
    cuts = {}
    ranges = {}
    changed = {}

    def inspect(output, key, start, end, tracks=None):
        if key not in changed:
            streams = gui._streams_for_track_config_key(key) if tracks is None else tracks
            candidates = [s for s in streams if s.get('_mpls_incompatible_fields')]
            changed[key] = selected_streams(candidates, request.track_selection_config.get(key, {}))
        for slot in changed[key]:
            playlist = gui._loaded_playlist(slot['_mpls_source_path'])
            if not playlist:
                continue
            points = parameter_boundaries([slot], playlist.chapter.timeline, start, end)
            if points:
                cuts.setdefault(output, set()).update(point - start for point in points)

    for config, output in rows:
        path = config['selected_mpls'] + '.mpls'
        key = media_track_key('main', path)
        start, end = config['cut_start_pts'], config['cut_end_pts']
        ranges[output] = start, end
        inspect(output, key, start, end)
    for entry in entries:
        if not entry.selected or not entry.mpls_file:
            continue
        playlist = gui._loaded_playlist(os.path.join(entry.bdmv_root, 'BDMV', 'PLAYLIST', entry.mpls_file))
        if not playlist:
            continue
        output = entry.output_path(request.output_folder)
        start, end = entry.chapter_window or ranges.get(output, (0, playlist.chapter.timeline.duration))
        inspect(output, entry.track_key, start, end, playlist.tracks)
    for output, points in cuts.items():
        reserve_segments(request, output, segment_paths(output, len(points)), occupied)


def capture(gui):
    if not enabled(gui):
        if any(getattr(gui.table1.playlists(i), 'edition_groups', None) for i in range(gui.table1.rowCount())):
            raise ValueError(gui.t('Reopen this task tab to refresh its output rows after switching containers.'))
        return None
    if not gui.table2.rowCount():
        return None
    groups, present = {}, set()
    column = gui.table2.property('columnKeys').index('select')
    for row, disc, path, start, end in _main_rows(gui, include_unchecked=True):
        info = gui.table1.playlists(disc - 1)
        identity = (path, start, end)
        present.add(identity)
        group = getattr(info, 'edition_groups', {}).get(identity)
        if group and gui.table2.item(row, column).checkState() == Qt.CheckState.Checked:
            groups[row] = group
    for index in range(gui.table1.rowCount()):
        info = gui.table1.playlists(index)
        if not getattr(info, 'edition_groups', {}).keys() <= present:
            raise ValueError(gui.t('The main selection or cut changed. Review Editions before starting.'))
    selected = []
    for group in groups.values():
        main = group.main
        base = windows(gui._loaded_playlist(main.path).chapter.timeline, main.start, main.end)
        for other in group.others:
            disc = gui._loaded_playlist(other.path)
            shared = common_windows(base, windows(disc.chapter.timeline, other.start, other.end))
            selected.append(Choice(main, other, shared, True))
    _common_selection(gui, selected)
    return groups or None


def commentary_match(gui, group, match, detail, note, chosen):
    """Only carry a commentary identified on this very episode and verifiable against program PCM."""
    main = group.main
    if not note or not chosen.get('audio') or chosen.get('subtitle'):
        return None
    original = gui._loaded_playlist(main.path).chapter.timeline
    provider = gui._loaded_playlist(note.chapter.file_path)
    aligned = episode_commentary_window(original, provider.chapter.timeline, main.start, main.end)
    if not aligned or aligned[1] - aligned[0] != main.end - main.start:
        return None
    if any(v.path == main.path or not aligned_episode(main, original, v, gui._loaded_playlist(v.path).chapter.timeline)
           for v in group.others):
        return None
    key = media_track_key('main', main.path)
    selected = gui._track_selection_config.get(key, {}).get('audio', ())
    if not any(slot['codec_name'] == 'pcm_bluray' and slot['index'] in selected
               for slot in gui._streams_for_track_config_key(key)):
        return None
    pcm = {str(s['index']) for s in provider.tracks if s['codec_name'] == 'pcm_bluray'}
    if not set(chosen['audio']) <= pcm:
        return None
    return match._replace(episode_detail=detail.text().strip(), commentary_window=aligned)


def show_hint(gui, item, disc, path, interval):
    if not enabled(gui) or not interval:
        return
    info = gui.table1.playlists(disc - 1)
    group = getattr(info, 'edition_groups', {}).get((path, *interval))
    if group:
        lines = [gui.t('Default edition · {name}').format(name=group.main.name)]
        lines.extend(v.name for v in group.others)
        if group.linked:
            lines.append(str(Path(item.text()).with_suffix('.segments.mkv')))
        if _prefer_link(gui, path):
            lines.append(gui.t('Linked segments are recommended for Dolby Vision Profile 7. Some players skip frames on in-file jumps.'))
        excluded = getattr(info, 'edition_excluded', {}).get(media_track_key('main', path))
        if excluded:
            lines.extend(('', gui.t('Tracks unavailable in other editions'), *excluded))
        item.setToolTip('\n'.join(lines))
        item.container_hint = True


def select_editions(gui):
    if not enabled(gui):
        return
    if gui._sp_scan_in_progress or gui._bdmv_load_pending:
        gui._show_bottom_message(gui.t('Wait for the disc scan to finish.'))
        return
    options = choices(gui)
    existing = [g for i in range(gui.table1.rowCount())
                for g in getattr(gui.table1.playlists(i), 'edition_groups', {}).values()]
    if not options and not existing:
        gui._show_bottom_message(gui.t('No alternate playlists with shared video were found for the checked main rows.'))
        return
    dialog = AnimatedDialog(gui)
    dialog.setWindowTitle(gui.t('Multi-edition MKV'))
    layout = QVBoxLayout(dialog)
    label = QLabel(gui.t('Check alternate playlists to include them in one main output. Edit the edition names here.'))
    label.setWordWrap(True)
    layout.addWidget(label)
    table = QTableWidget(0, 4)
    table.setHorizontalHeaderLabels([gui.t('Playlist'), gui.t('Edition name'), gui.t('Duration'), gui.t('Shared video')])
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    layout.addWidget(table)
    rows = []

    def add(version, checked, shared, disc):
        row = table.rowCount()
        table.insertRow(row)
        name = QTableWidgetItem(version.name)
        table.setItem(row, 1, name)
        first = QTableWidgetItem(f'{disc} · {Path(version.path).name}')
        first.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        if checked is not None:
            first.setFlags(first.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            first.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        table.setItem(row, 0, first)
        for column, text in ((2, f'{(version.end - version.start) / PTS_HZ:.2f} s'), (3, shared)):
            cell = QTableWidgetItem(text)
            cell.setFlags(Qt.ItemFlag.ItemIsEnabled)
            table.setItem(row, column, cell)
        return first, name

    filenames = {(path, start, end): gui.table2.item(row, gui.table2.property('columnKeys').index('output_name')).text()
                 for row, _, path, start, end in _main_rows(gui)}
    for disc, batch in options.items():
        current = None
        for option in batch:
            if current != option.main:
                current = option.main
                first, primary = add(current, None, gui.t('Default edition'), disc)
                filename = filenames[_identity(current)]
                first.setText(first.text() + ' · ' + Path(filename).stem[:12])
                first.setToolTip(filename)
            check, name = add(option.alternate, option.checked,
                              f'{sum(n for _, _, n in option.shared) / PTS_HZ:.2f} s', disc)
            rows.append((disc, option, primary, check, name))

    layout.addWidget(QLabel(gui.t('All editions use the default edition’s track selection and output name.')))
    linked = QCheckBox(gui.t('Store alternate scenes in a linked .segments.mkv file'))
    states = {g.linked for g in existing}
    if len(states) > 1:
        linked.setCheckState(Qt.CheckState.PartiallyChecked)
    else:
        linked.setChecked(True in states)
    layout.addWidget(linked)
    if any(_prefer_link(gui, option.main.path) for _, option, *_ in rows):
        warning = QLabel(gui.t('Linked segments are recommended for Dolby Vision Profile 7. Some players skip frames on in-file jumps.'))
        warning.setWordWrap(True)
        layout.addWidget(warning)
    note = QLabel(gui.t('Keep linked files together. Silent and duplicate tracks are retained across editions.'))
    note.setWordWrap(True)
    layout.addWidget(note)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    layout.addWidget(buttons)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    dialog.resize(740, 410)
    if dialog.exec():
        selected = {}
        for disc, option, primary, check, name in rows:
            if check.checkState() == Qt.CheckState.Checked:
                selected.setdefault(disc, []).append(replace(
                    option, main=replace(option.main, name=primary.text().strip() or option.main.name),
                    alternate=replace(option.alternate, name=name.text().strip() or option.alternate.name)))
        try:
            apply_choices(gui, selected, None if linked.checkState() == Qt.CheckState.PartiallyChecked else linked.isChecked())
        except ValueError as error:
            gui._show_error_dialog(str(error))
