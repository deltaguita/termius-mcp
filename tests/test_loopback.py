"""The debug port carries terminal text, so its traffic must never reach a proxy."""
import json
import socket
import threading
from http import HTTPStatus

import pytest
from websockets.sync.server import serve

import server
from conftest import run


@pytest.fixture
def debug_port(monkeypatch):
    """A stand-in for Termius' port: /json/list over HTTP, Runtime.evaluate over ws."""
    def listing(conn, request):
        if request.path == "/json/list":
            port = conn.socket.getsockname()[1]
            return conn.respond(HTTPStatus.OK, json.dumps([{
                "url": f"{server.TERMIUS_ORIGIN}main.html?type=primary",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/page/1"}]))

    def evaluate(ws):
        for raw in ws:
            ws.send(json.dumps({"id": json.loads(raw)["id"],
                                "result": {"result": {"value": "from-termius"}}}))
    with serve(evaluate, "127.0.0.1", 0, process_request=listing) as srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        monkeypatch.setattr(server, "PORT", srv.socket.getsockname()[1])
        yield
        srv.shutdown()


@pytest.fixture
def proxy(monkeypatch):
    """A proxy configured for everything, with no exception for loopback. It records what
    it is sent and hangs up."""
    seen = []
    sock = socket.create_server(("127.0.0.1", 0))

    def accept():
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with conn:
                seen.append(conn.recv(4096))
    threading.Thread(target=accept, daemon=True).start()
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    for name in ("http_proxy", "https_proxy", "all_proxy", "ws_proxy", "wss_proxy"):
        monkeypatch.setenv(name, url)
        monkeypatch.setenv(name.upper(), url)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    yield seen
    sock.close()


def test_neither_discovery_nor_the_websocket_goes_through_a_proxy(debug_port, proxy):
    async def go():
        async with server.Page() as p:
            return await p.eval("1")
    assert run(go()) == "from-termius"
    assert proxy == []
