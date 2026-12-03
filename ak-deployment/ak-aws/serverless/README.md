# Open Agent Kernel - AWS Serverless Module

A comprehensive Terraform module for deploying serverless applications on AWS, combining Lambda functions with API Gateway to create production-ready RESTful APIs and WebSocket APIs.

## 📋 Overview

This module provides a complete serverless deployment solution:

- ⚡ **AWS Lambda**: Configurable functions with multiple deployment options
- 🌐 **API Gateway**: REST API with Three-Level Resource Creation and Routing
- 🔌 **WebSocket API**: Real-time bidirectional communication with connection lifecycle management
- 📦 **Flexible Deployment**: Support for ZIP packages, S3 storage, and container images
- 🔒 **Security**: Code signing, IAM roles, and CloudWatch logging
- 🔒 **Authorization**: Lambda-based API Gateway authorizer support; the framework's `APIGatewayAuthorizer` authenticates through the application's `identity` block
- 📦 **Queue Mode**: SQS-driven async processing with agent runner and response handler functions
- 🏷️ **Best Practices**: Automatic runtime selection and resource tagging
- 📊 **Monitoring**: CloudWatch logs with configurable retention

Perfect for microservices, API backends, event-driven architectures, and serverless web applications requiring REST or WebSocket endpoints.

## 📋 Requirements

| Name | Version |
|------|---------|
| Terraform | >= 1.9.5 |
| AWS Provider | 6.70.0 (pinned) |
| Docker Provider | 3.6.2 |

## 🔌 Providers

This module is provider-agnostic: it declares `aws` and `docker` in `required_providers` but does **not** configure them internally. Configure both providers in your root module and pass them explicitly via the `providers` argument. This is what lets you use `count`, `for_each`, or `depends_on` on the module block, and lets a minimal/standalone config destroy the resources it created.

```hcl
provider "aws" {
  region = var.region
}

# Docker authenticates against ECR to push the images this module builds
data "aws_caller_identity" "current" {}
data "aws_ecr_authorization_token" "token" {}

provider "docker" {
  registry_auth {
    address  = format("%v.dkr.ecr.%v.amazonaws.com", data.aws_caller_identity.current.account_id, var.region)
    username = data.aws_ecr_authorization_token.token.user_name
    password = data.aws_ecr_authorization_token.token.password
  }
}

module "python_api" {
  source    = "yaalalabs/ak-serverless/aws"
  version   = "0.8.1"
  providers = { aws = aws, docker = docker }

  # ... other inputs, see below
}
```

## 🚀 Usage

### Basic Python API

```hcl
module "python_api" {
  source    = "yaalalabs/ak-serverless/aws"
  providers = { aws = aws, docker = docker }

  region              = "us-west-2"
  prefix              = "myapp-prod"
  product_display_name = "My Application API"

  module_type          = "python"

  request_handler = {
    function_name        = "handler"
    function_description = "Main API handler"
    handler_path         = "app.lambda_handler"
    package_type         = "LocalZip"
    package_path         = "${path.module}/dist/function.zip"
    timeout              = 30
    memory_size          = 512
    environment_variables = {
      ENVIRONMENT = "production"
      LOG_LEVEL   = "info"
    }
  }

  # API Gateway
  api_version    = "v1"
  api_base_path  = "api"
  agent_endpoint = "chat"
  gateway_endpoints = [
      {
         path           = "app/test",
         method         = "GET",
      },
      {
         path           = "data",
         method         = "POST",
      }
  ]

  tags = {
    Environment = "production"
    Service     = "api"
  }
}

output "api_url" {
  value = module.python_api.agent_invoke_url
}
```

### Node.js API with Layers

```hcl
# Create layer for dependencies
resource "aws_lambda_layer_version" "dependencies" {
  layer_name          = "myapp-dependencies"
  filename            = "${path.module}/dist/layer.zip"
  compatible_runtimes = ["nodejs22.x"]
}

# Deploy Node.js function with layer
module "nodejs_api" {
  source = "yaalalabs/ak-serverless/aws"

  region              = "us-west-2"
  prefix              = "myapp-prod"
  product_display_name = "Node.js API"

  module_type          = "nodejs"

  request_handler = {
    function_name        = "handler"
    function_description = "Chat API endpoint"
    handler_path         = "index.handler"
    package_type         = "LocalZip"
    package_path         = "${path.module}/dist/function.zip"
    layers               = [aws_lambda_layer_version.dependencies.arn]
    timeout              = 60
    memory_size          = 1024
    environment_variables = {
      NODE_ENV = "production"
    }
  }

  api_version    = "v2"
  agent_endpoint = "chat"
}
```

### WebSocket API with Custom Routes

```hcl
module "websocket_api" {
  source = "yaalalabs/ak-serverless/aws"

  region              = "us-west-2"
  prefix              = "myapp-prod-chat"
  product_display_name = "WebSocket API with Custom Routes"
  
  function_name        = "handler"
  function_description = "WebSocket API handler"
  handler_path         = "app.lambda_handler"
  module_type          = "python"
  
  package_type = "LocalZip"
  package_path = "${path.module}/dist/function.zip"
  
  # WebSocket configuration
  execution_mode = "async"
  message_type   = "delta" # one STREAM_CHUNK per chunk; omit for one CHAT_RESPONSE per reply
  queue_mode     = true
  
  # Customize WebSocket routes
  ws_chat_route = "conversation"  # Rename default chat route
  ws_routes = [
    { route = "notifications" },
    { route = "file_upload" },
    { route = "status_updates" }
  ]
  
  # WebSocket connection handler
  ws_connection_handler = {
    package_path = "${path.module}/dist/ws-connection-handler.zip"
    timeout      = 30
    memory_size  = 256
  }
  
  # Required for queue mode
  response_handler = {
    package_path = "${path.module}/dist/response-handler.zip"
  }
  
  agent_runner = {
    package_path = "${path.module}/dist/agent-runner.zip"
  }
  
  # The WebSocket connection DynamoDB table is created automatically.
  # Note: in WebSocket mode (async), a response store is not used and
  # `create_dynamodb_response_store` / `create_redis_response_store` must be `false` (Terraform validation enforces this).

  environment_variables = {
    ENVIRONMENT = "production"
  }
}

# WebSocket endpoint will be available at:
# wss://{api-id}.execute-api.us-west-2.amazonaws.com/agents
output "websocket_url" {
  value = module.websocket_api.websocket_api_endpoint_url
}
```

### Container Image Deployment

```hcl
# Use ECR module to build image
module "container_image" {
  source = "yaalalabs/ak-common/aws//modules/ecr"

  region        = "us-west-2"
  prefix        = "myapp-prod-api"
  source_path   = "${path.module}/src"
}

# Deploy Lambda with container image
module "container_api" {
  source = "yaalalabs/ak-serverless/aws"

  region              = "us-west-2"
  prefix              = "myapp-prod"
  product_display_name = "Container API"

  module_type          = "python"

  request_handler = {
    function_name        = "processor"
    function_description = "Containerized API handler"
    handler_path         = "app.handler"  # Used for metadata only
    package_type         = "Image"
    package_path         = "${path.module}/src"
    timeout              = 120
    memory_size          = 2048
    environment_variables = {
      WORKERS = "4"
    }
  }

  api_version    = "v1"
  agent_endpoint = "process"
}
```

### Scalable Queue Mode with External S3 and ECR Artifacts

Use pre-built artifacts (S3 ZIPs for handlers, ECR image for agent runner) in queue mode:

