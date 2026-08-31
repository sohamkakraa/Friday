# Friday Native Product Contract

Status: accepted for the ground-up native rebuild  
Scope: one personal Mac, local wake word, hybrid background/foreground control

## Product promise

Friday turns a spoken intent into an independently verified Mac outcome. It is
not a chat window that exposes implementation tools. It owns activation,
clarification, authorization, execution, recovery, verification, learning, and
the final concise report.

## Interaction contract

- “Friday” activates a local wake-word path. Right Option is the fallback PTT.
- The voice session remains available while a task runs. A provider response or
  UI interaction never auto-mutes it.
- Speech during work is classified:
  - `stop` crosses a quiescence barrier before acknowledgement;
  - a correction amends the active task and invalidates stale actions;
  - a question is answered without cancelling the task.
- The runtime UI is a top-center capsule only. Settings, Activity, Memory,
  Privacy, and Diagnostics are native pages under the Friday application menu.
- Friday speaks only an acknowledgement when useful, one material
  clarification, the verified result, or a genuine blocker.

## Authorization contract

The user’s command authorizes the reversible effect it explicitly describes.
“Message Frank saying hey” authorizes one exact send after the intended Frank
and workspace are unambiguous. It does not require a redundant “Should I send?”
prompt.

An explicit confirmation is still required for:

- irreversible deletion or publication;
- credentials or protected data;
- payments and purchases;
- security or permission changes;
- an effect outside the command’s target, account, content, or quantity.

Every grant is scoped to a task, target, effect, constrained arguments, expiry,
and idempotency key. There is no global “approve everything” switch.

## Control contract

Friday chooses the least invasive route that can be independently verified:

1. Public structured APIs, browser DOM, or genuine scripting dictionaries.
2. macOS Accessibility semantics against a unique PID, window, and element.
3. Supervised foreground input after a two-second capsule countdown.
4. Private background input only for allowlisted Mac/app/action combinations.
5. A precise blocker when no verified route exists.

Full Keyboard Access is a supervised foreground aid. It does not grant
Accessibility permission or create independent background keyboard focus.
Friday verifies it during onboarding and never claims background capability
from FKA alone.

## Completion contract

Dispatch is not completion. A task succeeds only when an independent verifier
observes its exact postcondition on the same bound target.

Examples:

- a Slack send is read back from the exact workspace and DM;
- a file write is read back byte-for-byte;
- a calendar mutation is read back from the exact event;
- playback is read from player state;
- a foreground action is checked semantically after reacquiring its target.

A tool return code, posted event, changed screenshot, or changed AX tree is not
enough unless it directly proves the user’s goal.

## Privacy and learning contract

Friday stores encrypted local transcripts, screenshots, action traces,
corrections, app versions, and outcomes. It never stores raw microphone audio,
credentials, cookies, or authorization headers.

Repeated successful traces may become learned procedures:

- `candidate`: one verified observation;
- `tested`: repeated against current target fingerprints;
- `trusted`: eligible for replay with fresh binding and verification;
- `quarantined`: app/UI drift or one failed replay.

Learned procedures are planning hints, not new permissions. They never contain
raw screen coordinates or bypass policy and verification.

## Release contract

The native app cannot replace the legacy Python entry point until required
real-application journeys repeatedly meet all of these:

- zero wrong-target effects;
- zero duplicate effects after correction, reconnect, retry, or crash;
- zero effects after STOP acknowledgement;
- exact evidence for every claimed success;
- successful clean-machine onboarding, restart, multi-display, Spaces,
  fullscreen, Secure Input, permission-revocation, and sleep/wake tests.
