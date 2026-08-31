#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APPKIT="$ROOT/native/ComputerUseFixture/dist/ComputerUseFixture.app"
SWIFTUI="$ROOT/native/FridaySwiftUIFixture/dist/FridaySwiftUIFixture.app"
ELECTRON="$ROOT/native/FridayElectronFixture/dist/FridayElectronFixture-darwin-arm64/FridayElectronFixture.app"

killall ComputerUseFixture FridaySwiftUIFixture FridayElectronFixture 2>/dev/null || true

"$ROOT/native/ComputerUseFixture/build_app.sh" >/dev/null
"$ROOT/native/FridaySwiftUIFixture/build_app.sh" >/dev/null
if [[ ! -d "$ELECTRON" ]]; then
  npm --prefix "$ROOT/native/FridayElectronFixture" run build >/dev/null
fi
swift build --package-path "$ROOT/native/FridayApp" --product FridayNativeAcceptance
BIN_DIR="$(swift build --package-path "$ROOT/native/FridayApp" --show-bin-path)"
RUNNER="$BIN_DIR/FridayNativeAcceptance"

if [[ ! -x "$RUNNER" ]]; then
  print -u2 "Native acceptance runner was not built."
  exit 2
fi

"$RUNNER" \
  --foreground \
  --app-path "$APPKIT" \
  --app com.friday.computer-use-fixture \
  --window "Friday Computer Use Fixture" \
  --action "Increment Counter" \
  --expected "Counter: 1" \
  --app-arg "--single-window"

"$RUNNER" \
  --foreground \
  --app-path "$SWIFTUI" \
  --app ai.prosus.friday.swiftui-fixture \
  --window "Friday SwiftUI Fixture" \
  --action "" \
  --action-identifier "fixture.increment" \
  --expected "1"

env -u ELECTRON_RUN_AS_NODE \
  "$ELECTRON/Contents/MacOS/FridayElectronFixture" >/dev/null 2>&1 &
ELECTRON_PID=$!
trap 'kill "$ELECTRON_PID" 2>/dev/null || true' EXIT
sleep 2

"$RUNNER" \
  --attach \
  --foreground \
  --app-path "$ELECTRON" \
  --app ai.prosus.friday.electron-fixture \
  --window "Friday Electron Fixture" \
  --action "Send once" \
  --recipient "Frank Smith" \
  --message "hey" \
  --expected "Sent 1: hey to frank-smith"

kill "$ELECTRON_PID" 2>/dev/null || true
wait "$ELECTRON_PID" 2>/dev/null || true
trap - EXIT
