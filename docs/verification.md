# Release verification 0.1.1 — 2026-11-17

Observed on macOS arm64, Python 3.12.13, Codex CLI 0.169.0.

- Complete offline suite: **115 passed**. No skipped tests or live-account fixtures.
- `ruff check src tests scripts`: passed.
- `ruff format --check src tests scripts`: 22 files already formatted.
- Shell syntax checks for both launch/install scripts: passed.
- Real MCP stdio subprocess handshake, tools/list, local status and no-auth
  rejection: passed. No login/send/export/approval tool is exposed.
- Fresh/repeated install and a content update in isolated Codex home: passed.
  Cached launcher survived moving the downloaded source. Network/DNS and package
  installers blocked at startup: status/handshake/read gating still passed.
- Fresh hardened installer and repeat: passed. Unsafe shared/symlinked installation
  paths and interpreter-parent traversal regressions pass. See
  `packaging-verification.md` for the independently observed sequence.
- Dependency checks: no known matches from pip-audit for applicable runtime graph
  or OSV exact-version queries across all 79 locked third-party packages. See
  `dependency-audit.md` for scope and limits.
- Initial functional review: all findings addressed; 81 nonpackaging tests
  passed independently for 0.1.0. The 0.1.1 QR review independently passed 44
  auth/QR/CLI tests with no unresolved findings (`qr-review.md`). Security review
  findings remain addressed; see the reconciliation in `security-review.md`.

Tests include native-backend rejection, hidden-input/2FA branches, permission and
link checks, redaction before truncation, logging isolation, exact local reset,
last partial dialog pages, outgoing-only unread pages, encryption/expiry/account
binding, concurrent one-use claim, uncertain/cancelled send without retry,
category-only retention/windowing, fixed template repair and package allowlisting.

QR coverage includes real Telethon QRLogin with synthetic transport for event
ordering, DC migration, token refresh, handler cleanup and recovery after an
accepted scan times out. Rendering stays local, uses fixed terminal contrast,
does not print an auth URI or write files, and is denied before vault access
without a foreground user terminal. Code login and hidden 2FA remain covered.

The tests use synthetic credentials and injected Telegram clients. No actual
account, Keychain secret, Telegram conversation, live send or remote revocation
was used to obtain these results. Physical native-store unlock/login behavior,
Telegram network compatibility, a scheduled future execution and Linux/WSL remain
unverified. `live-acceptance.md` is the explicit human acceptance procedure.

Release packaging selects source paths, not arbitrary project state; it is not a
general secret scanner. The distributed tree was reviewed for developer absolute
paths and unintended data, and contains no account configuration, session database,
environment or runtime state. The archive has a SHA-256 sidecar, not a maintainer
cryptographic signature. No public marketplace or repository push was performed.
