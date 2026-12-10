output "request_handler_lambda_function_name" {
  value = local.request_handler_lambda_function_name
}

output "request_handler_lambda_function_arn" {
  value = local.request_handler_enabled ? module.request_handler[0].lambda_function_arn : null
}

output "request_handler_lambda_function_invoke_arn" {
  value = local.request_handler_lambda_invoke_arn
}

output "request_handler_lambda_role_arn" {
  description = "ARN of the request-handler Lambda execution role"
  value       = local.request_handler_enabled ? module.request_handler[0].lambda_role_arn : null
}

output "request_handler_lambda_role_name" {
  description = "Name of the request-handler Lambda execution role"
  value       = local.request_handler_enabled ? module.request_handler[0].lambda_role_name : null
}

output "authorizer_status" {
  description = "Status message indicating whether the authorizer Lambda will be created"
  # var.authorizer can carry secret env vars, which taints this fixed message as sensitive
  value = nonsensitive(local.authorizer_status_message)
}

output "agent_invoke_url" {
  description = "Invoke URL for the agent chat endpoint"
  value       = try(module.api_gateway[0].agent_invoke_url, null)
}

output "vpc_id" {
  description = "VPC ID used for the deployment"
  value       = local.vpc_id
}

output "private_subnet_ids" {
  description = "Private subnet IDs used for the deployment"
  value       = local.subnet_ids
}

output "request_handler_security_group_id" {
  description = "Security group ID used for the request handler Lambda (also used by the authorizer and WebSocket connection handler Lambdas)"
  value       = local.request_handler_security_group_id
}

output "agent_runner_security_group_id" {
  description = "Security group ID used for the agent runner Lambda (created or provided)"
  value       = local.agent_runner_security_group_id
}

output "response_handler_security_group_id" {
  description = "Security group ID used for the response handler Lambda (created or provided)"
  value       = local.response_handler_security_group_id
}

output "api_gateway_id" {
  description = "API Gateway REST API ID"
  value       = try(module.api_gateway[0].api_gateway_rest_api_id, null)
}

output "api_gateway_stage_name" {
  description = "API Gateway stage name"
  value       = try(module.api_gateway[0].api_gateway_stage_name, null)
}

output "api_gateway_execution_arn" {
  description = "Execution ARN of the API Gateway REST API"
  value       = try(module.api_gateway[0].api_gateway_execution_arn, null)
}

output "api_gateway_cloudwatch_log_group_arn" {
  description = "ARN of the CloudWatch log group for API Gateway"
  value       = try(module.api_gateway[0].api_gateway_cloudwatch_log_group_arn, null)
}

output "api_gateway_cloudwatch_log_group_name" {
  description = "Name of the CloudWatch log group for API Gateway"
  value       = try(module.api_gateway[0].api_gateway_cloudwatch_log_group_name, null)
}

# Response Handler outputs
output "response_handler_lambda_function_arn" {
  description = "ARN of the response handler Lambda function"
  value       = module.response_handler.response_handler_lambda_function_arn
}

output "response_handler_lambda_function_name" {
  description = "Name of the response handler Lambda function"
  value       = module.response_handler.response_handler_lambda_function_name
}

output "response_handler_lambda_function_invoke_arn" {
  description = "Invoke ARN of the response handler Lambda function"
  value       = module.response_handler.response_handler_lambda_function_invoke_arn
}

output "response_handler_lambda_role_arn" {
  description = "ARN of the response handler Lambda execution role"
  value       = module.response_handler.response_handler_lambda_role_arn
}

output "response_handler_lambda_role_name" {
  description = "Name of the response handler Lambda execution role"
  value       = module.response_handler.response_handler_lambda_role_name
}

# Agent Runner outputs
output "agent_runner_lambda_function_arn" {
  description = "ARN of the agent runner Lambda function"
  value       = module.agent_runner.agent_runner_lambda_function_arn
}

output "agent_runner_lambda_function_name" {
  description = "Name of the agent runner Lambda function"
  value       = module.agent_runner.agent_runner_lambda_function_name
}

output "agent_runner_lambda_function_invoke_arn" {
  description = "Invoke ARN of the agent runner Lambda function"
  value       = module.agent_runner.agent_runner_lambda_function_invoke_arn
}

output "agent_runner_lambda_role_arn" {
  description = "ARN of the agent runner Lambda execution role"
  value       = module.agent_runner.agent_runner_lambda_role_arn
}

output "agent_runner_lambda_role_name" {
  description = "Name of the agent runner Lambda execution role"
  value       = module.agent_runner.agent_runner_lambda_role_name
}

# SQS Queues outputs
output "input_queue_arn" {
  description = "ARN of the input SQS queue"
  value       = local.input_queue_arn
}

