"""macOS application-control tools for Friday."""

from __future__ import annotations

import subprocess

from friday.core.process_supervisor import SUPERVISOR


def _run_osascript(script: str) -> subprocess.CompletedProcess[str]:
    return SUPERVISOR.run(["osascript", "-e", script], timeout=15)


def _escape_applescript(value: str) -> str:
    return value.replace('\\', '\\\\').replace('"', '\\"')


def open_app(app_name: str, background: bool = True) -> str:
    """Launch a macOS application, hidden from focus by default."""
    command = ["open"]
    if background:
        command.append("-g")
    command += ["-a", app_name]
    result = SUPERVISOR.run(command, timeout=15)
    if result.returncode != 0:
        return f"Failed to open {app_name}: {result.stderr.strip() or result.stdout.strip()}"
    return f"Opened {app_name}{' in background' if background else ''}."


def quit_app(app_name: str) -> str:
    """Quit a macOS application."""
    safe_app = _escape_applescript(app_name)
    result = _run_osascript(f'tell application "{safe_app}" to quit')
    if result.returncode != 0:
        return f"Failed to quit {app_name}: {result.stderr.strip() or result.stdout.strip()}"
    return f"Quit {app_name}."


def get_running_apps() -> str:
    """List non-background running apps."""
    script = (
        'tell application "System Events" to get name of every application process '
        'where background only is false'
    )
    result = _run_osascript(script)
    if result.returncode != 0:
        return f"Failed to get running apps: {result.stderr.strip() or result.stdout.strip()}"
    apps = [app.strip() for app in result.stdout.strip().split(", ") if app.strip()]
    return "Running apps:\n" + "\n".join(f"- {app}" for app in apps) if apps else "No foreground apps found."


def focus_app(app_name: str) -> str:
    """Bring an application to the foreground."""
    safe_app = _escape_applescript(app_name)
    result = _run_osascript(f'tell application "{safe_app}" to activate')
    if result.returncode != 0:
        return f"Failed to focus {app_name}: {result.stderr.strip() or result.stdout.strip()}"
    return f"Focused {app_name}."


def get_frontmost_app() -> str:
    """Return the currently frontmost application."""
    script = 'tell application "System Events" to get name of first application process whose frontmost is true'
    result = _run_osascript(script)
    if result.returncode != 0:
        return f"Failed to get frontmost app: {result.stderr.strip() or result.stdout.strip()}"
    app = result.stdout.strip()
    return f"Frontmost app: {app}" if app else "No frontmost app found."
