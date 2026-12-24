# Development

[README](../README.md) · [How it works](how-it-works.md)

CI runs both suites on Linux with Python 3.11 and 3.13, then starts the built package and lists its
tools. A new tool needs a section in [tools.md](tools.md) and a mention in all three READMEs;
`tests/test_docs.py` fails without them.

## Tests

```bash
# Python: tools, claims, locks, multi-window guard (fake Termius, no GUI needed)
uv run --with pytest --with mcp==1.27.0 --with websockets==17.2 python -m pytest tests -q

# JavaScript: bridge.js against a fake React/xterm tree
node --test tests/bridge.test.js

# Manual, against a real Termius; types echo commands into a LOCAL tab only
uv run --script tests/smoke_live.py "Local Terminal"
```

| Suite | Covers |
|---|---|
| `tests/test_filters.py` | ANSI stripping, blank-run collapsing, head/tail capping, prompt and cursor-position detection, key table |
| `tests/test_claims_and_locks.py` | Claim ownership, dead owner, idle expiry, corrupt claim file, cross-process lock, lock released on crash, lock directory permissions |
| `tests/test_tools.py` | Every input tool refused without a claim and nothing typed; target resolution and the capped wrong-id hint; `run_command` returning the exit code without the command text, a per-call marker, output that prints a marker-shaped line, the unambiguous incomplete commands refused before anything is typed, a command that does not finish blocking the tab and only a ctrl-c that restores a clean prompt unblocking it, continuation prompts not read as idle shells, a comment that swallows the marker refused, a stalled progress line not mistaken for completion; sudo validated in a command of its own with the marker out of argv, a prompt that merely ends with the marker left alone, a rejected password not retyped, a host with no saved password interrupted, and the password absent from everything the server typed or returned; claim not stolen when a command outlives its claim |
| `tests/test_connect.py` | `connect_host`: reuses a tab this session opened itself (registry), never a human-opened tab, another session's tab or one claimed elsewhere, `list_terminal_sessions` shows who opened a tab, `new_tab` always opens, opens and claims only the new tab, unknown/duplicate labels and allow-list refused before anything opens, dry run opens nothing, several windows refused, no-new-tab / ambiguous tabs not claimed, a tab opened earlier by a human never taken; the host probe across four shells and three release files; a failed connect classified per layer, and an empty tab read as dropped packets rather than sent to `read_terminal` |
| `tests/test_close.py` | `close_terminal`: lists without closing, closes only agent-opened idle tabs, and refuses human, claimed, busy, blocked, on-screen and same-named ones |
| `tests/test_run_on_host.py` | One call covering several hosts in order and never in parallel, one host failing without stopping the rest, a blocked tab failing only its own host, tabs reused on a second round, `repeat`/`interval` rounds and their single sleep, `keep` leaving claims in place, a claim the caller already held not released, a host that refused sudo skipped for the remaining rounds |
| `tests/test_files.py` | `put_file` / `get_file` / `run_script` against a tab whose commands really run through `/bin/sh`, exit-code suffix included: a payload with quotes, `$VAR`, backticks, CJK and emoji returned byte for byte, md5 compared on both sides with a `command -v md5sum` branch, a same-length corruption and a truncated download refused, a growing log still checksumming, destination and staging file created 0600 and an explicit `mode` still applied, nothing left in `/tmp` when an upload fails, a step with no exit code treated as a failure, newlines refused in every parameter |
| `tests/test_sftp.py` | `sftp_put` / `sftp_get`: only a free pane is filled and closed again, a pane in use is never taken, host-key prompts, timeouts, and what a failure reports |
| `tests/test_hygiene.py` | Markers written 0600 by an atomic write, markers of vanished tabs swept, a `.lock` someone still holds never deleted, a live session's claim never collected and a dead owner's still collected, nothing swept at all while a second Termius window hides part of the tab list, `claims.mutex` and `connect.lock` untouched |
| `tests/test_loopback.py` | With a proxy configured for everything, neither the tab list nor the websocket reaches it |
| `tests/test_docs.py` | Every tool and parameter is documented, the three READMEs match, and no relative link is broken |
| `tests/test_packaging.py` | The script header, the package and the plugin agree on versions and dependencies |
| `tests/test_multi_window.py` | Window counting and selection, input/claims refused with several windows, partial-view warning on reads |
| `tests/bridge.test.js` | No secrets in `hosts`/`keychain`/`sessions`; pool lookup for unmounted tabs; no cross-tab delivery; wide-character row joining; cursor-position text for prompt detection; `connectHost` resolves a unique saved host, never opens a new window, never returns host data; `typeHostPassword` types the vault password into the tab and returns neither the password nor its length, reports a host that has none, and never takes the password or the identity of a different saved host that shares a label and address |
| `tests/smoke_package.py` | The built package starts and lists its tools (run by CI) |
| `tests/smoke_live.py` | End-to-end on a real local tab (12 checks, including a running progress line) |

Known limits that tests cannot remove (a REPL parked at `> ` looks like a prompt) are listed in
[SECURITY.md](../SECURITY.md#limits-that-remain).
