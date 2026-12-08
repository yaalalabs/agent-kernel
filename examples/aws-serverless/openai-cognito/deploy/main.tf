# The Cognito user pool the app's users sign in to. The identity block of config.yaml validates the access
# tokens it issues; nothing in the app names the pool, which reaches every Lambda through `local.identity_env`.
resource "aws_cognito_user_pool" "users" {
  name = "${var.prefix}-users"

  # Users are created by an administrator (here, Terraform), not by signing up.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  password_policy {
    minimum_length    = 12
    require_lowercase = true
    require_uppercase = true
    require_numbers   = true
    require_symbols   = true
  }
}

# The app client users sign in through. A public client (no secret), with the password flow the tests use; a
# real client signs users in with the hosted UI or the authorization code flow and gets the same access token.
resource "aws_cognito_user_pool_client" "api" {
  name                = "${var.prefix}-api"
  user_pool_id        = aws_cognito_user_pool.users.id
  generate_secret     = false
  explicit_auth_flows = ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]

  access_token_validity = 60
  id_token_validity     = 60
  token_validity_units {
    access_token = "minutes"
    id_token     = "minutes"
  }
}

# A group, which the access token lists in `cognito:groups` and the app reads as the principal's groups.
resource "aws_cognito_user_group" "ops" {
  name         = "ops"
  user_pool_id = aws_cognito_user_pool.users.id
  description  = "Operators of the agent"
}

# A test user in the group, with a permanent password (no change is asked at the first sign-in).
resource "random_password" "test_user" {
  length      = 24
  min_lower   = 1
  min_upper   = 1
  min_numeric = 1
  min_special = 1
  # Symbols Cognito accepts and the AWS CLI's shorthand syntax reads back unchanged in any position (it refuses
  # [, ], { and }, and = at the start), so the README's `--auth-parameters "USERNAME=...,PASSWORD=..."` works.
  override_special = "!@#$%&*()-_+<>:?"
}

resource "aws_cognito_user" "test" {
  user_pool_id   = aws_cognito_user_pool.users.id
  username       = "test-user"
  password       = random_password.test_user.result
  message_action = "SUPPRESS" # the user has no email or phone to send a welcome message to
}

resource "aws_cognito_user_in_group" "test_ops" {
  user_pool_id = aws_cognito_user_pool.users.id
  group_name   = aws_cognito_user_group.ops.name
  username     = aws_cognito_user.test.username
}

locals {
  # Fills in the identity block of config.yaml. Every Lambda that loads config.yaml needs them, the request
  # handler too: the configuration does not load with a cognito provider that names no pool.
  identity_env = {
    "AK_IDENTITY__PROVIDER__COGNITO__REGION"       = var.region
    "AK_IDENTITY__PROVIDER__COGNITO__USER_POOL_ID" = aws_cognito_user_pool.users.id
    "AK_IDENTITY__PROVIDER__AUDIENCE"              = aws_cognito_user_pool_client.api.id
  }
}

# Lambda module configuration for deploying OpenAI Agent Lambda function
#
# Every request goes through SQS: the request handler Lambda queues it, the agent runner Lambda runs
# the agent, and the response handler Lambda stores the reply for the request handler to return.
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }
  # Basic lambda configuration
  prefix               = var.prefix
  product_display_name = "AK OpenAI Cognito Serverless Example"
  region               = var.region
  vpc_id               = var.vpc_id
  private_subnet_ids   = var.private_subnet_ids

  # Queue mode: creates the SQS input and output queues and the agent runner and response handler Lambdas
  queue_mode     = true
  execution_mode = "rest_sync"

  # The response store is the shared example Redis named in config.yaml (execution.response_store)
  create_redis_response_store = false

  # Memory DB Config - use existing Redis cluster
  create_redis_cluster = false

  # Secret resolution: grants ssm:GetParameter on /ak/<prefix>/* and injects AK_SECRET__PREFIX, so the app
  # resolves OPENAI_API_KEY from /ak/<prefix>/<key lowercased> (config.yaml `secret:` block)
  ssm_enabled = true

  # Request handler: accepts the HTTP request and queues it
  request_handler = {
    function_name         = "cognito-agents"
    function_description  = "Agent Kernel OpenAI Cognito Sample Lambda - request ingress"
    handler_path          = "lambda_request_handler.handler"
    package_path          = "../dist_request_handler"
    package_type          = "Image"
    memory_size           = 256
    timeout               = 45
    security_group_id     = var.request_handler_security_group_id
    environment_variables = local.identity_env
  }

  # Agent runner: runs the agent for each queued request
  agent_runner = {
    function_name         = "cognito-runner"
    function_description  = "Agent Kernel OpenAI Cognito Sample Lambda - agent execution"
    handler_path          = "lambda_agent_runner.handler"
    package_path          = "../dist_agent_runner"
    package_type          = "Image"
    memory_size           = 256
    timeout               = 60
    security_group_id     = var.agent_runner_security_group_id
    environment_variables = local.identity_env
  }

  # Response handler: stores each reply where the request handler waits for it
  response_handler = {
    function_name         = "cognito-response"
    function_description  = "Agent Kernel OpenAI Cognito Sample Lambda - response storage"
    handler_path          = "lambda_response_handler.handler"
    package_path          = "../dist_response_handler"
    package_type          = "Image"
    memory_size           = 256
    security_group_id     = var.response_handler_security_group_id
    environment_variables = local.identity_env
  }

  queue_config = {
    # Longer than the agent runner's timeout, so a request is not delivered twice while it still runs
    input_queue_visibility_timeout  = 120
    output_queue_visibility_timeout = 120
  }

  # The whoami route of lambda_request_handler.py, beside the chat route
  gateway_endpoints = [
    {
      path   = "whoami",
      method = "GET",
    }
  ]

  # The API Gateway authorizer: validates the access token of every request with the cognito provider
  authorizer = {
    description           = "API Gateway Lambda Authorizer"
    function_name         = "cognito-auth"
    handler_path          = "lambda_auth.handler"
    package_path          = "../dist_auth.zip"
    package_type          = "LocalZip"
    result_ttl_in_seconds = 0
    environment_variables = local.identity_env
  }
}
