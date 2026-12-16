from __future__ import annotations

import json
from typing import Any

import pytest

from aiops import cli, plan_review, tfplan
from helpers import FIXTURES, FakeAWS, client_error, converse_json, fixture


def _single_change(address: str, type_: str, actions: list[str], before: Any = None, after: Any = None) -> dict:
    return {
        "resource_changes": [
            {
                "address": address,
                "mode": "managed",
                "type": type_,
                "name": address.split(".")[-1],
                "change": {
                    "actions": actions,
                    "before": before,
                    "after": after,
                    "after_unknown": {},
                    "before_sensitive": {},
                    "after_sensitive": {},
                },
            }
        ]
    }


def _ai_unavailable(fake_aws: FakeAWS) -> None:
    fake_aws.register("bedrock-runtime").converse.side_effect = client_error("AccessDeniedException")


def test_parse_counts_and_skips_noop_and_data_sources() -> None:
    changes = tfplan.parse_changes(fixture("plan.json")["resource_changes"])
    assert plan_review.count_actions(changes) == {"create": 4, "update": 1, "delete": 1, "replace": 1}
    assert {c.address for c in changes}.isdisjoint({"aws_vpc.main", "data.aws_iam_policy_document.assume"})


def test_sensitive_and_unknown_values_are_redacted() -> None:
    changes = {c.address: c for c in tfplan.parse_changes(fixture("plan.json")["resource_changes"])}
    secret = changes["aws_ssm_parameter.chaos_key"]
    assert secret.after["value"] == tfplan.SENSITIVE
    assert secret.after["arn"] == tfplan.UNKNOWN
    assert "super-secret-value" not in json.dumps([c.after for c in changes.values()])


def test_rule_findings_cover_stateful_delete_iam_wildcard_and_open_ssh() -> None:
    findings = plan_review.rule_findings(tfplan.parse_changes(fixture("plan.json")["resource_changes"]))
    by_resource = {f.resource: f.severity for f in findings}
    assert by_resource["aws_s3_bucket.artifacts"] == "high"
    assert by_resource["aws_iam_policy.ci_admin"] == "medium"
    assert by_resource["aws_security_group.bastion"] == "high"  # port 22 open; port 443 alone is fine


@pytest.mark.parametrize("resource_type", ["aws_s3_bucket", "aws_dynamodb_table", "aws_ecr_repository", "aws_kms_key"])
def test_stateful_delete_floor_overrides_optimistic_ai(fake_aws: FakeAWS, resource_type: str) -> None:
    fake_aws.register("bedrock-runtime").converse.return_value = converse_json(
        {"risk_score": 5, "risk_level": "low", "verdict": "approve", "summary": "Looks fine.", "findings": []}
    )
    plan = _single_change(f"{resource_type}.data", resource_type, ["delete"], before={"id": "x"})
    review = plan_review.review_plan(plan, layer="platform")

    assert review.ai_used is True
    assert review.risk_level == "high"
    assert 60 <= review.risk_score <= 84
    assert review.verdict == "needs_human"


def test_replace_of_stateful_resource_also_forces_high(fake_aws: FakeAWS) -> None:
    _ai_unavailable(fake_aws)
    plan = _single_change(
        "aws_ecr_repository.app", "aws_ecr_repository", ["create", "delete"], before={"name": "a"}, after={"name": "b"}
    )
    assert plan_review.review_plan(plan, layer="platform").risk_level == "high"


def test_iam_wildcard_forces_at_least_medium(fake_aws: FakeAWS) -> None:
    _ai_unavailable(fake_aws)
    policy = json.dumps({"Statement": [{"Effect": "Allow", "Action": ["s3:GetObject", "*"], "Resource": "*"}]})
    plan = _single_change("aws_iam_role_policy.task", "aws_iam_role_policy", ["create"], after={"policy": policy})
    review = plan_review.review_plan(plan, layer="platform")
    assert review.risk_level == "medium"
    assert review.verdict == "needs_human"


def test_iam_wildcard_in_role_inline_policy(fake_aws: FakeAWS) -> None:
    _ai_unavailable(fake_aws)
    inline = [{"name": "x", "policy": json.dumps({"Statement": {"Effect": "Allow", "Action": "*", "Resource": "*"}})}]
    plan = _single_change(
        "aws_iam_role.ci", "aws_iam_role", ["update"], before={"inline_policy": []}, after={"inline_policy": inline}
    )
    assert plan_review.review_plan(plan, layer="bootstrap").risk_level == "medium"


