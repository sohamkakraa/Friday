"""System utility tools for Friday."""

from __future__ import annotations

import datetime as _dt
import json as _json
import os
import shlex
import subprocess
import tempfile

from friday.core.process_supervisor import SUPERVISOR

BLOCKED_COMMAND_SNIPPETS = (
    "rm -rf",
    "sudo",
    "mkfs",
    "diskutil erase",
    "shutdown",
    "reboot",
    ":(){",
    "chmod -R 777",
    "chown -R",
    "> /dev/",
)


def get_clipboard() -> str:
    """Return current clipboard text via pbpaste."""
    result = SUPERVISOR.run(["pbpaste"], timeout=5)
    if result.returncode != 0:
        return f"Failed to read clipboard: {result.stderr.strip() or result.stdout.strip()}"
    return result.stdout or "Clipboard is empty."


def set_clipboard(text: str) -> str:
    """Set clipboard text via pbcopy."""
    result = SUPERVISOR.run(["pbcopy"], input=text, timeout=5)
    if result.returncode != 0:
        return f"Failed to set clipboard: {result.stderr.strip() or result.stdout.strip()}"
    return f"Set clipboard to {len(text)} characters."


def take_screenshot() -> str:
    """Take a silent screenshot into a private temporary file."""
    handle, path = tempfile.mkstemp(prefix="friday-screenshot-", suffix=".png")
    os.close(handle)
    result = SUPERVISOR.run(["screencapture", "-x", path], timeout=10)
    if result.returncode != 0:
        try:
            os.remove(path)
        except OSError:
            pass
        return f"Failed to take screenshot: {result.stderr.strip() or result.stdout.strip()}"
    return f"Screenshot saved to {path}."


def get_system_info() -> str:
    """Return battery and Wi-Fi summaries."""
    battery = SUPERVISOR.run(["pmset", "-g", "batt"], timeout=5)
    wifi = SUPERVISOR.run(["networksetup", "-getinfo", "Wi-Fi"], timeout=5)
    parts = ["System info:"]
    parts.append("Battery:\n" + (battery.stdout.strip() or battery.stderr.strip() or "Unavailable"))
    parts.append("Wi-Fi:\n" + (wifi.stdout.strip() or wifi.stderr.strip() or "Unavailable"))
    return "\n\n".join(parts)


def get_current_datetime() -> str:
    """Return the current local date and time."""
    now = _dt.datetime.now().astimezone()
    return now.strftime("Current date/time: %A, %B %d, %Y at %I:%M:%S %p %Z")


def run_jxa(script: str) -> str:
    """Execute a raw JXA (JavaScript for Automation) script and return its result.

    Generic primitive for macOS automation written in JavaScript instead of
    AppleScript. Under the hood this runs ``osascript -l JavaScript`` so it
    has full Scripting Bridge access to every scriptable app (Notes,
    Calendar, Reminders, Finder, Mail, Music, Messages, System Events, etc.),
    but the syntax is plain JavaScript — which is significantly less
    error-prone for an LLM to write than AppleScript.

    Prefer this over ``run_applescript`` for anything non-trivial. Reach for
    AppleScript only when an app's Scripting Bridge is broken in JXA (a few
    older apps have quirks) or when adapting a documented AppleScript snippet
    one-to-one is faster.

    Quick JXA cheatsheet
    --------------------
    Apps:                    const Notes = Application("Notes");
    Make Notes scriptable:   Notes.includeStandardAdditions = true;
    Return a value:          the *last expression* of the script becomes the
                             return value (no explicit ``return`` outside a
                             function). Wrap multi-statement scripts in an
                             IIFE if you want a clean return.
    Today + 1h:              const d = new Date(Date.now() + 60*60*1000);
    Create a reminder:       const Reminders = Application("Reminders");
                             Reminders.defaultList().reminders.push(
                                 Reminders.Reminder({name:"Oven", dueDate:d}));
    Create a calendar event: const Cal = Application("Calendar");
                             Cal.calendars[0].events.push(
                                 Cal.Event({summary:"Dinner",
                                            startDate:new Date(),
                                            endDate:new Date(Date.now()+2*3600*1000)}));
    Create/append a note:    const n = Notes.Note({name:"List", body:"..."});
                             Notes.defaultAccount.defaultFolder.notes.push(n);

    Parameters
    ----------
    script : str
        Raw JXA source. Multi-line is fine; do NOT wrap in
        ``osascript -l JavaScript -e '...'`` — pass plain JavaScript.

    Returns
    -------
    str
        Exit code, the script's return value (if any), and stderr (if any),
        so a failing script gives the model enough context to repair and
        retry without escalating to the user.
    """
    if not script or not script.strip():
        return "Error: run_jxa requires a non-empty `script`."
    result = SUPERVISOR.run(
        ["osascript", "-l", "JavaScript", "-e", script],
        timeout=30,
    )
    parts = [f"JXA exit code: {result.returncode}"]
    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    if stdout:
        parts.append("RESULT:\n" + stdout)
    if stderr:
        parts.append("STDERR:\n" + stderr)
    if not stdout and not stderr and result.returncode == 0:
        parts.append("(no output — script ran successfully)")
    return "\n".join(parts)


