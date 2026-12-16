############################################
# "AI Ops" CloudWatch dashboard: the platform's own health (free: <= 3 dashboards)
############################################
locals {
  fn = module.ai_ops.function_names
}

resource "aws_cloudwatch_dashboard" "ai_ops" {
  dashboard_name = "${var.project}-ai-ops"

  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "text"
        x      = 0
        y      = 0
        width  = 24
        height = 2
        properties = {
          markdown = "## ${var.project} AI Ops\nClaude on Bedrock: plan review, drift doctor, incident responder, ChatOps. Console: ${module.dashboard.url}"
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 2
        width  = 12
        height = 6
        properties = {
          title  = "Incident responder executions"
          region = var.region
          stat   = "Sum"
          period = 300
          metrics = [
            ["AWS/States", "ExecutionsStarted", "StateMachineArn", module.ai_ops.state_machine_arn],
            [".", "ExecutionsSucceeded", ".", "."],
            [".", "ExecutionsFailed", ".", "."],
          ]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 2
        width  = 12
        height = 6
        properties = {
          title   = "Lambda errors"
          region  = var.region
          stat    = "Sum"
          period  = 300
          metrics = [for k, name in local.fn : ["AWS/Lambda", "Errors", "FunctionName", name]]
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 8
        width  = 12
        height = 6
        properties = {
          title   = "Ops API / ChatOps latency (p90)"
          region  = var.region
          stat    = "p90"
          period  = 300
          metrics = [["AWS/Lambda", "Duration", "FunctionName", local.fn["api"]]]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 8
        width  = 12
        height = 6
        properties = {
          title  = "Claude invocations (Bedrock)"
          region = var.region
          stat   = "Sum"
          period = 300
          metrics = [
            ["AWS/Bedrock", "Invocations", "ModelId", var.model_fast],
            [".", ".", ".", var.model_deep],
          ]
        }
      },
    ]
  })
}

# The platform watches itself too: a failing responder is an incident worth an email.
resource "aws_cloudwatch_metric_alarm" "responder_failed" {
  alarm_name          = "${var.project}-platform-responder-failed"
  alarm_description   = "The AI incident responder state machine failed."
  namespace           = "AWS/States"
  metric_name         = "ExecutionsFailed"
  dimensions          = { StateMachineArn = module.ai_ops.state_machine_arn }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}
