# Friday End-to-End Capability Testing

## Native rebuild

Run native unit, state-machine, transport, policy, persistence, cancellation,
and capability tests:

```bash
swift test --package-path native/FridayApp
```

Run the live AppKit, SwiftUI, and Electron fixture journeys from an unlocked
desktop after granting Accessibility to the acceptance runner:

```bash
scripts/test_friday_native_e2e.sh
```

The fixture suite executes real macOS AX actions and independently reads the
postcondition from a fresh target observation. Its Electron journey models the
failed Slack use case:

1. uniquely select `Frank Smith`;
2. focus the message editor semantically;
3. use supervised foreground virtual-keyboard input when AX value assignment
   does not trigger the Electron editor;
4. press `Send once`;
5. verify exactly one receipt containing the exact recipient and `hey`;
6. assert that command-scoped authorization caused no redundant prompt.

The test fails if any target is ambiguous, stale, missing, unverified, or if the
final business receipt differs. AppKit and SwiftUI fixtures separately prove
semantic AX dispatch and readback across native frameworks.

Build the ad-hoc signed native app:

```bash
FRIDAY_NATIVE_CONFIGURATION=debug native/FridayApp/build_app.sh
```

The native tests deliberately retain no raw audio. Encrypted-history tests place
a plaintext canary in a record, read it back through the store, and assert the
canary does not occur in the SQLite file.

Run the physical local wake-word and Right Option event-tap probes:

```bash
swift run --package-path native/FridayApp FridayVoiceProbe --synthetic
swift run --package-path native/FridayApp FridayVoiceProbe --ptt-synthetic
```

The first probe loads the pinned on-device model, plays “Friday” through the
real audio path, and requires one wake-word activation followed by one
silence-sealed turn. The second posts the actual Right Option modifier events
through the macOS session event tap and requires one PTT activation and one
release-sealed turn. Neither probe prints or stores audio.

## Legacy Python reference

The commands below exercise the quarantined Python/PyQt implementation. They
remain useful as regression references until native cutover, but they are not
release evidence for the native product.

Run the hermetic suite first:

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest \
  -m "not live and not macos_integration"
```

Then run the safe live-provider suite:

```bash
.venv/bin/python scripts/test_friday_e2e.py
```

Run the opt-in physical voice loop on a quiet Mac:

```bash
.venv/bin/python scripts/test_friday_voice_e2e.py
```

This launches a temporary `gpt-realtime-2` profile, plays synthetic commands
through macOS `say`, captures them through the real microphone, validates the
Realtime response/tool logs, and saves screenshots taken by the actual Qt UI.
The current cases verify direct conversation and `get_current_datetime`.

The runner uses the same Realtime WebSocket, tool schemas, `ToolExecutor`,
approval controller, native helper, and AX paths as the desktop app. It currently
checks:

- conversation response without tools
- Realtime function calling and observed date response
- scoped file write, read-back, and exact disk-content verification
- native AX-tree observation, model-selected AX action, fixture state change,
  and foreground-focus preservation
- stale-turn rejection, STOP/process cancellation, reconnect without duplicate
  effects, privacy canaries, encrypted/blind-indexed memory, and UI prompt cleanup

Run selected cases:

```bash
.venv/bin/python scripts/test_friday_e2e.py \
  --cases conversation,datetime,filesystem,fixture \
  --timeout 90
```

Each run writes an ignored directory under `artifacts/e2e/<run-id>/`:

- `events.jsonl` records event names, tool names, argument keys, sizes, timing,
  approvals, usage, errors, and verification without task content.
- `summary.json` records model names, content lengths, tool names/argument keys,
  independent completion evidence, timing, and pass/fail status.
- `scratch/` contains only files created for that run.

Prompts, transcripts, commands, arguments, results, credentials, URLs, paths,
authorization headers, and audio bytes are not persisted. The process exits
nonzero when an independent verifier fails. Completion tokens must appear as
successful terminal output, so saying “I cannot assert TOKEN” does not pass.

The fixture case requires the locally built helper and fixture:

```bash
native/ComputerUseFixture/build_app.sh
FRIDAY_CODESIGN_IDENTITY="Apple Development: …" \
  native/FridayComputerHelper/build_signed.sh
```

The fixture is terminated after the run. Every required background action checks
focus before/after locally; whole-session foreground changes are informational
because the user may switch apps while the harness runs.

`tests/acceptance_scenarios.json` captures representative vague requests learned
from prior Friday usage. It covers preference resolution, ambiguous messages and
events, meeting capture, background/foreground routing, correction, STOP,
duplicate windows, Secure Input, reconnect, and disabled memory without adding
task-specific tools.
