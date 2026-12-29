# 0.4.1 — 2026-12-29

- Keep MCP responsive when the OS credential store blocks. Local status and
  preferences stay available during a credential check or a Telegram read.
- Default status now reports registration only. Without a registry, `initialized`
  is `null` because older installations can still have a session. Use
  `telegram_status(verify_credentials=true)` or `status --verify-credentials`
  to confirm stored credentials. A timeout does not imply logout.
- Run credential-bearing MCP operations in disposable processes. Terminate
  blocked workers on deadline or cancellation and release the profile lease.
  Use the same credential snapshot for Telegram access and output redaction.
- Keep the existing profile store, plugin identity and local send approval.
  Windows builds remain unsigned.

# 0.4.0 — 2026-12-23

- Added Windows 11 x64 and ARM64 to the same Glimake plugin as macOS and Linux.
  Windows ZIPs run the selected executable directly. The shared package chooses
  the operating system's native architecture even under x64 emulation on Arm.
- Use Windows Credential Manager, private state directories and cross-process
  locks. Support the default browser, interactive console checks and Unicode paths.
- Validate the PE architecture and run MCP smoke tests on both Windows targets.
  Bundled CLI failures now return a nonzero exit code.
- The Windows executables are unsigned. Check your device policy before installation.
- [Download the platform archives and SHA-256 files](https://github.com/HonkyMan/telegram-local-mcp/releases/tag/v0.4.0).

# 0.3.2 — 2026-11-26

- Renamed the Codex plugin to Local Telegram Connector.
- Added Back navigation and in-place recovery to browser enrollment. Telegram failures, expired codes, and credential-store errors can be retried in the same wizard.
- Accept formatted international numbers and pasted login codes. Preserve the two-step verification password exactly and refresh stale SRP parameters when Telegram requests it.
- [Download the native Codex packages](https://github.com/HonkyMan/telegram-local-mcp/releases/tag/v0.3.2).

The public GitHub distribution includes a Codex marketplace and platform ZIPs.
