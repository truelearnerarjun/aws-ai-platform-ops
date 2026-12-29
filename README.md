# AWS AI Platform Ops

**An AWS platform that explains and repairs itself.** Terraform builds every layer. Claude on Amazon Bedrock reviews each
infrastructure plan before it applies, explains configuration drift and who caused it, and runs the incident response when an
alarm fires: it collects the evidence, finds the root cause and applies a guarded fix, with no human in the loop.
The same app also ships as a hardened **Helm chart**, and every PR tests on a real Kubernetes cluster that it heals itself:
a crashed pod must restart while traffic keeps flowing, and a broken release must roll back on its own.

[![CI](https://github.com/truelearnerarjun/aws-ai-platform-ops/actions/workflows/ci.yml/badge.svg)](https://github.com/truelearnerarjun/aws-ai-platform-ops/actions/workflows/ci.yml)
[![Drift doctor](https://github.com/truelearnerarjun/aws-ai-platform-ops/actions/workflows/drift.yml/badge.svg)](https://github.com/truelearnerarjun/aws-ai-platform-ops/actions/workflows/drift.yml)
![Terraform](https://img.shields.io/badge/Terraform-1.14-7B42BC?logo=terraform)
![AWS](https://img.shields.io/badge/AWS-ECS%20Fargate%20%7C%20Bedrock%20%7C%20Step%20Functions-FF9900?logo=amazonaws)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Helm%20%7C%20kind%20%7C%20EKS-326CE5?logo=kubernetes&logoColor=white)
![Checkov](https://img.shields.io/badge/Checkov-691%20passed%2C%200%20failed-2ea44f)

![AI Ops Console](docs/screenshots/dashboard-desktop.png)

> Started as a capstone (one VPC, two EC2 instances, an ALB and a CodePipeline). Rebuilt as a multi-layer platform with
> AI-driven operations, zero long-lived credentials and an idle cost of about $0.

## What it does

| | Capability | How |
|---|---|---|
| 🧠 | **AI plan review on every change** | Every PR and pipeline run: `terraform plan` → Checkov on the plan → Claude scores risk 0–100, lists findings with fixes and estimates cost impact. Posted as a sticky PR comment; a **critical** verdict stops the pipeline before the human approval gate. Hard-coded rules (deleting a stateful resource, `"*"` IAM actions, internet-open admin ports) set a floor the AI can raise but never lower. |
| 🩺 | **Drift doctor** | Every 6 h: `terraform plan -refresh-only -detailed-exitcode` per layer. On drift, Claude explains what changed, CloudTrail shows **who** changed it, and it recommends *revert* (re-apply) or *adopt* (update code) with an HCL snippet. One GitHub issue per drifting layer, closed automatically once the layer is clean. It knows when the demo layer is down on purpose. |
| 🚨 | **Autonomous incident responder** | CloudWatch alarm → EventBridge → Step Functions → Lambda collects metrics, Logs Insights errors and recent deployments → Claude root-cause analysis (structured JSON, confidence score) → **guarded remediation** (scale out, roll back to the previous task definition, or force a new deployment) → incident report by email and on the console. |
| 💬 | **ChatOps AI SRE** | "Why did the last incident happen?" Claude answers using read-only tools (ECS, CloudWatch metrics, Logs Insights, pipeline state, budget, event history) and shows which tools it used. |
| 🧪 | **Chaos Lab** | Inject 5xx errors, latency, CPU burn or a crash from the console and watch the AI responder detect, diagnose and fix it in real time. |
| ☸️ | **Kubernetes self-healing, tested on every PR** | A Helm chart for the same image, hardened to the `restricted` Pod Security Standard. CI spins up a throwaway kind cluster, sends in-cluster traffic, then (1) crashes a pod with the chaos endpoint and checks that readiness pulls it, the container restarts and traffic keeps flowing, and (2) ships a misconfigured release and checks that Helm rolls it back on its own. An opt-in EKS layer runs the same chart on AWS. |
| 💸 | **Demo mode economics** | ALB, WAF and Fargate are a separate layer, so you can destroy them when you aren't demoing. The code includes console Launch and Tear down buttons and a 1–4 h shutdown timer, but they need a CodeBuild project that isn't set up in my account yet, so I run Terraform by hand. Left running, the layer costs about $1.75 a day. The always-on layer idles at about $0. |

## Architecture

![Architecture: delivery pipeline with Claude plan review, the always-on AI ops plane, and the short-lived demo layer](docs/architecture.png)

The same flow as a diagram you can edit:

```mermaid
flowchart LR
  subgraph Delivery
    GH[GitHub] -->|PR| GHA[GitHub Actions<br/>OIDC · tflint · Checkov<br/>Claude plan review]
    GH -->|push main| CP[CodePipeline V2]
    CP --> V[Validate<br/>fmt · validate · tflint · Checkov · tests]
    V --> P[Plan + Claude review<br/>critical = stop]
    P --> A{Human approval}
    A --> D[Apply exact plan<br/>build arm64 image → ECR]
  end

  subgraph Demo["Demo layer (ephemeral)"]
    U[Visitors] --> WAF[WAF<br/>managed rules + rate limit] --> ALB[ALB · 2 AZ]
    ALB --> T1[Fargate task AZ-a]
    ALB --> T2[Fargate task AZ-b · Spot]
  end

  subgraph AIOps["AI ops plane (always on, ~$0 idle)"]
    CW[CloudWatch alarms] --> EB[EventBridge] --> SF[Step Functions]
    SF --> C1[Collect] --> C2[Claude RCA] --> C3[Guarded remediation] --> C4[Record + SNS]
    C3 -->|UpdateService| T1
    CF[CloudFront] --> S3[(S3 console)]
    CF -->|/api · OAC SigV4| API[Lambda Ops API<br/>Claude ChatOps]
    API --> DDB[(DynamoDB events)]
    C4 --> DDB
  end

  subgraph K8s["Kubernetes (Helm chart)"]
    KA[GitHub Actions] --> KIND[kind cluster<br/>Pod Security: restricted] --> HC[Helm chart<br/>probes · PDB · NetworkPolicy]
    HC --> CT[Crash test<br/>pod restarts, traffic flows]
    HC --> RT[Bad release<br/>auto rollback]
    HC -. same chart .-> EKS[Opt-in EKS<br/>Spot Graviton, not deployed]
  end

  D -->|terraform apply| AIOps
  D -->|demo CodeBuild| Demo
  T1 -. logs/metrics .-> CW
  SCH[EventBridge Scheduler] -->|ACTION=down| Demo
```

### Terraform layers

| Layer | Contents | Lifetime | Who applies it |
|---|---|---|---|
| `infra/bootstrap` | State bucket (S3 native locking, versioned, TLS-only), GitHub OIDC provider, CI roles, $10 monthly budget alert (emails only, it doesn't stop anything), ML cost-anomaly alerts | once | you, via `scripts/deploy.ps1` |
| `infra/platform` | VPC (2 AZ, public + isolated tiers, flow logs, S3 gateway endpoint), ECR, ECS cluster, AI Lambdas, Step Functions, DynamoDB, SNS, CloudFront console, CodePipeline | always on | CodePipeline, after AI review + human approval |
| `infra/demo` | ALB, WAF, Fargate service (arm64, Spot mix), autoscaling, alarms, CloudWatch dashboard | hours | the `aiops-demo` CodeBuild job; destroyed by EventBridge Scheduler |
| `infra/eks` | **Opt-in.** EKS control plane (API limited to your IP, audit logs, access entries), Spot Graviton node group with IMDSv2, metrics-server | hours, only when you choose | you, by hand; validated and scanned in CI, never applied by the pipeline |

Reusable modules: `network`, `ai-ops`, `dashboard`, `cicd`.

## Kubernetes

The demo app runs on ECS Fargate in production. The same image also ships as a Helm chart in
[`k8s/aiops-app`](k8s/aiops-app), so the platform's self-healing story holds on Kubernetes too, and CI proves it.

**The chart mirrors the ECS hardening, then adds what Kubernetes offers:**

| Concern | ECS (live) | Kubernetes chart |
|---|---|---|
| Runs as | non-root, read-only root filesystem | same, plus `drop: [ALL]` capabilities, seccomp `RuntimeDefault`, namespace enforces Pod Security **restricted** |
| Credentials | empty task role | no service-account token mounted at all |
| Network | security group: ALB only | **default-deny NetworkPolicy**: only labelled clients in, nothing out |
| Bad pod | ALB health check + ECS replaces the task | readiness pulls it from the Service in ~2 s, liveness restarts it |
| Bad release | deployment circuit breaker + alarm rollback | `maxUnavailable: 0` keeps old pods serving, `helm upgrade --rollback-on-failure` reverts it |
| Disruption | 2 tasks over 2 AZs | PodDisruptionBudget + topology spread over nodes and zones |
| Scaling | target tracking, 60 % CPU, 2–4 tasks | HPA, 60 % CPU, 2–4 replicas |

**The self-healing test** ([`k8s/tests/resilience.sh`](k8s/tests/resilience.sh), job `k8s` in [`ci.yml`](.github/workflows/ci.yml))
runs on a throwaway kind cluster on every PR and push. A client pod inside the cluster sends requests the whole time:

1. **Crash:** it calls `POST /chaos/crash`. The app answers `503` on `/health` for 5 s before it exits, so the readiness
   probe takes the pod out of the Service *before* it dies; the container then restarts by itself. The test fails unless
   the pod restarts and is ready again within 2 minutes and availability stays at or above 95 %.
2. **Bad release:** it upgrades to a release whose app listens on the wrong port. The new pod never becomes ready, the old pods
   keep serving, and Helm rolls back automatically. The test checks the failed revision, the rollback, the live config and
   availability during the whole upgrade.

The job writes a table with the measured recovery time and availability to the run's summary. The chart itself passes
**169 Checkov checks, 0 failed** ([`.checkov-k8s.yaml`](.checkov-k8s.yaml) documents 4 skips).

**The AI responder's fixes map one to one onto Kubernetes.** The responder acts on ECS today; these are the equivalents
an adapter would call:

| AI action | On ECS (live) | On Kubernetes |
|---|---|---|
| `scale_out` | desired count +1, max 4 | HPA / replicas, 2–4 |
| `rollback` | previous task definition | `helm rollback` |
| `force_new_deployment` | new ECS deployment | `kubectl rollout restart` |

**Running it on EKS (opt-in, never applied by the pipeline).** The layer is validated and Checkov-scanned in CI but has not
been applied yet. Before the first apply, give the nodes a route to ECR: the platform's public subnets don't auto-assign
public IPs, and there is deliberately no NAT gateway (see the note at the top of `infra/eks/main.tf`).

```powershell
cd infra/eks
terraform init -backend-config="bucket=<state bucket>"
terraform apply -var state_bucket=<state bucket> -var 'api_allowed_cidrs=["<your IP>/32"]' -var 'admin_principal_arns=["<your role ARN>"]'
# then run the kubeconfig_command and helm_install_command outputs
terraform destroy ...   # when you are done: the control plane bills ~$0.10/h
```

### Models

Both the fast path (chat) and the deep path (plan review, drift, incident RCA) run on **Claude Haiku 4.5** through
Bedrock inference profiles by default. They are two separate Terraform variables, so moving the deep path to a Sonnet
model is a one-line change, with no code change:

```hcl
model_fast = "au.anthropic.claude-haiku-4-5-20251001-v1:0"
model_deep = "au.anthropic.claude-haiku-4-5-20251001-v1:0"
```

## Security design

- **No long-lived AWS keys anywhere.** GitHub Actions uses OIDC, and its role trusts only this repo's PRs and `main`.
- **The pipeline cannot raise its own permissions.** The CI roles live in the bootstrap layer, outside the pipeline's reach. The
  deployer role is PowerUser plus IAM limited to `aiops-*` workload roles, with **explicit denies** on modifying its own roles,
  on passing CI roles to anything except CI services, and on weakening the state bucket.
- **Least-privilege runtime.** The app's task role is empty. The incident responder can call `ecs:UpdateService` on exactly one service ARN.
- **AI guardrails in code, not in the prompt.** Only three remediation actions are allowed. Scale-out is capped (`MAX_DESIRED_COUNT`).
  Rollback goes only to the previous revision of the same family. Nothing runs below 0.7 confidence. There is a 10-minute
  cooldown plus an atomic DynamoDB lock so parallel alarms can't remediate twice, and a global kill switch (`auto_remediate`).
- **AI degrades safely.** If Bedrock is unreachable, every AI feature falls back to deterministic rules and says so, and never auto-remediates.
- **Public console, protected actions.** Read-only views are public. Chat, chaos and demo control need an operator key (SSM
  SecureString, constant-time compare), and chat has a daily request cap so a public page can't run up the Bedrock bill.
  The Lambda URL is private (`AWS_IAM`); only CloudFront can call it, via Origin Access Control.
- **Hardened edge.** HSTS preload, strict CSP, `frame-ancestors 'none'`, nosniff, and a Permissions-Policy header. WAF on the
  demo ALB: Common, KnownBadInputs (Log4Shell) and IP-reputation rule sets, plus a per-IP rate limit.
- **Supply chain.** Immutable ECR tags, scan on push, a stdlib-only app image running non-root with a read-only root filesystem.
- **Kubernetes hardening.** The namespace enforces the `restricted` Pod Security Standard; pods mount no service-account token,
  drop every capability and sit behind a default-deny NetworkPolicy. On EKS the API endpoint only accepts listed CIDRs (a
  variable validation rejects `0.0.0.0/0`), nodes require IMDSv2 with a hop limit of 1, and access uses IAM access entries.
- **Checkov is a hard gate**: 522 Terraform checks (479 without the opt-in EKS layer) and 169 Helm checks pass, 0 fail.
  Every skip in [`.checkov.yaml`](.checkov.yaml), [`.checkov-k8s.yaml`](.checkov-k8s.yaml) and the EKS layer is a written,
  budget-driven trade-off.

## Cost

| State | Approx. cost |
|---|---|
| Platform idle (Lambda, DynamoDB on-demand, S3, CloudFront, Step Functions, ECS cluster with no tasks) | **~$0–1 / month** (mostly free tier) |
| Demo running (ALB + WAF + 2 Fargate arm64 tasks with Spot mix + 4 public IPv4) | **~$0.073 / hour**: about $1.75 a day, or $53 a month if left on (billed usage in Sydney, December 2026, before traffic) |
| Kubernetes test in CI (kind on a GitHub runner) | **$0** |
| Opt-in EKS (control plane + 2 Spot `t4g` nodes), only while you run it | **~$0.13–0.15 / hour** |
| AI calls (Haiku 4.5) | fractions of a cent to about a cent each |

Choices that keep it near $0: no NAT gateway (tasks get public IPs, but the security group accepts traffic only from the ALB),
no interface VPC endpoints, no CMKs, no CloudTrail trail (the drift doctor uses the free 90-day `LookupEvents` history),
Graviton everywhere, Fargate Spot, and a demo layer that can be destroyed on its own.

**Two limits to know about.** A demo started with `terraform apply` never shuts itself down, so destroy it yourself. The $10
budget counts cost after AWS credits, so while credits cover the bill it reads $0 and sends no alert.

## Deploy

The platform runs in **Sydney (`ap-southeast-2`)**: the AWS Organization this account belongs to only allows
workloads there, and Claude is reached through the `au.` cross-region inference profile. Every layer takes a `region`
variable, so moving regions is a variable change plus the matching Bedrock profile prefix.

Prerequisites: an AWS account with Bedrock Anthropic model access (submit the one-time Anthropic use-case form in the Bedrock console), Terraform 1.14, the AWS CLI, and a fork of this repo.

```powershell
./scripts/deploy.ps1 -AlertEmail you@example.com -AwsProfile <profile>   # -Region defaults to ap-southeast-2
```

The script runs a Bedrock smoke test and applies `bootstrap`, using local state first and then migrating it into the bucket it
just created. Then it applies `platform` and prints the console URL and the remaining one-time steps:

1. Confirm the SNS and budget subscription emails.
2. **AWS Console → Developer Tools → Connections → `aiops-github` → Update pending connection.** AWS requires this one OAuth click.
3. Set these GitHub repository variables: `AWS_ROLE_ARN`, `STATE_BUCKET`, `AWS_ACCOUNT_ID`, and the secret `ALERT_EMAIL`.
4. Open the console, add the operator key (`aws ssm get-parameter --with-decryption --name /aiops/ops-api-key`) and click **Launch demo**.
   This needs the `aiops-demo` CodeBuild project; without it, start the demo with Terraform ([commands](commands/README.md), section 6).

Tear down everything: `./scripts/teardown.ps1`

## Repository layout

```
infra/
  bootstrap/  platform/  demo/          # three state-isolated Terraform layers
  eks/                                  # opt-in EKS layer (validated in CI, applied only by hand)
  modules/network  ai-ops  dashboard  cicd
src/aiops/                              # AI ops Python package (Lambda + CLI), stdlib + boto3 only
  api.py chat.py incident.py plan_review.py drift.py bedrock.py prompts.py ...
tests/                                  # 76 unit tests, all AWS calls mocked
app/                                    # demo service with chaos endpoints (36 tests)
k8s/aiops-app/                          # Helm chart: hardened Deployment, PDB, HPA, NetworkPolicy, helm test
k8s/tests/                              # kind self-healing test: crash -> restart, bad release -> rollback
dashboard/                              # AI Ops Console: static ES modules, no build step, ?mock=1 preview
ci/                                     # CodeBuild buildspecs + demo lifecycle script
.github/workflows/                      # CI + Claude PR review, drift doctor, demo control
docs/CONTRACTS.md                       # interfaces shared by every component
```

## Try the console without AWS

```powershell
python -m http.server 8765 --directory dashboard
# open http://localhost:8765/?mock=1
```

## Engineering notes

- **Plan once, apply that exact plan.** The Plan stage's `tfplan` (and the Lambda zip it references) is the artifact the
  Deploy stage applies, so a stale plan fails safely on state lineage instead of applying something nobody reviewed.
- **Exit codes are handled exactly.** `-detailed-exitcode` gives 0 (no changes), 2 (changes or drift) and anything else (an
  error). Errors never fall through to apply, a bug the original capstone's buildspec had.
- **Two kinds of safety net on deploys.** The ECS deployment circuit breaker *and* CloudWatch-alarm-based rollback revert a bad
  release before the AI even wakes up. The AI handles what is left: runtime incidents.
- **Readiness before death.** The app fails its health check 5 s before a chaos crash exits the process. On Kubernetes the
  readiness probe (every 2 s, 1 failure) pulls the pod from the Service in that window, so traffic moves to the healthy pod before the process exits. The CI test measures it.
- **One contract, many builders.** `docs/CONTRACTS.md` defines names, event schemas, API routes and guardrails. Terraform, Python,
  the app and the console were built against it in parallel.

---
Built by [@truelearnerarjun](https://github.com/truelearnerarjun).
