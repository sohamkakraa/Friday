"""Promote verified experiences into durable local memory."""

from __future__ import annotations

import re
import time

from .execution import ExecutionRun, StepStatus, VerificationStatus
from .memory_store import MemoryStore
from .memory_types import MemoryKind, MemoryRecord
from .privacy import redact_text


def _key(text: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", text.casefold())[:12])


def consolidate_run(store: MemoryStore, run: ExecutionRun, retention_days: int = 30) -> MemoryRecord:
    outcomes = [
        f"{step.title}: {step.summary or step.status.value}"
        for step in run.steps
    ]
    verified = bool(run.steps) and all(
        step.status in {StepStatus.COMPLETED, StepStatus.SKIPPED}
        and step.verification
        in {
            VerificationStatus.VERIFIED,
            VerificationStatus.NOT_REQUIRED,
        }
        for step in run.steps
    )
    summary = redact_text(
        f"Task: {run.goal}. Target: {run.target_context or 'unspecified'}. "
        f"Outcome: {run.status.value}. " + " ".join(outcomes)
    )
    episode = MemoryRecord.create(
        MemoryKind.EPISODE,
        summary,
        entities=tuple(filter(None, [run.target_context])),
        confidence=0.8 if verified else 0.55,
        salience=0.7 if verified else 0.4,
        provenance=f"execution:{run.run_id}",
        expires_at=time.time() + retention_days * 86_400,
    )
    store.put(episode)
    if verified and len(run.steps) >= 2:
        canonical = f"routine:{_key(run.goal)}"
        existing = next(
            (item for item in store.list(MemoryKind.ROUTINE) if item.canonical_key == canonical),
            None,
        )
        if existing:
            store.mark_used(existing.memory_id, True)
        else:
            store.put(
                MemoryRecord.create(
                    MemoryKind.ROUTINE,
                    "For this intent, a successful sequence was: "
                    + " → ".join(step.title for step in run.steps),
                    canonical_key=canonical,
                    entities=tuple(filter(None, [run.target_context])),
                    confidence=0.58,
                    salience=0.6,
                    provenance=f"execution:{run.run_id}",
                )
            )
    return episode


def remember_explicit(
    store: MemoryStore,
    summary: str,
    kind: MemoryKind = MemoryKind.PREFERENCE,
    canonical_key: str = "",
    entities: tuple[str, ...] = (),
    injectable: bool = True,
) -> MemoryRecord:
    return store.put(
        MemoryRecord.create(
            kind,
            redact_text(summary),
            canonical_key=canonical_key or f"{kind.value}:{_key(summary)}",
            entities=entities,
            confidence=1.0,
            salience=0.9,
            pinned=True,
            injectable=injectable,
            provenance="explicit-user",
        )
    )


__all__ = ["consolidate_run", "remember_explicit"]