```hcl
module "scalable_agents" {
  source = "yaalalabs/ak-serverless/aws"

  region               = "us-west-2"
  prefix               = "myapp-prod-scalable"
  product_display_name = "Scalable Agent API"

  queue_mode     = true
  execution_mode = "rest_sync"

  create_dynamodb_memory_table   = true
  create_dynamodb_response_store = true

  api_version    = "v1"
  api_base_path  = "api"
  agent_endpoint = "chat"

  request_handler = {
    function_name        = "rqh-func"
    handler_path         = "lambda_request_handler.handler"
    package_type         = "S3Zip"
    lambda_package_s3 = {
      bucket     = "my-lambda-packages-bucket"
      key        = "dist_request_handler.zip"
      version_id = "<object-version-id>" 
    }
    memory_size = 256
    timeout     = 45
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  agent_runner = {
    function_name        = "ar-func"
    handler_path         = "lambda_agent_runner.handler"
    package_type         = "Image"
    ecr_image_uri        = "123456789012.dkr.ecr.us-west-2.amazonaws.com/agent-runner:latest"
    memory_size          = 512
    timeout              = 45
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  response_handler = {
    function_name        = "rsh-func"
    handler_path         = "lambda_response_handler.handler"
    lambda_package_s3 = {
      bucket     = "my-lambda-packages-bucket"
      key        = "dist_response_handler.zip"
      version_id = "<object-version-id>" # from your versioned bucket → redeploys update the Lambda (#548)
    }
    package_type = "S3Zip"
    memory_size  = 256
    timeout      = 45
  }
}
```

This pattern is recommended for production: build and upload artifacts in CI/CD, then run `terraform apply` without any local build step.

### S3-Based Deployment with Code Signing

```hcl
# Upload package to S3
module "lambda_package" {
  source = "yaalalabs/ak-common/aws//modules/lambda-package"

  region           = "us-west-2"
  prefix           = "myapp-prod-api"
  package_dir_path = "${path.module}/dist/function.zip"
  s3_bucket        = module.storage.source_storage_s3_bucket
}

# Deploy with code signing
module "secure_api" {
  source = "yaalalabs/ak-serverless/aws"

  region              = "us-west-2"
  prefix              = "myapp-prod"
  product_display_name = "Secure API"

  module_type          = "python"
  is_production        = true  # Enables code signing

  request_handler = {
    function_name        = "handler"
    function_description = "Production API with code signing"
    handler_path         = "app.handler"
    package_type         = "S3Zip"
    package_path         = "s3://${module.lambda_package.s3_bucket}/${module.lambda_package.s3_key}"
    timeout              = 30
    memory_size          = 256
  }

  api_version    = "v1"
  agent_endpoint = "api"
}
```

### With DynamoDB for Session Storage

```hcl
module "serverless_api_dynamodb" {
  source = "yaalalabs/ak-serverless/aws"

  region              = "us-west-2"
  prefix              = "myapp-prod"
  product_display_name = "Serverless API with DynamoDB"

  module_type          = "python"

  request_handler = {
    function_name        = "handler"
    function_description = "Chat API with DynamoDB session storage"
    handler_path         = "app.lambda_handler"
    package_type         = "LocalZip"
    package_path         = "${path.module}/dist/function.zip"
    timeout              = 30
    memory_size          = 512
    environment_variables = {
      ENVIRONMENT = "production"
      # DynamoDB table name automatically injected as AK_SESSION__DYNAMODB__TABLE_NAME
    }
  }

  # Enable DynamoDB for session storage
  create_dynamodb_memory_table = true

  api_version    = "v1"
  agent_endpoint = "chat"
}
```

### With Custom Authorizer

```hcl
module "serverless_api_auth" {
  source = "yaalalabs/ak-serverless/aws"

  region              = "us-west-2"
  prefix              = "myapp-prod"
  product_display_name = "Serverless API with Authorizer"

  module_type          = "python"

  request_handler = {
    function_name        = "handler"
    function_description = "Main API handler"
    handler_path         = "app.lambda_handler"
    package_type         = "LocalZip"
    package_path         = "${path.module}/dist/function.zip"
    timeout              = 30
    memory_size          = 512
    environment_variables = {
      ENVIRONMENT = "production"
      LOG_LEVEL   = "info"
    }
  }

  # Authorizer configuration: the package holds `auth.py` (one line, `APIGatewayAuthorizer().handle`)
  # and the application's config.yaml with its `identity` block; the environment carries what that
  # block's provider needs (the static provider's credential here, nothing for an oidc block).
  authorizer = {
    description           = "API Gateway Lambda Authorizer"
    function_name         = "api-authorizer"
    handler_path          = "auth.handler"
    package_path          = "${path.module}/dist/auth.zip"
    package_type          = "LocalZip"
    result_ttl_in_seconds = 300
    environment_variables = {
      DEMO_AUTH_TOKEN = var.demo_auth_token
    }
  }

  api_version    = "v1"
  agent_endpoint = "chat"
}
```

