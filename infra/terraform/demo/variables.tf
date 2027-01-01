variable "region" {
  type    = string
  default = "us-east-1"
}
variable "owner" {
  type        = string
  description = "Owner tag (name or alias; no email needed)"
}
variable "expires_at" {
  type        = string
  description = "ExpiresAt tag, e.g. 2027-03-31"
}
variable "instance_type" {
  type    = string
  default = "t3a.xlarge" # 4 vCPU / 16 GiB; $0.1504/h planning input (doc 06 §6)
}
variable "architecture" {
  type        = string
  default     = "x86_64"
  description = "x86_64 (t3a) or arm64 (t4g, Graviton). Must match the pushed image architecture."
  validation {
    condition     = contains(["x86_64", "arm64"], var.architecture)
    error_message = "architecture must be x86_64 or arm64"
  }
}
variable "allow_destroy_with_data" {
  type        = bool
  default     = false
  description = "Ephemeral sessions only: let terraform destroy remove non-empty artifact bucket and ECR images"
}
variable "ami_id" {
  type        = string
  default     = ""
  description = "Override AMI; default is the latest Amazon Linux 2023 x86_64 from SSM"
}
variable "monthly_budget_usd" {
  type    = number
  default = 40
}
variable "budget_thresholds_usd" {
  type    = list(number)
  default = [20, 30, 40]
}
variable "budget_email" {
  type        = string
  default     = ""
  description = "Budget notification destination. Empty = no notifications are sent."
}
variable "alarm_topic_arn" {
  type    = string
  default = ""
}
variable "stop_schedule" {
  type    = string
  default = "cron(0 23 * * ? *)"
}
variable "stop_timezone" {
  type    = string
  default = "America/New_York"
}
variable "enable_bedrock" {
  type    = bool
  default = false
}
variable "bedrock_model_arns" {
  type        = list(string)
  default     = []
  description = "Exact model/inference-profile ARNs allowed when enable_bedrock = true"
  validation {
    condition     = alltrue([for a in var.bedrock_model_arns : !strcontains(a, "*")])
    error_message = "Use exact Bedrock ARNs; wildcards are not allowed."
  }
}
