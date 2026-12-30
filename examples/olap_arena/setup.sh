#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"

ROWS="${ARENA_ROWS:-200000}"
FORCE=0
for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    --rows=*) ROWS="${arg#--rows=}" ;;
    -h|--help)
      echo "usage: ./setup.sh [--force] [--rows=N]"
      exit 0
      ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

if [ ! -x "$HERE/.venv/bin/python" ]; then
  echo "[setup] creating Python virtual environment..."
  python3 -m venv "$HERE/.venv"
fi

echo "[setup] installing DuckDB Python package..."
"$HERE/.venv/bin/python" -m pip install --quiet --upgrade pip
"$HERE/.venv/bin/python" -m pip install --quiet -r "$HERE/requirements.txt"

if [ ! -x "$ROOT/duckblood" ] || [ "$FORCE" = "1" ]; then
  echo "[setup] building duckblood..."
  if ! command -v blood >/dev/null 2>&1; then
    echo "error: Blood compiler 'blood' is required to build duckblood." >&2
    echo "Install Blood, then rerun this script." >&2
    exit 1
  fi
  (cd "$ROOT" && blood build)
fi

if [ "$FORCE" = "1" ] || [ ! -f "$HERE/data/sales.csv" ]; then
  echo "[setup] generating deterministic CSV dataset (rows=$ROWS)..."
  "$HERE/.venv/bin/python" "$HERE/generate_data.py" --rows "$ROWS" --out "$HERE/data"
fi

if [ "$FORCE" = "1" ]; then
  rm -rf "$HERE/out"
fi
mkdir -p "$HERE/out"

echo "[setup] ready. Run: $HERE/run_demo.sh"
