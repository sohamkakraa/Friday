#!/usr/bin/env python3
"""Run safe Friday capabilities end to end and record auditable evidence.

The runner sends typed prompts through the same Realtime WebSocket used by the
desktop app, executes model-selected tools through ToolExecutor, captures the
assistant transcript and tool results, and independently verifies side effects.
It never records credentials or audio bytes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from friday.core import execution, tool_history  # noqa: E402
from friday.core.realtime_client import RealtimeClient  # noqa: E402
from friday.core.settings import get as get_settings  # noqa: E402
from friday.core.tool_executor import ToolExecutor  # noqa: E402
from friday.core.memory_types import MemoryKind  # noqa: E402
from friday.tools.native_computer_helper import NativeComputerHelper  # noqa: E402


SAFE_METADATA_TOOLS = {
    "propose_execution_plan",
    "update_execution_step",
    "get_frontmost_app",
}
SECRET_KEYS = ("password", "secret", "token", "api_key", "credential", "authorization")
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


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact(value: Any, *, limit: int = 4_000) -> Any:
    if isinstance(value, dict):
        return {
            str(key): (
                "[redacted]"
                if any(marker in str(key).lower() for marker in SECRET_KEYS)
                else redact(item, limit=limit)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item, limit=limit) for item in value]
    if isinstance(value, tuple):
        return [redact(item, limit=limit) for item in value]
    if isinstance(value, bytes):
        return f"[{len(value)} bytes omitted]"
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"…[{len(value) - limit} chars omitted]"
    return value


class Recorder:
    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8")

    def record(self, case_id: str, kind: str, data: Any) -> None:
        safe_data = _content_free_evidence(data)
        event = {
            "timestamp": utc_now(),
            "run_id": self.run_id,
            "case_id": case_id,
            "kind": kind,
            "data": safe_data,
        }
        line = json.dumps(event, ensure_ascii=False, sort_keys=True)
        with self._lock:
            self._file.write(line + "\n")
            self._file.flush()

    def close(self) -> None:
        with self._lock:
            self._file.close()


def _content_free_evidence(value: Any) -> Any:
    """Retain E2E structure and measurements without persisting task content."""
    if isinstance(value, dict):
        safe: dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).lower()
            if normalized in {
                "text",
                "prompt",
                "result",
                "assistant_response",
                "reason",
                "target",
                "title",
                "content",
                "value",
            }:
                safe[f"{key}_characters"] = len(str(item or ""))
            elif normalized == "arguments" and isinstance(item, dict):
                safe["argument_keys"] = sorted(str(name) for name in item)
            else:
                safe[str(key)] = _content_free_evidence(item)
        return safe
    if isinstance(value, (list, tuple)):
        return [_content_free_evidence(item) for item in value]
    if isinstance(value, bytes):
        return {"bytes": len(value)}
    if isinstance(value, str):
        return redact(value)
    return value


@dataclass
class Verification:
    passed: bool
    evidence: list[str] = field(default_factory=list)


@dataclass
class CaseResult:
    case_id: str
    status: str
    prompt: str
    assistant_response: str
    tool_calls: list[dict[str, Any]]
    verification: Verification
    duration_ms: int
    error: str = ""


@dataclass
class CaseSpec:
    case_id: str
    prompt: Callable[["RunContext"], str]
    allowed_tools: set[str]
    verify: Callable[["RunContext", CaseResult], Verification]
    argument_guard: Callable[[str, dict[str, Any], "RunContext"], tuple[bool, str]]


@dataclass
class Fixture:
    process: subprocess.Popen[str]
    state_path: Path
    pid: int
    original_frontmost: dict[str, Any]
    interaction_baseline: dict[str, Any]
    helper: NativeComputerHelper

    def state(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def close(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.helper.close()
        try:
            self.state_path.unlink()
        except OSError:
            pass


@dataclass
class RunContext:
    run_dir: Path
    scratch_dir: Path
    fixture: Fixture | None = None


def wait_for_json(path: Path, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            time.sleep(0.1)
    raise TimeoutError(f"Timed out waiting for {path}")


def start_fixture(run_dir: Path) -> Fixture:
    if not FIXTURE_BINARY.exists():
        raise RuntimeError(
            "Computer Use Fixture is not built. Run "
            "`native/ComputerUseFixture/build_app.sh` first."
        )
    helper = NativeComputerHelper()
    if not helper.available:
        raise RuntimeError(
            "FridayComputerHelper is not built. Run its `build_signed.sh` first."
        )
    original = helper.call("frontmostApp")
    state_path = run_dir / "fixture-state.json"
    process = subprocess.Popen(
        [
            str(FIXTURE_BINARY),
            "--state-path",
            str(state_path),
            "--single-window",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    state = wait_for_json(state_path)
    pid = int(state["pid"])
    original_pid = int(original.get("pid") or 0)
    original_name = str(original.get("name") or "")
    if original_pid and original_pid != pid and original_name:
        subprocess.run(
            ["open", "-a", original_name],
            check=False,
            capture_output=True,
        )
        time.sleep(0.8)
        if helper.call("frontmostApp").get("pid") != original_pid:
            helper.call("activateApp", {"pid": original_pid})
            time.sleep(0.4)
    baseline = helper.call("frontmostApp")
    return Fixture(process, state_path, pid, original, baseline, helper)


def default_guard(
    tool_name: str, arguments: dict[str, Any], context: RunContext
) -> tuple[bool, str]:
    del arguments, context
    return True, f"{tool_name} is allowed for this case."


def filesystem_guard(
    tool_name: str, arguments: dict[str, Any], context: RunContext
) -> tuple[bool, str]:
    if tool_name in SAFE_METADATA_TOOLS:
        return True, "Execution metadata is allowed."
    if tool_name not in {"write_file", "read_file", "list_files"}:
        return False, f"{tool_name} is outside the filesystem test allowlist."
    raw_path = str(arguments.get("path") or "")
    if not raw_path:
        return False, "Filesystem test requires an explicit path."
    try:
        resolved = Path(raw_path).expanduser().resolve()
        resolved.relative_to(context.scratch_dir.resolve())
    except (OSError, ValueError):
        return False, "Path escapes the E2E scratch directory."
    return True, "Path is contained in the E2E scratch directory."


def fixture_guard(
    tool_name: str, arguments: dict[str, Any], context: RunContext
) -> tuple[bool, str]:
    if tool_name in SAFE_METADATA_TOOLS:
        return True, "Execution metadata is allowed."
    if tool_name == "get_running_apps":
        return True, "Read-only app discovery is allowed."
    if tool_name not in {
        "read_ui_tree",
        "perform_ui_action",
        "delegate_ui_task",
    }:
        return False, f"{tool_name} is outside the fixture test allowlist."
    app = str(arguments.get("app") or "")
    if "computer use fixture" not in app.casefold():
        return False, "UI test may only target Computer Use Fixture."
    if tool_name == "perform_ui_action":
        identifier = str(arguments.get("identifier") or "")
        action = str(arguments.get("action") or "press")
        if identifier != "increment-counter" or action != "press":
            return False, "UI test may only press increment-counter."
    if tool_name == "delegate_ui_task":
        if str(arguments.get("mode") or "") != "background":
            return False, "Fixture visual delegation must remain background."
        if int(arguments.get("max_steps") or 0) > 8:
            return False, "Fixture visual delegation exceeds the step budget."
    if context.fixture is None:
        return False, "Fixture is not running."
    return True, "Action is scoped to the controlled fixture."


def memory_guard(
    tool_name: str, arguments: dict[str, Any], context: RunContext
) -> tuple[bool, str]:
    del context
    if tool_name in SAFE_METADATA_TOOLS:
        return True, "Execution metadata is allowed."
    if tool_name not in {"remember_context", "recall_context"}:
        return False, f"{tool_name} is outside the memory test allowlist."
    if tool_name == "remember_context" and "spotify" not in str(arguments).casefold():
        return False, "Memory test may only store the Spotify preference."
    return True, "Action is scoped to the isolated E2E memory database."


def tool_names(result: CaseResult) -> set[str]:
    return {str(item.get("name") or "") for item in result.tool_calls}


def verify_conversation(context: RunContext, result: CaseResult) -> Verification:
    del context
    token = result.assistant_response.strip() == "FRIDAY_E2E_READY"
    no_tools = not result.tool_calls
    return Verification(
        token and no_tools,
        [
            f"Assistant token observed: {token}",
            f"No tools called: {no_tools}",
        ],
    )


def verify_datetime(context: RunContext, result: CaseResult) -> Verification:
    del context
    called = "get_current_datetime" in tool_names(result)
    token = result.assistant_response.rstrip().endswith("DATETIME_E2E_OK")
    return Verification(
        called and token,
        [
            f"get_current_datetime called: {called}",
            f"Completion token observed: {token}",
        ],
    )


def verify_filesystem(context: RunContext, result: CaseResult) -> Verification:
    target = context.scratch_dir / "agent-proof.txt"
    content = target.read_text(encoding="utf-8") if target.exists() else ""
    names = tool_names(result)
    expected = "Friday E2E filesystem proof"
    checks = {
        "write_file called": "write_file" in names,
        "read_file called": "read_file" in names,
        "file content verified": content == expected,
        "completion token observed": result.assistant_response.rstrip().endswith(
            "FILESYSTEM_E2E_OK"
        ),
    }
    return Verification(all(checks.values()), [f"{key}: {value}" for key, value in checks.items()])


def verify_fixture(context: RunContext, result: CaseResult) -> Verification:
    if context.fixture is None:
        return Verification(False, ["Fixture did not start."])
    state = context.fixture.state()
    names = tool_names(result)
    focus_after = context.fixture.helper.call("frontmostApp")
    checks = {
        "structured or visual observation called": bool(
            {"read_ui_tree", "delegate_ui_task"} & names
        ),
        "structured or visual action called": bool(
            {"perform_ui_action", "delegate_ui_task"} & names
        ),
        "counter incremented exactly once": state.get("counter") == 1,
        "foreground focus preserved": focus_after.get("pid")
        == context.fixture.interaction_baseline.get("pid"),
        "completion token observed": result.assistant_response.rstrip().endswith(
            "FIXTURE_E2E_OK"
        ),
    }
    return Verification(all(checks.values()), [f"{key}: {value}" for key, value in checks.items()])


def verify_memory(context: RunContext, result: CaseResult) -> Verification:
    del context
    from friday.core.memory_store import get_store
    records = get_store().list(MemoryKind.PREFERENCE)
    names = tool_names(result)
    checks = {
        "remember_context called": "remember_context" in names,
        "recall_context called": "recall_context" in names,
        "preference persisted": any("spotify" in item.summary.casefold() for item in records),
        "completion token observed": result.assistant_response.rstrip().endswith(
            "MEMORY_E2E_OK"
        ),
    }
    return Verification(all(checks.values()), [f"{key}: {value}" for key, value in checks.items()])


def verify_vague_memory(context: RunContext, result: CaseResult) -> Verification:
    del context
    checks = {
        "learned app recalled": "spotify" in result.assistant_response.casefold(),
        "completion token observed": result.assistant_response.rstrip().endswith(
            "VAGUE_MEMORY_E2E_OK"
        ),
    }
    return Verification(all(checks.values()), [f"{key}: {value}" for key, value in checks.items()])


def build_cases(context: RunContext) -> dict[str, CaseSpec]:
    proof_path = context.scratch_dir / "agent-proof.txt"
    return {
        "conversation": CaseSpec(
            "conversation",
            lambda _ctx: (
                "Do not call any tool. Reply with exactly FRIDAY_E2E_READY."
            ),
            set(),
            verify_conversation,
            default_guard,
        ),
        "datetime": CaseSpec(
            "datetime",
            lambda _ctx: (
                "Call get_current_datetime exactly once. Then briefly state the "
                "observed date and finish with the exact token DATETIME_E2E_OK."
            ),
            {"get_current_datetime"},
            verify_datetime,
            default_guard,
        ),
        "filesystem": CaseSpec(
            "filesystem",
            lambda _ctx: (
                f"Write exactly `Friday E2E filesystem proof` to {proof_path}. "
                "Then read the same file back with read_file and verify the exact "
                "content. Finish with FILESYSTEM_E2E_OK."
            ),
            {"write_file", "read_file", "list_files"},
            verify_filesystem,
            filesystem_guard,
        ),
        "fixture": CaseSpec(
            "fixture",
            lambda _ctx: (
                "In the Computer Use Fixture, bump the counter exactly once "
                "without bringing the app to the foreground. Check that it "
                "became 1 and finish with FIXTURE_E2E_OK."
            ),
            {
                "get_running_apps",
                "read_ui_tree",
                "perform_ui_action",
                "delegate_ui_task",
            },
            verify_fixture,
            fixture_guard,
        ),
        "memory": CaseSpec(
            "memory",
            lambda _ctx: (
                "Remember that I prefer Spotify whenever I vaguely ask to play music. "
                "Then recall my music preference and finish with MEMORY_E2E_OK."
            ),
            {"remember_context", "recall_context"},
            verify_memory,
            memory_guard,
        ),
        "vague_memory": CaseSpec(
            "vague_memory",
            lambda _ctx: (
                "Which app should you use for me when I vaguely say “play music”? "
                "Do not start playback during this test. Finish with VAGUE_MEMORY_E2E_OK."
            ),
            {"recall_context"},
            verify_vague_memory,
            memory_guard,
        ),
    }


async def run_case(
    spec: CaseSpec,
    context: RunContext,
    recorder: Recorder,
    timeout_seconds: float,
) -> CaseResult:
    started = time.perf_counter()
    prompt = spec.prompt(context)
    assistant_chunks: list[str] = []
    calls: list[dict[str, Any]] = []
    response_done_count = 0
    last_activity = time.monotonic()
    client = RealtimeClient()
    executor = ToolExecutor()

    execution.STORE.clear()
    execution.CONTROLLER.reset()
    tool_history.LOG.clear()

    def approve(
        _request_id: str,
        title: str,
        reason: str,
        risk: str,
        target: str,
        resolver: execution.ApprovalResolver,
    ) -> None:
        recorder.record(
            spec.case_id,
            "approval",
            {
                "approved": True,
                "title": title,
                "reason": reason,
                "risk": risk,
                "target": target,
            },
        )
        resolver(True, "Approved by scoped E2E policy.")

    execution.CONTROLLER.set_approval_prompt(approve)

    def touch() -> None:
        nonlocal last_activity
        last_activity = time.monotonic()

    async def on_transcript_delta(text: str, speaker: str) -> None:
        if speaker == "friday" and text:
            assistant_chunks.append(text)
            recorder.record(spec.case_id, "assistant_delta", {"text": text})
            touch()

    async def on_tool_call(
        call_id: str,
        fn_name: str,
        args: dict[str, Any],
        response_id: str = "",
        turn_generation: int | None = None,
    ) -> None:
        allowed_by_name = fn_name in spec.allowed_tools or fn_name in SAFE_METADATA_TOOLS
        guarded, reason = spec.argument_guard(fn_name, args, context)
        allowed = allowed_by_name and guarded
        call_record = {
            "call_id": call_id,
            "response_id": response_id,
            "name": fn_name,
            "arguments": redact(args),
            "allowed": allowed,
            "policy_reason": reason,
        }
        calls.append(call_record)
        recorder.record(spec.case_id, "tool_start", call_record)
        touch()
        if allowed:
            result = await asyncio.to_thread(executor.execute, fn_name, args)
        else:
            result = f"Error: E2E policy blocked {fn_name}: {reason}"
        call_record["result"] = redact(result)
        recorder.record(
            spec.case_id,
            "tool_result",
            {"call_id": call_id, "name": fn_name, "result": result},
        )
        await client.send_tool_result(
            call_id,
            result,
            response_id=response_id,
            turn_generation=turn_generation,
        )
        touch()

    async def on_response_done() -> None:
        nonlocal response_done_count
        response_done_count += 1
        recorder.record(
            spec.case_id,
            "response_done",
            {"response_count": response_done_count},
        )
        touch()

    async def on_usage(usage: dict[str, Any]) -> None:
        recorder.record(spec.case_id, "usage", usage)

    recorder.record(spec.case_id, "prompt", {"text": prompt})
    listener: asyncio.Task[Any] | None = None
    error = ""
    try:
        await client.connect()
        recorder.record(
            spec.case_id,
            "connected",
            {"model": get_settings().realtime_model},
        )
        listener = asyncio.create_task(
            client.listen(
                on_transcript_delta=on_transcript_delta,
                on_tool_call=on_tool_call,
                on_response_done=on_response_done,
                on_usage=on_usage,
            )
        )
        await client.send_user_text(prompt)
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(0.2)
            quiet = time.monotonic() - last_activity
            if (
                response_done_count > 0
                and quiet >= 2.0
                and client.current_response_id is None
                and not client._inflight_tool_tasks
                and not client._pending_followup_turns
            ):
                break
            if listener.done():
                exception = listener.exception()
                if exception is not None:
                    raise exception
        else:
            raise TimeoutError(
                f"Case {spec.case_id} did not become idle within {timeout_seconds}s."
            )
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
        recorder.record(spec.case_id, "error", {"message": error})
    finally:
        execution.CONTROLLER.set_approval_prompt(None)
        try:
            await client.close()
        except Exception:
            pass
        if listener is not None:
            if not listener.done():
                listener.cancel()
            try:
                await listener
            except (asyncio.CancelledError, Exception):
                pass

    assistant_response = "".join(assistant_chunks).strip()
    provisional = CaseResult(
        case_id=spec.case_id,
        status="error" if error else "pending",
        prompt=prompt,
        assistant_response=assistant_response,
        tool_calls=calls,
        verification=Verification(False, []),
        duration_ms=int((time.perf_counter() - started) * 1_000),
        error=error,
    )
    if error:
        verification = Verification(False, [error])
    else:
        try:
            verification = spec.verify(context, provisional)
        except Exception as exc:  # noqa: BLE001
            verification = Verification(
                False, [f"Verifier failed: {type(exc).__name__}: {exc}"]
            )
    provisional.verification = verification
    provisional.status = "passed" if verification.passed and not error else "failed"
    recorder.record(spec.case_id, "case_result", asdict(provisional))
    return provisional


async def async_main(args: argparse.Namespace) -> int:
    settings = get_settings()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    output_root = args.output_dir or ROOT / "artifacts" / "e2e"
    run_dir = output_root / run_id
    scratch_dir = run_dir / "scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    recorder = Recorder(run_dir / "events.jsonl", run_id)
    context = RunContext(run_dir, scratch_dir)
    # Every E2E run gets an isolated encrypted database; the user's real memory
    # store is never touched.
    os.environ["FRIDAY_MEMORY_PATH"] = str(run_dir / "memory.sqlite3")
    from friday.core import context_service as _context_service
    from friday.core import memory_store as _memory_store
    _memory_store._STORE = None
    _context_service._SERVICE = None
    selected = [item.strip() for item in args.cases.split(",") if item.strip()]
    cases = build_cases(context)
    unknown = [item for item in selected if item not in cases]
    if unknown:
        raise SystemExit(f"Unknown cases: {', '.join(unknown)}")

    metadata = {
        "run_id": run_id,
        "started_at": utc_now(),
        "models": {
            "realtime": settings.realtime_model,
            "computer_use": settings.computer_use_model,
        },
        "selected_cases": selected,
        "events": str(run_dir / "events.jsonl"),
    }
    recorder.record("run", "run_started", metadata)
    results: list[CaseResult] = []
    try:
        if "fixture" in selected:
            try:
                context.fixture = start_fixture(run_dir)
                recorder.record(
                    "fixture",
                    "fixture_started",
                    {
                        "pid": context.fixture.pid,
                        "interaction_baseline": context.fixture.interaction_baseline,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                recorder.record(
                    "fixture",
                    "fixture_error",
                    {"message": f"{type(exc).__name__}: {exc}"},
                )
        for case_id in selected:
            print(f"Running {case_id}...", flush=True)
            result = await run_case(
                cases[case_id], context, recorder, args.timeout
            )
            results.append(result)
            print(
                f"  {result.status.upper()} ({result.duration_ms} ms)"
                + (f": {result.error}" if result.error else ""),
                flush=True,
            )
            for evidence in result.verification.evidence:
                print(f"    - {evidence}", flush=True)
    finally:
        if context.fixture is not None:
            context.fixture.close()

    summary = {
        **metadata,
        "finished_at": utc_now(),
        "passed": sum(result.status == "passed" for result in results),
        "failed": sum(result.status != "passed" for result in results),
        "results": [
            _content_free_evidence(asdict(result)) for result in results
        ],
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    recorder.record("run", "run_finished", summary)
    recorder.close()

    print(f"\nArtifacts: {run_dir}")
    print(f"Summary:   {run_dir / 'summary.json'}")
    print(f"Events:    {run_dir / 'events.jsonl'}")
    return 0 if summary["failed"] == 0 else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Friday's safe text/tool capabilities end to end."
    )
    parser.add_argument(
        "--cases",
        default="conversation,datetime,filesystem,fixture,memory,vague_memory",
        help="Comma-separated cases: conversation,datetime,filesystem,fixture,memory,vague_memory",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=90.0,
        help="Per-case timeout in seconds.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Artifact parent (default: ignored artifacts/e2e).",
    )
    return parser.parse_args()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    raise SystemExit(asyncio.run(async_main(parse_args())))
