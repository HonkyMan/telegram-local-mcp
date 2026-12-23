#!/bin/sh
# Run on the target OS and architecture. Output is a self-contained executable.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
[ "$#" -eq 1 ] || { printf '%s\n' 'Usage: sh scripts/build_codex_runtime.sh OUTPUT_DIRECTORY' >&2; exit 2; }
mkdir -p -- "$1"
output=$(CDPATH= cd -- "$1" && pwd)
work=$(mktemp -d)
trap 'python3 -c "import shutil, sys; shutil.rmtree(sys.argv[1])" "$work"' EXIT
cd "$root"
set -- --noconfirm --onefile --name telegram-local --distpath "$output" --specpath "$work" \
  --workpath "$work/build" \
  --collect-submodules keyring.backends --copy-metadata keyring
# Never collect an editable installation's private files recursively.
uv run --no-project --managed-python --python "${TELEGRAM_BUILD_PYTHON:-3.12}" \
  python scripts/package_release.py --release-id >/dev/null
for asset in index.html setup.css setup.js; do
  set -- "$@" --add-data "$root/src/telegram_local_mcp/setup_view/$asset:telegram_local_mcp/setup_view"
done
if [ -n "${TELEGRAM_CODE_SIGN_IDENTITY:-}" ] && [ "$(uname -s)" = Darwin ]; then
  set -- "$@" --codesign-identity "$TELEGRAM_CODE_SIGN_IDENTITY"
fi
uv run --locked --no-dev --group bundle --managed-python \
  --python "${TELEGRAM_BUILD_PYTHON:-3.12}" pyinstaller \
  "$@" scripts/codex_frozen_entry.py
