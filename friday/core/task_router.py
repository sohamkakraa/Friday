"""Background-first surface routing from user intent."""

from __future__ import annotations

import re

from .tool_specs import ExecutionLane

_VISIBLE = re.compile(
    r"\b(open|show|watch|bring (?:it|this|that) up|pull (?:it|this|that) up|on screen)\b",
    re.IGNORECASE,
)


def user_requested_surface(text: str) -> bool:
    return bool(_VISIBLE.search(text or ""))


def visual_lane(goal: str, has_target_window: bool) -> ExecutionLane:
    if user_requested_surface(goal):
        return ExecutionLane.SHARED_FOREGROUND
    if has_target_window:
        return ExecutionLane.TARGETED_BACKGROUND
    return ExecutionLane.SHARED_FOREGROUND


__all__ = ["user_requested_surface", "visual_lane"]
