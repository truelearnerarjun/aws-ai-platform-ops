# aiops-app (demo workload)

A small, **stdlib-only** Python 3.13 web service that runs on ECS Fargate behind the demo ALB.
Its chaos endpoints break it on purpose, so CloudWatch alarms fire and the AI SRE
(Step Functions + Claude on Bedrock) can diagnose and remediate the incident.
It needs no third-party packages, so there is no `requirements.txt`.

## Routes

| Route | Behavior |
|---|---|
| `GET /` | Dark status page: version, task, AZ, uptime, requests, live chaos state (polls `/api/info` every 5 s) |
| `GET /health` | `200 {"status":"ok"}`; `503` once `crash` is armed. Unaffected by `errors` and `latency` chaos |
| `GET /api/info` | `version, task_arn, task_id, az, cluster, started_at, uptime_seconds, requests, chaos` |
| `POST /chaos/errors` | ~70% of `GET /` and `GET /api/info` return 500 for `duration_seconds` |
| `POST /chaos/latency` | `GET /` and `GET /api/info` sleep 2 to 4 s for `duration_seconds` |
| `POST /chaos/cpu` | Saturates the task's CPU (niced child processes) for `duration_seconds` |
| `POST /chaos/crash` | `/health` returns 503 immediately; the process exits with code 1 after 5 s |

Chaos routes need the header `x-chaos-key: $CHAOS_KEY`. A missing header returns 401 and a wrong key returns 403.
If `CHAOS_KEY` is unset, every chaos request returns 403.
The body is `{"duration_seconds": n}`. The value is clamped to 10..600 (default 120), and malformed JSON returns 400.
On success a chaos route returns `{"ok":true,"detail":"...","mode":"...","duration_seconds":n,"until":"ISO"}`.
For `crash` it returns `exit_at` instead of `duration_seconds` and `until`.

`chaos` in `/api/info`:
```json
{"active": true, "modes": ["errors"],
 "errors": {"until": "2026-12-16T10:02:00.000Z", "remaining_seconds": 87},
 "latency": null, "cpu": null, "crash": null}
```
`crash`, when set, is `{"exit_at": "...", "remaining_seconds": n}`.

## Environment

| Var | Default | Purpose |
|---|---|---|
| `APP_VERSION` | `dev` | Image tag shown in the UI, in `/api/info` and in the `X-Version` header |
| `CHAOS_KEY` | (empty) | Chaos auth key, injected from SSM `/aiops/chaos-key`. When empty, chaos is disabled |
| `PORT` | `8080` | Listen port |
| `ECS_CONTAINER_METADATA_URI_V4` | set by ECS | Task ARN and AZ. When it is absent, the app shows `local` |

## Logs

The app writes one JSON object per line to stdout.
Each request logs `ts, level, msg:"request", method, path, status, latency_ms, chaos, ua`.
Each chaos activation logs at `level:"warning"` with `event:"chaos"`, plus `chaos` (the mode), `duration_seconds` and `until`.
A crash logs `level:"critical", event:"chaos", exit_code:1` just before the process exits.

Example Logs Insights query:
```
fields @timestamp, path, status, latency_ms, chaos | filter msg = "request" and status >= 500 | stats count() by bin(1m)
```

## Lifecycle

On SIGTERM the app stops accepting connections, finishes in-flight requests, kills any CPU burners and exits 0.
A watchdog forces the exit after 9 s.

## Run

```bash
python -m pytest -q -p no:cacheprovider tests          # from app/
docker build -t aiops-app:local .
docker run --rm -p 8080:8080 -e CHAOS_KEY=dev -e APP_VERSION=local aiops-app:local
curl -X POST localhost:8080/chaos/errors -H 'x-chaos-key: dev' -d '{"duration_seconds":60}'
```
