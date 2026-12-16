"""Shared test helpers: fake boto3 client registry and canned AWS responses."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from botocore.exceptions import ClientError

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeAWS:
    """Stands in for ``aiops.aws.client``: only explicitly registered services may be used."""

    def __init__(self) -> None:
        self.clients: dict[str, MagicMock] = {}

    def __call__(self, service: str) -> MagicMock:
        if service not in self.clients:
            raise AssertionError(f"unexpected AWS client requested: {service}")
        return self.clients[service]

    def register(self, service: str) -> MagicMock:
        self.clients[service] = MagicMock(name=service)
        return self.clients[service]

    def cache_clear(self) -> None:  # parity with functools.cache
        self.clients.clear()


def client_error(code: str, operation: str = "Operation", message: str = "boom") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, operation)


def converse_text(text: str, *, input_tokens: int = 100, output_tokens: int = 50) -> dict[str, Any]:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": input_tokens, "outputTokens": output_tokens},
    }


def converse_json(payload: dict[str, Any]) -> dict[str, Any]:
    return converse_text(f"Here is my review.\n```json\n{json.dumps(payload)}\n```")


def converse_tool_use(*calls: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    content = [{"text": "Let me check."}] + [
        {"toolUse": {"toolUseId": f"tool-{i}", "name": name, "input": args}} for i, (name, args) in enumerate(calls)
    ]
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": "tool_use",
        "usage": {"inputTokens": 80, "outputTokens": 20},
    }


def lambda_event(
    method: str,
    path: str,
    *,
    body: Any = None,
    headers: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
    base64_body: bool = False,
) -> dict[str, Any]:
    import base64

    raw = "" if body is None else (body if isinstance(body, str) else json.dumps(body))
    if base64_body and raw:
        raw = base64.b64encode(raw.encode()).decode()
    return {
        "version": "2.0",
        "rawPath": path,
        "headers": headers or {},
        "queryStringParameters": query,
        "requestContext": {"http": {"method": method, "path": path}},
        "body": raw,
        "isBase64Encoded": base64_body,
    }


class LambdaContext:
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:aiops-api"
