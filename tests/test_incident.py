from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest

from aiops import incident
from aiops.util import iso, utc_now
from helpers import FakeAWS, client_error, converse_json, fixture

TD = "arn:aws:ecs:us-east-1:123456789012:task-definition/aiops-app:{}"


def analysis(**overrides: Any) -> dict[str, Any]:
    base = {
        "root_cause": "CPU saturation",
        "confidence": 0.9,
        "severity": "high",
        "evidence": [],
        "recommended_action": "scale_out",
        "action_params": {"desired_count": 10},
        "summary_markdown": "x",
        "auto_remediate_allowed": True,
    }
    return {**base, **overrides}


def ecs_with(fake_aws: FakeAWS, desired: int = 2, revision: int = 7) -> MagicMock:
    ecs = fake_aws.register("ecs")
    ecs.describe_services.return_value = {
        "services": [
            {
                "status": "ACTIVE",
                "desiredCount": desired,
                "runningCount": desired,
                "pendingCount": 0,
                "taskDefinition": TD.format(revision),
                "deployments": [],
                "events": [],
            }
        ]
    }
    return ecs


def no_recent_remediation(fake_aws: FakeAWS) -> MagicMock:
    dynamodb = fake_aws.register("dynamodb")
    dynamodb.query.return_value = {"Items": []}
    return dynamodb


def test_scale_out_is_capped_at_max_desired_count(fake_aws: FakeAWS) -> None:
    ecs = ecs_with(fake_aws, desired=2)
    no_recent_remediation(fake_aws)
    result = incident.remediate({"analysis": analysis()})

    assert result["remediation"]["status"] == "done"
    ecs.update_service.assert_called_once_with(cluster="aiops", service="aiops-app", desiredCount=4)


def test_scale_out_skips_when_already_at_cap(fake_aws: FakeAWS) -> None:
    ecs = ecs_with(fake_aws, desired=4)
    no_recent_remediation(fake_aws)
    assert incident.remediate({"analysis": analysis()})["remediation"]["status"] == "skipped"
    ecs.update_service.assert_not_called()


def test_refuses_low_confidence(fake_aws: FakeAWS) -> None:
    result = incident.remediate({"analysis": analysis(confidence=0.69)})
    assert result["remediation"]["status"] == "skipped"
    assert "below 0.7" in result["remediation"]["detail"]


def test_refuses_when_auto_remediate_disabled(fake_aws: FakeAWS, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_REMEDIATE", "TRUE-ish")
    result = incident.remediate({"analysis": analysis(auto_remediate_allowed=True)})
    assert result["remediation"] == {
        "action": "scale_out",
        "status": "skipped",
        "detail": "AUTO_REMEDIATE is not enabled",
    }


def test_refuses_unlisted_action_and_ignores_target_overrides(fake_aws: FakeAWS) -> None:
    result = incident.remediate({"analysis": analysis(recommended_action="delete_cluster")})
    assert result["remediation"]["status"] == "skipped"
    assert "not allow-listed" in result["remediation"]["detail"]


def test_cooldown_blocks_second_remediation(fake_aws: FakeAWS) -> None:
    ecs = ecs_with(fake_aws)
    dynamodb = fake_aws.register("dynamodb")
    recent = iso(utc_now() - timedelta(minutes=3))
    dynamodb.query.return_value = {
        "Items": [
            {
                "event_id": {"S": "r1"},
                "type": {"S": "remediation"},
                "created_at": {"S": recent},
                "details": {"S": json.dumps({"status": "done"})},
            }
        ]
    }
    result = incident.remediate({"analysis": analysis()})
    assert result["remediation"]["status"] == "skipped"
    assert "10 minutes" in result["remediation"]["detail"]
    ecs.update_service.assert_not_called()


def test_concurrent_remediation_loses_the_atomic_lock(fake_aws: FakeAWS) -> None:
    ecs = ecs_with(fake_aws, desired=1)
    dynamodb = no_recent_remediation(fake_aws)
    dynamodb.update_item.side_effect = [{}, client_error("ConditionalCheckFailedException")]

    first = incident.remediate({"analysis": analysis(recommended_action="force_new_deployment")})
    second = incident.remediate({"analysis": analysis(recommended_action="force_new_deployment")})

    assert first["remediation"]["status"] == "done"
    assert second["remediation"] == {
        "action": "force_new_deployment",
        "status": "skipped",
        "detail": "another remediation ran in the last 10 minutes",
    }
    ecs.update_service.assert_called_once()
    lock = dynamodb.update_item.call_args.kwargs
    assert lock["Key"] == {"pk": {"S": "LOCK"}, "sk": {"S": "remediation"}}
    assert lock["ConditionExpression"] == "attribute_not_exists(locked_until) OR locked_until < :now"


def test_rollback_targets_previous_active_revision_of_same_family(fake_aws: FakeAWS) -> None:
    ecs = ecs_with(fake_aws, revision=7)
    no_recent_remediation(fake_aws)
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {
            "taskDefinitionArns": [
                TD.format(7),
                "arn:aws:ecs:us-east-1:123456789012:task-definition/aiops-app-canary:9",
                TD.format(5),
                TD.format(3),
            ]
        }
    ]
    ecs.get_paginator.return_value = paginator

    result = incident.remediate({"analysis": analysis(recommended_action="rollback", action_params={})})

    assert result["remediation"]["status"] == "done"
    ecs.update_service.assert_called_once_with(cluster="aiops", service="aiops-app", taskDefinition=TD.format(5))
    paginator.paginate.assert_called_once_with(familyPrefix="aiops-app", status="ACTIVE", sort="DESC")


