# Tools

[README](../README.md) · [Configuration](configuration.md) · [How it works](how-it-works.md)

17 tools. Each section lists what the tool is for, its parameters with their defaults, what it
returns, and when it refuses.

| Kind | Tools |
|---|---|
| Read only, safe to auto-approve | `list_hosts`, `list_keychain`, `list_terminal_sessions`, `read_terminal` |
| By host, the usual choice | `run_on_host`, `run_script`, `put_file`, `get_file`, `sftp_put`, `sftp_get` |
| By tab, for several steps in one shell | `connect_host`, `run_command`, `send_text`, `send_key`, `claim_terminal`, `release_terminal`, `close_terminal` |

## Rules that apply to several tools

- **`host`** is the exact label of a host saved in Termius, ignoring case. An address is not accepted.
- **`session`** is an id prefix, a tab name or an address. If several tabs match, reading and typing
  use the connected one this session has claimed, if there is exactly one. Otherwise, and always for
  claiming and releasing, the call is refused and the matches are listed.
- **Leaving out `session`** works when one tab is open. With several, read tools use the active tab;
  input tools refuse.
- **Give `host` or `session`, not both,** to `run_script`, `put_file` and `get_file`.
- **`keep`**: a tab opened by a `host` call is closed when the call ends, and a reused one is
  released. `keep=true` leaves it open and claimed, which is faster for several calls in a row.
  A tab whose command did not finish stays open either way.
- **`exit=N`** is the real exit code. `exit=?` means there is none yet: the command timed out or is
  waiting for input.
- **A blocked tab**: a command that did not finish blocks its tab. Only `send_key("ctrl-c")` is
  accepted, until it brings back a clean prompt.
