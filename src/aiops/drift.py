"""AI drift doctor: explain configuration drift, attribute it with CloudTrail, recommend revert vs adopt.

Input is ``terraform show -json`` of a plan created with ``-detailed-exitcode``
(exit code 2). ``resource_drift`` holds what changed outside Terraform (``before`` =
state, ``after`` = live); ``resource_changes`` holds what the next apply would do.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from aiops import __version__, aws, bedrock, config, events, notify, prompts, tfplan
from aiops.log import get_logger, kv
from aiops.markdown import SEVERITY_ICON, code, fit_comment, max_severity, severity_rank, table
from aiops.plan_review import STATEFUL_TYPES
from aiops.tfplan import ResourceChange
from aiops.util import iso, one_line, truncate, utc_now

log = get_logger(__name__)

RECOMMENDATIONS = ("revert", "adopt")
_RISKS = ("low", "medium", "high", "critical")
_SECURITY_PREFIXES = (
    "aws_security_group",
    "aws_vpc_security_group",
    "aws_iam_",
    "aws_s3_bucket_policy",
    "aws_s3_bucket_public_access_block",
    "aws_kms_",
    "aws_lambda_permission",
)
_TAG_ATTRIBUTES = frozenset({"tags", "tags_all"})
_ACCOUNT_ID = re.compile(r"\b\d{12}\b")
_MAX_LOOKUPS = 10
_LOOKBACK = timedelta(days=7)
_BADGE = {"revert": "↩️ Revert (re-apply code)", "adopt": "📥 Adopt (update code)"}


@dataclass
class DriftItem:
    change: ResourceChange
    planned_action: str | None
    attribution: list[dict[str, str]] = field(default_factory=list)
    explanation: str = ""
    recommendation: str = "revert"
    risk: str = "medium"
    rationale: str = ""
    hcl_snippet: str = ""

    @property
    def kind(self) -> str:
        return "deleted" if self.change.action == "delete" else "modified"

    @property
    def attributes(self) -> list[tuple[str, Any, Any]]:
        return [(k, self.change.before.get(k), self.change.after.get(k)) for k in self.change.changed]

    def prompt_view(self) -> dict[str, Any]:
        return {
            "address": self.change.address,
            "type": self.change.type,
            "drift": self.kind,
            "attributes": [
                {"name": n, "state": tfplan.short(s), "live": tfplan.short(lv)} for n, s, lv in self.attributes[:20]
            ],
            "next_plan_action": self.planned_action or "none",
            "cloudtrail": self.attribution or "no attribution available",
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "address": self.change.address,
            "drift": self.kind,
            "attributes": [n for n, _, _ in self.attributes],
            "recommendation": self.recommendation,
            "risk": self.risk,
            "changed_by": self.attribution[0]["actor"] if self.attribution else "unknown",
        }


@dataclass
class DriftReport:
    layer: str
    items: list[DriftItem]
    summary: str
    ai_used: bool
    ai_model: str

    @property
    def severity(self) -> str:
        return max_severity((i.risk for i in self.items), default="info")


# --------------------------------------------------------------------------- parsing


def parse_drift(plan: dict[str, Any]) -> list[DriftItem]:
    planned = {c.address: c.action for c in tfplan.parse_changes(plan.get("resource_changes", []))}
    return [
        DriftItem(change=c, planned_action=planned.get(c.address))
        for c in tfplan.parse_changes(plan.get("resource_drift", []))
    ]


# --------------------------------------------------------------------------- CloudTrail attribution


def _mask(text: str) -> str:
    """Hide AWS account ids: drift reports are posted in a public repository."""
    return _ACCOUNT_ID.sub("************", text)


def _actor(event: dict[str, Any]) -> str:
    if event.get("Username"):
        return _mask(str(event["Username"]))
    try:
        identity = json.loads(event.get("CloudTrailEvent") or "{}").get("userIdentity", {})
    except json.JSONDecodeError:
        return "unknown"
    arn = str(identity.get("arn") or identity.get("invokedBy") or identity.get("type") or "unknown")
    return _mask(arn.split(":", 5)[-1])


def lookup_actors(physical_id: str, *, now: datetime) -> list[dict[str, str]]:
    """Recent CloudTrail write events for one resource (newest first, at most 3)."""
    response = aws.client("cloudtrail").lookup_events(
        LookupAttributes=[{"AttributeKey": "ResourceName", "AttributeValue": physical_id}],
        StartTime=now - _LOOKBACK,
        EndTime=now,
        MaxResults=20,
    )
    writes = [e for e in response.get("Events", []) if str(e.get("ReadOnly", "false")).lower() != "true"]
    return [
        {
            "actor": _actor(e),
            "event": str(e.get("EventName", "?")),
            "time": iso(e["EventTime"]) if isinstance(e.get("EventTime"), datetime) else str(e.get("EventTime")),
            "service": str(e.get("EventSource", "")),
        }
        for e in writes[:3]
    ]


def attribute(items: list[DriftItem], *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Fill ``attribution`` in place. LookupEvents allows ~2 TPS, so calls are spaced and capped."""
    now = utc_now()
    for index, item in enumerate(items[:_MAX_LOOKUPS]):
        physical_id = item.change.physical_id
        if not physical_id:
            continue
        if index:
            sleep(0.5)
        try:
            item.attribution = lookup_actors(physical_id, now=now)
        except (ClientError, BotoCoreError) as exc:
            log.warning("drift.cloudtrail_failed", extra=kv(address=item.change.address, error=str(exc)))


