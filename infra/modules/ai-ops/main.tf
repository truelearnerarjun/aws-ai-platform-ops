terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition

  service_arn = "arn:${local.partition}:ecs:${local.region}:${local.account_id}:service/${var.ecs_cluster}/${var.ecs_service}"

  lambda_env = {
    PROJECT                = var.name
    EVENTS_TABLE           = aws_dynamodb_table.events.name
    SNS_TOPIC_ARN          = aws_sns_topic.alerts.arn
    MODEL_FAST             = var.model_fast
    MODEL_DEEP             = var.model_deep
    OPS_KEY_PARAM          = aws_ssm_parameter.ops_key.name
    CHAOS_KEY_PARAM        = aws_ssm_parameter.chaos_key.name
    DEMO_STATE_PARAM       = aws_ssm_parameter.demo_state.name
    DEMO_CODEBUILD_PROJECT = var.demo_codebuild_project
    PIPELINE_NAME          = var.pipeline_name
    ECS_CLUSTER            = var.ecs_cluster
    ECS_SERVICE            = var.ecs_service
    ALARM_PREFIX           = var.alarm_prefix
    CHAT_DAILY_LIMIT       = tostring(var.chat_daily_limit)
    AUTO_REMEDIATE         = tostring(var.auto_remediate)
    MAX_DESIRED_COUNT      = tostring(var.max_desired_count)
    BUDGET_NAME            = var.budget_name
    APP_LOG_GROUP          = var.app_log_group
  }

  functions = {
    api = {
      handler     = "aiops.api.handler"
      timeout     = 90
      memory      = 512
      role        = "api"
      description = "Ops API + ChatOps agent (Claude tool use) behind CloudFront"
    }
    incident-collect = {
      handler     = "aiops.incident.collect"
      timeout     = 60
      memory      = 256
      role        = "incident"
      description = "Incident responder: gather alarm, metrics, logs, deployments"
    }
    incident-analyze = {
      handler     = "aiops.incident.analyze"
      timeout     = 300 # deep model, up to 8k output tokens with adaptive thinking
      memory      = 256
      role        = "incident"
      description = "Incident responder: Claude root-cause analysis"
    }
    incident-remediate = {
      handler     = "aiops.incident.remediate"
      timeout     = 60
      memory      = 256
      role        = "incident"
      description = "Incident responder: allow-listed, rate-limited remediation"
    }
    incident-record = {
      handler     = "aiops.incident.record"
      timeout     = 30
      memory      = 256
      role        = "incident"
      description = "Incident responder: record event and email the report"
    }
  }
}

############################################
# Event store + alerting
############################################
resource "aws_dynamodb_table" "events" {
  name         = "${var.name}-events"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  ttl {
    attribute_name = "ttl"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }
}

resource "aws_sns_topic" "alerts" {
  name              = "${var.name}-alerts"
  kms_master_key_id = "alias/aws/sns"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

############################################
# Secrets (SSM SecureString, standard tier = free)
############################################
resource "random_password" "ops_key" {
  length  = 32
  special = false
}

resource "random_password" "chaos_key" {
  length  = 32
  special = false
}

resource "aws_ssm_parameter" "ops_key" {
  name        = "/${var.name}/ops-api-key"
  description = "Operator key for protected Ops API routes (chat, chaos, demo control)."
  type        = "SecureString"
  value       = random_password.ops_key.result
}

resource "aws_ssm_parameter" "chaos_key" {
  name        = "/${var.name}/chaos-key"
  description = "Shared secret between the Ops API and the demo app chaos endpoints."
  type        = "SecureString"
  value       = random_password.chaos_key.result
}

resource "aws_ssm_parameter" "demo_state" {
  name        = "/${var.name}/demo/state"
  description = "Written by the demo CodeBuild job: is the ephemeral environment up, where, until when."
  type        = "String"
  value       = jsonencode({ up = false, url = null, expires_at = null, updated_at = null })

  lifecycle {
    ignore_changes = [value]
  }
}

############################################
# Lambda package (one zip, many handlers)
############################################
data "archive_file" "package" {
  type        = "zip"
  source_dir  = var.src_dir
  output_path = "${path.root}/.build/${var.name}-lambda.zip"
  excludes    = ["**/__pycache__/**", "**/*.pyc", "**/*.egg-info/**"]
}

resource "aws_cloudwatch_log_group" "functions" {
  for_each          = local.functions
  name              = "/aws/lambda/${var.name}-${each.key}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "this" {
  for_each = local.functions

  function_name    = "${var.name}-${each.key}"
  description      = each.value.description
  role             = aws_iam_role.lambda[each.value.role].arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = each.value.handler
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  filename         = data.archive_file.package.output_path
  source_code_hash = data.archive_file.package.output_base64sha256

  environment {
    variables = local.lambda_env
  }

  tracing_config {
    mode = "Active"
  }

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.functions[each.key].name
  }

  depends_on = [aws_cloudwatch_log_group.functions]
}

# Private Function URL: only CloudFront (SigV4 via Origin Access Control) can call it.
resource "aws_lambda_function_url" "api" {
  function_name      = aws_lambda_function.this["api"].function_name
  authorization_type = "AWS_IAM"
}

############################################
# Step Functions: the AI incident responder
############################################
resource "aws_cloudwatch_log_group" "sfn" {
  name              = "/aws/vendedlogs/states/${var.name}-incident-responder"
  retention_in_days = var.log_retention_days
}

resource "aws_sfn_state_machine" "incident" {
  name     = "${var.name}-incident-responder"
  role_arn = aws_iam_role.sfn.arn
  type     = "STANDARD"

  definition = templatefile("${path.module}/incident-responder.asl.json", {
    collect_arn   = aws_lambda_function.this["incident-collect"].arn
    analyze_arn   = aws_lambda_function.this["incident-analyze"].arn
    remediate_arn = aws_lambda_function.this["incident-remediate"].arn
    record_arn    = aws_lambda_function.this["incident-record"].arn
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.sfn.arn}:*"
    include_execution_data = true
    level                  = "ERROR"
  }

  tracing_configuration {
    enabled = true
  }
}

# Any demo alarm entering ALARM starts an AI investigation.
resource "aws_cloudwatch_event_rule" "alarm" {
  name        = "${var.name}-alarm-to-ai-responder"
  description = "CloudWatch alarm -> Step Functions AI incident responder"

  event_pattern = jsonencode({
    source        = ["aws.cloudwatch"]
    "detail-type" = ["CloudWatch Alarm State Change"]
    detail = {
      alarmName = [{ prefix = var.alarm_prefix }]
      state     = { value = ["ALARM"] }
    }
  })
}

resource "aws_cloudwatch_event_target" "alarm" {
  rule     = aws_cloudwatch_event_rule.alarm.name
  arn      = aws_sfn_state_machine.incident.arn
  role_arn = aws_iam_role.events.arn
}
