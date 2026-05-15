"""Generic UI-delegation primitive — drives any macOS UI via OpenAI's Computer Use tool.

Friday's other primitives (`run_jxa`, `run_applescript`, `send_to_terminal`,
`open_url`) are great when the target app is scriptable or the work is web-shaped.
For everything else — non-scriptable desktop apps (Slack, Discord, Figma,
Electron apps), broken AppleScript bridges, login modals, captchas, or any
"click that button" workflow — we hand the goal to OpenAI's Computer Use tool
on the Responses API. The model returns screenshots/clicks/keystrokes; we
execute them on the real desktop and feed the next screenshot back.

This file is one task-agnostic primitive: ``delegate_ui_task(goal, app, max_steps)``.
There is no per-target hardcoding. The model figures out the UI from the
screenshot it receives.

Architecture
------------
- Auth: same ``OPENAI_API_KEY`` env var the realtime client uses.
- Transport: plain HTTPS to ``https://api.openai.com/v1/responses`` (no SDK
  dependency, keeps the install footprint identical to the realtime path).
- Screenshots: ``screencapture -x`` (requires Screen Recording permission for
  the Python process). Downscaled to a configurable max width to keep vision
  tokens — and therefore cost — bounded.
- Actions: macOS input events via ``osascript`` with two adapters:
    * mouse / scroll → JXA + ObjC bridge to CoreGraphics ``CGEventPost``
      (System Events can't do raw-coordinate clicks; CoreGraphics is the
      same path ``cliclick`` uses internally, but ships in stock macOS).
    * keyboard → AppleScript ``tell application "System Events" to keystroke``
      / ``key code`` (requires Accessibility permission).
- Coordinates: the model speaks in the screenshot's pixel space. We track
  the scale factor between the captured screenshot and the *logical* screen
  the system uses for mouse coordinates, and convert before dispatch.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any

LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Concurrency control & cancellation
# ---------------------------------------------------------------------------
# Two `delegate_ui_task` calls running in parallel is a UX disaster — each
# fires clicks/keystrokes onto the same shared mouse + keyboard, fighting for
# focus and stomping on each other's Cmd+Tab / Cmd+L sequences. Serializing
# through a single lock means a second invocation simply waits for the first
# to finish (or to be cancelled), instead of corrupting the screen.
_RUN_LOCK = threading.Lock()
# Cancellation flag — set by `cancel_all()` (called e.g. by an overlay STOP
# button or a global hotkey). The action loop checks it between steps and
# returns immediately with the partial trace.
_CANCEL_EVENT = threading.Event()


def cancel_all() -> None:
    """Signal every in-flight (and queued) `delegate_ui_task` to abort.

    The currently-running task returns at the next step boundary. Any task
    waiting on `_RUN_LOCK` will also see the cancellation flag when it acquires
    the lock and exit immediately. Call this from the UI's STOP button or a
    global hotkey to give the user an emergency kill switch.
    """
    _CANCEL_EVENT.set()
    LOGGER.warning("delegate_ui_task: cancel_all() requested — aborting in-flight tasks")


# Cost-reporting hook. ``main.py`` installs a callback at startup that
# accumulates Computer Use usage into the shared :class:`CostTracker` and
# pushes the running cost into the overlay's cost pill. Kept as a generic
# module-level setter so this tool has no hard dependency on the tracker.
_COST_CALLBACK: "Any | None" = None


def set_cost_callback(cb: "Any | None") -> None:
    """Register ``cb(usage_dict, turn_usd)`` to be called per Responses-API turn.

    Both args are best-effort and may be ``None`` if the server omitted usage.
    The callback runs on the worker thread that drives ``delegate_ui_task``,
    so it must be thread-safe (the cost tracker is).
    """
    global _COST_CALLBACK
    _COST_CALLBACK = cb

OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
DEFAULT_MODEL = "gpt-5.5"
# Screenshots are downscaled so each Computer Use turn costs <1¢ for vision.
# Below ~720p wide the model starts struggling to localize small UI elements.
DEFAULT_MAX_SCREENSHOT_WIDTH = 1280
# Cap the action-loop length so a runaway model can't burn unbounded cost.
DEFAULT_MAX_STEPS = 20
# Per-turn HTTP timeout. Vision-heavy turns can take 15-30s.
RESPONSES_TIMEOUT_S = 60


# ---------------------------------------------------------------------------
# Screen geometry — translate between screenshot pixels and logical points
# the mouse uses. On Retina displays these differ by a factor of 2.
# ---------------------------------------------------------------------------


def _logical_screen_size() -> tuple[int, int]:
    """Return the main display's logical (points) size as ``(width, height)``."""
    script = (
        'tell application "Finder" to get bounds of window of desktop'
    )
    result = subprocess.run(
        ["osascript", "-e", script], capture_output=True, text=True, check=False
    )
    out = (result.stdout or "").strip()
    try:
        parts = [int(p.strip()) for p in out.split(",")]
        if len(parts) == 4:
            _, _, w, h = parts
            return w, h
    except Exception:  # noqa: BLE001
        pass
    return 1440, 900


