import io
import json
import random
import time
import urllib.error
import urllib.request
from contextlib import redirect_stdout

import pytest

import server as app_server

KEY = {"x-chaos-key": "test-key"}


def call(base, path, method="GET", body=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def j(b):
    return json.loads(b.decode())


# --- basic routes ---------------------------------------------------------------------------

def test_health_ok(app):
    status, _, body = call(app.base, "/health")
    assert status == 200 and j(body) == {"status": "ok"}


def test_api_info_shape(app):
    status, headers, body = call(app.base, "/api/info")
    assert status == 200
    assert headers["Content-Type"] == "application/json"
    d = j(body)
    for k in ("version", "task_arn", "az", "started_at", "chaos", "task_id", "uptime_seconds", "requests"):
        assert k in d
    assert d["version"] == "test-1.0"
    assert d["task_arn"] == "local" and d["az"] == "local"
    assert d["chaos"]["active"] is False and d["chaos"]["modes"] == []
    assert headers["X-Version"] == "test-1.0"


def test_index_html(app):
    status, headers, body = call(app.base, "/")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    page = body.decode()
    assert "test-1.0" in page and "/api/info" in page
    assert "http://" not in page.replace("http://www.w3.org", "")  # no external CDNs


def test_version_is_html_escaped(make_app):
    a = make_app(version="<script>x</script>")
    _, _, body = call(a.base, "/")
    assert "<script>x</script>" not in body.decode()


def test_unknown_route_404(app):
    assert call(app.base, "/nope")[0] == 404
    assert call(app.base, "/chaos/meteor", "POST", {}, KEY)[0] == 404


def test_request_counter_increments(app):
    n1 = j(call(app.base, "/api/info")[2])["requests"]
    call(app.base, "/health")
    n2 = j(call(app.base, "/api/info")[2])["requests"]
    assert n2 == n1 + 2


# --- chaos auth -----------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["errors", "latency", "cpu", "crash"])
def test_chaos_requires_key(app, mode):
    assert call(app.base, f"/chaos/{mode}", "POST", {})[0] == 401
    assert call(app.base, f"/chaos/{mode}", "POST", {}, {"x-chaos-key": "wrong"})[0] == 403
    assert j(call(app.base, "/api/info")[2])["chaos"]["active"] is False


def test_chaos_disabled_without_configured_key(make_app):
    a = make_app(chaos_key="")
    assert call(a.base, "/chaos/errors", "POST", {}, {"x-chaos-key": ""})[0] in (401, 403)
    assert call(a.base, "/chaos/errors", "POST", {}, {"x-chaos-key": "anything"})[0] == 403


# --- duration parsing / clamping ------------------------------------------------------------

@pytest.mark.parametrize("given,expected", [
    (None, 120), (5, 10), (10, 10), (300, 300), (601, 600), (99999, 600), (-4, 10), ("45", 45), (30.9, 30),
])
def test_duration_clamp(app, given, expected):
    body = {} if given is None else {"duration_seconds": given}
    status, _, resp = call(app.base, "/chaos/latency", "POST", body, KEY)
    assert status == 200
    assert j(resp)["duration_seconds"] == expected


def test_empty_body_defaults(app):
    status, _, resp = call(app.base, "/chaos/cpu", "POST", headers=KEY, raw=b"")
    assert status == 200 and j(resp)["duration_seconds"] == 120


@pytest.mark.parametrize("raw", [b"not json", b"[1,2]", b'{"duration_seconds": true}',
                                 b'{"duration_seconds": "abc"}', b'{"duration_seconds": {}}'])
def test_bad_body_400(app, raw):
    assert call(app.base, "/chaos/errors", "POST", headers=KEY, raw=raw)[0] == 400


def test_parse_duration_unit():
    assert app_server.parse_duration(b"") == 120
    assert app_server.parse_duration(b'{"duration_seconds": 1e9}') == 600


# --- chaos behavior -------------------------------------------------------------------------

def test_errors_mode_returns_some_500s(make_app):
    a = make_app(rng=random.Random(42).random)
    status, _, resp = call(a.base, "/chaos/errors", "POST", {"duration_seconds": 60}, KEY)
    assert status == 200 and j(resp)["ok"] is True and "detail" in j(resp)
    codes = [call(a.base, "/api/info")[0] for _ in range(40)]
    pages = [call(a.base, "/") for _ in range(20)]
    codes += [p[0] for p in pages]
    assert codes.count(500) > 20 and codes.count(200) > 3
    failed_page = next(p for p in pages if p[0] == 500)
    assert failed_page[1]["Content-Type"].startswith("text/html")
    assert b"Injected failure" in failed_page[2]
    # health must never be affected by errors chaos (keeps ALB targets healthy)
    assert all(call(a.base, "/health")[0] == 200 for _ in range(10))


def test_chaos_state_reported(app):
    call(app.base, "/chaos/latency", "POST", {"duration_seconds": 30}, KEY)
    st = None
    for _ in range(10):  # latency has no error injection, so info is always 200
        s, _, b = call(app.base, "/api/info")
        if s == 200:
            st = j(b)["chaos"]
            break
    assert st["active"] is True and st["modes"] == ["latency"]
    assert 25 <= st["latency"]["remaining_seconds"] <= 30
    assert st["errors"] is None and st["crash"] is None


def test_latency_adds_delay(make_app):
    sleeps = []
    a = make_app(sleep_fn=sleeps.append)
    call(a.base, "/chaos/latency", "POST", {"duration_seconds": 10}, KEY)
    call(a.base, "/api/info")
    call(a.base, "/health")
    assert len(sleeps) == 1 and 2.0 <= sleeps[0] <= 4.0


def test_cpu_mode_activates(app):
    status, _, resp = call(app.base, "/chaos/cpu", "POST", {"duration_seconds": 10}, KEY)
    assert status == 200 and j(resp)["mode"] == "cpu"
    assert "cpu" in j(call(app.base, "/api/info")[2])["chaos"]["modes"]
    procs = list(app.srv.chaos._burners)
    assert procs and all(p.poll() is None for p in procs)
    app.srv.chaos.stop()
    assert all(p.poll() is not None for p in procs)


def test_crash_health_503_then_exit(app):
    status, _, resp = call(app.base, "/chaos/crash", "POST", {}, KEY)
    assert status == 200 and "exit_at" in j(resp)
    assert call(app.base, "/health")[0] == 503
    deadline = time.time() + 3
    while not app.exits and time.time() < deadline:
        time.sleep(0.05)
    assert app.exits == [1]


# --- logging --------------------------------------------------------------------------------

def test_logs_are_json(make_app):
    buf = io.StringIO()
    with redirect_stdout(buf):
        a = make_app()
        call(a.base, "/health")
        call(a.base, "/chaos/errors", "POST", {"duration_seconds": 10}, KEY)
        time.sleep(0.1)
    lines = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
    reqs = [r for r in lines if r["msg"] == "request"]
    assert any(r["path"] == "/health" and r["status"] == 200 and r["method"] == "GET" for r in reqs)
    for r in reqs:
        assert {"ts", "level", "method", "path", "status", "latency_ms", "chaos"} <= r.keys()
    chaos = [r for r in lines if r.get("event") == "chaos"]
    assert chaos and chaos[0]["level"] == "warning" and chaos[0]["chaos"] == "errors"
    assert "test-key" not in buf.getvalue()


def test_metadata_fallback_on_bad_uri():
    buf = io.StringIO()
    with redirect_stdout(buf):
        m = app_server.load_task_metadata("http://127.0.0.1:9/v4", timeout=0.2)
    assert m["task_arn"] == "local" and m["az"] == "local"


def test_metadata_from_ecs_v4_endpoint():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Meta(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            assert self.path == "/v4/abc/task"
            body = json.dumps({"Cluster": "arn:aws:ecs:us-east-1:1:cluster/aiops",
                               "TaskARN": "arn:aws:ecs:us-east-1:1:task/aiops/0123456789abcdef",
                               "AvailabilityZone": "us-east-1b"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), Meta)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        m = app_server.load_task_metadata(f"http://127.0.0.1:{srv.server_address[1]}/v4/abc")
    finally:
        srv.shutdown()
        srv.server_close()
    assert m == {"task_arn": "arn:aws:ecs:us-east-1:1:task/aiops/0123456789abcdef",
                 "task_id": "0123456789abcdef", "az": "us-east-1b", "cluster": "aiops"}


def test_graceful_shutdown_finishes_inflight():
    import threading
    srv = app_server.make_server(0, "127.0.0.1", chaos_key="test-key", version="t",
                                 rng=lambda: 0.0)  # real sleep, latency = exactly 2.0s
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    term = threading.Event()
    forced = []
    buf = io.StringIO()
    with redirect_stdout(buf):
        runner = threading.Thread(target=app_server.serve, args=(srv, term),
                                  kwargs={"grace": 8.0, "force_exit": forced.append})
        runner.start()
        time.sleep(0.3)
        assert call(base, "/chaos/latency", "POST", {"duration_seconds": 10}, KEY)[0] == 200
        result = {}
        slow = threading.Thread(target=lambda: result.update(r=call(base, "/api/info")))
        slow.start()
        time.sleep(0.5)          # request is now in-flight (sleeping 2s)
        t0 = time.time()
        term.set()               # what SIGTERM does
        runner.join(timeout=10)
        slow.join(timeout=10)
    assert not runner.is_alive()
    assert time.time() - t0 < 5
    assert result["r"][0] == 200                       # in-flight request completed
    assert forced == []                                # no forced exit needed
    with pytest.raises(OSError):
        urllib.request.urlopen(base + "/health", timeout=1)   # no longer accepting
    assert '"msg":"shutdown complete"' in buf.getvalue()
