"""run_on_host: one call does connect / claim / run / release, for one host or several."""
import pytest

import server
from conftest import FakeTerm, run
from test_connect import HOSTS, ConnectBridge, _fast_sleep


@pytest.fixture
def rb(monkeypatch, lockdir):
    """Two saved hosts; every tab that opens answers `uptime` and `id -u`."""
    b = ConnectBridge([FakeTerm("aaaa1111-0000-0000-0000-000000000001")], HOSTS,
                      term_outputs={"uptime": ["up 7 days"], "id -u": ["1000"]})
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server.asyncio, "sleep", _fast_sleep)
    monkeypatch.delenv("TERMIUS_CONNECT_ALLOW", raising=False)
    return b


def opened(b, label):
    """Every tab this test opened for `label`, closed again or not."""
    return [t for t in [*b.terms.values(), *getattr(b, "gone", {}).values()] if t.name == label]


def test_one_call_covers_several_hosts_and_closes_its_tabs(rb):
    out = run(server.run_on_host(["web-1", "db-1"], "uptime", timeout=5))
    assert rb.connect_calls == ["web-1", "db-1"]            # one tab each, in order
    assert out.splitlines()[0].startswith("2 host(s), 2 ok, 0 failed")
    assert "=== web-1 [" in out and "=== db-1 [" in out
    assert out.count("exit=0") == 2 and out.count("up 7 days") == 2
    assert "; tabs closed" in out and len(rb.terms) == 1     # only the one that was there
    for label in ("web-1", "db-1"):
        assert server._read_claim(opened(rb, label)[0].id) is None


def test_a_reused_tab_is_released_not_closed(rb):
    run(server.connect_host("web-1", probe=False))
    tab = opened(rb, "web-1")[0]
    run(server.release_terminal(tab.id))
    out = run(server.run_on_host(["web-1"], "uptime", timeout=5))
    assert tab.id in rb.terms and server._read_claim(tab.id) is None
    assert "0 tab(s) closed, 1 left open" in out


def test_a_tab_whose_command_did_not_finish_is_left_open(rb, monkeypatch):
    real = server._run_one

    async def hang(p, s, typed, timeout, sudo_mark=None):
        if typed == "uptime":
            return {"status": "timeout", "rc": None, "body": ["so far"]}
        return await real(p, s, typed, timeout, sudo_mark)
    monkeypatch.setattr(server, "_run_one", hang)
    out = run(server.run_on_host(["web-1"], "uptime", timeout=5))
    assert "1 did not finish" in out and "1 left open" in out
    assert opened(rb, "web-1")[0].id in rb.terms


def test_file_tools_close_the_tab_they_opened_unless_kept(rb):
    async def use(keep):
        async with server._target("web-1", None, 5, keep) as (_, s):
            return s["id"]
    assert run(use(False)) not in rb.terms
    tid = run(use(True))
    assert tid in rb.terms and server._mine(server._read_claim(tid))


def test_each_result_is_saved_uncapped_as_soon_as_its_host_is_done(rb, monkeypatch):
    rb.term_outputs["spew"] = [f"line {i}" for i in range(500)]
    real, seen = server._run_one_host, []

    async def spy(name, *a):
        seen.append(next(server.XFER_DIR.glob("run-*.txt")).read_text())
        return await real(name, *a)
    monkeypatch.setattr(server, "_run_one_host", spy)
    out = run(server.run_on_host(["web-1", "db-1"], "spew", timeout=5))
    path = next(server.XFER_DIR.glob("run-*.txt"))
    assert str(path) in out.splitlines()[0]
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert "line 250" not in out and path.read_text().count("line 250") == 2
    assert "=== web-1" not in seen[0]
    assert "=== web-1" in seen[1] and "=== db-1 [" not in seen[1]     # before the second ran


def test_one_result_writes_no_file_and_an_unsafe_folder_does_not_stop_the_command(rb, tmp_path,
                                                                                  monkeypatch):
    assert "full output" not in run(server.run_on_host("web-1", "uptime", timeout=5))
    assert not server.XFER_DIR.exists()
    monkeypatch.setattr(server, "XFER_DIR", tmp_path / "link")
    (tmp_path / "link").symlink_to(tmp_path)
    out = run(server.run_on_host(["web-1", "db-1"], "uptime", timeout=5))
    assert "2 ok" in out and "full output" not in out


def test_only_this_servers_old_result_files_are_dropped(lockdir):
    server.XFER_DIR.mkdir(mode=0o700)
    old = [server.XFER_DIR / n for n in ("run-20200101-000000-abcd.txt", "run-notes.txt", "a.log")]
    for f in old:
        f.write_text("x")
        server.os.utime(f, (0, 0))
    server._new_report(["web-1"], "uptime")
    assert [f.exists() for f in old] == [False, True, True]


