output "agent_invoke_url" {
  description = "The chat route on API Gateway. The gateway replaces the caller's Authorization header, so call service_url instead"
  value       = module.containerized_agents.agent_invoke_url
}

output "service_url" {
  description = "The edge's Cloud Run URL, which clients call with their Firebase id token"
  value       = module.containerized_agents.service_url
}

output "firebase_project_id" {
  description = "The project whose Firebase users the app accepts"
  value       = var.project_id
}

output "firebase_api_key" {
  description = "The project's web API key, for the Identity Toolkit sign-up and sign-in endpoints (terraform output -raw firebase_api_key)"
  value       = google_identity_platform_config.auth.client[0].api_key
  sensitive   = true
}
