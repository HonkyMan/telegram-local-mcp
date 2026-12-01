#!/bin/sh
# Run on the target OS and architecture. Output is a self-contained executable.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
[ "$#" -eq 1 ] || { printf '%s\n' 'Usage: sh scripts/build_codex_runtime.sh OUTPUT_DIRECTORY' >&2; exit 2; }
mkdir -p -- "$1"
output=$(CDPATH= cd -- "$1" && pwd)
work=$(mktemp -d)
cd "$root"
set -- --noconfirm --onefile --name telegram-local --distpath "$output" --specpath "$work" \
  --workpath "$work/build" --collect-data telegram_local_mcp \
  --collect-submodules keyring.backends --copy-metadata keyring
if [ -n "${TELEGRAM_CODE_SIGN_IDENTITY:-}" ] && [ "$(uname -s)" = Darwin ]; then
  set -- "$@" --codesign-identity "$TELEGRAM_CODE_SIGN_IDENTITY"
fi
trap 'python3 -c "import shutil, sys; shutil.rmtree(sys.argv[1])" "$work"' EXIT
uv run --locked --no-dev --group bundle --managed-python \
  --python "${TELEGRAM_BUILD_PYTHON:-3.12}" pyinstaller \
  "$@" scripts/codex_frozen_entry.py
