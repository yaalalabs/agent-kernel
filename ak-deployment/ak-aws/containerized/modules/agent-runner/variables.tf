variable "region" {
  type        = string
  description = "AWS region"
}

variable "prefix" {
  type        = string
  description = "Resource name prefix"
}

variable "vpc_id" {
  type        = string
  description = "VPC ID"
}

variable "security_group_id" {
  type        = string
  description = "Agent Runner security group ID. If not provided, a new one will be created"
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

variable "ecs_cluster_name" {
  type        = string
  description = "ECS cluster name"
}

variable "input_queue_url" {
  type        = string
  description = "Input queue URL"
}

variable "input_queue_arn" {
  type        = string
  description = "Input queue ARN"
}

variable "output_queue_url" {
  type        = string
  description = "Output queue URL"
}

variable "output_queue_arn" {
  type        = string
  description = "Output queue ARN"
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

variable "agent_runner" {
  description = "Agent runner configuration object"
  type = object({
    cpu                   = optional(number, 512)
    memory                = optional(number, 1024)
    desired_count         = optional(number, 1)
    image_uri             = optional(string, null)
    command               = optional(list(string), null)
    environment_variables = optional(map(string), {})
  })
}

variable "queue_config" {
  description = "Queue configuration for input max_receive_count and SQS batch size"
  type = object({
    input_queue_max_receive_count = number
    batch_size                    = number
  })
}

variable "scaling_config" {
  description = "Auto scaling configuration object"
  type = object({
    enabled            = optional(bool, false)
    min_count          = optional(number, 0)
    max_count          = optional(number, 10)
    backlog_target     = optional(number, 10)
    scale_in_cooldown  = optional(number, 120)
    scale_out_cooldown = optional(number, 30)
  })
  default = {
    enabled = false
  }
}

variable "default_image_uri" {
  type        = string
  description = "Default Docker image URI (from main service)"
}

variable "tags" {
  type        = map(string)
  description = "Resource tags"
  default     = {}
}

variable "account_id" {
  type        = string
  description = "AWS Account ID"
}

variable "ssm_enabled" {
  type        = bool
  description = "Whether this tier's role may read /ak/<prefix>/* from SSM Parameter Store and receive AK_SECRET__PREFIX"
  default     = false
}

variable "execution_mode" {
  type        = string
  description = "Execution mode (rest_sync, rest_async, async, realtime). Injected as AK_EXECUTION__MODE in async and realtime modes so the runner pushes over WebSocket or dispatches to the realtime runner."
  default     = "rest_sync"
}

variable "message_type" {
  type        = string
  description = "Reply message type ('complete' or 'delta'); injected as AK_EXECUTION__MESSAGE_TYPE when non-null so the runner emits a full response or one chunk per stream event"
  default     = null
}
