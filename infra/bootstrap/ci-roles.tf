############################################
# CI/CD service roles live in bootstrap, outside the pipeline's reach:
# the pipeline can manage aiops-* workload roles but is explicitly denied
# from touching its own roles (no self-escalation).
############################################
locals {
  p                = data.aws_partition.current.partition
  artifacts_bucket = "${var.project}-pipeline-artifacts-${local.account_id}"
  protected_roles = [
    "arn:${local.p}:iam::${local.account_id}:role/${var.project}-ci-*",
    aws_iam_role.github_actions.arn,
  ]
}

data "aws_iam_policy_document" "codebuild_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["codebuild.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

# Shared by every CodeBuild project: logs, artifacts, state, Claude, event store.
data "aws_iam_policy_document" "ci_common" {
  statement {
    sid     = "BuildLogs"
    actions = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [
      "arn:${local.p}:logs:${var.region}:${local.account_id}:log-group:/aws/codebuild/${var.project}-*",
      "arn:${local.p}:logs:${var.region}:${local.account_id}:log-group:/aws/codebuild/${var.project}-*:*",
    ]
  }

  statement {
    sid = "PipelineArtifacts"
    actions = [
      "s3:GetObject",
      "s3:GetObjectVersion",
      "s3:PutObject",
      "s3:GetBucketLocation",
      "s3:ListBucket",
    ]
    resources = [
      "arn:${local.p}:s3:::${local.artifacts_bucket}",
      "arn:${local.p}:s3:::${local.artifacts_bucket}/*",
    ]
  }

  statement {
    sid     = "TerraformState"
    actions = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"]
    resources = [
      aws_s3_bucket.state.arn,
      "${aws_s3_bucket.state.arn}/*",
    ]
  }

  statement {
    sid     = "ClaudeOnBedrock"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:${local.p}:bedrock:*:${local.account_id}:inference-profile/us.anthropic.claude-*",
      "arn:${local.p}:bedrock:*::foundation-model/anthropic.claude-*",
    ]
  }

  statement {
    sid     = "EventStoreAndAlerts"
    actions = ["dynamodb:PutItem", "sns:Publish"]
    resources = [
      "arn:${local.p}:dynamodb:${var.region}:${local.account_id}:table/${var.project}-events",
      "arn:${local.p}:sns:${var.region}:${local.account_id}:${var.project}-alerts",
    ]
  }

  statement {
    sid       = "UseGitHubConnection"
    actions   = ["codeconnections:UseConnection", "codestar-connections:UseConnection", "codeconnections:GetConnectionToken", "codeconnections:GetConnection"]
    resources = ["*"]
  }

  statement {
    sid = "TestReports"
    actions = [
      "codebuild:CreateReportGroup",
      "codebuild:CreateReport",
      "codebuild:UpdateReport",
      "codebuild:BatchPutTestCases",
      "codebuild:BatchPutCodeCoverages",
    ]
    resources = ["arn:${local.p}:codebuild:${var.region}:${local.account_id}:report-group/${var.project}-*"]
  }
}

############################################
# Read-only CI role: validate, security scan, plan, AI plan review
############################################
resource "aws_iam_role" "ci_readonly" {
  name               = "${var.project}-ci-readonly"
  description        = "CodeBuild: validate, scan, plan, AI review. Cannot change infrastructure."
  assume_role_policy = data.aws_iam_policy_document.codebuild_trust.json
}

