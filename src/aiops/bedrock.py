"""Thin wrapper around the Bedrock Runtime **Converse** API.

Design rules:

* Callers never see botocore exceptions. Anything that means "the model cannot
  be used right now" (no credentials, model access not granted, throttled after
  retries, network failure, unparseable output) raises :class:`AIUnavailable`
  so the caller can fall back to deterministic logic.
* Only parameters accepted by current Claude models are sent: ``maxTokens``.
  Sampling parameters are left at their defaults and ``toolChoice`` stays
  ``auto`` (forced tool choice is rejected by newer models).
* The assistant message is returned verbatim so tool-use loops can append it
  unchanged (it may contain reasoning blocks that must round-trip).
"""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from aiops import aws
from aiops.log import get_logger, kv

log = get_logger(__name__)

_RETRYABLE = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "ModelNotReadyException",
        "InternalServerException",
        "ModelTimeoutException",
    }
)
_FENCED_JSON = re.compile(r"```(?:json)?[ \t]*\n(.*?)\n?```", re.DOTALL | re.IGNORECASE)


# Ceiling for structured (JSON) answers. Current Claude models think adaptively and thinking
# tokens count against maxTokens, so the cap must leave room for reasoning plus the JSON.
DEEP_MAX_TOKENS = 8000


class AIUnavailable(RuntimeError):
    """Bedrock could not produce a usable answer; callers should degrade gracefully."""


@dataclass(frozen=True, slots=True)
class Reply:
    """One Converse response."""

    text: str
    message: dict[str, Any]
    stop_reason: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)

    @property
    def tool_uses(self) -> list[dict[str, Any]]:
        return [block["toolUse"] for block in self.message.get("content", []) if "toolUse" in block]


def user_text(text: str) -> dict[str, Any]:
    """Build a Converse user message containing a single text block."""
    return {"role": "user", "content": [{"text": text}]}


def converse(
    model: str,
    system: str,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    max_tokens: int = 1024,
    attempts: int = 4,
    sleep: Callable[[float], None] = time.sleep,
) -> Reply:
    """Call Converse with exponential backoff on throttling.

    Raises :class:`AIUnavailable` for every failure mode.
    """
    request: dict[str, Any] = {
        "modelId": model,
        "system": [{"text": system}],
        "messages": messages,
        "inferenceConfig": {"maxTokens": max_tokens},
    }
    if tools:
        request["toolConfig"] = {"tools": tools}

    for attempt in range(1, attempts + 1):
        try:
            # Client creation is inside the try: a missing profile or region fails here.
            response = aws.client("bedrock-runtime").converse(**request)
            return _to_reply(model, response)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "ClientError")
            if code in _RETRYABLE and attempt < attempts:
                delay = min(8.0, 0.5 * 2 ** (attempt - 1)) + random.uniform(0, 0.25)
                log.warning("bedrock.retry", extra=kv(model=model, code=code, attempt=attempt, delay=delay))
                sleep(delay)
                continue
            log.warning("bedrock.unavailable", extra=kv(model=model, code=code))
            raise AIUnavailable(f"{code}: {exc.response.get('Error', {}).get('Message', '')}".strip()) from exc
        except BotoCoreError as exc:
            # NoCredentialsError, ProfileNotFound, NoRegionError, EndpointConnectionError, timeouts...
            log.warning("bedrock.unavailable", extra=kv(model=model, error=type(exc).__name__))
            raise AIUnavailable(f"{type(exc).__name__}: {exc}") from exc
    raise AIUnavailable("Bedrock retries exhausted")  # pragma: no cover - loop always returns or raises


def _to_reply(model: str, response: dict[str, Any]) -> Reply:
    message = response.get("output", {}).get("message") or {"role": "assistant", "content": []}
    text = "".join(block["text"] for block in message.get("content", []) if "text" in block).strip()
    usage = response.get("usage", {})
    reply = Reply(
        text=text,
        message=message,
        stop_reason=response.get("stopReason", "end_turn"),
        model=model,
        usage={
            "input_tokens": int(usage.get("inputTokens", 0)),
            "output_tokens": int(usage.get("outputTokens", 0)),
        },
    )
    log.info("bedrock.converse", extra=kv(model=model, stop_reason=reply.stop_reason, **reply.usage))
    return reply


def extract_json(text: str) -> dict[str, Any] | None:
    """Return the first JSON object in ``text``.

    Prefers a fenced ```json block, then falls back to scanning for the first
    decodable ``{...}``. Returns ``None`` when nothing parses.
    """
    for candidate in _FENCED_JSON.findall(text):
        try:
            value = json.loads(candidate.strip())
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value

    decoder = json.JSONDecoder()
    for start in (i for i, char in enumerate(text) if char == "{"):
        try:
            value, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def ask_json(
    model: str,
    system: str,
    prompt: str,
    *,
    max_tokens: int = DEEP_MAX_TOKENS,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, Any], Reply]:
    """Single-turn request whose answer must contain a JSON object.

    Raises :class:`AIUnavailable` if the model fails or returns no parseable JSON.
    """
    reply = converse(model, system, [user_text(prompt)], max_tokens=max_tokens, sleep=sleep)
    data = extract_json(reply.text)
    if data is None:
        if reply.stop_reason == "max_tokens":
            raise AIUnavailable(f"answer truncated at the {max_tokens}-token output limit before the JSON was complete")
        raise AIUnavailable(f"model returned no parseable JSON (stop_reason={reply.stop_reason})")
    return data, reply
