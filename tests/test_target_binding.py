from __future__ import annotations

import unittest
from unittest.mock import patch

from friday.core import execution
from friday.core.tool_executor import ToolExecutor


class TargetBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        execution.STORE.clear()
        execution.CONTROLLER.reset()

    def tearDown(self) -> None:
        execution.CONTROLLER.set_approval_prompt(None)
        execution.STORE.clear()

    def test_browser_mutation_rejects_tab_changed_after_approval(self) -> None:
        executor = ToolExecutor()
        executed = False

        def mutate(**_arguments: object) -> str:
            nonlocal executed
            executed = True
            return "mutated"

        executor.tools["run_browser_js"] = mutate

        def approve(
            _request_id: str,
            _title: str,
            _reason: str,
            _risk: str,
            _target: str,
            resolver: execution.ApprovalResolver,
        ) -> None:
            resolver(True, "")

        execution.CONTROLLER.set_approval_prompt(approve)
        with patch(
            "friday.core.tool_executor.browser.get_current_tab",
            side_effect=[
                "Safari current tab: https://one.example/",
                "Safari current tab: https://two.example/",
            ],
        ):
            result = executor.execute(
                "run_browser_js",
                {"script": "document.body.innerText", "browser": "Safari"},
            )

        self.assertIn("target changed", result)
        self.assertFalse(executed)


if __name__ == "__main__":
    unittest.main()
