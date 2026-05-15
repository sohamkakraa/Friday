"""Filesystem tools for Friday."""

from __future__ import annotations

import datetime as _dt
import glob
import os
import subprocess
from pathlib import Path

MAX_FILE_CHARS = 8000


def get_current_datetime() -> str:
    """Return the current local date and time.

    Kept here as a convenience alias for tests and tool callers that import
    filesystem helpers together. The canonical system tool exposes the same
    behavior from ``friday.tools.system``.
    """
    now = _dt.datetime.now().astimezone()
    return now.strftime("Current date/time: %A, %B %d, %Y at %I:%M:%S %p %Z")


def _expand(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def list_files(path: str = "~", pattern: str = "*") -> str:
    """List files in a directory matching a glob pattern."""
    expanded = _expand(path)
    matches = sorted(glob.glob(os.path.join(expanded, pattern)))
    if not matches:
        return f"No files found in {expanded!r} matching {pattern!r}."

    lines = [f"Files in {expanded} matching {pattern!r}:"]
    for item in matches[:100]:
        p = Path(item)
        suffix = "/" if p.is_dir() else ""
        lines.append(f"- {p.name}{suffix}")
    if len(matches) > 100:
        lines.append(f"...and {len(matches) - 100} more.")
    return "\n".join(lines)


def read_file(path: str) -> str:
    """Read a text file, truncating long content."""
    expanded = _expand(path)
    with open(expanded, "r", encoding="utf-8", errors="replace") as handle:
        content = handle.read()
    if len(content) > MAX_FILE_CHARS:
        return (
            content[:MAX_FILE_CHARS]
            + f"\n\n[Truncated: file is {len(content)} characters; shown first {MAX_FILE_CHARS}.]"
        )
    return content


def write_file(path: str, content: str) -> str:
    """Write text content to a file."""
    expanded = _expand(path)
    parent = os.path.dirname(expanded)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(expanded, "w", encoding="utf-8") as handle:
        handle.write(content)
    return f"Wrote {len(content)} characters to {expanded}."


def open_file(path: str, app: str | None = None) -> str:
    """Open a file with the default app or a specified macOS app."""
    expanded = _expand(path)
    cmd = ["open", "-a", app, expanded] if app else ["open", expanded]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return f"Failed to open {expanded}: {result.stderr.strip() or result.stdout.strip()}"
    if app:
        return f"Opened {expanded} with {app}."
    return f"Opened {expanded}."


def find_files(query: str, scope: str = "~") -> str:
    """Find files by name/content, using Spotlight on macOS with a portable fallback."""
    expanded_scope = _expand(scope)

    try:
        result = subprocess.run(
            ["mdfind", "-onlyin", expanded_scope, query],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        matches: list[str] = []
        query_lower = query.lower()
        for root, dirs, files in os.walk(expanded_scope):
            dirs[:] = [item for item in dirs if not item.startswith(".")]
            for filename in files:
                path = os.path.join(root, filename)
                if query_lower in filename.lower() or query_lower in path.lower():
                    matches.append(path)
                if len(matches) >= 100:
                    break
            if len(matches) >= 100:
                break

        if not matches:
            return f"No files found for {query!r} in {expanded_scope}."
        lines = [f"Found {len(matches)} file(s) for {query!r}; showing top 10:"]
        lines.extend(f"- {item}" for item in matches[:10])
        return "\n".join(lines)

    if result.returncode != 0:
        return f"File search failed: {result.stderr.strip() or result.stdout.strip()}"

    matches = [line for line in result.stdout.splitlines() if line.strip()]
    if not matches:
        return f"No files found for {query!r} in {expanded_scope}."
    lines = [f"Found {len(matches)} file(s) for {query!r}; showing top 10:"]
    lines.extend(f"- {item}" for item in matches[:10])
    return "\n".join(lines)
