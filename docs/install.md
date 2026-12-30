# Install Local Telegram Connector

Telegram Local is a local, stdio MCP plugin for Codex. Each user supplies their
own Telegram API application credentials in a local browser once. Users can
connect several accounts and choose the active profile.

## Install from the public marketplace in Codex

1. Open **Plugins → Add marketplace** and paste `https://github.com/HonkyMan/glimake-marketplace.git`.
2. Open **Glimake Marketplace** and install **Local Telegram Connector**. If the catalog is already connected, refresh it with `codex plugin marketplace upgrade glimake-marketplace`.
3. Run the setup action on the plugin card or ask to **set up Telegram Local** in a new local Codex chat. The browser wizard prompts for your Telegram API ID and hash from [my.telegram.org](https://my.telegram.org/apps), then guides you through QR or phone sign-in.

The equivalent commands are:

```sh
codex plugin marketplace add https://github.com/HonkyMan/glimake-marketplace.git
codex plugin add telegram-local-mcp@glimake-marketplace
```

The same Glimake entry serves Windows 11, macOS and Linux on ARM64 and x64.
Windows support starts with **0.4.0**. If the plugin is already installed
from this marketplace, restart Codex, open a new chat and check the version
with `telegram_status`. If a download failed, refresh the marketplace and
repeat `codex plugin add telegram-local-mcp@glimake-marketplace`.
The local executable includes Python and dependencies. Linux still needs
an unlocked Secret Service and session D-Bus for login.
Use a local Codex session and choose one enabled Telegram installation if you are
migrating from another distribution. Both installations use the same local
profile store. The `local_cli` field in
`telegram_status` points to the native binary of the active installation. Use that
path in your own terminal for operations such as `approve <draft_id>`.

### Status and credential checks

From 0.4.1, `telegram_status` and `telegram-local status` read the local registry
without opening the OS store. With `credential_check: not_checked`, `initialized`
indicates an active registration. It is `false` when no profile is selected and
`null` if there is no registry. A fresh install and a legacy session can both lack one.

To confirm stored credentials, use `telegram_status(verify_credentials=true)` or
`telegram-local status --verify-credentials`. The OS may prompt for access.
`available` means the selected record was read and validated. `missing` means
there is no selected session. Neither check verifies network access or Telegram
authorization. For `busy`, let the current request finish. For `timeout`,
`credential_store_timeout` or `unavailable`, check the OS prompt and unlock the
store before retrying. Keep the existing profile and session.

### Windows 11

Run Codex locally as your regular Windows user. No WSL, Bash, Python, uv
or separate setup script is required by the bundled MCP. The shared package
uses a small x64 launcher. On Windows on Arm that launcher runs under x64
emulation and starts the native ARM64 server. The standalone ARM64 ZIP
launches that server directly. The Windows executables in 0.5.0 are unsigned.

Use the local browser wizard for setup. If the browser cannot open, run
the following in your own PowerShell window. Replace the sample path with
`local_cli` from `telegram_status`, including the final `telegram-local.exe`.
Write any apostrophe in the path twice inside single quotes.

```powershell
$telegram = 'C:\My Plugins\runtime\windows-x64\telegram-local.exe'
& $telegram status
& $telegram login --qr
& $telegram profiles
```

For approval, review the recipient and exact text in your own terminal
using `& $telegram approve 'DRAFT_ID'` with the actual draft ID. Only the
user may enter the confirmation. Redirected input or output is rejected
for login and approval. Use `& $telegram maintenance` for local maintenance.
Get the current path again after updating the plugin.

Windows Credential Manager must be available to the signed-in user. Services
and noninteractive sessions may lack a credential set. Keep state in the
default private folder `%LOCALAPPDATA%\telegram-local-mcp` on a local disk.
Network paths, links, redirected directories and shared state can fail the
access checks. Do not copy the registry or credentials between OS accounts,
weaken the ACL or switch to a plaintext keyring. If Windows policy blocks
the executable, ask the administrator to verify the build and publisher.

### Install from a downloaded ZIP or chat

Use the matching platform ZIP and its SHA-256 file from the same
[release](https://github.com/HonkyMan/telegram-local-mcp/releases) or build.
For Windows select `windows-x64` or `windows-arm64` according to the system
type in Windows Settings → System → About. Compare the output of
`Get-FileHash -Algorithm SHA256 .\telegram-local-mcp-codex-0.5.0-windows-arm64.zip`
with the matching `.zip.sha256` file, substituting the actual file name.
Where the workspace permits archive uploads with custom MCP, select the ZIP in
**Plugins → Upload plugin archive**. A personal archive upload creates a
separate plugin record. Add the Git marketplace to subscribe to catalog updates.

If the desktop upload control is unavailable, eligible workspace owners and
administrators can also upload the ZIP in ChatGPT on the web through
**Admin console → Plugins → Add → Upload plugin**. In the desktop app, select
the same workspace and install the uploaded plugin. Run it in a local Codex
session. A managed workspace may require both
**Upload plugins** and **Upload plugins with custom MCP servers** permissions.
[Plugin ZIP upload in ChatGPT](https://help.openai.com/en/articles/20001256-plugins-in-chatgpt)

## Attachment support

From 0.5.0, use `telegram_cache_status` to check local storage without contacting
Telegram or the credential store. The bundled `check-attachments` command runs
an offline diagnostic using synthetic data. See [attachment modes, storage and
consent](attachments.md). Clearing a profile's cache before removing the plugin
also removes previously downloaded attachments. Release original files first.
Existing logins remain in the OS credential store.

## Source installer fallback

### Requirements and supported environments

- macOS or Linux, a POSIX shell, and [uv](https://docs.astral.sh/uv/getting-started/installation/).
- A Codex CLI that supports `codex plugin add`; installation was checked against
  Codex CLI **0.179.0**. Update an older CLI if that command is unavailable.
- Internet access during installation to obtain Python 3.12 and the exact
  dependencies in `uv.lock`. Telegram access requires a network connection.
- An unlocked macOS Keychain or a Linux desktop with a running Secret Service
  provider and a session D-Bus connection. WSL requires its own Secret Service
  setup before Telegram account login can work.

The installer uses uv-managed Python 3.12 and does not depend on the operating
system's default Python. No dependency installer runs when Codex starts the MCP
server. The shell installer runs on macOS and Linux. WSL can use the Linux
installation path with Codex and Telegram Local inside the same WSL environment.
It requires local execution and access to the browser running on your machine.

### Install a source release

Download the source ZIP and its matching `.sha256` file from [GitHub Releases](https://github.com/HonkyMan/telegram-local-mcp/releases). Verify the download,
extract it, and run the included installer.

```sh
# macOS. On Linux, use sha256sum -c with the same checksum file.
shasum -a 256 -c telegram-local-mcp-0.5.0.zip.sha256
unzip telegram-local-mcp-0.5.0.zip
cd telegram-local-mcp-0.5.0
sh scripts/install.sh
```

The script does the following:

1. Selects only the release allowlist, skipping checkout state, environments,
   credentials, Telegram sessions, caches, and build outputs.
2. Installs the source into
   `${XDG_DATA_HOME:-$HOME/.local/share}/telegram-local-mcp/releases/<version>-<hash>`.
3. Creates that release's `.venv` with
   `uv sync --frozen --no-dev --no-editable` using Python 3.12.
4. Writes a local catalog under the stable installation directory, then runs
   `codex plugin marketplace add <installation-directory>` and
   `codex plugin add telegram-local-mcp@telegram-local-mcp`.
5. Creates a stable command at
   `${XDG_DATA_HOME:-$HOME/.local/share}/telegram-local-mcp/bin/telegram-local`.

Use the printed command path for account setup. Add that `bin` directory to
your shell's `PATH` if you want to type `telegram-local` directly. For example,
with the default installation directory:

```sh
export PATH="$HOME/.local/share/telegram-local-mcp/bin:$PATH"
telegram-local --help
```

Open a new Codex chat and ask it to **set up Telegram Local**.
In another local MCP client, use its Telegram setup tool or run
`telegram-local setup` to open the setup page in your browser. Enter your API ID
and API hash from [my.telegram.org](https://my.telegram.org/apps) and sign in.
For QR login, open Settings → Devices → Link Desktop Device in Telegram on
your phone. Enter any requested 2FA password on the local setup page.

Ask Codex to **add a Telegram profile** or **switch my Telegram profile** to
open the appropriate local page. The equivalent commands are
`telegram-local profile-add --browser` and
`telegram-local profile-switch --browser`. To list profiles in your terminal,
run `telegram-local profiles`.

For terminal sign-in, run `telegram-local login --qr` or `telegram-local login`
in your own terminal. To add another account using the same API application,
run `telegram-local profile-add NAME --qr`. Switch profiles with
`telegram-local profile-switch NAME`. Keep login information and QR screens
between Telegram and your local setup session.

For a different installation directory, run
`sh scripts/install.sh --prefix /absolute/path/telegram-local-mcp`. Choose a
stable directory that you will retain. A Codex marketplace with the same name
can only have one configured source; if deliberately moving an existing
installation, first remove its catalog registration with
`codex plugin marketplace remove telegram-local-mcp` and run the installer at
the new location. Removing a catalog does not erase your account data.

The installation root must be owned by your user and have mode `0700`.
The installer creates missing directories privately and rejects an existing
loose root, a parent writable by another user, foreign-owned content, and
symlinked prefix components. It checks existing releases and environments
before syncing dependencies or executing their entrypoints. It also rejects
writable runtime files and unexpected symlinks; the generated `current` link
and validated standard virtual-environment interpreter links are supported.
Existing unsafe permissions are not repaired automatically. Use a new private
prefix or inspect the old installation before intentionally repairing it.
Root-owned sticky system temporary directories are allowed as ancestors of a
private user-owned root. On macOS, the root-owned `/var` and `/tmp` operating
system aliases are recognized; arbitrary symlinked installation paths are not.

## Other local MCP clients

Install the runtime without registering a Codex plugin:

```sh
sh scripts/install.sh --no-register
```

Configure a stdio MCP server in your client using the absolute path printed by
the installer and the argument `serve`. For example, replace the command path
below with your own installation path:

```json
{
  "mcpServers": {
    "telegram-local": {
      "command": "/absolute/installation/path/bin/telegram-local",
      "args": ["serve"]
    }
  }
}
```

The Codex `.mcp.json` deliberately uses `./scripts/run.sh` and `cwd: "."` so
Codex resolves both inside its installed plugin copy. The launcher determines
its root from its own filename; it does not assume that `CODEX_PLUGIN_ROOT`
exists. It runs `.venv/bin/telegram-local`, whose interpreter belongs to the
stable source release. Keep that release directory after Codex copies the
plugin into its cache. Copying a `.venv` to a different computer is unsupported;
run the installer on each computer.

## Update or uninstall

For Glimake, let Codex check the existing Git subscription at startup and open a new chat. A manual refresh uses `codex plugin marketplace upgrade glimake-marketplace`.
To uninstall only this plugin, run
`codex plugin remove telegram-local-mcp@glimake-marketplace`. Use the
account commands separately to revoke sessions before uninstalling.

### Source installation on macOS or Linux

Extract the next release and run its installer with the same prefix. The
content-addressed release directory is selected through the catalog and a
`current` symlink; old release directories are retained. Codex's `plugin add`
refreshes the installed plugin cache. Open a new chat after an update.

To remove the Codex integration:

```sh
codex plugin remove telegram-local-mcp@telegram-local-mcp
codex plugin marketplace remove telegram-local-mcp
```

The runtime files remain in your chosen installation directory, which you can
remove separately after stopping any scheduled jobs. Account data lives in
the separate private application data directory; use the plugin's account
management commands to inspect or remove it intentionally.

## Build a distributable archive

On Windows follow the [native build instructions](releasing.md#windows-builds).
On each Unix target run `sh scripts/build_codex_runtime.sh <output-directory>`.
The builder uses the locked `bundle` dependency group. On Intel
macOS, build `cryptography` with a compatible x64 OpenSSL if the locked version
has no wheel, and set `OPENSSL_DIR` and `OPENSSL_STATIC=1` for that build.
`TELEGRAM_BUILD_PYTHON` selects a specific interpreter. For signing on macOS,
the build accepts a configured `TELEGRAM_CODE_SIGN_IDENTITY`.

Use `python3.12 scripts/package_codex.py --runtime TARGET=EXECUTABLE` with a
`--runtime` flag for each target. For a shared package include both Windows
runtimes and `--windows-launcher PATH` with `--stage PATH`. Run `python3.12 scripts/smoke_codex.py
ZIP` on each matching platform before publishing. The smoke starts the actual
bundled MCP with a fresh local state directory and a test credential backend.
Pass `--codex /path/to/codex` to also install the extracted payload through a
temporary Codex profile and verify that the host discovers the bundled tools.

### Build the source archive

From a development checkout with Python 3.12 available:

```sh
uv run --frozen python scripts/package_release.py
```

The result is `dist/telegram-local-mcp-<version>.zip` and its SHA-256 checksum.
The script fails if required source files or the lockfile are missing, if
project and plugin versions disagree, or if an allowed source path is a
symlink. Archives have deterministic timestamps and normalized permission
bits. The ZIP contains source and installation scripts, not a ready-made
virtual environment. Test an extracted copy in a fresh temporary installation
before publishing it. A checksum lets recipients check the downloaded bytes;
it is not a publisher signature.

The package is distributable through a ZIP or a Git repository containing the
catalog. It has not been submitted to a public plugin directory. Marketplace
and manifest conventions follow OpenAI's
[plugin packaging documentation](https://developers.openai.com/plugins/build/plugins).
The Codex compatibility layout (`.codex-plugin/plugin.json` and `.mcp.json`)
is intentionally used and remains supported by that documentation. Local CLI
command behavior is also verified against the installed CLI; some
documentation examples describe installation through the desktop UI instead.

For maintainer release steps, see [Releasing](releasing.md).
