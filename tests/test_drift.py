from __future__ import annotations

import json
from datetime import UTC, datetime

from aiops import cli, drift
from helpers import FIXTURES, FakeAWS, client_error, converse_json, fixture


def _cloudtrail(fake_aws: FakeAWS) -> None:
    cloudtrail = fake_aws.register("cloudtrail")

    def lookup(LookupAttributes: list, **_: object) -> dict:
        resource = LookupAttributes[0]["AttributeValue"]
        if resource == "sg-0123456789abcdef0":
            return {
                "Events": [
                    {
                        "EventName": "DescribeSecurityGroups",
                        "ReadOnly": "true",
                        "Username": "viewer",
                        "EventTime": datetime(2026, 12, 15, 10, 5, tzinfo=UTC),
                    },
                    {
                        "EventName": "AuthorizeSecurityGroupIngress",
                        "ReadOnly": "false",
                        "EventTime": datetime(2026, 12, 15, 10, 2, tzinfo=UTC),
                        "EventSource": "ec2.amazonaws.com",
                        "CloudTrailEvent": json.dumps(
                            {"userIdentity": {"arn": "arn:aws:sts::123456789012:assumed-role/Admin/alice"}}
                        ),
                    },
                ]
            }
        raise client_error("ThrottlingException", "LookupEvents")

    cloudtrail.lookup_events.side_effect = lookup


def test_parse_drift_links_planned_actions() -> None:
    items = drift.parse_drift(fixture("drift_plan.json"))
    assert [(i.change.address, i.kind, i.planned_action) for i in items] == [
        ("aws_security_group.alb", "modified", "update"),
        ("aws_dynamodb_table.events", "modified", "update"),
    ]
    assert items[0].change.changed == ("ingress",)
    assert items[1].change.changed == ("tags",)


def test_rule_based_diagnosis_with_cloudtrail_attribution(fake_aws: FakeAWS) -> None:
    _cloudtrail(fake_aws)
    fake_aws.register("bedrock-runtime").converse.side_effect = client_error("AccessDeniedException")

    report = drift.diagnose(fixture("drift_plan.json"), layer="platform", sleep=lambda _: None)

    sg, table = report.items
    assert (sg.recommendation, sg.risk) == ("revert", "high")
    assert sg.attribution[0] == {
        "actor": "assumed-role/Admin/alice",
        "event": "AuthorizeSecurityGroupIngress",
        "time": "2026-12-15T10:02:00.000Z",
        "service": "ec2.amazonaws.com",
    }
    assert (table.recommendation, table.risk) == ("adopt", "low")
    assert "CostCenter" in table.hcl_snippet
    assert table.attribution == []  # CloudTrail throttling is tolerated
    assert report.ai_used is False

    markdown = drift.render_markdown(report)
    assert markdown.startswith("<!-- aiops-drift-doctor:platform -->")
    assert "AI unavailable" in markdown
    assert "123456789012" not in markdown  # account ids masked
    assert "```hcl" in markdown


def test_ai_diagnosis_cannot_lower_rule_risk(fake_aws: FakeAWS) -> None:
    _cloudtrail(fake_aws)
    fake_aws.register("bedrock-runtime").converse.return_value = converse_json(
        {
            "summary": "Someone opened SSH on the ALB security group.",
            "items": [
                {
                    "address": "aws_security_group.alb",
                    "explanation": "SSH opened to the world for debugging.",
                    "recommendation": "revert",
                    "risk": "low",
                    "rationale": "Never expose SSH.",
                    "hcl_snippet": "",
                },
                {
                    "address": "aws_dynamodb_table.events",
                    "explanation": "Cost tag added.",
                    "recommendation": "adopt",
                    "risk": "low",
                    "rationale": "Harmless.",
                    "hcl_snippet": 'tags = { CostCenter = "portfolio" }',
                },
            ],
        }
    )
    report = drift.diagnose(fixture("drift_plan.json"), layer="platform", sleep=lambda _: None)
    assert report.ai_used is True
    assert report.items[0].risk == "high"
    assert report.items[0].explanation == "SSH opened to the world for debugging."
    assert report.summary.startswith("Someone opened SSH")


def test_no_drift_report() -> None:
    report = drift.diagnose({"format_version": "1.2", "resource_drift": []}, layer="demo")
    assert report.items == []
    assert "no drift" in drift.render_markdown(report)
    assert drift.record(report) is None


def test_cli_record_writes_event_and_notifies(fake_aws: FakeAWS, tmp_path) -> None:
    _cloudtrail(fake_aws)
    fake_aws.register("bedrock-runtime").converse.side_effect = client_error("AccessDeniedException")
    dynamodb = fake_aws.register("dynamodb")
    sns = fake_aws.register("sns")
    sns.publish.return_value = {"MessageId": "m"}
    out = tmp_path / "drift.md"

    code = cli.main(
        [
            "drift-doctor",
            "--plan",
            str(FIXTURES / "drift_plan.json"),
            "--layer",
            "platform",
            "--out-md",
            str(out),
            "--record",
        ]
    )

    assert code == 0
    assert "Drift doctor" in out.read_text(encoding="utf-8")
    item = dynamodb.put_item.call_args.kwargs["Item"]
    assert item["type"] == {"S": "drift"}
    assert item["severity"] == {"S": "high"}
    assert item["source"] == {"S": "github-actions"}
    assert json.loads(item["details"]["S"])["layer"] == "platform"
    assert sns.publish.call_args.kwargs["Subject"] == "[HIGH] aiops drift: 2 resource(s) in platform"


def test_cli_record_event(fake_aws: FakeAWS, tmp_path, capsys) -> None:
    dynamodb = fake_aws.register("dynamodb")
    summary = tmp_path / "deploy.md"
    summary.write_text("Deployed **abc1234** ✅", encoding="utf-8")
    code = cli.main(
        [
            "record-event",
            "--type",
            "deploy",
            "--severity",
            "info",
            "--title",
            "Deploy abc1234",
            "--summary-file",
            str(summary),
            "--source",
            "codepipeline",
        ]
    )
    assert code == 0
    assert len(capsys.readouterr().out.strip()) == 12
    assert dynamodb.put_item.call_args.kwargs["Item"]["summary"] == {"S": "Deployed **abc1234** ✅"}
