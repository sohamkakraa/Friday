"""Tool-call dispatcher for Friday's realtime model."""

from __future__ import annotations

from typing import Callable

from friday.tools import (
    apps,
    browser,
    capabilities,
    computer_use,
    filesystem,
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
            "delegate_ui_task": computer_use.delegate_ui_task,
            "start_terminal_session": terminal.start_terminal_session,
            "send_to_terminal": terminal.send_to_terminal,
            "get_terminal_output": terminal.get_terminal_output,
        }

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
            result = func(**arguments)
            return str(result)
        except Exception as exc:  # noqa: BLE001 - tool layer must convert all failures to text
            return f"Error executing {tool_name}: {exc}"
