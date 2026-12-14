data "aws_vpc" "provided" {
  count = var.vpc_id != null ? 1 : 0
  id    = var.vpc_id
}

locals {
  lambda_kms_key_arn         = null
  cloudwatch_kms_key_arn     = null
  lambda_signer_profile_name = "sample_profile"
  lambda_signing_config_arn  = null
  vpc_id                     = var.vpc_id != null ? var.vpc_id : module.vpc[0].vpc_id
  vpc_cidr                   = var.vpc_id != null ? data.aws_vpc.provided[0].cidr_block : var.vpc_cidr
  subnet_ids                 = var.vpc_id != null ? var.private_subnet_ids : module.vpc[0].private_subnet_ids
  # Three logical security groups, one per Lambda tier (mirrors the containerized module's
  # per-service SG split). The authorizer and WebSocket connection handler Lambdas — both part of
  # the request-handling front door — share the request handler's security group.
  request_handler_security_group_id     = var.request_handler.security_group_id != null ? var.request_handler.security_group_id : aws_security_group.request_handler[0].id
  agent_runner_security_group_id        = var.agent_runner.security_group_id != null ? var.agent_runner.security_group_id : aws_security_group.agent_runner[0].id
  response_handler_security_group_id    = var.response_handler.security_group_id != null ? var.response_handler.security_group_id : aws_security_group.response_handler[0].id
  redis_url                             = (var.create_redis_cluster == true || var.create_redis_response_store) ? module.redis[0].url : null
  valkey_url                            = (var.create_valkey_cluster == true || var.create_valkey_response_store) ? module.valkey[0].url : null
  dynamodb_memory_table_arn             = var.create_dynamodb_memory_table == true ? module.dynamodb_memory[0].table_arn : null
  dynamodb_memory_table_name            = var.create_dynamodb_memory_table == true ? module.dynamodb_memory[0].table_name : null
  dynamodb_multimodal_memory_table_arn  = var.create_dynamodb_multimodal_memory_table == true ? module.dynamodb_multimodal_memory[0].table_arn : null
  dynamodb_multimodal_memory_table_name = var.create_dynamodb_multimodal_memory_table == true ? module.dynamodb_multimodal_memory[0].table_name : null
  dynamodb_thread_table_arn             = var.create_dynamodb_thread_table == true ? module.dynamodb_thread[0].table_arn : null
  dynamodb_thread_table_name            = var.create_dynamodb_thread_table == true ? module.dynamodb_thread[0].table_name : null
  dynamodb_cost_key_table_arn           = var.create_dynamodb_cost_key_table == true ? module.dynamodb_cost_key[0].table_arn : null
  dynamodb_cost_key_table_name          = var.create_dynamodb_cost_key_table == true ? module.dynamodb_cost_key[0].table_name : null
  dynamodb_schedule_table_arn           = var.create_dynamodb_schedule_table == true ? module.dynamodb_schedule[0].table_arn : null
  dynamodb_schedule_table_name          = var.create_dynamodb_schedule_table == true ? module.dynamodb_schedule[0].table_name : null
  schedule_group_name                   = var.enable_scheduling ? aws_scheduler_schedule_group.schedules[0].name : null
  schedule_group_arn                    = var.enable_scheduling ? aws_scheduler_schedule_group.schedules[0].arn : null
  scheduler_execution_role_arn          = var.enable_scheduling ? aws_iam_role.scheduler_execution[0].arn : null

  request_handler_enabled              = var.enable_api_gateway
  request_handler_lambda_function_name = local.request_handler_enabled ? module.request_handler[0].lambda_function_name : null
  request_handler_lambda_invoke_arn    = local.request_handler_enabled ? module.request_handler[0].lambda_function_invoke_arn : null
  request_handler_lambda_role_arn      = local.request_handler_enabled ? module.request_handler[0].lambda_role_arn : null

  is_websocket_mode     = contains(["websocket", "websocket_streaming"], var.execution_mode) # websocket: one message per reply; websocket_streaming: one per chunk
  websocket_api_enabled = var.enable_api_gateway && local.is_websocket_mode
  rest_api_enabled      = var.enable_api_gateway && !local.is_websocket_mode

  create_authorizer = var.enable_api_gateway && var.authorizer != null ? (var.authorizer.function_name != null && var.authorizer.handler_path != null && var.authorizer.package_type != null && var.authorizer.package_path != null) : false
  # Authorizer status message for logging
  authorizer_required_vars_text = join(", ", compact(["function_name", "handler_path", "package_type", "package_path"]))
  authorizer_status_message     = !var.enable_api_gateway ? "Did NOT create Authorizer Lambda: enable_api_gateway is false." : (local.create_authorizer ? format("Created Authorizer Lambda: All required variables are present (%s)", local.authorizer_required_vars_text) : format("Did NOT create Authorizer Lambda: Missing one or more required variables (%s)", local.authorizer_required_vars_text))

  # Effective response store creation flags (disabled for websocket modes — endpoint_url in SQS message is used instead)
  create_dynamodb_response_store_effective = var.create_dynamodb_response_store && !local.is_websocket_mode
  create_redis_response_store_effective    = var.create_redis_response_store && !local.is_websocket_mode
  create_valkey_response_store_effective   = var.create_valkey_response_store && !local.is_websocket_mode

  response_store_dynamodb_table_name = local.create_dynamodb_response_store_effective ? module.dynamodb_response_store[0].table_name : null
  response_store_dynamodb_table_arn  = local.create_dynamodb_response_store_effective ? module.dynamodb_response_store[0].table_arn : null
  response_handler_response_store_dynamodb = local.create_dynamodb_response_store_effective ? {
    table_name = local.response_store_dynamodb_table_name
    table_arn  = local.response_store_dynamodb_table_arn
  } : null
  response_store_redis_url = local.create_redis_response_store_effective ? local.redis_url : null
  response_handler_response_store_redis = local.create_redis_response_store_effective ? {
    url = local.response_store_redis_url
  } : null
  response_store_valkey_url = local.create_valkey_response_store_effective ? local.valkey_url : null
  response_handler_response_store_valkey = local.create_valkey_response_store_effective ? {
    url = local.response_store_valkey_url
  } : null

  input_queue_url                 = var.queue_mode ? module.queues[0].input_queue_url : null
  input_queue_arn                 = var.queue_mode ? module.queues[0].input_queue_arn : null
  input_queue_visibility_timeout  = var.queue_mode ? var.queue_config.input_queue_visibility_timeout : null
  output_queue_url                = var.queue_mode ? module.queues[0].output_queue_url : null
  output_queue_arn                = var.queue_mode ? module.queues[0].output_queue_arn : null
  output_queue_visibility_timeout = var.queue_mode ? var.queue_config.output_queue_visibility_timeout : null

  chat_endpoint = concat(
    [{ path = var.agent_endpoint, method = "POST" }],
    var.execution_mode == "rest_polling" ? [{ path = var.agent_endpoint, method = "GET" }] : []
  )
  complete_gateway_endpoints = concat(local.chat_endpoint, var.gateway_endpoints)
  agent_invoke_url           = try(module.api_gateway[0].agent_invoke_url, null)

  websocket_api_endpoint_url      = try(module.websocket_api_gateway[0].websocket_api_endpoint_url, null)
  websocket_api_endpoint_arn      = try(module.websocket_api_gateway[0].websocket_api_execution_arn, null)
  websocket_connection_table_name = local.websocket_api_enabled ? module.websocket_connections[0].table_name : null
  websocket_connection_table_arn  = local.websocket_api_enabled ? module.websocket_connections[0].table_arn : null

  # Single shared source bucket for all S3Zip lambdas
  any_s3zip = (
    (local.request_handler_enabled && var.request_handler.package_type == "S3Zip" && try(var.request_handler.lambda_package_s3, null) == null) ||
    (var.agent_runner.package_type == "S3Zip" && try(var.agent_runner.lambda_package_s3, null) == null) ||
    (var.queue_mode && var.response_handler.package_type == "S3Zip" && try(var.response_handler.lambda_package_s3, null) == null)
  )
  shared_source_bucket = local.any_s3zip ? module.lambda_source_storage[0].source_storage_s3_bucket : null
}

