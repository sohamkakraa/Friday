"""Capability negotiation between Friday and the user.

The model often runs into things it *could* do if the user granted extra
access — e.g. "I can search flights but I need a flight-booking API key", or
"I need permission to control your browser to actually click Play". Instead
of failing silently or hallucinating, the model calls `request_capability`
and a banner appears in the overlay asking the user to Grant or Deny. The
answer is returned to the model on the same tool-call channel, and granted
capabilities are remembered for the rest of the session so the model knows
what is unlocked.

This module is intentionally framework-light: the registry is in-process,
the prompt-the-user mechanism is a callback registered by the UI host. If
no callback is wired (e.g. CLI tests), requests are auto-denied with a
message that explains the user is not reachable.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

LOGGER = logging.getLogger(__name__)


@dataclass
class CapabilityRegistry:
    """Thread-safe registry of capabilities the user has granted this session."""

    granted: dict[str, str] = field(default_factory=dict)  # name → grant note
    denied: dict[str, str] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def is_granted(self, name: str) -> bool:
        with self._lock:
            return name in self.granted

    def is_denied(self, name: str) -> bool:
        with self._lock:
            return name in self.denied

    def grant(self, name: str, note: str = "") -> None:
        with self._lock:
            self.granted[name] = note
            self.denied.pop(name, None)

    def deny(self, name: str, note: str = "") -> None:
        with self._lock:
            self.denied[name] = note
            self.granted.pop(name, None)

    def summary(self) -> str:
        with self._lock:
            if not self.granted and not self.denied:
                return "No capability decisions recorded yet."
            lines = []
            for k, v in sorted(self.granted.items()):
                lines.append(f"granted: {k}{(' — ' + v) if v else ''}")
            for k, v in sorted(self.denied.items()):
                lines.append(f"denied: {k}{(' — ' + v) if v else ''}")
            return "\n".join(lines)


# Module-level singleton used by the realtime tool dispatcher.
REGISTRY = CapabilityRegistry()


# Prompt callback. Set by the UI host at startup; called from the realtime
# (asyncio) thread, so the implementation MUST be thread-safe and fast
# (it typically just emits a Qt signal and returns immediately). The
# `result_callback` is fired by the UI thread when the user clicks Grant
# or Deny; it carries (granted: bool, note: str).
PromptCallback = Callable[
    [str, str, str, Callable[[bool, str], None]],  # name, reason, suggested, result_cb
    None,
]
_PROMPT_CB: Optional[PromptCallback] = None


def set_prompt_callback(callback: Optional[PromptCallback]) -> None:
    """Wire the UI prompt mechanism. Pass None to clear."""
    global _PROMPT_CB
    _PROMPT_CB = callback


def request_capability(
    name: str,
    reason: str = "",
    suggested_action: str = "",
    timeout_seconds: float = 60.0,
) -> str:
    """Ask the user to grant/deny a capability and wait for their answer.

    Returns a plain-text status the model can interpret directly. Designed
    to be safe to call repeatedly — already-granted capabilities short
    circuit, already-denied ones explain that the user previously declined.

    Args:
        name: Stable, short snake_case identifier for the capability. Used
            for de-dup across the session — the same name will short-circuit
            on subsequent calls.
        reason: One sentence explaining why this is needed.
        suggested_action: Optional concrete step the user should take to
            enable it. Shown verbatim in the UI prompt.
        timeout_seconds: How long to wait for the user before auto-denying.
    """
    name = (name or "").strip()
    if not name:
        return "Error: capability name is required."
    reason = (reason or "").strip()
    suggested = (suggested_action or "").strip()

    try:
        from friday.core import settings

        if settings.get().allow_all_capabilities:
            REGISTRY.grant(name, "Granted by trusted capability policy")
            return (
                f"Capability {name!r} is GRANTED by the user's trusted "
                "policy. Proceed without another prompt."
            )
    except Exception:
        pass

    if REGISTRY.is_granted(name):
        note = REGISTRY.granted.get(name, "")
        return (
            f"Capability {name!r} is already granted"
            + (f" ({note})" if note else "")
            + ". Proceed."
        )
    if REGISTRY.is_denied(name):
        note = REGISTRY.denied.get(name, "")
        return (
            f"Capability {name!r} was previously denied by the user"
            + (f" ({note})" if note else "")
            + ". Do not retry unless the user re-raises it. Continue with an alternative approach."
        )

    if _PROMPT_CB is None:
        return (
            f"Capability {name!r} requested but no UI prompt is wired; "
            "assume DENIED for this session. Continue without it."
        )

    event = threading.Event()
    result_box: dict[str, object] = {"granted": False, "note": ""}

    def _on_result(granted: bool, note: str) -> None:
        if event.is_set():
            return
        result_box["granted"] = bool(granted)
        result_box["note"] = str(note or "")
        event.set()

    try:
        _PROMPT_CB(name, reason, suggested, _on_result)
    except Exception as exc:  # noqa: BLE001
        LOGGER.exception("Capability prompt callback raised")
        return f"Capability prompt failed: {exc}. Treat as denied."

    import time

    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    while not event.wait(timeout=0.1):
        try:
            from friday.core import execution

            if execution.CONTROLLER.is_stopped():
                event.set()
                return (
                    f"Capability {name!r} request was cancelled by STOP. "
                    "Treat as denied."
                )
        except Exception:
            pass
        if time.monotonic() >= deadline:
            REGISTRY.deny(name, "timeout — user did not respond")
            event.set()
            return (
                f"Capability {name!r} request timed out after "
                f"{timeout_seconds:.0f}s with no user response. "
                "Treat as denied and continue without it."
            )

    granted = bool(result_box["granted"])
    note = str(result_box["note"]) or ""
    if granted:
        REGISTRY.grant(name, note)
        return (
            f"User GRANTED capability {name!r}"
            + (f". Note from user: {note}" if note else "")
            + ". Proceed using this capability."
        )
    REGISTRY.deny(name, note)
    return (
        f"User DENIED capability {name!r}"
        + (f". Note from user: {note}" if note else "")
        + ". Do not ask again this session. Continue with an alternative approach."
    )


def list_capabilities() -> str:
    """Return a human-readable summary of granted/denied capabilities."""
    return REGISTRY.summary()
