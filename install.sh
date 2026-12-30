#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
PREFIX="${PREFIX:-$HOME/.local/bin}"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --prefix)
      if [ "$#" -lt 2 ]; then
        echo "error: --prefix requires a directory" >&2
        exit 2
      fi
      PREFIX="$2"
      shift 2
      ;;
    --prefix=*)
      PREFIX="${1#--prefix=}"
      shift
      ;;
    -h|--help)
      echo "usage: ./install.sh [--prefix DIR]"
      echo "Builds duckblood with the Blood compiler and installs the binary."
      echo "Default prefix: \$HOME/.local/bin (or \$PREFIX)"
      exit 0
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if ! command -v blood >/dev/null 2>&1; then
  echo "error: Blood compiler 'blood' was not found on PATH." >&2
  echo "Install the Blood toolchain, then rerun ./install.sh." >&2
  exit 1
fi

echo "[install] building duckblood..."
(cd "$ROOT" && blood build)

mkdir -p "$PREFIX"
install -m 0755 "$ROOT/duckblood" "$PREFIX/duckblood"

echo "[install] installed duckblood -> $PREFIX/duckblood"
case ":$PATH:" in
  *":$PREFIX:"*) ;;
  *)
    echo "[install] note: $PREFIX is not on PATH. Add it with:"
    echo "          export PATH=\"$PREFIX:\$PATH\""
    ;;
esac
