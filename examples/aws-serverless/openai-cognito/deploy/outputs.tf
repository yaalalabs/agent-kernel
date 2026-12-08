output "agent_invoke_url" {
  description = "The URL to invoke the agent lambda function"
  value       = module.serverless_agents.agent_invoke_url
}

output "authorizer_status" {
  description = "Status of the API Gateway Authorizer"
  value       = module.serverless_agents.authorizer_status
}

output "cognito_region" {
  description = "The region of the Cognito user pool"
  value       = var.region
}

output "cognito_user_pool_id" {
  description = "The Cognito user pool the app accepts tokens of"
  value       = aws_cognito_user_pool.users.id
}

output "cognito_client_id" {
  description = "The app client users sign in through, and the audience the app checks"
  value       = aws_cognito_user_pool_client.api.id
}

output "test_username" {
  description = "The test user, in the group ops"
  value       = aws_cognito_user.test.username
}

output "test_password" {
  description = "The test user's password (terraform output -raw test_password)"
  value       = random_password.test_user.result
  sensitive   = true
}
