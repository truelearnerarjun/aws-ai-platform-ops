from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from aiops import __version__, api
from helpers import FakeAWS, LambdaContext, client_error, converse_text, converse_tool_use, lambda_event

KEY = "s3cr3t-ops-key"
AUTH = {"X-Ops-Key": KEY}


def call(event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    response = api.handler(event, LambdaContext())
    assert response["headers"]["content-type"].startswith("application/json")
    return response["statusCode"], json.loads(response["body"])


def ssm_with(fake_aws: FakeAWS, demo_state: dict[str, Any] | None = None) -> MagicMock:
    ssm = fake_aws.register("ssm")
    values = {
        "/aiops/ops-api-key": KEY,
        "/aiops/chaos-key": "chaos-key",
        "/aiops/demo/state": json.dumps(demo_state or {"up": False, "url": None, "expires_at": None}),
    }
    ssm.get_parameter.side_effect = lambda Name, **_: {"Parameter": {"Value": values[Name]}}
    return ssm


def test_health_is_public() -> None:
    assert call(lambda_event("GET", "/api/health")) == (200, {"ok": True, "version": __version__})


def test_unknown_route_is_404() -> None:
    status, body = call(lambda_event("GET", "/api/nope"))
    assert status == 404
    assert "error" in body


@pytest.mark.parametrize("path", ["/api/chat", "/api/chaos", "/api/demo", "/api/auth/check"])
def test_protected_routes_require_key(fake_aws: FakeAWS, path: str) -> None:
    status, body = call(lambda_event("POST", path, body={}))
    assert (status, body) == (401, {"error": "missing x-ops-key header"})


def test_wrong_key_is_rejected_and_key_is_cached(fake_aws: FakeAWS) -> None:
    ssm = ssm_with(fake_aws)
    assert call(lambda_event("POST", "/api/auth/check", headers={"x-ops-key": "wrong"}))[0] == 401
    assert call(lambda_event("POST", "/api/auth/check", headers={"x-ops-key": "wrongé"}))[0] == 401  # non-ASCII
    assert call(lambda_event("POST", "/api/auth/check", headers=AUTH)) == (200, {"ok": True})
    ssm.get_parameter.assert_called_once_with(Name="/aiops/ops-api-key", WithDecryption=True)


def test_status_degrades_to_nulls(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws, {"up": True, "url": "http://demo", "expires_at": "2026-12-16T18:00:00Z"})
    fake_aws.register("ecs").describe_services.return_value = {
        "services": [
            {
                "status": "ACTIVE",
                "desiredCount": 2,
                "runningCount": 2,
                "pendingCount": 0,
                "taskDefinition": "arn:aws:ecs:us-east-1:1:task-definition/aiops-app:7",
                "deployments": [{"status": "PRIMARY", "rolloutState": "COMPLETED", "taskDefinition": "td:7"}],
            }
        ]
    }
    fake_aws.register("codepipeline").list_pipeline_executions.side_effect = client_error("AccessDeniedException")
    fake_aws.register("budgets").describe_budget.side_effect = RuntimeError("no budgets")

    status, body = call(lambda_event("GET", "/api/status"))

    assert status == 200
    assert body["demo"]["service"]["running"] == 2
    assert body["demo"]["service"]["deployments"][0]["rollout_state"] == "COMPLETED"
    assert body["pipeline"] is None
    assert body["budget"] is None
    haiku = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert body["models"] == {"fast": haiku, "deep": haiku}
    assert body["auto_remediate"] is True


def test_events_validation_and_listing(fake_aws: FakeAWS) -> None:
    assert call(lambda_event("GET", "/api/events", query={"limit": "abc"}))[0] == 400
    assert call(lambda_event("GET", "/api/events", query={"type": "party"}))[0] == 400
    dynamodb = fake_aws.register("dynamodb")
    dynamodb.query.return_value = {"Items": []}
    assert call(lambda_event("GET", "/api/events", query={"limit": "500", "type": "incident"})) == (200, {"events": []})


def test_chat_returns_429_when_daily_cap_reached(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws)
    fake_aws.register("dynamodb").update_item.side_effect = client_error("ConditionalCheckFailedException")
    status, body = call(
        lambda_event("POST", "/api/chat", headers=AUTH, body={"messages": [{"role": "user", "content": "hi"}]})
    )
    assert status == 429
    assert "limit" in body["error"]


def test_chat_rejects_malformed_messages(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws)
    for messages in (
        [],
        [{"role": "system", "content": "x"}],
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}],
    ):
        assert call(lambda_event("POST", "/api/chat", headers=AUTH, body={"messages": messages}))[0] == 400


