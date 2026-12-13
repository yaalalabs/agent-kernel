# All set by terraform_env.sh from the AK_BENCH_* inputs, except region (terraform.tfvars), the two secrets
# (TF_VAR_auth_secret / TF_VAR_openai_api_key, set by deploy.sh / destroy.sh) and the optional network IDs below
# (TF_VAR_vpc_id / TF_VAR_private_subnet_ids, exported by the caller).

variable "deployment_id" {
  type        = string
  description = "AK_BENCH_DEPLOYMENT_ID: the ak-bench-run-id tag and the product display name"
}

variable "prefix" {
  type        = string
  description = "Resource names, the cluster name and the SSM prefix: akb- + 12 hex chars of the deployment id's SHA-256"

  validation {
    condition     = can(regex("^akb-[0-9a-f]{12}$", var.prefix))
    error_message = "prefix must be akb- and 12 hex characters (terraform_env.sh)"
  }
}

variable "region" {
  type        = string
  description = "AWS region to deploy to (terraform.tfvars)"
}

variable "vpc_id" {
  type        = string
  description = "An existing VPC to deploy the services into; null: the module creates one"
  default     = null
}

variable "private_subnet_ids" {
  type        = list(string)
  description = "Private subnets of vpc_id for the services, e.g. TF_VAR_private_subnet_ids='[\"subnet-a\",\"subnet-b\"]'"
  default     = null

  validation {
    condition     = (var.vpc_id == null) == (var.private_subnet_ids == null)
    error_message = "set TF_VAR_vpc_id and TF_VAR_private_subnet_ids together, or neither (the module then creates a VPC)."
  }
}

variable "dist_dir" {
  type        = string
  description = "The folder holding deploy.sh's image folders (dist_rest_service, dist_agent_runner), relative to this folder"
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

  # 10 = main.tf local.batch_size, 360 = the input queue's visibility timeout (local.visibility.input)
  validation {
    condition     = var.mock_max_delay_s == null || try(tonumber(var.mock_max_delay_s) * 10 < 360, false)
    error_message = "batch_size 10 x mock_agent.max_delay must stay under the 360 s input visibility timeout (max_delay under 36 s)."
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
