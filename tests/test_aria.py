#!/usr/bin/env python3
"""Comprehensive validation suite for the assembled Friday application.

The suite is intentionally dependency-light for the sandbox: hardware/display
modules are not installed, so tests avoid importing audio/UI classes that would
require live devices. Authentication for the OpenAI realtime WebSocket is left
to the harness transparent proxy; this script never reads or sets credentials.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Callable

import websockets

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parents[1]
RESULTS_PATH = ROOT / "tests" / "test_results.txt"

# Make imports work regardless of the cwd used to run this script.
sys.path.insert(0, str(ROOT))


class TestRunner:
    """Small test harness that records detailed per-test output."""

    def __init__(self) -> None:
        self.total = 0
        self.passed = 0
        self.failed = 0
        self.sections: list[str] = []
        self.failures: list[str] = []
        self.websocket_407 = False

    def run(self, name: str, func: Callable[[], None]) -> None:
        self.total += 1
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            print(f"=== {name} ===")
            try:
                func()
            except Exception:
                self.failed += 1
                details = traceback.format_exc()
                if (
                    "407" in details
                    or "Proxy Authentication Required" in details
                    or "Missing bearer" in details
                    or "Missing bearer or basic authentication" in details
                ):
                    self.websocket_407 = True
                print(f"❌ FAIL: {name}")
                print(details)
                self.failures.append(f"{name}\n{details}")
            else:
                self.passed += 1
                print(f"✅ PASS: {name}")
        self.sections.append(buf.getvalue().rstrip())

    def write_results(self) -> None:
        RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with RESULTS_PATH.open("w", encoding="utf-8") as handle:
            handle.write("Friday Full Validation Suite Results\n")
            handle.write("==================================\n\n")
            handle.write(f"Total tests run: {self.total}\n")
            handle.write(f"Passed: {self.passed}\n")
            handle.write(f"Failed: {self.failed}\n\n")
            handle.write("Full output of each test\n")
            handle.write("------------------------\n\n")
            handle.write("\n\n".join(self.sections))
            handle.write("\n\n")
            if self.failures:
                handle.write("Failures with full error messages\n")
                handle.write("---------------------------------\n\n")
                handle.write("\n\n".join(self.failures))
                handle.write("\n")
            else:
                handle.write("Failures with full error messages\n")
                handle.write("---------------------------------\n\n")
                handle.write("None.\n")

    def print_summary(self) -> None:
        print("Friday Full Validation Suite Summary")
        print("==================================")
        print(f"Total tests run: {self.total}")
        print(f"Passed: {self.passed}")
        print(f"Failed: {self.failed}")
        print(f"Results file: {RESULTS_PATH}")
        if self.websocket_407:
            print("OpenAI API credentials not configured — user needs to add them in Settings > Integrations")
        if self.failures:
            print("Failed tests:")
            for failure in self.failures:
                print(f"- {failure.splitlines()[0]}")
        else:
            print("All validation checks passed.")


def test_syntax_compile() -> None:
    files = sorted((ROOT / "aria").rglob("*.py"))
    assert files, "No Python files found under aria/."
    print("Python files checked:")
    for path in files:
        rel = path.relative_to(ROOT)
        print(f"- {rel}")
        result = subprocess.run(
            [sys.executable, "-m", "py_compile", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (
            f"py_compile failed for {rel}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    print(f"Checked {len(files)} Python files.")


def test_tool_layer() -> None:
    from aria.tools.filesystem import find_files, get_current_datetime as fs_get_current_datetime, list_files
    from aria.tools.system import get_current_datetime, run_shell_command
    from aria.tools.web_search import search_web

    result = list_files(path="/tmp", pattern="*")
    assert isinstance(result, str) and len(result) > 0, "list_files failed"
    print(f"list_files preview: {result[:200]}")

    result = find_files(query="python", scope="/tmp")
    assert isinstance(result, str), "find_files failed"
    print(f"find_files preview: {result[:200]}")

    fs_dt = fs_get_current_datetime()
    assert "2025" in fs_dt or "2026" in fs_dt, f"filesystem datetime looks wrong: {fs_dt}"
    print(f"filesystem datetime: {fs_dt}")

    dt = get_current_datetime()
    assert "2025" in dt or "2026" in dt, f"datetime looks wrong: {dt}"
    print(f"system datetime: {dt}")

    result = run_shell_command("echo hello")
    assert "hello" in result, "shell command failed"
    print(f"run_shell_command preview: {result[:200]}")

    result = run_shell_command("rm -rf /tmp/testfile")
    assert "rejected" in result.lower() or "not allowed" in result.lower(), "safety check failed"
    print(f"unsafe command result: {result}")

    result = search_web("OpenAI GPT-4", num_results=3)
    assert isinstance(result, str) and len(result) > 20, f"web search failed: {result}"
    print(f"Web search result preview: {result[:200]}")


async def websocket_check() -> bool:
    from aria.core.realtime_client import REALTIME_URL

    headers = {"OpenAI-Beta": "realtime=v1"}

    async with websockets.connect(REALTIME_URL, additional_headers=headers, open_timeout=15) as ws:
        msg = await asyncio.wait_for(ws.recv(), timeout=10)
        data = json.loads(msg)
        assert data["type"] == "session.created", f"Expected session.created, got: {data['type']} ({data})"
        session_id = data["session"]["id"]
        print(f"✅ WebSocket connected. Session ID: {session_id}")

        update = {
            "type": "session.update",
            "session": {
                "modalities": ["text"],
                "turn_detection": {"type": "server_vad"},
            },
        }
        await ws.send(json.dumps(update))

        # The server may emit errors before session.updated if the requested
        # shape is rejected; surface the exact event in the assertion.
        msg = await asyncio.wait_for(ws.recv(), timeout=10)
        data = json.loads(msg)
        assert data["type"] == "session.updated", f"Expected session.updated, got: {data['type']} ({data})"
        print("✅ Session updated successfully")
        return True


def test_websocket() -> None:
    try:
        result = asyncio.run(websocket_check())
    except Exception as exc:
        print(f"❌ WebSocket test failed: {exc}")
        raise
    assert result, "WebSocket connection test failed"


def test_tool_executor_dispatch() -> None:
    from aria.core.tool_executor import ToolExecutor

    executor = ToolExecutor()
    assert len(executor.tools) == 21, f"Expected 21 tools, found {len(executor.tools)}: {sorted(executor.tools)}"
    print(f"Registered tools ({len(executor.tools)}): {', '.join(sorted(executor.tools))}")

    test_cases = [
        ("get_current_datetime", {}),
        ("list_files", {"path": "/tmp"}),
        ("run_shell_command", {"command": "echo aria_test"}),
        ("search_web", {"query": "test"}),
    ]
    for tool_name, args in test_cases:
        result = executor.execute(tool_name, args)
        assert isinstance(result, str), f"Tool {tool_name} did not return string: {result}"
        print(f"✅ {tool_name}: {result[:80]}")

    result = executor.execute("nonexistent_tool", {})
    assert "unknown" in result.lower() or "not found" in result.lower() or "error" in result.lower(), (
        f"Unknown tool should return error: {result}"
    )
    print("✅ Unknown tool error handling works")


def test_system_prompt() -> None:
    prompt_path = ROOT / "system_prompt.txt"
    alt_prompt_path = WORKSPACE / "data" / "aria" / "system_prompt.txt"
    assert prompt_path.exists() or alt_prompt_path.exists(), "system_prompt.txt missing"
    prompt = (prompt_path if prompt_path.exists() else alt_prompt_path).read_text(encoding="utf-8")
    assert len(prompt) > 200, "system prompt too short"
    assert "Friday" in prompt, "system prompt should mention Friday"
    assert "tool" in prompt.lower() or "interrupt" in prompt.lower(), "system prompt missing key behaviors"
    print(f"✅ System prompt: {len(prompt)} chars, looks good")


def test_file_structure() -> None:
    expected = [
        "main.py",
        "setup.sh",
        "requirements.txt",
        "system_prompt.txt",
        "README.md",
        "aria/__init__.py",
        "aria/core/__init__.py",
        "aria/core/realtime_client.py",
        "aria/core/audio_manager.py",
        "aria/core/tool_executor.py",
        "aria/tools/__init__.py",
        "aria/tools/filesystem.py",
        "aria/tools/browser.py",
        "aria/tools/apps.py",
        "aria/tools/system.py",
        "aria/tools/web_search.py",
        "aria/ui/__init__.py",
        "aria/ui/overlay.py",
        "aria/ui/waveform.py",
        "aria/ui/transcript.py",
        "aria/ui/status_bar.py",
        "aria/ui/theme.py",
    ]
    missing: list[str] = []
    print("File structure checklist:")
    for rel in expected:
        exists = (ROOT / rel).exists()
        print(f"{'✅' if exists else '❌'} data/aria/{rel}")
        if not exists:
            missing.append(rel)
    assert not missing, f"Missing expected files: {missing}"


def main() -> int:
    runner = TestRunner()
    runner.run("1. Syntax / import structure tests", test_syntax_compile)
    runner.run("2. Tool layer tests", test_tool_layer)
    runner.run("3. WebSocket connection test", test_websocket)
    runner.run("4. Tool executor dispatch test", test_tool_executor_dispatch)
    runner.run("5. System prompt test", test_system_prompt)
    runner.run("6. File structure completeness check", test_file_structure)
    runner.write_results()
    runner.print_summary()
    return 0 if runner.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
