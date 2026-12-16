"""Command line interface used in CI: ``python -m aiops.cli <command>``.

Exit codes: 0 success (including "AI unavailable" degradation), 1 ``--fail-on``
threshold reached, 2 bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from aiops import __version__, drift, events, plan_review, tfplan
from aiops.log import get_logger, kv

log = get_logger(__name__)

EXIT_OK, EXIT_FAIL_ON, EXIT_BAD_INPUT = 0, 1, 2


def _write(path: str, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _read_json(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"not valid JSON: {path} ({exc})") from exc


def cmd_plan_review(args: argparse.Namespace) -> int:
    plan = tfplan.load_plan(args.plan)
    checkov = _read_json(args.checkov) if args.checkov else None
    review = plan_review.review_plan(plan, layer=args.layer, checkov_data=checkov)
    _write(args.out_md, plan_review.render_markdown(review))
    _write(args.out_json, json.dumps(review.to_dict(), indent=2, ensure_ascii=False) + "\n")
    print(
        f"plan-review: {review.risk_level} risk ({review.risk_score}/100), verdict {review.verdict}, "
        f"AI {'used' if review.ai_used else 'unavailable'}",
        file=sys.stderr,
    )
    if args.fail_on and plan_review.LEVELS.index(review.risk_level) >= plan_review.LEVELS.index(args.fail_on):
        print(f"plan-review: risk level {review.risk_level} meets --fail-on {args.fail_on}", file=sys.stderr)
        return EXIT_FAIL_ON
    return EXIT_OK


def cmd_drift_doctor(args: argparse.Namespace) -> int:
    plan = tfplan.load_plan(args.plan)
    report = drift.diagnose(plan, layer=args.layer)
    _write(args.out_md, drift.render_markdown(report))
    print(
        f"drift-doctor: {len(report.items)} drifted resource(s), AI {'used' if report.ai_used else 'unavailable'}",
        file=sys.stderr,
    )
    if args.record:
        try:
            event_id = drift.record(report)
        except Exception as exc:  # recording is best effort in CI
            log.warning("drift.record_failed", extra=kv(error=str(exc)))
        else:
            if event_id:
                print(f"drift-doctor: recorded event {event_id}", file=sys.stderr)
    return EXIT_OK


def cmd_record_event(args: argparse.Namespace) -> int:
    if args.summary_file:
        try:
            summary = Path(args.summary_file).read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise ValueError(f"summary file not found: {args.summary_file}") from exc
    else:
        summary = args.summary or ""
    details = _read_json(args.details_file) if args.details_file else {}
    if not isinstance(details, dict):
        raise ValueError("--details-file must contain a JSON object")
    try:
        event = events.put_event(args.type, args.severity, args.title, summary, source=args.source, details=details)
    except Exception as exc:  # never break a pipeline because the event feed is unavailable
        log.warning("record_event.failed", extra=kv(error=f"{type(exc).__name__}: {exc}"))
        return EXIT_OK
    print(event["event_id"])
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aiops", description="AI operations toolkit for aws-ai-platform-ops.")
    parser.add_argument("--version", action="version", version=f"aiops {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    review = commands.add_parser("plan-review", help="Review a Terraform plan (terraform show -json).")
    review.add_argument("--plan", required=True, help="Plan JSON file.")
    review.add_argument("--checkov", help="Checkov JSON report (single report or list of reports).")
    review.add_argument("--layer", default="platform", help="Terraform layer name (default: platform).")
    review.add_argument("--out-md", required=True, help="Markdown PR comment output path.")
    review.add_argument("--out-json", required=True, help="review.json output path.")
    review.add_argument("--fail-on", choices=plan_review.LEVELS, help="Exit 1 if risk level is at least this.")
    review.set_defaults(func=cmd_plan_review)

    doctor = commands.add_parser("drift-doctor", help="Explain drift from a plan JSON (-detailed-exitcode = 2).")
    doctor.add_argument("--plan", required=True, help="Plan JSON file containing resource_drift.")
    doctor.add_argument("--layer", required=True, help="Terraform layer name.")
    doctor.add_argument("--out-md", required=True, help="Markdown report output path.")
    doctor.add_argument("--record", action="store_true", help="Write a drift event and email the report.")
    doctor.set_defaults(func=cmd_drift_doctor)

    record = commands.add_parser("record-event", help="Write an event to the platform event feed.")
    record.add_argument("--type", required=True, choices=events.EVENT_TYPES)
    record.add_argument("--severity", default="info", choices=events.SEVERITIES)
    record.add_argument("--title", required=True)
    body = record.add_mutually_exclusive_group(required=True)
    body.add_argument("--summary-file", help="Markdown file with the event summary.")
    body.add_argument("--summary", help="Inline markdown summary.")
    record.add_argument("--details-file", help="Optional JSON object stored as event details.")
    record.add_argument("--source", required=True, choices=events.SOURCES)
    record.set_defaults(func=cmd_record_event)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ValueError as exc:
        print(f"aiops {args.command}: error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT


if __name__ == "__main__":
    raise SystemExit(main())
