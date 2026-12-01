#!/bin/sh
# Codex owns the plugin directory and stdio belongs to MCP.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
case "$(uname -s):$(uname -m)" in
  Darwin:arm64) target=macos-arm64 ;;
  Darwin:x86_64) target=macos-x64 ;;
  Linux:aarch64|Linux:arm64) target=linux-arm64 ;;
  Linux:x86_64) target=linux-x64 ;;
  *) printf '%s\n' 'Telegram Local has no runtime for this operating system and architecture.' >&2; exit 1 ;;
esac
runtime="$root/runtime/$target/telegram-local"
if [ ! -x "$runtime" ]; then
  printf 'Telegram Local has no executable for %s in this package. Use the public Codex marketplace or the ZIP for your platform.\n' "$target" >&2
  exit 1
fi
exec "$runtime" "$@"