def test_rollback_skips_without_previous_revision(fake_aws: FakeAWS) -> None:
    ecs = ecs_with(fake_aws, revision=1)
    no_recent_remediation(fake_aws)
    ecs.get_paginator.return_value.paginate.return_value = [{"taskDefinitionArns": [TD.format(1)]}]
    result = incident.remediate({"analysis": analysis(recommended_action="rollback")})
    assert result["remediation"]["status"] == "skipped"


def test_remediation_failure_is_reported_not_raised(fake_aws: FakeAWS) -> None:
    ecs = ecs_with(fake_aws)
    no_recent_remediation(fake_aws)
    ecs.update_service.side_effect = client_error("AccessDeniedException")
    result = incident.remediate({"analysis": analysis(recommended_action="force_new_deployment")})
    assert result["remediation"]["status"] == "failed"


def _context(metric_signals: dict[str, Any], minutes_since_deploy: float | None) -> dict[str, Any]:
    return {
        "service": {"desired": 2},
        "signals": {"minutes_since_last_deployment": minutes_since_deploy, "deployment_count": 1, **metric_signals},
    }


@pytest.mark.parametrize(
    ("metric", "signals", "since_deploy", "expected"),
    [
        ("AWS/ApplicationELB/HTTPCode_Target_5XX_Count", {}, 8.0, "rollback"),
        ("AWS/ApplicationELB/HTTPCode_Target_5XX_Count", {}, 300.0, "force_new_deployment"),
        ("AWS/ECS/CPUUtilization", {}, None, "scale_out"),
        ("AWS/ApplicationELB/UnHealthyHostCount", {}, None, "force_new_deployment"),
        ("AWS/ApplicationELB/RequestCount", {}, None, "none"),
    ],
)
def test_ai_unavailable_fallback_rules(
    fake_aws: FakeAWS, metric: str, signals: dict, since_deploy: Any, expected: str
) -> None:
    fake_aws.register("bedrock-runtime").converse.side_effect = client_error("AccessDeniedException")
    state = {
        "incident_id": "inc-1",
        "alarm": {"name": "aiops-demo-x", "metric": metric, "reason": "r"},
        "context": _context(signals, since_deploy),
    }
    result = incident.analyze(state)["analysis"]

    assert result["recommended_action"] == expected
    assert result["confidence"] == 0.6
    assert result["auto_remediate_allowed"] is False
    assert "AI unavailable" in result["summary_markdown"]
    if expected == "scale_out":
        assert result["action_params"] == {"desired_count": 3}


