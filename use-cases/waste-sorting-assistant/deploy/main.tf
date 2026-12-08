locals {
  lambda_function_name = "waste-sorting-assistant"
}

# Every request goes through SQS: the request handler Lambda queues it, the agent runner Lambda runs the
# agent, and the response handler Lambda stores the reply for the request handler to return.
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }

  prefix                       = var.prefix
  product_display_name         = "Waste Sorting Assistant"
  region                       = var.region
  queue_mode                   = true
  execution_mode               = "rest_sync"
  create_dynamodb_memory_table = true

  # A DynamoDB table for the replies; Terraform injects its name
  create_dynamodb_response_store = true

  request_handler = {
    function_name        = local.lambda_function_name
    function_description = "Agent Kernel OpenAI waste sorting assistant - request ingress"
    handler_path         = "lambda_request_handler.handler"
    package_type         = "Image"
    package_path         = "../dist_request_handler"
    timeout              = 45
    memory_size          = 256
  }

  agent_runner = {
    function_name        = "${local.lambda_function_name}-runner"
    function_description = "Agent Kernel OpenAI waste sorting assistant - agent execution"
    handler_path         = "lambda_agent_runner.handler"
    package_type         = "Image"
    package_path         = "../dist_agent_runner"
    timeout              = 60
    memory_size          = 512

    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  response_handler = {
    function_name        = "${local.lambda_function_name}-response"
    function_description = "Agent Kernel OpenAI waste sorting assistant - response storage"
    handler_path         = "lambda_response_handler.handler"
    package_type         = "Image"
    package_path         = "../dist_response_handler"
    memory_size          = 256
  }

  queue_config = {
    # Longer than the agent runner's timeout, so a request is not delivered twice while it still runs
    input_queue_visibility_timeout  = 120
    output_queue_visibility_timeout = 120
  }
}
