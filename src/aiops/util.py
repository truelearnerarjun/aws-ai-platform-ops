"""Small shared helpers: timestamps, JSON safety and text limits."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime | None = None) -> str:
    """ISO-8601 UTC with millisecond precision and a ``Z`` suffix.

    Every timestamp written by aiops uses this exact fixed-width format so
    DynamoDB sort keys compare correctly as strings.
    """
    moment = (moment or utc_now()).astimezone(UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp (``Z`` or offset form) into an aware datetime."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def to_jsonable(value: Any) -> Any:
    """Recursively convert boto3 output (datetime, Decimal, bytes, sets) to plain JSON types."""
    if isinstance(value, datetime):
        return iso(value if value.tzinfo else value.replace(tzinfo=UTC))
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    return value


def dumps(value: Any, **kwargs: Any) -> str:
    """``json.dumps`` that never fails on boto3 types."""
    return json.dumps(to_jsonable(value), ensure_ascii=False, default=str, **kwargs)


def truncate(text: str, limit: int, marker: str = "\n\n_(truncated)_") -> str:
    """Cut ``text`` to at most ``limit`` characters, appending ``marker`` when cut."""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(marker))] + marker


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def one_line(text: str, limit: int = 200) -> str:
    """Collapse whitespace to a single line and cap its length."""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
