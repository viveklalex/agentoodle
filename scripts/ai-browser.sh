#!/usr/bin/env bash
# Launch Agentoodle's dedicated persistent Google Chrome Stable AI Browser (macOS/Linux).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
py="$root/.venv-desktop-host/bin/python"
[ -x "$py" ] || py="python3"
echo "Starting dedicated AI Browser (Google Chrome Stable, persistent profile)..."
PYTHONPATH="$root/src" exec "$py" -m agentoodle.ai_browser --launch
