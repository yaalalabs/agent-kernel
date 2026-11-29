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

variable "queue_mode" {
  type        = bool
  description = "When true, response_handler lambda will be created along with the response "
  default     = false
}

variable "enable_api_gateway" {
  type        = bool
  description = "When false, the request handler, API Gateway, and authorizer are not created. Only allowed when queue_mode is true."
  default     = true
  validation {
    condition     = var.enable_api_gateway || var.queue_mode
    error_message = "enable_api_gateway can only be false when queue_mode is true."
  }
}

variable "enable_api_gateway_logs" {
  type        = bool
  description = "When true, creates the API Gateway CloudWatch account role/log groups and enables access logging for the REST and WebSocket API Gateways. Off by default."
  default     = false
}

variable "execution_mode" {
  type        = string
  description = "Execution mode for the deployment. Allowed values: rest_sync, async (always allowed), rest_async (only when queue_mode is true). Set message_type = \"delta\" with async for WebSocket streaming where each chunk is sent individually via SQS."
  default     = "rest_sync"
  validation {
    condition     = contains(["rest_sync", "rest_async", "async"], var.execution_mode)
    error_message = "execution_mode must be one of: rest_sync, rest_async, async. 'stream' was removed: use async with message_type = \"delta\"."
  }
  validation {
    condition     = var.queue_mode || contains(["rest_sync", "async"], var.execution_mode)
    error_message = "execution_mode must be rest_sync or async when queue_mode is false."
  }
  validation {
    condition     = !(var.execution_mode == "rest_sync" && var.message_type == "delta") || var.queue_mode
    error_message = "execution_mode rest_sync with message_type delta (SSE) needs queue_mode = true."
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
  description = "Create a redis cluster to store Agent memory"
  default     = false
}

variable "create_valkey_cluster" {
  type        = bool
  description = "Create a Valkey (ElastiCache) cluster to store Agent memory"
  default     = false
}

variable "create_dynamodb_memory_table" {
  type        = bool
  description = "Create a dynamodb table to store the Agent memory"
  default     = false
}

variable "create_redis_response_store" {
  type        = bool
  description = "Create or reuse Redis for response storage. Must be false in WebSocket mode (async) — responses are pushed over the WebSocket connection and a response store is not used."
  default     = false
  nullable    = false
  validation {
    condition     = !(var.create_redis_response_store && var.execution_mode == "async")
    error_message = "create_redis_response_store must be false when execution_mode is 'async'. WebSocket mode pushes responses directly over the connection and do not use a response store."
  }
}

variable "create_dynamodb_response_store" {
  type        = bool
  description = "Create a DynamoDB table for response storage. Must be false in WebSocket mode (async) — responses are pushed over the WebSocket connection and a response store is not used."
  default     = false
  nullable    = false
  validation {
    condition     = !(var.create_redis_response_store && var.create_dynamodb_response_store)
    error_message = "create_redis_response_store and create_dynamodb_response_store cannot both be true."
  }
  validation {
    condition     = !(var.create_dynamodb_response_store && var.execution_mode == "async")
    error_message = "create_dynamodb_response_store must be false when execution_mode is 'async'. WebSocket mode pushes responses directly over the connection and do not use a response store."
  }
  validation {
    condition     = !(var.execution_mode == "rest_sync" && var.message_type == "delta") || !var.create_dynamodb_response_store
    error_message = "execution_mode rest_sync with message_type delta (SSE) needs a response store that can stream chunks (Redis or Valkey); DynamoDB cannot."
  }
}

variable "create_valkey_response_store" {
  type        = bool
  description = "Create or reuse Valkey for response storage. Must be false in WebSocket mode (async) — responses are pushed over the WebSocket connection and a response store is not used."
  default     = false
  nullable    = false
  validation {
    condition     = !(var.create_valkey_response_store && var.execution_mode == "async")
    error_message = "create_valkey_response_store must be false when execution_mode is 'async'. WebSocket mode pushes responses directly over the connection and do not use a response store."
  }
  validation {
    condition     = !(var.create_valkey_response_store && var.create_redis_response_store)
    error_message = "create_valkey_response_store and create_redis_response_store cannot both be true."
  }
  validation {
    condition     = !(var.create_valkey_response_store && var.create_dynamodb_response_store)
    error_message = "create_valkey_response_store and create_dynamodb_response_store cannot both be true."
  }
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
  description = "Grant every Lambda that resolves framework credentials read access to /ak/<prefix>/* in SSM Parameter Store and inject AK_SECRET__PREFIX there, so the application's `secret.provider.type: aws_ssm` can resolve secrets: the request handler (it runs the agent when `queue_mode = false`, and verifies messaging-integration webhooks), plus the agent runner and the response handler (which delivers integration replies) when `queue_mode = true`, and the authorizer (its identity provider resolves credentials). The WebSocket connection handler never gets it. Terraform does not create the parameters."
  default     = false
}

variable "private_subnet_cidrs" {
  type        = list(string)
  description = "CIDR blocks for the private subnets"
  default     = ["10.0.3.0/24", "10.0.4.0/24"]
}

variable "api_version" {
  type        = string
  description = "API version"
  default     = "v1"
  validation {
    condition     = var.execution_mode == "async" || (var.api_version != null && length(trimspace(var.api_version)) > 0)
    error_message = "api_version must not be null, empty, or whitespace-only when execution_mode is not the websocket mode ('async')."
  }
}

variable "agent_endpoint" {
  type        = string
  description = "Agent invocation endpoint"
  default     = "chat"
  validation {
    condition     = var.execution_mode == "async" || (var.agent_endpoint != null && length(trimspace(var.agent_endpoint)) > 0)
    error_message = "agent_endpoint must not be null, empty, or whitespace-only when execution_mode is not the websocket mode ('async')."
  }
}

variable "api_base_path" {
  type        = string
  description = "Optional base path segment for the API (e.g., 'api'). Set to null or empty to omit."
  default     = "api"
  validation {
    condition     = var.execution_mode == "async" || (var.api_base_path != null && length(trimspace(var.api_base_path)) > 0)
    error_message = "api_base_path must not be whitespace-only when provided and execution_mode is not the websocket mode ('async'). Use null or empty string to omit."
  }
}

variable "ws_chat_route" {
  type        = string
  description = "WebSocket chat route"
  default     = "chat"

  validation {
    condition     = var.execution_mode != "async" || (var.ws_chat_route != null && length(trimspace(var.ws_chat_route)) > 0)
    error_message = "ws_chat_route must not be null, empty, or whitespace-only."
  }

  validation {
    condition     = var.execution_mode != "async" || (var.ws_chat_route != null && can(regex("^[a-zA-Z0-9_-]+$", var.ws_chat_route)))
    error_message = "ws_chat_route must not be null and must contain only alphanumeric characters, hyphens (-), and underscores (_). Note: '$' prefix is reserved for predefined routes."
  }
}

variable "ws_routes" {
  type = list(object({
    route = string
  }))
  description = "List of custom WebSocket routes to add. Each object should have a 'route' key with the custom route name."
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
    error_message = "Routes in 'ws_routes' must not be null and must contain only alphanumeric characters, hyphens (-), and underscores (_). Note: '$' prefix is reserved for predefined routes."
  }
}

