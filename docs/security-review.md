# Security review — 2026-11-17

This report records the initial 0.1.0 review. QR login added in 0.1.1 has a separate
focused review in `qr-review.md`; the current full-suite result is in `verification.md`.

## Final reconciliation by the primary implementer

All three reported findings were fixed before release. R1 now redacts original
message/title strings before truncation; its failing boundary regression is green.
R2 reuses the isolated Telethon logger for the adapter and all client construction;
the synthetic child-log leakage regression is green. R3 now checks native owner,
permissions and symlink targets before writing/executing installed code; offline
shared-prefix, redirected-bin, writable-runtime and interpreter-traversal regressions
are green. The product description now identifies OS credential storage accurately.
Cancel during a claimed send reports uncertain outcome; damaged learning guidance
has a fixed-template repair path. The primary implementer's fresh complete run
reported **97 passed**, Ruff/format/shell checks green. Independent functional
re-review passed **81** nonpackaging tests with no open functional findings.

The original findings and intermediate checkpoints below are retained as review
history, not unresolved release defects. No live-account or formal cryptographic
acceptance is implied by this reconciliation.

This is a source review and synthetic offline verification of the initial Telegram Local MCP implementation. It is not a cryptographic audit or live Telegram acceptance. No user credentials, native credential stores, Telegram accounts, messages, or production network endpoints were accessed. The reviewer also implemented `auth.py`, `vault.py`, and `paths.py`; the review of those files is therefore self-review, not independent assurance.

## Scope and threat model

Reviewed the complete current application files `adapter.py`, `service.py`, `outbox.py`, `cli.py`, `server.py`, `learning.py`, `auth.py`, `vault.py`, and `paths.py`, plus `scripts/install.sh`, `scripts/run.sh`, `scripts/package_release.py`, plugin/catalog/MCP manifests, `pyproject.toml`, the installation documentation and the relevant tests. The implementation was being completed concurrently; findings below identify the original source anchors and must be reconciled with the final code and regression tests.

Protected assets are the Telegram API hash and authorization session, native-vault local encryption key, selected message content, pending replies, recipient selection, and the user's authorization to send. Telegram content and model-supplied MCP arguments are untrusted. Only a local human terminal approval may initiate sending. Native vaults and the operating system are trusted. A malicious MCP host with arbitrary same-user shell/process access, same-user malware, memory inspection, compromised dependencies, and a compromised OS are outside this isolation boundary. A different local OS user exploiting an installation directory that is writable by others is not automatically covered by that exclusion.

The review followed the source-backed Codex Security Standard audit guidance as an independent worker. No additional workers, hosted scans, network lookups, or top-level security-scan ownership were started.

## Findings reported for remediation

### R1 — Low: truncation can expose part of known credential material

Original evidence: `adapter.py:21–28`, `adapter.py:31–44`, `adapter.py:89–92`, and `service.py:37–46`. Message text and chat titles are truncated before the service replaces known secrets. When a known API hash or session spans the truncation boundary, the surviving prefix is no longer equal to the full secret and is returned to the MCP host/model. This violates the intended redaction guarantee. It does not give an arbitrary Telegram sender a secret they do not already possess, and practical disclosure requires credential material to exist in selected Telegram content; these prerequisites keep severity low.

Offline reproduction used only synthetic values: a message containing 3,990 ordinary characters followed by a 32-character synthetic API hash produced a returned text ending in ten hash characters after service scrubbing. The same ordering occurs for titles at their shorter bound.

Fix: scrub the original string using the loaded account's known secret values before normalization or truncation. Keep service-level scrubbing as a second boundary. Cover messages, titles, and their boundary cases. API ID is also omitted from the original scrub list; it is not a standalone account credential, but including it matches the hidden-input/app-material policy. Do not load a new encryption key solely to redact a read response; avoid expanding secret access as a side effect of sanitizing.

### R2 — Low / defense in depth: disabling only the parent Telethon logger does not silence child records

Original evidence: `adapter.py:52–68`. `logging.getLogger('telethon').disabled = True` suppresses records emitted on that exact logger, not records emitted on `telethon.utils`, `telethon.helpers`, or client child loggers and propagated to root handlers. The adapter also uses Telethon's default base logger. The pinned dependency contains request, raw-buffer, and exception logging sites, so a future unexpected network/parser error can disclose request/context text through an embedding application's handlers.

Offline reproduction instantiated `TelegramAdapter` without a real vault/client and emitted a synthetic warning through `telethon.utils`; a root handler received the warning. The normal shipped CLI already calls `logging.disable(logging.CRITICAL)` before serving, which mitigates the normal CLI path. The remaining issue is direct library/server entry and incomplete defense in depth; no actual credential disclosure was claimed or tested.

Fix: isolate the entire Telethon branch with null handlers and disabled propagation, include existing utility child loggers, and pass an isolated base logger to every client. `auth._quiet_telethon()` implements and tests this behavior and can be reused. Preserve suppression rather than logging sanitized-looking raw exception objects.

### R3 — Low: existing installation prefixes are not checked for unsafe ownership, permissions, or symlink components

