# #1007: Serverless — build the REST API from an OpenAPI body — Implementation Spec

This spec details how the AWS serverless module's REST API moves from a three-level tree of
`aws_api_gateway_resource` to one OpenAPI document passed as the `body` of the existing
`aws_api_gateway_rest_api`. Requirements come from `design.md`; AWS behaviours and their evidence are
in `research/aws-claims-to-verify.md`. Every change is Terraform under
`ak-deployment/ak-aws/serverless/`, plus documentation and one router test. **No Python code
changes** (one comment in #989's `protocol_paths.py` is reworded; see plan iteration 5).

The spec assumes #989 has merged (design decision 4). Where it names #989's code (`proxy_routes`,
`enable_a2a_server`, `enable_mcp_server`, `aws_api_gateway_resource.protocol*`), that code is on
`feature/932-a2a-mcp-on-aws-lambda` until then.

## Design

### 1. The route list (root `state.tf`)

`complete_gateway_endpoints` (`state.tf:79`) stays the single list handed to the module. It gains a
third part and one field.

```hcl
# Chat route: unchanged condition (state.tf:75-78).
chat_endpoint = concat(
  [{ path = var.agent_endpoint, method = "POST", authorize = true }],
  var.execution_mode == "rest_polling" ? [{ path = var.agent_endpoint, method = "GET", authorize = true }] : []
)

# User routes: same entries, made explicit so every element has the same type.
user_endpoints = [for ep in var.gateway_endpoints : { path = ep.path, method = ep.method, authorize = true }]

# A2A / MCP (#989): /<name> and /<name>/{proxy+}, for the verbs ProtocolPaths.ROUTES registers.
protocol_endpoints = flatten([
  for name in concat(var.enable_a2a_server ? ["a2a"] : [], var.enable_mcp_server ? ["mcp"] : []) : [
    for path in [name, "${name}/{proxy+}"] : [
      for method in ["GET", "POST", "DELETE"] : { path = path, method = method, authorize = false }
    ]
  ]
])

complete_gateway_endpoints = concat(local.chat_endpoint, local.user_endpoints, local.protocol_endpoints)
```

- `authorize = false` replaces #989's `authorization = "NONE"` on its separate resources.
- The verbs and templates match #989's `ProtocolPaths.ROUTES` exactly. That list stays the one
  definition on the Python side. The Terraform list must equal it, as it must today.
- `module "api_gateway"` drops the `proxy_routes` argument #989 added. Nothing else in the module
  call changes (`state.tf:235-259`).

### 2. Module inputs (`modules/api-gateway/variables.tf`)

```hcl
variable "endpoints" {
  description = "Routes to serve, relative to /<api_base_path>/<api_version>. Any depth."
  type = list(object({
    path      = string
    method    = string
    authorize = optional(bool, true) # false: no API Gateway authorizer on this route
  }))
  default = []
}
```

