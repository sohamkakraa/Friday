#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP="$ROOT/dist/ComputerUseFixture.app"

cd "$ROOT"
swift build -c release
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
cp "$ROOT/Info.plist" "$APP/Contents/Info.plist"
cp "$ROOT/.build/release/ComputerUseFixture" "$APP/Contents/MacOS/ComputerUseFixture"
codesign --force --sign - "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"
print "$APP"
