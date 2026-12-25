# termius-mcp

English · [繁體中文](README.zh-TW.md) · [简体中文](README.zh-CN.md)

**Let your AI agent work on your servers through the Termius you already use.** No new SSH client and no
credentials to hand over: the agent types into your Termius tabs, and you watch it happen.

**And spend far fewer tokens doing it.** Your agent gets clean text instead of screenshots: a short command
costs [73–99% fewer tokens](#built-to-save-tokens).

Ask for things like:

> Check disk usage on web-1, web-2 and db-1, and tell me which one is worst.
>
> Restart nginx on web-1 with sudo, then confirm it came back up.
>
> Upload build.tar.gz to staging and run the deploy script.

## Built to save tokens

An agent working Termius by itself has to look at screenshots: Termius draws the terminal on a canvas, so
the page holds 344,000 characters of HTML and **not one character of your command's output**. termius-mcp
reads the terminal's own text and returns only the result.

| Command | One screenshot | termius-mcp | Saved |
|---|---|---|---|
| `uptime` | 1,363–4,752 tokens | **55 tokens** | **96–99%** |
| `systemctl status ssh` | 1,363–4,752 tokens | **277 tokens** | **80–94%** |
| `df -h` | 1,363–4,752 tokens | **363 tokens** | **73–92%** |

- **74% fewer characters.** Over five commands, re-reading the whole tab each time took 98,314 characters.
  termius-mcp returned 25,225.
- **Only what matters.** Color codes, repeated blank lines, the prompt and the echoed command are removed.
- **Long output is capped.** At most 200 lines come back, start and end, with a note of how many were left out.

Measured on a real host; [method and limits](docs/how-it-works.md#token-use).

| | |
|---|---|
| Platform | macOS, tested with Termius 10.1.3 |
| Works with | Claude Code, Codex and other MCP clients |
| Needs | [uv](https://docs.astral.sh/uv/) |

> [!WARNING]
> Termius has to run with a debug port open. While it is open, **any program on your Mac can read your
> decrypted hosts, passwords and private keys**. Read [SECURITY.md](SECURITY.md) first, and restart
> Termius normally when you are done.

It relies on Termius internals that are not a public API, so a Termius update can break it. This is not an
official Termius project.

## Install

**1. Restart Termius with a debug port.** This ends your current connections, so save your work first.

```bash
osascript -e 'quit app "Termius"'; sleep 2
open -na Termius --args --remote-debugging-port=9222
```

**2. Add the server to your AI tool.**

Claude Code, as a plugin (type this inside Claude Code):

```text
/plugin install termius-mcp --marketplace deltaguita/termius-mcp
```

Claude Code, without the plugin:

```bash
claude mcp add termius -s user -- uvx --from git+https://github.com/deltaguita/termius-mcp termius-mcp
```

Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.termius]
command = "uvx"
args = ["--from", "git+https://github.com/deltaguita/termius-mcp", "termius-mcp"]
```

Other clients:

```json
{
  "mcpServers": {
    "termius": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/deltaguita/termius-mcp", "termius-mcp"]
    }
  }
}
```

Keep the `git+https://` address. This project is not on PyPI, so a bare `uvx termius-mcp` would not run
this code.

**3. Check that it works.** Ask your agent: *"List my Termius hosts."* You should see your saved hosts.

## What it can do

- **Real exit codes.** Every finished command returns its output and `exit=N`, not a guess from the screen.
- **Several hosts in one call.** One command on up to 20 saved hosts, with a result for each.
- **sudo without sharing the password.** Termius types its own saved password; the agent never sees it.
- **Scripts and files.** Run multi-line scripts, and copy small or large files both ways.
- **Tidy tabs.** Tabs opened for a task are closed afterwards, and older leftovers can be listed and closed.
- **Several agents, one Termius.** A tab takes input only from the agent that claimed it.
- **Exact text.** Output comes from the terminal buffer, even for tabs in the background. No screenshots, no OCR.

It cannot connect to an address that is not saved in Termius, or open a local terminal.

## Which tool to use

| I want to… | Use | Good to know |
|---|---|---|
| Run a command on one or more hosts | `run_on_host` | Connects and closes its tabs by itself |
| Run a multi-line script | `run_script` | No quoting to escape |
| Copy a small text or config file | `put_file`, `get_file` | Goes through the terminal, checked with md5 |
| Copy a large file | `sftp_put`, `sftp_get` | Never overwrites a remote file unless told to |
| Find a host or an open tab | `list_hosts`, `list_terminal_sessions` | Search by name, group, tag or OS |
| See which keys and logins are saved | `list_keychain` | Names only |
| Read what is on a tab | `read_terminal` | Can return only what is new |
| Take several steps in the same shell | `connect_host`, then `run_command` | Keeps the directory and environment |
| Answer a prompt or press ctrl-c | `send_text`, `send_key` | |
| Use a tab that is already open | `claim_terminal`, `release_terminal` | Keeps other agents out |
| Clean up old tabs | `close_terminal` | Without arguments it only lists them |

Parameters, return values and refusals: [docs/tools.md](docs/tools.md).

## Safety

- **Approve what runs.** Auto-approve only `list_hosts`, `list_keychain`, `list_terminal_sessions` and
  `read_terminal`. Keep the rest on manual approval.
- **Limit the hosts.** Set `TERMIUS_CONNECT_ALLOW` to the ones the agent may open.
- **New host keys are yours to accept.** The agent reports the fingerprint and waits for you.
- **Nothing is typed blindly.** Input is refused if the tab is busy, ambiguous or claimed by someone else.
- **Do not type in a tab the agent is using.** Your keystrokes would mix with its own.

Details: [SECURITY.md](SECURITY.md) and [how the input checks work](docs/how-it-works.md#input-safety-model).

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `TERMIUS_CONNECT_ALLOW` | every saved host | Host names the agent may open, separated by commas |
| `TERMIUS_HOSTKEY` | `ask` | First-time host keys: `ask` leaves them to you, `add` accepts and remembers, `once` accepts this time. A changed key is never accepted |
| `TERMIUS_CDP_PORT` | `9222` | Debug port |

All settings: [docs/configuration.md](docs/configuration.md).

## Troubleshooting

| What you see | What to do |
|---|---|
| `debug port 9222 is not open` | Quit Termius and start it again as in step 1. Opening it from the Dock does not open the port |
| `a first-time host-key prompt … is waiting` | Check the fingerprint and answer the prompt in Termius, then ask the agent to try again |
| `tab … is blocked` | A command did not finish. Let the agent send `ctrl-c`, or finish it yourself |
| `both panes of Termius' SFTP screen are in use` | Close one pane in Termius' SFTP screen |
| It stopped working after a Termius update | [Open an issue](https://github.com/deltaguita/termius-mcp/issues) with your Termius version |

## More

[Tools](docs/tools.md) · [Settings](docs/configuration.md) · [How it works](docs/how-it-works.md) ·
[Development](docs/development.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [MIT license](LICENSE)
