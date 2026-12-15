module "containerd_agent" {
  source              = "open-agent-kernel/ak-containerized/azurerm"
  version             = "0.10.2"
  providers           = { azurerm = azurerm }
  prefix              = var.prefix
  resource_group_name = var.resource_group_name
  region              = var.region
  publisher_email     = var.publisher_email
  package_path        = "../dist"

  product_display_name        = "OpenAI Agents"
  container_port              = 8000
  container_health_check_path = "/health"

  is_production           = false
  create_redis_cluster    = false
  create_cosmosdb_cluster = true
  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
  }
  tags = {
    "costcenter" = "agent-kernel"
  }
}
