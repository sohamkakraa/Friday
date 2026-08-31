"""Tool-call dispatcher for Friday's realtime model."""

from __future__ import annotations

from typing import Callable

from friday.core import execution
from friday.core.interaction import LEASE
from friday.core.tool_specs import TOOL_SPECS, ExecutionLane, get_tool_spec
from friday.tools import (
    apps,
    browser,
    capabilities,
    computer_use,
    filesystem,
    memory,
    system,
    terminal,
    web_search,
)


class ToolExecutor:
    """Execute model-requested tools and always return a string result."""

    def __init__(self) -> None:
        self.tools: dict[str, Callable[..., str]] = {
            "search_web": web_search.search_web,
            "fetch_url": web_search.fetch_url,
            "request_capability": capabilities.request_capability,
            "list_capabilities": capabilities.list_capabilities,
            "recall_context": memory.recall_context,
            "remember_context": memory.remember_context,
            "forget_context": memory.forget_context,
            "inspect_context": memory.inspect_context,
            "propose_execution_plan": execution.propose_execution_plan,
            "update_execution_step": execution.update_execution_step,
            "list_files": filesystem.list_files,
            "read_file": filesystem.read_file,
            "write_file": filesystem.write_file,
            "open_file": filesystem.open_file,
            "find_files": filesystem.find_files,
            "open_url": browser.open_url,
            "get_current_tab": browser.get_current_tab,
            "get_open_tabs": browser.get_open_tabs,
            "search_in_browser": browser.search_in_browser,
            "open_app": apps.open_app,
            "quit_app": apps.quit_app,
            "get_running_apps": apps.get_running_apps,
            "focus_app": apps.focus_app,
            "get_frontmost_app": apps.get_frontmost_app,
            "get_clipboard": system.get_clipboard,
            "set_clipboard": system.set_clipboard,
            "take_screenshot": system.take_screenshot,
            "get_system_info": system.get_system_info,
            "get_current_datetime": system.get_current_datetime,
            "run_shell_command": system.run_shell_command,
            "run_applescript": system.run_applescript,
            "run_jxa": system.run_jxa,
            "run_browser_js": system.run_browser_js,
            "read_ui_tree": system.read_ui_tree,
            "perform_ui_action": system.perform_ui_action,
            "delegate_ui_task": computer_use.delegate_ui_task,
            "start_terminal_session": terminal.start_terminal_session,
            "send_to_terminal": terminal.send_to_terminal,
            "get_terminal_output": terminal.get_terminal_output,
        }
        missing_specs = sorted(set(self.tools) - set(TOOL_SPECS))
        if missing_specs:
            raise RuntimeError(
                "ToolExecutor has tools without explicit safety specifications: "
                + ", ".join(missing_specs)
            )

    def execute(self, tool_name: str, arguments: dict) -> str:
        """Dispatch a tool call by name, returning descriptive output or an error string."""
        try:
            func = self.tools.get(tool_name)
            if func is None:
                return f"Error: unknown tool {tool_name!r}."
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return f"Error: arguments for {tool_name!r} must be a dictionary."
            try:
                spec = get_tool_spec(tool_name)
            except KeyError:
                return (
                    f"Error: tool {tool_name!r} has no explicit execution "
                    "safety classification."
                )

            generation = execution.CONTROLLER.capture_generation()
            if execution.CONTROLLER.is_cancelled(generation):
                return f"Error: execution cancelled before {tool_name}."

            approval_precondition = ""
            if spec.approval:
                target = str(
                    arguments.get("app")
                    or arguments.get("path")
                    or arguments.get("browser")
                    or ""
                )
                if tool_name == "run_browser_js":
                    with LEASE.acquire("run_browser_js-preflight"):
                        approval_precondition = browser.get_current_tab()
                    target = approval_precondition
                approved, note = execution.CONTROLLER.request_approval(
                    title=f"Allow {tool_name.replace('_', ' ')}?",
                    reason=(
                        "This action can change local or external state. "
                        f"Arguments: {self._preview_arguments(arguments)}"
                    ),
                    risk=spec.effect.value,
                    target=target,
                    generation=generation,
                )
                if execution.CONTROLLER.is_cancelled(generation):
                    return f"Error: execution cancelled before {tool_name}."
                if not approved:
                    return f"Error: user denied {tool_name}. {note}".strip()

            lane = spec.lane
            if tool_name == "open_app" and not arguments.get("background", True):
                lane = ExecutionLane.SHARED_FOREGROUND
            if (
                tool_name == "delegate_ui_task"
            ):
                requested_mode = str(
                    arguments.get("mode") or "auto"
                ).strip().lower()
                if requested_mode == "auto":
                    try:
                        from friday.core import settings

                        requested_mode = str(
                            settings.get().computer_use_mode
                        ).strip().lower()
                    except Exception:
                        requested_mode = "foreground"
                if requested_mode != "background":
                    lane = ExecutionLane.SHARED_FOREGROUND

            if lane == ExecutionLane.SHARED_FOREGROUND:
                with LEASE.acquire(tool_name):
                    if execution.CONTROLLER.is_cancelled(generation):
                        return f"Error: execution cancelled before {tool_name}."
                    if tool_name == "run_browser_js":
                        current_target = browser.get_current_tab()
                        if current_target != approval_precondition:
                            return (
                                "Error: browser target changed after approval; "
                                "action was not executed."
                            )
                    result = func(**arguments)
            else:
                if execution.CONTROLLER.is_cancelled(generation):
                    return f"Error: execution cancelled before {tool_name}."
                result = func(**arguments)
            return str(result)
        except Exception as exc:  # noqa: BLE001 - tool layer must convert all failures to text
            return f"Error executing {tool_name}: {exc}"

    @staticmethod
    def _preview_arguments(arguments: dict, limit: int = 180) -> str:
        parts = []
        for key, value in arguments.items():
            if any(
                marker in key.lower()
                for marker in ("password", "secret", "token", "api_key", "credential")
            ):
                text = "[redacted]"
            else:
                text = str(value).replace("\n", " ")
            if len(text) > 60:
                text = text[:57] + "…"
            parts.append(f"{key}={text!r}")
        rendered = ", ".join(parts)
        return rendered[:limit] + ("…" if len(rendered) > limit else "")
