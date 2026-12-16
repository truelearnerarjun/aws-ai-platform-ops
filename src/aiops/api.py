"""Ops API: Lambda Function URL (payload format 2.0) behind CloudFront at ``/api/*``.

Routes and response shapes are defined in docs/CONTRACTS.md. Read-only routes
are public so the dashboard works for visitors; anything that costs money or
changes state requires the ``x-ops-key`` header.
"""

from __future__ import annotations

import base64
import hmac
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aiops import __version__, aws, bedrock, chat, config, events, telemetry
from aiops.log import get_logger, kv
from aiops.util import clamp, dumps

log = get_logger(__name__)

CHAOS_MODES = ("errors", "latency", "cpu", "crash")
_CHAOS_TIMEOUT_SECONDS = 10
_secrets: dict[str, str] = {}


class ApiError(Exception):
    """An error that maps directly to an HTTP status and ``{"error": message}`` body."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True, slots=True)
class Request:
    method: str
    path: str
    headers: dict[str, str]
    query: dict[str, str]
    raw_body: str
    context: Any

    def json(self) -> dict[str, Any]:
        if not self.raw_body.strip():
            return {}
        try:
            body = json.loads(self.raw_body)
        except json.JSONDecodeError as exc:
            raise ApiError(400, "request body must be valid JSON") from exc
        if not isinstance(body, dict):
            raise ApiError(400, "request body must be a JSON object")
        return body


Handler = Callable[[Request], dict[str, Any]]


# --------------------------------------------------------------------------- plumbing


def _response(status: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"},
        "body": dumps(payload),
    }


def _parse(event: dict[str, Any], context: Any) -> Request:
    path = (event.get("rawPath") or "/").rstrip("/") or "/"
    if path == "/api" or path.startswith("/api/"):
        path = path[4:] or "/"
    body = event.get("body") or ""
    if event.get("isBase64Encoded") and body:
        body = base64.b64decode(body).decode("utf-8", errors="replace")
    return Request(
        method=event.get("requestContext", {}).get("http", {}).get("method", "GET").upper(),
        path=path,
        headers={k.lower(): v for k, v in (event.get("headers") or {}).items()},
        query=event.get("queryStringParameters") or {},
        raw_body=body,
        context=context,
    )


def _secret(param_name: str) -> str:
    """SecureString from SSM, decrypted once per container."""
    if param_name not in _secrets:
        parameter = aws.client("ssm").get_parameter(Name=param_name, WithDecryption=True)["Parameter"]
        _secrets[param_name] = parameter["Value"]
    return _secrets[param_name]


def reset_caches() -> None:
    """Forget cached secrets (used by tests and after key rotation)."""
    _secrets.clear()


def _authorize(request: Request) -> None:
    supplied = request.headers.get("x-ops-key", "")
    if not supplied:
        raise ApiError(401, "missing x-ops-key header")
    try:
        expected = _secret(config.load().ops_key_param)
    except Exception as exc:
        log.error("auth.backend_error", extra=kv(error=str(exc)))
        raise ApiError(500, "authentication backend unavailable") from exc
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        raise ApiError(401, "invalid ops key")


def _safe(name: str, fn: Callable[[], Any]) -> Any:
    """Run a status sub-query; a failure becomes ``None`` instead of a 500."""
    try:
        return fn()
    except Exception as exc:
        log.warning("status.partial", extra=kv(part=name, error=f"{type(exc).__name__}: {exc}"))
        return None


def _record(type_: str, title: str, summary: str, details: dict[str, Any]) -> None:
    """Best-effort audit event for state-changing API calls."""
    try:
        events.put_event(type_, "info", title, summary, source="ops-api", details=details)
    except Exception as exc:
        log.warning("event.record_failed", extra=kv(title=title, error=str(exc)))


# --------------------------------------------------------------------------- routes


def health(_: Request) -> dict[str, Any]:
    return {"ok": True, "version": __version__}


def status(request: Request) -> dict[str, Any]:
    settings = config.load()
    demo = _safe("demo", telemetry.demo_state)
    if demo is not None:
        demo["service"] = _safe("service", telemetry.service_status) if demo.get("up") else None
    account_id = telemetry.account_id_from_context(request.context)
    return {
        "demo": demo,
        "pipeline": _safe("pipeline", telemetry.pipeline_status),
        "budget": _safe("budget", lambda: telemetry.budget(account_id)),
        "models": {"fast": settings.model_fast, "deep": settings.model_deep},
        "auto_remediate": settings.auto_remediate,
    }


def list_events(request: Request) -> dict[str, Any]:
    try:
        limit = clamp(int(request.query.get("limit", "50")), 1, 100)
    except ValueError as exc:
        raise ApiError(400, "limit must be an integer") from exc
    type_ = request.query.get("type") or None
    if type_ is not None and type_ not in events.EVENT_TYPES:
        raise ApiError(400, f"type must be one of: {', '.join(events.EVENT_TYPES)}")
    return {"events": events.list_events(limit=limit, type=type_)}


def chat_route(request: Request) -> dict[str, Any]:
    body = request.json()
    try:
        messages = chat.to_converse_messages(body.get("messages"))
    except chat.InvalidMessages as exc:
        raise ApiError(400, str(exc)) from exc

    limit = config.load().chat_daily_limit
    try:
        used = events.increment_chat_usage(limit)
    except events.ChatCapReached as exc:
        raise ApiError(429, f"daily chat limit reached ({limit} requests); try again tomorrow (UTC)") from exc

    try:
        result = chat.run_chat(messages, account_id=telemetry.account_id_from_context(request.context))
        reply, tool_calls, usage = result.reply, result.tool_calls, result.usage
    except bedrock.AIUnavailable as exc:
        reply, tool_calls, usage = chat.offline_reply(str(exc)), [], {"input_tokens": 0, "output_tokens": 0}
    return {"reply": reply, "tool_calls": tool_calls, "usage": usage, "remaining_today": max(0, limit - used)}


def chaos(request: Request) -> dict[str, Any]:
    body = request.json()
    mode = body.get("mode")
    if mode not in CHAOS_MODES:
        raise ApiError(400, f"mode must be one of: {', '.join(CHAOS_MODES)}")
    try:
        duration = clamp(int(body.get("duration_seconds", 120)), 10, 600)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "duration_seconds must be an integer") from exc

    demo = telemetry.demo_state()
    url = demo.get("url") or ""
    if not demo.get("up") or not url.startswith(("http://", "https://")):
        raise ApiError(400, "demo environment is not running")

    request_obj = urllib.request.Request(  # target comes only from the SSM demo state written by our CodeBuild job
        f"{url.rstrip('/')}/chaos/{mode}",
        data=json.dumps({"duration_seconds": duration}).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "x-chaos-key": _secret(config.load().chaos_key_param),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request_obj, timeout=_CHAOS_TIMEOUT_SECONDS) as response:
            app_status = response.status
    except urllib.error.HTTPError as exc:
        raise ApiError(502, f"demo app rejected chaos request (HTTP {exc.code})") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ApiError(502, f"demo app unreachable: {exc}") from exc

    detail = f"chaos '{mode}' injected for {duration}s (app answered HTTP {app_status})"
    _record(
        "demo",
        f"Chaos experiment: {mode} for {duration}s",
        f"Fault injection **{mode}** started for {duration} seconds from the dashboard.",
        {"action": "chaos", "mode": mode, "duration_seconds": duration},
    )
    return {"ok": True, "detail": detail}


def demo(request: Request) -> dict[str, Any]:
    body = request.json()
    action = body.get("action")
    if action not in {"up", "down"}:
        raise ApiError(400, "action must be 'up' or 'down'")
    try:
        hours = clamp(int(body.get("hours", 2)), 1, 4)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "hours must be an integer") from exc

    build = aws.client("codebuild").start_build(
        projectName=config.load().demo_codebuild_project,
        environmentVariablesOverride=[
            {"name": "ACTION", "value": action, "type": "PLAINTEXT"},
            {"name": "HOURS", "value": str(hours), "type": "PLAINTEXT"},
        ],
    )["build"]
    title = f"Demo environment {'requested' if action == 'up' else 'teardown requested'}"
    summary = f"Demo **{action}** requested" + (f" for {hours}h" if action == "up" else "") + "."
    _record("demo", title, summary, {"action": action, "hours": hours, "build_id": build["id"]})
    return {"ok": True, "build_id": build["id"]}


def auth_check(_: Request) -> dict[str, Any]:
    return {"ok": True}


ROUTES: dict[tuple[str, str], tuple[Handler, bool]] = {
    ("GET", "/health"): (health, False),
    ("GET", "/status"): (status, False),
    ("GET", "/events"): (list_events, False),
    ("POST", "/chat"): (chat_route, True),
    ("POST", "/chaos"): (chaos, True),
    ("POST", "/demo"): (demo, True),
    ("POST", "/auth/check"): (auth_check, True),
}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Lambda entry point."""
    request = _parse(event, context)
    route = ROUTES.get((request.method, request.path))
    log.info("api.request", extra=kv(method=request.method, path=request.path))
    try:
        if route is None:
            raise ApiError(404, f"no route for {request.method} /api{request.path}")
        fn, needs_key = route
        if needs_key:
            _authorize(request)
        return _response(200, fn(request))
    except ApiError as exc:
        if exc.status >= 500:
            log.error("api.error", extra=kv(status=exc.status, error=exc.message))
        return _response(exc.status, {"error": exc.message})
    except Exception:
        log.exception("api.unhandled", extra=kv(path=request.path))
        return _response(500, {"error": "internal error"})
