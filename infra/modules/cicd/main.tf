terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id

  common_env = merge({
    PROJECT        = var.name
    TF_VERSION     = var.terraform_version
    STATE_BUCKET   = var.state_bucket
    AWS_ACCOUNT_ID = local.account_id
  }, var.build_env)

  # ARM (Graviton) builders: cheaper, and the app + Lambdas run on arm64 too.
  projects = {
    validate = {
      description = "fmt, validate, tflint, Checkov, unit tests"
      buildspec   = "ci/buildspec-validate.yml"
      role        = var.readonly_role_arn
      privileged  = false
      timeout     = 20
    }
    plan = {
      description = "terraform plan + Claude plan review (risk score, findings, cost impact)"
      buildspec   = "ci/buildspec-plan.yml"
      role        = var.readonly_role_arn
      privileged  = false
      timeout     = 20
    }
    apply = {
      description = "Apply the approved plan, build + push the arm64 app image, roll the demo if it is up"
      buildspec   = "ci/buildspec-apply.yml"
      role        = var.deployer_role_arn
      privileged  = true
      timeout     = 45
    }
  }
}

############################################
# GitHub connection (one manual click in the console after first apply)
############################################
resource "aws_codestarconnections_connection" "github" {
  name          = "${var.name}-github"
  provider_type = "GitHub"
}

# Lets the standalone demo project clone the repo through the same connection.
resource "aws_codebuild_source_credential" "github" {
  auth_type   = "CODECONNECTIONS"
  server_type = "GITHUB"
  token       = aws_codestarconnections_connection.github.arn
}

############################################
# Artifact bucket
############################################
resource "aws_s3_bucket" "artifacts" {
  bucket        = "${var.name}-pipeline-artifacts-${local.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "aws:kms"
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_versioning" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    id     = "expire-artifacts"
    status = "Enabled"
    filter {}
    expiration {
      days = 30
    }
    noncurrent_version_expiration {
      noncurrent_days = 7
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

############################################
# CodeBuild projects
############################################
resource "aws_cloudwatch_log_group" "builds" {
  for_each          = merge(local.projects, { demo = {} })
  name              = "/aws/codebuild/${var.name}-${each.key}"
  retention_in_days = 14
}

resource "aws_codebuild_project" "pipeline" {
  for_each = local.projects

  name          = "${var.name}-${each.key}"
  description   = each.value.description
  service_role  = each.value.role
  build_timeout = each.value.timeout

  artifacts {
    type = "CODEPIPELINE"
  }

  source {
    type      = "CODEPIPELINE"
    buildspec = each.value.buildspec
  }

  environment {
    type            = "ARM_CONTAINER"
    compute_type    = "BUILD_GENERAL1_SMALL"
    image           = var.build_image
    privileged_mode = each.value.privileged

    dynamic "environment_variable" {
      for_each = local.common_env
      content {
        name  = environment_variable.key
        value = environment_variable.value
      }
    }
  }

  logs_config {
    cloudwatch_logs {
      group_name = aws_cloudwatch_log_group.builds[each.key].name
    }
  }
}

# Ephemeral demo environment: ACTION=up|down, HOURS, IMAGE_TAG.
# Started by the Ops API, GitHub Actions, the apply stage, or EventBridge Scheduler (auto-teardown).
resource "aws_codebuild_project" "demo" {
  name           = "${var.name}-demo"
  description    = "Create or destroy the demo layer (ALB + WAF + ECS Fargate) and schedule its auto-teardown"
  service_role   = var.deployer_role_arn
  build_timeout  = 45
  source_version = var.branch

  # Never run two demo builds at once (state lock would block the second anyway).
  concurrent_build_limit = 1

  artifacts {
    type = "NO_ARTIFACTS"
  }

  source {
    type            = "GITHUB"
    location        = "https://github.com/${var.github_repo}.git"
    git_clone_depth = 1
    buildspec       = "ci/buildspec-demo.yml"
  }

  environment {
    type            = "ARM_CONTAINER"
    compute_type    = "BUILD_GENERAL1_SMALL"
    image           = var.build_image
    privileged_mode = true

    dynamic "environment_variable" {
      for_each = merge(local.common_env, { ACTION = "up", HOURS = "2", IMAGE_TAG = "" })
      content {
        name  = environment_variable.key
        value = environment_variable.value
      }
    }
  }

  logs_config {
    cloudwatch_logs {
      group_name = aws_cloudwatch_log_group.builds["demo"].name
    }
  }

  depends_on = [aws_codebuild_source_credential.github]
}

############################################
# CodePipeline V2: Source -> Validate -> Plan + AI review -> Human approval -> Deploy
############################################
resource "aws_codepipeline" "this" {
  name           = "${var.name}-pipeline"
  role_arn       = var.pipeline_role_arn
  pipeline_type  = "V2"
  execution_mode = "QUEUED"

  artifact_store {
    type     = "S3"
    location = aws_s3_bucket.artifacts.bucket
  }

  trigger {
    provider_type = "CodeStarSourceConnection"
    git_configuration {
      source_action_name = "GitHub"
      push {
        branches {
          includes = [var.branch]
        }
        file_paths {
          excludes = ["docs/**", "**/*.md", ".github/**"]
        }
      }
    }
  }

  stage {
    name = "Source"
    action {
      name             = "GitHub"
      category         = "Source"
      owner            = "AWS"
      provider         = "CodeStarSourceConnection"
      version          = "1"
      output_artifacts = ["source"]
      configuration = {
        ConnectionArn        = aws_codestarconnections_connection.github.arn
        FullRepositoryId     = var.github_repo
        BranchName           = var.branch
        DetectChanges        = "false" # the V2 trigger above owns change detection
        OutputArtifactFormat = "CODE_ZIP"
      }
    }
  }

  stage {
    name = "Validate"
    action {
      name            = "LintScanTest"
      category        = "Build"
      owner           = "AWS"
      provider        = "CodeBuild"
      version         = "1"
      input_artifacts = ["source"]
      configuration = {
        ProjectName = aws_codebuild_project.pipeline["validate"].name
      }
    }
  }

  stage {
    name = "Plan"
    action {
      name             = "PlanAndAIReview"
      category         = "Build"
      owner            = "AWS"
      provider         = "CodeBuild"
      version          = "1"
      input_artifacts  = ["source"]
      output_artifacts = ["plan"]
      namespace        = "PlanVars"
      configuration = {
        ProjectName = aws_codebuild_project.pipeline["plan"].name
      }
    }
  }

  stage {
    name = "Approve"
    action {
      name     = "HumanApproval"
      category = "Approval"
      owner    = "AWS"
      provider = "Manual"
      version  = "1"
      configuration = {
        NotificationArn    = var.sns_topic_arn
        CustomData         = "AI plan review: risk #{PlanVars.RISK_LEVEL} (#{PlanVars.RISK_SCORE}/100), verdict #{PlanVars.VERDICT}. Changes: #{PlanVars.CHANGE_SUMMARY}. Full review in the AI Ops Console."
        ExternalEntityLink = var.dashboard_url
      }
    }
  }

  stage {
    name = "Deploy"
    action {
      name            = "ApplyAndShip"
      category        = "Build"
      owner           = "AWS"
      provider        = "CodeBuild"
      version         = "1"
      input_artifacts = ["source", "plan"]
      configuration = {
        ProjectName   = aws_codebuild_project.pipeline["apply"].name
        PrimarySource = "source"
      }
    }
  }
}
