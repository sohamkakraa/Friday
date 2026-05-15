# Friday

A macOS desktop voice + text assistant. Friday pairs OpenAI's Realtime API with a small set of **generic** local tools (browse, fetch, shell, files, apps, clipboard, screenshots) and a PyQt6 overlay, so you can talk or type to it while you work.

The agent is deliberately task-agnostic: there are no per-vendor integrations (no flight search, no calendar SDK, no email API). The model reasons over generic primitives instead.

Configuration uses `FRIDAY_*` environment variables and `~/.friday/settings.json`.

## Requirements

- macOS 12 or newer
- Python 3.10+
- An OpenAI API key with Realtime access
- Homebrew (the setup script installs it if missing)

## Setup

```bash
bash setup.sh
export OPENAI_API_KEY=...
```

`setup.sh` installs PortAudio via Homebrew, creates `.venv/`, and installs the Python dependencies in `requirements.txt`.

## Run

```bash
source .venv/bin/activate
python3 main.py
```

A floating overlay appears with live transcripts, a waveform, and a cost pill. The mic is **always on** from launch — speak naturally; server-side VAD decides when your turn ends. You can also type in the composer at the bottom.

Use the red **STOP** button to immediately halt Friday's speech, cancel in-flight tool calls, and abort any [Computer Use](#computer-use-last-resort) session.

## macOS Permissions

On first launch macOS will prompt for several permissions. Grant them in **System Settings → Privacy & Security**:


| Permission       | Why Friday needs it                                         |
| ---------------- | ----------------------------------------------------------- |
| Microphone       | Stream PCM audio to the Realtime API                        |
| Accessibility    | Drive apps and browsers via AppleScript / System Events     |
| Screen Recording | Capture screenshots on request; Computer Use screenshots    |
| Automation       | Send Apple Events to Safari, Chrome, Finder, Calendar, etc. |


## Generic Tool Surface

Friday exposes only domain-agnostic primitives to the model. Anything more specific is solved by the model composing these:

- **Web / info**: `search_web`, `fetch_url`
- **Apps & windows**: `open_app`, `quit_app`, `focus_app`, `get_running_apps`, `get_frontmost_app`
- **Browser**: `open_url`, `get_current_tab`, `get_open_tabs`, `search_in_browser`, `run_browser_js`
- **Filesystem**: `read_file`, `write_file`, `list_files`, `find_files`, `open_file`
- **Shell / terminal**: `run_shell_command`, `start_terminal_session`, `send_to_terminal`, `get_terminal_output`
- **Scripting**: `run_applescript`, `run_jxa`, `read_ui_tree` — fast, structured control of scriptable apps
- **System**: `get_clipboard`, `set_clipboard`, `take_screenshot`, `get_system_info`, `get_current_datetime`
- **Capabilities**: `request_capability`, `list_capabilities` — generic negotiation for credentials or runtime knobs

See `.cursor/rules/no-hardcoded-capabilities.mdc` for the contributing rule: new tools must be task-agnostic.

### Computer Use (last resort)

`delegate_ui_task` drives the real desktop via OpenAI's **Computer Use** tool on the Responses API (screenshots → vision model → clicks/keystrokes). It is slow and expensive compared to scripting or `run_browser_js`, so the model is instructed to use it only when simpler tools cannot work (captcha, stubborn login modals, non-scriptable UIs, sites that block headless `fetch_url`).

Tunable via settings or env:


| Variable                               | Default   | Purpose                                 |
| -------------------------------------- | --------- | --------------------------------------- |
| `FRIDAY_COMPUTER_USE_MODEL`            | `gpt-5.5` | Responses API model for Computer Use    |
| `FRIDAY_COMPUTER_USE_MAX_STEPS`        | `20`      | Max screenshot/action loop iterations   |
| `FRIDAY_COMPUTER_USE_SCREENSHOT_WIDTH` | `1280`    | Downscale width for vision cost control |


## Interruption & STOP

Friday uses the OpenAI Realtime API with VAD turn detection:

- **Voice barge-in** — Start speaking while Friday is talking; the server cancels her in-flight response and local playback stops. The mic stays live during playback so the server can hear you (`FRIDAY_ECHO_SUPPRESSION_TAIL_MS` defaults to `0`).
- **STOP button** — Halts speech, cancels tool tasks, and aborts Computer Use immediately.
- **Typed interrupt** — Sending a message while Friday is speaking cancels the current response first (same as barge-in for text).

Friday cannot start talking while you are still speaking; she replies only after VAD decides your turn ended.

If Friday keeps interrupting herself through laptop speakers (hearing her own voice), raise echo suppression:

```bash
export FRIDAY_ECHO_SUPPRESSION_TAIL_MS=300
```

She is prompted to **lead her next reply with a correction** when you correct her mid-thought, e.g.:

> **You:** "I was in Mumbai, the capital of India, yesterday…" *(pause)*
> **Friday:** "Quick correction — Delhi is India's capital, not Mumbai. Anyway…"

Tune how long VAD waits after you stop speaking:


| `FRIDAY_VAD_EAGERNESS` | Approx. max wait |
| ---------------------- | ---------------- |
| `high` (default)       | ~2s              |
| `medium`               | ~4s              |
| `low`                  | ~8s              |


```bash
export FRIDAY_VAD_EAGERNESS=medium
```

## Architecture

```
main.py                 ── Qt main thread + asyncio background thread
friday/
├── core/
│   ├── realtime_client.py   WebSocket session, audio streaming, tool routing
│   ├── tool_executor.py     Dispatches model tool calls to local handlers
│   ├── audio_manager.py     Mic capture + speaker playback
│   ├── context.py           Runtime context for the system prompt
│   ├── cost_tracker.py      Token / minute accounting
│   ├── push_to_talk.py      Optional PTT hotkey (disabled while mute UI is off)
│   └── settings.py          User-tunable knobs (~/.friday/settings.json)
├── tools/
│   ├── apps.py, browser.py, filesystem.py, system.py
│   ├── terminal.py, computer_use.py, web_search.py
│   └── capabilities.py      Generic credential / capability negotiation
└── ui/
    ├── overlay.py           Floating PyQt6 overlay (main thread)
    ├── transcript.py, waveform.py, status_bar.py
    ├── settings_dialog.py, tool_history_dialog.py
    └── theme.py, qt_utils.py
```

Three layers:

1. **Voice engine** — `friday.core.realtime_client.RealtimeClient` maintains the Realtime WebSocket session, streams mic audio, plays decoded audio deltas, and forwards tool calls.
2. **Tool layer** — `friday.core.tool_executor.ToolExecutor` runs model-requested actions against the generic primitives above. Safety filtering for shell commands lives here.
3. **UI overlay** — `friday.ui.overlay.FridayOverlay` runs on the Qt main thread and receives thread-safe signals from the asyncio loop.

## Diagnostics

```bash
python3 diagnose.py
```

Prints a quick health check: Python version, audio device discovery, microphone permission, OpenAI key, Realtime reachability.

## Tests

```bash
source .venv/bin/activate
python3 -m pytest tests/
```

## Project Layout

```
.
├── README.md
├── requirements.txt
├── setup.sh
├── main.py              entry point
├── diagnose.py          environment health check
├── system_prompt.txt    Friday's behaviour spec sent to the model
├── friday/              Python package
└── tests/
```

## License

MIT.
