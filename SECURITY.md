# Security notes

## The debug port is the biggest risk

Termius must be started with `--remote-debugging-port`. While it is open, **any process on this
machine can connect to the Termius renderer and run JavaScript in it**, including reading the
decrypted vault (hosts, identities, passwords, private keys) that Termius keeps in renderer memory.
This is a larger exposure than anything the agent itself can do.

- Open it only when needed; quit and restart Termius normally afterwards.
- Never add it to a login item, launch agent or shell alias.
- The server binds nothing itself and only connects to `127.0.0.1:<port>`; it refuses any page
  that is not `file:///Applications/Termius.app/` with `type=primary`. Proxy settings are ignored
  for that connection, so terminal text is not sent to a proxy.

## What this protects against

| Threat | Protection |
|---|---|
| Agent reads credentials | Bridge returns whitelisted fields only; tested with planted secrets |
| Agent reads the host's password through `sudo=true` | Termius types it inside its own renderer; the bridge returns neither the password nor its length, and the server never holds it |
| A command harvesting that password with a prompt of its own | The password is answered during a `sudo -v` of its own, before the caller's command exists, and only for a line that IS this call's marker; the command itself then runs under `sudo -n`, which never prompts |
| Another local user reading the marker and forging the prompt | The marker goes in `SUDO_PROMPT`, not in `sudo -p`: a setuid binary's environment is not readable by other accounts, while its argv is |
| A wrong password retried until the account locks out | Typed once per call, and a host that refused it is skipped for the rest of a `repeat` run, matched on a case-folded label |
| A prompt this server did not create left waiting for the next command | PAM's own prompt or an OTP request is not answered and not left armed either: the line is interrupted and the call fails |
| A command reported as finished while it still has the terminal | Finished means the exit-code marker came back; a prompt on screen is not proof. A command that does not finish blocks the tab, and every input tool refuses it until ctrl-c is seen to restore a clean prompt |
| One host's password typed at another host's prompt | The bridge matches the saved host on `local_id` only, and refuses when that record has no password of its own |
| Agent connects to a host of its own choosing | `connect_host`, `run_on_host`, `sftp_put`, `sftp_get` and the `host=` tools open connections, but only to hosts already saved in Termius, with Termius' own credentials; `TERMIUS_CONNECT_ALLOW` narrows that to a list you set |
| Two agents typing into one tab at the same instant | Per-tab cross-process lock; second caller refused |
| Another agent inserting a command between yours (`cd` then `rm`) | Exclusive claims; input refused unless the calling session owns the tab |
| Typing into a program that is still running | `run_command` only sends when the cursor line is an empty prompt |
| Typing into the wrong host | Input tools require an explicit, unambiguous tab; no fallback to the active tab |
| Typing when part of the tab list is invisible (several windows) | Input and claims refused; reads warn that the view is partial |
| Multi-line paste executing several commands | `send_text` and `run_command` reject newlines |
| Another local account planting the lock or download directory in `/tmp` first | Both are refused if they are a symlink, belong to someone else, or others can write to them |
| Closing a tab someone is using | `close_terminal` closes only tabs an agent opened, whose session is this one or has ended, and refuses claimed, busy, blocked and split-view tabs. It cannot see background jobs, or that a human took over an idle tab: check the list first |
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
- **Prompt detection is a heuristic, and it is not the safety boundary.** `run_command` types only when (1) the cursor sits right
  after a prompt symbol plus a space (`$ # % > ❯`, or the oh-my-zsh default) with nothing to its
  right, and (2) the screen has not changed for 0.3 s. Output such as `Downloading... 45%`
  fails the first test (no space after the symbol); a live progress bar fails the second. It is
  still a guess about the foreground process: a program that parks the cursor after `> ` or `$ `
  and stays silent (a Python or SQL REPL, `read -p "x> "`) is mistaken for a shell prompt, so
  one command can be typed into it. What stops the *next* command is the blocked-tab state: a
  call that does not return to its exit-code marker blocks the tab, and only a ctrl-c that
  restores a clean, unchanged prompt unblocks it. A misread prompt therefore costs one
  timed-out command, not a command executed in the wrong place. Prompts that do not end in
  those symbols (or that end without a trailing space) are refused, which is safe but unusable.
- **Claim owner = server process.** If a client runs several agent sessions through one server
  process, they share claims. If a process id is reused by the OS after a crash, a stale claim can
  look alive until the 15-minute idle limit.
- **Claims are per tab id, not per window.** Several windows are refused rather than supported.
- **`connect_host` can open a session to any saved host.** It is the one tool that creates access
  rather than using an open tab. Only saved hosts are accepted (no free-form address), Termius'
  own identity is used, and a password prompt is never answered. A first-time host-key prompt
  ("authenticity ... can not be established") is left to you by default, and its fingerprint is
  returned in the tool output. `TERMIUS_HOSTKEY=add` presses "Add and continue" (trust on first
  use) and `once` presses "Continue", in both cases before anyone has checked the fingerprint. A
  changed-key warning is a different dialog and is never answered. The prompt is matched by the
  host's address; two prompts naming the same address are left to you. Keep the tool on manual approval, and set `TERMIUS_CONNECT_ALLOW` to the labels an agent may open. The new tab
  is found by diffing the tab list under a cross-process lock; if zero or several tabs match the
  host label it claims nothing.
- **`sudo=true` means root.** Which commands may run as root is not restricted here: that is the
  host's `sudoers` policy and your approval of the call. The protections above are about the
  password, not about what root then does. Keep the execute tools on manual approval.
- **`connect_host` types a command of its own.** Before returning a newly opened tab it runs one
  read-only probe line (`/etc/os-release`, `/etc/redhat-release`, `uname`, `$SHELL`, `ss -V`) to report
  the OS and userland. `probe=false` skips it. Two other things are typed that a caller did
  not write: an exit-code suffix (`; printf '\nkcrc-<nonce>=%s\n' $?`) on every command, and
  `sudo -v` ahead of a `sudo=true` call.
- **File transfer goes through the terminal.** `put_file` and `run_script` type the payload as
  base64 into the shell, and `get_file` reads it back the same way, so the contents pass through
  the tab: they land in the scrollback, and in Termius' own session log if it is on. Moving a
  secret this way leaves it there. The path is not restricted either: whatever the logged-in
  account may write, `put_file` may overwrite, and `run_script(sudo=true)` runs as root. Files are
  created under `umask 077` and a `mode` you ask for is applied after, so nothing is briefly
  world-readable; `run_script`'s temp file and the base64 staging file are removed even when the
  upload fails, but not when the tab is blocked by a command that did not finish: nothing more is
  typed there, and `run_script` names the file it left. `get_file` writes into `TERMIUS_FILE_DIR` (created 0700, files 0600) on this
  machine, where it stays until you delete it, under the remote file's own basename -- two hosts
  with a file of the same name overwrite each other there.
- **SFTP moves files without showing them.** `sftp_put` can send any file this account can read to
  any saved host, and `sftp_get` can fetch any file the login user can read; neither is limited by
  path, only by `TERMIUS_CONNECT_ALLOW`. Keep both on manual approval. The contents do not pass
  through the terminal or the conversation.
- **Command output is saved.** `run_on_host` with more than one result keeps the command line and the
  full output in `TERMIUS_FILE_DIR` (0600). They are removed after 7 days, at the next such call.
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
