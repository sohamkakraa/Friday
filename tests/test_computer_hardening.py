from __future__ import annotations

import json
import os
import stat
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from friday.core import execution
from friday.core.computer_session import (
    ComputerTarget,
    NativeComputerSession,
    SessionActionOutcome,
    SessionObservation,
)
from friday.core.computer_types import PermissionSnapshot, PermissionState
from friday.tools import computer_use
from friday.tools import native_computer_helper as helper_module
from friday.tools.native_computer_helper import (
    NativeComputerHelper,
    NativeComputerHelperProtocolError,
    NativeComputerHelperTimeout,
)


TARGET = ComputerTarget(
    "42:7",
    42,
    7,
    "Fixture",
    "Fixture Window",
    0,
    0,
    400,
    300,
    False,
)
GRANTED = PermissionSnapshot(
    PermissionState.GRANTED,
    PermissionState.GRANTED,
    PermissionState.GRANTED,
)


def make_helper_script(directory: Path, body: str) -> Path:
    path = directory / "fake-helper"
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        "def reply(request, result=None, error=None):\n"
        "    payload = {'id': request.get('id', ''), 'ok': error is None}\n"
        "    payload['result' if error is None else 'error'] = result if error is None else error\n"
        "    print(json.dumps(payload, separators=(',', ':')), flush=True)\n"
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        "    method = request.get('method')\n"
        "    if method == 'health':\n"
        "        reply(request, {'service': 'FridayComputerHelper', "
        "'version': 'test', 'protocolVersion': 1, "
        "'transport': 'parent-process stdio'})\n"
        "        continue\n"
        + textwrap.indent(textwrap.dedent(body).strip() + "\n", "    "),
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def foreground_patches(response: dict[str, object], *, configured_steps: int = 20):
    settings = SimpleNamespace(
        computer_use_model="test-model",
        computer_use_screenshot_width=800,
        computer_use_max_steps=configured_steps,
        computer_use_mode="foreground",
    )
    return (
        patch("friday.core.settings.get", return_value=settings),
        patch.object(computer_use, "permission_snapshot", return_value=GRANTED),
        patch.object(
            computer_use, "_capture_screenshot", return_value=(800, 600)
        ),
        patch.object(
            computer_use, "_maybe_downscale_png", return_value=(800, 600)
        ),
        patch.object(
            computer_use,
            "_png_to_data_url",
            return_value="data:image/png;base64,AA==",
        ),
        patch.object(computer_use, "_call_responses", return_value=response),
    )