The authorizer keeps no credential, whatever its `result_ttl_in_seconds`. With an `identity.credentials`
block in the application's configuration, the request-handler Lambda keeps each request's token for the
run it starts, and the `$connect` Lambda keeps a WebSocket connection's, in the credential store; the
agent-runner Lambda reads it there. Use a store all of them reach (`redis`, `valkey`, or `dynamodb` on a
table you create, keyed by `credential_key` with TTL on `expiry_time`), grant those functions access to it,
and give them the `encryption_key` secret: the module provisions none of these. See [Credentials for
downstream calls](https://kernel.yaala.ai/docs/next/advanced/identity-and-access#credentials-for-downstream-calls).

## 📥 Inputs

| Name | Description | Type | Default | Required |
|------|-------------|------|---------|:--------:|
| `region` | AWS region for deployment | `string` | n/a | yes |
| `prefix` | Prefix applied to every resource name (e.g. `myapp-dev-chat`) | `string` | n/a | yes |
| `product_display_name` | Human-readable product name for tagging | `string` | `"An Agent Kernel deployment"` | no |
| `module_type` | Runtime type: `python` or `nodejs` | `string` | `"python"` | no |
| `is_production` | Enable production features (code signing) | `bool` | `false` | no |
| `enable_api_gateway` | Enable API Gateway and request handler Lambda (can only be false when queue_mode is true) | `bool` | `true` | no |
| `queue_mode` | Enable SQS-driven processing with agent runner and response handler Lambdas | `bool` | `false` | no |
| `execution_mode` | Execution mode: `rest_sync` (default), `rest_async` (queue mode only), or `async` (WebSocket). `async` creates a WebSocket API and requires `ws_connection_handler.package_path`. Cannot be `rest_async` when `queue_mode = false`. `stream` was removed and fails at `terraform plan`: use `async` with `message_type = "delta"`. | `string` | `"rest_sync"` | no |
| `message_type` | Reply delivery, injected as `AK_EXECUTION__MESSAGE_TYPE`: `complete` (whole reply in one message) or `delta` (one message per chunk). `null` leaves Open Agent Kernel's default (`complete`). With `async`, `complete` pushes one `CHAT_RESPONSE` and `delta` pushes one `STREAM_CHUNK` per chunk, ending with `done: true`. On Lambda, use `delta` only with `async`: `rest_sync` + `delta` is refused at REST router init (the Lambda REST router does not stream), `rest_async` + `delta` fails at config load, and `LambdaWebhookHost` refuses `delta`. Terraform validates the value only; OAK checks the combination at startup. | `string` | `null` | no |
| `event_source_mapping` | Event source mapping configuration for triggers | `any` | `[]` | no |
| `environment_variables` | Environment variables for Lambda function | `map(string)` | `{}` | no |
| `timeout` | Lambda function timeout in seconds (max 900) | `number` | `45` | no |
| `memory_size` | Lambda function memory size in MB (128-10240) | `number` | `128` | no |
| `function_name` | Lambda function name suffix (required when enable_api_gateway is true) | `string` | `""` | conditional |
| `function_description` | Lambda function description (required when enable_api_gateway is true) | `string` | `""` | conditional |
| `handler_path` | Handler path (e.g., `index.handler` or `app.main`) (required when enable_api_gateway is true) | `string` | `""` | conditional |
| `package_type` | Deployment type: `LocalZip`, `S3Zip`, or `Image` | `string` | `"LocalZip"` | no |
| `layers` | List of Lambda layer ARNs to attach | `list(string)` | `[]` | no |
| `api_version` | API version for endpoint path (e.g., `v1`, `v2`). Not used in WebSocket modes. | `string` | `"v1"` | no |
| `agent_endpoint` | API endpoint name (e.g., `chat`, `process`). Not used in WebSocket modes. | `string` | `"chat"` | no |
| `api_base_path` | Optional base path segment for the API (e.g., `api`). Not used in WebSocket modes. | `string` | `"api"` | no |
| `ws_chat_route` | WebSocket default chat route name. Only used in `async` mode. | `string` | `"chat"` | no |
| `ws_routes` | List of custom WebSocket routes beyond the default chat route. Only allowed in `async` mode. | `list(object)` | `[]` | no |
| `gateway_endpoints` | List of REST API endpoints to expose. Not allowed in WebSocket modes. If empty, a default POST /api/{api_version}/{agent_endpoint} is created. | `list(object)` | `[]` | no |
| `create_redis_cluster` | Create a Redis cluster for Agent session memory | `bool` | `false` | no |
| `create_valkey_cluster` | Create a Valkey (ElastiCache) cluster for Agent session memory | `bool` | `false` | no |
| `create_dynamodb_memory_table` | Enable DynamoDB table for session storage | `bool` | `false` | no |
| `create_dynamodb_thread_table` | Create a DynamoDB table for conversation thread storage and inject its generated name as `AK_THREAD__DYNAMODB__TABLE_NAME` into both Lambdas. Thread support is enabled by the application declaring `thread.type: dynamodb` in `config.yaml`; setting this flag alone leaves threads on the in-memory backend. Note that enabling threads requires an authenticated caller: an `identity` block in `config.yaml` and a bearer token on every chat request. | `bool` | `false` | no |
| `create_dynamodb_cost_ledger_table` | Create a DynamoDB table for the cost-management spend ledger (partition `user_id`, no sort key, no GSI, TTL on `expiry_time`) and inject its generated name as `AK_COST__BUDGETS__LEDGER__DYNAMODB__TABLE_NAME` into the request handler (unless `queue_mode = true`) and the agent runner. Set it only together with a `cost` block in `config.yaml` that declares `cost.budgets.ledger.type: dynamodb`. See [Cost management](#cost-management). | `bool` | `false` | no |
| `enable_scheduling` | Create the EventBridge Scheduler schedule group and the execution role Scheduler assumes to deliver triggers to the Input Queue, grant both Lambda roles `scheduler:*Schedule` + `iam:PassRole` on them, and inject `AK_SCHEDULE__PROVIDER__EVENTBRIDGE__GROUP_NAME` / `__ROLE_ARN` / `__QUEUE_ARN`. **Requires `queue_mode = true`**, and flips the Input Queue to content-based deduplication (Scheduler cannot set a `MessageDeduplicationId`). The capability is enabled by the application declaring `schedule.provider.type: eventbridge` in `config.yaml`; setting this flag alone leaves scheduling on the in-process `local` provider. | `bool` | `false` | no |
| `ssm_enabled` | Grant the Lambdas that resolve framework credentials (the request handler, which runs the agent when `queue_mode = false` and verifies messaging-integration webhooks, and, when `queue_mode = true`, the agent runner and the response handler, which delivers integration replies; plus the authorizer, whose identity provider resolves its credentials; never the WebSocket connection handler) `ssm:GetParameter` on `arn:aws:ssm:<region>:<account>:parameter/ak/<prefix>/*` and inject `AK_SECRET__PREFIX = <prefix>`. The capability is enabled by the application declaring `secret.provider.type: aws_ssm` in `config.yaml`, which then resolves a key such as `OPENAI_API_KEY` from `/ak/<prefix>/openai_api_key` whenever the environment variable of that name is unset or empty. **Terraform does not create the parameters**: create them yourself as `SecureString` (AWS-managed `alias/aws/ssm` key). | `bool` | `false` | no |
| `create_dynamodb_schedule_table` | Create a DynamoDB table for scheduled-task storage (partition `task_id`, no sort key, no GSI, TTL on `expiry_time`) and inject its generated name as `AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME` into both Lambdas. Requires the application to declare `schedule.store.type: dynamodb` in `config.yaml`. | `bool` | `false` | no |
| `create_redis_response_store` | Create or reuse Redis for response storage. Must be `false` when `execution_mode = "async"` (Terraform validation enforces this). | `bool` | `false` | no |
| `create_valkey_response_store` | Create or reuse Valkey for response storage. Must be `false` when `execution_mode = "async"` (Terraform validation enforces this). | `bool` | `false` | no |
| `create_dynamodb_response_store` | Create a DynamoDB table for response storage. Must be `false` when `execution_mode = "async"` (Terraform validation enforces this). | `bool` | `false` | no |
| `create_dynamodb_multimodal_memory_table` | Create a DynamoDB table for multimodal memory. The request handler gets the table in every mode, `queue_mode` included, because messaging integrations download and store attachments at the edge. | `bool` | `false` | no |
| `authorizer` | Authorizer configuration object (see table below). **Cannot be set** in WebSocket mode (`async`): authentication is handled by the connection handler Lambda. | `object` | `null` | no |
| `request_handler` | Request handler configuration object (see table below) | `object` | `{}` | no |
| `ws_connection_handler` | WebSocket connection handler configuration object (see table below). `package_path` is required when `execution_mode` is `async`. | `object` | `{}` | no |
| `response_handler` | Response handler configuration object (see table below) | `object` | `{}` | no |
| `agent_runner` | Agent runner configuration object (see table below) | `object` | `{}` | no |
| `queue_config` | SQS queues configuration object (see table below) | `object` | `{}` | no |
| `tags` | Additional tags for resources | `map(string)` | `{}` | no |
| `vpc_cidr` | CIDR block for the VPC | `string` | `"10.0.0.0/16"` | no |
| `public_subnet_cidrs` | CIDR blocks for the public subnets | `list(string)` | `["10.0.1.0/24", "10.0.2.0/24"]` | no |
| `vpc_id` | VPC ID. If not provided, a new one will be created | `string` | `null` | no |
| `private_subnet_ids` | When using an existing VPC to deploy, private subnet IDs need to be provided | `list(string)` | `null` | no |
| `private_subnet_cidrs` | CIDR blocks for the private subnets | `list(string)` | `["10.0.3.0/24", "10.0.4.0/24"]` | no |

### Authorizer Object Structure

| Field | Description | Type | Default | Required |
|-------|-------------|------|---------|----------|
| `description` | Authorizer function description | `string` | `"API Gateway Lambda Authorizer"` | no |
| `function_name` | Authorizer Lambda function name | `string` | n/a | yes |
| `handler_path` | Authorizer Lambda handler path | `string` | n/a | yes |
| `package_path` | Authorizer package path | `string` | n/a | yes |
| `package_type` | Deployment type (`LocalZip`, `S3Zip`, or `Image`) | `string` | n/a | yes |
| `result_ttl_in_seconds` | Cache TTL for authorization results. Set it to `0` when the authorizer uses a messaging-integration `bypass`: with caching on, API Gateway answers a request that has no `Authorization` header with 401 before the authorizer runs. | `number` | `150` | no |
| `timeout` | Authorizer Lambda timeout in seconds | `number` | `30` | no |
| `memory_size` | Authorizer Lambda memory size in MB | `number` | `128` | no |
| `layers` | List of Lambda layer ARNs to attach | `list(string)` | `[]` | no |
| `environment_variables` | Environment variables for authorizer. The module adds `API_BASE_PATH` and `API_VERSION`, overriding a user value of either name, so `WebhookRouteMatcher` can strip the base path the way the request handler's router does. | `map(string)` | `{}` | no |

### Request Handler Object Structure

| Field | Description | Type | Default | Required |
|-------|-------------|------|---------|----------|
| `function_name` | Request handler Lambda function name | `string` | `"request-handler"` | no |
| `function_description` | Request handler Lambda description | `string` | `"Request handler Lambda for processing API Gateway requests"` | no |
| `timeout` | Request handler Lambda timeout in seconds | `number` | `45` | no |
| `memory_size` | Request handler Lambda memory size in MB | `number` | `128` | no |
| `handler_path` | Request handler Lambda handler path | `string` | `"request_handler.handler"` | no |
| `package_path` | Request handler deployment package path (local ZIP or directory). Mutually exclusive with `lambda_package_s3` and `ecr_image_uri` | `string` | `null` | no |
| `package_type` | Request handler deployment type (`LocalZip`, `S3Zip`, or `Image`) | `string` | `"LocalZip"` | no |
| `lambda_package_s3` | S3 object reference for the Lambda ZIP (`{ bucket, key, version_id? }`). Used when `package_type = "S3Zip"`. Set `version_id` (from a versioned bucket) so re-uploading changed code redeploys the function | `object({ bucket = string, key = string, version_id = optional(string) })` | `null` | no |
| `ecr_image_uri` | Pre-built ECR image URI. Used when `package_type = "Image"`. Mutually exclusive with `package_path` | `string` | `null` | no |
| `layers` | List of Lambda layer ARNs to attach | `list(string)` | `[]` | no |
| `cloudwatch_logs_retention_in_days` | CloudWatch log retention period in days | `number` | `90` | no |
| `environment_variables` | Environment variables for the request handler | `map(string)` | `{}` | no |
| `event_source_mapping` | Event source mapping configuration for triggers | `any` | `[]` | no |
| `security_group_id` | Request handler security group ID, also shared by the authorizer and WebSocket connection handler Lambdas. If not provided, a new one will be created | `string` | `null` | no |

### WebSocket Connection Handler Object Structure

| Field | Description | Type | Default | Required |
|-------|-------------|------|---------|----------|
| `function_name` | WebSocket connection handler Lambda function name | `string` | `"ws-connection-handler"` | no |
| `function_description` | WebSocket connection handler Lambda description | `string` | `"WebSocket connection handler Lambda for $connect and $disconnect routes"` | no |
| `timeout` | WebSocket connection handler Lambda timeout in seconds | `number` | `30` | no |
| `memory_size` | WebSocket connection handler Lambda memory size in MB | `number` | `256` | no |
| `handler_path` | WebSocket connection handler Lambda handler path | `string` | `"ws_connection_handler.handler"` | no |
| `package_path` | WebSocket connection handler deployment package path (only LocalZip supported) | `string` | n/a | **yes** (when `execution_mode` is `async`) |
| `layers` | List of Lambda layer ARNs to attach | `list(string)` | `[]` | no |
| `cloudwatch_logs_retention_in_days` | CloudWatch log retention period in days | `number` | `90` | no |
| `environment_variables` | Environment variables for the WebSocket connection handler | `map(string)` | `{}` | no |

### WebSocket Routes Configuration

When using `execution_mode = "async"`, you can customize WebSocket routes:

| Variable | Description | Type | Default | Validation |
|----------|-------------|------|---------|------------|
| `ws_chat_route` | Name of the default chat route | `string` | `"chat"` | Must contain only alphanumeric characters, hyphens (`-`), and underscores (`_`). Cannot contain `/` or be empty. |
| `ws_routes` | List of additional custom routes | `list(object({ route = string }))` | `[]` | Only allowed in `async` mode. Each route must follow the same naming rules as `ws_chat_route`. |

**Example WebSocket Routes Configuration**:
```hcl
module "websocket_api" {
  source = "yaalalabs/ak-serverless/aws"

  execution_mode = "async"

  # Customize the default chat route name
  ws_chat_route = "conversation"

  # Add custom routes
  ws_routes = [
    { route = "notifications" },
    { route = "status_updates" },
    { route = "file_upload" }
  ]

  # ... other configuration
}
```

This configuration creates WebSocket routes accessible via:
- `conversation` (custom chat route)
- `notifications` (custom route)
- `status_updates` (custom route)
- `file_upload` (custom route)
- `$connect`, `$disconnect`, `$default` (predefined routes)

### Response Handler Object Structure

| Field | Description | Type | Default | Required |
|-------|-------------|------|---------|----------|
| `function_name` | Response handler Lambda function name | `string` | `"response-handler"` | no |
| `function_description` | Response handler Lambda description | `string` | `"Response handler Lambda for processing SQS messages and storing responses"` | no |
| `timeout` | Response handler Lambda timeout in seconds | `number` | `45` | no |
| `memory_size` | Response handler Lambda memory size in MB | `number` | `256` | no |
| `handler_path` | Response handler Lambda handler path | `string` | `"response_handler.handler"` | no |
| `package_path` | Response handler deployment package path (local ZIP or directory). Mutually exclusive with `lambda_package_s3` and `ecr_image_uri` | `string` | `null` | no |
| `package_type` | Response handler deployment type (`LocalZip`, `S3Zip`, or `Image`) | `string` | `"LocalZip"` | no |
| `lambda_package_s3` | S3 object reference for the Lambda ZIP (`{ bucket, key, version_id? }`). Used when `package_type = "S3Zip"`. Set `version_id` (from a versioned bucket) so re-uploading changed code redeploys the function |
| `ecr_image_uri` | Pre-built ECR image URI. Used when `package_type = "Image"`. Mutually exclusive with `package_path` | `string` | `null` | no |
| `layers` | List of Lambda layer ARNs to attach | `list(string)` | `[]` | no |
| `cloudwatch_logs_retention_in_days` | CloudWatch log retention period in days | `number` | `90` | no |
| `environment_variables` | Environment variables for the response handler | `map(string)` | `{}` | no |
| `security_group_id` | Response handler security group ID (queue mode only). If not provided, a new one will be created | `string` | `null` | no |

### Agent Runner Object Structure

| Field | Description | Type | Default | Required |
|-------|-------------|------|---------|----------|
| `function_name` | Agent runner Lambda function name | `string` | `"agent-runner"` | no |
| `function_description` | Agent runner Lambda description | `string` | `"Agent runner Lambda for processing input queue messages"` | no |
| `timeout` | Agent runner Lambda timeout in seconds | `number` | `45` | no |
| `memory_size` | Agent runner Lambda memory size in MB | `number` | `512` | no |
| `handler_path` | Agent runner Lambda handler path | `string` | `"agent_runner.handler"` | no |
| `package_path` | Agent runner deployment package path (local ZIP or directory). Mutually exclusive with `lambda_package_s3` and `ecr_image_uri` | `string` | `null` | no |
| `package_type` | Agent runner deployment type (`LocalZip`, `S3Zip`, or `Image`) | `string` | `"LocalZip"` | no |
| `lambda_package_s3` | S3 object reference for the Lambda ZIP (`{ bucket, key, version_id? }`). Used when `package_type = "S3Zip"`. Set `version_id` (from a versioned bucket) so re-uploading changed code redeploys the function  |
| `ecr_image_uri` | Pre-built ECR image URI. Used when `package_type = "Image"`. Mutually exclusive with `package_path` | `string` | `null` | no |
| `layers` | List of Lambda layer ARNs to attach | `list(string)` | `[]` | no |
| `cloudwatch_logs_retention_in_days` | CloudWatch log retention period in days | `number` | `90` | no |
| `environment_variables` | Environment variables for the agent runner | `map(string)` | `{}` | no |
| `security_group_id` | Agent runner security group ID (queue mode only). If not provided, a new one will be created | `string` | `null` | no |

### Queue Configuration

The root `queue_config` object drives the SQS queues created for queue mode. All fields are optional and the defaults below match the module behavior.

| Field | Description | Type | Default | Required |
|-------|-------------|------|---------|----------|
| `input_queue_name` | Name suffix for the input queue | `string` | `"input-queue"` | no |
| `output_queue_name` | Name suffix for the output queue | `string` | `"output-queue"` | no |
| `input_queue_visibility_timeout` | Visibility timeout for the input queue | `number` | `60` | no |
| `input_queue_max_receive_count` | Maximum receive count before the input queue message is sent to the DLQ | `number` | `3` | no |
| `input_queue_message_retention_seconds` | Message retention period for the input queue | `number` | `300` | no |
| `input_queue_max_message_size` | Maximum message size for the input queue in bytes | `number` | `262144` | no |
| `input_queue_receive_wait_time_seconds` | Long-polling wait time for the input queue | `number` | `0` | no |
| `input_queue_delay_seconds` | Delivery delay for the input queue | `number` | `0` | no |
| `input_queue_create_dlq` | Create a dead-letter queue for the input queue | `bool` | `false` | no |
| `input_queue_dlq_message_retention_seconds` | Message retention period for the input DLQ | `number` | `300` | no |
| `output_queue_visibility_timeout` | Visibility timeout for the output queue | `number` | `60` | no |
| `output_queue_max_receive_count` | Maximum receive count before the output queue message is sent to the DLQ | `number` | `3` | no |
| `output_queue_message_retention_seconds` | Message retention period for the output queue | `number` | `300` | no |
| `output_queue_max_message_size` | Maximum message size for the output queue in bytes | `number` | `262144` | no |
| `output_queue_receive_wait_time_seconds` | Long-polling wait time for the output queue | `number` | `0` | no |
| `output_queue_delay_seconds` | Delivery delay for the output queue | `number` | `0` | no |
| `output_queue_create_dlq` | Create a dead-letter queue for the output queue | `bool` | `false` | no |
| `output_queue_dlq_message_retention_seconds` | Message retention period for the output DLQ | `number` | `300` | no |
| `fifo_queue` | Create FIFO queues instead of standard queues | `bool` | `true` | no |
| `sqs_managed_sse_enabled` | Use SQS-managed server-side encryption | `bool` | `true` | no |
| `kms_master_key_id` | Customer-managed KMS key ARN or ID for SQS encryption when managed SSE is disabled | `string` | `null` | no |
| `kms_data_key_reuse_period_seconds` | Data key reuse period for customer-managed KMS encryption when managed SSE is disabled | `number` | `null` | no |
| `content_based_deduplication` | Enable content-based deduplication for FIFO queues | `bool` | `false` | no |
| `fifo_throughput_limit` | FIFO throughput limit (`perMessageGroupId` or `perQueue`) | `string` | `"perMessageGroupId"` | no |
| `deduplication_scope` | FIFO deduplication scope (`messageGroup` or `queue`) | `string` | `"messageGroup"` | no |
| `enable_producer_access` | Enable producer access policies for the queues | `bool` | `true` | no |
| `producer_arns` | ARNs allowed to send messages to the queues | `list(string)` | `[]` | no |
| `enable_consumer_access` | Enable consumer access policies for the queues | `bool` | `true` | no |
| `consumer_role_arns` | ARNs allowed to consume messages from the queues | `list(string)` | `[]` | no |
| `batch_size` | Lambda batch size for queue event source mappings | `number` | `10` | no |
| `maximum_batching_window_in_seconds` | Maximum time (in seconds) Lambda will wait to gather messages into a batch before triggering the Lambda function | `number` | `0` | no |

**Note**: When `queue_mode = true`, the response handler and agent runner package paths must be provided. The queue configuration defaults can be used as-is, or you can override only the queue names and sizing values you need.

### Security Groups

These three fields live on the `request_handler`, `agent_runner`, and `response_handler` config objects
(see the object-structure tables above) alongside that Lambda's other settings, rather than as
standalone top-level variables, one security group per pipeline stage, mirroring the containerized
module's per-service SG split.

| Field | Object | Description | Type | Default | Required |
|---|---|---|---|---|---|
| `security_group_id` | `request_handler` | Request handler security group ID, also shared by the authorizer and WebSocket connection handler Lambdas. If not provided, a new one will be created | `string` | `null` | no |
| `security_group_id` | `agent_runner` | Agent runner security group ID (queue mode only). If not provided, a new one will be created | `string` | `null` | no |
| `security_group_id` | `response_handler` | Response handler security group ID (queue mode only). If not provided, a new one will be created | `string` | `null` | no |

```hcl
request_handler = {
  package_path      = "./dist/request-handler"
  security_group_id = "sg-0123456789abcdef0"
}

agent_runner = {
  package_path      = "./dist/agent-runner"
  security_group_id = "sg-0123456789abcdef1"
}

response_handler = {
  package_path      = "./dist/response-handler"
  security_group_id = "sg-0123456789abcdef2"
}
```

Each of the three is independent: you may provide any subset of them and let the module create the
rest. Useful when the deploying pipeline can't create security groups (no `ec2:CreateSecurityGroup`),
when org policy disallows the default `0.0.0.0/0` egress these modules create, or when a downstream
resource (e.g. RDS, ElastiCache) already has ingress rules referencing a specific, pre-approved
security group. `agent_runner.security_group_id` and `response_handler.security_group_id` only have an
effect when `queue_mode = true`.

A provided security group must permit the egress its Lambda needs (ElastiCache/Redis, DynamoDB, SQS,
model APIs), since traffic fails at runtime (not at plan/apply) if it doesn't; the module-created SGs
are egress-all:

- `request_handler.security_group_id`: also used by the authorizer and WebSocket connection handler
  Lambdas, since both are part of the same request-handling front door as the request handler.
- `agent_runner.security_group_id`: used by the agent runner Lambda only.
- `response_handler.security_group_id`: used by the response handler Lambda only.

### Cost management

`create_dynamodb_cost_ledger_table = true` provisions the spend ledger that
[cost management](https://kernel.yaala.ai/docs/advanced/cost) uses to enforce per-user budgets when the
gateway cannot report windowed spend itself (LiteLLM `end_user` with a fallback budget). The
gateway and its databases are your own infrastructure; Terraform creates only this table.

- The table gets a policy and an attachment on every Lambda that runs the agent: the request handler
  when `queue_mode = false`, the agent runner when `queue_mode = true`. The policy grants
  `dynamodb:DescribeTable`, `GetItem` and `PutItem` on the table ARN only.
- **Terraform injects only the table name**, never `AK_COST__BUDGETS__LEDGER__TYPE` or any other
  `cost` field (the same rule as `thread.type`). The application's committed `config.yaml` selects
  the ledger:

  ```yaml
  cost:
    gateway:
      type: litellm
      base_url: https://litellm.internal.example.com
    attribution:
      type: end_user
    budgets:
      default: {amount: 5, currency: USD, period: monthly}
      ledger:
        type: dynamodb
  ```

  Set the flag only together with this block. Without a `cost` block, the injected table name alone
  materialises one, which then fails validation for its missing `gateway`: the Lambda fails at
  startup, loudly, never silently.
- **Gateway credentials need no Terraform change.** With `ssm_enabled = true` and
  `secret.provider.type: aws_ssm`, they resolve from SSM Parameter Store. Create these as
  `SecureString`: `/ak/<prefix>/cost_gateway_api_key`, `/ak/<prefix>/cost_gateway_admin_key` (when
  usage reads need a separate key) and, for Agentgateway, `/ak/<prefix>/agw_db_url`.
- **Network**: the agent-running Lambdas must reach the gateway's `base_url` (and the Agentgateway
  database, when used) through the existing VPC and NAT. Open the gateway's security group to their
  security groups (see [Security Groups](#security-groups)).

## 📤 Outputs

| Name | Description |
|------|-------------|
| `agent_invoke_url` | Invoke URL for the agent chat endpoint |
| `authorizer_status` | Status message indicating whether the authorizer Lambda will be created |
| `request_handler_security_group_id` | Security group ID used for the request handler Lambda (also used by the authorizer and WebSocket connection handler Lambdas; created or provided) |
| `agent_runner_security_group_id` | Security group ID used for the agent runner Lambda (created or provided; returns null when `queue_mode = false`) |
| `response_handler_security_group_id` | Security group ID used for the response handler Lambda (created or provided; returns null when `queue_mode = false`) |
| `request_handler_lambda_function_arn` | ARN of the request-handler Lambda function |
| `request_handler_lambda_function_name` | Name of the request-handler Lambda function |
| `request_handler_lambda_function_invoke_arn` | Invoke ARN for API Gateway integration |
| `request_handler_lambda_role_arn` | ARN of the request-handler Lambda execution role |
| `request_handler_lambda_role_name` | Name of the request-handler Lambda execution role |
| `api_gateway_id` | API Gateway REST API ID |
| `api_gateway_stage_name` | API Gateway stage name |
| `api_gateway_execution_arn` | Execution ARN of the API Gateway REST API |
| `api_gateway_cloudwatch_log_group_arn` | ARN of the CloudWatch log group for API Gateway |
| `api_gateway_cloudwatch_log_group_name` | Name of the CloudWatch log group for API Gateway |
| `response_handler_lambda_function_arn` | ARN of the response handler Lambda function (returns null when `queue_mode = false`) |
| `response_handler_lambda_function_name` | Name of the response handler Lambda function (returns null when `queue_mode = false`) |
| `response_handler_lambda_function_invoke_arn` | Invoke ARN of the response handler Lambda function (returns null when `queue_mode = false`) |
| `response_handler_lambda_role_arn` | ARN of the response handler Lambda execution role (returns null when `queue_mode = false`) |
| `response_handler_lambda_role_name` | Name of the response handler Lambda execution role (returns null when `queue_mode = false`) |
| `agent_runner_lambda_function_arn` | ARN of the agent runner Lambda function (returns null when `queue_mode = false`) |
| `agent_runner_lambda_function_name` | Name of the agent runner Lambda function (returns null when `queue_mode = false`) |
| `agent_runner_lambda_function_invoke_arn` | Invoke ARN of the agent runner Lambda function (returns null when `queue_mode = false`) |
| `schedule_group_name` | EventBridge Scheduler schedule-group name (null unless `enable_scheduling`) |
| `schedule_group_arn` | EventBridge Scheduler schedule-group ARN (null unless `enable_scheduling`) |
| `scheduler_execution_role_arn` | ARN of the role Scheduler assumes to deliver triggers to the Input Queue (null unless `enable_scheduling`) |
| `schedule_table_name` | DynamoDB schedule store table name (null unless `create_dynamodb_schedule_table`) |
| `schedule_table_arn` | DynamoDB schedule store table ARN (null unless `create_dynamodb_schedule_table`) |
| `cost_ledger_table_name` | DynamoDB cost spend-ledger table name (null unless `create_dynamodb_cost_ledger_table`) |
| `cost_ledger_table_arn` | DynamoDB cost spend-ledger table ARN (null unless `create_dynamodb_cost_ledger_table`) |
| `agent_runner_lambda_role_arn` | ARN of the agent runner Lambda execution role (returns null when `queue_mode = false`) |
| `agent_runner_lambda_role_name` | Name of the agent runner Lambda execution role (returns null when `queue_mode = false`) |
| `input_queue_arn` | ARN of the input SQS queue (returns null when `queue_mode = false`) |
| `input_queue_url` | URL of the input SQS queue (returns null when `queue_mode = false`) |
| `input_queue_name` | Name of the input SQS queue (returns null when `queue_mode = false`) |
| `input_dlq_arn` | ARN of the input SQS dead-letter queue (returns null when `queue_mode = false`) |
| `input_dlq_url` | URL of the input SQS dead-letter queue (returns null when `queue_mode = false`) |
| `output_queue_arn` | ARN of the output SQS queue (returns null when `queue_mode = false`) |
| `output_queue_url` | URL of the output SQS queue (returns null when `queue_mode = false`) |
| `output_queue_name` | Name of the output SQS queue (returns null when `queue_mode = false`) |
| `output_dlq_arn` | ARN of the output SQS dead-letter queue (returns null when `queue_mode = false`) |
| `output_dlq_url` | URL of the output SQS dead-letter queue (returns null when `queue_mode = false`) |
| `websocket_api_endpoint_url` | WebSocket API endpoint URL (returns null when `execution_mode` is not `async`) |
| `websocket_api_id` | WebSocket API ID (returns null when `execution_mode` is not `async`) |
| `websocket_api_execution_arn` | WebSocket API execution ARN (returns null when `execution_mode` is not `async`) |
| `websocket_api_stage_name` | WebSocket API stage name (returns null when `execution_mode` is not `async`) |
| `websocket_api_stage_arn` | WebSocket API stage ARN (returns null when `execution_mode` is not `async`) |
| `websocket_connection_table_name` | DynamoDB table name for WebSocket connection mapping (returns null when `execution_mode` is not `async`) |
| `websocket_connection_table_arn` | DynamoDB table ARN for WebSocket connection mapping (returns null when `execution_mode` is not `async`) |
| `websocket_cloudwatch_log_group_arn` | ARN of the CloudWatch log group for WebSocket API (returns null when `execution_mode` is not `async`) |
| `websocket_cloudwatch_log_group_name` | Name of the CloudWatch log group for WebSocket API (returns null when `execution_mode` is not `async`) |
| `ws_connection_handler_lambda_function_arn` | ARN of the WebSocket connection handler Lambda function (returns null when `execution_mode` is not `async`) |
| `ws_connection_handler_lambda_function_name` | Name of the WebSocket connection handler Lambda function (returns null when `execution_mode` is not `async`) |
| `ws_connection_handler_lambda_function_invoke_arn` | Invoke ARN of the WebSocket connection handler Lambda function (returns null when `execution_mode` is not `async`) |
| `ws_connection_handler_lambda_role_arn` | ARN of the WebSocket connection handler Lambda execution role (returns null when `execution_mode` is not `async`) |
| `ws_connection_handler_lambda_role_name` | Name of the WebSocket connection handler Lambda execution role (returns null when `execution_mode` is not `async`) |

## ✨ Features

### ⚡ Lambda Configuration

**Multiple Deployment Methods**:
- **LocalZip**: Deploy from local ZIP file (< 50 MB)
- **S3Zip**: Deploy from S3 bucket with optional code signing (use a versioned bucket + `version_id` so code updates redeploy)
- **Image**: Deploy from ECR container image (up to 10 GB)

**Automatic Runtime Selection**:
- `module_type = "python"` → Python 3.12 runtime
- `module_type = "nodejs"` → Node.js 22.x runtime

**Resource Optimization**:
- Memory: 128 MB to 10,240 MB (in 1 MB increments)
- Timeout: 1 to 900 seconds (15 minutes)
- CPU scales automatically with memory

### 🌐 API Gateway Integration

**Structured Endpoint Path**:
```
https://{api-id}.execute-api.{region}.amazonaws.com/{stage}/api/{version}/{endpoint}
```

**Example**: `/api/v1/chat`

**Features**:
- REST API Gateway with Lambda proxy integration
- Stage name: `agents` (production-ready)
- `gateway_endpoints` path values are validated and the module creates up to three resource levels per endpoint
- CORS support configurable
- Custom domain support compatible
- **Custom Authorizer**: Lambda-based request authorization with configurable TTL

### 📦 Queue Mode Architecture

When `queue_mode = true`, the module adds an asynchronous queue-driven path alongside the API Gateway entrypoint.

**What gets created**:
- Input and output SQS queues
- An agent runner Lambda that consumes the input queue
- A response handler Lambda that consumes the output queue
- Event source mappings for both queue consumers

**Execution modes**:
- `rest_sync`: synchronous REST requests
- `rest_async`: chat path will have a POST and GET method, POST method would be to send the request, GET method is to get the response for that request (by `request_id`) via polling
- `async`: WebSocket API; with `message_type` unset or `"complete"`, the full response is delivered in one `CHAT_RESPONSE` message after the agent finishes; with `message_type = "delta"`, it is streamed as one `STREAM_CHUNK` message per chunk, ending with `done: true`

`execution_mode = "stream"` was removed: use `execution_mode = "async"` with `message_type = "delta"`.

**Operational rules**:
- Input queue visibility timeout must be greater than or equal to the agent runner timeout
- Output queue visibility timeout must be greater than or equal to the response handler timeout
- FIFO queues are enabled by default, with explicit deduplication controls available when needed

### 🔌 WebSocket API Architecture

When `execution_mode = "async"`, the module creates a WebSocket API Gateway for real-time bidirectional communication.

**What gets created**:
- WebSocket API Gateway with route selection based on `request.body.route`
- Predefined routes: `$connect`, `$disconnect`, `$default`, and configurable chat route (default: `chat`)
- Support for custom routes via `ws_routes` variable
- Connection handler Lambda for `$connect` and `$disconnect` routes
- Routes handler Lambda for `$default` and custom routes (e.g., `chat`)
- DynamoDB table for storing user-to-connection-id mappings
- Global Secondary Index (GSI) for `connection_id` lookups
- Optional TTL for automatic cleanup of stale connections
- CloudWatch log groups and stage logging

**WebSocket API features**:
- Real-time bidirectional communication (`message_type = "complete"`: full response; `message_type = "delta"`: one chunk per stream event)
- Connection lifecycle management
- DynamoDB-backed connection mapping
- Route-based message routing
- Configurable logging and metrics
- Support for custom routes beyond the default

**Important notes**:
- When `execution_mode = "async"`, the `authorizer` must be null: the API Gateway authorizer is not used; authentication is handled by the connection handler Lambda
- The connection handler authenticates the `$connect` token through the identity provider in the application's `config.yaml` (packaged with it) and keys the connection by the principal's subject
- `ws_connection_handler.package_path` is required when `execution_mode` is `async`
- Only LocalZip package type is supported for the WebSocket connection handler
- The WebSocket API uses `$request.body.route` for route selection
- The default chat route name can be customized via `ws_chat_route` variable
- Additional custom routes can be defined via `ws_routes` variable (allowed only in `async` mode)
- Route names must contain only alphanumeric characters, hyphens (`-`), and underscores (`_`)
- Route names cannot contain `/` and cannot be empty or whitespace-only
- `create_dynamodb_response_store`, `create_redis_response_store` and `create_valkey_response_store` must be `false` in WebSocket mode (Terraform validation enforces this)

**WebSocket Connection Table Schema**:

The DynamoDB table (`websocket_connections`) stores user-to-connection mappings:

- **Partition Key**: `user_id` (String) - the authenticated principal's subject
- **Sort Key**: `connection_id` (String) - WebSocket connection ID
- **GSI**: `connection_id-index` - Allows lookups by connection_id
- **TTL Attribute**: `expiry_time` - Optional timestamp for automatic cleanup

### 💾 Multi-Storage Support

The module supports the current OAK storage wiring for both session state and response persistence.

**Available storage options**:
- Redis session memory via `create_redis_cluster`
- Redis response storage via `create_redis_response_store`
- Redis multimodal memory via `create_redis_cluster` and environmental variables *(more details in OAK Docs in Multimodal section)*
- Valkey session memory via `create_valkey_cluster` (also requires `session.type: valkey` in `config.yaml`)
- Valkey response storage via `create_valkey_response_store` (also requires `execution.response_store.type: valkey` in `config.yaml`)
- DynamoDB session memory via `create_dynamodb_memory_table`
- DynamoDB multimodal memory via `create_dynamodb_multimodal_memory_table`
- DynamoDB response storage via `create_dynamodb_response_store`

**Behavior notes**:
- Redis and DynamoDB response storage are mutually exclusive
- DynamoDB-backed response storage uses a session-aware table layout with a `session_id` secondary index
- Multimodal memory is stored separately from the core session store

### 🔒 Security Features

- **IAM Roles**: Automatic Lambda execution role creation
- **CloudWatch Logs**: 90-day retention by default
- **Code Signing**: Optional for production deployments
- **VPC Support**: Compatible with VPC-based Lambda
- **Encryption**: KMS encryption support for environment variables
- **Authorization**: Lambda-based API Gateway authorizer; the framework's `APIGatewayAuthorizer` authenticates every request through the application's identity provider

### 🏷️ Naming Conventions

Resources follow consistent naming:
- Lambda Function: `{prefix}-{function_name}`
- Authorizer Lambda: `{prefix}-{authorizer.function_name}`
- API Gateway: `{prefix}-api`
- CloudWatch Logs: `/aws/lambda/{function_name}`

## 🎯 Best Practices

### 1. Right-Size Your Functions

```hcl
# Light API calls
memory_size = 256
timeout     = 10

# Data processing
memory_size = 1024
timeout     = 60

# Heavy compute
memory_size = 3008
timeout     = 300
```

### 2. Use Layers for Dependencies

```hcl
# Separate dependencies into layers
# Benefits: Faster deployments, shared libraries, smaller function packages

module "api_function" {
  # ... other config
  package_path = "function-only.zip"  # Small, code only
  layers = [
    aws_lambda_layer_version.dependencies.arn,
    aws_lambda_layer_version.utilities.arn
  ]
}
```

### 3. Environment-Specific Configuration

```hcl
locals {
  config = {
    dev = {
      memory_size = 256
      timeout     = 30
      is_production = false
    }
    prod = {
      memory_size = 1024
      timeout     = 60
      is_production = true
    }
  }
  env_config = local.config[var.environment]
}

module "api" {
  # ... other config
  memory_size   = local.env_config.memory_size
  timeout       = local.env_config.timeout
  is_production = local.env_config.is_production
}
```

### 4. Production Checklist

✅ Enable code signing (`is_production = true`)  
✅ Use appropriate memory and timeout  
✅ Configure CloudWatch alarms  
✅ Enable X-Ray tracing  
✅ Set up proper IAM policies  
✅ Use environment variables for config  
✅ Implement error handling  
✅ Test with realistic load  

## 📊 Performance Tuning

### Memory and Cost Optimization

| Memory (MB) | vCPU | Cost/ms (US East) | Use Case |
|-------------|------|-------------------|----------|
| 128 | 0.08 | $0.0000000021 | Simple APIs |
| 512 | 0.33 | $0.0000000083 | Standard APIs |
| 1024 | 0.58 | $0.0000000167 | Data processing |
| 3008 | 1.75 | $0.0000000500 | CPU-intensive |
| 10240 | 6.00 | $0.0000001700 | Heavy compute |

**Tip**: More memory = more CPU = faster execution = potentially lower cost!

### Cold Start Optimization

1. **Minimize Package Size**: Use layers, exclude dev dependencies
2. **Provisioned Concurrency**: For latency-sensitive APIs (additional cost)
3. **Keep Warm**: CloudWatch Events ping for critical functions
4. **Language Choice**: Node.js/Python typically faster cold starts than Java/.NET

## 🔧 Common Patterns

### Multi-Endpoint API

```hcl
# Chat endpoint
module "chat_api" {
  source = "yaalalabs/ak-serverless/aws"
  
  prefix         = "chat"
  function_name  = "handler"
  agent_endpoint = "chat"
  api_version    = "v1"
  # ... other config
}

# Process endpoint
module "process_api" {
  source = "yaalalabs/ak-serverless/aws"
  
  prefix         = "process"
  function_name  = "handler"
  agent_endpoint = "process"
  api_version    = "v1"
  # ... other config
}

# Results in:
# /api/v1/chat
# /api/v1/process
```

### Event-Driven Architecture

```hcl
module "event_processor" {
  source = "yaalalabs/ak-serverless/aws"
  
  # ... basic config
  
  event_source_mapping = [
    {
      event_source_arn = aws_sqs_queue.tasks.arn
      batch_size       = 10
    }
  ]
}
```

### Versioned APIs

```hcl
# V1 API
module "api_v1" {
  source      = "yaalalabs/ak-serverless/aws"
  prefix      = "api"
  api_version = "v1"
  # ... config
}

# V2 API (backward compatible)
module "api_v2" {
  source      = "yaalalabs/ak-serverless/aws"
  prefix      = "api"
  api_version = "v2"
  # ... config with new features
}
```

### Async Processing with Queue Mode

```hcl
module "async_api" {
  source = "yaalalabs/ak-serverless/aws"

  region               = "us-west-2"
  prefix               = "myapp-prod"
  product_display_name  = "Async API"

  module_type          = "python"

  request_handler = {
    function_name        = "handler"
    function_description = "Main API handler"
    handler_path         = "app.lambda_handler"
    package_type         = "LocalZip"
    package_path         = "${path.module}/dist/function.zip"
    environment_variables = {
      ENVIRONMENT = "production"
    }
  }

  queue_mode = true
  execution_mode = "rest_async"

  response_handler = {
    package_path = "${path.module}/dist/response-handler.zip"
    ...
  }

  agent_runner = {
    package_path = "${path.module}/dist/agent-runner.zip"
    ...
  }

  queue_config = {
    input_queue_name  = "chat-input"
    output_queue_name = "chat-output"
    ...
  }

  create_redis_response_store = true
  create_dynamodb_multimodal_memory_table = true

  api_version    = "v1"
  agent_endpoint = "chat"
}
```

Swap `create_redis_response_store = true` for `create_dynamodb_response_store = true` (DynamoDB) or `create_valkey_response_store = true` (Valkey) if you want a different response store backend. At most one of the three may be `true`. For Valkey, also set `execution.response_store.type: valkey` in `config.yaml`.

## 🔐 Custom Authorizer Configuration

The module supports a Lambda-based API Gateway authorizer. The authorizer Lambda runs the framework's `APIGatewayAuthorizer` (`handler = APIGatewayAuthorizer().handle`, the whole file), which authenticates every request's bearer token through the identity provider named by the `identity` block in the `config.yaml` packaged beside it (`static`, `oidc` for Auth0, Keycloak, Okta or any OpenID Connect issuer, `cognito`, `entra`, `firebase`, or a dotted path to your own provider); an accepted token yields an Allow policy whose context carries the principal for the request handler, a refused, expired or malformed token a 401 (the authorizer raises `Unauthorized`), and a request with no token a Deny (403). There is no validator code to write, and the module's contract is unchanged: `handler_path` names your entry point and `package_path` your package.

Auth0 needs no provider of its own: it is an `oidc` configuration (the tenant's issuer with the trailing slash, the API identifier as the audience), with the `auth` extra in the authorizer package. See [Identity and Access](https://kernel.yaala.ai/docs/next/advanced/identity-and-access) for the block.

### Authorizer Setup

The authorizer is configured using a single `authorizer` object that contains all the necessary settings:

```hcl
authorizer = {
  description           = "API Gateway Lambda Authorizer"  # Optional, defaults to this value
  function_name         = "api-authorizer"                 # Required
  handler_path          = "auth.handler"                   # Required
  package_path          = "./dist/auth.zip"                # Required: holds auth.py and config.yaml
  package_type          = "LocalZip"                       # Required
  result_ttl_in_seconds = 0                                # Optional, defaults to 150
  environment_variables = {                                # Optional, defaults to {}
    DEMO_AUTH_TOKEN = var.demo_auth_token                  # what the identity provider needs (static credential; none for oidc)
  }
}
```

**Required Fields**:
- `function_name` - Name for the authorizer Lambda function
- `handler_path` - Path to the authorizer Lambda handler (e.g., `auth.handler`)
- `package_type` - Deployment type (`Image`, `LocalZip`, or `S3Zip`)
- `package_path` - Path to authorizer deployment package

**Optional Authorizer Fields:**
- `description` - Description for authorizer Lambda function (default: "API Gateway Lambda Authorizer")
- `result_ttl_in_seconds` - Cache TTL for authorizer results (default: 150)
- `timeout` - Authorizer Lambda timeout in seconds (default: 30)
- `memory_size` - Authorizer Lambda memory size in MB (default: 128)
- `layers` - List of Lambda layer ARNs to attach (default: [])
- `environment_variables` - Environment variables for authorizer Lambda

**Note**: The authorizer infrastructure will only be created if the `authorizer` object is provided and all required fields are present. If any required field is missing, no authorizer will be created and your endpoints will be publicly accessible.

## 🔍 Troubleshooting

### Lambda Function Fails to Deploy

**Issue**: Package too large
```
Error: Unzipped size must be smaller than...
```

**Solutions**:
1. Use layers for dependencies
2. Remove unnecessary files (tests, docs)
3. Use container images for > 250 MB
4. Optimize dependencies (use `--production` flag)

### API Gateway 502 Errors

**Issue**: Lambda timeout or error
```
{"message": "Internal server error"}
```

**Solutions**:
1. Check CloudWatch Logs:
   ```bash
   aws logs tail /aws/lambda/function-name --follow
   ```
2. Increase timeout if processing takes longer
3. Check Lambda function returns proper response format
4. Verify IAM permissions

### Cold Start Latency

**Issue**: First request slow

**Solutions**:
```hcl
# Option 1: Provisioned Concurrency
resource "aws_lambda_provisioned_concurrency_config" "api" {
  function_name                     = module.api.lambda_function_name
  provisioned_concurrent_executions = 2
  qualifier                         = aws_lambda_alias.live.name
}

# Option 2: Keep-warm ping
resource "aws_cloudwatch_event_rule" "keep_warm" {
  name                = "keep-lambda-warm"
  schedule_expression = "rate(5 minutes)"
}

resource "aws_cloudwatch_event_target" "lambda" {
  rule      = aws_cloudwatch_event_rule.keep_warm.name
  target_id = "KeepWarm"
  arn       = module.api.lambda_function_arn
  input     = jsonencode({ "warmer": true })
}
```

### Environment Variables Not Working

**Issue**: Function can't read environment variables

**Solution**: Verify configuration:
```hcl
module "api" {
  # ... other config
  environment_variables = {
    DB_HOST = "database.example.com"
    API_KEY = var.api_key  # From secrets manager
  }
}
```

Access in code:
```python
import os
db_host = os.environ.get('DB_HOST')
```

## 💰 Cost Optimization

### Estimate Monthly Costs

```python
# Example: 1M requests/month, 512MB, 200ms avg
requests = 1_000_000
memory_mb = 512
duration_ms = 200

# Free tier: 1M requests, 400,000 GB-seconds
billable_requests = max(0, requests - 1_000_000)
gb_seconds = (requests * memory_mb / 1024 * duration_ms / 1000)
billable_gb_seconds = max(0, gb_seconds - 400_000)

cost_requests = billable_requests * 0.0000002  # $0.20 per 1M
cost_compute = billable_gb_seconds * 0.0000166667  # $0.0000166667 per GB-second

total = cost_requests + cost_compute
print(f"Estimated monthly cost: ${total:.2f}")
```

### Tips:
1. **Right-size memory**: Test different configurations
2. **Reduce timeout**: Don't set higher than needed
3. **Optimize code**: Faster execution = lower cost
4. **Use layers**: Reduce deployment package processing
5. **Cache responses**: API Gateway caching available

## 📚 Additional Resources

- [AWS Lambda Documentation](https://docs.aws.amazon.com/lambda/)
- [API Gateway Documentation](https://docs.aws.amazon.com/apigateway/)
- [Lambda Pricing Calculator](https://aws.amazon.com/lambda/pricing/)
- [Lambda Best Practices](https://docs.aws.amazon.com/lambda/latest/dg/best-practices.html)

## 🔗 Related Modules

- [Lambda Package Module](../common/modules/lambda-package/) - For managing Lambda packages in S3
- [ECR Module](../common/modules/ecr/) - For container-based deployments
- [VPC Module](../common/modules/vpc/) - For VPC-enabled Lambda functions
- [S3 Module](../common/modules/s3/) - For Lambda package storage

---

**Note**: This module automatically creates IAM roles, CloudWatch log groups, and API Gateway resources. Ensure your AWS credentials have sufficient permissions to create these resources.

## License

Unless otherwise specified, all content, including all source code files and documentation files in this repository are:

Copyright (c) 2025-2026 Yaala Labs.

Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with the License. You may obtain a copy of the License at

http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the specific language governing permissions and limitations under the License.