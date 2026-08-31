"""macOS Terminal session tools for Friday.

These let Friday drive an *interactive* Terminal.app session — e.g. start a
`claude` CLI session and then forward the user's spoken or typed prompts into
it as if the user had typed them at the prompt.

Implementation notes
--------------------
`osascript`'s `do script` always opens a new window/tab when no `in <window>`
target is supplied, and types a single command followed by Return. To "type"
into an already-running interactive REPL (like `claude`, `python3`, `irb`),
we target `front window`, which sends the line to the active session.
"""

from __future__ import annotations

import subprocess

from friday.core.process_supervisor import SUPERVISOR


def _run_osascript(script: str) -> subprocess.CompletedProcess[str]:
    return SUPERVISOR.run(["osascript", "-e", script], timeout=20)


def _escape_applescript(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def start_terminal_session(command: str = "claude") -> str:
    """Open a new Terminal.app window and run `command` (defaults to `claude`).

    The Terminal app is activated so the user can see the new session. Returns a
    human-readable summary of what was started so the model can speak it back.
    """
    cleaned = (command or "").strip()
    if not cleaned:
        return "Error: start_terminal_session requires a non-empty `command`."
    safe = _escape_applescript(cleaned)
    script = (
        'tell application "Terminal"\n'
        "    activate\n"
        f'    do script "{safe}"\n'
        "end tell"
    )
    result = _run_osascript(script)
    if result.returncode != 0:
        err = result.stderr.strip() or result.stdout.strip()
        return f"Failed to start Terminal session: {err}"
    return f"Started a new Terminal session running: {cleaned}"


def send_to_terminal(text: str, press_return: bool = True) -> str:
    """Type `text` into the **frontmost** Terminal.app window as real keystrokes.

    Used for forwarding follow-up prompts to a long-running interactive program
    (e.g. a `claude` REPL session previously started with `start_terminal_session`).

    Why System Events keystrokes (not `do script`)
    ----------------------------------------------
    `do script "..." in front window` puts text on Terminal's display and
    occasionally injects it into the running process's stdin, but rich TUIs
    (claude uses Ink, which switches the tty into raw mode) often do not pick
    up the synthesized Return. Real `keystroke` events go through HID and look
    identical to a user typing, which interactive TUIs DO consume reliably.

    First-time permission
    ---------------------
    macOS will prompt for **Accessibility** permission for the running Python
    process the first time this tool fires. Approve it once in System
    Settings → Privacy & Security → Accessibility.

    Parameters
    ----------
    text : str
        One line of text to type into the Terminal.
    press_return : bool, optional
        Whether to press the Return key after typing (default True).
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return "Error: send_to_terminal requires a non-empty `text`."
    safe = _escape_applescript(cleaned)

    # Refuse early if no Terminal window is open so the model can recover by
    # calling `start_terminal_session` first instead of typing into nothing.
    precheck = _run_osascript(
        'tell application "Terminal"\n'
        "    if not running then return \"NO_WINDOW\"\n"
        "    if (count of windows) is 0 then return \"NO_WINDOW\"\n"
        "    return \"OK\"\n"
        "end tell"
    )
    if (precheck.stdout or "").strip() == "NO_WINDOW":
        return "ERROR: No Terminal window is open. Start one first."

    # Bring Terminal forward, type the line, optionally press Return.
    return_step = "    key code 36\n" if press_return else ""
    script = (
        'tell application "Terminal" to activate\n'
        "delay 0.15\n"
        'tell application "System Events"\n'
        f'    keystroke "{safe}"\n'
        f"{return_step}"
        "end tell"
    )
    result = _run_osascript(script)
    if result.returncode != 0:
        err = (result.stderr or "").strip() or (result.stdout or "").strip()
        # The most common cause of a non-zero exit is the user not having
        # granted Accessibility to the Python process. Try the `do script ...
        # in front window` path as a fallback — it does NOT require
        # Accessibility, but it ONLY works for line-buffered programs (shell
        # prompt, `python3`, `irb`). Raw-mode TUIs like `claude` (Ink) will
        # silently drop the input and the user still needs to grant
        # Accessibility — we tell them so explicitly.
        is_accessibility_err = "1002" in err or "not allowed assistive" in err.lower()
        if is_accessibility_err:
            fallback_script = (
                'tell application "Terminal"\n'
                "    activate\n"
                f'    do script "{safe}" in front window\n'
                "end tell"
            )
            fb = _run_osascript(fallback_script)
            if fb.returncode == 0:
                return (
                    f"Sent to Terminal via `do script` fallback: {cleaned!r}. "
                    "NOTE: Accessibility permission is still missing for the "
                    "Python process, so raw-mode TUIs (Claude Code, vim, etc.) "
                    "will not receive this input. Approve Python in System "
                    "Settings → Privacy & Security → Accessibility for full "
                    "keystroke control."
                )
            return (
                "ERROR: Accessibility permission missing. Approve the Python "
                "process in System Settings → Privacy & Security → Accessibility, "
                "then try again. (`do script` fallback also failed: "
                f"{(fb.stderr or fb.stdout or '').strip()})"
            )
        return f"Failed to send to Terminal: {err}"
    return (
        f"Sent to Terminal: {cleaned!r}"
        + (" (pressed Return)" if press_return else " (no Return)")
    )


def get_terminal_output(lines: int = 25) -> str:
    """Return the last `lines` lines of visible text from the frontmost Terminal window.

    Use after `send_to_terminal` to verify what actually happened — e.g. did the
    command succeed, what did the program print, did the REPL emit an error, etc.
    Captures the current visible buffer; off-screen scrollback is not included.
    """
    if not isinstance(lines, int) or lines <= 0:
        lines = 25
    lines = min(lines, 200)

    script = (
        'tell application "Terminal"\n'
        "    if not running then return \"NO_WINDOW\"\n"
        "    if (count of windows) is 0 then return \"NO_WINDOW\"\n"
        "    set theContent to contents of front window\n"
        "    return theContent\n"
        "end tell"
    )
    result = _run_osascript(script)
    stdout = (result.stdout or "").strip()
    if stdout == "NO_WINDOW":
        return "ERROR: No Terminal window is open."
    if result.returncode != 0:
        err = (result.stderr or "").strip() or stdout
        return f"Failed to read Terminal contents: {err}"
    if not stdout:
        return "(Terminal window is empty)"

    body_lines = [line for line in stdout.splitlines() if line is not None]
    tail = body_lines[-lines:]
    return "\n".join(tail)