def _capture_screenshot(path: str) -> tuple[int, int]:
    """Capture the main display to ``path`` (PNG). Returns native pixel dims."""
    subprocess.run(
        ["screencapture", "-x", "-t", "png", path],
        capture_output=True,
        check=False,
        timeout=10,
    )
    # Read PNG dimensions from the IHDR chunk (bytes 16:24) — avoids
    # depending on Pillow at import time.
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if len(head) >= 24 and head[12:16] == b"IHDR":
            w = int.from_bytes(head[16:20], "big")
            h = int.from_bytes(head[20:24], "big")
            return w, h
    except OSError:
        pass
    return 0, 0


def _maybe_downscale_png(path: str, max_width: int) -> tuple[int, int]:
    """Downscale ``path`` in place to at most ``max_width`` wide. Returns new dims."""
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        with open(path, "rb") as f:
            head = f.read(24)
        if len(head) >= 24 and head[12:16] == b"IHDR":
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        return 0, 0

    with Image.open(path) as im:
        w, h = im.size
        if w <= max_width:
            return w, h
        ratio = max_width / float(w)
        new_size = (max_width, max(1, int(h * ratio)))
        resized = im.resize(new_size, Image.LANCZOS)
        resized.save(path, format="PNG", optimize=True)
        return new_size


def _png_to_data_url(path: str) -> str:
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return f"data:image/png;base64,{b64}"


# ---------------------------------------------------------------------------
# Action executors. Each takes a single action dict (per Computer Use schema)
# and runs it as real macOS input events. The dispatch table at the bottom
# routes by `action["type"]`.
# ---------------------------------------------------------------------------


def _run_osascript(script: str, language: str = "AppleScript") -> tuple[int, str, str]:
    args = ["osascript"]
    if language == "JavaScript":
        args += ["-l", "JavaScript"]
    args += ["-e", script]
    r = subprocess.run(args, capture_output=True, text=True, check=False, timeout=15)
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


# Mouse + scroll go through CoreGraphics via JXA's ObjC bridge. System Events
# alone cannot synthesise a raw-coordinate click — its `click` verb targets
# UI elements only.
_JXA_MOUSE_PROLOGUE = """
ObjC.import("CoreGraphics");
ObjC.import("ApplicationServices");
function postMouse(x, y, eventType, button) {
  const pt = $.CGPointMake(x, y);
  const e = $.CGEventCreateMouseEvent($(), eventType, pt, button);
  $.CGEventPost($.kCGHIDEventTap, e);
}
function postScroll(dx, dy) {
  // pixel-precise vertical+horizontal wheel event
  const e = $.CGEventCreateScrollWheelEvent($(), 0 /* pixel */, 2, -dy, dx);
  $.CGEventPost($.kCGHIDEventTap, e);
}
function moveTo(x, y) { postMouse(x, y, 5 /* mouseMoved */, 0); }
function leftDown(x, y) { postMouse(x, y, 1 /* leftMouseDown */, 0); }
function leftUp(x, y)   { postMouse(x, y, 2 /* leftMouseUp */,   0); }
function rightDown(x,y) { postMouse(x, y, 3 /* rightMouseDown */, 1); }
function rightUp(x,y)   { postMouse(x, y, 4 /* rightMouseUp */,   1); }
function middleDown(x,y){ postMouse(x, y, 25/* otherMouseDown */, 2); }
function middleUp(x,y)  { postMouse(x, y, 26/* otherMouseUp */,   2); }
function delay(s) { $.NSThread.sleepForTimeInterval(s); }
""".strip()