resource "aws_security_group" "request_handler" {
  count       = var.request_handler.security_group_id == null ? 1 : 0
  name        = "${var.prefix}-request-handler-sg"
  description = "Security group for the request handler Lambda (also used by the authorizer and WebSocket connection handler Lambdas)"
  vpc_id      = local.vpc_id

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "${var.prefix}-request-handler-sg" }
}

resource "aws_security_group" "agent_runner" {
  count       = var.agent_runner.security_group_id == null ? 1 : 0
  name        = "${var.prefix}-agent-runner-sg"
  description = "Security group for the agent runner Lambda"
  vpc_id      = local.vpc_id

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "${var.prefix}-agent-runner-sg" }
}

resource "aws_security_group" "response_handler" {
  count       = var.response_handler.security_group_id == null ? 1 : 0
  name        = "${var.prefix}-response-handler-sg"
  description = "Security group for the response handler Lambda"
  vpc_id      = local.vpc_id

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "${var.prefix}-response-handler-sg" }
}

# Single shared S3 bucket for all lambda source packages
module "lambda_source_storage" {
  count                = local.any_s3zip ? 1 : 0
  source               = "yaalalabs/ak-common/aws//modules/s3"
  version              = "0.10.2"
  region               = var.region
  prefix               = var.prefix
  is_production        = var.is_production
  product_display_name = var.product_display_name
  s3_kms_key_id        = ""
}