# --------------------------------------------------------------------------- diagnosis


def _hcl(value: Any, indent: int = 0) -> str:
    pad = "  " * indent
    if isinstance(value, dict):
        body = "\n".join(f"{pad}  {key} = {_hcl(item, indent + 1)}" for key, item in value.items())
        return "{\n" + body + f"\n{pad}}}"
    if isinstance(value, list):
        return "[" + ", ".join(_hcl(item, indent) for item in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value))


def rule_based(item: DriftItem) -> None:
    """Deterministic diagnosis used when Claude is unavailable."""
    change = item.change
    changed = set(change.changed)
    security = change.type.startswith(_SECURITY_PREFIXES)
    if item.kind == "deleted":
        item.risk = "high" if change.type in STATEFUL_TYPES or security else "medium"
        item.recommendation = "revert"
        item.explanation = f"`{change.address}` was deleted outside Terraform."
        item.rationale = "The next apply recreates it from code."
    elif changed <= _TAG_ATTRIBUTES:
        item.risk, item.recommendation = "low", "adopt"
        item.explanation = "Only tags changed outside Terraform."
        item.rationale = "Tag edits are harmless; codify them so the next apply does not remove them."
        item.hcl_snippet = f"tags = {_hcl(change.after.get('tags') or {})}"
    else:
        item.risk = "high" if security else "medium"
        item.recommendation = "revert"
        item.explanation = f"Attributes changed outside Terraform: {', '.join(sorted(changed)) or 'unknown'}."
        item.rationale = (
            "Security-relevant drift must be reverted to the reviewed configuration."
            if security
            else "Code is the source of truth; re-apply unless the change was intended."
        )


def _apply_ai(items: list[DriftItem], raw: dict[str, Any]) -> None:
    by_address = {str(i.get("address")): i for i in raw.get("items", []) if isinstance(i, dict)}
    for item in items:
        diagnosis = by_address.get(item.change.address)
        if not diagnosis:
            continue
        item.explanation = one_line(diagnosis.get("explanation") or item.explanation, 600)
        if diagnosis.get("recommendation") in RECOMMENDATIONS:
            item.recommendation = diagnosis["recommendation"]
        if diagnosis.get("risk") in _RISKS:
            item.risk = max(item.risk, diagnosis["risk"], key=severity_rank)  # rules are a floor
        item.rationale = one_line(diagnosis.get("rationale") or item.rationale, 400)
        item.hcl_snippet = str(diagnosis.get("hcl_snippet") or item.hcl_snippet).strip()


def diagnose(plan: dict[str, Any], *, layer: str, sleep: Callable[[float], None] = time.sleep) -> DriftReport:
    settings = config.load()
    items = parse_drift(plan)
    if not items:
        summary = "No drift: live infrastructure matches Terraform state."
        return DriftReport(layer, [], summary, False, settings.model_deep)

    attribute(items, sleep=sleep)
    for item in items:
        rule_based(item)
    try:
        raw, _ = bedrock.ask_json(
            settings.model_deep,
            prompts.DRIFT_SYSTEM,
            prompts.drift_user(layer, [i.prompt_view() for i in items]),
            sleep=sleep,
        )
        _apply_ai(items, raw)
        summary, used = str(raw.get("summary") or "").strip(), True
    except bedrock.AIUnavailable as exc:
        summary = (
            f"**AI unavailable** ({one_line(str(exc), 160)}): rule-based diagnosis. "
            f"{len(items)} resource(s) drifted from Terraform state."
        )
        used = False
    items.sort(key=lambda i: -severity_rank(i.risk))
    log.info("drift.done", extra=kv(layer=layer, drifted=len(items), ai_used=used))
    return DriftReport(layer, items, summary, used, settings.model_deep)


