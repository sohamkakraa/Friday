"""Task-agnostic execution metadata for Friday tools."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Mapping


class ExecutionLane(str, Enum):
    HEADLESS = "headless"
    TARGETED_BACKGROUND = "targeted_background"
    SHARED_FOREGROUND = "shared_foreground"


class Effect(str, Enum):
    READ = "read"
    REVERSIBLE = "reversible"
    EXTERNAL = "external"
    SENSITIVE = "sensitive"
    DESTRUCTIVE = "destructive"


@dataclass(frozen=True)
class ToolSpec:
    lane: ExecutionLane
    effect: Effect
    approval: bool
    verifier: str
    interaction_domain: str


TOOL_SPECS: Mapping[str, ToolSpec] = MappingProxyType(
    {
        # Network reads.
        "search_web": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "network"
        ),
        "fetch_url": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "network"
        ),
        # Capability negotiation and execution bookkeeping.
        "request_capability": ToolSpec(
            ExecutionLane.HEADLESS,
            Effect.REVERSIBLE,
            False,
            "capability_state",
            "capability",
        ),
        "list_capabilities": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "capability"
        ),
        "propose_execution_plan": ToolSpec(
            ExecutionLane.HEADLESS,
            Effect.REVERSIBLE,
            False,
            "execution_state",
            "execution",
        ),
        "update_execution_step": ToolSpec(
            ExecutionLane.HEADLESS,
            Effect.REVERSIBLE,
            False,
            "execution_state",
            "execution",
        ),
        # Private memory. Persisting or deleting memory always needs consent.
        "recall_context": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "memory"
        ),
        "remember_context": ToolSpec(
            ExecutionLane.HEADLESS,
            Effect.SENSITIVE,
            True,
            "memory_readback",
            "memory",
        ),
        "forget_context": ToolSpec(
            ExecutionLane.HEADLESS,
            Effect.DESTRUCTIVE,
            True,
            "memory_absence",
            "memory",
        ),
        "inspect_context": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "memory"
        ),
        # Filesystem reads and mutations.
        "list_files": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "path"
        ),
        "read_file": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "path"
        ),
        "find_files": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "path"
        ),
        "write_file": ToolSpec(
            ExecutionLane.HEADLESS,
            Effect.REVERSIBLE,
            True,
            "file_readback",
            "path",
        ),
        "open_file": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.REVERSIBLE,
            True,
            "frontmost_app",
            "global",
        ),
        # Browser state.
        "get_current_tab": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "browser"
        ),
        "get_open_tabs": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "browser"
        ),
        "open_url": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.REVERSIBLE,
            False,
            "current_tab",
            "global",
        ),
        "search_in_browser": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.REVERSIBLE,
            False,
            "current_tab",
            "global",
        ),
        # Application lifecycle and focus.
        "get_running_apps": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "app"
        ),
        "get_frontmost_app": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "app"
        ),
        "open_app": ToolSpec(
            ExecutionLane.TARGETED_BACKGROUND,
            Effect.REVERSIBLE,
            False,
            "process_state",
            "app",
        ),
        "focus_app": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.REVERSIBLE,
            False,
            "frontmost_app",
            "global",
        ),
        "quit_app": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.DESTRUCTIVE,
            True,
            "process_state",
            "global",
        ),
        # Local reads.
        "get_clipboard": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "clipboard"
        ),
        "take_screenshot": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "display"
        ),
        "get_system_info": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "system"
        ),
        "get_current_datetime": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "system"
        ),
        "read_ui_tree": ToolSpec(
            ExecutionLane.TARGETED_BACKGROUND,
            Effect.READ,
            False,
            "tool_result",
            "app",
        ),
        "get_terminal_output": ToolSpec(
            ExecutionLane.HEADLESS, Effect.READ, False, "tool_result", "terminal"
        ),
        # Local mutations and arbitrary code execution.
        "set_clipboard": ToolSpec(
            ExecutionLane.HEADLESS,
            Effect.REVERSIBLE,
            True,
            "clipboard_readback",
            "clipboard",
        ),
        "run_shell_command": ToolSpec(
            ExecutionLane.HEADLESS,
            Effect.SENSITIVE,
            True,
            "exit_code",
            "process",
        ),
        "run_applescript": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.SENSITIVE,
            True,
            "app_readback",
            "app",
        ),
        "run_jxa": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.SENSITIVE,
            True,
            "app_readback",
            "app",
        ),
        "run_browser_js": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.EXTERNAL,
            True,
            "dom_readback",
            "browser",
        ),
        "perform_ui_action": ToolSpec(
            ExecutionLane.TARGETED_BACKGROUND,
            Effect.SENSITIVE,
            True,
            "ax_readback",
            "pid",
        ),
        "delegate_ui_task": ToolSpec(
            ExecutionLane.TARGETED_BACKGROUND,
            Effect.SENSITIVE,
            True,
            "post_observation",
            "pid",
        ),
        "start_terminal_session": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.REVERSIBLE,
            True,
            "process_state",
            "global",
        ),
        "send_to_terminal": ToolSpec(
            ExecutionLane.SHARED_FOREGROUND,
            Effect.SENSITIVE,
            True,
            "terminal_output",
            "global",
        ),
    }
)


def get_tool_spec(name: str) -> ToolSpec:
    """Return explicit safety metadata, raising for unclassified tools."""
    normalized = str(name or "").strip()
    try:
        return TOOL_SPECS[normalized]
    except KeyError as exc:
        raise KeyError(
            f"Tool {normalized or name!r} has no explicit execution safety specification."
        ) from exc


__all__ = [
    "Effect",
    "ExecutionLane",
    "TOOL_SPECS",
    "ToolSpec",
    "get_tool_spec",
]
