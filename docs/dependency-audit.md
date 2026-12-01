# Dependency checks — 2026-11-17

Runtime direct pins: Telethon 1.45.0, MCP Python SDK 1.30.0, keyring 25.7.0,
cryptography 50.0.2, platformdirs 4.9.4, qrcode 8.2. Python 3.12 is the installer default.
`uv.lock` pins the complete multi-platform graph and artifact SHA-256 hashes;
`requirements.lock` exports runtime resolution with hashes. MCP 1.30 is a
deliberate mature v1 API choice; it is not claimed to be the newest MCP release.

Checks performed against public advisory databases using package names/versions
only, without credentials, code or user data:

- `pip-audit 2.10.1 --disable-pip --no-deps -r requirements.lock`: no known
  vulnerabilities matched the runtime packages applicable on the macOS test host.
  `--no-deps` avoids resolving a different graph; the exported graph already pins
  transitive runtime dependencies.
- OSV `querybatch` for all **79** third-party package/version entries in the
  universal `uv.lock`, including development dependencies and non-macOS markers:
  no matching vulnerability records returned. The local project was excluded.

The checks were repeated for 0.1.1 after adding qrcode8.2. The base package only
is installed, without Pillow/PNG extras. QR rendering uses its local terminal
writer, not its image/file API or a remote rendering endpoint. Its source and
license: [python-qrcode](https://github.com/lincolnloop/python-qrcode).

These are dated database matches, not evidence of absence of vulnerabilities.
No independent cryptographic proof, exhaustive source audit of every dependency,
reproducible third-party build verification or publisher-signature verification
was performed. PyPI release hashes protect the selected bytes after resolution;
they do not establish a maintainer's identity or protect a compromised upstream.
Review exact dependency changes and repeat advisory checks on each release.

Primary references: [OSV API](https://google.github.io/osv.dev/post-v1-querybatch/),
[pip-audit](https://github.com/pypa/pip-audit),
[uv locking](https://docs.astral.sh/uv/concepts/projects/sync/).
Library maintenance, historical cryptographic research and alternatives are in
`research.md`. Dependency licenses remain in installed publisher wheel metadata;
this source-only release bundles no third-party wheels or virtual environment.