def test_analyze_normalises_ai_output_and_computes_permission(fake_aws: FakeAWS) -> None:
    fake_aws.register("bedrock-runtime").converse.return_value = converse_json(
        {
            "root_cause": "Bad deploy of revision 8",
            "confidence": 1.7,
            "severity": "catastrophic",
            "evidence": ["5xx jumped to 42/min two minutes after deployment"],
            "recommended_action": "rollback",
            "action_params": {},
            "summary_markdown": "## Incident",
            "auto_remediate_allowed": False,
        }
    )
    state = {"alarm": {"name": "a", "metric": "m"}, "context": {}}
    result = incident.analyze(state)["analysis"]
    assert result["confidence"] == 1.0
    assert result["severity"] == "high"
    assert result["auto_remediate_allowed"] is True  # computed in code, not taken from the model


def test_collect_builds_contract_state(fake_aws: FakeAWS) -> None:
    ecs = ecs_with(fake_aws)
    ecs.describe_services.return_value["services"][0]["deployments"] = [
        {
            "status": "PRIMARY",
            "rolloutState": "COMPLETED",
            "createdAt": utc_now() - timedelta(minutes=5),
            "taskDefinition": TD.format(7),
        }
    ]
    fake_aws.register("elbv2").describe_load_balancers.side_effect = client_error("LoadBalancerNotFound")
    fake_aws.register("cloudwatch").get_metric_data.return_value = {
        "MetricDataResults": [{"Id": "ecs_cpu", "Values": [91.0, 88.5]}]
    }
    logs = fake_aws.register("logs")
    logs.start_query.return_value = {"queryId": "q1"}
    logs.get_query_results.return_value = {
        "status": "Complete",
        "results": [
            [
                {"field": "@timestamp", "value": "t"},
                {"field": "@message", "value": "ERROR boom"},
                {"field": "@ptr", "value": "x"},
            ]
        ],
    }
    fake_aws.register("dynamodb").query.return_value = {"Items": []}
    fake_aws.register("ssm").get_parameter.side_effect = client_error("ParameterNotFound")

    state = incident.collect(fixture("alarm_event.json"))

    assert state["incident_id"].startswith("inc-")
    assert state["alarm"] == {
        "name": "aiops-demo-alb-5xx",
        "reason": fixture("alarm_event.json")["detail"]["state"]["reason"],
        "metric": "AWS/ApplicationELB/HTTPCode_Target_5XX_Count",
        "state": "ALARM",
        "time": "2026-12-16T14:05:00.123+0000",
    }
    context = state["context"]
    assert context["logs"]["rows"] == [{"@timestamp": "t", "@message": "ERROR boom"}]
    assert context["signals"]["ecs_cpu_max"] == 91.0
    assert 4 <= context["signals"]["minutes_since_last_deployment"] <= 6
    assert context["demo"]["up"] is False
    json.dumps(state)  # Step Functions state must be JSON-serialisable


def test_record_writes_incident_and_remediation_events(fake_aws: FakeAWS) -> None:
    dynamodb = fake_aws.register("dynamodb")
    sns = fake_aws.register("sns")
    sns.publish.return_value = {"MessageId": "m-1"}
    state = {
        "incident_id": "inc-9",
        "alarm": {"name": "aiops-demo-cpu", "metric": "AWS/ECS/CPUUtilization"},
        "analysis": analysis(summary_markdown="🔥 CPU pegged"),
        "remediation": {"action": "scale_out", "status": "done", "detail": "desired 2 -> 3"},
    }

    result = incident.record(state)

    assert result["incident_id"] == "inc-9"
    assert len(result["event_ids"]) == 2
    types = [c.kwargs["Item"]["type"]["S"] for c in dynamodb.put_item.call_args_list]
    assert types == ["incident", "remediation"]
    subject = sns.publish.call_args.kwargs["Subject"]
    assert subject.isascii() and len(subject) < 100 and "\n" not in subject
