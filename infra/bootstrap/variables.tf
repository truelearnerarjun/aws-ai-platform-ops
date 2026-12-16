variable "project" {
  description = "Name prefix for every resource."
  type        = string
  default     = "aiops"
}

variable "region" {
  description = "AWS region for the whole platform."
  type        = string
  default     = "ap-southeast-2"
}

variable "github_repo" {
  description = "GitHub repository allowed to assume the CI role, as owner/name."
  type        = string
  default     = "truelearnerarjun/aws-ai-platform-ops"
}

variable "alert_email" {
  description = "Email for budget, cost-anomaly and AI-ops alerts. Keep it in an untracked terraform.tfvars."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be a valid email address."
  }
}

variable "monthly_budget_usd" {
  description = "Monthly cost budget. Alerts at 50% and 80% actual, 100% forecast."
  type        = number
  default     = 10
}
