# All set by terraform_env.sh from the AK_BENCH_* inputs, except region (terraform.tfvars), the two secrets
# (TF_VAR_auth_secret / TF_VAR_openai_api_key, set by deploy.sh / destroy.sh) and the optional network IDs below
# (TF_VAR_vpc_id / TF_VAR_private_subnet_ids / TF_VAR_security_group_id, exported by the caller).

variable "deployment_id" {
  type        = string
  description = "AK_BENCH_DEPLOYMENT_ID: the resource prefix, the SSM prefix and the ak-bench-run-id tag"
}

variable "region" {
  type        = string
  description = "AWS region to deploy to (terraform.tfvars)"
}

variable "vpc_id" {
  type        = string
  description = "An existing VPC to deploy the functions into; null: the module creates one"
  default     = null
}

variable "private_subnet_ids" {
  type        = list(string)
  description = "Private subnets of vpc_id for the functions, e.g. TF_VAR_private_subnet_ids='[\"subnet-a\",\"subnet-b\"]'"
  default     = null

  validation {
    condition     = (var.vpc_id == null) == (var.private_subnet_ids == null)
    error_message = "set TF_VAR_vpc_id and TF_VAR_private_subnet_ids together, or neither (the module then creates a VPC)."
  }
}

variable "security_group_id" {
  type        = string
  description = "An existing security group of vpc_id for every function; null: the module creates one per tier"
  default     = null

  validation {
    condition     = var.security_group_id == null || var.vpc_id != null
    error_message = "TF_VAR_security_group_id needs TF_VAR_vpc_id: a created VPC can't use an existing security group."
  }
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
