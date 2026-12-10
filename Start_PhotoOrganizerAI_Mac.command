#!/usr/bin/env bash
# Double-click on macOS to launch PhotoOrganizerAI (Web App + iOS/iPad/Android Wi-Fi server)
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "Creating Python virtual environment on macOS..."
  python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install opencv-python Pillow ImageHash numpy scipy
fi

PORT=8080
echo "Starting PhotoOrganizerAI on http://127.0.0.1:${PORT} (LAN enabled for iPhone/iPad/Android)..."
(sleep 1.5 && open "http://127.0.0.1:${PORT}") &
exec .venv/bin/python web_app.py --host 0.0.0.0 --port "${PORT}"
