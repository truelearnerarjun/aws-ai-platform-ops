"""Read-only views of the platform, shared by the Ops API, ChatOps tools and the incident responder.

Every function returns plain JSON-able data and performs no writes.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from botocore.exceptions import ClientError

from aiops import aws, config
from aiops.util import to_jsonable, utc_now

DEFAULT_LOG_QUERY = "fields @timestamp, @message | sort @timestamp desc"
ERROR_LOG_QUERY = (
    "fields @timestamp, @message "
    '| filter @message like /(?i)(error|exception|traceback|"status": ?5\\d\\d|chaos)/ '
    "| sort @timestamp desc"
)
_MAX_LOG_ROWS = 100
_MAX_LOG_MESSAGE = 500


# --------------------------------------------------------------------------- demo state


def demo_state() -> dict[str, Any]:
    """Current demo environment state from SSM (``{"up": false, ...}`` when never deployed)."""
    try:
        parameter = aws.client("ssm").get_parameter(Name=config.load().demo_state_param)["Parameter"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ParameterNotFound":
            return {"up": False, "url": None, "expires_at": None, "updated_at": None}
        raise
    state = json.loads(parameter["Value"])
    return state if isinstance(state, dict) else {"up": False, "url": None, "expires_at": None}


# --------------------------------------------------------------------------- ECS


def describe_service() -> dict[str, Any] | None:
    """Raw ECS service description for ``ECS_CLUSTER``/``ECS_SERVICE`` (``None`` if absent)."""
    settings = config.load()
    try:
        response = aws.client("ecs").describe_services(cluster=settings.ecs_cluster, services=[settings.ecs_service])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ClusterNotFoundException":
            return None
        raise
    services = [s for s in response.get("services", []) if s.get("status") == "ACTIVE"]
    return services[0] if services else None


def service_status(*, include_events: bool = False) -> dict[str, Any] | None:
    """Summarised ECS service status (contract shape, optionally with recent service events)."""
    service = describe_service()
    if service is None:
        return None
    status: dict[str, Any] = {
        "desired": service.get("desiredCount", 0),
        "running": service.get("runningCount", 0),
        "pending": service.get("pendingCount", 0),
        "task_definition": service.get("taskDefinition"),
        "deployments": [
            {
                "status": d.get("status"),
                "rollout_state": d.get("rolloutState"),
                "created_at": d.get("createdAt"),
                "task_definition": d.get("taskDefinition"),
            }
            for d in service.get("deployments", [])
        ],
    }
    if include_events:
        status["recent_events"] = [
            {"created_at": e.get("createdAt"), "message": e.get("message")} for e in service.get("events", [])[:8]
        ]
    return to_jsonable(status)


# --------------------------------------------------------------------------- CloudWatch metrics


def _load_balancer_dimensions() -> tuple[str | None, str | None]:
    """Return the ALB and target group metric dimension values (``app/...``, ``targetgroup/...``)."""
    elb = aws.client("elbv2")
    try:
        balancers = elb.describe_load_balancers(Names=[config.load().alb_name])["LoadBalancers"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "LoadBalancerNotFound":
            return None, None
        raise
    if not balancers:
        return None, None
    lb_arn = balancers[0]["LoadBalancerArn"]
    groups = elb.describe_target_groups(LoadBalancerArn=lb_arn).get("TargetGroups", [])
    lb_dim = lb_arn.split(":loadbalancer/", 1)[-1]
    tg_dim = groups[0]["TargetGroupArn"].split(":", 5)[-1] if groups else None
    return lb_dim, tg_dim


def _metric_queries(lb_dim: str | None, tg_dim: str | None, period: int) -> list[dict[str, Any]]:
    settings = config.load()
    ecs_dims = [
        {"Name": "ClusterName", "Value": settings.ecs_cluster},
        {"Name": "ServiceName", "Value": settings.ecs_service},
    ]
    specs: list[tuple[str, str, str, list[dict[str, str]], str]] = [
        ("ecs_cpu", "AWS/ECS", "CPUUtilization", ecs_dims, "Average"),
        ("ecs_memory", "AWS/ECS", "MemoryUtilization", ecs_dims, "Average"),
    ]
    if lb_dim:
        lb = [{"Name": "LoadBalancer", "Value": lb_dim}]
        specs += [
            ("alb_requests", "AWS/ApplicationELB", "RequestCount", lb, "Sum"),
            ("alb_target_5xx", "AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", lb, "Sum"),
            ("alb_elb_5xx", "AWS/ApplicationELB", "HTTPCode_ELB_5XX_Count", lb, "Sum"),
            ("alb_latency_p90", "AWS/ApplicationELB", "TargetResponseTime", lb, "p90"),
        ]
        if tg_dim:
            tg = [*lb, {"Name": "TargetGroup", "Value": tg_dim}]
            specs += [
                ("alb_unhealthy_hosts", "AWS/ApplicationELB", "UnHealthyHostCount", tg, "Maximum"),
                ("alb_healthy_hosts", "AWS/ApplicationELB", "HealthyHostCount", tg, "Minimum"),
            ]
    return [
        {
            "Id": query_id,
            "MetricStat": {
                "Metric": {"Namespace": namespace, "MetricName": name, "Dimensions": dims},
                "Period": period,
                "Stat": stat,
            },
            "ReturnData": True,
        }
        for query_id, namespace, name, dims, stat in specs
    ]


def _summarise_series(values: list[float], unit_stat: str) -> dict[str, Any]:
    if not values:
        return {"datapoints": 0}
    rounded = [round(v, 3) for v in values]
    summary: dict[str, Any] = {
        "datapoints": len(rounded),
        "latest": rounded[0],
        "max": max(rounded),
        "min": min(rounded),
        "avg": round(sum(rounded) / len(rounded), 3),
        "recent": rounded[:15],  # newest first
    }
    if unit_stat == "Sum":
        summary["total"] = round(sum(rounded), 3)
    return summary


def metrics(minutes: int = 30) -> dict[str, Any]:
    """ALB and ECS metrics for the last ``minutes`` (newest datapoint first)."""
    minutes = max(5, min(minutes, 24 * 60))
    period = 60 if minutes <= 180 else 300
    lb_dim, tg_dim = _load_balancer_dimensions()
    queries = _metric_queries(lb_dim, tg_dim, period)
    end = utc_now()
    response = aws.client("cloudwatch").get_metric_data(
        MetricDataQueries=queries,
        StartTime=end - timedelta(minutes=minutes),
        EndTime=end,
        ScanBy="TimestampDescending",
    )
    stats = {q["Id"]: q["MetricStat"]["Stat"] for q in queries}
    result: dict[str, Any] = {
        "window_minutes": minutes,
        "period_seconds": period,
        "load_balancer_found": lb_dim is not None,
        "metrics": {},
    }
    for series in response.get("MetricDataResults", []):
        result["metrics"][series["Id"]] = _summarise_series(series.get("Values", []), stats[series["Id"]])
    return result


# --------------------------------------------------------------------------- CloudWatch Logs Insights


def query_logs(
    query: str | None = None,
    *,
    minutes: int = 30,
    limit: int = 50,
    timeout_seconds: float = 8.0,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run a Logs Insights query on ``APP_LOG_GROUP`` with a short poll.

    Returns ``{"status", "rows", ...}``; an unfinished query is stopped and
    reported as ``Timeout`` with whatever rows were available.
    """
    minutes = max(1, min(minutes, 24 * 60))
    limit = max(1, min(limit, _MAX_LOG_ROWS))
    text = (query or DEFAULT_LOG_QUERY).strip()
    if "| limit" not in text.replace("|limit", "| limit"):
        text = f"{text} | limit {limit}"

    logs = aws.client("logs")
    end = utc_now()
    try:
        query_id = logs.start_query(
            logGroupName=config.load().app_log_group,
            startTime=int((end - timedelta(minutes=minutes)).timestamp()),
            endTime=int(end.timestamp()),
            queryString=text,
            limit=limit,
        )["queryId"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return {"status": "NoLogGroup", "rows": [], "note": "log group not found - is the demo running?"}
        raise

    deadline = time.monotonic() + timeout_seconds
    while True:
        result = logs.get_query_results(queryId=query_id)
        status = result.get("status", "Unknown")
        if status in {"Complete", "Failed", "Cancelled", "Timeout"} or time.monotonic() >= deadline:
            break
        sleep(0.5)
    if status in {"Running", "Scheduled"}:
        logs.stop_query(queryId=query_id)
        status = "Timeout"

    rows = [
        {f["field"]: f["value"][:_MAX_LOG_MESSAGE] for f in row if f.get("field") != "@ptr" and "value" in f}
        for row in result.get("results", [])
    ]
    return {"status": status, "query": text, "window_minutes": minutes, "rows": rows[:limit]}


# --------------------------------------------------------------------------- CodePipeline


def pipeline_status(*, detailed: bool = False) -> dict[str, Any] | None:
    """Latest pipeline execution (contract shape) plus stage details when ``detailed``."""
    name = config.load().pipeline_name
    pipeline = aws.client("codepipeline")
    try:
        executions = pipeline.list_pipeline_executions(pipelineName=name, maxResults=5).get(
            "pipelineExecutionSummaries", []
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "PipelineNotFoundException":
            return None
        raise

    def summarise(execution: dict[str, Any]) -> dict[str, Any]:
        revisions = execution.get("sourceRevisions") or [{}]
        commit = (revisions[0].get("revisionId") or "")[:7] or None
        return {
            "status": execution.get("status"),
            "started_at": execution.get("startTime"),
            "commit": commit,
        }

    status: dict[str, Any] = {"name": name, "latest": summarise(executions[0]) if executions else None}
    if detailed:
        state = pipeline.get_pipeline_state(name=name)
        status["stages"] = [
            {
                "name": stage.get("stageName"),
                "status": stage.get("latestExecution", {}).get("status"),
            }
            for stage in state.get("stageStates", [])
        ]
        status["recent"] = [{**summarise(e), "trigger": e.get("trigger", {}).get("triggerType")} for e in executions]
    return to_jsonable(status)


# --------------------------------------------------------------------------- Budgets


def account_id_from_context(context: Any) -> str | None:
    """Extract the account id from a Lambda context's invoked function ARN."""
    arn = getattr(context, "invoked_function_arn", "") or ""
    parts = arn.split(":")
    return parts[4] if len(parts) > 4 and parts[4].isdigit() else None


def budget(account_id: str | None) -> dict[str, Any] | None:
    """Monthly budget limit, actual and forecast spend in USD (``None`` if not configured)."""
    name = config.load().budget_name
    if not name:
        return None
    account_id = account_id or aws.client("sts").get_caller_identity()["Account"]
    detail = aws.client("budgets").describe_budget(AccountId=account_id, BudgetName=name)["Budget"]
    spend = detail.get("CalculatedSpend", {})

    def amount(block: dict[str, Any] | None) -> float | None:
        return round(float(block["Amount"]), 2) if block and "Amount" in block else None

    return {
        "limit": amount(detail.get("BudgetLimit")),
        "actual": amount(spend.get("ActualSpend")),
        "forecast": amount(spend.get("ForecastedSpend")),
    }
