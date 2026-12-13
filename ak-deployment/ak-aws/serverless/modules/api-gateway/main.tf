# The REST API is one OpenAPI document passed as the `body` of the REST API, the same approach as the ECS module
# (ak-aws/containerized/api_gateway.tf). A route of any depth is one entry in `paths`; nothing here limits its length.
locals {
  # As given, not trimmed: the router (router/common.py) and agent_invoke_url (outputs.tf) build the same prefix
  # untrimmed, and all three must agree.
  base_path = "/${var.api_base_path}/${var.api_version}"

  routes = [for ep in var.endpoints : {
    path      = "${local.base_path}/${trim(trimspace(ep.path), "/")}"
    method    = upper(ep.method)
    authorize = ep.authorize
  }]

  # Grouped (...) so a duplicate becomes a precondition error that names it, not "Duplicate object key".
  routes_by_key  = { for r in local.routes : "${r.method} ${r.path}" => r... }
  duplicate_keys = [for k, rs in local.routes_by_key : k if length(rs) > 1]

  authorizer_name = var.create_authorizer ? "${var.prefix}-${var.authorizer.function_name}" : null

  operations = {
    for key, rs in local.routes_by_key : key => merge(
      {
        operationId = "${replace(lower(rs[0].method), "any", "any-method")}-${replace(trim(rs[0].path, "/"), "/", "-")}"
        parameters = [
          for name in [for m in regexall("\\{([A-Za-z0-9_-]+)\\+?\\}", rs[0].path) : m[0]] :
          { name = name, in = "path", required = true, schema = { type = "string" } }
        ]
        responses = { "200" = { description = "Success" } }
        "x-amazon-apigateway-integration" = {
          type                = "aws_proxy"
          httpMethod          = "POST"
          uri                 = var.lambda_function_invoke_arn
          passthroughBehavior = "when_no_match"
        }
      },
      var.create_authorizer && rs[0].authorize ? { security = [{ (local.authorizer_name) = [] }] } : {}
    )
  }

  method_key = {
    for key, rs in local.routes_by_key :
    key => rs[0].method == "ANY" ? "x-amazon-apigateway-any-method" : lower(rs[0].method)
  }

  paths = {
    for path in distinct([for r in local.routes : r.path]) :
    path => merge([for key, rs in local.routes_by_key : { (local.method_key[key]) = local.operations[key] } if rs[0].path == path]...)
  }

  # The Lambda authorizer, moved from aws_api_gateway_authorizer: an import in "overwrite" mode deletes anything
  # not in the document, so it has to be in the document.
  components = var.create_authorizer ? {
    components = {
      securitySchemes = {
        (local.authorizer_name) = {
          type                           = "apiKey" # required by OpenAPI 3; API Gateway uses identitySource below
          name                           = "Authorization"
          in                             = "header"
          "x-amazon-apigateway-authtype" = "custom"
          "x-amazon-apigateway-authorizer" = {
            type          = "request"
            authorizerUri = var.authorizer_lambda_function_invoke_arn
            # REST API answers 401 without calling the authorizer when a listed identity source is missing,
            # whatever the TTL. With caching off, list only context values so header-less webhook deliveries
            # (Slack, ...) reach the authorizer's bypass; the authorizer reads Authorization from the event itself.
            identitySource               = var.authorizer.result_ttl_in_seconds == 0 ? "context.resourcePath,context.httpMethod" : "method.request.header.Authorization,context.resourcePath,context.httpMethod"
            authorizerResultTtlInSeconds = var.authorizer.result_ttl_in_seconds
          }
        }
      }
    }
  } : {}

  gateway_responses = {
    UNAUTHORIZED = {
      statusCode        = "401"
      responseTemplates = { "application/json" = jsonencode({ message = "Authentication failed: invalid or missing credentials." }) }
    }
    ACCESS_DENIED = {
      statusCode        = "403"
      responseTemplates = { "application/json" = jsonencode({ message = "Authentication failed: access denied." }) }
    }
  }

  openapi_spec_json = jsonencode(merge(
    {
      openapi                                 = "3.0.1"
      info                                    = { title = "${var.product_display_name} API", description = "[${var.prefix}] ${var.product_display_name} REST API", version = var.api_version }
      paths                                   = local.paths
      "x-amazon-apigateway-gateway-responses" = local.gateway_responses
    },
    local.components,
  ))
}