variable "gateway_endpoints" {
  description = "List of REST API endpoints to expose. If empty, a default POST /api/{api_version}/{agent_endpoint} is created."

  type = list(object({
    path   = string # e.g. "/app/check", "/health", "/app/status/test"
    method = string # GET, POST, PUT, DELETE, ANY
  }))

  default = []

  validation {
    condition = alltrue([
      for ep in var.gateway_endpoints : (
        ep.path != null && length(trimspace(ep.path)) > 0 &&
        ep.method != null && contains(
          ["GET", "POST", "PUT", "DELETE", "PATCH", "ANY", "$default"],
          upper(ep.method)
        )
      )
    ])

    error_message = "Each gateway_endpoints entry must: have a non-null, non-empty 'path', and a non-null valid HTTP method: GET, POST, PUT, DELETE, PATCH, ANY, $default"
  }

  validation {
    condition     = var.execution_mode != "async" || length(var.gateway_endpoints) == 0
    error_message = "'gateway_endpoints' cannot be defined in the 'async' (websocket) execution mode."
  }
}

variable "enable_a2a_server" {
  type        = bool
  description = "Serve A2A (agent-to-agent) from the request-handler Lambda: adds the /a2a and /a2a/{proxy+} routes to the REST API. The application builds a LambdaProtocolHost and registers ProtocolPaths.ROUTES, and needs queue_mode (A2A enqueues every call). The routes carry no API Gateway authorizer: the request-handler Lambda authenticates the bearer token itself, so its config.yaml needs an identity block. The request-handler Lambda refuses to start in the 'async' (websocket) execution mode (#985). Off by default: an existing deployment plans no change."
  default     = false

  validation {
    condition     = !var.enable_a2a_server || var.queue_mode
    error_message = "'enable_a2a_server' needs queue_mode = true: every call is enqueued and the agent runs on the agent-runner Lambda."
  }

  validation {
    condition     = !var.enable_a2a_server || alltrue([for ep in var.gateway_endpoints : split("/", trim(trimspace(ep.path), "/"))[0] != "a2a"])
    error_message = "'enable_a2a_server' creates the /a2a routes: remove the gateway_endpoints entries under /a2a, or they would create the same API Gateway resource twice."
  }

  validation {
    condition     = !var.enable_a2a_server || !(var.execution_mode == "rest_sync" && var.message_type == "delta")
    error_message = "'enable_a2a_server' is not supported with execution_mode rest_sync + message_type delta (SSE) yet: the SSE request handler runs behind the Lambda Web Adapter and does not serve A2A."
  }
}

