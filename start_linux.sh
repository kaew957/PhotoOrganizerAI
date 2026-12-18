#!/usr/bin/env bash
# PhotoOrganizerAI — Linux Desktop & Headless Personal Web App Launcher
# Supports:
#   ./start_linux.sh                 -> Desktop mode (auto-opens browser if DISPLAY/WAYLAND_DISPLAY exists)
#   ./start_linux.sh --headless      -> Headless Personal Web App mode (binds 0.0.0.0 + prints Tailscale & LAN URLs)
#   ./start_linux.sh --port 8090     -> Custom port
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

HEADLESS="${HEADLESS:-0}"
PORT="${PORT:-8080}"
HOST=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --headless)
      HEADLESS=1
      shift
      ;;
    --port)
      PORT="${2:-8080}"
      shift 2
      ;;
    --host)
      HOST="${2:-0.0.0.0}"
      shift 2
      ;;
    -h|--help)
      echo "Usage: ./start_linux.sh [--headless] [--host 0.0.0.0] [--port 8080]"
      exit 0
      ;;
    *)
      shift
      ;;
  esac
done

# Auto-detect headless environment if no graphical session is present
if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
  HEADLESS=1
fi

if [[ -z "$HOST" ]]; then
  HOST="0.0.0.0"
fi

# Detect Python or standalone bundled binary
RUNNER=""
if [[ -x "$SCRIPT_DIR/PhotoOrganizerAI" ]]; then
  RUNNER="$SCRIPT_DIR/PhotoOrganizerAI"
elif [[ -x "$SCRIPT_DIR/PhotoOrganizerAI/PhotoOrganizerAI" ]]; then
  RUNNER="$SCRIPT_DIR/PhotoOrganizerAI/PhotoOrganizerAI"
else
  PYTHON_BIN="${PYTHON_BIN:-python3}"
  if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "ERROR: python3 is required. Install python3 and python3-venv first." >&2
    exit 1
  fi
  if [[ ! -d ".venv" ]]; then
    echo "Creating Python virtual environment (.venv)..."
    "$PYTHON_BIN" -m venv .venv
    .venv/bin/python -m pip install --upgrade pip
    if [[ -f "requirements_win64.txt" ]]; then
      .venv/bin/python -m pip install -r requirements_win64.txt
    elif [[ -f "requirements.txt" ]]; then
      .venv/bin/python -m pip install -r requirements.txt
    fi
  fi
  RUNNER=".venv/bin/python web_app.py"
fi

# Detect LAN IP & Tailscale IP for Personal Web App access
LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
TAILSCALE_IP=""
if command -v tailscale >/dev/null 2>&1; then
  TAILSCALE_IP="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
fi

echo "============================================================"
echo "  PhotoOrganizerAI — Linux Launcher"
if [[ "$HEADLESS" == "1" ]]; then
  echo "  Mode         : Headless Personal Web App Server"
else
  echo "  Mode         : Linux Desktop"
fi
echo "  Local URL    : http://127.0.0.1:${PORT}"
if [[ -n "$LAN_IP" ]]; then
  echo "  LAN URL      : http://${LAN_IP}:${PORT}"
fi
if [[ -n "$TAILSCALE_IP" ]]; then
  echo "  Tailscale URL: http://${TAILSCALE_IP}:${PORT}"
fi
echo "============================================================"

if [[ "$HEADLESS" != "1" ]] && command -v xdg-open >/dev/null 2>&1; then
  (sleep 1.5 && xdg-open "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true) &
fi

# shellcheck disable=SC2086
exec $RUNNER --host "$HOST" --port "$PORT"
