"""Parsing of ``terraform show -json`` plan files shared by plan review and drift doctor.

Values marked sensitive by Terraform are redacted before anything is rendered
or sent to a model (the repository and its PR comments are public).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

SENSITIVE = "(sensitive)"
UNKNOWN = "(known after apply)"
_NOISY_ATTRIBUTES = frozenset({"tags_all", "id", "arn"})


@dataclass(frozen=True, slots=True)
class ResourceChange:
    address: str
    type: str
    action: str  # create | update | delete | replace
    before: dict[str, Any]
    after: dict[str, Any]
    changed: tuple[str, ...]

    @property
    def physical_id(self) -> str | None:
        """Best identifier of the real AWS object (used for CloudTrail lookups)."""
        for source in (self.before, self.after):
            for key in ("id", "name", "bucket", "arn"):
                value = source.get(key)
                if isinstance(value, str) and value and value not in {SENSITIVE, UNKNOWN}:
                    return value
        return None


def classify(actions: list[str]) -> str | None:
    """Map Terraform's action list to one verb, or ``None`` for no-op/read."""
    match sorted(actions):
        case ["create"]:
            return "create"
        case ["update"]:
            return "update"
        case ["delete"]:
            return "delete"
        case ["create", "delete"]:
            return "replace"
        case _:
            return None


def redact(value: Any, sensitive: Any = False, unknown: Any = False) -> Any:
    """Replace sensitive leaves with ``(sensitive)`` and unknown leaves with ``(known after apply)``."""
    if sensitive is True:
        return SENSITIVE
    if unknown is True:
        return UNKNOWN
    if isinstance(value, dict):
        out = {
            key: redact(
                item,
                sensitive.get(key, False) if isinstance(sensitive, dict) else False,
                unknown.get(key, False) if isinstance(unknown, dict) else False,
            )
            for key, item in value.items()
        }
        if isinstance(unknown, dict):
            out.update({key: UNKNOWN for key, flag in unknown.items() if flag is True and out.get(key) is None})
        return out
    if isinstance(value, list):
        return [
            redact(
                item,
                sensitive[i] if isinstance(sensitive, list) and i < len(sensitive) else False,
                unknown[i] if isinstance(unknown, list) and i < len(unknown) else False,
            )
            for i, item in enumerate(value)
        ]
    return value


def _changed_attributes(action: str, before: dict[str, Any], after: dict[str, Any]) -> tuple[str, ...]:
    if action == "delete":
        return ()
    if action == "create":
        keys = [k for k, v in after.items() if v not in (None, [], {}, "")]
    else:
        keys = [k for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)]
    return tuple(k for k in keys if k not in _NOISY_ATTRIBUTES)


def parse_changes(entries: list[dict[str, Any]]) -> list[ResourceChange]:
    """Parse ``resource_changes`` / ``resource_drift`` entries, skipping data sources and no-ops."""
    changes: list[ResourceChange] = []
    for entry in entries or []:
        if entry.get("mode") == "data":
            continue
        change = entry.get("change", {})
        action = classify(change.get("actions", []))
        if action is None:
            continue
        before = redact(change.get("before") or {}, change.get("before_sensitive", False))
        after = redact(
            change.get("after") or {}, change.get("after_sensitive", False), change.get("after_unknown", False)
        )
        changes.append(
            ResourceChange(
                address=entry.get("address", "?"),
                type=entry.get("type", "?"),
                action=action,
                before=before if isinstance(before, dict) else {},
                after=after if isinstance(after, dict) else {},
                changed=_changed_attributes(action, before or {}, after or {}),
            )
        )
    return changes


def short(value: Any, limit: int = 200) -> str:
    """Compact JSON rendering of an attribute value for prompts and tables."""
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def load_plan(path: str) -> dict[str, Any]:
    """Read a plan JSON file; raises ``ValueError`` with a readable message on bad input."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError as exc:
        raise ValueError(f"plan file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"plan file is not valid JSON: {path} ({exc})") from exc
    if not isinstance(data, dict) or not (
        "resource_changes" in data or "resource_drift" in data or "format_version" in data
    ):
        raise ValueError(f"{path} does not look like `terraform show -json` output")
    return data
