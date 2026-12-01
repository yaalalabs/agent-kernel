# All set by terraform_env.sh from the AK_BENCH_* inputs, except region (terraform.tfvars) and the two secrets
# (TF_VAR_auth_secret / TF_VAR_openai_api_key, set by deploy.sh / destroy.sh).

variable "deployment_id" {
  type        = string
  description = "AK_BENCH_DEPLOYMENT_ID: the resource prefix, the SSM prefix and the ak-bench-run-id tag"
}

variable "region" {
  type        = string
  description = "AWS region to deploy to (terraform.tfvars)"
}

variable "dist_dir" {
  type        = string
  description = "The folder holding deploy.sh's packages (dist_<entry file>.zip, or the folder dist_agent_runner), relative to this folder"
}

variable "host_settings" {
  type        = string
  description = "AK_BENCH_HOST_SETTINGS: JSON of host_settings.lambda; only lambda_insights (default true) is read"
}

variable "mock_min_delay_s" {
  type        = string
  description = "AK_BENCH_MOCK_AGENT_MIN_DELAY_S as given; null with the real agent"
  default     = null
}

variable "mock_max_delay_s" {
  type        = string
  description = "AK_BENCH_MOCK_AGENT_MAX_DELAY_S as given; null with the real agent"
  default     = null

  # 10 = main.tf local.batch_size, 60 = the runner timeout (local.tiers.runner.timeout)
  validation {
    condition     = var.mock_max_delay_s == null || try(tonumber(var.mock_max_delay_s) * 10 < 60, false)
    error_message = "batch_size 10 x mock_agent.max_delay must stay under the 60 s agent runner timeout (max_delay under 6 s)."
  }
}

variable "auth_secret" {
  type        = string
  description = "AK_BENCH_AUTH_SECRET, stored as an SSM SecureString"
  sensitive   = true
}

variable "openai_api_key" {
  type        = string
  description = "OPENAI_API_KEY for the real agent, stored as an SSM SecureString; unused with the mock agent"
  sensitive   = true
  default     = null

  validation {
    condition     = var.mock_max_delay_s != null || try(length(var.openai_api_key) > 0, false)
    error_message = "the real agent (no mock_agent delays) needs OPENAI_API_KEY in the environment."
  }
}
