from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication

    from friday.ui.overlay import FridayOverlay

    HAS_QT = True
except ModuleNotFoundError:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PyQt6 is not installed")
class PromptCancellationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_stop_clears_and_denies_pending_approvals(self) -> None:
        overlay = FridayOverlay()
        overlay.show()
        self.app.processEvents()
        decisions: list[tuple[bool, str]] = []
        overlay.register_execution_approval_resolver(
            "approval",
            lambda approved, note: decisions.append((approved, note)),
        )
        overlay.execution_approval_request_signal.emit(
            "approval",
            "Action",
            "Reason",
            "external",
            "Target",
        )
        self.app.processEvents()
        self.assertTrue(overlay.execution_sheet._approval_panel.isVisible())

        overlay.cancel_pending_prompts()
        self.app.processEvents()

        self.assertEqual(decisions, [(False, "Cancelled by STOP")])
        self.assertFalse(overlay.execution_sheet._approval_panel.isVisible())
        self.assertEqual(overlay._pending_execution_resolvers, {})
        overlay.close()

    def test_capsule_and_mic_controls_handle_real_mouse_clicks(self) -> None:
        overlay = FridayOverlay()
        overlay.show()
        self.app.processEvents()
        mute_states: list[bool] = []
        overlay.mute_toggled.connect(mute_states.append)

        self.assertIsNotNone(overlay.mute_button)
        QTest.mouseClick(
            overlay.mute_button,
            Qt.MouseButton.LeftButton,
        )
        self.app.processEvents()
        self.assertEqual(mute_states, [False])
        self.assertFalse(overlay.is_muted())

        self.assertFalse(overlay._expanded)
        QTest.mouseClick(
            overlay.capsule,
            Qt.MouseButton.LeftButton,
        )
        self.app.processEvents()
        self.assertTrue(overlay._expanded)
        self.assertTrue(overlay.execution_sheet.isVisible())
        overlay.close()


if __name__ == "__main__":
    unittest.main()