module "request_handler_source_package" {
  count            = local.request_handler_enabled ? ((var.request_handler.package_type == "S3Zip" && try(var.request_handler.lambda_package_s3, null) == null) ? 1 : 0) : 0
  source           = "yaalalabs/ak-common/aws//modules/lambda-package"
  version          = "0.10.2"
  prefix           = "${var.prefix}-${var.request_handler.function_name}"
  region           = var.region
  package_dir_path = var.request_handler.package_path
  s3_bucket        = local.shared_source_bucket
  depends_on       = [module.lambda_source_storage]
}

module "agent_runner_source_package" {
  count            = (var.agent_runner.package_type == "S3Zip" && try(var.agent_runner.lambda_package_s3, null) == null) ? 1 : 0
  source           = "yaalalabs/ak-common/aws//modules/lambda-package"
  version          = "0.10.2"
  prefix           = "${var.prefix}-${var.agent_runner.function_name}"
  region           = var.region
  package_dir_path = var.agent_runner.package_path
  s3_bucket        = local.shared_source_bucket
  depends_on       = [module.lambda_source_storage]
}

module "response_handler_source_package" {
  count            = (var.queue_mode && var.response_handler.package_type == "S3Zip" && try(var.response_handler.lambda_package_s3, null) == null) ? 1 : 0
  source           = "yaalalabs/ak-common/aws//modules/lambda-package"
  version          = "0.10.2"
  prefix           = "${var.prefix}-${var.response_handler.function_name}"
  region           = var.region
  package_dir_path = var.response_handler.package_path
  s3_bucket        = local.shared_source_bucket
  depends_on       = [module.lambda_source_storage]
}

module "vpc" {
  source               = "yaalalabs/ak-common/aws//modules/vpc"
  version              = "0.10.2"
  count                = var.vpc_id == null ? 1 : 0
  vpc_cidr             = var.vpc_cidr
  public_subnet_cidrs  = var.public_subnet_cidrs
  private_subnet_cidrs = var.private_subnet_cidrs
  prefix               = var.prefix
  tags                 = var.tags
}

module "authorizer" {
  count   = local.create_authorizer ? 1 : 0
  source  = "yaalalabs/ak-common/aws//modules/authorizer"
  version = "0.10.2"
  region  = var.region
  prefix  = var.prefix
  # WebhookRouteMatcher strips /<API_BASE_PATH>/<API_VERSION> the way the router does (#760).
  # AK's values win, as on the request handler (modules/request-handler/main.tf).
  authorizer_info = var.authorizer == null ? null : merge(var.authorizer, {
    environment_variables = merge(var.authorizer.environment_variables, {
      API_BASE_PATH = var.api_base_path
      API_VERSION   = var.api_version
    })
  })
  module_type                = var.module_type
  tags                       = var.tags
  vpc_id                     = local.vpc_id
  subnet_ids                 = local.subnet_ids
  security_group_ids         = [local.request_handler_security_group_id]
  is_production              = var.is_production
  lambda_kms_key_arn         = local.lambda_kms_key_arn
  cloudwatch_kms_key_arn     = local.cloudwatch_kms_key_arn
  lambda_signer_profile_name = local.lambda_signer_profile_name
  lambda_signing_config_arn  = local.lambda_signing_config_arn
  ssm_enabled                = var.ssm_enabled # the identity provider's credentials resolve via aws_ssm
  account_id                 = data.aws_caller_identity.current.account_id
}

module "shared_api_gateway_resources" {
  count  = var.enable_api_gateway_logs ? 1 : 0
  source = "./modules/shared-api-gateway-resources"
  prefix = var.prefix
  tags   = var.tags
}

module "api_gateway" {
  count  = local.rest_api_enabled ? 1 : 0
  source = "./modules/api-gateway"

  region               = var.region
  prefix               = var.prefix
  product_display_name = var.product_display_name
  api_base_path        = var.api_base_path
  api_version          = var.api_version
  agent_endpoint       = var.agent_endpoint
  tags                 = var.tags

  lambda_function_invoke_arn = local.request_handler_lambda_invoke_arn
  lambda_function_name       = local.request_handler_lambda_function_name
  endpoints                  = local.complete_gateway_endpoints
  # A2A and MCP: /<name> and /<name>/{proxy+}, the templates ProtocolPaths.ROUTES registers in the request-handler Lambda.
  proxy_routes = concat(var.enable_a2a_server ? ["a2a"] : [], var.enable_mcp_server ? ["mcp"] : [])

  authorizer                            = var.authorizer
  authorizer_lambda_function_name       = local.create_authorizer ? module.authorizer[0].lambda_function_name : ""
  authorizer_lambda_function_invoke_arn = local.create_authorizer ? module.authorizer[0].lambda_function_invoke_arn : ""
  create_authorizer                     = local.create_authorizer
  enable_api_gateway_logs               = var.enable_api_gateway_logs
  cloudwatch_kms_key_arn                = local.cloudwatch_kms_key_arn

