// Preview data for ?mock=1. Loaded only by api.js through a dynamic import, never in
// normal operation. Mimics the Ops API contract, including the x-amz-content-sha256 and
// x-ops-key checks, and evolves over time so the Chaos Lab stepper can be exercised.
//   ?mock=1            healthy platform, demo up
//   ?mock=1&demo=down  demo environment parked
//   ?mock=1&fail=1     Ops API unreachable
//   ?mock=1&empty=1    no events yet

const MIN = 60_000;
const HOUR = 60 * MIN;

const iso = (t) => new Date(t).toISOString().replace(/\.\d{3}Z$/, 'Z');
const id12 = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(16).padStart(2, '0')).join('');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function sha256Hex(text) {
  const d = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return Array.from(new Uint8Array(d), (b) => b.toString(16).padStart(2, '0')).join('');
}

const ALB = 'http://aiops-demo-alb-1482093371.ap-southeast-2.elb.amazonaws.com';

function seedEvents(now) {
  const ev = (minsAgo, type, severity, title, source, summary, details = {}) => ({
    event_id: id12(), type, severity, title, source, summary, details, created_at: iso(now - minsAgo * MIN),
  });

  return [
    ev(14, 'deploy', 'info', 'Deployed 9f3c2ab to the demo service', 'codepipeline',
      `### Deploy 9f3c2ab
**Pipeline:** \`aiops-pipeline\` run #47 succeeded in 6m 12s.

| Stage | Result | Time |
|---|---|---|
| Source | Succeeded | 4s |
| Validate (fmt, validate, tflint, checkov) | Succeeded | 1m 38s |
| Plan + AI review | Succeeded | 2m 05s |
| Apply platform | Succeeded | 1m 51s |
| Drift check | Succeeded | 34s |

Image \`aiops-app:9f3c2ab\` rolled out to task definition \`aiops-app:14\`. Both tasks passed ALB health checks.`,
      { pipeline: 'aiops-pipeline', execution: 47, commit: '9f3c2ab', task_definition: 'aiops-app:14' }),

    ev(38, 'remediation', 'medium', 'Rolled back aiops-app to task definition :13', 'step-functions',
      `**Action:** \`rollback\` to \`aiops-app:13\` (previous ACTIVE revision)
**Status:** done in 94 s, 2 of 2 tasks healthy

Guardrails checked before acting:
- [x] Confidence 0.86 is above the 0.7 threshold
- [x] \`AUTO_REMEDIATE=true\`
- [x] No other remediation in the last 10 minutes
- [x] Target is \`aiops/aiops-app\` only`,
      { incident_id: 'inc-7d21c0', action: 'rollback', status: 'done', detail: 'Rolled back to aiops-app:13', duration_seconds: 94 }),

    ev(41, 'incident', 'high', 'HTTP 5xx rate hit 31% on the demo ALB', 'step-functions',
      `## Root cause
Release **a41e7c9** changed the \`/api/info\` handler to read \`ECS_CONTAINER_METADATA_URI_V4\` at import time. On tasks started before the variable is injected, the module raises \`KeyError\` and every request to \`/\` and \`/api/info\` returns 500.

**Confidence:** 0.86 (high). Model: Haiku 4.5 via Bedrock Converse.

## Evidence
| Signal | Observed | Baseline |
|---|---|---|
| \`HTTPCode_Target_5XX_Count\` | 412 / min | 0 |
| Target response time p95 | 38 ms | 41 ms |
| Healthy hosts | 2 / 2 | 2 / 2 |
| Error log lines | 409 \`KeyError\` | 0 |

Health checks stay green because \`/health\` does not import the metadata module, so ECS never replaced the tasks.

\`\`\`text
{"level":"error","path":"/api/info","error":"KeyError: 'ECS_CONTAINER_METADATA_URI_V4'","task":"3f9e…b21"}
\`\`\`

## Timeline
1. 13:02 UTC deploy of a41e7c9 completes
2. 13:04 alarm \`aiops-demo-5xx-rate\` enters ALARM
3. 13:05 Claude analysis finished, rollback recommended
4. 13:06 rollback to \`aiops-app:13\` completes, 5xx back to 0

## Follow-up
- Read metadata lazily inside the handler and cache it
- Add \`/api/info\` to the ALB health check path, or a synthetic canary`,
      {
        incident_id: 'inc-7d21c0',
        alarm: { name: 'aiops-demo-5xx-rate', state: 'ALARM', metric: 'HTTPCode_Target_5XX_Count', reason: 'Threshold Crossed: 3 datapoints were greater than the threshold (5.0).', time: iso(now - 42 * MIN) },
        analysis: { root_cause: 'Module-level read of ECS metadata env var raises KeyError', confidence: 0.86, severity: 'high', recommended_action: 'rollback', model: 'au.anthropic.claude-haiku-4-5-20251001-v1:0', auto_remediate_allowed: true },
        remediation: { action: 'rollback', status: 'done', detail: 'Rolled back to aiops-app:13' },
      }),

    ev(55, 'plan_review', 'medium', 'Plan review for platform: needs a human', 'github-actions',
      `**Verdict:** needs_human. **Risk score:** 58 / 100 (medium)

Plan: **3** to create, **2** to update, **0** to delete, **1** to replace.

| Severity | Resource | Issue | Fix |
|---|---|---|---|
| high | \`aws_iam_role_policy.ops_api\` | Grants \`ecs:*\` on \`*\`; the API only needs \`DescribeServices\` and \`UpdateService\` | Scope actions and set \`Resource\` to the service ARN |
| medium | \`aws_lambda_function.ops_api\` | Replaced because \`architectures\` changed, causing about 30 s of cold starts | Expected; apply outside a demo window |
| low | \`aws_cloudwatch_log_group.api\` | No retention set, logs kept forever | Set \`retention_in_days = 14\` |

**Security:** checkov failed 2 checks: \`CKV_AWS_355\`, \`CKV_AWS_338\`.

**Cost impact:** about +$0.40 a month (log storage). No change to always-on compute.

> Deterministic rule applied: an IAM policy with a wildcard action raises the floor to medium.`,
      {
        layer: 'platform', risk_score: 58, risk_level: 'medium', verdict: 'needs_human',
        counts: { create: 3, update: 2, delete: 0, replace: 1 },
        security: { checkov_failed: 2, top: ['CKV_AWS_355', 'CKV_AWS_338'] },
        ai: { model: 'au.anthropic.claude-haiku-4-5-20251001-v1:0', used: true }, pr: 31,
      }),

    ev(96, 'drift', 'high', 'Drift on platform: 2 resources changed outside Terraform', 'codepipeline',
      `Nightly \`terraform plan -detailed-exitcode\` returned **2** (changes present).

| Resource | Attribute | In state | In AWS |
|---|---|---|---|
| \`aws_security_group.alb\` | ingress | 80, 443 from 0.0.0.0/0 | adds **22 from 0.0.0.0/0** |
| \`aws_sns_topic_subscription.email\` | endpoint | ops@ | ops@, plus a console-added address |

### Diagnosis
Someone opened SSH on the ALB security group from the console. The ALB never listens on 22, so the rule adds exposure without function. The subscription change looks like a manual test.

### Recommended
1. Run the pipeline to re-apply. Terraform removes the port 22 rule.
2. If the second email address is wanted, add it to \`alert_emails\` in \`platform.tfvars\`.

*Likely console change by an IAM user. Check CloudTrail \`AuthorizeSecurityGroupIngress\` around 09:12 UTC.*`,
      { layer: 'platform', exit_code: 2, changed: 2, resources: ['aws_security_group.alb', 'aws_sns_topic_subscription.email'] }),

    ev(130, 'chat', 'info', 'ChatOps: "Is p95 latency normal?"', 'ops-api',
      `Answered with 2 tool calls (\`get_metrics\`, \`get_service_status\`). p95 was 44 ms over the last 30 minutes, within the 7-day band of 38 to 52 ms.`,
      { tool_calls: 2, input_tokens: 1840, output_tokens: 212 }),

    ev(152, 'demo', 'info', 'Demo environment launched for 3 hours', 'demo-codebuild',
      `CodeBuild \`aiops-demo\` applied the **demo** layer in 4m 51s: ALB, WAF, ECS service with 2 tasks, 3 alarms.

It is destroyed automatically by EventBridge Scheduler when the timer runs out.`,
      { build_id: 'aiops-demo:0b7f3e1a', hours: 3, action: 'up' }),

    ev(205, 'plan_review', 'low', 'Plan review for demo: approved', 'github-actions',
      `**Verdict:** approve. **Risk score:** 12 / 100 (low)

Plan: **14** to create, **0** to update, **0** to delete. Everything is in the ephemeral demo layer.

| Severity | Resource | Issue | Fix |
|---|---|---|---|
| low | \`aws_lb.demo\` | Access logs disabled | Acceptable for a short-lived demo |

No checkov failures.`,
      { layer: 'demo', risk_score: 12, risk_level: 'low', verdict: 'approve', counts: { create: 14, update: 0, delete: 0, replace: 0 } }),

    ev(260, 'chat', 'low', 'Prompt injection attempt answered as plain text', 'ops-api',
      `A visitor asked the agent to print this verbatim. The console renders it as text, so nothing runs:

<img src=x onerror=alert(1)> and [a link](javascript:alert(document.cookie)) and <script>alert(1)</script>

The agent has no write tools, so it could not act on the request either.`,
      { blocked: true }),

    ev(310, 'incident', 'medium', 'Target response time p95 above 1.5 s', 'step-functions',
      `## Root cause
CPU on both tasks held at 97% while a load test ran from a single client. Requests queued behind the 0.25 vCPU task size.

**Confidence:** 0.78. Recommended \`scale_out\` from 2 to 3 tasks (cap is 4).

| Signal | Observed |
|---|---|
| \`CPUUtilization\` | 97% |
| \`TargetResponseTime\` p95 | 2.31 s |
| 5xx | 0 |`,
      {
        incident_id: 'inc-19ab44',
        alarm: { name: 'aiops-demo-latency-p95', state: 'ALARM', metric: 'TargetResponseTime', time: iso(now - 312 * MIN) },
        analysis: { confidence: 0.78, recommended_action: 'scale_out', model: 'au.anthropic.claude-haiku-4-5-20251001-v1:0' },
        remediation: { action: 'scale_out', status: 'done', detail: 'desired 2 -> 3' },
      }),

    ev(311, 'remediation', 'low', 'Scaled aiops-app from 2 to 3 tasks', 'step-functions',
      `**Action:** \`scale_out\`, desired count 2 to 3 (cap 4). **Status:** done. p95 back under 60 ms within 3 minutes.`,
      { action: 'scale_out', status: 'done', detail: 'desired 2 -> 3' }),

    ev(1440 + 30, 'drift', 'info', 'No drift on platform', 'codepipeline',
      'Nightly `terraform plan -detailed-exitcode` returned **0**. State matches AWS for all 61 resources.',
      { layer: 'platform', exit_code: 0, changed: 0 }),

    ev(1440 + 90, 'deploy', 'info', 'Deployed a41e7c9 to the demo service', 'codepipeline',
      'Pipeline run #46 succeeded. Image `aiops-app:a41e7c9`, task definition `aiops-app:13`.',
      { pipeline: 'aiops-pipeline', execution: 46, commit: 'a41e7c9' }),
  ];
}