Original evidence: `scripts/install.sh`, from creation of the installation directories through reuse of an existing release and execution of its `.venv/bin/telegram-local`. New directories normally inherit safe `umask 077` permissions, but an existing `--prefix` or `XDG_DATA_HOME` tree can be writable by another local OS user, foreign-owned, or contain symlinked `bin`/catalog/release components. The installer checks only whether the final release root is itself a symlink; it does not validate the ownership of existing code before executing it. A different local user controlling such a shared prefix can replace code that the victim later runs with access to their credential vault.

The default fresh home-directory installation mitigates this scenario; an unsafe pre-existing/custom prefix is a prerequisite. This is a source-backed optional-configuration issue, not an exploitation of a normal fresh private prefix. No foreign-user account or malicious installation was executed.

Fix: before writing or executing installed paths, fail closed on symlink components, foreign-owned installation directories, and group/world-writable directories that can replace installed files. Validate existing release/runtime/bin/catalog components and refuse to reuse an untrusted existing release. Prefer an owner-only installation root. Add an offline installer regression using a deliberately loose existing prefix and symlinked components.

## Other observations and limits

- The original plugin manifest says credentials/session remain in a local user data directory. Actual storage is the native OS credential backend; only encrypted drafts and category-only preferences/counters belong in private state. Correct the product description.
- `require_local_tty()` checks both streams and a foreground controlling terminal, and `getpass` echo fallback is rejected. A same-user process can create a PTY; these checks cannot prove that a human is operating it. Skills and installation instructions must continue to prohibit agent-controlled login/approval terminals and must not describe this as an isolation guarantee against arbitrary agent shell access.
- Python immutable strings and dependency memory copies cannot be reliably zeroed. Swap/crash dumps and OS backups are not controlled by these helpers. No claim of protection from them is warranted.
- Vault tests replace native-backend resolution only inside the test process. Production has no injected test backend or plaintext fallback. Exact native backend types, rather than subclasses or backend priorities, are accepted. Backend errors are reduced to fixed codes.
- Logout preserves local credentials until remote revocation reports success. If remote revocation succeeds and local deletion then fails, the command reports failure even though that session is already revoked; this is a safe but operationally distinct partial-success case.
- A keyboard interrupt during a send can currently surface the CLI's general `cancelled` message while the request outcome is unknown. The draft is still consumed and no retry occurs, but a distinct "check Telegram before creating another draft" message would make this cancellation case clearer.
- Learning writes only validated enum/category counters and fixed preference templates; it has no transcript parser, arbitrary code execution, dependency installer, or auth/write-policy modification path. A crash between the preference and skill writes can leave an inconsistent pair; subsequent validation fails closed. This is an availability limitation rather than a policy bypass.
- The release allowlist excludes session/environment/runtime files and rejects source symlinks, but it is not a content-aware secret scanner. A developer could still manually place private text in an allowed `.py`/`.md` file. Keep release review and tests; do not claim arbitrary allowed source content has been proven secret-free solely from filename filtering.
- Linux/WSL native credential-store and filesystem acceptance, physical human login, real reads, Telegram revocation, and actual approved sending remain unverified. Native Windows installation is unsupported by this release's shell scripts.

## Verified controls and synthetic checks

- Native-vault rejection, safe credential errors/repr, private state permissions, symlink/hardlink rejection, atomic private writes, and persistent local encryption key behavior have direct tests.
- Non-TTY login rejects before vault reads or input. Login uses hidden inputs, an in-memory `StringSession` instance, bounded code/password attempts and bot rejection. Tests cover two-factor errors, echo fallback, and unexpected exception sanitization. No test logs in to Telegram.
- The model-facing server exposes bounded reads, draft preparation, category feedback, and preferences. It exposes no login, session-export, approval, generic RPC, raw shell, or direct send tool. Read/annotation metadata is supplemented by actual service validation; annotations alone are not authorization.
- Service catches network/vault/internal errors and returns enumerated codes. Reads do not call read-history/mark-read operations. Telegram authentication service content and recognized authentication notifications are withheld. These filters are not a complete DLP system for all possible credentials copied into arbitrary chats.
- Drafts use authenticated Fernet encryption, account/session binding, bounded lifetime and count, generated IDs and fixed extensions. CLI approval displays a JSON-quoted recipient/body with control-format characters escaped, then compares the claimed draft with the displayed draft. Sender connection rechecks account binding.
- A two-thread offline claim race produced exactly one `claimed` and one `draft_unavailable` result. This checks the cooperative advisory-lock path; it is not a hostile-filesystem or all-platform concurrency proof.
- An offline synthetic approval with an injected failing sender returned `send_outcome_unknown_check_telegram_before_new_draft`; its draft file remained consumed. No network call was made and no retry was performed.
- The auth/vault/path test group passed **32 tests** after implementation and logging regression, with Ruff clean at that checkpoint. A subsequent full run during concurrent remediation had **78 passed / 2 failed**, both the new R1/R2 regression tests intentionally written before their fixes. The parent must record a fresh complete suite result after all edits and must not cite that intermediate run as a green release.
