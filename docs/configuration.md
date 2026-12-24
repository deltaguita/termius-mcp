# Configuration

[README](../README.md) · [Security](../SECURITY.md)

Set these as environment variables of the MCP server. The Claude Code plugin asks for the port, the
host-key mode and the allowed hosts when you install it.

| Variable | Default | Meaning |
|---|---|---|
| `TERMIUS_CDP_PORT` | `9222` | Debug port |
| `TERMIUS_LOCK_DIR` | `/tmp/termius-mcp-locks-<uid>` | Claim and lock files; keep it identical for all agent sessions. Refused if it is a symlink, belongs to another user, or others can write to it |
| `TERMIUS_FILE_DIR` | `/tmp/termius-mcp-files-<uid>` | Where `get_file` and `sftp_get` write downloads and `run_on_host` its `run-*.txt` results (created 0700, files 0600). Same ownership check as the lock directory |
| `TERMIUS_LOCK_WAIT` | `5` | Seconds to wait for the per-tab call lock |
| `TERMIUS_SETTLE` | `0.3` | Seconds the screen must stay unchanged before `run_command` types |
| `TERMIUS_CLAIM_IDLE` | `900` | Seconds without an input call before a claim expires |
| `TERMIUS_HOSTKEY` | `ask` | A first-time host-key prompt while connecting: `ask` presses nothing and reports the fingerprint for you to verify, `add` presses "Add and continue", `once` presses "Continue". A changed key is never accepted |
| `TERMIUS_CONNECT_ALLOW` | unset | Comma-separated host labels the agent may open, by terminal or SFTP; unset allows every saved host |
