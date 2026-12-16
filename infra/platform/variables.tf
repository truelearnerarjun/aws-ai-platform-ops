variable "project" {
  type    = string
  default = "aiops"
}

variable "region" {
  type    = string
  default = "ap-southeast-2"
}

variable "github_repo" {
  description = "owner/name of this repository."
  type        = string
  default     = "truelearnerarjun/aws-ai-platform-ops"
}

variable "alert_email" {
  description = "Receives AI incident reports, drift reports and pipeline approvals. Keep it out of git (terraform.tfvars is ignored)."
  type        = string
  default     = ""
}

variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
}

variable "model_fast" {
  type    = string
  default = "au.anthropic.claude-haiku-4-5-20251001-v1:0"
}

variable "model_deep" {
  type    = string
  default = "au.anthropic.claude-haiku-4-5-20251001-v1:0"
}

variable "auto_remediate" {
  description = "Let the AI incident responder act on its own (within hard guardrails)."
  type        = bool
  default     = true
}

variable "max_desired_count" {
  type    = number
  default = 4
}

variable "chat_daily_limit" {
  type    = number
  default = 150
}

variable "terraform_version" {
  type    = string
  default = "1.14.3"
}
