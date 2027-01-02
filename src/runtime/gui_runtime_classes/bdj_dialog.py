"""Observe Java menu transitions without decoding or playing the feature."""
from dataclasses import asdict
from multiprocessing import get_context
import struct
from tempfile import TemporaryDirectory
from time import monotonic

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from src.bdmv import bdj_runtime as bdj
from src.core.tool_paths import bundle_directory, mpv_runtime_directory, tool_path
from .widget_animations import MediaDetailsDialog


_KEYS = {10: "Top menu", 11: "Pop-up menu", 12: "↑", 13: "↓", 14: "←", 15: "→", 16: "Enter",
         bdj.END_STILL: "End still"}
_SHORTCUTS = {12: (Qt.Key.Key_Up,), 13: (Qt.Key.Key_Down,), 14: (Qt.Key.Key_Left,), 15: (Qt.Key.Key_Right,),
              16: (Qt.Key.Key_Return, Qt.Key.Key_Enter)}
_STREAMS = {11: "A", 12: "IG", 13: "PG", 14: "SPG", 15: "SA", 16: "SV"}
_SWITCHES = {17: "PG", 18: "SPG", 19: "SA", 20: "SV"}
_REASONS = {
    bdj.AVAILABLE: "Enabled",
    bdj.WAITING: "Waiting for the menu",
    bdj.MASKED: "Restricted during this stage of playback",
    bdj.NO_TOP: "No top menu available",
    bdj.AT_TOP: "Already in the top menu",
    bdj.NO_POPUP: "No pop-up menu here",
    bdj.NO_STILL: "No timed still to end",
    bdj.UNHANDLED: "The menu did not handle this input.",
    bdj.JAVA_UNHANDLED: "The BD-J application did not handle this key. Wait for the menu to accept input.",
}