variable "enable_mcp_server" {
  type        = bool
  description = "Serve MCP (agents as tools) from the request-handler Lambda: adds the /mcp and /mcp/{proxy+} routes to the REST API. The application builds a LambdaProtocolHost and registers ProtocolPaths.ROUTES, and needs queue_mode (agent tools enqueue every call). The routes carry no API Gateway authorizer: the request-handler Lambda authenticates the bearer token itself, so its config.yaml needs an identity block. The request-handler Lambda refuses to start in the 'async' (websocket) execution mode (#985). Off by default: an existing deployment plans no change."
  default     = false

  validation {
    condition     = !var.enable_mcp_server || var.queue_mode
    error_message = "'enable_mcp_server' needs queue_mode = true: every call is enqueued and the agent runs on the agent-runner Lambda."
  }

  validation {
    condition     = !var.enable_mcp_server || alltrue([for ep in var.gateway_endpoints : split("/", trim(trimspace(ep.path), "/"))[0] != "mcp"])
    error_message = "'enable_mcp_server' creates the /mcp routes: remove the gateway_endpoints entries under /mcp, or they would create the same API Gateway resource twice."
  }

  validation {
    condition     = !var.enable_mcp_server || !(var.execution_mode == "rest_sync" && var.message_type == "delta")
    error_message = "'enable_mcp_server' is not supported with execution_mode rest_sync + message_type delta (SSE) yet: the SSE request handler runs behind the Lambda Web Adapter and does not serve MCP."
  }
}

variable "authorizer" {
  description = "Authorizer configuration object. Optional when execution_mode is 'rest_sync' or 'rest_async', must be null when execution_mode is 'async'."
  type = object({
    description           = optional(string, "API Gateway Lambda Authorizer")
    function_name         = string
    handler_path          = string
    package_path          = string
    package_type          = string
    result_ttl_in_seconds = optional(number, 150)
    timeout               = optional(number, 30)
    memory_size           = optional(number, 128)
    layers                = optional(list(string), [])
    environment_variables = optional(map(string), {})
  })
  default = null
  validation {
    condition     = !(var.execution_mode == "async" && var.authorizer != null)
    error_message = "'authorizer' cannot be defined in the 'async' (websocket) execution mode."
  }
  validation {
    condition     = !(var.execution_mode == "rest_sync" && var.message_type == "delta") || var.authorizer == null
    error_message = "execution_mode rest_sync with message_type delta (SSE) is authenticated inside the app through the identity block in config.yaml; remove authorizer."
  }
}

variable "ws_connection_handler" {
  description = "WebSocket connection handler configuration object. Required when execution_mode is 'async', must be empty ({}) or null when execution_mode is 'rest_sync' or 'rest_async'. Only supports LocalZip package type."
  type = object({
    function_name                     = optional(string, "ws-connection-handler")
    function_description              = optional(string, "WebSocket connection handler Lambda for $connect and $disconnect routes")
    timeout                           = optional(number, 30)
    memory_size                       = optional(number, 256)
    handler_path                      = optional(string, "ws_connection_handler.handler")
    package_path                      = optional(string, null)
    layers                            = optional(list(string), [])
    cloudwatch_logs_retention_in_days = optional(number, 90)
    environment_variables             = optional(map(string), {})
  })
  default = {}
  validation {
    condition     = var.execution_mode != "async" || try(var.ws_connection_handler.package_path, null) != null
    error_message = "ws_connection_handler.package_path is required when execution_mode is 'async'."
  }
}

