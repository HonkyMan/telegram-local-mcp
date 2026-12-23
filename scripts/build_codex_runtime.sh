#!/bin/sh
# Run on the target OS and architecture. Output is a self-contained executable.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
[ "$#" -eq 1 ] || { printf '%s\n' 'Usage: sh scripts/build_codex_runtime.sh OUTPUT_DIRECTORY' >&2; exit 2; }
mkdir -p -- "$1"
output=$(CDPATH= cd -- "$1" && pwd)
cd "$root"
exec uv run --locked --no-dev --group bundle --managed-python \
  --python "${TELEGRAM_BUILD_PYTHON:-3.12}" python scripts/build_codex_runtime.py "$output"
