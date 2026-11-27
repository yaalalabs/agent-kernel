# Locals for endpoint processing
locals {
  normalized_endpoints = [
    for ep in var.endpoints : {
      parts  = split("/", trim(ep.path, "/"))
      method = ep.method
    }
  ]
  converted_endpoints = [
    for ep in local.normalized_endpoints : {
      mainpath  = ep.parts[0]
      subpath   = length(ep.parts) > 1 ? ep.parts[1] : ""
      childpath = length(ep.parts) > 2 ? ep.parts[2] : ""
      method    = ep.method
    }
  ]
  all_endpoints = {
    for ep in local.converted_endpoints :
    "${ep.mainpath}/${ep.subpath != "" ? ep.subpath : "_root"}/${ep.childpath != "" ? ep.childpath : "_root"}/${ep.method}" => ep
  }
  mainpaths = {
    for _, v in local.all_endpoints : v.mainpath => v...
  }
  sub_resources = {
    for _, v in local.all_endpoints :
    "${v.mainpath}/${v.subpath}" => v...
    if v.subpath != ""
  }
  child_resources = {
    for _, v in local.all_endpoints :
    "${v.mainpath}/${v.subpath}/${v.childpath}" => v...
    if v.subpath != "" && v.childpath != ""
  }

  # {proxy+} routes (A2A, MCP). Their ids join the deployment hash only when there are any, so a deployment without
  # them keeps the hash it had and plans no change.
  proxy_routes = toset(var.proxy_routes)
  # The verbs the application registers for every route (ProtocolPaths.ROUTES): the router looks a route up by resource
  # template and verb, so each verb is its own method.
  proxy_methods      = ["GET", "POST", "DELETE"]
  proxy_method_pairs = { for pair in setproduct(local.proxy_routes, local.proxy_methods) : "${pair[0]}/${pair[1]}" => { route = pair[0], method = pair[1] } }
  proxy_route_triggers = length(local.proxy_routes) == 0 ? [] : [
    values(aws_api_gateway_resource.protocol)[*].id,
    values(aws_api_gateway_resource.protocol_proxy)[*].id,
    values(aws_api_gateway_method.protocol)[*].id,
    values(aws_api_gateway_method.protocol_proxy)[*].id,
    values(aws_api_gateway_integration.protocol)[*].id,
    values(aws_api_gateway_integration.protocol_proxy)[*].id,
  ]
}

# API Gateway REST API
resource "aws_api_gateway_rest_api" "rest_api" {
  name        = "${var.prefix}-rest-api-${var.region}"
  description = "[${var.prefix}] ${var.product_display_name} REST API"
  endpoint_configuration { types = ["REGIONAL"] }
  tags = var.tags
}

# API Gateway Resources
resource "aws_api_gateway_resource" "api" {
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  parent_id   = aws_api_gateway_rest_api.rest_api.root_resource_id
  path_part   = var.api_base_path
}

resource "aws_api_gateway_resource" "version" {
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  parent_id   = aws_api_gateway_resource.api.id
  path_part   = var.api_version
}

resource "aws_api_gateway_resource" "main" {
  for_each    = local.mainpaths
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  parent_id   = aws_api_gateway_resource.version.id
  path_part   = each.key
}

resource "aws_api_gateway_resource" "sub" {
  for_each    = local.sub_resources
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  parent_id   = aws_api_gateway_resource.main[each.value[0].mainpath].id
  path_part   = each.value[0].subpath
}

resource "aws_api_gateway_resource" "child" {
  for_each    = local.child_resources
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  parent_id   = aws_api_gateway_resource.sub["${each.value[0].mainpath}/${each.value[0].subpath}"].id
  path_part   = each.value[0].childpath
}

# API Gateway Methods
resource "aws_api_gateway_method" "endpoint" {
  for_each    = local.all_endpoints
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  resource_id = (
    each.value.childpath != "" ?
    aws_api_gateway_resource.child[
      "${each.value.mainpath}/${each.value.subpath}/${each.value.childpath}"
    ].id :
    each.value.subpath != "" ?
    aws_api_gateway_resource.sub[
      "${each.value.mainpath}/${each.value.subpath}"
    ].id :
    aws_api_gateway_resource.main[each.value.mainpath].id
  )
  http_method   = each.value.method
  authorization = var.create_authorizer ? "CUSTOM" : "NONE"
  authorizer_id = var.create_authorizer ? aws_api_gateway_authorizer.lambda_authorizer[0].id : null
}

# API Gateway Integrations
resource "aws_api_gateway_integration" "endpoint" {
  for_each    = local.all_endpoints
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  resource_id = (
    each.value.childpath != "" ?
    aws_api_gateway_resource.child[
      "${each.value.mainpath}/${each.value.subpath}/${each.value.childpath}"
    ].id :
    each.value.subpath != "" ?
    aws_api_gateway_resource.sub[
      "${each.value.mainpath}/${each.value.subpath}"
    ].id :
    aws_api_gateway_resource.main[each.value.mainpath].id
  )
  http_method             = aws_api_gateway_method.endpoint[each.key].http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri = var.response_streaming ? (
    "arn:aws:apigateway:${var.region}:lambda:path/2021-11-15/functions/${var.lambda_function_arn}/response-streaming-invocations"
  ) : var.lambda_function_invoke_arn
  # null keeps the provider's default, so a stack that does not stream plans no change.
  response_transfer_mode = var.response_streaming ? "STREAM" : null
  # Unset, API Gateway's 29 s default cuts every stream at 29 s. 900000 ms is the 15 minute stream limit;
  # null keeps the provider default for every other mode.
  timeout_milliseconds = var.response_streaming ? 900000 : null
}

