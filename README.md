# Friday

A macOS desktop voice + text assistant. Friday pairs OpenAI's Realtime API with a small set of **generic** local tools (browse, fetch, shell, files, apps, clipboard, screenshots) and a PyQt6 overlay, so you can talk or type to it while you work.

The agent is deliberately task-agnostic: there are no per-vendor integrations (no flight search, no calendar SDK, no email API). The model reasons over generic primitives instead.

> The Python package directory is named `friday/` and the logger namespace is `friday.`*. The user-facing brand is **Friday**. Pre-rename `ARIA_`* environment variables are still honoured as a fallback so existing shell exports keep working — prefer the new `FRIDAY_*` names going forward.

## Requirements

- macOS 12 or newer
- Python 3.10+
- An OpenAI API key with Realtime access
- Homebrew (the setup script installs it if missing)

## Setup

```bash
bash setup.sh
export OPENAI_API_KEY=sk-...
```

`setup.sh` installs PortAudio via Homebrew, creates `.venv/`, and installs the Python dependencies in `requirements.txt`.

## Run

```bash
source .venv/bin/activate
python3 main.py
```

A floating overlay appears with mic status, transcripts, and a waveform. Speak naturally; Friday uses server-side VAD to decide when your turn ends.

## macOS Permissions

On first launch macOS will prompt for several permissions. Grant them in **System Settings → Privacy & Security**:


| Permission       | Why Friday needs it                                         |
| ---------------- | ----------------------------------------------------------- |
| Microphone       | Stream PCM audio to the Realtime API                        |
| Accessibility    | Drive apps and browsers via AppleScript / System Events     |
| Screen Recording | Capture screenshots on request                              |
| Automation       | Send Apple Events to Safari, Chrome, Finder, Calendar, etc. |


## Generic Tool Surface

Friday exposes only domain-agnostic primitives to the model. Anything more specific is solved by the model composing these:

- **Web / info**: `search_web`, `fetch_url`
- **Apps & windows**: `open_app`, `quit_app`, `focus_app`, `get_running_apps`, `get_frontmost_app`
- **Browser**: `open_url`, `get_current_tab`, `get_open_tabs`, `search_in_browser`
- **Filesystem**: `read_file`, `write_file`, `list_files`, `find_files`, `open_file`
- **Shell / terminal**: `run_shell_command`, `start_terminal_session`, `send_to_terminal`, `get_terminal_output`
- **System**: `get_clipboard`, `set_clipboard`, `take_screenshot`, `get_system_info`, `get_current_datetime`
- **Capabilities**: `request_capability`, `list_capabilities` — generic negotiation for credentials or runtime knobs

See `.cursor/rules/no-hardcoded-capabilities.mdc` for the contributing rule: new tools must be task-agnostic.

## Interruption Behaviour

Friday uses the OpenAI Realtime API with VAD turn detection — it is turn-based, not full-duplex:

- You can interrupt Friday mid-sentence. As soon as you start speaking, the server cancels her in-flight response and playback stops.
- Friday cannot start talking while you are still speaking. She replies only after VAD decides your turn ended.

She is prompted to **lead her next reply with a correction** the moment you pause, e.g.:

> **You:** "I was in Mumbai, the capital of India, yesterday…" *(pause)*
> **Friday:** "Quick correction — Delhi is India's capital, not Mumbai. Anyway…"

Tune the pause threshold via env var:


| `FRIDAY_VAD_EAGERNESS` | Approx. max wait |
| ---------------------- | ---------------- |
| `high` (default)       | ~2s              |
| `medium`               | ~4s              |
| `low`                  | ~8s              |


```bash
export FRIDAY_VAD_EAGERNESS=medium
```

The legacy `ARIA_VAD_EAGERNESS` name is also accepted for backwards compatibility.

## Architecture

```
main.py                 ── Qt main thread + asyncio background thread
friday/
├── core/
│   ├── realtime_client.py   WebSocket session, audio streaming, tool routing
│   ├── tool_executor.py     Dispatches model tool calls to local handlers
│   ├── audio_manager.py     Mic capture + speaker playback
│   ├── context.py           Session state, transcript, conversation history
│   ├── cost_tracker.py      Token / minute accounting
│   ├── push_to_talk.py      Optional PTT hotkey
│   └── settings.py          User-tunable knobs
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