"""Captured configuration and scan lifecycle regressions."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.runtime.gui_runtime_classes.bluray_subtitle_gui_entry import BluraySubtitleGUI
from src.runtime.gui_runtime_split.scan_and_worker_hooks import ScanWorkerHooksMixin


class ServiceRunConfigurationTests(unittest.TestCase):
    def test_series_run_uses_current_gui_configuration_and_returns_a_copy(self) -> None:
        current = {
            0: {
                "selected_mpls": "00001",
                "track_ids": ["4352", "4608"],
                "metadata": {"language": "eng"},
            }
        }
        owner = SimpleNamespace(
            _last_configuration_34={0: {"selected_mpls": "stale"}},
            _generate_configuration_from_ui_inputs=lambda: current,
            _table2_labels_for_current_mode=lambda: (),
        )

        configuration = BluraySubtitleGUI._configuration_for_service_run(owner)
        configuration[0]["track_ids"].append("4609")
        configuration[0]["metadata"]["language"] = "chi"

        self.assertEqual(current[0]["track_ids"], ["4352", "4608"])
        self.assertEqual(current[0]["metadata"], {"language": "eng"})

    def test_current_configuration_failure_is_not_replaced_by_old_snapshot(self) -> None:
        owner = SimpleNamespace(
            _last_configuration_34={0: {"selected_mpls": "stale"}},
            _generate_configuration_from_ui_inputs=Mock(side_effect=RuntimeError("invalid current state")),
        )

        with self.assertRaisesRegex(RuntimeError, "invalid current state"):
            BluraySubtitleGUI._configuration_for_service_run(owner)


class SpScanLifecycleTests(unittest.TestCase):
    def test_finished_old_scan_does_not_clear_the_current_scan(self) -> None:
        old_thread = object()
        current_thread = object()
        current_worker = object()
        cancel_event = object()
        dismiss_progress = Mock()
        owner = SimpleNamespace(
            _sp_scan_thread=current_thread,
            _sp_scan_worker=current_worker,
            _sp_scan_cancel_event=cancel_event,
            _sp_scan_in_progress=True,
            sender=lambda: old_thread,
            _dismiss_sp_scan_progress_ui=dismiss_progress,
        )

        ScanWorkerHooksMixin._on_sp_scan_thread_finished(owner)

        self.assertTrue(owner._sp_scan_in_progress)
        self.assertIs(owner._sp_scan_thread, current_thread)
        dismiss_progress.assert_not_called()

        owner.sender = lambda: current_thread
        ScanWorkerHooksMixin._on_sp_scan_thread_finished(owner)

        self.assertFalse(owner._sp_scan_in_progress)
        self.assertIsNone(owner._sp_scan_thread)
        self.assertIsNone(owner._sp_scan_worker)
        self.assertIsNone(owner._sp_scan_cancel_event)
        dismiss_progress.assert_called_once()

    def test_only_a_completed_sp_scan_resumes_queued_remux(self) -> None:
        for completed in (True, False):
            with self.subTest(completed=completed):
                thread = object()
                owner = SimpleNamespace(
                    _sp_scan_thread=thread, sender=lambda: thread,
                    _sp_scan_completed=completed, _sp_scan_pending_function_id=3,
                    _dismiss_sp_scan_progress_ui=Mock(), _reset_exe_button=Mock(),
                    get_selected_function_id=lambda: 3, main=Mock(),
                )
                with patch('src.runtime.gui_runtime_split.scan_and_worker_hooks.QTimer.singleShot') as schedule:
                    ScanWorkerHooksMixin._on_sp_scan_thread_finished(owner)

                self.assertIsNone(owner._sp_scan_pending_function_id)
                owner.main.assert_not_called()
                if completed:
                    schedule.assert_called_once_with(0, owner.main)
                else:
                    schedule.assert_not_called()


if __name__ == "__main__":
    unittest.main()