def test_a_host_is_probed_once_and_its_os_is_shown_where_it_helps(rb, monkeypatch):
    rb.probe_out = ["kcprobe os=CentOS release 6.10|kernel=2.6.32|arch=x86_64|shell=bash|iproute2=x"]
    rb.term_outputs["pgrep -fa x"] = ["pgrep: invalid option -- 'a'"]
    probes = []
    real = server._probe_host

    async def count(p, s):
        probes.append(s["host"])
        return await real(p, s)
    monkeypatch.setattr(server, "_probe_host", count)
    out = run(server.run_on_host("web-1", "uptime", timeout=5, keep=True))
    assert "CentOS" not in out                              # nothing went wrong: no noise
    opened(rb, "web-1")[0].rcs["pgrep -fa x"] = 2
    out = run(server.run_on_host("web-1", "pgrep -fa x", timeout=5))
    assert "exit=2 (os=CentOS release 6.10; kernel=2.6.32; shell=bash)" in out
    run(server.close_terminal(opened(rb, "web-1")[0].id))
    run(server.run_on_host("web-1", "uptime", timeout=5))   # a new tab, no new probe
    assert probes == ["web-1"] and len(rb.connect_calls) == 2


def test_a_new_tab_still_printing_its_motd_is_waited_for(rb, monkeypatch):
    """With the facts known there is no probe, and so nothing else that waits."""
    run(server.run_on_host("web-1", "uptime", timeout=5))
    real, reads = rb._read, []

    def slow(tid, start=None):
        out = real(tid, start)
        reads.append(tid)
        if len(reads) <= 3:
            out.update(before_cursor="Welcome to", prompt_line="Welcome to", cursor_x=10)
        return out
    monkeypatch.setattr(rb, "_read", slow)
    assert "1 ok, 0 failed" in run(server.run_on_host("web-1", "uptime", timeout=5))


def test_facts_do_not_outlive_a_change_of_address(lockdir):
    server._remember_facts("Web-1", "10.0.0.1", {"os": "CentOS 6"})
    assert server._known_facts("web-1", "10.0.0.1")["facts"] == {"os": "CentOS 6"}
    assert server._known_facts("web-1", "10.0.0.9") is None
    (server.LOCK_DIR / server.FACTS_FILE).write_text("[broken")
    assert server._known_facts("web-1", "10.0.0.1") is None


def test_a_failed_probe_is_not_repeated_on_every_call(rb, monkeypatch):
    calls = []

    async def fails(p, s):
        calls.append(1)
        return None, "no probe line came back"
    monkeypatch.setattr(server, "_probe_host", fails)
    for _ in range(2):
        assert "1 ok" in run(server.run_on_host("web-1", "uptime", timeout=5))
    assert calls == [1]


def test_a_single_host_can_be_passed_as_a_string(rb):
    out = run(server.run_on_host("web-1", "uptime", timeout=5))
    assert "1 host(s), 1 ok, 0 failed" in out and "up 7 days" in out


def test_a_claim_the_caller_already_held_is_left_alone(rb):
    """connect_host, then run_on_host on the same host: releasing a claim this call did
    not create takes the tab out from under the caller's own next command, and hands
    another session the gap."""
    run(server.connect_host("web-1", probe=False))
    tab = opened(rb, "web-1")[0]
    assert server._mine(server._read_claim(tab.id))
    run(server.run_on_host(["web-1"], "uptime", timeout=5))
    assert server._mine(server._read_claim(tab.id))     # still held, not given away


def test_a_claim_this_call_created_is_still_released(rb):
    run(server.run_on_host(["web-1"], "uptime", timeout=5))
    assert server._read_claim(opened(rb, "web-1")[0].id) is None


def test_a_failing_host_does_not_stop_the_others(rb):
    out = run(server.run_on_host(["web-1", "nope-9", "db-1"], "uptime", timeout=5))
    assert "2 ok, 1 failed" in out
    assert "=== nope-9 FAILED: no saved host" in out
    assert out.count("up 7 days") == 2                      # the other two still ran
    assert rb.connect_calls == ["web-1", "db-1"]


def test_a_blocked_tab_fails_only_its_own_host(rb):
    run(server.run_on_host(["web-1"], "uptime", timeout=5, keep=True))
    tab = opened(rb, "web-1")[0]
    server._mark_dirty(tab.id, "left by a timed-out command")
    out = run(server.run_on_host(["web-1", "db-1"], "uptime", timeout=5))
    assert "1 ok, 1 failed" in out
    assert "=== web-1 FAILED: tab web-1 is blocked" in out
    assert "up 7 days" in out                               # db-1 still ran


def test_keep_leaves_the_tabs_claimed_for_follow_up(rb):
    out = run(server.run_on_host(["web-1"], "uptime", timeout=5, keep=True))
    assert "tabs left open and claimed" in out
    assert server._mine(server._read_claim(opened(rb, "web-1")[0].id))


