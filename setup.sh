#!/bin/bash
set -e

echo "Setting up Friday — voice + text macOS assistant"
echo ""

# Check Python 3.10+
python3 --version
python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("Friday requires Python 3.10 or newer.")
PY

# Check Homebrew + PortAudio (required by sounddevice/pyaudio)
if ! command -v brew &> /dev/null; then
    echo "Installing Homebrew..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
fi

echo "Installing PortAudio (required for audio)..."
brew install portaudio

# Create and activate venv
echo "Creating Python virtual environment..."
python3 -m venv .venv
source .venv/bin/activate

# Install all dependencies
echo "Installing Python dependencies..."
pip install --upgrade pip
pip install -r requirements.txt

echo ""
echo "Friday is ready. Run with:"
echo "   source .venv/bin/activate && python3 main.py"
echo ""
echo "⚠️  On first run, macOS will ask for:"
echo "   • Microphone access — required for voice input"
echo "   • Accessibility access — required for app/browser control"
echo "   • Screen Recording — required for screenshot capability"
echo "   Grant all three in System Settings > Privacy & Security."
