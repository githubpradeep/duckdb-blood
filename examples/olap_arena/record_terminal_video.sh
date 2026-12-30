#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"

if [ ! -x "$HERE/.venv/bin/python" ] || [ ! -x "$ROOT/duckblood" ] || [ ! -f "$HERE/data/sales.csv" ]; then
  "$HERE/setup.sh"
fi

if ! "$HERE/.venv/bin/python" -c "import playwright" >/dev/null 2>&1; then
  echo "[terminal-video] installing Playwright (optional video recorder dependency)..."
  "$HERE/.venv/bin/python" -m pip install --quiet -r "$HERE/requirements-video.txt"
fi

DUCKDB_CLI_BIN="${DUCKDB_CLI:-$HERE/.venv/bin/duckdb}"
if [ ! -x "$DUCKDB_CLI_BIN" ] && ! command -v duckdb >/dev/null 2>&1; then
  echo "[terminal-video] downloading DuckDB CLI v2.0.1..."
  OS="$(uname -s)"; ARCH="$(uname -m)"
  case "$OS-$ARCH" in
    Darwin-arm64) PLAT="osx-arm64" ;;
    Darwin-x86_64) PLAT="osx-amd64" ;;
    Linux-x86_64) PLAT="linux-amd64" ;;
    Linux-aarch64|Linux-arm64) PLAT="linux-arm64" ;;
    *) echo "error: unsupported platform $OS-$ARCH; set DUCKDB_CLI=/path/to/duckdb" >&2; exit 1 ;;
  esac
  URL="https://github.com/duckdb/duckdb/releases/download/v2.0.1/duckdb-cli-${PLAT}.tar.gz"
  TMP="$(mktemp -d)"
  curl -fsSL "$URL" -o "$TMP/duckdb.tar.gz"
  tar -xzf "$TMP/duckdb.tar.gz" -C "$TMP"
  cp "$TMP/duckdb" "$HERE/.venv/bin/duckdb"
  chmod +x "$HERE/.venv/bin/duckdb"
  rm -rf "$TMP"
  DUCKDB_CLI_BIN="$HERE/.venv/bin/duckdb"
fi
export DUCKDB_CLI="$DUCKDB_CLI_BIN"

"$HERE/.venv/bin/python" "$HERE/terminal_demo.py" --duckblood "$ROOT/duckblood"
exec "$HERE/.venv/bin/python" "$HERE/record_terminal_video.py" "$@"
