variable "project" {
  type    = string
  default = "aiops"
}

variable "region" {
  type    = string
  default = "ap-southeast-2"
}

variable "state_bucket" {
  description = "Remote state bucket (to read the platform layer's outputs)."
  type        = string
}

variable "image_tag" {
  description = "Immutable image tag in ECR to run (git short SHA)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]{1,128}$", var.image_tag))
    error_message = "image_tag must be a valid, non-empty Docker tag."
  }
}

variable "desired_count" {
  description = "Tasks at launch (one per AZ)."
  type        = number
  default     = 2
}

variable "max_count" {
  description = "Autoscaling ceiling. Keep equal to the platform's max_desired_count."
  type        = number
  default     = 4
}

variable "task_cpu" {
  type    = number
  default = 256
}

variable "task_memory" {
  type    = number
  default = 512
}

variable "enable_waf" {
  description = "AWS WAF on the ALB (billed hourly while the demo runs)."
  type        = bool
  default     = true
}

variable "expires_at" {
  description = "ISO-8601 time the scheduler will destroy this layer (tag only)."
  type        = string
  default     = "unset"
}
