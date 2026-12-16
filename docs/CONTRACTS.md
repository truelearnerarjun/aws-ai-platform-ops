# Contracts

The single source of truth for names, interfaces and data shapes shared between
Terraform, the AI Ops Python package, the demo app and the dashboard.
Every component must follow this file exactly. If something here is wrong,
fix it here first.

## Global

| Item | Value |
|---|---|
| Project prefix (`var.project`) | `aiops` |
| Region | `ap-southeast-2` (Sydney) |
| Terraform | `1.14.x` (pinned `~> 1.14.0`), AWS provider `~> 6.0` |
| Python (Lambda + CI) | 3.13, **stdlib + boto3 only** (boto3 is in the Lambda runtime) |
| Fast model (chat, log triage) | `au.anthropic.claude-haiku-4-5-20251001-v1:0` (env `MODEL_FAST`) |
| Deep model (plan review, RCA, drift) | `au.anthropic.claude-haiku-4-5-20251001-v1:0` (env `MODEL_DEEP`) |
| Bedrock API | `bedrock-runtime` **Converse** API only |
| Common tags | `Project=aiops`, `ManagedBy=terraform`, `Layer=<bootstrap/platform/demo>`, `Repo=aws-ai-platform-ops` |

## Terraform layers and state

State bucket `aiops-tfstate-<account_id>`, S3 native locking (`use_lockfile = true`), no DynamoDB lock table.

| Layer | Dir | State key | Lifetime |
|---|---|---|---|
| bootstrap | `infra/bootstrap` | `bootstrap/terraform.tfstate` | once; state bucket, GitHub OIDC, CI roles, budget |
| platform | `infra/platform` | `platform/terraform.tfstate` | always on, ~$0 idle |
| demo | `infra/demo` | `demo/terraform.tfstate` | ephemeral; created/destroyed by the demo CodeBuild job, auto-destroyed by EventBridge Scheduler |

The demo layer reads platform outputs through `terraform_remote_state`.

## Runtime resource names (created by platform unless noted)

| Resource | Name |
|---|---|
| Events table (DynamoDB, on-demand) | `aiops-events` |
| SNS alerts topic | `aiops-alerts` |
| ECR repo | `aiops-app` |
| ECS cluster | `aiops` |
| ECS service (demo) | `aiops-app` |
| ALB (demo) | `aiops-demo-alb` |
| Alarm name prefix (demo) | `aiops-demo-` |
| Step Functions state machine | `aiops-incident-responder` |
| CodePipeline | `aiops-pipeline` |
| CodeBuild demo project | `aiops-demo` (env `ACTION=up|down`, `HOURS`, `IMAGE_TAG`) |
| SSM: ops API key (SecureString) | `/aiops/ops-api-key` |
| SSM: chaos key (SecureString) | `/aiops/chaos-key` |
| SSM: demo state (String, JSON) | `/aiops/demo/state` |

### `/aiops/demo/state` JSON (written by the demo CodeBuild job)

```json
{"up": true, "url": "http://aiops-demo-alb-123.ap-southeast-2.elb.amazonaws.com",
 "expires_at": "2026-12-16T18:00:00Z", "image_tag": "abc1234",
 "cluster": "aiops", "service": "aiops-app", "updated_at": "2026-12-16T14:00:00Z"}
```
When down: `{"up": false, "url": null, "expires_at": null, "updated_at": "..."}`.

## Events table `aiops-events`

Keys: `pk` (S, partition), `sk` (S, sort). TTL attribute `ttl` (epoch seconds, 30 days).

Event item:

| Attr | Type | Notes |
|---|---|---|
| `pk` | S | always `EVENT` |
| `sk` | S | `<ISO-8601 UTC>#<event_id>` so a Query with `ScanIndexForward=false` returns newest first |
| `event_id` | S | uuid4 hex, 12 chars |
| `type` | S | `plan_review`, `drift`, `incident`, `remediation`, `chat`, `deploy`, `demo` |
| `severity` | S | `info`, `low`, `medium`, `high`, `critical` |
| `title` | S | one line |
| `summary` | S | Markdown, <= 4000 chars |
| `details` | S | JSON string, free-form |
| `source` | S | `github-actions`, `codepipeline`, `step-functions`, `ops-api`, `demo-codebuild` |
| `created_at` | S | ISO-8601 UTC |
| `ttl` | N | epoch seconds |