def run_applescript(script: str) -> str:
    """Execute a raw AppleScript and return its result.

    Generic primitive for any macOS automation that needs scripting (Notes,
    Calendar, Reminders, Finder, Mail, Music, Messages, System Events, etc.).
    Prefer this over wrapping AppleScript inside ``run_shell_command`` / ``osascript -e``
    because nested shell-and-AppleScript quoting is brittle and frequently
    breaks multi-line scripts with literal quotes or newlines.

    Parameters
    ----------
    script : str
        Raw AppleScript source. May span multiple lines; pass it verbatim with
        real newlines — NO shell escaping, NO outer ``osascript -e '...'``.

    Returns
    -------
    str
        Human-readable summary including the AppleScript ``return`` value (if
        any) and exit code. On failure the stderr is included so the model can
        repair the script and retry.
    """
    if not script or not script.strip():
        return "Error: run_applescript requires a non-empty `script`."
    result = SUPERVISOR.run(
        ["osascript", "-e", script],
        timeout=30,
    )
    parts = [f"AppleScript exit code: {result.returncode}"]
    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    if stdout:
        parts.append("RESULT:\n" + stdout)
    if stderr:
        parts.append("STDERR:\n" + stderr)
    if not stdout and not stderr and result.returncode == 0:
        parts.append("(no output — script ran successfully)")
    return "\n".join(parts)


def run_shell_command(command: str) -> str:
    """Run a shell command with basic safety filtering."""
    lowered = command.lower()
    for snippet in BLOCKED_COMMAND_SNIPPETS:
        if snippet in lowered:
            return f"Rejected unsafe shell command containing: {snippet}"

    if not command.strip():
        return "No command provided."

    result = SUPERVISOR.run(
        command,
        shell=True,
        timeout=30,
        executable="/bin/bash" if os.path.exists("/bin/bash") else None,
    )
    output = []
    output.append(f"Command: {shlex.quote(command)}")
    output.append(f"Exit code: {result.returncode}")
    if result.stdout:
        output.append("STDOUT:\n" + result.stdout.strip())
    if result.stderr:
        output.append("STDERR:\n" + result.stderr.strip())
    return "\n".join(output)


