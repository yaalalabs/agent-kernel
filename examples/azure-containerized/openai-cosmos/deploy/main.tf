module "containerd_agent" {
  source              = "yaalalabs/ak-containerized/azurerm"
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

  # The module runs the edge and an agent runner over Service Bus. Cosmos DB holds the sessions; Redis
  # holds the replies the edge waits for.
  create_cosmosdb_cluster = true

  is_production = false
  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
  }
  tags = {
    "costcenter" = "agent-kernel"
  }
}
