"""Incident responder: Step Functions tasks Collect -> Analyze -> Remediate -> Record.

Input to ``collect`` is the EventBridge "CloudWatch Alarm State Change" event.
Each task returns the incoming state plus one new key, so the state machine can
pass ``$`` straight through (``{**state, "analysis": ...}``).

Remediation guardrails are enforced here in code, never delegated to the model:
allow-listed actions only, only on ``ECS_CLUSTER``/``ECS_SERVICE``, ``AUTO_REMEDIATE``
must be ``true``, confidence >= 0.7, one remediation per 10 minutes, desired
count capped at ``MAX_DESIRED_COUNT``, rollback only to the previous ACTIVE
revision of the same task definition family.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from aiops import aws, bedrock, config, events, notify, prompts, telemetry
from aiops.config import Settings
from aiops.log import get_logger, kv
from aiops.util import dumps, one_line, parse_iso, to_jsonable, truncate, utc_now

log = get_logger(__name__)

ACTIONS = ("none", "scale_out", "rollback", "force_new_deployment")
MIN_CONFIDENCE = 0.7
COOLDOWN = timedelta(minutes=10)
FALLBACK_CONFIDENCE = 0.6
_CONTEXT_BUDGET_CHARS = 60_000


# --------------------------------------------------------------------------- Collect


def _alarm_from_event(event: dict[str, Any]) -> dict[str, Any]:
    detail = event.get("detail", {})
    state = detail.get("state", {})
    metrics = detail.get("configuration", {}).get("metrics", [])
    metric_names = [
        f"{m['metricStat']['metric'].get('namespace', '')}/{m['metricStat']['metric'].get('name', '')}"
        for m in metrics
        if "metricStat" in m
    ]
    return {
        "name": detail.get("alarmName", "unknown-alarm"),
        "reason": state.get("reason", ""),
        "metric": ", ".join(metric_names) or "unknown",
        "state": state.get("value", "ALARM"),
        "time": state.get("timestamp") or event.get("time"),
    }


def _gather(name: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception as exc:
        log.warning("collect.partial", extra=kv(part=name, error=str(exc)))
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


def _signals(service: Any, metrics: Any) -> dict[str, Any]:
    """Pre-computed facts used by the rule-based fallback and handy for the model."""
    signals: dict[str, Any] = {"minutes_since_last_deployment": None, "deployment_count": 0}
    if isinstance(service, dict) and service.get("deployments"):
        deployments = service["deployments"]
        signals["deployment_count"] = len(deployments)
        newest = max((d["created_at"] for d in deployments if d.get("created_at")), default=None)
        if newest:
            age = utc_now() - parse_iso(newest)
            signals["minutes_since_last_deployment"] = round(age.total_seconds() / 60, 1)
    series = metrics.get("metrics", {}) if isinstance(metrics, dict) else {}
    for key, field in (
        ("alb_unhealthy_hosts", "max"),
        ("ecs_cpu", "max"),
        ("ecs_memory", "max"),
        ("alb_latency_p90", "max"),
        ("alb_target_5xx", "total"),
        ("alb_elb_5xx", "total"),
    ):
        signals[f"{key}_{field}"] = series.get(key, {}).get(field)
    return signals


def _fit_budget(context: dict[str, Any]) -> dict[str, Any]:
    """Keep Step Functions state well under its 256 KB limit by trimming logs first."""
    logs = context.get("logs")
    while len(dumps(context)) > _CONTEXT_BUDGET_CHARS and isinstance(logs, dict) and logs.get("rows"):
        logs["rows"] = logs["rows"][: len(logs["rows"]) // 2]
    return context


def collect(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """Gather alarm context: service state, metrics, error logs, recent events, demo state."""
    alarm = _alarm_from_event(event)
    service = _gather("service", lambda: telemetry.service_status(include_events=True))
    metrics = _gather("metrics", lambda: telemetry.metrics(30))
    context = {
        "service": service,
        "metrics": metrics,
        "logs": _gather("logs", lambda: telemetry.query_logs(telemetry.ERROR_LOG_QUERY, minutes=15, limit=30)),
        "recent_events": _gather(
            "events",
            lambda: [
                {k: e[k] for k in ("created_at", "type", "severity", "title")} for e in events.list_events(limit=10)
            ],
        ),
        "demo": _gather("demo", telemetry.demo_state),
        "signals": _signals(service, metrics),
    }
    incident_id = f"inc-{uuid.uuid4().hex[:12]}"
    log.info("incident.collected", extra=kv(incident_id=incident_id, alarm=alarm["name"]))
    return {"incident_id": incident_id, "alarm": alarm, "context": to_jsonable(_fit_budget(context))}


# --------------------------------------------------------------------------- Analyze


def _rule_based(alarm: dict[str, Any], context: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Deterministic RCA used when Claude is unavailable. Confidence stays below the automation bar."""
    signals = context.get("signals", {})
    metric = f"{alarm.get('metric', '')} {alarm.get('name', '')}".lower()
    since_deploy = signals.get("minutes_since_last_deployment")
    service = context.get("service") if isinstance(context.get("service"), dict) else {}
    action, params = "none", {}

    if "unhealthyhost" in metric or (signals.get("alb_unhealthy_hosts_max") or 0) > 0:
        action, cause = "force_new_deployment", "Targets are failing ALB health checks."
    elif "5xx" in metric and since_deploy is not None and since_deploy <= 30 and signals.get("deployment_count", 0):
        action, cause = "rollback", f"5xx errors started {since_deploy} min after a deployment."
    elif "5xx" in metric:
        action, cause = "force_new_deployment", "Elevated 5xx errors without a recent deployment."
    elif "cpu" in metric or "memory" in metric or "latency" in metric or "responsetime" in metric:
        current = int(service.get("desired") or 1)
        action, cause = "scale_out", "Resource saturation (CPU, memory or latency)."
        params = {"desired_count": min(current + 1, settings.max_desired_count)}
    else:
        cause = "No rule matched this alarm."

    evidence = [f"Alarm {alarm.get('name')} on {alarm.get('metric')}: {one_line(alarm.get('reason', ''), 240)}"]
    evidence += [f"{k} = {v}" for k, v in signals.items() if v not in (None, 0)]
    summary = (
        f"**AI unavailable** - rule-based analysis.\n\n**Alarm:** `{alarm.get('name')}`\n\n"
        f"**Likely cause:** {cause}\n\n**Suggested action:** `{action}` (confidence {FALLBACK_CONFIDENCE}, "
        f"below the {MIN_CONFIDENCE} automation threshold, so a human must decide)."
    )
    return {
        "root_cause": cause,
        "confidence": FALLBACK_CONFIDENCE,
        "severity": "high",
        "evidence": evidence,
        "recommended_action": action,
        "action_params": params,
        "summary_markdown": summary,
    }


