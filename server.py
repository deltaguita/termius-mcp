#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==1.27.0", "websockets==17.2"]
# ///
"""Minimal MCP server that drives an already-open Termius session over CDP.

Termius must run with its debug port open:
    open -na Termius --args --remote-debugging-port=9222

Output is filtered before it reaches the model: ANSI stripped, trailing
whitespace and blank runs collapsed, long output capped. Host / keychain
listings are whitelisted field by field -- the Termius renderer holds
decrypted passwords and keys, and none of them are ever returned.
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import base64
import binascii
import re
import shlex
import stat
import time
import urllib.request
import uuid
from pathlib import Path

import websockets
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

PORT = int(os.environ.get("TERMIUS_CDP_PORT", "9222"))
TERMIUS_ORIGIN = "file:///Applications/Termius.app/"
BRIDGE = (Path(__file__).parent / "bridge.js").read_text()
BRIDGE_ID = hashlib.sha1(BRIDGE.encode()).hexdigest()[:12]

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[=>()][0-9A-Za-z]?")
PROMPT_TAIL = re.compile(r"[$#%>❯]\s*$")
# oh-my-zsh robbyrussell ("➜  ~", "➜  repo git:(main) ✗"). Its prompt ends in a
# directory name, so only a FULL-line match counts: anything typed after it breaks it.
PROMPT_OMZ = re.compile(r"^➜ +\S+( git:\([^)]*\))?( ✗)?$")


# zsh names its continuation prompt after what it is waiting for ("quote> ", "heredoc> ").
# Each one ends in "> " and would otherwise read as an idle shell.
PROMPT_PS2 = re.compile(r"^(quote|dquote|bquote|heredoc(\s+\S+)?|pipe|cmdand|cmdor|cursh"
                        r"|array|math|subst|else|then|do|if|while|for|case|select|repeat"
                        r"|until|func|brace|continue)>\s*$")


def _is_prompt(line: str) -> bool:
    # A line that is nothing but ">"s is bash's and sh's continuation prompt. A real PS1
    # carries something of its own (a user, a host, a path), so this costs nothing and
    # keeps the next command out of an unfinished one.
    stripped = line.strip() if line else ""
    if not line or re.fullmatch(r">+", stripped) or PROMPT_PS2.match(stripped):
        return False
    return bool(PROMPT_TAIL.search(line) or PROMPT_OMZ.match(line))


def _at_prompt(read: dict) -> bool:
    """Cursor is parked right after a prompt: the cursor row's text up to the cursor ends
    in a space, is the end of the (trimmed) prompt line, and that line looks like a prompt.
    Output such as "Downloading... 45%" fails: no space after the symbol."""
    line = ANSI.sub("", read["prompt_line"]).rstrip()
    before = ANSI.sub("", read.get("before_cursor", ""))
    return (_is_prompt(line) and before.endswith(" ")
            and bool(before.strip()) and line.endswith(before.rstrip()))
MAX_LINES = 200
HINT_TABS = 8

KEYS = {
    "enter": "\r", "tab": "\t", "esc": "\x1b", "backspace": "\x7f",
    "ctrl-c": "\x03", "ctrl-d": "\x04", "ctrl-u": "\x15", "ctrl-l": "\x0c",
    "ctrl-z": "\x1a", "ctrl-r": "\x12",
    "up": "\x1b[A", "down": "\x1b[B", "right": "\x1b[C", "left": "\x1b[D",
    "q": "q", "y": "y", "n": "n",
}

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
TYPE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
EXEC = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)
CLAIM = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                        openWorldHint=False)

# The policy every tool shares lives here, not repeated in each tool description: a
# description long enough to bury "it already claimed the tab for you" costs a reader
# who then calls claim_terminal for nothing.
INSTRUCTIONS = """\
Drives an already-open Termius app over its debug port. Termius holds the credentials;
this server never reads or returns one.

Reaching a host
- Files: put_file / get_file go through the terminal and suit small ones (configs, scripts).
  For anything bigger use sftp_put / sftp_get, which use Termius' SFTP screen.
- run_on_host is the one-call path: it connects (or reuses a tab), claims, runs, and
  closes the tab it opened, for one host or several. Prefer it over connect_host +
  claim_terminal + run_command + release_terminal. For several calls in a row on one
  host, connect_host first (or keep=true) and close_terminal at the end.
- connect_host ALREADY CLAIMS the tab it gives you. claim_terminal is only for adopting
  a tab a human or another session opened.
- Only saved hosts, by their exact label; no free-form address, and no second window
  (tabs in another main window are invisible to this server).

Tabs and claims
- A tab this session opened and nobody else holds is reused; a tab a human or another
  session opened is never taken implicitly, and one claimed by another session is never
  taken at all. Hosts are worked one at a time, so a command cannot land in the wrong tab.
- A claim ends with release_terminal, when this process exits, or after 15 idle minutes.
- Tabs stay open until closed. When your work is done, close_terminal the ones you opened.
  Called with no arguments it lists tabs left by sessions that have ended; close those only
  after the human has seen the list and agreed.
- Tab ids change when Termius reconnects a host; list_terminal_sessions re-reads them.

Credentials and host keys
- Login uses Termius' saved identity, key and jump hosts. A first-time host-key prompt
  is left to the human by default (TERMIUS_HOSTKEY=ask): give them the fingerprint, and
  call again once they have answered it in Termius. A CHANGED key is never accepted. A login password prompt is not answered: read it and ask the human.
- sudo=true is the one place a secret moves, and Termius types its own saved password
  inside its renderer: it is never read here and never returned. It is answered during
  a `sudo -v` of its own, before your command exists, and only for a line that IS this
  call's prompt marker -- never a program's own "Password:". Your command then runs
  under `sudo -n`, which cannot prompt at all. A refused password is not typed again:
  three tries lock the account on most hosts.

Output costs
- Every result is the output only, with an exit code; the command is not echoed back.
- Output is capped. Reduce on the host (grep, awk, tail, sort | uniq -c, md5sum) rather
  than returning everything; get_file for a whole file, read_terminal(new_only=true)
  when polling.
- run_script and put_file take multi-line text as-is: do not fold a script into one
  command line or base64 it yourself.
"""

mcp = FastMCP("termius", instructions=INSTRUCTIONS)


# ---------- CDP plumbing ----------------------------------------------------

# The debug port is on this machine, and what crosses it is terminal text. Both clients
# follow HTTP_PROXY / the macOS proxy settings unless told not to, which would hand that
# text to the proxy (or fail as "port is not open"), so neither may ever look.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _target_ws() -> tuple[str, int]:
    """(websocket url, number of Termius main windows on the port).

    The tools only ever talk to ONE renderer. With several main windows the others'
    tabs are invisible, so the caller must know there is more than one and refuse to
    type. The window is picked by sorted URL so repeated calls hit the same one."""
    try:
        targets = json.load(_DIRECT.open(
            f"http://127.0.0.1:{PORT}/json/list", timeout=3))
    except OSError:
        raise RuntimeError(
            f"Termius debug port {PORT} is not open. Start it with: "
            f"osascript -e 'quit app \"Termius\"'; open -na Termius --args "
            f"--remote-debugging-port={PORT}")
    # Refuse anything that is not Termius' own primary window.
    primary = sorted((t for t in targets
                      if t.get("url", "").startswith(TERMIUS_ORIGIN)
                      and "type=primary" in t.get("url", "")),
                     key=lambda t: t["url"])
    if not primary:
        raise RuntimeError(f"Port {PORT} is open but no Termius main window is on it.")
    return primary[0]["webSocketDebuggerUrl"], len(primary)


class Page:
    def __init__(self) -> None:
        self.ws = None
        self.n = 0
        self.windows = 1

    async def __aenter__(self):
        url, self.windows = _target_ws()
        self.ws = await websockets.connect(url, max_size=64 * 1024 * 1024, proxy=None)
        if await self.eval("window.__kcId || null") != BRIDGE_ID:
            await self.eval(BRIDGE)
            await self.eval(f"window.__kcId = {json.dumps(BRIDGE_ID)}")
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()

    async def eval(self, expr: str):
        self.n += 1
        await self.ws.send(json.dumps({
            "id": self.n, "method": "Runtime.evaluate",
            "params": {"expression": expr, "returnByValue": True, "awaitPromise": True},
        }))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") != self.n:
                continue
            if "error" in msg:              # e.g. a promise that can never settle
                raise RuntimeError("Termius did not answer: "
                                   + str((msg["error"] or {}).get("message", "unknown error")))
            res = msg.get("result", {})
            if "exceptionDetails" in res:
                d = res["exceptionDetails"]
                text = (d.get("exception") or {}).get("description") or d.get("text")
                raise RuntimeError(str(text).splitlines()[0])
            return res.get("result", {}).get("value")

    async def call(self, fn: str, *args):
        return await self.eval(f"window.__kc.{fn}({', '.join(json.dumps(a) for a in args)})")


# ---------- filtering -------------------------------------------------------

def _clean(lines: list[str]) -> list[str]:
    out, blank = [], False
    for ln in lines:
        ln = ANSI.sub("", ln).rstrip()
        if not ln:
            if blank:
                continue
            blank = True
        else:
            blank = False
        out.append(ln)
    while out and not out[-1]:
        out.pop()
    while out and not out[0]:
        out.pop(0)
    return out


def _cap(lines: list[str], limit: int) -> str:
    if len(lines) <= limit:
        return "\n".join(lines)
    head = limit // 4
    tail = limit - head
    omitted = len(lines) - limit
    return "\n".join(lines[:head] + [f"... [{omitted} lines omitted — aggregate on the "
                                     f"remote side (grep/awk/tail) to see less] ..."] + lines[-tail:])


def _window_warning(page: Page) -> str:
    if page.windows <= 1:
        return ""
    return (f"WARNING: {page.windows} Termius main windows are open; only one is visible "
            "to this server, so tabs in the others are not listed. Close the extra "
            "windows to type.")


async def _resolve(page: Page, session: str | None, strict: bool = False,
                   prefer_mine: bool = True) -> dict:
    # strict = the caller is about to type (or claim). Never type while part of the
    # tab list is invisible: a name that matches one tab here may exist twice.
    if strict and page.windows > 1:
        raise RuntimeError(_window_warning(page) + " Nothing was sent.")
    sessions = await page.call("sessions")
    if not sessions:
        raise RuntimeError("No open Termius session. Open one in Termius first.")
    if session:
        key = session.lower()
        exact = [s for s in sessions
                 if key in (s["id"].lower(), (s["name"] or "").lower(),
                            (s["title"] or "").lower(), (s["address"] or "").lower())]
        hits = exact or [s for s in sessions if s["id"].lower().startswith(key)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            # Input only ever works on a tab this session has claimed, so when exactly one
            # of the namesakes is ours there is nothing left to guess. Claiming and
            # releasing pass prefer_mine=False: "claim the other web-1" is a real request,
            # and answering it with the one already held would misdirect what follows.
            mine = [s for s in hits if prefer_mine and s["connected"]
                    and _mine(_read_claim(s["id"]))]
            if len(mine) == 1:
                return mine[0]
            # List the namesakes only. Naming every open tab here read as if they had all
            # matched, and sent the caller looking for a fuzzy match that does not exist.
            raise RuntimeError(f"{len(hits)} open tabs match {session!r}, so nothing was "
                               "done. Pass one id instead: " + _tab_hint(hits))
        # An id that looks like a tab id but matches nothing is almost always a tab id
        # that has aged out: Termius mints a new one when it reconnects a host, and the
        # old one keeps looking plausible, so say it instead of leaving a lookup to it.
        stale = (re.fullmatch(r"[0-9a-fA-F]{6,}(-[0-9a-fA-F-]*)?", session))
        hint = (" Tab ids change whenever Termius reconnects a host, so one from earlier "
                "in the conversation goes stale; use a host NAME, or re-read the ids with "
                "list_terminal_sessions." if stale else "")
        raise RuntimeError(f"{session!r} matches no session.{hint} Open: " + _tab_hint(sessions))
    if len(sessions) == 1:
        return sessions[0]
    # Input tools must name the target: falling back to the active tab would send
    # keystrokes to whichever host the human last clicked, with no warning.
    active = [s for s in sessions if s["active"]]
    if not strict and len(active) == 1:
        return active[0]
    raise RuntimeError("Several sessions are open; pass `session`: "
                       + _tab_hint(sessions))


# Fixed path, NOT tempfile.gettempdir(): KiroCrew gives every session its own
# TMPDIR, so a TMPDIR-based lock dir would never be shared between sessions.
LOCK_DIR = Path(os.environ.get("TERMIUS_LOCK_DIR", f"/tmp/termius-mcp-locks-{os.getuid()}"))
LOCK_WAIT = float(os.environ.get("TERMIUS_LOCK_WAIT", "5"))
# run_command requires the screen to stay unchanged this long before it types.
SETTLE = float(os.environ.get("TERMIUS_SETTLE", "0.3"))


def _private_dir(path: Path, env: str) -> Path:
    """`path`, created 0700 if missing, refused unless only this user can put files in it.

    The defaults are predictable names in /tmp, so another local account can create one
    first, as a directory of its own or as a symlink. It could then forge claims, clear a
    blocked tab, or choose where a download lands. mkdir(exist_ok=True) accepts all of
    that. Once the directory is ours and closed to writers, its contents are ours too."""
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        why = "is not a real directory"
    elif st.st_uid != os.getuid():
        why = "belongs to another user"
    elif st.st_mode & 0o022:
        why = "is writable by other users"
    else:
        return path
    raise RuntimeError(f"{path} {why}, so it cannot be trusted. Remove it, fix its "
                       f"permissions, or point {env} at a directory of your own.")


def _lock_dir() -> Path:
    """Every claim, lock and marker path is built from this, reads included: a forged
    marker is as harmful to read as a redirected one is to write."""
    return _private_dir(LOCK_DIR, "TERMIUS_LOCK_DIR")


@contextlib.asynccontextmanager
async def _tab_lock(s: dict):
    """One input call per tab at a time. Every KiroCrew session spawns its own MCP
    process, so an asyncio.Lock would only cover one of them: use flock on a file per
    tab id, which the kernel releases even if the process dies mid-call. Wait briefly
    (a short send_key finishing), then refuse rather than queue behind a long command.
    Humans typing in Termius are not covered -- this only serialises MCP callers."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", s["id"])
    fd = os.open(_lock_dir() / f"{safe}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if loop.time() >= deadline:
                    raise RuntimeError(f"session {s['name']} is busy with another input call "
                                       "(run_command / send_key / send_text); nothing was sent. "
                                       "Check with read_terminal and retry.") from None
                await asyncio.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ---------- tab claims ------------------------------------------------------
# A call-level lock cannot stop session B from slipping a command between two of
# session A's calls (A: `cd /srv/app`, B: `cd /tmp`, A: `rm -rf cache/`). So an
# input tool only works on a tab THIS process has claimed. One MCP process per
# KiroCrew session, so the process is the owner; a claim dies with its process or
# after CLAIM_IDLE seconds without an input call from the owner.

# Longer than run_command's 600 s cap, so a claim cannot expire while its owner's
# command is still running (the timer is refreshed when the call starts).
CLAIM_IDLE = int(os.environ.get("TERMIUS_CLAIM_IDLE", "900"))
OWNER = {"pid": os.getpid(), "token": uuid.uuid4().hex,
         # The per-session scratch dir is the only human-recognisable session handle here.
         "session": Path(os.environ.get("TMPDIR", "?").rstrip("/")).name}


@contextlib.contextmanager
def _claims_mutex():
    fd = os.open(_lock_dir() / "claims.mutex", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)      # held for a file read/write only
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _claim_path(tab_id: str) -> Path:
    return _lock_dir() / (re.sub(r"[^A-Za-z0-9_-]", "_", tab_id) + ".claim")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _read_claim(tab_id: str) -> dict | None:
    """The live claim on a tab, or None if unclaimed / owner gone / idle too long."""
    try:
        c = json.loads(_claim_path(tab_id).read_text())
    except (FileNotFoundError, ValueError):
        return None
    if not _alive(int(c.get("pid", 0))) or time.time() - c.get("last", 0) > CLAIM_IDLE:
        return None
    return c


def _write_json(path: Path, payload: dict, tmp_suffix: str) -> None:
    """Atomic, and 0600 from the moment it exists. These files name the owning session
    and its token: not a credential, but an ownership handle, and no other account on
    the machine has any business reading it."""
    tmp = path.with_suffix(tmp_suffix)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(payload))
    except BaseException:
        os.unlink(tmp)
        raise
    os.replace(tmp, path)


