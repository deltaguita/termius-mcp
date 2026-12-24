"""close_terminal: closes only tabs agents opened and nobody is using."""
import json
import os
import subprocess
import sys

import pytest

import server
from conftest import FakeBridge, FakeTerm, foreign_claim, run

IDS = [f"{i:08x}-0000-0000-0000-000000000000" for i in range(4)]


@pytest.fixture
def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


@pytest.fixture
def tabs(monkeypatch, lockdir):
    """Tab 0 is the human's and on screen; the others are connected and idle."""
    b = FakeBridge([FakeTerm(t, name=f"web-{i}", protocol="ssh", prompt="u@h $")
                    for i, t in enumerate(IDS)])
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server, "CLOSE_WAIT", 0.2)
    return b


def opened_by(tid, pid, token="another-session"):
    server._opened_path(tid).write_text(json.dumps(
        {"session": "T", "token": token, "pid": pid, "at": 1766500000}))


def refused(tabs, tid, why):
    with pytest.raises(RuntimeError, match=why):
        run(server.close_terminal(tid))
    assert tid in tabs.terms and not getattr(tabs, "closed", [])


def test_without_arguments_it_lists_and_closes_nothing(tabs, dead_pid):
    opened_by(IDS[1], dead_pid)
    server._mark_opened(IDS[2])
    opened_by(IDS[3], os.getppid())                 # that session is alive
    out = run(server.close_terminal())
    assert out.startswith("2 of 4 tabs may be closed; nothing was closed.")
    assert IDS[1][:8] in out and "by a session that has ended" in out
    assert IDS[2][:8] in out and "by THIS session" in out
    assert IDS[0][:8] not in out and IDS[3][:8] not in out
    assert len(tabs.terms) == 4


def test_closes_the_named_tabs_and_forgets_their_markers(tabs, dead_pid):
    opened_by(IDS[1], dead_pid)
    server._mark_opened(IDS[2])
    server._write_claim(IDS[2])
    out = run(server.close_terminal([IDS[1][:8], IDS[2][:8], IDS[2][:8]]))
    assert out.startswith("closed 2") and set(tabs.terms) == {IDS[0], IDS[3]}
    for t in IDS[1:3]:
        assert not server._opened_path(t).exists() and not server._claim_path(t).exists()


def test_a_human_tab_is_never_closed_even_when_claimed(tabs):
    server._write_claim(IDS[1])                     # adopted with claim_terminal
    refused(tabs, IDS[1], "a human opened it")


def test_a_tab_of_a_running_session_is_refused(tabs):
    opened_by(IDS[1], os.getppid())
    refused(tabs, IDS[1], "still running")


def test_a_tab_claimed_by_someone_else_is_refused(tabs, dead_pid):
    opened_by(IDS[1], dead_pid)
    foreign_claim(IDS[1])
    refused(tabs, IDS[1], "claimed by")


def test_an_abandoned_tab_on_screen_is_refused_but_our_own_is_not(tabs, dead_pid):
    tabs.active = IDS[1]
    opened_by(IDS[1], dead_pid)
    refused(tabs, IDS[1], "on screen")
    server._mark_opened(IDS[1])
    assert "closed 1" in run(server.close_terminal(IDS[1]))


def test_a_running_command_typed_text_or_blocked_tab_is_refused(tabs):
    for t in IDS[1:]:
        server._mark_opened(t)
    tabs.terms[IDS[1]].busy = True
    refused(tabs, IDS[1], "running or typed")
    tabs.terms[IDS[2]].lines[-1] = "u@h $ rm -rf half-typed"
    refused(tabs, IDS[2], "running or typed")
    server._mark_dirty(IDS[3], "timed out")
    refused(tabs, IDS[3], "ctrl-c")
    assert "0 of 4 tabs may be closed" in run(server.close_terminal())


def test_a_disconnected_tab_needs_no_prompt(tabs, dead_pid, monkeypatch):
    opened_by(IDS[1], dead_pid)
    tabs.terms[IDS[1]].busy = True
    real = FakeBridge._sessions
    monkeypatch.setattr(FakeBridge, "_sessions", lambda self: [
        {**s, "connected": s["id"] != IDS[1]} for s in real(self)])
    assert "closed 1" in run(server.close_terminal(IDS[1]))


def test_one_refusal_does_not_stop_the_rest(tabs):
    server._mark_opened(IDS[2])
    out = run(server.close_terminal([IDS[1], IDS[2]]))
    assert "closed 1" in out and "a human opened it" in out
    assert set(tabs.terms) == {IDS[0], IDS[1], IDS[3]}


def test_a_shared_name_is_refused_even_when_one_is_ours(tabs):
    for t in IDS[1:3]:
        tabs.terms[t].name = "web"
    server._mark_opened(IDS[1])
    server._write_claim(IDS[1])
    with pytest.raises(RuntimeError, match="2 open tabs match"):
        run(server.close_terminal("web"))
    assert len(tabs.terms) == 4


def test_a_tab_termius_keeps_open_is_not_reported_as_closed(tabs):
    server._mark_opened(IDS[1])
    tabs.close_ignored = True
    with pytest.raises(RuntimeError, match="still open"):
        run(server.close_terminal(IDS[1]))
    assert server._opened_path(IDS[1]).exists()


def test_nothing_is_closed_with_several_windows(tabs):
    server._mark_opened(IDS[1])
    tabs.windows = 2
    for arg in (None, IDS[1]):
        with pytest.raises(RuntimeError, match="Nothing was closed"):
            run(server.close_terminal(arg))


@pytest.mark.parametrize("arg", [[], "", ["  "]])
def test_an_empty_selection_is_not_a_request_to_list_or_close(tabs, arg):
    with pytest.raises(ValueError, match="empty"):
        run(server.close_terminal(arg))
