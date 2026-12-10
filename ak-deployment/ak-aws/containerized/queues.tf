# Queues and the agent runner
# Every request goes through the SQS Input Queue to the agent runner ECS service, which runs the agent.

# SQS Queues Module

module "queues" {
  source = "./modules/queues"

  prefix = var.prefix

  # EventBridge Scheduler cannot set a MessageDeduplicationId on the triggers it delivers, so
  # scheduling forces content-based deduplication on the Input Queue.
  queue_config = merge(var.queue_config, {
    input_queue_content_based_deduplication = var.enable_scheduling
  })

  tags = var.tags
}

# Optional (count) before direct mode was removed (#959): move existing deployments' instance [0] here
# instead of destroying it and recreating the same names, which collide.
moved {
  from = module.queues[0]
  to   = module.queues
}

# Agent Runner Module

module "agent_runner" {
  source = "./modules/agent-runner"

  prefix = var.prefix
  region = var.region

  vpc_id     = local.vpc_id
  subnet_ids = local.subnet_ids

  security_group_id = var.agent_runner.security_group_id

  ecs_cluster_arn  = module.ecs.cluster_arn
  ecs_cluster_name = module.ecs.cluster_name

  input_queue_url  = module.queues.input_queue_url
  input_queue_arn  = module.queues.input_queue_arn
  output_queue_url = module.queues.output_queue_url
  output_queue_arn = module.queues.output_queue_arn

  redis_url                      = local.redis_url
  valkey_url                     = local.valkey_url
  create_dynamodb_memory_table   = var.create_dynamodb_memory_table
  dynamodb_memory_table_arn      = local.dynamodb_memory_table_arn
  dynamodb_memory_table_name     = local.dynamodb_memory_table_name
  create_dynamodb_thread_table   = var.create_dynamodb_thread_table
  dynamodb_thread_table_arn      = local.dynamodb_thread_table_arn
  dynamodb_thread_table_name     = local.dynamodb_thread_table_name
  enable_scheduling              = var.enable_scheduling
  ssm_enabled                    = var.ssm_enabled
  schedule_group_name            = local.schedule_group_name
  scheduler_execution_role_arn   = local.scheduler_execution_role_arn
  create_dynamodb_schedule_table = var.create_dynamodb_schedule_table
  dynamodb_schedule_table_arn    = local.dynamodb_schedule_table_arn
  dynamodb_schedule_table_name   = local.dynamodb_schedule_table_name

  agent_runner = {
    cpu           = var.agent_runner.cpu
    memory        = var.agent_runner.memory
    desired_count = var.agent_runner.desired_count
    # Use agent_runner image if package_path provided, else use image_uri, else fallback to rest_service image
    image_uri             = var.agent_runner.package_path != null ? module.agent_runner_docker_image[0].docker_image_uri : (var.agent_runner.image_uri != null ? var.agent_runner.image_uri : module.docker_image[0].docker_image_uri)
    command               = var.agent_runner.command
    environment_variables = merge(var.environment_variables, var.agent_runner.environment_variables)
  }
  queue_config   = var.queue_config
  scaling_config = var.scaling_config
  execution_mode = var.execution_mode
  message_type   = var.message_type

  default_image_uri = module.docker_image[0].docker_image_uri

  account_id = data.aws_caller_identity.current.account_id

  tags = var.tags
}

# Optional (count) before direct mode was removed (#959): move existing deployments' instance [0] here
# instead of destroying it and recreating the same names, which collide.
moved {
  from = module.agent_runner[0]
  to   = module.agent_runner
}