def _write_claim(tab_id: str, since: float | None = None) -> None:
    now = time.time()
    _write_json(_claim_path(tab_id), {**OWNER, "since": since or now, "last": now}, ".tmp")


def _opened_path(tab_id: str) -> Path:
    return _lock_dir() / (re.sub(r"[^A-Za-z0-9_-]", "_", tab_id) + ".opened")


def _mark_opened(tab_id: str) -> None:
    """Record that connect_host (not a human) opened this tab, so list_terminal_sessions
    can say whose it is and _reuse_tab can tell it apart from a human's tab. Outlives the
    opener (reuse still needs a token match), and is swept when the tab goes away."""
    _write_json(_opened_path(tab_id),
                {"session": OWNER["session"], "token": OWNER["token"],
                 "pid": OWNER["pid"], "at": time.time()}, ".otmp")


def _read_opened(tab_id: str) -> dict | None:
    try:
        return json.loads(_opened_path(tab_id).read_text())
    except (FileNotFoundError, ValueError):
        return None


# ---------- dirty tabs ------------------------------------------------------
# A command that did not come back to a marker leaves the tab in an unknown state: the
# shell may be at a continuation prompt, a program may still own the foreground, or the
# marker may simply have been swallowed by a comment. The next line typed into that tab
# can run somewhere nobody meant it to, so the tab is blocked until a human-visible
# interrupt (ctrl-c) is seen to return it to a clean prompt. The marker is a file, not
# process memory, because every KiroCrew session has its own MCP process and a tab is
# reused across them.
def _dirty_path(tab_id: str) -> Path:
    return _lock_dir() / (re.sub(r"[^A-Za-z0-9_-]", "_", tab_id) + ".dirty")


def _mark_dirty(tab_id: str, reason: str) -> None:
    _write_json(_dirty_path(tab_id), {"reason": reason, "at": time.time()}, ".dtmp")


def _dirty_reason(tab_id: str) -> str | None:
    try:
        return json.loads(_dirty_path(tab_id).read_text()).get("reason")
    except (FileNotFoundError, ValueError, AttributeError):
        return None


def _clear_dirty(tab_id: str) -> None:
    _dirty_path(tab_id).unlink(missing_ok=True)


def _dirty_message(s: dict, reason: str) -> str:
    return (f"tab {s['name']} is blocked: {reason}. Nothing was typed. Send "
            f"send_key('ctrl-c', session='{s['id'][:8]}') to interrupt it; the tab "
            "becomes usable again once it is back at a clean prompt.")


def _raise_if_dirty(s: dict) -> None:
    reason = _dirty_reason(s["id"])
    if reason:
        raise RuntimeError(_dirty_message(s, reason))


def _mine(c: dict | None) -> bool:
    return bool(c) and c.get("token") == OWNER["token"]


def _tab_hint(sessions: list[dict]) -> str:
    """Name a few candidate tabs, not every one of them. A vault worked for a while has
    dozens of tabs open, and spelling them all out turns one wrong id into a wall of
    text -- the cost this server exists to avoid. This session's own tabs come first:
    they are the ones the caller almost certainly meant."""
    ordered = sorted(sessions, key=lambda s: not _mine(_read_opened(s["id"])))
    shown = ordered[:HINT_TABS]
    out = ", ".join(f"{s['name']} ({s['id'][:8]})" for s in shown)
    rest = len(ordered) - len(shown)
    return out + (f", and {rest} more (list_terminal_sessions)" if rest else "")


def _describe(c: dict) -> str:
    return (f"session {c.get('session')} (pid {c.get('pid')}), "
            f"idle {int(time.time() - c['last'])}s of {CLAIM_IDLE}s")


def _require_claim(s: dict) -> None:
    """Refuse input unless this process holds the tab; refresh the idle timer."""
    with _claims_mutex():
        c = _read_claim(s["id"])
        if not _mine(c):
            who = f"claimed by {_describe(c)}" if c else "not claimed"
            raise RuntimeError(f"session {s['name']} is {who}; nothing was sent. "
                               "Call claim_terminal first"
                               + (" or wait for it to be released." if c else "."))
        _write_claim(s["id"], c["since"])


def _touch_claim(s: dict) -> None:
    with _claims_mutex():
        c = _read_claim(s["id"])
        if _mine(c):
            _write_claim(s["id"], c["since"])


# A per-tab marker is named after a Termius tab id (a uuid); claims.mutex and
# connect.lock are not and must survive the sweep.
TAB_STEM = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F-]{4,}$")


