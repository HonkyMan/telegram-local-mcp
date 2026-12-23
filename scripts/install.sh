#!/bin/sh
# Install only reviewed source files. Runtime credentials live elsewhere.
set -eu
umask 077

source_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
install_base=${XDG_DATA_HOME:-"$HOME/.local/share"}/telegram-local-mcp
register=1
while [ "$#" -gt 0 ]; do
  case "$1" in
    --prefix)
      [ "$#" -ge 2 ] || { printf '%s\n' '--prefix requires a directory' >&2; exit 2; }
      install_base=$2
      shift 2
      ;;
    --no-register) register=0; shift ;;
    -h|--help)
      printf '%s\n' 'Usage: sh scripts/install.sh [--prefix DIRECTORY] [--no-register]'
      printf '%s\n' 'Requires uv; installs Python 3.12 and locked dependencies. Registers with Codex unless --no-register.'
      exit 0
      ;;
    *) printf 'Unknown argument: %s\n' "$1" >&2; exit 2 ;;
  esac
done

case "$(uname -s)" in
  Darwin|Linux) ;;
  *) printf '%s\n' 'This source installer requires macOS, Linux, or WSL. For Windows use the native Codex package.' >&2; exit 1 ;;
esac
command -v uv >/dev/null 2>&1 || {
  printf '%s\n' 'Install uv first: https://docs.astral.sh/uv/getting-started/installation/' >&2
  exit 1
}
if [ "$register" -eq 1 ]; then
  command -v codex >/dev/null 2>&1 && codex plugin add --help >/dev/null 2>&1 || {
    printf '%s\n' 'A Codex CLI with `plugin add` support is required. Update Codex or use --no-register.' >&2
    exit 1
  }
fi

# Python downloads and dependency installation happen here, never at MCP startup.
uv python install 3.12
runtime_python=$(uv python find --system --managed-python 3.12)
release_id=$("$runtime_python" "$source_root/scripts/package_release.py" --release-id)
install_base=$("$runtime_python" "$source_root/scripts/package_release.py" --prepare-install-root "$install_base")
release_root=$install_base/releases/$release_id
if [ -L "$release_root" ]; then
  printf 'Refusing symlink release directory: %s\n' "$release_root" >&2
  exit 1
fi
if [ ! -e "$release_root" ]; then
  "$runtime_python" "$source_root/scripts/package_release.py" --stage "$release_root"
fi
"$runtime_python" "$source_root/scripts/package_release.py" --check-install-root "$install_base" >/dev/null
UV_PROJECT_ENVIRONMENT="$release_root/.venv" uv sync --project "$release_root" \
  --frozen --no-dev --no-editable --python "$runtime_python"
"$runtime_python" "$source_root/scripts/package_release.py" --secure-uv-lock "$release_root"
"$runtime_python" "$source_root/scripts/package_release.py" --check-install-root "$install_base" >/dev/null
"$release_root/.venv/bin/telegram-local" --help >/dev/null

# A stable marketplace root lets an upgrade select a new immutable source release.
# Do not write the user's personal catalog or hand-edit Codex configuration.
"$runtime_python" - "$install_base" "$release_id" <<'PY'
import json
import os
from pathlib import Path
import sys

base = Path(sys.argv[1])
release_id = sys.argv[2]
catalog = {
    "name": "telegram-local-mcp",
    "interface": {"displayName": "Telegram Local MCP"},
    "plugins": [{
        "name": "telegram-local-mcp",
        "source": {"source": "local", "path": f"./releases/{release_id}"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        "category": "Productivity",
    }],
}
target = base / ".agents/plugins/marketplace.json"
temporary = target.with_suffix(".json.tmp")
temporary.write_text(json.dumps(catalog, indent=2) + "\n")
os.replace(temporary, target)

current = base / "current"
if current.exists() and not current.is_symlink():
    raise SystemExit(f"Refusing to replace non-symlink path: {current}")
temporary_link = base / f".current-{os.getpid()}"
temporary_link.symlink_to(f"releases/{release_id}")
os.replace(temporary_link, current)
PY
cat > "$install_base/bin/telegram-local" <<'SH'
#!/bin/sh
set -eu
install_base=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
exec "$install_base/current/.venv/bin/telegram-local" "$@"
SH
chmod 755 "$install_base/bin/telegram-local" "$release_root/scripts/run.sh" "$release_root/scripts/install.sh"

if [ "$register" -eq 1 ]; then
  # Resolving from the installed catalog avoids a source checkout's repo catalog.
  (
    cd "$install_base"
    codex plugin marketplace add "$install_base"
    codex plugin add telegram-local-mcp@telegram-local-mcp
  )
fi
printf '\nInstalled Telegram Local: %s\n' "$install_base/bin/telegram-local"
printf '%s\n' 'Next: run that command with --help, complete Telegram account setup, and open a new Codex chat.'