  depends_on = [module.shared_api_gateway_resources]
}

module "websocket_api_gateway" {
  count  = local.websocket_api_enabled ? 1 : 0
  source = "./modules/websocket-api-gateway"

  region               = var.region
  prefix               = var.prefix
  product_display_name = var.product_display_name
  tags                 = var.tags
  chat_route           = var.ws_chat_route
  custom_routes        = var.ws_routes

  route_handler_lambda_invoke_arn      = local.request_handler_lambda_invoke_arn
  route_handler_lambda_name            = local.request_handler_lambda_function_name
  route_handler_lambda_role_name       = local.request_handler_enabled ? module.request_handler[0].lambda_role_name : null
  connection_handler_lambda_invoke_arn = module.ws_connection_handler[0].ws_connection_handler_lambda_function_invoke_arn
  connection_handler_lambda_name       = module.ws_connection_handler[0].ws_connection_handler_lambda_function_name
  enable_api_gateway_logs              = var.enable_api_gateway_logs
  cloudwatch_kms_key_arn               = local.cloudwatch_kms_key_arn

  depends_on = [module.shared_api_gateway_resources]
}

module "docker_image" {
  count       = local.request_handler_enabled ? ((var.request_handler.package_type == "Image" && try(var.request_handler.ecr_image_uri, null) == null) ? 1 : 0) : 0
  source      = "yaalalabs/ak-common/aws//modules/ecr"
  version     = "0.10.2"
  prefix      = "${var.prefix}-${var.request_handler.function_name}"
  source_path = var.request_handler.package_path
}

module "agent_runner_docker_image" {
  count       = (var.agent_runner.package_type == "Image" && try(var.agent_runner.ecr_image_uri, null) == null) ? 1 : 0
  source      = "yaalalabs/ak-common/aws//modules/ecr"
  version     = "0.10.2"
  prefix      = "${var.prefix}-${var.agent_runner.function_name}"
  source_path = var.agent_runner.package_path
}

module "response_handler_docker_image" {
  count       = var.queue_mode && var.response_handler.package_type == "Image" && try(var.response_handler.ecr_image_uri, null) == null ? 1 : 0
  source      = "yaalalabs/ak-common/aws//modules/ecr"
  version     = "0.10.2"
  prefix      = "${var.prefix}-${var.response_handler.function_name}"
  source_path = var.response_handler.package_path
}

module "redis" {
  source     = "yaalalabs/ak-common/aws//modules/redis"
  version    = "0.10.2"
  count      = (var.create_redis_cluster == true || local.create_redis_response_store_effective) ? 1 : 0
  prefix     = var.prefix
  vpc_cidr   = local.vpc_cidr
  vpc_id     = local.vpc_id
  subnet_ids = local.subnet_ids
}

module "valkey" {
  source     = "yaalalabs/ak-common/aws//modules/valkey"
  version    = "0.10.2"
  count      = (var.create_valkey_cluster == true || local.create_valkey_response_store_effective) ? 1 : 0
  prefix     = var.prefix
  vpc_cidr   = local.vpc_cidr
  vpc_id     = local.vpc_id
  subnet_ids = local.subnet_ids
}

module "dynamodb_memory" {
  source  = "yaalalabs/ak-common/aws//modules/dynamodb"
  version = "0.10.2"
  count   = var.create_dynamodb_memory_table == true ? 1 : 0
  attributes = [
    { name = "session_id", type = "S" },
    { name = "key", type = "S" },
  ]
  hash_key           = "session_id"
  range_key          = "key"
  ttl_enabled        = true
  prefix             = var.prefix
  table_name         = "session_store"
  ttl_attribute_name = "expiry_time"
}

module "dynamodb_multimodal_memory" {
  source  = "yaalalabs/ak-common/aws//modules/dynamodb"
  version = "0.10.2"
  count   = var.create_dynamodb_multimodal_memory_table == true ? 1 : 0
  attributes = [
    { name = "session_id", type = "S" },
    { name = "attachment_id", type = "S" },
  ]
  hash_key           = "session_id"
  range_key          = "attachment_id"
  ttl_enabled        = true
  ttl_attribute_name = "expiry_time"
  prefix             = var.prefix
  table_name         = "mm-attachments"
}

# Cost management's user keys: one encrypted record per user, kept until it is replaced, so no TTL.
module "dynamodb_cost_key" {
  source  = "yaalalabs/ak-common/aws//modules/dynamodb"
  version = "0.10.2"
  count   = var.create_dynamodb_cost_key_table == true ? 1 : 0
  attributes = [
    { name = "user_key", type = "S" },
  ]
  hash_key   = "user_key"
  prefix     = var.prefix
  table_name = "cost_key_store"
}