# ---------------------------------------------------------------------------
# Visual-task alternatives to `delegate_ui_task` (Computer Use)
# ---------------------------------------------------------------------------
# `delegate_ui_task` drives the UI from screenshots — accurate but slow
# ($0.10+ per task, 10-30s per step, frequent click-the-wrong-pixel mistakes).
# For most "tell me what's on the screen / interact with this page" jobs the
# two primitives below get the same information at ~1% of the cost and ~10×
# the latency:
#
#   * ``run_browser_js`` — inject JS into Safari/Chrome's active tab. Best
#     for ANYTHING web-shaped (OpenTable, Slack web, Yelp, banking, etc.).
#     Also bypasses bot-blocking that breaks ``fetch_url`` because the
#     request comes from the user's real authenticated browser.
#   * ``read_ui_tree`` — dump the macOS Accessibility hierarchy of a native
#     app as structured JSON. Best for native apps without web shape
#     (Spotify, Slack desktop, Figma, Discord, Photoshop, etc.).
#
# Reach for ``delegate_ui_task`` only when neither of these can answer the
# question (captcha, login modal, screen-reading a Canvas/Flash app).


def run_browser_js(script: str, browser: str = "Safari", max_chars: int = 8000) -> str:
    """Run JavaScript in the active tab of Safari or Chrome and return the result.

    Generic primitive — *no* per-site logic. Use it whenever you need to read
    or click something on a page that ``fetch_url`` can't reach (bot-blocked
    sites like OpenTable / Resy / Yelp / Booking) or whenever you'd otherwise
    fall back to ``delegate_ui_task`` for a browser task.

    Cost: effectively zero. Latency: ~200ms. Compare to ``delegate_ui_task``
    at ~$0.01-0.05 per step and ~10s per step.

    Parameters
    ----------
    script : str
        JavaScript source to evaluate in the page context. The *last
        expression* is what's returned to you (do NOT include a top-level
        ``return``). If you need a multi-line script, wrap it in an IIFE:
        ``(() => { /* body */ return result })()``. Objects/arrays are
        JSON-stringified before being returned so you can read structured
        data; primitives are stringified too.
    browser : str
        "Safari" (default) or "Chrome" / "Google Chrome". Case-insensitive.
    max_chars : int
        Truncate the returned string at this many characters to keep the
        model's context lean. Default 8000 — enough for a page of plain text.

    Returns
    -------
    str
        The JS expression's result as a string. On error, includes the error
        message so the model can repair and retry.

    Quick recipes
    -------------
    Read the active tab's URL and title::

        run_browser_js("JSON.stringify({url: location.href, title: document.title})")

    Get the visible text content (way better than fetch_url for SPAs)::

        run_browser_js("document.body.innerText")

    Pull every restaurant card on an OpenTable search results page::

        run_browser_js('''
            JSON.stringify(
                Array.from(document.querySelectorAll('[data-test="rest-card"]'))
                     .slice(0,10)
                     .map(c => c.innerText)
            )
        ''')

    Click a button by visible label::

        run_browser_js('''
            (() => {
                const btn = [...document.querySelectorAll('button,a')]
                    .find(b => b.innerText.trim() === "Book");
                if (!btn) return "not found";
                btn.click(); return "clicked";
            })()
        ''')
    """
    if not script or not script.strip():
        return "Error: run_browser_js requires a non-empty `script`."

    browser_norm = (browser or "Safari").strip().lower()
    if browser_norm in {"chrome", "google chrome", "googlechrome"}:
        app_name = "Google Chrome"
        is_chrome = True
    elif browser_norm in {"safari", ""}:
        app_name = "Safari"
        is_chrome = False
    else:
        return (
            f"Error: run_browser_js only supports Safari and Chrome (got {browser!r}). "
            "Open the page in one of those browsers first, then retry."
        )

    # Safari and Chrome have different scripting bridges for "run JS in tab":
    #   Safari:  `do JavaScript "..." in <tab ref>`
    #   Chrome:  `<tab>.execute({javascript: "..."})`
    # We embed the user's JS as a JS string literal (JSON-encoded for safe
    # escaping) and wrap it so any return value is coerced to a string.
    encoded = _json.dumps(script)
    if is_chrome:
        jxa = (
            f'const C = Application("Google Chrome");\n'
            f"const w = C.windows[0];\n"
            f"const t = w.activeTab();\n"
            f"const out = t.execute({{javascript: {encoded}}});\n"
            f'JSON.stringify({{ok: true, value: (typeof out === "object" ? JSON.stringify(out) : String(out))}})\n'
        )
    else:
        jxa = (
            f'const S = Application("Safari");\n'
            f"const w = S.windows[0];\n"
            f"const t = w.currentTab();\n"
            # `do JavaScript` returns a string for most JS values; coerce
            # objects via JSON.stringify INSIDE the page if you need them.
            f"const out = S.doJavaScript({encoded}, {{in: t}});\n"
            f'JSON.stringify({{ok: true, value: (typeof out === "object" ? JSON.stringify(out) : String(out))}})\n'
        )

    try:
        result = SUPERVISOR.run(
            ["osascript", "-l", "JavaScript", "-e", jxa],
            timeout=20,
        )
    except subprocess.TimeoutExpired:
        return (
            f"run_browser_js({app_name}): TIMEOUT after 20s. The page may be "
            "hung or the JS contains an infinite loop."
        )

    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    if result.returncode != 0 or not stdout:
        # Common cause: Safari's "Allow JavaScript from Apple Events" is
        # disabled. Tell the user how to fix it once.
        hint = ""
        if "Apple Events" in stderr or "not authorized" in stderr.lower():
            if app_name == "Safari":
                hint = (
                    "\nFIX: Safari → Settings → Advanced → check 'Show "
                    "Develop menu in menu bar', then Develop → 'Allow "
                    "JavaScript from Apple Events'."
                )
            else:
                hint = (
                    "\nFIX: View → Developer → 'Allow JavaScript from Apple "
                    "Events' in Chrome."
                )
        return (
            f"run_browser_js({app_name}) failed (exit {result.returncode}):\n"
            f"{stderr or '(no stderr)'}{hint}"
        )

    try:
        payload = _json.loads(stdout)
        value = str(payload.get("value", ""))
    except (ValueError, AttributeError):
        # JS returned non-JSON; fall back to raw stdout.
        value = stdout

    if len(value) > max_chars:
        value = value[:max_chars] + f"\n…(truncated, +{len(value) - max_chars} chars)"
    return value or "(JS returned empty string)"


