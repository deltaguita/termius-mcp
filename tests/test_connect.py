"""connect_host: opens a saved host in a new tab, claims it, and fails closed."""
import os
import shutil
import subprocess

import pytest

import server
from conftest import FakeBridge, FakeTerm, run


class ConnectBridge(FakeBridge):
    """FakeBridge plus a Hosts list: connecting a saved host adds a tab."""

    def __init__(self, terms, hosts, windows=1, delay_reads=0, connects=True, extra_tabs=0,
                 prompt=None, probe_out=None, term_outputs=None):
        super().__init__(terms, windows)
        self.prompt = prompt                    # address with a pending host-key prompt, or None
        self.probe_out = probe_out              # what the probe command prints on a new tab
        self.term_outputs = term_outputs or {}  # command -> output, on every new tab
        self.banner = []                        # text already on a new tab (ssh's own errors)
        self.sudo_mode = None                   # sudo state given to every new tab
        self.answered = []
        self.hosts = hosts
        self.connect_calls = []
        self.delay_reads = delay_reads          # session reads before the tab is "connected"
        self.connects = connects
        self.extra_tabs = extra_tabs            # tabs opened per connect (>1 = ambiguous)
        self._pending = {}

    def _sessions(self):
        out = super()._sessions()
        for s in out:
            tab = self._pending.get(s["id"])
            if tab:
                s["host"], s["name"] = tab["label"], tab["label"]
                s["protocol"], s["address"] = "ssh", tab["address"]
                if tab["reads"] < self.delay_reads or (self.prompt and not self.answered):
                    s["connected"] = False
                    tab["reads"] += 1
        return out

    def _answerHostKey(self, address, mode):
        if self.prompt != address or not self.connect_calls:
            return None                         # Termius asks only once a tab is connecting
        if mode == "ask":
            return {"address": address, "fingerprint": "SHA256:abc", "pressed": None}
        self.answered.append((address, mode))
        return {"address": address, "fingerprint": "SHA256:abc", "pressed": "Add and continue"}

    def _connectHost(self, label, dry_run):
        hits = [h for h in self.hosts if h["label"].lower() == label.strip().lower()]
        if not hits:
            raise RuntimeError(f"no saved host is labelled {label!r} (see list_hosts)")
        if len(hits) > 1:
            raise RuntimeError(f"{len(hits)} saved hosts are labelled {label!r}")
        h = hits[0]
        if not dry_run:
            self.connect_calls.append(h["label"])
            if self.connects:
                for i in range(self.extra_tabs or 1):
                    t = FakeTerm(f"cccc{len(self.terms):04d}-0000-0000-0000-00000000000{i}",
                                 name=h["label"], protocol="ssh", prompt="u@h $")
                    if self.probe_out is not None:
                        t.outputs[server.PROBE_CMD] = list(self.probe_out)
                    t.outputs.update(self.term_outputs)
                    t.sudo = self.sudo_mode
                    t.lines[:0] = list(self.banner)
                    self.terms[t.id] = t
                    self._pending[t.id] = {"label": h["label"], "address": h["address"], "reads": 0}
        return {"label": h["label"], "address": h["address"], "dry_run": bool(dry_run)}


HOSTS = [{"label": "web-1", "address": "10.0.0.1"}, {"label": "db-1", "address": "10.0.0.2"}]


@pytest.fixture
def cb(monkeypatch, lockdir):
    b = ConnectBridge([FakeTerm("aaaa1111-0000-0000-0000-000000000001")], HOSTS)
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server.asyncio, "sleep", _fast_sleep)
    monkeypatch.delenv("TERMIUS_CONNECT_ALLOW", raising=False)
    return b


_real_sleep = server.asyncio.sleep


async def _fast_sleep(t):
    await _real_sleep(0)


def new_tab(b):
    return [t for t in b.terms.values() if t.name == "web-1"][0]


