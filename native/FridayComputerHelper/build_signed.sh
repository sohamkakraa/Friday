#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP="$ROOT/dist/FridayComputerHelper.app"
IDENTITY="${FRIDAY_CODESIGN_IDENTITY:-}"

if [[ -z "$IDENTITY" ]]; then
  print -u2 "Set FRIDAY_CODESIGN_IDENTITY to a stable Apple Development or Developer ID identity."
  exit 2
fi

cd "$ROOT"
swift build -c release
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
cp "$ROOT/Info.plist" "$APP/Contents/Info.plist"
cp "$ROOT/.build/release/FridayComputerHelper" "$APP/Contents/MacOS/FridayComputerHelper"
codesign --force --options runtime --timestamp --sign "$IDENTITY" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"
print "$APP"
