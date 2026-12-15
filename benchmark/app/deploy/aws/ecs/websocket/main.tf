data "aws_caller_identity" "current" {}

locals {
  # Every value set explicitly, so a change of AK's defaults doesn't change the benchmark silently (design DD9).
  # outputs.tf reads the same locals, so deployment.json and the deployed values can't drift.
  rest_service = { cpu = 256, memory = 512, desired_count = 1 }
  runner       = { cpu = 512, memory = 1024, desired_count = 1 }
  # scale_in_cooldown 60, not AK's 120: a 10 -> 1 scale-in then fits the 30 min max cool-down (design DD9)
  scaling     = { enabled = true, min_count = 1, max_count = 10, backlog_target = 10, scale_in_cooldown = 60, scale_out_cooldown = 30 }
  batch_size  = 10 # variables.tf checks the mock delay against this and the input visibility timeout
  visibility  = { input = 360, output = 300 }
  retention_s = 300
  # Only the agent runner imports agent.py, which picks the mock or the real agent from the delay variables; the rest
  # service gets the delay variables unused.
  mock = var.mock_max_delay_s != null
  env = merge(
    { AK_EXECUTION__QUEUES__TYPE = "sqs", AK_SECRET__PROVIDER__TYPE = "aws_ssm" },
    local.mock ? {
      AK_BENCH_MOCK_AGENT_MIN_DELAY_S = var.mock_min_delay_s
      AK_BENCH_MOCK_AGENT_MAX_DELAY_S = var.mock_max_delay_s
    } : {},
  )
}

module "ak" {
  # The repo's module, not the registry release: 0.10.2 has no websocket execution_mode and no propagate_tags (design DD3)
  source = "../../../../../../ak-deployment/ak-aws/containerized"

  providers = { aws = aws, docker = docker }

  region                       = var.region
  prefix                       = var.prefix
  container_type               = "ecs"
  vpc_id                       = var.vpc_id # null: the module creates the VPC and its subnets
  private_subnet_ids           = var.private_subnet_ids
  product_display_name         = "ak-bench ${var.deployment_id}"
  queue_mode                   = true
  execution_mode               = "websocket"
  ssm_enabled                  = true
  create_redis_cluster         = false
  create_valkey_cluster        = false
  create_dynamodb_memory_table = false
  enable_api_gateway_logs      = false
  environment_variables        = local.env

  rest_service = {
    cpu           = local.rest_service.cpu
    memory        = local.rest_service.memory
    desired_count = local.rest_service.desired_count
    package_path  = "${var.dist_dir}/dist_rest_service"
  }
  agent_runner = {
    cpu           = local.runner.cpu
    memory        = local.runner.memory
    desired_count = local.runner.desired_count
    package_path  = "${var.dist_dir}/dist_agent_runner"
  }
  scaling_config = local.scaling

  queue_config = {
    input_queue_visibility_timeout         = local.visibility.input
    output_queue_visibility_timeout        = local.visibility.output
    input_queue_message_retention_seconds  = local.retention_s
    output_queue_message_retention_seconds = local.retention_s
    batch_size                             = local.batch_size
    input_queue_create_dlq                 = false
    output_queue_create_dlq                = false
  }
}

# AK's SSM provider reads key K at /ak/<secret.prefix>/<k lowercased>; the module's ssm_enabled grants both services
# /ak/<prefix>/* and sets AK_SECRET__PREFIX = prefix
resource "aws_ssm_parameter" "auth_secret" {
  name  = "/ak/${var.prefix}/ak_bench_auth_secret"
  type  = "SecureString"
  value = var.auth_secret
}

resource "aws_ssm_parameter" "openai_api_key" {
  count = local.mock ? 0 : 1
  name  = "/ak/${var.prefix}/openai_api_key"
  type  = "SecureString"
  value = var.openai_api_key
}
