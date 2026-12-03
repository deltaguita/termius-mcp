# Changelog

## 0.4.0 - 2026-12-03

### Added
- `run_on_host(hosts, command, timeout, sudo, repeat, interval, keep)`: runs one command on one or
  several saved hosts in a single call, connecting (or reusing a tab), claiming, running and
  releasing by itself, so no `connect_host` / `claim_terminal` / `run_command` /
  `release_terminal` round trips are needed. Each host reports its own output and exit code; a host
  that fails is reported and the others still run. Hosts are done one at a time, never in parallel,
  so a command cannot land in the wrong tab. `repeat` / `interval` take N samples: round 1 across
  every host, then wait `interval` seconds and start the next round. At most 20 hosts per call.
- `put_file(remote_path, content | local_path, host | session, mode)` and
  `get_file(remote_path, host | session, max_bytes=65536, inline)`: file transfer without pasting
  the payload into a command line. Content is base64'd here, typed in chunks of 1024 characters and
  decoded there, and md5 is compared on both sides. Downloads land in `TERMIUS_FILE_DIR`
  (`/tmp/termius-mcp-files-<uid>`, mode 0700) as 0600 files, and `get_file` returns the path, size
  and md5 instead of the contents, so a large file cannot flood the conversation.
- `run_script(script | local_path, host | session, args, interpreter, sudo)`: uploads a multi-line
  script, runs it, removes it again, and returns its output and exit code. A `#!` line is honoured;
  otherwise `sh` runs it, or `interpreter` names one.
- `sudo=true` on `run_command`, `run_on_host` and `run_script`: the command runs under
  `sudo -p <per-call marker> -- sh -c`, and when that marker appears Termius types its own saved
  password for the host inside its renderer. The password is never read by this server and never
  returned. Only a prompt this server created is answered, never a program's own `Password:`. A
  rejected password is not typed a second time (ctrl-c, then an error), and a host with no saved
  password is interrupted instead of left hanging at the prompt.
- `connect_host` probes a new tab and reports `os`, `kernel`, `arch`, `shell` and the iproute2
  version, so commands can be written for the userland that is really there (`probe=false` skips
  it). `/etc/os-release`, `/etc/redhat-release` and `uname` are tried in turn.
- `read_terminal(new_only=true)` returns only what appeared since this session's previous read of
  that tab, so polling a long command costs the new output instead of the whole screen again.
- A failed connect is classified from the tab's own text: nothing answered, a refused port,
  rejected credentials, a host-key prompt still waiting, or a name that does not resolve. A tab
  that printed nothing at all is read as packets being dropped on the way out, because Termius
  writes every other kind of failure into the tab.
- `list_hosts` shows the OS Termius has recorded for a host, when it has one.

### Changed
- `run_command` returns the command's exit code as `exit=N` and no longer repeats the command text
  back, so `; echo RC=$?` and success markers are unnecessary. A command that did not finish
  returns `exit=?` with a status. The code comes from a `; printf '\nkcrc=%s\n' $?` suffix that is
  parsed out of the output again.
- Marker files in the lock directory are created 0600 (`.opened` was 0644) by an atomic write, and
  markers for tabs Termius no longer has are swept on every connect. A `.lock` is deleted only when
  `flock` shows that nobody holds it.
- Tool descriptions carry the mechanics only; reuse, host-key, credential and output policy moved to
  the server instructions, which a client loads once (`connect_host`: 1,033 -> 592 characters).
- A session id that matches no tab says that Termius mints a new id whenever it reconnects a host,
  and names at most 8 candidate tabs, this session's own first, instead of every open tab.

### Fixed
- `md5sum < f | cut -d' ' -f1 || md5 -q f` took its exit status from `cut`, so on a host without
  `md5sum` it exited 0 with empty output and the BSD fallback never ran: a transfer reported as
  verified had compared nothing. Replaced with a `command -v md5sum` branch.
- The host probe loaded `/etc/os-release` with a bare `.`, which is a special-builtin error in a
  POSIX shell and ends the whole shell, so a host without that file (CentOS 6) returned no facts
  at all.
- `echo -` prints an empty line in zsh, which dropped the `iproute2=none` field.
- `get_file` could decode a truncated download and return half a file that looked intact; the
  byte count is compared and invalid base64 is reported as such.
- The per-tab row counter used by `new_only` grew without bound; it is swept with the markers.

## 0.3.0 - 2026-10-13

### Changed
- `connect_host` reuses a tab that the same session's earlier `connect_host` opened, instead of always
  opening a new one. Opened tabs are recorded in the lock directory (`<tab id>.opened`) and shown by
  `list_terminal_sessions` as `opened by agent`. Tabs a human or another session opened are never
  reused implicitly. A reusable tab must be unclaimed or claimed by the calling session; one claimed
  by another session is never taken and no duplicate is opened. Several free tabs are refused as
  ambiguous. New parameter `new_tab` forces a separate tab.

## 0.2.0 - 2026-10-12

### Added
- `connect_host(host, dry_run, wait)`: opens a saved Termius host in a new tab of the current
  window and claims the tab for the calling session. Only saved host labels are accepted; no
  free-form address, no new window. Refused while several main windows exist. One connect at a
  time across all MCP processes. `TERMIUS_CONNECT_ALLOW` limits which labels may be opened.
- First-time host-key prompts are answered automatically (`TERMIUS_HOSTKEY`, default `add` =
  "Add and continue"; `once` = "Continue"; `ask` = press nothing). The prompt is matched by the
  host's address, the fingerprint is returned in the tool output, and a changed-key warning or
  two prompts naming the same address are never answered. Password prompts are never answered.
- `tests/test_connect.py` and `answerHostKey` / `connectHost` tests in `tests/bridge.test.js`.

### Changed
- `connect_host` passes Termius' own live Host object to its connect function (the Redux copy
  lacks the getters it needs and made a real connect fail with a `TypeError`).

## 0.1.0 - 2026-10-08

### Added
- Tools: `list_hosts`, `list_keychain`, `list_terminal_sessions`, `read_terminal`,
  `claim_terminal`, `release_terminal`, `run_command`, `send_key`, `send_text`.
- Input safety: per-tab claims (a tab accepts input only from the session that claimed it),
  cross-process per-tab lock, prompt check before typing, multi-window guard.
- Terminals are found through Termius' mediator pool first, so tabs that are not on screen are
  reachable; the DOM scan is the fallback.
- Secrets are never returned: hosts, keychain and sessions output are whitelisted fields only.

### Fixed
- The prompt check no longer treats a progress line ending in `%`, `$`, `#` or `>` as a shell
  prompt (cursor must follow "symbol + space" and the screen must be still).
- `run_command` completion uses the same cursor-position check.