# {proxy+} routes (proxy_routes): /<name> and /<name>/{proxy+}, one method per verb in local.proxy_methods, straight to the
# request-handler Lambda.
# The router looks a route up by the resource template, so these templates are the keys the application registers
# (ProtocolPaths.ROUTES). Methods carry no authorizer, as on ECS: the application authenticates the bearer token itself
# (the identity block in config.yaml), so a call with no token runs as the anonymous principal and a bad one gets 401.
resource "aws_api_gateway_resource" "protocol" {
  for_each    = local.proxy_routes
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  parent_id   = aws_api_gateway_resource.version.id
  path_part   = each.key
}

resource "aws_api_gateway_resource" "protocol_proxy" {
  for_each    = local.proxy_routes
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  parent_id   = aws_api_gateway_resource.protocol[each.key].id
  path_part   = "{proxy+}"
}

resource "aws_api_gateway_method" "protocol" {
  for_each      = local.proxy_method_pairs
  rest_api_id   = aws_api_gateway_rest_api.rest_api.id
  resource_id   = aws_api_gateway_resource.protocol[each.value.route].id
  http_method   = each.value.method
  authorization = "NONE"
}

resource "aws_api_gateway_method" "protocol_proxy" {
  for_each      = local.proxy_method_pairs
  rest_api_id   = aws_api_gateway_rest_api.rest_api.id
  resource_id   = aws_api_gateway_resource.protocol_proxy[each.value.route].id
  http_method   = each.value.method
  authorization = "NONE"
}

resource "aws_api_gateway_integration" "protocol" {
  for_each                = local.proxy_method_pairs
  rest_api_id             = aws_api_gateway_rest_api.rest_api.id
  resource_id             = aws_api_gateway_resource.protocol[each.value.route].id
  http_method             = aws_api_gateway_method.protocol[each.key].http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri                     = var.lambda_function_invoke_arn
}

resource "aws_api_gateway_integration" "protocol_proxy" {
  for_each                = local.proxy_method_pairs
  rest_api_id             = aws_api_gateway_rest_api.rest_api.id
  resource_id             = aws_api_gateway_resource.protocol_proxy[each.value.route].id
  http_method             = aws_api_gateway_method.protocol_proxy[each.key].http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri                     = var.lambda_function_invoke_arn
}

# Lambda permission for API Gateway
resource "aws_lambda_permission" "endpoint" {
  action        = "lambda:InvokeFunction"
  function_name = var.lambda_function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.rest_api.execution_arn}/*/*"
}

# API Gateway Deployment
resource "aws_api_gateway_deployment" "deployment" {
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  triggers = {
    redeployment = sha1(jsonencode(concat([
      values(aws_api_gateway_resource.main)[*].id,
      values(aws_api_gateway_resource.sub)[*].id,
      values(aws_api_gateway_resource.child)[*].id,
      values(aws_api_gateway_method.endpoint)[*].id,
      values(aws_api_gateway_integration.endpoint)[*].id,
      # An in-place integration change keeps its id, so hash the fields streaming changes: without them the
      # stage keeps the old uri, transfer mode and timeout until something else forces a deployment.
      [for i in values(aws_api_gateway_integration.endpoint) : [i.uri, i.response_transfer_mode, i.timeout_milliseconds]],
      [for a in aws_api_gateway_authorizer.lambda_authorizer : [a.identity_source, a.authorizer_result_ttl_in_seconds, a.authorizer_uri]]
    ], local.proxy_route_triggers)))
  }
  lifecycle {
    create_before_destroy = true
  }
  depends_on = [
    aws_api_gateway_integration.endpoint,
    aws_api_gateway_integration.protocol,
    aws_api_gateway_integration.protocol_proxy,
  ]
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
  deployment_id = aws_api_gateway_deployment.deployment.id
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

# Gateway Response for Unauthorized
resource "aws_api_gateway_gateway_response" "unauthorized" {
  rest_api_id   = aws_api_gateway_rest_api.rest_api.id
  response_type = "UNAUTHORIZED"

  status_code = "401"

  response_templates = {
    "application/json" = jsonencode({
      message = "Authentication failed: invalid or missing credentials."
    })
  }
}

# Gateway Response for Access Denied
resource "aws_api_gateway_gateway_response" "access_denied" {
  rest_api_id   = aws_api_gateway_rest_api.rest_api.id
  response_type = "ACCESS_DENIED"

  status_code = "403"

  response_templates = {
    "application/json" = jsonencode({
      message = "Authentication failed: access denied."
    })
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

# API Gateway Authorizer (conditional)
resource "aws_api_gateway_authorizer" "lambda_authorizer" {
  count          = var.create_authorizer ? 1 : 0
  name           = "${var.prefix}-${var.authorizer.function_name}"
  rest_api_id    = aws_api_gateway_rest_api.rest_api.id
  authorizer_uri = var.authorizer_lambda_function_invoke_arn

  type = "REQUEST"
  # REST API answers 401 without calling the authorizer when a listed identity source is missing,
  # whatever the TTL. With caching off, list only context values so header-less webhook deliveries
  # (Slack, ...) reach the authorizer's bypass; the authorizer reads Authorization from the event itself.
  identity_source                  = var.authorizer.result_ttl_in_seconds == 0 ? "context.resourcePath,context.httpMethod" : "method.request.header.Authorization,context.resourcePath,context.httpMethod"
  authorizer_result_ttl_in_seconds = var.authorizer.result_ttl_in_seconds
}
