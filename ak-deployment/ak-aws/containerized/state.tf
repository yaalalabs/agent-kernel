data "aws_vpc" "provided" {
  count = var.vpc_id != null ? 1 : 0
  id    = var.vpc_id
}

locals {
  vpc_id                          = var.vpc_id != null ? var.vpc_id : module.vpc[0].vpc_id
  vpc_cidr                        = var.vpc_id != null ? data.aws_vpc.provided[0].cidr_block : var.vpc_cidr
  subnet_ids                      = var.vpc_id != null ? var.private_subnet_ids : module.vpc[0].private_subnet_ids
  redis_url                       = var.create_redis_cluster == true ? module.redis[0].url : null
  valkey_url                      = var.create_valkey_cluster == true ? module.valkey[0].url : null
  dynamodb_memory_table_arn       = var.create_dynamodb_memory_table == true ? module.dynamodb_memory[0].table_arn : null
  dynamodb_memory_table_name      = var.create_dynamodb_memory_table == true ? module.dynamodb_memory[0].table_name : null
  dynamodb_thread_table_arn       = var.create_dynamodb_thread_table == true ? module.dynamodb_thread[0].table_arn : null
  dynamodb_thread_table_name      = var.create_dynamodb_thread_table == true ? module.dynamodb_thread[0].table_name : null
  dynamodb_cost_ledger_table_arn  = var.create_dynamodb_cost_ledger_table == true ? module.dynamodb_cost_ledger[0].table_arn : null
  dynamodb_cost_ledger_table_name = var.create_dynamodb_cost_ledger_table == true ? module.dynamodb_cost_ledger[0].table_name : null
  dynamodb_schedule_table_arn     = var.create_dynamodb_schedule_table == true ? aws_dynamodb_table.schedule_store[0].arn : null
  dynamodb_schedule_table_name    = var.create_dynamodb_schedule_table == true ? aws_dynamodb_table.schedule_store[0].name : null
  schedule_group_name             = var.enable_scheduling ? aws_scheduler_schedule_group.schedules[0].name : null
  schedule_group_arn              = var.enable_scheduling ? aws_scheduler_schedule_group.schedules[0].arn : null
  scheduler_execution_role_arn    = var.enable_scheduling ? aws_iam_role.scheduler_execution[0].arn : null
  service_name                    = "${var.prefix}-service"
  container_name                  = "${var.prefix}-app"

  # WebSocket is "async" only; message_type picks full-response (complete) or chunk-per-message (delta).
  is_websocket_mode = var.execution_mode == "async"

  api_base_segment              = try(trim(var.api_base_path, "/"), "")
  api_base_segment_with_version = "/${join("/", compact([local.api_base_segment, var.api_version]))}"
  default_endpoint_path         = join("/", compact([local.api_base_segment_with_version, var.agent_endpoint]))
  default_gateway_endpoint = {
    path           = local.default_endpoint_path
    method         = "POST"
    overwrite_path = "/api/v1/chat"
  }
  multipart_endpoint_path = join("/", compact([local.api_base_segment_with_version, "${var.agent_endpoint}-multipart"]))
  multipart_gateway_endpoint = {
    path           = local.multipart_endpoint_path
    method         = "POST"
    overwrite_path = "/api/v1/chat-multipart"
  }
  default_gateway_map = merge(
    {
      "${upper(local.default_gateway_endpoint.method)} ${local.default_gateway_endpoint.path}" = local.default_gateway_endpoint
    },
    # Multipart chat is only served in DIRECT (non-queue) REST mode; skip in queue/WebSocket modes (would 404).
    (!var.queue_mode && !local.is_websocket_mode) ? {
      "${upper(local.multipart_gateway_endpoint.method)} ${local.multipart_gateway_endpoint.path}" = local.multipart_gateway_endpoint
    } : {}
  )
  # distinct(): two endpoints may share one path with different methods (duplicate map key otherwise).
  user_endpoint_paths = {
    for raw in distinct([for ep in var.gateway_endpoints : try(ep["path"], "")]) :
    raw => join("/", compact([local.api_base_segment_with_version, trim(raw, "/")]))
  }
  user_gateway_map = {
    for ep in var.gateway_endpoints :
    (
      lower(try(ep["method"], "")) == "$default"
      ? "$default"
      : "${upper(try(ep["method"], "ANY"))} ${local.user_endpoint_paths[ep.path]}"
      ) => {
      path           = local.user_endpoint_paths[ep.path]
      method         = try(ep["method"], "ANY")
      overwrite_path = try(ep["overwrite_path"], null)
    }
  }
  mcp_endpoint_path = join("/", compact([local.api_base_segment_with_version, "mcp"]))
  mcp_gateway_map = var.enable_mcp_server ? {
    "ANY ${local.mcp_endpoint_path}" = {
      path           = local.mcp_endpoint_path
      method         = "ANY"
      overwrite_path = "/mcp/"
    }
  } : {}
  gateway_endpoints_map = merge(local.default_gateway_map, local.mcp_gateway_map, local.user_gateway_map)

  # rest_async polling: the backend path is hardcoded, not derived from the external path.
  poll_gateway_endpoint = {
    path           = local.default_endpoint_path
    method         = "GET"
    overwrite_path = "/api/v1/chat"
  }

  rest_endpoints_map = merge(
    local.gateway_endpoints_map,
    var.queue_mode && var.execution_mode == "rest_async" ? {
      "GET ${local.default_endpoint_path}" = local.poll_gateway_endpoint
    } : {},
  )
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

check "sse_requires_streaming_response_store" {
  assert {
    condition = !(var.queue_mode && var.execution_mode == "rest_sync" && var.message_type == "delta") || (
      var.create_redis_cluster || var.create_valkey_cluster
    )
    error_message = "[IMPORTANT] SSE (execution_mode = \"rest_sync\" with message_type = \"delta\") needs a response store that can stream chunks. This deployment creates neither a Redis nor a Valkey cluster, so unless execution.response_store in config.yaml points at an external Redis or Valkey, the service will fail at startup. Set create_redis_cluster = true or create_valkey_cluster = true."
  }
}

module "redis" {
  source     = "yaalalabs/ak-common/aws//modules/redis"
  version    = "0.10.2"
  count      = var.create_redis_cluster == true ? 1 : 0
  prefix     = var.prefix
  vpc_cidr   = local.vpc_cidr
  vpc_id     = local.vpc_id
  subnet_ids = local.subnet_ids
}

module "valkey" {
  source     = "yaalalabs/ak-common/aws//modules/valkey"
  version    = "0.10.2"
  count      = var.create_valkey_cluster == true ? 1 : 0
  prefix     = var.prefix
  vpc_cidr   = local.vpc_cidr
  vpc_id     = local.vpc_id
  subnet_ids = local.subnet_ids
}

module "docker_image" {
  count       = 1
  source      = "yaalalabs/ak-common/aws//modules/ecr"
  version     = "0.10.2"
  prefix      = var.prefix
  source_path = var.rest_service.package_path
}

# Agent Runner Docker Image (optional - only if package_path is provided)
module "agent_runner_docker_image" {
  count       = var.queue_mode && var.agent_runner.package_path != null ? 1 : 0
  source      = "yaalalabs/ak-common/aws//modules/ecr"
  version     = "0.10.2"
  prefix      = "${var.prefix}-runner"
  source_path = var.agent_runner.package_path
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
  prefix             = var.prefix
  table_name         = "thread_store"
  ttl_attribute_name = "expiry_time"
}

module "dynamodb_cost_ledger" {
  source  = "yaalalabs/ak-common/aws//modules/dynamodb"
  version = "0.10.2"
  count   = var.create_dynamodb_cost_ledger_table == true ? 1 : 0
  attributes = [
    { name = "user_id", type = "S" },
  ]
  hash_key           = "user_id"
  ttl_enabled        = true
  ttl_attribute_name = "expiry_time"
  prefix             = var.prefix
  table_name         = "cost_ledger"
}
