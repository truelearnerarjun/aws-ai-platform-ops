"""Runtime configuration read from environment variables (see docs/CONTRACTS.md).

Settings are re-read on every call to :func:`load` so tests and long-lived
Lambda containers always see the current environment; the cost is negligible.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_REGION = "ap-southeast-2"


@dataclass(frozen=True, slots=True)
class Settings:
    project: str
    region: str
    events_table: str
    sns_topic_arn: str
    model_fast: str
    model_deep: str
    ops_key_param: str
    chaos_key_param: str
    demo_state_param: str
    demo_codebuild_project: str
    pipeline_name: str
    ecs_cluster: str
    ecs_service: str
    alarm_prefix: str
    chat_daily_limit: int
    auto_remediate: bool
    max_desired_count: int
    budget_name: str
    app_log_group: str

    @property
    def alb_name(self) -> str:
        """Name of the demo Application Load Balancer."""
        return f"{self.project}-demo-alb"


def _str(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip())
    except ValueError:
        return default


def load() -> Settings:
    """Build :class:`Settings` from the current environment, applying contract defaults."""
    project = _str("PROJECT", "aiops")
    return Settings(
        project=project,
        region=_str("AWS_REGION", _str("AWS_DEFAULT_REGION", DEFAULT_REGION)),
        events_table=_str("EVENTS_TABLE", f"{project}-events"),
        sns_topic_arn=_str("SNS_TOPIC_ARN", ""),
        model_fast=_str("MODEL_FAST", "au.anthropic.claude-haiku-4-5-20251001-v1:0"),
        model_deep=_str("MODEL_DEEP", "au.anthropic.claude-haiku-4-5-20251001-v1:0"),
        ops_key_param=_str("OPS_KEY_PARAM", f"/{project}/ops-api-key"),
        chaos_key_param=_str("CHAOS_KEY_PARAM", f"/{project}/chaos-key"),
        demo_state_param=_str("DEMO_STATE_PARAM", f"/{project}/demo/state"),
        demo_codebuild_project=_str("DEMO_CODEBUILD_PROJECT", f"{project}-demo"),
        pipeline_name=_str("PIPELINE_NAME", f"{project}-pipeline"),
        ecs_cluster=_str("ECS_CLUSTER", project),
        ecs_service=_str("ECS_SERVICE", f"{project}-app"),
        alarm_prefix=_str("ALARM_PREFIX", f"{project}-demo-"),
        chat_daily_limit=max(0, _int("CHAT_DAILY_LIMIT", 150)),
        # Fail safe: anything other than an explicit "true" disables auto-remediation.
        auto_remediate=os.environ.get("AUTO_REMEDIATE", "false").strip().lower() == "true",
        max_desired_count=max(1, _int("MAX_DESIRED_COUNT", 4)),
        budget_name=_str("BUDGET_NAME", ""),
        app_log_group=_str("APP_LOG_GROUP", f"/{project}/demo/app"),
    )
