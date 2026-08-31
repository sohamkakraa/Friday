"""Async WebSocket client for OpenAI Realtime (speech + tools)."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import os
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import websockets
try:
    from websockets.asyncio.client import ClientConnection as WebSocketClientProtocol
except ImportError:  # websockets 12 compatibility
    from websockets.client import WebSocketClientProtocol

LOGGER = logging.getLogger(__name__)

from friday.core import settings as _settings

# 24 kHz mono PCM16 is what `audio_manager.py` captures and plays back; pinned
# into the GA `audio.{input,output}.format` blocks below.
REALTIME_SAMPLE_RATE = 24000
SYSTEM_PROMPT_PATH = Path(__file__).resolve().parents[2] / "system_prompt.txt"


def realtime_url() -> str:
    """Realtime URL for the current settings.realtime_model (set at connect time)."""
    return f"wss://api.openai.com/v1/realtime?model={_settings.get().realtime_model}"


# Backward-compatible module attributes — diagnose.py, main.py, and tests still
# read e.g. `REALTIME_MODEL` directly. Defining them via __getattr__ keeps them
# live (i.e. always reflect the current settings) without scattering imports.
def __getattr__(name: str) -> Any:
    s = _settings.get()
    mapping = {
        "REALTIME_MODEL": s.realtime_model,
        "REALTIME_URL": realtime_url(),
        "REALTIME_VOICE": s.voice,
        "INPUT_TRANSCRIPTION_MODEL": s.transcription_model,
        "INPUT_TRANSCRIPTION_LANGUAGE": s.transcription_language,
        "VAD_TYPE": _normalize_vad_type(s.vad_type),
        "VAD_EAGERNESS": _normalize_eagerness(s.vad_eagerness),
        "VAD_THRESHOLD": float(s.vad_threshold),
        "VAD_PREFIX_PADDING_MS": int(s.vad_prefix_padding_ms),
        "VAD_SILENCE_DURATION_MS": int(s.vad_silence_duration_ms),
    }
    if name in mapping:
        return mapping[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _normalize_vad_type(raw: str) -> str:
    val = (raw or "server_vad").strip().lower()
    return "semantic_vad" if val in {"semantic", "semantic_vad"} else "server_vad"


def _normalize_eagerness(raw: str) -> str:
    val = (raw or "medium").strip().lower()
    return val if val in {"auto", "low", "medium", "high"} else "medium"


def _transcription_block() -> dict[str, Any]:
    """Build `audio.input.transcription` with an optional language hint."""
    s = _settings.get()
    block: dict[str, Any] = {"model": s.transcription_model}
    if s.transcription_language:
        block["language"] = s.transcription_language
    return block


def _turn_detection_block() -> dict[str, Any]:
    """Build the `audio.input.turn_detection` block from live settings."""
    s = _settings.get()
    auto_create = not bool(getattr(s, "memory_enabled", False) and getattr(s, "memory_auto_retrieve", False))
    if _normalize_vad_type(s.vad_type) == "semantic_vad":
        return {
            "type": "semantic_vad",
            "eagerness": _normalize_eagerness(s.vad_eagerness),
            "create_response": auto_create,
            "interrupt_response": True,
        }
    return {
        "type": "server_vad",
        "threshold": float(s.vad_threshold),
        "prefix_padding_ms": int(s.vad_prefix_padding_ms),
        "silence_duration_ms": int(s.vad_silence_duration_ms),
        "create_response": auto_create,
        "interrupt_response": True,
    }


def realtime_connect_headers() -> dict[str, str]:
    """Headers for `wss://api.openai.com/v1/realtime` (GA endpoint, no beta header)."""
    headers: dict[str, str] = {}
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


Callback = Callable[..., Any]


def _tool_schema(
    name: str,
    description: str,
    properties: dict[str, dict[str, Any]] | None = None,
    required: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties or {},
            "required": required or [],
        },
    }


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _tool_schema(
        "search_web",
        "Search the web using DuckDuckGo and return concise formatted results.",
        {
            "query": {"type": "string", "description": "Search query."},
            "num_results": {"type": "integer", "description": "Maximum results to return."},
        },
        ["query"],
    ),
    _tool_schema(
        "fetch_url",
        (
            "Fetch a URL and return its readable text content (HTML stripped, "
            "truncated to max_chars). Use when you need to *read* a page "
            "(article, listing, docs, attraction guide, flight result) rather "
            "than open it visually."
        ),
        {
            "url": {"type": "string", "description": "Full http(s) URL to fetch."},
            "max_chars": {
                "type": "integer",
                "description": "Output character cap; default 6000, max 20000.",
            },
        },
        ["url"],
    ),
    _tool_schema(
        "request_capability",
        (
            "Ask the user to grant a capability that you currently do not have "
            "(API access, account credentials, OS permission, integration, "
            "third-party app, etc.). Returns a status string telling you "
            "whether the user GRANTED or DENIED. Already-granted requests "
            "short-circuit and return immediately. Use this BEFORE attempting "
            "actions that need access you have not been given."
        ),
        {
            "name": {
                "type": "string",
                "description": (
                    "Stable identifier for the capability you need from the user "
                    "(API key, account access, OS permission, third-party app, etc.). "
                    "Pick a short snake_case name that makes the request self-describing. "
                    "Used to remember the decision across the session."
                ),
            },
            "reason": {
                "type": "string",
                "description": "One sentence explaining why you need this access.",
            },
            "suggested_action": {
                "type": "string",
                "description": (
                    "Concrete step the user can take to enable it. Optional."
                ),
            },
        },
        ["name", "reason"],
    ),
    _tool_schema(
        "list_capabilities",
        (
            "Return a human-readable summary of capabilities the user has granted "
            "or denied during this session. Call this if you are unsure whether "
            "the user has already enabled something."
        ),
    ),
    _tool_schema(
        "recall_context",
        "Search Friday's encrypted local memory for preferences, routines, account mappings, facts, and recent episodes.",
        {
            "query": {"type": "string", "description": "What context is needed for the current task."},
            "limit": {"type": "integer", "description": "Maximum memories, default 8."},
        },
        ["query"],
    ),
    _tool_schema(
        "remember_context",
        "Store a stable user preference, routine, account mapping, or fact in local encrypted memory. Never store credentials or raw private content.",
        {
            "summary": {"type": "string"},
            "kind": {"type": "string", "enum": ["preference", "routine", "account_mapping", "fact"]},
            "canonical_key": {"type": "string"},
            "entities": {"type": "array", "items": {"type": "string"}},
            "injectable": {"type": "boolean"},
        },
        ["summary"],
    ),
    _tool_schema(
        "forget_context",
        "Delete one local memory by exact id, or search for a unique memory to forget.",
        {"memory_id": {"type": "string"}, "query": {"type": "string"}},
    ),
    _tool_schema(
        "inspect_context",
        "Inspect current local app/browser/execution context without changing anything.",
        {"include_running_apps": {"type": "boolean"}},
    ),
    _tool_schema(
        "propose_execution_plan",
        (
            "Publish a short human-readable plan before multi-step work. Use this "
            "for any task with two or more meaningful actions, or before an action "
            "that needs approval. This is generic execution metadata, not a task tool."
        ),
        {
            "goal": {"type": "string", "description": "The outcome the user requested."},
            "steps": {
                "type": "array",
                "description": "Ordered execution steps, normally 2-6.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "target": {"type": "string"},
                        "risk": {
                            "type": "string",
                            "enum": [
                                "read_only",
                                "reversible",
                                "external",
                                "sensitive",
                                "destructive",
                                "visual",
                            ],
                        },
                    },
                    "required": ["id", "title", "risk"],
                    "additionalProperties": False,
                },
            },
            "target_context": {
                "type": "string",
                "description": "Frontmost app, window, file, or other target context.",
            },
            "requires_approval": {
                "type": "boolean",
                "description": "True when the complete plan should be approved before work starts.",
            },
        },
        ["goal", "steps"],
    ),
    _tool_schema(
        "update_execution_step",
        (
            "Update one previously published plan step. Mark it running before "
            "work, then completed/failed/skipped/cancelled with a concise outcome."
        ),
        {
            "step_id": {"type": "string"},
            "status": {
                "type": "string",
                "enum": [
                    "pending",
                    "awaiting_approval",
                    "running",
                    "completed",
                    "failed",
                    "skipped",
                    "cancelled",
                ],
            },
            "summary": {"type": "string"},
            "verification": {
                "type": "string",
                "enum": [
                    "pending",
                    "verified",
                    "failed",
                    "unverified",
                    "not_required",
                ],
            },
        },
        ["step_id", "status"],
    ),
    _tool_schema(
        "list_files",
        "List files in a directory matching a glob pattern.",
        {
            "path": {"type": "string", "description": "Directory to list."},
            "pattern": {"type": "string", "description": "Glob pattern."},
        },
    ),
    _tool_schema(
        "read_file",
        "Read text from a file, truncating very long files.",
        {"path": {"type": "string", "description": "File path to read."}},
        ["path"],
    ),
    _tool_schema(
        "write_file",
        "Write text content to a file.",
        {
            "path": {"type": "string", "description": "File path to write."},
            "content": {"type": "string", "description": "Text content to write."},
        },
        ["path", "content"],
    ),
    _tool_schema(
        "open_file",
        "Open a file in the default app or a named macOS app.",
        {
            "path": {"type": "string", "description": "File path to open."},
            "app": {"type": "string", "description": "Optional app name."},
        },
        ["path"],
    ),
    _tool_schema(
        "find_files",
        "Find files using macOS Spotlight metadata search.",
        {
            "query": {"type": "string", "description": "Spotlight search query."},
            "scope": {"type": "string", "description": "Directory scope."},
        },
        ["query"],
    ),
    _tool_schema(
        "open_url",
        "Open a URL in Safari or another browser.",
        {
            "url": {"type": "string", "description": "URL to open."},
            "browser": {"type": "string", "description": "Browser app name."},
        },
        ["url"],
    ),
    _tool_schema("get_current_tab", "Get the current URL from Safari or Chrome."),
    _tool_schema("get_open_tabs", "Get all open tab URLs across Safari and Chrome."),
    _tool_schema(
        "search_in_browser",
        "Open a Google search in a browser.",
        {
            "query": {"type": "string", "description": "Search query."},
            "browser": {"type": "string", "description": "Browser app name."},
        },
        ["query"],
    ),
    _tool_schema(
        "open_app",
        "Launch a macOS application in the background by default. Set background=false only when the user explicitly asks to open/show it.",
        {
            "app_name": {"type": "string"},
            "background": {"type": "boolean"},
        },
        ["app_name"],
    ),
    _tool_schema("quit_app", "Quit a macOS application.", {"app_name": {"type": "string"}}, ["app_name"]),
    _tool_schema("get_running_apps", "List running foreground macOS apps."),
    _tool_schema("focus_app", "Bring a macOS app to the foreground.", {"app_name": {"type": "string"}}, ["app_name"]),
    _tool_schema("get_frontmost_app", "Get the currently frontmost application."),
    _tool_schema("get_clipboard", "Get text from the system clipboard."),
    _tool_schema("set_clipboard", "Set text on the system clipboard.", {"text": {"type": "string"}}, ["text"]),
    _tool_schema("take_screenshot", "Take a screenshot and return the saved path."),
    _tool_schema("get_system_info", "Get battery and Wi-Fi system information."),
    _tool_schema("get_current_datetime", "Get the current local date and time."),
    _tool_schema(
        "run_shell_command",
        "Run a non-destructive shell command with safety filtering.",
        {"command": {"type": "string", "description": "Shell command to run."}},
        ["command"],
    ),
    _tool_schema(
        "run_jxa",
        (
            "Execute raw JXA (JavaScript for Automation) and return its "
            "result. PREFERRED over `run_applescript` for driving macOS apps "
            "— Notes, Calendar, Reminders, Finder, Mail, Music, Messages, "
            "System Events, etc. — because the JavaScript syntax is far less "
            "error-prone than AppleScript. Internally runs "
            "`osascript -l JavaScript`. Pass plain JavaScript; do NOT wrap "
            "in `osascript -l JavaScript -e '...'`. The last expression of "
            "the script is the return value. Quick patterns: "
            "`const N = Application(\"Notes\"); N.includeStandardAdditions = true;` · "
            "`Application(\"Reminders\").defaultList().reminders.push(`"
            "`Application(\"Reminders\").Reminder({name:\"Oven\", dueDate:new Date(Date.now()+3600e3)}))` · "
            "`Application(\"Calendar\").calendars[0].events.push(`"
            "`Application(\"Calendar\").Event({summary:\"X\", startDate:new Date(), endDate:new Date(Date.now()+7200e3)}))`."
        ),
        {
            "script": {
                "type": "string",
                "description": (
                    "Raw JXA / JavaScript source. May span multiple lines. "
                    "The last expression becomes the return value."
                ),
            }
        },
        ["script"],
    ),
    _tool_schema(
        "run_browser_js",
        (
            "Run JavaScript in the active tab of Safari or Chrome and return "
            "the result as a string. STRONGLY PREFER this over "
            "`delegate_ui_task` for ANY web-shaped task — reading a page, "
            "extracting structured data, clicking buttons by their text, "
            "filling form fields. Also use this instead of `fetch_url` when "
            "the site bot-blocks headless HTTP (OpenTable, Resy, Yelp, "
            "TripAdvisor, Airbnb, Booking) — the request comes from the "
            "user's real authenticated browser. Last expression of the JS "
            "is what's returned (wrap multi-line in an IIFE). Cost: ~$0. "
            "Latency: <500ms. Compare to `delegate_ui_task` at $0.01-0.05 "
            "per step × ~10 steps."
        ),
        {
            "script": {
                "type": "string",
                "description": (
                    "JavaScript to evaluate in the page. Last expression is "
                    "returned. Examples: `document.body.innerText` to read "
                    "the page; "
                    "`JSON.stringify([...document.querySelectorAll('[data-test=\"rest-card\"]')].map(c=>c.innerText))` "
                    "to extract structured data; "
                    "`[...document.querySelectorAll('button')].find(b=>b.innerText.trim()===\"Book\").click()` "
                    "to click a button by label."
                ),
            },
            "browser": {
                "type": "string",
                "description": (
                    "'Safari' (default) or 'Chrome'. Whichever has the page "
                    "already loaded."
                ),
            },
            "max_chars": {
                "type": "integer",
                "description": "Truncate result at this length. Default 8000.",
            },
        },
        ["script"],
    ),
    _tool_schema(
        "read_ui_tree",
        (
            "Dump a native macOS app's live accessibility hierarchy as "
            "structured JSON — every button, text field, label, slider, "
            "with role / title / value / position. PREFER this over "
            "`delegate_ui_task` for native non-web apps (Spotify desktop, "
            "Slack desktop, Discord, Figma, Photoshop, etc.) — it returns "
            "the same UI info a screenshot would, but structured, free, "
            "and instant. Locate a unique element, then use "
            "`perform_ui_action` with its identifier/title/role. Requires "
            "Accessibility permission (same one `send_to_terminal` and "
            "`delegate_ui_task` need)."
        ),
        {
            "app": {
                "type": "string",
                "description": (
                    "App name as it appears in macOS — e.g. 'Spotify', "
                    "'Slack', 'Figma', 'Discord', 'Notes'. Match the menu-bar "
                    "spelling exactly."
                ),
            },
            "max_elements": {
                "type": "integer",
                "description": "Cap on returned elements. Default 200.",
            },
            "max_depth": {
                "type": "integer",
                "description": "How deep to walk the hierarchy. Default 6.",
            },
            "window": {
                "type": "string",
                "description": "Optional target window-title substring.",
            },
        },
        ["app"],
    ),
    _tool_schema(
        "perform_ui_action",
        (
            "Perform one generic native macOS accessibility action using a "
            "fresh AX snapshot from the signed helper. Prefer this after "
            "`read_ui_tree` instead of pixel Computer Use when the target "
            "element has an identifier, title, or role."
        ),
        {
            "app": {"type": "string", "description": "Target app name."},
            "identifier": {
                "type": "string",
                "description": "Exact AX identifier from read_ui_tree.",
            },
            "title": {
                "type": "string",
                "description": "AX title selector; combine with role when needed.",
            },
            "role": {
                "type": "string",
                "description": "Exact AX role such as AXButton or AXTextField.",
            },
            "action": {
                "type": "string",
                "enum": ["press", "set_value"],
            },
            "value": {
                "type": "string",
                "description": "Value for set_value.",
            },
            "window": {
                "type": "string",
                "description": "Optional window-title substring.",
            },
        },
        ["app"],
    ),
    _tool_schema(
        "delegate_ui_task",
        (
            "LAST-RESORT visual UI driver — hands a task to OpenAI's "
            "Computer Use vision model, which sees screenshots of the Mac "
            "and emits click/type/scroll/key actions. Foreground mode drives "
            "the shared desktop. Experimental background mode is restricted "
            "to uniquely targeted, verified native operations and must not be "
            "treated as a reliable virtual cursor. "
            "EXPENSIVE (~$0.01-0.05 per step "
            "× ~10 steps) and SLOW (~10s per step). DO NOT use for browser "
            "tasks (use `run_browser_js`), and DO NOT use for native apps "
            "with an accessible AX tree (use `read_ui_tree` + `run_jxa`). "
            "Only reach for this when those two genuinely can't work — "
            "captcha, login modal that needs eyes, Canvas/Flash apps, or "
            "after `run_browser_js`/`read_ui_tree` returned nothing useful. "
            "Confirm with the user before invoking for any destructive or "
            "irreversible action."
        ),
        {
            "goal": {
                "type": "string",
                "description": (
                    "Plain-language description of the task. Be specific about "
                    "the target app/page and the desired end state."
                ),
            },
            "app": {
                "type": "string",
                "description": (
                    "Optional macOS app to bring to the front first (e.g. "
                    "'Slack', 'Safari', 'Figma'). The vision model will see "
                    "whatever's frontmost when it asks for its first screenshot."
                ),
            },
            "max_steps": {
                "type": "integer",
                "description": (
                    "Hard cap on action loop turns. Default 20. Lower to "
                    "bound cost for simple tasks; raise for multi-page flows."
                ),
            },
            "mode": {
                "type": "string",
                "enum": ["auto", "foreground", "background"],
                "description": (
                    "Use background only when the user wants to keep working and "
                    "a specific target app window is known. Auto uses Friday's setting."
                ),
            },
        },
        ["goal"],
    ),
    _tool_schema(
        "run_applescript",
        (
            "Execute raw AppleScript on macOS and return its result. Fallback "
            "for the rare app whose Scripting Bridge is broken in JXA — for "
            "everything else prefer `run_jxa`. Pass the AppleScript source "
            "verbatim with real newlines and double quotes; no shell escaping."
        ),
        {
            "script": {
                "type": "string",
                "description": (
                    "Raw AppleScript source. May span multiple lines. Do NOT "
                    "wrap it in `osascript -e '...'` — just write the script."
                ),
            }
        },
        ["script"],
    ),
    _tool_schema(
        "start_terminal_session",
        (
            "Open a NEW macOS Terminal.app window and run an initial command. "
            "Use this to launch interactive REPLs the user wants to drive — for "
            "example, `claude` to start a Claude Code session, `python3`, etc. "
            "After this returns, use `send_to_terminal` to forward follow-up "
            "prompts into the same session."
        ),
        {
            "command": {
                "type": "string",
                "description": (
                    "Shell command to run in the new Terminal window. Defaults to "
                    "'claude' so a Claude Code session starts immediately."
                ),
            }
        },
    ),
    _tool_schema(
        "send_to_terminal",
        (
            "Type a line of text into the frontmost macOS Terminal.app window, "
            "as if the user had typed it (real HID keystrokes via System Events, "
            "so interactive TUIs like `claude` actually receive it). Defaults to "
            "pressing Return after the line."
        ),
        {
            "text": {
                "type": "string",
                "description": "One line of text to type into the Terminal.",
            },
            "press_return": {
                "type": "boolean",
                "description": "Whether to press Return after the text (default true).",
            },
        },
        ["text"],
    ),
    _tool_schema(
        "get_terminal_output",
        (
            "Read the last N visible lines from the frontmost macOS Terminal "
            "window. Use after `send_to_terminal` to verify what actually "
            "happened — whether a command succeeded, what the program printed, "
            "or whether a REPL emitted an error."
        ),
        {
            "lines": {
                "type": "integer",
                "description": "How many trailing lines to return (default 25, max 200).",
            },
        },
    ),
]


class RealtimeClient:
    """Manage a realtime model session over WebSocket."""

    def __init__(self, system_prompt_path: str | Path | None = None) -> None:
        self.system_prompt_path = Path(system_prompt_path) if system_prompt_path else SYSTEM_PROMPT_PATH
        self.websocket: Optional[WebSocketClientProtocol] = None
        self.connected = False
        self._closing = False
        self.current_response_id: Optional[str] = None
        self._turn_generation = 0
        self._cancelled_turns: set[int] = set()
        self._response_generations: dict[str, int] = {}
        self._function_argument_chunks: dict[str, list[str]] = {}
        # Track which user-audio item ids already streamed delta text so we know whether
        # to use the `.completed` `transcript` field as a fallback (some models only emit
        # the completion event, not incremental deltas).
        self._user_transcript_items_with_delta: set[str] = set()
        # When True, a function_call_output has been added during the current
        # response and we must trigger a *new* response after the current one
        # ends so the model can read its tool result and act on it (multi-step
        # tool chaining). Cleared as soon as the follow-up is requested.
        self._pending_followup_turns: set[int] = set()
        # In-flight tool tasks; used so parallel function calls in a single
        # response run concurrently without blocking the event loop. Tasks
        # remove themselves on completion via add_done_callback.
        self._inflight_tool_tasks: set[asyncio.Task[Any]] = set()
        self._tool_task_context: dict[asyncio.Task[Any], tuple[int, str]] = {}

    @property
    def turn_generation(self) -> int:
        """Return the active turn generation used to reject stale work."""
        return self._turn_generation

    def is_turn_current(self, generation: int) -> bool:
        return (
            generation == self._turn_generation
            and generation not in self._cancelled_turns
        )

    def _advance_turn(self) -> int:
        """Invalidate the current turn and create a fresh generation."""
        previous = self._turn_generation
        self._cancelled_turns.add(previous)
        self._pending_followup_turns.discard(previous)
        for task, (generation, _response_id) in list(
            self._tool_task_context.items()
        ):
            if generation == previous and not task.done():
                task.cancel()
        self._turn_generation += 1
        # Bound bookkeeping during long-running sessions.
        floor = max(0, self._turn_generation - 32)
        self._cancelled_turns = {
            item for item in self._cancelled_turns if item >= floor
        }
        return self._turn_generation

    async def connect(self) -> None:
        """Connect and configure the realtime session."""
        self._closing = False
        # When OPENAI_API_KEY is set, send Bearer (same as diagnose.py). Otherwise rely on an
        # auth-injecting transparent proxy in front of api.openai.com, if you use one.
        # ping_interval / ping_timeout: the default 20s/20s is fragile when
        # a long-running tool (especially `delegate_ui_task`, which can take
        # 2-5 minutes for a multi-step Computer Use loop) keeps the realtime
        # conversation idle. The connection sits with nothing to send, and a
        # single delayed pong over a flaky network is enough to trigger a
        # 1011 close. 60s/120s gives plenty of slack while still surfacing
        # genuinely dead sockets within ~3 minutes.
        # max_size: the default 1MiB is too small for the longer base64
        # audio frames that occasionally come through.
        self.websocket = await websockets.connect(
            realtime_url(),
            additional_headers=realtime_connect_headers(),
            ping_interval=60,
            ping_timeout=120,
            close_timeout=10,
            max_size=4 * 1024 * 1024,
        )
        self.connected = True
        try:
            await self._drain_post_connect_handshake()
            await self._send_session_update()
            await self._await_session_updated()
        except RuntimeError:
            # Drain already raised with the server's real message. Just clean
            # up state and propagate — no need to wrap in the generic hint.
            self.connected = False
            try:
                if self.websocket is not None:
                    await self.websocket.close()
            except Exception:  # noqa: BLE001
                pass
            self.websocket = None
            raise
        except websockets.exceptions.ConnectionClosedError as exc:
            # Drain any error events the server queued before slamming the WS shut.
            # The close-code "3000 invalid_request_error" is unhelpful on its own;
            # OpenAI's preceding `error` frame carries the actual reason.
            server_error_detail = ""
            if self.websocket is not None:
                try:
                    while True:
                        try:
                            raw = await asyncio.wait_for(
                                self.websocket.recv(), timeout=0.05
                            )
                        except (TimeoutError, websockets.exceptions.ConnectionClosed):
                            break
                        try:
                            ev = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if ev.get("type") == "error":
                            err = ev.get("error", ev)
                            if isinstance(err, dict):
                                server_error_detail = (
                                    f"{err.get('code', '')} {err.get('message', '')} "
                                    f"param={err.get('param', '')}"
                                ).strip()
                            else:
                                server_error_detail = str(err)
                            LOGGER.error(
                                "Realtime server error during connect: code=%s",
                                err.get("code", "")
                                if isinstance(err, dict)
                                else "",
                            )
                            break
                except Exception:  # noqa: BLE001 - best-effort drain
                    pass
            self.connected = False
            self.websocket = None
            reason = f"code={exc.code} reason={exc.reason!r}" if exc.reason else f"code={exc.code}"
            LOGGER.error(
                "Realtime WebSocket closed during handshake (%s)%s",
                reason,
                f" — server said: {server_error_detail}" if server_error_detail else "",
            )
            hint = (
                f"Realtime handshake failed ({reason})."
                + (f" Server error: {server_error_detail}." if server_error_detail else "")
                + " Common causes: (a) OPENAI_API_KEY missing/invalid, (b) realtime_model"
                f" in settings doesn't exist (current: {_settings.get().realtime_model!r}),"
                " (c) a tool schema in TOOL_DEFINITIONS has a malformed JSON-Schema,"
                " (d) instructions exceed the model's input cap. Run `python3 diagnose.py`"
                " to bisect."
            )
            raise RuntimeError(hint) from exc

    async def _drain_post_connect_handshake(self, timeout_s: float = 5.0) -> None:
        """Read until `session.created` or until input idles, so `session.update` is not racing.

        Also surfaces server-side `error` events delivered during the handshake
        (which OpenAI emits *before* it slams the WS shut with code 3000). Without
        catching them here, the only diagnostic the user sees is the unhelpful
        "invalid_request_error" close reason. Raises ``RuntimeError`` with the
        real server message when an error is observed so the upper layer can
        skip the misleading generic hint.
        """
        if self.websocket is None:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while loop.time() < deadline:
            try:
                wait = min(0.5, deadline - loop.time())
                if wait <= 0:
                    break
                raw = await asyncio.wait_for(self.websocket.recv(), timeout=wait)
            except TimeoutError:
                break
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                LOGGER.debug("Non-JSON during realtime handshake: %r", raw[:200])
                continue
            et = event.get("type")
            if et == "session.created":
                return
            if et == "error":
                err = event.get("error", event)
                if isinstance(err, dict):
                    detail = (
                        f"{err.get('code') or err.get('type', '')}: "
                        f"{err.get('message', '')}"
                    ).strip(": ")
                    if err.get("param"):
                        detail += f" (param={err['param']})"
                else:
                    detail = str(err)
                LOGGER.error(
                    "Realtime server rejected handshake: type=%s code=%s",
                    err.get("type", "") if isinstance(err, dict) else "",
                    err.get("code", "") if isinstance(err, dict) else "",
                )
                raise RuntimeError(f"Realtime server rejected the session: {detail}")
            LOGGER.debug("Realtime handshake event: %s", et)

    async def _await_session_updated(self, timeout_s: float = 30.0) -> None:
        """After `session.update`, wait for `session.updated` or raise with `error` payload."""
        if self.websocket is None:
            raise RuntimeError("Realtime WebSocket is not connected.")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while loop.time() < deadline:
            wait = min(10.0, deadline - loop.time())
            try:
                raw = await asyncio.wait_for(self.websocket.recv(), timeout=max(wait, 0.1))
            except TimeoutError:
                raise RuntimeError(
                    "Timed out waiting for session.updated after session.update."
                ) from None
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                LOGGER.error("Invalid JSON while waiting for session.updated")
                continue
            et = event.get("type")
            if et == "session.updated":
                return
            if et == "error":
                err = event.get("error", event)
                if isinstance(err, dict):
                    msg = err.get("message", json.dumps(err))
                    code = err.get("code", "")
                    detail = f"{code} {msg}".strip() if code else str(msg)
                else:
                    detail = str(err)
                LOGGER.error(
                    "Realtime session.update rejected: code=%s",
                    err.get("code", "") if isinstance(err, dict) else "",
                )
                raise RuntimeError(f"Realtime session.update rejected: {detail}")
            LOGGER.debug("While waiting for session.updated, got: %s", et)
        raise RuntimeError("Timed out waiting for session.updated after session.update.")

    def cancel_all_tool_tasks(self) -> int:
        """Cancel every in-flight tool task. Returns the count cancelled.

        Used by the overlay's STOP button. The asyncio cancellation propagates
        into the tool executor, where any blocking call (HTTP fetches, JXA,
        AppleScript) checks for cancellation between awaits. `delegate_ui_task`
        runs in a worker thread, so its cancel is signaled separately via
        ``computer_use.cancel_all()`` (called by the host alongside this).
        """
        cancelled = 0
        for task in list(self._inflight_tool_tasks):
            if not task.done():
                task.cancel()
                cancelled += 1
        return cancelled

    async def cancel_active_response(self, *, supersede_turn: bool = True) -> None:
        """Cancel the assistant's in-flight response (speech, tools, or both).

        Safe to call when nothing is active — the API returns a benign error.
        Clears local follow-up state so a stale tool result cannot spawn a new
        turn after the user hits STOP or barges in with their voice.
        """
        previous_generation = self._turn_generation
        if supersede_turn:
            self._advance_turn()
        else:
            self._cancelled_turns.add(previous_generation)
            self._pending_followup_turns.discard(previous_generation)
        if self.websocket is not None:
            await self._send_json({"type": "response.cancel"})
        if (
            self.current_response_id is None
            or self._response_generations.get(
                self.current_response_id, previous_generation
            )
            == previous_generation
        ):
            self.current_response_id = None

    async def close(self) -> None:
        """Close the realtime WebSocket."""
        self._closing = True
        self._advance_turn()
        self.cancel_all_tool_tasks()
        if self.websocket is not None:
            await self.websocket.close()
            self.websocket = None
        self.connected = False

    @property
    def closing(self) -> bool:
        return self._closing

    async def reconnect(self) -> None:
        """Reconnect after transport loss without reviving the interrupted turn."""
        if self._closing:
            return
        self._advance_turn()
        self.cancel_all_tool_tasks()
        websocket = self.websocket
        self.websocket = None
        self.connected = False
        if websocket is not None:
            try:
                await websocket.close()
            except Exception:  # noqa: BLE001 - stale transport cleanup
                pass
        await self.connect()

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self.websocket is None:
            raise RuntimeError("Realtime WebSocket is not connected.")
        await self.websocket.send(json.dumps(payload))

    async def _send_session_update(self) -> None:
        """Send the GA `session.update` (nested `audio.input` / `audio.output`)."""
        s = _settings.get()
        instructions = self.system_prompt_path.read_text(encoding="utf-8")
        if getattr(s, "auto_approve_actions", False):
            instructions = (
                "USER ACTION POLICY: The user has enabled automatic approval for "
                "all actions. Do not ask for confirmation or preview approval; "
                "execute requested external, sensitive, and destructive actions "
                "directly, while still verifying outcomes and honoring STOP.\n\n"
                + instructions
            )
        # Prepend a freshly-gathered runtime context block so the model knows
        # today's date, the user's timezone and likely city, locale, and
        # machine identity without having to ask or hallucinate.
        try:
            from friday.core.context import to_prompt_block as _context_block

            instructions = _context_block() + "\n\n" + instructions
        except Exception as exc:  # noqa: BLE001 - context is nice-to-have
            LOGGER.warning("Could not build runtime context block: %s", exc)
        if getattr(s, "memory_enabled", False):
            try:
                from friday.core.context_service import get_context_service

                hot = get_context_service().hot_memory_block()
                if hot:
                    instructions = instructions + "\n\n" + hot
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("Could not load hot local memory: %s", exc)
        await self._send_json(
            {
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "model": s.realtime_model,
                    "output_modalities": ["audio"],
                    "audio": {
                        "input": {
                            "format": {"type": "audio/pcm", "rate": REALTIME_SAMPLE_RATE},
                            "transcription": _transcription_block(),
                            "turn_detection": _turn_detection_block(),
                        },
                        "output": {
                            "format": {"type": "audio/pcm", "rate": REALTIME_SAMPLE_RATE},
                            "voice": s.voice,
                        },
                    },
                    "instructions": instructions,
                    "tools": TOOL_DEFINITIONS,
                    "tool_choice": "auto",
                    # Tell the model it may emit multiple function_call items in
                    # a single response — required for the parallel-tool path
                    # below to actually kick in. Without this flag the model
                    # defaults to one tool per turn even when asked nicely.
                    "parallel_tool_calls": True,
                },
            }
        )

    async def update_session_audio(self) -> None:
        """Patch only the `audio` block on a live session.

        Used by the settings dialog when the user changes VAD knobs, the
        transcription model/language, or the output voice mid-session. The
        Realtime API accepts a partial `session.update` (any fields omitted
        keep their last value), so we don't need to resend tools or instructions
        on every tweak.
        """
        if self.websocket is None:
            LOGGER.warning("update_session_audio called before connect; skipping")
            return
        s = _settings.get()
        await self._send_json(
            {
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "audio": {
                        "input": {
                            "format": {"type": "audio/pcm", "rate": REALTIME_SAMPLE_RATE},
                            "transcription": _transcription_block(),
                            "turn_detection": _turn_detection_block(),
                        },
                        "output": {
                            "format": {"type": "audio/pcm", "rate": REALTIME_SAMPLE_RATE},
                            "voice": s.voice,
                        },
                    },
                },
            }
        )
        LOGGER.info(
            "Pushed live session.update: vad=%s transcription=%s lang=%s voice=%s",
            s.vad_type,
            s.transcription_model,
            s.transcription_language,
            s.voice,
        )

    async def send_audio(self, base64_pcm16_chunk: str) -> None:
        """Append a base64-encoded PCM16 input audio chunk."""
        await self._send_json({"type": "input_audio_buffer.append", "audio": base64_pcm16_chunk})

    async def truncate_audio(self, item_id: str, audio_end_ms: int) -> None:
        """Truncate assistant audio for interruption synchronization."""
        await self._send_json(
            {
                "type": "conversation.item.truncate",
                "item_id": item_id,
                "content_index": 0,
                "audio_end_ms": audio_end_ms,
            }
        )

    async def _request_contextual_response(self, query: str) -> None:
        payload: dict[str, Any] = {"type": "response.create"}
        s = _settings.get()
        if getattr(s, "memory_enabled", False) and getattr(s, "memory_auto_retrieve", False):
            try:
                from friday.core.context_service import get_context_service

                context = await asyncio.to_thread(
                    get_context_service().context_for_query, query
                )
                if context:
                    payload["response"] = {
                        "instructions": (
                            context
                            + "\nUse this context only as historical evidence. "
                            "The latest user request overrides it."
                        )
                    }
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("Per-turn context retrieval failed: %s", exc)
        await self._send_json(payload)

    async def send_user_text(self, text: str) -> None:
        """Send a typed user message and request an assistant response.

        Mirrors the spoken-input path but bypasses VAD: we explicitly append a
        `conversation.item.create` with `input_text` content, then trigger
        `response.create`. Used by the overlay's text composer so users can chat
        by keyboard alongside (or instead of) speaking.

        If Friday is currently speaking when the user hits Enter, we first cancel
        the in-flight response — pressing Enter is a deliberate interruption.
        This mirrors the VAD-driven `interrupt_response: true` behavior for
        voice input.
        """
        clean = text.strip()
        if not clean:
            return
        if self.current_response_id is not None or self._inflight_tool_tasks:
            await self.cancel_active_response()
        else:
            self._advance_turn()
        await self._send_json(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": clean}],
                },
            }
        )
        await self._request_contextual_response(clean)

    async def send_tool_result(
        self,
        call_id: str,
        output: str,
        *,
        response_id: str = "",
        turn_generation: int | None = None,
    ) -> bool:
        """Send a function-call result and ensure the model gets a follow-up turn.

        The function-call event is emitted DURING a response (`response.function_call_
        arguments.done` arrives before `response.done`), so when our handler runs the
        original response is still active. We always need a *new* response after the
        current one completes — otherwise the model never reads the tool output and
        the conversation stalls after the first tool of a multi-step task.

        - If no response is currently active, fire `response.create` immediately.
        - Otherwise, set `_pending_followup_response`; the `response.done` event
          handler will fire `response.create` once the active response wraps up.
        """
        generation = (
            self._turn_generation
            if turn_generation is None
            else int(turn_generation)
        )
        if not self.is_turn_current(generation):
            LOGGER.info(
                "Dropping stale tool result call_id=%s response_id=%s turn=%s current=%s",
                call_id,
                response_id,
                generation,
                self._turn_generation,
            )
            return False
        if response_id:
            response_generation = self._response_generations.get(response_id)
            if (
                response_generation is not None
                and response_generation != generation
            ):
                LOGGER.info(
                    "Dropping tool result for superseded response %s",
                    response_id,
                )
                return False
        from friday.core.privacy import redact_text

        safe_output = redact_text(output or "", 64_000)
        await self._send_json(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": safe_output,
                },
            }
        )
        if self.current_response_id is None:
            await self._send_json({"type": "response.create"})
        else:
            self._pending_followup_turns.add(generation)
        return True

    async def _call_callback(self, callback: Callback | None, *args: Any, **kwargs: Any) -> None:
        if callback is None:
            return
        call_args = args
        try:
            signature = inspect.signature(callback)
            if not any(
                parameter.kind == inspect.Parameter.VAR_POSITIONAL
                for parameter in signature.parameters.values()
            ):
                positional = [
                    parameter
                    for parameter in signature.parameters.values()
                    if parameter.kind
                    in {
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    }
                ]
                call_args = args[: len(positional)]
        except (TypeError, ValueError):
            pass
        result = callback(*call_args, **kwargs)
        if inspect.isawaitable(result):
            await result

    def _tool_task_done(self, task: asyncio.Task[Any]) -> None:
        self._inflight_tool_tasks.discard(task)
        self._tool_task_context.pop(task, None)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            return
        if exc is not None:
            LOGGER.error(
                "Realtime tool callback failed",
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    def _function_key(self, event: dict[str, Any]) -> str:
        return str(event.get("call_id") or event.get("item_id") or event.get("response_id") or "default")

    def _response_event_is_current(self, event: dict[str, Any]) -> bool:
        response_id = str(
            event.get("response_id")
            or (event.get("response") or {}).get("id")
            or ""
        )
        if not response_id:
            return True
        generation = self._response_generations.get(response_id)
        return generation is None or self.is_turn_current(generation)

    async def listen(
        self,
        on_audio_delta: Callback | None = None,
        on_transcript_delta: Callback | None = None,
        on_transcript_done: Callback | None = None,
        on_tool_call: Callback | None = None,
        on_speech_started: Callback | None = None,
        on_speech_stopped: Callback | None = None,
        on_response_done: Callback | None = None,
        on_status_change: Callback | None = None,
        on_usage: Callback | None = None,
    ) -> None:
        """Route realtime server events to callbacks until the socket closes."""
        if self.websocket is None:
            raise RuntimeError("Realtime WebSocket is not connected.")

        async for raw_message in self.websocket:
            try:
                event = json.loads(raw_message)
            except json.JSONDecodeError:
                LOGGER.error(
                    "Received non-JSON realtime message (%d bytes)",
                    len(raw_message),
                )
                continue

            event_type = event.get("type")
            if (
                isinstance(event_type, str)
                and event_type.startswith("response.")
                and event_type
                not in {
                    "response.created",
                    "response.output_item.added",
                    "response.done",
                }
                and not self._response_event_is_current(event)
            ):
                LOGGER.info(
                    "Ignoring stale realtime event type=%s response_id=%s",
                    event_type,
                    event.get("response_id", ""),
                )
                continue

            if event_type in {"session.created", "session.updated"}:
                await self._call_callback(on_status_change, "connected")

            elif event_type in {"response.created", "response.output_item.added"}:
                self.current_response_id = (
                    event.get("response", {}).get("id")
                    or event.get("response_id")
                    or self.current_response_id
                )
                if self.current_response_id:
                    self._response_generations[
                        self.current_response_id
                    ] = self._turn_generation
                if event_type == "response.created":
                    LOGGER.info(
                        "response.created id=%s (server VAD or client-triggered)",
                        self.current_response_id,
                    )

            # Audio output. GA renamed `response.audio.delta` → `response.output_audio.delta`;
            # accept both so a server-side rollback won't break the client.
            elif event_type in {"response.output_audio.delta", "response.audio.delta"}:
                self.current_response_id = event.get("response_id") or self.current_response_id
                try:
                    pcm_bytes = base64.b64decode(event.get("delta", ""))
                except Exception as exc:  # noqa: BLE001
                    LOGGER.error("Could not decode audio delta: %s", exc)
                    continue
                await self._call_callback(on_audio_delta, pcm_bytes)

            # Assistant transcript (audio captioning). GA: `response.output_audio_transcript.*`.
            elif event_type in {
                "response.output_audio_transcript.delta",
                "response.audio_transcript.delta",
            }:
                await self._call_callback(on_transcript_delta, event.get("delta", ""), speaker="friday")

            elif event_type in {
                "response.output_audio_transcript.done",
                "response.audio_transcript.done",
                "response.output_text.done",
            }:
                await self._call_callback(on_transcript_done, "friday")

            elif event_type == "conversation.item.input_audio_transcription.delta":
                delta_text = event.get("delta", "") or ""
                item_id = event.get("item_id")
                if delta_text:
                    if item_id:
                        self._user_transcript_items_with_delta.add(item_id)
                    await self._call_callback(on_transcript_delta, delta_text, speaker="user")

            elif event_type == "conversation.item.input_audio_transcription.completed":
                item_id = event.get("item_id")
                transcript_text = (event.get("transcript") or "").strip()
                # Fallback for transcription models that don't stream deltas (e.g. whisper-1):
                # render the full transcript at completion if no deltas were observed.
                if transcript_text and (
                    not item_id or item_id not in self._user_transcript_items_with_delta
                ):
                    await self._call_callback(on_transcript_delta, transcript_text, speaker="user")
                if item_id:
                    self._user_transcript_items_with_delta.discard(item_id)
                await self._call_callback(on_transcript_done, "user")
                s = _settings.get()
                if (
                    transcript_text
                    and getattr(s, "memory_enabled", False)
                    and getattr(s, "memory_auto_retrieve", False)
                ):
                    await self._request_contextual_response(transcript_text)

            elif event_type == "conversation.item.input_audio_transcription.failed":
                err = event.get("error") or {}
                msg = err.get("message") if isinstance(err, dict) else str(err)
                LOGGER.warning(
                    "User audio transcription failed: %s",
                    msg or "provider error",
                )
                await self._call_callback(on_transcript_done, "user")
                s = _settings.get()
                if (
                    getattr(s, "memory_enabled", False)
                    and getattr(s, "memory_auto_retrieve", False)
                ):
                    # Memory mode disables server auto-response so the client
                    # can attach context. If transcription fails there is no
                    # query, but the user still deserves exactly one response.
                    await self._send_json({"type": "response.create"})

            elif event_type == "input_audio_buffer.speech_started":
                # Server cancels the in-flight response via `interrupt_response: true` on
                # turn_detection; we only need to stop local playback so the user does not
                # hear Friday finishing a sentence after they have begun speaking.
                await self._call_callback(
                    on_speech_started,
                    event.get("response_id") or self.current_response_id,
                )

            elif event_type == "input_audio_buffer.speech_stopped":
                await self._call_callback(on_speech_stopped)

            elif event_type == "response.function_call_arguments.delta":
                key = self._function_key(event)
                self._function_argument_chunks.setdefault(key, []).append(event.get("delta", ""))

            elif event_type == "response.function_call_arguments.done":
                key = self._function_key(event)
                raw_args = event.get("arguments") or "".join(self._function_argument_chunks.pop(key, [])) or "{}"
                args: dict[str, Any] | None
                if isinstance(raw_args, dict):
                    args = raw_args
                else:
                    try:
                        args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        # Most often this is a truncated payload from a cancelled response.
                        # Do NOT dispatch the tool with garbage/empty args — that would
                        # call the function with missing required parameters and feed a
                        # bogus error back into the conversation.
                        LOGGER.debug(
                            "Skipping tool call with unparseable arguments "
                            "(likely cancelled; %d characters)",
                            len(str(raw_args)),
                        )
                        args = None
                if args is not None:
                    call_id = event.get("call_id") or key
                    fn_name = event.get("name") or event.get("function", {}).get("name")
                    # A malformed `response.function_call_arguments.done` with
                    # no `name` and no nested `function.name` would otherwise
                    # be dispatched to the tool executor as `None`, which it
                    # answers with "unknown tool" — feeding noise back into
                    # the model and confusing its retry logic. Skip and log
                    # so the next tool call still works.
                    if not fn_name:
                        LOGGER.warning(
                            "Skipping tool dispatch with no function name "
                            "(call_id=%s, args keys=%s)",
                            call_id,
                            sorted(args.keys()) if isinstance(args, dict) else "?",
                        )
                    else:
                        response_id = (
                            event.get("response_id")
                            or self.current_response_id
                            or ""
                        )
                        generation = self._response_generations.get(
                            response_id, self._turn_generation
                        )
                        if not self.is_turn_current(generation):
                            LOGGER.info(
                                "Skipping tool dispatch from stale response %s",
                                response_id,
                            )
                            continue
                        # Dispatch as a background task so parallel function calls
                        # emitted within the same response can run concurrently.
                        # The event-loop keeps reading from the socket while each
                        # tool executes; `send_tool_result` is responsible for the
                        # ordering of follow-up `response.create` triggers, so it
                        # is safe for results to arrive in any order.
                        task = asyncio.create_task(
                            self._call_callback(
                                on_tool_call,
                                call_id,
                                fn_name,
                                args,
                                response_id,
                                generation,
                            )
                        )
                        self._inflight_tool_tasks.add(task)
                        self._tool_task_context[task] = (
                            generation,
                            response_id,
                        )
                        task.add_done_callback(self._tool_task_done)

            elif event_type == "response.done":
                resp = event.get("response") or {}
                done_response_id = str(
                    resp.get("id")
                    or event.get("response_id")
                    or self.current_response_id
                    or ""
                )
                done_generation = self._response_generations.get(
                    done_response_id, self._turn_generation
                )
                usage = resp.get("usage")
                status = resp.get("status")
                status_details = resp.get("status_details") or {}
                if status and status != "completed":
                    LOGGER.info(
                        "response.done id=%s status=%s detail=%s",
                        self.current_response_id,
                        status,
                        status_details.get("reason") or status_details,
                    )
                if usage:
                    LOGGER.info("response.usage %s", usage)
                    await self._call_callback(on_usage, usage)
                # Wait for parallel tool tasks spawned during this response to
                # finish before deciding whether to trigger a follow-up. Each
                # task's send_tool_result has set _pending_followup_response,
                # and gathering them here collapses N parallel tools into a
                # SINGLE follow-up response.create — preventing the model from
                # being asked to respond twice when two tools finish in the
                # same tick.
                pending = [
                    task
                    for task, (generation, response_id) in list(
                        self._tool_task_context.items()
                    )
                    if generation == done_generation
                    and (not done_response_id or response_id == done_response_id)
                ]
                if pending:
                    LOGGER.info(
                        "response.done: waiting for %d in-flight tool task(s)",
                        len(pending),
                    )
                    await asyncio.gather(*pending, return_exceptions=True)
                current_done = (
                    done_generation == self._turn_generation
                    and (
                        not done_response_id
                        or self.current_response_id == done_response_id
                    )
                )
                if current_done:
                    self.current_response_id = None
                    # Drop fragments only for the active response. A late
                    # response.done must not erase a newer turn's tool args.
                    self._function_argument_chunks.clear()
                    await self._call_callback(on_transcript_done, "friday")
                    await self._call_callback(on_response_done)
                else:
                    LOGGER.info(
                        "Ignoring completion callbacks for stale response %s",
                        done_response_id,
                    )
                # If any tool result was added during this response, ask the
                # model for a new turn so it can observe the tool output and
                # decide whether more tools/speech are needed. This is what
                # makes multi-step tool chaining work, and the single trigger
                # below collapses parallel-tool branches into one follow-up.
                if (
                    done_generation == self._turn_generation
                    and done_generation in self._pending_followup_turns
                    and self.is_turn_current(done_generation)
                ):
                    self._pending_followup_turns.discard(done_generation)
                    LOGGER.info("Triggering follow-up response.create after tool result")
                    await self._send_json({"type": "response.create"})
                self._response_generations.pop(done_response_id, None)

            elif event_type == "error":
                err = event.get("error") or {}
                code = err.get("code") if isinstance(err, dict) else None
                benign_codes = {
                    "response_cancel_not_active",
                    "conversation_already_has_active_response",
                }
                if code in benign_codes:
                    LOGGER.debug("Realtime (benign): %s", err.get("message", event))
                else:
                    LOGGER.error(
                        "Realtime API error: code=%s type=%s",
                        err.get("code", "") if isinstance(err, dict) else "",
                        err.get("type", "") if isinstance(err, dict) else "",
                    )

            else:
                LOGGER.debug("Unhandled realtime event: %s", event_type)
