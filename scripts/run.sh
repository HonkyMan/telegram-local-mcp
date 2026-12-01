#!/bin/sh
# Keep stdout clean: it belongs exclusively to the MCP transport.
set -eu
plugin_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ ! -x "$plugin_root/.venv/bin/telegram-local" ]; then
  printf '%s\n' 'Telegram Local is not installed. Run: sh /path/to/telegram-local-mcp/scripts/install.sh' >&2
  exit 1
fi
if [ "$#" -eq 0 ]; then
  set -- serve
fi
exec "$plugin_root/.venv/bin/telegram-local" "$@"
