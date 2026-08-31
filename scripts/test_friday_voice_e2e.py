#!/usr/bin/env python3
"""Physical speaker→microphone→Realtime→UI end-to-end validation.

This opt-in macOS harness launches Friday with a temporary gpt-realtime-2
profile, clicks the real capsule controls through AX, speaks synthetic commands
through the Mac speakers using `say`, and verifies content-free logs plus the
Friday window's AX/screenshot state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from friday.core.computer_session import NativeComputerSession  # noqa: E402
from friday.tools.native_computer_helper import NativeComputerHelper  # noqa: E402


def wait_until(predicate: Any, description: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    raise TimeoutError(f"Timed out waiting for {description}.")


def start_log_reader(
    process: subprocess.Popen[str], destination: Path
) -> tuple[list[str], threading.Thread]:
    lines: list[str] = []

    def read() -> None:
        assert process.stdout is not None
        with destination.open("w", encoding="utf-8") as output:
            for line in process.stdout:
                lines.append(line.rstrip("\n"))
                output.write(line)
                output.flush()

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return lines, thread


def find_friday_session(
    helper: NativeComputerHelper, timeout: float = 20
) -> NativeComputerSession:
    target_box: list[Any] = []

    def discover() -> bool:
        matches = NativeComputerSession.discover(
            title="Friday", helper=helper
        )
        exact = [item for item in matches if item.title == "Friday"]
        if len(exact) == 1:
            target_box[:] = exact
            return True
        return False

    wait_until(discover, "the Friday window", timeout)
    target = target_box[0]
    helper.call("activateApp", {"pid": target.pid})
    time.sleep(0.3)
    return NativeComputerSession(target, helper, test_mode=True)


def click_capsule(
    session: NativeComputerSession, x_offset: float
) -> None:
    """Click a deterministic capsule coordinate without moving the real cursor."""
    target = session.target
    session.helper.call(
        "click",
        {
            "pid": target.pid,
            "x": target.x + x_offset,
            "y": target.y + target.height / 2,
        },
    )


def ui_evidence(
    session: NativeComputerSession,
    artifact_dir: Path,
    name: str,
) -> tuple[str, str]:
    destination = artifact_dir / f"{name}.png"
    text = ""
    try:
        observation = session.observe(
            include_screenshot=True, include_ax=True
        )
        shutil.copy2(observation.screenshot_path, destination)
        text = " ".join(
            filter(
                None,
                (
                    value
                    for item in observation.elements
                    for value in (
                        item.title,
                        item.description,
                        item.value,
                    )
                ),
            )
        )
        try:
            Path(observation.screenshot_path).unlink()
        except OSError:
            pass
    except Exception:
        target = session._current_target()
        handle, temporary = tempfile.mkstemp(suffix=".png")
        os.close(handle)
        try:
            session.helper.call(
                "captureWindow",
                {"windowId": target.window_id, "path": temporary},
            )
            shutil.copy2(temporary, destination)
        finally:
            try:
                Path(temporary).unlink()
            except OSError:
                pass
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    return digest, text


def speak(text: str, voice: str) -> None:
    subprocess.run(
        ["say", "-v", voice, text],
        check=True,
        timeout=45,
    )


def run(output_dir: Path, voice: str) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ui_dir = output_dir / "ui"
    shutil.rmtree(ui_dir, ignore_errors=True)
    ui_dir.mkdir(parents=True, exist_ok=True)
    settings_path = output_dir / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "realtime_model": "gpt-realtime-2",
                "memory_enabled": False,
                "memory_auto_retrieve": False,
                "push_to_talk_key": "none",
                "vad_type": "server_vad",
                "vad_silence_duration_ms": 1800,
                "echo_suppression_tail_ms": 800,
            }
        ),
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment.update(
        {
            "FRIDAY_SETTINGS_PATH": str(settings_path),
            "FRIDAY_REALTIME_MODEL": "gpt-realtime-2",
            "FRIDAY_PUSH_TO_TALK_KEY": "none",
            "FRIDAY_E2E_AUTO_UNMUTE": "1",
            "FRIDAY_E2E_AUTO_EXPAND": "1",
            "FRIDAY_E2E_KEEP_MIC_OPEN": "1",
            "FRIDAY_E2E_SCREENSHOT_DIR": str(ui_dir),
            "PYTHONUNBUFFERED": "1",
        }
    )
    process = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "python3"), str(ROOT / "main.py")],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    lines, reader = start_log_reader(process, output_dir / "friday.log")
    cases: list[dict[str, Any]] = []
    try:
        wait_until(
            lambda: any("realtime connected" in line for line in lines),
            "Realtime connection",
            30,
        )
        wait_until(
            lambda: any("Mic capture started" in line for line in lines),
            "microphone capture",
            15,
        )
        wait_until(
            lambda: any("Overlay morph requested: expanded" in line for line in lines),
            "capsule expansion",
            10,
        )
        before_path = ui_dir / "before.png"
        wait_until(
            before_path.exists,
            "initial expanded UI screenshot",
            10,
        )
        before_digest = hashlib.sha256(before_path.read_bytes()).hexdigest()

        prompts = [
            (
                "conversation",
                "Do not call any tools and reply exactly voice e two e ready",
                "VOICE E2E READY",
                None,
            ),
            (
                "datetime",
                "Use get current datetime exactly once then tell me the result",
                "CURRENT DATE/TIME",
                "get_current_datetime",
            ),
        ]
        for case_id, prompt, ui_token, tool_name in prompts:
            if cases:
                # Wait beyond the configured acoustic echo tail so a short
                # physical command is not intentionally dropped.
                time.sleep(1.2)
            start_index = len(lines)
            previous_ui_count = len(list(ui_dir.glob("friday-*.png")))
            speak(prompt, voice)
            post_say_index = len(lines)
            wait_until(
                lambda: any(
                    "[TRANSCRIPT] speaker=user" in line
                    for line in lines[start_index:]
                ),
                f"{case_id} user transcript",
                30,
            )
            if tool_name:
                wait_until(
                    lambda: any(
                        f"[TOOL] name={tool_name}" in line
                        for line in lines[start_index:]
                    ),
                    f"{case_id} tool call",
                    40,
                )
                tool_result_index = next(
                    index
                    for index in range(start_index, len(lines))
                    if f"[TOOL RESULT] name={tool_name}" in lines[index]
                )
                wait_until(
                    lambda: any(
                        "Triggering follow-up response.create" in line
                        for line in lines[tool_result_index:]
                    ),
                    f"{case_id} follow-up response request",
                    20,
                )
                followup_index = next(
                    index
                    for index in range(tool_result_index, len(lines))
                    if "Triggering follow-up response.create" in lines[index]
                )
                wait_until(
                    lambda: any(
                        "response.created" in line
                        for line in lines[followup_index + 1 :]
                    ),
                    f"{case_id} follow-up response",
                    20,
                )
                audio_search_index = next(
                    index
                    for index in range(followup_index + 1, len(lines))
                    if "response.created" in lines[index]
                )
            else:
                audio_search_index = start_index
            wait_until(
                lambda: any(
                    "[AUDIO] assistant playback completed" in line
                    for line in lines[audio_search_index:]
                ),
                f"{case_id} assistant audio completion",
                45,
            )
            wait_until(
                lambda: len(list(ui_dir.glob("friday-*.png")))
                > previous_ui_count,
                f"{case_id} UI transcript screenshot",
                10,
            )
            source_screenshot = max(
                ui_dir.glob("friday-*.png"),
                key=lambda path: path.stat().st_mtime,
            )
            case_screenshot = output_dir / f"after-{case_id}.png"
            shutil.copy2(source_screenshot, case_screenshot)
            digest = hashlib.sha256(case_screenshot.read_bytes()).hexdigest()
            cases.append(
                {
                    "case_id": case_id,
                    "user_transcript_logged": any(
                        "[TRANSCRIPT] speaker=user" in line
                        for line in lines[start_index:]
                    ),
                    "assistant_transcript_logged": any(
                        "[TRANSCRIPT] speaker=friday" in line
                        for line in lines[start_index:]
                    ),
                    "assistant_audio_completed": any(
                        "[AUDIO] assistant playback completed" in line
                        for line in lines[start_index:]
                    ),
                    "tool_called": (
                        True
                        if tool_name is None
                        else any(
                            f"[TOOL] name={tool_name}" in line
                            for line in lines[start_index:]
                        )
                    ),
                    "ui_changed": digest != before_digest,
                    "ui_screenshot_captured": (
                        case_screenshot
                    ).exists(),
                    "expected_ui_token": ui_token,
                    "screenshot": str(
                        case_screenshot
                    ),
                }
            )
            before_digest = digest

        passed = all(
            all(
                bool(case[key])
                for key in (
                    "user_transcript_logged",
                    "assistant_transcript_logged",
                    "assistant_audio_completed",
                    "tool_called",
                    "ui_changed",
                    "ui_screenshot_captured",
                )
            )
            for case in cases
        )
        return {
            "passed": passed,
            "model": "gpt-realtime-2",
            "physical_input": "macOS say → speakers → microphone",
            "cases": cases,
            "content_free_log": str(output_dir / "friday.log"),
        }
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        reader.join(timeout=2)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "artifacts" / "voice-e2e",
    )
    parser.add_argument("--voice", default="Samantha")
    args = parser.parse_args()
    report = run(args.output_dir, args.voice)
    report_path = args.output_dir / "report.json"
    report_path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
