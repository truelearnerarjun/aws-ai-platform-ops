"""Helpers for GitHub-flavoured markdown output (PR comments, emails, event summaries)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

GITHUB_COMMENT_LIMIT = 60_000  # GitHub rejects comments over 65,536 characters

SEVERITY_ORDER = ("info", "low", "medium", "high", "critical")
SEVERITY_ICON = {"info": "⚪", "low": "🟢", "medium": "🟡", "high": "🟠", "critical": "🔴"}


def severity_rank(severity: str) -> int:
    return SEVERITY_ORDER.index(severity) if severity in SEVERITY_ORDER else 0


def max_severity(severities: Iterable[str], default: str = "info") -> str:
    return max(severities, key=severity_rank, default=default)


def cell(value: object, limit: int = 300) -> str:
    """Make a value safe for a table cell: one line, escaped pipes, bounded length."""
    text = " ".join(str(value).split()).replace("|", "\\|")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def code(value: object) -> str:
    """Inline code span that survives backticks inside the value."""
    text = str(value).replace("`", "'")
    return f"`{text}`"


def table(headers: Sequence[str], rows: Iterable[Sequence[object]], align: Sequence[str] | None = None) -> str:
    """Render a markdown table; ``align`` items are ``l``, ``r`` or ``c``."""
    markers = {"l": ":---", "r": "---:", "c": ":---:"}
    divider = [markers[a] for a in align] if align else ["---"] * len(headers)
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(divider) + " |"]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join(lines)


def details(summary: str, body: str) -> str:
    """Collapsible section. The blank line after <summary> is required for markdown to render."""
    return f"<details>\n<summary>{summary}</summary>\n\n{body.strip()}\n\n</details>"


def fit_comment(text: str, limit: int = GITHUB_COMMENT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    note = "\n\n> ⚠️ Output truncated to fit GitHub's comment size limit. See the CI artifact for the full report."
    return text[: limit - len(note)] + note
