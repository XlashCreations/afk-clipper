#!/bin/bash
# One-time setup on a Mac. Double-click it (right-click > Open the first time).
cd "$(dirname "$0")"
echo "Setting up LinkedIn Clipper..."
if ! command -v python3 >/dev/null || ! command -v ffmpeg >/dev/null; then
  if ! command -v brew >/dev/null; then
    echo "Installing Homebrew (the standard free installer for Mac tools). It asks for your Mac password."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || exit 1
    eval "$(/opt/homebrew/bin/brew shellenv 2>/dev/null || /usr/local/bin/brew shellenv)"
  fi
  brew install python@3.12 ffmpeg || exit 1
fi
PY=python3
command -v python3.12 >/dev/null && PY=python3.12
[ -d .venv ] || "$PY" -m venv .venv || exit 1
.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/python -m pip install -r requirements.txt -q || exit 1
[ -f config.toml ] || cp config.example.toml config.toml
chmod +x clip
echo
.venv/bin/python -m bizclip check
echo
echo "Done. Open config.toml to add your name and colors, then ask Claude: \"run the LinkedIn clipper\"."
