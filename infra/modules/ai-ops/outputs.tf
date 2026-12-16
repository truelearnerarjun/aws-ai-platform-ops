output "events_table_name" {
  value = aws_dynamodb_table.events.name
}

output "events_table_arn" {
  value = aws_dynamodb_table.events.arn
}

output "sns_topic_arn" {
  value = aws_sns_topic.alerts.arn
}

output "api_function_name" {
  value = aws_lambda_function.this["api"].function_name
}

output "api_function_arn" {
  value = aws_lambda_function.this["api"].arn
}

output "api_function_url" {
  value = aws_lambda_function_url.api.function_url
}

output "function_names" {
  value = { for k, f in aws_lambda_function.this : k => f.function_name }
}

output "state_machine_arn" {
  value = aws_sfn_state_machine.incident.arn
}

output "ops_key_param" {
  value = aws_ssm_parameter.ops_key.name
}

output "chaos_key_param_arn" {
  value = aws_ssm_parameter.chaos_key.arn
}

output "chaos_key_param" {
  value = aws_ssm_parameter.chaos_key.name
}

output "demo_state_param" {
  value = aws_ssm_parameter.demo_state.name
}

output "demo_state_param_arn" {
  value = aws_ssm_parameter.demo_state.arn
}
