# Changelog

## 0.5.0 - 2026-12-25

### Changed
- **`run_on_host`, `run_script`, `put_file` and `get_file` close the tab they opened** when they are
  done, instead of leaving it for a reuse that only the same process could make. `keep=true` leaves
  it open and claimed. A tab they reused, or whose command did not finish, stays open.
- Those tools run the read-only probe of `connect_host` once on a host nothing is known about.
- **`TERMIUS_HOSTKEY` defaults to `ask` instead of `add`.** A first-time host key is no longer
  accepted for you: connecting reports the fingerprint and returns, and the next call uses the same
  tab once you have answered in Termius. Set `TERMIUS_HOSTKEY=add` for the old behaviour.
- In `ask` mode a waiting host-key prompt is named, with its fingerprint, by every tool that
  connects. It used to go unnoticed, and an empty tab could be reported as dropped packets.

### Fixed
- A command sent right after connecting could be refused because the login message was still being
  printed. Connecting now waits for the prompt.
- An error from the debug protocol itself was read as an empty answer.
- Traffic to the debug port ignores proxy settings. With `HTTP_PROXY` or a system proxy set and
  loopback not excluded, the tab list and the websocket that carries terminal text could go to
  the proxy.
- The lock and download directories are refused when they are a symlink, belong to another user, or
  can be written by others. Their default names in `/tmp` are predictable, so another local account
  could create them first. If you set `TERMIUS_LOCK_DIR` or `TERMIUS_FILE_DIR` to a symlink or a
  group-writable directory, change it: tools that use claims, including
  `list_terminal_sessions`, now fail there.
- `run_script` that did not finish by `timeout` returned only "tab is blocked": its cleanup hit the
  block and replaced the output. It now returns the output so far, says the script may still be
  running, and names the temp file left on the host. A failed cleanup no longer hides a result, and
  a failed upload names the staging file it could not remove.
- A name shared by several tabs lists only those tabs, not every open one, and reading or typing
  resolves to the connected one this session has claimed when there is exactly one.
- Leaving out `session` with many tabs open names at most 8 of them.
- `run_on_host` no longer says tabs were released when it opened none.
- `run_on_host` counts a host whose command did not finish as such, not as `ok`.
- `get_file` creates its local copy as 0600 rather than tightening it after writing.

### Added
- `sftp_put` and `sftp_get`: files of any size over Termius' own SFTP screen, with its saved
  credentials and no terminal tab. An upload is written beside the target, checked for size and then
  renamed, and an existing file is refused unless `overwrite=true`. A pane in use is never taken.
- `run_on_host` with more than one result also writes each one, uncapped, to a `run-*.txt` in
  `TERMIUS_FILE_DIR` as soon as that host is done. Its own files older than 7 days are removed.
- What a probe finds out about a host (OS, kernel, shell) is remembered per label and address.
  `list_hosts` shows it, and a command that exits with 2 or more names it.
- `list_hosts` shows tags, and `query` also searches tags and OS.
- `close_terminal(sessions)`: closes tabs agents opened and are done with. Without arguments it only
  lists them, including those left by sessions that have ended.
- A Claude Code plugin, and a Python package so `uvx --from git+https://...` works without a clone.
- CI on Linux: both test suites, then the built package is started and asked for its tools.
- A shorter README, in English, Traditional Chinese and Simplified Chinese. The details moved to `docs/`.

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
- `sudo=true` on `run_command`, `run_on_host` and `run_script`, in two steps. First
  `SUDO_PROMPT=<per-call marker> sudo -v` on its own; when a line appears that IS that marker,
  Termius types its own saved password for the host inside its renderer. Then the command runs
  under `sudo -n -- sh -c`, which cannot prompt at all. The password is never read by this server
  and never returned. The marker goes in the environment rather than in `sudo -p`, because argv is
  readable by every local account and a program running under that sudo could otherwise print the
  marker and be handed the password; validating first also means none of the caller's code is
  running when the prompt is answered. A rejected password is not typed a second time (ctrl-c, then
  an error), a host that refused it is skipped for the rest of a `repeat` run, and a host with no
  saved password is interrupted instead of left hanging at the prompt. A prompt this server did
  not create -- `sudoers` keeping PAM's own prompt, or a PAM module asking for an OTP -- is not
  answered, and the line is interrupted rather than left waiting, so the next command cannot be
  typed into whatever was reading. The prompt is recognised by counting how many times the marker
  appears on its own line, not by a flag: typing the password leaves sudo's prompt on screen while
  PAM is still deciding, and a flag read that as a second prompt and refused a correct password on
  any host that took longer than one poll. A refusal is remembered per host under a case-folded
  label, so `["web-1", "WEB-1"]` in one call is one host and one attempt.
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
  returns `exit=?` with a status. The code comes from a `; printf '\nkcrc-<nonce>=%s\n' $?` suffix
  that is parsed out of the output again; the nonce is per call, so a command whose own output
  prints a marker-shaped line cannot be read as an exit code.
