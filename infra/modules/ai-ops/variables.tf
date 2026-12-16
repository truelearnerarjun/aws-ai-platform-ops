variable "name" {
  description = "Name prefix (aiops)."
  type        = string
}

variable "src_dir" {
  description = "Path to the Python source root containing the aiops package."
  type        = string
}

variable "alert_email" {
  description = "Email subscribed to the alerts topic. Empty string skips the subscription."
  type        = string
  default     = ""
}

variable "model_fast" {
  description = "Bedrock inference profile for chat and triage."
  type        = string
  default     = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
}

variable "model_deep" {
  description = "Bedrock inference profile for root-cause analysis."
  type        = string
  default     = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
}

variable "ecs_cluster" {
  type = string
}

variable "ecs_service" {
  type = string
}

variable "app_log_group" {
  description = "Log group the demo app writes to."
  type        = string
}

variable "demo_codebuild_project" {
  type = string
}

variable "pipeline_name" {
  type = string
}

variable "budget_name" {
  type = string
}

variable "alarm_prefix" {
  description = "Only alarms with this name prefix trigger the AI incident responder."
  type        = string
}

variable "auto_remediate" {
  description = "Allow the incident responder to act (scale out / rollback / redeploy) without a human."
  type        = bool
  default     = true
}

variable "max_desired_count" {
  description = "Hard ceiling the AI may scale the service to."
  type        = number
  default     = 4
}

variable "chat_daily_limit" {
  description = "Max ChatOps requests per UTC day (protects the Bedrock bill on a public dashboard)."
  type        = number
  default     = 150
}

variable "log_retention_days" {
  type    = number
  default = 14
}