# API Gateway REST API
resource "aws_api_gateway_rest_api" "rest_api" {
  name        = "${var.prefix}-rest-api-${var.region}"
  description = "[${var.prefix}] ${var.product_display_name} REST API"
  body        = local.openapi_spec_json

  # The body is the whole definition: "overwrite" makes every apply converge on it.
  put_rest_api_mode = "overwrite"

  endpoint_configuration { types = ["REGIONAL"] }
  tags = var.tags

  lifecycle {
    precondition {
      condition     = length(local.duplicate_keys) == 0
      error_message = "Two routes share a method and path: ${join(", ", local.duplicate_keys)}. Routes come from agent_endpoint (POST, and GET in rest_polling), gateway_endpoints, and /a2a or /mcp when enable_a2a_server or enable_mcp_server is set. Remove or rename one of them."
    }
  }
}

# The previous resource-per-route layout. Forgotten, not destroyed: the import replaces the whole API definition, and a
# delete of an old resource issued after it could remove part of the new one.
removed {
  from = aws_api_gateway_resource.api
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_resource.version
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_resource.main
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_resource.sub
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_resource.child
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_method.endpoint
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_integration.endpoint
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_authorizer.lambda_authorizer
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_gateway_response.unauthorized
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_gateway_response.access_denied
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_resource.protocol
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_resource.protocol_proxy
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_method.protocol
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_method.protocol_proxy
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_integration.protocol
  lifecycle {
    destroy = false
  }
}

removed {
  from = aws_api_gateway_integration.protocol_proxy
  lifecycle {
    destroy = false
  }
}

# Lambda permission for API Gateway
resource "aws_lambda_permission" "endpoint" {
  action        = "lambda:InvokeFunction"
  function_name = var.lambda_function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.rest_api.execution_arn}/*/*"
}

# The deployment the old resource-per-route layout created. Forgotten, not destroyed: it depends on the forgotten
# resources above, and destroying it in the same apply forms a cycle with them (forget them, update the REST API,
# create the new deployment, destroy this one). It stays in the REST API, unused once the stage moves to "rest".
removed {
  from = aws_api_gateway_deployment.deployment
  lifecycle {
    destroy = false
  }
}

# API Gateway Deployment ("rest", as in the ECS module: a new address, so the old deployment is forgotten above)
resource "aws_api_gateway_deployment" "rest" {
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  triggers    = { redeployment = sha1(local.openapi_spec_json) }
  lifecycle {
    create_before_destroy = true
  }
}

# CloudWatch Log Group for API Gateway (only when access logging is enabled)
resource "aws_cloudwatch_log_group" "api_gateway" {
  count             = var.enable_api_gateway_logs ? 1 : 0
  name              = "/aws/api-gateway/${var.prefix}-rest-api"
  retention_in_days = 90
  kms_key_id        = var.cloudwatch_kms_key_arn
}

# API Gateway Stage
resource "aws_api_gateway_stage" "stage" {
  deployment_id = aws_api_gateway_deployment.rest.id
  rest_api_id   = aws_api_gateway_rest_api.rest_api.id
  stage_name    = "agents"

  variables = {
    api_base_path  = var.api_base_path
    api_version    = var.api_version
    agent_endpoint = var.agent_endpoint
  }

  dynamic "access_log_settings" {
    for_each = var.enable_api_gateway_logs ? [1] : []
    content {
      destination_arn = aws_cloudwatch_log_group.api_gateway[0].arn
      format = jsonencode({
        requestId               = "$context.requestId"
        sourceIp                = "$context.identity.sourceIp"
        requestTime             = "$context.requestTime"
        protocol                = "$context.protocol"
        httpMethod              = "$context.httpMethod"
        resourcePath            = "$context.resourcePath"
        routeKey                = "$context.routeKey"
        status                  = "$context.status"
        responseLength          = "$context.responseLength"
        integrationErrorMessage = "$context.integrationErrorMessage"
      })
    }
  }
}

# Lambda permission for authorizer (conditional)
resource "aws_lambda_permission" "allow_apigw_authorizer" {
  count         = var.create_authorizer ? 1 : 0
  statement_id  = "AllowAPIGatewayInvokeAuthorizer"
  action        = "lambda:InvokeFunction"
  function_name = var.authorizer_lambda_function_name
  principal     = "apigateway.amazonaws.com"

  # REST API
  source_arn = "${aws_api_gateway_rest_api.rest_api.execution_arn}/authorizers/*"
}
