#!/usr/bin/env bash
# Agentoodle desktop host helper (macOS/Linux). Run it in your logged-in desktop session when Agentoodle runs in Docker:
# it installs the CUA Driver here when you switch CUA on in MCP & tools, and lets the containers use this desktop.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
token="$(grep -E '^\s*DESKTOP_HOST_TOKEN\s*=' "$root/.env" | head -1 | cut -d= -f2- | tr -d '[:space:]')"
[ -n "$token" ] || { echo "Add DESKTOP_HOST_TOKEN and DESKTOP_HOST_URL to .env first" >&2; exit 1; }
port="$(grep -E '^\s*DESKTOP_HOST_PORT\s*=' "$root/.env" | head -1 | cut -d= -f2- | tr -d '[:space:]')"
venv="$root/.venv-desktop-host"
if [ ! -x "$venv/bin/python" ]; then
  python3 -m venv "$venv"
  "$venv/bin/python" -m pip install --quiet --upgrade pip
fi
"$venv/bin/python" -m pip install --quiet --disable-pip-version-check 'mcp>=1.12,<2.0' starlette 'uvicorn>=0.30,<1.0' anyio pypdf 'openpyxl>=3.1,<4.0' pillow 'playwright>=1.48,<2.0'
echo "Desktop host helper on port ${port:-8765}. Keep this terminal open."
DESKTOP_HOST_TOKEN="$token" PYTHONPATH="$root/src" exec "$venv/bin/python" -m agentoodle.desktop_host --port "${port:-8765}"
