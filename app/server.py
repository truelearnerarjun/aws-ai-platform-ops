"""aiops demo app: a tiny, stdlib-only web service used to demo AI-driven incident response.

Runs on ECS Fargate behind an ALB. Chaos endpoints deliberately degrade the service so that
CloudWatch alarms fire and the AI SRE (Step Functions + Bedrock) can diagnose and remediate.

Routes (see docs/CONTRACTS.md "Demo app"):
  GET  /               branded status page
  GET  /health         200 {"status":"ok"} | 503 while crash is pending
  GET  /api/info       JSON runtime info + chaos state
  POST /chaos/<mode>   errors | latency | cpu | crash   (header x-chaos-key)
"""

from __future__ import annotations

import hmac
import html
import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHAOS_MODES = ("errors", "latency", "cpu", "crash")
TIMED_MODES = ("errors", "latency", "cpu")
DURATION_MIN, DURATION_MAX, DURATION_DEFAULT = 10, 600, 120
ERROR_RATE = 0.7
MAX_BODY = 4096
SHUTDOWN_GRACE_SECONDS = 9.0

# Runs in a child process: lower priority, then spin until the deadline.
BURN_CODE = (
    "import os,sys,time\n"
    "try: os.nice(10)\n"
    "except Exception: pass\n"
    "end=time.monotonic()+float(sys.argv[1])\n"
    "x=0\n"
    "while time.monotonic()<end:\n"
    "    for i in range(100000): x=(x*31+i)%1000003\n"
)