def test_opens_the_tab_and_claims_it_for_this_session(cb):
    out = run(server.connect_host("web-1"))
    tab = new_tab(cb)
    assert cb.connect_calls == ["web-1"]
    assert "connected" in out and tab.id[:8] in out
    assert server._mine(server._read_claim(tab.id))
    # the claim is real: the new tab accepts run_command, the pre-existing one still refuses
    tab.outputs["echo hi"] = ["hi"]
    assert "hi" in run(server.run_command("echo hi", tab.id[:8]))
    with pytest.raises(RuntimeError, match="not claimed"):
        run(server.run_command("echo hi", "Local Terminal"))


def test_label_match_ignores_case(cb):
    run(server.connect_host("WEB-1"))
    assert cb.connect_calls == ["web-1"]


def test_unknown_host_opens_nothing(cb):
    with pytest.raises(RuntimeError, match="no saved host"):
        run(server.connect_host("203.0.113.9"))
    assert cb.connect_calls == [] and len(cb.terms) == 1


def test_dry_run_connects_to_nothing(cb):
    out = run(server.connect_host("web-1", dry_run=True))
    assert "dry run ok" in out
    assert cb.connect_calls == [] and len(cb.terms) == 1


def test_allowlist_blocks_other_hosts_before_anything_happens(cb, monkeypatch):
    monkeypatch.setenv("TERMIUS_CONNECT_ALLOW", "db-1, staging-1")
    with pytest.raises(RuntimeError, match="TERMIUS_CONNECT_ALLOW"):
        run(server.connect_host("web-1"))
    assert cb.connect_calls == []
    run(server.connect_host("db-1"))
    assert cb.connect_calls == ["db-1"]


def test_several_windows_refuse_to_open(monkeypatch, lockdir):
    b = ConnectBridge([FakeTerm("aaaa1111-0000-0000-0000-000000000001")], HOSTS, windows=2)
    monkeypatch.setattr(server, "Page", lambda: b)
    with pytest.raises(RuntimeError, match="Nothing was opened"):
        run(server.connect_host("web-1"))
    assert b.connect_calls == []


def test_tab_that_never_connects_is_claimed_but_reported(cb, monkeypatch):
    cb.delay_reads = 10 ** 6
    out = run(server.connect_host("web-1", wait=1))
    assert "NOT connected" in out
    assert server._mine(server._read_claim(new_tab(cb).id))


def test_only_an_unreadable_tab_sends_the_caller_to_read_terminal(cb, monkeypatch):
    """When the tab cannot be read at all there is no evidence to classify, and guessing
    one would be worse than saying so."""
    cb.delay_reads = 10 ** 6

    def unreadable(*a):
        raise RuntimeError("renderer went away")
    monkeypatch.setattr(cb, "_read", unreadable)
    out = run(server.connect_host("web-1", wait=1))
    assert "do not guess" in out and "nothing was printed" not in out


@pytest.mark.parametrize("said, expect", [
    ("ssh: connect to host 10.0.0.1 port 22: Operation timed out",
     "nothing answered: VPN down"),
    ("sre-wells@10.0.0.1: Permission denied (publickey,password).",
     "refused the credentials, so the network path is fine"),
    ("ssh: connect to host 10.0.0.1 port 22: Connection refused",
     "refused the SSH port"),
    ("ssh: Could not resolve hostname ad-9: nodename nor servname provided",
     "did not resolve"),
])
def test_a_failed_connect_says_which_layer_failed(cb, said, expect):
    """The difference between a dropped VPN and a refused password is already on the
    screen; reporting only DISCONNECTED makes the caller go and find it."""
    cb.delay_reads = 10 ** 6
    cb.banner = [said]                          # what ssh writes into the tab
    out = run(server.connect_host("web-1", wait=1))
    assert expect in out and said[:40] in out


def test_a_tab_that_printed_nothing_is_read_as_packets_being_dropped(cb):
    """The live case: with no route to the host, Termius leaves the tab empty and ssh's
    own "Operation timed out" never arrives. Sending the caller to read_terminal buys a
    blank screen, so the silence has to be read here, and named with the address."""
    cb.delay_reads = 10 ** 6
    out = run(server.connect_host("web-1", wait=1))
    assert "nothing was printed at all from 10.0.0.1" in out
    assert "no route to the host" in out and "Check this machine's route" in out
    assert "do not guess" not in out and "Terminal says" not in out


