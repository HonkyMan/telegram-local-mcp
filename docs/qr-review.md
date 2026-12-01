# QR login focused review

Reviewed 2026-11-17 against the working tree for version 0.1.1. This is a
focused correctness and secret-handling review, not a formal security audit.
No credential store, real login token, account, or Telegram network was accessed.

## Sources and scope

- `src/telegram_local_mcp/auth.py`, `cli.py`, QR/auth/CLI tests, dependency pins
  and locks, and the QR implementation plan.
- Installed Telethon 1.45.0 source: `QRLogin`, `qr_login`, `_on_login`,
  `is_user_authorized`, and `get_me`.
- Installed qrcode 8.2 `QRCode.print_ascii` source. The renderer uses local
  glyph generation with fixed terminal contrast; it does not need Pillow,
  write files, contact a renderer service, or print the token URI.

## Findings

The confirmation-timeout finding is resolved. It was reproduced using the actual
Telethon `QRLogin` class with synthetic responses and no network: a timeout after
server acceptance could lead to token recreation on an already-authorized session.
The revised flow performs a bounded fresh `get_me` before recreating a token.
Another fresh `get_me` and bot rejection gate persistence, avoiding reliance on
Telethon's potentially stale pre-login authorization cache. Regression tests cover
both cache states and a timeout inside the real QRLogin confirmation lifecycle.

No unresolved actionable finding was identified within this focused scope.

The other reviewed boundaries are preserved: QR is an own-terminal CLI option;
TTY checks precede vault access; API credentials and 2FA stay hidden; only the
temporary QR authentication client enables updates; the wait handler is installed
before display; retries are bounded; waiters are cancelled and awaited on failure;
and fresh user-account verification gates native-store persistence. Documentation
now describes QR token sensitivity and own-terminal use without the old “No QR”
claim.

## Verification

- `.venv/bin/python -m pytest tests/test_auth.py tests/test_cli.py tests/test_qr_login.py -q`:
  44 passed after the timeout recovery change.
- Ruff on the changed authentication, CLI and test files: passed.
- `git diff --check`: passed.
- Real Telethon QR handling with synthetic transport covers event registration
  before rendering, expiry refresh, handler removal, and data-center migration.
- Tests cover cancellation, renderer failure, hidden 2FA, bot rejection,
  noninteractive rejection, error sanitization, and local renderer output.

Physical phone scanning, Telegram delivery and authorization, real 2FA, native
store persistence/unlock, and successful installed-runtime login remain human
acceptance steps. Offline verification does not establish these outcomes.
