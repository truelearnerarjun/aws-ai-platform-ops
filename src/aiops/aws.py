"""Single factory for boto3 clients.

Clients are created lazily (never at import time) and cached per container so
warm Lambda invocations reuse connections. Tests replace :func:`client`.
"""

from __future__ import annotations

import functools
from typing import Any

import boto3
from botocore.config import Config

from aiops import config

_DEFAULT = Config(
    retries={"mode": "standard", "max_attempts": 3},
    connect_timeout=5,
    read_timeout=30,
    user_agent_extra="aiops/1.0",
)
# Bedrock: generous read timeout and no SDK retries - aiops.bedrock owns backoff.
_BEDROCK = Config(
    retries={"mode": "standard", "max_attempts": 1},
    connect_timeout=5,
    read_timeout=180,
    user_agent_extra="aiops/1.0",
)


@functools.cache
def client(service: str) -> Any:
    """Return a cached boto3 client for ``service`` in the configured region."""
    cfg = _BEDROCK if service == "bedrock-runtime" else _DEFAULT
    return boto3.client(service, region_name=config.load().region, config=cfg)


def reset() -> None:
    """Drop cached clients (used by tests)."""
    client.cache_clear()
