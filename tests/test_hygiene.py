"""Marker-file hygiene, incremental reads, and the saved OS in list_hosts."""
import fcntl
import json
import os
import stat

import pytest

import server
from conftest import FakeBridge, FakeTerm, run

LIVE = "aaaa1111-0000-0000-0000-000000000001"
GONE = "ffff9999-0000-0000-0000-000000000009"


def mode_of(path):
    return stat.S_IMODE(os.stat(path).st_mode)


# ---- file modes -------------------------------------------------------------

def test_markers_are_not_readable_by_other_accounts(lockdir):
    server._mark_opened(LIVE)
    server._write_claim(LIVE)
    assert mode_of(server._opened_path(LIVE)) == 0o600
    assert mode_of(server._claim_path(LIVE)) == 0o600


def test_a_marker_still_holds_what_the_tools_read_back(lockdir):
    server._mark_opened(LIVE)
    o = json.loads(server._opened_path(LIVE).read_text())
    assert o["token"] == server.OWNER["token"] and o["pid"] == os.getpid()


def test_no_temp_file_is_left_with_a_wider_mode(lockdir):
    server._write_claim(LIVE)
    assert sorted(p.suffix for p in lockdir.iterdir()) == [".claim"]


# ---- the sweep --------------------------------------------------------------

def test_markers_of_tabs_termius_no_longer_has_are_removed(lockdir):
    for tab in (LIVE, GONE):
        server._mark_opened(tab)
        server._write_claim(tab)
    (lockdir / f"{GONE}.lock").touch()
    server._sweep_markers([{"id": LIVE}])
    assert server._opened_path(LIVE).exists() and server._claim_path(LIVE).exists()
    assert not server._opened_path(GONE).exists()
    assert not server._claim_path(GONE).exists()
    assert not (lockdir / f"{GONE}.lock").exists()


def test_the_sweep_never_takes_a_claim_another_live_session_holds(lockdir):
    """A tab missing from the list this sweep ran against may simply have been opened and
    claimed since, by a session that is working in it right now. Its `.opened` has to
    survive too: without it `_reuse_tab` stops recognising the tab, and the next
    connect_host opens a duplicate behind that session's back."""
    from conftest import foreign_claim
    c = foreign_claim(GONE, pid=os.getpid())        # a live owner, not us
    server._mark_opened(GONE)
    server._sweep_markers([{"id": LIVE}])
    assert server._claim_path(GONE).exists()
    assert json.loads(server._claim_path(GONE).read_text())["token"] == c["token"]
    assert server._opened_path(GONE).exists()


def test_a_dead_owners_claim_is_still_collected(lockdir):
    from conftest import foreign_claim
    foreign_claim(GONE, pid=2 ** 22)                # a pid that cannot be running
    server._sweep_markers([{"id": LIVE}])
    assert not server._claim_path(GONE).exists()


def test_nothing_is_swept_while_part_of_the_tab_list_is_invisible(lockdir):
    """With a second Termius window open, a tab that is alive in the window this server
    cannot see is indistinguishable from a tab that is gone."""
    server._mark_opened(GONE)
    server._write_claim(GONE)
    server._sweep_markers([{"id": LIVE}], partial=True)
    assert server._opened_path(GONE).exists() and server._claim_path(GONE).exists()


def test_list_terminal_sessions_does_not_sweep_while_a_second_window_hides_tabs(
        monkeypatch, lockdir):
    """The tool that folds the sweep in has to pass the partial-view flag through; the
    helper refusing to sweep is no use if nobody tells it the list is incomplete."""
    server._mark_opened(GONE)
    server._write_claim(GONE)
    b = FakeBridge([FakeTerm(LIVE)], windows=2)
    monkeypatch.setattr(server, "Page", lambda: b)
    out = run(server.list_terminal_sessions())
    assert "WARNING" in out
    assert server._opened_path(GONE).exists() and server._claim_path(GONE).exists()


def test_the_sweep_leaves_the_shared_lock_files_alone(lockdir):
    for name in ("claims.mutex", "connect.lock"):
        (lockdir / name).touch()
    server._sweep_markers([])
    assert (lockdir / "claims.mutex").exists() and (lockdir / "connect.lock").exists()


def test_a_lock_someone_still_holds_is_never_unlinked(lockdir):
    """Unlinking a held lock would let the next caller make a fresh inode and leave two
    callers each believing they hold the tab."""
    path = lockdir / f"{GONE}.lock"
    path.touch()
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        server._sweep_markers([])
        assert path.exists()
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    server._sweep_markers([])               # once released, it goes
    assert not path.exists()


