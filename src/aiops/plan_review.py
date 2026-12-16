"""AI plan reviewer: deterministic guardrails + Claude review of a Terraform plan.

The deterministic rules are a floor: the model can raise the risk, never lower
it. Without Bedrock the review is still produced from the rules alone.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from aiops import __version__, bedrock, config, prompts, tfplan
from aiops.log import get_logger, kv
from aiops.markdown import SEVERITY_ICON, code, details, fit_comment, max_severity, severity_rank, table
from aiops.tfplan import ResourceChange
from aiops.util import one_line

log = get_logger(__name__)

STATEFUL_TYPES = frozenset(
    {
        "aws_s3_bucket",
        "aws_dynamodb_table",
        "aws_ecr_repository",
        "aws_kms_key",
        "aws_db_instance",
        "aws_rds_cluster",
        "aws_efs_file_system",
        "aws_elasticache_replication_group",
    }
)
_POLICY_ATTRIBUTE_TYPES = {
    "aws_iam_policy",
    "aws_iam_role_policy",
    "aws_iam_user_policy",
    "aws_iam_group_policy",
    "aws_s3_bucket_policy",
}
_WORLD = {"0.0.0.0/0", "::/0"}
_WEB_PORTS = {80, 443}

LEVELS = ("low", "medium", "high", "critical")
_LEVEL_BANDS = {"low": (0, 29), "medium": (30, 59), "high": (60, 84), "critical": (85, 100)}
VERDICTS = ("approve", "needs_human", "block")
_VERDICT_FOR_LEVEL = {"low": "approve", "medium": "needs_human", "high": "needs_human", "critical": "block"}
_VERDICT_BADGE = {"approve": "✅ Approve", "needs_human": "👀 Needs human review", "block": "⛔ Block"}
_FINDING_WEIGHT = {"info": 0, "low": 5, "medium": 15, "high": 30, "critical": 50}
_ACTION_ICON = {"create": "➕", "update": "🔄", "delete": "➖", "replace": "♻️"}

# Rough fixed monthly list prices (USD, us-east-1). Usage-based charges are excluded.
_MONTHLY_PRICE = {
    "aws_lb": 16.43,
    "aws_alb": 16.43,
    "aws_nat_gateway": 32.85,
    "aws_eip": 3.65,
    "aws_kms_key": 1.00,
    "aws_secretsmanager_secret": 0.40,
    "aws_cloudwatch_dashboard": 3.00,
    "aws_route53_zone": 0.50,
    "aws_cloudwatch_metric_alarm": 0.10,
    "aws_wafv2_web_acl": 5.00,
    "aws_ec2_transit_gateway": 36.50,
}
_INSTANCE_PRICE = {
    "t3.micro": 7.59,
    "t3.small": 15.18,
    "t3.medium": 30.37,
    "t3.large": 60.74,
    "t4g.micro": 6.13,
    "t4g.small": 12.26,
    "t4g.medium": 24.53,
    "db.t3.micro": 12.41,
    "db.t4g.micro": 11.68,
    "db.t3.small": 24.82,
}


@dataclass(frozen=True, slots=True)
class Finding:
    severity: str
    resource: str
    issue: str
    fix: str
    source: str = "rule"  # rule | ai

    def to_dict(self) -> dict[str, str]:
        return {"severity": self.severity, "resource": self.resource, "issue": self.issue, "fix": self.fix}


@dataclass(frozen=True, slots=True)
class Checkov:
    failed: int = 0
    top: tuple[str, ...] = ()
    checks: tuple[dict[str, str], ...] = ()


@dataclass
class Review:
    layer: str
    counts: dict[str, int]
    changes: list[ResourceChange]
    findings: list[Finding]
    checkov: Checkov
    risk_score: int
    risk_level: str
    verdict: str
    summary: str
    cost_impact: str
    ai_used: bool
    ai_model: str
    ai_notes: str = ""
    ai_error: str = ""
    cost_items: list[tuple[str, str, float]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """The ``review.json`` document defined in docs/CONTRACTS.md."""
        return {
            "layer": self.layer,
            "risk_score": self.risk_score,
            "risk_level": self.risk_level,
            "verdict": self.verdict,
            "counts": self.counts,
            "summary": self.summary,
            "findings": [f.to_dict() for f in self.findings],
            "security": {"checkov_failed": self.checkov.failed, "top": list(self.checkov.top)},
            "cost_impact": self.cost_impact,
            "ai": {"model": self.ai_model, "used": self.ai_used},
        }


# --------------------------------------------------------------------------- deterministic rules


def count_actions(changes: list[ResourceChange]) -> dict[str, int]:
    counts = Counter(change.action for change in changes)
    return {action: counts.get(action, 0) for action in ("create", "update", "delete", "replace")}


def _policy_documents(change: ResourceChange) -> list[Any]:
    if change.type in _POLICY_ATTRIBUTE_TYPES:
        return [change.after.get("policy")]
    if change.type == "aws_iam_role":
        inline = change.after.get("inline_policy") or []
        return [p.get("policy") for p in inline if isinstance(p, dict)]
    return []


def _wildcard_severity(document: Any) -> str | None:
    """``medium`` for ``"*"`` actions (or Allow + NotAction), ``low`` for ``service:*``."""
    if isinstance(document, str):
        try:
            document = json.loads(document)
        except json.JSONDecodeError:
            return None
    if not isinstance(document, dict):
        return None
    statements = document.get("Statement", [])
    statements = [statements] if isinstance(statements, dict) else statements
    worst: str | None = None
    for statement in statements if isinstance(statements, list) else []:
        if not isinstance(statement, dict) or statement.get("Effect", "Allow") != "Allow":
            continue
        actions = statement.get("Action", [])
        actions = [actions] if isinstance(actions, str) else actions
        if "*" in actions or "NotAction" in statement:
            return "medium"
        if any(isinstance(a, str) and a.endswith(":*") for a in actions):
            worst = "low"
    return worst


def _open_ingress(change: ResourceChange) -> list[tuple[int, int, str]]:
    """World-open ingress rules as (from_port, to_port, protocol)."""
    after = change.after
    rules: list[dict[str, Any]] = []
    if change.type == "aws_security_group":
        rules = [r for r in after.get("ingress") or [] if isinstance(r, dict)]
    elif change.type == "aws_security_group_rule" and after.get("type") == "ingress":
        rules = [after]
    elif change.type == "aws_vpc_security_group_ingress_rule":
        rules = [
            {
                **after,
                "cidr_blocks": [after.get("cidr_ipv4"), after.get("cidr_ipv6")],
                "protocol": after.get("ip_protocol"),
            }
        ]
    open_rules = []
    for rule in rules:
        cidrs = set(rule.get("cidr_blocks") or []) | set(rule.get("ipv6_cidr_blocks") or [])
        if cidrs & _WORLD:
            from_port, to_port = int(rule.get("from_port") or 0), int(rule.get("to_port") or 0)
            open_rules.append((from_port, to_port, str(rule.get("protocol", "tcp"))))
    return open_rules


def rule_findings(changes: list[ResourceChange]) -> list[Finding]:
    """Deterministic findings. These always apply on top of the AI review."""
    findings: list[Finding] = []
    for change in changes:
        if change.action in {"delete", "replace"} and change.type in STATEFUL_TYPES:
            verb = "destroyed" if change.action == "delete" else "destroyed and recreated"
            findings.append(
                Finding(
                    "high",
                    change.address,
                    f"Stateful resource `{change.type}` will be {verb}; its data is lost.",
                    "Confirm a backup exists, add `lifecycle { prevent_destroy = true }`, or use a `moved` block "
                    "if this is a rename.",
                )
            )
        if change.action == "delete":
            continue
        severities = [s for s in map(_wildcard_severity, _policy_documents(change)) if s]
        if severities:
            severity = max_severity(severities)
            what = '`"*"` (all actions)' if severity == "medium" else "service-wide wildcards (`service:*`)"
            findings.append(
                Finding(
                    severity,
                    change.address,
                    f"IAM policy allows {what}.",
                    "Scope `Action` to the specific API calls the principal needs and narrow `Resource`.",
                )
            )
        for from_port, to_port, protocol in _open_ingress(change):
            if from_port == to_port and from_port in _WEB_PORTS and protocol in {"tcp", "6"}:
                continue
            all_ports = protocol in {"-1", "all"} or (from_port == 0 and to_port >= 65535)
            admin = any(from_port <= port <= to_port for port in (22, 3389))
            if all_ports:
                where = "all ports"
            else:
                where = f"port {from_port}" if from_port == to_port else f"ports {from_port}-{to_port}"
            findings.append(
                Finding(
                    "high" if all_ports or admin else "medium",
                    change.address,
                    f"Ingress open to the internet on {where} ({protocol}).",
                    "Restrict the CIDR to known ranges or use SSM Session Manager instead of open admin ports.",
                )
            )
        if change.type == "aws_s3_bucket_public_access_block":
            flags = ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets")
            if any(change.after.get(flag) is False for flag in flags):
                findings.append(
                    Finding(
                        "medium",
                        change.address,
                        "S3 public access block is partly disabled.",
                        "Set all four public access block flags to true unless the bucket must be public.",
                    )
                )
    return findings


def summarize_checkov(data: Any) -> Checkov:
    """Accept Checkov JSON as a single report object or a list of reports."""
    reports = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    failed = [
        check
        for report in reports
        if isinstance(report, dict)
        for check in (report.get("results") or {}).get("failed_checks", []) or []
        if isinstance(check, dict)
    ]
    ids = Counter(str(check.get("check_id", "?")) for check in failed)
    checks = tuple(
        {
            "check_id": str(c.get("check_id", "?")),
            "check_name": str(c.get("check_name", "")),
            "resource": str(c.get("resource", "")),
            "severity": str(c.get("severity") or ""),
        }
        for c in failed[:15]
    )
    return Checkov(failed=len(failed), top=tuple(i for i, _ in ids.most_common(5)), checks=checks)


def estimate_cost(changes: list[ResourceChange]) -> tuple[float, list[tuple[str, str, float]]]:
    """Rough fixed monthly delta from list prices: creates add, deletes subtract."""
    items: list[tuple[str, str, float]] = []
    for change in changes:
        if change.action not in {"create", "delete"}:
            continue
        source = change.after if change.action == "create" else change.before
        price = _MONTHLY_PRICE.get(change.type)
        if change.type in {"aws_instance", "aws_db_instance"}:
            price = _INSTANCE_PRICE.get(str(source.get("instance_type") or source.get("instance_class")))
        if change.type == "aws_vpc_endpoint" and source.get("vpc_endpoint_type") == "Interface":
            subnets = source.get("subnet_ids")
            price = 7.30 * (len(subnets) if isinstance(subnets, list) and subnets else 1)
        if price:
            sign = 1 if change.action == "create" else -1
            items.append((change.address, change.action, round(sign * price, 2)))
    return round(sum(i[2] for i in items), 2), items


# --------------------------------------------------------------------------- scoring


def _rank_level(level: str) -> int:
    return LEVELS.index(level) if level in LEVELS else 0


def deterministic_risk(counts: dict[str, int], findings: list[Finding]) -> tuple[int, str]:
    """Level = the worst rule finding (the guardrail floor); score ranks plans inside that band."""
    level = max_severity((f.severity for f in findings), default="low")
    level = level if level in LEVELS else "low"
    base = min(25, 2 * counts["create"] + 3 * counts["update"] + 8 * (counts["delete"] + counts["replace"]))
    score = base + sum(_FINDING_WEIGHT.get(f.severity, 0) for f in findings)
    return _clamp_to_band(score, level), level


def _clamp_to_band(score: int, level: str) -> int:
    low, high = _LEVEL_BANDS[level]
    return max(low, min(high, score))


def merge_risk(det: tuple[int, str], ai: dict[str, Any]) -> tuple[int, str, str]:
    """Combine deterministic and AI risk; the stricter of each wins."""
    det_score, det_level = det
    ai_level = ai.get("risk_level") if ai.get("risk_level") in LEVELS else "low"
    try:
        ai_score = int(ai.get("risk_score", 0))
    except (TypeError, ValueError):
        ai_score = 0
    level = max(det_level, ai_level, key=_rank_level)
    score = _clamp_to_band(max(det_score, ai_score), level)
    ai_verdict = ai.get("verdict") if ai.get("verdict") in VERDICTS else "approve"
    verdict = max(_VERDICT_FOR_LEVEL[level], ai_verdict, key=VERDICTS.index)
    return score, level, verdict


# --------------------------------------------------------------------------- AI


def _condensed(change: ResourceChange) -> dict[str, Any]:
    entry: dict[str, Any] = {"address": change.address, "action": change.action}
    if change.action == "create":
        entry["attributes"] = {k: tfplan.short(change.after.get(k)) for k in change.changed[:25]}
    elif change.action in {"update", "replace"}:
        entry["changed"] = {
            k: {"before": tfplan.short(change.before.get(k)), "after": tfplan.short(change.after.get(k))}
            for k in change.changed[:25]
        }
    return entry


def _ai_findings(raw: Any) -> list[Finding]:
    findings = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not item.get("issue"):
            continue
        severity = item.get("severity") if item.get("severity") in LEVELS else "medium"
        findings.append(
            Finding(
                severity,
                str(item.get("resource", "-")),
                one_line(item["issue"], 400),
                one_line(item.get("fix", ""), 400),
                source="ai",
            )
        )
    return findings


def _fallback_summary(counts: dict[str, int], findings: list[Finding], reason: str) -> str:
    parts = [f"{n} to {verb}" for verb, n in counts.items() if n]
    overview = ", ".join(parts) if parts else "no resource changes"
    risky = f" Deterministic rules raised {len(findings)} finding(s)." if findings else " No rule findings."
    return f"**AI unavailable** ({one_line(reason, 160)}): deterministic review only. Plan: {overview}.{risky}"


def review_plan(plan: dict[str, Any], *, layer: str, checkov_data: Any = None) -> Review:
    """Produce the full review for a parsed plan JSON document."""
    settings = config.load()
    changes = tfplan.parse_changes(plan.get("resource_changes", []))
    counts = count_actions(changes)
    findings = rule_findings(changes)
    checkov = summarize_checkov(checkov_data) if checkov_data is not None else Checkov()
    delta, cost_items = estimate_cost(changes)
    cost_text = (
        f"Estimated fixed monthly delta: **{'+' if delta >= 0 else '-'}${abs(delta):,.2f}** "
        "(approximate us-east-1 list prices; Sydney runs roughly 10-25% higher. "
        "Excludes usage-based charges such as Fargate, data transfer and requests)."
    )
    det = deterministic_risk(counts, findings)

    ai: dict[str, Any] = {}
    ai_error = ""
    if changes:
        try:
            ai, _ = bedrock.ask_json(
                settings.model_deep,
                prompts.PLAN_REVIEW_SYSTEM,
                prompts.plan_review_user(
                    layer,
                    counts,
                    [_condensed(c) for c in changes[:150]],
                    [f.to_dict() for f in findings],
                    {"failed": checkov.failed, "top": list(checkov.top), "checks": list(checkov.checks)},
                ),
            )
        except bedrock.AIUnavailable as exc:
            ai_error = str(exc) or "Bedrock unavailable"
    used = bool(ai)
    score, level, verdict = merge_risk(det, ai) if used else (*det, _VERDICT_FOR_LEVEL[det[1]])

    if used:
        summary = str(ai.get("summary") or "").strip() or "No summary returned."
        ai_cost = str(ai.get("cost_impact") or "").strip()
        cost_text = f"{ai_cost}\n\n{cost_text}" if ai_cost else cost_text
    elif changes:
        summary = _fallback_summary(counts, findings, ai_error)
    else:
        summary = "No resource changes. Infrastructure matches the configuration."

    all_findings = sorted(findings + _ai_findings(ai.get("findings")), key=lambda f: -severity_rank(f.severity))
    log.info("plan_review.done", extra=kv(layer=layer, risk_level=level, verdict=verdict, ai_used=used, **counts))
    return Review(
        layer=layer,
        counts=counts,
        changes=changes,
        findings=all_findings,
        checkov=checkov,
        risk_score=score,
        risk_level=level,
        verdict=verdict,
        summary=summary,
        cost_impact=cost_text,
        ai_used=used,
        ai_model=settings.model_deep,
        ai_notes=str(ai.get("notes") or "").strip(),
        ai_error=ai_error,
        cost_items=cost_items,
    )


# --------------------------------------------------------------------------- rendering


def render_markdown(review: Review) -> str:
    """PR comment. Starts with a hidden marker so CI can update the same comment on every push."""
    icon = SEVERITY_ICON.get(review.risk_level, "⚪")
    ai_line = f"🤖 Claude `{review.ai_model}`" if review.ai_used else "⚠️ **AI unavailable** - deterministic rules only"
    c = review.counts
    sections = [
        f"<!-- aiops-plan-review:{review.layer} -->",
        f"## {icon} Terraform plan review · `{review.layer}` · **{review.risk_level.upper()}** risk "
        f"({review.risk_score}/100)",
        f"> **Verdict:** {_VERDICT_BADGE[review.verdict]} &nbsp;·&nbsp; {ai_line}",
        table(
            ["➕ Create", "🔄 Update", "➖ Delete", "♻️ Replace"],
            [[c["create"], c["update"], c["delete"], c["replace"]]],
            align="cccc",
        ),
        "### Summary\n\n" + review.summary,
        _findings_section(review.findings),
        _security_section(review.checkov),
        "### 💰 Cost impact\n\n" + review.cost_impact + _cost_table(review.cost_items),
    ]
    if review.changes:
        rows = [
            [f"{_ACTION_ICON[ch.action]} {ch.action}", code(ch.address), ", ".join(ch.changed[:8]) or "-"]
            for ch in review.changes
        ]
        sections.append(
            details(f"📋 Resource changes ({len(review.changes)})", table(["Action", "Resource", "Attributes"], rows))
        )
    if review.ai_notes:
        sections.append(details("🤖 Full AI notes", review.ai_notes))
    sections.append(
        f"<sub>aiops plan-review v{__version__} · deterministic guardrails (stateful deletes ≥ high, "
        'IAM `"*"` ≥ medium) always apply on top of the AI review.</sub>'
    )
    return fit_comment("\n\n".join(s for s in sections if s))


def _findings_section(findings: list[Finding]) -> str:
    if not findings:
        return "### Findings\n\nNo findings. ✨"
    rows = [
        [
            f"{SEVERITY_ICON.get(f.severity, '')} {f.severity}",
            code(f.resource),
            f.issue,
            f.fix,
            "rule" if f.source == "rule" else "AI",
        ]
        for f in findings
    ]
    return "### Findings\n\n" + table(["Severity", "Resource", "Issue", "Fix", "By"], rows)


def _security_section(checkov: Checkov) -> str:
    if not checkov.failed:
        return "### 🛡️ Security (Checkov)\n\nNo failed Checkov checks."
    rows = [[code(ch["check_id"]), ch["check_name"], code(ch["resource"])] for ch in checkov.checks]
    return (
        f"### 🛡️ Security (Checkov)\n\n**{checkov.failed}** failed check(s). Most frequent: "
        + ", ".join(code(i) for i in checkov.top)
        + "\n\n"
        + details("Failed checks", table(["Check", "Description", "Resource"], rows))
    )


def _cost_table(items: list[tuple[str, str, float]]) -> str:
    if not items:
        return ""
    rows = [
        [code(address), action, f"{'+' if amount >= 0 else '-'}${abs(amount):,.2f}"]
        for address, action, amount in items
    ]
    return "\n\n" + table(["Resource", "Action", "Monthly"], rows, align="llr")
