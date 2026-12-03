"""Shared fixtures: an isolated lock directory, and a fake Termius that stands in for
the CDP bridge so the tools can be exercised without Termius running."""
import asyncio
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class FakeTerm:
    """One terminal tab. `input()` mimics a shell: typed text lands on the prompt
    line, "\\r" runs it. `busy=True` models a foreground command that has not
    returned (the cursor line is empty, no prompt).

    It models the two things the server adds to every command line: the exit-code
    suffix (`outputs` is keyed by the bare command, `rcs` gives it a code) and sudo
    (`sudo="ok"` prompts once and then runs, `sudo="bad"` keeps re-prompting)."""

    def __init__(self, tab_id, name="Local Terminal", protocol="local", prompt="me@box %"):
        self.id, self.name, self.protocol, self.prompt = tab_id, name, protocol, prompt
        self.lines = [prompt + " "]
        self.busy = False
        self.on_read = None
        self.sent = []                     # every chunk written via input()
        self.outputs = {}                  # bare command -> output lines
        self.rcs = {}                      # bare command -> exit code (default 0)
        self.ran = []                      # bare commands that actually executed
        self.sudo = None                   # None = sudo needs no password
        self.sudo_mark = None              # prompt currently on screen, if any
        self.pending = None                # (command, rc_wanted) waiting for a password

    @property
    def cursor_row(self):
        return len(self.lines) - 1

    def input(self, data):
        self.sent.append(data)
        if data == "\r":
            self._submit(self.lines[-1][len(self.prompt) + 1:])
        elif data == "\x15":
            self.lines[-1] = self.prompt + " "
        elif data == "\x03":
            self.pending, self.sudo_mark = None, None
            self.lines.append("^C")
            self.lines.append(self.prompt + " ")
        else:
            self.lines[-1] += data

    def _submit(self, typed):
        rc_wanted = typed.endswith(server.RC_SUFFIX)
        cmd = typed[:-len(server.RC_SUFFIX)] if rc_wanted else typed
        mark, inner = _split_sudo(cmd)
        if mark and self.sudo:                      # root needs a password first
            self.sudo_mark, self.pending = mark, (inner, rc_wanted)
            self.lines.append(mark)                 # sudo prints it with no newline
            return
        self._execute(inner if mark else cmd, rc_wanted)

    def _execute(self, cmd, rc_wanted):
        self.ran.append(cmd)
        self.lines += self.outputs.get(cmd, [])
        if rc_wanted:
            self.lines += ["", f"{server.RC_MARK}={self.rcs.get(cmd, 0)}"]
        self.lines.append(self.prompt + " ")

    def answer_password(self):
        """What the bridge does inside Termius: type the saved password + Enter."""
        if self.sudo == "bad":
            self.lines += ["Sorry, try again.", self.sudo_mark]
            return
        cmd, rc_wanted = self.pending
        self.pending, self.sudo_mark = None, None
        self._execute(cmd, rc_wanted)


class ShellTerm(FakeTerm):
    """A tab whose commands REALLY run, through /bin/sh on this machine. The "remote
    host" is the local machine, so the exact command strings the server types (base64
    decode spellings, md5 fallbacks, wc -c, redirections) are exercised against a real
    shell instead of a model of one."""

    def _execute(self, cmd, rc_wanted):
        self.ran.append(cmd)
        r = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True)
        self.lines += (r.stdout + r.stderr).splitlines()
        if rc_wanted:
            self.lines += ["", f"{server.RC_MARK}={r.returncode}"]
        self.lines.append(self.prompt + " ")


def _split_sudo(cmd):
    """(prompt marker, inner command) for a line this server wrapped in sudo."""
    try:
        t = shlex.split(cmd)
    except ValueError:
        return None, None
    if len(t) >= 7 and t[0] == "sudo" and t[1] == "-p" and t[3:6] == ["--", "sh", "-c"]:
        return t[2], t[6]
    return None, None


class FakeBridge:
    """Quacks like server.Page for the tools (call(fn, *args))."""

    def __init__(self, terms, windows=1):
        self.terms = {t.id: t for t in terms}
        self.windows = windows
        self.active = terms[0].id

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, fn, *args):
        return getattr(self, "_" + fn)(*args)

    def _sessions(self):
        return [{"id": t.id, "title": t.name, "name": t.name, "protocol": t.protocol,
                 "host": None, "address": None, "connected": True,
                 "active": t.id == self.active, "rendered": True, "via": "pool",
                 "mounted": True} for t in self.terms.values()]

    def _read(self, tid, start=None):
        t = self.terms[tid]
        if t.on_read:
            t.on_read(t)                   # simulate a program still drawing
        top = 0 if start is None else start
        last = t.lines[-1]
        # a busy terminal has an empty cursor line
        lines = t.lines[top:] if not t.busy else t.lines[top:] + [""]
        return {"lines": lines, "prompt_row": t.cursor_row,
                "prompt_line": "" if t.busy else last,
                "before_cursor": "" if t.busy else last,   # cursor sits at the end of the line
                "cursor_x": 0 if t.busy else len(last),
                "cursor_row": t.cursor_row + (1 if t.busy else 0), "cols": 120}

    def _scrollback(self, tid):
        return {"lines": list(self.terms[tid].lines)}

    def _input(self, tid, data):
        self.terms[tid].input(data)
        return True

    def _typeHostPassword(self, tid):
        """Stands in for the bridge: types the vault password inside the renderer and
        returns no secret. `no_password` models a key-only host."""
        if getattr(self, "no_password", False):
            raise RuntimeError("Termius has no password saved for identity 'sre-wells'")
        self.terms[tid].answer_password()
        return {"typed": True, "identity": "sre-wells"}


@pytest.fixture
def lockdir(tmp_path, monkeypatch):
    d = tmp_path / "locks"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(server, "LOCK_DIR", d)
    monkeypatch.setattr(server, "LOCK_WAIT", 0.3)
    return d


@pytest.fixture
def term():
    return FakeTerm("aaaa1111-0000-0000-0000-000000000001")


@pytest.fixture
def bridge(monkeypatch, lockdir, term):
    other = FakeTerm("bbbb2222-0000-0000-0000-000000000002", name="web-1", protocol="ssh",
                     prompt="deploy@web-1 $")
    b = FakeBridge([term, other])
    monkeypatch.setattr(server, "Page", lambda: b)
    return b


def foreign_claim(tab_id, pid=None, last=None, token="someone-else"):
    """Write a claim as if another session's MCP process held it."""
    server.LOCK_DIR.mkdir(mode=0o700, exist_ok=True)
    claim = {"pid": pid if pid is not None else os.getppid(), "token": token,
             "session": "runtime-other", "since": time.time(),
             "last": last if last is not None else time.time()}
    import json
    server._claim_path(tab_id).write_text(json.dumps(claim))
    return claim