def _jxa_mouse(snippet: str) -> tuple[int, str, str]:
    return _run_osascript(_JXA_MOUSE_PROLOGUE + "\n" + snippet, language="JavaScript")


def _do_click(x: int, y: int, button: str = "left") -> None:
    btn = (button or "left").lower()
    fn_down = {"left": "leftDown", "right": "rightDown", "middle": "middleDown"}.get(btn, "leftDown")
    fn_up = {"left": "leftUp", "right": "rightUp", "middle": "middleUp"}.get(btn, "leftUp")
    _jxa_mouse(f"moveTo({x},{y}); delay(0.02); {fn_down}({x},{y}); delay(0.02); {fn_up}({x},{y}); '{btn} click'")


def _do_double_click(x: int, y: int) -> None:
    _jxa_mouse(
        f"moveTo({x},{y}); delay(0.02); leftDown({x},{y}); leftUp({x},{y});"
        f" delay(0.05); leftDown({x},{y}); leftUp({x},{y}); 'double'"
    )


def _do_move(x: int, y: int) -> None:
    _jxa_mouse(f"moveTo({x},{y}); 'moved'")


def _do_scroll(x: int, y: int, dx: int, dy: int) -> None:
    _jxa_mouse(
        f"moveTo({x},{y}); delay(0.02); postScroll({int(dx)},{int(dy)}); 'scrolled'"
    )


def _do_drag(path: list[dict[str, int]]) -> None:
    """Drag along ``path`` = [{x,y}, {x,y}, ...]. First point = mouseDown."""
    if not path:
        return
    parts: list[str] = []
    first = path[0]
    parts.append(f"moveTo({first['x']},{first['y']});")
    parts.append(f"delay(0.02); leftDown({first['x']},{first['y']});")
    for pt in path[1:]:
        parts.append(
            f"delay(0.02); postMouse({pt['x']},{pt['y']}, 6 /* leftMouseDragged */, 0);"
        )
    last = path[-1]
    parts.append(f"delay(0.02); leftUp({last['x']},{last['y']}); 'dragged';")
    _jxa_mouse("\n".join(parts))


# Keyboard. Special-key name → AppleScript ``key code``. Anything not in this
# map is typed as literal text via ``keystroke``.
_KEY_CODES = {
    "return": 36, "enter": 36, "tab": 9, "space": 49, "delete": 51,
    "escape": 53, "esc": 53, "arrowleft": 123, "left": 123, "arrowright": 124,
    "right": 124, "arrowdown": 125, "down": 125, "arrowup": 126, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "backspace": 51,
}
_MODIFIERS = {"cmd": "command", "command": "command", "ctrl": "control",
              "control": "control", "alt": "option", "option": "option",
              "shift": "shift", "meta": "command"}


