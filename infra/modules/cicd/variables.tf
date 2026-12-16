variable "name" {
  type = string
}

variable "github_repo" {
  description = "owner/name"
  type        = string
}

variable "branch" {
  type    = string
  default = "main"
}

variable "terraform_version" {
  description = "Exact Terraform version installed in every build (one version everywhere)."
  type        = string
  default     = "1.14.3"
}

variable "build_image" {
  type    = string
  default = "aws/codebuild/amazonlinux-aarch64-standard:3.0"
}

variable "state_bucket" {
  type = string
}

variable "readonly_role_arn" {
  type = string
}

variable "deployer_role_arn" {
  type = string
}

variable "pipeline_role_arn" {
  type = string
}

variable "sns_topic_arn" {
  type = string
}

variable "dashboard_url" {
  type = string
}

variable "build_env" {
  description = "Extra environment variables for every build."
  type        = map(string)
  default     = {}
}
