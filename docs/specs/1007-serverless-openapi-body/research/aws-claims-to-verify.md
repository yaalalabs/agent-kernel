# AWS behaviours this design depends on

The serverless REST API moves from discrete `aws_api_gateway_*` resources to an OpenAPI `body`. Some of
what that needs is documented, and some is not. This file records which is which, and how the
undocumented parts are checked. It follows `docs/specs/978-ecs-rest-api-sse/research/aws-claims-to-verify.md`,
which confirmed the shared parts for the ECS module on the same provider version.

## Already confirmed, by #978 or by AWS documentation

| # | Claim | Source |
| --- | --- | --- |
| 1 | AWS provider `6.70.0` has `aws_api_gateway_rest_api.body`, `put_rest_api_mode` and `aws_api_gateway_deployment.triggers` | #978 research, claim 1 (provider schema). The serverless root pins the same version: `ak-deployment/ak-aws/serverless/main.tf:7` |
| 2 | `overwrite` mode deletes everything not in the document | [Update a REST API using OpenAPI](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-import-api-update.html): "items from an existing API that aren't specifically defined in the imported definition are deleted" |
| 3 | The raw AWS API defaults to `merge`; the Terraform provider defaults to `overwrite` | [PutRestApi](https://docs.aws.amazon.com/apigateway/latest/api/API_PutRestApi.html): "When the `mode` query parameter isn't specified, merge is assumed." The provider's `aws_api_gateway_rest_api` docs (v6.70.0) say `put_rest_api_mode` "defaults to `overwrite` (for backwards compatibility)" — read by the spec review, not re-fetched here. The module sets it explicitly anyway, as ECS does (`ak-aws/containerized/api_gateway.tf:145-147`) |
| 4 | A Lambda proxy integration is `type: aws_proxy`, `httpMethod: POST`, `uri` = the Lambda invoke ARN | [x-amazon-apigateway-integration](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-swagger-extensions-integration.html): "`aws_proxy`, for integration with AWS Lambda functions"; "For Lambda function invocations, the value must be POST" |
| 5 | `ANY` is the `x-amazon-apigateway-any-method` key | [x-amazon-apigateway-any-method](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-swagger-extensions-any-method.html) |
| 6 | A Lambda `request` authorizer can be defined in the document, with `identitySource` and `authorizerResultTtlInSeconds`, and an operation uses it through `security` | [x-amazon-apigateway-authorizer](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-swagger-extensions-authorizer.html). Its example operation has `"security": [{ "test-authorizer": [] }]` and the authorizer carries `"x-amazon-apigateway-authtype": "custom"` |
| 7 | Gateway responses can be defined in the document | [x-amazon-apigateway-gateway-responses](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-swagger-extensions-gateway-responses.html): a root-level map from response type to `statusCode` and `responseTemplates` |
| 8 | A greedy `{proxy+}` path declares a `proxy` path parameter | The `x-amazon-apigateway-any-method` example: `/{proxy+}` with `{"name": "proxy", "in": "path", "required": true}`. ECS already renders `{name+}` this way (`ak-aws/containerized/api_gateway.tf:22`) |

Claim 2 decides part of the design. Anything the module still manages outside the body (today:
`aws_api_gateway_authorizer`, `aws_api_gateway_gateway_response`) would be deleted by every apply's
import and then recreated by its own resource, so both move into the body.

## Not documented: checked on the first deployment

None of these is stated on the pages above. Each one is tested by deploying, the same way #978
handled its open claims.

| # | Claim | Why it matters | How it is checked | If it fails |
| --- | --- | --- | --- | --- |
| A | Adding `body` to the existing `aws_api_gateway_rest_api` updates it in place, so **the API id and invoke URL stay the same** | If the id changes, every registered webhook (Slack, WhatsApp, …) must be re-registered, as on ECS in #978 | Apply the current module, note the id, upgrade to this change, apply, and compare | The change becomes breaking. Add an "Upgrading" section like #978's and a `breaking` changelog fragment |
| B | `identitySource` in the document accepts context variables (`context.resourcePath,context.httpMethod`) with no header | The no-cache authorizer depends on this so header-less webhook deliveries reach the bypass (`serverless/modules/api-gateway/main.tf:236-239`) | Deploy `examples/aws-serverless/slack-openai` and post a Slack event with no `Authorization` header | Keep the authorizer as a separate resource, re-attached after each import. Needs a design change |
| C | With `removed { lifecycle { destroy = false } }` blocks, the upgrade **forgets** the old `aws_api_gateway_resource`, `_method`, `_integration`, `_authorizer` and `_gateway_response` instead of deleting them | Without the blocks, Terraform deletes them **after** the import (the old deployment depends on them and is `create_before_destroy`; shown with a `terraform_data` model of the graph). AWS does not document whether the import keeps ids for unchanged paths, so a late delete could remove part of the new API | The same upgrade as claim A: the plan lists each old address as "will no longer be managed by Terraform", and the API still serves every route after a second, no-change apply | Back to design review: the safe upgrade path is in question |
| D | A deep path (more than three segments after the version) and a nested greedy path (`/api/v1/a2a/{proxy+}`) import and route | This is the bug being fixed, plus the A2A/MCP routes | Deploy a route with five segments, and the A2A/MCP example from #989, then call both | Neither can fail silently: the import rejects the document or the call returns 404 |

### Why the upgrade should not drop traffic

A stage serves a **deployment**, which is a snapshot of the API taken when it was made. The import
changes the API, not the snapshot the stage is serving. The stage moves to the new snapshot only when
`aws_api_gateway_deployment` is replaced, which is `create_before_destroy` today
(`serverless/modules/api-gateway/main.tf:140-142`). This is how AWS documents stages and deployments.
It is not measured here, so claim A's run also watches for errors during the apply.

## Results

First AWS run, `examples/aws-serverless/openai-auth` (static authorizer, TTL 0), upgraded from the
published module 0.10.2 to this branch, 2026-12-08:

- **A: holds.** The plan showed `aws_api_gateway_rest_api.rest_api will be updated in-place`; after apply
  the invoke URL is unchanged (`https://<same id>.execute-api.us-east-2.amazonaws.com/agents/api/v1/chat`).
- **C: holds.** All 14 old addresses (resources, methods, integrations, the authorizer, both gateway
  responses) showed "will no longer be managed by Terraform, but will not be destroyed".
- **New finding: a dependency cycle at the upgrade.** Keeping the deployment's address formed a cycle with
  the forgotten resources, with or without a Lambda code change. Fixed by forgetting the old deployment
  and giving the new one a new address (spec §4). The rerun planned no cycle and applied.
- **B, part: holds.** The imported authorizer has `identitySource = context.resourcePath,context.httpMethod`
  and TTL 0; `test-invoke-authorizer` shows only those two values as the incoming identity. The full
  check (a header-less Slack delivery reaching the bypass) is not yet run.
- **D, deep route: holds.** `GET /api/v1/app/a/b/c/d` (five segments) with the token returned 200 and
  `{"deep": true, "resource": "/api/v1/app/a/b/c/d"}`: the Lambda received the full template.
  The nested `{proxy+}` case (`a2a-mcp-openai`) is not yet run.
- **Authorizer behaviour, unchanged:** `/app` with the token 200, with no token 403, with a wrong token
  401. `POST /chat` reached the agent (200; the test used a placeholder OpenAI key).
- **Not part of this change, seen on the way:** the example's packages built with the host's Python 3.13
  fail on the Lambda `python3.12` runtime (`No module named 'pydantic_core._pydantic_core'`); rebuilding
  with Python 3.12 fixed it. A second plan after apply shows `docker_image.this will be created` (the
  local Docker image only), not yet compared with the published module.
