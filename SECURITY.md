# Security notes

## The debug port is the biggest risk

Termius must be started with `--remote-debugging-port`. While it is open, **any process on this
machine can connect to the Termius renderer and run JavaScript in it**, including reading the
decrypted vault (hosts, identities, passwords, private keys) that Termius keeps in renderer memory.
This is a larger exposure than anything the agent itself can do.

- Open it only when needed; quit and restart Termius normally afterwards.
- Never add it to a login item, launch agent or shell alias.
- The server binds nothing itself and only connects to `127.0.0.1:<port>`; it refuses any page
  that is not `file:///Applications/Termius.app/` with `type=primary`.

## What this protects against

| Threat | Protection |
|---|---|
| Agent reads credentials | Bridge returns whitelisted fields only; tested with planted secrets |
| Agent reads the host's password through `sudo=true` | Termius types it inside its own renderer; the bridge returns neither the password nor its length, and the server never holds it |
| A command harvesting that password with a prompt of its own | Only a prompt carrying this call's random marker is answered; a program's own `Password:` is left alone |
| A wrong password retried until the account locks out | Typed once; the line is interrupted with ctrl-c and the call fails |
| Agent opens connections of its own | No such tool; it can only use tabs you opened and logged in |
| Two agents typing into one tab at the same instant | Per-tab cross-process lock; second caller refused |
| Another agent inserting a command between yours (`cd` then `rm`) | Exclusive claims; input refused unless the calling session owns the tab |
| Typing into a program that is still running | `run_command` only sends when the cursor line is an empty prompt |
| Typing into the wrong host | Input tools require an explicit, unambiguous tab; no fallback to the active tab |
| Typing when part of the tab list is invisible (several windows) | Input and claims refused; reads warn that the view is partial |
| Multi-line paste executing several commands | `send_text` and `run_command` reject newlines |
| Stale claim blocking a tab forever | Claim dies with its process, or after 15 idle minutes |
| A crashed agent leaving a lock | Locks are `flock`s, released by the kernel when the process dies |
| Unattended execution | Execute and input tools are not read-only; clients should require approval for them |

## Limits that remain

- **Debug port.** See above. Not mitigated by this server.
- **Same-user processes.** Claim and lock files are plain files owned by your user (directory mode
  0700). Malware running as you can forge them, or skip this server and use the debug port directly.
  They coordinate cooperating agents; they are not a security boundary.
- **A human typing in Termius.** Claims and locks only serialise MCP callers. If you type into a
  claimed tab, your keystrokes mix with the agent's. The prompt check catches half-typed text,
  but not a command you submit at the same moment.
- **Prompt detection is a heuristic.** `run_command` types only when (1) the cursor sits right
  after a prompt symbol plus a space (`$ # % > ❯`, or the oh-my-zsh default) with nothing to its
  right, and (2) the screen has not changed for 0.3 s. Output such as `Downloading... 45%`
  fails the first test (no space after the symbol); a live progress bar fails the second. It is
  still a guess about the foreground process: a program that parks the cursor after `> ` or `$ `
  and stays silent (a Python or SQL REPL, `read -p "x> "`) is mistaken for a shell prompt, so
  the next `run_command` would type into it. Prompts that do not end in those symbols (or that
  end without a trailing space) are refused, which is safe but unusable. Read the screen after
  a `timeout` status, and interrupt with `send_key('ctrl-c')` before reusing the tab.
- **Claim owner = server process.** If a client runs several agent sessions through one server
  process, they share claims. If a process id is reused by the OS after a crash, a stale claim can
  look alive until the 15-minute idle limit.
- **Claims are per tab id, not per window.** Several windows are refused rather than supported.
- **`connect_host` can open a session to any saved host.** It is the one tool that creates access
  rather than using an open tab. Only saved hosts are accepted (no free-form address), Termius'
  own identity is used, and a password prompt is never answered. A first-time host-key prompt
  ("authenticity ... can not be established") is answered per `TERMIUS_HOSTKEY` (default `add` =
  "Add and continue", trust on first use) and the fingerprint is returned in the tool output. A
  changed-key warning is a different dialog and is never answered. The prompt is matched by the
  host's address; two prompts naming the same address are left to you. Set `TERMIUS_HOSTKEY=ask`
  to answer nothing. Keep the tool on manual approval, and set `TERMIUS_CONNECT_ALLOW` to the labels an agent may open. The new tab
  is found by diffing the tab list under a cross-process lock; if zero or several tabs match the
  host label it claims nothing.
- **`sudo=true` means root.** Which commands may run as root is not restricted here: that is the
  host's `sudoers` policy and your approval of the call. The protections above are about the
  password, not about what root then does. Keep the execute tools on manual approval.
- **`connect_host` types a command of its own.** Before returning a newly opened tab it runs one
  read-only probe line (`/etc/os-release`, `/etc/redhat-release`, `uname`, `$SHELL`, `ss -V`) to report
  the OS and userland. It is the only command this server sends that a caller did not ask for.
  `probe=false` skips it.
- **File transfer goes through the terminal.** `put_file` and `run_script` type the payload as
  base64 into the shell, and `get_file` reads it back the same way, so the contents pass through
  the tab: they land in the scrollback, and in Termius' own session log if it is on. Moving a
  secret this way leaves it there. The path is not restricted either, and with `sudo=true` a write
  can land anywhere on the host. `run_script`'s temp file is created 0700 under `/tmp` and removed
  afterwards; `get_file` writes into `TERMIUS_FILE_DIR` (directory 0700, files 0600) on this
  machine, where it stays until you delete it.
- **Termius internals.** `bridge.js` depends on Termius' React and xterm structure; an update can
  break it. Breakage shows up as errors (`terminal not found`, `Termius state store not found`),
  not as typing into the wrong place, because input is addressed by session id and verified
  against the terminal's own id.
- **Audit trail.** Termius' own session logs are encrypted and kept by the client, so they are not
  an audit trail you can rely on. The record of what ran is the agent conversation. For
  compliance-grade auditing use server-side controls (bastion, SSM Session Manager, IAP) that do
  not depend on which client is used.
- **Background tabs are verified by simulation only.** On Termius 10.1.3 a tab moved to the
  background (or the Hosts screen) keeps its terminal element mounted, so a truly unmounted tab
  was never observed. The pool lookup is tested against a fake and by hiding the DOM from the
  bridge, not against a real unmounted tab.
- **No terms-of-service review.** Whether Termius permits driving its app this way has not been checked.
