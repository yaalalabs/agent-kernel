variable "region" {
  type        = string
  description = "AWS region"
}

variable "prefix" {
  type        = string
  description = "Resource name prefix"

  validation {
    # + 4 accounts for the "-alb"/"-nlb" suffix
    condition     = length(var.prefix) + 4 <= 32
    error_message = "prefix must be at most 28 characters, so that the \"${var.prefix}-alb\"/\"-nlb\" load balancer name stays within AWS's 32-character limit."
  }
}

variable "vpc_id" {
  type        = string
  description = "VPC ID"
}

variable "vpc_cidr" {
  type        = string
  description = "VPC CIDR block"
}

variable "alb_security_group_id" {
  type        = string
  description = "ALB security group ID. If not provided, a new one will be created"
  default     = null
}

variable "alb_idle_timeout" {
  type        = number
  description = "Seconds the ALB holds a connection open with no bytes in either direction, before closing it. Raise it when an agent can stay silent mid-stream for longer than the default, such as a long tool call under SSE. The gateway's integration timeout caps the total stream length separately, so raising this alone does not extend a stream past what API Gateway allows."
  default     = 300
}

variable "ecs_service_security_group_id" {
  type        = string
  description = "ECS service security group ID. If not provided, a new one will be created"
  default     = null
}

variable "subnet_ids" {
  type        = list(string)
  description = "Private subnet IDs for ECS tasks"
}

variable "ecs_cluster_arn" {
  type        = string
  description = "ECS cluster ARN"
}

variable "service_name" {
  type        = string
  description = "ECS service name"
}

variable "container_name" {
  type        = string
  description = "Container name"
}

variable "redis_url" {
  type        = string
  description = "Redis URL for session storage"
  default     = null
}

variable "valkey_url" {
  type        = string
  description = "Valkey URL for session storage"
  default     = null
}

variable "create_dynamodb_memory_table" {
  type        = bool
  description = "Whether DynamoDB memory table is created"
  default     = false
}

variable "dynamodb_memory_table_arn" {
  type        = string
  description = "DynamoDB memory table ARN"
  default     = null
}

variable "dynamodb_memory_table_name" {
  type        = string
  description = "DynamoDB memory table name"
  default     = null
}

variable "create_dynamodb_thread_table" {
  type        = bool
  description = "Whether the DynamoDB conversation thread table is created"
  default     = false
}

variable "dynamodb_thread_table_arn" {
  type        = string
  description = "DynamoDB conversation thread table ARN"
  default     = null
}

variable "dynamodb_thread_table_name" {
  type        = string
  description = "DynamoDB conversation thread table name"
  default     = null
}

variable "create_dynamodb_cost_ledger_table" {
  type        = bool
  description = "Whether the DynamoDB cost spend-ledger table is created"
  default     = false
}

variable "dynamodb_cost_ledger_table_arn" {
  type        = string
  description = "ARN of the DynamoDB cost spend-ledger table"
  default     = null
}

variable "dynamodb_cost_ledger_table_name" {
  type        = string
  description = "Name of the DynamoDB cost spend-ledger table"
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

variable "rest_service" {
  description = "REST service configuration object"
  type = object({
    cpu                               = optional(number, 256)
    memory                            = optional(number, 512)
    desired_count                     = optional(number, 1)
    container_port                    = optional(number, 8000)
    health_check_endpoint             = optional(string, "/health")
    health_check_grace_period_seconds = optional(number, 120)
    image_uri                         = string
    command                           = optional(list(string), null)
    environment_variables             = optional(map(string), {})
  })
}

variable "queue_mode" {
  type        = bool
  description = "Whether queue mode is enabled"
  default     = false
}

variable "input_queue_arn" {
  type        = string
  description = "SQS Input Queue ARN (queue mode only) — the target EventBridge Scheduler delivers scheduled triggers to"
  default     = null
}

variable "input_queue_url" {
  type        = string
  description = "Input queue URL (for queue mode)"
  default     = null
}

variable "output_queue_url" {
  type        = string
  description = "Output queue URL (for queue mode)"
  default     = null
}

variable "response_store_table_name" {
  type        = string
  description = "Response store DynamoDB table name (for queue mode)"
  default     = null
}

variable "queue_config" {
  description = "Queue configuration for SQS batch size (for queue mode)"
  type = object({
    batch_size = number
  })
}

# WebSocket mode (async)

variable "execution_mode" {
  type        = string
  description = "Execution mode (rest_sync, rest_async, async, realtime)"
  default     = "rest_sync"
}

variable "message_type" {
  type        = string
  description = "Reply message type ('complete' or 'delta'); injected as AK_EXECUTION__MESSAGE_TYPE when non-null"
  default     = null
}

variable "websocket_mode" {
  type        = bool
  description = "Whether the WebSocket execution mode (async) is enabled"
  default     = false
}

variable "websocket_connections_table_name" {
  type        = string
  description = "DynamoDB WebSocket connections table name (for WebSocket mode)"
  default     = null
}

variable "websocket_connections_table_arn" {
  type        = string
  description = "DynamoDB WebSocket connections table ARN (for WebSocket mode)"
  default     = null
}

variable "websocket_api_execution_arn" {
  type        = string
  description = "WebSocket API execution ARN (for ManageConnections permission)"
  default     = null
}

variable "websocket_endpoint_url" {
  type        = string
  description = "WebSocket API management endpoint URL for PostToConnection (https://{api-id}.execute-api.{region}.amazonaws.com/{stage})"
  default     = null
}

variable "tags" {
  type        = map(string)
  description = "Resource tags"
  default     = {}
}

variable "account_id" {
  type        = string
  description = "AWS account ID, used to scope the SSM Parameter Store IAM resource ARN"
  default     = null
}

variable "ssm_enabled" {
  type        = bool
  description = "Whether this tier's role may read /ak/<prefix>/* from SSM Parameter Store and receive AK_SECRET__PREFIX"
  default     = false
}
