"""Platform event log in DynamoDB (table ``EVENTS_TABLE``).

Item layout (docs/CONTRACTS.md):

* events: ``pk=EVENT``, ``sk=<ISO-8601 UTC>#<event_id>`` - newest first with ``ScanIndexForward=False``
* chat usage counter: ``pk=USAGE``, ``sk=chat#<YYYY-MM-DD>``, numeric ``count`` incremented atomically
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError

from aiops import aws, config
from aiops.log import get_logger, kv
from aiops.util import dumps, iso, truncate, utc_now

log = get_logger(__name__)

EVENT_TYPES = ("plan_review", "drift", "incident", "remediation", "chat", "deploy", "demo")
SEVERITIES = ("info", "low", "medium", "high", "critical")
SOURCES = ("github-actions", "codepipeline", "step-functions", "ops-api", "demo-codebuild")

TTL_DAYS = 30
SUMMARY_LIMIT = 4000
_EVENT_PK = "EVENT"
_USAGE_PK = "USAGE"
_LOCK_PK = "LOCK"
_MAX_PAGES = 5


class ChatCapReached(Exception):
    """The daily chat request cap has been used up."""


class RemediationLocked(Exception):
    """Another remediation holds the cooldown slot."""


def _table() -> str:
    return config.load().events_table


def _ttl(now: datetime) -> str:
    return str(int((now + timedelta(days=TTL_DAYS)).timestamp()))


def put_event(
    type: str,
    severity: str,
    title: str,
    summary: str,
    *,
    source: str,
    details: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Write one event and return it in API shape (``details`` as an object)."""
    if type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {type!r}")
    if severity not in SEVERITIES:
        raise ValueError(f"unknown severity {severity!r}")
    if source not in SOURCES:
        raise ValueError(f"unknown source {source!r}")

    now = now or utc_now()
    created_at = iso(now)
    event = {
        "event_id": uuid.uuid4().hex[:12],
        "type": type,
        "severity": severity,
        "title": " ".join(title.split())[:200],
        "summary": truncate(summary, SUMMARY_LIMIT),
        "details": details or {},
        "source": source,
        "created_at": created_at,
    }
    item = {
        "pk": {"S": _EVENT_PK},
        "sk": {"S": f"{created_at}#{event['event_id']}"},
        **{key: {"S": str(event[key])} for key in ("event_id", "type", "severity", "title", "source", "created_at")},
        "summary": {"S": event["summary"] or "-"},
        "details": {"S": dumps(event["details"])},
        "ttl": {"N": _ttl(now)},
    }
    aws.client("dynamodb").put_item(TableName=_table(), Item=item)
    log.info("event.put", extra=kv(event_id=event["event_id"], type=type, severity=severity))
    return event


def _from_item(item: dict[str, Any]) -> dict[str, Any]:
    raw = {key: next(iter(value.values())) for key, value in item.items()}
    try:
        details = json.loads(raw.get("details") or "{}")
    except json.JSONDecodeError:
        details = {"raw": raw.get("details")}
    return {
        "event_id": raw.get("event_id", ""),
        "type": raw.get("type", ""),
        "severity": raw.get("severity", "info"),
        "title": raw.get("title", ""),
        "summary": raw.get("summary", ""),
        "details": details,
        "source": raw.get("source", ""),
        "created_at": raw.get("created_at", ""),
    }


def _query_events(*, limit: int, type: str | None = None, since: str | None = None) -> list[dict[str, Any]]:
    """Query newest-first, paging until ``limit`` matches (DynamoDB applies Limit before filters)."""
    key_condition = "pk = :pk"
    values: dict[str, Any] = {":pk": {"S": _EVENT_PK}}
    names: dict[str, str] = {}
    if since:
        key_condition += " AND sk >= :since"
        values[":since"] = {"S": since}
    request: dict[str, Any] = {
        "TableName": _table(),
        "KeyConditionExpression": key_condition,
        "ScanIndexForward": False,
        "Limit": 100 if type else limit,
    }
    if type:
        request["FilterExpression"] = "#type = :type"
        names["#type"] = "type"
        values[":type"] = {"S": type}
        request["ExpressionAttributeNames"] = names
    request["ExpressionAttributeValues"] = values

    found: list[dict[str, Any]] = []
    dynamodb = aws.client("dynamodb")
    for _ in range(_MAX_PAGES):
        page = dynamodb.query(**request)
        found.extend(_from_item(item) for item in page.get("Items", []))
        if len(found) >= limit or "LastEvaluatedKey" not in page:
            break
        request["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return found[:limit]


def list_events(limit: int = 50, type: str | None = None) -> list[dict[str, Any]]:
    """Newest-first events, optionally filtered by type."""
    return _query_events(limit=limit, type=type)


def remediated_within(window: timedelta, *, now: datetime | None = None) -> bool:
    """True if a remediation actually ran (status ``done``) inside ``window``."""
    since = iso((now or utc_now()) - window)
    recent = _query_events(limit=20, type="remediation", since=since)
    return any(event["details"].get("status") == "done" for event in recent)


def acquire_remediation_lock(window: timedelta, *, now: datetime | None = None) -> None:
    """Atomically claim the single remediation slot for ``window``.

    Concurrent incident executions (one chaos experiment can fire several alarms)
    race here; exactly one wins. The lock item (``pk=LOCK``) lives in the events
    table but never appears in the event feed, which only queries ``pk=EVENT``.
    """
    now = now or utc_now()
    try:
        aws.client("dynamodb").update_item(
            TableName=_table(),
            Key={"pk": {"S": _LOCK_PK}, "sk": {"S": "remediation"}},
            UpdateExpression="SET locked_until = :until, #ttl = :ttl",
            ConditionExpression="attribute_not_exists(locked_until) OR locked_until < :now",
            ExpressionAttributeNames={"#ttl": "ttl"},
            ExpressionAttributeValues={
                ":until": {"S": iso(now + window)},
                ":now": {"S": iso(now)},
                ":ttl": {"N": _ttl(now)},
            },
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise RemediationLocked("another remediation ran in the last 10 minutes") from exc
        raise


def _usage_key(now: datetime) -> dict[str, Any]:
    return {"pk": {"S": _USAGE_PK}, "sk": {"S": f"chat#{now.date().isoformat()}"}}


def increment_chat_usage(limit: int, *, now: datetime | None = None) -> int:
    """Atomically count one chat request for today; raise :class:`ChatCapReached` at ``limit``."""
    now = now or utc_now()
    try:
        response = aws.client("dynamodb").update_item(
            TableName=_table(),
            Key=_usage_key(now),
            UpdateExpression="ADD #count :one SET #ttl = if_not_exists(#ttl, :ttl)",
            ConditionExpression="attribute_not_exists(#count) OR #count < :limit",
            ExpressionAttributeNames={"#count": "count", "#ttl": "ttl"},
            ExpressionAttributeValues={
                ":one": {"N": "1"},
                ":limit": {"N": str(limit)},
                ":ttl": {"N": _ttl(now)},
            },
            ReturnValues="UPDATED_NEW",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ChatCapReached(f"daily chat limit of {limit} requests reached") from exc
        raise
    return int(response["Attributes"]["count"]["N"])
