#!/bin/bash
set -e
cd "$(dirname "$0")"

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "FFmpeg is required. Install it with: brew install ffmpeg"
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "Setting up Cutroom virtual environment..."
  python3 -m venv .venv
  .venv/bin/python -m pip install -q --upgrade pip
  .venv/bin/python -m pip install -q -r requirements.txt
fi

echo "Launching Cutroom (Apple VideoToolbox GPU enabled automatically)..."
exec .venv/bin/python desktop.py