def _sweep_markers(sessions: list[dict], partial: bool = False) -> None:
    """Delete markers for tabs Termius no longer has. Nothing expires these files on its
    own: a session that ends leaves its .opened and .lock behind, and they accumulate
    (63 files, some two days old, before this existed). Best effort -- a sweep must never
    fail the call it is folded into.

    `partial` means the tab list is known to be incomplete (more than one Termius main
    window), and then nothing is swept: a tab that is alive in the window this server
    cannot see looks exactly like a tab that is gone."""
    if partial:
        return
    try:
        live = {s["id"] for s in sessions}
        stale = [f for f in _lock_dir().iterdir()
                 if f.suffix in (".opened", ".claim", ".lock", ".dirty")
                 and TAB_STEM.match(f.stem) and f.stem not in live]
    except (OSError, RuntimeError):         # RuntimeError: _private_dir refused it
        return
    for gone in [t for t in _LAST_ROW if t not in live]:
        _LAST_ROW.pop(gone, None)           # same reason: nothing else ever drops these
    for f in stale:
        try:
            if f.suffix == ".lock":
                # Only when nobody holds it. Unlinking a held lock file would let the
                # next caller create a fresh inode and two callers each believe they
                # hold the tab -- exactly what the lock exists to prevent.
                fd = os.open(f, os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    f.unlink(missing_ok=True)
                except BlockingIOError:
                    continue
                finally:
                    os.close(fd)
            else:
                # A live claim means the tab is not gone at all: it was opened after the
                # tab list this sweep ran against was read, and a session is working in
                # it right now. Taking its .claim would free a tab someone holds; taking
                # its .opened would make _reuse_tab stop recognising the tab, so the next
                # connect_host opens a duplicate.
                with _claims_mutex():
                    c = _read_claim(f.stem)     # None once dead or idled out
                    if c is None or _mine(c):
                        f.unlink(missing_ok=True)
        except OSError:
            continue


# ---------- tools -----------------------------------------------------------

@mcp.tool(annotations=READ)
async def list_hosts(query: str | None = None) -> str:
    """List saved Termius hosts: label, address, port, group, username, auth type.
    Passwords and keys are never included. `query` filters by label, address, group, tag
    or OS. OS, kernel and shell are what the last connection found."""
    async with Page() as p:
        hosts = await p.call("hosts")
    known = _all_facts()
    if query:
        q = query.lower()
        hosts = [h for h in hosts
                 if any(q in str(v or "").lower() for v in (
                     h["label"], h["address"], h["group"], h.get("os"), *h.get("tags", []),
                     _facts_text(_known_facts(h["label"], h["address"], known))))]
    rows = [f"{h['label']}\t{h['username'] or '-'}@{h['address']}:{h['port'] or 22}"
            f"\tgroup={h['group'] or '-'}\tauth={h['auth']}"
            + (f"\tjump={h['jump_hosts']}" if h["jump_hosts"] else "")
            + (f"\ttags={','.join(h['tags'])}" if h.get("tags") else "")
            # Worth having before choosing commands: what a probe found, or else the OS
            # Termius itself has recorded.
            + ("\t" + (_facts_text(_known_facts(h["label"], h["address"], known))
                       or f"os={h['os'] or '?'}")).replace("\tos=?", "")
            for h in hosts]
    return "\n".join(rows) or "(no hosts)"


CONNECT_WAIT_MAX = 120


def _connect_allowed(label: str) -> bool:
    """TERMIUS_CONNECT_ALLOW (comma separated labels) limits connect_host. Unset = any
    saved host; the client's per-call approval is then the only gate."""
    raw = os.environ.get("TERMIUS_CONNECT_ALLOW", "").strip()
    if not raw:
        return True
    return label.strip().lower() in {x.strip().lower() for x in raw.split(",") if x.strip()}


def _hostkey_mode() -> str:
    """TERMIUS_HOSTKEY: what connect_host does with a first-time host-key prompt.
    ask (default) = press nothing and report the fingerprint; add = press "Add and
    continue" (trust on first use, key remembered so a later change is NOT
    auto-accepted); once = press "Continue"."""
    m = os.environ.get("TERMIUS_HOSTKEY", "ask").strip().lower()
    return m if m in ("add", "once", "ask") else "ask"


@contextlib.asynccontextmanager
async def _connect_lock(name: str = "connect.lock", what: str = "connect_host call",
                        wait: float = 30):
    """One connect at a time across all MCP processes: the new tab is found by diffing
    the tab list, so two simultaneous connects could each take the other's tab."""
    fd = os.open(_lock_dir() / name, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if loop.time() >= deadline:
                    raise RuntimeError(f"another {what} is in progress; "
                                       "nothing was opened. Retry shortly.") from None
                await asyncio.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _reuse_tab(sessions: list[dict], want: str, label: str, claim: bool) -> dict | None:
    """(a connected tab of host `want` this session opened and may use, whether THIS call
    created its claim), claimed if `claim`. Own claim first, then an unclaimed one.
    (None, False) = no tab of that host at all (open one). Raises when tabs exist but
    cannot be used safely, so the caller never opens a duplicate behind another session's
    back. The second element decides who may release: a claim the caller already held is
    not this call's to give away."""
    # Only tabs THIS session opened through connect_host. A tab a human opened, or one another
    # session opened, is never taken implicitly (claim_terminal does that, explicitly).
    tabs = [s for s in sessions if (s["host"] or "").lower() == want and s["connected"]
            and (_read_opened(s["id"]) or {}).get("token") == OWNER["token"]]
    if not tabs:
        return None, False
    with _claims_mutex():
        claims = {t["id"]: _read_claim(t["id"]) for t in tabs}
        mine = [t for t in tabs if _mine(claims[t["id"]])]
        free = [t for t in tabs if not claims[t["id"]]]
        pick = mine or free
        if len(pick) == 1:
            t = pick[0]
            held = bool(claims[t["id"]])         # already ours before this call
            if claim:
                _write_claim(t["id"], claims[t["id"]]["since"] if claims[t["id"]] else None)
            return t, not held
        if len(pick) > 1:
            ids = ", ".join(t["id"][:8] for t in pick)
            raise RuntimeError(f"{len(pick)} tabs of {label} are available ({ids}); nothing was "
                               "opened or claimed. Pick one with claim_terminal, or pass "
                               "new_tab=true.")
        held = "; ".join(f"{t['id'][:8]} by {_describe(claims[t['id']])}" for t in tabs)
        raise RuntimeError(f"every connected tab of {label} is claimed by another session "
                           f"({held}); nothing was opened. Wait for release, or pass "
                           "new_tab=true to open a separate tab.")


# ---------- host probe -----------------------------------------------------
# Which OS / userland the caller is actually talking to, read once from the shell that
# just opened. Without it the caller discovers the answer by failure: `ss -H` and
# `ip -br` do not exist before iproute2 4.x, and these hosts predate it, so a command
# written for a current Linux comes back as a usage error and has to be sent again.
# One line, read-only, in a SUBSHELL so sourcing os-release leaves no variables behind.
PROBE_MARK = "kcprobe"
PROBE_FIELDS = ("os", "kernel", "arch", "shell", "iproute2")
# `[ -r ... ] &&` before sourcing, never a bare `.`: a dot that cannot find its file is a
# special-builtin error that EXITS a POSIX shell, so on a host without /etc/os-release
# (CentOS 6 has /etc/redhat-release instead) the whole line would die before printf.
# `echo none` not `echo -`: zsh's echo prints a lone "-" as an empty line.
PROBE_CMD = (
    "([ -r /etc/os-release ] && . /etc/os-release; "
    f"printf '{PROBE_MARK} os=%s|kernel=%s|arch=%s|shell=%s|iproute2=%s\\n' "
    '"${PRETTY_NAME:-$(head -1 /etc/redhat-release 2>/dev/null || uname -sr)}" '
    '"$(uname -r)" "$(uname -m)" "${SHELL##*/}" "$(ss -V 2>/dev/null || echo none)")'
)
PROBE_TIMEOUT = 15
# A fresh shell may still be printing its MOTD; wait for the prompt before typing.
PROBE_PROMPT_TRIES = 15


def _parse_probe(lines: list[str]) -> dict | None:
    """The marked line's fields. The echoed command carries the same words but starts
    with `printf`, so only a line that BEGINS with the marker counts."""
    for ln in reversed(lines):
        ln = ln.lstrip()
        if not ln.startswith(PROBE_MARK + " "):
            continue
        kv = {}
        for part in ln[len(PROBE_MARK) + 1:].split("|"):
            k, _, v = part.partition("=")
            if k.strip() in PROBE_FIELDS and v.strip() not in ("", "-"):
                kv[k.strip()] = v.strip()
        return kv or None
    return None


FACTS_FILE = "host-facts.json"


def _all_facts() -> dict:
    """What earlier probes learned, by lower-cased host label. A cache: anything wrong
    with it reads as "nothing known"."""
    try:
        data = json.loads((_lock_dir() / FACTS_FILE).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RuntimeError):
        return {}


def _known_facts(label: str | None, address: str | None, known: dict | None = None) -> dict | None:
    """The cached record, or None when this host was never probed AT THIS ADDRESS: a label
    pointed at another machine must not keep the old one's OS."""
    rec = (_all_facts() if known is None else known).get((label or "").lower())
    return rec if isinstance(rec, dict) and rec.get("address") == address else None


def _remember_facts(label: str, address: str | None, facts: dict | None) -> None:
    """A failed probe is remembered too (facts = {}), or every call would repeat it."""
    with contextlib.suppress(OSError, RuntimeError):
        with _claims_mutex():
            data = _all_facts()
            data[label.lower()] = {"address": address, "at": time.time(), "facts": facts or {}}
            _write_json(_lock_dir() / FACTS_FILE, data, ".ftmp")


def _facts_text(rec: dict | None) -> str:
    facts = (rec or {}).get("facts") or {}
    return "; ".join(f"{k}={facts[k]}" for k in ("os", "kernel", "shell") if k in facts)


def _userland_hint(s: dict, rc: int | None) -> str:
    """The OS, when a command failed in a way that is often a missing option or tool
    (usage errors are 2, not found is 127). Exit 1 is usually just an answer."""
    known = _facts_text(_known_facts(s.get("host"), s.get("address"))) if (rc or 0) > 1 else ""
    return f" ({known})" if known else ""


async def _await_prompt(p: Page, tid: str) -> None:
    """Give a fresh shell time to print its MOTD: the prompt check of the first command
    would refuse a tab that is still doing so. Not finding one is that check's to report."""
    for _ in range(PROBE_PROMPT_TRIES):
        if _at_prompt(await p.call("read", tid)):
            return
        await asyncio.sleep(0.4)


async def _probe_host(p: Page, s: dict) -> tuple[dict | None, str | None]:
    """(facts, error) for the tab that just connected. NEVER raises: a connect that
    worked must not be reported as failed because the probe was not, and the caller
    still gets the tab id either way. The error is returned, not swallowed."""
    try:
        reason = _dirty_reason(s["id"])
        if reason:
            return None, f"tab is blocked: {reason}"
        await _await_prompt(p, s["id"])
        async with _tab_lock(s):
            status, last, _ = await _run_locked(p, s, PROBE_CMD, PROBE_TIMEOUT)
    except Exception as e:                      # reported in the return value, see above
        return None, str(e) or e.__class__.__name__
    body = list(last or [])
    if status == "done" and body:
        body = body[:-1]                        # drop the fresh prompt
    facts = _parse_probe(body)
    if not facts:
        return None, f"no probe line came back (status: {status})"
    return facts, None


# ssh already wrote WHY it failed into the tab. Without reading it the caller is told
# only "not connected" and has to go digging -- checking its own egress IP, opening a
# second tab -- to tell a dropped VPN from a refused password.
CONNECT_HINTS = (
    (("operation timed out", "connection timed out", "no route to host",
      "network is unreachable", "host is down"),
     "nothing answered: VPN down, firewall, or the host is off"),
    (("connection refused",), "something answered but refused the SSH port"),
    (("permission denied", "authentication failed", "too many authentication failures",
      "no supported authentication"),
     "sshd answered and refused the credentials, so the network path is fine"),
    (("can not be established", "host key", "authenticity"),
     "a host-key prompt is waiting to be answered"),
    (("name or service not known", "could not resolve", "nodename nor servname"),
     "the host name did not resolve"),
)


async def _connect_trouble(p: Page, s: dict) -> str:
    """One sentence on why a tab opened but never connected, plus ssh's own last lines."""
    try:
        data = await p.call("read", s["id"])
    except Exception:
        return ""
    # A bare shell prompt says nothing about the failure; quoting it back as evidence
    # would only look like evidence.
    tail = [ln for ln in _clean(data["lines"])[-8:] if ln.strip() and not _is_prompt(ln)]
    low = " ".join(tail).lower()
    hint = next((h for needles, h in CONNECT_HINTS if any(n in low for n in needles)), None)
    shown = " | ".join(tail[-3:])
    if hint:
        return f"{hint}. Terminal says: {shown}"
    return f"Terminal says: {shown}" if shown else _said_nothing(s)


def _hostkey_waiting(prompt: dict) -> str:
    return (f"a first-time host-key prompt for {prompt['address']} is waiting in Termius, "
            f"fingerprint {prompt['fingerprint'] or '(unreadable)'}. Nothing was pressed: "
            "ask the human to verify it and answer it there, then call again")


def _said_nothing(s: dict) -> str:
    """An empty tab is itself the answer, not a reason to go and look. Termius writes a
    refused port, a rejected credential and a DNS failure into the tab; with no route at all it writes nothing and ssh's own timeout never arrives
    (verified 2026-12-03 with the VPN down: DISCONNECTED, not one character on screen).
    So silence points outward -- at this machine's path to the host, not at the host."""
    where = f" from {s['address']}" if s.get("address") else ""
    return ("nothing was printed at all" + where + ", so the packets are being dropped on "
            "the way out: no route to the host (VPN down?) or a firewall discarding them. "
            "A refused port, a rejected credential or a DNS failure would each have written "
            "a line. Check this machine's route, not the host -- unless Termius is showing "
            "a dialog, such as a host-key prompt for a jump host")


async def _connect_tab(host: str, dry_run: bool = False, wait: int = 30,
                       new_tab: bool = False, probe: bool | None = True) -> dict:
    """Get a CLAIMED tab for a saved host and return the parts (never a message):
    {kind: dry-reuse|dry-open|reused|opened, s, label, hostkey, facts, ...}.
    connect_host turns this into text; run_on_host uses the tab directly.
    probe=None probes only a host nothing is known about yet."""
    if not _connect_allowed(host):
        raise RuntimeError(f"host {host!r} is not in TERMIUS_CONNECT_ALLOW; nothing was opened.")
    wait = max(1, min(int(wait), CONNECT_WAIT_MAX))
    async with Page() as p:
        # Several main windows: the new tab might land in one this server cannot see.
        if p.windows > 1:
            raise RuntimeError(_window_warning(p) + " Nothing was opened.")
        async with _connect_lock():
            existing = await p.call("sessions")
            _sweep_markers(existing)        # before this tab's own markers are written
            before = {s["id"] for s in existing}
            # Resolve the label first (dry run opens nothing) so reuse can be checked.
            res = await p.call("connectHost", host, True)
            want = (res["label"] or "").lower()
            if not new_tab:
                reuse, new_claim = _reuse_tab(existing, want, res["label"],
                                              claim=not dry_run)
                if reuse:
                    return {"kind": "dry-reuse" if dry_run else "reused", "s": reuse,
                            "label": res["label"], "new_claim": new_claim}
            if dry_run:
                return {"kind": "dry-open", "label": res["label"], "address": res["address"]}
            mode = _hostkey_mode()
            if mode == "ask":
                # A prompt nobody has answered yet: a second tab would only raise a second
                # prompt for the same address, and then neither can be told apart.
                pending = await p.call("answerHostKey", res["address"], mode)
                if pending:
                    raise RuntimeError(_hostkey_waiting(pending) + ". No tab was opened.")
            res = await p.call("connectHost", host, False)
            want = (res["label"] or "").lower()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + wait
            new: list[dict] = []
            hostkey = None          # what we pressed on a first-time host-key prompt
            waiting = None          # ask mode: the prompt a human still has to answer
            hostkey_err = None
            while True:
                await asyncio.sleep(0.5)
                new = [s for s in await p.call("sessions")
                       if s["id"] not in before and (s["host"] or "").lower() == want]
                if len(new) == 1 and not new[0]["connected"] \
                        and hostkey is None and hostkey_err is None:
                    try:
                        seen = await p.call("answerHostKey", res["address"], mode)
                        if mode == "ask":
                            waiting = seen
                        else:
                            hostkey = seen
                    except RuntimeError as e:      # several prompts name it: leave to the human
                        hostkey_err = str(e)
                # A person may take minutes, and every other session's connect is waiting
                # on this lock. Report the prompt now; the next call reuses the tab.
                if waiting or len(new) > 1 or (len(new) == 1 and new[0]["connected"]) \
                        or loop.time() >= deadline:
                    break
            if len(new) != 1:
                what = "several new tabs appeared" if new else "no new tab appeared"
                raise RuntimeError(f"{what} for {res['label']} within {wait}s; nothing was "
                                   "claimed. Check list_terminal_sessions.")
            s = new[0]
            with _claims_mutex():
                _mark_opened(s["id"])
                _write_claim(s["id"])
        # Outside the connect lock (another connect need not wait for this), inside the
        # claim: only a tab that reached a shell can answer.
        facts, facts_err, trouble = None, None, None
        if s["connected"]:
            if probe or (probe is None and not _known_facts(res["label"], res["address"])):
                facts, facts_err = await _probe_host(p, s)
                _remember_facts(res["label"], res["address"], facts)
            else:
                with contextlib.suppress(RuntimeError):     # the tab is open and claimed
                    await _await_prompt(p, s["id"])
        else:
            # The prompt is a dialog, not terminal text, so the tab itself is empty and
            # would be misread as packets being dropped.
            if waiting:
                trouble = _hostkey_waiting(waiting)
            elif hostkey_err:
                trouble = f"Host-key prompt left unanswered: {hostkey_err}"
            else:
                trouble = await _connect_trouble(p, s)
    return {"kind": "opened", "s": s, "wait": wait, "hostkey": hostkey, "new_claim": True,
            "waiting": waiting, "facts": facts, "facts_err": facts_err,
            "trouble": trouble}


@mcp.tool(annotations=EXEC)
async def connect_host(host: str, dry_run: bool = False, wait: int = 30,
                       new_tab: bool = False, probe: bool = True) -> str:
    """Get a tab for a SAVED Termius host (exact label from list_hosts) AND CLAIM IT --
    no separate claim_terminal call is needed. A tab this session opened earlier and
    nobody else holds is reused; `new_tab=true` always opens a new one. The new tab is
    probed and its OS / kernel / arch / shell / iproute2 version reported, so commands
    can be written for the userland that is really there (`probe=false` skips it).
    `dry_run=true` resolves the host and opens nothing.
    Reuse, host-key and credential rules: see this server's instructions.
    To run one command on one or several hosts, prefer run_on_host."""
    r = await _connect_tab(host, dry_run=dry_run, wait=wait, new_tab=new_tab, probe=probe)
    if r["kind"] == "dry-reuse":
        return (f"dry run ok: would reuse tab {r['s']['id'][:8]} "
                f"({r['label']}); nothing was opened or claimed.")
    if r["kind"] == "dry-open":
        return (f"dry run ok: would open {r['label']} ({r['address']}) "
                "in a new tab; nothing was opened.")
    s = r["s"]
    if r["kind"] == "reused":
        return (f"[{s['name']}] reused existing tab {s['id'][:8]} - connected. "
                f"Claimed by this session; use session='{s['id'][:8]}'. "
                "Pass new_tab=true to open a separate tab instead.")
    hostkey, facts = r["hostkey"], r["facts"]
    state = "connected"
    if not s["connected"]:
        state = "NOT connected" + ("" if r["waiting"] else f" after {r['wait']}s") + " — " + (
            r.get("trouble") or "read_terminal to see why, do not guess an answer")
    if facts:
        state += " — " + "; ".join(f"{k}={facts[k]}" for k in PROBE_FIELDS if k in facts)
    elif r["facts_err"]:
        state += f" (host probe found nothing: {r['facts_err']})"
    note = ""
    if hostkey:
        note = (f" First-time host key {hostkey['fingerprint'] or '(fingerprint unreadable)'} "
                f"for {hostkey['address']} was accepted via \"{hostkey['pressed']}\" "
                "(TERMIUS_HOSTKEY); verify it if this host is new to you.")
    return (f"[{s['name']}] opened as tab {s['id'][:8]} — {state}.{note} Claimed by this "
            f"session; use session='{s['id'][:8]}'.")


HOSTS_MAX = 20


async def _finish_tab(tid: str, close: bool) -> bool:
    """Done with a tab a call claimed for itself: close it if that call also opened it,
    otherwise only give the claim back. True = closed. Never raises. A tab that is
    blocked, busy or in a split view stays open, for whoever looks into it."""
    try:
        if close:
            async with Page() as p:
                await _close_one(p, tid)
            return True
    except Exception:
        pass
    finally:                                    # also when cancelled half way
        with _claims_mutex():
            if _mine(_read_claim(tid)):
                _claim_path(tid).unlink(missing_ok=True)
    return False


async def _run_one_host(name: str, command: str, timeout: int, sudo: bool,
                        claimed: dict) -> tuple[dict, dict]:
    r = await _connect_tab(name, probe=None, wait=min(CONNECT_WAIT_MAX, max(10, timeout)))
    s = r["s"]
    # Only a claim THIS call created may be released at the end. Releasing one the caller
    # already held (connect_host, then run_on_host on the same host) would take the tab
    # out from under its own session's next command, and hand another session the gap.
    # The value says whether this call opened the tab, and so may close it. One that never
    # connected stays open: a host-key prompt in it may be waiting for the human.
    if r.get("new_claim"):
        claimed[s["id"]] = r["kind"] == "opened" and s["connected"]
    if not s["connected"]:
        raise RuntimeError(f"tab {s['id'][:8]} opened but never connected. "
                           + (r.get("trouble") or "read_terminal to see why")
                           + "; the tab stays open so you can read it"
                           + ("" if r.get("new_claim")
                              else ", and your existing claim on it is untouched"))
    async with Page() as p:
        live = await _resolve(p, s["id"][:8], strict=True)
        async with _tab_lock(live):
            _require_claim(live)
            out = await _exec(p, live, command, timeout, sudo=sudo)
            _touch_claim(live)
    return out, s


@mcp.tool(annotations=EXEC)
async def run_on_host(hosts: list[str] | str, command: str, timeout: int = 60,
                      sudo: bool = False, repeat: int = 1, interval: int = 0,
                      keep: bool = False) -> str:
    """Run ONE command on one or SEVERAL saved hosts in a SINGLE call: it connects (or
    reuses a tab), claims, runs and cleans up by itself, so no connect_host /
    claim_terminal / run_command / release_terminal round trips are needed.
    Each host reports its own output and `exit=N`; a host that fails is reported and the
    others still run. Hosts are done one at a time, never in parallel, so a command can
    never land in the wrong tab. Per-host output is capped, so aggregate on the remote
    side (grep / awk / sort | uniq -c) rather than returning everything.
    `repeat` / `interval`: take N samples of the same command, round 1 across every host,
    then wait `interval` seconds and do round 2.
    `sudo=true` as in run_command. Tabs it opened are closed at the end; `keep=true` leaves
    them open and claimed, which is faster for several calls in a row.
    `timeout` is per host. With more than one result, each is also written uncapped to
    run-*.txt in TERMIUS_FILE_DIR as soon as that host is done, so an interrupted call
    does not lose the finished hosts."""
    names = [hosts] if isinstance(hosts, str) else list(hosts)
    names = [n for n in (str(x).strip() for x in names) if n]
    if not names:
        raise ValueError("hosts is empty")
    if len(names) > HOSTS_MAX:
        raise ValueError(f"at most {HOSTS_MAX} hosts per call ({len(names)} given)")
    if "\n" in command or "\r" in command:
        raise ValueError("one command per call (no newlines); use run_script for a script")
    timeout = max(1, min(int(timeout), 600))
    repeat = max(1, min(int(repeat), 10))
    interval = max(0, min(int(interval), 300))
    cap = max(20, MAX_LINES // (len(names) * repeat))

    blocks, ok, failed, unfinished, claimed, done = [], 0, 0, 0, {}, []
    report = _new_report(names, command) if len(names) * repeat > 1 else None

    def add(block: str, full: str | None = None) -> None:
        blocks.append(block)
        if report:
            with contextlib.suppress(OSError), open(report, "a") as f:
                f.write((full or block) + "\n")
    # A host that refused sudo is not asked again in a later round or a repeated name:
    # the password is already known to be wrong, and three tries lock the account.
    sudo_dead: dict[str, str] = {}
    try:
        for rnd in range(1, repeat + 1):
            if rnd > 1 and interval:
                await asyncio.sleep(interval)
            for name in names:
                tag = name if repeat == 1 else f"{name} round {rnd}/{repeat}"
                # Keyed on the label as the host resolver reads it, so "web-1" and
                # "WEB-1" in one call are the same host and not two tries at the same
                # account's password.
                key = name.strip().lower()
                if key in sudo_dead:
                    failed += 1
                    add(f"=== {tag} SKIPPED: {sudo_dead[key]}")
                    continue
                try:
                    out, s = await _run_one_host(name, command, timeout, sudo, claimed)
                except SudoRefused as e:
                    failed += 1
                    add(f"=== {tag} FAILED: {e}")
                    sudo_dead[key] = (f"sudo was refused on this host in round {rnd}; the "
                                      "password was not typed again")
                    continue
                except Exception as e:          # one host must not take the others down
                    failed += 1
                    add(f"=== {tag} FAILED: {e}")
                    continue
                if out["status"] == "done":
                    ok += 1
                else:
                    unfinished += 1
                line = f"=== {tag} [{s['id'][:8]}]" + _rc_bit(out) + _userland_hint(s, out["rc"])
                add(line + "\n" + (_cap(out["body"], cap) if out["body"] else "(no output)"),
                    line + "\n" + ("\n".join(out["body"]) or "(no output)"))
    finally:
        if not keep:
            done = await asyncio.gather(*(_finish_tab(t, c) for t, c in claimed.items()))
    head = f"{len(names)} host(s), {ok} ok, {failed} failed"
    if unfinished:
        head += f", {unfinished} did not finish"
    if repeat > 1:
        head += f", {repeat} rounds {interval}s apart"
    if claimed:
        n = sum(done)
        head += ("; tabs left open and claimed" if keep
                 else "; tabs closed" if n == len(claimed)
                 else f"; {n} tab(s) closed, {len(claimed) - n} left open")
    if report:
        head += f"; full output in {report}"
    return head + "\n" + "\n".join(blocks)


# ---------- file transfer ---------------------------------------------------
# There is no transport here, only a keyboard: bytes are base64'd on this side, typed
# in chunks, and decoded on the far side. That removes the two things that actually go
# wrong when a caller does it by hand -- quoting a heredoc through nested shells, and
# base64'ing the payload itself into the conversation -- but it is still typing, so the
# size is capped and every transfer is checked with md5 rather than assumed.
XFER_MAX = 256 * 1024
XFER_CHUNK = 1024
B64_START, B64_END = "kcb64-start", "kcb64-end"
XFER_DIR = Path(os.environ.get("TERMIUS_FILE_DIR", f"/tmp/termius-mcp-files-{os.getuid()}"))
# BSD base64 has no positional file argument and spells decode -D; GNU uses -d. Reading
# from stdin and trying both spellings covers Linux, macOS and the old userlands.
B64_DEC = "base64 -d < {src} > {dst} 2>/dev/null || base64 -D < {src} > {dst}"
# NOT `md5sum < src | cut ... || md5 -q src`: a pipeline's status is the LAST command's,
# so on a host without md5sum that would exit 0 with empty output and the fallback would
# never run -- a verified-looking transfer with no checksum behind it.
MD5 = ("if command -v md5sum >/dev/null 2>&1; then md5sum < {src} | cut -d' ' -f1; "
       "else md5 -q {src}; fi")
# The same, reading stdin: both tools digest stdin when given no file, which is how the
# first N bytes of a file that is still being appended to can be checksummed.
MD5_STDIN = ("if command -v md5sum >/dev/null 2>&1; then md5sum | cut -d' ' -f1; "
             "else md5 -q; fi")
B64_READ = "printf '{start}\\n'; {read}; printf '{end}\\n'"


REPORT_NAME = re.compile(r"run-\d{8}-\d{6}-[0-9a-f]{4}\.txt")
REPORT_DAYS = 7


def _new_report(names: list[str], command: str) -> Path | None:
    """An empty 0600 results file for one run_on_host call, dropping this server's own old
    ones. None when there is nowhere safe to write: the command matters more."""
    try:
        folder = _private_dir(XFER_DIR, "TERMIUS_FILE_DIR")
        for f in folder.iterdir():
            if REPORT_NAME.fullmatch(f.name) \
                    and time.time() - f.lstat().st_mtime > REPORT_DAYS * 86400:
                f.unlink(missing_ok=True)
        path = folder / f"run-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.txt"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(f"$ {command}\n# {', '.join(names)}\n")
        return path
    except (OSError, RuntimeError):
        return None


def _one_line(value: str | None, what: str) -> str | None:
    """A newline in any of these ends the command line early, so the rest of it -- the
    exit-code marker included -- becomes a second command. run_command refuses newlines
    for the same reason."""
    if value is not None and ("\n" in value or "\r" in value):
        raise ValueError(f"{what} must be a single line (no newlines)")
    return value


@contextlib.asynccontextmanager
async def _target(host: str | None, session: str | None, timeout: int, keep: bool = False):
    """Yield (page, tab) for EITHER a saved host (connect or reuse, claim, and when done
    close what this opened or release what it reused) OR a tab already claimed by this session. The tab lock is held throughout, so
    a multi-step transfer cannot be interleaved with another caller's command."""
    if (host is None) == (session is None):
        raise ValueError("pass exactly one of host= (a saved Termius host, connected for "
                         "you) or session= (a tab this session already claimed)")
    tid, opened = None, False
    try:
        if host is not None:
            r = await _connect_tab(host, probe=None,
                                   wait=min(CONNECT_WAIT_MAX, max(10, timeout)))
            # Same rule as run_on_host: release only a claim this call created. Set
            # before the connected check, so a tab that never comes up does not leave
            # this call's claim sitting on it for the next quarter of an hour.
            if r.get("new_claim"):
                tid = r["s"]["id"]
            if not r["s"]["connected"]:
                raise RuntimeError(f"tab {r['s']['id'][:8]} opened but never connected. "
                                   + (r.get("trouble") or "read_terminal to see why"))
            session, opened = r["s"]["id"][:8], r["kind"] == "opened"
        async with Page() as p:
            s = await _resolve(p, tid[:8] if tid else session, strict=True)
            async with _tab_lock(s):
                _require_claim(s)
                yield p, s
                _touch_claim(s)
    finally:
        if tid and not keep:
            await _finish_tab(tid, opened)


async def _step(p: Page, s: dict, command: str, timeout: int, what: str) -> dict:
    """One command that must succeed, or the transfer stops and says where. A missing
    exit code is a failure here, not a pass: without it there is no evidence the step
    worked, and reporting "(mode 755)" for a chmod that never ran is worse than
    stopping."""
    out = await _exec(p, s, command, timeout)
    if out["status"] != "done" or out["rc"] != 0:
        tail = " / ".join(out["body"][-3:]) or "(no output)"
        rc = "none came back" if out["rc"] is None else out["rc"]
        blocked = "; the tab is blocked until send_key('ctrl-c')" \
            if out["status"] != "done" else ""
        raise RuntimeError(f"{what} failed (exit={rc}, status={out['status']}): {tail}"
                           + blocked)
    return out


def _leftover(s: dict, paths: list[str]) -> str:
    tid = s["id"][:8]
    text = f"Possibly still on the host: {' '.join(paths)}. "
    if _dirty_reason(s["id"]):
        text += (f"The tab is blocked: claim_terminal('{tid}') if you no longer hold it, "
                 f"send_key('ctrl-c', session='{tid}') to interrupt what is running, then ")
    return text + "remove it with rm -f."


async def _remove(p: Page, s: dict, paths: list[str], timeout: int) -> str:
    """Delete temp files on the host. Returns "" or a sentence on what may be left and how
    to clear it. Never raises: a cleanup that fails must not replace the result, or the
    error, it is cleaning up after."""
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(0.5)        # after a ctrl-c the prompt takes a moment
        try:
            out = await _exec(p, s, "rm -f " + " ".join(map(shlex.quote, paths)),
                              min(timeout, 30))
        except Exception:                   # refused: nothing was run
            if _dirty_reason(s["id"]):
                break
            continue
        if out["status"] == "done" and out["rc"] == 0:
            return ""
        break
    return _leftover(s, paths)


async def _put_bytes(p: Page, s: dict, data: bytes, remote: str, timeout: int,
                     scratch: bool = False) -> str:
    """Type `data` into `remote` and return the md5 both sides agree on. On failure the
    staging file is removed, and `remote` too when it is `scratch` (this server's own temp
    file); whatever could not be removed is named in the error."""
    _raise_if_dirty(s)                      # before there is anything to clean up
    if len(data) > XFER_MAX:
        raise ValueError(f"{len(data)} bytes is over the {XFER_MAX} byte cap for typing a "
                         "file into a terminal; split it or use a real transfer")
    b64 = base64.b64encode(data).decode()
    q = shlex.quote(remote)
    stage = f"/tmp/.kc-{uuid.uuid4().hex[:8]}.b64"
    qs = shlex.quote(stage)
    chunks = [b64[i:i + XFER_CHUNK] for i in range(0, len(b64), XFER_CHUNK)] or [""]
    made = [stage]
    try:
        for i, chunk in enumerate(chunks):
            # umask 077 while it is created: the staging file holds the whole payload and
            # the destination may hold a key or a config, and the host's default umask is
            # usually 022. A `mode` the caller asked for is applied afterwards.
            await _step(p, s, f"( umask 077; printf '%s' {shlex.quote(chunk)} "
                              f"{'>' if i == 0 else '>>'} {qs} )",
                        timeout, f"writing chunk {i + 1}/{len(chunks)}")
        if scratch:
            made.append(remote)
        await _step(p, s, f"( umask 077; {B64_DEC.format(src=qs, dst=q)} )", timeout,
                    "decoding on the host")
        out = await _step(p, s, MD5.format(src=q), timeout, "checksumming on the host")
        remote_md5 = (out["body"][-1].split()[0] if out["body"] else "")
        local_md5 = hashlib.md5(data).hexdigest()
        if remote_md5 != local_md5:
            raise RuntimeError(f"the file arrived corrupted: host md5 "
                               f"{remote_md5 or '(none)'} != local {local_md5}; {remote} "
                               "may be partial.")
    except Exception as e:
        # From the first chunk on, so a failure half way does not leave the payload
        # sitting in /tmp on the host. A blocked tab is not typed into: the files stay
        # there instead, and the caller is told which and how to clear them.
        left = await _remove(p, s, made, timeout)
        if left:
            raise RuntimeError(f"{str(e).rstrip('.')}. {left}") from e
        raise
    await _remove(p, s, [stage], timeout)
    return local_md5


async def _get_bytes(p: Page, s: dict, remote: str, max_bytes: int, timeout: int) -> bytes:
    q = shlex.quote(remote)
    size = await _step(p, s, f"wc -c < {q}", timeout, f"sizing {remote}")
    try:
        n = int((size["body"][-1] if size["body"] else "").strip())
    except ValueError:
        raise RuntimeError(f"could not read the size of {remote}: "
                           f"{' '.join(size['body'][-2:])}") from None
    if n > max_bytes:
        raise ValueError(f"{remote} is {n} bytes, over max_bytes={max_bytes}. Raise it, or "
                         "reduce on the host first (tail / grep / sort | uniq -c), which is "
                         "cheaper than moving the whole file")
    # Every read is of the FIRST n bytes, so a file being appended to (any log) still
    # checksums: the bytes past n are nobody's business here, and without `head` the md5
    # of a growing file would never match what came back.
    head = f"head -c {n} < {q}"
    out = await _step(p, s, B64_READ.format(start=B64_START, read=f"{head} | base64",
                                            end=B64_END),
                      timeout, f"reading {remote}")
    body = out["body"]
    try:
        a = body.index(B64_START) + 1
        b = body.index(B64_END)
    except ValueError:
        raise RuntimeError(f"the base64 markers did not come back for {remote}; the output "
                           "may have scrolled out of the terminal buffer") from None
    try:
        data = base64.b64decode("".join(x.strip() for x in body[a:b]), validate=False)
    except binascii.Error as e:
        raise RuntimeError(f"what came back for {remote} is not valid base64 ({e}); the "
                           "terminal may have wrapped or dropped part of it") from None
    if len(data) != n:
        raise RuntimeError(f"{remote} is {n} bytes on the host but {len(data)} came back; "
                           "treat this as a failed read")
    # The length alone is not a checksum: base64 is decoded with validate=False, so a
    # character the terminal mangled is dropped silently and a same-length corruption
    # reads as a clean transfer. put_file compares md5; so does this.
    sums = await _step(p, s, f"{head} | ( {MD5_STDIN} )", timeout,
                       f"checksumming {remote}")
    remote_md5 = (sums["body"][-1].split()[0] if sums["body"] else "")
    local_md5 = hashlib.md5(data).hexdigest()
    if remote_md5 != local_md5:
        raise RuntimeError(f"what came back for {remote} does not match the host: md5 "
                           f"{local_md5} here, {remote_md5 or '(none)'} there; treat this "
                           "as a failed read")
    return data


@mcp.tool(annotations=EXEC)
async def put_file(remote_path: str, content: str | None = None, local_path: str | None = None,
                   host: str | None = None, session: str | None = None,
                   mode: str | None = None, timeout: int = 60, keep: bool = False) -> str:
    """Write a file onto a host WITHOUT pasting it into a command line: give `content`
    (or `local_path` to read it from this machine) and it is base64'd here, typed in
    chunks and decoded there, then checked with md5 both sides. No heredoc, no nested
    quoting, no escaping the payload yourself.
    Target: `host=` a saved Termius host (connected and cleaned up for you) or `session=`
    a tab you hold. `mode` chmods it afterwards (e.g. "755")."""
    if (content is None) == (local_path is None):
        raise ValueError("pass exactly one of content= or local_path=")
    _one_line(remote_path, "remote_path")
    _one_line(mode, "mode")
    data = (Path(local_path).read_bytes() if local_path is not None
            else content.encode())
    async with _target(host, session, timeout, keep) as (p, s):
        md5 = await _put_bytes(p, s, data, remote_path, timeout)
        if mode:
            await _step(p, s, f"chmod {shlex.quote(mode)} {shlex.quote(remote_path)}",
                        timeout, "chmod")
    return (f"[{s['name']}] wrote {len(data)} bytes to {remote_path}"
            + (f" (mode {mode})" if mode else "") + f", md5 {md5} verified on both sides")


@mcp.tool(annotations=EXEC)
async def get_file(remote_path: str, host: str | None = None, session: str | None = None,
                   max_bytes: int = 65536, timeout: int = 60, inline: bool = False,
                   keep: bool = False) -> str:
    """Copy a file off a host to THIS machine and return its local path, size and md5 --
    not its contents, so a big file cannot flood the conversation. `inline=true` also
    returns the text when it is small. Refuses anything over `max_bytes`: reduce it on
    the host first (grep / tail / sort | uniq -c) rather than moving it all."""
    _one_line(remote_path, "remote_path")
    folder = _private_dir(XFER_DIR, "TERMIUS_FILE_DIR")     # before anything is typed
    async with _target(host, session, timeout, keep) as (p, s):
        data = await _get_bytes(p, s, remote_path, max_bytes, timeout)
    local = folder / f"{re.sub(r'[^A-Za-z0-9._-]', '_', Path(remote_path).name)}"
    fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(fd, 0o600)                # an older copy may have been looser
        f.write(data)
    head = (f"[{s['name']}] {remote_path} -> {local} ({len(data)} bytes, "
            f"md5 {hashlib.md5(data).hexdigest()})")
    if inline and len(data) <= 4096:
        try:
            return head + "\n" + data.decode()
        except UnicodeDecodeError:
            return head + "\n(not text, so not shown inline)"
    return head


SFTP_CONNECT_WAIT = 45
SFTP_POLL = 0.3
SFTP_IDLE_MS = 30_000


def _sftp_path(remote_path: str) -> str:
    """SFTP has no shell to expand `~`; a relative path already starts at home."""
    _one_line(remote_path, "remote_path")
    path = remote_path[2:] if remote_path.startswith("~/") else remote_path
    if not path or path.startswith("~") or path.endswith("/") \
            or path.rsplit("/", 1)[-1] in (".", ".."):
        raise ValueError(f"remote_path must be the full path of a file, not {remote_path!r}")
    return path


async def _sftp_pane(p: Page, res: dict) -> tuple[dict, bool]:
    """(pane, opened by us) with a live connection to the resolved host. Uses the pane the
    human already has on that host, else an empty one; never takes one that is in use."""
    def here(panes):
        return [x for x in panes if x["host"] == res["label"] and x["address"] == res["address"]]
    panes = await p.call("sftpPanes")
    live = [x for x in here(panes) if x["connected"]]
    if live:
        return live[0], False
    if here(panes):
        raise RuntimeError(f"Termius' SFTP screen has a pane on {res['label']} that is not "
                           "connected (dropped, or waiting for an answer). Ask the human to "
                           "reconnect or close it there, then call again")
    if panes and all(x["host"] for x in panes):
        raise RuntimeError("both panes of Termius' SFTP screen are in use ("
                           + ", ".join(x["host"] for x in panes)
                           + "). Ask the human to close one, then call again")
    mode = _hostkey_mode()
    if mode == "ask":
        pending = await p.call("answerHostKey", res["address"], mode)
        if pending:
            raise RuntimeError(_hostkey_waiting(pending) + ". Nothing was opened.")
    await p.call("sftpOpen", res["label"])
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SFTP_CONNECT_WAIT
    pane, answered = None, False
    try:
        while loop.time() < deadline:
            await asyncio.sleep(SFTP_POLL)
            mine = here(await p.call("sftpPanes"))
            pane = mine[0] if mine else pane
            if mine and mine[0]["connected"]:
                return mine[0], True
            if mine and mine[0]["error"]:
                await _sftp_close(p, mine[0])
                raise RuntimeError(f"SFTP to {res['label']} failed: {mine[0]['error']}")
            if not answered:
                seen = await p.call("answerHostKey", res["address"], mode)
                if seen and mode == "ask":      # the pane stays: the human answers it there
                    raise RuntimeError(_hostkey_waiting(seen))
                answered = bool(seen)
    except asyncio.CancelledError:
        if pane:
            await _sftp_close(p, pane)
        raise
    raise RuntimeError(f"SFTP to {res['label']} did not connect within {SFTP_CONNECT_WAIT}s. "
                       "The SFTP screen in Termius shows why; it was left open in case it is "
                       "waiting for the human")


async def _sftp_close(p: Page, pane: dict) -> None:
    with contextlib.suppress(Exception):    # leaves a pane open: untidy, not a failed copy
        await p.call("sftpClose", pane["side"], pane["host"])


async def _sftp(host: str, timeout: int, **job) -> dict:
    """Run one transfer to its end and return the job's last state. Raises unless done."""
    if not _connect_allowed(host):
        raise RuntimeError(f"host {host!r} is not in TERMIUS_CONNECT_ALLOW; nothing was opened.")
    timeout = max(5, min(int(timeout), 3600))
    async with Page() as p:
        if p.windows > 1:
            raise RuntimeError(_window_warning(p) + " Nothing was opened.")
        res = await p.call("connectHost", host, True)       # resolves the label, opens nothing
        async with _connect_lock("sftp.lock", "SFTP transfer"):
            pane, opened = await _sftp_pane(p, res)
            token, st = uuid.uuid4().hex[:8], {"state": "running"}
            try:
                await p.call("sftpStart", {**job, "token": token, "side": pane["side"],
                                           "label": pane["host"], "idleMs": SFTP_IDLE_MS})
                loop = asyncio.get_running_loop()
                deadline, late = loop.time() + timeout, False
                while st["state"] == "running":
                    await asyncio.sleep(SFTP_POLL)
                    st = await p.call("sftpJob", token)
                    if st["state"] == "running" and loop.time() >= deadline:
                        if late:
                            break                           # it does not even stop
                        late = await p.call("sftpCancel", token)
                        deadline = loop.time() + 15         # to stop and tidy up
            finally:
                if st["state"] == "running":
                    with contextlib.suppress(Exception):
                        await p.call("sftpCancel", token)
                        await asyncio.sleep(SFTP_POLL)
                if opened:
                    await _sftp_close(p, pane)
    if st["state"] == "done":
        return st
    if st["state"] == "lost":
        raise RuntimeError("Termius reloaded during the transfer; its outcome is unknown. "
                           "Check the file before you retry")
    why = f"not finished within {timeout}s" if late else st.get("error") or "unknown error"
    msg = f"SFTP {job['dir']} on {res['label']} failed: {why}"
    if st.get("placed"):
        msg = f"SFTP put on {res['label']}: the new file is in place, but: {why}"
    if st.get("previous"):
        msg += f". The file that was there before is now {st['previous']}: move it back"
    if st.get("left"):
        msg += ". Still on the host: " + ", ".join(st["left"])
    raise RuntimeError(msg)


@mcp.tool(annotations=EXEC)
async def sftp_put(host: str, local_path: str, remote_path: str, mode: str | None = None,
                   overwrite: bool = False, timeout: int = 600) -> str:
    """Upload a file of any size from this machine to a saved host, over Termius' own SFTP
    screen (its saved credentials, no terminal tab). `remote_path` is the full path of the
    file; its folder must exist. An existing file is refused unless `overwrite=true`, which
    keeps its mode but makes the login user its owner.
    It is written beside the target, checked for size, then renamed, so an interrupted
    upload never leaves half a file under the real name. No sudo: for a root-owned place,
    upload to /tmp and move it with run_command(sudo=true)."""
    remote = _sftp_path(remote_path)
    if mode is not None and not re.fullmatch(r"[0-7]{3,4}", mode):
        raise ValueError(f"mode must be octal digits such as 755, not {mode!r}")
    local = Path(local_path).expanduser().resolve()
    if not local.is_file():
        raise ValueError(f"no such file on this machine: {local}")
    size = local.stat().st_size
    st = await _sftp(host, timeout, dir="put", local=str(local), remote=remote, size=size,
                     mode=int(mode, 8) if mode else None, overwrite=overwrite, maxBytes=0)
    return (f"[{host}] {local} -> {st['path']} ({size} bytes, size checked on the host"
            + (f", mode {mode}" if mode else "") + ")"
            + (", replaced the old file" if st["replaced"] else ""))


@mcp.tool(annotations=EXEC)
async def sftp_get(host: str, remote_path: str, max_bytes: int = 1 << 30,
                   timeout: int = 600) -> str:
    """Download a file from a saved host over Termius' own SFTP screen and return its local
    path (in TERMIUS_FILE_DIR, 0600) and size, never its contents. An earlier download of
    the same name is replaced. No sudo: only files the login user can read."""
    remote = _sftp_path(remote_path)
    if max_bytes < 1:
        raise ValueError("max_bytes must be at least 1")
    folder = _private_dir(XFER_DIR, "TERMIUS_FILE_DIR")
    local = folder / re.sub(r"[^A-Za-z0-9._-]", "_", remote.rsplit("/", 1)[-1])
    part = folder / f".kc-{uuid.uuid4().hex[:8]}.part"
    os.close(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        st = await _sftp(host, timeout, dir="get", local=str(part), remote=remote, size=0,
                         mode=None, overwrite=False, maxBytes=max_bytes)
        if part.stat().st_size != st["bytes"]:
            raise RuntimeError(f"{part.stat().st_size} of {st['bytes']} bytes were saved")
        os.replace(part, local)
    finally:
        part.unlink(missing_ok=True)
    return (f"[{host}] {remote_path} -> {local} ({st['bytes']} bytes)"
            + (f"; the file was {st['total']} bytes when it started and is still growing"
               if st["bytes"] > st["total"] > 0 else ""))


@mcp.tool(annotations=EXEC)
async def run_script(script: str | None = None, local_path: str | None = None,
                     host: str | None = None, session: str | None = None,
                     args: str = "", interpreter: str | None = None, timeout: int = 120,
                     sudo: bool = False, keep: bool = False) -> str:
    """Run a MULTI-LINE script on a host: it is uploaded to a temp file, executed there,
    removed again, and its output and `exit=N` come back. Use this instead of folding a
    script into one command line -- no quote escaping, no base64 by hand, and the
    script's own text is not echoed back.
    `script` is the text (or `local_path` to read it here). A `#!` line is honoured;
    otherwise `sh` runs it, or pass `interpreter` (e.g. "python3", "bash").
    `args` is appended to the command. `sudo=true` runs the script as root.
    Not finished by `timeout`: it is left running, and what it printed so far comes back
    with the path of the temp file that is still on the host."""
    if (script is None) == (local_path is None):
        raise ValueError("pass exactly one of script= or local_path=")
    _one_line(args, "args")
    _one_line(interpreter, "interpreter")
    text = (Path(local_path).read_text() if local_path is not None else script)
    if not text.strip():
        raise ValueError("the script is empty")
    shebang = text.startswith("#!")
    remote = f"/tmp/.kc-{uuid.uuid4().hex[:8]}.sh"
    q = shlex.quote(remote)
    if shebang and not interpreter:
        runner = q
    else:
        # Quote each word, not the whole string: `interpreter="python3 -u"` is a command
        # with a flag, and quoting it whole looks for a file called "python3 -u".
        words = shlex.split(interpreter) if interpreter else ["sh"]
        if not words:
            raise ValueError("interpreter is empty")
        runner = " ".join(shlex.quote(w) for w in words) + f" {q}"
    async with _target(host, session, timeout, keep) as (p, s):
        await _put_bytes(p, s, text.encode(), remote, min(timeout, 120), scratch=True)
        try:
            if shebang and not interpreter:
                await _step(p, s, f"chmod 700 {q}", timeout, "chmod")
            out = await _exec(p, s, f"{runner}{(' ' + args) if args else ''}",
                              timeout, sudo=sudo)
        except Exception as e:
            left = await _remove(p, s, [remote], timeout)
            if left:
                raise RuntimeError(f"{str(e).rstrip('.')}. {left}") from e
            raise
        if out["status"] != "done":
            # The script may still be reading its file, and the tab is blocked. Trying the
            # rm anyway used to raise "tab is blocked" and throw away the output.
            note = ("\n(the script was not interrupted and may still be running. "
                    + _leftover(s, [remote]) + ")")
        else:
            left = await _remove(p, s, [remote], timeout)
            note = f"\n(the script finished. {left})" if left else ""
    return _fmt_result(s["name"], out, MAX_LINES, _userland_hint(s, out["rc"])) + note


@mcp.tool(annotations=READ)
async def list_keychain() -> str:
    """List Termius keychain entries by name only: identities (with whether a password
    is stored), SSH keys, hardware keys, known hosts. No secret material is returned."""
    async with Page() as p:
        k = await p.call("keychain")
    out = ["identities:"]
    out += [f"  {i['label']}\tuser={i['username'] or '-'}\tpassword={'yes' if i['has_password'] else 'no'}"
            f"\tkey={i['ssh_key'] or '-'}" for i in k["identities"]] or ["  (none)"]
    out.append("ssh_keys:")
    out += [f"  {x['label']}" for x in k["ssh_keys"]] or ["  (none)"]
    if k["hardware_keys"]:
        out.append("hardware_keys:")
        out += [f"  {x['label']}" for x in k["hardware_keys"]]
    out.append("known_hosts:")
    out += [f"  {x['hostnames']}\t{x['key_type'] or '-'}" for x in k["known_hosts"]] or ["  (none)"]
    return "\n".join(out)


@mcp.tool(annotations=READ)
async def list_terminal_sessions() -> str:
    """List terminal sessions open in Termius (SSH and local tabs): id prefix, name,
    protocol, address, connection state. Any of id prefix / name / address can be
    passed as `session` to the other tools."""
    async with Page() as p:
        ss = await p.call("sessions")
        warn = _window_warning(p)
        partial = p.windows > 1
    _sweep_markers(ss, partial=partial)
    if not ss:
        return "(no open sessions — open one in Termius)"
    rows = []
    for s in ss:
        cols = [s["id"][:8], s["name"], s["protocol"] or "-", s["address"] or "-",
                "connected" if s["connected"] else "DISCONNECTED"]
        if s["active"]:
            cols.append("active")
        if not s["rendered"]:
            cols.append("(terminal unreachable)")
        elif not s.get("mounted", True):
            cols.append("background")
        with _claims_mutex():
            c = _read_claim(s["id"])
        o = _read_opened(s["id"])
        if o:
            cols.append("opened by agent: THIS session" if o.get("token") == OWNER["token"]
                        else f"opened by agent: session {o.get('session')}")
        if c:
            cols.append("claimed by THIS session" if _mine(c) else f"claimed by {_describe(c)}")
        rows.append("\t".join(cols))
    return "\n".join(rows + ([warn] if warn else []))


def _not_closable(s: dict) -> str | None:
    """Why this tab must not be closed, judged without looking at its screen."""
    o = _read_opened(s["id"])
    if not o:
        return "a human opened it"
    own = o.get("token") == OWNER["token"]
    if not own and _alive(int(o.get("pid", 0))):
        return "the session that opened it is still running"
    c = _read_claim(s["id"])
    if c and not _mine(c):
        return f"it is claimed by {_describe(c)}"
    if s["active"] and not own:
        return "it is the tab on screen"
    if _dirty_reason(s["id"]):
        return "its last command did not finish; claim it and send ctrl-c first"
    return None


async def _busy_tabs(p: Page, sessions: list[dict]) -> dict[str, str]:
    """{tab id: why} for the connected tabs that are not sitting at an empty, unchanging
    prompt. One SETTLE for all of them, so checking dozens of tabs stays quick."""
    first, busy = {}, {}
    todo = [s for s in sessions if s["connected"]]      # no shell left to interrupt
    for s in todo:
        try:
            first[s["id"]] = await p.call("read", s["id"])
        except RuntimeError as e:
            busy[s["id"]] = f"its screen cannot be read ({e})"
    if first:
        await asyncio.sleep(SETTLE)
    for tid, before in first.items():
        try:
            now = await p.call("read", tid)
        except RuntimeError as e:
            busy[tid] = f"its screen cannot be read ({e})"
            continue
        if not _at_prompt(now) or now["lines"] != before["lines"] \
                or now["cursor_row"] != before["cursor_row"]:
            busy[tid] = "something is running or typed in it"
    return busy


CLOSE_WAIT = 5


async def _close_one(p: Page, ref: str) -> str:
    s = await _resolve(p, ref, strict=True, prefer_mine=False)
    tid = s["id"]
    async with _tab_lock(s):                    # nobody can type while this is decided
        with _claims_mutex():
            why = _not_closable(s)
        why = why or (await _busy_tabs(p, [s])).get(tid)
        if why:
            raise RuntimeError(f"{s['name']} ({tid[:8]}) was not closed: {why}")
        await p.call("closeTab", tid)
        deadline = asyncio.get_running_loop().time() + CLOSE_WAIT
        while any(x["id"] == tid for x in await p.call("sessions")):
            if asyncio.get_running_loop().time() >= deadline:
                raise RuntimeError(f"{s['name']} ({tid[:8]}) is still open; Termius may be "
                                   "asking the human to confirm")
            await asyncio.sleep(0.1)
        with _claims_mutex():
            for path in (_claim_path(tid), _opened_path(tid), _dirty_path(tid)):
                path.unlink(missing_ok=True)
        _LAST_ROW.pop(tid, None)
    return f"{s['name']} ({tid[:8]})"


@mcp.tool(annotations=EXEC)
async def close_terminal(sessions: list[str] | str | None = None) -> str:
    """Close tabs that agents opened and are done with. Called with NO arguments it closes
    nothing and lists the tabs that may be closed: show that list to the human and pass
    back only the ids they agree to.
    Refused for a tab a human opened, one whose opening session is still running, one
    claimed by another session, or one with a command running or text typed. A job left
    in the background (`&` without nohup) cannot be seen, and may end with its tab."""
    refs = [sessions] if isinstance(sessions, str) else sessions
    async with Page() as p:
        if p.windows > 1:
            raise RuntimeError(_window_warning(p) + " Nothing was closed.")
        if refs is None:
            ss = await p.call("sessions")
            with _claims_mutex():
                maybe = [s for s in ss if not _not_closable(s)]
            busy = await _busy_tabs(p, maybe)
            idle = [s for s in maybe if s["id"] not in busy]
            rows = []
            for s in idle:
                o = _read_opened(s["id"]) or {}
                rows.append("\t".join([
                    s["id"][:8], s["name"], "connected" if s["connected"] else "DISCONNECTED",
                    time.strftime("opened %Y-%m-%d %H:%M", time.localtime(o.get("at", 0))),
                    "by THIS session" if o.get("token") == OWNER["token"]
                    else "by a session that has ended"]))
            head = (f"{len(idle)} of {len(ss)} tabs may be closed; nothing was closed."
                    + (f" {len(busy)} more are busy." if busy else ""))
            return "\n".join([head] + rows)
        refs = [r.strip() for r in refs if r and r.strip()]
        if not refs:
            raise ValueError("sessions is empty; leave it out to list what may be closed")
        closed, kept = [], []
        for ref in dict.fromkeys(refs):
            try:
                closed.append(await _close_one(p, ref))
            except RuntimeError as e:           # one tab must not stop the rest
                kept.append(str(e))
    if not closed:
        raise RuntimeError("nothing was closed.\n" + "\n".join(kept))
    return "\n".join([f"closed {len(closed)}: " + ", ".join(closed)] + kept)


@mcp.tool(annotations=CLAIM)
async def claim_terminal(session: str) -> str:
    """Claim a Termius tab for this session. run_command / send_key / send_text refuse
    any tab this session has not claimed, so another agent cannot slip commands in
    between yours. Refused while another live session holds it. A claim ends with
    release_terminal, when this session's MCP process exits, or after 15 min with no
    input call. Prefer a tab of your own over one a human or another agent is using."""
    async with Page() as p:
        s = await _resolve(p, session, strict=True, prefer_mine=False)
    with _claims_mutex():
        c = _read_claim(s["id"])
        if c and not _mine(c):
            raise RuntimeError(f"session {s['name']} is already claimed by {_describe(c)}")
        _write_claim(s["id"], c["since"] if c else None)
    return f"[{s['name']} {s['id'][:8]}] claimed by this session ({OWNER['session']}, pid {OWNER['pid']})"


@mcp.tool(annotations=CLAIM)
async def release_terminal(session: str) -> str:
    """Release a tab this session claimed. Release when your work on the tab is done."""
    async with Page() as p:
        s = await _resolve(p, session, strict=True, prefer_mine=False)
    with _claims_mutex():
        c = _read_claim(s["id"])
        if c and not _mine(c):
            raise RuntimeError(f"session {s['name']} is claimed by {_describe(c)}, not by "
                               "this session; only its owner can release it")
        _claim_path(s["id"]).unlink(missing_ok=True)
    return f"[{s['name']} {s['id'][:8]}] " + ("released" if c else "was not claimed")


# Where this session's last read of each tab ended: the row, and the text that was on
# it. The row alone is not enough -- reading again FROM that row re-returns the line the
# cursor was sitting on, so the text is kept to tell "the same line again" (drop it)
# from "that line has grown since" (return it whole). Swept with the tab's markers.
_LAST_ROW: dict[str, tuple[int, str]] = {}


@mcp.tool(annotations=READ)
async def read_terminal(session: str | None = None, lines: int = 40,
                        scrollback: bool = False, new_only: bool = False) -> str:
    """Read terminal text (ANSI stripped, blank runs collapsed). Default: last `lines`
    lines of the screen. `scrollback=true` reads the whole history (capped).
    `new_only=true` returns only what appeared since this session's previous read of
    this tab -- use it when polling a long-running command, so each poll costs the new
    output instead of the whole screen again."""
    async with Page() as p:
        s = await _resolve(p, session)
        seen = _LAST_ROW.get(s["id"]) if new_only else None
        if scrollback:
            data = await p.call("scrollback", s["id"])
        elif seen:
            data = await p.call("read", s["id"], seen[0])
        else:
            data = await p.call("read", s["id"])
        warn = _window_warning(p)
    text = _clean(data["lines"])
    limit = MAX_LINES if scrollback else max(1, min(lines, MAX_LINES))
    if not scrollback:
        cursor_line = text[-1] if text else ""
        if seen and text and text[0] == seen[1]:
            text = text[1:]                 # the cursor line, unchanged since last time
        elif not new_only:
            text = text[-limit:]
        _LAST_ROW[s["id"]] = (data.get("cursor_row", 0), cursor_line)
    if new_only and not text:
        return f"[{s['name']}] (nothing new since the last read)"
    return f"[{s['name']}]\n" + _cap(text, limit) + (f"\n{warn}" if warn else "")


@mcp.tool(annotations=TYPE)
async def send_text(text: str, session: str | None = None) -> str:
    """Type literal text at the cursor WITHOUT pressing Enter (nothing runs).
    Use send_key('enter') to submit, or run_command to execute and collect output."""
    if "\r" in text or "\n" in text:
        raise ValueError("send_text must not contain newlines; use run_command to execute.")
    async with Page() as p:
        s = await _resolve(p, session, strict=True)
        async with _tab_lock(s):
            _require_claim(s)
            _raise_if_dirty(s)
            await p.call("input", s["id"], text)
            await asyncio.sleep(0.3)
            data = await p.call("read", s["id"])
    return f"[{s['name']}]\n" + "\n".join(_clean(data["lines"])[-3:])


@mcp.tool(annotations=TYPE)
async def send_key(key: str, session: str | None = None) -> str:
    """Send one control key: enter, tab, esc, backspace, ctrl-c, ctrl-d, ctrl-u, ctrl-l,
    ctrl-z, ctrl-r, up, down, left, right, q, y, n. Note 'enter' submits whatever is typed.

    A blocked tab accepts only ctrl-c, and only stays unblocked if the interrupt really
    brought back a clean prompt."""
    key = key.lower()
    seq = KEYS.get(key)
    if seq is None:
        raise ValueError(f"unknown key {key!r}; one of: {', '.join(KEYS)}")
    async with Page() as p:
        s = await _resolve(p, session, strict=True)
        async with _tab_lock(s):
            _require_claim(s)
            reason = _dirty_reason(s["id"])
            if reason and key != "ctrl-c":
                raise RuntimeError(_dirty_message(s, reason))
            await p.call("input", s["id"], seq)
            await asyncio.sleep(0.4)
            data = await p.call("read", s["id"])
            note = ""
            if reason and key == "ctrl-c":
                await asyncio.sleep(SETTLE)
                again = await p.call("read", s["id"])
                if _at_prompt(again) and again["lines"] == data["lines"] \
                        and again["cursor_row"] == data["cursor_row"]:
                    _clear_dirty(s["id"])
                    note = "\n(tab unblocked: back at a clean prompt)"
                else:
                    note = "\n(tab still blocked: not back at a clean prompt)"
    return f"[{s['name']}]\n" + "\n".join(_clean(data["lines"])[-5:]) + note


# ---------- exit codes and sudo --------------------------------------------
# A terminal hands back text, not a process result, so the exit code has to be asked
# for: every command gets `; printf '\nkcrc=%s\n' $?` appended and that line is taken
# back out of the output. Without it the caller can only guess success from wording.
RC_MARK = "kcrc"
def _rc_mark() -> str:
    """A fresh marker per call. A fixed one can be printed by the command's own output,
    and then a timed-out command reports the exit code of nothing at all."""
    return f"{RC_MARK}-{uuid.uuid4().hex[:8]}"


def _rc_suffix(mark: str) -> str:
    return f"; printf '\\n{mark}=%s\\n' $?"


def _rc_re(mark: str) -> re.Pattern:
    return re.compile(rf"^{re.escape(mark)}=(-?\d+)$")


# A trailing backslash is not here: shlex already rejects a dangling escape, and it can
# tell `echo foo\\` (complete, prints a backslash) from `echo foo\` (a continuation).
# Tails that leave the shell waiting for more input, or that would make the exit-code
# suffix part of a pipeline instead of the command which reports it. Everything else is
# left to the shell on purpose: a command that cannot finish on its own (an unclosed
# `if`, a heredoc) never prints the marker, so it times out, and a tab that did not
# finish is blocked until ctrl-c (see _mark_dirty). Trying to recognise every piece of
# shell grammar here only produced false refusals of valid commands.
OPEN_TAIL = ("|", "||", "&&", "|&", "<&", ">>&", ">&", "&>", "&>>")


def _has_comment(command: str) -> bool:
    """True when an unquoted, unescaped `#` starts a shell comment. Such a comment would
    swallow the exit-code marker, and then a command that ran cannot be told from one
    that never finished. Quotes and escapes are tracked only so a `#` inside them is
    text: `echo "a # b"`, `echo a#b` and `echo foo\\;#bar` are not comments."""
    quote, escaped, in_word = None, False, False
    for ch in command:
        if escaped:
            escaped, in_word = False, True
        elif ch == "\\" and quote != "'":
            escaped, in_word = True, True
        elif quote:
            if ch == quote:
                quote = None
            in_word = True
        elif ch in "'\"":
            quote, in_word = ch, True
        elif ch == "#" and not in_word:
            return True
        elif ch.isspace() or ch in ";|&()<>":
            in_word = False
        else:
            in_word = True
    return False


def _with_rc(command: str, mark: str) -> str:
    """What to type so the shell reports the exit code. Only the checks that are exact
    are made here; the rest is handled by requiring the marker before a call counts as
    done, and by blocking the tab when it does not come back."""
    base = command.rstrip()
    try:
        shlex.split(command)
    except ValueError as e:                     # unbalanced quote, dangling backslash
        raise ValueError(f"this command is not complete ({e}), so the shell would wait for "
                         "the rest of it. Quote it fully, or use run_script.") from None
    if base.endswith(OPEN_TAIL):
        raise ValueError(f"this command ends in {base[-3:].strip()!r}, so the shell would "
                         "wait for the rest of it, or the exit-code marker would become "
                         "part of a pipeline. Send one complete command, or put the whole "
                         "thing in run_script.")
    if _has_comment(command):
        raise ValueError("a comment would swallow the exit-code marker, and then there is "
                         "no way to tell this command apart from one that never finished. "
                         "Drop the comment.")
    if base.endswith("&"):                      # background: no `;` after `&`
        return base + f" printf '\\n{mark}=%s\\n' $?"
    base = base[:-1].rstrip() if base.endswith(";") else base
    if not base:
        raise ValueError("empty command")
    return base + _rc_suffix(mark)


def _take_rc(body: list[str], mark: str) -> tuple[list[str], int | None]:
    """The output up to the marker line, and the code it carried. Everything after the
    marker is the shell drawing its next prompt -- one line of it for most shells, two
    for the framed ones (powerlevel10k, starship, Kali), and a stray prompt line read
    back as data made put_file compare a prompt against an md5."""
    rc_re = _rc_re(mark)
    for i in range(len(body) - 1, -1, -1):
        m = rc_re.match(body[i].strip())
        if m:
            rest = body[:i]
            # the marker's own leading \n (there so it lands on its own line even when
            # the output had no trailing newline) must not show up as a blank line
            while rest and not rest[-1].strip():
                rest.pop()
            return rest, int(m.group(1))
    return body, None


def _sudo_wrap(command: str) -> str:
    """`sudo -n -- sh -c '<command>'`: the whole command line runs as root (pipes and
    redirections included, which `sudo cmd | other` would not do). `-n` never prompts --
    the password was dealt with by _sudo_preauth before this command existed, so nothing
    running here can be asked for it."""
    return f"sudo -n -- sh -c {shlex.quote(command)}"


def _sudo_preauth_cmd(mark: str) -> str:
    """`sudo -v` on its own, with the prompt marker passed in the ENVIRONMENT.

    `sudo -p <mark>` puts the marker in argv, where any local user can read it off `ps`
    or /proc/<pid>/cmdline; a program running under that sudo could then print the marker
    itself and be handed the vault password. sudo reads SUDO_PROMPT from its own
    environment instead, and a setuid binary's environ is not readable by other users.
    Validating first also means the caller's command has not started yet, so there is
    nothing on the host that could forge the prompt at the moment we answer it."""
    return f"SUDO_PROMPT={shlex.quote(mark)} sudo -v"


async def _answer_sudo(p: Page, s: dict) -> None:
    """Have the Termius renderer type its own saved password for this host into the tab.
    The bridge reads it and types it INSIDE the renderer and returns nothing, so the
    password never crosses the CDP wire, never enters this process, and cannot reach
    the model. It is still a secret being typed into a shell: only ever for a prompt
    this server put there itself (the per-call marker)."""
    await p.call("typeHostPassword", s["id"])


async def _run_locked(p: Page, s: dict, command: str, timeout: int,
                      sudo_mark: str | None = None, rc_re: re.Pattern | None = None):
    if not s["connected"]:
        raise RuntimeError(f"session {s['name']} is disconnected")
    before = await p.call("read", s["id"])
    prompt = ANSI.sub("", before["prompt_line"]).rstrip()
    # The cursor line must BE an idle shell prompt, or typing now would queue keystrokes
    # into a running program's stdin for the shell to execute later. Two layers, since the
    # line alone cannot tell a prompt from program output that happens to end in "%":
    #   1. the cursor sits right after "<prompt symbol> " with nothing to its right;
    #   2. the screen does not change over SETTLE seconds (a live progress bar does).
    if not _at_prompt(before):
        raise RuntimeError("cursor is not at a shell prompt (a command is still running, "
                           "or text is already typed). Check with read_terminal; use "
                           "send_key('ctrl-c') to interrupt or ctrl-u to clear the line.")
    await asyncio.sleep(SETTLE)
    again = await p.call("read", s["id"])
    if again["lines"] != before["lines"] or again["cursor_row"] != before["cursor_row"] \
            or not _at_prompt(again):
        raise RuntimeError("the screen is still changing, so something is still running "
                           "in this tab; nothing was sent. Check with read_terminal.")
    start = again["prompt_row"]
    # Type first, Enter later. The echo's last row is wherever the cursor sits
    # once typing settles; output starts on the row after it. Counting rows from
    # the command length is wrong: zsh's line editor wraps by itself (rows are
    # not flagged as soft-wrapped) and CJK / emoji take two cells each.
    await p.call("input", s["id"], command)
    echo_end, prev = None, None
    for _ in range(20):
        await asyncio.sleep(0.1)
        cur = await p.call("read", s["id"], start)
        if prev is not None and cur["lines"] == prev["lines"] \
                and cur["cursor_row"] == prev["cursor_row"]:
            echo_end = cur["cursor_row"]
            break
        prev = cur
    if echo_end is None:
        await p.call("input", s["id"], "\x15")      # ctrl-u: leave the line empty
        raise RuntimeError("typed command never settled on screen; line cleared, nothing ran")
    await p.call("input", s["id"], "\r")
    start = echo_end + 1
    status, last, stable = "timeout", None, 0
    answered = 0                        # how many sudo prompts have been answered
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        await asyncio.sleep(0.25)
        data = await p.call("read", s["id"], start)
        cur = _clean(data["lines"])
        tail = cur[-1] if cur else ""
        stable = stable + 1 if cur == last else 0
        last = cur
        # sudo is asking, with the marker THIS call put in SUDO_PROMPT. The whole line
        # must BE the marker: `endswith` would hand the password to anything that prints
        # a line ending in it, and the marker is not a secret. Read from after the echo,
        # so the marker in the typed command line cannot trigger it either.
        #
        # Counted, not flagged: typing the password leaves sudo's prompt on screen (the
        # password is not echoed, and the blank line the Enter makes is trimmed away), so
        # "the marker is the last line" stays true while PAM is still checking. A flag
        # read that as a second prompt and refused a CORRECT password on any host that
        # took longer than one poll. A real re-prompt prints the marker AGAIN, on its own
        # new line, after "Sorry, try again."
        prompts = sum(1 for ln in cur if ln.strip() == sudo_mark) if sudo_mark else 0
        if prompts > answered:
            if answered:
                await p.call("input", s["id"], "\x03")      # ctrl-c: never type it twice
                raise SudoRefused("sudo asked again, so the password Termius has saved for "
                                  "this host was rejected; the command was interrupted and "
                                  "nothing further was typed")
            try:
                await _answer_sudo(p, s)
            except Exception as e:
                await p.call("input", s["id"], "\x03")
                raise RuntimeError(f"sudo needs a password and none could be typed: {e}. "
                                   "The command was interrupted; answer it in Termius, or "
                                   "run a command that does not need sudo.") from None
            answered, stable, last = prompts, 0, None
            continue
        # A prompt-looking last line only counts when the cursor really sits after a
        # prompt: "Downloading... 45%" stays on screen unchanged for seconds while the
        # program is still running, and used to be reported as done. The marker has to
        # be there too: a continuation prompt is a prompt by every other test, and
        # calling that done gets the NEXT command typed into the continuation.
        # Finished means the marker came back. A prompt on screen is not enough by
        # itself: a continuation prompt is a prompt by every other test, and a command
        # that prints the current PS1 and keeps running (`printf "$PS1"; sleep 3`) looks
        # exactly like one that returned -- and then the next command is typed into a
        # program that is still in the foreground. Nothing legitimate loses its marker
        # now that a swallowing comment is refused up front.
        if cur and (rc_re is None or any(rc_re.match(ln.strip()) for ln in cur)) \
                and (tail == prompt or (_at_prompt(data) and stable >= 4)):
            status = "done"
            break
        if stable >= 8 and tail.endswith((":", "?", "]")):
            status = "waiting-for-input"
            break

    return status, last, prompt


async def _run_one(p: Page, s: dict, typed: str, timeout: int,
                   sudo_mark: str | None = None) -> dict:
    """Type one prepared line and return {status, rc, body}: the OUTPUT only, with the
    echo, the prompt, the exit-code marker and any sudo prompt taken out."""
    mark = _rc_mark()
    status, last, _ = await _run_locked(p, s, _with_rc(typed, mark), timeout,
                                        sudo_mark=sudo_mark, rc_re=_rc_re(mark))
    body = list(last or [])
    if status == "done" and body:
        body = body[:-1]                        # drop the fresh prompt
    body, rc = _take_rc(body, mark)
    if sudo_mark:                               # the prompt sudo printed for us
        body = [ln for ln in body if ln.strip() != sudo_mark]
    return {"status": status, "rc": rc, "body": body}


class SudoRefused(RuntimeError):
    """The host would not authorise sudo. Separate from every other failure because it
    must not be retried: each attempt spends one of the account's login attempts, and
    pam_faillock locks it at three by default."""


async def _sudo_preauth(p: Page, s: dict, timeout: int) -> None:
    """Validate sudo once, in a command of its own, before the caller's command exists.
    Raises when the password was refused or none is saved; the caller must not retry,
    because the next attempt spends another of the host's login attempts on a password
    already known to be wrong (pam_faillock locks the account at three)."""
    mark = f"kcsudo-{uuid.uuid4().hex[:8]}"
    out = await _run_one(p, s, _sudo_preauth_cmd(mark), max(5, min(timeout, 60)),
                         sudo_mark=mark)
    if out["status"] != "done" or out["rc"] != 0:
        # Interrupt whatever it is sitting on. `sudoers` can keep PAM's own prompt
        # instead of SUDO_PROMPT (passprompt_override off), and a PAM module can ask for
        # something else entirely (an OTP). The password is correctly not typed at a
        # prompt we did not create -- but leaving that prompt on screen means the next
        # run_command types a shell command into it, which is both a wasted login
        # attempt and a command going somewhere nobody meant it to go.
        if out["status"] != "done":
            _mark_dirty(s["id"], f"sudo authorisation did not finish "
                                 f"(status={out['status']})")
        with contextlib.suppress(Exception):
            await p.call("input", s["id"], "\x03")
        tail = " / ".join(out["body"][-2:]) or "(no output)"
        raise SudoRefused(f"sudo could not be authorised on {s['name']} "
                          f"(exit={out['rc']}, status={out['status']}): {tail}. The line "
                          "was interrupted, nothing was run as root, and the password will "
                          "not be typed again. If the host asks for something other than a "
                          "password (an OTP), answer it in Termius yourself.")


async def _exec(p: Page, s: dict, command: str, timeout: int, sudo: bool = False) -> dict:
    """One command line, as the caller or (sudo=True) as root.

    A command that does not come back to its exit-code marker leaves the tab in an
    unknown state, so it is blocked until ctrl-c is seen to restore a clean prompt. That
    -- not a model of shell grammar -- is what keeps the next command out of a running
    program or a continuation prompt."""
    _raise_if_dirty(s)
    if not sudo:
        out = await _run_one(p, s, command, timeout)
    else:
        await _sudo_preauth(p, s, timeout)
        out = await _run_one(p, s, _sudo_wrap(command), timeout)
    if out["status"] != "done":
        _mark_dirty(s["id"], f"the last command did not finish (status={out['status']})")
    return out


def _rc_bit(out: dict) -> str:
    """The exit code and, when it did not finish, why."""
    bit = f" exit={out['rc']}" if out["rc"] is not None else " exit=?"
    if out["status"] != "done":
        bit += f" status={out['status']} (NOT necessarily finished; " \
               "the tab is blocked until send_key('ctrl-c'))"
    elif out["rc"] is None:
        bit += " (no exit-code marker came back: a trailing comment or an interactive "\
               "program can swallow it)"
    return bit


def _fmt_result(name: str, out: dict, cap: int, hint: str = "") -> str:
    """One short header line, then the output. The command itself is NOT repeated: the
    caller sent it and paying for it twice is the single largest waste in a long script."""
    return f"[{name}]" + _rc_bit(out) + hint + "\n" + (
        _cap(out["body"], cap) if out["body"] else "(no output)")


@mcp.tool(annotations=EXEC)
async def run_command(command: str, session: str | None = None, timeout: int = 30,
                      sudo: bool = False) -> str:
    """EXECUTE one shell command line in an open Termius tab and return its OUTPUT and
    its EXIT CODE (`exit=N`). The command text is not echoed back, so there is no need
    to add `; echo RC=$?` or a success marker yourself.
    `sudo=true` runs it as root: Termius types its own saved password for the host, which
    is never read by this server and never returned. A prompt it cannot answer is
    interrupted rather than left hanging.
    Still running or waiting for input at `timeout`: returns what it has with a status.
    The tab must be claimed by this session first (claim_terminal / connect_host).
    To name a host instead of a tab, use run_on_host: it connects and claims by itself.
    For a whole script or a file, use run_script / put_file instead of pasting one line."""
    if "\n" in command or "\r" in command:
        raise ValueError("one command per call (no newlines); use run_script for a script")
    timeout = max(1, min(timeout, 600))
    async with Page() as p:
        s = await _resolve(p, session, strict=True)
        async with _tab_lock(s):
            _require_claim(s)
            out = await _exec(p, s, command, timeout, sudo=sudo)
            _touch_claim(s)        # a long command must not leave the claim looking idle
    return _fmt_result(s["name"], out, MAX_LINES)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
