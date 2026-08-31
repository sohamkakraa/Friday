# Production readiness

Friday is suitable for a managed Prosus AI internal pilot after it is built with
a real Developer ID identity, notarized, deployed through MDM, and connected to
an approved enterprise model tenant. Local development signatures are not a
production release.

## Supported product contract

- Text and explicitly enabled push-to-talk voice interaction.
- Generic local/web tools with a fail-closed safety specification for every
  exposed tool.
- One scoped approval for sensitive mutations; no permanent destructive
  auto-approval.
- Capability-probed AX background actions against one unambiguous app window;
  unsupported inactive AX trees fail closed.
- Pinned SkyLight driver available only for managed experiments; AX is the
  default background mutation lane.
- Supervised foreground fallback with a global focus/input lease.
- Immediate turn supersession: stale tool/audio/results are discarded.
- STOP invalidates prompts, cancels Computer Use, and terminates supervised
  process groups before returning.
- Content-free bounded telemetry and content-free E2E artifacts.
- Memory off by default; encrypted and blind-indexed when enabled.

## Explicit non-goals

- Friday does not unlock a locked Mac.
- Friday does not promise arbitrary background control for every application.
- Private SkyLight compatibility is not an Apple-supported API contract.
- Current SkyLight experiments did not preserve foreground focus on every run,
  so arbitrary same-desktop background input is not production-supported.
- Secure fields and Secure Event Input require user takeover.
- Unverified screenshot changes are never reported as completed actions.
- This build is not intended for Mac App Store distribution.

## Managed deployment requirements

1. Build `Friday.app` with `scripts/build_macos_release.sh` using a Prosus
   Developer ID Application identity and notarization profile.
2. Pin the host/helper Team ID with `FRIDAY_EXPECTED_TEAM_ID`.
3. Deploy Accessibility, Screen Recording, Microphone, and Apple Events policy
   through approved MDM/PPPC workflows where macOS permits it.
4. Configure an approved enterprise OpenAI tenant, model allowlist, retention
   policy, egress proxy, and incident-response owner.
5. Keep memory, automatic context injection, and background visual control off
   until the pilot owner explicitly enables each one.
6. Roll out to synthetic/test accounts, then a small dogfood cohort, with a
   fleet kill switch and signed rollback package.

## Release gates

- Hermetic test suite and critical lint pass.
- Swift helper/fixture release builds pass.
- Dependency audit reports no known vulnerabilities.
- Signed helper protocol, permission, AX, multi-window, background text/key,
  stale-coordinate, destructive-denial, and focus-local checks pass.
- Live Realtime conversation, tool call, scoped filesystem, and vague native-app
  fixture scenarios pass independent verification.
- Clean-machine install, notarization, TCC retention, MDM deployment, upgrade,
  rollback, certificate rotation, Electron/Chromium matrix, and multi-hour soak
  must pass in Prosus infrastructure before broad production rollout.

## Reliability objectives

- Zero unapproved sensitive/destructive/external effects.
- Zero stale results or duplicate effects after correction/reconnect.
- Zero wrong-window effects in the declared support matrix.
- STOP-to-child/helper quiescence p99 under one second.
- Crash-free sessions at least 99.9%.
- Every reported computer-use success has semantic or driver-confirmed evidence.
- Raw-content telemetry canary violations remain zero.
