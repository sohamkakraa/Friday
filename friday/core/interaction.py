"""One process-wide lease for tools that can change shared Mac UI state."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True)
class LeaseSnapshot:
    owner: str = ""
    acquired_at: float = 0.0


class InteractionLease:
    """Serialize focus, keyboard, pointer, and app/window mutations."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._owner = ""
        self._acquired_at = 0.0

    @contextmanager
    def acquire(self, owner: str, timeout: float | None = None) -> Iterator[None]:
        if timeout is None:
            acquired = self._lock.acquire()
        else:
            acquired = self._lock.acquire(timeout=max(0.0, timeout))
        if not acquired:
            raise TimeoutError(f"Mac interaction lease is busy ({self.snapshot().owner}).")
        with self._state_lock:
            self._owner = owner
            self._acquired_at = time.time()
        try:
            yield
        finally:
            with self._state_lock:
                self._owner = ""
                self._acquired_at = 0.0
            self._lock.release()

    def snapshot(self) -> LeaseSnapshot:
        with self._state_lock:
            return LeaseSnapshot(self._owner, self._acquired_at)


LEASE = InteractionLease()
_TARGETS_LOCK = threading.Lock()
_TARGET_LEASES: dict[str, InteractionLease] = {}


def lease_for_target(target_key: str) -> InteractionLease:
    """Return a stable lease so different apps may run independently."""
    normalized = target_key.strip() or "unknown"
    with _TARGETS_LOCK:
        lease = _TARGET_LEASES.get(normalized)
        if lease is None:
            lease = InteractionLease()
            _TARGET_LEASES[normalized] = lease
        return lease


__all__ = ["InteractionLease", "LEASE", "LeaseSnapshot", "lease_for_target"]