module "dynamodb_thread" {
  source  = "yaalalabs/ak-common/aws//modules/dynamodb"
  version = "0.10.2"
  count   = var.create_dynamodb_thread_table == true ? 1 : 0
  attributes = [
    { name = "session_id", type = "S" },
    { name = "sk", type = "S" },
  ]
  hash_key           = "session_id"
  range_key          = "sk"
  ttl_enabled        = true
  ttl_attribute_name = "expiry_time"
  prefix             = var.prefix
  table_name         = "thread_store"
}

module "dynamodb_schedule" {
  source  = "yaalalabs/ak-common/aws//modules/dynamodb"
  version = "0.10.2"
  count   = var.create_dynamodb_schedule_table == true ? 1 : 0
  attributes = [
    { name = "task_id", type = "S" },
  ]
  hash_key = "task_id"
  # Enabled so a deployment that opts into `schedule.store.dynamodb.ttl` works; the application's
  # TTL defaults to 0, in which case items carry no `expiry_time` and never expire.
  ttl_enabled        = true
  ttl_attribute_name = "expiry_time"
  prefix             = var.prefix
  table_name         = "schedule_store"
}

# EventBridge Scheduler resources for the scheduling capability.
# The application owns the schedules themselves (one per scheduled task, created at runtime through
# `AKConfig.schedule.provider.type: eventbridge`); Terraform only provisions the group they live in
# and the role Scheduler assumes to deliver each trigger to the Input Queue.

data "aws_caller_identity" "current" {}

check "scheduling_requires_queue_mode" {
  assert {
    condition     = var.enable_scheduling ? var.queue_mode : true
    error_message = "[IMPORTANT] enable_scheduling requires queue_mode = true: EventBridge Scheduler delivers its triggers to the Input Queue, which only exists in queue mode."
  }
}

resource "aws_scheduler_schedule_group" "schedules" {
  count = var.enable_scheduling ? 1 : 0

  name = "${var.prefix}-schedules"

  tags = merge(var.tags, { Type = "ScheduleGroup" })
}

resource "aws_iam_role" "scheduler_execution" {
  count = var.enable_scheduling ? 1 : 0

  name        = "${var.prefix}-scheduler-exec-role"
  description = "Role EventBridge Scheduler assumes to deliver scheduled triggers to the Input Queue"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
      Condition = {
        StringEquals = {
          "aws:SourceAccount" = data.aws_caller_identity.current.account_id
        }
      }
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy" "scheduler_send_to_input_queue" {
  count = var.enable_scheduling ? 1 : 0

  name = "${var.prefix}-scheduler-send-to-input-queue"
  role = aws_iam_role.scheduler_execution[0].id

  # No KMS statement: the queues use SQS-managed SSE unless a customer key is configured.
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["sqs:SendMessage"]
      Resource = local.input_queue_arn
    }]
  })
}

module "queues" {
  count  = var.queue_mode ? 1 : 0
  source = "./modules/queues"

  prefix = var.prefix
  tags   = var.tags

  # EventBridge Scheduler cannot set a MessageDeduplicationId on the triggers it delivers, so
  # scheduling forces content-based deduplication on the Input Queue.
  queue_config = merge(var.queue_config, {
    input_queue_content_based_deduplication = var.enable_scheduling
  })
}

check "queue_visibility_timeouts" {
  assert {
    condition = var.queue_mode ? (
      var.queue_config.input_queue_visibility_timeout >= var.agent_runner.timeout &&
      var.queue_config.output_queue_visibility_timeout >= var.response_handler.timeout
    ) : true
    error_message = format(
      "[IMPORTANT] Invalid queue visibility timeout configuration: input queue visibility timeout (%d) must be >= agent runner timeout (%d), and output queue visibility timeout (%d) must be >= response handler timeout (%d).",
      var.queue_config.input_queue_visibility_timeout,
      var.agent_runner.timeout,
      var.queue_config.output_queue_visibility_timeout,
      var.response_handler.timeout,
    )
  }
}

module "websocket_connections" {
  count   = local.websocket_api_enabled ? 1 : 0
  source  = "yaalalabs/ak-common/aws//modules/dynamodb"
  version = "0.10.2"
  attributes = [
    { name = "user_id", type = "S" },
    { name = "connection_id", type = "S" }
  ]
  global_secondary_indexes = [
    {
      name            = "connection_id-index"
      hash_key        = "connection_id"
      range_key       = "user_id"
      projection_type = "ALL"
    }
  ]
  hash_key           = "user_id"
  range_key          = "connection_id"
  prefix             = "${var.prefix}-websocket-connections"
  table_name         = "websocket-connections"
  ttl_enabled        = true
  ttl_attribute_name = "expiry_time"
}

