"""Translate a snapshot of the loaded disc text without reopening the source."""

from pathlib import Path

from src.bdmv.metadata import feature_language
from src.core import ENCODE_SP_LABELS
from src.core.app_config import app_config_path
from src.core.disc_translation import DiscTextBatch
from .scan_progress_dialog import ScanProgressDialog
from .translation_dialog import TranslationWorker


def translate_loaded_discs(gui):
    table = gui.table1
    settings = table.filenames.translation
    if not settings.active and table.translation_settings is None:
        return
    batch = DiscTextBatch(settings, app_config_path().parent / "languages/models")
    if settings == table.translation_settings:
        batch.cache = table.translation_cache.copy()
    sources = {}
    for index in range(table.rowCount()):
        source = table.disc_type(index)
        if not source:
            continue
        volume = index + 1
        sources[volume] = source
        if not settings.active:
            continue
        disc = source.disc
        preferred = source.title_override or (source.preferred if source.metadata else None)
        main = (disc.structures.get(Path(path).stem) for path in sorted(disc.main_playlists))
        hint = (preferred.language if preferred else "") or feature_language(main)
        source.text_language = hint
        if not source.manual_title:
            batch.add(volume, "disc", source.title, hint)
            batch.add(volume, "disc", source.work, hint)
            if preferred:
                batch.add(volume, "disc", preferred.disc_text, hint)
        info = disc.navigation.info
        for name in (info.provider, *info.project.credits):
            batch.add(volume, "disc", name, hint)
        for label in info.catalog.labels:
            for field, value in label.details:
                if field not in ("Aspect ratio", "Declared runtime"):
                    batch.add(volume, "disc", value, label.language or hint)
            for name in (label.name, label.alternative):
                batch.add(volume, "disc", name, label.language or hint)
        for _, language, chapters in info.catalog.chapters:
            for title in chapters:
                batch.add(volume, "chapters", title, language or hint)
        for title in info.titles:
            batch.add(volume, "titles", title.label, hint)
        for resource in info.resources:
            if not resource.reason and resource.caption is None and "_" not in resource.text:
                batch.add(volume, "titles", resource.text, hint)
        for obj in info.java:
            for app in obj.apps:
                for language, label in app.names:
                    batch.add(volume, "titles", label, language or hint)
        for note in source.info.playlist_notes.values():
            language = note.language or hint
            for title in note.titles:
                if title.can_name(table.ocr_threshold):
                    batch.add(volume, "titles", title.text, language)
                    batch.add(volume, "titles", title.episode_label, language)
            if note.variant:
                batch.add(volume, "titles", note.variant.title, language)
            for number, title in note.captions.items():
                if number not in note.edits and title.can_name(table.ocr_threshold):
                    batch.add(volume, "chapters", title.text, language)
                    batch.add(volume, "chapters", title.episode_label, language)
            for slot, label in note.track_labels.items():
                if slot not in note.track_edits and label.accepted(table.ocr_threshold):
                    if label.evidence != "Audio description playlist" or label.preview:
                        batch.add(volume, "tracks", label.text, language)

    if settings.active and settings.titles and gui.get_selected_function_id() in (3, 4):
        for row in range(gui.table3.rowCount()):
            item = gui.table3.item(row, ENCODE_SP_LABELS.index("output_name"))
            content = getattr(item, "content", None)
            if content and content.title and content.confidence * 100 >= table.ocr_threshold:
                volume = int(gui.table3.item(row, ENCODE_SP_LABELS.index("bdmv_index")).text())
                if volume in sources:
                    batch.add(volume, "titles", content.title, sources[volume].text_language)

    if batch.pending:
        dialog = ScanProgressDialog(gui, gui.t("Translating disc text…"), gui.t("Cancel"), show_delay_ms=None)
        # Cached conversions can finish before the first fade frame.
        dialog.fade_enabled = False
        gui._apply_window_opacity(dialog)
        worker = TranslationWorker(batch, gui, operation=DiscTextBatch.translate)

        def update(message, value, total):
            dialog.setLabelText(message)
            dialog.bar.setRange(0, total)
            dialog.bar.setValue(value)

        worker.progress.connect(update)
        worker.finished.connect(dialog.finish)
        dialog.cancel_requested.connect(worker.requestInterruption)
        worker.start()
        dialog.exec()
        worker.wait()
        worker.deleteLater()
        if worker.error:
            gui._show_error_dialog(gui.t("Translation failed. {error}").format(error=worker.error))
        elif worker.result is None:
            gui._show_bottom_message(gui.t("Canceled."))
            if settings == table.translation_settings:
                return
            batch.results.clear()
            batch.cache.clear()
    table.translation_settings = settings if settings.active else None
    table.translation_cache = batch.cache
    for volume, source in sources.items():
        if source is table.disc_type(volume - 1):
            source.translations.clear()
            source.translations.update(batch.results[volume])
