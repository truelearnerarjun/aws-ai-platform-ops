"""Test isolation: no real credentials, no network, a fake boto3 client registry for every test."""

from __future__ import annotations

import pytest

from aiops import api, aws
from helpers import FakeAWS

_CONTRACT_ENV = {
    "PROJECT": "aiops",
    "EVENTS_TABLE": "aiops-events",
    "SNS_TOPIC_ARN": "arn:aws:sns:us-east-1:123456789012:aiops-alerts",
    "MODEL_FAST": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    "MODEL_DEEP": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    "OPS_KEY_PARAM": "/aiops/ops-api-key",
    "CHAOS_KEY_PARAM": "/aiops/chaos-key",
    "DEMO_STATE_PARAM": "/aiops/demo/state",
    "DEMO_CODEBUILD_PROJECT": "aiops-demo",
    "PIPELINE_NAME": "aiops-pipeline",
    "ECS_CLUSTER": "aiops",
    "ECS_SERVICE": "aiops-app",
    "ALARM_PREFIX": "aiops-demo-",
    "CHAT_DAILY_LIMIT": "150",
    "AUTO_REMEDIATE": "true",
    "MAX_DESIRED_COUNT": "4",
    "BUDGET_NAME": "aiops-monthly",
    "APP_LOG_GROUP": "/aiops/demo/app",
}


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    for name in (
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
        "AWS_SESSION_TOKEN",
        "AWS_ROLE_ARN",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    for name, value in _CONTRACT_ENV.items():
        monkeypatch.setenv(name, value)


@pytest.fixture(autouse=True)
def fake_aws(monkeypatch: pytest.MonkeyPatch) -> FakeAWS:
    fake = FakeAWS()
    monkeypatch.setattr(aws, "client", fake)
    api.reset_caches()
    yield fake
    api.reset_caches()
