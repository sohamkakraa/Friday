from __future__ import annotations

import os
import sys
import threading
import time
import unittest

from friday.core.process_supervisor import (
    ProcessCancelled,
    ProcessSupervisor,
    minimal_environment,
)


class ProcessSupervisorTests(unittest.TestCase):
    def test_minimal_environment_drops_credentials(self) -> None:
        original = os.environ.get("FRIDAY_TEST_SECRET")
        os.environ["FRIDAY_TEST_SECRET"] = "do-not-inherit"
        try:
            env = minimal_environment()
        finally:
            if original is None:
                os.environ.pop("FRIDAY_TEST_SECRET", None)
            else:
                os.environ["FRIDAY_TEST_SECRET"] = original
        self.assertNotIn("FRIDAY_TEST_SECRET", env)
        self.assertIn("PATH", env)

    def test_cancel_all_terminates_active_process(self) -> None:
        supervisor = ProcessSupervisor()
        outcome: list[BaseException | str] = []

        def run() -> None:
            try:
                supervisor.run(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    timeout=35,
                )
                outcome.append("completed")
            except BaseException as exc:  # noqa: BLE001 - assertion capture
                outcome.append(exc)

        worker = threading.Thread(target=run)
        worker.start()
        deadline = time.monotonic() + 3
        while supervisor.active_count == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(supervisor.active_count, 1)
        supervisor.cancel_all()
        worker.join(timeout=2)

        self.assertFalse(worker.is_alive())
        self.assertTrue(outcome)
        self.assertIsInstance(outcome[0], ProcessCancelled)
        self.assertEqual(supervisor.active_count, 0)

    def test_output_is_bounded(self) -> None:
        supervisor = ProcessSupervisor(max_output_chars=4_000)
        result = supervisor.run(
            [sys.executable, "-c", "print('x' * 10000)"],
            timeout=5,
        )
        self.assertLess(len(result.stdout), 4_100)
        self.assertIn("characters omitted", result.stdout)


if __name__ == "__main__":
    unittest.main()