def read_ui_tree(
    app: str,
    max_elements: int = 200,
    max_depth: int = 6,
    include_invisible: bool = False,
    window: str = "",
) -> str:
    """Dump a native macOS app's accessibility (AX) hierarchy as structured JSON.

    Generic primitive — *no* per-app logic. Returns the live UI tree of the
    focused window of ``app``: every button, text field, label, slider, list
    row, with its role, title, value, and screen position. This is the same
    information ``delegate_ui_task`` gets from a screenshot, except it's
    structured (no pixel guessing), free (no Responses-API turn), and instant
    (~100ms).

    Requires Accessibility permission for the Python process (already needed
    for ``send_to_terminal`` and ``delegate_ui_task``).

    Parameters
    ----------
    app : str
        Bundle name as it appears in System Events (e.g. "Spotify", "Slack",
        "Figma"). Case-sensitive — match exactly what shows in the menu bar.
    max_elements : int
        Cap on number of elements returned. Default 200 keeps the model's
        context bounded while still capturing typical app UIs.
    max_depth : int
        How many levels of the hierarchy to descend. Default 6.
    include_invisible : bool
        If False (default), elements whose position is offscreen or
        zero-sized are skipped. Set True only when debugging.

    Returns
    -------
    str
        JSON with structure ``{"app": "...", "window_title": "...",
        "elements": [{"role":..., "title":..., "value":..., "pos":[x,y],
        "size":[w,h], "path":"..."}, ...]}``. Use a unique
        identifier/title/role with ``perform_ui_action``. Serialized paths are
        observation evidence, not a public JXA addressing format.

    Typical use
    -----------
    1. Call ``read_ui_tree(app="Spotify")``.
    2. Find the element you want by role + title in the JSON.
    3. Interact via ``perform_ui_action`` using a unique selector.

    For web pages, use ``run_browser_js`` instead — that's faster and more
    flexible for HTML.
    """
    if not app or not app.strip():
        return "Error: read_ui_tree requires a non-empty `app`."

    app_name = app.strip()
    try:
        from dataclasses import asdict

        from friday.core.computer_session import NativeComputerSession
        from friday.tools.native_computer_helper import NativeComputerHelper

        helper = NativeComputerHelper()
        if helper.available:
            targets = NativeComputerSession.discover(owner=app_name, helper=helper)
            if not targets:
                targets = NativeComputerSession.discover(title=app_name, helper=helper)
            if window:
                targets = [
                    target
                    for target in targets
                    if window.casefold() in target.title.casefold()
                ]
            if targets:
                session = NativeComputerSession(targets[0], helper, test_mode=True)
                try:
                    observation = session.observe(
                        include_screenshot=False,
                        include_ax=True,
                        max_depth=max_depth,
                        max_elements=max_elements,
                    )
                    return _json.dumps(
                        {
                            "provider": "native_ax",
                            "target": asdict(observation.target),
                            "elements": [
                                asdict(element) for element in observation.elements
                            ],
                            "routing_hint": (
                                "If the requested content or control is absent from "
                                "these AX elements, call delegate_ui_task immediately "
                                f"with app={observation.target.owner!r}, mode='background'. "
                                "Do not ask the user to navigate for you."
                            ),
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                finally:
                    session.close()
                    helper.close()
            helper.close()
    except Exception:
        # The existing JXA walker remains a compatibility fallback when the
        # signed helper is unavailable or a target app does not expose native AX.
        pass

    jxa = f"""
    const SE = Application("System Events");
    const target = {_json.dumps(app_name)};
    const includeInvisible = {str(bool(include_invisible)).lower()};
    const maxElements = {int(max_elements)};
    const maxDepth = {int(max_depth)};

    function safe(fn, fallback) {{
        try {{ return fn(); }} catch (e) {{ return fallback; }}
    }}

    const procs = SE.processes.whose({{name: target}})();
    if (!procs || procs.length === 0) {{
        JSON.stringify({{error: "App not running or name mismatch: " + target}});
    }} else {{
        const proc = procs[0];
        const wins = safe(() => proc.windows(), []);
        if (!wins || wins.length === 0) {{
            JSON.stringify({{error: "App has no open windows: " + target}});
        }} else {{
            const win = wins[0];
            const out = {{
                app: target,
                window_title: safe(() => win.name(), ""),
                window_pos: safe(() => win.position(), null),
                window_size: safe(() => win.size(), null),
                elements: []
            }};

            // Recursive walk with hard caps on count + depth.
            function walk(el, depth, path) {{
                if (out.elements.length >= maxElements) return;
                if (depth > maxDepth) return;
                const role = safe(() => el.role(), "?");
                const subrole = safe(() => el.subrole(), "");
                const title = safe(() => el.title(), "");
                const desc = safe(() => el.description(), "");
                const value = safe(() => {{
                    const v = el.value();
                    if (v == null) return null;
                    const s = String(v);
                    return s.length > 200 ? s.slice(0,200) + "…" : s;
                }}, null);
                const pos = safe(() => el.position(), null);
                const size = safe(() => el.size(), null);
                const visible = pos && size && size[0] > 0 && size[1] > 0;
                if (visible || includeInvisible) {{
                    if (role !== "AXWindow" && (title || desc || value || role === "AXButton" || role === "AXTextField" || role === "AXLink")) {{
                        out.elements.push({{
                            role: role, subrole: subrole || undefined,
                            title: title || undefined,
                            description: (desc && desc !== title) ? desc : undefined,
                            value: value || undefined,
                            pos: pos, size: size,
                            path: path
                        }});
                    }}
                }}
                const kids = safe(() => el.uiElements(), []);
                for (let i = 0; i < kids.length; i++) {{
                    if (out.elements.length >= maxElements) break;
                    walk(kids[i], depth + 1, path + "/" + (role || "?") + "[" + i + "]");
                }}
            }}

            walk(win, 0, "window[0]");
            out.truncated_at_max = out.elements.length >= maxElements;
            JSON.stringify(out);
        }}
    }}
    """
    try:
        result = SUPERVISOR.run(
            ["osascript", "-l", "JavaScript", "-e", jxa],
            timeout=15,
        )
    except subprocess.TimeoutExpired:
        return f"read_ui_tree({app_name}): TIMEOUT after 15s — AX tree is huge or app is hung."

    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    if result.returncode != 0 or not stdout:
        hint = ""
        if "not allowed" in stderr.lower() or "assistive" in stderr.lower() or "1719" in stderr:
            hint = (
                "\nFIX: Accessibility permission is missing. Grant it in "
                "System Settings → Privacy & Security → Accessibility (drag "
                "the Python binary in `which python3` into the list)."
            )
        return f"read_ui_tree({app_name}) failed (exit {result.returncode}):\n{stderr or '(no stderr)'}{hint}"

    # Cap response size as a final guard against accidental gigantic trees.
    if len(stdout) > 24000:
        stdout = stdout[:24000] + f'\n"…(truncated, +{len(stdout) - 24000} chars)"'
    return stdout


def perform_ui_action(
    app: str,
    *,
    identifier: str = "",
    title: str = "",
    role: str = "",
    action: str = "press",
    value: str = "",
    window: str = "",
) -> str:
    """Perform one generic native AX action through the signed helper.

    Elements are resolved from a fresh snapshot by accessibility identifier,
    title, and/or role. This avoids stale serialized AX paths and keeps native
    app interaction in the background whenever the app exposes semantics.
    """
    app_name = (app or "").strip()
    if not app_name:
        return "Error: perform_ui_action requires `app`."
    if not any((identifier.strip(), title.strip(), role.strip())):
        return "Error: provide identifier, title, or role to select an element."
    normalized_action = (action or "press").strip().lower()
    if normalized_action not in {"press", "set_value"}:
        return "Error: action must be 'press' or 'set_value'."
    try:
        from dataclasses import asdict

        from friday.core.computer_session import NativeComputerSession
        from friday.tools.native_computer_helper import NativeComputerHelper

        helper = NativeComputerHelper()
        if not helper.available:
            return "Error: the signed FridayComputerHelper is unavailable."
        targets = NativeComputerSession.discover(owner=app_name, helper=helper)
        if not targets:
            targets = NativeComputerSession.discover(title=app_name, helper=helper)
        if window:
            targets = [
                target
                for target in targets
                if window.casefold() in target.title.casefold()
            ]
        if not targets:
            helper.close()
            return f"Error: no window matched app={app_name!r}, window={window!r}."
        if len(targets) != 1:
            helper.close()
            return (
                f"Error: target is ambiguous ({len(targets)} windows matched); "
                "provide an exact window title."
            )
        session = NativeComputerSession(targets[0], helper, test_mode=False)
        try:
            observation = session.observe(
                include_screenshot=False, include_ax=True
            )
            matches = session.find_elements(
                observation,
                identifier=identifier,
                title=title,
                role=role,
            )
            if not matches:
                return (
                    "Error: selector did not uniquely resolve to a current AX "
                    "element; refusing an unbound UI action."
                )
            if len(matches) > 1:
                return (
                    f"Error: selector matched {len(matches)} elements; "
                    "add an identifier, title, role, or window to disambiguate."
                )
            if normalized_action == "set_value":
                outcome = session.set_value(matches[0], value)
            else:
                outcome = session.press(matches[0])
            payload = _json.dumps(
                {
                    "provider": "native_ax",
                    "target": asdict(targets[0]),
                    "outcome": asdict(outcome),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if not outcome.verified:
                return (
                    "Error: native UI action was dispatched but could not be "
                    f"independently verified. {payload}"
                )
            return payload
        finally:
            session.close()
            helper.close()
    except Exception as exc:
        return f"Error executing native UI action: {exc}"