def _escape_as_string(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _do_type(text: str) -> None:
    if not text:
        return
    safe = _escape_as_string(text)
    script = (
        'tell application "System Events"\n'
        f'    keystroke "{safe}"\n'
        "end tell"
    )
    _run_osascript(script)


def _do_key(keys: list[str] | str) -> None:
    """Press a key combo like ``["cmd", "shift", "p"]`` or a single key string."""
    items = keys if isinstance(keys, list) else [keys]
    mods: list[str] = []
    main: str | None = None
    for k in items:
        kl = (k or "").strip().lower()
        if not kl:
            continue
        if kl in _MODIFIERS:
            mods.append(_MODIFIERS[kl])
        else:
            main = kl
    if main is None:
        return
    using = ""
    if mods:
        using = " using {" + ", ".join(f"{m} down" for m in mods) + "}"
    if main in _KEY_CODES:
        script = (
            'tell application "System Events"\n'
            f'    key code {_KEY_CODES[main]}{using}\n'
            "end tell"
        )
    else:
        safe = _escape_as_string(main)
        script = (
            'tell application "System Events"\n'
            f'    keystroke "{safe}"{using}\n'
            "end tell"
        )
    _run_osascript(script)


def _do_wait(seconds: float) -> None:
    try:
        time.sleep(max(0.0, min(float(seconds), 5.0)))
    except (TypeError, ValueError):
        time.sleep(0.5)


# ---------------------------------------------------------------------------
# Action dispatch — translates one Computer Use action dict into desktop input.
# ---------------------------------------------------------------------------


def _execute_action(action: dict[str, Any], scale_x: float, scale_y: float) -> str:
    """Run one model-returned action. Returns a short debug string for logs."""
    a_type = (action.get("type") or "").lower()

    def sx(v: Any) -> int:
        return int(round(float(v) * scale_x))

    def sy(v: Any) -> int:
        return int(round(float(v) * scale_y))

    if a_type == "screenshot":
        return "screenshot"
    if a_type == "click":
        x, y = sx(action.get("x", 0)), sy(action.get("y", 0))
        btn = action.get("button", "left")
        _do_click(x, y, btn)
        return f"click@({x},{y},{btn})"
    if a_type in ("double_click", "doubleclick"):
        x, y = sx(action.get("x", 0)), sy(action.get("y", 0))
        _do_double_click(x, y)
        return f"dblclick@({x},{y})"
    if a_type == "move":
        x, y = sx(action.get("x", 0)), sy(action.get("y", 0))
        _do_move(x, y)
        return f"move@({x},{y})"
    if a_type == "scroll":
        x, y = sx(action.get("x", 0)), sy(action.get("y", 0))
        dx = int(action.get("scroll_x", action.get("dx", 0)))
        dy = int(action.get("scroll_y", action.get("dy", 0)))
        _do_scroll(x, y, dx, dy)
        return f"scroll@({x},{y},dx={dx},dy={dy})"
    if a_type == "drag":
        raw_path = action.get("path") or []
        scaled = [{"x": sx(p.get("x", 0)), "y": sy(p.get("y", 0))} for p in raw_path]
        _do_drag(scaled)
        return f"drag(len={len(scaled)})"
    if a_type == "type":
        text = action.get("text") or ""
        _do_type(text)
        return f"type({len(text)} chars)"
    if a_type in ("key", "keypress"):
        keys = action.get("keys") or action.get("key") or []
        _do_key(keys)
        return f"key({keys})"
    if a_type == "wait":
        secs = action.get("seconds", action.get("duration_seconds", 0.5))
        _do_wait(secs)
        return f"wait({secs}s)"
    return f"unknown_action({a_type})"


# ---------------------------------------------------------------------------
# Permission preflight — check Screen Recording + Accessibility upfront so we
# fail fast with a clear message instead of clicking into the void.
# ---------------------------------------------------------------------------


def _can_take_screenshots() -> bool:
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        path = tmp.name
    try:
        r = subprocess.run(
            ["screencapture", "-x", path], capture_output=True, text=True, check=False, timeout=5
        )
        if r.returncode != 0:
            return False
        try:
            return os.path.getsize(path) > 100
        except OSError:
            return False
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _has_accessibility() -> bool:
    rc, _, err = _run_osascript(
        'tell application "System Events" to return name of first application process'
    )
    if rc == 0:
        return True
    return not ("1002" in err or "not allowed assistive" in err.lower())


# ---------------------------------------------------------------------------
# Responses API loop.
# ---------------------------------------------------------------------------


def _call_responses(payload: dict[str, Any]) -> dict[str, Any]:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set — cannot reach the Responses API.")
    req = urllib.request.Request(
        OPENAI_RESPONSES_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=RESPONSES_TIMEOUT_S) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace") if e.fp else ""
        raise RuntimeError(
            f"Responses API HTTP {e.code}: {body[:600]}"
        ) from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Responses API unreachable: {e.reason}") from e
    return json.loads(body)


def _find_first(items: list[dict[str, Any]], type_: str) -> dict[str, Any] | None:
    for it in items or []:
        if it.get("type") == type_:
            return it
    return None


def _trim_old_screenshots(
    conversation: list[dict[str, Any]], keep_last: int = 3
) -> list[dict[str, Any]]:
    """Replace stale screenshots in the rolling conversation with placeholders.

    The model only needs the *most recent* screenshot to localize its next
    action — older screenshots inflate token cost without helping. We walk
    backwards keeping the last ``keep_last`` screenshot payloads intact and
    swapping earlier ones for a one-line text note.
    """
    if keep_last <= 0:
        return conversation
    seen = 0
    out_reversed: list[dict[str, Any]] = []
    for item in reversed(conversation):
        if not isinstance(item, dict):
            out_reversed.append(item)
            continue
        # User-message screenshots
        if item.get("role") == "user" and isinstance(item.get("content"), list):
            new_content: list[dict[str, Any]] = []
            for c in item["content"]:
                if c.get("type") == "input_image":
                    if seen < keep_last:
                        new_content.append(c)
                        seen += 1
                    else:
                        new_content.append({"type": "input_text", "text": "[older screenshot omitted]"})
                else:
                    new_content.append(c)
            out_reversed.append({**item, "content": new_content})
            continue
        # computer_call_output screenshots
        if item.get("type") == "computer_call_output":
            out_obj = item.get("output") or {}
            if out_obj.get("type") == "computer_screenshot":
                if seen < keep_last:
                    seen += 1
                    out_reversed.append(item)
                else:
                    out_reversed.append(
                        {
                            **item,
                            "output": {
                                "type": "computer_screenshot",
                                # tiny 1x1 transparent PNG placeholder
                                "image_url": (
                                    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAA"
                                    "ABCAQAAAC1HAwCAAAAC0lEQVR42mNkAAIAAAoAAv/lxKUAAAAASUVORK5CYII="
                                ),
                                "detail": "low",
                            },
                        }
                    )
            else:
                out_reversed.append(item)
            continue
        out_reversed.append(item)
    return list(reversed(out_reversed))


def _extract_assistant_text(output: list[dict[str, Any]]) -> str:
    """Pull the assistant's final text from a Responses output array."""
    chunks: list[str] = []
    for item in output or []:
        if item.get("type") != "message":
            continue
        for c in item.get("content", []) or []:
            if c.get("type") in ("output_text", "text"):
                txt = c.get("text") or ""
                if txt:
                    chunks.append(txt)
    return "\n".join(chunks).strip()


def delegate_ui_task(
    goal: str,
    app: str | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
) -> str:
    """Drive any macOS UI via the OpenAI Computer Use tool to accomplish ``goal``.

    Generic primitive — there is NO target-specific logic in this function.
    The model receives screenshots and emits click/type/key/scroll/drag actions
    which this function executes via macOS CoreGraphics + System Events. When
    the model stops emitting ``computer_call`` items, we return its final
    assistant text as the answer.

    Use this only when ``run_jxa`` / ``run_applescript`` / ``send_to_terminal`` /
    ``open_url`` cannot accomplish the task — non-scriptable desktop apps,
    websites that need eyes (login modals, captchas, "click the X button"),
    or any work that requires visually understanding the current screen.

    Parameters
    ----------
    goal : str
        Plain-language description of what to accomplish. The clearer and more
        bounded, the better. Example: "In the Slack desktop app, find the
        #general channel and post the message 'standup at 10am'."
    app : str | None
        Optional macOS app to bring to the front before starting.
    max_steps : int
        Hard cap on action-loop turns. Defaults to 20 — at $0.02-0.05/turn this
        bounds a single delegation at well under $1.
    """
    goal = (goal or "").strip()
    if not goal:
        return "Error: delegate_ui_task requires a non-empty `goal`."

    # Serialize: never let two delegations drive mouse/keyboard at once. If
    # the lock is held, wait — but bail fast if cancel_all() is signaled
    # while we're queued (so a STOP press doesn't just unblock the next
    # task in line).
    waited_s = 0.0
    while not _RUN_LOCK.acquire(timeout=0.5):
        if _CANCEL_EVENT.is_set():
            return "delegate_ui_task: cancelled before start (another task held the UI lock and STOP was pressed)."
        waited_s += 0.5
        if waited_s == 5.0 or (waited_s > 5.0 and waited_s % 30 == 0):
            LOGGER.info("delegate_ui_task queued (waiting %.0fs for previous task to release UI lock)", waited_s)
    try:
        # A fresh task should not inherit a stale STOP from a previous run.
        _CANCEL_EVENT.clear()
        return _delegate_ui_task_locked(goal, app, max_steps)
    finally:
        _RUN_LOCK.release()


def _delegate_ui_task_locked(
    goal: str,
    app: str | None,
    max_steps: int,
) -> str:
    """The original action loop, run under `_RUN_LOCK` with cancel checks."""
    # Settings overrides (live-tunable from the settings dialog).
    try:
        from friday.core import settings as _settings
        s = _settings.get()
        model = getattr(s, "computer_use_model", DEFAULT_MODEL) or DEFAULT_MODEL
        max_screenshot_width = int(
            getattr(s, "computer_use_screenshot_width", DEFAULT_MAX_SCREENSHOT_WIDTH)
        )
        max_steps = int(getattr(s, "computer_use_max_steps", max_steps) or max_steps)
    except Exception:  # noqa: BLE001
        model = DEFAULT_MODEL
        max_screenshot_width = DEFAULT_MAX_SCREENSHOT_WIDTH

    if not _can_take_screenshots():
        return (
            "ERROR: Screen Recording permission missing for the Python process. "
            "Grant it in System Settings → Privacy & Security → Screen Recording, "
            "then retry."
        )
    if not _has_accessibility():
        return (
            "ERROR: Accessibility permission missing for the Python process. "
            "Grant it in System Settings → Privacy & Security → Accessibility, "
            "then retry."
        )

    if app:
        try:
            from friday.tools import apps as _apps
            _apps.focus_app(app)
            time.sleep(0.6)
        except Exception:  # noqa: BLE001
            pass

    log_w, log_h = _logical_screen_size()

    def grab_screenshot() -> tuple[str, int, int]:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as t:
            shot_path = t.name
        native_w, native_h = _capture_screenshot(shot_path)
        sent_w, sent_h = _maybe_downscale_png(shot_path, max_screenshot_width)
        url = _png_to_data_url(shot_path)
        try:
            os.remove(shot_path)
        except OSError:
            pass
        return url, sent_w or native_w, sent_h or native_h

    initial_url, sent_w, sent_h = grab_screenshot()

    # Per https://developers.openai.com/api/docs/guides/tools-computer-use the
    # `gpt-5.5` `computer` tool is parameter-less (display dims are inferred
    # from the screenshot itself) — passing `display_width`/`display_height`
    # would 400 with "Unknown parameter". The legacy `computer-use-preview`
    # model did require them.
    tool_block: list[dict[str, Any]] = [{"type": "computer"}]

    # We keep the FULL conversation history client-side rather than using
    # `previous_response_id`. The latter is more compact on the wire but
    # requires server-side response retention — which fails on Zero Data
    # Retention orgs with `"Previous response cannot be used for this
    # organization due to Zero Data Retention"`. Client-side history works
    # for both regular and ZDR orgs.
    conversation: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": (
                        f"Goal: {goal}\n\n"
                        "Use the computer tool to accomplish this. Plan in short steps, "
                        "verify visually after each action, and stop when the goal is met. "
                        "If a destructive or irreversible action is required, stop and "
                        "describe what you would do."
                    ),
                },
                {"type": "input_image", "image_url": initial_url, "detail": "original"},
            ],
        }
    ]

    LOGGER.info(
        "delegate_ui_task start: goal=%r app=%r model=%s screen=%dx%d (sent %dx%d)",
        goal[:80],
        app,
        model,
        log_w,
        log_h,
        sent_w,
        sent_h,
    )

    action_trace: list[str] = []
    last_response: dict[str, Any] | None = None

    for step in range(max_steps):
        if _CANCEL_EVENT.is_set():
            trace_preview = ", ".join(action_trace[-5:]) or "(no actions yet)"
            LOGGER.warning("delegate_ui_task: cancelled at step %d", step + 1)
            return (
                f"delegate_ui_task: CANCELLED by user at step {step + 1}. "
                f"Last actions: {trace_preview}."
            )
        payload: dict[str, Any] = {
            "model": model,
            "tools": tool_block,
            "input": conversation,
            "truncation": "auto",
        }
        # Older screenshots in the rolling conversation are now stale UI state;
        # the model's vision tower would still tokenize them every turn. To
        # bound cost we keep at most the last N screenshots inline and replace
        # earlier ones with a tiny placeholder. The model only needs the most
        # recent screenshot to plan the next action — older ones just confuse
        # localization. This is what the docs mean by "truncation: auto" plus
        # client-side trimming.
        conversation = _trim_old_screenshots(conversation, keep_last=3)

        try:
            response = _call_responses(payload)
        except Exception as exc:  # noqa: BLE001
            return f"delegate_ui_task failed at step {step + 1}: {exc}"
        last_response = response
        # Report cost for this turn — keeps the overlay pill live during a
        # long delegate_ui_task instead of springing a single big charge at
        # the end. Failures here are swallowed so a tracker bug can never
        # break the action loop.
        usage = response.get("usage")
        if usage and _COST_CALLBACK is not None:
            try:
                _COST_CALLBACK(usage)
            except Exception as exc:  # noqa: BLE001
                LOGGER.debug("cost callback raised: %s", exc)
        output = response.get("output") or []

        # Echo the model's output back into the conversation verbatim so the
        # next turn sees its own reasoning + the tool call it just emitted.
        for item in output:
            if isinstance(item, dict):
                conversation.append(item)

        call = _find_first(output, "computer_call")
        if call is None:
            break

        actions = call.get("actions") or ([call.get("action")] if call.get("action") else [])
        for raw_action in actions:
            if not isinstance(raw_action, dict):
                continue
            try:
                desc = _execute_action(raw_action, scale_x=log_w / sent_w if sent_w else 1.0,
                                       scale_y=log_h / sent_h if sent_h else 1.0)
                action_trace.append(desc)
                LOGGER.info("  step %d action: %s", step + 1, desc)
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("  step %d action failed: %s", step + 1, exc)
                action_trace.append(f"error({exc})")
            time.sleep(0.08)

        # Acknowledge safety checks (model surfaces them when a click might be
        # high-impact; we pass them through — the realtime model still confirms
        # destructive actions verbally before invoking this tool).
        ack = call.get("pending_safety_checks") or []

        # Take the post-action screenshot and append it as the tool's output.
        new_url, sent_w, sent_h = grab_screenshot()
        conversation.append(
            {
                "type": "computer_call_output",
                "call_id": call.get("call_id"),
                "acknowledged_safety_checks": ack,
                "output": {
                    "type": "computer_screenshot",
                    "image_url": new_url,
                    "detail": "original",
                },
            }
        )
    else:
        return (
            f"delegate_ui_task hit max_steps={max_steps} without finishing. "
            f"Last actions: {action_trace[-5:]}"
        )

    summary = _extract_assistant_text((last_response or {}).get("output") or [])
    if not summary:
        summary = "(no narrative — task complete)"
    trace_preview = ", ".join(action_trace[:12])
    if len(action_trace) > 12:
        trace_preview += f", …(+{len(action_trace) - 12} more)"
    return f"{summary}\n[trace: {trace_preview}]"


__all__ = ["delegate_ui_task"]
