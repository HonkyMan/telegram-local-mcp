# Releasing Telegram Local MCP

Build from the source commit to be tagged. Keep the version in `pyproject.toml`,
`uv.lock`, the Codex manifest and `src/telegram_local_mcp/__init__.py` in sync.
Run the tests and create the source ZIP using `scripts/package_release.py`.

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

## Runtime builds

On each supported OS and architecture, build the executable with
`sh scripts/build_codex_runtime.sh OUTPUT_DIRECTORY`. Use the same uv bundle
environment to collect the accompanying dependency notices:

```sh
uv run --locked --no-dev --group bundle --managed-python --python 3.12 \
  python scripts/collect_runtime_notices.py OUTPUT_DIRECTORY/THIRD_PARTY_NOTICES.txt
```

Use the same interpreter as the runtime builder. For Linux, build on a system
whose glibc is at least as old as the oldest Linux distribution you support.
The release targets are `linux-arm64`, `linux-x64`, `macos-arm64`, and `macos-x64`.
Use machine-neutral paths for Python and native dependency builds. Before
publishing, inspect the embedded bundle and dependency metadata for local
paths and private URLs. This includes Python's build configuration and any
OpenSSL or Rust code compiled from source.

Run `scripts/package_codex.py` with one `--runtime TARGET=EXECUTABLE` per
platform and `--stage PATH` to produce the platform ZIPs, checksums and the
aggregate marketplace package. Run `scripts/smoke_codex.py` on each platform
with its matching ZIP. See the [installation guide](install.md#build-a-distributable-archive)
for the build and smoke commands.

1. Commit the staged plugin tree under `packages/telegram-local-mcp/` on a
   separate Git commit. Tag the package commit as `codex-package-vMAJOR.MINOR.PATCH`
   and push the tag. This keeps native executables out of `main`.
2. Tag the source commit as `vMAJOR.MINOR.PATCH`. Publish a GitHub Release for
   that tag with the source ZIP, platform ZIPs and their SHA-256 files.
3. Update the `sha` for `telegram-local-mcp` in the
   [marketplace](https://github.com/HonkyMan/glimake-marketplace) to the
   full package commit SHA and verify an installation from that catalog.
