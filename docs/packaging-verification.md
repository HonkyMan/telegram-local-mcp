# Packaging verification — 2026-11-17

Verified on macOS arm64 with Codex CLI 0.169.0 and uv 0.11.25. The installer
selected uv-managed CPython 3.12.13. This is a dated local verification, not a
claim of Linux, WSL, native Windows, real-account, or public-directory acceptance.

## Installation and upgrade

- Built the ZIP from the explicit source allowlist and extracted it into a
  temporary download directory, without carrying over a development `.venv`.
- Ran the real installer into a temporary prefix containing spaces. Used a
  separate temporary `CODEX_HOME`; the actual user's Codex registration was not
  changed. Account credentials were not read.
- `uv sync --frozen --no-dev --no-editable` installed the locked runtime packages
  and the application into the stable release's site-packages.
- Codex accepted the catalog, installed the plugin, and reported it as enabled.
  Running the installer a second time succeeded without changing the catalog
  location or creating another content release.
- Changed a source document and ran the installer again. It selected a new
  content-addressed release, retained the preceding release, updated `current`,
  and refreshed Codex's cached plugin files and entrypoint.

## Cached MCP startup

Renamed the extracted download directory after installation to verify that the
runtime did not depend on the original download location. Started the actual
cached `scripts/run.sh` using the MCP Python client, with these test controls:

- Socket connection, bind, and DNS operations were replaced with functions that
  fail and record any attempt.
- `uv`, `pip`, `pip3`, `npm`, and `npx` on `PATH` were replaced with scripts that
  fail and record any invocation.
- The credential backend was explicitly set to a failing test backend, and the
  application's private state directory was an empty temporary directory.

MCP initialization, `tools/list`, `telegram_status`, and an unauthenticated
`telegram_list_chats` call completed. The server reported `initialized: false`
and `credential_store: unavailable`; the read call returned
`credential_store_unavailable`. No guarded network operation or dependency
installer was invoked. The same cached startup check passed after the update.

The advertised tools were `telegram_status`, `telegram_list_chats`,
`telegram_find_chats`, `telegram_history`, `telegram_search`, `telegram_unread`,
`telegram_replies`, `telegram_prepare_reply`, `telegram_feedback`, and
`telegram_preferences`. Login, direct sending, and arbitrary execution tools
were absent from the MCP tool list.

The host copies regular `.venv` files into its plugin cache and drops symlinks.
The copied `telegram-local` entrypoint still works because its interpreter path
points at the retained stable release's `.venv`, and the installed application
imports from that environment's site-packages. The launcher therefore uses the
entrypoint rather than the cache's potentially absent Python symlink.

## Release checks

The subsequent installation trust review reproduced shared-prefix and writable
entrypoint execution, symlink-parent acceptance, and redirected `bin` writes.
Regression tests now show that the installer rejects those inputs before
running installed code or writing through the redirect. Installation paths are
checked through directory descriptors with no symlink following; the prefix is
private `0700`, and existing runtime ownership and permissions are checked.
A further interpreter-link regression covers a symlink followed by `..`, whose
kernel meaning differs from lexical normalization. Such targets are rejected.
Fresh real installation and repeat installation passed with these checks;
uv's newly generated lock is secured to `0600` before checking the complete
tree and executing the entrypoint.

The packaging unit tests cover deterministic archive bytes, omission of
credentials/session/build files, rejection of source symlinks, required
lockfiles, version agreement, staging safety, and repeated offline installer
execution through an uv test double. Shell syntax and focused Ruff checks also
passed. The test double checks frozen, production-only, noneditable installation
flags and path handling; it does not replace the real installation checks above.

No Telegram login, actual account history access, draft approval, message
sending, or operating-system scheduler operation was attempted during packaging
verification. Those require their own acceptance checks after user setup.
