#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="${FRIDAY_BUILD_PYTHON:-$ROOT/.venv/bin/python3}"
IDENTITY="${FRIDAY_CODESIGN_IDENTITY:-}"
NOTARY_PROFILE="${FRIDAY_NOTARY_PROFILE:-}"
ENTITLEMENTS="$ROOT/packaging/Friday.entitlements"
DIST="$ROOT/dist"
APP="$DIST/Friday.app"
HELPER="$ROOT/native/FridayComputerHelper/dist/FridayComputerHelper.app"

if [[ ! -x "$PYTHON" ]]; then
  print -u2 "Build Python not found: $PYTHON"
  exit 2
fi
if [[ -z "$IDENTITY" ]]; then
  print -u2 "Set FRIDAY_CODESIGN_IDENTITY to a Developer ID Application identity."
  exit 2
fi
if [[ "$IDENTITY" != *"Developer ID Application"* && "${FRIDAY_ALLOW_DEVELOPMENT_SIGNING:-0}" != "1" ]]; then
  print -u2 "Production releases require a Developer ID Application identity."
  exit 2
fi
if ! "$PYTHON" -m PyInstaller --version >/dev/null 2>&1; then
  print -u2 "Install requirements-dev.txt in the build environment first."
  exit 2
fi

export FRIDAY_CODESIGN_IDENTITY="$IDENTITY"
"$ROOT/native/FridayComputerHelper/build_signed.sh" >/dev/null

rm -rf "$ROOT/build" "$APP"
mkdir -p "$DIST"
"$PYTHON" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --name Friday \
  --osx-bundle-identifier ai.prosus.friday \
  --codesign-identity "$IDENTITY" \
  --osx-entitlements-file "$ENTITLEMENTS" \
  "$ROOT/main.py"

mkdir -p "$APP/Contents/Resources"
rm -rf "$APP/Contents/Resources/FridayComputerHelper.app"
ditto "$HELPER" "$APP/Contents/Resources/FridayComputerHelper.app"
mkdir -p "$APP/Contents/Resources/third_party"
ditto \
  "$ROOT/third_party/background-computer-use-LICENSE" \
  "$APP/Contents/Resources/third_party/background-computer-use-LICENSE"

PLIST="$APP/Contents/Info.plist"
VERSION="${FRIDAY_VERSION:-0.1.0}"
function set_plist_string() {
  local key="$1"
  local value="$2"
  /usr/libexec/PlistBuddy -c "Set :$key $value" "$PLIST" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Add :$key string $value" "$PLIST"
}
set_plist_string "CFBundleShortVersionString" "$VERSION"
set_plist_string "CFBundleVersion" "$VERSION"
set_plist_string "NSMicrophoneUsageDescription" "Friday uses the microphone only while you explicitly unmute or hold push-to-talk."
set_plist_string "NSScreenCaptureUsageDescription" "Friday captures a selected app window when you approve visual computer control."
set_plist_string "NSAppleEventsUsageDescription" "Friday controls approved applications to complete your requested actions."

codesign --force --options runtime --timestamp \
  --entitlements "$ENTITLEMENTS" \
  --sign "$IDENTITY" \
  "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

ARCHIVE="$DIST/Friday-notarization.zip"
rm -f "$ARCHIVE"
ditto -c -k --keepParent "$APP" "$ARCHIVE"

if [[ -n "$NOTARY_PROFILE" ]]; then
  xcrun notarytool submit "$ARCHIVE" \
    --keychain-profile "$NOTARY_PROFILE" \
    --wait
  xcrun stapler staple "$APP"
  xcrun stapler validate "$APP"
  spctl --assess --type execute --verbose=4 "$APP"
else
  print -u2 "FRIDAY_NOTARY_PROFILE is unset; built and signed but did not notarize."
fi

print "$APP"
