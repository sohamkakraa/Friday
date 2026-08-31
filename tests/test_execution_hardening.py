"""Hermetic tests for execution cancellation and tool safety policy."""

from __future__ import annotations

import json
import threading
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from friday.core import execution
from friday.core.tool_executor import ToolExecutor
from friday.core.tool_specs import (
    TOOL_SPECS,
    Effect,
    ExecutionLane,
    get_tool_spec,
)


class ToolSpecificationHardeningTests(unittest.TestCase):
    def test_executor_registry_has_exact_explicit_spec_coverage(self) -> None:
        self.assertEqual(set(ToolExecutor().tools), set(TOOL_SPECS))
        with self.assertRaisesRegex(KeyError, "no explicit"):
            get_tool_spec("unclassified_tool")

    def test_required_mutations_need_approval(self) -> None:
        required = {
            "perform_ui_action",
            "start_terminal_session",
            "write_file",
            "set_clipboard",
            "remember_context",
            "quit_app",
        }
        self.assertTrue(all(get_tool_spec(name).approval for name in required))

    def test_read_only_tools_do_not_need_approval(self) -> None:
        read_only = {
            "search_web",
            "fetch_url",
            "recall_context",
            "inspect_context",
            "list_files",
            "read_file",
            "find_files",
            "get_current_tab",
            "get_open_tabs",
            "get_running_apps",
            "get_frontmost_app",
            "get_clipboard",
            "take_screenshot",
            "get_system_info",
            "get_current_datetime",
            "read_ui_tree",
            "get_terminal_output",
        }
        for name in read_only:
            spec = get_tool_spec(name)
            self.assertEqual(spec.effect, Effect.READ, name)
            self.assertFalse(spec.approval, name)

    def test_unclassified_registered_tool_is_rejected_without_dispatch(self) -> None:
        executor = ToolExecutor()
        called = threading.Event()

        def unclassified(**_arguments: object) -> str:
            called.set()
            return "unsafe"

        executor.tools["unclassified_tool"] = unclassified
        result = executor.execute("unclassified_tool", {})
        self.assertIn("no explicit execution safety classification", result)
        self.assertFalse(called.is_set())


class ToolExecutorCancellationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = execution.ExecutionStore()
        self.controller = execution.ExecutionController(self.store)
        self.executor = ToolExecutor()

    def test_stopped_controller_rejects_before_dispatch(self) -> None:
        called = threading.Event()
        self.executor.tools["get_current_datetime"] = lambda: (
            called.set() or "executed"
        )
        self.controller.stop()

        with patch.object(execution, "CONTROLLER", self.controller):
            result = self.executor.execute("get_current_datetime", {})

        self.assertIn("cancelled before", result)
        self.assertFalse(called.is_set())

    def test_stop_after_approval_is_rechecked_before_dispatch(self) -> None:
        called = threading.Event()
        self.executor.tools["perform_ui_action"] = lambda **_arguments: (
            called.set() or "executed"
        )

        def approve_then_stop(
            _request_id: str,
            _title: str,
            _reason: str,
            _risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            resolver(True, "approved")
            self.controller.stop()

        self.controller.set_approval_prompt(approve_then_stop)
        with (
            patch.object(execution, "CONTROLLER", self.controller),
            patch(
                "friday.core.settings.get",
                return_value=SimpleNamespace(auto_approve_actions=False),
            ),
        ):
            result = self.executor.execute(
                "perform_ui_action", {"app": "Fixture", "title": "Save"}
            )

        self.assertIn("cancelled before", result)
        self.assertFalse(called.is_set())

    def test_read_only_dispatch_does_not_request_approval(self) -> None:
        self.executor.tools["get_current_datetime"] = lambda: "now"
        with patch.object(execution, "CONTROLLER", self.controller):
            result = self.executor.execute("get_current_datetime", {})
        self.assertEqual(result, "now")

    def test_denied_mutation_does_not_dispatch(self) -> None:
        called = threading.Event()
        self.executor.tools["write_file"] = lambda **_arguments: (
            called.set() or "written"
        )

        def deny(
            _request_id: str,
            _title: str,
            _reason: str,
            _risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            resolver(False, "denied")

        self.controller.set_approval_prompt(deny)
        policy = SimpleNamespace(auto_approve_actions=False)
        with (
            patch.object(execution, "CONTROLLER", self.controller),
            patch("friday.core.settings.get", return_value=policy),
        ):
            result = self.executor.execute(
                "write_file", {"path": "/tmp/fixture", "content": "data"}
            )

        self.assertIn("denied", result)
        self.assertFalse(called.is_set())

    def test_delegate_foreground_mode_uses_shared_foreground_lease(self) -> None:
        owners: list[str] = []
        self.executor.tools["delegate_ui_task"] = lambda **_arguments: "done"

        def approve(
            _request_id: str,
            _title: str,
            _reason: str,
            _risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            resolver(True, "approved")

        @contextmanager
        def acquire(owner: str):
            owners.append(owner)
            yield

        self.controller.set_approval_prompt(approve)
        with (
            patch.object(execution, "CONTROLLER", self.controller),
            patch(
                "friday.core.tool_executor.LEASE.acquire",
                side_effect=acquire,
            ),
        ):
            result = self.executor.execute(
                "delegate_ui_task",
                {"goal": "Inspect fixture", "mode": "foreground"},
            )

        self.assertEqual(result, "done")
        self.assertEqual(owners, ["delegate_ui_task"])
        self.assertEqual(
            get_tool_spec("delegate_ui_task").lane,
            ExecutionLane.TARGETED_BACKGROUND,
        )


class ExecutionControllerHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = execution.ExecutionStore()
        self.store.propose("Fixture", [{"id": "one", "title": "Act"}])
        self.controller = execution.ExecutionController(self.store)

    def test_stop_invalidates_and_wakes_pending_approval(self) -> None:
        prompt_seen = threading.Event()
        late_resolvers: list[execution.ApprovalResolver] = []
        outcome: list[tuple[bool, str]] = []

        def hold(
            _request_id: str,
            _title: str,
            _reason: str,
            _risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            late_resolvers.append(resolver)
            prompt_seen.set()

        self.controller.set_approval_prompt(hold)

        with patch(
            "friday.core.settings.get",
            return_value=SimpleNamespace(auto_approve_actions=False),
        ):
            thread = threading.Thread(
                target=lambda: outcome.append(
                    self.controller.request_approval(
                        title="Mutate",
                        reason="Fixture",
                        risk="sensitive",
                        timeout_seconds=10.0,
                    )
                )
            )
            thread.start()
            self.assertTrue(prompt_seen.wait(1.0))
            self.controller.stop()
            thread.join(1.0)

        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome, [(False, "Execution was stopped or superseded.")])
        late_resolvers[0](True, "too late")
        self.assertEqual(outcome, [(False, "Execution was stopped or superseded.")])

    def test_resume_does_not_resurrect_stopped_controller(self) -> None:
        self.controller.stop()
        self.assertFalse(self.controller.resume())
        self.assertTrue(self.controller.is_stopped())
        self.assertFalse(self.controller.wait_until_runnable(timeout=0.01))
        self.assertEqual(
            self.store.active_run().status,
            execution.RunStatus.CANCELLED,
        )

    def test_generation_rejects_stale_result_commits(self) -> None:
        stale_generation = self.controller.capture_generation()
        current_generation = self.controller.reset()
        committed: list[str] = []

        self.assertNotEqual(stale_generation, current_generation)
        self.assertFalse(
            self.controller.commit_if_current(
                stale_generation, lambda: committed.append("stale")
            )
        )
        self.assertTrue(
            self.controller.commit_if_current(
                current_generation, lambda: committed.append("current")
            )
        )
        self.assertEqual(committed, ["current"])
        self.controller.stop()
        self.assertTrue(self.controller.is_cancelled(current_generation))

    def test_trusted_mode_auto_approves_non_destructive_effects(self) -> None:
        prompted_risks: list[str] = []

        def deny(
            _request_id: str,
            _title: str,
            _reason: str,
            risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            prompted_risks.append(risk)
            resolver(False, "manual approval required")

        self.controller.set_approval_prompt(deny)
        policy = SimpleNamespace(auto_approve_actions=True)
        with patch("friday.core.settings.get", return_value=policy):
            reversible = self.controller.request_approval(
                title="Reversible",
                reason="Fixture",
                risk="reversible",
            )
            decisions = [
                self.controller.request_approval(
                    title=risk.title(),
                    reason="Fixture",
                    risk=risk,
                )
                for risk in ("sensitive", "external", "visual", "destructive")
            ]

        self.assertTrue(reversible[0])
        self.assertEqual(prompted_risks, ["destructive"])
        self.assertTrue(all(approved for approved, _note in decisions[:3]))
        self.assertFalse(decisions[-1][0])


class PlanApprovalCancellationTests(unittest.TestCase):
    def setUp(self) -> None:
        execution.STORE.clear()
        execution.CONTROLLER.reset()

    def tearDown(self) -> None:
        execution.CONTROLLER.set_approval_prompt(None)
        execution.CONTROLLER.reset()
        execution.STORE.clear()

    def test_stop_after_plan_answer_prevents_marking_approved(self) -> None:
        def approve_then_stop(
            _request_id: str,
            _title: str,
            _reason: str,
            _risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            resolver(True, "approved")
            execution.CONTROLLER.stop()

        execution.CONTROLLER.set_approval_prompt(approve_then_stop)
        with patch(
            "friday.core.settings.get",
            return_value=SimpleNamespace(auto_approve_actions=False),
        ):
            payload = json.loads(
                execution.propose_execution_plan(
                    "Change fixture",
                    [
                        {
                            "id": "mutate",
                            "title": "Mutate fixture",
                            "risk": "external",
                        }
                    ],
                )
            )
        active = execution.STORE.active_run()

        self.assertEqual(payload["status"], "denied")
        self.assertIsNotNone(active)
        assert active is not None
        self.assertFalse(active.approved)
        self.assertEqual(active.status, execution.RunStatus.CANCELLED)


if __name__ == "__main__":
    unittest.main()
