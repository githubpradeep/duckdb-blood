#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"

if [ ! -x "$HERE/.venv/bin/python" ] || [ ! -x "$ROOT/duckblood" ] || [ ! -f "$HERE/data/sales.csv" ]; then
  "$HERE/setup.sh"
fi

exec "$HERE/.venv/bin/python" "$HERE/run_demo.py" --duckblood "$ROOT/duckblood" "$@"