def test_ai_can_raise_risk_and_verdict(fake_aws: FakeAWS) -> None:
    fake_aws.register("bedrock-runtime").converse.return_value = converse_json(
        {
            "risk_score": 92,
            "risk_level": "critical",
            "verdict": "block",
            "summary": "Deletes prod.",
            "findings": [
                {"severity": "critical", "resource": "aws_lb.demo", "issue": "Breaks | routing", "fix": "Don't"}
            ],
            "cost_impact": "About +$16/month.",
            "notes": "Long reasoning here.",
        }
    )
    plan = _single_change("aws_lb.demo", "aws_lb", ["create"], after={"name": "demo"})
    review = plan_review.review_plan(plan, layer="demo")
    assert (review.risk_level, review.verdict, review.risk_score) == ("critical", "block", 92)
    assert review.findings[0].severity == "critical"
    markdown = plan_review.render_markdown(review)
    assert "Breaks \\| routing" in markdown  # pipes inside table cells are escaped
    assert "<summary>🤖 Full AI notes</summary>\n\nLong reasoning here." in markdown


def test_checkov_accepts_list_and_single_report() -> None:
    as_list = plan_review.summarize_checkov(fixture("checkov.json"))
    as_single = plan_review.summarize_checkov(fixture("checkov.json")[0])
    for summary in (as_list, as_single):
        assert summary.failed == 3
        assert summary.top[0] == "CKV_AWS_355"
    assert plan_review.summarize_checkov({"summary": {"failed": 0}}).failed == 0


def test_ai_unavailable_still_produces_contract_json(fake_aws: FakeAWS) -> None:
    _ai_unavailable(fake_aws)
    review = plan_review.review_plan(fixture("plan.json"), layer="platform", checkov_data=fixture("checkov.json"))
    document = review.to_dict()

    assert set(document) == {
        "layer",
        "risk_score",
        "risk_level",
        "verdict",
        "counts",
        "summary",
        "findings",
        "security",
        "cost_impact",
        "ai",
    }
    assert document["ai"] == {"model": "au.anthropic.claude-haiku-4-5-20251001-v1:0", "used": False}
    assert "AI unavailable" in document["summary"]
    assert document["risk_level"] == "high"
    assert document["security"] == {"checkov_failed": 3, "top": ["CKV_AWS_355", "CKV_AWS_24"]}
    assert set(document["findings"][0]) == {"severity", "resource", "issue", "fix"}
    assert "+$16.43" in document["cost_impact"]


def test_markdown_rendering(fake_aws: FakeAWS) -> None:
    _ai_unavailable(fake_aws)
    review = plan_review.review_plan(fixture("plan.json"), layer="platform", checkov_data=fixture("checkov.json"))
    markdown = plan_review.render_markdown(review)

    assert markdown.startswith("<!-- aiops-plan-review:platform -->")
    assert "## 🟠 Terraform plan review · `platform` · **HIGH** risk" in markdown
    assert "👀 Needs human review" in markdown
    assert "AI unavailable" in markdown
    assert "| 4 | 1 | 1 | 1 |" in markdown
    assert "### 🛡️ Security (Checkov)" in markdown
    assert "<summary>📋 Resource changes (7)</summary>\n\n|" in markdown  # blank line after summary
    assert "super-secret-value" not in markdown


def test_no_changes_skips_ai(fake_aws: FakeAWS) -> None:
    review = plan_review.review_plan({"format_version": "1.2", "resource_changes": []}, layer="platform")
    assert review.risk_level == "low"
    assert review.verdict == "approve"
    assert not fake_aws.clients  # Bedrock was never called


def test_cli_writes_outputs_and_honours_fail_on(fake_aws: FakeAWS, tmp_path) -> None:
    _ai_unavailable(fake_aws)
    out_md, out_json = tmp_path / "review.md", tmp_path / "review.json"
    args = [
        "plan-review",
        "--plan",
        str(FIXTURES / "plan.json"),
        "--checkov",
        str(FIXTURES / "checkov.json"),
        "--out-md",
        str(out_md),
        "--out-json",
        str(out_json),
    ]

    assert cli.main(args) == 0
    assert json.loads(out_json.read_text(encoding="utf-8"))["risk_level"] == "high"
    assert "AI unavailable" in out_md.read_text(encoding="utf-8")
    assert cli.main([*args, "--fail-on", "high"]) == 1
    assert cli.main([*args, "--fail-on", "critical"]) == 0


def test_cli_bad_input_exits_2(tmp_path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    args = ["plan-review", "--plan", str(bad), "--out-md", str(tmp_path / "a"), "--out-json", str(tmp_path / "b")]
    assert cli.main(args) == 2
    assert cli.main(["plan-review", "--plan", str(tmp_path / "missing.json"), "--out-md", "a", "--out-json", "b"]) == 2
