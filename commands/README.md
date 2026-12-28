# Commands

The commands you need to run, check, break and fix the platform. All are PowerShell, for the `sandbox` AWS profile in Sydney (`ap-southeast-2`).

Run this block first in every new terminal. It sets the profile, the region and the names the other commands use, and it never prints the account ID.

```powershell
$env:AWS_PROFILE = "sandbox"
$env:AWS_REGION  = "ap-southeast-2"
$acct = aws sts get-caller-identity --query Account --output text
$alb  = aws elbv2 describe-load-balancers --names aiops-demo-alb --query "LoadBalancers[0].DNSName" --output text
$sfn  = aws stepfunctions list-state-machines --query "stateMachines[?name=='aiops-incident-responder'].stateMachineArn" --output text
"Demo app: http://$alb"
```

## 1. Check that everything is up

```powershell
# Is the demo app healthy? Expect {"status":"ok"}
curl.exe -s "http://$alb/health"

# Alarms and their state (OK / ALARM / INSUFFICIENT_DATA)
aws cloudwatch describe-alarms --alarm-name-prefix aiops-demo- --query "MetricAlarms[].[AlarmName,StateValue]" --output table

# Demo service: how many tasks it wants and how many run
aws ecs describe-services --cluster aiops --services aiops-app --query "services[0].[desiredCount,runningCount]" --output table

# Last 5 runs of the AI incident responder
aws stepfunctions list-executions --state-machine-arn $sfn --max-results 5 --query "executions[].[name,status,startDate]" --output table
```

## 2. Break the service (demo only, never on anything real)

Pick one.

**A. Stop the tasks.** The load balancer has nothing to send traffic to and returns 503. These 503s come from the load balancer itself (`HTTPCode_ELB_5XX_Count`), which no alarm watches yet, so **no alarm fires and the AI is not called**. Use B to show the AI responding.

```powershell
aws ecs update-service --cluster aiops --service aiops-app --desired-count 0 --query "service.desiredCount"
```

**B. Built-in chaos.** The app itself misbehaves for a set time. Modes: `errors` (about 70% of requests return 500), `latency`, `cpu`, `crash`.

```powershell
$k = aws ssm get-parameter --name /aiops/chaos-key --with-decryption --query Parameter.Value --output text
curl.exe -s -X POST "http://$alb/chaos/errors" -H "x-chaos-key: $k" -H "Content-Type: application/json" -d '{\"duration_seconds\": 300}'
```

## 3. Send traffic so the alarm fires

Refreshing by hand is too slow. This sends 100 requests and prints each status code.

```powershell
1..100 | % { curl.exe -s -o NUL -w "%{http_code} " "http://$alb/health" }
```

The 5xx alarm needs at least 10 errors a minute for 2 minutes, so run it two or three times, a minute apart. CloudWatch shows the count 1–2 minutes late.

## 4. Watch the AI respond

```powershell
# Wait for the alarm to go to ALARM
aws cloudwatch describe-alarms --alarm-names aiops-demo-5xx --query "MetricAlarms[0].StateValue" --output text

# A new run of the incident responder should appear
aws stepfunctions list-executions --state-machine-arn $sfn --max-results 3 --query "executions[].[name,status,startDate]" --output table

# What the AI decided in the newest run: root cause, confidence, action
$run = aws stepfunctions list-executions --state-machine-arn $sfn --max-results 1 --query "executions[0].executionArn" --output text
aws stepfunctions describe-execution --execution-arn $run --query output --output text
```

## 5. Fix it again

```powershell
# After A (stopped tasks): back to 2 tasks, one per zone
aws ecs update-service --cluster aiops --service aiops-app --desired-count 2 --query "service.desiredCount"

# After B (chaos): it stops by itself when duration_seconds runs out
```

Then check section 1 again until health says ok and the alarm is back to OK.

## 6. Start and stop the demo layer

The demo layer (load balancer, WAF, Fargate) costs about $0.073 an hour ($1.75 a day). **Started with the commands below, it does not delete itself:** `expires_at` is only a tag here. Run the stop command when you're done. Only the console's launch button sets a shutdown timer.

```powershell
cd infra/demo
terraform init -input=false -reconfigure "-backend-config=bucket=aiops-tfstate-$acct"

# Start (here: for 2 hours)
$exp = (Get-Date).ToUniversalTime().AddHours(2).ToString("yyyy-MM-ddTHH:mm:ssZ")
terraform apply "-var=state_bucket=aiops-tfstate-$acct" "-var=image_tag=bab7e25" "-var=expires_at=$exp"

# Stop: use the same values as the start
terraform destroy "-var=state_bucket=aiops-tfstate-$acct" "-var=image_tag=bab7e25" "-var=expires_at=$exp"
cd ../..
```

## 7. The console

**Live data on this computer.** Use this until the AWS account is verified for CloudFront. It serves the console and signs each API call with your AWS login, the job CloudFront does when it's deployed. Needs `pip install boto3`.

```powershell
python commands/console-live.py --profile sandbox
# then open http://127.0.0.1:8080   (Ctrl+C to stop)
```

The "Demo" tile reads the state that the console's own Launch button records, so a demo started with Terraform (section 6) still shows "Parked" there.

```powershell
# Live address of the AI Ops console, once CloudFront is deployed
aws cloudfront list-distributions --query "DistributionList.Items[].DomainName" --output text
```

Offline preview, with sample data from `mock.js`: open `dashboard/index.html` in a browser.

## 8. Tests

```powershell
# Unit tests (112)
python -m pytest -q

# Kubernetes self-healing test on a local kind cluster (needs Docker, kind, helm, kubectl and bash).
# The script installs the chart itself and only ever talks to the kind-aiops context.
docker build -t aiops-app:local app
kind create cluster --name aiops
kind load docker-image aiops-app:local --name aiops
$env:KCTX = "kind-aiops"; $env:IMAGE_TAG = "local"; bash k8s/tests/resilience.sh
kind delete cluster --name aiops
```
