"""Present the scan snapshot. Opening details performs no I/O and never starts a player."""
from html import escape
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QHeaderView, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from src.core.disc_options import PLAYER_FIELDS
from .widget_animations import MediaDetailsDialog


def technical_lines(playlist, t, *, full=False):
    for hdr in dict.fromkeys(playlist.hdr):
        if hdr.maximum:
            yield t("Mastering display · {low}–{high} cd/m²").format(low=f"{hdr.minimum / 10000:g}", high=hdr.maximum)
        if hdr.max_cll or hdr.max_fall:
            yield f"MaxCLL {hdr.max_cll or '—'} · MaxFALL {hdr.max_fall or '—'} cd/m²"
        if full and any(hdr.primaries):
            values = [v / 50000 for v in (*hdr.primaries, *hdr.white)]
            yield " · ".join(f"{c} ({x:g}, {y:g})" for c, x, y in zip("GBRW", values[::2], values[1::2]))
        if not full:
            break
    for pip in playlist.pip if full else playlist.pip[:1]:
        for time, x, y, scale in pip.positions if full else pip.positions[:1]:
            # The timestamp belongs to the PiP timeline. It can be a nonzero clip PTS.
            yield t("PiP · PlayItem {item} · SV{video} · PTS {time} s · Position ({x}, {y}) · Scale code {scale}").format(
                item=pip.item + 1, video=pip.video + 1, time=f"{time / 45000:.3f}", x=x, y=y, scale=scale)


def playback_target(play, t):
    parts = [play.playlist + ".mpls"]
    if play.item is not None:
        parts.append(f"PlayItem {play.item + 1}")
    if play.mark is not None:
        parts.append(t("Mark {number}").format(number=play.mark + 1))
    if play.audio:
        parts.append(f"A{play.audio}")
    if play.subtitle:
        parts.append(f"PG{play.subtitle}")
    if play.angle and play.angle > 1:
        parts.append(t("Angle {number}").format(number=play.angle))
    return " · ".join(parts)


def playlist_sources(info):
    """Group once per disc instead of walking every resource for every playlist."""
    result = {}
    for title in info.titles:
        for play in title.route.plays:
            label = title.label or ("#" + str(title.number) if title.number > 0 else "")
            if label:
                result.setdefault(play.playlist, []).append((label, play))
    for source in info.resources:
        if not source.reason:
            result.setdefault(source.name, []).append((f"{source.source} · {source.text}", None))
    return result


def _summary(disc, t):
    nav = disc.navigation
    info = nav.info
    if info.version:
        yield "BDMV", " · ".join((info.version, *info.flags))
    yield t("Playlists"), str(len(disc.chapters))
    if info.titles:
        hdmv = sum(isinstance(item.target, int) for item in info.titles)
        bdj = sum(isinstance(item.target, str) for item in info.titles)
        yield t("Navigation entries"), f"HDMV × {hdmv} · BD-J × {bdj}"
    if info.video or info.rate:
        video = {1: "480i", 2: "576i", 3: "480p", 4: "1080i", 5: "720p", 6: "1080p", 7: "576p", 8: "2160p"}
        rate = {1: "23.976", 2: "24", 3: "25", 4: "29.97", 6: "50", 7: "59.94"}
        yield t("Initial video format"), f"{video.get(info.video, '—')} · {rate.get(info.rate, '—')} fps"
    if disc.main_playlists:
        yield t("Detected main playlists"), " · ".join(sorted(Path(path).name for path in disc.main_playlists))
    if nav.menu:
        yield t("Likely top menu" if dict(nav.menu_labels).get(nav.menu) == "Likely top menu" else "Top menu"), nav.menu + ".mpls"
        if nav.menu_basis:
            yield t("Identification"), t(nav.menu_basis)
    elif nav.random_menus:
        yield t("Random top menu"), " · ".join(name + ".mpls" for name in nav.random_menus)
    elif nav.program == "direct":
        yield t("Top menu"), t("Direct playback without a separate menu")
    elif menus := [k + ".mpls" for k, label in nav.menu_labels if label == "Interactive menu"]:
        yield t("Interactive menu"), " · ".join(menus)
    if nav.first_play:
        yield t("First play"), " → ".join(n + ".mpls" for n in nav.first_play)
    if nav.picture_languages:
        yield t("Picture versions"), " · ".join(f"{lang} {n}.mpls" for n, lang in nav.picture_languages)
    if nav.audio_description:
        yield t("Audio description"), f"{nav.audio_description}.mpls {nav.description_slot}"
    if any(vars(info.preferences).values()):
        for key, label in PLAYER_FIELDS:
            if code := getattr(info.preferences, key):
                yield t(label), code
    for entry in info.catalog.labels:
        values = [entry.name, entry.alternative]
        if entry.volume or entry.volumes:
            values.append(t("Volume {number} of {total}").format(number=entry.volume or "—", total=entry.volumes or "—"))
        yield entry.filename, " · ".join(v for v in values if v)
    for name, language, titles in info.catalog.chapters:
        yield f"META/TN · {name}.mpls · {language}", " / ".join(titles)
    for idx, (channels, samples) in enumerate(info.sounds):
        yield t("Menu sound") + f" {idx + 1}", f"LPCM 48 kHz · {channels} ch · {samples / 48:.1f} ms"
    for path in info.backups:
        yield t("Read from BACKUP"), path
    for name in info.missing:
        yield t("Missing media file"), name
    for name in info.issues:
        yield t("Unreadable control file"), name


