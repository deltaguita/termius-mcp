# termius-mcp

[繁體中文](README.zh-TW.md) · [Install](#setup) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

**Let your AI agent work on your servers through the Termius you already use.** No new SSH
client and no credentials to hand over: the agent types into your Termius tabs, and you watch
it happen.

Ask for things like:

> Check disk usage on web-1, web-2 and db-1, and tell me which one is worst.
>
> Restart nginx on web-1 with sudo, then confirm it came back up.
>
> Run this script on staging and show me the exit code.

What the agent gets:

- **Real exit codes.** Every finished command returns its output and `exit=N`, not a guess
  from what the screen looks like.
- **Several hosts in one call.** One command across up to 20 saved hosts, with a result for each.
- **sudo without sharing the password.** Termius types its own saved password; the agent and
  this server never see it.
- **Scripts and files.** Run a multi-line script, or copy a file either way with an md5 check.
- **Several agents, one Termius.** A tab takes input only from the agent that claimed it.

Only hosts saved in Termius can be opened, never an address the agent chose. Text comes from the
terminal buffer, so there are no screenshots and no OCR.

> **Read [SECURITY.md](SECURITY.md) before using this.** It requires Termius to run with a
> debug port open, which exposes your decrypted vault to every process on the machine while it is open.

macOS only. Verified against Termius 10.1.3 (Electron 43.5.1); other versions are not blocked.
It relies on Termius internals that are not a public API, so a Termius update can break it.
This is not an official Termius project.

## What kind of MCP is this?

It is an **app-internals MCP over the Chrome DevTools Protocol (CDP)**: it drives a desktop
Electron app the way browser-automation MCPs drive a web page, but one level lower than the DOM.

| | Browser / DOM MCPs (Playwright, Puppeteer) | GUI / computer-use MCPs | termius-mcp |
|---|---|---|---|
| Transport | CDP or WebDriver | Screenshots, mouse and keyboard events | CDP (`Runtime.evaluate` on Termius' renderer) |
| Reads | DOM elements, accessibility tree | Pixels (OCR / vision) | Termius' React/Redux state and the xterm.js text buffer |
| Acts by | Clicking and typing into DOM elements | Moving the mouse, pressing keys on screen | Calling `terminal.input()` on the terminal object |
| Needs the tab on screen | Yes | Yes | No |
| Output is | Page text and element refs | A picture to interpret | Exact text, no OCR errors |

Why not the DOM: Termius draws the terminal on an xterm.js canvas, so the text is not in the DOM
at all, and a screenshot would have to be read back by OCR, where one wrong character in a path or
IP changes the meaning. So the server injects a small script (`bridge.js`) into the renderer,
locates the live objects through React internals, and reads and writes them directly.

What that means in practice:

- **Needs a debug port.** Termius must be started with `--remote-debugging-port`; see [SECURITY.md](SECURITY.md).
- **Tied to Termius internals.** No public API is used, so an app update can break it.
- **Not a general browser tool.** It refuses any page that is not Termius' own main window.
- **Not a remote-shell tool.** It cannot dial an address of its own: it uses tabs you already
  logged in, and `connect_host` opens only hosts saved in Termius, with Termius' own credentials.

## Features

| Area | What you get |
|---|---|
| Read | `list_hosts`, `list_keychain` (names only, whitelisted fields), `list_terminal_sessions`, `read_terminal` (screen, full scrollback, or only what is new since your last read) |
| Execute | `run_command` types one command, waits for the prompt to return, and returns that command's output and its exit code (echo, prompt and the command text stripped) |
| Several hosts at once | `run_on_host` connects, claims, runs and closes its tab by itself, over one host or a list of them, with per-host output and exit code, and optional repeat sampling |
| Root | `sudo=true` on `run_command`, `run_on_host` and `run_script`: Termius types its own saved password for the host; this server neither reads nor returns it |
| Files | `put_file` and `get_file` move a file without pasting it into a command line (base64 in chunks, md5 compared on both sides); `run_script` runs a multi-line script with no quoting to escape; `sftp_put` and `sftp_get` move bigger files over Termius' own SFTP |
| Low-level input | `send_text` (no Enter), `send_key` (enter, ctrl-c, ctrl-u, arrows, ...) |
| Connect | `connect_host` gives the calling session a tab for a **saved** host: it reuses a tab of that host that **this session's** earlier `connect_host` opened (and nobody else has claimed), and opens a new tab of the current window otherwise. Tabs a human or another session opened are never reused implicitly. The tab is claimed for the session, and a new one is probed for its OS, kernel, arch, shell and iproute2 version |
| Diagnosing a failed connect | The tab's own text is classified: nothing answered, refused port, rejected credentials, host-key prompt waiting, name does not resolve. A tab that printed nothing is reported as packets dropped on the way out |
| Multi-agent safety | `claim_terminal` / `release_terminal`; one input call per tab at a time; input refused when the tab list is incomplete (multiple windows) |
| Output filtering | ANSI stripped, trailing whitespace trimmed, blank runs collapsed, output over 200 lines keeps head and tail with an omitted-lines marker |
| Wide characters | Soft-wrapped rows are re-joined into logical lines; CJK and emoji are handled (verified with 130 wide characters across several rows) |
| Background tabs | Tabs are located through Termius' terminal pool, so tabs that are not on screen can be read and typed into (verified by simulation; see SECURITY.md) |
| Tool annotations | Read tools are marked read-only, `run_command` destructive, so a client can auto-approve only the safe ones |

Not included: opening a local terminal or a new window, connecting to an address that is not a saved host, resizing.

## Tools

| Tool | Kind | Description |
|---|---|---|
| `list_hosts(query?)` | read | Saved hosts: label, `user@address:port`, group, auth type (`key`/`password`/`none`), jump-host count, tags, and the OS a probe found or Termius recorded. `query` filters by label, address, group, tag or OS |
| `list_keychain()` | read | Identities (only whether a password exists), SSH key names, hardware key names, known-host key types |
| `list_terminal_sessions()` | read | Open tabs: id prefix, name, protocol, address, connection state, `active`, `background`, claim owner |
| `read_terminal(session?, lines=40, scrollback=false, new_only=false)` | read | Last `lines` lines of the screen, the whole history (capped at 200 lines), or only what appeared since this session's previous read of that tab |
| `connect_host(host, dry_run=false, wait=30, new_tab=false, probe=true)` | **execute** | For the saved host whose label equals `host` (case-insensitive): reuse a connected tab of that host that this session's previous `connect_host` opened and that is unclaimed or already yours, and claim it; otherwise open a new tab, wait up to `wait` s (max 120) for the connection and claim it. A tab held by another session is never taken and no duplicate is opened behind it (the call fails and names the holder). Several free tabs are ambiguous and fail. `new_tab=true` always opens a separate tab. `dry_run` opens and claims nothing and reports whether it would reuse or open. A new tab is probed for `os`, `kernel`, `arch`, `shell` and iproute2 version unless `probe=false`; a tab that never connects is classified from its own text |
| `close_terminal(sessions?)` | **execute** | With no arguments, closes nothing and lists the tabs that may be closed. With ids, closes those. Only tabs an agent opened, by this session or one that has ended; never one a human opened, one another session claimed, or one with a command running or text typed |
| `claim_terminal(session)` | claim | Take exclusive input rights on a tab |
| `release_terminal(session)` | claim | Give them up (only the owner can) |
| `send_text(text, session)` | input | Type text without pressing Enter; rejects newlines |
| `send_key(key, session)` | input | One control key from a fixed list |
| `run_command(command, session, timeout=30, sudo=false)` | **execute** | One command (no newlines), `timeout` 1-600 s. Returns the output and `exit=N`; the command text is not echoed back. `sudo=true` runs it as root, with Termius typing its own saved password |
| `run_on_host(hosts, command, timeout=60, sudo=false, repeat=1, interval=0, keep=false)` | **execute** | One command on one host or a list of up to 20, in a single call: connect (or reuse), claim, run, and close the tab it opened (a reused one is released). Per-host output and `exit=N`; a host that fails is reported and the rest still run. `repeat`/`interval` sample N times, round 1 across every host, then wait `interval` s. `keep=true` leaves the tabs open and claimed. With more than one result, each is also saved uncapped to `run-*.txt` in `TERMIUS_FILE_DIR` as its host finishes |
| `run_script(script \| local_path, host \| session, args, interpreter, timeout=120, sudo=false, keep=false)` | **execute** | Uploads a multi-line script to a temp file, runs it, removes it, returns output and `exit=N`. A `#!` line is honoured, otherwise `sh`, or `interpreter` names one |
| `put_file(remote_path, content \| local_path, host \| session, mode?, timeout=60, keep=false)` | **execute** | Writes a file on the host: base64'd here, typed in 1024-character chunks, decoded there, md5 compared on both sides. `mode` chmods it afterwards |
| `get_file(remote_path, host \| session, max_bytes=65536, timeout=60, inline=false, keep=false)` | **execute** | Copies a file to this machine (`TERMIUS_FILE_DIR`, 0600) and returns its path, size and md5; `inline=true` also returns small text. Anything over `max_bytes` is refused |
| `sftp_put(host, local_path, remote_path, mode?, overwrite=false, timeout=600)` | **execute** | Uploads a file of any size over Termius' SFTP screen, without a terminal tab. Written beside the target, size-checked, then renamed; an existing file is refused unless `overwrite=true`. Fills an empty pane and closes it again, or uses the one you have on that host. No sudo |
| `sftp_get(host, remote_path, max_bytes=1 GiB, timeout=600)` | **execute** | Downloads a file the same way to `TERMIUS_FILE_DIR` (0600) and returns its path and size |

`session` accepts an id prefix, a tab name (host label; `Local Terminal` for local tabs) or an
address, case-insensitively. When several tabs match, reading and typing use the
connected one this session has claimed, if there is exactly one; otherwise, and always for
`claim_terminal` and `release_terminal`, the call is refused and the matches are listed. With exactly
one open tab it may be omitted; with several, read tools fall back to the active tab but **input
tools and claims always require it**.

`run_command` reports the exit code as `exit=N`. When the command has not finished by `timeout`
(`timeout`) or looks like it is waiting for input (`waiting-for-input`, e.g. a password prompt it
did not create), there is no exit code yet and it returns `exit=?` with that status; follow up with
`read_terminal` and `send_key`. A command that did not finish also blocks the tab: the next
input call is refused until `send_key('ctrl-c')` has been seen to bring back a clean prompt.

## Input safety model

Input tools (`run_command`, `send_key`, `send_text`) pass these checks; any failure refuses the
call and **nothing is typed**.

1. **One window.** If more than one Termius main window is open, input and claims are refused
   (see [Multiple windows](#multiple-windows)).
2. **Explicit target.** With several tabs open the tab must be named; the active tab is never guessed.
3. **Per-tab call lock.** Only one input call per tab runs at a time, across processes. A second
   caller waits up to 5 s, then is refused rather than queued behind a long command.
4. **Claim.** The tab must be claimed by this session.
5. **Prompt check** (`run_command` only). The cursor must sit right after a prompt symbol and a
   space (`$ `, `% `, `# `, `> `, `❯ ` or the oh-my-zsh default) with nothing to its right, and
   the screen must stay unchanged for 0.3 s. If a command is still running, text is already
   typed, or a program is drawing (`Downloading... 45%`), the call is refused: keystrokes would
   otherwise land in the running program's stdin and be executed later at an unpredictable moment.
   This check only decides when it is safe to type; a command counts as finished when its
   exit-code marker comes back, not when a prompt is on screen.
6. **Echo check** (`run_command` only). The command is typed first and sent with Enter only
   after the echo has stopped changing; if it never settles, the line is cleared (ctrl-u) and nothing runs.
7. **Completeness check** (`run_command` and `run_on_host`). Only the unambiguous cases are
   refused before anything is typed: an unbalanced quote or escape, a trailing `|`, `&&`,
   `||`, `|&`, `<&`, `>>&`, `>&`, `&>` or `&>>`, and a `#` comment at the start of a word, which
   would swallow the exit-code marker. Everything else is left to the shell.
8. **Blocked tab.** A command that has not come back to its marker by `timeout`, or that is
   waiting for input, leaves the tab blocked. Every input tool refuses a blocked tab,
   including one blocked by another session, and only `send_key('ctrl-c')` is accepted. It
   unblocks only if the interrupt really returns the tab to a clean, unchanged prompt;
   otherwise it stays blocked. This, not a model of shell grammar, is what keeps the next
   command out of a continuation prompt or a program that is still running.

### sudo

`sudo=true` is two commands, not one.

1. **Validate.** `SUDO_PROMPT=<marker> sudo -v` runs on its own, where `<marker>` is random and
   belongs to that one call. When a line appears that **is** the marker, the server asks the bridge
   to type the password Termius has saved for that host, inside the renderer; the password is not
   read here and is not part of any return value.
2. **Run.** The command then goes through `sudo -n -- sh -c '<command>'`. `-n` cannot prompt, so
   nothing the command starts can be asked for a password at all.

Why the split: the marker is not a secret. `sudo -p <marker>` would put it in argv, where any
local account can read it off `ps` or `/proc/<pid>/cmdline`, and a program running under that sudo
could print the marker and be handed the password. `SUDO_PROMPT` lives in the environment of a
setuid binary, which other accounts cannot read, and validating first means none of the caller's
code is running at the moment the prompt is answered.

- The whole line must be the marker, not merely end with it, and a second marker line means sudo
  asked again.
- A rejected password is not typed again: the line is interrupted with ctrl-c and the call fails.
  Repeating it would spend login attempts on a password already known to be wrong, and
  `pam_faillock` locks the account at three. In `run_on_host`, a host that refused is skipped for
  the remaining rounds, matched on a case-folded label so `web-1` and `WEB-1` are one host.
- A host with no saved password is interrupted and reported, rather than left waiting at a prompt
  no one will answer.
- A prompt this server did not create is not answered and not left waiting either. If `sudoers`
  keeps PAM's own prompt (`passprompt_override` off) or a PAM module asks for something else (an
  OTP), the marker never appears; the line is interrupted and the call fails, so the next command
  cannot land in whatever was reading. Answer that host in Termius yourself.
- The command still runs through one `sh -c`, so the quoting rules are the same as without sudo.
  For anything longer than one line, use `run_script(sudo=true)`.

### Claims

A claim gives one agent session exclusive input rights on a tab. It exists because the per-call
lock cannot stop agent B from slipping a command between two calls of agent A
(`cd /srv/app`, then B's `cd /tmp`, then A's `rm -rf cache/`).

- The owner is the MCP server process. This assumes the client starts **one server process per
  agent session**; if a client shares one process between sessions, they share its claims.
- A claim ends when the owner calls `release_terminal`, when the owner process exits, or after 15
  minutes without an input call (`TERMIUS_CLAIM_IDLE`, longer than the 600 s `run_command` limit).
- Reads are never restricted. `list_terminal_sessions` shows who holds each tab.
- Only the owner can release. There is deliberately no tool to take over someone else's claim;
  a human can delete `<TERMIUS_LOCK_DIR>/<tab-id>.claim`.

### Multiple windows

The server talks to exactly one Termius renderer. With several main windows, the tabs of the
others are invisible, and a name like `web-1` could exist in two windows. So:

| Situation | Behaviour |
|---|---|
| Exactly one main window | Normal operation |
| More than one main window | `claim_terminal`, `run_command`, `send_key`, `send_text` are refused with `Nothing was sent.`, even for a tab that was claimed earlier |
| More than one main window, read tools | `read_terminal` and `list_terminal_sessions` still work and append a `WARNING:` that the view is partial |
| Window choice | The window with the lexicographically smallest target URL, so repeated calls hit the same one |
| Settings window, Termius background process, other Electron apps on the port | Ignored and not counted; only targets under `file:///Applications/Termius.app/` with `type=primary` are used |
| Tab ids | Session ids are unique across windows, so claims and locks (keyed by tab id) cannot collide |
| Different agent sessions | Claims and locks live in a fixed directory shared by all server processes, independent of each session's `TMPDIR` |

Whether Termius can show several *primary* windows at once was not observed on 10.1.3 (only
one `type=primary` target appeared); the guard exists so that if it does, input fails closed.

## Output filtering and what is never returned

`bridge.js` is injected into the Termius renderer, where the Redux store holds decrypted
passwords and private keys. Every bridge function returns **whitelisted fields only**; host and
keychain entries are never passed through as objects. Tests assert that planted secrets in the
host, identity, SSH key, hardware key and known-host records do not appear in any output.

## Setup

1. Start Termius with a debug port (see [SECURITY.md](SECURITY.md) first):

   ```bash
   osascript -e 'quit app "Termius"'; sleep 2
   open -na Termius --args --remote-debugging-port=9222
   ```

   Close it by quitting and starting Termius normally.

2. Add the server to your client. Every option needs [uv](https://docs.astral.sh/uv/), which
   installs the pinned dependencies on first run.

   **Claude Code, as a plugin.** Type this inside Claude Code; it asks for the debug port, what to
   do with new host keys, and which hosts the agent may open:

   ```
   /plugin install termius-mcp --marketplace deltaguita/termius-mcp
   ```

   **Claude Code, without the plugin:**

   ```bash
   claude mcp add termius -s user -- uvx --from git+https://github.com/deltaguita/termius-mcp termius-mcp
   ```

   **Codex**, in `~/.codex/config.toml`:

   ```toml
   [mcp_servers.termius]
   command = "uvx"
   args = ["--from", "git+https://github.com/deltaguita/termius-mcp", "termius-mcp"]
   ```

   Keep the `git+https://` address: this project is not published on PyPI, so a bare
   `uvx termius-mcp` would not run this code.

   **Any other client**, from a clone of this repository:

   ```json
   {
     "mcpServers": {
       "termius": {
         "command": "uv",
         "args": ["run", "--quiet", "--script", "/path/to/server.py"],
         "autoApprove": ["list_hosts", "list_keychain", "list_terminal_sessions", "read_terminal"]
       }
     }
   }
   ```

   Auto-approve only the read tools. Leave `connect_host`, `close_terminal`, `claim_terminal`, `release_terminal`,
   `send_text`, `send_key`, `run_command`, `run_on_host`, `run_script`, `put_file`, `get_file`,
   `sftp_put` and `sftp_get` on manual approval so a human sees each command before it runs.

3. Open the tabs you want the agent to use in Termius. Prefer a tab of its own over one you are typing in.

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `TERMIUS_CDP_PORT` | `9222` | Debug port |
| `TERMIUS_LOCK_DIR` | `/tmp/termius-mcp-locks-<uid>` | Claim and lock files; keep it identical for all agent sessions. Refused if it is a symlink, belongs to another user, or others can write to it |
| `TERMIUS_FILE_DIR` | `/tmp/termius-mcp-files-<uid>` | Where `get_file` and `sftp_get` write downloads and `run_on_host` its `run-*.txt` results (created 0700, files 0600). Same ownership check as the lock directory |
| `TERMIUS_LOCK_WAIT` | `5` | Seconds to wait for the per-tab call lock |
| `TERMIUS_SETTLE` | `0.3` | Seconds the screen must stay unchanged before `run_command` types |
| `TERMIUS_CLAIM_IDLE` | `900` | Seconds without an input call before a claim expires |
| `TERMIUS_HOSTKEY` | `ask` | A first-time host-key prompt while connecting: `ask` presses nothing and reports the fingerprint for you to verify, `add` presses "Add and continue", `once` presses "Continue". A changed key is never accepted |
| `TERMIUS_CONNECT_ALLOW` | unset | Comma-separated host labels `connect_host` may open; unset allows every saved host |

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
| `tests/test_packaging.py` | The script header, the package and the plugin agree on versions and dependencies |
| `tests/test_multi_window.py` | Window counting and selection, input/claims refused with several windows, partial-view warning on reads |
| `tests/bridge.test.js` | No secrets in `hosts`/`keychain`/`sessions`; pool lookup for unmounted tabs; no cross-tab delivery; wide-character row joining; cursor-position text for prompt detection; `connectHost` resolves a unique saved host, never opens a new window, never returns host data; `typeHostPassword` types the vault password into the tab and returns neither the password nor its length, reports a host that has none, and never takes the password or the identity of a different saved host that shares a label and address |
| `tests/smoke_package.py` | The built package starts and lists its tools (run by CI) |
| `tests/smoke_live.py` | End-to-end on a real local tab (12 checks, including a running progress line) |

Known limits that tests cannot remove (a REPL parked at `> ` looks like a prompt) are listed in
[SECURITY.md](SECURITY.md#limits-that-remain).

## How it works

`server.py` connects to Termius' renderer over the Chrome DevTools Protocol and injects
`bridge.js` (re-injected when its content hash changes). The bridge reads hosts and tabs from
the app's Redux store and finds each terminal through Termius' mediator pool
(`singletons.mediatorPool.mediatorMap`, keyed by session id, present whether or not the tab is on
screen), falling back to scanning mounted `.xterm` elements. It reads with `buffer.active.getLine()`
and types with `terminal.input()`; neither needs the tab to be visible.
