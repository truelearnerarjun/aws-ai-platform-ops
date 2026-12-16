############################################
# Lambda roles: "api" (read-only ops + chat + demo/chaos triggers)
#               "incident" (read-only ops + guarded ECS writes)
############################################
data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  for_each           = toset(["api", "incident"])
  name               = "${var.name}-lambda-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy_attachment" "xray" {
  for_each   = aws_iam_role.lambda
  role       = each.value.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

data "aws_iam_policy_document" "lambda_common" {
  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [for lg in aws_cloudwatch_log_group.functions : "${lg.arn}:*"]
  }

  statement {
    sid     = "ClaudeOnBedrock"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:${local.partition}:bedrock:*:${local.account_id}:inference-profile/us.anthropic.claude-*",
      "arn:${local.partition}:bedrock:*::foundation-model/anthropic.claude-*",
    ]
  }

  statement {
    sid = "EventStore"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:Query",
    ]
    resources = [aws_dynamodb_table.events.arn]
  }

  statement {
    sid       = "Alerts"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }

  statement {
    sid     = "ReadParams"
    actions = ["ssm:GetParameter"]
    resources = [
      aws_ssm_parameter.ops_key.arn,
      aws_ssm_parameter.chaos_key.arn,
      aws_ssm_parameter.demo_state.arn,
    ]
  }

  statement {
    sid = "ObserveWorkload"
    actions = [
      "ecs:DescribeServices",
      "ecs:DescribeTaskDefinition",
      "ecs:ListTaskDefinitions",
      "ecs:ListTasks",
      "ecs:DescribeTasks",
      "elasticloadbalancing:DescribeLoadBalancers",
      "elasticloadbalancing:DescribeTargetGroups",
      "elasticloadbalancing:DescribeTargetHealth",
      "cloudwatch:GetMetricData",
      "cloudwatch:DescribeAlarms",
      "cloudwatch:DescribeAlarmHistory",
      "codepipeline:GetPipelineState",
      "codepipeline:ListPipelineExecutions",
    ]
    resources = ["*"] # Describe/List/GetMetricData APIs do not support resource-level permissions
  }

  statement {
    sid     = "QueryAppLogs"
    actions = ["logs:StartQuery", "logs:FilterLogEvents", "logs:DescribeLogGroups"]
    resources = [
      "arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:${var.app_log_group}",
      "arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:${var.app_log_group}:*",
    ]
  }

  statement {
    sid       = "QueryResults"
    actions   = ["logs:GetQueryResults", "logs:StopQuery"]
    resources = ["*"]
  }

  statement {
    sid       = "Budget"
    actions   = ["budgets:ViewBudget"]
    resources = ["arn:${local.partition}:budgets::${local.account_id}:budget/${var.budget_name}"]
  }
}

data "aws_iam_policy_document" "api_extra" {
  source_policy_documents = [data.aws_iam_policy_document.lambda_common.json]

  statement {
    sid       = "LaunchOrTearDownDemo"
    actions   = ["codebuild:StartBuild"]
    resources = ["arn:${local.partition}:codebuild:${local.region}:${local.account_id}:project/${var.demo_codebuild_project}"]
  }
}

data "aws_iam_policy_document" "incident_extra" {
  source_policy_documents = [data.aws_iam_policy_document.lambda_common.json]

  statement {
    sid       = "GuardedRemediation"
    actions   = ["ecs:UpdateService"]
    resources = [local.service_arn]
  }
}

resource "aws_iam_role_policy" "api" {
  name   = "ops-api"
  role   = aws_iam_role.lambda["api"].id
  policy = data.aws_iam_policy_document.api_extra.json
}

resource "aws_iam_role_policy" "incident" {
  name   = "incident-responder"
  role   = aws_iam_role.lambda["incident"].id
  policy = data.aws_iam_policy_document.incident_extra.json
}

############################################
# Step Functions + EventBridge roles
############################################
data "aws_iam_policy_document" "sfn_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "sfn" {
  name               = "${var.name}-incident-responder-sfn"
  assume_role_policy = data.aws_iam_policy_document.sfn_trust.json
}

data "aws_iam_policy_document" "sfn" {
  statement {
    sid     = "InvokeSteps"
    actions = ["lambda:InvokeFunction"]
    resources = [
      for k, f in aws_lambda_function.this : f.arn if startswith(k, "incident-")
    ]
  }

  statement {
    sid = "VendedLogs"
    actions = [
      "logs:CreateLogDelivery",
      "logs:GetLogDelivery",
      "logs:UpdateLogDelivery",
      "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries",
      "logs:PutResourcePolicy",
      "logs:DescribeResourcePolicies",
      "logs:DescribeLogGroups",
    ]
    resources = ["*"]
  }

  statement {
    sid = "Tracing"
    actions = [
      "xray:PutTraceSegments",
      "xray:PutTelemetryRecords",
      "xray:GetSamplingRules",
      "xray:GetSamplingTargets",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "sfn" {
  name   = "incident-responder"
  role   = aws_iam_role.sfn.id
  policy = data.aws_iam_policy_document.sfn.json
}

data "aws_iam_policy_document" "events_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "events" {
  name               = "${var.name}-alarm-to-sfn"
  assume_role_policy = data.aws_iam_policy_document.events_trust.json
}

data "aws_iam_policy_document" "events" {
  statement {
    actions   = ["states:StartExecution"]
    resources = [aws_sfn_state_machine.incident.arn]
  }
}

resource "aws_iam_role_policy" "events" {
  name   = "start-incident-responder"
  role   = aws_iam_role.events.id
  policy = data.aws_iam_policy_document.events.json
}
