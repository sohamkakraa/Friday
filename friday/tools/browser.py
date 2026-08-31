"""Browser-control tools for Friday using AppleScript."""

from __future__ import annotations

import subprocess
from urllib.parse import quote, urlparse

from friday.core.process_supervisor import SUPERVISOR


def _run_osascript(script: str) -> subprocess.CompletedProcess[str]:
    return SUPERVISOR.run(["osascript", "-e", script], timeout=15)


def _escape_applescript(value: str) -> str:
    return value.replace('\\', '\\\\').replace('"', '\\"')


def open_url(url: str, browser: str = "Safari") -> str:
    """Open a URL in Safari or another browser supporting AppleScript open location."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return "Error: open_url requires a public http(s) URL."
    safe_browser = _escape_applescript(browser)
    safe_url = _escape_applescript(url)
    script = f'tell application "{safe_browser}" to open location "{safe_url}"'
    result = _run_osascript(script)
    if result.returncode != 0:
        return f"Failed to open {url} in {browser}: {result.stderr.strip() or result.stdout.strip()}"
    return f"Opened {url} in {browser}."


def get_current_tab() -> str:
    """Return the URL of the current Safari tab, falling back to Chrome."""
    safari_script = 'tell application "Safari" to get URL of current tab of front window'
    safari = _run_osascript(safari_script)
    if safari.returncode == 0 and safari.stdout.strip():
        return f"Safari current tab: {safari.stdout.strip()}"

    chrome_script = 'tell application "Google Chrome" to get URL of active tab of front window 1'
    chrome = _run_osascript(chrome_script)
    if chrome.returncode == 0 and chrome.stdout.strip():
        return f"Chrome current tab: {chrome.stdout.strip()}"

    return "Could not get current browser tab from Safari or Chrome."


def get_open_tabs() -> str:
    """Return open tab URLs from Safari and Chrome."""
    scripts = {
        "Safari": """
            tell application "Safari"
                set tabList to {}
                repeat with w in windows
                    repeat with t in tabs of w
                        set end of tabList to (URL of t as text)
                    end repeat
                end repeat
                return tabList
            end tell
        """,
        "Google Chrome": """
            tell application "Google Chrome"
                set tabList to {}
                repeat with w in windows
                    repeat with t in tabs of w
                        set end of tabList to (URL of t as text)
                    end repeat
                end repeat
                return tabList
            end tell
        """,
    }
    sections: list[str] = []
    for browser, script in scripts.items():
        result = _run_osascript(script)
        if result.returncode == 0 and result.stdout.strip():
            tabs = [part.strip() for part in result.stdout.strip().split(", ") if part.strip()]
            if tabs:
                sections.append(f"{browser} tabs:\n" + "\n".join(f"- {tab}" for tab in tabs))
    return "\n\n".join(sections) if sections else "No open tabs found in Safari or Chrome."


def search_in_browser(query: str, browser: str = "Safari") -> str:
    """Open a Google search in the requested browser."""
    url = f"https://www.google.com/search?q={quote(query)}"
    return open_url(url, browser)