def _titles(info, t):
    for title in info.titles:
        key = {-1: t("First play"), 0: t("Top menu")}.get(title.number, str(title.number))
        obj = title.target
        name = f"HDMV {obj}" if isinstance(obj, int) else f"{obj}.bdjo" if obj else "—"
        flags = [t("Interactive") if title.playback & 1 else t("Playback")] if obj is not None else []
        if title.access & 1:
            flags.append(t("Direct jump prohibited"))
        if title.access & 2:
            flags.append(t("Hidden"))
        target = " → ".join(playback_target(p, t) for p in title.route.plays)
        yield key, name, title.label, target or (t("Unresolved") if obj is not None else "—"), " · ".join(flags)


def _java(info, t):
    for obj in info.java:
        name = obj.identifier + ".bdjo"
        access = t("All playlists") if obj.access_all else ", ".join(obj.playlists) or "—"
        if obj.auto_start and obj.playlists:
            access += " · " + t("Auto start") + " " + obj.playlists[0]
        yield name, t("Playlist access"), access
        if obj.menu_mask or obj.title_mask:
            yield name, t("Restricted operations"), " · ".join(k for k, flag in (
                (t("Top menu"), obj.menu_mask), (t("Title search"), obj.title_mask)) if flag)
        for kind, ref, lang in obj.cache:
            yield name, t("Application resource"), f"JAR/{ref}{'.jar' if kind == 1 else ''} · {lang}"
        for app in obj.apps:
            key = f"{app.organization:08X}:{app.app_id:04X}"
            yield name, key, " · ".join(v for v in (app.entry, app.base, app.classpath) if v)
            for lang, label in app.names:
                yield name, lang, label
            if app.parameters:
                yield name, t("Application parameters"), " · ".join(app.parameters)


class DiscInspectionDialog(MediaDetailsDialog):
    def __init__(self, gui, disc):
        super().__init__(gui)
        t = gui.t
        self.setWindowTitle(t("Disc details") + " · " + Path(disc.source_path).name)
        area = self.screen().availableGeometry()
        self.resize(min(680, area.width() - 48), min(480, area.height() - 48))
        layout = QVBoxLayout(self)
        self.pages = QTabWidget(self)
        layout.addWidget(self.pages)
        info = disc.navigation.info
        self._tab(t("Overview"), [t("Field"), t("Value")], _summary(disc, t), 1)
        self._tab(t("Disc navigation"), [t("Title number"), t("Object"), t("Title"), t("First destination"), t("Access")],
                  _titles(info, t), 3)
        self._tab(t("Menu buttons"), ["MPLS", t("Page"), t("Button"), t("Target"), t("Track")],
                  ((b.playlist, str(b.page), str(b.button), playback_target(b.play, t) if b.play else t("Page") + f" {b.target_page}"
                    if b.target_page is not None else "", b.slot) for b in info.buttons), 3)
        self._tab("BD-J", ["BDJO", t("Field"), t("Value")], _java(info, t), 2)
        self._tab(t("Playlist sources"), ["MPLS", t("Title"), t("Source"), t("Validation")],
                  ((r.name, r.text, r.source, t(r.reason or "Matched")) for r in info.resources), 2)
        self._tab(t("Video metadata"), ["MPLS", t("Details")],
                  ((n, value) for n, p in disc.structures.items() for value in technical_lines(p, t, full=True)), 1)

    def _tab(self, caption, columns, rows, stretch):
        rows = list(rows)
        if not rows:
            return
        table = QTableWidget(len(rows), len(columns), self)
        table.setHorizontalHeaderLabels(columns)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.setWordWrap(True)
        table.verticalHeader().hide()
        for i, values in enumerate(rows):
            for j, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip("<qt>" + escape(text) + "</qt>")
                table.setItem(i, j, item)
        table.resizeColumnsToContents()
        limit = 156 if len(columns) > 3 else 190
        for j in range(len(columns)):
            table.setColumnWidth(j, min(table.columnWidth(j) + 8, limit))
        table.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.pages.addTab(table, caption)