module "dynamodb_response_store" {
  source  = "yaalalabs/ak-common/aws//modules/dynamodb"
  version = "0.10.2"
  count   = local.create_dynamodb_response_store_effective ? 1 : 0
  attributes = [
    { name = "request_id", type = "S" },
    { name = "session_id", type = "S" },
  ]
  global_secondary_indexes = [
    {
      name            = "session_id-index"
      hash_key        = "session_id"
      range_key       = "request_id"
      projection_type = "ALL"
    },
  ]
  hash_key           = "request_id"
  ttl_enabled        = true
  prefix             = "${var.prefix}-response-store"
  table_name         = "ak-responses"
  ttl_attribute_name = "expiry_time"
}

module "ws_connection_handler" {
  count  = local.websocket_api_enabled ? 1 : 0
  source = "./modules/ws-connection-handler"

  region                 = var.region
  prefix                 = var.prefix
  module_type            = var.module_type
  is_production          = var.is_production
  vpc_id                 = local.vpc_id
  subnet_ids             = local.subnet_ids
  security_group_id      = local.request_handler_security_group_id
  lambda_kms_key_arn     = local.lambda_kms_key_arn
  cloudwatch_kms_key_arn = local.cloudwatch_kms_key_arn
  ws_connection_handler = merge(var.ws_connection_handler, {
    environment_variables = merge(
      try(var.ws_connection_handler.environment_variables, {}),
      { AK_WEBSOCKET_API__CONNECTION_TABLE__TABLE_NAME = local.websocket_connection_table_name },
      local.websocket_api_enabled ? { AK_WEBSOCKET_API__CHAT_ROUTE = var.ws_chat_route } : {}
    )
  })
  websocket_connection_table_arn = local.websocket_connection_table_arn
}

module "request_handler" {
  count  = local.request_handler_enabled ? 1 : 0
  source = "./modules/request-handler"

  region                            = var.region
  prefix                            = var.prefix
  product_display_name              = var.product_display_name
  module_type                       = var.module_type
  api_version                       = var.api_version
  agent_endpoint                    = var.agent_endpoint
  api_base_path                     = var.api_base_path
  vpc_id                            = local.vpc_id
  subnet_ids                        = local.subnet_ids
  security_group_id                 = local.request_handler_security_group_id
  lambda_signer_profile_name        = local.lambda_signer_profile_name
  lambda_signing_config_arn         = local.lambda_signing_config_arn
  lambda_kms_key_arn                = local.lambda_kms_key_arn
  cloudwatch_kms_key_arn            = local.cloudwatch_kms_key_arn
  is_production                     = var.is_production
  response_store_redis              = local.response_handler_response_store_redis
  response_store_valkey             = local.response_handler_response_store_valkey
  response_store_dynamodb           = local.response_handler_response_store_dynamodb
  package_path                      = var.request_handler.package_path
  cloudwatch_logs_retention_in_days = var.request_handler.cloudwatch_logs_retention_in_days
  queue_mode                        = var.queue_mode
  event_source_mapping              = var.request_handler.event_source_mapping
  timeout                           = var.request_handler.timeout
  memory_size                       = var.request_handler.memory_size
  function_name                     = var.request_handler.function_name
  function_description              = var.request_handler.function_description
  handler_path                      = var.request_handler.handler_path
  package_type                      = var.request_handler.package_type
  layers                            = var.request_handler.layers
  source_bucket                     = local.shared_source_bucket
  source_key                        = try(module.request_handler_source_package[0].s3_key, null)
  source_version_id                 = try(module.request_handler_source_package[0].s3_object_version, null)
  s3_existing_package = var.request_handler.package_type == "S3Zip" ? (
    try(var.request_handler.lambda_package_s3, null) != null ? {
      bucket     = var.request_handler.lambda_package_s3.bucket
      key        = var.request_handler.lambda_package_s3.key
      version_id = try(var.request_handler.lambda_package_s3.version_id, null)
      } : {
      bucket     = local.shared_source_bucket
      key        = module.request_handler_source_package[0].s3_key
      version_id = module.request_handler_source_package[0].s3_object_version
    }
  ) : null
  create_dynamodb_memory_table = var.queue_mode ? false : var.create_dynamodb_memory_table
  redis_url                    = var.queue_mode ? null : local.redis_url
  valkey_url                   = var.queue_mode ? null : local.valkey_url
  dynamodb_memory_table_arn    = var.queue_mode ? null : local.dynamodb_memory_table_arn
  dynamodb_memory_table_name   = var.queue_mode ? null : local.dynamodb_memory_table_name
  # Not nulled under queue_mode, unlike the session and thread wiring around it: messaging
  # integrations download and offload attachments at the edge, in this Lambda (#760).
  create_dynamodb_multimodal_memory_table = var.create_dynamodb_multimodal_memory_table
  dynamodb_multimodal_memory_table_arn    = local.dynamodb_multimodal_memory_table_arn
  dynamodb_multimodal_memory_table_name   = local.dynamodb_multimodal_memory_table_name
  create_dynamodb_thread_table            = var.queue_mode ? false : var.create_dynamodb_thread_table
  dynamodb_thread_table_arn               = var.queue_mode ? null : local.dynamodb_thread_table_arn
  dynamodb_thread_table_name              = var.queue_mode ? null : local.dynamodb_thread_table_name
  # Not nulled under queue_mode either: this Lambda builds CostManager in RESTAPI.build_app, and an
  # application that mounts CostRESTRequestHandler here creates a user's key on a budget change.
  create_dynamodb_cost_key_table = var.create_dynamodb_cost_key_table
  dynamodb_cost_key_table_arn    = local.dynamodb_cost_key_table_arn
  dynamodb_cost_key_table_name   = local.dynamodb_cost_key_table_name
  # Not nulled under queue_mode the way the thread wiring above is: an application can mount
  # ScheduleRESTRequestHandler on this Lambda to serve the management routes, and scheduling
  # requires queue_mode anyway.
  account_id                     = data.aws_caller_identity.current.account_id
  enable_scheduling              = var.enable_scheduling
  ssm_enabled                    = var.ssm_enabled # queue mode too: this Lambda verifies integration webhooks
  schedule_group_name            = local.schedule_group_name
  scheduler_execution_role_arn   = local.scheduler_execution_role_arn
  create_dynamodb_schedule_table = var.create_dynamodb_schedule_table
  dynamodb_schedule_table_arn    = local.dynamodb_schedule_table_arn
  dynamodb_schedule_table_name   = local.dynamodb_schedule_table_name
  input_queue_arn                = local.input_queue_arn
  input_queue_url                = local.input_queue_url
  # WebhookRESTRequestHandler builds the pipeline SQS transport, which requires both queue URLs (#760).
  output_queue_url = local.output_queue_url
  websocket_connections_dynamodb = local.websocket_api_enabled ? {
    table_name = module.websocket_connections[0].table_name
    table_arn  = module.websocket_connections[0].table_arn
  } : null
  docker_image_uri = var.request_handler.package_type == "Image" ? (try(var.request_handler.ecr_image_uri, null) != null ? var.request_handler.ecr_image_uri : module.docker_image[0].docker_image_uri) : null
  environment_variables = merge(
    try(var.request_handler.environment_variables, {}),
    var.execution_mode != null ? { AK_EXECUTION__MODE = var.execution_mode } : {},
    local.websocket_api_enabled ? { AK_WEBSOCKET_API__CHAT_ROUTE = var.ws_chat_route } : {}
  )

