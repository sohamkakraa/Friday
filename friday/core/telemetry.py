"""Bounded, content-free operational telemetry for reliability diagnostics."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any


_ALLOWED_FIELDS = {
    "action_id",
    "backend",
    "call_id",
    "cancelled_count",
    "cost_usd",
    "duration_ms",
    "error_code",
    "generation",
    "permission",
    "queue_depth",
    "response_id",
    "retry",
    "run_id",
    "session_id",
    "status",
    "step_id",
    "tool",
    "turn_id",
    "verified",
}


@dataclass(frozen=True)
class TelemetryEvent:
    name: str
    timestamp: float
    fields: dict[str, bool | float | int | str]


class TelemetryBuffer:
    def __init__(self, max_events: int = 2_000) -> None:
        self._events: deque[TelemetryEvent] = deque(
            maxlen=max(100, int(max_events))
        )
        self._lock = threading.RLock()

    def emit(self, name: str, **fields: Any) -> None:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("Telemetry event name is required.")
        unknown = set(fields) - _ALLOWED_FIELDS
        if unknown:
            raise ValueError(
                "Content-bearing or unknown telemetry fields are forbidden: "
                + ", ".join(sorted(unknown))
            )
        sanitized: dict[str, bool | float | int | str] = {}
        for key, value in fields.items():
            if isinstance(value, bool):
                sanitized[key] = value
            elif isinstance(value, int):
                sanitized[key] = value
            elif isinstance(value, float):
                sanitized[key] = round(value, 6)
            else:
                sanitized[key] = str(value or "")[:160]
        event = TelemetryEvent(clean_name, time.time(), sanitized)
        with self._lock:
            self._events.append(event)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(event) for event in self._events]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


TELEMETRY = TelemetryBuffer()


__all__ = ["TELEMETRY", "TelemetryBuffer", "TelemetryEvent"]