resource "aws_iam_role_policy_attachment" "ci_readonly" {
  role       = aws_iam_role.ci_readonly.name
  policy_arn = "arn:${local.p}:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy" "ci_readonly" {
  name   = "ci-common"
  role   = aws_iam_role.ci_readonly.id
  policy = data.aws_iam_policy_document.ci_common.json
}

############################################
# Deployer CI role: apply + demo up/down
# PowerUser (no IAM) + IAM limited to aiops-* workload roles + explicit self-protection deny.
############################################
resource "aws_iam_role" "ci_deployer" {
  name               = "${var.project}-ci-deployer"
  description        = "CodeBuild: terraform apply and demo lifecycle. IAM scoped to ${var.project}-* workload roles."
  assume_role_policy = data.aws_iam_policy_document.codebuild_trust.json
}

resource "aws_iam_role_policy_attachment" "ci_deployer_poweruser" {
  role       = aws_iam_role.ci_deployer.name
  policy_arn = "arn:${local.p}:iam::aws:policy/PowerUserAccess"
}

data "aws_iam_policy_document" "ci_deployer_iam" {
  source_policy_documents = [data.aws_iam_policy_document.ci_common.json]

  statement {
    sid = "ManageWorkloadRoles"
    actions = [
      "iam:CreateRole",
      "iam:DeleteRole",
      "iam:UpdateRole",
      "iam:UpdateRoleDescription",
      "iam:UpdateAssumeRolePolicy",
      "iam:TagRole",
      "iam:UntagRole",
      "iam:PutRolePolicy",
      "iam:DeleteRolePolicy",
      "iam:AttachRolePolicy",
      "iam:DetachRolePolicy",
      "iam:PassRole",
    ]
    resources = ["arn:${local.p}:iam::${local.account_id}:role/${var.project}-*"]
  }

  statement {
    sid       = "ReadIam"
    actions   = ["iam:Get*", "iam:List*"]
    resources = ["*"]
  }

  statement {
    sid       = "ServiceLinkedRoles"
    actions   = ["iam:CreateServiceLinkedRole"]
    resources = ["arn:${local.p}:iam::${local.account_id}:role/aws-service-role/*"]
  }

  statement {
    sid    = "NoSelfEscalation"
    effect = "Deny"
    actions = [
      "iam:UpdateRole",
      "iam:UpdateAssumeRolePolicy",
      "iam:PutRolePolicy",
      "iam:DeleteRolePolicy",
      "iam:AttachRolePolicy",
      "iam:DetachRolePolicy",
      "iam:DeleteRole",
      "iam:TagRole",
      "iam:UntagRole",
    ]
    resources = local.protected_roles
  }

  # CI roles may only be handed to the CI services themselves (never to Lambda, EC2, ECS...).
  statement {
    sid       = "PassCiRolesOnlyToCiServices"
    effect    = "Deny"
    actions   = ["iam:PassRole"]
    resources = local.protected_roles
    condition {
      test     = "StringNotEquals"
      variable = "iam:PassedToService"
      values   = ["codebuild.amazonaws.com", "codepipeline.amazonaws.com", "scheduler.amazonaws.com"]
    }
  }

  statement {
    sid       = "ProtectStateBucket"
    effect    = "Deny"
    actions   = ["s3:DeleteBucket", "s3:PutBucketPolicy", "s3:DeleteBucketPolicy", "s3:PutBucketVersioning"]
    resources = [aws_s3_bucket.state.arn]
  }
}

resource "aws_iam_role_policy" "ci_deployer" {
  name   = "ci-deployer"
  role   = aws_iam_role.ci_deployer.id
  policy = data.aws_iam_policy_document.ci_deployer_iam.json
}

############################################
# CodePipeline service role
############################################
data "aws_iam_policy_document" "pipeline_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["codepipeline.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "ci_pipeline" {
  name               = "${var.project}-ci-pipeline"
  assume_role_policy = data.aws_iam_policy_document.pipeline_trust.json
}

data "aws_iam_policy_document" "ci_pipeline" {
  statement {
    sid = "Artifacts"
    actions = [
      "s3:GetObject",
      "s3:GetObjectVersion",
      "s3:GetBucketVersioning",
      "s3:GetBucketLocation",
      "s3:PutObject",
      "s3:PutObjectAcl",
      "s3:ListBucket",
    ]
    resources = [
      "arn:${local.p}:s3:::${local.artifacts_bucket}",
      "arn:${local.p}:s3:::${local.artifacts_bucket}/*",
    ]
  }

  statement {
    sid       = "RunBuilds"
    actions   = ["codebuild:StartBuild", "codebuild:BatchGetBuilds", "codebuild:StopBuild"]
    resources = ["arn:${local.p}:codebuild:${var.region}:${local.account_id}:project/${var.project}-*"]
  }

  statement {
    sid       = "GitHubSource"
    actions   = ["codeconnections:UseConnection", "codestar-connections:UseConnection"]
    resources = ["*"]
  }

  statement {
    sid       = "ApprovalNotifications"
    actions   = ["sns:Publish"]
    resources = ["arn:${local.p}:sns:${var.region}:${local.account_id}:${var.project}-alerts"]
  }
}

resource "aws_iam_role_policy" "ci_pipeline" {
  name   = "pipeline"
  role   = aws_iam_role.ci_pipeline.id
  policy = data.aws_iam_policy_document.ci_pipeline.json
}

############################################
# EventBridge Scheduler role: auto-destroys the demo environment
############################################
data "aws_iam_policy_document" "scheduler_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "ci_scheduler" {
  name               = "${var.project}-ci-scheduler"
  description        = "Lets EventBridge Scheduler start the demo teardown build."
  assume_role_policy = data.aws_iam_policy_document.scheduler_trust.json
}

data "aws_iam_policy_document" "ci_scheduler" {
  statement {
    actions   = ["codebuild:StartBuild"]
    resources = ["arn:${local.p}:codebuild:${var.region}:${local.account_id}:project/${var.project}-demo"]
  }
}

resource "aws_iam_role_policy" "ci_scheduler" {
  name   = "start-demo-teardown"
  role   = aws_iam_role.ci_scheduler.id
  policy = data.aws_iam_policy_document.ci_scheduler.json
}