variable "request_handler" {
  description = "Request handler configuration object"
  type = object({
    function_name                     = optional(string, "request-handler")
    function_description              = optional(string, "Request handler Lambda for processing API Gateway requests")
    timeout                           = optional(number, 45)
    memory_size                       = optional(number, 128)
    handler_path                      = optional(string, "request_handler.handler")
    package_path                      = optional(string, null)
    package_type                      = optional(string, "LocalZip")
    layers                            = optional(list(string), [])
    cloudwatch_logs_retention_in_days = optional(number, 90)
    environment_variables             = optional(map(string), {})
    event_source_mapping              = optional(any, [])
    lambda_package_s3                 = optional(object({ bucket = string, key = string, version_id = optional(string) }), null)
    ecr_image_uri                     = optional(string, null)
    security_group_id                 = optional(string, null) # Request handler security group ID, also shared by the authorizer and WebSocket connection handler Lambdas. If not provided, a new one will be created
  })
  default = {}
  validation {
    condition     = (!var.enable_api_gateway || var.request_handler.package_type != "S3Zip" || try(var.request_handler.package_path, null) != null || try(var.request_handler.lambda_package_s3, null) != null)
    error_message = "request_handler: when enable_api_gateway is true and package_type is S3Zip, at least one of package_path or lambda_package_s3 must be set."
  }
  validation {
    condition     = (!var.enable_api_gateway || var.request_handler.package_type != "Image" || try(var.request_handler.package_path, null) != null || try(var.request_handler.ecr_image_uri, null) != null)
    error_message = "request_handler: when enable_api_gateway is true and package_type is Image, at least one of package_path or ecr_image_uri must be set."
  }
  validation {
    condition     = !(try(var.request_handler.package_path, null) != null && try(var.request_handler.lambda_package_s3, null) != null)
    error_message = "request_handler: package_path and lambda_package_s3 cannot both be set."
  }
  validation {
    condition     = !(try(var.request_handler.package_path, null) != null && try(var.request_handler.ecr_image_uri, null) != null)
    error_message = "request_handler: package_path and ecr_image_uri cannot both be set."
  }
}

variable "agent_runner" {
  description = "Agent runner configuration object"
  type = object({
    function_name                     = optional(string, "agent-runner")
    function_description              = optional(string, "Agent runner Lambda for processing input queue messages")
    timeout                           = optional(number, 45)
    memory_size                       = optional(number, 512)
    handler_path                      = optional(string, "agent_runner.handler")
    package_path                      = optional(string, null)
    package_type                      = optional(string, "LocalZip")
    layers                            = optional(list(string), [])
    cloudwatch_logs_retention_in_days = optional(number, 90)
    environment_variables             = optional(map(string), {})
    lambda_package_s3                 = optional(object({ bucket = string, key = string, version_id = optional(string) }), null)
    ecr_image_uri                     = optional(string, null)
    security_group_id                 = optional(string, null) # Agent runner security group ID (queue mode only). If not provided, a new one will be created
  })
  default = {}
  validation {
    condition     = (!var.queue_mode || var.agent_runner.package_type != "S3Zip" || try(var.agent_runner.package_path, null) != null || try(var.agent_runner.lambda_package_s3, null) != null)
    error_message = "agent_runner: when queue_mode is true and package_type is S3Zip, at least one of package_path or lambda_package_s3 must be set."
  }
  validation {
    condition     = (!var.queue_mode || var.agent_runner.package_type != "Image" || try(var.agent_runner.package_path, null) != null || try(var.agent_runner.ecr_image_uri, null) != null)
    error_message = "agent_runner: when queue_mode is true and package_type is Image, at least one of package_path or ecr_image_uri must be set."
  }
  validation {
    condition     = !(try(var.agent_runner.package_path, null) != null && try(var.agent_runner.lambda_package_s3, null) != null)
    error_message = "agent_runner: package_path and lambda_package_s3 cannot both be set."
  }
  validation {
    condition     = !(try(var.agent_runner.package_path, null) != null && try(var.agent_runner.ecr_image_uri, null) != null)
    error_message = "agent_runner: package_path and ecr_image_uri cannot both be set."
  }
}

