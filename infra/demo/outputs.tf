output "app_url" {
  value = "http://${aws_lb.this.dns_name}"
}

output "service_name" {
  value = aws_ecs_service.app.name
}

output "task_definition" {
  value = aws_ecs_task_definition.app.arn
}

output "waf_enabled" {
  value = var.enable_waf
}