def test_no_new_tab_means_nothing_is_claimed(cb):
    cb.connects = False
    with pytest.raises(RuntimeError, match="no new tab appeared"):
        run(server.connect_host("web-1", wait=1))
    assert server._read_claim("aaaa1111-0000-0000-0000-000000000001") is None


def test_ambiguous_new_tabs_are_not_claimed(cb):
    cb.extra_tabs = 2
    with pytest.raises(RuntimeError, match="several new tabs"):
        run(server.connect_host("web-1"))
    assert all(server._read_claim(t.id) is None for t in cb.terms.values())


def test_new_tab_never_claims_a_tab_the_human_opened_earlier(monkeypatch, lockdir):
    old = FakeTerm("dddd0000-0000-0000-0000-000000000009", name="web-1", protocol="ssh")
    b = ConnectBridge([FakeTerm("aaaa1111-0000-0000-0000-000000000001"), old], HOSTS)
    b._pending[old.id] = {"label": "web-1", "address": "10.0.0.1", "reads": 0}
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server.asyncio, "sleep", _fast_sleep)
    run(server.connect_host("web-1", new_tab=True))
    assert server._read_claim(old.id) is None
    assert b.connect_calls == ["web-1"]


@pytest.fixture
def pb(monkeypatch, lockdir):
    b = ConnectBridge([FakeTerm("aaaa1111-0000-0000-0000-000000000001")], HOSTS, prompt="10.0.0.1")
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server.asyncio, "sleep", _fast_sleep)
    monkeypatch.delenv("TERMIUS_CONNECT_ALLOW", raising=False)
    monkeypatch.delenv("TERMIUS_HOSTKEY", raising=False)
    return b


def test_add_mode_accepts_a_first_time_host_key_and_reports_it(pb, monkeypatch):
    monkeypatch.setenv("TERMIUS_HOSTKEY", "add")
    out = run(server.connect_host("web-1", wait=5))
    assert pb.answered == [("10.0.0.1", "add")]
    assert "SHA256:abc" in out and "accepted" in out and "NOT connected" not in out
    assert server._mine(server._read_claim(new_tab(pb).id))


def test_once_mode_is_passed_through(pb, monkeypatch):
    monkeypatch.setenv("TERMIUS_HOSTKEY", "once")
    run(server.connect_host("web-1", wait=5))
    assert pb.answered == [("10.0.0.1", "once")]


@pytest.mark.parametrize("value", [None, "ask", "bogus", ""])
def test_by_default_a_host_key_prompt_is_reported_and_nothing_is_pressed(pb, monkeypatch, value):
    if value is not None:                          # None = unset, the default
        monkeypatch.setenv("TERMIUS_HOSTKEY", value)
    out = run(server.connect_host("web-1", wait=1))
    assert pb.answered == [] and "NOT connected" in out
    assert "SHA256:abc" in out and "ask the human" in out
    assert "packets are being dropped" not in out  # the tab is empty, but not for that


def test_run_on_host_and_get_file_name_the_waiting_prompt_too(pb, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "XFER_DIR", tmp_path / "down")
    assert "SHA256:abc" in run(server.run_on_host("web-1", "uptime", timeout=1))
    with pytest.raises(RuntimeError, match="SHA256:abc"):
        run(server.get_file("/etc/hosts", host="web-1", timeout=1))
    assert pb.answered == []


def test_calling_again_before_the_prompt_is_answered_opens_nothing(pb):
    """A second tab raised a second prompt for the address; the two could not be told
    apart, and the empty tab was then reported as packets being dropped."""
    run(server.connect_host("web-1", wait=1))
    for again in (lambda: server.connect_host("web-1", wait=1),
                  lambda: server.connect_host("web-1", wait=1, new_tab=True)):
        with pytest.raises(RuntimeError, match="SHA256:abc.*No tab was opened"):
            run(again())
    out = run(server.run_on_host("web-1", "uptime", timeout=1))
    assert "SHA256:abc" in out and "being dropped" not in out
    assert pb.connect_calls == ["web-1"] and pb.answered == []