  depends_on = [module.request_handler_source_package]
}

module "agent_runner" {
  count  = var.queue_mode ? 1 : 0
  source = "./modules/agent-runner"

  prefix      = var.prefix
  region      = var.region
  module_type = var.module_type

  agent_runner = merge(var.agent_runner, {
    environment_variables = merge(
      var.agent_runner.environment_variables,
      var.execution_mode != null ? { AK_EXECUTION__MODE = var.execution_mode } : {},
    )
  })

  source_bucket     = local.shared_source_bucket
  source_key        = try(module.agent_runner_source_package[0].s3_key, null)
  source_version_id = try(module.agent_runner_source_package[0].s3_object_version, null)
  s3_existing_package = var.agent_runner.package_type == "S3Zip" ? (
    try(var.agent_runner.lambda_package_s3, null) != null ? {
      bucket     = var.agent_runner.lambda_package_s3.bucket
      key        = var.agent_runner.lambda_package_s3.key
      version_id = try(var.agent_runner.lambda_package_s3.version_id, null)
      } : {
      bucket     = local.shared_source_bucket
      key        = module.agent_runner_source_package[0].s3_key
      version_id = module.agent_runner_source_package[0].s3_object_version
    }
  ) : null
  docker_image_uri                        = var.agent_runner.package_type == "Image" ? (try(var.agent_runner.ecr_image_uri, null) != null ? var.agent_runner.ecr_image_uri : module.agent_runner_docker_image[0].docker_image_uri) : null
  is_production                           = var.is_production
  lambda_signer_profile_name              = local.lambda_signer_profile_name
  lambda_signing_config_arn               = local.lambda_signing_config_arn
  create_dynamodb_memory_table            = var.create_dynamodb_memory_table
  create_dynamodb_multimodal_memory_table = var.create_dynamodb_multimodal_memory_table
  dynamodb_memory_table_arn               = local.dynamodb_memory_table_arn
  dynamodb_memory_table_name              = local.dynamodb_memory_table_name
  dynamodb_multimodal_memory_table_arn    = local.dynamodb_multimodal_memory_table_arn
  dynamodb_multimodal_memory_table_name   = local.dynamodb_multimodal_memory_table_name
  create_dynamodb_thread_table            = var.create_dynamodb_thread_table
  dynamodb_thread_table_arn               = local.dynamodb_thread_table_arn
  dynamodb_thread_table_name              = local.dynamodb_thread_table_name
  create_dynamodb_cost_key_table          = var.create_dynamodb_cost_key_table
  dynamodb_cost_key_table_arn             = local.dynamodb_cost_key_table_arn
  dynamodb_cost_key_table_name            = local.dynamodb_cost_key_table_name
  account_id                              = data.aws_caller_identity.current.account_id
  enable_scheduling                       = var.enable_scheduling
  ssm_enabled                             = var.ssm_enabled
  schedule_group_name                     = local.schedule_group_name
  scheduler_execution_role_arn            = local.scheduler_execution_role_arn
  create_dynamodb_schedule_table          = var.create_dynamodb_schedule_table
  dynamodb_schedule_table_arn             = local.dynamodb_schedule_table_arn
  dynamodb_schedule_table_name            = local.dynamodb_schedule_table_name
  redis_url                               = local.redis_url
  valkey_url                              = local.valkey_url

