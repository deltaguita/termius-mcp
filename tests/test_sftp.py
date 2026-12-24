"""sftp_put / sftp_get: which pane is used, when it is closed, and what is reported."""
import asyncio
from pathlib import Path

import pytest

import server
from conftest import FakeTerm, run
from test_connect import HOSTS, ConnectBridge, _fast_sleep

LEFT = {"side": "left", "host": "localhost", "address": None, "local": True,
        "connected": True, "edited": 0, "error": None}
FREE = {"side": "right", "host": None, "address": None, "local": False,
        "connected": False, "edited": 0, "error": None}


class SftpBridge(ConnectBridge):
    """Two panes; `opens` is what the free one becomes, `ends` the job's final state."""

    def setup(self):
        self.panes, self.opens = [dict(LEFT), dict(FREE)], {"connected": True}
        self.ends, self.jobs, self.opened, self.shut, self.cancelled = {}, [], [], [], []
        self.payload, self.prompt = b"remote bytes", None
        return self

    def _sftpPanes(self):
        return [dict(x) for x in self.panes]

    def _sftpOpen(self, label):
        self.opened.append(label)
        self.panes[1].update(host=label, address=self._connectHost(label, True)["address"],
                             **self.opens)

    def _sftpClose(self, side, label):
        self.shut.append((side, label))
        self.panes[1] = dict(FREE)

    def _sftpStart(self, o):
        self.jobs.append(o)
        if o["dir"] == "get" and not self.ends:
            Path(o["local"]).write_bytes(self.payload)

    def _sftpCancel(self, token):
        self.cancelled.append(token)
        self.ends = {"state": "failed", "error": "cancelled"}
        return True

    def _sftpJob(self, token):
        o = self.jobs[-1]
        return {"state": "done", "bytes": len(self.payload) if o["dir"] == "get" else o["size"],
                "total": len(self.payload), "error": None, "left": [], "previous": None,
                "placed": False, "path": o["remote"], "replaced": False, **self.ends}

    def _answerHostKey(self, address, mode):
        return self.prompt if self.opened else None


@pytest.fixture
def sb(monkeypatch, lockdir):
    b = SftpBridge([FakeTerm("aaaa1111-0000-0000-0000-000000000001")], HOSTS).setup()
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server.asyncio, "sleep", _fast_sleep)
    monkeypatch.delenv("TERMIUS_CONNECT_ALLOW", raising=False)
    return b


@pytest.fixture
def src(tmp_path):
    f = tmp_path / "in.bin"
    f.write_bytes(b"12345")
    return str(f)


def test_put_opens_a_free_pane_and_closes_it_again(sb, src):
    out = run(server.sftp_put("web-1", src, "~/x.bin", mode="755"))
    assert "-> x.bin (5 bytes, size checked on the host, mode 755)" in out
    job = sb.jobs[0]
    assert job["mode"] == 0o755 and job["size"] == 5 and job["side"] == "right"
    assert job["overwrite"] is False
    assert sb.opened == ["web-1"] and sb.shut == [("right", "web-1")]
    assert sb.connect_calls == []                           # no terminal tab


def test_a_pane_the_human_has_on_that_host_is_used_and_left_open(sb, src):
    sb._sftpOpen("web-1")
    run(server.sftp_put("web-1", src, "/x"))
    assert sb.opened == ["web-1"] and sb.shut == []


@pytest.mark.parametrize("pane, why", [
    ({"host": "db-1", "address": "1.1.1.1", "connected": True}, "both panes"),
    ({"host": "web-1", "connected": False}, "not connected"),
])
def test_a_pane_in_use_is_never_taken(sb, src, pane, why):
    if pane["host"] == "web-1":
        pane["address"] = sb._connectHost("web-1", True)["address"]
    sb.panes[1].update(pane)
    with pytest.raises(RuntimeError, match=why):
        run(server.sftp_put("web-1", src, "/x"))
    assert sb.opened == sb.shut == sb.jobs == []