def test_calling_again_after_the_human_answered_uses_the_same_tab(pb):
    run(server.connect_host("web-1", wait=1))
    pb.prompt = None                               # answered in Termius
    out = run(server.connect_host("web-1", wait=1))
    assert "reused existing tab" in out and pb.connect_calls == ["web-1"]


def test_a_waiting_prompt_is_reported_at_once_not_after_the_whole_wait(pb, monkeypatch):
    """The cross-process connect lock is held meanwhile, so waiting out a person would
    stop every other session from connecting."""
    slept = []

    async def sleep(t):
        slept.append(t)
        await _fast_sleep(t)
    monkeypatch.setattr(server.asyncio, "sleep", sleep)
    out = run(server.connect_host("web-1", wait=120))
    assert "SHA256:abc" in out and sum(slept) <= 1


def test_prompt_for_another_address_is_left_alone(pb):
    pb.prompt = "10.0.0.2"                         # a prompt exists, but not for web-1
    out = run(server.connect_host("web-1", wait=1))
    assert pb.answered == [] and "NOT connected" in out


def test_ambiguous_prompts_are_reported_not_answered(pb, monkeypatch):
    monkeypatch.setenv("TERMIUS_HOSTKEY", "add")
    def boom(address, mode):
        raise RuntimeError("2 host-key prompts name 10.0.0.1; nothing was pressed")
    monkeypatch.setattr(pb, "_answerHostKey", boom)
    out = run(server.connect_host("web-1", wait=1))
    assert out.count("left unanswered") == 1 and "2 host-key prompts" in out
    assert "being dropped" not in out


# ---- reuse of an existing tab ------------------------------------------------

def _web_tab(b, tid, connected=True):
    t = FakeTerm(tid, name="web-1", protocol="ssh", prompt="u@h $")
    b.terms[t.id] = t
    if not connected:
        b._pending[t.id] = {"label": "web-1", "address": "10.0.0.1", "reads": 0}
        b.delay_reads = 10 ** 6
    return t


def _mark_host(b, t, agent=True):
    """FakeBridge reports `host` from _pending; give a pre-existing tab the same. By default
    it counts as opened by THIS session (the registry is what makes a tab reusable)."""
    b._pending[t.id] = {"label": "web-1", "address": "10.0.0.1", "reads": b.delay_reads}
    if agent:
        server._mark_opened(t.id)


def test_reuses_an_unclaimed_connected_tab_instead_of_opening(cb):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    _mark_host(cb, t)
    out = run(server.connect_host("web-1"))
    assert cb.connect_calls == [] and len(cb.terms) == 2
    assert "reused existing tab dddd0001" in out
    assert server._mine(server._read_claim(t.id))


def test_new_tab_flag_skips_reuse(cb):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    _mark_host(cb, t)
    run(server.connect_host("web-1", new_tab=True))
    assert cb.connect_calls == ["web-1"] and len(cb.terms) == 3
    assert server._read_claim(t.id) is None            # the old tab was not touched


def test_tab_claimed_by_another_session_is_never_taken_or_duplicated(cb, monkeypatch):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    _mark_host(cb, t)
    with monkeypatch.context() as m:                    # write the claim as another session
        m.setattr(server, "OWNER", dict(server.OWNER, token="someone-else"))
        server._write_claim(t.id)
    with pytest.raises(RuntimeError, match="claimed by another session"):
        run(server.connect_host("web-1"))
    assert cb.connect_calls == []
    assert not server._mine(server._read_claim(t.id))


def test_several_free_tabs_are_ambiguous(cb):
    for i in (1, 2):
        _mark_host(cb, _web_tab(cb, f"dddd000{i}-0000-0000-0000-000000000001"))
    with pytest.raises(RuntimeError, match="2 tabs of web-1 are available"):
        run(server.connect_host("web-1"))
    assert cb.connect_calls == []