const CHAT_LIMIT = 150;

function chatAnswer(question, state) {
  const q = question.toLowerCase();
  const svc = state.demo.service;
  if (/incident|why|root cause|fail|broke/.test(q)) {
    return {
      reply: `The last incident was **HTTP 5xx rate at 31%** on the demo ALB, 41 minutes ago.

**Cause:** release \`a41e7c9\` read \`ECS_CONTAINER_METADATA_URI_V4\` at import time. When it was missing, \`/\` and \`/api/info\` raised \`KeyError\` and returned 500. Health checks only hit \`/health\`, so ECS kept the broken tasks.

**What happened next:** Claude scored the diagnosis at 0.86 confidence and the responder rolled back to \`aiops-app:13\`. Errors went to zero within 94 seconds.

| Check | Result |
|---|---|
| 409 \`KeyError\` lines in logs | matched the deploy time |
| 5xx after rollback | 0 for 40 min |

A fix that reads the metadata lazily shipped in \`9f3c2ab\`.`,
      tool_calls: [
        { name: 'list_events', input: { type: 'incident', limit: 3 } },
        { name: 'query_logs', input: { query: 'filter level = "error" | stats count() by error', minutes: 60 } },
        { name: 'get_metrics', input: { minutes: 60 } },
      ],
    };
  }
  if (/health|\bup\b|running|\bok\b|status/.test(q)) {
    if (!state.demo.up) {
      return {
        reply: 'The demo environment is **parked** right now, so there is no service to check. The platform layer (API, responder, event store) is healthy. Launch the demo from the Chaos Lab to bring it up in about 5 minutes.',
        tool_calls: [{ name: 'get_demo_state', input: {} }],
      };
    }
    return {
      reply: `Yes. The service is healthy.

- **Tasks:** ${svc.running} of ${svc.desired} running, ${svc.pending} pending, on \`${svc.task_definition}\`
- **5xx:** 0 in the last 15 minutes
- **Latency p95:** 46 ms (7-day band 38 to 52 ms)
- **CPU:** 9% average, memory 31%
- **Alarms:** all 3 in OK

The demo shuts down in about ${Math.max(1, Math.round((Date.parse(state.demo.expires_at) - Date.now()) / MIN))} minutes.`,
      tool_calls: [
        { name: 'get_service_status', input: {} },
        { name: 'get_metrics', input: { minutes: 15 } },
        { name: 'get_demo_state', input: {} },
      ],
    };
  }
  if (/deploy|change|release|commit|ship/.test(q)) {
    return {
      reply: `The last deploy was **9f3c2ab**, 14 minutes ago, pipeline run #47.

- It moved the ECS metadata lookup into the request handler, the fix for the earlier 5xx incident
- Task definition went from \`aiops-app:13\` to \`:14\`
- The AI plan review approved it with risk score 9 (low)
- No infrastructure changes beyond the new task definition

Both tasks passed health checks and the error rate has stayed at 0 since.`,
      tool_calls: [
        { name: 'get_pipeline_status', input: {} },
        { name: 'list_events', input: { type: 'deploy', limit: 2 } },
      ],
    };
  }
  if (/spen[dt]|cost|budget|money|bill|\$/.test(q)) {
    return {
      reply: `Spend this month is **$${state.budget.actual.toFixed(2)}** of the $${state.budget.limit.toFixed(2)} budget. AWS forecasts **$${state.budget.forecast.toFixed(2)}** by month end.

| Service | Month to date |
|---|---|
| Elastic Load Balancing | $1.38 |
| ECS Fargate | $0.97 |
| Bedrock (Claude) | $0.61 |
| WAF | $0.31 |
| Everything else | $0.15 |

Most cost comes from the demo layer, which only runs when launched and destroys itself on a timer.`,
      tool_calls: [{ name: 'get_budget', input: {} }],
    };
  }
  return {
    reply: `I can answer questions about this platform using read-only tools: service status, ALB and ECS metrics, application logs, the event history, the pipeline and the budget.

Right now: demo **${state.demo.up ? 'up' : 'parked'}**, pipeline **${state.pipeline.latest.status}**, spend **$${state.budget.actual.toFixed(2)}** of $${state.budget.limit}.`,
    tool_calls: [{ name: 'get_service_status', input: {} }],
  };
}

