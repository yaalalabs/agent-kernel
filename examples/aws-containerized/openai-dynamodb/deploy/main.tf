# Containered module configuration for deploying OpenAI Agent in ECS
module "containered_agents" {
  source  = "yaalalabs/ak-containerized/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }
  # Basic ECS configuration
  prefix                       = var.prefix
  container_type               = "ecs"
  region                       = var.region
  vpc_id                       = var.vpc_id
  create_dynamodb_memory_table = true
  private_subnet_ids           = var.private_subnet_ids
  product_display_name         = "OpenAI Agents"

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
    alb_security_group_id         = var.alb_security_group_id
    ecs_service_security_group_id = var.ecs_service_security_group_id
    package_path                  = "../dist-rest-service"
    command                       = ["python", "app_rest_service.py"]
    container_port                = 8000
    image_uri                     = var.ecr_image_uri
  }

  # Agent runner service: takes each request off the input queue and runs the agent
  agent_runner = {
    security_group_id = var.agent_runner_security_group_id
    cpu               = 512
    memory            = 1024
    # The image deploy.sh pushed; for the agent runner, package_path would win over image_uri, so it is not set
    image_uri = var.agent_runner_ecr_image_uri
    command   = ["python", "app_agent_runner.py"]
  }
}