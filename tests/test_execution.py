"""Deterministic execution-model, policy, and optional offscreen UI tests."""

from __future__ import annotations

import os
import threading
import unittest
from unittest.mock import patch

from friday.core.computer_types import (
    ComputerAction,
    DisplayInfo,
    PermissionSnapshot,
    PermissionState,
)
from friday.core.computer_session import (
    ComputerTarget,
    NativeComputerSession,
)
from friday.core import execution
from friday.core.realtime_client import TOOL_DEFINITIONS
from friday.core.tool_executor import ToolExecutor
from friday.tools import computer_use


class ExecutionStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = execution.ExecutionStore()
        self.controller = execution.ExecutionController(self.store)

    def test_plan_progress_and_verified_completion(self) -> None:
        run = self.store.propose(
            "Prepare a report",
            [
                {"id": "inspect", "title": "Inspect files", "risk": "read_only"},
                {"id": "write", "title": "Write report", "risk": "reversible"},
            ],
            "Project folder",
        )
        self.assertEqual(run.status, execution.RunStatus.RUNNING)
        self.store.update_step("inspect", status="running")
        self.store.add_evidence(
            step_id="inspect", summary="Listed 3 files", status="ok"
        )
        self.store.update_step(
            "inspect",
            status="completed",
            summary="Inspected 3 files",
            verification="verified",
        )
        self.store.update_step("write", status="running")
        finished = self.store.update_step(
            "write",
            status="completed",
            summary="Saved report",
            verification="verified",
        )
        self.assertIsNotNone(finished)
        assert finished is not None
        self.assertEqual(finished.status, execution.RunStatus.COMPLETED)
        self.assertEqual(finished.completed_steps, 2)
        self.assertEqual(finished.steps[0].evidence[0].status, "ok")

    def test_pause_takeover_resume_and_stop(self) -> None:
        self.store.propose("Act", [{"id": "one", "title": "Act"}])
        self.controller.pause()
        self.assertFalse(self.controller.wait_until_runnable(timeout=0.01))
        self.assertEqual(self.store.active_run().status, execution.RunStatus.PAUSED)
        self.controller.take_over()
        self.assertEqual(
            self.store.active_run().status, execution.RunStatus.WAITING_USER
        )
        self.controller.resume()
        self.assertTrue(self.controller.wait_until_runnable(timeout=0.01))
        self.controller.stop()
        active = self.store.active_run()
        self.assertEqual(active.status, execution.RunStatus.CANCELLED)
        self.assertEqual(active.steps[0].status, execution.StepStatus.CANCELLED)

    def test_approval_is_resolved_once(self) -> None:
        seen: list[str] = []

        def prompt(
            request_id: str,
            title: str,
            reason: str,
            risk: str,
            target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            del reason, risk, target
            seen.append(f"{request_id}:{title}")
            resolver(True, "approved")
            resolver(False, "ignored by caller state")

        self.controller.set_approval_prompt(prompt)
        approved, note = self.controller.request_approval(
            title="Send change",
            reason="External effect",
            risk="external",
        )
        self.assertTrue(approved)
        self.assertEqual(note, "approved")
        self.assertEqual(len(seen), 1)


class ToolPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        execution.STORE.clear()
        execution.CONTROLLER.reset()

    def tearDown(self) -> None:
        execution.CONTROLLER.set_approval_prompt(None)
        execution.STORE.clear()

    def test_sensitive_tool_does_not_execute_when_denied(self) -> None:
        executor = ToolExecutor()
        called = threading.Event()

        def fake_tool(**_arguments: object) -> str:
            called.set()
            return "executed"

        executor.tools["run_jxa"] = fake_tool

        def deny(
            _request_id: str,
            _title: str,
            _reason: str,
            _risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            resolver(False, "not now")

        execution.CONTROLLER.set_approval_prompt(deny)
        result = executor.execute("run_jxa", {"script": "1 + 1"})
        self.assertIn("denied", result.lower())
        self.assertFalse(called.is_set())

    def test_tool_schema_and_executor_registry_match(self) -> None:
        schema_names = {item["name"] for item in TOOL_DEFINITIONS}
        executor_names = set(ToolExecutor().tools)
        self.assertEqual(schema_names, executor_names)


class ComputerUseSafetyTests(unittest.TestCase):
    def tearDown(self) -> None:
        execution.CONTROLLER.set_approval_prompt(None)
        execution.CONTROLLER.reset()
        computer_use._CANCEL_EVENT.clear()

    def test_action_validation_rejects_unknown_type(self) -> None:
        with self.assertRaises(ValueError):
            ComputerAction.from_raw({"type": "launch_missiles"})

    def test_coordinates_are_clamped_to_target_display(self) -> None:
        with patch.object(computer_use, "_do_click") as click:
            computer_use._execute_action(
                {"type": "click", "x": 5000, "y": -20},
                scale_x=1.0,
                scale_y=1.0,
                origin_x=-1440,
                origin_y=0,
                logical_width=1440,
                logical_height=900,
            )
        click.assert_called_once_with(-1, 0, "left")

    def test_safety_check_is_denied_before_action_execution(self) -> None:
        permissions = PermissionSnapshot(
            PermissionState.GRANTED,
            PermissionState.GRANTED,
            PermissionState.GRANTED,
        )
        display = DisplayInfo(1, 0, 0, 1000, 800, 2000, 1600, True)
        response = {
            "output": [
                {
                    "type": "computer_call",
                    "call_id": "call-1",
                    "pending_safety_checks": [
                        {"id": "external", "message": "This submits a form."}
                    ],
                    "actions": [{"type": "click", "x": 10, "y": 10}],
                }
            ]
        }

        def deny(
            _request_id: str,
            _title: str,
            _reason: str,
            _risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            resolver(False, "denied in test")

        execution.CONTROLLER.set_approval_prompt(deny)
        execution.CONTROLLER.reset()
        with (
            patch.object(computer_use, "permission_snapshot", return_value=permissions),
            patch.object(computer_use, "main_display", return_value=display),
            patch.object(computer_use, "_capture_screenshot", return_value=(2000, 1600)),
            patch.object(computer_use, "_maybe_downscale_png", return_value=(1000, 800)),
            patch.object(computer_use, "_png_to_data_url", return_value="data:image/png;base64,AA=="),
            patch.object(computer_use, "_call_responses", return_value=response),
            patch.object(computer_use, "_execute_action") as execute,
        ):
            result = computer_use.delegate_ui_task("Submit the visible form", max_steps=2)
        self.assertIn("stopped before executing", result)
        execute.assert_not_called()

    def test_background_mode_refuses_locked_desktop(self) -> None:
        permissions = PermissionSnapshot(
            PermissionState.GRANTED,
            PermissionState.GRANTED,
            PermissionState.GRANTED,
        )
        target = ComputerTarget(
            "42:7", 42, 7, "Fixture", "Fixture Window",
            0, 0, 400, 300, False,
        )

        class LockedSession:
            @staticmethod
            def discover(**_kwargs: object) -> list[ComputerTarget]:
                return [target]

            def __init__(self, selected: ComputerTarget, **_kwargs: object) -> None:
                self.target = selected
                self.helper = self

            def call(self, method: str) -> dict:
                self.assert_method = method
                return {"bundleId": "com.apple.loginwindow", "pid": 1}

        with (
            patch.object(computer_use, "permission_snapshot", return_value=permissions),
            patch.object(computer_use, "NativeComputerSession", LockedSession),
        ):
            result = computer_use._delegate_ui_task_locked(
                "Inspect fixture", "Fixture", 2, "background"
            )
        self.assertIn("Mac is locked", result)


class StructuredSessionTests(unittest.TestCase):
    class FakeHelper:
        available = True

        def __init__(self) -> None:
            self.counter = 0

        def call(self, method: str, params: dict | None = None) -> dict:
            params = params or {}
            if method == "listWindows":
                return {
                    "value": [
                        {
                            "targetId": "42:7",
                            "pid": 42,
                            "windowId": 7,
                            "owner": "Fixture",
                            "title": "Fixture Window",
                            "x": 10,
                            "y": 20,
                            "width": 400,
                            "height": 300,
                            "onScreen": False,
                        }
                    ]
                }
            if method == "frontmostApp":
                return {"pid": 99, "bundleId": "test.foreground", "name": "Test"}
            if method == "snapshotAX":
                return {
                    "rootTitle": "Fixture Window",
                    "rootMatchedWindowTitle": True,
                    "elements": [
                        {
                            "path": [0],
                            "role": "AXButton",
                            "title": "Increment",
                            "identifier": "increment",
                            "value": "",
                            "actions": ["AXPress"],
                        },
                        {
                            "path": [1],
                            "role": "AXStaticText",
                            "title": "Status",
                            "identifier": "status",
                            "value": f"Counter: {self.counter}",
                            "actions": [],
                        },
                    ]
                }
            if method == "performAXAction":
                self.counter += 1
                return {"performed": "AXPress"}
            raise AssertionError(f"Unexpected helper call {method}: {params}")

        def close(self) -> None:
            return

    def test_ax_first_action_verifies_without_focus_change(self) -> None:
        helper = self.FakeHelper()
        target = ComputerTarget(
            "42:7", 42, 7, "Fixture", "Fixture Window",
            10, 20, 400, 300, False,
        )
        session = NativeComputerSession(target, helper, test_mode=True)
        observation = session.observe(include_screenshot=False)
        button = session.find_elements(observation, identifier="increment")[0]
        outcome = session.press(
            button,
            verify_identifier="status",
            verify_value_contains="Counter: 1",
        )
        self.assertEqual(outcome.route, "ax")
        self.assertTrue(outcome.verified)
        self.assertTrue(outcome.focus_preserved)

    def test_recent_user_activity_in_target_forces_takeover(self) -> None:
        class ActiveTargetHelper(self.FakeHelper):
            def call(self, method: str, params: dict | None = None) -> dict:
                if method == "frontmostApp":
                    return {"pid": 42, "bundleId": "fixture", "name": "Fixture"}
                if method == "userActivity":
                    return {"idleSeconds": 0.01}
                return super().call(method, params)

        helper = ActiveTargetHelper()
        target = ComputerTarget(
            "42:7", 42, 7, "Fixture", "Fixture Window",
            10, 20, 400, 300, True,
        )
        session = NativeComputerSession(target, helper, test_mode=False)
        observation = session.observe(include_screenshot=False)
        button = session.find_elements(observation, identifier="increment")[0]
        with self.assertRaisesRegex(RuntimeError, "yielded"):
            session.press(button)


try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    from friday.ui.overlay import FridayOverlay

    HAS_QT = True
except ModuleNotFoundError:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PyQt6 is not installed in this test environment")
class OffscreenOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        execution.STORE.clear()
        self.overlay = FridayOverlay()
        self.overlay.show()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.overlay.close()
        execution.STORE.clear()

    def test_capsule_expansion_and_stop_visibility(self) -> None:
        self.assertFalse(self.overlay._expanded)
        self.assertFalse(self.overlay.capsule.stop_button.isVisible())
        self.overlay.set_status("thinking")
        self.assertTrue(self.overlay.capsule.stop_button.isVisible())
        self.overlay.set_expanded(True)
        self.app.processEvents()
        self.assertTrue(self.overlay._expanded)
        self.assertTrue(self.overlay.execution_sheet.isVisible())

    def test_active_step_reaches_capsule(self) -> None:
        execution.STORE.propose(
            "Test run",
            [{"id": "inspect", "title": "Inspect window", "risk": "read_only"}],
            "Finder",
        )
        self.app.processEvents()
        self.assertEqual(self.overlay.capsule.primary_label.text(), "Inspect window")
        self.assertIn("Finder", self.overlay.capsule.secondary_label.text())

    def test_approval_forces_expansion_and_resolves_queue(self) -> None:
        decisions: list[tuple[bool, str]] = []
        self.overlay.register_execution_approval_resolver(
            "approval-1", lambda approved, note: decisions.append((approved, note))
        )
        self.overlay.execution_approval_request_signal.emit(
            "approval-1",
            "Submit form?",
            "This changes external state.",
            "external",
            "Safari",
        )
        self.app.processEvents()
        self.assertTrue(self.overlay._expanded)
        self.assertTrue(self.overlay.execution_sheet._approval_panel.isVisible())
        self.assertTrue(self.overlay.execution_sheet.approve_button.isVisible())
        self.assertTrue(self.overlay.execution_sheet.deny_button.isVisible())
        self.assertEqual(self.overlay.height(), 470)
        self.overlay.execution_sheet._resolve_approval(True)
        self.app.processEvents()
        self.assertEqual(decisions, [(True, "")])


if __name__ == "__main__":
    unittest.main()
