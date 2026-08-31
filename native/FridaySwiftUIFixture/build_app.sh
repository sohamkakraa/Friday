#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
CONFIGURATION="${FRIDAY_FIXTURE_CONFIGURATION:-debug}"
DIST="$ROOT/dist"
APP="$DIST/FridaySwiftUIFixture.app"

swift build --package-path "$ROOT" --configuration "$CONFIGURATION"
BIN_DIR="$(swift build --package-path "$ROOT" --configuration "$CONFIGURATION" --show-bin-path)"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
cp "$BIN_DIR/FridaySwiftUIFixture" "$APP/Contents/MacOS/FridaySwiftUIFixture"
cp "$ROOT/Info.plist" "$APP/Contents/Info.plist"
codesign --force --sign - "$APP"
print "$APP"
