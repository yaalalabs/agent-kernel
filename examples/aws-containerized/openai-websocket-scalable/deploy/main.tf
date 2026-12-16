# OpenAI Agents in ECS over a WebSocket API with queue-based (scalable) processing — see ../README.md.
module "containerized_agents" {
  source  = "open-agent-kernel/ak-containerized/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }

  prefix               = var.prefix
  container_type       = "ecs"
  region               = var.region
  vpc_id               = var.vpc_id
  private_subnet_ids   = var.private_subnet_ids
  product_display_name = "OpenAI Agents - WebSocket (Scalable)"

  create_dynamodb_memory_table = true

  # Secret resolution: grants ssm:GetParameter on /ak/<prefix>/* and injects AK_SECRET__PREFIX, so the app
  # resolves OPENAI_API_KEY from /ak/<prefix>/<key lowercased> (config.yaml `secret:` block)
  ssm_enabled = true

  # REST/IO service: authenticates $connect, enqueues chat, and pushes replies back over the connection (AWSWebsocketAPI).
  rest_service = {
    package_path = "../dist-rest-service"
    command      = ["python", "app_rest_service.py"]
    environment_variables = {
      DEMO_AUTH_TOKEN = var.demo_auth_token
    }
  }

  # Queue mode + WebSocket
  queue_mode     = true
  execution_mode = "websocket" # see ../../openai-stream-queue-mode for the websocket_streaming (token-by-token) variant
  ws_chat_route  = "chat"

  # Custom route beyond chat — registered via @AWSWebsocketAPI.register("echo"), answered directly (no queue).
  ws_routes = [{ route = "echo" }]

  queue_config = {
    input_queue_visibility_timeout        = 120 # should be >= agent processing time
    input_queue_message_retention_seconds = 1800
    input_queue_max_receive_count         = 4
    input_queue_create_dlq                = true

    output_queue_visibility_timeout        = 60
    output_queue_message_retention_seconds = 1800
    output_queue_max_receive_count         = 4
    output_queue_create_dlq                = true
  }

  # Agent Runner: separate ECS service that polls the Input Queue, runs the agent, sends results to the Output Queue.
  agent_runner = {
    cpu           = 1024
    memory        = 2048
    desired_count = 1
    package_path  = "../dist-agent-runner"
    command       = ["python", "app_agent_runner.py"]
  }

  # Agent Runner auto scaling: scale on SQS backlog per task (BacklogPerTask metric).
  scaling_config = {
    enabled            = true
    min_count          = 1
    max_count          = 10
    backlog_target     = 10
    scale_in_cooldown  = 120
    scale_out_cooldown = 30
  }

  enable_api_gateway_logs = false

  tags = {
    Example    = "openai-websocket-scalable"
    Deployment = var.prefix
  }
}
