from __future__ import annotations

import pytest
from botocore.exceptions import NoCredentialsError, ProfileNotFound

from aiops import aws, bedrock
from helpers import FakeAWS, client_error, converse_text


def test_extract_json_prefers_fenced_block() -> None:
    text = 'Thinking {"not": "this"}\n```json\n{"risk_level": "high", "n": 2}\n```\ntrailing'
    assert bedrock.extract_json(text) == {"risk_level": "high", "n": 2}


def test_extract_json_falls_back_to_first_object_and_skips_garbage() -> None:
    text = 'Answer: {broken json} then {"ok": true, "nested": {"a": [1, 2]}} done'
    assert bedrock.extract_json(text) == {"ok": True, "nested": {"a": [1, 2]}}


def test_extract_json_returns_none_without_object() -> None:
    assert bedrock.extract_json("no json here [1, 2]") is None


def test_converse_retries_throttling_then_succeeds(fake_aws: FakeAWS) -> None:
    runtime = fake_aws.register("bedrock-runtime")
    runtime.converse.side_effect = [client_error("ThrottlingException"), converse_text("hello")]
    delays: list[float] = []

    reply = bedrock.converse("model", "system", [bedrock.user_text("hi")], sleep=delays.append)

    assert reply.text == "hello"
    assert reply.usage == {"input_tokens": 100, "output_tokens": 50}
    assert len(delays) == 1
    request = runtime.converse.call_args.kwargs
    assert request["inferenceConfig"] == {"maxTokens": 1024}
    assert request["system"] == [{"text": "system"}]
    assert "toolConfig" not in request


def test_converse_gives_up_after_repeated_throttling(fake_aws: FakeAWS) -> None:
    fake_aws.register("bedrock-runtime").converse.side_effect = client_error("ThrottlingException")
    delays: list[float] = []
    with pytest.raises(bedrock.AIUnavailable, match="ThrottlingException"):
        bedrock.converse("model", "system", [bedrock.user_text("hi")], attempts=3, sleep=delays.append)
    assert len(delays) == 2


@pytest.mark.parametrize("code", ["AccessDeniedException", "ValidationException", "ResourceNotFoundException"])
def test_converse_maps_access_errors_to_ai_unavailable(fake_aws: FakeAWS, code: str) -> None:
    fake_aws.register("bedrock-runtime").converse.side_effect = client_error(code)
    with pytest.raises(bedrock.AIUnavailable, match=code):
        bedrock.converse("model", "system", [bedrock.user_text("hi")], sleep=lambda _: None)


def test_converse_maps_missing_credentials(fake_aws: FakeAWS) -> None:
    fake_aws.register("bedrock-runtime").converse.side_effect = NoCredentialsError()
    with pytest.raises(bedrock.AIUnavailable, match="NoCredentialsError"):
        bedrock.converse("model", "system", [bedrock.user_text("hi")])


def test_client_creation_failure_is_ai_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_service: str) -> None:
        raise ProfileNotFound(profile="does-not-exist")

    monkeypatch.setattr(aws, "client", broken)
    with pytest.raises(bedrock.AIUnavailable, match="ProfileNotFound"):
        bedrock.converse("model", "system", [bedrock.user_text("hi")])


def test_ask_json_explains_truncation(fake_aws: FakeAWS) -> None:
    truncated = converse_text('```json\n{"risk_level": "hi')
    truncated["stopReason"] = "max_tokens"
    runtime = fake_aws.register("bedrock-runtime")
    runtime.converse.return_value = truncated
    with pytest.raises(bedrock.AIUnavailable, match="8000-token output limit"):
        bedrock.ask_json("model", "system", "prompt")
    assert runtime.converse.call_args.kwargs["inferenceConfig"] == {"maxTokens": 8000}


def test_ask_json_raises_when_model_returns_prose(fake_aws: FakeAWS) -> None:
    fake_aws.register("bedrock-runtime").converse.return_value = converse_text("I cannot comply.")
    with pytest.raises(bedrock.AIUnavailable, match="no parseable JSON"):
        bedrock.ask_json("model", "system", "prompt")
