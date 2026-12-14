variable "region" {
  type        = string
  description = "Region"
}

variable "prefix" {
  type        = string
  description = "Prefix applied to every resource name (e.g. \"myproduct-dev-agents\")"
}

variable "module_type" {
  type        = string
  description = "Module type"
  default     = "python"
}

variable "is_production" {
  description = "Is production"
  type        = bool
  default     = false
}

variable "package_path" {
  type        = string
  description = "Zip package path or Docker image source path"
}

variable "source_bucket" {
  type        = string
  description = "S3 bucket containing the request handler source package (used for signing job)"
  default     = null
}

variable "source_key" {
  type        = string
  description = "S3 key of the request handler source package (used for signing job)"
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

variable "cloudwatch_logs_retention_in_days" {
  type        = number
  description = "CloudWatch log retention period in days for the request handler Lambda"
  default     = 90
}

variable "queue_mode" {
  type        = bool
  description = "When true, response_handler lambda will be created along with the response "
  default     = true
}

variable "event_source_mapping" {
  description = "Event source mapping"
  type        = any
  default = []
}

variable "environment_variables" {
  description = "Environment variables"
  type        = any
  default = {}
}

variable "timeout" {
  description = "Lambda timeout"
  type        = number
  default     = 30
}

variable "memory_size" {
  description = "Lambda memory size"
  type        = number
  default     = 128
}

variable "function_name" {
  description = "Lambda function name"
  type        = string
}

variable "function_description" {
  description = "Lambda function description"
  type        = string
}

variable "handler_path" {
  description = "Lambda handler path"
  type        = string
}

variable "package_type" {
  description = "Lambda deployment type Image/LocalZip/S3Zip"
  type        = string
  default     = "LocalZip"
}

variable "layers" {
  description = "Lambda layers"
  type = list(string)
  default = []
}

variable "api_version" {
  type        = string
  description = "API version"
  default     = "v1"
}

variable "agent_endpoint" {
  type        = string
  description = "Agent invocation endpoint"
  default     = "chat"
}

variable "api_base_path" {
  type        = string
  description = "Optional base path segment for the API (e.g., 'api'). Set to null or empty to omit."
  default     = "api"
}

variable "vpc_id" {
  type        = string
  description = "VPC ID"
}

variable "subnet_ids" {
  type = list(string)
  description = "Subnet IDs for VPC deployment"
}

variable "security_group_id" {
  type        = string
  description = "Shared security group ID used for Lambda VPC networking"
  default     = ""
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

variable "input_queue_arn" {
  type        = string
  description = "ARN of the input SQS queue"
  default     = null
}

variable "input_queue_url" {
  type        = string
  description = "URL of the input SQS queue"
  default     = null
}

variable "output_queue_url" {
  type        = string
  description = "URL of the output SQS queue. The request handler never sends to it, but a WebhookRESTRequestHandler builds the pipeline SQS transport, which requires both queue URLs"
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

variable "response_store_redis" {
  type        = any
  description = "Redis response store configuration"
  default     = null
}

variable "response_store_valkey" {
  type        = any
  description = "Valkey response store configuration"
  default     = null
}

variable "response_store_dynamodb" {
  type        = any
  description = "DynamoDB response store configuration"
  default     = null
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

variable "docker_image_uri" {
  type        = string
  description = "Docker image URI for Image package type"
  default     = null
}

variable "lambda_kms_key_arn" {
  type        = string
  description = "ARN of the KMS key for Lambda encryption"
  default     = null
}

variable "cloudwatch_kms_key_arn" {
  type        = string
  description = "ARN of the KMS key for CloudWatch logs encryption"
  default     = null
}

variable "product_display_name" {
  type        = string
  description = "Product display name"
  default     = null
}

variable "websocket_connections_dynamodb" {
  description = "DynamoDB configuration for websocket connections table"
  type = object({
    table_name = string
    table_arn  = string
  })
  default = null
}

variable "ssm_enabled" {
  type        = bool
  description = "Whether this tier's role may read /ak/<prefix>/* from SSM Parameter Store and receive AK_SECRET__PREFIX"
  default     = false
}
