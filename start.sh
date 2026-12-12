#!/bin/bash
# Start the trading API and control center together.
# One command starts everything: backend + frontend.
# Press Ctrl+C to stop both.

set -e

ROOT="$(cd "$(dirname "$0")" && pwd)"
BACKEND_PID=""

cleanup() {
    echo ""
    echo "Stopping backend..."
    if [ -n "$BACKEND_PID" ] && kill -0 "$BACKEND_PID" 2>/dev/null; then
        kill "$BACKEND_PID" 2>/dev/null || true
        wait "$BACKEND_PID" 2>/dev/null || true
    fi
}

trap cleanup EXIT

echo "Starting trading API on http://localhost:8000 ..."
cd "$ROOT/trading-engine"
"$ROOT/venv/Scripts/python.exe" api.py &
BACKEND_PID=$!
cd "$ROOT"

# Serve the loading screen while /api/ready is still waiting for the backend.
echo "Starting control center on http://localhost:3000 ..."
cd "$ROOT/trading-bot-control-center"
npm run dev -- --strictPort
