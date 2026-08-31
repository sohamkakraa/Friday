from __future__ import annotations

import os
import time
import unittest
from unittest.mock import patch

from friday.core.computer_session import (
    ComputerTarget,
    NativeComputerSession,
    SessionObservation,
)


class BackgroundDriverRoutingTests(unittest.TestCase):
    def test_verified_evidence_is_rejected_when_foreground_focus_changes(
        self,
    ) -> None:
        target = ComputerTarget(
            "42:7", 42, 7, "Fixture", "Fixture Window",
            0, 0, 400, 300, False,
        )

        class Helper:
            available = True

            def close(self) -> None:
                return

        session = NativeComputerSession(target, Helper(), test_mode=True)
        with patch.object(
            session,
            "_frontmost",
            return_value={"pid": 42, "bundleId": "target.app"},
        ):
            outcome = session._outcome(
                route="background_driver",
                result={"deliveryVerified": True},
                before={"pid": 99, "bundleId": "employee.app"},
                started=time.perf_counter(),
                verified=True,
                verification="driver evidence",
            )
        self.assertFalse(outcome.focus_preserved)
        self.assertFalse(outcome.verified)
        self.assertIn("changed foreground focus", outcome.verification)

    def test_verified_driver_click_uses_model_screenshot_coordinates(self) -> None:
        target = ComputerTarget(
            "42:7",
            42,
            7,
            "Fixture",
            "Fixture Window",
            10,
            20,
            400,
            300,
            False,
        )

        class Helper:
            available = True

            def __init__(self) -> None:
                self.calls: list[tuple[str, dict]] = []

            def call(self, method: str, params: dict | None = None) -> dict:
                params = params or {}
                self.calls.append((method, params))
                if method == "listWindows":
                    return {
                        "value": [
                            {
                                "targetId": target.target_id,
                                "pid": target.pid,
                                "windowId": target.window_id,
                                "owner": target.owner,
                                "title": target.title,
                                "x": target.x,
                                "y": target.y,
                                "width": target.width,
                                "height": target.height,
                                "onScreen": target.on_screen,
                            }
                        ]
                    }
                if method == "frontmostApp":
                    return {"pid": 99, "bundleId": "employee.app"}
                if method == "backgroundClick":
                    return {
                        "driver": "BackgroundComputerUseKit",
                        "deliveryVerified": True,
                        "classification": "success",
                        "summary": "verified target state",
                    }
                raise AssertionError(method)

            def close(self) -> None:
                return

        helper = Helper()
        session = NativeComputerSession(target, helper, test_mode=True)
        before = SessionObservation(
            "before",
            target,
            (),
            "",
            890,
            768,
            "before-hash",
            action_context={
                "driverWindowId": "window-token",
                "stateToken": "state-token",
            },
        )
        after = SessionObservation(
            "after",
            target,
            (),
            "",
            890,
            768,
            "after-hash",
        )

        with (
            patch.dict(
                os.environ,
                {"FRIDAY_ENABLE_PRIVATE_BACKGROUND_DRIVER": "1"},
            ),
            patch.object(session, "observe", return_value=after),
        ):
            outcome = session.execute_visual_action(
                {"type": "click", "x": 240, "y": 180},
                before,
            )

        driver_call = next(
            params
            for method, params in helper.calls
            if method == "backgroundClick"
        )
        self.assertEqual(driver_call["x"], 240.0)
        self.assertEqual(driver_call["y"], 180.0)
        self.assertEqual(outcome.route, "background_driver")
        self.assertTrue(outcome.verified)
        self.assertIn("verified target state", outcome.verification)


if __name__ == "__main__":
    unittest.main()
