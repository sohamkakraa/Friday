# Friday

A macOS desktop voice + text assistant. Friday pairs OpenAI's Realtime API with a small set of **generic** local tools (browse, fetch, shell, files, apps, clipboard, screenshots) and a PyQt6 overlay, so you can talk or type to it while you work.

The agent is deliberately task-agnostic: there are no per-vendor integrations (no flight search, no calendar SDK, no email API). The model reasons over generic primitives instead.

Configuration uses `FRIDAY_*` environment variables and `~/.friday/settings.json`.

## Requirements

- macOS 14 or newer
- Python 3.11.x
- An OpenAI API key with Realtime access
- Homebrew from an approved installation channel

## Setup

```bash
bash setup.sh
export OPENAI_API_KEY=...
```

`setup.sh` installs PortAudio through an existing Homebrew installation,
creates `.venv/`, and installs the bounded dependencies in `requirements.txt`.
Runtime installation uses the generated hash-locked `requirements.lock`. The
setup script never downloads or executes a package-manager installer.

## Run

```bash
source .venv/bin/activate
python3 main.py
```

A compact capsule appears with live state, waveform, execution progress, and an
always-reachable STOP button. Expand it to inspect Friday's plan, approvals,
evidence, transcript, and verified outcome. Friday starts **muted**; click the
microphone control or hold the configured push-to-talk key before audio capture
begins. You can also type in the execution sheet.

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
- **Scripting/UI semantics**: `run_applescript`, `run_jxa`, `read_ui_tree`, `perform_ui_action` — fast structured observation and AX actions
- **System**: `get_clipboard`, `set_clipboard`, `take_screenshot`, `get_system_info`, `get_current_datetime`
- **Capabilities**: `request_capability`, `list_capabilities` — generic access and permission negotiation; credentials are never pasted into tool arguments
- **Execution metadata**: `propose_execution_plan`, `update_execution_step` — task-agnostic plan and progress reporting
- **Context and memory**: `inspect_context`, `recall_context`, `remember_context`, `forget_context` — encrypted local preferences, routines, mappings, and recent episodes

See `.cursor/rules/no-hardcoded-capabilities.mdc` for the contributing rule: new tools must be task-agnostic.

## Local context and memory

Durable memory is disabled by default. When explicitly enabled, Friday stores
encrypted preferences/routines in `~/.friday/memory.sqlite3`; content,
search terms, entities, canonical keys, and provenance are encrypted or blind
indexed, while the AES key lives in macOS Keychain. Raw audio, full transcripts,
credentials, cookies, and authorization headers are not persisted. Use the
Memory button to review, pin, search, or forget records.

If memory and automatic retrieval are both enabled, relevant context is
retrieved locally before responses. Secret records are never injected and
personal records require a separate opt-in.

Architecture and privacy details: `docs/memory.md`.

### Computer Use (last resort)

`delegate_ui_task` drives the real desktop via OpenAI's **Computer Use** tool on the Responses API (screenshots → vision model → clicks/keystrokes). It is slow and expensive compared to scripting or `run_browser_js`, so the model is instructed to use it only when simpler tools cannot work (captcha, stubborn login modals, non-scriptable UIs, sites that block headless `fetch_url`).

The runtime validates actions, serializes focus/input tools, pauses at step
boundaries, streams action-level progress into the execution sheet, and requires
user approval before acknowledging Computer Use safety checks. See
`docs/computer-use-architecture.md` for the backend decision and measured
limitations.

Tunable via settings or env:


| Variable                               | Default   | Purpose                                 |
| -------------------------------------- | --------- | --------------------------------------- |
| `FRIDAY_COMPUTER_USE_MODEL`            | `gpt-5.5` | Responses API model for Computer Use    |
| `FRIDAY_COMPUTER_USE_MAX_STEPS`        | `20`      | Max screenshot/action loop iterations   |
| `FRIDAY_COMPUTER_USE_SCREENSHOT_WIDTH` | `1280`    | Downscale width for vision cost control |
| `FRIDAY_COMPUTER_USE_MODE`             | `foreground` | `foreground` or experimental `background` |

