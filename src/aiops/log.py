"""Structured JSON logging to stderr (captured by CloudWatch Logs and CI runners).

Usage::

    log = get_logger(__name__)
    log.info("remediation.done", extra=kv(action="scale_out", desired=3))
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime
from typing import Any

_ROOT = "aiops"


class JsonFormatter(logging.Formatter):
    """One JSON object per line with a stable set of top-level keys."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in getattr(record, "ctx", {}).items():
            payload[f"ctx_{key}" if key in payload else key] = value  # never clobber reserved keys
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def _configure_root() -> logging.Logger:
    root = logging.getLogger(_ROOT)
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
        root.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
        root.propagate = False
    return root


def get_logger(name: str) -> logging.Logger:
    """Return a child of the ``aiops`` logger configured for JSON output."""
    _configure_root()
    return logging.getLogger(name if name.startswith(_ROOT) else f"{_ROOT}.{name}")


def kv(**fields: Any) -> dict[str, dict[str, Any]]:
    """Wrap structured fields for the ``extra=`` argument of a log call."""
    return {"ctx": fields}
