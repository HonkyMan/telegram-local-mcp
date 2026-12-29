# Releasing Telegram Local MCP

Build from the source commit to be tagged. Keep the version in `pyproject.toml`,
`uv.lock`, the Codex manifest and `src/telegram_local_mcp/__init__.py` in sync.
Run the tests and create the source ZIP using `scripts/package_release.py`.

## Native CI builds

Pull requests from `release/` branches exercise all six native builds. After
merging, run the **Verify** workflow manually on the source revision. Check the
run's head SHA against the revision to tag. Only manual runs export artifacts,
and the workflow has read-only repository permissions. Each target provides a
tested ZIP with its checksum, a runtime and its notices. Windows builds also
provide the selector. Download all six from the same successful run, verify the
ZIP checksums, restore executable permissions on the Unix binaries and follow
the shared packaging instructions below. Compare the staged binaries and notices
byte for byte with the tested ZIPs. Publication remains a separate step.

Use separate, fresh virtual environments for tests and bundling. Running
`uv run --no-dev` in a test environment can leave test dependencies installed
and PyInstaller can collect them. Set `UV_PROJECT_ENVIRONMENT` to an unused
path for the build and keep it for the notices. Inspect the bundled modules
for unintended test packages such as `_pytest` before publishing.

## Adding a public file

New files stay local by default. Review the file, add its exact path with a
leading slash to `[tool.hatch.build].include` in `pyproject.toml`, then regenerate
the Git rules from the repository root.

```sh
uv run --no-project --python 3.12 python scripts/package_release.py --print-gitignore > .gitignore
```

Review `git status --short` and the staged diff before committing. Keep private
notes, account data, keys and diagnostics outside the public file list.
The rules filter paths only. Always check changes inside approved files too.

## macOS and Linux builds

On each Unix target, run `sh scripts/build_codex_runtime.sh OUTPUT_DIRECTORY`.
Collect the dependency notices in the same uv bundle environment.

```sh
uv run --locked --no-dev --group bundle --managed-python --python 3.12 \
  python scripts/collect_runtime_notices.py OUTPUT_DIRECTORY/THIRD_PARTY_NOTICES.txt
```

Use the same interpreter as the runtime builder. For Linux, build on a system
whose glibc is at least as old as the oldest Linux distribution you support.
The Unix targets are `linux-arm64`, `linux-x64`, `macos-arm64` and `macos-x64`.
On Intel macOS, if no compatible cryptography wheel exists, build against
an x86_64 OpenSSL with static libraries and built-in providers
(`no-shared no-module`). Set `OPENSSL_DIR` and `OPENSSL_STATIC=1`. Run the
finished executable with the build environment removed and check stderr.
Use machine-neutral paths for Python and native dependency builds. Before
publishing, inspect the embedded bundle and dependency metadata for local
paths and private URLs. This includes Python's build configuration and any
OpenSSL or Rust code compiled from source.

On macOS, uv writes the Python installation prefix into the embedded
`_sysconfigdata__darwin_darwin` module. Set `UV_PYTHON_INSTALL_DIR` to a fresh
neutral directory before installing the managed Python, for example
`export UV_PYTHON_INSTALL_DIR="$(mktemp -d /private/tmp/telegram-build.XXXXXXXX)/python"`.
Use a fresh build environment and the same prefix for the notices. Inspect
the modules inside PyInstaller's `PYZ.pyz` as well as native libraries for
the builder's home, project and temporary paths. Remove the disposable
build directory after verification.

## Windows builds

Build both `windows-x64` and `windows-arm64` using Windows CPython 3.12
of the matching architecture. The build checks the PE machine and console
subsystem against the interpreter. On a Windows ARM64 system, an emulated
x64 interpreter builds the x64 server. Keep each environment separate.
Run the following on each corresponding Windows runner, substituting
`windows-x64` for the Intel/AMD build.