- A command the shell could not finish on its own is no longer recognised by a model of shell
  grammar. Only the unambiguous cases are refused before anything is typed: one ending in `|`,
  `&&`, `||`, `|&`, `<&`, `>>&`, `>&`, `&>` or `&>>`, an unbalanced quote or escape, and a comment at
  the start of a word. `|&`, `<&` and `>>&` matter because the exit-code suffix would become
  part of a pipeline or a redirection instead of reporting the command: `echo foo |&` used to
  come back as a successful `exit=0`, and `echo foo >>&` created a file named `printf`.
  Everything else is typed, and the safety boundary is the tab state rather than the command
  text. A command that has not printed its exit-code marker by `timeout`, or that is waiting
  for input, blocks the tab: `run_command`, `send_text` and `send_key` refuse it, including
  from another session, and only `send_key('ctrl-c')` is accepted. The block lifts only when
  the interrupt is seen to restore a clean, unchanged prompt. The marker is a 0600 file per
  tab id, so it survives the MCP process and is swept when the tab closes. A command that
  leaves the shell in a continuation prompt (`if true; then echo x`), prints the current PS1
  and keeps running, or is a heredoc therefore costs one timed-out call and a ctrl-c, instead
  of a command executed in the wrong place. Valid commands that the old grammar checks
  refused -- `echo in`, `echo {`, `echo $((1<<2))`, `echo "foo"#bar` -- now run.
- A command is only called finished when its exit-code marker comes back. A prompt on screen is
  not proof on its own: zsh's named continuation prompts (`quote> `, `heredoc> `) and the bare
  `> ` of bash and sh are no longer read as prompts, and a command that prints the current PS1
  and keeps running (`printf "$PS1"; sleep 3`) used to be reported as finished while it still had
  the terminal. A background `&` keeps working: the marker follows it without the `;`.
- Only a claim that the call itself created is released. `connect_host` followed by `run_on_host`
  or `put_file(host=...)` on the same host used to leave the caller's own tab unclaimed, and
  another session could take it in the gap.
- `get_file` compares md5 as well as the byte count. base64 is decoded leniently, so a character
  the terminal mangled was dropped silently and a same-length corruption read as a clean transfer.
  Only the first `n` bytes are ever read and checksummed, so a file being appended to (any log)
  no longer fails on the bytes that arrived in between.
- A transfer step with no exit code is a failure rather than a pass: without one there is no
  evidence it worked, and `chmod` failing used to be reported as `(mode 755)`.
- Files are written under `umask 077` and a `mode` is applied after, so a payload is never briefly
  world-readable on a host whose default umask is 022. `run_script`'s temp file and the base64
  staging file are removed even when the upload fails.
- `remote_path`, `mode`, `args` and `interpreter` reject newlines, as `run_command` already did.
- Nothing is swept from the lock directory while more than one Termius main window is open: a tab
  alive in the window this server cannot see is indistinguishable from a tab that is gone. A
  marker is only collected when its tab has no live claim -- a claim written since the tab list
  was read belongs to a session working in that tab right now, and taking its `.opened` would
  stop `_reuse_tab` recognising the tab and open a duplicate behind it.
- `interpreter` is split into words and each quoted, so `interpreter="python3 -u"` is a command
  with a flag rather than a file of that name.
- A `host=` transfer that opens a tab which never connects releases the claim it just made,
  instead of leaving it on the tab for the fifteen-minute idle window.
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
- `typeHostPassword` could type the password of a different saved host that happened to share a
  label and address, including giving a key-only host the password of a root account; the saved
  record is matched on `local_id` only, and a record with no password of its own is refused rather
  than substituted.
- Output read back from a two-line prompt (powerlevel10k, starship, Kali) is dropped with the
  rest of the prompt, instead of reaching `put_file` as the host's md5 or `get_file` as its size.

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
