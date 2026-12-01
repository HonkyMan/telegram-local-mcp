# Functional review — 2026-11-17

Independent read-only review of the design, current implementation, skills,
installer and offline tests. No real keychain, account login, Telegram request,
approval or outgoing message was used. This evaluates software behavior; live
account acceptance remains a separate human step after secure local login.

## Re-review status

**No open functional findings remain in the reviewed scope.** All three findings
below have been fixed and independently re-reviewed, including the nondividing
page-size boundary discovered during re-review. The final focused run of all
nine non-packaging test modules reports **81 passed**. Installer verification and
the final complete release test run remain separate gates; this report does not
replace real-account human acceptance or the separate security review.

## Findings and disposition

1. **P1 — Revoked sessions cannot recover through the CLI.**
   `auth.login` rejects every stored credential as `already_authenticated`, while
   `auth.logout` deletes credentials only when `client.log_out()` returns `True`.
   Installed Telethon 1.45.0 returns `False` for an RPC error, including an already
   revoked authorization. The adapter then reports `session_revoked`, but the
   skill's instruction to log in cannot succeed. Provide an explicit human-local
   recovery path without silently deleting a valid authorization or treating a
   transient network failure as proven revocation. Locations:
   `src/telegram_local_mcp/auth.py:123` and `:190`.
   **Resolved:** the CLI now provides own-terminal `forget-local` with exact
   `FORGET LOCAL` confirmation, checks the TTY before constructing a vault,
   explains that it does not remotely revoke a live session, and leaves normal
   logout revocation-first. Setup, usage and README document this recovery path.
   Offline CLI tests cover wrong/exact confirmation and piped-input rejection.

2. **P2 — Chat pagination returns unusable cursors.**
   `Service.list_chats(limit=20, offset=900)` can return `next_offset: 920`, but
   the next call fails `invalid_offset` because the maximum offset is fixed at
   900. Limits smaller than 100 cannot traverse the advertised first 1000
   dialogs. Validate the scan budget consistently with `limit`, and suppress a
   next cursor when the documented coverage boundary has been reached. Location:
   `src/telegram_local_mcp/service.py:111` and adapter list pagination.
   **Resolved:** default 20-dialog pages can reach offset 980, and
   `scan_limit_reached` distinguishes the 1000-dialog boundary from exhaustion.
   Offsets through 999 are accepted; the adapter shortens the final page to stay
   within the 1000-dialog budget and does not expose its extra probe dialog.
   Regressions cover default pages and a 30-dialog page at offset 990 for both
   chat listing and unread scans; the latter returns/scans only ten dialogs.

3. **P2 — Outgoing traffic can hide unread messages without a usable cursor.**
   Unread fetches `per_chat + 1` messages before filtering outgoing messages.
   With three outgoing messages at the head, `per_chat=2`, unread messages below
   them and `unread_count=3`, it returns `messages: []`, `has_more: true` and
   `next_before_id: null`. Repeating the request cannot advance. Return a cursor
   from the scanned message range even when no incoming message was selected,
   and define how a caller continues within that unread range while retaining
   its read boundary and bounded budget. Location:
   `src/telegram_local_mcp/adapter.py:209`–`:226`.
   **Resolved:** a cursor now comes from the scanned raw page, with an explicit
   `scanned_messages` count. New `telegram_unread_chat` accepts that cursor and
   preserves the current inbox read boundary via `min_id`. The offline regression
   advances through an empty outgoing-only page and returns the older incoming
   message. Skills document this distinction and continuation.

The three cases above were reproduced offline using fake vaults and clients.
No live-account state is necessary to demonstrate them. Installer security
findings are tracked separately in `docs/security-review.md`.

## Verified behavior and evidence

- Installed dependency source is Telethon **1.45.0**. Its signatures support
  `iter_messages(..., offset_id=..., min_id=..., search=..., reply_to=...)` and
  `send_message(..., reply_to=..., parse_mode=None, link_preview=False)` as used.
  Its iterator maps these to GetHistory, Search, SearchGlobal and GetReplies;
  the reviewed read paths do not invoke read acknowledgements. Private-chat
  reply-thread limitations and global-search first-page limits are stated.
- MCP has no login, approval, raw RPC or send tool. The real stdio handshake,
  tools listing and no-auth calls pass offline; no network is needed at startup.
- Encrypted outbox tests cover expiry, account binding, replay, eight concurrent
  claims with one winner, and consumed drafts after uncertain sends. CLI approval
  claims before the network call and never restores or automatically retries it.
  Cancellation during a send now also returns the explicit uncertain-outcome
  error, rather than a generic cancelled result; its regression passes.
- Category-only learning, fixed generated guidance, seven-day decision window,
  56-day retention, idempotence and damaged-guidance repair pass offline tests.
  Usage reads validated preferences rather than trusting a generated skill file.
  The preference summary and CLI `insights` now expose separately labelled
  seven-day aggregates alongside retention-wide totals, so the weekly prompt
  can actually inspect the requested recent window.
- Setup explicitly delegates weekly scheduling to the host Automations tool,
  deduplicates the task and distinguishes installation, authentication and
  scheduling. The CLI alone does not create a scheduler. A deployed scheduled
  run and real-account behavior have not been accepted by this review.

At the initial review checkpoint, `.venv/bin/python -m pytest -q` reported
**81 passed, 5 failed**. All five failures were new installer trust/path
regression tests while the installer remediation was in progress. Those results
are historical, not a final release result. At final functional re-review,
running `pytest -q` on `test_auth`, `test_vault`, `test_cli`, `test_learning`,
`test_reads`, `test_adapter`, `test_unread`, `test_outbox` and `test_protocol`
reported **81 passed in 1.26 seconds**. No account credentials or Telegram calls
were involved.