def test_a_host_key_prompt_is_left_to_the_human_with_its_pane(sb, src):
    sb.opens, sb.prompt = {"connected": False}, {"address": "h", "fingerprint": "SHA256:abc"}
    with pytest.raises(RuntimeError, match="SHA256:abc"):
        run(server.sftp_put("web-1", src, "/x"))
    assert sb.shut == [] and sb.jobs == []


def test_a_refused_login_is_reported_and_the_pane_closed(sb, src):
    sb.opens = {"connected": False, "error": "Authentication failed"}
    with pytest.raises(RuntimeError, match="Authentication failed"):
        run(server.sftp_put("web-1", src, "/x"))
    assert sb.shut == [("right", "web-1")]


def test_the_allow_list_covers_sftp(sb, src, monkeypatch):
    monkeypatch.setenv("TERMIUS_CONNECT_ALLOW", "db-1")
    with pytest.raises(RuntimeError, match="TERMIUS_CONNECT_ALLOW"):
        run(server.sftp_put("web-1", src, "/x"))
    assert sb.opened == []


def test_a_failure_says_what_is_still_on_the_host(sb, src):
    sb.ends = {"state": "failed", "error": "Failure", "left": ["/x.part"], "previous": "/x.old"}
    with pytest.raises(RuntimeError) as e:
        run(server.sftp_put("web-1", src, "/x"))
    assert "/x.old: move it back" in str(e.value) and "Still on the host: /x.part" in str(e.value)
    assert sb.shut                                          # closed after a failure too


def test_the_timeout_cancels_and_a_cancelled_call_does_too(sb, src, monkeypatch):
    sb.ends = {"state": "running"}
    clock = iter(range(0, 10_000, 4))

    class Loop:
        def time(self):
            return next(clock)
    real = asyncio.get_running_loop
    monkeypatch.setattr(server.asyncio, "get_running_loop", lambda: Loop())
    try:
        with pytest.raises(RuntimeError, match="not finished within 5s"):
            run(server.sftp_put("web-1", src, "/x", timeout=5))
    finally:
        monkeypatch.setattr(server.asyncio, "get_running_loop", real)
    assert len(sb.cancelled) == 1 and sb.shut

    sb.ends, sb.cancelled = {"state": "running"}, []

    async def interrupted():
        task = asyncio.ensure_future(server.sftp_put("web-1", src, "/x"))
        while not sb.jobs[1:]:
            await _fast_sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(interrupted())
    assert len(sb.cancelled) == 1 and len(sb.shut) == 2


def test_get_saves_a_private_file_and_a_failure_keeps_the_earlier_one(sb):
    out = run(server.sftp_get("web-1", "/var/log/a b.log"))
    f = server.XFER_DIR / "a_b.log"
    assert str(f) in out and "(12 bytes)" in out and "remote bytes" not in out
    assert f.read_bytes() == b"remote bytes" and f.stat().st_mode & 0o777 == 0o600
    sb.ends = {"state": "failed", "error": "Permission denied"}
    with pytest.raises(RuntimeError, match="Permission denied"):
        run(server.sftp_get("web-1", "/var/log/a b.log"))
    assert [x.name for x in server.XFER_DIR.iterdir()] == ["a_b.log"]


@pytest.mark.parametrize("path", ["", "~", "~root/x", "/tmp/", "/tmp/..", "a\nb"])
def test_bad_remote_paths_are_refused_before_anything_opens(sb, src, path):
    for call in (server.sftp_put("web-1", src, path), server.sftp_get("web-1", path)):
        with pytest.raises(ValueError):
            run(call)
    assert sb.opened == []


def test_a_protocol_error_is_not_read_as_an_empty_answer():
    page = server.Page()

    class Ws:
        async def send(self, _):
            pass

        async def recv(self):
            return '{"id": 1, "error": {"message": "Promise was collected"}}'
    page.ws = Ws()
    with pytest.raises(RuntimeError, match="Promise was collected"):
        run(page.eval("x"))
