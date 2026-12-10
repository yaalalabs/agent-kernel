# Resolve network — use provided or create new

resource "random_id" "deployment" {
  byte_length = 4
}

resource "random_id" "connector" {
  byte_length = 2
}

locals {
  network_id        = var.network_id != null ? var.network_id : module.vpc[0].network_id
  network_name      = var.network_id != null ? null : module.vpc[0].network_name
  private_subnet_id = var.network_id != null ? var.private_subnet_id : module.vpc[0].private_subnet_id
  redis_url         = module.redis.full_redis_url
  firestore_db_name = var.create_firestore_database ? module.firestore[0].database_name : null

  # Session and thread connection settings, injected into every tier that runs agents (the
  # service and the agent runner). Terraform injects only coordinates: the app's
  # config.yaml declares session.type, except that the Firestore database implies it.
  session_env = merge(
    local.redis_url != null ? {
      AK_SESSION__REDIS__URL = local.redis_url
    } : {},
    local.firestore_db_name != null ? {
      AK_SESSION__TYPE                       = "firestore"
      AK_SESSION__FIRESTORE__COLLECTION_NAME = module.firestore[0].collection_name
      AK_SESSION__FIRESTORE__PROJECT_ID      = var.project_id
      AK_SESSION__FIRESTORE__DATABASE_ID     = module.firestore[0].database_name
    } : {},
    # Collection name is literal, not module.firestore[0].collection_name — that
    # output is the session collection; threads need their own.
    (local.firestore_db_name != null && var.create_firestore_thread_collection) ? {
      AK_THREAD__FIRESTORE__COLLECTION_NAME = "ak-agent-threads"
      AK_THREAD__FIRESTORE__PROJECT_ID      = var.project_id
      AK_THREAD__FIRESTORE__DATABASE_ID     = module.firestore[0].database_name
    } : {},
  )

  # Unique deployment identifier (8 hex chars)
  deployment_id = random_id.deployment.hex

  # Compute unique connector CIDR to avoid conflicts across deployments
  # Use last byte of deployment_id hash to generate unique /28 subnet in 10.8.0.0/16 range
  # This gives us 256 possible /28 subnets (10.8.0.0/28, 10.8.0.16/28, ..., 10.8.255.240/28)
  connector_cidr_computed = var.connector_cidr != null ? var.connector_cidr : "10.8.${floor(random_id.deployment.dec / 16777216) % 256}.${(floor(random_id.deployment.dec / 65536) % 16) * 16}/28"

  # Naming prefix
  service_name = "${var.prefix}-svc"

  # GCP service account IDs must be 6-30 chars.
  # Truncate the prefix to 26 chars max, then append "-fn" (= 29 chars total).
  sa_id     = "${substr(var.prefix, 0, min(length(var.prefix), 26))}-fn"

  # VPC Access Connector name must match ^[a-z][-a-z0-9]{0,23}[a-z0-9]$ (max 25 chars).
  # Must start with letter, end with alphanumeric, contain only lowercase letters, numbers, hyphens
  # Strategy: use a fixed letter + deployment_id + letter suffix
  # Format: a<7hex>-<8hex>-c = 1+7+1+8+1+1 = 19 chars (safe)
  connector_name = "a${substr(local.deployment_id, 0, 7)}-${local.deployment_id}-c"

  # Firewall name with unique deployment ID
  firewall_name = "${substr(var.prefix, 0, min(length(var.prefix), 45))}-${local.deployment_id}-fw"

  # API Gateway names with unique deployment ID (max 49 chars for gateway, 63 for API)
  # Gateway regex: ^[a-z0-9]([a-z0-9-]{0,47}[a-z0-9])?$ = max 49 chars
  # Reserve 13 chars for suffix: -<8hex>-gw = 13 chars, leaving 36 for prefix
  api_id      = "${substr(var.prefix, 0, min(length(var.prefix), 50))}-${local.deployment_id}-api"
  gateway_id  = "${substr(var.prefix, 0, min(length(var.prefix), 36))}-${local.deployment_id}-gw"

  # Build the endpoint map for API Gateway
  api_base_segment              = trim(var.api_base_path, "/")
  api_base_segment_with_version = "/${join("/", compact([local.api_base_segment, var.api_version]))}"

  default_endpoint_path = join("/", compact([local.api_base_segment_with_version, var.agent_endpoint]))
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

  # rest_async polling: GET on the chat path reads a stored reply.
  poll_gateway_endpoint = {
    path           = local.default_endpoint_path
    method         = "GET"
    overwrite_path = "/api/v1/chat"
  }

  # The multipart route is served in every mode (the edge saves uploads and queues only their ids,
  # #871); rest_async adds the poll route.
  default_gateway_map = merge(
    {
      "${upper(local.default_gateway_endpoint.method)} ${local.default_gateway_endpoint.path}"     = local.default_gateway_endpoint
      "${upper(local.multipart_gateway_endpoint.method)} ${local.multipart_gateway_endpoint.path}" = local.multipart_gateway_endpoint
    },
    var.execution_mode == "rest_async" ? {
      "GET ${local.poll_gateway_endpoint.path}" = local.poll_gateway_endpoint
    } : {},
  )

  user_gateway_map = {
    for ep in var.gateway_endpoints :
    "${upper(ep.method)} ${join("/", compact([local.api_base_segment_with_version, trim(ep.path, "/")]))}" => {
      path           = join("/", compact([local.api_base_segment_with_version, trim(ep.path, "/")]))
      method         = ep.method
      overwrite_path = ep.overwrite_path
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

  # Authorizer
  create_authorizer = var.authorizer != null
  authorizer_status_message = local.create_authorizer ? (
    "JWT Authorizer configured (issuer: ${var.authorizer.issuer})"
  ) : "No authorizer configured — endpoints are publicly accessible"
}

# VPC — only create if no network_id provided
module "vpc" {
  source = "yaalalabs/ak-common/google//modules/vpc"
  count = var.network_id == null ? 1 : 0

  project_id          = var.project_id
  region              = var.region
  prefix              = var.prefix
  public_subnet_cidr  = var.public_subnet_cidr
  private_subnet_cidr = var.private_subnet_cidr
}

# Docker image — build and push to Artifact Registry, then deploy to Cloud Run
module "docker_image" {
  source = "yaalalabs/ak-common/google//modules/artifact-registry"

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
  source_path   = var.package_path
}

resource "time_sleep" "wait_for_network" {
  count = var.network_id == null ? 1 : 0

  depends_on = [module.vpc]

  create_duration = "60s"
}

# Redis: the response store the edge and the agent runner exchange replies through, and the session
# store when config.yaml selects redis
module "redis" {
  source = "yaalalabs/ak-common/google//modules/memorystore"

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
  network_id    = local.network_id
  depends_on = [
    time_sleep.wait_for_network
  ]
}

# Optional (count) before direct mode was removed (#959): move existing deployments' instance [0] here
# instead of destroying it and recreating the same names, which collide.
moved {
  from = module.redis[0]
  to   = module.redis
}

# Firestore — optional session storage (GCP equivalent of DynamoDB)
module "firestore" {
  source = "yaalalabs/ak-common/google//modules/firestore"
  count = var.create_firestore_database ? 1 : 0

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix

  depends_on = [
    time_sleep.wait_for_network
  ]
}
