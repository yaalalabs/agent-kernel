module "serverless_agents" {
  source  = "open-agent-kernel/ak-serverless/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }
  # Basic configuration
  prefix               = var.prefix
  product_display_name = "AK OpenAI WebSocket Streaming Serverless Example"
  region               = var.region
  is_production        = var.is_production

  # async + delta delivers each token chunk directly via WebSocket
  queue_mode     = true
  execution_mode = "async"
  message_type   = "delta"

  # Memory DB Config
  create_redis_cluster = true

  # WS Custom Routes Configuration
  ws_routes = [
    { route = "app" },
    { route = "app_info" }
  ]

  # Secret resolution: grants ssm:GetParameter on /ak/<prefix>/* and injects AK_SECRET__PREFIX, so the app
  # resolves OPENAI_API_KEY from /ak/<prefix>/<key lowercased> (config.yaml `secret:` block)
  ssm_enabled = true

  # Request handler configuration
  request_handler = {
    function_name        = "rqh-func"
    function_description = "Agent Kernel OpenAI WebSocket Streaming Sample Lambda"
    handler_path         = "lambda_request_handler.handler"
    package_type         = "LocalZip"
    package_path         = "../dist_request_handler.zip"
    memory_size          = 256
    timeout              = 45
  }

  # Agent runner configuration
  agent_runner = {
    function_name        = "ar-func"
    function_description = "Agent runner for processing OpenAI streaming requests"
    timeout              = 45
    memory_size          = 512
    handler_path         = "lambda_agent_runner.handler"
    package_path         = "../dist_agent_runner"
    package_type         = "Image"
  }

  # Response handler configuration
  response_handler = {
    function_name        = "res-func"
    function_description = "Response handler for broadcasting stream chunks via WebSocket"
    timeout              = 45
    memory_size          = 256
    handler_path         = "lambda_response_handler.handler"
    package_type         = "LocalZip"
    package_path         = "../dist_response_handler.zip"
  }

  # WebSocket connection handler configuration
  ws_connection_handler = {
    function_name        = "ws-con-func"
    function_description = "WebSocket connection handler for $connect and $disconnect routes"
    timeout              = 45
    memory_size          = 256
    handler_path         = "lambda_ws_connection_handler.handler"
    package_path         = "../dist_ws_connection_handler.zip"
    environment_variables = {
      # The credential of the static identity provider in config.yaml, validated on $connect.
      "DEMO_AUTH_TOKEN" = var.demo_auth_token
    }
  }

  # Queue configuration for streaming pipeline
  queue_config = {
    # Input queue — visibility timeout must exceed the agent runner timeout
    input_queue_visibility_timeout        = 60
    input_queue_max_receive_count         = 3
    input_queue_create_dlq                = false
    input_queue_message_retention_seconds = 300

    # Output queue — each chunk is an independent message
    output_queue_visibility_timeout        = 60
    output_queue_max_receive_count         = 3
    output_queue_create_dlq                = false
    output_queue_message_retention_seconds = 300

    # Processing settings
    batch_size                         = 10
    maximum_batching_window_in_seconds = 0
  }
}
