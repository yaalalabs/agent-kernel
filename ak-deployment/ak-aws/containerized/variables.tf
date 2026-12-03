variable "region" {
  type        = string
  description = "Region"
}

variable "prefix" {
  type        = string
  description = "Prefix applied to every resource name (e.g. \"myproduct-dev-agents\")"

  validation {
    condition     = var.prefix != ""
    error_message = "prefix must be set to a non-empty value."
  }
}

variable "product_display_name" {
  type        = string
  description = "Product display name"
  default     = "An Agent Kernel deployment"
}

variable "environment_variables" {
  description = "Environment variables"
  type        = any
  default     = {}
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

variable "gateway_endpoints" {
  description = "List of REST API endpoints to expose. If empty, a default POST /api/{api_version}/{agent_endpoint} endpoint is created."
  type = list(object({
    path           = string # The URL path segment that clients will access (e.g., "chat", "users", "webhook"). This becomes part of the full URL: https://your-domain.com/{api_base_path}/{api_version}/{path}
    method         = string # HTTP method for this endpoint (e.g., "GET", "POST", "PUT", "DELETE", "ANY"). "ANY" accepts all HTTP methods. "$default" is a special catch-all route.
    overwrite_path = string # The backend path that the ALB forwards requests to (e.g., "/api/v1/chat", "/internal/webhook"). This allows mapping external paths to different internal service endpoints.
  }))
  default = []
  validation {
    condition = alltrue([
      for ep in var.gateway_endpoints : (
        length(trimspace(ep.path)) > 0 &&
        length(trimspace(ep.method)) > 0 &&
        length(trimspace(ep.overwrite_path)) > 0 &&
        contains(["GET", "POST", "PUT", "DELETE", "PATCH", "ANY", "$default"], upper(ep.method))
      )
    ])
    error_message = "Each gateway_endpoints object must have non-empty 'path', 'method', and 'overwrite_path' fields, and 'method' must be one of: GET, POST, PUT, DELETE, PATCH, ANY, $default."
  }
  validation {
    # Allowlist, not blocklist: strip every supported reference, then require nothing is left. The
    # REST API gateway resolves a reference by mapping it onto an integration path parameter, which
    # only works for a name the external path already declares.
    condition = alltrue([
      for ep in var.gateway_endpoints :
      length(regexall("\\$\\{?request", replace(ep.overwrite_path, "/\\$\\{?request\\.path\\.[A-Za-z0-9_-]+\\}?/", ""))) == 0
    ])
    error_message = "gateway_endpoints overwrite_path supports a literal path and $request.path.<name> only. Header and query-string sources, and the bare $request.path form, worked on the previous HTTP API gateway but have no equivalent on the REST API gateway."
  }
  validation {
    condition = alltrue([
      for ep in var.gateway_endpoints :
      alltrue([
        for m in regexall("\\$\\{?request\\.path\\.([A-Za-z0-9_-]+)\\}?", ep.overwrite_path) :
        contains([for t in regexall("\\{([A-Za-z0-9_-]+)\\+?\\}", ep.path) : t[0]], m[0])
      ])
    ])
    error_message = "Each $request.path.<name> in a gateway_endpoints overwrite_path must name a parameter the endpoint's own path declares, e.g. path = \"schedules/{task_id}\" with overwrite_path = \"/api/v1/schedules/$request.path.task_id\"."
  }
  validation {
    condition     = var.execution_mode != "async" || length(var.gateway_endpoints) == 0
    error_message = "'gateway_endpoints' cannot be defined in the 'async' (websocket) execution mode."
  }
}

variable "tags" {
  type        = map(string)
  description = "Resource tags"
  default     = {}
}

variable "vpc_cidr" {
  type        = string
  description = "CIDR block for the VPC"
  default     = "10.0.0.0/16"
}

variable "public_subnet_cidrs" {
  type        = list(string)
  description = "CIDR blocks for the public subnets"
  default     = ["10.0.1.0/24", "10.0.2.0/24"]
}

variable "private_subnet_cidrs" {
  type        = list(string)
  description = "CIDR blocks for the private subnets"
  default     = ["10.0.3.0/24", "10.0.4.0/24"]
}

variable "vpc_id" {
  type        = string
  description = "VPC ID. If not provided, a new one will be created"
  default     = null
}

variable "private_subnet_ids" {
  type        = list(string)
  description = "When using an existing VPC to deploy, private subnet IDs need to be provided"
  default     = null
}

variable "create_redis_cluster" {
  type        = bool
  description = "Agent memory type. Accepted values are redis or in_memory"
  default     = false
}

variable "create_valkey_cluster" {
  type        = bool
  description = "Create a Valkey (ElastiCache) cluster for Agent session storage"
  default     = false
}

variable "create_dynamodb_memory_table" {
  type        = bool
  description = "Create a dynamodb table to store the Agent memory"
  default     = false
}

variable "create_dynamodb_thread_table" {
  type        = bool
  description = "Create a dynamodb table to store the conversation threads"
  default     = false
}

variable "create_dynamodb_cost_ledger_table" {
  type        = bool
  description = "Create a dynamodb table for the cost-management spend ledger and inject its name as AK_COST__BUDGETS__LEDGER__DYNAMODB__TABLE_NAME. The application's config.yaml must still declare a cost block with cost.budgets.ledger.type: dynamodb"
  default     = false
}

variable "create_dynamodb_schedule_table" {
  type        = bool
  description = "Create a dynamodb table to store the scheduled tasks"
  default     = false
}

variable "enable_scheduling" {
  type        = bool
  description = "Provision EventBridge Scheduler resources (schedule group + execution role) and inject their coordinates, so the application's `schedule.provider.type: eventbridge` has a group to register schedules in. Requires queue_mode: the schedules deliver their triggers to the Input Queue"
  default     = false
}

variable "ssm_enabled" {
  type        = bool
  description = "Grant the REST service task role (it runs the agent when `queue_mode = false`, and verifies messaging-integration webhooks and delivers their replies) and, when `queue_mode = true`, the agent runner task role read access to /ak/<prefix>/* in SSM Parameter Store and inject AK_SECRET__PREFIX there, so the application's `secret.provider.type: aws_ssm` can resolve secrets. Terraform does not create the parameters."
  default     = false
}

# -
# REST Service Configuration
# -

variable "rest_service" {
  description = "REST service configuration object"
  type = object({
    cpu                               = optional(number, 256)
    memory                            = optional(number, 512)
    desired_count                     = optional(number, 1)
    container_port                    = optional(number, 8000)
    health_check_endpoint             = optional(string, "/health")
    health_check_grace_period_seconds = optional(number, 120)
    package_path                      = string                 # Docker image source path (required)
    image_uri                         = optional(string, null) # Or provide pre-built image URI
    command                           = optional(list(string), null)
    environment_variables             = optional(map(string), {})
    alb_security_group_id             = optional(string, null) # ALB security group ID. If not provided, a new one will be created
    ecs_service_security_group_id     = optional(string, null) # ECS service security group ID. If not provided, a new one will be created
  })
}

variable "container_type" {
  type        = string
  description = "Container type (ECS or EKS)"
  default     = "ecs"
  validation {
    condition     = contains(["ecs", "eks"], lower(var.container_type))
    error_message = "Container type must be either 'ecs' or 'eks'."
  }
}

# CORS configuration. The REST API proxies preflight to the container, which answers it from its own
# CORSMiddleware policy, so these values no longer reach the gateway.
variable "enable_cors" {
  type        = bool
  description = "When true, emits a CORS pre-flight (OPTIONS) operation on every REST API path that has no ANY method. The cors_allow_* values below are not applied: the container answers preflight itself."
  default     = true
}

variable "cors_allow_origins" {
  type        = list(string)
  description = "CORS allowed origins"
  default     = ["*"]
}

variable "cors_allow_methods" {
  type        = list(string)
  description = "CORS allowed methods"
  default     = ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"]
}

variable "cors_allow_headers" {
  type        = list(string)
  description = "CORS allowed headers"
  default     = ["*"]
}

variable "cors_expose_headers" {
  type        = list(string)
  description = "CORS exposed headers"
  default     = []
}

variable "cors_max_age" {
  type        = number
  description = "CORS max age in seconds"
  default     = 600
}

variable "cors_allow_credentials" {
  type        = bool
  description = "Whether to allow credentials for CORS"
  default     = false
}

# Stage throttling (default route settings)
# Both values must be provided to enable throttling block.
variable "throttling_rate_limit" {
  type        = number
  description = "Steady-state rate limit (requests per second) for default route. Set null to disable."
  default     = null
}

variable "throttling_burst_limit" {
  type        = number
  description = "Burst limit (token bucket size) for default route. Set null to disable."
  default     = null
}

variable "alb_idle_timeout" {
  type        = number
  description = "Seconds the ALB holds a connection open with no bytes in either direction, before closing it. Raise it when an agent can stay silent mid-stream for longer than the default, such as a long tool call under SSE. Two API Gateway limits cap this from above and neither is configurable here: a Regional REST API cuts a streamed response after 5 minutes of silence, and gateway_integration_timeout caps the total. Values above 300 therefore only affect callers that reach the ALB directly inside the VPC."
  default     = 300
}

variable "gateway_integration_timeout" {
  type        = number
  description = "Seconds API Gateway allows one integration request to run in total, including a streamed response. Caps the length of an SSE stream. Distinct from alb_idle_timeout, which bounds a silent gap rather than the total: a stream emitting steadily for longer than this is cut even though the ALB never sees an idle period."
  default     = 900
}

variable "enable_api_gateway_logs" {
  type        = bool
  description = "When true, creates the API Gateway CloudWatch log group and enables access logging on the REST API stage (or the WebSocket API stage, in WebSocket modes). Off by default."
  default     = false
}

variable "enable_mcp_server" {
  type        = bool
  description = "Enable MCP server and expose MCP API endpoint"
  default     = false
}

data "aws_caller_identity" "current" {}

# -
# Queue Mode Configuration
# -

variable "queue_mode" {
  type        = bool
  description = "Enable SQS queue mode. Creates Input/Output queues, DynamoDB response store, and Agent Runner ECS service."
  default     = false
}

variable "execution_mode" {
  type        = string
  description = "Execution mode: 'rest_sync' (client waits on same HTTP connection), 'rest_async' (client polls a separate GET endpoint), 'async' (WebSocket only; message_type picks one message per reply or one per chunk), or 'realtime' (persistent model sockets behind a stateful edge such as the LiveKit gateway). Every mode supports queue_mode = true; all but 'rest_async' also support queue_mode = false, running the agent inline in the ingress service. 'rest_async' requires queue_mode = true (it needs the response store) and is rejected when queue_mode = false."
  default     = "rest_sync"
  validation {
    condition     = contains(["rest_sync", "rest_async", "async", "realtime"], var.execution_mode)
    error_message = "execution_mode must be one of: rest_sync, rest_async, async, realtime. 'stream' was removed: use async with message_type = \"delta\"."
  }
  validation {
    condition     = var.queue_mode || contains(["rest_sync", "async", "realtime"], var.execution_mode)
    error_message = "execution_mode must be rest_sync, async, or realtime when queue_mode is false. (rest_async requires queue_mode = true.)"
  }
}

variable "message_type" {
  type        = string
  description = "Reply delivery: 'complete' (whole reply) or 'delta' (chunks: SSE under rest_sync, WebSocket under async). null leaves it to Agent Kernel's default (delta for realtime, complete otherwise). Injected as AK_EXECUTION__MESSAGE_TYPE."
  default     = null
  validation {
    condition     = contains(["complete", "delta"], coalesce(var.message_type, "complete")) # null passes
    error_message = "message_type must be null, 'complete' or 'delta'."
  }
}

# WebSocket configuration (async execution mode)

variable "ws_chat_route" {
  type        = string
  description = "WebSocket default chat route name. Only used in 'async' mode."
  default     = "chat"
  validation {
    condition     = var.execution_mode != "async" || (var.ws_chat_route != null && length(trimspace(var.ws_chat_route)) > 0)
    error_message = "ws_chat_route must not be null, empty, or whitespace-only."
  }
  validation {
    condition     = var.execution_mode != "async" || (var.ws_chat_route != null && can(regex("^[a-zA-Z0-9_-]+$", var.ws_chat_route)))
    error_message = "ws_chat_route must contain only alphanumeric characters, hyphens (-), and underscores (_). Note: '$' prefix is reserved for predefined routes."
  }
}

variable "ws_routes" {
  type = list(object({
    route = string
  }))
  description = "List of custom WebSocket routes beyond the default chat route. Only allowed in 'async' mode."
  default     = []
  validation {
    condition     = var.execution_mode == "async" || length(var.ws_routes) == 0
    error_message = "'ws_routes' can only be defined in the 'async' (websocket) execution mode."
  }
  validation {
    condition     = var.execution_mode != "async" || alltrue([for r in var.ws_routes : r.route != null && length(trimspace(r.route)) > 0])
    error_message = "Routes in 'ws_routes' must not be null, empty, or whitespace-only."
  }
  validation {
    condition     = var.execution_mode != "async" || alltrue([for r in var.ws_routes : r.route != null && can(regex("^[a-zA-Z0-9_-]+$", r.route))])
    error_message = "Routes in 'ws_routes' must contain only alphanumeric characters, hyphens (-), and underscores (_)."
  }
}

# Queue Configuration Object

variable "queue_config" {
  description = "Queue configuration object"
  type = object({
    # Queue names
    input_queue_name  = optional(string, "input-queue")  # Queue name suffix
    output_queue_name = optional(string, "output-queue") # Queue name suffix

    # Shared settings
    sqs_managed_sse_enabled   = optional(bool, true)
    max_message_size          = optional(number, 262144) # 256 KB
    receive_wait_time_seconds = optional(number, 0)
    batch_size                = optional(number, 10) # Max messages fetched per SQS receive call (ECS consumers only, 1-10)

    # Input queue settings
    input_queue_visibility_timeout            = optional(number, 60)
    input_queue_message_retention_seconds     = optional(number, 1800) # 30 minutes
    input_queue_max_receive_count             = optional(number, 5)
    input_queue_create_dlq                    = optional(bool, false)
    input_queue_dlq_message_retention_seconds = optional(number, 1800)

    # Output queue settings
    output_queue_visibility_timeout            = optional(number, 60)
    output_queue_message_retention_seconds     = optional(number, 1800)
    output_queue_max_receive_count             = optional(number, 5)
    output_queue_create_dlq                    = optional(bool, false)
    output_queue_dlq_message_retention_seconds = optional(number, 1800)
  })
  default = {
    input_queue_name                           = "input-queue"
    output_queue_name                          = "output-queue"
    sqs_managed_sse_enabled                    = true
    max_message_size                           = 262144
    receive_wait_time_seconds                  = 0
    batch_size                                 = 10
    input_queue_visibility_timeout             = 60
    input_queue_message_retention_seconds      = 1800
    input_queue_max_receive_count              = 5
    input_queue_create_dlq                     = false
    input_queue_dlq_message_retention_seconds  = 1800
    output_queue_visibility_timeout            = 60
    output_queue_message_retention_seconds     = 1800
    output_queue_max_receive_count             = 5
    output_queue_create_dlq                    = false
    output_queue_dlq_message_retention_seconds = 1800
  }

  validation {
    condition     = var.queue_config.batch_size >= 1 && var.queue_config.batch_size <= 10
    error_message = "queue_config.batch_size must be between 1 and 10 (SQS ReceiveMessage limit)."
  }
}

# Agent Runner Configuration Object

variable "agent_runner" {
  description = "Agent runner configuration object"
  type = object({
    cpu                   = optional(number, 512)
    memory                = optional(number, 1024)
    desired_count         = optional(number, 1)
    package_path          = optional(string, null) # Path to agent runner Docker source (builds separate image)
    image_uri             = optional(string, null) # Or provide pre-built image URI
    command               = optional(list(string), null)
    environment_variables = optional(map(string), {})
    security_group_id     = optional(string, null) # Agent Runner security group ID (queue mode only). If not provided, a new one will be created
  })
  default = {
    cpu                   = 512
    memory                = 1024
    desired_count         = 1
    package_path          = null
    image_uri             = null
    command               = null
    environment_variables = {}
    security_group_id     = null
  }
}

# Scaling Configuration Object

variable "scaling_config" {
  description = "Auto scaling configuration object for agent runner"
  type = object({
    enabled            = optional(bool, false)
    min_count          = optional(number, 0)
    max_count          = optional(number, 10)
    backlog_target     = optional(number, 10)
    scale_in_cooldown  = optional(number, 120)
    scale_out_cooldown = optional(number, 30)
  })
  default = {
    enabled            = false
    min_count          = 0
    max_count          = 10
    backlog_target     = 10
    scale_in_cooldown  = 120
    scale_out_cooldown = 30
  }

  validation {
    condition = (
      !var.scaling_config.enabled ||
      var.queue_mode
    )
    error_message = "scaling_config.enabled requires queue_mode = true."
  }
}
