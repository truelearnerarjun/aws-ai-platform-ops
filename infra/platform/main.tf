data "aws_caller_identity" "current" {}

locals {
  account_id    = data.aws_caller_identity.current.account_id
  state_bucket  = "${var.project}-tfstate-${local.account_id}"
  app_log_group = "/${var.project}/demo/app"
  alarm_prefix  = "${var.project}-demo-"
  ecs_service   = "${var.project}-app"
  repo_root     = "${path.module}/../.."
}

# CI roles are owned by the bootstrap layer (the pipeline cannot modify them).
data "aws_iam_role" "ci" {
  for_each = toset(["readonly", "deployer", "pipeline", "scheduler"])
  name     = "${var.project}-ci-${each.key}"
}

############################################
# Network: 2 AZs, public + isolated tiers, no NAT
############################################
module "network" {
  source = "../modules/network"

  name       = var.project
  region     = var.region
  cidr_block = var.vpc_cidr
}

############################################
# Container registry + cluster (the cluster is free; tasks only exist in the demo layer)
############################################
resource "aws_ecr_repository" "app" {
  name                 = "${var.project}-app"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}

resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the 15 newest images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 15
      }
      action = { type = "expire" }
    }]
  })
}

resource "aws_ecs_cluster" "this" {
  name = var.project

  setting {
    name  = "containerInsights"
    value = "disabled" # per-metric charges; ALB + service metrics + AI analysis cover the demo
  }
}

resource "aws_ecs_cluster_capacity_providers" "this" {
  cluster_name       = aws_ecs_cluster.this.name
  capacity_providers = ["FARGATE", "FARGATE_SPOT"]

  # One on-demand task as a floor, the rest on Spot (~70% cheaper).
  default_capacity_provider_strategy {
    capacity_provider = "FARGATE"
    base              = 1
    weight            = 1
  }

  default_capacity_provider_strategy {
    capacity_provider = "FARGATE_SPOT"
    weight            = 3
  }
}

# Lives in the platform layer so app logs (and the AI's evidence) survive demo teardown.
resource "aws_cloudwatch_log_group" "app" {
  name              = local.app_log_group
  retention_in_days = 14
}

############################################
# AI Ops: event store, Claude-powered Lambdas, incident responder
############################################
module "ai_ops" {
  source = "../modules/ai-ops"

  name                   = var.project
  src_dir                = "${local.repo_root}/src"
  alert_email            = var.alert_email
  model_fast             = var.model_fast
  model_deep             = var.model_deep
  ecs_cluster            = aws_ecs_cluster.this.name
  ecs_service            = local.ecs_service
  app_log_group          = aws_cloudwatch_log_group.app.name
  demo_codebuild_project = "${var.project}-demo"
  pipeline_name          = "${var.project}-pipeline"
  budget_name            = "${var.project}-monthly"
  alarm_prefix           = local.alarm_prefix
  auto_remediate         = var.auto_remediate
  max_desired_count      = var.max_desired_count
  chat_daily_limit       = var.chat_daily_limit
}

############################################
# AI Ops Console: S3 + CloudFront, /api/* -> private Lambda URL
############################################
module "dashboard" {
  source = "../modules/dashboard"

  name              = var.project
  site_dir          = "${local.repo_root}/dashboard"
  api_function_name = module.ai_ops.api_function_name
  api_function_url  = module.ai_ops.api_function_url
}

############################################
# CI/CD: CodePipeline V2 with AI review + human gate; demo lifecycle job
############################################
module "cicd" {
  source = "../modules/cicd"

  name              = var.project
  github_repo       = var.github_repo
  terraform_version = var.terraform_version
  state_bucket      = local.state_bucket
  readonly_role_arn = data.aws_iam_role.ci["readonly"].arn
  deployer_role_arn = data.aws_iam_role.ci["deployer"].arn
  pipeline_role_arn = data.aws_iam_role.ci["pipeline"].arn
  sns_topic_arn     = module.ai_ops.sns_topic_arn
  dashboard_url     = module.dashboard.url

  build_env = {
    TF_VAR_alert_email = var.alert_email # keeps the SNS email subscription in pipeline plans
    EVENTS_TABLE       = module.ai_ops.events_table_name
    SNS_TOPIC_ARN      = module.ai_ops.sns_topic_arn
    MODEL_DEEP         = var.model_deep
    MODEL_FAST         = var.model_fast
    ECR_REPO_URL       = aws_ecr_repository.app.repository_url
    DEMO_STATE_PARAM   = module.ai_ops.demo_state_param
    DEMO_PROJECT       = "${var.project}-demo"
    SCHEDULER_ROLE_ARN = data.aws_iam_role.ci["scheduler"].arn
    DASHBOARD_URL      = module.dashboard.url
    DASHBOARD_DIST_ID  = module.dashboard.distribution_id
  }
}
