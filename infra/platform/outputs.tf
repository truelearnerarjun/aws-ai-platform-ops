# Consumed by the demo layer through terraform_remote_state.
output "vpc_id" {
  value = module.network.vpc_id
}

output "public_subnet_ids" {
  value = module.network.public_subnet_ids
}

output "ecs_cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "ecs_cluster_arn" {
  value = aws_ecs_cluster.this.arn
}

output "ecs_service_name" {
  value = local.ecs_service
}

output "ecr_repository_url" {
  value = aws_ecr_repository.app.repository_url
}

output "ecr_repository_arn" {
  value = aws_ecr_repository.app.arn
}

output "app_log_group" {
  value = aws_cloudwatch_log_group.app.name
}

output "alarm_prefix" {
  value = local.alarm_prefix
}

output "chaos_key_param_arn" {
  value = module.ai_ops.chaos_key_param_arn
}

output "sns_topic_arn" {
  value = module.ai_ops.sns_topic_arn
}

output "events_table_name" {
  value = module.ai_ops.events_table_name
}

output "demo_state_param" {
  value = module.ai_ops.demo_state_param
}

# Humans
output "console_url" {
  description = "AI Ops Console (CloudFront)."
  value       = module.dashboard.url
}

output "ops_key_param" {
  description = "aws ssm get-parameter --with-decryption --name <this> to get the operator key."
  value       = module.ai_ops.ops_key_param
}

output "pipeline_name" {
  value = module.cicd.pipeline_name
}

output "github_connection_status" {
  description = "Must be AVAILABLE. If PENDING: Console > Developer Tools > Connections > Update pending connection."
  value       = module.cicd.connection_status
}
