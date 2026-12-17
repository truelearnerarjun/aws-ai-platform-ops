# Opt-in EKS layer: the same app, the same VPC and the same ECR image as the ECS demo, run on
# Kubernetes with the Helm chart in k8s/aiops-app. It is NOT part of the default deploy: apply it
# for a recording or an interview, then destroy it (control plane ~$0.10/h + 2 Spot t4g nodes).
#
# Cost rules carried over from the platform: no NAT gateway (nodes sit in the public subnets,
# inbound is closed by the security groups EKS manages), Spot Graviton nodes, 14-day log retention.
#
# Status: validated and Checkov-scanned in CI, never applied. Before a first apply, note that the
# platform's public subnets do not auto-assign public IPs (map_public_ip_on_launch = false), and
# without one (or a NAT gateway) nodes cannot reach ECR or join the cluster. Turn on public IPs
# for those subnets, or give the node group private subnets with a NAT, as part of that first run.

data "terraform_remote_state" "platform" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "platform/terraform.tfstate"
    region = var.region
  }
}

data "aws_partition" "current" {}

locals {
  p    = data.terraform_remote_state.platform.outputs
  name = "${var.project}-eks"
  arn  = data.aws_partition.current.partition
}

############################################
# Control plane
############################################
data "aws_iam_policy_document" "cluster_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["eks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "cluster" {
  name               = "${local.name}-cluster"
  assume_role_policy = data.aws_iam_policy_document.cluster_trust.json
}

resource "aws_iam_role_policy_attachment" "cluster" {
  role       = aws_iam_role.cluster.name
  policy_arn = "arn:${local.arn}:iam::aws:policy/AmazonEKSClusterPolicy"
}

# Control-plane logs: who called the API (audit), auth decisions, and the scheduler's choices.
resource "aws_cloudwatch_log_group" "cluster" {
  name              = "/aws/eks/${local.name}/cluster"
  retention_in_days = var.log_retention_days
}

resource "aws_eks_cluster" "this" {
  #checkov:skip=CKV_AWS_58:EKS envelope-encrypts all Kubernetes API data (Secrets included) by default with an AWS-owned key on 1.28+; a customer-managed key is $1/month, the same trade-off as the platform's other CMK skips.
  #checkov:skip=CKV_AWS_39:No VPN or bastion in a <$10/month portfolio; the public endpoint is limited to api_allowed_cidrs and every call needs IAM auth.
  #checkov:skip=CKV_AWS_38:public_access_cidrs comes from api_allowed_cidrs, whose validation rejects 0.0.0.0/0 (Checkov cannot read variable validation).
  name     = local.name
  version  = var.kubernetes_version
  role_arn = aws_iam_role.cluster.arn

  enabled_cluster_log_types = ["api", "audit", "authenticator", "controllerManager", "scheduler"]

  # IAM access entries instead of the legacy aws-auth ConfigMap.
  access_config {
    authentication_mode                         = "API"
    bootstrap_cluster_creator_admin_permissions = false # admins come only from admin_principal_arns
  }

  vpc_config {
    subnet_ids              = local.p.public_subnet_ids
    endpoint_private_access = true
    endpoint_public_access  = true
    public_access_cidrs     = var.api_allowed_cidrs
  }

  upgrade_policy {
    support_type = "STANDARD" # never drift into paid extended support
  }

  depends_on = [
    aws_iam_role_policy_attachment.cluster,
    aws_cloudwatch_log_group.cluster,
  ]
}

resource "aws_eks_access_entry" "admin" {
  for_each      = toset(var.admin_principal_arns)
  cluster_name  = aws_eks_cluster.this.name
  principal_arn = each.value
}

resource "aws_eks_access_policy_association" "admin" {
  for_each      = toset(var.admin_principal_arns)
  cluster_name  = aws_eks_cluster.this.name
  principal_arn = each.value
  policy_arn    = "arn:${local.arn}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"

  access_scope {
    type = "cluster"
  }

  depends_on = [aws_eks_access_entry.admin]
}

############################################
# Nodes: managed node group, Spot Graviton, IMDSv2 only
############################################
data "aws_iam_policy_document" "node_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "node" {
  name               = "${local.name}-node"
  assume_role_policy = data.aws_iam_policy_document.node_trust.json
}

resource "aws_iam_role_policy_attachment" "node" {
  for_each = toset([
    "AmazonEKSWorkerNodePolicy",
    "AmazonEKS_CNI_Policy",
    "AmazonEC2ContainerRegistryReadOnly", # pull the app image from the platform's ECR repository
  ])
  role       = aws_iam_role.node.name
  policy_arn = "arn:${local.arn}:iam::aws:policy/${each.value}"
}

resource "aws_launch_template" "node" {
  name_prefix = "${local.name}-node-"

  metadata_options {
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1          # pods cannot reach the node's instance credentials
    http_endpoint               = "enabled"
  }

  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_size = 20
      volume_type = "gp3"
      encrypted   = true
    }
  }

  tag_specifications {
    resource_type = "instance"
    tags          = { Name = "${local.name}-node" }
  }
}

resource "aws_eks_node_group" "spot" {
  cluster_name    = aws_eks_cluster.this.name
  node_group_name = "spot-arm64"
  node_role_arn   = aws_iam_role.node.arn
  subnet_ids      = local.p.public_subnet_ids
  ami_type        = "AL2023_ARM_64_STANDARD"
  capacity_type   = "SPOT"
  instance_types  = var.node_instance_types

  scaling_config {
    desired_size = var.node_count
    min_size     = 1
    max_size     = var.node_count + 1
  }

  update_config {
    max_unavailable = 1
  }

  launch_template {
    id      = aws_launch_template.node.id
    version = aws_launch_template.node.latest_version
  }

  depends_on = [aws_iam_role_policy_attachment.node]
}

############################################
# Add-ons: metrics-server makes the chart's HorizontalPodAutoscaler work
############################################
resource "aws_eks_addon" "metrics_server" {
  cluster_name = aws_eks_cluster.this.name
  addon_name   = "metrics-server"
  depends_on   = [aws_eks_node_group.spot]
}