class NativeHelperTransportTests(unittest.TestCase):
    def test_round_trip_drains_stderr_and_uses_minimal_environment(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            executable = make_helper_script(
                Path(raw),
                """
                if method == 'inspect':
                    sys.stderr.write('x' * 100000)
                    sys.stderr.flush()
                    reply(request, {'environment': dict(os.environ)})
                else:
                    reply(request, error='unexpected method')
                """,
            )
            with patch.dict(
                os.environ,
                {
                    **os.environ,
                    "OPENAI_API_KEY": "must-not-leak",
                    "FRIDAY_TEST_SECRET": "must-not-leak",
                },
            ):
                helper = NativeComputerHelper(
                    executable, response_timeout=2.0
                )
                try:
                    result = helper.call("inspect")
                finally:
                    helper.close()
        environment = result["environment"]
        self.assertNotIn("OPENAI_API_KEY", environment)
        self.assertNotIn("FRIDAY_TEST_SECRET", environment)
        self.assertEqual(
            environment["PATH"], "/usr/bin:/bin:/usr/sbin:/sbin"
        )

    def test_response_timeout_terminates_helper(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            executable = make_helper_script(
                Path(raw),
                """
                if method == 'hang':
                    time.sleep(10)
                """,
            )
            helper = NativeComputerHelper(
                executable,
                response_timeout=0.05,
                shutdown_timeout=0.05,
            )
            with self.assertRaises(NativeComputerHelperTimeout):
                helper.call("hang")
            self.assertIsNone(helper._process)

    def test_oversized_response_is_rejected_and_process_is_cleaned_up(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            executable = make_helper_script(
                Path(raw),
                """
                if method == 'large':
                    reply(request, {'blob': 'z' * 5000})
                """,
            )
            helper = NativeComputerHelper(
                executable,
                response_timeout=1.0,
                shutdown_timeout=0.05,
                max_message_bytes=1024,
            )
            with self.assertRaisesRegex(
                NativeComputerHelperProtocolError, "message-size cap"
            ):
                helper.call("large")
            self.assertIsNone(helper._process)

    def test_oversized_request_is_rejected_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            executable = make_helper_script(
                Path(raw),
                """
                if method == 'echo':
                    reply(request, request.get('params'))
                """,
            )
            helper = NativeComputerHelper(
                executable,
                response_timeout=1.0,
                max_message_bytes=1024,
            )
            try:
                helper.start()
                with self.assertRaisesRegex(
                    NativeComputerHelperProtocolError, "request exceeded"
                ):
                    helper.call("echo", {"blob": "z" * 5000})
                self.assertIsNotNone(helper._process)
            finally:
                helper.close()

    def test_protocol_version_mismatch_fails_health_check(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            executable = Path(raw) / "bad-helper"
            executable.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "for line in sys.stdin:\n"
                " r=json.loads(line); print(json.dumps({'id':r['id'],'ok':True,"
                "'result':{'service':'FridayComputerHelper','protocolVersion':99,"
                "'transport':'parent-process stdio'}}),flush=True)\n",
                encoding="utf-8",
            )
            executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
            helper = NativeComputerHelper(executable, response_timeout=1.0)
            with self.assertRaisesRegex(
                NativeComputerHelperProtocolError, "version mismatch"
            ):
                helper.start()
            self.assertIsNone(helper._process)

    def test_dev_binary_requires_explicit_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            dev_binary = Path(raw) / "FridayComputerHelper"
            dev_binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            dev_binary.chmod(dev_binary.stat().st_mode | stat.S_IXUSR)
            missing_app = Path(raw) / "missing-app-helper"
            with (
                patch.object(helper_module, "DEFAULT_APP_BINARY", missing_app),
                patch.object(helper_module, "DEFAULT_DEV_BINARY", dev_binary),
                patch.dict(os.environ, {}, clear=True),
            ):
                self.assertFalse(NativeComputerHelper().available)
                os.environ[
                    helper_module.DEV_BINARY_ENV_FLAG
                ] = "1"
                self.assertEqual(
                    NativeComputerHelper().executable, dev_binary
                )


class SessionHardeningTests(unittest.TestCase):
    class FakeHelper:
        available = True

        def __init__(self) -> None:
            self.close_calls = 0

        def close(self) -> None:
            self.close_calls += 1

    def test_session_does_not_close_caller_owned_helper(self) -> None:
        helper = self.FakeHelper()
        session = NativeComputerSession(TARGET, helper, test_mode=True)
        session.close()
        session.close()
        self.assertEqual(helper.close_calls, 0)

    def test_session_closes_helper_it_created(self) -> None:
        helper = self.FakeHelper()
        with patch(
            "friday.core.computer_session.NativeComputerHelper",
            return_value=helper,
        ):
            session = NativeComputerSession(TARGET, test_mode=True)
        session.close()
        session.close()
        self.assertEqual(helper.close_calls, 1)

    def test_focus_comparison_uses_ax_metadata(self) -> None:
        before = {
            "pid": 9,
            "bundleId": "test.app",
            "focusedWindowTitle": "One",
            "focusedElementIdentifier": "field-a",
        }
        self.assertTrue(
            NativeComputerSession._focus_preserved(before, dict(before))
        )
        self.assertFalse(
            NativeComputerSession._focus_preserved(
                before, {**before, "focusedElementIdentifier": "field-b"}
            )
        )


class ComputerUseHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        computer_use._CANCEL_EVENT.clear()
        execution.CONTROLLER.reset()

    def tearDown(self) -> None:
        computer_use._CANCEL_EVENT.clear()
        execution.CONTROLLER.reset()

    def test_foreground_tab_uses_macos_keycode_48(self) -> None:
        with patch.object(
            computer_use, "_run_osascript", return_value=(0, "", "")
        ) as run:
            computer_use._do_key(["tab"])
        self.assertIn("key code 48", run.call_args.args[0])

    def test_configured_and_per_call_step_caps_use_the_minimum(self) -> None:
        response = {
            "output": [
                {
                    "type": "computer_call",
                    "call_id": "one",
                    "actions": [{"type": "wait", "seconds": 0}],
                }
            ]
        }
        patches = foreground_patches(response, configured_steps=1)
        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
            patches[5] as responses,
        ):
            result = computer_use._delegate_ui_task_locked(
                "bounded task", None, 5, "foreground"
            )
        self.assertIn("max_steps=1", result)
        self.assertEqual(responses.call_count, 1)

    def test_action_error_is_returned_explicitly(self) -> None:
        response = {
            "output": [
                {
                    "type": "computer_call",
                    "call_id": "one",
                    "actions": [{"type": "click", "x": 10, "y": 10}],
                }
            ]
        }
        patches = foreground_patches(response)
        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
            patches[5],
            patch.object(
                computer_use,
                "_execute_action",
                side_effect=RuntimeError("synthetic dispatch failure"),
            ),
        ):
            result = computer_use._delegate_ui_task_locked(
                "click", None, 2, "foreground"
            )
        self.assertIn("action failed", result)
        self.assertIn("synthetic dispatch failure", result)
        self.assertNotIn("task complete", result)

    def test_missing_narrative_is_not_reported_as_completion(self) -> None:
        patches = foreground_patches({"output": []})
        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
            patches[5],
        ):
            result = computer_use._delegate_ui_task_locked(
                "inspect", None, 2, "foreground"
            )
        self.assertIn("status is unknown", result)
        self.assertNotIn("task complete", result)

    def test_background_uses_helper_permissions_and_always_closes(self) -> None:
        class Helper:
            def call(
                self, method: str, _params: dict[str, object] | None = None
            ) -> dict[str, object]:
                if method == "frontmostApp":
                    return {"pid": 99, "bundleId": "foreground.app"}
                if method == "permissions":
                    return {
                        "screenRecording": True,
                        "accessibility": False,
                        "postEvents": True,
                    }
                raise AssertionError(method)

        class Session:
            closed = False

            @staticmethod
            def discover(**_kwargs: object) -> list[ComputerTarget]:
                return [TARGET]

            def __init__(self, target: ComputerTarget, **_kwargs: object) -> None:
                self.target = target
                self.helper = Helper()

            def close(self) -> None:
                type(self).closed = True

        settings = SimpleNamespace(
            computer_use_model="test",
            computer_use_screenshot_width=800,
            computer_use_max_steps=5,
            computer_use_mode="background",
        )
        with (
            patch("friday.core.settings.get", return_value=settings),
            patch.object(computer_use, "NativeComputerSession", Session),
            patch.object(computer_use, "permission_snapshot") as local_permissions,
        ):
            result = computer_use._delegate_ui_task_locked(
                "inspect", "Fixture", 2, "background"
            )
        self.assertIn("FridayComputerHelper", result)
        self.assertIn("Accessibility", result)
        self.assertTrue(Session.closed)
        local_permissions.assert_not_called()

    def test_background_preflights_helper_before_window_discovery(self) -> None:
        class Session:
            @staticmethod
            def permissions() -> dict[str, bool]:
                return {
                    "screenRecording": False,
                    "accessibility": True,
                    "postEvents": True,
                }

            @staticmethod
            def discover(**_kwargs: object) -> list[ComputerTarget]:
                raise AssertionError("discovery must not run without permission")

        settings = SimpleNamespace(
            computer_use_model="test",
            computer_use_screenshot_width=800,
            computer_use_max_steps=5,
            computer_use_mode="background",
        )
        with (
            patch("friday.core.settings.get", return_value=settings),
            patch.object(computer_use, "NativeComputerSession", Session),
        ):
            result = computer_use._delegate_ui_task_locked(
                "inspect", "Fixture", 2, "background"
            )
        self.assertIn("Screen Recording", result)

    def test_background_recaptures_after_every_action(self) -> None:
        class Helper:
            def call(
                self, method: str, _params: dict[str, object] | None = None
            ) -> dict[str, object]:
                if method == "frontmostApp":
                    return {"pid": 99, "bundleId": "foreground.app"}
                if method == "permissions":
                    return {
                        "screenRecording": True,
                        "accessibility": True,
                        "postEvents": True,
                    }
                raise AssertionError(method)

        class Session:
            observations = 0
            closed = False

            @staticmethod
            def discover(**_kwargs: object) -> list[ComputerTarget]:
                return [TARGET]

            def __init__(self, target: ComputerTarget, **_kwargs: object) -> None:
                self.target = target
                self.helper = Helper()

            def observe(self, **_kwargs: object) -> SessionObservation:
                type(self).observations += 1
                handle, path = tempfile.mkstemp(suffix=".png")
                os.close(handle)
                return SessionObservation(
                    f"observation-{self.observations}",
                    self.target,
                    (),
                    path,
                    800,
                    600,
                    str(self.observations),
                )

            def execute_visual_action(
                self, _action: dict[str, object], _observation: SessionObservation,
                **_kwargs: object
            ) -> SessionActionOutcome:
                return SessionActionOutcome(
                    "background_pixel",
                    {"deliveryVerified": False},
                    {"pid": 99},
                    {"pid": 99},
                    True,
                    True,
                    "independent fixture state changed",
                    1,
                )

            def close(self) -> None:
                type(self).closed = True

        responses = [
            {
                "output": [
                    {
                        "type": "computer_call",
                        "call_id": "one",
                        "actions": [
                            {"type": "wait", "seconds": 0},
                            {"type": "wait", "seconds": 0},
                        ],
                    }
                ]
            },
            {
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {"type": "output_text", "text": "Done safely."}
                        ],
                    }
                ]
            },
        ]
        settings = SimpleNamespace(
            computer_use_model="test",
            computer_use_screenshot_width=800,
            computer_use_max_steps=5,
            computer_use_mode="background",
        )
        with (
            patch("friday.core.settings.get", return_value=settings),
            patch.object(computer_use, "NativeComputerSession", Session),
            patch.object(
                computer_use, "_maybe_downscale_png", return_value=(800, 600)
            ),
            patch.object(
                computer_use,
                "_png_to_data_url",
                return_value="data:image/png;base64,AA==",
            ),
            patch.object(
                computer_use, "_call_responses", side_effect=responses
            ),
        ):
            result = computer_use._delegate_ui_task_locked(
                "two actions", "Fixture", 3, "background"
            )
        self.assertIn("Done safely.", result)
        self.assertEqual(Session.observations, 3)
        self.assertTrue(Session.closed)


if __name__ == "__main__":
    unittest.main()