variable "response_handler" {
  description = "Response handler configuration object"
  type = object({
    function_name                     = optional(string, "response-handler")
    function_description              = optional(string, "Response handler Lambda for processing SQS messages and storing responses")
    timeout                           = optional(number, 45)
    memory_size                       = optional(number, 256)
    handler_path                      = optional(string, "response_handler.handler")
    package_path                      = optional(string, null)
    package_type                      = optional(string, "LocalZip")
    layers                            = optional(list(string), [])
    cloudwatch_logs_retention_in_days = optional(number, 90)
    environment_variables             = optional(map(string), {})
    lambda_package_s3                 = optional(object({ bucket = string, key = string, version_id = optional(string) }), null)
    ecr_image_uri                     = optional(string, null)
    security_group_id                 = optional(string, null) # Response handler security group ID (queue mode only). If not provided, a new one will be created
  })
  default = {}
  validation {
    condition     = (!var.queue_mode || var.response_handler.package_type != "S3Zip" || try(var.response_handler.package_path, null) != null || try(var.response_handler.lambda_package_s3, null) != null)
    error_message = "response_handler: when queue_mode is true and package_type is S3Zip, at least one of package_path or lambda_package_s3 must be set."
  }
  validation {
    condition     = (!var.queue_mode || var.response_handler.package_type != "Image" || try(var.response_handler.package_path, null) != null || try(var.response_handler.ecr_image_uri, null) != null)
    error_message = "response_handler: when queue_mode is true and package_type is Image, at least one of package_path or ecr_image_uri must be set."
  }
  validation {
    condition     = !(try(var.response_handler.package_path, null) != null && try(var.response_handler.lambda_package_s3, null) != null)
    error_message = "response_handler: package_path and lambda_package_s3 cannot both be set."
  }
  validation {
    condition     = !(try(var.response_handler.package_path, null) != null && try(var.response_handler.ecr_image_uri, null) != null)
    error_message = "response_handler: package_path and ecr_image_uri cannot both be set."
  }
}

variable "queue_config" {
  description = "SQS queues configuration object. When omitted, the object defaults are used."
  type = object({
    # Queue names
    input_queue_name  = optional(string, "input-queue")
    output_queue_name = optional(string, "output-queue")

    # Input queue configuration
    input_queue_visibility_timeout            = optional(number, 60)
    input_queue_max_receive_count             = optional(number, 3)
    input_queue_message_retention_seconds     = optional(number, 300)
    input_queue_max_message_size              = optional(number, 262144)
    input_queue_receive_wait_time_seconds     = optional(number, 0)
    input_queue_delay_seconds                 = optional(number, 0)
    input_queue_create_dlq                    = optional(bool, false)
    input_queue_dlq_message_retention_seconds = optional(number, 300)

    # Output queue configuration
    output_queue_visibility_timeout            = optional(number, 60)
    output_queue_max_receive_count             = optional(number, 3)
    output_queue_message_retention_seconds     = optional(number, 300)
    output_queue_max_message_size              = optional(number, 262144)
    output_queue_receive_wait_time_seconds     = optional(number, 0)
    output_queue_delay_seconds                 = optional(number, 0)
    output_queue_create_dlq                    = optional(bool, false)
    output_queue_dlq_message_retention_seconds = optional(number, 300)

    # Common queue configuration
    fifo_queue                        = optional(bool, true)
    sqs_managed_sse_enabled           = optional(bool, true)
    kms_master_key_id                 = optional(string, null)
    kms_data_key_reuse_period_seconds = optional(number, null)

    # FIFO-specific configuration (only used when fifo_queue = true)
    content_based_deduplication = optional(bool, false)
    fifo_throughput_limit       = optional(string, "perMessageGroupId")
    deduplication_scope         = optional(string, "messageGroup")

    # Access control
    enable_producer_access = optional(bool, true)
    producer_arns          = optional(list(string), [])
    enable_consumer_access = optional(bool, true)
    consumer_role_arns     = optional(list(string), [])

    # Lambda event source mapping configuration
    batch_size                         = optional(number, 10)
    maximum_batching_window_in_seconds = optional(number, 0) # The maximum time (in seconds) Lambda will wait to gather messages into a batch before triggering the Lambda function
  })
  default = {}
  validation {
    condition     = !var.queue_mode || var.queue_config != null
    error_message = "queue_config must NOT be null when queue_mode is true. You may leave it without defining (it will use the default) or define the object's parameters, but it cannot be null."
  }
  validation {
    condition     = !(var.execution_mode == "rest_sync" && var.message_type == "delta") || try(var.queue_config.fifo_queue, true)
    error_message = "execution_mode rest_sync with message_type delta (SSE) needs FIFO queues (queue_config.fifo_queue = true) so stream chunks stay in order."
  }
}

