#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
CONFIGURATION="${FRIDAY_NATIVE_CONFIGURATION:-release}"
IDENTITY="${FRIDAY_CODESIGN_IDENTITY:--}"
DIST="$ROOT/dist"
APP="$DIST/Friday.app"
CONTENTS="$APP/Contents"
MACOS="$CONTENTS/MacOS"
RESOURCES="$CONTENTS/Resources"
HELPER="$ROOT/../FridayComputerHelper/dist/FridayComputerHelper.app"

swift build \
  --package-path "$ROOT" \
  --configuration "$CONFIGURATION" \
  --product FridayApp

BIN_DIR="$(swift build \
  --package-path "$ROOT" \
  --configuration "$CONFIGURATION" \
  --show-bin-path)"

rm -rf "$APP"
mkdir -p "$MACOS" "$RESOURCES"
cp "$BIN_DIR/FridayApp" "$MACOS/Friday"
cp "$ROOT/Info.plist" "$CONTENTS/Info.plist"
cp "$ROOT/../../THIRD_PARTY_NOTICES.md" "$RESOURCES/THIRD_PARTY_NOTICES.md"
if [[ -d "$HELPER" ]]; then
  cp -R "$HELPER" "$RESOURCES/FridayComputerHelper.app"
  codesign \
    --force \
    --options runtime \
    --timestamp=none \
    --sign "$IDENTITY" \
    "$RESOURCES/FridayComputerHelper.app"
fi

codesign \
  --force \
  --options runtime \
  --timestamp=none \
  --entitlements "$ROOT/Friday.entitlements" \
  --sign "$IDENTITY" \
  "$APP"

codesign --verify --deep --strict --verbose=2 "$APP"
print "$APP"
