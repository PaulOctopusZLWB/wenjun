#!/usr/bin/env bash
# Start the WenJun (闻君) local web control panel (foreground).
#   ./scripts/start-web.sh                      # uses config/local.toml
#   ./scripts/start-web.sh /path/to/config.toml # use a custom config
# Open http://127.0.0.1:8765/app/  ·  Ctrl-C to stop.
set -euo pipefail
cd "$(dirname "$0")/.."
CONFIG="${1:-config/local.toml}"

if [ ! -f "$CONFIG" ]; then
  echo "Config file not found: $CONFIG"
  echo "Quick options:"
  echo "  1) Copy example config: cp config/local.example.toml config/local.toml"
  echo "  2) Or run offline demo: uv run wenjun demo"
  exit 1
fi

# Build the control panel if its bundle is missing, so the server has something to serve.
if [ ! -f web/dist/index.html ]; then
  echo "web/dist is missing; building the control panel first."
  if [ ! -d web/node_modules ]; then
    echo "Installing frontend dependencies: npm --prefix web install"
    npm --prefix web install || { echo "frontend dependency install failed"; exit 1; }
  fi
  echo "Building frontend: npm --prefix web run build"
  npm --prefix web run build || { echo "frontend build failed"; exit 1; }
fi

# Free the port if something is already bound (e.g. a previous run).
if lsof -nP -iTCP:8765 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port 8765 is in use — stopping the previous web server first."
  pkill -f "wenjun web" 2>/dev/null || pkill -f "pcn web" 2>/dev/null || true
  sleep 1
fi

echo "────────────────────────────────────────────────────────"
echo " 闻君 WenJun — Local Personal Context Node"
echo " License: PolyForm-Noncommercial-1.0.0 (Non-Commercial)"
echo " URL:     http://127.0.0.1:8765/app/"
echo " Config:  $CONFIG"
echo " Stop:    Ctrl-C"
echo "────────────────────────────────────────────────────────"
exec uv run wenjun web --config "$CONFIG" --host 127.0.0.1 --port 8765
