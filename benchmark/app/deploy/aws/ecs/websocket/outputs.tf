locals {
  # The module leaves terraform-aws-modules/ecs's service autoscaling on for the rest service: its defaults
  # (modules/service/variables.tf, 6.10.0), 1 to 10 tasks on CPU and on memory
  rest_service_autoscaling = {
    metric               = "ECSServiceAverageCPUUtilization and ECSServiceAverageMemoryUtilization"
    target_pct           = 75
    scale_in_cooldown_s  = 300
    scale_out_cooldown_s = 60
  }
  autoscaling = {
    metric               = "BacklogPerTask"
    backlog_target       = local.scaling.backlog_target
    scale_in_cooldown_s  = local.scaling.scale_in_cooldown
    scale_out_cooldown_s = local.scaling.scale_out_cooldown
  }
}

# deployment.json (benchmark/app/deploy/README.md) without resources.<tier>.task_family and logs: deploy.sh adds them
# from the deployed task definitions (design DD7). It carries no secret.
output "deployment" {
  value = {
    # The module's URL has no stage
    endpoint = "${module.ak.websocket_api_endpoint_url}/${module.ak.websocket_api_stage_name}"
    # The module names the cluster after its prefix and has no output for it
    resources = {
      rest_service = { cluster = var.prefix, service = module.ak.rest_service_name }
      runner       = { cluster = var.prefix, service = module.ak.agent_runner_service_name }
    }
    queues = {
      input  = { url = module.ak.input_queue_url }
      output = { url = module.ak.output_queue_url }
    }
    logs = {}
    settings = {
      region      = var.region
      name_prefix = var.prefix
      # An object, not a for: the two tiers' values have different types
      tiers = {
        rest_service = {
          cpu_units   = local.rest_service.cpu
          memory_mib  = local.rest_service.memory
          min_workers = 1
          max_workers = 10
          autoscaling = local.rest_service_autoscaling
        }
        runner = {
          cpu_units   = local.runner.cpu
          memory_mib  = local.runner.memory
          min_workers = local.scaling.min_count
          max_workers = local.scaling.max_count
          autoscaling = local.autoscaling
        }
      }
      # FIFO: the module's queues always are (modules/queues/main.tf)
      transport = {
        type                 = "sqs"
        fifo                 = true
        batch_size           = local.batch_size
        visibility_timeout_s = local.visibility
        retention_s          = local.retention_s
      }
      session_store    = { type = "in_memory" }
      connection_store = { type = "dynamodb" }
      # terraform-aws-modules/ecs 6.10.0 enables it on the cluster by default
      resource_usage = { container_insights = "enabled" }
      front_door     = { type = "api_gateway_websocket", path = "VPC Link → NLB → ALB → rest_service" }
      # null = created by this deployment
      network = { vpc_id = var.vpc_id, private_subnet_ids = var.private_subnet_ids }
    }
  }
}
