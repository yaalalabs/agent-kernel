# API Gateway Module

This module creates the REST API Gateway used by the serverless deployment and wires it to the request handler Lambda.

This is an internal submodule used by the root serverless stack in `state.tf`; the example below shows wiring, not an independent deployment entrypoint.

## What It Does

- Creates a regional REST API
- Builds the REST API from one OpenAPI document (`body`, `put_rest_api_mode = "overwrite"`): every route is `/<api_base_path>/<api_version>/<path>`, with any number of segments
- Routes with `authorize = false` (A2A and MCP `{proxy+}` routes) carry no authorizer
- Optionally defines a Lambda authorizer and the 401/403 gateway responses in the same document
- Creates CloudWatch log groups and stage logging

## Example Wiring

```hcl
module "api_gateway" {
  source = "./modules/api-gateway"

  region              = "us-east-1"
  prefix              = "agent-kernel-dev"
  product_display_name = "Agent Kernel"
  api_base_path       = "api"
  api_version         = "v1"
  agent_endpoint      = "chat"

  lambda_function_name    = module.request_handler.lambda_function_name
  lambda_function_invoke_arn = module.request_handler.lambda_function_invoke_arn

  endpoints = [
    { path = "chat", method = "POST" },
    { path = "health", method = "GET" }
  ]
}
```

## Inputs

| Name | Description |
|------|-------------|
| `region` | AWS region |
| `prefix` | Prefix applied to every resource name (e.g. `myapp-dev-chat`) |
| `product_display_name` | Human-readable product name |
| `api_base_path` | Base path segment under the API root |
| `api_version` | Version segment under the base path |
| `agent_endpoint` | Primary agent endpoint path |
| `lambda_function_invoke_arn` | Request handler invoke ARN |
| `lambda_function_name` | Request handler Lambda name |
| `endpoints` | Routes to serve (`path`, `method`, and `authorize`, default `true`) |
| `authorizer` | Optional authorizer configuration |
| `create_authorizer` | Whether to create the authorizer |
| `enable_api_gateway_logs` | Create the CloudWatch log group and enable stage access logging (default `false`) |
| `cloudwatch_kms_key_arn` | Optional CloudWatch log encryption key |
| `tags` | Resource tags |

## Outputs

| Name | Description |
|------|-------------|
| `api_gateway_rest_api_id` | REST API ID |
| `api_gateway_execution_arn` | API execution ARN |
| `api_gateway_stage_name` | Stage name |
| `api_gateway_stage_invoke_url` | Stage invoke URL |
| `agent_invoke_url` | Full invoke URL for the agent endpoint |
| `api_gateway_deployment_id` | Deployment ID |
| `api_gateway_cloudwatch_log_group_arn` | CloudWatch log group ARN |
| `api_gateway_cloudwatch_log_group_name` | CloudWatch log group name |

## Notes

- A path may have any number of segments. Two routes with the same method and path fail the plan.
- Earlier versions created one `aws_api_gateway_resource` per path level. Those addresses are listed in `removed` blocks with `destroy = false`, so an upgrade forgets them instead of deleting them.
- When an authorizer is enabled, every route uses it except those with `authorize = false` (A2A and MCP): the Lambda behind them authenticates the bearer token itself, as the ECS deployment does. The A2A and MCP route templates (`/a2a`, `/a2a/{proxy+}`, `/mcp`, `/mcp/{proxy+}`) are the keys the application registers with `Lambda.register` (`ProtocolPaths.ROUTES`).
- Access logging is opt-in via `enable_api_gateway_logs` (default `false`). When `false`, no CloudWatch log group is created and the stage has no `access_log_settings`.
- Enabling access logging requires the account-level API Gateway CloudWatch role (`aws_api_gateway_account`), which the parent module provisions via `shared-api-gateway-resources` only when `enable_api_gateway_logs` is `true`.
- `aws_api_gateway_account` is a **singleton per AWS account + region**. If more than one deployment in the same account/region enables logging, they will contend over this resource. Disabling the toggle after it was enabled **destroys** the account role, which can affect other REST APIs in the account that depend on it.