- `proxy_routes` (added by #989) is **removed**. Its validations move nowhere: the names are now
  fixed in `state.tf`, not user input.
- All other module variables are unchanged (`variables.tf:3-99`).

### 3. The document (`modules/api-gateway/main.tf` locals)

The ladder locals (`main.tf:2-34`) are replaced. The shape follows ECS
(`ak-aws/containerized/api_gateway.tf:1-131`) with three differences: an `aws_proxy` integration in
place of `http_proxy` over a VPC link, a `security` entry per operation, and no CORS `OPTIONS`
operations (serverless has none today).

```hcl
locals {
  # As given, not trimmed: the router (router/common.py:58) and agent_invoke_url (outputs.tf:25) build
  # the same prefix untrimmed, and all three must agree.
  base_path = "/${var.api_base_path}/${var.api_version}"

  routes = [for ep in var.endpoints : {
    path      = "${local.base_path}/${trim(trimspace(ep.path), "/")}"
    method    = upper(ep.method)
    authorize = ep.authorize
  }]

  # Grouped (...) so a duplicate becomes a precondition error naming it, not "Duplicate object key".
  routes_by_key  = { for r in local.routes : "${r.method} ${r.path}" => r... }
  duplicate_keys = [for k, rs in local.routes_by_key : k if length(rs) > 1]

  authorizer_name = var.create_authorizer ? "${var.prefix}-${var.authorizer.function_name}" : null

  operations = {
    for key, rs in local.routes_by_key : key => merge(
      {
        # The ECS format (containerized/api_gateway.tf:52), so both AWS modules name operations alike.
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

  method_key = { for key, rs in local.routes_by_key : key => rs[0].method == "ANY" ? "x-amazon-apigateway-any-method" : lower(rs[0].method) }

  paths = {
    for path in distinct([for r in local.routes : r.path]) :
    path => merge([for key, rs in local.routes_by_key : { (local.method_key[key]) = local.operations[key] } if rs[0].path == path]...)
  }

  openapi_spec_json = jsonencode(merge(
    {
      openapi = "3.0.1"
      info    = { title = "${var.product_display_name} API", description = "[${var.prefix}] ${var.product_display_name} REST API", version = var.api_version }
      paths   = local.paths
      "x-amazon-apigateway-gateway-responses" = local.gateway_responses
    },
    local.components, # {} when there is no authorizer
  ))
}
```

- **One rendering rule per concept**, as in ECS: `ANY` → `x-amazon-apigateway-any-method`
  (research, claim 5); `{name}` and `{name+}` → a required string path parameter (claim 8, and #978's
  import finding).
- `uri` is the value the module already passes to `aws_api_gateway_integration.endpoint`
  (`main.tf:116`); `var.lambda_function_invoke_arn` is already in the `.../invocations` form.
- `passthroughBehavior` matches ECS (`containerized/api_gateway.tf:66`). With `aws_proxy` it has no
  effect on the event the Lambda receives.
- **Known Terraform trap:** a conditional whose two branches are objects of different shapes fails
  with "Inconsistent conditional result types". `security` and `components` are added through
  `merge(..., cond ? {...} : {})`. If a provider or Terraform version rejects that, use
  `{ for k, v in {...} : k => v if cond }`.

#### Authorizer (`local.components`)

Present only when `var.create_authorizer`. The values are today's, moved from
`aws_api_gateway_authorizer.lambda_authorizer` (`main.tf:229-241`):

```hcl
components = var.create_authorizer ? {
  components = {
    securitySchemes = {
      (local.authorizer_name) = {
        type = "apiKey", name = "Authorization", in = "header" # required by OpenAPI 3; API Gateway uses identitySource
        "x-amazon-apigateway-authtype" = "custom"
        "x-amazon-apigateway-authorizer" = {
          type                         = "request"
          authorizerUri                = var.authorizer_lambda_function_invoke_arn
          identitySource               = var.authorizer.result_ttl_in_seconds == 0 ? "context.resourcePath,context.httpMethod" : "method.request.header.Authorization,context.resourcePath,context.httpMethod"
          authorizerResultTtlInSeconds = var.authorizer.result_ttl_in_seconds
        }
      }
    }
  }
} : {}
```

- `identitySource` is the same string as today (`main.tf:239`), including the comment's reason
  (`:236-238`), which moves with it. Research claim B tests that the import accepts context-only
  identity sources.
- The authorizer keeps its name, `<prefix>-<authorizer.function_name>` (`main.tf:231`).

#### Gateway responses (`local.gateway_responses`)

```hcl
gateway_responses = {
  UNAUTHORIZED  = { statusCode = "401", responseTemplates = { "application/json" = jsonencode({ message = "Authentication failed: invalid or missing credentials." }) } }
  ACCESS_DENIED = { statusCode = "403", responseTemplates = { "application/json" = jsonencode({ message = "Authentication failed: access denied." }) } }
}
```

The same status codes and messages as `main.tf:189-214`. Both are emitted whether or not an authorizer
exists, as both resources are today.

### 4. Resources (`modules/api-gateway/main.tf`)

**Deleted:** `aws_api_gateway_resource.api`, `.version`, `.main`, `.sub`, `.child`;
`aws_api_gateway_method.endpoint`; `aws_api_gateway_integration.endpoint`;
`aws_api_gateway_authorizer.lambda_authorizer`; `aws_api_gateway_gateway_response.unauthorized` and
`.access_denied`. #989's `aws_api_gateway_resource.protocol`, `.protocol_proxy`,
`aws_api_gateway_method.protocol`, `.protocol_proxy`, `aws_api_gateway_integration.protocol`,
`.protocol_proxy`, and its `proxy_*` locals.

**Changed:**

```hcl
resource "aws_api_gateway_rest_api" "rest_api" {
  name        = "${var.prefix}-rest-api-${var.region}"            # unchanged (main.tf:38)
  description = "[${var.prefix}] ${var.product_display_name} REST API"
  body        = local.openapi_spec_json

  # The body is the whole definition; "overwrite" makes an apply converge on it. The provider default
  # already, set explicitly as ECS does (containerized/api_gateway.tf:145-147).
  put_rest_api_mode = "overwrite"

  endpoint_configuration { types = ["REGIONAL"] }                  # unchanged
  tags = var.tags

  lifecycle {
    precondition {
      condition     = length(local.duplicate_keys) == 0
      error_message = "Two routes share a method and path: ${join(", ", local.duplicate_keys)}. Routes come from agent_endpoint (POST, and GET in rest_polling), gateway_endpoints, and /a2a or /mcp when enable_a2a_server or enable_mcp_server is set. Remove or rename one of them."
    }
  }
}

resource "aws_api_gateway_deployment" "rest" {   # new address, as ECS (containerized/api_gateway.tf:171)
  rest_api_id = aws_api_gateway_rest_api.rest_api.id
  triggers    = { redeployment = sha1(local.openapi_spec_json) }  # as ECS, containerized/api_gateway.tf:176
  lifecycle { create_before_destroy = true }                        # unchanged
}
```

- `depends_on = [aws_api_gateway_integration.endpoint]` (`main.tf:143-145`) goes: there are no
  integrations outside the body, and the deployment already depends on the API through `rest_api_id`.
- A `precondition` has a sibling in the repo: `ak-aws/common/modules/valkey/main.tf:46`.

**Forgotten, not destroyed (design decision 5).** One block per deleted address, in the module:

```hcl
removed {
  from = aws_api_gateway_resource.main
  lifecycle { destroy = false }
}
# … and the same for: aws_api_gateway_resource.api, .version, .sub, .child;
# aws_api_gateway_method.endpoint; aws_api_gateway_integration.endpoint;
# aws_api_gateway_authorizer.lambda_authorizer;
# aws_api_gateway_gateway_response.unauthorized, .access_denied;
# #989's aws_api_gateway_resource.protocol, .protocol_proxy, aws_api_gateway_method.protocol,
# .protocol_proxy, aws_api_gateway_integration.protocol, .protocol_proxy.
```

- Why: without these, Terraform deletes the old resources **after** the import. The old deployment
  depends on them (`main.tf:131-137`, `:143-145`), and the deployment is `create_before_destroy`, so the
  deletes run after the new deployment exists. AWS does not document whether an overwrite import keeps
  ids for unchanged paths or the same authorizer name. If it does, a late `DeleteResource` on the old
  `/api` id removes the newly imported tree.
- **The old deployment is forgotten too, and the new one gets a new address (`rest`).** Keeping the
  address `deployment` forms a cycle at the upgrade: the forgotten resources must be forgotten before the
  REST API they belong to is updated; the update comes before the new deployment; the new deployment
  (`create_before_destroy`) comes before the old one is destroyed; and the old one, which depends on the
  forgotten resources, must be destroyed before they are forgotten. Found on the first AWS plan
  (plan iteration 1) and reproduced with a `terraform_data` model; with or without a Lambda code change in
  the same apply. A `removed` block for `aws_api_gateway_deployment.deployment` breaks the loop. Cost: one
  unused deployment snapshot stays in the REST API after the stage moves to `rest`; it goes when the API
  is deleted.
- `from` names a whole resource, so one block covers every `count` / `for_each` instance.
- `removed` needs Terraform ≥ 1.7. The root requires `>= 1.9.5` (`serverless/main.tf:14`).
- The blocks stay for at least one release, so deployments that upgrade later still forget rather than
  delete. When they may go is a maintainer's call; the blocks are harmless after that.

**Unchanged:** `aws_lambda_permission.endpoint` (`:120-125`), `aws_cloudwatch_log_group.api_gateway`
(`:149-154`), `aws_api_gateway_stage.stage` (`:157-186`), `aws_lambda_permission.allow_apigw_authorizer`
(`:217-226`).

### 5. Root validation (`variables.tf`)

One new validation on each of the two inputs a user writes paths into:

```hcl
# gateway_endpoints (variables.tf:278)
validation {
  condition = alltrue([
    for ep in var.gateway_endpoints :
    ep.path == null || !contains(split("/", trim(trimspace(ep.path), "/")), "")
  ])
  error_message = "A gateway_endpoints path must not be empty or contain an empty segment (\"a//b\")."
}

# agent_endpoint (variables.tf:219)
validation {
  condition     = contains(["websocket", "websocket_streaming"], var.execution_mode) || var.agent_endpoint == null || !contains(split("/", trim(trimspace(var.agent_endpoint), "/")), "")
  error_message = "agent_endpoint must not be empty or contain an empty segment (\"a//b\")."
}

# agent_endpoint under a protocol prefix (extends #989's gateway_endpoints check, variables.tf on #989)
validation {
  condition = contains(["websocket", "websocket_streaming"], var.execution_mode) || var.agent_endpoint == null || alltrue([
    for p in concat(var.enable_a2a_server ? ["a2a"] : [], var.enable_mcp_server ? ["mcp"] : []) :
    split("/", trim(trimspace(var.agent_endpoint), "/"))[0] != p
  ])
  error_message = "agent_endpoint must not start with /a2a or /mcp while that protocol is enabled: a static route there would take precedence over /<name>/{proxy+}."
}
```

- `ep.path == null` short-circuits to the existing non-empty check (`variables.tf:291`), so a null path
  reports one error, not two.
- Duplicates are checked in the module (§4), because only the module sees the merged list.
- No depth check.
- **`$default` stays rejected.** It is in the method list (`variables.tf:293`) but can never pass,
  because `upper(ep.method)` is compared with lowercase `"$default"`. This change does not touch that
  check. If it ever became reachable, the renderer would emit a `"$default"` operation, which is not
  valid OpenAPI. ECS has the same dead entry (`ak-aws/containerized/variables.tf:60`). Removing it
  from both modules is a separate cleanup.
- **#989's `/a2a` and `/mcp` refusals stay, extend to `agent_endpoint`, and get a new message.** "Would create the same API
  Gateway resource twice" is no longer true. New reason: "a route under /a2a takes precedence over
  /a2a/{proxy+} and would take that path away from the A2A host". An exact duplicate is also caught by
  the precondition in §4. #989 checks only `gateway_endpoints` (first segment `a2a` or `mcp`); the
  same check is added for `agent_endpoint`, because `agent_endpoint = "a2a/foo"` is not a duplicate
  and would shadow `/a2a/{proxy+}` the same way.

### Consumer changes

- **The request-handler Lambda router** (`rest_lambda.py:468-479`): unchanged. API Gateway puts the
  matched OpenAPI path template in `event["resource"]`, as it does for a discrete resource. Covered by
  existing tests (`ak-py/tests/test_lambda_router.py:112-151`) plus one new deep-template test.
- **The authorizer Lambda**: unchanged. It receives the same `resourcePath`, `httpMethod` and headers.
  `WebhookRouteMatcher` reads the concrete `path` (`route_matcher.py:63`).
- **#989's `LambdaProtocolHost` and `ProtocolPaths.ROUTES`**: unchanged. The templates
  `/a2a/{proxy+}` and `/mcp/{proxy+}` reach the Lambda as before.
- **Root outputs** (`serverless/outputs.tf`): unchanged. None reads a deleted resource. They read
  `module.api_gateway` outputs that stay: `api_gateway_rest_api_id`, `api_gateway_execution_arn`,
  `api_gateway_stage_name`, `agent_invoke_url` and the two log-group outputs. The module's
  `api_gateway_stage_invoke_url` and `api_gateway_deployment_id` also stay
  (`modules/api-gateway/outputs.tf:3-41`).

### Config changes

- **No `AKConfig` changes.**
- **No new root Terraform variables.** Two new validations (§5).
- Module-internal: `endpoints` gains `authorize = optional(bool, true)`; `proxy_routes` is removed.
  Existing module callers outside this repo that pass `endpoints` without `authorize` keep today's
  behaviour, because the default is `true`.

### Behavioural changes

1. **A path of any depth deploys whole**, for both `gateway_endpoints` and `agent_endpoint`.
   Intentional; this is the fix.
2. **A path with an empty segment fails `terraform plan`** with a named error. Before, it built a broken
   ladder or failed with an internal error.
3. **Two routes with the same method and path fail `terraform plan`** with the duplicate named. Before, a
   repeated chat route failed with `Duplicate object key`, and `agent_endpoint = "a2a"` with A2A enabled
   (on #989) failed at apply with an API Gateway conflict.
4. **Methods are uppercased before rendering.** Validation already accepted lowercase
   (`variables.tf:293-294`, `upper(ep.method)`), but the ladder passed the raw value to
   `http_method`. Now `get` and `GET` render the same.
5. **`terraform plan` shows one document diff** instead of one diff per route. Accepted, as in #978
   decision 6.
6. **The first apply after upgrading forgets the discrete resources** ("will no longer be managed by
   Terraform"). It does not delete them; the import has already replaced them in AWS. A one-time diff;
   research claim C checks it.
7. **A value that used to fail at apply may now deploy.** `api_base_path` or `api_version` with a `/`
   inside (`api/internal`) is believed to fail at apply, because AWS rejects `/` in a `path_part` (not verified; iteration 1 checks it). Now it is one
   string in a path, so it deploys, and the router's untrimmed prefix (`router/common.py:58`) matches
   it. A leading or trailing `/` (`/api`) still breaks routing, as the router would build `//api`; it
   is not validated here, the same as today's behaviour for those values on the Python side.
8. **The internal module output `api_gateway_authorizer_id` is removed**
   (`modules/api-gateway/outputs.tf:43-46`). No caller in this repo reads it.
9. **(With #989) the module input `proxy_routes` is removed.** The A2A/MCP URLs, verbs and the absence
   of an authorizer stay the same.

**Non-changes:** the invoke URL and API id (research claim A); every route's URL, method and
authorizer; the Lambda event shape; the stage name `agents` and its stage variables; access-log format;
both Lambda permissions; every root variable type and root output; the WebSocket API module.

## Error handling

| Failure | Where it surfaces |
| --- | --- |
| Empty segment in `gateway_endpoints` or `agent_endpoint` | `terraform plan`, variable validation (§5) |
| Duplicate method and path across chat, user and A2A/MCP routes | `terraform plan`, module precondition naming the keys (§4) |
| A user `gateway_endpoints` entry or `agent_endpoint` under `/a2a` or `/mcp` with the protocol enabled | `terraform plan`, #989's existing validations (kept) |
| A document AWS rejects, e.g. `{proxy+}` not the last segment | `terraform apply`, the `PutRestApi` error from AWS. Not checked at plan: AWS owns that rule |
| Context-only `identitySource` rejected by the import (research claim B) | `terraform apply`. Found on the first deployment, not in production |

## Testing

- **Python** (`ak-py/tests/test_lambda_router.py`): one new test,
  `test_dispatch_routes_a_template_deeper_than_three_segments`. It registers `/a/b/c/d/{id}` and
  dispatches an event whose `resource` is `/api/v1/a/b/c/d/{id}`, using the existing
  `make_event_with_env_vars` helper (`:14`). It pins that the router places no depth limit of its own.
  Command: `cd ak-py && uv run pytest tests/test_lambda_router.py -q`.
- **Terraform, offline:** `terraform fmt -check -recursive` and `terraform validate` in
  `ak-deployment/ak-aws/serverless`. The repo has no Terraform test suite (no `*.tftest.hcl`). Adding
  one is an open question in `design.md`, for both AWS modules, not decided here.
- **Rendered document** (the riskiest part, so checked on every acceptance example): `terraform plan
  -out`, then `terraform show -json`, then read
  `module.api_gateway[0].aws_api_gateway_rest_api.rest_api.body`. Check for each example:
  - every path is whole, under the untrimmed `/<api_base_path>/<api_version>`;
  - `security` is present on chat and user routes when an authorizer exists, and absent on A2A/MCP
    routes and when there is no authorizer;
  - each `{x}` and `{x+}` has a `parameters` entry;
  - `x-amazon-apigateway-gateway-responses` has `UNAUTHORIZED` and `ACCESS_DENIED`;
  - the plan shows the old resources as forgotten, not destroyed.
- **Plan-time failures:** `terraform plan` with `a//b`, with a `gateway_endpoints` entry repeating the
  chat route, and with `agent_endpoint = "a2a"` while A2A is enabled. Each fails with its own message.
- **On AWS** (`design.md`, Verification): research claims A–D first, as an in-place upgrade; then the
  acceptance examples and one route with five or more segments; then the weekly `aws-serverless`
  integration tests.