Usage counter item (chat daily cap): `pk=USAGE`, `sk=chat#<YYYY-MM-DD>`, attribute `count` (N), atomic `ADD`.

Remediation lock item: `pk=LOCK`, `sk=remediation`, attribute `locked_until` (N, epoch). Taken with a conditional
`UpdateItem` right before `ecs:UpdateService`, so several alarms from one outage can never remediate in parallel.

## Lambda environment variables (all functions get all of these)

`PROJECT`, `EVENTS_TABLE`, `SNS_TOPIC_ARN`, `MODEL_FAST`, `MODEL_DEEP`, `OPS_KEY_PARAM`, `CHAOS_KEY_PARAM`,
`DEMO_STATE_PARAM`, `DEMO_CODEBUILD_PROJECT`, `PIPELINE_NAME`, `ECS_CLUSTER`, `ECS_SERVICE`,
`ALARM_PREFIX`, `CHAT_DAILY_LIMIT` (default `150`), `AUTO_REMEDIATE` (`true`/`false`),
`MAX_DESIRED_COUNT` (default `4`), `BUDGET_NAME`, `APP_LOG_GROUP` (`/aiops/demo/app`).

## Python package `aiops` (`src/aiops`)

One package; one Lambda zip; several handlers.

| Handler | Purpose |
|---|---|
| `aiops.api.handler` | Ops API behind CloudFront (`/api/*`) |
| `aiops.incident.collect` | Step Functions: gather alarm context |
| `aiops.incident.analyze` | Step Functions: Claude RCA |
| `aiops.incident.remediate` | Step Functions: allow-listed remediation |
| `aiops.incident.record` | Step Functions: write event + SNS email |

CLI (used in CI): `python -m aiops.cli <command>`

* `plan-review --plan plan.json [--checkov checkov.json] [--layer platform] --out-md review.md --out-json review.json [--fail-on critical]`
* `drift-doctor --plan drift.json --layer platform --out-md drift.md [--record]`
* `record-event --type deploy --severity info --title "..." --summary-file x.md --source codepipeline`

Every AI call must degrade gracefully: if Bedrock fails (no access, throttled, no credentials) the
command still produces a deterministic rule-based result and says "AI unavailable" in the output.
CLI exit code is non-zero only for `--fail-on` matches or bad input.

### Plan review JSON (`review.json`)

```json
{"layer": "platform", "risk_score": 0, "risk_level": "low|medium|high|critical",
 "verdict": "approve|needs_human|block",
 "counts": {"create": 0, "update": 0, "delete": 0, "replace": 0},
 "summary": "markdown", "findings": [{"severity": "high", "resource": "aws_x.y", "issue": "...", "fix": "..."}],
 "security": {"checkov_failed": 0, "top": ["CKV_AWS_..."]},
 "cost_impact": "markdown, rough monthly delta", "ai": {"model": "...", "used": true}}
```
Deterministic rules always apply on top of the AI: any delete/replace of a stateful resource
(S3 bucket, DynamoDB table, ECR repo, KMS key) forces at least `high`; IAM policy with `"*"` action forces at least `medium`.

### Incident flow (Step Functions input = EventBridge "CloudWatch Alarm State Change" event)

`Collect` returns `{"incident_id", "alarm": {name, reason, metric, state, time}, "context": {...}}`
`Analyze` adds `"analysis": {"root_cause", "confidence" (0-1), "severity", "evidence": [], "recommended_action": "none|scale_out|rollback|force_new_deployment", "action_params": {}, "summary_markdown", "auto_remediate_allowed": bool}`
`Remediate` adds `"remediation": {"action", "status": "done|skipped|failed", "detail"}`
`Record` writes `incident` (and `remediation`) events, publishes SNS, returns `{"incident_id", "event_ids": []}`.