def test_the_sweep_also_drops_the_read_position_of_a_tab_that_is_gone(lockdir, monkeypatch):
    monkeypatch.setattr(server, "_LAST_ROW", {LIVE: (4, "x"), GONE: (9, "y")})
    server._sweep_markers([{"id": LIVE}])
    assert set(server._LAST_ROW) == {LIVE}


def test_the_sweep_survives_a_missing_directory(lockdir, monkeypatch):
    monkeypatch.setattr(server, "LOCK_DIR", lockdir / "not-there")
    server._sweep_markers([{"id": LIVE}])   # must not raise


def test_listing_sessions_sweeps(monkeypatch, lockdir):
    term = FakeTerm(LIVE)
    b = FakeBridge([term])
    monkeypatch.setattr(server, "Page", lambda: b)
    server._mark_opened(GONE)
    run(server.list_terminal_sessions())
    assert not server._opened_path(GONE).exists()


# ---- read_terminal(new_only=True) -------------------------------------------

@pytest.fixture
def one(monkeypatch, lockdir):
    term = FakeTerm(LIVE, name="web-1", protocol="ssh", prompt="u@h $")
    b = FakeBridge([term])
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server, "_LAST_ROW", {})        # per-process state, not per test
    server._write_claim(LIVE)
    return b, term


def test_new_only_returns_what_arrived_since_the_last_read(one):
    b, term = one
    term.outputs["step1"] = ["older output"]
    term.outputs["step2"] = ["fresh output"]
    run(server.run_command("step1", LIVE, timeout=5))
    run(server.read_terminal(LIVE))                 # establishes where we got to
    run(server.run_command("step2", LIVE, timeout=5))
    out = run(server.read_terminal(LIVE, new_only=True))
    assert "fresh output" in out and "older output" not in out


def test_new_only_on_a_first_read_shows_the_screen(one):
    b, term = one
    term.outputs["hello"] = ["some output"]
    run(server.run_command("hello", LIVE, timeout=5))
    out = run(server.read_terminal(LIVE, new_only=True))
    assert "some output" in out


def test_new_only_says_so_when_nothing_happened(one):
    run(server.read_terminal(LIVE))
    assert "nothing new" in run(server.read_terminal(LIVE, new_only=True))


# ---- list_hosts -------------------------------------------------------------

class HostBridge(FakeBridge):
    def __init__(self, hosts):
        super().__init__([FakeTerm(LIVE)])
        self.hosts = hosts

    def _hosts(self):
        return self.hosts


def _host(label, **kw):
    base = {"label": label, "address": "10.0.0.1", "port": 22, "group": None,
            "username": "sre-wells", "identity": "id", "auth": "password",
            "jump_hosts": 0, "os": None}
    base.update(kw)
    return base


def test_list_hosts_shows_the_os_termius_already_knows(monkeypatch, lockdir):
    b = HostBridge([_host("ad-1", os="Debian"), _host("ad-2")])
    monkeypatch.setattr(server, "Page", lambda: b)
    out = run(server.list_hosts())
    rows = {l.split("\t")[0]: l for l in out.splitlines()}
    assert "os=Debian" in rows["ad-1"]
    assert "os=" not in rows["ad-2"]            # no invented value when there is none


def test_list_hosts_still_filters(monkeypatch, lockdir):
    b = HostBridge([_host("ad-1"), _host("wca-3", group="wca")])
    monkeypatch.setattr(server, "Page", lambda: b)
    assert "wca-3" in run(server.list_hosts("wca"))
    assert "ad-1" not in run(server.list_hosts("wca"))


def test_list_hosts_prefers_what_a_probe_found_and_searches_tags_and_os(monkeypatch, lockdir):
    host = {"label": "aud", "address": "10.0.0.7", "username": "u", "port": 22, "group": None,
            "auth": "key", "jump_hosts": 0, "os": "linux", "tags": ["cookie-match"]}

    class B(FakeBridge):
        def _hosts(self):
            return [host, {**host, "label": "plain", "os": None, "tags": []}]
    monkeypatch.setattr(server, "Page", lambda: B([FakeTerm(LIVE)]))
    assert "os=linux" in run(server.list_hosts("aud"))
    server._remember_facts("aud", "10.0.0.7", {"os": "CentOS 6.10", "kernel": "2.6", "shell": "bash"})
    out = run(server.list_hosts("COOKIE"))
    assert "tags=cookie-match" in out and "os=CentOS 6.10; kernel=2.6; shell=bash" in out
    assert "plain" not in out and "aud" in run(server.list_hosts("centos"))
    assert "os=" not in run(server.list_hosts("plain"))
