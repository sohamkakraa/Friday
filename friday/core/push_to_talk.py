"""Global push-to-talk hotkey for Friday.

Listens for a configurable key (default ``F5``) anywhere on the system — even
when the Friday overlay isn't focused — and toggles the mic on while the key
is held down, then back off when it is released. macOS push-to-talk feel.

Why a separate listener vs. Qt's local shortcuts
------------------------------------------------
Qt's :class:`QShortcut` and ``keyPressEvent`` only fire when the focused widget
is one of ours, which defeats the point of PTT — the user wants to look at
Slack/Spotify/Safari and just hold a key to talk. We use ``pynput`` (a small
pyobjc-Quartz wrapper) to install a system-wide event tap. That same tap
requires Input Monitoring / Accessibility permission on macOS, which Friday
already requests for ``send_to_terminal`` and Computer Use, so there is no
additional permission surface.

Threading model
---------------
``pynput`` callbacks run on its own listener thread. Anything that touches
Qt widgets or the asyncio event loop must be marshalled via the host's
``on_press`` / ``on_release`` callbacks (which are expected to do their own
thread-safe scheduling — e.g. ``QTimer.singleShot(0, …)`` or
``loop.call_soon_threadsafe(…)``).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable, Optional

LOGGER = logging.getLogger(__name__)

# Map of friendly hotkey names → pynput.keyboard.Key attribute names.
# Restrict to non-printing keys so we don't accidentally swallow keystrokes
# the user actually wants to type elsewhere.
SUPPORTED_HOTKEYS = {
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "f13", "f14", "f15", "f16", "f17", "f18", "f19",
    "caps_lock", "right_option", "right_cmd",
}


class PushToTalkListener:
    """Global hotkey listener for push-to-talk.

    Parameters
    ----------
    hotkey : str
        Friendly key name (see :data:`SUPPORTED_HOTKEYS`). Default ``"f5"``.
    on_press : callable
        Called once per discrete press (auto-repeat is suppressed).
    on_release : callable
        Called when the key is released.

    The listener auto-suppresses macOS key auto-repeat so press/release fire
    exactly once per physical keystroke — otherwise holding F5 would emit a
    flood of "press" events at the OS repeat rate.
    """

    def __init__(
        self,
        on_press: Callable[[], None],
        on_release: Callable[[], None],
        hotkey: str = "f5",
    ) -> None:
        self._on_press = on_press
        self._on_release = on_release
        self.hotkey = (hotkey or "f5").strip().lower()
        if self.hotkey not in SUPPORTED_HOTKEYS:
            LOGGER.warning(
                "Unsupported PTT hotkey %r; falling back to f5", self.hotkey
            )
            self.hotkey = "f5"
        self._listener = None  # type: ignore[var-annotated]
        self._held = False
        self._lock = threading.Lock()

    def start(self) -> None:
        """Begin listening. No-op if already running."""
        if self._listener is not None:
            return
        try:
            from pynput import keyboard  # local import: heavy pyobjc bringup
        except ImportError as exc:
            LOGGER.error("pynput unavailable, push-to-talk disabled: %s", exc)
            return

        try:
            target_key = getattr(keyboard.Key, self.hotkey)
        except AttributeError:
            LOGGER.error("pynput has no key %r; PTT disabled", self.hotkey)
            return

        # Track event arrivals so we can detect "permission not granted" —
        # the listener thread runs, but no events ever reach our callbacks
        # because macOS dropped them before the event tap.
        self._events_seen = 0
        debug_keys = (
            os.environ.get("FRIDAY_PTT_DEBUG")
            or os.environ.get("ARIA_PTT_DEBUG")  # pre-rename name
            or ""
        ).strip().lower() in {"1", "true", "yes"}

        def _on_press(key: object) -> None:
            self._events_seen += 1
            if debug_keys:
                LOGGER.info("[PTT debug] press: %r (target=%r)", key, target_key)
            if key != target_key:
                return
            with self._lock:
                if self._held:
                    return  # collapse auto-repeat into one logical press
                self._held = True
            try:
                self._on_press()
            except Exception:  # noqa: BLE001 - listener thread must not die
                LOGGER.exception("PTT on_press callback raised")

        def _on_release(key: object) -> None:
            self._events_seen += 1
            if debug_keys:
                LOGGER.info("[PTT debug] release: %r (target=%r)", key, target_key)
            if key != target_key:
                return
            with self._lock:
                if not self._held:
                    return
                self._held = False
            try:
                self._on_release()
            except Exception:  # noqa: BLE001
                LOGGER.exception("PTT on_release callback raised")

        # The listener installs a CGEventTap; needs Input Monitoring perm on
        # macOS 10.15+. macOS does NOT prompt automatically on tap creation —
        # the user has to add the Python binary in System Settings → Privacy
        # & Security → Input Monitoring. We log a hint after a few seconds
        # if zero events have arrived (= permission almost certainly missing).
        self._listener = keyboard.Listener(on_press=_on_press, on_release=_on_release)
        self._listener.daemon = True
        self._listener.start()
        LOGGER.info(
            "Push-to-talk listener started on key %s. If F-row keys don't work, "
            "either enable 'Use F1, F2… as standard function keys' in System "
            "Settings → Keyboard, or set FRIDAY_PUSH_TO_TALK_KEY=right_option "
            "(or another non-F-row key from %s).",
            self.hotkey,
            sorted(SUPPORTED_HOTKEYS),
        )

        def _diagnostic() -> None:
            time.sleep(8.0)
            if self._listener is None:
                return
            if self._events_seen == 0:
                LOGGER.warning(
                    "Push-to-talk has seen ZERO key events in 8s. The most "
                    "likely cause is missing Input Monitoring permission for "
                    "the Python process. Add it in System Settings → Privacy "
                    "& Security → Input Monitoring (drag the Python binary "
                    "shown in `which python3` or your terminal app into the "
                    "list and enable the toggle), then restart Friday. Set "
                    "FRIDAY_PTT_DEBUG=1 to log every key event for diagnosis."
                )

        threading.Thread(target=_diagnostic, daemon=True).start()

    def stop(self) -> None:
        """Stop listening; safe to call repeatedly."""
        if self._listener is None:
            return
        try:
            self._listener.stop()
        except Exception:  # noqa: BLE001
            pass
        self._listener = None

    def is_running(self) -> bool:
        return self._listener is not None

    def _ensure_release_after(self, delay_s: float = 5.0) -> None:
        """Watchdog: if a press fires but the OS never delivers a release
        (e.g. focus switches mid-press), force a release after ``delay_s``.

        Currently unused — kept for future hardening if we see stuck-on PTT
        in practice. Listener uses a quartz tap so misses are very rare.
        """
        def _watch() -> None:
            time.sleep(delay_s)
            with self._lock:
                stuck = self._held
                if stuck:
                    self._held = False
            if stuck:
                try:
                    self._on_release()
                except Exception:  # noqa: BLE001
                    LOGGER.exception("PTT watchdog release raised")

        threading.Thread(target=_watch, daemon=True).start()


__all__ = ["PushToTalkListener", "SUPPORTED_HOTKEYS"]