```powershell
$target = 'windows-arm64'
uv run --isolated --locked --managed-python --python 3.12 pytest -q -rs
uv run --locked --no-dev --group bundle --managed-python --python 3.12 python scripts/build_codex_runtime.py "dist/$target"
uv run --locked --no-dev --group bundle --managed-python --python 3.12 python scripts/collect_runtime_notices.py "dist/$target/THIRD_PARTY_NOTICES.txt"
```

For an offline collector, supply `--offline DIRECTORY` containing the
matching upstream `CPython-VERSION.txt` and `OpenSSL-VERSION.txt` notices
for both Python's ssl module and cryptography. Verify the notices before use.

Build the selector once with the pinned compiler on a build host with
`dist/` present. The compiler stays out of the shipped plugin.

```sh
uv run --locked --only-group selector --managed-python --python 3.12 python -m ziglang cc -target x86_64-windows-gnu -Os -s -municode -Wall -Werror -o dist/launch.exe scripts/windows_launcher.c
```

The x64 launcher uses [IsWow64Process2](https://learn.microsoft.com/en-us/windows/win32/api/wow64apiset/nf-wow64apiset-iswow64process2)
to select the native server. It accepts only `serve` and forwards the stdio
handles. Test the launcher in Windows 11 on Arm with x64 emulation enabled
and in x64 Windows. Treat results from emulation separately. If using
Authenticode, sign the two servers and the launcher before packaging and
verify the signatures. Report unsigned builds explicitly.

## One marketplace package

Collect the six runtime folders in `dist/` on a Unix staging host, preserving
each `THIRD_PARTY_NOTICES.txt` and Unix execute permissions. Use a fresh
stage directory. The generated `mcp.json` points to `./runtime/launch`.
Codex resolves this to the Unix script or its Windows `launch.exe` sibling.
Each individual Windows ZIP points directly to its own server. Keep both
launchers and the executable bit on `runtime/launch` in the Git package.

```sh
python3.12 scripts/package_codex.py \
  --runtime linux-arm64=dist/linux-arm64/telegram-local \
  --runtime linux-x64=dist/linux-x64/telegram-local \
  --runtime macos-arm64=dist/macos-arm64/telegram-local \
  --runtime macos-x64=dist/macos-x64/telegram-local \
  --runtime windows-arm64=dist/windows-arm64/telegram-local.exe \
  --runtime windows-x64=dist/windows-x64/telegram-local.exe \
  --windows-launcher dist/launch.exe --stage dist/packages/telegram-local-mcp
```

Run `python scripts/smoke_codex.py PATH --codex PATH_TO_CODEX` on each target
for both its ZIP (keep the checksum alongside it) and the shared plugin
directory. This installs the payload in a temporary local marketplace
and checks discovery through the real Codex app-server. Only on a disposable
OS account, add `--check-host-call` to check `telegram_status` and the
actual installed path through Codex. A temporary Codex profile alone does
not isolate the OS credential store. On a signed-in Windows test account,
set `$env:TG_REQUIRE_WINVAULT = '1'` and run `pytest -q tests/test_windows.py`
to require the real credential round trip. See [live acceptance](live-acceptance.md)
for the separate account-owner checks.

## Publishing

1. Commit the staged plugin tree under `packages/telegram-local-mcp/` on a
   separate Git commit. Tag the package commit as `codex-package-vMAJOR.MINOR.PATCH`
   and push the tag. This keeps native executables out of `main`.
2. Tag the source commit as `vMAJOR.MINOR.PATCH`. Publish a GitHub Release for
   that tag with the source ZIP, platform ZIPs and their SHA-256 files.
3. Update the existing `telegram-local-mcp` entry in the
   [marketplace](https://github.com/HonkyMan/glimake-marketplace) to the full
   package commit SHA. Keep one card and the same plugin ID. In that repository
   run `python3.12 scripts/catalog.py --record telegram-local-mcp MAJOR.MINOR.PATCH`,
   review the manifest and lock, run the catalog tests and verify a clean
   install with `python3.12 scripts/catalog.py --install telegram-local-mcp`.
