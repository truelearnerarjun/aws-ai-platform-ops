import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server as app_server  # noqa: E402


class Running:
    def __init__(self, srv, exits):
        self.srv = srv
        self.exits = exits
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture
def make_app():
    started = []

    def _make(**kw):
        exits = []
        kw.setdefault("chaos_key", "test-key")
        kw.setdefault("version", "test-1.0")
        kw.setdefault("exit_fn", exits.append)
        kw.setdefault("crash_delay", 0.3)
        kw.setdefault("sleep_fn", lambda s: None)
        srv = app_server.make_server(0, "127.0.0.1", **kw)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        started.append(srv)
        return Running(srv, exits)

    yield _make
    for srv in started:
        srv.chaos.stop()
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def app(make_app):
    return make_app()
