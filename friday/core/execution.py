"""Thread-safe execution plans, controls, approvals, and progress events.

The execution model is deliberately task-agnostic.  It gives Friday's models
and local tools a shared vocabulary for describing arbitrary work while the
PyQt UI remains a subscriber rather than the owner of backend state.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Optional


class _StringEnum(str, Enum):
    def __str__(self) -> str:
        return self.value


class RiskLevel(_StringEnum):
    READ_ONLY = "read_only"
    REVERSIBLE = "reversible"
    EXTERNAL = "external"
    SENSITIVE = "sensitive"
    DESTRUCTIVE = "destructive"
    VISUAL = "visual"


class RunStatus(_StringEnum):
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    PAUSED = "paused"
    WAITING_USER = "waiting_user"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepStatus(_StringEnum):
    PENDING = "pending"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class VerificationStatus(_StringEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    FAILED = "failed"
    UNVERIFIED = "unverified"
    NOT_REQUIRED = "not_required"


TERMINAL_STEP_STATUSES = {
    StepStatus.COMPLETED,
    StepStatus.FAILED,
    StepStatus.SKIPPED,
    StepStatus.CANCELLED,
}


def _enum_value(
    enum_type: type[_StringEnum], raw: Any, default: _StringEnum
) -> _StringEnum:
    try:
        return enum_type(str(raw or default.value))
    except ValueError:
        return default


@dataclass(frozen=True)
class ExecutionEvidence:
    tool_entry_id: str = ""
    summary: str = ""
    status: str = "running"
    timestamp: float = field(default_factory=time.time)


@dataclass(frozen=True)
class ExecutionStep:
    step_id: str
    title: str
    target: str = ""
    risk: RiskLevel = RiskLevel.READ_ONLY
    status: StepStatus = StepStatus.PENDING
    summary: str = ""
    verification: VerificationStatus = VerificationStatus.PENDING
    evidence: tuple[ExecutionEvidence, ...] = ()


@dataclass(frozen=True)
class ExecutionRun:
    run_id: str
    goal: str
    target_context: str = ""
    status: RunStatus = RunStatus.PLANNING
    steps: tuple[ExecutionStep, ...] = ()
    current_step_id: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    outcome: str = ""
    approved: bool = False
    implicit: bool = False

    @property
    def completed_steps(self) -> int:
        return sum(step.status in TERMINAL_STEP_STATUSES for step in self.steps)


Subscriber = Callable[[], None]


class ExecutionStore:
    """Thread-safe store for the active and recent execution runs."""

    def __init__(self, max_runs: int = 50) -> None:
        self._lock = threading.RLock()
        self._runs: list[ExecutionRun] = []
        self._active_run_id = ""
        self._subscribers: list[Subscriber] = []
        self._max_runs = max(1, max_runs)

    def subscribe(self, callback: Subscriber) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: Subscriber) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def _notify(self) -> None:
        with self._lock:
            callbacks = list(self._subscribers)
        for callback in callbacks:
            try:
                callback()
            except Exception:
                continue

    def snapshot(self) -> tuple[ExecutionRun, ...]:
        with self._lock:
            return tuple(self._runs)

    def active_run(self) -> Optional[ExecutionRun]:
        with self._lock:
            return next(
                (run for run in reversed(self._runs) if run.run_id == self._active_run_id),
                None,
            )

    def propose(
        self,
        goal: str,
        steps: list[dict[str, Any]],
        target_context: str = "",
        *,
        awaiting_approval: bool = False,
        implicit: bool = False,
    ) -> ExecutionRun:
        parsed_steps: list[ExecutionStep] = []
        for index, item in enumerate(steps):
            raw = item if isinstance(item, dict) else {"title": str(item)}
            title = str(raw.get("title") or f"Step {index + 1}").strip()
            step_id = str(raw.get("id") or f"step-{index + 1}").strip()
            risk = _enum_value(RiskLevel, raw.get("risk"), RiskLevel.READ_ONLY)
            parsed_steps.append(
                ExecutionStep(
                    step_id=step_id,
                    title=title,
                    target=str(raw.get("target") or "").strip(),
                    risk=risk,  # type: ignore[arg-type]
                )
            )
        if not parsed_steps:
            parsed_steps.append(
                ExecutionStep(step_id="step-1", title=goal.strip() or "Complete request")
            )
        run = ExecutionRun(
            run_id=uuid.uuid4().hex,
            goal=goal.strip() or "Complete request",
            target_context=target_context.strip(),
            status=(
                RunStatus.AWAITING_APPROVAL if awaiting_approval else RunStatus.RUNNING
            ),
            steps=tuple(parsed_steps),
            implicit=implicit,
        )
        with self._lock:
            self._runs.append(run)
            self._runs = self._runs[-self._max_runs :]
            self._active_run_id = run.run_id
        self._notify()
        return run

    def ensure_implicit_run(self, title: str, target: str = "") -> ExecutionRun:
        active = self.active_run()
        if active and active.status not in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            return active
        return self.propose(
            title or "Complete action",
            [{"id": "step-1", "title": title or "Complete action", "target": target}],
            target_context=target,
            implicit=True,
        )

    def update_step(
        self,
        step_id: str,
        *,
        status: str | StepStatus,
        summary: str = "",
        verification: str | VerificationStatus | None = None,
    ) -> Optional[ExecutionRun]:
        new_status = _enum_value(StepStatus, status, StepStatus.PENDING)
        with self._lock:
            run_index = next(
                (
                    index
                    for index in range(len(self._runs) - 1, -1, -1)
                    if self._runs[index].run_id == self._active_run_id
                ),
                None,
            )
            if run_index is None:
                return None
            run = self._runs[run_index]
            changed = False
            next_steps: list[ExecutionStep] = []
            for step in run.steps:
                if step.step_id != step_id:
                    next_steps.append(step)
                    continue
                next_verification = step.verification
                if verification is not None:
                    next_verification = _enum_value(
                        VerificationStatus,
                        verification,
                        VerificationStatus.UNVERIFIED,
                    )
                next_steps.append(
                    replace(
                        step,
                        status=new_status,
                        summary=summary.strip() or step.summary,
                        verification=next_verification,
                    )
                )
                changed = True
            if not changed:
                return None
            run_status = self._derive_run_status(tuple(next_steps), run.status)
            if new_status == StepStatus.RUNNING:
                current = step_id
            elif run.current_step_id == step_id and new_status in TERMINAL_STEP_STATUSES:
                next_running = next(
                    (
                        item
                        for item in next_steps
                        if item.status == StepStatus.RUNNING
                    ),
                    None,
                )
                current = next_running.step_id if next_running else ""
            else:
                current = run.current_step_id
            updated = replace(
                run,
                steps=tuple(next_steps),
                status=run_status,
                current_step_id=current,
                updated_at=time.time(),
            )
            self._runs[run_index] = updated
        self._notify()
        return updated

    def add_evidence(
        self,
        *,
        summary: str,
        status: str,
        tool_entry_id: str = "",
        step_id: str = "",
    ) -> Optional[ExecutionRun]:
        with self._lock:
            run = self.active_run()
            if run is None:
                return None
            target_step_id = step_id or run.current_step_id
            if not target_step_id:
                pending = next(
                    (step for step in run.steps if step.status not in TERMINAL_STEP_STATUSES),
                    run.steps[-1] if run.steps else None,
                )
                target_step_id = pending.step_id if pending else ""
            run_index = next(
                index for index, item in enumerate(self._runs) if item.run_id == run.run_id
            )
            evidence = ExecutionEvidence(
                tool_entry_id=tool_entry_id,
                summary=summary.strip(),
                status=status,
            )
            next_steps = tuple(
                replace(step, evidence=step.evidence + (evidence,))
                if step.step_id == target_step_id
                else step
                for step in run.steps
            )
            updated = replace(run, steps=next_steps, updated_at=time.time())
            self._runs[run_index] = updated
        self._notify()
        return updated

    def set_run_status(self, status: str | RunStatus, outcome: str = "") -> None:
        next_status = _enum_value(RunStatus, status, RunStatus.RUNNING)
        with self._lock:
            for index in range(len(self._runs) - 1, -1, -1):
                run = self._runs[index]
                if run.run_id != self._active_run_id:
                    continue
                steps = run.steps
                if next_status == RunStatus.CANCELLED:
                    steps = tuple(
                        replace(step, status=StepStatus.CANCELLED)
                        if step.status not in TERMINAL_STEP_STATUSES
                        else step
                        for step in steps
                    )
                self._runs[index] = replace(
                    run,
                    status=next_status,
                    steps=steps,
                    outcome=outcome.strip() or run.outcome,
                    updated_at=time.time(),
                )
                break
        self._notify()

    def mark_active_approved(self) -> None:
        with self._lock:
            for index in range(len(self._runs) - 1, -1, -1):
                run = self._runs[index]
                if run.run_id == self._active_run_id:
                    self._runs[index] = replace(
                        run, approved=True, updated_at=time.time()
                    )
                    break
        self._notify()

    @staticmethod
    def _derive_run_status(
        steps: tuple[ExecutionStep, ...], previous: RunStatus
    ) -> RunStatus:
        if any(step.status == StepStatus.FAILED for step in steps):
            return RunStatus.FAILED
        if steps and all(step.status in TERMINAL_STEP_STATUSES for step in steps):
            if all(
                step.status in {StepStatus.COMPLETED, StepStatus.SKIPPED}
                for step in steps
            ):
                return RunStatus.COMPLETED
            return RunStatus.CANCELLED
        if any(step.status == StepStatus.AWAITING_APPROVAL for step in steps):
            return RunStatus.AWAITING_APPROVAL
        if previous in {RunStatus.PAUSED, RunStatus.WAITING_USER}:
            return previous
        return RunStatus.RUNNING

    def clear(self) -> None:
        with self._lock:
            self._runs.clear()
            self._active_run_id = ""
        self._notify()


ApprovalResolver = Callable[[bool, str], None]
ApprovalPrompt = Callable[
    [str, str, str, str, str, ApprovalResolver],
    None,
]


@dataclass
class _PendingApproval:
    generation: int
    answered: threading.Event = field(default_factory=threading.Event)
    approved: bool = False
    note: str = ""


class ExecutionController:
    """Enforce pause/takeover/stop and single-use action approvals."""

    def __init__(self, store: ExecutionStore) -> None:
        self.store = store
        self._state_lock = threading.RLock()
        self._run_gate = threading.Event()
        self._run_gate.set()
        self._stopped = threading.Event()
        self._approval_prompt: Optional[ApprovalPrompt] = None
        self._generation = 0
        self._pending_approvals: dict[str, _PendingApproval] = {}

    def set_approval_prompt(self, callback: Optional[ApprovalPrompt]) -> None:
        with self._state_lock:
            self._approval_prompt = callback

    def approval_available(self) -> bool:
        with self._state_lock:
            return self._approval_prompt is not None

    def _invalidate_pending_approvals_locked(self, note: str) -> None:
        for pending in self._pending_approvals.values():
            pending.approved = False
            pending.note = note
            pending.answered.set()
        self._pending_approvals.clear()

    def reset(self) -> int:
        """Begin a new execution generation and invalidate stale work."""
        with self._state_lock:
            self._generation += 1
            generation = self._generation
            self._invalidate_pending_approvals_locked(
                "Approval invalidated by a newer execution."
            )
            self._stopped.clear()
            self._run_gate.set()
            return generation

    def pause(self) -> bool:
        with self._state_lock:
            if self._stopped.is_set():
                return False
            self._run_gate.clear()
        self.store.set_run_status(RunStatus.PAUSED)
        return True

    def resume(self) -> bool:
        """Resume a paused generation, but never resurrect a stopped one."""
        with self._state_lock:
            if self._stopped.is_set():
                return False
            self._run_gate.set()
        self.store.set_run_status(RunStatus.RUNNING)
        return True

    def take_over(self) -> bool:
        with self._state_lock:
            if self._stopped.is_set():
                return False
            self._run_gate.clear()
        self.store.set_run_status(
            RunStatus.WAITING_USER, "Paused while the user controls the Mac."
        )
        return True

    def stop(self) -> int:
        """Cancel this generation and wake all blocked gates and approvals."""
        with self._state_lock:
            self._generation += 1
            generation = self._generation
            self._stopped.set()
            self._run_gate.set()
            self._invalidate_pending_approvals_locked("Stopped by the user.")
        try:
            from friday.core.process_supervisor import SUPERVISOR

            SUPERVISOR.cancel_all()
        except Exception:
            pass
        self.store.set_run_status(RunStatus.CANCELLED, "Stopped by the user.")
        return generation

    def is_stopped(self) -> bool:
        return self._stopped.is_set()

    def capture_generation(self) -> int:
        """Capture the generation a caller's work belongs to."""
        with self._state_lock:
            return self._generation

    def is_generation_current(self, generation: int) -> bool:
        """Return whether a result still belongs to a live generation."""
        with self._state_lock:
            return bool(
                generation == self._generation and not self._stopped.is_set()
            )

    def is_cancelled(self, generation: int | None = None) -> bool:
        """Check STOP, optionally also rejecting superseded generations."""
        with self._state_lock:
            if self._stopped.is_set():
                return True
            return generation is not None and generation != self._generation

    def commit_if_current(
        self, generation: int, callback: Callable[[], None]
    ) -> bool:
        """Run a result commit only while its generation is still current."""
        with self._state_lock:
            if generation != self._generation or self._stopped.is_set():
                return False
            callback()
            return True

    def wait_until_runnable(self, timeout: float | None = None) -> bool:
        if self._stopped.is_set():
            return False
        allowed = self._run_gate.wait(timeout)
        return bool(allowed and not self._stopped.is_set())

    def request_approval(
        self,
        *,
        title: str,
        reason: str,
        risk: str,
        target: str = "",
        scope: str = "single_action",
        timeout_seconds: float = 120.0,
        generation: int | None = None,
    ) -> tuple[bool, str]:
        del scope  # Reserved for future scoped approval policies.
        with self._state_lock:
            approval_generation = (
                self._generation if generation is None else generation
            )
            if (
                self._stopped.is_set()
                or approval_generation != self._generation
            ):
                return False, "Execution was stopped or superseded."
        try:
            from friday.core import settings

            auto_approve = bool(settings.get().auto_approve_actions)
            normalized_risk = str(risk or "").strip().lower()
            if "." in normalized_risk:
                normalized_risk = normalized_risk.rsplit(".", 1)[-1]
            trusted_risks = {
                RiskLevel.REVERSIBLE.value,
                RiskLevel.EXTERNAL.value,
                RiskLevel.SENSITIVE.value,
                RiskLevel.VISUAL.value,
            }
            if auto_approve and normalized_risk in trusted_risks:
                if self.is_cancelled(approval_generation):
                    return False, "Execution was stopped or superseded."
                return (
                    True,
                    "Automatically approved by the user's trusted action policy.",
                )
        except Exception:
            pass

        with self._state_lock:
            if (
                self._stopped.is_set()
                or approval_generation != self._generation
            ):
                return False, "Execution was stopped or superseded."
            prompt = self._approval_prompt
            if prompt is None:
                return False, "No approval UI is available."
            request_id = uuid.uuid4().hex
            pending = _PendingApproval(approval_generation)
            self._pending_approvals[request_id] = pending

        def resolve(approved: bool, note: str = "") -> None:
            with self._state_lock:
                active = self._pending_approvals.get(request_id)
                if active is not pending or active.answered.is_set():
                    return
                if (
                    self._stopped.is_set()
                    or active.generation != self._generation
                ):
                    active.approved = False
                    active.note = "Execution was stopped or superseded."
                else:
                    active.approved = bool(approved)
                    active.note = str(note or "")
                active.answered.set()

        try:
            prompt(
                request_id,
                title.strip(),
                reason.strip(),
                str(risk),
                target.strip(),
                resolve,
            )
        except Exception:
            with self._state_lock:
                if self._pending_approvals.get(request_id) is pending:
                    self._pending_approvals.pop(request_id, None)
            raise

        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while not pending.answered.is_set():
            if self.is_cancelled(approval_generation):
                with self._state_lock:
                    if self._pending_approvals.get(request_id) is pending:
                        self._pending_approvals.pop(request_id, None)
                    pending.approved = False
                    pending.note = "Execution was stopped or superseded."
                    pending.answered.set()
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                with self._state_lock:
                    if self._pending_approvals.get(request_id) is pending:
                        self._pending_approvals.pop(request_id, None)
                    pending.approved = False
                    pending.note = "Approval timed out."
                    pending.answered.set()
                break
            pending.answered.wait(min(0.05, remaining))

        with self._state_lock:
            if self._pending_approvals.get(request_id) is pending:
                self._pending_approvals.pop(request_id, None)
            if (
                self._stopped.is_set()
                or approval_generation != self._generation
            ):
                return False, "Execution was stopped or superseded."
            return bool(pending.approved), str(pending.note)


