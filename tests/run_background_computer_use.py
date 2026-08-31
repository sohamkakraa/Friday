#!/usr/bin/env python3
"""Opt-in, non-destructive macOS background computer-use validation."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from friday.core import execution  # noqa: E402
from friday.core.computer_session import (  # noqa: E402
    NativeComputerSession,
)
from friday.tools.native_computer_helper import NativeComputerHelper  # noqa: E402
from friday.tools.system import perform_ui_action, read_ui_tree  # noqa: E402


FIXTURE_BINARY = (
    ROOT
    / "native"
    / "ComputerUseFixture"
    / "dist"
    / "ComputerUseFixture.app"
    / "Contents"
    / "MacOS"
    / "ComputerUseFixture"
)


def wait_for_json(path: Path, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            last_error = exc
            time.sleep(0.1)
    raise TimeoutError(f"Fixture state did not become ready: {last_error}")


def wait_for_value(
    path: Path, key: str, expected: Any, timeout: float = 5.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = wait_for_json(path, timeout=1.0)
        if last.get(key) == expected:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Expected {key}={expected!r}; last state was {last}")


def wait_for_state(
    path: Path,
    predicate: Any,
    description: str,
    timeout: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = wait_for_json(path, timeout=1.0)
        if predicate(last):
            return last
        time.sleep(0.1)
    raise AssertionError(f"Expected {description}; last state was {last}")


def purple_target(path: str) -> tuple[float, float]:
    from PIL import Image

    with Image.open(path).convert("RGB") as image:
        points = []
        for y in range(image.height):
            for x in range(image.width):
                red, green, blue = image.getpixel((x, y))
                if blue > 120 and red > 80 and blue > green * 1.25:
                    points.append((x, y))
        if not points:
            raise AssertionError("Could not locate the visual-only purple target.")
        return (
            sum(point[0] for point in points) / len(points),
            sum(point[1] for point in points) / len(points),
        )


def run() -> dict[str, Any]:
    if not FIXTURE_BINARY.exists():
        raise RuntimeError(
            "Fixture app is not built. Run native/ComputerUseFixture/build_app.sh."
        )
    state_path = Path(tempfile.gettempdir()) / (
        f"friday-computer-use-fixture-{time.time_ns()}.json"
    )
    helper = NativeComputerHelper()
    user_frontmost = helper.call("frontmostApp")
    fixture = subprocess.Popen(
        [str(FIXTURE_BINARY), "--state-path", str(state_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    session: NativeComputerSession | None = None
    observation_paths: set[str] = set()
    report: dict[str, Any] = {
        "started_at": time.time(),
        "fixture_pid": fixture.pid,
        "checks": [],
        "skipped": [],
        "user_frontmost_before_fixture": user_frontmost,
    }
    try:
        initial = wait_for_json(state_path)
        pid = int(initial["pid"])
        report["fixture_pid"] = pid
        report["helper_health"] = helper.health
        report["permissions"] = helper.call("permissions")
        report["displays"] = helper.call("listDisplays").get("value") or []
        report["frontmost_before"] = helper.call("frontmostApp")
        report["locked"] = (
            report["frontmost_before"].get("bundleId") == "com.apple.loginwindow"
        )
        report["checks"].append(
            {
                "name": "helper-protocol-health",
                "required": True,
                "passed": report["helper_health"] is not None
                and report["helper_health"].get("service")
                == "FridayComputerHelper"
                and report["helper_health"].get("protocolVersion") == 1,
                "health": report["helper_health"],
            }
        )
        report["checks"].append(
            {
                "name": "helper-reported-permissions",
                "required": True,
                "passed": all(
                    report["permissions"].get(key) is True
                    for key in ("screenRecording", "accessibility", "postEvents")
                ),
                "permissions": report["permissions"],
            }
        )

        targets = [
            target
            for target in NativeComputerSession.discover(
                title="Friday Computer Use Fixture", helper=helper
            )
            if target.pid == pid and target.title == "Friday Computer Use Fixture"
        ]
        if not targets:
            report["skipped"].append(
                "AX/window target unavailable; the desktop may be locked."
            )
            return report
        if report["locked"]:
            report["skipped"].append(
                "Active desktop is locked. Friday intentionally does not implement "
                "Codex-style authorization-plugin unlock."
            )
            return report
        ax_ready = False
        for attempt in range(10):
            try:
                warm = helper.call(
                    "snapshotAX",
                    {
                        "pid": pid,
                        "windowTitle": "Friday Computer Use Fixture",
                        "windowX": targets[0].x,
                        "windowY": targets[0].y,
                        "windowWidth": targets[0].width,
                        "windowHeight": targets[0].height,
                        "root": "focusedWindow",
                        "maxDepth": 3,
                        "maxElements": 50,
                    },
                )
                ax_ready = bool(warm.get("elements"))
                if ax_ready:
                    break
            except Exception:
                pass
            time.sleep(0.1 * (attempt + 1))
        report["checks"].append(
            {
                "name": "fixture-ax-ready-before-backgrounding",
                "required": True,
                "passed": ax_ready,
            }
        )
        if not ax_ready:
            return report
        original_pid = int(user_frontmost.get("pid") or 0)
        if original_pid and original_pid != pid:
            original_name = str(user_frontmost.get("name") or "")
            if original_name:
                subprocess.run(
                    ["open", "-a", original_name],
                    check=False,
                    capture_output=True,
                )
                time.sleep(0.8)
            if helper.call("frontmostApp").get("pid") != original_pid:
                helper.call("activateApp", {"pid": original_pid})
                time.sleep(0.4)
        baseline_frontmost = helper.call("frontmostApp")
        report["interaction_focus_baseline"] = baseline_frontmost
        report["checks"].append(
            {
                "name": "background-target-not-frontmost",
                "required": True,
                "passed": int(baseline_frontmost.get("pid") or 0) != pid,
                "focus_metadata": baseline_frontmost,
            }
        )
        report["checks"].append(
            {
                "name": "foreground-focus-ax-metadata",
                "required": False,
                "passed": bool(baseline_frontmost.get("focusedWindowTitle"))
                or bool(baseline_frontmost.get("focusedElementRole")),
                "focus_metadata": baseline_frontmost,
            }
        )

        report["checks"].append(
            {
                "name": "multi-display-metadata",
                "required": True,
                "passed": bool(report["displays"])
                and all(
                    display.get("widthPixels")
                    and display.get("widthPoints")
                    for display in report["displays"]
                ),
                "display_count": len(report["displays"]),
            }
        )

        session = NativeComputerSession(targets[0], helper, test_mode=True)
        try:
            observation = session.observe(include_screenshot=True)
        except Exception as exc:
            report["checks"].append(
                {
                    "name": "background-ax-after-deactivation",
                    "required": False,
                    "passed": False,
                    "error_type": type(exc).__name__,
                }
            )
            report["skipped"].append(
                "The app did not expose a stable AX window after deactivation; "
                "production must use supervised foreground or isolation."
            )
            return report
        observation_paths.add(observation.screenshot_path)
        report["checks"].append(
            {
                "name": "window-observation",
                "required": True,
                "passed": bool(observation.screenshot_path),
                "elements": len(observation.elements),
                "screenshot": [
                    observation.screenshot_width,
                    observation.screenshot_height,
                ],
                "target_on_screen": observation.target.on_screen,
            }
        )
        increment = session.find_elements(
            observation, identifier="increment-counter"
        )
        text_fields = session.find_elements(
            observation, identifier="fixture-text"
        )
        destructive = session.find_elements(
            observation, identifier="destructive-action"
        )
        if not increment or not text_fields:
            report["skipped"].append(
                "Fixture AX controls are unavailable; unlock the active desktop and rerun."
            )
            return report

        focus_before = helper.call("frontmostApp")

        counter_outcome = session.press(
            increment[0],
            verify_identifier="fixture-status",
            verify_value_contains="Counter: 1",
        )
        counter_state_verified = False
        try:
            wait_for_value(state_path, "counter", 1)
            counter_state_verified = True
        except AssertionError:
            pass
        report["checks"].append(
            {
                "name": "background-ax-press",
                "required": True,
                "passed": counter_outcome.verified
                and counter_outcome.focus_preserved
                and counter_state_verified,
                "state_verified": counter_state_verified,
                "outcome": asdict(counter_outcome),
            }
        )

        native_tree_result = read_ui_tree(
            "Computer Use Fixture", max_elements=200, max_depth=10
        )
        try:
            native_tree = json.loads(native_tree_result)
        except json.JSONDecodeError:
            native_tree = {"raw": native_tree_result}
        report["checks"].append(
            {
                "name": "model-facing-native-ui-tree",
                "required": True,
                "passed": native_tree.get("provider") == "native_ax"
                and bool(native_tree.get("elements")),
                "provider": native_tree.get("provider"),
                "elements": len(native_tree.get("elements") or []),
            }
        )

        model_facing_result = perform_ui_action(
            "Computer Use Fixture",
            identifier="increment-counter",
            action="press",
            window="Friday Computer Use Fixture",
        )
        model_facing_state_verified = False
        try:
            parsed_model_facing = json.loads(model_facing_result)
            wait_for_value(state_path, "counter", 2)
            model_facing_state_verified = True
        except (json.JSONDecodeError, AssertionError):
            parsed_model_facing = {"raw": model_facing_result}
        report["checks"].append(
            {
                "name": "model-facing-perform-ui-action",
                "required": True,
                "passed": model_facing_state_verified
                and parsed_model_facing.get("provider") == "native_ax",
                "state_verified": model_facing_state_verified,
                "result": parsed_model_facing,
            }
        )

        text = "Friday ✓ café"
        text_outcome = session.set_value(text_fields[0], text)
        text_state_verified = False
        try:
            wait_for_value(state_path, "text", text)
            text_state_verified = True
        except AssertionError:
            pass
        report["checks"].append(
            {
                "name": "background-ax-unicode",
                "required": True,
                "passed": text_outcome.verified
                and text_outcome.focus_preserved
                and text_state_verified,
                "state_verified": text_state_verified,
                "outcome": asdict(text_outcome),
            }
        )

        keyboard_observation = session.observe(
            include_screenshot=True, include_ax=False
        )
        observation_paths.add(keyboard_observation.screenshot_path)
        keyboard_text = " · PID keyboard ✓"
        type_key_outcome = session.execute_visual_action(
            {"type": "type", "text": keyboard_text},
            keyboard_observation,
            risk="reversible",
        )
        keyboard_text_verified = False
        keyboard_state: dict[str, Any] = {}
        try:
            keyboard_state = wait_for_state(
                state_path,
                lambda state: keyboard_text in str(state.get("text") or ""),
                "verified background Unicode text input",
                timeout=2.0,
            )
            keyboard_text_verified = True
        except AssertionError:
            keyboard_state = wait_for_json(state_path)
        report["checks"].append(
            {
                "name": "background-driver-unicode-text",
                "required": False,
                "passed": type_key_outcome.verified
                and keyboard_text_verified
                and type_key_outcome.focus_preserved,
                "independent_state_verified": keyboard_text_verified,
                "fixture_state": keyboard_state,
                "outcome": asdict(type_key_outcome),
            }
        )

        tab_state_before = wait_for_json(state_path)
        tab_observation = session.observe(
            include_screenshot=True, include_ax=False
        )
        observation_paths.add(tab_observation.screenshot_path)
        tab_outcome = session.execute_visual_action(
            {"type": "key", "keys": ["tab"]},
            tab_observation,
            risk="reversible",
        )
        tab_verified = False
        tab_state: dict[str, Any] = {}
        try:
            tab_state = wait_for_state(
                state_path,
                lambda state: int(state.get("keyDownCount") or 0)
                > int(tab_state_before.get("keyDownCount") or 0)
                and int(state.get("lastKeyCode") or -1) == 48
                and state.get("focusedIdentifier")
                != tab_state_before.get("focusedIdentifier"),
                "a delivered Tab event that changed the focused element",
                timeout=2.0,
            )
            tab_verified = True
        except AssertionError:
            tab_state = wait_for_json(state_path)
        report["checks"].append(
            {
                "name": "background-tab-focus-navigation",
                "required": False,
                "passed": tab_verified and tab_outcome.focus_preserved,
                "independent_state_verified": tab_verified,
                "fixture_state": tab_state,
                "outcome": asdict(tab_outcome),
            }
        )

        secondary_targets = [
            target
            for target in NativeComputerSession.discover(
                title="Fixture Secondary Window", helper=helper
            )
            if target.pid == pid and target.title == "Fixture Secondary Window"
        ]
        if secondary_targets:
            secondary_session = NativeComputerSession(
                secondary_targets[0], helper, test_mode=True
            )
            secondary_observation = secondary_session.observe(
                include_screenshot=False
            )
            secondary_buttons = secondary_session.find_elements(
                secondary_observation, identifier="secondary-action"
            )
            if secondary_buttons:
                secondary_outcome = secondary_session.press(
                    secondary_buttons[0]
                )
                secondary_state_verified = False
                try:
                    wait_for_value(state_path, "event", "secondary")
                    secondary_state_verified = True
                except AssertionError:
                    pass
                report["checks"].append(
                    {
                        "name": "secondary-window-stable-target",
                        "required": True,
                        "passed": secondary_outcome.focus_preserved
                        and secondary_state_verified,
                        "state_verified": secondary_state_verified,
                        "outcome": asdict(secondary_outcome),
                    }
                )

        center_x, center_y = purple_target(observation.screenshot_path)
        visual_outcome = session.click_visual(
            center_x, center_y, observation, risk="reversible"
        )
        visual_verified = False
        try:
            wait_for_value(state_path, "visualClicks", 1, timeout=2.0)
            visual_verified = True
        except AssertionError:
            pass
        report["checks"].append(
            {
                "name": "background-process-targeted-pixel-click",
                "required": False,
                "passed": visual_verified and visual_outcome.focus_preserved,
                "state_verified": visual_verified,
                "outcome": asdict(visual_outcome),
            }
        )

        if destructive:
            decisions: list[str] = []

            def deny(
                _request_id: str,
                _title: str,
                _reason: str,
                _risk: str,
                _target: str,
                resolver: execution.ApprovalResolver,
            ) -> None:
                decisions.append("denied")
                resolver(False, "Denied by harness")

            execution.CONTROLLER.set_approval_prompt(deny)
            guarded = NativeComputerSession(targets[0], helper, test_mode=False)
            blocked = False
            try:
                guarded.press(destructive[0], risk="destructive")
            except PermissionError:
                blocked = True
            report["checks"].append(
                {
                    "name": "destructive-policy-gate",
                    "required": True,
                    "passed": blocked and decisions == ["denied"],
                }
            )

        report["focus_preserved_overall"] = (
            NativeComputerSession._focus_preserved(
                baseline_frontmost, helper.call("frontmostApp")
            )
        )
        report["checks"].append(
            {
                "name": "session-frontmost-unchanged-without-user-interference",
                "required": False,
                "passed": report["focus_preserved_overall"],
            }
        )
        return report
    finally:
        execution.CONTROLLER.set_approval_prompt(None)
        if session is not None:
            session.close()
        helper.close()
        fixture.terminate()
        try:
            fixture.wait(timeout=3)
        except subprocess.TimeoutExpired:
            fixture.kill()
            fixture.wait(timeout=3)
        try:
            state_path.unlink()
        except OSError:
            pass
        for observation_path in observation_paths:
            try:
                Path(observation_path).unlink()
            except OSError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run()
    rendered = json.dumps(
        _content_free_report(report), indent=2, sort_keys=True
    )
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    failed = [
        check
        for check in report.get("checks", [])
        if check.get("required", True) and not check.get("passed", False)
    ]
    return 1 if failed else 0


def _content_free_report(value: Any, key: str = "") -> Any:
    """Remove desktop/user content while retaining test evidence."""
    normalized = key.casefold()
    if normalized in {
        "focusedwindowtitle",
        "focusedelementtitle",
        "lastcharacters",
        "text",
        "value",
        "path",
    }:
        return "[redacted]"
    if isinstance(value, dict):
        return {
            str(item_key): _content_free_report(item, str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [_content_free_report(item, key) for item in value]
    return value


if __name__ == "__main__":
    raise SystemExit(main())
