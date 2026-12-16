output "api_base_url" {
  description = "API Base URL"
  value       = module.containerd_agent.api_base_url
}

output "agent_invoke_url" {
  description = "The chat route"
  value       = "${module.containerd_agent.api_base_url}/chat"
}

output "tenant_id" {
  description = "The Entra ID tenant the app accepts tokens of"
  value       = data.azuread_client_config.current.tenant_id
}

output "api_client_id" {
  description = "The API's application (client) id: the audience the app checks"
  value       = azuread_application.api.client_id
}

output "api_scope" {
  description = "The scope a client asks for to get a token for the API"
  value       = "api://${azuread_application.api.client_id}/.default"
}

output "test_client_id" {
  description = "The test client's application (client) id"
  value       = azuread_application.test_client.client_id
}

output "test_client_object_id" {
  description = "The object id of the test client's service principal: the oid of its tokens, and the subject the app sees"
  value       = azuread_service_principal.test_client.object_id
}

output "test_client_secret" {
  description = "The test client's secret (terraform output -raw test_client_secret)"
  value       = azuread_application_password.test_client.value
  sensitive   = true
}
