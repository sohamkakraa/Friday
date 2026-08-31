#!/bin/bash
set -euo pipefail

echo "Setting up Friday — voice + text macOS assistant"
echo ""

# The internal build is validated on Python 3.11.
python3 --version
python3 - <<'PY'
import sys
if sys.version_info[:2] != (3, 11):
    raise SystemExit("Friday currently requires Python 3.11.x.")
PY

# Never execute a remote package-manager installer from this project script.
if ! command -v brew &> /dev/null; then
    echo "Homebrew is required. Install it through the approved Prosus software channel."
    exit 2
fi

echo "Installing PortAudio (required for audio)..."
brew list portaudio >/dev/null 2>&1 || brew install portaudio

# Create and activate venv
echo "Creating Python virtual environment..."
python3 -m venv .venv
source .venv/bin/activate

# Install all dependencies
echo "Installing Python dependencies..."
python -m pip install --upgrade pip
python -m pip install --require-hashes -r requirements.lock

if [[ -n "${FRIDAY_CODESIGN_IDENTITY:-}" ]]; then
    native/FridayComputerHelper/build_signed.sh >/dev/null
else
    echo "Skipping signed helper build; set FRIDAY_CODESIGN_IDENTITY to enable computer control."
fi

echo ""
echo "Friday is ready. Run with:"
echo "   source .venv/bin/activate && python3 main.py"
echo ""
echo "On first run, macOS will ask for:"
echo "   • Microphone access — required for voice input"
echo "   • Accessibility access — required for app/browser control"
echo "   • Screen Recording — required for screenshot capability"
echo "   Grant all three in System Settings > Privacy & Security."
echo "   Friday starts muted; explicitly unmute or use push-to-talk."
