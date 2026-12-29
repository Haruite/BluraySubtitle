"""Target module for playback/path helper methods of `BluraySubtitleGUI`."""
import os
import re
import subprocess
import sys
import traceback
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from PyQt6 import sip
from PyQt6.QtCore import QProcess, QProcessEnvironment, Qt, QUrl
from PyQt6.QtWidgets import QToolButton

from src.bdmv.chapter import Chapter
from src.core import ENCODE_SP_LABELS, disc_files
from src.runtime.sp import SpEntry, media_track_key
from src.core.disc_stream import media_input
from src.core.tool_paths import is_bundled_tool, mpv_runtime_directory, require_tool_path, tool_path, tool_path_exists
from src.exports.utils import print_terminal_line, run_command, system_tool_environment
from src.runtime.chapter_files import SidecarFormat, chapter_sidecar
from src.runtime.desktop_integration import supports_desktop_entries
from src.runtime.mpv_environment import read_desktop_runtime
from src.runtime.mvc_playback import playback_stream
from src.runtime.mpv_menu import (
    has_thumbnail_engine, mpv_language_options, playback_loader, player_labels, prepare_mpv_config, script_options,
)
from src.runtime.gui_runtime_classes.widget_animations import AnimatedInputDialog, AnimatedMessageBox
from .gui_base import BluraySubtitleGuiBase


