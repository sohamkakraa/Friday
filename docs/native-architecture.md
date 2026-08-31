# ADR: Native Friday Architecture

Date: 2026-07-24  
Status: accepted  
Decision owner: Friday native rebuild

## Context

The legacy Python/PyQt application distributes turn, microphone, cancellation,
approval, execution, tool, and UI state across independent threads, events,
booleans, and global stores. The Realtime reader can wait for tools, synchronous
workers cannot be reliably cancelled, and the UI can activate while a
foreground control lease expects another app to remain focused.

The resulting system can pass narrow unit and fixture tests while failing the
product-defining voice-to-Mac journey. The Slack failure on 2026-07-24 was
fail-closed—the foreground app changed before the first event was dispatched—
but exposed that Friday’s own approval surface and focus checks did not share
one lifecycle.

## Decision

Build Friday as a native macOS Swift application under `native/FridayApp`.
Retain the Python implementation as a frozen legacy reference until native
cutover gates pass.

The native package has these modules:

- `FridayApp`: AppKit lifecycle, capsule, menus, preferences, notifications,
  dependency construction, and the root coordinator.
- `FridayCore`: immutable state, IDs, turn and task coordination, policy,
  action graphs, cancellation, budgets, and typed outcomes.
- `FridayVoice`: AVAudioEngine, local wake word, Right Option PTT, explicit
  turn sealing, playback, and duplex interruption.
- `FridayRealtime`: one WebSocket reader actor and one writer actor; provider
  event normalization only.
- `FridayAutomation`: target binding, capability probes, structured/browser/AX
  control, supervised foreground control, ScreenCaptureKit, and verification.
- `FridayPersistence`: Keychain-backed encryption, history, retention, and
  learned procedures.
- `FridayAutomationHelper`: a crash-isolated boundary for explicitly
  allowlisted private SkyLight experiments.

## State and concurrency

`AppCoordinator` owns one immutable `AppSnapshot`. Services emit typed events
into a reducer. AppKit and SwiftUI render the snapshot and submit user intents;
they do not own mute, approval, execution, or status truth.

Every user utterance receives a `TurnID`. Every task, run, action, target,
observation, authorization, provider response, and idempotent effect receives
an immutable typed ID. Late events are rejected by identity association rather
than a mutable global generation.

All asynchronous work is a child of a task or application cancellation scope.
STOP performs this ordered barrier:

1. stop accepting effectful work;
2. invalidate authorization and pending commits;
3. cancel provider responses and planners;
4. cancel adapters and helper IPC;
5. terminate process groups;
6. stop playback/capture as required;
7. await quiescence;
8. acknowledge STOP and return ready.

The Realtime reader never waits for tools, approvals, persistence, or UI.

## Model separation

The voice model handles conversation, clarification, and structured creation or
amendment of a `TaskIntent`. It does not receive dozens of low-level Mac tools.

A task planner consumes a compact, generic capability catalog and emits typed
`ActionIntent` values. Low-level adapters never decide authorization and never
claim user-goal completion. A verifier evaluates exact postconditions.

Visual Computer Use is a bounded adapter with explicit time, action, token, and
cost budgets. It is not allowed to block the voice session.

## macOS control

`ControlBroker` chooses:

1. structured public API, DOM, or scripting;
2. AX semantics;
3. supervised foreground input;
4. allowlisted private background input.

All mutating actions use a fresh `TargetToken` containing bundle identifier,
PID, process start identity, window identifier/frame, element signature,
observation revision, and route capability. Authorization or foreground
activation invalidates earlier observations.

The capsule is non-activating and click-through while Friday holds shared input.
The broker yields before dispatch when physical user activity is detected.
Secure Input, lock screen, ambiguity, stale state, or unverifiable delivery
blocks the action.

FKA is verified during onboarding and may assist the foreground lane. It is not
treated as a background transport.

## UI

The capsule is the only persistent runtime surface. It displays one state line,
waveform/progress, STOP during active work, a two-second foreground countdown,
and compact excluded-risk confirmation when required.

There is no expandable execution sheet. The standard Friday application menu
opens native Settings, Activity, Memory, Privacy, and Diagnostics windows.

## Dependencies

- Use Apple frameworks for lifecycle, UI, audio, Accessibility, event taps,
  ScreenCaptureKit, CryptoKit, Security/Keychain, and WebSockets.
- Pin an Apache-2.0 local wake-word package/model after deterministic latency,
  false-accept, and false-reject tests on this Mac.
- Keep private SkyLight dependencies isolated, pinned, disabled by default,
  and covered by third-party notices.

## Consequences

Benefits:

- one native TCC identity and macOS lifecycle;
- deterministic state ownership and cancellation;
- responsive voice while tools run;
- native, unclipped UI and settings;
- reusable typed tests around product outcomes;
- no Python, PyQt, PortAudio, or cross-thread Qt bridge at cutover.

Costs:

- a full rebuild rather than incremental repair;
- native fixture and packaging work;
- FKA still cannot guarantee arbitrary app control;
- private background control remains version-sensitive and experimental;
- real-app test accounts are required before broad claims are allowed.

## Rejected alternatives

- Continue patching Python/PyQt: preserves the fragmented state and lifecycle.
- Treat FKA as the main control backend: it only navigates the active key
  window and does not solve background focus or target verification.
- Use background `CGEvent.postToPid` as a production route: posting is not
  delivery or effect verification.
- Add Slack- or app-specific tools: violates Friday’s generic capability model
  and does not generalize to the full Mac.
