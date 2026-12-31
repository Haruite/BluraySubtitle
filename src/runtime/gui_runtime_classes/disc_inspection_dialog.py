"""Present the scan snapshot. Opening details performs no I/O and never starts a player."""
from html import escape
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QHeaderView, QHBoxLayout, QPushButton, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from src.core.disc_options import PLAYER_FIELDS
from src.exports.utils import get_time_str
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


def _summary(disc, t, display):
    nav = disc.navigation
    info = nav.info
    if info.version:
        yield "BDMV", " · ".join((info.version, *info.flags))
    if info.provider:
        yield t("Provider"), display(info.provider, "disc")
    if info.disc_type:
        yield t("Disc type") + " · INDX", str(info.disc_type)
    if info.catalog.organization:
        yield t("Organization ID"), info.catalog.organization
    if info.catalog.disc_id:
        yield t("Disc ID"), info.catalog.disc_id
    if info.project.credits:
        yield t("Cast and crew"), " · ".join(display(v, "disc") for v in info.project.credits)
    if info.project.scenes:
        yield t("Chapter thumbnails"), " · ".join(
            f"{name}.mpls × {len(images)}" for name, images in sorted(info.project.scenes.items()))
    if disc.mgvc:
        yield t("MGVC"), t("Only the AVC base layer is used. The MGVC enhancement data is omitted from the output.")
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
        values = [display(entry.name, "disc"), display(entry.alternative, "disc")]
        if entry.volume or entry.volumes:
            values.append(t("Volume {number} of {total}").format(number=entry.volume or "—", total=entry.volumes or "—"))
        yield entry.filename, " · ".join(v for v in values if v)
    for field, value in dict.fromkeys(pair for entry in info.catalog.labels for pair in entry.details):
        yield t(field), display(value, "disc")
    for name, language, titles in info.catalog.chapters:
        yield f"META/TN · {name}.mpls · {language}", " / ".join(display(name, "chapters") for name in titles)
    for idx, (channels, samples) in enumerate(info.sounds):
        yield t("Menu sound") + f" {idx + 1}", f"LPCM 48 kHz · {channels} ch · {samples / 48:.1f} ms"
    for path in info.backups:
        yield t("Read from BACKUP"), path
    menu_files = set(info.missing_menu_files)
    for name in info.missing_menu_files:
        yield t("Missing interactive menu file"), name
    for name in info.missing:
        if name not in menu_files:
            yield t("Missing media file"), name
    for name in info.issues:
        yield t("Unreadable control file"), name


def _selection(disc, t):
    """Describe the scan result independently of later manual choices."""
    nav = disc.navigation
    ranking = disc.profile.ranking
    ranked = ranking.candidates
    if not ranked:
        return
    languages = dict(nav.picture_languages)
    labels = dict(nav.menu_labels)
    order = {name: i for i, name in enumerate(nav.episode_sequence(ranking.primary), 1)}
    # Preserve the actual ordering when different cuts round to the same two-digit score.
    scores = [100 * c.score / ranked[0].score for c in ranked]
    values = {}
    for number in scores:
        values.setdefault(f"{number:.2f}", set()).add(number)
    for candidate, score in zip(ranked, scores):
        name = candidate.name
        reasons = []
        if candidate.path in disc.main_playlists:
            reasons.append(t("Selected on load"))
        elif disc.profile.kind == "bonus":
            reasons.append(t("Bonus disc"))
        if candidate.path in disc.bonus_episodes:
            reasons.append(t("OVA and bonus episodes"))
        if name in ranking.menu_targets:
            reasons.append(t("Menu target"))
            if candidate.unique_ticks < ranking.menu_minimum:
                reasons.append(t("Below 75% of the longest distinct duration"))
        if candidate.score == ranked[0].score:
            reasons.append(t("Highest score"))
        if name == ranking.initial and disc.profile.kind != "bonus":
            menu = name in ranking.menu_targets and candidate.unique_ticks >= ranking.menu_minimum
            reasons.append(t("Menu priority" if menu else "Score fallback"))
        if ranking.initial != ranking.primary and name == ranking.primary:
            reason = ("Preferred picture language over {playlist}" if name == ranking.localized
                      else "Preferred presentation over {playlist}")
            reasons.append(t(reason).format(playlist=ranking.initial))
        if name in order:
            reasons.append(t("Disc order {number}").format(number=order[name]))
        if name in languages:
            reasons.append(t("On-screen text · {language}").format(language=languages[name].upper()))
        if name == nav.audio_description:
            reasons.append(t("Audio description"))
        if labels.get(name):
            reasons.append(t(labels[name]))
        quality = nav.info.quality.get(name)
        if quality:
            reasons.append(f"A × {quality.audio_tracks} / PG × {quality.subtitles}")
            if quality.lossless:
                reasons.append(t("Lossless audio"))
            if quality.surround:
                reasons.append(t("Multichannel"))
        chapter = disc.chapters[candidate.path]
        links = len(chapter.link_marks)
        if links:
            reasons.append(t("{entries} chapters and {links} link marks").format(
                entries=len(chapter.timeline.marks), links=links))
        display = f"{score:.2f}"
        if len(values[display]) > 1:
            display = f"{score:.5f}"
        yield name, get_time_str(candidate.unique_ticks / 45000), display, " · ".join(dict.fromkeys(reasons))


