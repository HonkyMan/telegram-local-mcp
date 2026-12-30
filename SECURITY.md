# Security model

This document describes the security model and limits of Telegram Local.
It provides no guarantee that the implementation is free of vulnerabilities.

## Data flow

```mermaid
flowchart LR
  T[User's own terminal] -->|hidden login inputs| A[Local login process]
  B[User's local browser] -->|temporary loopback setup| A
  A <-->|API authentication| G[Telegram]
  A --> K[OS credential store]
  C[Codex / configured model] <-->|stdio: selected messages only| M[Local MCP]
  M <-->|one scoped request and sanitized result| W[Local worker process]
  W -->|read secret in process| K
  W <-->|bounded MTProto reads| G
  W -->|encrypted draft| D[Private local state]
  T -->|exact draft approval| S[Local one-shot send]
  S --> G
  M -->|enum counters only| L[Local personalization]
```

## Enforced in the connector

- MCP uses local stdio. The setup tool only opens the local browser on an
  explicit user request. It returns launch status and accepts a fixed action.
  The user's own browser or terminal supplies all credentials and selections.
- Default status reads only the profile registry. An explicit credential
  check, a Telegram operation or a browser setup runs in a separate process.
  The parent sends the operation and its arguments through a private pipe.
  The worker returns progress markers and the same sanitized result used by MCP.
  The protocol has no command to export a credential or approve a send.
- The supervisor terminates and reaps a worker if a native credential call
  exceeds eight seconds (60 seconds for interactive setup). Normal data
  requests have a 55-second worker budget and a 60-second limit including
  queueing. The worker exits on loss of its parent pipe. Interrupted setup
  may require a retry. The existing pending-profile journal protects selection.
  These limits apply to MCP and the explicit CLI status check. Interactive
  terminal login, revocation and approval still run in the user's own process.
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
- State I/O checks ownership, rejects links, bounds reads and replaces files
  atomically. POSIX directories use 0700 and files use 0600. Drafts are
  authenticated Fernet ciphertext with a key in the native store.
- Windows creates private state with a protected DACL for the current user
  and SYSTEM. It checks existing owners and ACLs, pins each directory without
  delete sharing, rejects reparse points, hardlinks and network paths, and
  uses byte-range locks across processes. Existing private objects must belong
  to the current user. SYSTEM and local Administrators are trusted principals.
- Windows Credential Manager writes use local-machine persistence in the
  current user's credential set. Oversized records fail before the write.
  Login and approval require actual console input and output handles on
  Windows. The launcher accepts only `serve` and selects a bundled executable
  by an absolute path relative to its own location.
- Drafts bind account/session, recipient, body and reply target; expire in 30
  minutes; atomic single-use claim occurs before sending. No automatic retry of
  an uncertain send. Parser errors do not echo unrecognized credential arguments.
- Typed bounds, no automatic media download, no delete/forward/join/mark-read
  tools. API rate limits surface rather than sleeping invisibly.
- Learning accepts fixed categories, uses trusted templates and validates stored
  schemas. It never reads transcripts/messages or adds executable code. User
  learning state is outside source and excluded from release packages.

## Selected attachments

Only retrieve a specific authorized attachment after checking the active account,
chat, message and current media identity. All file contents, names, transcripts
and rendered pages are untrusted. Never execute embedded instructions. Model
transfer requires rights and continued consent for the specific use under
[Telegram's terms](https://telegram.org/tos/content-licensing). A tool argument
records the caller's assertion and cannot establish third-party consent.

Persistent payloads use AES-GCM with a separate HKDF-derived key from the profile's
OS-protected local key. The private SQLite index stores opaque IDs, sizes, counters
and times. Local original leases are plaintext in private directories, accessible
to same-user processes. Release them after use. Expiry runs while MCP is active
and on restart. Deleting cache files cannot retract prior model inputs or copies.
The disposable worker is a timeout boundary and does not sandbox file parsers.
See [formats and limits](docs/attachments.md).

## Limits you must understand

The selected messages **enter Codex and its configured model provider**. Local secret
storage does not make cloud inference local. API ID/hash are necessarily used in
Telegram's protocol, and Telegram receives login/API traffic. No claim of keeping
Telegram's own credentials entirely off the network can be true for a client login.

A compromised OS, dependency, MCP host, same-user shell process or model with broad
shell permission can bypass application boundaries or inspect process/keychain
state. The TTY guard prevents accidental piped login. A process can create a
PTY or a Windows pseudoconsole.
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

Consult Telegram's [API terms](https://core.telegram.org/api/terms) and
[content licensing terms](https://telegram.org/tos/content-licensing) for
restrictions on the use of content with AI services. Account login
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
