<#
.SYNOPSIS
  First-time deploy: bootstrap (state bucket, OIDC, CI roles, budget) -> platform.
  After this, every push to main deploys through CodePipeline.

.EXAMPLE
  ./scripts/deploy.ps1 -AlertEmail you@example.com -AwsProfile sandbox
#>
param(
  [Parameter(Mandatory)] [string] $AlertEmail,
  [string] $AwsProfile = $env:AWS_PROFILE,
  [string] $Region = "ap-southeast-2",
  [string] $GithubRepo = "truelearnerarjun/aws-ai-platform-ops"
)
# Native tools (aws, terraform) write warnings to stderr; failures are caught by explicit
# $LASTEXITCODE checks instead, so stderr output never aborts the run by itself.
$ErrorActionPreference = "Continue"
if ($AwsProfile) { $env:AWS_PROFILE = $AwsProfile }
$env:AWS_REGION = $Region; $env:AWS_DEFAULT_REGION = $Region
$root = Split-Path -Parent $PSScriptRoot

function Invoke-Tf([string] $Dir, [string[]] $TfArgs) {
  Push-Location (Join-Path $root "infra/$Dir")
  try {
    & terraform @TfArgs
    if ($LASTEXITCODE -ne 0) { throw "terraform $($TfArgs -join ' ') failed in $Dir" }
  } finally { Pop-Location }
}

$account = aws sts get-caller-identity --query Account --output text
if ($LASTEXITCODE -ne 0) { throw "AWS credentials not working (profile '$AwsProfile')." }
$bucket = "aiops-tfstate-$account"
Write-Host "Account $account, state bucket $bucket" -ForegroundColor Cyan

# Bedrock smoke test: proves Claude is callable before the AI features depend on it.
Write-Host "== Bedrock smoke test" -ForegroundColor Cyan
$msg = '[{"role":"user","content":[{"text":"Reply with OK"}]}]'
$msg | Out-File -Encoding ascii "$env:TEMP\aiops-msg.json"
aws bedrock-runtime converse --model-id au.anthropic.claude-haiku-4-5-20251001-v1:0 --messages "file://$env:TEMP\aiops-msg.json" --inference-config maxTokens=5 --query "output.message.content[0].text" --output text
if ($LASTEXITCODE -ne 0) { Write-Warning "Claude is not callable yet. If the error mentions use case details, submit the Anthropic use-case form in the Bedrock console (Model catalog). The platform still deploys; AI features use rule-based fallback until access works." }

# --- 1. bootstrap (local state first, then migrate into the bucket it creates)
Write-Host "== bootstrap" -ForegroundColor Cyan
$bootstrapDir = Join-Path $root "infra/bootstrap"
$override = Join-Path $bootstrapDir "backend_override.tf"
aws s3api head-bucket --bucket $bucket 2>$null | Out-Null
$haveRemote = ($LASTEXITCODE -eq 0)
$tfvarsBootstrap = @("-var", "alert_email=$AlertEmail", "-var", "github_repo=$GithubRepo", "-var", "region=$Region")

if (-not $haveRemote) {
  'terraform {
  backend "local" {}
}' | Set-Content -Encoding ascii $override
  Invoke-Tf bootstrap @("init", "-input=false", "-reconfigure")
  Invoke-Tf bootstrap (@("apply", "-input=false", "-auto-approve") + $tfvarsBootstrap)
  Remove-Item $override
  Invoke-Tf bootstrap @("init", "-input=false", "-force-copy", "-migrate-state", "-backend-config=bucket=$bucket")
  Remove-Item (Join-Path $bootstrapDir "terraform.tfstate*") -ErrorAction SilentlyContinue
} else {
  Invoke-Tf bootstrap @("init", "-input=false", "-reconfigure", "-backend-config=bucket=$bucket")
  Invoke-Tf bootstrap (@("apply", "-input=false", "-auto-approve") + $tfvarsBootstrap)
}

# --- 2. platform
Write-Host "== platform" -ForegroundColor Cyan
Invoke-Tf platform @("init", "-input=false", "-reconfigure", "-backend-config=bucket=$bucket")
Invoke-Tf platform @("apply", "-input=false", "-auto-approve", "-var", "alert_email=$AlertEmail", "-var", "github_repo=$GithubRepo", "-var", "region=$Region")

Push-Location (Join-Path $root "infra/platform")
$console = terraform output -raw console_url
$conn = terraform output -raw github_connection_status
$keyParam = terraform output -raw ops_key_param
if ($LASTEXITCODE -ne 0 -or -not $console -or -not $keyParam) { Pop-Location; throw "terraform output failed in infra/platform; the deploy may be incomplete." }
Pop-Location
Push-Location $bootstrapDir
$ghRole = terraform output -raw github_actions_role_arn
if ($LASTEXITCODE -ne 0 -or -not $ghRole) { Pop-Location; throw "terraform output failed in the bootstrap stack; the deploy may be incomplete." }
Pop-Location

Write-Host ""
Write-Host "Deployed." -ForegroundColor Green
Write-Host "  AI Ops Console : $console"
Write-Host "  Operator key   : aws ssm get-parameter --with-decryption --name $keyParam --query Parameter.Value --output text"
Write-Host ""
Write-Host "Finish setup (one time):" -ForegroundColor Yellow
Write-Host "  1. Confirm the SNS + budget emails sent to $AlertEmail."
if ($conn -ne "AVAILABLE") {
  Write-Host "  2. AWS Console > Developer Tools > Settings > Connections > aiops-github > Update pending connection."
}
Write-Host "  3. GitHub repo variables: AWS_ROLE_ARN=$ghRole  STATE_BUCKET=$bucket  AWS_ACCOUNT_ID=$account"
Write-Host "     GitHub repo secret:    ALERT_EMAIL=<your alert email>"
Write-Host "  4. Launch the demo from the console (Launch demo) or: aws codebuild start-build --project-name aiops-demo"