class JavaMenuDialog(MediaDetailsDialog):
    def __init__(self, gui, disc, parent):
        super().__init__(parent)
        self.t = t = gui.t
        self.disc = disc
        self.setWindowTitle(t("Analyze BD-J menu"))
        layout = QVBoxLayout(self)
        notice = QLabel(t(
            "Start runs the disc's Java application in a separate process. Only use trusted discs. "
            "The preview shows menu graphics without the background video."
        ))
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self.preview = QLabel()
        self.preview.setMinimumSize(360, 160)
        self.preview.setScaledContents(False)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setStyleSheet("background: #303030")
        layout.addWidget(self.preview, 2)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        layout.addWidget(self.log, 1)
        self.availability = QLabel()
        self.availability.setWordWrap(True)
        layout.addWidget(self.availability)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.start = QPushButton(t("Start analysis"))
        self.start.setAutoDefault(False)
        self.start.clicked.connect(self._start)
        controls.addWidget(self.start)
        self.keys = {}
        for code, text in _KEYS.items():
            button = QPushButton(t(text))
            button.setAutoDefault(False)
            button.clicked.connect(lambda _, key=code: self._send(key))
            button.setEnabled(False)
            for shortcut in _SHORTCUTS.get(code, ()):
                QShortcut(QKeySequence(shortcut), button).activated.connect(button.click)
            self.keys[code] = button
            controls.addWidget(button)
        self.stop = QPushButton(t("Stop"))
        self.stop.setEnabled(False)
        self.stop.setAutoDefault(False)
        self.stop.clicked.connect(self._stop)
        controls.addWidget(self.stop)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._read)
        self.process = None
        self.finished.connect(self._stop)
        area = self.screen().availableGeometry()
        self.resize(min(940, area.width() - 48), min(710, area.height() - 48))

    def _start(self):
        if self.process:
            return
        self.preview.clear()
        self.log.clear()
        self.current = ""
        self.started = monotonic()
        self.ready = False
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.log.appendPlainText(self.t("Starting BD-J..."))
        # A JVM must not inherit the GUI's active Qt threads, even in a Linux bundle.
        ctx = get_context("spawn")
        self.scratch = TemporaryDirectory(prefix="bluraysubtitle-bdj-", ignore_cleanup_errors=True)
        self.channel, child = ctx.Pipe()
        self.process = ctx.Process(target=bdj.analyze, daemon=True, args=(
            child, self.disc.source_path, asdict(self.disc.navigation.info.preferences), self.scratch.name,
            bundle_directory() or mpv_runtime_directory(tool_path("MPV_PATH"))))
        try:
            self.process.start()
        except (OSError, RuntimeError) as error:
            self.log.appendPlainText(str(error))
            self._stop()
            return
        finally:
            child.close()
        self.timer.start(50)

    def _send(self, key):
        if self.process:
            try:
                self.channel.send_bytes(bytes([key]))
            except (EOFError, OSError):
                self._stop()

    def _controls(self, reasons):
        states = []
        for key, reason in zip(bdj.KEYS, reasons, strict=True):
            button = self.keys[key]
            text = self.t(_REASONS[reason])
            button.setEnabled(reason == bdj.AVAILABLE)
            button.setToolTip(text if reason else "")
            if key in (10, 11):
                states.append(f"{button.text()} · {text}")
        self.availability.setText("    ".join(states))

    def _message(self, kind, value, payload):
        t = self.t
        if kind in (bdj.KEY, bdj.REJECTED):
            label = t(_KEYS.get(value, str(value)))
            return f"{label} · {t(_REASONS[payload[0]])}" if kind == bdj.REJECTED else "→ " + label
        if kind == 29:
            return t("Pop-up menu available") if value else t("Pop-up menu unavailable")
        if kind == 30:
            return t("Menu visible") if value else t("Menu hidden")
        if kind == 6:
            self.current = f"{value:05d}"
            playlist = self.disc.structures.get(self.current)
            text = self.current + ".mpls"
            if playlist:
                text += f" · {playlist.duration / 45000:.3f} s · {t('Chapters')} × {playlist.chapters}"
            else:
                text += " · " + t("Unresolved")
            return text
        if kind == 5:
            return t("First play") if value == 65535 else t("Top menu") if not value else f"{t('Title')} {value}"
        if kind == 4:
            return t("Angle {number}").format(number=value)
        if kind in (7, 8, 9):
            return {7: f"PlayItem {value + 1}", 8: t("Ch. {number}").format(number=value),
                    9: t("Mark {number}").format(number=value + 1)}[kind]
        if kind in _STREAMS and 0 < value < 255:
            slot = _STREAMS[kind] + str(value)
            playlist = self.disc.structures.get(self.current)
            if playlist:
                track = next((s for item in playlist.items for s in item.tracks if s.slot == slot), None)
                if track:
                    return f"{slot} · PID {track.pid} · {track.stream.language}"
            return slot
        if kind in _SWITCHES:
            return t(_SWITCHES[kind]) + " · " + t("Enabled" if value else "Disabled")
        if kind == bdj.STILL_TIME:
            return t("Still image") + " · " + (f"{value} s" if value else t("No time limit"))
        return ""

    def _read(self):
        try:
            for _ in range(32):
                if not self.channel.poll():
                    break
                data = self.channel.recv_bytes(bdj.MAX_FRAME + bdj.MESSAGE.size)
                kind, value = bdj.MESSAGE.unpack_from(data)
                if kind == bdj.FRAME:
                    raw = data[bdj.MESSAGE.size:]
                    if not value:
                        self.preview.clear()
                        continue
                    height, remainder = divmod(len(raw), value * 4)
                    if value > 3840 or not 0 < height <= 2160 or remainder:
                        continue
                    image = QImage(raw, value, height, value * 4, QImage.Format.Format_ARGB32)
                    self.preview.setPixmap(QPixmap.fromImage(image).scaled(
                        self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                    continue
                payload = data[bdj.MESSAGE.size:]
                if kind == bdj.CONTROLS:
                    self._controls(payload)
                    continue
                if kind == bdj.STATUS and value:
                    self.ready = True
                    continue
                if kind in (bdj.STATUS, bdj.WARNING):
                    message, _, source = payload.decode("utf-8", "replace").partition("\0")
                    text = self.t(message)
                    if source:
                        text = f"{source}   {text}"
                else:
                    text = self._message(kind, value, payload)
                if text:
                    self.log.appendPlainText(f"{monotonic() - self.started:6.1f} s   {text}")
                if kind == bdj.STATUS:
                    self._stop()
                    return
            if not self.ready and monotonic() - self.started > 30:
                self.log.appendPlainText(self.t(bdj.NO_MENU))
                self._stop()
        except (OSError, EOFError, ValueError, IndexError, KeyError, struct.error):
            self.log.appendPlainText(self.t("The BD-J session ended unexpectedly."))
            self._stop()

    def _stop(self):
        self.timer.stop()
        if not self.process:
            return
        process, self.process = self.process, None
        try:
            self.channel.send_bytes(bytes([0]))
        except (OSError, EOFError):
            pass
        self.channel.close()
        if process.pid is not None:
            process.join(.2)
            if process.is_alive():
                process.kill()
                process.join()
        process.close()
        self.scratch.cleanup()
        self.availability.clear()
        for button in self.keys.values():
            button.setToolTip("")
            button.setEnabled(False)
        self.start.setEnabled(True)
        self.stop.setEnabled(False)
