# Lambda module configuration for deploying OpenAI Agent Lambda function
module "serverless_agents" {
  source  = "open-agent-kernel/ak-serverless/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }
  # Basic lambda configuration
  prefix                       = var.prefix
  product_display_name         = "Agent Kernel OpenAI with DynamoDB"
  create_dynamodb_memory_table = true
  vpc_id                       = var.vpc_id
  private_subnet_ids           = var.private_subnet_ids
  region                       = var.region

  # Secret resolution: grants ssm:GetParameter on /ak/<prefix>/* and injects AK_SECRET__PREFIX, so the app
  # resolves OPENAI_API_KEY from /ak/<prefix>/<key lowercased> (config.yaml `secret:` block)
  ssm_enabled = true

  # Request handler configuration
  request_handler = {
    function_description = "Agent Kernel OpenAI with DynamoDB"
    function_name        = "oai-ddb"
    handler_path         = "lambda.handler"
    package_path         = "../dist"
    package_type         = "Image"
    memory_size          = 512
    security_group_id    = var.request_handler_security_group_id
  }
}