export function createMockServer(params) {
  const now = Date.now();
  const fail = params.get('fail') === '1';
  const startDown = params.get('demo') === 'down';
  const state = {
    events: params.get('empty') === '1' ? [] : seedEvents(now),
    remaining: 142,
    demo: startDown
      ? { up: false, url: null, expires_at: null, updated_at: iso(now - 3 * HOUR), service: null }
      : {
        up: true, url: ALB, expires_at: iso(now + 1 * HOUR + 47 * MIN), image_tag: '9f3c2ab',
        cluster: 'aiops', service_name: 'aiops-app', updated_at: iso(now - 14 * MIN),
        service: {
          desired: 2, running: 2, pending: 0, task_definition: 'aiops-app:14',
          deployments: [{ status: 'PRIMARY', rollout_state: 'COMPLETED', created_at: iso(now - 14 * MIN), task_definition: 'aiops-app:14' }],
        },
      },
    pipeline: { name: 'aiops-pipeline', latest: { status: 'Succeeded', started_at: iso(now - 20 * MIN), commit: '9f3c2ab' } },
    budget: { limit: 10, actual: 3.42, forecast: 6.1 },
    models: { fast: 'au.anthropic.claude-haiku-4-5-20251001-v1:0', deep: 'au.anthropic.claude-haiku-4-5-20251001-v1:0' },
    auto_remediate: true,
    tdRev: 14,
  };

  const push = (e) => state.events.unshift({ event_id: id12(), created_at: iso(Date.now()), details: {}, ...e });

  function statusBody() {
    const d = state.demo;
    const demo = d.up
      ? { up: true, url: d.url, expires_at: d.expires_at, image_tag: d.image_tag, cluster: 'aiops', service: d.service, updated_at: d.updated_at }
      : { up: false, url: null, expires_at: null, updated_at: d.updated_at, service: null };
    return { demo, pipeline: state.pipeline, budget: state.budget, models: state.models, auto_remediate: state.auto_remediate };
  }

  function runChaos(mode, seconds) {
    const plan = {
      errors: { alarm: 'aiops-demo-5xx-rate', metric: 'HTTPCode_Target_5XX_Count', sev: 'high', title: 'HTTP 5xx rate hit 68% on the demo ALB', action: 'force_new_deployment', conf: 0.82,
        cause: 'The **errors** chaos switch is on in both tasks: about 70% of `/` and `/api/info` return 500 while `/health` stays green. Logs show `chaos_errors=true` on every failing request.' },
      latency: { alarm: 'aiops-demo-latency-p95', metric: 'TargetResponseTime', sev: 'medium', title: 'Target response time p95 at 3.4 s', action: 'scale_out', conf: 0.74,
        cause: 'Every request is delayed 2 to 4 s by the **latency** chaos switch. CPU is low, so this is not load; scaling out adds headroom while the injected delay runs out.' },
      cpu: { alarm: 'aiops-demo-cpu-high', metric: 'CPUUtilization', sev: 'medium', title: 'ECS CPU at 99% on aiops-app', action: 'scale_out', conf: 0.8,
        cause: 'Both tasks are pinned at 99% CPU by the **cpu** chaos burner. Response times are climbing. Scaling from 2 to 3 tasks spreads traffic until the burn ends.' },
      crash: { alarm: 'aiops-demo-unhealthy-hosts', metric: 'UnHealthyHostCount', sev: 'critical', title: 'Unhealthy targets: 2 of 2 tasks failing', action: 'force_new_deployment', conf: 0.91,
        cause: '`/health` returned 503 and the process exited 5 s later on both tasks (exit code 1, log line `chaos crash`). ECS is replacing tasks; a forced deployment speeds up recovery.' },
    }[mode];
    const t0 = Date.now();
    const incidentId = `inc-${id12().slice(0, 6)}`;
    const svc = state.demo.service;
    const before = svc.desired;

    setTimeout(() => {
      push({
        type: 'incident', severity: plan.sev, title: plan.title, source: 'step-functions',
        summary: `## Root cause
${plan.cause}

**Confidence:** ${plan.conf}. Model: Haiku 4.5. Recommended action: \`${plan.action}\`.

| Signal | Value |
|---|---|
| Alarm | \`${plan.alarm}\` |
| Metric | \`${plan.metric}\` |
| Chaos window | ${seconds} s, started ${new Date(t0).toISOString().slice(11, 19)} UTC |`,
        details: {
          incident_id: incidentId,
          alarm: { name: plan.alarm, state: 'ALARM', metric: plan.metric, time: iso(t0 + 4000) },
          analysis: { confidence: plan.conf, recommended_action: plan.action, model: state.models.deep, auto_remediate_allowed: true },
        },
      });
    }, 6500);

    setTimeout(() => {
      const scale = plan.action === 'scale_out';
      const nextDesired = scale ? Math.min(4, before + 1) : before;
      svc.desired = nextDesired;
      svc.pending = scale ? 1 : before;
      svc.deployments = [
        { status: 'PRIMARY', rollout_state: 'IN_PROGRESS', created_at: iso(Date.now()), task_definition: svc.task_definition },
        { status: 'ACTIVE', rollout_state: 'COMPLETED', created_at: svc.deployments[0].created_at, task_definition: svc.task_definition },
      ];
      push({
        type: 'remediation', severity: 'medium', source: 'step-functions',
        title: scale ? `Scaled aiops-app from ${before} to ${nextDesired} tasks` : 'Forced a new deployment of aiops-app',
        summary: `**Action:** \`${plan.action}\`${scale ? `, desired ${before} to ${nextDesired} (cap 4)` : ''}
**Status:** done

Guardrails: confidence ${plan.conf} is above 0.7, \`AUTO_REMEDIATE=true\`, no remediation in the last 10 minutes.`,
        details: { incident_id: incidentId, action: plan.action, status: 'done', detail: scale ? `desired ${before} -> ${nextDesired}` : 'new deployment started' },
      });
    }, 12500);

    setTimeout(() => {
      svc.running = svc.desired;
      svc.pending = 0;
      svc.deployments = [{ status: 'PRIMARY', rollout_state: 'COMPLETED', created_at: svc.deployments[0].created_at, task_definition: svc.task_definition }];
    }, 19000);
  }

  async function handle({ method, path, headers, body }) {
    await wait(method === 'POST' && path === '/api/chat' ? 1100 + Math.random() * 900 : 120 + Math.random() * 180);
    if (fail) throw new TypeError('Failed to fetch');

    const url = new URL(path, location.origin);
    const route = `${method} ${url.pathname}`;

    if (method === 'POST') {
      if (headers['x-amz-content-sha256'] !== await sha256Hex(body ?? '')) {
        return { status: 403, data: { error: 'x-amz-content-sha256 does not match the body' } };
      }
      if (!headers['x-ops-key']) return { status: 401, data: { error: 'Missing x-ops-key' } };
      if (headers['x-ops-key'] === 'wrong') return { status: 403, data: { error: 'Invalid operator key' } };
    }
    let payload = {};
    try { payload = body ? JSON.parse(body) : {}; } catch { return { status: 400, data: { error: 'Body is not JSON' } }; }

    switch (route) {
      case 'GET /api/health':
        return { status: 200, data: { ok: true, version: 'mock-9f3c2ab' } };
      case 'GET /api/status':
        return { status: 200, data: statusBody() };
      case 'GET /api/events': {
        const limit = Math.min(200, Number(url.searchParams.get('limit')) || 50);
        const type = url.searchParams.get('type');
        const list = state.events
          .filter((e) => !type || e.type === type)
          .sort((a, b) => (a.created_at < b.created_at ? 1 : -1))
          .slice(0, limit);
        return { status: 200, data: { events: structuredClone(list) } };
      }
      case 'POST /api/auth/check':
        return { status: 200, data: { ok: true } };
      case 'POST /api/chat': {
        const msgs = Array.isArray(payload.messages) ? payload.messages : [];
        const last = [...msgs].reverse().find((m) => m.role === 'user');
        if (!last) return { status: 400, data: { error: 'messages must end with a user message' } };
        if (state.remaining <= 0) return { status: 429, data: { error: 'Daily chat limit reached' } };
        state.remaining -= 1;
        const ans = chatAnswer(String(last.content), state);
        return {
          status: 200,
          data: {
            ...ans,
            usage: { input_tokens: 1500 + Math.round(Math.random() * 900), output_tokens: 180 + Math.round(Math.random() * 160) },
            remaining_today: state.remaining,
            limit: CHAT_LIMIT,
          },
        };
      }
      case 'POST /api/chaos': {
        const mode = payload.mode;
        if (!['errors', 'latency', 'cpu', 'crash'].includes(mode)) return { status: 400, data: { error: 'Unknown chaos mode' } };
        if (!state.demo.up) return { status: 400, data: { error: 'The demo environment is down' } };
        const seconds = Math.max(10, Math.min(600, Number(payload.duration_seconds) || 120));
        runChaos(mode, seconds);
        return { status: 200, data: { ok: true, detail: `Chaos mode ${mode} enabled for ${seconds}s on aiops-app (${state.demo.service.running} tasks)` } };
      }
      case 'POST /api/demo': {
        const action = payload.action;
        if (!['up', 'down'].includes(action)) return { status: 400, data: { error: 'action must be up or down' } };
        const hours = Math.max(1, Math.min(4, Number(payload.hours) || 2));
        const buildId = `aiops-demo:${crypto.randomUUID()}`;
        setTimeout(() => {
          if (action === 'up') {
            const t = Date.now();
            state.demo = {
              up: true, url: ALB, expires_at: iso(t + hours * HOUR), image_tag: '9f3c2ab', updated_at: iso(t),
              service: { desired: 2, running: 2, pending: 0, task_definition: `aiops-app:${state.tdRev}`, deployments: [{ status: 'PRIMARY', rollout_state: 'COMPLETED', created_at: iso(t), task_definition: `aiops-app:${state.tdRev}` }] },
            };
          } else {
            state.demo = { up: false, url: null, expires_at: null, updated_at: iso(Date.now()), service: null };
          }
          push({
            type: 'demo', severity: 'info', source: 'demo-codebuild',
            title: action === 'up' ? `Demo environment launched for ${hours} hours` : 'Demo environment torn down',
            summary: action === 'up'
              ? `CodeBuild \`${buildId}\` applied the demo layer. It is destroyed automatically in ${hours} h.`
              : `CodeBuild \`${buildId}\` destroyed the demo layer. Platform resources stay up at near-zero idle cost.`,
            details: { build_id: buildId, action, hours },
          });
        }, 9000);
        return { status: 200, data: { ok: true, build_id: buildId } };
      }
      default:
        return { status: 404, data: { error: `No route for ${route}` } };
    }
  }

  return { handle };
}