class PlaybackPathsMixin(BluraySubtitleGuiBase):
    def _normalize_path_input(self, text: str) -> str:
        s = str(text or '').strip()
        if sys.platform == 'win32' and len(s) >= 2 and s[0] == s[-1] == '"':
            s = s[1:-1]
        if not s:
            return ''
        if s.startswith('file://'):
            s = QUrl(s).toLocalFile() or s
        return os.path.normpath(os.path.expanduser(s))

    def _split_m2ts_files(self, text: str) -> list[str]:
        if not text:
            return []
        parts = re.split(r'[,\n;]+', str(text))
        return [p.strip() for p in parts if p and p.strip()]

    def _get_stream_dir_for_bdmv_index(self, bdmv_index: int) -> str:
        root = self._get_disc_root_for_bdmv_index(bdmv_index)
        if not root:
            return ''
        return os.path.normpath(os.path.join(root, 'BDMV', 'STREAM'))

    def _get_playlist_dir_for_bdmv_index(self, bdmv_index: int) -> str:
        root = self._get_disc_root_for_bdmv_index(bdmv_index)
        if not root:
            return ''
        if self.get_selected_function_id() in (1, 2) and os.path.basename(root).upper() == 'PLAYLIST':
            return root
        return os.path.normpath(os.path.join(root, 'BDMV', 'PLAYLIST'))

    def _get_disc_root_for_bdmv_index(self, bdmv_index: int) -> str:
        try:
            idx = int(bdmv_index)
        except Exception:
            idx = -1
        if not hasattr(self, 'table1') or not self.table1:
            return ''
        row_count = self.table1.rowCount()
        if row_count <= 0:
            return ''
        candidates: list[int] = []
        if idx > 0:
            candidates.extend([idx - 1, idx])
        else:
            candidates.append(0)
        candidates.extend([0, row_count - 1])
        seen: set[int] = set()
        for r in candidates:
            if r in seen:
                continue
            seen.add(r)
            if r < 0 or r >= row_count:
                continue
            try:
                root_item = self.table1.item(r, 0)
                root = root_item.text().strip() if root_item else ''
            except Exception:
                root = ''
            if not root:
                continue
            if root in (getattr(self, '_bdmv_inventory', None) or {}):
                return root
            bdmv_dir = os.path.join(root, 'BDMV')
            playlist_dir = os.path.join(bdmv_dir, 'PLAYLIST')
            stream_dir = os.path.join(bdmv_dir, 'STREAM')
            if disc_files.isdir(playlist_dir) and disc_files.isdir(stream_dir):
                return os.path.normpath(root)
            if disc_files.isdir(bdmv_dir):
                return os.path.normpath(root)
        return ''

    def _select_video_path(self, bdmv_index: int, m2ts_files: list[str], *, choose_clip: bool = True) -> str:
        if not m2ts_files:
            return ''
        stream_dir = self._get_stream_dir_for_bdmv_index(bdmv_index)
        if not stream_dir:
            return ''

        if len(m2ts_files) == 1 or not choose_clip:
            return os.path.normpath(os.path.join(stream_dir, m2ts_files[0]))

        item, ok = AnimatedInputDialog.getItem(
            self,
            self.t("Select M2TS File"),
            self.t("Multiple M2TS files detected, choose one for preview:"),
            m2ts_files,
        )
        if not ok or not item:
            return ''
        return os.path.normpath(os.path.join(stream_dir, str(item)))

    def _play_mpls_path(self, mpls_path: str, window: tuple[int, int] | None = None, *,
                        angle: int = 1, track_key: str = '', episode_subtitle: str | None = None):
        btn = QToolButton()
        btn.setText(self.t('play'))
        btn.setProperty('action', 'play')
        self.on_button_play(mpls_path, btn, window=window, angle=angle, track_key=track_key,
                            episode_subtitle=episode_subtitle)

    def _start_mpv_playback(
        self, executable: str, arguments: list[str], source_path: str, *, bluray_playlist: bool = False,
        bluray_menu: bool = False,
    ) -> None:
        options = []
        menu_directory = None
        environment = QProcessEnvironment()
        for key, value in system_tool_environment().items():
            environment.insert(key, value)
        runtime = mpv_runtime_directory(executable)
        if sys.platform.startswith("linux") and not runtime and (desktop := read_desktop_runtime()):
            environment.insert("VSSCRIPT_PATH", desktop["VSSCRIPT_PATH"])
        if sys.platform == "win32":
            if runtime and is_bundled_tool(executable):
                vsscript = runtime / "Lib/site-packages/vapoursynth/VSScript.dll"
                environment.insert("VSSCRIPT_PATH", str(vsscript if vsscript.exists() else runtime / "VSScript.dll"))
            elif not environment.contains("VSSCRIPT_PATH") and (vspipe := tool_path("VSPIPE_PATH")):
                vsscript = Path(vspipe).parent / "VSScript.dll"
                if vsscript.is_file():
                    environment.insert("VSSCRIPT_PATH", str(vsscript))
        if sys.platform.startswith(("linux", "freebsd")) and environment.value("DISPLAY"):
            try:
                extensions = run_command(
                    ["xdpyinfo", "-queryExtensions"], capture_output=True, timeout=2,
                )
                dri3 = extensions.returncode == 0 and b"DRI3  (opcode:" in extensions.stdout
            except (OSError, subprocess.SubprocessError):
                dri3 = any(os.access(node, os.R_OK | os.W_OK) for node in Path("/dev/dri").glob("renderD*"))
            if not dri3:
                # Remote X servers may require a software-rendered EGL context.
                options.extend((
                    "--vo=gpu-next,x11", "--gpu-api=opengl", "--gpu-context=x11egl", "--gpu-sw=yes",
                    "--icc-profile-auto=no", "--msg-level=vo/gpu-next=error,vo/gpu-next/opengl=error,ffmpeg/video=error",
                    "--profile=sw-fast", "--hwdec=no", "--framedrop=vo", "--osc=yes",
                ))
                if not environment.contains("LIBGL_ALWAYS_SOFTWARE"):
                    environment.insert("LIBGL_ALWAYS_SOFTWARE", "1")
        iina = sys.platform == "darwin" and Path(executable).name in ("iina-cli", "iina")
        if bluray_menu:
            arguments = [*arguments, f"--bluray-device={source_path}", "bd://menu"]
            if runtime:
                from src.core.bdj_paths import menu_environment

                for key, value in menu_environment(runtime).items():
                    if not environment.contains(key):
                        environment.insert(key, value)
            if sys.platform.startswith("linux"):
                data_dir = Path.home() / ".local/share"
                java = data_dir / "bluray/bdj-java-17"
                jars = data_dir / "java"
                if not environment.contains("JAVA_HOME") and (java / "lib/server/libjvm.so").is_file():
                    environment.insert("JAVA_HOME", str(java))
                if not environment.contains("LIBBLURAY_CP") and any(jars.glob("libbluray-j2se-*.jar")):
                    environment.insert("LIBBLURAY_CP", str(jars) + "/")
        elif bluray_playlist:
            playlist = Path(source_path).absolute()
            disc = playlist.parent.parent.parent
            url = f"bd://mpls/{playlist.stem}"
            # mpv uses the URL as its resume key. Include the disc path to disambiguate playlist numbers.
            media_args = [f"--bluray-device={disc}", url] if iina else [f"{url}/{disc}"]
            arguments = [*arguments, *media_args]
        plugin_path = "" if iina else tool_path("PLUGIN_PATH")
        if not iina:
            environment.insert("BLURAYSUB_PLUGIN_PATH", plugin_path)
        if plugin_path:
            environment.insert("VAPOURSYNTH_EXTRA_PLUGIN_PATH", plugin_path)
        config = "" if iina else tool_path("MPV_CONFIG_PATH")
        if runtime and sys.platform in ("win32", "darwin"):
            if config and not self._app_config.tools.get("MPV_CONFIG_PATH"):
                try:
                    prepare_mpv_config(runtime, Path(config), Path(plugin_path) if plugin_path else None)
                except OSError as exc:
                    self._show_error_dialog(self.t("Could not start playback for {path}. {error}").format(
                        path=source_path, error=exc))
                    return
            if sys.platform == "win32":
                ziggy = runtime / "ziggy-windows.exe"
            else:
                ziggy = runtime / "bin/ziggy-darwin"
                for key in ("VSSCRIPT_PATH", "VK_DRIVER_FILES"):
                    if key in os.environ:
                        environment.insert(key, os.environ[key])
            environment.insert("MPV_UOSC_ZIGGY", str(ziggy))
            environment.insert("PYTHONDONTWRITEBYTECODE", "1")
        if config:
            if runtime:
                options.append(f"--config-dir={config}")
                environment.insert("BLURAYSUB_MPV_CONFIG_PATH", config)
            if runtime or self._app_config.tools.get("MPV_CONFIG_PATH"):
                environment.insert("MPV_HOME", config)
        titles = ()
        if not iina and (bluray_menu or bluray_playlist):
            root = Path(source_path) if bluray_menu else disc
            titles = next((row.mvc_playlists for i in range(self.table1.rowCount())
                           if (row := self.table1.disc_type(i)) and Path(row.root) == root), ())
        mvc = not iina and (bool(titles) or Path(source_path).suffix.lower() == ".mkv")
        if config and (runtime or supports_desktop_entries() or self._app_config.tools.get("MPV_CONFIG_PATH")):
            menu_options, menu_directory = mpv_language_options(self._language_code, Path(config), mvc=mvc)
            options.extend(menu_options)

        # A standalone Windows player such as mpv-lazy can use its own portable scripts.
        script_config = config
        if not runtime and not self._app_config.tools.get("MPV_CONFIG_PATH"):
            portable = Path(executable).parent / "portable_config"
            script_config = environment.value("MPV_HOME") or (str(portable) if portable.is_dir() else config)
        if (bluray_menu or bluray_playlist) and not iina:
            if loader := playback_loader("bluray_subtitles.lua", script_config, runtime):
                options.append(f"--script={loader}")
            # A single merged ISO output has no playlist number in its filename.
            root = Path(source_path) if bluray_menu else disc
            selected = [Path(p).name for folder, p in self.get_selected_mpls_no_ext() if Path(folder) == root]
            if len(selected) == 1:
                options.append(f"--script-opts-append=bluray_subtitles-main={selected[0]}")
        if Path(source_path).suffix.lower() == '.mkv':
            # mpv needs Lua to read PBF and Matroska XML, including XML from the chapter export dialog.
            if (chapter_sidecar(source_path).is_file() or chapter_sidecar(source_path, SidecarFormat.XML).is_file()
                    or Path(source_path).with_suffix('.xml').is_file()):
                if loader := playback_loader("bluray_chapters.lua", script_config, runtime):
                    arguments = [f'--script={loader}', *arguments]
            elif (sidecar := chapter_sidecar(source_path, SidecarFormat.FFMETADATA)).is_file():
                arguments = [f'--chapters-file={sidecar.absolute()}', *arguments]
        process = QProcess(self)
        streams = ExitStack()
        if not iina and (runtime or script_config):
            # The Linux launcher may only install uosc after starting the first player.
            environment.insert("BLURAYSUB_MPV_EXECUTABLE", executable)
            environment.insert("BLURAYSUB_THUMB_DIR", streams.enter_context(TemporaryDirectory(prefix="mpv-thumbs-")))
            # Also support desktop runtimes installed before the thumbnail script was bundled.
            if (script_config and (Path(script_config) / "scripts/uosc/main.lua").is_file()
                    and not has_thumbnail_engine(Path(script_config))):
                if loader := playback_loader("thumbfast.lua", script_config, runtime):
                    options.append(f"--script={loader}")
        if mvc:
            if loader := playback_loader("bluray_mvc.lua", script_config, runtime):
                options.append(f"--script={loader}")
            options.append("--script-opts-append=bluray_mvc-language=" + ("zh" if self._language_code == "zh" else "en"))
            options.extend("--script-opts-append=" + entry
                           for entry in script_options(player_labels(self._language_code), "bluray_mvc"))
            angle = next((int(arg.split("=")[1]) for arg in arguments if arg.startswith("--bluray-angle=")), 1)
            url = streams.enter_context(playback_stream(root if titles else source_path, titles, angle))
            environment.insert("BLURAYSUB_MVC_URL", url)
            environment.insert("BLURAYSUB_MVC_TITLES", ",".join(sorted(titles)))
        if not bluray_playlist and not bluray_menu and disc_files.image_path(source_path):
            # mpv opens whole playlists with libbluray. A standalone SP
            # needs its own seekable stream until the player exits.
            url = streams.enter_context(media_input(source_path))
            environment.insert("BLURAYSUB_THUMB_STREAM", url)
            arguments = [url if arg == source_path else arg for arg in arguments]
        process.destroyed.connect(lambda *_: streams.close())
        process.finished.connect(lambda *_: streams.close())
        process.errorOccurred.connect(lambda *_: streams.close())
        process.setProcessEnvironment(environment)
        if not iina and self._app_config.ui.suppress_mpv_output:
            process.setStandardOutputFile(QProcess.nullDevice())
            process.setStandardErrorFile(QProcess.nullDevice())
        else:
            process.setProcessChannelMode(QProcess.ProcessChannelMode.ForwardedChannels)
        process.setStandardInputFile(QProcess.nullDevice())
        if menu_directory is not None:
            streams.callback(menu_directory.cleanup)

        def start_failed(error: QProcess.ProcessError) -> None:
            if error != QProcess.ProcessError.FailedToStart:
                return
            details = process.errorString()
            process.deleteLater()
            message = self.t("Could not start playback for {path}. {error}").format(path=source_path, error=details)
            print_terminal_line(message, translate=False)
            if not getattr(self, "_close_pending", False):
                AnimatedMessageBox.warning(self, self.t("Open File Failed"), message)

        def finished(code: int, status: QProcess.ExitStatus) -> None:
            if sip.isdeleted(process):
                return
            if code or status != QProcess.ExitStatus.NormalExit:
                message = self.t("Playback for {path} failed with exit code {code}.").format(path=source_path, code=code)
                print_terminal_line(message, translate=False)
            process.deleteLater()

        process.errorOccurred.connect(start_failed)
        process.finished.connect(finished)
        if iina:
            # IINA sets libmpv properties, which lack the single-file CLI aliases.
            player_args = list(arguments)
            for key, prop in (("sub-file", "sub-files"), ("audio-file", "audio-files"), ("script", "scripts")):
                prefix = f"--{key}="
                paths = [a[len(prefix):].replace(":", r"\:") for a in player_args if a.startswith(prefix)]
                if paths:
                    player_args = [a for a in player_args if not a.startswith(prefix)]
                    player_args.insert(0, f"--{prop}=" + ":".join(paths))
            process.start(executable, ["--no-stdin", "--", *player_args])
        else:
            process.start(executable, [*options, *arguments])

    def _play_disc_root(self, root: str) -> None:
        try:
            self._start_mpv_playback(require_tool_path("MPV_PATH"), ["--no-resume-playback"], root, bluray_menu=True)
        except (ValueError, RuntimeError, OSError) as exc:
            self._show_error_dialog(str(exc))

    def _play_video_file(self, path: str, *, episode_subtitle: str | None = None, edition: int | None = None) -> None:
        if edition is None and self._app_config.ui.video_player == "system" and not disc_files.image_path(path):
            self.open_file_path(path)
            return
        if not disc_files.isfile(path):
            AnimatedMessageBox.warning(self, self.t("Open File Failed"), self.t("File does not exist:\n{path}").format(path=path))
            return
        try:
            arguments = [f'--sub-file={episode_subtitle}'] if episode_subtitle else []
            if edition is not None:
                arguments.extend(['--ordered-chapters=yes', f'--edition={edition}'])
            if episode_subtitle is not None:
                arguments.append('--sub-auto=no')
            self._start_mpv_playback(require_tool_path("MPV_PATH"), [*arguments, path], path)
        except (ValueError, RuntimeError, OSError) as exc:
            self._show_error_dialog(str(exc))

    def _set_episode_play_button(self, row: int, labels: list[str]) -> None:
        button = QToolButton(self.table2)
        button.setText(self.t('play'))
        button.clicked.connect(partial(
            self.on_play_table2_disc_row, row, labels.index('bdmv_index'), labels.index('m2ts_file')))
        col = labels.index('play')
        self.table2.setItem(row, col, None)
        self.table2.setCellWidget(row, col, button)

    def on_play_table2_disc_row(self, row_index: int, bdmv_col: int, m2ts_col: int):
        try:
            bdmv_item = self.table2.item(row_index, bdmv_col)
            try:
                bdmv_index = int(bdmv_item.text().strip()) if bdmv_item and bdmv_item.text().strip() else 0
            except Exception:
                bdmv_index = 0
            if bdmv_item:
                sm = str(bdmv_item.data(Qt.ItemDataRole.UserRole) or '').strip()
                if sm:
                    mpls_path = sm if sm.lower().endswith('.mpls') else sm + '.mpls'
                    mpls_path = os.path.normpath(mpls_path)
                    if disc_files.control_exists(mpls_path):
                        labels = self.table2.property('columnKeys')
                        detail = self.table2.item(row_index, labels.index('m2ts_file_detail'))
                        subtitle = self.table2.item(row_index, labels.index('sub_path'))
                        self._play_mpls_path(
                            mpls_path, detail.data(Qt.ItemDataRole.UserRole) if detail else None,
                            angle=getattr(detail, 'angle', 1), track_key=media_track_key('main', mpls_path),
                            episode_subtitle=subtitle.text() if subtitle else None)
                        return
                    AnimatedMessageBox.information(self, " ", self.t('MPLS file not found:\n{mpls_path}').format(mpls_path=mpls_path))
                    return
            m2ts_item = self.table2.item(row_index, m2ts_col)
            m2ts_files = self._split_m2ts_files(m2ts_item.text() if m2ts_item else '')
            video_path = self._select_video_path(bdmv_index, m2ts_files)
            if video_path:
                self._play_video_file(video_path)
        except Exception:
            self._show_error_dialog(traceback.format_exc())

    def _refresh_sp_play_buttons(self) -> None:
        select_col = ENCODE_SP_LABELS.index('select')
        play_col = ENCODE_SP_LABELS.index('play')
        mpv = tool_path_exists('MPV_PATH', tool_path('MPV_PATH'))
        ui = self._app_config.ui
        for row in range(self.table3.rowCount()):
            source = getattr(self.table3.item(row, select_col), 'playback_source', '')
            player = ui.mpls_player if source.lower().endswith('.mpls') else ui.video_player
            # ISO members always use mpv, even with the system player selected.
            playable = source and (mpv or (player == 'system' and not disc_files.image_path(source)))
            button = self.table3.cellWidget(row, play_col)
            if playable and button is None:
                button = QToolButton(self.table3)
                button.setText(self.t('play'))
                button.clicked.connect(self._on_play_sp_table_row_clicked)
                self.table3.setCellWidget(row, play_col, button)
            elif not playable and button is not None:
                self.table3.removeCellWidget(row, play_col)

    def on_play_sp_table_row(self, row_index: int, bdmv_col: int, mpls_col: int, m2ts_col: int):
        try:
            bdmv_item = self.table3.item(row_index, bdmv_col)
            try:
                bdmv_index = int(bdmv_item.text().strip()) if bdmv_item and bdmv_item.text().strip() else 0
            except Exception:
                bdmv_index = 0
            mpls_item = self.table3.item(row_index, mpls_col)
            mpls_file = (mpls_item.text().strip() if mpls_item and mpls_item.text() else '')
            if mpls_file:
                entry = SpEntry.from_mapping(self._table3_get_sp_entry_for_row(row_index))
                playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
                if not playlist_dir:
                    AnimatedMessageBox.information(self, " ",
                                            self.t('Matching Blu-ray directory not found (bdmv_index={bdmv_index}), cannot locate MPLS file').format(bdmv_index=bdmv_index))
                    return
                mpls_path = os.path.normpath(os.path.join(playlist_dir, mpls_file))
                if disc_files.control_exists(mpls_path):
                    window = entry.chapter_window
                    if not window and not entry.standalone and (target := entry.commentary_main):
                        labels = self._table2_labels_for_current_mode()
                        for row in range(self.table2.rowCount()):
                            disc = self.table2.item(row, labels.index('bdmv_index'))
                            if disc and disc.text() == str(bdmv_index):
                                stem = Path(str(disc.data(Qt.ItemDataRole.UserRole))).stem
                                if stem == Path(target).stem:
                                    detail = self.table2.item(row, labels.index('m2ts_file_detail'))
                                    window = detail.data(Qt.ItemDataRole.UserRole)
                                    break
                    if not window:
                        loaded = self._loaded_playlist(mpls_path)
                        chapter = loaded.chapter if loaded else Chapter(mpls_path)
                        chapter = chapter.for_angle(entry.angle)
                        count = chapter.loop_clip_count()
                        window = (0, chapter.timeline.items[count - 1].end if count else chapter.timeline.duration)
                    self._play_mpls_path(mpls_path, window, angle=entry.angle, track_key=entry.track_key)
                    return
                AnimatedMessageBox.information(self, " ", self.t('MPLS file not found:\n{mpls_path}').format(mpls_path=mpls_path))
                return
            m2ts_item = self.table3.item(row_index, m2ts_col)
            m2ts_files = self._split_m2ts_files(m2ts_item.text() if m2ts_item else '')
            video_path = self._select_video_path(bdmv_index, m2ts_files)
            if video_path:
                self._play_video_file(video_path)
        except Exception:
            self._show_error_dialog(traceback.format_exc())

    def _on_play_sp_table_row_clicked(self):
        try:
            sender = self.sender()
            if sender is None or not hasattr(self, 'table3') or not self.table3:
                return
            row_index = self.table3.indexAt(sender.pos()).row()
            if row_index < 0:
                return
            bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
            mpls_col = ENCODE_SP_LABELS.index('mpls_file')
            m2ts_col = ENCODE_SP_LABELS.index('m2ts_file')
            self.on_play_sp_table_row(row_index, bdmv_col, mpls_col, m2ts_col)
        except Exception:
            self._show_error_dialog(traceback.format_exc())
