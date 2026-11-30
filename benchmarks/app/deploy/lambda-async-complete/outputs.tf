locals {
  # No reserved concurrency (max_workers null); default SQS event source mappings (no maximum concurrency)
  tier_settings = { for tier, t in local.tiers : tier => {
    worker_size_mb = t.memory, timeout_s = t.timeout, min_workers = 0, max_workers = null, package = t.image ? "image" : "zip"
  } }
  event_source_mapping = { event_source_mapping = { mode = "default", max_concurrency = null } }
}

# The whole deployment.json (benchmarks/app/deploy/README.md); deploy.sh writes it with
# `terraform output -json deployment`. It carries no secret.
output "deployment" {
  precondition {
    condition     = !local.lambda_insights || local.insights_layer != null
    error_message = "region ${var.region} has no Lambda Insights layer in insights_layers.tf; set host_settings.lambda.lambda_insights: false to deploy without it."
  }

  value = {
    # The module's URL has no stage
    endpoint = "${module.ak.websocket_api_endpoint_url}/${module.ak.websocket_api_stage_name}"
    resources = {
      request_handler  = { function = module.ak.request_handler_lambda_function_name }
      runner           = { function = module.ak.agent_runner_lambda_function_name }
      response_handler = { function = module.ak.response_handler_lambda_function_name }
    }
    queues = {
      input  = { url = module.ak.input_queue_url }
      output = { url = module.ak.output_queue_url }
    }
    # The log group the module creates per function (terraform-aws-modules/lambda), removed by terraform destroy
    logs = {
      request_handler  = "/aws/lambda/${module.ak.request_handler_lambda_function_name}"
      runner           = "/aws/lambda/${module.ak.agent_runner_lambda_function_name}"
      response_handler = "/aws/lambda/${module.ak.response_handler_lambda_function_name}"
    }
    settings = {
      region = var.region
      tiers = {
        request_handler  = local.tier_settings.request_handler
        runner           = merge(local.tier_settings.runner, local.event_source_mapping)
        response_handler = merge(local.tier_settings.response_handler, local.event_source_mapping)
      }
      transport = {
        type                 = "sqs"
        fifo                 = local.fifo
        batch_size           = local.batch_size
        batching_window_s    = 0
        visibility_timeout_s = local.visibility
        retention_s          = local.retention_s
      }
      session_store = { type = "in_memory" }
      # The layer is on the zip functions; the runner's image installs the extension itself (Dockerfile)
      resource_usage = { lambda_insights = local.lambda_insights, lambda_insights_layer = local.insights_layer }
      front_door     = { type = "api_gateway_websocket" }
    }
  }
}