Background mode requires one unambiguous target window and the signed helper
under `native/FridayComputerHelper`. AX actions are attempted only while the app
continues to expose a uniquely bound window after deactivation; otherwise Friday
falls back to supervised foreground control. A pinned MIT-licensed
`BackgroundComputerUseKit` SkyLight backend is
included for experiments but disabled by default; enable it only in a managed
test with `FRIDAY_ENABLE_PRIVATE_BACKGROUND_DRIVER=1`. Repeated fixture runs
showed verified text/key effects but nondeterministic foreground activation, so
it has not passed the non-interference release gate. Unverified/stale actions
fail closed and fall back to supervised foreground control. Friday refuses to
operate while locked.


## Interruption & STOP

Friday uses the OpenAI Realtime API with VAD turn detection:

- **Voice barge-in** — While unmuted, start speaking to supersede the current turn. Local playback, tool tasks, child process groups, and Computer Use stop; stale results are discarded.
- **STOP button** — Stops capture/playback, invalidates approvals, terminates supervised child processes, and aborts Computer Use.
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
| `high`                 | ~2s              |
| `medium` (default)     | ~4s              |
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
│   ├── execution.py         Plans, steps, approvals, pause/takeover/STOP
│   ├── interaction.py       Process-wide Mac input/focus lease
│   ├── computer_session.py  Stable window targets and AX-first background actions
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
    ├── overlay.py           Morphing capsule + execution-sheet host
    ├── capsule.py, execution_sheet.py
    ├── transcript.py, waveform.py, status_bar.py
    ├── settings_dialog.py, tool_history_dialog.py
    └── theme.py, qt_utils.py
```

Three layers:

1. **Voice engine** — `friday.core.realtime_client.RealtimeClient` maintains the Realtime WebSocket session, streams mic audio, plays decoded audio deltas, and forwards tool calls.
2. **Tool layer** — `friday.core.tool_executor.ToolExecutor` runs model-requested actions against the generic primitives above. Safety filtering for shell commands lives here.
3. **UI overlay** — `friday.ui.overlay.FridayOverlay` runs on the Qt main thread and receives thread-safe signals from the asyncio loop.

Internal deployment requirements, release gates, explicit non-goals, and SLOs
are documented in `docs/production-readiness.md`.

## Diagnostics

```bash
python3 diagnose.py
```

Incrementally validates the live Realtime `session.update` contract and reports
the first rejected field without printing credentials.

## Tests

```bash
source .venv/bin/activate
QT_QPA_PLATFORM=offscreen python3 -m pytest -m "not live and not macos_integration"
```

The opt-in macOS background-control harness uses the deterministic fixture app:

```bash
native/ComputerUseFixture/build_app.sh
python3 tests/run_background_computer_use.py
```

Run it only from an unlocked desktop session. See
`docs/computer-use-architecture.md` for measured results and release gates.

For a recorded live-model test that sends text through Realtime, executes tools,
and independently verifies command completion:

```bash
.venv/bin/python scripts/test_friday_e2e.py
```

Results are written under ignored `artifacts/e2e/` as JSONL events and a JSON
summary containing only content-free metadata. See `docs/e2e-testing.md`.

## Internal release build

```bash
export FRIDAY_CODESIGN_IDENTITY="Developer ID Application: …"
export FRIDAY_NOTARY_PROFILE="prosus-notary-profile"
scripts/build_macos_release.sh
```

The release builder packages and signs the host and helper, embeds required
privacy usage strings and third-party notices, submits for notarization, staples
the ticket, and runs Gatekeeper verification. Credentials remain in Keychain or
environment variables and are never committed.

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

MIT. See `THIRD_PARTY_NOTICES.md` for bundled dependency notices.
