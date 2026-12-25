# How it works

[README](../README.md) · [Tools](tools.md) · [Security](../SECURITY.md)

`server.py` connects to Termius' renderer over the Chrome DevTools Protocol and injects
`bridge.js` (re-injected when its content hash changes). The bridge reads hosts and tabs from
the app's Redux store and finds each terminal through Termius' mediator pool
(`singletons.mediatorPool.mediatorMap`, keyed by session id, present whether or not the tab is on
screen), falling back to scanning mounted `.xterm` elements. It reads with `buffer.active.getLine()`
and types with `terminal.input()`; neither needs the tab to be visible.

`sftp_put` and `sftp_get` use the app's own SFTP screen: they fill an empty pane through the hosts list,
then copy with that pane's SFTP client inside the renderer. File contents never pass through this server.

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

- **Needs a debug port.** Termius must be started with `--remote-debugging-port`; see [SECURITY.md](../SECURITY.md).
- **Tied to Termius internals.** No public API is used, so an app update can break it.
- **Not a general browser tool.** It refuses any page that is not Termius' own main window.
- **Not a remote-shell tool.** It cannot dial an address of its own: it uses tabs you already
  logged in, and `connect_host` opens only hosts saved in Termius, with Termius' own credentials.

## Token use

The figures in the README were measured on 2026-12-25 with version 0.5.0, Termius in a 1299×800 window
(41 terminal rows) and a Debian 13 host. Five commands ran one after another in a new tab.

| Command | Lines returned | Characters returned | Tokens returned | Whole tab, characters |
|---|---|---|---|---|
| `uptime` | 1 | 92 | 55 | 1,048 |
| `df -h` | 13 | 723 | 363 | 1,814 |
| `systemctl status ssh --no-pager -n 0` | 11 | 527 | 277 | 2,423 |
| `ls -la --color=always /etc` | 185 | 10,375 | 6,125 | 12,878 |
| `journalctl -k -n 1000 --no-pager` | 200, capped | 13,508 | 7,849 | 80,151 |

- **Tokens returned** were counted by Claude Opus 5.5.
- **A screenshot** is calculated, not measured, from
  [Anthropic's image formula](https://platform.claude.com/docs/en/build-with-claude/vision): 1,363 tokens
  for the window at 1299×800, 4,752 at full Retina resolution. It counts one screenshot per command and
  leaves out the clicks and typing around it.
- **Whole tab** is the tab's full text after that command, so it includes the earlier ones. That is what an
  agent pays if it re-reads the tab every time. Most of the 74% comes from the last command, where the cap
  leaves lines out.
- **The page itself** was 344,715 characters of HTML. Neither it, the visible page text nor the
  accessibility tree contained the output.

What the figures do not say:

- **Long, dense output saves little.** 185 lines cost 6,125 tokens here and about 6,800 as five screenshots
  at 1299×800. Filter on the host (`grep`, `tail`) to save more.
- **The tool definitions cost tokens too:** about 6,500 with the server instructions, in a client that loads
  them all at the start. A client that loads tools on demand pays for the ones it uses.
- **Plain `ssh` is not the comparison.** An agent that can already run `ssh` in a shell gets similar text.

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
