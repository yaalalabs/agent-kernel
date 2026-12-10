data "azurerm_resource_group" "rg" {
  name = var.resource_group_name
}

data "azurerm_client_config" "current" {}

# Use existing VNet if provided
data "azurerm_virtual_network" "existing" {
  count               = var.vnet_id != null ? 1 : 0
  name                = var.vnet_name
  resource_group_name = var.vnet_resource_group_name
}

data "azurerm_subnet" "private" {
  count                = var.vnet_id != null ? 1 : 0
  name                 = var.private_subnet_ids[0]
  virtual_network_name = data.azurerm_virtual_network.existing[0].name
  resource_group_name  = var.vnet_resource_group_name
}

data "azurerm_subnet" "function_subnet" {
  count                = var.vnet_id != null ? 1 : 0
  name                 = var.private_subnet_ids[1]
  virtual_network_name = data.azurerm_virtual_network.existing[0].name
  resource_group_name  = var.vnet_resource_group_name
}

locals {
  # VNet configuration
  vnet_name            = var.vnet_id != null ? data.azurerm_virtual_network.existing[0].name : module.vnet[0].vnet_name
  subnet_name          = var.vnet_id != null ? data.azurerm_subnet.private[0].name : module.vnet[0].private_subnet_name
  function_subnet_name = var.vnet_id != null ? data.azurerm_subnet.function_subnet[0].name : module.vnet[0].function_subnet_name
  vnet_id              = var.vnet_id != null ? data.azurerm_virtual_network.existing[0].id : module.vnet[0].vnet_id
  vnet_cidr            = var.vnet_id != null ? data.azurerm_virtual_network.existing[0].address_space[0] : var.vnet_cidr
  subnet_ids           = var.vnet_id != null ? data.azurerm_subnet.private[0].id : module.vnet[0].private_subnet_ids[0]
  function_subnet_id   = var.vnet_id != null ? data.azurerm_subnet.function_subnet[0].id : module.vnet[0].private_subnet_ids[1]

  # Redis configuration
  redis_url      = module.redis.url
  redis_password = module.redis.primary_key
  full_redis_url = module.redis.full_redis_url

  # CosmosDB configuration
  cosmosdb_table_name        = var.create_cosmosdb_cluster == true ? module.cosmos[0].table_name : null
  cosmosdb_table_endpoint    = var.create_cosmosdb_cluster == true ? module.cosmos[0].table_endpoint : null
  cosmosdb_primary_key       = var.create_cosmosdb_cluster == true ? module.cosmos[0].primary_key : null
  cosmosdb_connection_string = var.create_cosmosdb_cluster == true ? module.cosmos[0].full_connection_string : null

  # API configuration
  api_base_segment = try(trim(var.api_base_path, "/"), "")
}

# VNet Module (creates new VNet if not provided)
module "vnet" {
  count                = var.vnet_id == null ? 1 : 0
  source               = "yaalalabs/ak-common/azurerm//modules/vnet"
  version              = "0.10.2"
  resource_group_name  = var.vnet_resource_group_name == null ? var.resource_group_name : var.vnet_resource_group_name
  location             = var.region
  prefix               = var.prefix
  private_subnet_cidrs = var.private_subnet_cidrs
  public_subnet_cidrs  = var.public_subnet_cidrs
  vnet_cidr            = var.vnet_cidr
  tags                 = var.tags
}

# Redis: the response store the edge waits on, and the session store when config.yaml selects redis
module "redis" {
  source                   = "yaalalabs/ak-common/azurerm//modules/redis"
  region                         = var.region
  version                  = "0.10.2"
  prefix                   = var.prefix
  subnet_name              = local.subnet_name
  function_subnet          = local.function_subnet_name
  vnet_resource_group_name = var.vnet_resource_group_name
  resource_group_name      = var.resource_group_name
  tags                     = var.tags
  vnet_name                = local.vnet_name
  is_production            = var.is_production
  create_NSG               = false
  depends_on               = [module.vnet]
}

# Optional (count) before direct mode was removed (#959): move existing deployments' instance [0] here
# instead of destroying it and recreating the same names, which collide.
moved {
  from = module.redis[0]
  to   = module.redis
}

# CosmosDB Module
module "cosmos" {
  count                          = var.create_cosmosdb_cluster == true ? 1 : 0
  source                         = "yaalalabs/ak-common/azurerm//modules/cosmos"
  region                         = var.region
  version                        = "0.10.2"
  prefix                         = var.prefix
  tags                           = var.tags
  vnet_name                      = local.vnet_name
  subnet_id                      = local.subnet_ids
  function_subnet_name           = local.function_subnet_name
  table_name                     = "session_store"
  resource_group_name            = var.resource_group_name
  consistency_level              = var.cosmosdb_consistency_level
  public_network_access_enabled  = var.cosmosdb_public_network_access_enabled
  point_in_time_recovery_enabled = var.cosmosdb_point_in_time_recovery_enabled
  server_side_encryption_enabled = var.cosmosdb_server_side_encryption_enabled
  key_vault_key_id               = var.cosmosdb_key_vault_key_id
  create_NSG                     = false
  depends_on                     = [module.vnet]
}

# Docker Image Module (ACR)
module "docker_image" {
  source              = "yaalalabs/ak-common/azurerm//modules/acr"
  version             = "0.10.2"
  enabled             = true
  prefix              = var.prefix
  source_path         = var.package_path
  resource_group_name = var.resource_group_name
  region              = var.region
}
