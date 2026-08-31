# macOS Computer Use Architecture Decision

Date: 2026-07-23  
Status: production-hardened internal pilot; foreground remains the safe default

## Decision

Friday will use a structured-first, provider-neutral `ComputerSession` design:

1. Browser DOM or macOS Accessibility observation first.
2. Window screenshot vision only when structured observation is insufficient.
3. A local policy gate before every unapproved sensitive action.
4. One process-wide interaction lease for focus, pointer, keyboard, and app mutations.
5. Post-action observation and an explicit verified or unverified outcome.

The signed Swift helper provides stable TCC identity, window capture, and AX
semantics. It also links the MIT-licensed `BackgroundComputerUseKit` package
pinned to commit `52116acfe0f2f57174f5e0166881abe944cb6eeb`. That package uses
private SkyLight interfaces, so Friday isolates it in the helper and keeps it
disabled unless `FRIDAY_ENABLE_PRIVATE_BACKGROUND_DRIVER=1`.

## What the Codex comparison establishes

OpenAI's public documentation describes the product contract, not its private
implementation: a separately installed computer-use component, Screen Recording
and Accessibility permissions, per-app approvals, picture-in-picture monitoring,
background work on macOS, and immediate stop/takeover.

Friday copies that inspectability and permission model without claiming
implementation parity. Community clean-room implementations established that
reliable custom-surface background input needs target-only SkyLight event/focus
routing on top of AX and ScreenCaptureKit. For this internal tool, Friday accepts
that maintenance risk behind a pinned dependency and helper-process boundary. It
does not implement locked-computer authorization.

## Clean-room private-architecture hypotheses

The observable Codex behavior is consistent with a native coordinator that:

- maintains stable PID/window sessions rather than addressing the global desktop
- combines AX semantics with per-window ScreenCaptureKit frames
- performs AX actions whenever possible and uses target-process events for
  visual-only controls
- tracks virtual cursors separately from the user's physical cursor
- detects local user activity and yields the affected app/window lease
- serializes work within one app while allowing independent windows/apps to run
  concurrently
- uses an authorization plug-in only for its explicitly enabled locked-use mode

These remain hypotheses about OpenAI's private implementation. Friday's
background transport is a clean-room open-source implementation, not extracted
OpenAI code. See `THIRD_PARTY_NOTICES.md`.

## Implemented spike

The Python path now includes:

- Typed permissions, displays, observations, actions, results, and events.
- Public CoreGraphics display enumeration with point/pixel scale and global origin.
- Typed TCC preflight for Screen Recording, Accessibility, and event posting.
- Action validation, coordinate clamping, action return-code checks, and
  action-level progress events.
- A shared interaction lease in the tool executor.
- Runtime approval before acknowledging model safety checks.
- Pause, takeover, cancellation, and execution-sheet progress integration.

The Swift prototype is in `native/FridayComputerHelper` and exposes a private
parent-process JSON-lines protocol for:

- permission health
- display and window enumeration
- ScreenCaptureKit window capture
- AX actions addressed by PID and child path
- verified background text/key/pointer routes through the pinned driver
- native AX-tree snapshots with identifiers, frames, actions, and stable child paths
- AX value updates plus background double-click, scroll, drag, and key events

`friday.core.computer_session.NativeComputerSession` binds these primitives to a
stable PID/window target. It rejects ambiguous windows/elements, routes AX first,
uses the background driver's own screenshot coordinate contract for visual
actions, checks focus before/after each action, and requires semantic or
driver-confirmed verification.

`delegate_ui_task(..., mode="background")` uses this session and captures only
the target window. `mode="auto"` reads `FRIDAY_COMPUTER_USE_MODE`, which defaults
to `foreground` until the release gates below pass.

`build_signed.sh` packages the helper as a background `.app` and requires
`FRIDAY_CODESIGN_IDENTITY`. Keeping the identity outside source control avoids
hardcoded credentials and gives TCC a stable code-signing identity.

## Non-mutating benchmark

Twenty local iterations on this Mac measured:

- Python CoreGraphics display enumeration: median 0.647 ms, p95 1.103 ms.
- Python TCC permission snapshot: median 36.064 ms, p95 37.780 ms.
- Signed native helper health IPC: median 0.073 ms, p95 0.144 ms.
- Signed native helper display enumeration over IPC: median 0.539 ms, p95 3.463 ms.

These measurements validate that persistent stdio IPC overhead is negligible.
They do not establish background input reliability or capture accuracy; those
require an opt-in signed build with permissions and a controlled fixture app.

## Controlled validation

`native/ComputerUseFixture` is a deterministic AppKit application containing
standard AX controls, Unicode text input, scrolling, multiple windows, a
destructive-action sentinel, and a custom visual-only target.

Run the full opt-in harness while the desktop is unlocked:

```bash
native/ComputerUseFixture/build_app.sh
FRIDAY_CODESIGN_IDENTITY="Apple Development: …" \
  native/FridayComputerHelper/build_signed.sh
python3 tests/run_background_computer_use.py
```

The harness verifies:

- window-only capture and AX snapshot discovery
- background AX button presses and Unicode value updates
- preservation of the user's frontmost app
- opt-in background Unicode text and Tab navigation experiments
- stale coordinate rejection for visual-only clicks
- denial before a destructive sentinel action

The 23 July controlled runs passed all required checks:

- two displays were enumerated, including a secondary display with a negative origin
- driver-scoped capture returned an 890×768 model-facing frame
- background AX presses and Unicode AX values verified against fresh state
- the model-facing `read_ui_tree` used the native provider and returned 23 elements
- the model-facing `perform_ui_action` completed with independent state verification
- a second window in the same app remained independently addressable
- the destructive sentinel was denied before execution
- opt-in background text insertion and Tab focus navigation could be
  driver-verified, but repeated runs also produced nondeterministic foreground
  activation; this route therefore failed the production non-interference gate
- a live Realtime vague-prompt fixture run selected generic AX tools, incremented
  exactly once, verified the result, and preserved foreground focus

Repeated runs also showed that the fixture can stop exposing its AX window after
deactivation. Friday now records that as an unsupported background capability
and falls back; public AX is not assumed to be universally available in inactive
apps.

The public `CGEvent.postToPid` fallback remains unreliable. The private driver
can verify some text/key effects, but it did not preserve foreground focus in
every run, and a custom visual click was rejected when its state token became
stale. This evidence is why the private route is disabled by default. Friday
never retries stale coordinates or turns a screenshot change into success.

A separate locked-session run also verified that Friday detects `loginwindow`
and refuses to interact rather than attempting Codex-style automatic unlock.

## Release gates

Keep foreground control as the default. Promote a background route per app/state
class only after it passes:

- stable permission retention across rebuilds and restarts
- Retina and multi-display coordinate tests, including negative origins
- occluded-window capture accuracy
- AX and private-driver tests across AppKit, SwiftUI, Electron, Chromium, and
  custom-rendered apps
- user-interruption detection and immediate lease release
- cancellation during model/network waits
- explicit approval before external, destructive, credential, payment, or
  security-related effects
- privacy review ensuring screenshots and typed content are not logged by default

Private SkyLight compatibility and non-interference must be tested on every
supported macOS/app combination before managed enablement. If the pinned backend
fails, changes foreground focus, or cannot verify an action, Friday uses
foreground control or an isolated managed Mac; it never silently falls back to
an unverified background event.