def _normalise(raw: dict[str, Any]) -> dict[str, Any]:
    """Coerce model output into the contract shape; anything unexpected becomes safe defaults."""
    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0))))
    except (TypeError, ValueError):
        confidence = 0.0
    action = raw.get("recommended_action")
    severity = raw.get("severity")
    params = raw.get("action_params")
    evidence = raw.get("evidence")
    return {
        "root_cause": one_line(raw.get("root_cause") or "Unknown", 300),
        "confidence": round(confidence, 2),
        "severity": severity if severity in events.SEVERITIES else "high",
        "evidence": [one_line(e, 300) for e in evidence][:10] if isinstance(evidence, list) else [],
        "recommended_action": action if action in ACTIONS else "none",
        "action_params": params if isinstance(params, dict) else {},
        "summary_markdown": truncate(str(raw.get("summary_markdown") or ""), 3000),
    }


def analyze(state: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """Claude RCA with a deterministic fallback. Adds ``analysis`` to the state."""
    settings = config.load()
    alarm, context = state["alarm"], state.get("context", {})
    try:
        raw, _ = bedrock.ask_json(settings.model_deep, prompts.INCIDENT_SYSTEM, prompts.incident_user(alarm, context))
        analysis = _normalise(raw)
    except bedrock.AIUnavailable as exc:
        log.warning("incident.ai_unavailable", extra=kv(error=str(exc)))
        analysis = _rule_based(alarm, context, settings)
    analysis["auto_remediate_allowed"] = (
        settings.auto_remediate
        and analysis["confidence"] >= MIN_CONFIDENCE
        and analysis["recommended_action"] != "none"
    )
    return {**state, "analysis": analysis}


# --------------------------------------------------------------------------- Remediate


def guardrail_violation(analysis: dict[str, Any], settings: Settings) -> str | None:
    """Return why remediation must not run, or ``None`` if every guardrail passes."""
    action = analysis.get("recommended_action")
    if action not in ACTIONS:
        return f"action {action!r} is not allow-listed"
    if action == "none":
        return "no action recommended"
    if not settings.auto_remediate:
        return "AUTO_REMEDIATE is not enabled"
    try:
        confidence = float(analysis.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < MIN_CONFIDENCE:
        return f"confidence {confidence:.2f} is below {MIN_CONFIDENCE}"
    if events.remediated_within(COOLDOWN):
        return "another remediation ran in the last 10 minutes"
    return None


def _update_service(settings: Settings, **change: Any) -> None:
    """The only mutation the responder performs. Claims the cooldown slot atomically first,
    so parallel executions triggered by the same outage cannot both act."""
    events.acquire_remediation_lock(COOLDOWN)
    aws.client("ecs").update_service(cluster=settings.ecs_cluster, service=settings.ecs_service, **change)


def _scale_out(settings: Settings, params: dict[str, Any]) -> tuple[str, str]:
    service = telemetry.describe_service()
    if service is None:
        return "skipped", "service not found"
    current = int(service.get("desiredCount", 0))
    try:
        requested = int(params.get("desired_count", current + 1))
    except (TypeError, ValueError):
        requested = current + 1
    target = min(max(requested, current + 1), settings.max_desired_count)
    if target <= current:
        return "skipped", f"desired count already {current} (cap {settings.max_desired_count})"
    _update_service(settings, desiredCount=target)
    return "done", f"desired count {current} -> {target} (cap {settings.max_desired_count})"


def _parse_task_definition(arn: str) -> tuple[str, int]:
    family, revision = arn.rsplit("/", 1)[-1].rsplit(":", 1)
    return family, int(revision)


def previous_revision(current_arn: str) -> str | None:
    """ARN of the newest ACTIVE revision of the same family older than ``current_arn``."""
    family, current_rev = _parse_task_definition(current_arn)
    paginator = aws.client("ecs").get_paginator("list_task_definitions")
    candidates: list[tuple[int, str]] = []
    for page in paginator.paginate(familyPrefix=family, status="ACTIVE", sort="DESC"):
        for arn in page.get("taskDefinitionArns", []):
            arn_family, revision = _parse_task_definition(arn)
            if arn_family == family and revision < current_rev:  # familyPrefix also matches longer names
                candidates.append((revision, arn))
    return max(candidates)[1] if candidates else None


def _rollback(settings: Settings) -> tuple[str, str]:
    service = telemetry.describe_service()
    if service is None:
        return "skipped", "service not found"
    current = service["taskDefinition"]
    target = previous_revision(current)
    if target is None:
        return "skipped", f"no previous ACTIVE revision before {current.rsplit('/', 1)[-1]}"
    _update_service(settings, taskDefinition=target)
    return "done", f"rolled back {current.rsplit('/', 1)[-1]} -> {target.rsplit('/', 1)[-1]}"


def _force_new_deployment(settings: Settings) -> tuple[str, str]:
    _update_service(settings, forceNewDeployment=True)
    return "done", "forced a new deployment (tasks replaced)"


def remediate(state: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """Run the recommended allow-listed action if every guardrail passes. Adds ``remediation``."""
    settings = config.load()
    analysis = state.get("analysis", {})
    action = analysis.get("recommended_action", "none")
    reason = guardrail_violation(analysis, settings)
    if reason:
        status, detail = "skipped", reason
    else:
        try:
            if action == "scale_out":
                status, detail = _scale_out(settings, analysis.get("action_params") or {})
            elif action == "rollback":
                status, detail = _rollback(settings)
            else:
                status, detail = _force_new_deployment(settings)
        except events.RemediationLocked as exc:
            status, detail = "skipped", str(exc)
        except Exception as exc:
            log.exception("remediation.failed", extra=kv(action=action))
            status, detail = "failed", f"{type(exc).__name__}: {exc}"[:500]
    log.info("remediation.result", extra=kv(action=action, status=status, detail=detail))
    return {**state, "remediation": {"action": action, "status": status, "detail": detail}}


# --------------------------------------------------------------------------- Record


def _incident_markdown(state: dict[str, Any]) -> str:
    analysis, remediation = state.get("analysis", {}), state.get("remediation", {})
    evidence = "\n".join(f"- {e}" for e in analysis.get("evidence", [])) or "- (none)"
    return (
        f"{analysis.get('summary_markdown') or analysis.get('root_cause', '')}\n\n"
        f"**Evidence**\n{evidence}\n\n"
        f"**Confidence:** {analysis.get('confidence', 0):.2f} · "
        f"**Remediation:** `{remediation.get('action', 'none')}` -> **{remediation.get('status', 'skipped')}**"
        f" ({remediation.get('detail', '')})"
    )


def record(state: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """Write ``incident`` (and ``remediation``) events and email the summary."""
    alarm = state.get("alarm", {})
    analysis = state.get("analysis", {})
    remediation = state.get("remediation", {"action": "none", "status": "skipped", "detail": ""})
    incident_id = state.get("incident_id", f"inc-{uuid.uuid4().hex[:12]}")
    severity = analysis.get("severity") if analysis.get("severity") in events.SEVERITIES else "high"
    summary = _incident_markdown(state)

    incident = events.put_event(
        "incident",
        severity,
        f"{alarm.get('name', 'alarm')}: {one_line(analysis.get('root_cause', 'under investigation'), 140)}",
        summary,
        source="step-functions",
        details={
            "incident_id": incident_id,
            "alarm": alarm,
            "analysis": {k: v for k, v in analysis.items() if k != "summary_markdown"},
            "remediation": remediation,
        },
    )
    event_ids = [incident["event_id"]]
    if remediation.get("status") in {"done", "failed"}:
        remediation_event = events.put_event(
            "remediation",
            "medium" if remediation["status"] == "done" else "high",
            f"Auto-remediation {remediation.get('action')}: {remediation['status']}",
            f"`{remediation.get('action')}` on `{config.load().ecs_service}`: {remediation.get('detail', '')}",
            source="step-functions",
            details={"incident_id": incident_id, **remediation},
        )
        event_ids.append(remediation_event["event_id"])

    notify.publish(
        f"[{severity.upper()}] aiops incident: {alarm.get('name', 'alarm')}",
        f"Incident {incident_id}\nAlarm: {alarm.get('name')} ({alarm.get('metric')})\n"
        f"Reason: {alarm.get('reason')}\n\n{summary}\n",
    )
    return {"incident_id": incident_id, "event_ids": event_ids}
