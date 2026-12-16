variable "name" {
  description = "Name prefix."
  type        = string
}

variable "region" {
  description = "AWS region (for endpoint service names)."
  type        = string
}

variable "cidr_block" {
  description = "VPC CIDR."
  type        = string
  default     = "10.40.0.0/16"

  validation {
    condition     = can(cidrhost(var.cidr_block, 0)) && tonumber(split("/", var.cidr_block)[1]) <= 16
    error_message = "cidr_block must be a valid CIDR of /16 or larger."
  }
}

variable "az_count" {
  description = "Number of Availability Zones (2 minimum for an ALB)."
  type        = number
  default     = 2

  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be 2 or 3."
  }
}

variable "enable_flow_logs" {
  description = "Capture REJECTed traffic to CloudWatch Logs."
  type        = bool
  default     = true
}
