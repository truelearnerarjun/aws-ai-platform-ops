"""ChatOps agent: Claude with read-only platform tools via Bedrock Converse tool use."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from aiops import bedrock, config, events, prompts, telemetry
from aiops.log import get_logger, kv
from aiops.util import dumps, iso, to_jsonable, truncate

log = get_logger(__name__)

MAX_TOOL_ROUNDS = 6
MAX_OUTPUT_TOKENS = 1024
MAX_MESSAGES = 20
MAX_MESSAGE_CHARS = 4000
_MAX_TOOL_RESULT_CHARS = 12_000


class InvalidMessages(ValueError):
    """The chat payload is malformed."""


def _spec(name: str, description: str, properties: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "toolSpec": {
            "name": name,
            "description": description,
            "inputSchema": {"json": {"type": "object", "properties": properties or {}, "additionalProperties": False}},
        }
    }


_MINUTES = {"type": "integer", "minimum": 5, "maximum": 1440, "description": "Look-back window in minutes."}

TOOLS: list[dict[str, Any]] = [
    _spec(
        "get_service_status",
        "ECS service status for the demo app: desired/running/pending task counts, current task definition, "
        "deployments with rollout state, and the latest ECS service events. "
        "Returns null if the service does not exist.",
    ),
    _spec(
        "get_metrics",
        "CloudWatch metrics for the last N minutes: ALB request count, target and ELB 5xx counts, p90 target "
        "response time (seconds), healthy/unhealthy host counts, and ECS service CPU and memory utilisation (%). "
        "Each metric has latest, min, max, avg, total (for counts) and recent datapoints newest first.",
        {"minutes": _MINUTES},
    ),
    _spec(
        "query_logs",
        "Run a CloudWatch Logs Insights query against the demo app's JSON logs. Without a query it returns the "
        "most recent log lines; set errors_only to get error, exception and 5xx lines.",
        {
            "query": {
                "type": "string",
                "description": "Optional Logs Insights query, e.g. "
                "'fields @timestamp, @message | filter level = \"ERROR\"'.",
            },
            "errors_only": {
                "type": "boolean",
                "description": "Return only error-like lines (ignored if query is set).",
            },
            "minutes": _MINUTES,
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        },
    ),
    _spec(
        "list_events",
        "Recent platform events newest first: plan reviews, drift reports, incidents, remediations, deploys and "
        "demo/chaos actions, with summaries and details.",
        {
            "type": {"type": "string", "enum": list(events.EVENT_TYPES)},
            "limit": {"type": "integer", "minimum": 1, "maximum": 25},
        },
    ),
    _spec(
        "get_demo_state",
        "Whether the ephemeral demo environment is up, its URL, image tag and when it auto-expires.",
    ),
    _spec(
        "get_pipeline_status",
        "CodePipeline status: stage states and the most recent executions with status, start time and commit.",
    ),
    _spec("get_budget", "AWS monthly budget: limit, actual spend and forecast in USD."),
]


@dataclass
class ChatResult:
    reply: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})


def _int_arg(args: dict[str, Any], key: str, default: int) -> int:
    try:
        return int(args.get(key, default))
    except (TypeError, ValueError):
        return default


def _executors(account_id: str | None) -> dict[str, Callable[[dict[str, Any]], Any]]:
    return {
        "get_service_status": lambda _: telemetry.service_status(include_events=True),
        "get_metrics": lambda a: telemetry.metrics(_int_arg(a, "minutes", 30)),
        "query_logs": lambda a: telemetry.query_logs(
            a.get("query") or (telemetry.ERROR_LOG_QUERY if a.get("errors_only") else None),
            minutes=_int_arg(a, "minutes", 30),
            limit=_int_arg(a, "limit", 30),
        ),
        "list_events": lambda a: events.list_events(
            limit=max(1, min(_int_arg(a, "limit", 10), 25)),
            type=a.get("type") if a.get("type") in events.EVENT_TYPES else None,
        ),
        "get_demo_state": lambda _: telemetry.demo_state(),
        "get_pipeline_status": lambda _: telemetry.pipeline_status(detailed=True),
        "get_budget": lambda _: telemetry.budget(account_id),
    }


def to_converse_messages(raw: Any) -> list[dict[str, Any]]:
    """Validate browser messages and convert them to Converse format.

    Leading assistant messages (e.g. a UI greeting) are dropped; the rest must
    alternate user/assistant and end with a user message.
    """
    if not isinstance(raw, list) or not raw:
        raise InvalidMessages("'messages' must be a non-empty list")
    cleaned: list[dict[str, Any]] = []
    for item in raw[-MAX_MESSAGES:]:
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
            raise InvalidMessages("each message needs role 'user' or 'assistant'")
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            raise InvalidMessages("each message needs non-empty string content")
        if len(content) > MAX_MESSAGE_CHARS:
            raise InvalidMessages(f"messages are limited to {MAX_MESSAGE_CHARS} characters")
        if not cleaned and item["role"] == "assistant":
            continue
        if cleaned and cleaned[-1]["role"] == item["role"]:
            raise InvalidMessages("messages must alternate between user and assistant")
        cleaned.append({"role": item["role"], "content": [{"text": content.strip()}]})
    if not cleaned or cleaned[-1]["role"] != "user":
        raise InvalidMessages("the last message must come from the user")
    return cleaned


def _run_tool(tool_use: dict[str, Any], executors: dict[str, Callable[[dict[str, Any]], Any]]) -> dict[str, Any]:
    name, tool_id = tool_use.get("name", ""), tool_use.get("toolUseId", "")
    args = tool_use.get("input") if isinstance(tool_use.get("input"), dict) else {}
    executor = executors.get(name)
    try:
        if executor is None:
            raise KeyError(f"unknown tool {name!r}")
        result = to_jsonable(executor(args))
    except Exception as exc:  # tool errors go back to the model, they never fail the request
        log.warning("chat.tool_error", extra=kv(tool=name, error=str(exc)))
        return {
            "toolResult": {
                "toolUseId": tool_id,
                "status": "error",
                "content": [{"text": f"{type(exc).__name__}: {exc}"[:500]}],
            }
        }
    serialized = dumps(result)
    if len(serialized) > _MAX_TOOL_RESULT_CHARS:
        content: list[dict[str, Any]] = [{"text": truncate(serialized, _MAX_TOOL_RESULT_CHARS, " …(truncated)")}]
    else:
        content = [{"json": {"result": result}}]
    return {"toolResult": {"toolUseId": tool_id, "status": "success", "content": content}}


def _final_text(reply: bedrock.Reply, *, out_of_tools: bool) -> str:
    if reply.stop_reason == "max_tokens":
        note = f"_(answer cut off at the {MAX_OUTPUT_TOKENS}-token output limit; ask a narrower question)_"
        return f"{reply.text}\n\n{note}" if reply.text else note
    if reply.text:
        return reply.text
    if out_of_tools:
        return "I reached the tool-call limit before finishing. Please ask a narrower question."
    return "_(no answer)_"


def run_chat(messages: list[dict[str, Any]], *, account_id: str | None = None) -> ChatResult:
    """Agentic loop: let Claude call read-only tools (max 6 rounds), then return its answer.

    Raises :class:`aiops.bedrock.AIUnavailable` if the model cannot be reached.
    """
    settings = config.load()
    system = prompts.chat_system(settings, iso())
    executors = _executors(account_id)
    conversation = list(messages)
    result = ChatResult(reply="")
    rounds = 0

    while True:
        reply = bedrock.converse(settings.model_fast, system, conversation, tools=TOOLS, max_tokens=MAX_OUTPUT_TOKENS)
        for key in result.usage:
            result.usage[key] += reply.usage.get(key, 0)
        tool_uses = reply.tool_uses
        if reply.stop_reason != "tool_use" or not tool_uses or rounds == MAX_TOOL_ROUNDS:
            result.reply = _final_text(reply, out_of_tools=rounds == MAX_TOOL_ROUNDS)
            return result

        rounds += 1
        conversation.append(reply.message)
        results = [_run_tool(tool_use, executors) for tool_use in tool_uses]
        result.tool_calls.extend({"name": t.get("name"), "input": t.get("input", {})} for t in tool_uses)
        if rounds == MAX_TOOL_ROUNDS:
            results.append({"text": prompts.CHAT_TOOL_BUDGET_NOTE})
        conversation.append({"role": "user", "content": results})
        log.info("chat.tools", extra=kv(round=rounds, tools=[t.get("name") for t in tool_uses]))


def offline_reply(reason: str) -> str:
    """Deterministic fallback answer when Bedrock is unavailable: a live status snapshot."""
    lines = [f"**AI unavailable** ({reason}). Here is a live status snapshot instead:", ""]
    try:
        demo = telemetry.demo_state()
        lines.append(
            f"- Demo environment: **{'up' if demo.get('up') else 'down'}**"
            + (f" at {demo['url']} (expires {demo.get('expires_at')})" if demo.get("up") else "")
        )
        service = telemetry.service_status() if demo.get("up") else None
        if service:
            lines.append(
                f"- ECS service: {service['running']}/{service['desired']} tasks running, "
                f"{len(service['deployments'])} deployment(s)"
            )
    except Exception as exc:
        lines.append(f"- Status unavailable: {type(exc).__name__}")
    try:
        latest = events.list_events(limit=3)
        for event in latest:
            lines.append(f"- {event['created_at']} · `{event['type']}` · {event['title']}")
    except Exception as exc:
        lines.append(f"- Events unavailable: {type(exc).__name__}")
    return "\n".join(lines)