- **`sudo=true`** makes Termius type the password it has saved for that host. See
  [sudo](how-it-works.md#sudo).

## Run commands

### `run_on_host`

One command on one host or up to 20, in a single call. It connects, runs and cleans up by itself.

| Parameter | Default | Meaning |
|---|---|---|
| `hosts` | required | A host label or a list of them |
| `command` | required | One line; use `run_script` for more |
| `timeout` | `60` | Seconds per host |
| `sudo` | `false` | Run as root |
| `repeat`, `interval` | `1`, `0` | Take N samples: a round across every host, then a wait of `interval` seconds |
| `keep` | `false` | Leave the tabs open and claimed |

Returns the output and `exit=N` of each host. Hosts run one after another, never in parallel, and one
that fails does not stop the rest. Output is capped per host. With more than one result, each is also
saved in full to `run-*.txt` in `TERMIUS_FILE_DIR` as soon as its host is done.

```text
run_on_host(hosts=["web-1", "web-2"], command="df -h /")
```

### `run_script`

A multi-line script, with no quoting to escape. It is uploaded to a temporary file, run and removed.

| Parameter | Default | Meaning |
|---|---|---|
| `script` or `local_path` | one required | The text, or a file on this machine |
| `host` or `session` | one required | Where to run it |
| `args` | `""` | Appended to the command line |
| `interpreter` | from `#!`, else `sh` | For example `python3` |
| `timeout` | `120` | Seconds |
| `sudo`, `keep` | `false` | As above |

Returns the output and `exit=N`. If it does not finish in time it is left running, and the output so far
comes back with the path of the temporary file.

### `run_command`

One command in a tab this session has claimed. Use it when steps depend on each other, such as `cd`
followed by a build.

| Parameter | Default | Meaning |
|---|---|---|
| `command` | required | One line |
| `session` | the only tab | The tab |
| `timeout` | `30` | 1 to 600 seconds |
| `sudo` | `false` | Run as root |

Returns the output and `exit=N`. Refuses, with nothing typed, when the tab is not at an empty prompt or
the command is visibly incomplete, such as an open quote.

## Copy files

| | `put_file`, `get_file` | `sftp_put`, `sftp_get` |
|---|---|---|
| Good for | Configs, scripts, small text | Anything bigger |
| Travels through | The terminal, as base64 | Termius' SFTP screen |
| Contents in the scrollback | Yes, as base64 | No |
| Check | md5 on both sides | Size |
| Existing remote file | Overwritten | Refused unless `overwrite=true` |

### `put_file`

| Parameter | Default | Meaning |
|---|---|---|
| `remote_path` | required | Path on the host |
| `content` or `local_path` | one required | The text, or a file on this machine |
| `host` or `session` | one required | Where to write it |
| `mode` | none | Such as `755`, applied afterwards |
| `timeout`, `keep` | `60`, `false` | As above |

### `get_file`

| Parameter | Default | Meaning |
|---|---|---|
| `remote_path` | required | Path on the host |
| `host` or `session` | one required | Where to read it |
| `max_bytes` | `65536` | A bigger file is refused |
| `inline` | `false` | Also return the text, up to 4096 bytes |
| `timeout`, `keep` | `60`, `false` | As above |

Saves the file in `TERMIUS_FILE_DIR` and returns its local path, size and md5.

### `sftp_put`

| Parameter | Default | Meaning |
|---|---|---|
| `host` | required | Host label |
| `local_path` | required | A file on this machine |
| `remote_path` | required | Full path of the file; its folder must exist |
| `mode` | none | Such as `755` |
| `overwrite` | `false` | Replace an existing file, keeping its mode; the login user becomes its owner |
| `timeout` | `600` | Seconds |

The file is written next to the target, checked for size, then renamed, so an interrupted upload never
leaves half a file under the real name. It uses an empty SFTP pane and closes it afterwards, or the pane
you already have on that host. If both panes are in use, it refuses. There is no sudo: upload to
`/tmp`, then move the file with `run_command(sudo=true)`.

### `sftp_get`

| Parameter | Default | Meaning |
|---|---|---|
| `host` | required | Host label |
| `remote_path` | required | Full path of the file |
| `max_bytes` | 1 GiB | A bigger file is refused |
| `timeout` | `600` | Seconds |

Saves the file in `TERMIUS_FILE_DIR` and returns its local path and size. An earlier download of the same
name is replaced.

## Look around

### `list_hosts`

Saved hosts: label, address, port, user, group, tags, kind of login and OS. `query` filters by label,
address, group, tag or OS.

### `list_keychain`

Names of identities, SSH keys, hardware keys and known hosts. Never a password or a key. No parameters.

### `list_terminal_sessions`

Open tabs with id, name, address and connection state, who has claimed each, and whether an agent opened
it. No parameters.

### `read_terminal`

| Parameter | Default | Meaning |
|---|---|---|
| `session` | the active tab | The tab |
| `lines` | `40` | Last lines of the screen |
| `scrollback` | `false` | The whole history, capped at 200 lines |
| `new_only` | `false` | Only what appeared since this session last read the tab |

The tab does not need to be on screen or claimed.

## Work in one tab

### `connect_host`

Opens a tab on a saved host and claims it.

| Parameter | Default | Meaning |
|---|---|---|
| `host` | required | Host label |
| `dry_run` | `false` | Report what would happen, open nothing |
| `wait` | `30` | Seconds to wait for the connection, at most 120 |
| `new_tab` | `false` | Open a new tab even when one could be reused |
| `probe` | `true` | Report OS, kernel, architecture, shell and iproute2 version |

- Reuses a tab only if this session opened it and nobody else has claimed it, never one a human opened.
- When a connection fails, it says why: no answer, refused port, rejected login, unknown name, or a
  host-key prompt that is waiting for you.

### `close_terminal`

Without arguments it closes nothing and lists the tabs that may be closed. With `sessions` (one id or a
list) it closes those.

Refuses a tab that a human opened, that another session has claimed, whose opening session is still
running, that is busy or blocked, or that is in a split view. A tab left by an ended session is also kept
while it is on screen. A background job cannot be seen and may end with its tab.

### `claim_terminal`

Takes exclusive input rights on the tab `session`. Refused while another live session holds it. A claim
ends when it is released, when the owner exits, or after 15 minutes without input.

### `release_terminal`

Gives up the claim on the tab `session`. Only the owner can.

### `send_text`

Types `text` into the tab `session` without pressing Enter. Newlines are refused.

### `send_key`

Sends one `key` to the tab `session`: `enter`, `tab`, `esc`, `backspace`, `ctrl-c`, `ctrl-d`, `ctrl-u`,
`ctrl-l`, `ctrl-z`, `ctrl-r`, `up`, `down`, `left`, `right`, `q`, `y` or `n`.
