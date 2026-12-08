# Containerized module configuration for deploying CrewAI Agent with Authentication in ECS
# This example exposes the following endpoints via API Gateway
# /api/v1/chat - Agent execution
# /api/v1/app - Custom endpoint created via a direct route addition
# /api/v1/app_info - Custom endpoint created by a custom handler
module "containered_agents" {
  source  = "yaalalabs/ak-containerized/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }
  # Basic ECS configuration
  prefix               = var.prefix
  container_type       = "ecs"
  region               = var.region
  vpc_id               = "vpc-09033229d67314c1c"
  private_subnet_ids   = ["subnet-00e888e445f16d1b1", "subnet-0ab5240262cd77119"]
  product_display_name = "AK CrewAI Auth Containerized Example"
  gateway_endpoints = [
    {
      path           = "app",
      method         = "GET",
      overwrite_path = "/custom/version" # The default `/custom` prefix should be added for routes added via direct custom route capability
    },
    {
      path           = "app_info",
      method         = "GET",
      overwrite_path = "/whoami"
    }
  ]

  # Queue mode: an SQS input and output queue, a DynamoDB response store, and an agent runner service
  # beside the rest service. Every request goes through the queue to the agent runner.
  queue_mode     = true
  execution_mode = "rest_sync"

  queue_config = {
    # Longer than an agent run, so a request is not delivered twice while it still runs
    input_queue_visibility_timeout = 120
  }

  # Secret resolution: grants ssm:GetParameter on /ak/<prefix>/* and injects AK_SECRET__PREFIX, so the app
  # resolves OPENAI_API_KEY from /ak/<prefix>/<key lowercased> (config.yaml `secret:` block)
  ssm_enabled = true

  rest_service = {
    package_path   = "../dist-rest-service"
    command        = ["python", "app_rest_service.py"]
    container_port = 8000
    # Environment variables passed to container
    environment_variables = {
      # The credential of the static identity provider in config.yaml (identity.provider.static.principals).
      DEMO_AUTH_TOKEN = var.demo_auth_token
    }
  }

  # Agent runner service: takes each request off the input queue and runs the agent
  agent_runner = {
    cpu          = 1024
    memory       = 2048
    package_path = "../dist-agent-runner"
    command      = ["python", "app_agent_runner.py"]
    environment_variables = {
      CREWAI_STORAGE_DIR = "/tmp/crewai",
      EMBEDCHAIN_DB_PATH = "/tmp/crewai/embedchain.db",
      HOME               = "/tmp"
    }
  }
}