def test_own_claimed_tab_wins_over_a_free_one(cb):
    a = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    b2 = _web_tab(cb, "dddd0002-0000-0000-0000-000000000001")
    _mark_host(cb, a); _mark_host(cb, b2)
    server._write_claim(b2.id)
    out = run(server.connect_host("web-1"))
    assert "dddd0002" in out and server._read_claim(a.id) is None


def test_disconnected_tab_is_not_reused(cb):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001", connected=False)
    _mark_host(cb, t)
    cb.delay_reads = 0
    t2 = cb.terms[t.id]
    cb._pending[t.id]["reads"] = -10 ** 6               # stays "not connected"
    cb.delay_reads = 0
    run(server.connect_host("web-1"))
    assert cb.connect_calls == ["web-1"]


def test_dry_run_reports_reuse_and_claims_nothing(cb):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    _mark_host(cb, t)
    out = run(server.connect_host("web-1", dry_run=True))
    assert "would reuse tab dddd0001" in out
    assert server._read_claim(t.id) is None and cb.connect_calls == []


def test_a_tab_a_human_opened_is_not_reused_without_an_explicit_claim(cb):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    _mark_host(cb, t, agent=False)
    run(server.connect_host("web-1"))
    assert cb.connect_calls == ["web-1"]                # opened its own tab instead
    assert server._read_claim(t.id) is None


def test_opened_tabs_are_registered_and_the_next_call_reuses_them(cb):
    first = run(server.connect_host("web-1"))
    tab = new_tab(cb)
    assert server._read_opened(tab.id)["token"] == server.OWNER["token"]
    server._claim_path(tab.id).unlink()                 # e.g. released, or the claim idled out
    again = run(server.connect_host("web-1"))
    assert cb.connect_calls == ["web-1"]                # no second tab
    assert "reused existing tab" in again and tab.id[:8] in again
    assert server._mine(server._read_claim(tab.id))


def test_list_marks_agent_opened_tabs(cb):
    run(server.connect_host("web-1"))
    out = run(server.list_terminal_sessions())
    assert "opened by agent: THIS session" in out
    assert "opened by agent" not in [l for l in out.splitlines() if "aaaa1111" in l][0]


def test_a_tab_opened_by_another_session_is_listed_with_that_session(cb, monkeypatch):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    _mark_host(cb, t, agent=False)
    with monkeypatch.context() as m:
        m.setattr(server, "OWNER", dict(server.OWNER, token="x", session="runtime-other"))
        server._mark_opened(t.id)
    assert "opened by agent: session runtime-other" in run(server.list_terminal_sessions())


# ---- host probe --------------------------------------------------------------

PROBE_LINE = ("kcprobe os=Debian GNU/Linux 9 (stretch)|kernel=4.9.0-19-amd64|arch=x86_64"
              "|shell=bash|iproute2=ss utility, iproute2-ss170501")


@pytest.fixture
def prb(monkeypatch, lockdir):
    b = ConnectBridge([FakeTerm("aaaa1111-0000-0000-0000-000000000001")], HOSTS,
                      probe_out=[PROBE_LINE])
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server.asyncio, "sleep", _fast_sleep)
    monkeypatch.delenv("TERMIUS_CONNECT_ALLOW", raising=False)
    return b


def test_probe_reports_what_userland_is_there(prb):
    out = run(server.connect_host("web-1"))
    assert "os=Debian GNU/Linux 9 (stretch)" in out
    assert "kernel=4.9.0-19-amd64" in out and "arch=x86_64" in out
    assert "iproute2=ss utility, iproute2-ss170501" in out    # the point: pre-4.x, no `ss -H`
    assert "connected" in out and "found nothing" not in out


def test_probe_can_be_switched_off_and_then_types_nothing(prb):
    out = run(server.connect_host("web-1", probe=False))
    assert "connected" in out and "os=" not in out
    assert new_tab(prb).sent == []


def test_probe_with_no_answer_still_reports_a_working_connect(cb):
    cb.probe_out = []                                   # command runs, prints nothing
    out = run(server.connect_host("web-1"))
    assert "connected" in out and "found nothing" in out
    assert server._mine(server._read_claim(new_tab(cb).id))


