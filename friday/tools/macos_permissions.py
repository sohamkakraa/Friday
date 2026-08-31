"""Typed, non-prompting macOS TCC permission checks."""

from __future__ import annotations

import ctypes
import ctypes.util
import sys

from friday.core.computer_types import PermissionSnapshot, PermissionState


def _framework(name: str) -> ctypes.CDLL | None:
    path = ctypes.util.find_library(name)
    if not path:
        return None
    try:
        return ctypes.CDLL(path)
    except OSError:
        return None


def _bool_symbol(
    library: ctypes.CDLL | None, name: str
) -> PermissionState:
    if library is None:
        return PermissionState.UNAVAILABLE
    try:
        function = getattr(library, name)
        function.argtypes = []
        function.restype = ctypes.c_bool
        return (
            PermissionState.GRANTED
            if bool(function())
            else PermissionState.DENIED
        )
    except (AttributeError, OSError):
        return PermissionState.UNAVAILABLE


def permission_snapshot() -> PermissionSnapshot:
    """Return current TCC state without presenting a system prompt."""
    if sys.platform != "darwin":
        unavailable = PermissionState.UNAVAILABLE
        return PermissionSnapshot(unavailable, unavailable, unavailable)
    app_services = _framework("ApplicationServices")
    core_graphics = _framework("CoreGraphics")
    return PermissionSnapshot(
        screen_recording=_bool_symbol(
            core_graphics, "CGPreflightScreenCaptureAccess"
        ),
        accessibility=_bool_symbol(app_services, "AXIsProcessTrusted"),
        post_events=_bool_symbol(core_graphics, "CGPreflightPostEventAccess"),
    )


def secure_input_enabled() -> bool | None:
    """Return Secure Event Input state, or None when unavailable."""
    if sys.platform != "darwin":
        return None
    hitoolbox = _framework("Carbon")
    if hitoolbox is None:
        return None
    try:
        function = getattr(hitoolbox, "IsSecureEventInputEnabled")
        function.argtypes = []
        function.restype = ctypes.c_ubyte
        return bool(function())
    except (AttributeError, OSError):
        return None


def format_permission_help(snapshot: PermissionSnapshot) -> str:
    missing = []
    if snapshot.screen_recording not in {
        PermissionState.GRANTED,
        PermissionState.UNAVAILABLE,
    }:
        missing.append("Screen Recording")
    if snapshot.accessibility not in {
        PermissionState.GRANTED,
        PermissionState.UNAVAILABLE,
    }:
        missing.append("Accessibility")
    if snapshot.post_events not in {
        PermissionState.GRANTED,
        PermissionState.UNAVAILABLE,
    }:
        missing.append("Post Events")
    if not missing:
        return "macOS computer permissions are ready."
    return (
        "Missing macOS permission: "
        + ", ".join(missing)
        + ". Open System Settings → Privacy & Security and grant access to "
        "the signed Friday application."
    )


__all__ = [
    "format_permission_help",
    "permission_snapshot",
    "secure_input_enabled",
]
