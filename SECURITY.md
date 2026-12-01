# Security model

This model covers Telegram Local v0.2.0. The original implementation and dependency review dates to 2026-11-17. See `docs/research.md` and
`docs/security-review.md` for sources and review evidence. This is not a formal
cryptographic audit or a guarantee that no vulnerability exists.

## Data flow

```mermaid
flowchart LR
  T[User's own terminal] -->|hidden login inputs| A[Local login process]
  B[User's local browser] -->|temporary loopback setup| A
  A <-->|API authentication| G[Telegram]
  A --> K[OS credential store]
  C[Codex / configured model] <-->|stdio: selected messages only| M[Local MCP]
  M -->|read secret in process| K
  M <-->|bounded MTProto reads| G
  M -->|encrypted draft| D[Private local state]
  T -->|exact draft approval| S[Local one-shot send]
  S --> G
  M -->|enum counters only| L[Local personalization]
```

## Enforced in the connector

- MCP uses local stdio. The setup tool only opens the local browser on an
  explicit user request. It returns launch status and accepts a fixed action.
  The user's own browser or terminal supplies all credentials and selections.
- The setup listener binds an ephemeral port on IPv4 loopback. It requires the
  exact Host and same-origin POST plus an unguessable capability delivered in
  the initial URL fragment. It uses bounded input, no-store responses and a
  restrictive CSP. The listener closes after completion, cancellation or a
  ten-minute deadline. QR assets are generated locally from the temporary token.
- The API application pair, separate account sessions and draft encryption keys
  use the allowlisted native keyring. Arbitrary, plaintext, null or chained
  keyrings fail closed. The registry stores local aliases, IDs and selection.
- Each Telegram operation leases the selected profile for its duration. A
  selection or removal requires an exclusive lease. Profiles have independent
  local state and drafts. Terminal approval checks the selected session again
  after confirmation and before consuming a draft.
- `StringSession` stays in memory. Telegram auth and approval inputs stay
  out of the MCP schema. Terminal login uses hidden input and bounded retries.
- Only a temporary QR auth client enables Telegram updates, needed for the scan
  event. Its wait handler starts before rendering; pending tasks are cancelled and
  awaited on all exits, and the client disconnects after auth. Code login, logout
  and MCP read clients keep updates disabled. QR token-event waits are limited to
  30 seconds with at most three displayed tokens; confirmation/export RPCs are
  bounded separately. Human time entering 2FA is not a strict total login timeout.
- Tool results scrub known hash/session values, withhold Telegram auth service
  messages and apparent code notifications; no raw exception/debug output.
  These filters cannot detect every secret someone might write in an ordinary chat.
- Private state directories 0700/files 0600; owner checks, no symlink/hardlink
  following for state I/O, bounded file reads and atomic replacement. Drafts are
  authenticated Fernet ciphertext; the encryption key is in the native store.
- Drafts bind account/session, recipient, body and reply target; expire in 30
  minutes; atomic single-use claim occurs before sending. No automatic retry of
  an uncertain send. Parser errors do not echo unrecognized credential arguments.
- Typed bounds, no automatic media download, no delete/forward/join/mark-read
  tools. API rate limits surface rather than sleeping invisibly.
- Learning accepts fixed categories, uses trusted templates and validates stored
  schemas. It never reads transcripts/messages or adds executable code. User
  learning state is outside source and excluded from release packages.

## Limits you must understand

The selected messages **enter Codex and its configured model provider**. Local secret
storage does not make cloud inference local. API ID/hash are necessarily used in
Telegram's protocol, and Telegram receives login/API traffic. No claim of keeping
Telegram's own credentials entirely off the network can be true for a client login.

A compromised OS, dependency, MCP host, same-user shell process or model with broad
shell permission can bypass application boundaries or inspect process/keychain
state. The TTY guard prevents accidental piped login; a process can create a PTY.
It does not cryptographically prove a human approved a send. Never run login or
approval under an agent-controlled PTY. OS keychain access is not isolation from all
applications running as you; consider a dedicated OS account/agent permission policy
if this is required. Python cannot reliably zero all immutable secret memory.

The Telegram user session has the account's ordinary authority; this is not a
Telegram-issued read-only token. These restrictions are enforced by this program.
Telegram cloud chats are not end-to-end encrypted; secret chats are unsupported.
Credential-store sync/backups, swap and crash dumps depend on OS configuration.
The active profile is shared across the user's local MCP processes. Switching
cannot erase results previously returned to a chat. Start a fresh Codex chat
when working across accounts. Browser extensions, an agent observing the browser
or another process running as the same OS user can compromise local setup. Keep
the browser setup tab and terminal QR private.

Telegram's current API and content-licensing terms contain AI/content restrictions.
See the primary links and precise uncertainty in `docs/research.md`. Account login
does not establish rights to process every correspondent's content. No automatic
training on messages or bulk collection is implemented. Public compliance has not
been legally certified.

## Revocation and incident handling

Run `telegram-local logout` in your own terminal to revoke the selected
Telegram session and remove its local credential entries. If revocation fails,
use Telegram **Settings → Devices**. After a successful remote revocation,
`forget-local` removes the active profile's stale local keys and registration
after exact confirmation. Removing the plugin leaves its Telegram sessions valid
until explicitly revoked. The shared application pair is retained in the native
vault to allow future enrollment.

After removal, choose another profile explicitly. Encrypted drafts from a
removed profile are unusable. To report an issue, send the safe error code and a
minimal reproduction to your team's maintainer privately. Keep keys, one-time
codes, screenshots of the local wizard and session data out of reports.