def test_a_probe_that_blows_up_never_fails_the_connect(prb, monkeypatch):
    async def boom(*a, **kw):
        raise RuntimeError("cursor is not at a shell prompt")
    monkeypatch.setattr(server, "_run_locked", boom)
    out = run(server.connect_host("web-1"))
    assert "connected" in out and "cursor is not at a shell prompt" in out
    assert server._mine(server._read_claim(new_tab(prb).id))


def test_a_tab_that_never_connected_is_not_probed(prb):
    prb.delay_reads = 10 ** 6
    out = run(server.connect_host("web-1", wait=1))
    assert "NOT connected" in out and "os=" not in out
    assert new_tab(prb).sent == []
    # and it says so by staying quiet: no probe error stacked on top of "NOT connected",
    # which would read as a second, unrelated failure
    assert "host probe" not in out


def test_a_reused_tab_is_not_probed_again(cb):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    _mark_host(cb, t)
    out = run(server.connect_host("web-1"))
    assert "reused existing tab" in out and t.sent == []


def test_the_echoed_command_is_never_read_as_the_answer():
    echo = f"$ {server.PROBE_CMD}"
    assert server._parse_probe([echo]) is None
    assert server._parse_probe([echo, PROBE_LINE])["arch"] == "x86_64"


def test_probe_fields_that_came_back_empty_are_dropped():
    facts = server._parse_probe(["kcprobe os=Ubuntu 22.04|kernel=|arch=aarch64|"
                                 "shell=zsh|iproute2=-"])
    assert facts == {"os": "Ubuntu 22.04", "arch": "aarch64", "shell": "zsh"}


def test_probe_command_is_a_single_line_subshell():
    # run_command refuses newlines, and the probe goes through the same typing path
    assert "\n" not in server.PROBE_CMD and "\r" not in server.PROBE_CMD
    # sourcing os-release must not leave PRETTY_NAME etc. in the human's shell
    assert server.PROBE_CMD.startswith("(") and server.PROBE_CMD.endswith(")")


@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/bash", "/bin/zsh"])
def test_probe_runs_in_a_real_shell_with_no_os_release(shell, tmp_path):
    """The hosts that need the probe most are the ones without /etc/os-release, and a
    `.` that cannot find its file EXITS a POSIX shell -- so run the real string in a
    real shell with both release files missing and require an answer anyway."""
    if not os.access(shell, os.X_OK):
        pytest.skip(f"{shell} not present")
    cmd = (server.PROBE_CMD
           .replace("/etc/os-release", str(tmp_path / "absent"))
           .replace("/etc/redhat-release", str(tmp_path / "absent-too")))
    r = subprocess.run([shell, "-c", cmd], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    facts = server._parse_probe(r.stdout.splitlines())
    assert facts and facts["os"] and facts["kernel"] and facts["arch"]
    assert "|" not in facts["os"]           # no field ran into the next one
    if not shutil.which("ss"):
        # "iproute2 is absent" is itself the answer (use netstat), so it must come back
        # as a value. zsh prints a lone "-" as an empty line, which would lose it.
        assert facts.get("iproute2") == "none", facts
    # the caller's shell is left clean
    leak = subprocess.run([shell, "-c", f"{cmd} >/dev/null; echo \"[${{PRETTY_NAME-unset}}]\""],
                          capture_output=True, text=True)
    assert leak.stdout.strip() == "[unset]"


def test_a_tab_another_session_opened_is_not_reused(cb, monkeypatch):
    t = _web_tab(cb, "dddd0001-0000-0000-0000-000000000001")
    _mark_host(cb, t, agent=False)
    with monkeypatch.context() as m:
        m.setattr(server, "OWNER", dict(server.OWNER, token="x", session="runtime-other"))
        server._mark_opened(t.id)                       # unclaimed, opened by someone else
    run(server.connect_host("web-1"))
    assert cb.connect_calls == ["web-1"]                # own new tab, theirs untouched
    assert server._read_claim(t.id) is None