def utcnow_iso(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


_log_lock = threading.Lock()


def log(level: str, msg: str, **fields) -> None:
    """One JSON object per line on stdout (CloudWatch Logs Insights friendly)."""
    rec = {"ts": utcnow_iso(), "level": level, "msg": msg}
    rec.update(fields)
    line = json.dumps(rec, separators=(",", ":"), default=str)
    with _log_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


# ---------------------------------------------------------------------------------------------
# ECS task metadata v4
# ---------------------------------------------------------------------------------------------

def load_task_metadata(uri: str | None, timeout: float = 1.0) -> dict:
    """Returns {"task_arn", "task_id", "az", "cluster"}; "local" for anything unavailable."""
    meta = {"task_arn": "local", "task_id": "local", "az": "local", "cluster": "local"}
    if not uri:
        return meta
    try:
        with urllib.request.urlopen(uri.rstrip("/") + "/task", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        arn = data.get("TaskARN") or "local"
        meta["task_arn"] = arn
        meta["task_id"] = arn.rsplit("/", 1)[-1] if arn != "local" else "local"
        meta["az"] = data.get("AvailabilityZone") or "local"
        cluster = data.get("Cluster") or "local"
        meta["cluster"] = cluster.rsplit("/", 1)[-1]
    except Exception as exc:  # metadata is best effort
        log("warning", "ecs metadata unavailable", error=type(exc).__name__)
    return meta


# ---------------------------------------------------------------------------------------------
# Chaos state
# ---------------------------------------------------------------------------------------------

class Chaos:
    """Per-mode chaos state. errors/latency/cpu can overlap; crash is terminal."""

    def __init__(self, exit_fn, crash_delay: float, stop_event: threading.Event):
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}
        self._crash_at: float | None = None
        self._exit_fn = exit_fn
        self._crash_delay = crash_delay
        self._stop = stop_event
        self._burners: list[subprocess.Popen] = []

    def active(self, mode: str) -> bool:
        with self._lock:
            until = self._until.get(mode)
            return until is not None and until > time.time()

    def crash_pending(self) -> bool:
        with self._lock:
            return self._crash_at is not None

    def active_modes(self) -> list[str]:
        now = time.time()
        with self._lock:
            modes = [m for m, u in self._until.items() if u > now]
            if self._crash_at is not None:
                modes.append("crash")
        return sorted(modes)

    def state(self) -> dict:
        """{"active": bool, "modes": [...], "errors": {"until": iso, "remaining_seconds": n}|null, ...}"""
        now = time.time()
        out: dict = {}
        with self._lock:
            for m in TIMED_MODES:
                u = self._until.get(m)
                out[m] = (
                    {"until": utcnow_iso(u), "remaining_seconds": int(u - now)}
                    if u is not None and u > now
                    else None
                )
            out["crash"] = (
                {"exit_at": utcnow_iso(self._crash_at),
                 "remaining_seconds": max(0, int(self._crash_at - now))}
                if self._crash_at is not None
                else None
            )
        out["modes"] = [m for m in CHAOS_MODES if out[m] is not None]
        out["active"] = bool(out["modes"])
        return out

    def activate(self, mode: str, duration: int) -> dict:
        now = time.time()
        if mode == "crash":
            with self._lock:
                if self._crash_at is None:
                    self._crash_at = now + self._crash_delay
                    t = threading.Timer(self._crash_delay, self._do_crash)
                    t.daemon = True
                    t.start()
                exit_at = self._crash_at
            return {"mode": mode, "exit_at": utcnow_iso(exit_at)}

        until = now + duration
        with self._lock:
            # extend, never shorten, an already-running mode
            self._until[mode] = max(until, self._until.get(mode, 0.0))
            until = self._until[mode]
            if mode == "cpu":
                self._start_burners(until - now)
        return {"mode": mode, "duration_seconds": duration, "until": utcnow_iso(until)}

    def _start_burners(self, seconds: float) -> None:
        """Burns CPU in niced child processes (caller holds the lock).

        Threads would fight the request handlers for the GIL and freeze the app; child processes
        saturate the task's CPU quota (what the CloudWatch alarm watches) while the niced burners
        yield to the web server, so the service stays observable during the experiment.
        """
        self._kill_burners()
        n = max(1, min(2, os.cpu_count() or 1))
        for _ in range(n):
            self._burners.append(subprocess.Popen(
                [sys.executable, "-I", "-c", BURN_CODE, f"{seconds:.1f}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    def _kill_burners(self) -> None:
        for p in self._burners:
            if p.poll() is None:
                p.kill()
            try:
                p.wait(timeout=2)
            except Exception:
                pass
        self._burners = []

    def stop(self) -> None:
        """Stops background chaos work (CPU burners). Called on shutdown."""
        self._stop.set()
        with self._lock:
            self._kill_burners()

    def _do_crash(self) -> None:
        log("critical", "chaos crash: exiting process", event="chaos", chaos="crash", exit_code=1)
        self._exit_fn(1)


# ---------------------------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------------------------

class AppServer(ThreadingHTTPServer):
    daemon_threads = False      # finish in-flight requests on shutdown
    block_on_close = True
    allow_reuse_address = True

    def __init__(self, addr, *, version: str, chaos_key: str, metadata: dict, chaos: Chaos,
                 rng, sleep_fn, stop_event: threading.Event):
        super().__init__(addr, Handler)
        self.version = version
        self.chaos_key = chaos_key
        self.metadata = metadata
        self.chaos = chaos
        self.rng = rng
        self.sleep_fn = sleep_fn
        self.stop_event = stop_event
        self.started = time.time()
        self._count_lock = threading.Lock()
        self.request_count = 0

    def next_request(self) -> int:
        with self._count_lock:
            self.request_count += 1
            return self.request_count

    def info(self) -> dict:
        m = self.metadata
        return {
            "service": "aiops-app",
            "version": self.version,
            "task_arn": m["task_arn"],
            "task_id": m["task_id"],
            "az": m["az"],
            "cluster": m["cluster"],
            "started_at": utcnow_iso(self.started),
            "uptime_seconds": int(time.time() - self.started),
            "requests": self.request_count,
            "chaos": self.chaos.state(),
        }


class Handler(BaseHTTPRequestHandler):
    server: AppServer
    server_version = "aiops-app"
    sys_version = ""
    protocol_version = "HTTP/1.0"   # no keep-alive: shutdown never waits on idle connections

    def log_message(self, format, *args):  # silence stdlib stderr access log
        pass

    # -- plumbing ---------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self._status = status
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Version", self.server.version)
        self.send_header("X-Task-Id", self.server.metadata["task_id"])
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj: dict) -> None:
        self._send(status, json.dumps(obj, separators=(",", ":")).encode(), "application/json")

    def _handle(self, fn) -> None:
        t0 = time.perf_counter()
        self._status = 500
        self.server.next_request()
        path = self.path.split("?", 1)[0]
        try:
            fn(path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            log("error", "unhandled error", path=path, error=type(exc).__name__)
            try:
                self._json(500, {"error": "internal error"})
            except Exception:
                pass
        finally:
            modes = self.server.chaos.active_modes()
            log("info" if self._status < 500 else "error", "request",
                method=self.command, path=path, status=self._status,
                latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                chaos=",".join(modes) if modes else "none",
                ua=(self.headers.get("User-Agent") or "")[:80])

    def do_GET(self):
        self._handle(self._get)

    def do_HEAD(self):
        self._handle(self._get)

    def do_POST(self):
        self._handle(self._post)

    # -- routes -----------------------------------------------------------------------------
    def _apply_chaos(self, as_html: bool = False) -> bool:
        """Applies latency/errors chaos to user-facing routes. Returns True if a 500 was sent."""
        chaos = self.server.chaos
        if chaos.active("latency"):
            self.server.sleep_fn(2.0 + 2.0 * self.server.rng())
        if chaos.active("errors") and self.server.rng() < ERROR_RATE:
            if as_html:
                self._send(500, ERROR_PAGE.encode("utf-8"), "text/html; charset=utf-8")
            else:
                self._json(500, {"error": "injected failure (chaos: errors)"})
            return True
        return False

    def _get(self, path: str) -> None:
        if path == "/health":
            if self.server.chaos.crash_pending():
                self._json(503, {"status": "failing", "reason": "chaos crash pending"})
            else:
                self._json(200, {"status": "ok"})
        elif path == "/api/info":
            if not self._apply_chaos():
                self._json(200, self.server.info())
        elif path in ("/", "/index.html"):
            if not self._apply_chaos(as_html=True):
                self._send(200, render_page(self.server).encode("utf-8"),
                           "text/html; charset=utf-8",
                           {"Content-Security-Policy":
                            "default-src 'none'; style-src 'unsafe-inline'; "
                            "script-src 'unsafe-inline'; connect-src 'self'; img-src data:"})
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._json(404, {"error": "not found"})

    def _post(self, path: str) -> None:
        if not path.startswith("/chaos/"):
            self._json(404, {"error": "not found"})
            return
        mode = path[len("/chaos/"):].strip("/")
        if mode not in CHAOS_MODES:
            self._json(404, {"error": f"unknown chaos mode; use one of {list(CHAOS_MODES)}"})
            return

        expected = self.server.chaos_key
        provided = self.headers.get("x-chaos-key")
        if not expected:
            self._json(403, {"error": "chaos disabled (CHAOS_KEY not configured)"})
            return
        if not provided:
            self._json(401, {"error": "missing x-chaos-key"})
            return
        if not hmac.compare_digest(provided.encode(), expected.encode()):
            self._json(403, {"error": "invalid x-chaos-key"})
            return

        try:
            duration = parse_duration(self._read_body())
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return

        result = self.server.chaos.activate(mode, duration)
        log("warning", f"chaos activated: {mode}", event="chaos", chaos=mode,
            duration_seconds=None if mode == "crash" else duration,
            until=result.get("until") or result.get("exit_at"),
            task_id=self.server.metadata["task_id"])
        detail = (f"crash armed: /health now 503, process exits at {result['exit_at']}"
                  if mode == "crash"
                  else f"chaos '{mode}' active for {duration}s (until {result['until']})")
        self._json(200, {"ok": True, "detail": detail, **result})

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length < 0 or length > MAX_BODY:
            raise ValueError("body too large")
        return self.rfile.read(length) if length else b""


def parse_duration(body: bytes) -> int:
    """Body {"duration_seconds": n} -> int clamped to 10..600; default 120."""
    if not body.strip():
        return DURATION_DEFAULT
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("body must be JSON")
    if not isinstance(data, dict):
        raise ValueError("body must be a JSON object")
    raw = data.get("duration_seconds", DURATION_DEFAULT)
    if raw is None:
        return DURATION_DEFAULT
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError("duration_seconds must be a number")
    try:
        n = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("duration_seconds must be a number")
    return max(DURATION_MIN, min(DURATION_MAX, n))


# ---------------------------------------------------------------------------------------------
# Status page
# ---------------------------------------------------------------------------------------------

PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>aiops-app · __VERSION__</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='9' fill='%2334d399'/%3E%3C/svg%3E">
<style>
:root{--bg:#07090d;--panel:rgba(255,255,255,.035);--line:rgba(255,255,255,.08);--text:#e6e9ef;
--dim:#8b93a3;--ok:#34d399;--warn:#fbbf24;--bad:#f87171;--accent:#7c9cff;--accent2:#b38cff;
--mono:ui-monospace,SFMono-Regular,"JetBrains Mono",Menlo,Consolas,monospace;
--sans:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--text);font-family:var(--sans)}
body{min-height:100vh;-webkit-font-smoothing:antialiased;overflow-x:hidden}
.glow{position:fixed;inset:-30vh -20vw auto;height:80vh;pointer-events:none;z-index:0;
background:radial-gradient(40% 50% at 30% 30%,rgba(124,156,255,.18),transparent 70%),
radial-gradient(35% 45% at 75% 20%,rgba(179,140,255,.14),transparent 70%);transition:filter .6s}
body.degraded .glow{filter:hue-rotate(150deg) saturate(1.4)}
.grid{position:fixed;inset:0;pointer-events:none;z-index:0;opacity:.35;
background-image:linear-gradient(var(--line) 1px,transparent 1px),linear-gradient(90deg,var(--line) 1px,transparent 1px);
background-size:48px 48px;mask-image:radial-gradient(ellipse at 50% 0%,#000 20%,transparent 70%)}
main{position:relative;z-index:1;max-width:1040px;margin:0 auto;padding:56px 24px 40px}
header{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:12px;font-weight:600;letter-spacing:-.01em}
.logo{width:30px;height:30px;border-radius:9px;background:linear-gradient(135deg,var(--accent),var(--accent2));
box-shadow:0 0 0 1px rgba(255,255,255,.15) inset,0 8px 24px rgba(124,156,255,.35)}
.brand small{display:block;color:var(--dim);font-weight:400;font-size:12px;letter-spacing:.02em}
.pill{display:inline-flex;align-items:center;gap:8px;padding:6px 12px;border-radius:999px;font-size:13px;
border:1px solid var(--line);background:var(--panel);color:var(--dim);font-family:var(--mono)}
.hero{margin:56px 0 36px}
.status{display:flex;align-items:center;gap:16px}
.dot{width:14px;height:14px;border-radius:50%;background:var(--ok);position:relative;flex:none}
.dot::after{content:"";position:absolute;inset:-6px;border-radius:50%;border:2px solid currentColor;color:var(--ok);
animation:ping 2s cubic-bezier(0,0,.2,1) infinite}
.dot.warn{background:var(--warn)}.dot.warn::after{color:var(--warn)}
.dot.bad{background:var(--bad)}.dot.bad::after{color:var(--bad);animation-duration:.9s}
@keyframes ping{0%{transform:scale(.6);opacity:.9}100%{transform:scale(1.8);opacity:0}}
h1{margin:0;font-size:clamp(30px,5vw,52px);letter-spacing:-.035em;line-height:1.05;font-weight:650}
.sub{margin:14px 0 0;color:var(--dim);max-width:640px;line-height:1.6;font-size:15px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:18px 18px 16px;
backdrop-filter:blur(8px);transition:border-color .3s,transform .3s}
.card:hover{border-color:rgba(124,156,255,.35);transform:translateY(-2px)}
.label{font-size:11px;text-transform:uppercase;letter-spacing:.12em;color:var(--dim)}
.value{margin-top:10px;font-family:var(--mono);font-size:22px;letter-spacing:-.02em;white-space:nowrap;
overflow:hidden;text-overflow:ellipsis;font-variant-numeric:tabular-nums}
.hint{margin-top:6px;font-size:12px;color:var(--dim);font-family:var(--mono);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
section{margin-top:28px}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.14em;color:var(--dim);font-weight:500;margin:0 0 12px}
.chaos{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
.mode{display:flex;align-items:center;justify-content:space-between;padding:14px 16px;border-radius:12px;
border:1px solid var(--line);background:var(--panel);font-family:var(--mono);font-size:14px}
.mode .state{font-size:12px;color:var(--dim)}
.mode.on{border-color:rgba(248,113,113,.5);background:rgba(248,113,113,.08);box-shadow:0 0 24px rgba(248,113,113,.12)}
.mode.on .state{color:var(--bad)}
.bar{height:3px;border-radius:3px;background:var(--line);margin-top:22px;overflow:hidden}
.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,var(--accent),var(--accent2));transition:width .3s linear}
.flow{display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:13px;color:var(--dim)}
.flow b{font-weight:500;color:var(--text);padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel)}
footer{margin-top:44px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px;color:var(--dim);font-size:12px;font-family:var(--mono)}
.err{color:var(--bad)}
@media (prefers-reduced-motion:reduce){.dot::after{animation:none}.card{transition:none}}
</style></head>
<body>
<div class="glow"></div><div class="grid"></div>
<main>
<header>
  <div class="brand"><div class="logo"></div><div>aiops-app<small>AI-operated workload · ECS Fargate</small></div></div>
  <span class="pill" id="ver">__VERSION__</span>
</header>

<div class="hero">
  <div class="status"><span class="dot" id="dot"></span><h1 id="headline">All systems operational</h1></div>
  <p class="sub" id="sub">This service is watched by an AI SRE. Inject chaos and CloudWatch alarms
  hand the incident to Claude on Bedrock, which finds the root cause and remediates within guardrails.</p>
</div>

<div class="cards">
  <div class="card"><div class="label">Task</div><div class="value" id="task">__TASK__</div><div class="hint" id="cluster">cluster __CLUSTER__</div></div>
  <div class="card"><div class="label">Availability zone</div><div class="value" id="az">__AZ__</div><div class="hint">served via ALB</div></div>
  <div class="card"><div class="label">Uptime</div><div class="value" id="uptime">–</div><div class="hint" id="started">since __STARTED__</div></div>
  <div class="card"><div class="label">Requests served</div><div class="value" id="reqs">–</div><div class="hint" id="lat">this task</div></div>
</div>

<section>
  <h2>Chaos state</h2>
  <div class="chaos">
    <div class="mode" id="m-errors"><span>errors</span><span class="state">idle</span></div>
    <div class="mode" id="m-latency"><span>latency</span><span class="state">idle</span></div>
    <div class="mode" id="m-cpu"><span>cpu</span><span class="state">idle</span></div>
    <div class="mode" id="m-crash"><span>crash</span><span class="state">idle</span></div>
  </div>
</section>

<section>
  <h2>Incident loop</h2>
  <div class="flow"><b>Chaos</b>→<b>CloudWatch alarm</b>→<b>EventBridge</b>→<b>Step Functions</b>→<b>Claude RCA</b>→<b>Guarded remediation</b>→<b>Email + timeline</b></div>
</section>

<div class="bar"><i id="tick"></i></div>
<footer><span id="updated">connecting…</span><span>GET /api/info · refresh 5s</span></footer>
</main>
<script>
(function(){
  var $=function(id){return document.getElementById(id)};
  var modes=["errors","latency","cpu","crash"], fails=0, t0=Date.now();
  function fmt(s){s=Math.max(0,s|0);var d=s/86400|0,h=s%86400/3600|0,m=s%3600/60|0,x=s%60;
    return (d?d+"d ":"")+(d||h?h+"h ":"")+m+"m "+(x<10?"0":"")+x+"s"}
  function setStatus(level,head,sub){var dot=$("dot");dot.className="dot"+(level==="ok"?"":" "+level);
    $("headline").textContent=head;if(sub)$("sub").textContent=sub;
    document.body.classList.toggle("degraded",level!=="ok")}
  function render(d,ms){
    $("ver").textContent=d.version;$("task").textContent=d.task_id.slice(0,12);
    $("task").title=d.task_arn;$("az").textContent=d.az;$("cluster").textContent="cluster "+d.cluster;
    $("uptime").textContent=fmt(d.uptime_seconds);$("reqs").textContent=d.requests.toLocaleString();
    $("lat").textContent="last fetch "+ms+" ms";
    var c=d.chaos||{};
    modes.forEach(function(m){var el=$("m-"+m),v=c[m];el.classList.toggle("on",!!v);
      el.querySelector(".state").textContent=v?(m==="crash"?"exiting in "+v.remaining_seconds+"s":v.remaining_seconds+"s left"):"idle"});
    if(c.crash) setStatus("bad","Task is going down","Crash chaos armed: health checks fail and the process exits. ECS will replace the task.");
    else if(c.active) setStatus("warn","Chaos in progress: "+c.modes.join(", "),"Faults are being injected on purpose. Watch the AI SRE pick up the alarm.");
    else setStatus("ok","All systems operational");
  }
  function poll(){var s=performance.now();
    fetch("/api/info",{cache:"no-store"}).then(function(r){if(!r.ok)throw new Error("HTTP "+r.status);return r.json()})
    .then(function(d){fails=0;render(d,Math.round(performance.now()-s));
      $("updated").className="";$("updated").textContent="updated "+new Date().toLocaleTimeString()})
    .catch(function(e){fails++;setStatus(fails>2?"bad":"warn","Degraded: "+e.message,
      "Requests to this service are failing. If chaos is on, this is expected and the AI SRE is on it.");
      $("updated").className="err";$("updated").textContent="fetch failed ("+e.message+") at "+new Date().toLocaleTimeString()});
    t0=Date.now()}
  setInterval(function(){$("tick").style.width=Math.min(100,(Date.now()-t0)/50)+"%"},200);
  poll();setInterval(poll,5000);
})();
</script>
</body></html>
"""


ERROR_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="5">
<title>500 · injected failure</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#07090d;color:#e6e9ef;
font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.b{max-width:520px;padding:32px;border:1px solid rgba(248,113,113,.4);border-radius:16px;
background:rgba(248,113,113,.06);box-shadow:0 0 60px rgba(248,113,113,.12)}
code{font-family:ui-monospace,Menlo,Consolas,monospace;color:#f87171}
h1{margin:0 0 10px;font-size:28px;letter-spacing:-.02em}p{color:#8b93a3;line-height:1.6;margin:0}
</style></head><body><div class="b"><code>HTTP 500 · chaos: errors</code>
<h1>Injected failure</h1><p>This error was caused on purpose. CloudWatch is counting these 5xx responses,
and the AI SRE will pick up the alarm, find the root cause and remediate. This page retries every 5 seconds.</p>
</div></body></html>
"""


def render_page(srv: AppServer) -> str:
    m = srv.metadata
    repl = {
        "__VERSION__": srv.version,
        "__TASK__": m["task_id"][:12],
        "__CLUSTER__": m["cluster"],
        "__AZ__": m["az"],
        "__STARTED__": utcnow_iso(srv.started),
    }
    out = PAGE
    for k, v in repl.items():
        out = out.replace(k, html.escape(str(v)))
    return out


# ---------------------------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------------------------

def make_server(port: int = 8080, host: str = "0.0.0.0", *, version: str | None = None,
                chaos_key: str | None = None, metadata_uri: str | None = None,
                exit_fn=os._exit, crash_delay: float = 5.0, rng=random.random,
                sleep_fn=time.sleep) -> AppServer:
    stop = threading.Event()
    chaos = Chaos(exit_fn=exit_fn, crash_delay=crash_delay, stop_event=stop)
    return AppServer(
        (host, port),
        version=version if version is not None else os.environ.get("APP_VERSION", "dev"),
        chaos_key=chaos_key if chaos_key is not None else os.environ.get("CHAOS_KEY", ""),
        metadata=load_task_metadata(metadata_uri),
        chaos=chaos, rng=rng, sleep_fn=sleep_fn, stop_event=stop,
    )


def serve(srv: AppServer, term: threading.Event, *, grace: float = SHUTDOWN_GRACE_SECONDS,
          force_exit=os._exit) -> None:
    """Serves until `term` is set, then drains gracefully: stop accepting, finish in-flight
    requests, kill chaos burners. A watchdog force-exits if draining exceeds `grace` seconds."""
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True)
    t.start()
    log("info", "server started", port=srv.server_address[1], version=srv.version,
        task_id=srv.metadata["task_id"], az=srv.metadata["az"], chaos_enabled=bool(srv.chaos_key))

    while not term.wait(1.0):
        pass

    def _deadline():
        log("warning", "shutdown deadline hit, forcing exit")
        force_exit(0)

    # ECS sends SIGKILL after stopTimeout (default 30s); we promise to be gone in < 10s.
    watchdog = threading.Timer(grace, _deadline)
    watchdog.daemon = True
    watchdog.start()
    try:
        srv.chaos.stop()      # kill CPU burners
        srv.shutdown()        # stop accepting
        srv.server_close()    # join in-flight request threads
    finally:
        watchdog.cancel()
    log("info", "shutdown complete", requests=srv.request_count)


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    srv = make_server(port, metadata_uri=os.environ.get("ECS_CONTAINER_METADATA_URI_V4"))
    term = threading.Event()

    def on_signal(signum, _frame):
        log("info", "shutdown signal received", signal=signal.Signals(signum).name)
        term.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    serve(srv, term)
    sys.exit(0)


if __name__ == "__main__":
    main()
