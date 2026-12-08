# Lambda module configuration for deploying OpenAI Agent Lambda function
#
# Every request goes through SQS: the request handler Lambda queues it, the agent runner Lambda runs
# the agent, and the response handler Lambda stores the reply for the request handler to return.
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }
  # Basic lambda configuration
  prefix                = var.prefix
  product_display_name  = "Agent Kernel OpenAI with Valkey"
  create_valkey_cluster = true # Creates an ElastiCache for Valkey cluster and injects AK_SESSION__VALKEY__URL. Set to false to reuse an existing Valkey host configured in config.yaml instead.
  vpc_id                = var.vpc_id
  private_subnet_ids    = var.private_subnet_ids
  region                = var.region

  # Queue mode: creates the SQS input and output queues and the agent runner and response handler Lambdas
  queue_mode     = true
  execution_mode = "rest_sync"

  # The response store reuses the Valkey cluster created above; Terraform injects its URL
  create_valkey_response_store = true

  # Secret resolution: grants ssm:GetParameter on /ak/<prefix>/* and injects AK_SECRET__PREFIX, so the app
  # resolves OPENAI_API_KEY from /ak/<prefix>/<key lowercased> (config.yaml `secret:` block)
  ssm_enabled = true

  # Request handler: accepts the HTTP request and queues it
  request_handler = {
    function_name        = "oai-valkey"
    function_description = "Agent Kernel OpenAI with Valkey - request ingress"
    handler_path         = "lambda_request_handler.handler"
    package_path         = "../dist_request_handler"
    package_type         = "Image"
    memory_size          = 256
    timeout              = 45
    security_group_id    = var.request_handler_security_group_id
  }

  # Agent runner: runs the agent for each queued request
  agent_runner = {
    function_name        = "oai-valkey-runner"
    function_description = "Agent Kernel OpenAI with Valkey - agent execution"
    handler_path         = "lambda_agent_runner.handler"
    package_path         = "../dist_agent_runner"
    package_type         = "Image"
    memory_size          = 512
    timeout              = 60
    security_group_id    = var.agent_runner_security_group_id
  }

  # Response handler: stores each reply where the request handler waits for it
  response_handler = {
    function_name        = "oai-valkey-response"
    function_description = "Agent Kernel OpenAI with Valkey - response storage"
    handler_path         = "lambda_response_handler.handler"
    package_path         = "../dist_response_handler"
    package_type         = "Image"
    memory_size          = 256
    security_group_id    = var.response_handler_security_group_id
  }

  queue_config = {
    # Longer than the agent runner's timeout, so a request is not delivered twice while it still runs
    input_queue_visibility_timeout  = 120
    output_queue_visibility_timeout = 120
  }
}
