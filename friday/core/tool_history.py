"""Session-scoped tool-call history for Friday.

Every tool dispatch is recorded with start/finish timestamps, the response_id
the call belongs to (so parallel calls in one response naturally group), a
short args preview, and a classified outcome (ok / blocked / error). The
history powers the "Tools" panel in the overlay; nothing here is persisted to
disk — it lives for the duration of one app run.

Thread-safe so the asyncio dispatch side and the Qt UI side can read/write
concurrently. Subscribers are notified after each mutation so the UI can
repaint without polling.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Optional

LOGGER = logging.getLogger(__name__)


@dataclass
class ToolEntry:
    """One recorded tool dispatch."""

    entry_id: str
    call_id: str
    response_id: str
    name: str
    args_preview: str
    started_at: float  # epoch seconds
    run_id: str = ""
    step_id: str = ""
    finished_at: Optional[float] = None
    status: str = "running"  # running / ok / blocked / error
    result_preview: str = ""
    full_result: str = ""  # kept short — never store full HTML dumps

    @property
    def duration_ms(self) -> Optional[int]:
        if self.finished_at is None:
            return None
        return int((self.finished_at - self.started_at) * 1000)


# Patterns we recognise in tool result text to give the UI a clear icon.
_BLOCK_KEYS = (
    "Cloudflare bot challenge",
    "cookie/consent wall",
    "JS-only SPA shell",
    "captcha gate",
    "login wall",
    "near-empty JS-only response",
    "blocked/rate-limited",
)


def _classify_result(result: str) -> str:
    """Return 'ok' / 'blocked' / 'error' from a tool's textual return value."""
    if not result:
        return "ok"
    head = result[:400]
    lowered = head.lower().lstrip()
    nonzero_exit = re.search(r"\bexit code:\s*(-?\d+)", lowered)
    if lowered.startswith(("error", "failed", "rejected", "cancelled")) or (
        nonzero_exit is not None and int(nonzero_exit.group(1)) != 0
    ):
        for marker in _BLOCK_KEYS:
            if marker in head:
                return "blocked"
        if "HTTP 4" in head or "HTTP 5" in head or "blocked" in head.lower():
            return "blocked"
        return "error"
    return "ok"


class ToolHistoryLog:
    """In-memory log of tool calls. Subscribers are notified after each change."""

    def __init__(self, max_entries: int = 500) -> None:
        self._lock = threading.RLock()
        self._entries: list[ToolEntry] = []
        self._subscribers: list[Callable[[], None]] = []
        self._max_entries = max_entries

    def subscribe(self, callback: Callable[[], None]) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def start(
        self,
        *,
        call_id: str,
        response_id: str,
        name: str,
        args_preview: str,
        run_id: str = "",
        step_id: str = "",
    ) -> str:
        """Record a tool that has just begun running. Returns the entry_id."""
        if not run_id or not step_id:
            try:
                from friday.core import execution

                active = execution.STORE.active_run()
                if active is not None:
                    run_id = run_id or active.run_id
                    step_id = step_id or active.current_step_id
                    if not step_id:
                        pending = next(
                            (
                                step
                                for step in active.steps
                                if step.status
                                not in execution.TERMINAL_STEP_STATUSES
                            ),
                            None,
                        )
                        step_id = pending.step_id if pending else ""
            except Exception:
                pass
        entry = ToolEntry(
            entry_id=uuid.uuid4().hex,
            call_id=call_id or "",
            response_id=response_id or "",
            name=name or "?",
            args_preview=args_preview or "",
            started_at=time.time(),
            run_id=run_id,
            step_id=step_id,
        )
        with self._lock:
            self._entries.append(entry)
            if len(self._entries) > self._max_entries:
                # Drop oldest entries to bound memory. Keep at least one batch
                # of recent calls intact for typical sessions.
                self._entries = self._entries[-self._max_entries :]
        self._notify()
        return entry.entry_id

    def finish(self, entry_id: str, *, result: str) -> None:
        """Mark an entry done without retaining provider/tool content."""
        raw_result = result or ""
        status = _classify_result(raw_result)
        with self._lock:
            entry = next((e for e in self._entries if e.entry_id == entry_id), None)
            if entry is None:
                return
            entry.finished_at = time.time()
            entry.status = status
            entry.result_preview = (
                f"{status} · {len(raw_result)} characters returned"
            )
            entry.full_result = ""
        self._notify()

    def snapshot(self) -> list[ToolEntry]:
        """Return a *copy* of the entries list (safe to iterate from any thread)."""
        with self._lock:
            return list(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries = []
        self._notify()

    def _notify(self) -> None:
        # Notify outside the lock to avoid re-entrancy bugs when a subscriber
        # synchronously calls back into snapshot().
        cbs = list(self._subscribers)
        for cb in cbs:
            try:
                cb()
            except Exception:  # noqa: BLE001
                LOGGER.exception("Tool-history subscriber raised")


# Module-level singleton. Same pattern as settings.STORE.
LOG = ToolHistoryLog()


__all__ = ["ToolEntry", "ToolHistoryLog", "LOG"]
