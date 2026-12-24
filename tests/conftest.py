"""Shared fixtures: an isolated lock directory, and a fake Termius that stands in for
the CDP bridge so the tools can be exercised without Termius running."""
import asyncio
import os
import re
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


RC_TAIL = re.compile(r"; printf '\\n(kcrc-[0-9a-f]+)=%s\\n' \$\?\s*$")
RC_BG = re.compile(r" printf '\\n(kcrc-[0-9a-f]+)=%s\\n' \$\?\s*$")


def _split_rc(typed):
    """(the command itself, the exit-code marker the server asked for or None)."""
    m = RC_TAIL.search(typed) or RC_BG.search(typed)
    return (typed[:m.start()], m.group(1)) if m else (typed, None)


def _split_sudo(cmd):
    """How this server spells sudo: ('preauth', prompt marker) for the validation step,
    ('run', inner command) for the command that runs as root, else (None, None)."""
    try:
        t = shlex.split(cmd)
    except ValueError:
        return None, None
    if len(t) == 3 and t[0].startswith("SUDO_PROMPT=") and t[1:] == ["sudo", "-v"]:
        return "preauth", t[0][len("SUDO_PROMPT="):]
    if len(t) >= 6 and t[0] == "sudo" and t[1] == "-n" and t[2:5] == ["--", "sh", "-c"]:
        return "run", t[5]
    return None, None


class FakeTerm:
    """One terminal tab. `input()` mimics a shell: typed text lands on the prompt
    line, "\\r" runs it. `busy=True` models a foreground command that has not
    returned (the cursor line is empty, no prompt).

    It models the two things the server adds to a command line: the exit-code suffix
    (`outputs` is keyed by the bare command, `rcs` gives it a code) and sudo, which is
    two commands -- `sudo -v` to validate, then the command under `sudo -n`.
    `sudo="ok"` prompts once and then validates, `sudo="bad"` keeps re-prompting,
    `sudo=None` is a NOPASSWD host that never prompts."""

    def __init__(self, tab_id, name="Local Terminal", protocol="local", prompt="me@box %"):
        self.id, self.name, self.protocol, self.prompt = tab_id, name, protocol, prompt
        self.lines = [prompt + " "]
        self.busy = False
        self.on_read = None
        self.sent = []                     # every chunk the SERVER wrote via input()
        self.renderer_typed = []           # what the renderer typed by itself (password)
        self.outputs = {}                  # bare command -> output lines
        self.rcs = {}                      # bare command -> exit code (default 0)
        self.ran = []                      # bare commands that actually executed
        self.sudo = None                   # None = sudo needs no password
        self.sudo_ok = False               # a password was accepted in this tab
        self.sudo_mark = None              # prompt currently on screen, if any
        self.sudo_prompt_prefix = ""       # text sudo's prompt is preceded by on its line
        self.sudo_delay = 0                # reads PAM takes to accept the password
        self.pending = None                # (what is waiting, rc marker)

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
        cmd, mark = _split_rc(typed)
        kind, payload = _split_sudo(cmd)
        if kind == "preauth":
            self.ran.append(cmd)
            if not self.sudo:                       # NOPASSWD: validates silently
                self.sudo_ok = True
                return self._finish(mark, 0)
            if self.sudo == "pam":
                # sudoers kept PAM's own prompt (passprompt_override off), or a PAM
                # module is asking for something else entirely. SUDO_PROMPT never
                # appears, so there is nothing this server may answer.
                self.lines.append("OTP> ")
                return
            self.sudo_mark, self.pending = payload, ("preauth", mark)
            # sudo prints the prompt with no newline, so whatever was already on that
            # line stays in front of it
            self.lines.append(self.sudo_prompt_prefix + payload)
            return
        if kind == "run":
            if self.sudo and not self.sudo_ok:      # -n never prompts
                self.ran.append(cmd)
                self.lines.append("sudo: a password is required")
                return self._finish(mark, 1)
            return self._execute(payload, mark)
        self._execute(cmd, mark)

    def _finish(self, mark, rc):
        if mark:
            self.lines += ["", f"{mark}={rc}"]
        self.lines.append(self.prompt + " ")

    def _execute(self, cmd, mark):
        self.ran.append(cmd)
        self.lines += self.outputs.get(cmd, [])
        self._finish(mark, self.rcs.get(cmd, 0))

    def answer_password(self, password):
        """What the bridge does inside Termius: type the saved password + Enter. It goes
        in through the renderer, not through the server's own input calls, which is why
        it is recorded apart from `sent`."""
        self.renderer_typed.append(password)
        if self.sudo == "bad":
            self.lines += ["Sorry, try again.", self.sudo_mark]
            return
        kind, mark = self.pending
        self.pending, self.sudo_mark = None, None
        if self.sudo_delay:
            # What a real host does: the password is not echoed, Enter leaves a blank
            # line that gets trimmed away, and sudo's prompt stays the last line on
            # screen while PAM (or LDAP behind it) is still deciding.
            self.lines.append("")
            left = {"n": self.sudo_delay}

            def accept(t):
                left["n"] -= 1
                if left["n"] <= 0:
                    t.on_read = None
                    if kind == "preauth":
                        t.sudo_ok = True
                    t._finish(mark, 0)
            self.on_read = accept
            return
        if kind == "preauth":
            self.sudo_ok = True
            self._finish(mark, 0)


class ShellTerm(FakeTerm):
    """A tab whose commands REALLY run, through /bin/sh on this machine, INCLUDING the
    exit-code suffix the server appends. The "remote host" is the local machine, so the
    exact command strings the server types (base64 decode spellings, md5 fallbacks,
    wc -c, redirections) and the marker line itself are produced by a real shell instead
    of by a model that agrees with the server by construction."""

    def _submit(self, typed):
        self.ran.append(_split_rc(typed)[0])
        r = subprocess.run(["/bin/sh", "-c", typed], capture_output=True, text=True)
        self.lines += (r.stdout + r.stderr).splitlines()
        self.lines.append(self.prompt + " ")


class FakeBridge:
    """Quacks like server.Page for the tools (call(fn, *args))."""

    PASSWORD = "Hunter2-VAULT-ONLY-IN-THE-RENDERER"

    def __init__(self, terms, windows=1):
        self.terms = {t.id: t for t in terms}
        self.windows = windows
        self.active = terms[0].id
        self.password = self.PASSWORD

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

    def _closeTab(self, tid):
        self.closed = getattr(self, "closed", []) + [tid]
        if not getattr(self, "close_ignored", False):
            self.gone = {**getattr(self, "gone", {}), tid: self.terms.pop(tid)}
        return {"id": tid}

    def _typeHostPassword(self, tid):
        """Stands in for the bridge: types the vault password inside the renderer and
        returns no secret. The password is a real string here, so a test can assert that
        this exact value never appears in what the server typed or returned -- searching
        for the word "password" would pass no matter what leaked. `no_password` models a
        key-only host."""
        if getattr(self, "no_password", False):
            raise RuntimeError("Termius has no password saved for identity 'sre-wells'")
        self.terms[tid].answer_password(self.password)
        return {"typed": True, "identity": "sre-wells"}


@pytest.fixture
def lockdir(tmp_path, monkeypatch):
    d = tmp_path / "locks"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(server, "LOCK_DIR", d)
    monkeypatch.setattr(server, "LOCK_WAIT", 0.3)
    monkeypatch.setattr(server, "XFER_DIR", tmp_path / "files")     # never the real one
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
