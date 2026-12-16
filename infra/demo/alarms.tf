############################################
# Alarms named "aiops-demo-*": EventBridge routes every one of them
# to the AI incident responder (Step Functions) in the platform layer.
############################################
locals {
  alb_dims = { LoadBalancer = aws_lb.this.arn_suffix }
  tg_dims  = { LoadBalancer = aws_lb.this.arn_suffix, TargetGroup = aws_lb_target_group.app.arn_suffix }
  svc_dims = { ClusterName = local.p.ecs_cluster_name, ServiceName = local.p.ecs_service_name }

  alarms = {
    "5xx" = {
      description = "Targets are returning HTTP 5xx errors."
      namespace   = "AWS/ApplicationELB"
      metric      = "HTTPCode_Target_5XX_Count"
      dimensions  = local.alb_dims
      statistic   = "Sum"
      extended    = null
      threshold   = 10
      operator    = "GreaterThanOrEqualToThreshold"
    }
    "latency" = {
      description = "p90 response time is above 1.5 seconds."
      namespace   = "AWS/ApplicationELB"
      metric      = "TargetResponseTime"
      dimensions  = local.alb_dims
      statistic   = null
      extended    = "p90"
      threshold   = 1.5
      operator    = "GreaterThanThreshold"
    }
    "unhealthy" = {
      description = "At least one target is failing health checks."
      namespace   = "AWS/ApplicationELB"
      metric      = "UnHealthyHostCount"
      dimensions  = local.tg_dims
      statistic   = "Maximum"
      extended    = null
      threshold   = 1
      operator    = "GreaterThanOrEqualToThreshold"
    }
    "cpu" = {
      description = "Service CPU is above 85%."
      namespace   = "AWS/ECS"
      metric      = "CPUUtilization"
      dimensions  = local.svc_dims
      statistic   = "Average"
      extended    = null
      threshold   = 85
      operator    = "GreaterThanThreshold"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "alarm" {
  for_each = local.alarms

  alarm_name          = "${local.p.alarm_prefix}${each.key}"
  alarm_description   = "${each.value.description} Routed to the AI incident responder."
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.statistic
  extended_statistic  = each.value.extended
  period              = 60
  evaluation_periods  = 2
  datapoints_to_alarm = 2
  threshold           = each.value.threshold
  comparison_operator = each.value.operator
  treat_missing_data  = "notBreaching"
}

############################################
# Live CloudWatch dashboard for the demo
############################################
resource "aws_cloudwatch_dashboard" "demo" {
  dashboard_name = local.name

  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "metric"
        x      = 0
        y      = 0
        width  = 12
        height = 6
        properties = {
          title  = "Requests and 5xx"
          region = var.region
          stat   = "Sum"
          period = 60
          metrics = [
            ["AWS/ApplicationELB", "RequestCount", "LoadBalancer", aws_lb.this.arn_suffix],
            [".", "HTTPCode_Target_5XX_Count", ".", "."],
          ]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 0
        width  = 12
        height = 6
        properties = {
          title  = "Latency p50 / p90"
          region = var.region
          period = 60
          metrics = [
            ["AWS/ApplicationELB", "TargetResponseTime", "LoadBalancer", aws_lb.this.arn_suffix, { stat = "p50" }],
            ["...", { stat = "p90" }],
          ]
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 6
        width  = 12
        height = 6
        properties = {
          title  = "ECS CPU / memory"
          region = var.region
          stat   = "Average"
          period = 60
          metrics = [
            ["AWS/ECS", "CPUUtilization", "ClusterName", local.p.ecs_cluster_name, "ServiceName", local.p.ecs_service_name],
            [".", "MemoryUtilization", ".", ".", ".", "."],
          ]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 6
        width  = 12
        height = 6
        properties = {
          title  = "Healthy / unhealthy targets"
          region = var.region
          stat   = "Maximum"
          period = 60
          metrics = [
            ["AWS/ApplicationELB", "HealthyHostCount", "LoadBalancer", aws_lb.this.arn_suffix, "TargetGroup", aws_lb_target_group.app.arn_suffix],
            [".", "UnHealthyHostCount", ".", ".", ".", "."],
          ]
        }
      },
    ]
  })
}