output "input_queue_url" {
  description = "URL of the input SQS queue"
  value       = local.input_queue_url
}

output "input_queue_name" {
  description = "Name of the input SQS queue"
  value       = module.queues.input_queue_name
}

output "input_dlq_arn" {
  description = "ARN of the input SQS dead-letter queue"
  value       = module.queues.input_dlq_arn
}

output "input_dlq_url" {
  description = "URL of the input SQS dead-letter queue"
  value       = module.queues.input_dlq_url
}

output "output_queue_arn" {
  description = "ARN of the output SQS queue"
  value       = local.output_queue_arn
}

output "output_queue_url" {
  description = "URL of the output SQS queue"
  value       = local.output_queue_url
}

output "output_queue_name" {
  description = "Name of the output SQS queue"
  value       = module.queues.output_queue_name
}

output "output_dlq_arn" {
  description = "ARN of the output SQS dead-letter queue"
  value       = module.queues.output_dlq_arn
}

output "output_dlq_url" {
  description = "URL of the output SQS dead-letter queue"
  value       = module.queues.output_dlq_url
}

# WebSocket API Gateway outputs (conditional based on execution_mode == "async")
output "websocket_api_endpoint_url" {
  description = "WebSocket API endpoint URL"
  value       = try(module.websocket_api_gateway[0].websocket_api_endpoint_url, null)
}

output "websocket_api_id" {
  description = "WebSocket API ID"
  value       = try(module.websocket_api_gateway[0].websocket_api_id, null)
}

output "websocket_api_execution_arn" {
  description = "WebSocket API execution ARN"
  value       = try(module.websocket_api_gateway[0].websocket_api_execution_arn, null)
}

output "websocket_api_stage_name" {
  description = "WebSocket API stage name"
  value       = try(module.websocket_api_gateway[0].websocket_api_stage_name, null)
}

output "websocket_api_stage_arn" {
  description = "WebSocket API stage ARN"
  value       = try(module.websocket_api_gateway[0].websocket_api_stage_arn, null)
}

output "websocket_connection_table_name" {
  description = "DynamoDB table name for WebSocket connection mapping"
  value       = local.websocket_connection_table_name
}

output "websocket_connection_table_arn" {
  description = "DynamoDB table ARN for WebSocket connection mapping"
  value       = local.websocket_connection_table_arn
}

output "websocket_cloudwatch_log_group_arn" {
  description = "ARN of the CloudWatch log group for WebSocket API"
  value       = try(module.websocket_api_gateway[0].websocket_cloudwatch_log_group_arn, null)
}

output "websocket_cloudwatch_log_group_name" {
  description = "Name of the CloudWatch log group for WebSocket API"
  value       = try(module.websocket_api_gateway[0].websocket_cloudwatch_log_group_name, null)
}

# WebSocket Connection Handler outputs (conditional based on execution_mode == "async")
output "ws_connection_handler_lambda_function_arn" {
  description = "ARN of the WebSocket connection handler Lambda function"
  value       = try(module.ws_connection_handler[0].ws_connection_handler_lambda_function_arn, null)
}

output "ws_connection_handler_lambda_function_name" {
  description = "Name of the WebSocket connection handler Lambda function"
  value       = try(module.ws_connection_handler[0].ws_connection_handler_lambda_function_name, null)
}

output "ws_connection_handler_lambda_function_invoke_arn" {
  description = "Invoke ARN of the WebSocket connection handler Lambda function"
  value       = try(module.ws_connection_handler[0].ws_connection_handler_lambda_function_invoke_arn, null)
}

output "ws_connection_handler_lambda_role_arn" {
  description = "ARN of the WebSocket connection handler Lambda execution role"
  value       = try(module.ws_connection_handler[0].ws_connection_handler_lambda_role_arn, null)
}

output "ws_connection_handler_lambda_role_name" {
  description = "Name of the WebSocket connection handler Lambda execution role"
  value       = try(module.ws_connection_handler[0].ws_connection_handler_lambda_role_name, null)
}

# Scheduling outputs (null unless the matching flag is set)

output "schedule_group_name" {
  description = "EventBridge Scheduler schedule-group name the scheduled tasks register their schedules in"
  value       = local.schedule_group_name
}

output "schedule_group_arn" {
  description = "EventBridge Scheduler schedule-group ARN"
  value       = local.schedule_group_arn
}

output "scheduler_execution_role_arn" {
  description = "ARN of the role EventBridge Scheduler assumes to deliver scheduled triggers to the Input Queue"
  value       = local.scheduler_execution_role_arn
}

output "schedule_table_name" {
  description = "DynamoDB schedule store table name"
  value       = local.dynamodb_schedule_table_name
}

output "schedule_table_arn" {
  description = "DynamoDB schedule store table ARN"
  value       = local.dynamodb_schedule_table_arn
}