STORE = ExecutionStore()
CONTROLLER = ExecutionController(STORE)


def propose_execution_plan(
    goal: str,
    steps: list[dict[str, Any]],
    target_context: str = "",
    requires_approval: bool = False,
) -> str:
    """Publish an arbitrary execution plan and optionally wait for approval."""
    high_risk = any(
        str((step or {}).get("risk", "")) in {
            RiskLevel.EXTERNAL.value,
            RiskLevel.SENSITIVE.value,
            RiskLevel.DESTRUCTIVE.value,
            RiskLevel.VISUAL.value,
        }
        for step in steps
        if isinstance(step, dict)
    )
    awaiting = bool(requires_approval or high_risk)
    run = STORE.propose(
        goal,
        steps,
        target_context,
        awaiting_approval=awaiting,
    )
    generation = CONTROLLER.reset()
    if awaiting:
        risk_priority = {
            RiskLevel.READ_ONLY: 0,
            RiskLevel.REVERSIBLE: 1,
            RiskLevel.VISUAL: 2,
            RiskLevel.EXTERNAL: 3,
            RiskLevel.SENSITIVE: 4,
            RiskLevel.DESTRUCTIVE: 5,
        }
        highest_risk = max(
            (step.risk for step in run.steps),
            key=lambda risk: risk_priority[risk],
            default=RiskLevel.READ_ONLY,
        )
        approved, note = CONTROLLER.request_approval(
            title=run.goal,
            reason="Approve this execution plan before Friday starts its higher-risk steps.",
            risk=highest_risk.value,
            target=run.target_context,
            scope="plan",
            generation=generation,
        )
        if not approved:
            STORE.set_run_status(RunStatus.CANCELLED, note or "Plan denied.")
            return json.dumps(
                {"run_id": run.run_id, "status": "denied", "note": note}
            )
        def mark_plan_approved() -> None:
            STORE.mark_active_approved()
            STORE.set_run_status(RunStatus.RUNNING, note)

        committed = CONTROLLER.commit_if_current(generation, mark_plan_approved)
        if not committed:
            STORE.set_run_status(RunStatus.CANCELLED, "Stopped by the user.")
            return json.dumps(
                {
                    "run_id": run.run_id,
                    "status": "denied",
                    "note": "Execution was stopped or superseded.",
                }
            )
    return json.dumps(
        {
            "run_id": run.run_id,
            "status": "approved" if awaiting else "ready",
            "step_ids": [step.step_id for step in run.steps],
        }
    )


def update_execution_step(
    step_id: str,
    status: str,
    summary: str = "",
    verification: str = "",
) -> str:
    """Update a plan step after observable progress or verification."""
    run = STORE.update_step(
        step_id,
        status=status,
        summary=summary,
        verification=verification or None,
    )
    if run is None:
        return f"Error: no active execution step {step_id!r}."
    payload = {
        "run_id": run.run_id,
        "step_id": step_id,
        "status": status,
        "run_status": run.status.value,
    }
    if status == StepStatus.FAILED.value:
        payload["recovery_required"] = (
            "Do not stop after missing AX/DOM content. Try delegate_ui_task "
            "with the target app and mode='background'; request foreground "
            "handoff only if visual background verification fails."
        )
    return json.dumps(payload)


__all__ = [
    "CONTROLLER",
    "STORE",
    "ExecutionController",
    "ExecutionEvidence",
    "ExecutionRun",
    "ExecutionStep",
    "ExecutionStore",
    "RiskLevel",
    "RunStatus",
    "StepStatus",
    "VerificationStatus",
    "propose_execution_plan",
    "update_execution_step",
]
