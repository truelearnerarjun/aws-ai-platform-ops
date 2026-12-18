<#
.SYNOPSIS
  Destroy everything this project created, in reverse order: demo -> platform -> (optionally) bootstrap.
  Bootstrap keeps the state bucket (prevent_destroy) unless -IncludeBootstrap is passed and you remove that guard.
#>
param(
  [string] $AwsProfile = $env:AWS_PROFILE,
  [string] $Region = "ap-southeast-2",
  [switch] $IncludeBootstrap
)
# Native tools (aws, terraform) write warnings to stderr; failures are caught by explicit
# $LASTEXITCODE checks instead, so stderr output never aborts the run by itself.
$ErrorActionPreference = "Continue"
if ($AwsProfile) { $env:AWS_PROFILE = $AwsProfile }
$env:AWS_REGION = $Region; $env:AWS_DEFAULT_REGION = $Region
$root = Split-Path -Parent $PSScriptRoot
$account = aws sts get-caller-identity --query Account --output text
$bucket = "aiops-tfstate-$account"

function Invoke-Tf([string] $Dir, [string[]] $TfArgs) {
  Push-Location (Join-Path $root "infra/$Dir")
  try {
    & terraform @TfArgs
    if ($LASTEXITCODE -ne 0) { throw "terraform $($TfArgs -join ' ') failed in $Dir" }
  } finally { Pop-Location }
}

Write-Host "== demo" -ForegroundColor Cyan
Invoke-Tf demo @("init", "-input=false", "-reconfigure", "-backend-config=bucket=$bucket")
Invoke-Tf demo @("destroy", "-input=false", "-auto-approve", "-var", "state_bucket=$bucket", "-var", "image_tag=teardown")
aws scheduler delete-schedule --name aiops-demo-autodestroy 2>$null | Out-Null

Write-Host "== platform" -ForegroundColor Cyan
Invoke-Tf platform @("init", "-input=false", "-reconfigure", "-backend-config=bucket=$bucket")
Invoke-Tf platform @("destroy", "-input=false", "-auto-approve")

if ($IncludeBootstrap) {
  Write-Host "== bootstrap" -ForegroundColor Cyan
  Write-Warning "Remove 'prevent_destroy' from infra/bootstrap/main.tf and empty the state bucket first, or this will refuse."
  Invoke-Tf bootstrap @("init", "-input=false", "-reconfigure", "-backend-config=bucket=$bucket")
  Invoke-Tf bootstrap @("destroy", "-input=false", "-auto-approve", "-var", "alert_email=noreply@example.com")
}
Write-Host "Done. Remaining cost: ~$0 (state bucket storage only)." -ForegroundColor Green
