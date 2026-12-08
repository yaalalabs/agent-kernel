# Who Terraform runs as: its tenant is the one the app accepts tokens of, and it owns the registrations below.
data "azuread_client_config" "current" {}

# The API: the app registration the app's access tokens are issued for. Its application (client) id is the
# audience the app checks.
resource "azuread_application" "api" {
  display_name     = "${var.prefix}-api"
  owners           = [data.azuread_client_config.current.object_id]
  sign_in_audience = "AzureADMyOrg"

  api {
    # The entra provider accepts v2.0 tokens only. A registration that leaves this unset gets v1 tokens,
    # with the issuer https://sts.windows.net/<tenant>/, and every one of them is refused.
    requested_access_token_version = 2
  }

  lifecycle {
    ignore_changes = [identifier_uris] # managed by azuread_application_identifier_uri.api
  }
}

# The URI clients ask for a token by: api://<client id>/.default.
resource "azuread_application_identifier_uri" "api" {
  application_id = azuread_application.api.id
  identifier_uri = "api://${azuread_application.api.client_id}"
}

# Entra ID issues tokens for an API only when it has a service principal in the tenant.
resource "azuread_service_principal" "api" {
  client_id = azuread_application.api.client_id
  owners    = [data.azuread_client_config.current.object_id]
}

# A client application that calls the API as itself (the client credentials flow), for the tests. A user
# signing in through an app gets a token for the API in the same shape, with the user's `oid`.
resource "azuread_application" "test_client" {
  display_name     = "${var.prefix}-test-client"
  owners           = [data.azuread_client_config.current.object_id]
  sign_in_audience = "AzureADMyOrg"
}

resource "azuread_service_principal" "test_client" {
  client_id = azuread_application.test_client.client_id
  owners    = [data.azuread_client_config.current.object_id]
}

# 30 days from creation, fixed in the state: long enough for a test run, short enough to lapse unused.
resource "time_offset" "test_client_secret" {
  offset_days = 30
}

resource "azuread_application_password" "test_client" {
  application_id = azuread_application.test_client.id
  display_name   = "tests"
  end_date       = time_offset.test_client_secret.rfc3339
}

module "containerd_agent" {
  source              = "yaalalabs/ak-containerized/azurerm"
  version             = "0.10.2"
  providers           = { azurerm = azurerm }
  prefix              = var.prefix
  resource_group_name = var.resource_group_name
  region              = var.region
  publisher_email     = var.publisher_email
  package_path        = "../dist"

  product_display_name        = "OpenAI Agents with Entra ID"
  container_port              = 8000
  container_health_check_path = "/health"

  # Edge + agent runner over Service Bus; Redis holds sessions and the replies the edge waits for.
  queue_mode           = true
  create_redis_cluster = true
  # No Cosmos DB: the Cosmos module's private DNS zone has a fixed name, so only one deployment per resource
  # group can create it, and the openai-cosmos example holds it in the resource group the weekly tests share.
  create_cosmosdb_cluster = false

  is_production = false

  # The whoami route of app.py (the edge), beside the chat route the module always creates. Routes added with
  # RESTAPI.add are served under the custom router prefix, /custom by default.
  gateway_endpoints = [
    {
      path           = "whoami"
      method         = "GET"
      overwrite_path = "/custom/whoami"
    }
  ]

  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
    # Fill in the identity block of config.yaml: the tenant, and the API's application id as the audience.
    AK_IDENTITY__PROVIDER__ENTRA__TENANT_ID = data.azuread_client_config.current.tenant_id
    AK_IDENTITY__PROVIDER__AUDIENCE         = azuread_application.api.client_id
  }
  tags = {
    "costcenter" = "agent-kernel"
  }
}
