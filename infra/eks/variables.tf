variable "project" {
  type    = string
  default = "aiops"
}

variable "region" {
  type    = string
  default = "ap-southeast-2"
}

variable "state_bucket" {
  description = "Remote state bucket (to read the platform layer's VPC and ECR outputs)."
  type        = string
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version. Check `aws eks describe-cluster-versions` for the versions on standard support."
  type        = string
  default     = "1.34"
}

variable "api_allowed_cidrs" {
  description = "CIDRs allowed to reach the public Kubernetes API endpoint, e.g. your own IP as x.x.x.x/32. Never 0.0.0.0/0."
  type        = list(string)

  validation {
    condition     = length(var.api_allowed_cidrs) > 0 && !contains(var.api_allowed_cidrs, "0.0.0.0/0")
    error_message = "List at least one CIDR, and never 0.0.0.0/0: the API endpoint must not be open to the internet."
  }
}

variable "admin_principal_arns" {
  description = "IAM principals (your SSO role or user) granted cluster-admin through EKS access entries."
  type        = list(string)

  validation {
    condition     = length(var.admin_principal_arns) > 0
    error_message = "Give at least one admin principal, or nobody can use the cluster."
  }
}

variable "node_instance_types" {
  description = "Graviton (arm64) Spot instances, matching the ARM64 image the pipeline builds for ECS."
  type        = list(string)
  default     = ["t4g.small", "t4g.medium"]
}

variable "node_count" {
  description = "Desired nodes (one per AZ). Min 1, max node_count + 1."
  type        = number
  default     = 2
}

variable "log_retention_days" {
  type    = number
  default = 14
}

variable "expires_at" {
  description = "ISO-8601 time this layer should be destroyed by (tag only; this layer is meant to live for hours)."
  type        = string
  default     = "unset"
}
