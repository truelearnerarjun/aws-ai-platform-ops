output "account_id" {
  value = local.account_id
}

output "state_bucket" {
  description = "Remote state bucket for every layer."
  value       = aws_s3_bucket.state.bucket
}

output "github_actions_role_arn" {
  description = "Set as the AWS_ROLE_ARN repository variable in GitHub."
  value       = aws_iam_role.github_actions.arn
}

output "ci_role_arns" {
  value = {
    readonly  = aws_iam_role.ci_readonly.arn
    deployer  = aws_iam_role.ci_deployer.arn
    pipeline  = aws_iam_role.ci_pipeline.arn
    scheduler = aws_iam_role.ci_scheduler.arn
  }
}

output "budget_name" {
  value = aws_budgets_budget.monthly.name
}
