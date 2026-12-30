#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"

if [ ! -x "$HERE/.venv/bin/python" ]; then
  "$HERE/setup.sh"
fi
if ! "$HERE/.venv/bin/python" -c "import playwright" >/dev/null 2>&1; then
  echo "[video] installing Playwright (optional video recorder dependency)..."
  "$HERE/.venv/bin/python" -m pip install --quiet -r "$HERE/requirements-video.txt"
fi

exec "$HERE/.venv/bin/python" "$HERE/record_video.py" "$@"