  queue_config = {
    input_queue_arn                    = local.input_queue_arn
    output_queue_arn                   = local.output_queue_arn
    output_queue_url                   = local.output_queue_url
    input_queue_max_receive_count      = var.queue_config.input_queue_max_receive_count
    batch_size                         = var.queue_config.batch_size
    maximum_batching_window_in_seconds = var.queue_config.maximum_batching_window_in_seconds
  }

  subnet_ids             = local.subnet_ids
  security_group_id      = local.agent_runner_security_group_id
  lambda_kms_key_arn     = local.lambda_kms_key_arn
  cloudwatch_kms_key_arn = local.cloudwatch_kms_key_arn

  depends_on = [module.queues]
}

module "response_handler" {
  count  = var.queue_mode ? 1 : 0
  source = "./modules/response-handler"

  region                     = var.region
  prefix                     = var.prefix
  is_production              = var.is_production
  lambda_signer_profile_name = local.lambda_signer_profile_name
  lambda_signing_config_arn  = local.lambda_signing_config_arn
  subnet_ids                 = local.subnet_ids
  security_group_id          = local.response_handler_security_group_id
  lambda_kms_key_arn         = local.lambda_kms_key_arn
  cloudwatch_kms_key_arn     = local.cloudwatch_kms_key_arn
  source_bucket              = local.shared_source_bucket
  source_key                 = try(module.response_handler_source_package[0].s3_key, null)
  source_version_id          = try(module.response_handler_source_package[0].s3_object_version, null)
  s3_existing_package = var.response_handler.package_type == "S3Zip" ? (
    try(var.response_handler.lambda_package_s3, null) != null ? {
      bucket     = var.response_handler.lambda_package_s3.bucket
      key        = var.response_handler.lambda_package_s3.key
      version_id = try(var.response_handler.lambda_package_s3.version_id, null)
      } : {
      bucket     = local.shared_source_bucket
      key        = module.response_handler_source_package[0].s3_key
      version_id = module.response_handler_source_package[0].s3_object_version
    }
  ) : null
  docker_image_uri = var.response_handler.package_type == "Image" ? (
    try(var.response_handler.ecr_image_uri, null) != null ? var.response_handler.ecr_image_uri : module.response_handler_docker_image[0].docker_image_uri
  ) : null
  response_handler = merge(var.response_handler, {
    environment_variables = merge(
      var.response_handler.environment_variables,
      var.execution_mode != null ? { AK_EXECUTION__MODE = var.execution_mode } : {},
    )
  })

  queue_config = {
    output_queue_arn                   = local.output_queue_arn
    output_queue_max_receive_count     = var.queue_config.output_queue_max_receive_count
    batch_size                         = var.queue_config.batch_size
    maximum_batching_window_in_seconds = var.queue_config.maximum_batching_window_in_seconds
  }

  response_store_redis    = local.response_handler_response_store_redis
  response_store_valkey   = local.response_handler_response_store_valkey
  response_store_dynamodb = local.response_handler_response_store_dynamodb
  websocket_connections_dynamodb = local.websocket_api_enabled ? {
    table_name = module.websocket_connections[0].table_name
    table_arn  = module.websocket_connections[0].table_arn
  } : null
  websocket_api_execution_arn = local.websocket_api_enabled ? module.websocket_api_gateway[0].websocket_api_execution_arn : null
  websocket_mode              = local.websocket_api_enabled
  account_id                  = data.aws_caller_identity.current.account_id
  ssm_enabled                 = var.ssm_enabled # delivers integration replies, so it resolves the platform credentials

  depends_on = [module.websocket_api_gateway, module.queues, module.dynamodb_response_store]
}