def test_repeat_samples_every_host_per_round_and_waits_between(rb, monkeypatch):
    slept = []

    async def record(t):
        slept.append(t)
    monkeypatch.setattr(server.asyncio, "sleep", record)
    out = run(server.run_on_host(["web-1", "db-1"], "uptime", timeout=5,
                                 repeat=2, interval=30))
    assert "2 rounds 30s apart" in out
    order = [l for l in out.splitlines() if l.startswith("=== ")]
    assert [o.split(" [")[0] for o in order] == [
        "=== web-1 round 1/2", "=== db-1 round 1/2",
        "=== web-1 round 2/2", "=== db-1 round 2/2"]
    assert 30 in slept and slept.count(30) == 1             # waited once, between rounds
    # round 2 reused the tabs instead of opening more
    assert rb.connect_calls == ["web-1", "db-1"]


def test_a_kept_tab_is_reused_by_the_next_call(rb):
    run(server.run_on_host(["web-1"], "uptime", timeout=5, keep=True))
    run(server.run_on_host(["web-1"], "uptime", timeout=5))
    assert rb.connect_calls == ["web-1"] and len(opened(rb, "web-1")) == 1


def test_per_host_output_is_capped_so_hosts_cannot_crowd_each_other_out(rb):
    for t in list(rb.terms.values()):
        t.outputs["spew"] = [f"line {i}" for i in range(500)]
    rb.term_outputs["spew"] = [f"line {i}" for i in range(500)]
    out = run(server.run_on_host(["web-1", "db-1"], "spew", timeout=5))
    assert out.count("lines omitted") == 2
    assert len(out.splitlines()) < 300


def test_exit_code_comes_back_per_host(rb):
    rb.term_outputs = {"check": []}
    out = run(server.run_on_host(["web-1"], "check", timeout=5, keep=True))
    tab = opened(rb, "web-1")[0]
    assert "exit=0" in out
    tab.rcs["check"] = 2
    again = run(server.run_on_host(["web-1"], "check", timeout=5))
    assert "exit=2" in again


def test_too_many_hosts_is_refused_before_anything_opens(rb):
    with pytest.raises(ValueError, match="at most 20 hosts"):
        run(server.run_on_host([f"h{i}" for i in range(21)], "uptime"))
    assert rb.connect_calls == []


def test_a_multiline_command_is_refused_with_a_pointer_to_run_script(rb):
    with pytest.raises(ValueError, match="run_script"):
        run(server.run_on_host(["web-1"], "a\nb"))
    assert rb.connect_calls == []


def test_sudo_is_passed_through_per_host(rb):
    """Asserting only that the command ran would pass with sudo dropped on the floor, so
    the host here needs a password: the proof is that it was asked for and typed."""
    rb.sudo_mode = "ok"
    rb.term_outputs = {"id -u": ["0"]}
    out = run(server.run_on_host(["web-1"], "id -u", timeout=5, sudo=True))
    tab = opened(rb, "web-1")[0]
    ran = [c for c in tab.ran if c != server.PROBE_CMD]
    assert ran[0].startswith("SUDO_PROMPT=")            # validated first
    assert tab.ran[-1] == "id -u" and "exit=0" in out
    assert tab.renderer_typed == [rb.password]


def test_the_same_host_spelled_two_ways_is_only_asked_for_a_password_once(rb):
    """`["web-1", "WEB-1"]` is one host and one account. Keying the refusal on the raw
    string spends a second login attempt on a password already known to be wrong."""
    rb.sudo_mode = "bad"
    out = run(server.run_on_host(["web-1", "WEB-1"], "id -u", timeout=6, sudo=True))
    tabs = opened(rb, "web-1")
    assert sum(len(t.renderer_typed) for t in tabs) == 1
    assert "SKIPPED" in out


def test_a_refused_sudo_password_is_not_typed_again_in_a_later_round(rb):
    """Each attempt spends one of the account's login attempts, and pam_faillock locks it
    at three, so a round-2 retry of a password already known to be wrong is a lockout."""
    rb.sudo_mode = "bad"
    out = run(server.run_on_host(["web-1"], "id -u", timeout=6, sudo=True, repeat=2))
    tab = opened(rb, "web-1")[0]
    assert tab.renderer_typed == [rb.password]      # typed once, not once per round
    assert "FAILED" in out and "SKIPPED" in out
    assert "round 2/2 SKIPPED" in out


def test_a_host_that_did_not_finish_is_not_counted_as_ok(monkeypatch, lockdir):
    async def one(name, *a):
        status = "timeout" if name == "slow" else "done"
        return ({"status": status, "rc": None if name == "slow" else 0, "body": []},
                {"id": "x" * 8})
    monkeypatch.setattr(server, "_run_one_host", one)
    head = run(server.run_on_host(["slow", "web-1"], "uptime", timeout=1)).splitlines()[0]
    assert "1 ok, 0 failed, 1 did not finish" in head
