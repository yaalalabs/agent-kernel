variable "prefix" {
  type        = string
  description = "Prefix applied to every resource name (e.g. \"myproduct-dev-agents\")"
}

variable "region" {
  type        = string
  description = "Region"
}

variable "module_type" {
  type        = string
  description = "Module type (python or nodejs)"
  default     = "python"
}

variable "source_bucket" {
  type        = string
  description = "S3 bucket containing the agent runner source package (used for signing job)"
  default     = null
}

variable "source_key" {
  type        = string
  description = "S3 key of the agent runner source package (used for signing job)"
  default     = null
}

variable "source_version_id" {
  type        = string
  description = "S3 object version ID of the source package (required for production code signing)"
  default     = null
}

variable "s3_existing_package" {
  description = "Pre-built s3_existing_package object (bucket + key + optional version_id) for S3Zip deployments. A non-null version_id pins a specific S3 object version so package updates are redeployed. Pass null for non-S3Zip deployments."
  type = object({
    bucket     = string
    key        = string
    version_id = optional(string)
  })
  default = null
}

variable "docker_image_uri" {
  type        = string
  description = "Docker image URI for Image package type"
  default     = null
}

variable "create_dynamodb_memory_table" {
  type        = bool
  description = "Create a dynamodb table to store the Agent memory"
  default     = false
}

variable "create_dynamodb_multimodal_memory_table" {
  type        = bool
  description = "Create a dynamodb table to store the Agent multimodal memory"
  default     = false
}

variable "create_dynamodb_thread_table" {
  type        = bool
  description = "Create a dynamodb table to store the conversation threads"
  default     = false
}

variable "dynamodb_memory_table_arn" {
  type        = string
  description = "ARN of the DynamoDB memory table"
  default     = null
}

variable "dynamodb_memory_table_name" {
  type        = string
  description = "Name of the DynamoDB memory table"
  default     = null
}

variable "dynamodb_multimodal_memory_table_arn" {
  type        = string
  description = "ARN of the DynamoDB multimodal memory table"
  default     = null
}

variable "dynamodb_multimodal_memory_table_name" {
  type        = string
  description = "Name of the DynamoDB multimodal memory table"
  default     = null
}

variable "dynamodb_thread_table_arn" {
  type        = string
  description = "ARN of the DynamoDB conversation thread table"
  default     = null
}

variable "dynamodb_thread_table_name" {
  type        = string
  description = "Name of the DynamoDB conversation thread table"
  default     = null
}

variable "create_dynamodb_cost_key_table" {
  type        = bool
  description = "Grant access to the DynamoDB table for cost management's user keys"
  default     = false
}

variable "dynamodb_cost_key_table_arn" {
  type        = string
  description = "ARN of the DynamoDB table for cost management's user keys"
  default     = null
}

variable "dynamodb_cost_key_table_name" {
  type        = string
  description = "Name of the DynamoDB table for cost management's user keys"
  default     = null
}

variable "account_id" {
  type        = string
  description = "AWS account ID, used to scope the EventBridge Scheduler IAM resource ARNs"
  default     = null
}

variable "enable_scheduling" {
  type        = bool
  description = "Whether the EventBridge Scheduler resources are provisioned"
  default     = false
}

variable "schedule_group_name" {
  type        = string
  description = "EventBridge Scheduler schedule-group name the scheduled tasks register their schedules in"
  default     = null
}

variable "scheduler_execution_role_arn" {
  type        = string
  description = "ARN of the role EventBridge Scheduler assumes to deliver scheduled triggers to the Input Queue"
  default     = null
}

variable "create_dynamodb_schedule_table" {
  type        = bool
  description = "Whether the DynamoDB schedule store table is created"
  default     = false
}

variable "dynamodb_schedule_table_arn" {
  type        = string
  description = "DynamoDB schedule store table ARN"
  default     = null
}

variable "dynamodb_schedule_table_name" {
  type        = string
  description = "DynamoDB schedule store table name"
  default     = null
}

variable "redis_url" {
  type        = string
  description = "URL of the Redis cluster"
  default     = null
}

variable "valkey_url" {
  type        = string
  description = "URL of the Valkey cluster"
  default     = null
}

variable "is_production" {
  description = "Is production"
  type        = bool
  default     = false
}

variable "lambda_signer_profile_name" {
  type        = string
  description = "AWS Signer profile name"
  default     = "sample_profile"
}

variable "lambda_signing_config_arn" {
  type        = string
  description = "ARN of the Lambda code signing configuration"
  default     = null
}

variable "agent_runner" {
  description = "Agent runner configuration object"
  type = object({
    function_name                  = optional(string, "agent-runner")
    function_description           = optional(string, "Agent runner Lambda for processing input queue messages")
    timeout                        = optional(number, 30)
    memory_size                    = optional(number, 512)
    package_path                   = optional(string, null)
    package_type                   = string
    handler_path                   = optional(string, "agent_runner.handler")
    layers                         = optional(list(string), [])
    environment_variables          = optional(map(string), {})
    cloudwatch_logs_retention_in_days = optional(number, 90)
  })
}

variable "queue_config" {
  description = "Queue configuration object"
  type = object({
    input_queue_arn                    = string
    output_queue_arn                   = string
    output_queue_url                   = string
    input_queue_max_receive_count      = optional(number, 5)
    batch_size                         = optional(number, 10)
    maximum_batching_window_in_seconds = optional(number, 5)
  })
}

variable "subnet_ids" {
  type        = list(string)
  description = "VPC subnet IDs"
  default     = []
}

variable "security_group_id" {
  type        = string
  description = "Security group ID for Lambda"
  default     = ""
}

variable "lambda_kms_key_arn" {
  type        = string
  description = "KMS key ARN for Lambda encryption"
  default     = null
}

variable "cloudwatch_kms_key_arn" {
  type        = string
  description = "KMS key ARN for CloudWatch logs encryption"
  default     = null
}

variable "ssm_enabled" {
  type        = bool
  description = "Whether this tier's role may read /ak/<prefix>/* from SSM Parameter Store and receive AK_SECRET__PREFIX"
  default     = false
}