# --------------------------------------------------------------------------- rendering


def _who(item: DriftItem) -> str:
    if not item.attribution:
        return "unknown"
    first = item.attribution[0]
    return f"{code(first['actor'])} via `{first['event']}`"


def render_markdown(report: DriftReport) -> str:
    marker = f"<!-- aiops-drift-doctor:{report.layer} -->"
    if not report.items:
        return f"{marker}\n\n## ✅ Drift doctor · `{report.layer}` · no drift\n\n{report.summary}"
    ai_line = f"🤖 Claude `{report.ai_model}`" if report.ai_used else "⚠️ **AI unavailable** - rule-based diagnosis"
    overview = table(
        ["Risk", "Resource", "Drift", "Changed by", "Recommendation"],
        [
            [f"{SEVERITY_ICON[i.risk]} {i.risk}", code(i.change.address), i.kind, _who(i), _BADGE[i.recommendation]]
            for i in report.items
        ],
    )
    sections = [
        marker,
        f"## 🧭 Drift doctor · `{report.layer}` · {len(report.items)} drifted resource(s) · "
        f"{SEVERITY_ICON.get(report.severity, '')} {report.severity.upper()}",
        f"> {ai_line} &nbsp;·&nbsp; CloudTrail attribution over the last {_LOOKBACK.days} days",
        "### Summary\n\n" + report.summary,
        overview,
        *(_item_section(i) for i in report.items),
        f"<sub>aiops drift-doctor v{__version__} · account ids are masked · "
        "revert = run the pipeline to re-apply code; adopt = change the code to match AWS.</sub>",
    ]
    return fit_comment("\n\n".join(sections))


def _item_section(item: DriftItem) -> str:
    lines = [
        f"### {SEVERITY_ICON[item.risk]} {code(item.change.address)} · {_BADGE[item.recommendation]}",
        f"**What happened:** {item.explanation}",
    ]
    if item.attributes:
        lines.append(
            table(
                ["Attribute", "Terraform state", "Live in AWS"],
                [[code(n), tfplan.short(s, 120), tfplan.short(lv, 120)] for n, s, lv in item.attributes],
            )
        )
    if item.attribution:
        trail = "; ".join(f"{code(a['actor'])} `{a['event']}` at {a['time']}" for a in item.attribution)
        lines.append(f"**Changed by:** {trail}")
    else:
        lines.append("**Changed by:** unknown (no CloudTrail write events found)")
    lines.append(f"**Why {item.recommendation}:** {item.rationale}")
    if item.hcl_snippet:
        lines.append(f"```hcl\n{item.hcl_snippet}\n```")
    return "\n\n".join(lines)


# --------------------------------------------------------------------------- recording


def record(report: DriftReport) -> str | None:
    """Write a ``drift`` event and email it. Returns the event id (``None`` when there is no drift)."""
    if not report.items:
        log.info("drift.record_skipped", extra=kv(reason="no drift"))
        return None
    title = f"Drift in {report.layer}: {len(report.items)} resource(s) changed outside Terraform"
    rows = "\n".join(
        f"- {SEVERITY_ICON[i.risk]} `{i.change.address}` ({i.kind}) by {_who(i)} -> **{i.recommendation}**"
        for i in report.items
    )
    summary = truncate(f"{report.summary}\n\n{rows}", events.SUMMARY_LIMIT)
    event = events.put_event(
        "drift",
        report.severity,
        title,
        summary,
        source="github-actions",
        details={"layer": report.layer, "ai_used": report.ai_used, "items": [i.to_dict() for i in report.items]},
    )
    notify.publish(
        f"[{report.severity.upper()}] aiops drift: {len(report.items)} resource(s) in {report.layer}",
        f"{title}\n\n{summary}\n",
    )
    return event["event_id"]