def test_chat_runs_tool_loop(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws, {"up": False, "url": None})
    fake_aws.register("dynamodb").update_item.return_value = {"Attributes": {"count": {"N": "3"}}}
    runtime = fake_aws.register("bedrock-runtime")
    runtime.converse.side_effect = [
        converse_tool_use(("get_demo_state", {}), ("not_a_tool", {})),
        converse_text("The demo is **down**.", input_tokens=200, output_tokens=30),
    ]

    status, body = call(
        lambda_event(
            "POST",
            "/api/chat",
            headers=AUTH,
            base64_body=True,
            body={
                "messages": [
                    {"role": "assistant", "content": "Hi! Ask me anything."},
                    {"role": "user", "content": "Status?"},
                ]
            },
        )
    )

    assert status == 200
    assert body["reply"] == "The demo is **down**."
    assert body["tool_calls"] == [{"name": "get_demo_state", "input": {}}, {"name": "not_a_tool", "input": {}}]
    assert body["usage"] == {"input_tokens": 280, "output_tokens": 50}
    assert body["remaining_today"] == 147

    second = runtime.converse.call_args_list[1].kwargs
    assert second["modelId"] == "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert second["inferenceConfig"] == {"maxTokens": 1024}
    assert {t["toolSpec"]["name"] for t in second["toolConfig"]["tools"]} == {
        "get_service_status",
        "get_metrics",
        "query_logs",
        "list_events",
        "get_demo_state",
        "get_pipeline_status",
        "get_budget",
    }
    results = second["messages"][-1]["content"]
    assert results[0]["toolResult"]["status"] == "success"
    assert results[0]["toolResult"]["content"][0]["json"]["result"]["up"] is False
    assert results[1]["toolResult"]["status"] == "error"
    assert second["messages"][0]["role"] == "user"  # leading assistant greeting dropped


def test_chat_stops_after_six_tool_rounds(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws)
    fake_aws.register("dynamodb").update_item.return_value = {"Attributes": {"count": {"N": "1"}}}
    runtime = fake_aws.register("bedrock-runtime")
    runtime.converse.side_effect = [converse_tool_use(("get_demo_state", {}))] * 7

    status, body = call(
        lambda_event("POST", "/api/chat", headers=AUTH, body={"messages": [{"role": "user", "content": "loop"}]})
    )
    assert status == 200
    assert runtime.converse.call_count == 7
    assert len(body["tool_calls"]) == 6
    assert "Let me check." in body["reply"]


def test_chat_reports_output_limit(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws)
    fake_aws.register("dynamodb").update_item.return_value = {"Attributes": {"count": {"N": "1"}}}
    truncated = converse_text("Partial answer")
    truncated["stopReason"] = "max_tokens"
    fake_aws.register("bedrock-runtime").converse.return_value = truncated

    status, body = call(
        lambda_event("POST", "/api/chat", headers=AUTH, body={"messages": [{"role": "user", "content": "x"}]})
    )
    assert status == 200
    assert body["reply"].startswith("Partial answer")
    assert "1024-token output limit" in body["reply"]


def test_chat_degrades_when_ai_unavailable(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws)
    dynamodb = fake_aws.register("dynamodb")
    dynamodb.update_item.return_value = {"Attributes": {"count": {"N": "1"}}}
    dynamodb.query.return_value = {"Items": []}
    fake_aws.register("bedrock-runtime").converse.side_effect = client_error("AccessDeniedException")

    status, body = call(
        lambda_event("POST", "/api/chat", headers=AUTH, body={"messages": [{"role": "user", "content": "hi"}]})
    )
    assert status == 200
    assert "AI unavailable" in body["reply"]
    assert "Demo environment: **down**" in body["reply"]


def test_demo_starts_codebuild_with_clamped_hours(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws)
    codebuild = fake_aws.register("codebuild")
    codebuild.start_build.return_value = {"build": {"id": "aiops-demo:42"}}
    fake_aws.register("dynamodb")

    assert call(lambda_event("POST", "/api/demo", headers=AUTH, body={"action": "up", "hours": 12})) == (
        200,
        {"ok": True, "build_id": "aiops-demo:42"},
    )
    overrides = codebuild.start_build.call_args.kwargs["environmentVariablesOverride"]
    assert {o["name"]: o["value"] for o in overrides} == {"ACTION": "up", "HOURS": "4"}
    assert call(lambda_event("POST", "/api/demo", headers=AUTH, body={"action": "explode"}))[0] == 400


def test_chaos_requires_running_demo(fake_aws: FakeAWS) -> None:
    ssm_with(fake_aws, {"up": False, "url": None})
    status, body = call(lambda_event("POST", "/api/chaos", headers=AUTH, body={"mode": "errors"}))
    assert (status, body) == (400, {"error": "demo environment is not running"})
    assert call(lambda_event("POST", "/api/chaos", headers=AUTH, body={"mode": "meteor"}))[0] == 400


def test_chaos_proxies_to_demo_app(fake_aws: FakeAWS, monkeypatch: pytest.MonkeyPatch) -> None:
    ssm_with(fake_aws, {"up": True, "url": "http://aiops-demo-alb-1.us-east-1.elb.amazonaws.com"})
    fake_aws.register("dynamodb")
    sent: dict[str, Any] = {}

    class FakeResponse:
        status = 202

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    def fake_urlopen(request: Any, timeout: float) -> FakeResponse:
        sent.update(url=request.full_url, headers=dict(request.header_items()), body=json.loads(request.data))
        return FakeResponse()

    monkeypatch.setattr(api.urllib.request, "urlopen", fake_urlopen)
    status, body = call(
        lambda_event("POST", "/api/chaos", headers=AUTH, body={"mode": "latency", "duration_seconds": 9999})
    )

    assert status == 200 and body["ok"] is True
    assert sent["url"] == "http://aiops-demo-alb-1.us-east-1.elb.amazonaws.com/chaos/latency"
    assert sent["headers"]["X-chaos-key"] == "chaos-key"
    assert sent["body"] == {"duration_seconds": 600}