def _titles(info, t, display):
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
        yield key, name, display(title.label), target or (t("Unresolved") if obj is not None else "—"), " · ".join(flags)


def _java(info, t, display):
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
                yield name, lang, display(label)
            if app.parameters:
                yield name, t("Application parameters"), " · ".join(app.parameters)
    for name, slot, code in info.project.subtitle_hints:
        yield name + ".mpls", "BD-J · forced_sub", f"{slot} · {code} · " + t("Menu hint only")


def _resources(info, t, display):
    conflicts = {}
    for name, source, reason, _ in info.project.conflicts:
        conflicts.setdefault((name, source), set()).add(reason)
    for item in info.resources:
        title = display(item.text) if item.caption is None else item.text
        if item.caption:
            title = f"{display(item.caption)} · {item.text}"
        reasons = conflicts.get((item.name, item.source))
        status = " · ".join(t(r) for r in sorted(reasons)) if reasons else t(item.reason or "Matched")
        role = t(item.role) if item.role and not item.reason else ""
        yield item.name, title, role, item.source, status


def _video(disc, t):
    for name, playlist in disc.structures.items():
        for line in technical_lines(playlist, t, full=True):
            yield name + ".mpls", line
    for name, clip in sorted(disc.navigation.info.clip_properties.items()):
        values = [f"{t('Stream type')} {clip.stream_type}", f"{t('Application type')} {clip.application}"]
        if clip.recording_rate:
            values.append(f"{t('Declared recording rate')} {clip.recording_rate * 8 / 1000000:g} Mb/s")
        for pid, aspect, dynamic, color, hdr_plus in clip.video:
            attributes = [f"0x{pid:04X}"]
            if aspect:
                attributes.append({2: "4:3", 3: "16:9"}.get(aspect, f"{t('Aspect ratio')} {aspect}"))
            if dynamic is not None:
                attributes.append({0: "SDR", 1: "HDR10", 2: "Dolby Vision"}.get(dynamic, f"DR {dynamic}"))
            if hdr_plus:
                attributes.append("HDR10+")
            if color:
                attributes.append({1: "BT.709", 2: "BT.2020"}.get(color, f"CS {color}"))
            values.append(" ".join(attributes))
        yield name + ".clpi", " · ".join(values)


class DiscInspectionDialog(MediaDetailsDialog):
    def __init__(self, gui, disc, notes=None, translations=None):
        super().__init__(gui)
        t = gui.t
        self.setWindowTitle(t("Disc details") + " · " + Path(disc.source_path).name)
        area = self.screen().availableGeometry()
        self.resize(min(880, area.width() - 48), min(480, area.height() - 48))
        layout = QVBoxLayout(self)
        self.pages = QTabWidget(self)
        layout.addWidget(self.pages)
        info = disc.navigation.info

        def display(text, field="titles"):
            value = translations.get((field, text)) if translations else None
            return f"{value} · {text}" if value and value != text else text

        self._tab(t("Overview"), [t("Field"), t("Value")], _summary(disc, t, display), 1)
        self._tab(t("Main playlist selection"), ["MPLS", t("Distinct duration"), t("Score (best = 100)"),
                                                  t("Selection evidence")], _selection(disc, t), 3)
        self._tab(t("Navigation checks"), ["MPLS", t("Source"), t("Validation")],
                  ((issue.playlist, issue.location, t(issue.message)) for issue in info.validation), 2)
        self._tab(t("Disc navigation"), [t("Title number"), t("Object"), t("Title"), t("First destination"), t("Access")],
                  _titles(info, t, display), 3)
        self._tab(t("Menu buttons"), ["MPLS", t("Page"), t("Button"), t("Target"), t("Track")],
                  ((b.playlist, b.page_label, str(b.button), playback_target(b.play, t) if b.play else t("Page") + f" {b.target_page}"
                    if b.target_page is not None else "", b.slot) for b in info.buttons), 3)
        self._tab("BD-J", [t("Source"), t("Field"), t("Value")], _java(info, t, display), 2)
        self._tab(t("Playlist sources"), ["MPLS", t("Title"), t("Purpose"), t("Source"), t("Validation")],
                  _resources(info, t, display), 1)
        self._tab(t("Video metadata"), [t("Source"), t("Details")], _video(disc, t), 1)

        actions = QHBoxLayout()
        actions.addStretch()
        if any(p.subpaths or "PiP" in p.features for p in disc.structures.values()):
            from .subpath_dialog import SubpathDialog

            export = QPushButton(t("Export PiP and SubPaths"))
            export.clicked.connect(lambda: self._open(SubpathDialog(gui, disc, notes or {}, self)))
            actions.addWidget(export)
        if info.java:
            from .bdj_dialog import JavaMenuDialog

            analyze = QPushButton(t("Analyze BD-J menu"))
            analyze.clicked.connect(lambda: self._open(JavaMenuDialog(gui, disc, self)))
            actions.addWidget(analyze)
        layout.addLayout(actions)

    def _open(self, dialog):
        dialog.exec()
        dialog.deleteLater()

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
