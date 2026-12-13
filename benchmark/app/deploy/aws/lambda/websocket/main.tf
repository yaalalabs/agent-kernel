data "aws_caller_identity" "current" {}

locals {
  # Every value set explicitly, so a change of AK's defaults doesn't change the benchmark silently. outputs.tf
  # reads the same locals, so deployment.json and the deployed values can't drift.
  # entry = the function's entry file. image = false: its package is dist_<entry>.zip; true: the folder dist_<entry>
  # holding a Dockerfile, which the module builds and pushes to ECR (deploy.sh)
  tiers = {
    request_handler  = { name = "req", entry = "request_handler", timeout = 45, memory = 128, image = false }
    runner           = { name = "runner", entry = "agent_runner", timeout = 60, memory = 512, image = true }
    response_handler = { name = "resp", entry = "response_handler", timeout = 45, memory = 256, image = false }
  }
  # Not a tier: neither measured nor in deployment.json (#914 design, Functions)
  wsconn      = { name = "wsconn", entry = "ws_connection_handler", timeout = 30, memory = 256 }
  batch_size  = 10 # variables.tf checks the mock delay against this and the runner timeout
  visibility  = { input = 360, output = 300 }
  retention_s = 300
  fifo        = true # AK default, set explicitly

  # Resource names and the SSM prefix. Lowercase: ECR repository names allow no capitals, and the default run id
  # has some (20261130T082200Z). The ak-bench-run-id tag keeps the id as given (providers.tf).
  prefix = lower(var.deployment_id)

  mock            = var.mock_max_delay_s != null
  lambda_insights = try(jsondecode(var.host_settings).lambda_insights, true)
  insights_layer  = module.insights.layer_arn # null when off; the module refuses a region it has no ARN for
  layers          = local.insights_layer == null ? [] : [local.insights_layer]
  # Only the agent runner imports agent.py, which picks the mock or the real agent from the delay variables; the
  # other functions get the delay variables unused.
  env = merge(
    { AK_EXECUTION__QUEUES__TYPE = "sqs", AK_SECRET__PROVIDER__TYPE = "aws_ssm" },
    local.mock ? {
      AK_BENCH_MOCK_AGENT_MIN_DELAY_S = var.mock_min_delay_s
      AK_BENCH_MOCK_AGENT_MAX_DELAY_S = var.mock_max_delay_s
    } : {},
  )
  # The three tiers' module objects, built from local.tiers
  function = {
    for tier, t in local.tiers : tier => {
      function_name         = t.name
      handler_path          = "${t.entry}.handler"
      timeout               = t.timeout
      memory_size           = t.memory
      package_type          = t.image ? "Image" : "LocalZip"
      package_path          = t.image ? "${var.dist_dir}/dist_${t.entry}" : "${var.dist_dir}/dist_${t.entry}.zip"
      layers                = t.image ? [] : local.layers # an image has Lambda Insights in it (Dockerfile)
      environment_variables = local.env
      security_group_id     = var.security_group_id # the connection handler shares the request handler's
    }
  }
}

module "insights" {
  source  = "../modules/lambda_insights"
  region  = var.region
  enabled = local.lambda_insights
}

module "ak" {
  # The repo's module, not the registry release: 0.10.2 has no websocket execution_mode
  source = "../../../../../../ak-deployment/ak-aws/serverless"

  region                       = var.region
  prefix                       = local.prefix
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

  request_handler  = local.function.request_handler
  agent_runner     = local.function.runner
  response_handler = local.function.response_handler
  ws_connection_handler = {
    function_name = local.wsconn.name
    handler_path  = "${local.wsconn.entry}.handler"
    timeout       = local.wsconn.timeout
    memory_size   = local.wsconn.memory
    package_path  = "${var.dist_dir}/dist_${local.wsconn.entry}.zip"
    layers        = local.layers
    # The module's ssm_enabled skips the connection handler, but $connect is where the bench token is checked.
    environment_variables = merge(local.env, { AK_SECRET__PREFIX = local.prefix })
  }

  queue_config = {
    input_queue_visibility_timeout         = local.visibility.input
    output_queue_visibility_timeout        = local.visibility.output
    input_queue_message_retention_seconds  = local.retention_s
    output_queue_message_retention_seconds = local.retention_s
    batch_size                             = local.batch_size
    maximum_batching_window_in_seconds     = 0
    fifo_queue                             = local.fifo
    input_queue_create_dlq                 = false
    output_queue_create_dlq                = false
  }
}

# AK's SSM provider reads key K at /ak/<secret.prefix>/<k lowercased> (agentkernel/secret/providers/aws_ssm.py)
resource "aws_ssm_parameter" "auth_secret" {
  name  = "/ak/${local.prefix}/ak_bench_auth_secret"
  type  = "SecureString"
  value = var.auth_secret
}

resource "aws_ssm_parameter" "openai_api_key" {
  count = local.mock ? 0 : 1
  name  = "/ak/${local.prefix}/openai_api_key"
  type  = "SecureString"
  value = var.openai_api_key
}

# The module's own SSM statement (modules/agent-runner/main.tf), for the connection handler it leaves out
resource "aws_iam_role_policy" "wsconn_ssm" {
  name = "${local.prefix}-wsconn-ssm"
  role = module.ak.ws_connection_handler_lambda_role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "ReadAKSecrets"
      Effect   = "Allow"
      Action   = ["ssm:GetParameter"]
      Resource = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter/ak/${local.prefix}/*"
    }]
  })
}