Remediation guardrails (enforced in code, not prompt): only the 3 actions above; only on `ECS_CLUSTER`/`ECS_SERVICE`;
`scale_out` caps desired count at `MAX_DESIRED_COUNT`; `rollback` only to the previous ACTIVE task definition revision of the same family;
nothing runs if `AUTO_REMEDIATE != "true"` or `confidence < 0.7`; at most one remediation per 10 minutes (checked via events table).

## Ops API (Lambda Function URL behind CloudFront, path prefix `/api`)

CloudFront uses Origin Access Control (SigV4) to the Function URL. **Every POST from the browser must send
`x-amz-content-sha256: <hex sha256 of body>`** (OAC requirement for Lambda URLs).
Auth header for protected routes: `x-ops-key: <value of /aiops/ops-api-key>`. Compare in constant time.

| Route | Auth | Response |
|---|---|---|
| `GET /api/health` | public | `{"ok": true, "version": "..."}` |
| `GET /api/status` | public | `{"demo": <demo state + "service": {desired, running, pending, task_definition, deployments:[{status, rollout_state, created_at, task_definition}]} or null>, "pipeline": {"name", "latest": {"status", "started_at", "commit"}} or null, "budget": {"limit", "actual", "forecast"} or null, "models": {"fast", "deep"}, "auto_remediate": bool}` |
| `GET /api/events?limit=50&type=incident` | public | `{"events": [event...]}` (newest first, `details` parsed to object) |
| `POST /api/chat` `{"messages":[{"role":"user|assistant","content":"text"}]}` | key | `{"reply": "markdown", "tool_calls": [{"name","input"}], "usage": {"input_tokens","output_tokens"}, "remaining_today": n}` |
| `POST /api/chaos` `{"mode":"errors|latency|cpu|crash","duration_seconds":120}` | key | `{"ok": true, "detail": "..."}` proxies to app `POST <demo url>/chaos/<mode>` with header `x-chaos-key` |
| `POST /api/demo` `{"action":"up|down","hours":2}` | key | `{"ok": true, "build_id": "..."}` starts CodeBuild `aiops-demo` (hours clamped 1..4) |
| `POST /api/auth/check` | key | `{"ok": true}` |

Errors: `{"error": "message"}` with 400/401/403/404/429/500/502. 429 when chat daily cap reached.

ChatOps tools (all read-only, Bedrock Converse `toolConfig`): `get_service_status`, `get_metrics` (ALB + ECS, last N minutes),
`query_logs` (CloudWatch Logs Insights on `APP_LOG_GROUP`), `list_events` (events table), `get_demo_state`,
`get_pipeline_status`, `get_budget`. Max 6 tool round-trips per request, max 1024 output tokens.

## Demo app (`app/`)

Container on port **8080**, Python 3.13-slim, non-root, JSON logs to stdout.

| Route | Notes |
|---|---|
| `GET /` | branded HTML page: version, task id, AZ (from ECS metadata v4), uptime, live chaos status |
| `GET /health` | `200 {"status":"ok"}` (returns 503 while chaos `crash` is pending) |
| `GET /api/info` | JSON: version, task_arn, az, started_at, chaos state |
| `POST /chaos/errors` | for `duration_seconds`, ~70% of `GET /` and `/api/info` return 500 |
| `POST /chaos/latency` | for `duration_seconds`, add 2–4 s delay |
| `POST /chaos/cpu` | burn CPU for `duration_seconds` |
| `POST /chaos/crash` | health fails, then process exits after 5 s |

Chaos routes require header `x-chaos-key` equal to env `CHAOS_KEY` (injected from SSM). Env `APP_VERSION` = image tag.
Body `{"duration_seconds": n}` clamped 10..600, default 120.

## Dashboard (`dashboard/`)

Static files only (no build step), uploaded to S3 and served by CloudFront at `/`. Calls the Ops API at relative `/api/...`.
Stores the ops key in `sessionStorage` only. Must work read-only without a key (status + event feed visible to recruiters).
