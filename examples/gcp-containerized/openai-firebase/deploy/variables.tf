variable "project_id" {
  type        = string
  description = "GCP project ID"
}

variable "region" {
  type        = string
  description = "Region"
}

variable "prefix" {
  type        = string
  description = "Prefix applied to every resource name"
}

variable "is_production" {
  description = "Is production"
  type        = bool
  default     = false
}

variable "openai_api_key" {
  description = "OpenAI API Key"
  type        = string
  sensitive   = true
}

variable "identity_platform_enabled" {
  description = "Whether Identity Platform is already enabled on the project: true imports its configuration, false creates it. It is enabled once per project and never disabled, `terraform destroy` included, so every deployment after the first sets true"
  type        = bool
  default     = false
}
