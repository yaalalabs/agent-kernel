# #1007: Serverless — build the REST API from an OpenAPI body so a path of any depth works

The AWS serverless module builds its REST API as a fixed tree of three resource levels under
`/<api_base_path>/<api_version>`, and silently drops every path segment after the third. This change
builds the same REST API from an OpenAPI `body`, where a path is a string and has no depth, as the ECS
module (#978) and both GCP modules already do. Every route, including the chat route and the A2A/MCP
routes #989 adds, is one entry in one list rendered into one document. All changes are Terraform under
`ak-deployment/ak-aws/serverless/`.

## Motivation

- The module reads only the first three segments of a path
  (`serverless/modules/api-gateway/main.tf:11-13`), then builds a fixed
  `api → version → main → sub → child` ladder of `aws_api_gateway_resource` (`:45-76`).
  - `path = "a/b/c/d"` creates `/api/v1/a/b/c` with no error. Reproduced with the module's own
    locals: the endpoint key is `a/b/c/GET`.
  - The route then fails at both addresses. API Gateway has no `/a/b/c/d`, and a call to `/a/b/c`
    reaches the Lambda router, which finds no registered `/a/b/c`
    (`ak-py/src/agentkernel/deployment/aws/serverless/core/router/rest_lambda.py:478`, `:510-512`).
  - Two such paths that share their first three segments and method fail `terraform plan` with
    `Duplicate object key` (reproduced), from the map at `main.tf:17-20`.
- Nothing rejects a deep path. The `gateway_endpoints` check covers only "non-empty" and "known
  method" (`serverless/variables.tf:287-300`).
- **The chat route has the same defect.** `agent_endpoint` is merged with `gateway_endpoints` before
  the ladder (`serverless/state.tf:75-79`, `:249`), and its own check covers only "non-empty"
  (`variables.tf:223-226`). The issue does not mention this.
- The limit is stated only in READMEs (`serverless/README.md:10`, `:802`;
  `serverless/modules/api-gateway/README.md:11`, `:73`; `common/modules/authorizer/README.md:85`),
  not in `docs/docs/deployment/aws-serverless.md` or in the variable description.
- #989 (open) serves A2A and MCP from a separate `proxy_routes` set of resources beside the ladder.
  Its paths (`/a2a`, `/a2a/{proxy+}`) fit the ladder's depth. The reason for the separate set is the
  authorizer: every ladder route takes it (`main.tf:94`), and A2A/MCP need none. So serverless now
  has two ways to define a route.
- **Serverless is the only OAK target with a depth limit.** Everywhere else a path is a string:

  | Target | Route definition | Evidence |
  | --- | --- | --- |
  | AWS ECS | OpenAPI `body` | `ak-aws/containerized/api_gateway.tf:139-147` |
  | GCP containerized and serverless | OpenAPI document | `ak-gcp/containerized/api_gateway.tf:1-3`, `ak-gcp/serverless/api_gateway.tf:1-3` |
  | Azure containerized and serverless | APIM operation `url_template` | `ak-azure/serverless/apim.tf:94` |
  | Kubernetes | the app routes; no gateway route list | `ak-k8s/chart` |
  | **AWS serverless** | **3-level resource tree** | `serverless/modules/api-gateway/main.tf:45-76` |

- #978 already weighed discrete resources against a `body` for a REST API and chose the `body`,
  naming this ladder as the reason (`docs/specs/978-ecs-rest-api-sse/design.md:401-411`, decision 6).

### Why not the other fixes

Full comparison in `research/aws-claims-to-verify.md` and the issue. In short:

- **Fail-fast check only.** Fixes the silence, keeps the limit, and leaves serverless the only target
  where the same `gateway_endpoints` value does not deploy.
- **More ladder levels.** A resource cannot use its own collection as its parent without a cycle, so
  each level is its own block. That moves the limit from 3 to N; it does not remove it.
- **One catch-all `/{proxy+}` for every route** (the Lambda acting as a web server). Against the
  routing principle below, and it breaks two things. Path-parameter routes stop matching: the router
  matches the template API Gateway sends (`docs/docs/deployment/aws-serverless.md:273-275`), and every
  request would arrive as `/{proxy+}`. And every route shares one authorizer cache key, since the key
  includes `context.resourcePath` (`main.tf:239`).
- **HTTP API (v2)**, where a route key is a string. ECS has just moved off v2 onto a REST API (#978);
  moving serverless the other way splits the two AWS modules again.

## Requirements

### Routing principle

- **API Gateway owns the routing; the Lambda is not a web server.** Each route is its own API Gateway
  operation, with its own method, authorizer setting, access-log `resourcePath` and metrics. This is
  how the module works today, and the change keeps it.
  - The reasons are this repo's own: a path-parameter route matches only when API Gateway sends its
    template (`docs/docs/deployment/aws-serverless.md:273-275`); the authorizer cache key includes
    `context.resourcePath` (`main.tf:239`); and per-route access logs and metrics need one operation
    per route.
- `{proxy+}` is used **only for the A2A and MCP routes** from #989. Their paths come from the protocol
  libraries, not from OAK or the user, so they cannot be listed one by one. This is a scoped
  exception, not a pattern.
  - The docs do not suggest `{proxy+}` as the way to get a deep user path. With this change, a deep
    path is written out whole.

### One route list, one document

- The module renders **one list of routes** into an OpenAPI 3.0.1 document and passes it as the
  `body` of the existing `aws_api_gateway_rest_api.rest_api`.
- The list is built in the root (`state.tf`), as `complete_gateway_endpoints` is today, from:
  - the chat route: `POST /<agent_endpoint>`, plus `GET /<agent_endpoint>` in `rest_polling`
    (`state.tf:75-78`, unchanged condition);
  - every `gateway_endpoints` entry;
  - with #989: `/a2a` and `/a2a/{proxy+}` when `enable_a2a_server`, `/mcp` and `/mcp/{proxy+}` when
    `enable_mcp_server`, each for `GET`, `POST` and `DELETE`.
  - This is the ECS shape: one map built from default, MCP and user parts
    (`ak-aws/containerized/state.tf:75`).
- Each path is rendered as `/<api_base_path>/<api_version>/<path without leading or trailing "/">`,
  **whole, at any depth**.
  - `api_base_path` and `api_version` are used **as given**, not trimmed. The Lambda router and the
    `agent_invoke_url` output build the same prefix untrimmed (`router/common.py:58`,
    `modules/api-gateway/outputs.tf:25`), so the three must agree.
- Methods are grouped under one path object per path, as ECS does
  (`ak-aws/containerized/api_gateway.tf:106-114`, `openapi_paths_block`).
  - `ANY` → `x-amazon-apigateway-any-method`; other methods → their lowercase name.
- Every `{name}` and `{name+}` in a path gets a method-level path `parameters` entry. The import
  rejects a template whose parameter is not declared (#978, `design.md:98-100`).
- Every operation integrates with the request-handler Lambda as today: `aws_proxy`, `httpMethod: POST`,
  `uri` = `var.lambda_function_invoke_arn` (unchanged from `main.tf:114-116`).
- `put_rest_api_mode = "overwrite"`, set explicitly as ECS does
  (`ak-aws/containerized/api_gateway.tf:145-147`). The provider already defaults to `overwrite`; the
  raw AWS API defaults to `merge` (research, claim 3). Being explicit keeps the two modules
  identical, and the intent readable.
- `operationId` uses the ECS format (`ak-aws/containerized/api_gateway.tf:52`), so both AWS modules
  name operations the same way.

### Authorizer and gateway responses move into the document

- `overwrite` deletes anything not in the document (research, claim 2). So the two things the module
  still manages as separate resources move into the body:
  - `aws_api_gateway_authorizer.lambda_authorizer` (`main.tf:229-241`) → a `securitySchemes` entry with
    `x-amazon-apigateway-authorizer`, keeping today's values:
    - `type: request`;
    - the same `identitySource` choice: context values only when `result_ttl_in_seconds == 0`, the
      `Authorization` header first otherwise (`main.tf:236-239`);
    - the same TTL, the same `authorizerUri`, and the same name, `<prefix>-<authorizer.function_name>`.
  - `aws_api_gateway_gateway_response.unauthorized` and `.access_denied` (`main.tf:189-214`) →
    `x-amazon-apigateway-gateway-responses`, with the same status codes and JSON messages.
- A route uses the authorizer when one is configured, **unless the route opts out**.
  - Chat and user routes: they use it, as today (`main.tf:94`).
  - A2A/MCP routes: they opt out, as #989's `authorization = "NONE"` does.
  - The opt-out is an optional field on the **module's** internal `endpoints` list only. The public
    `gateway_endpoints` type does not change.
- `aws_lambda_permission.allow_apigw_authorizer` (`main.tf:217-226`) stays: its
  `.../authorizers/*` source ARN does not depend on how the authorizer is created.

### Resources

| Today | Becomes |
| --- | --- |
| `aws_api_gateway_resource.api`, `.version`, `.main`, `.sub`, `.child` | an OpenAPI path |
| `aws_api_gateway_method.endpoint` | an operation |
| `aws_api_gateway_integration.endpoint` | `x-amazon-apigateway-integration` |
| `aws_api_gateway_authorizer.lambda_authorizer` | `x-amazon-apigateway-authorizer` |
| `aws_api_gateway_gateway_response.unauthorized`, `.access_denied` | `x-amazon-apigateway-gateway-responses` |
| #989's `protocol`, `protocol_proxy` resources, methods and integrations | entries in the route list |
| `aws_api_gateway_rest_api.rest_api` | **kept**, gains `body` and `put_rest_api_mode` |
| `aws_api_gateway_deployment.deployment` | **kept**; `triggers` becomes `sha1` of the document, as ECS (`containerized/api_gateway.tf:176`) |
| `aws_api_gateway_stage.stage`, the log group, `aws_lambda_permission.endpoint` and `.allow_apigw_authorizer` | **unchanged** |

### Validation

- A route list that would build a broken API fails `terraform plan` with a message that names the
  entry. It does not fail with a Terraform internal error, and it never deploys silently. Rejected:
  - an empty segment (`a//b`), in `gateway_endpoints` or `agent_endpoint`;
  - two routes with the same path and method, from any source: a `gateway_endpoints` entry repeating
    the chat route, or `agent_endpoint = "a2a"` while A2A is enabled. Today the first fails
    with `Duplicate object key` (reproduced); the second, on #989, fails at apply with an API Gateway
    conflict, because the ladder and `proxy_routes` both create `/a2a`.
- The existing checks stay: non-empty path and known method (`variables.tf:287-300`).
  - `$default` is in that list but can never pass, because the check compares `upper(ep.method)`
    with a lowercase `"$default"` (`variables.tf:292-294`). It stays rejected; this change does not
    make it reachable. ECS has the same dead entry (`ak-aws/containerized/variables.tf:60`).
- #989's refusal of `gateway_endpoints` under `/a2a` or `/mcp` stays, extends to `agent_endpoint`, and gets
  a corrected reason. Its
  message says the module "would create the same API Gateway resource twice", which a document no
  longer does. The real reason: a static route such as `/a2a/foo` takes precedence over
  `/a2a/{proxy+}`, so it would take that path away from the A2A host. #989 checks only
  `gateway_endpoints`, so `agent_endpoint = "a2a/foo"` passes today and is refused here.
- No depth limit is checked, because there is none.

### Compatibility

- `gateway_endpoints` and `agent_endpoint` keep their types. Every value that deploys today deploys to
  the same URLs, with the same methods and the same authorizer.
- **The Lambda sees the same event.** API Gateway still sends the matched template in
  `event["resource"]`, so `Lambda.register` keys and the router are unchanged. **No Python changes.**
- The authorizer receives the same `resourcePath` and `httpMethod`, so `WebhookRouteMatcher` bypasses
  are unchanged (`ak-py/src/agentkernel/integration/adapter/route_matcher.py:63` reads the concrete
  path).
- **The API id and invoke URL stay the same**, because the existing REST API is updated in place.
  This is expected but not documented: research claim A, tested on the first deployment. If it fails,
  the change becomes breaking and gains an Upgrading section like #978's.
- **The upgrade forgets the old resources; it does not delete them.** Every removed resource address
  gets a `removed { lifecycle { destroy = false } }` block (Terraform ≥ 1.7; the root requires
  `>= 1.9.5`, `serverless/main.tf:14`).
  - Why: Terraform would run the old resources' deletes **after** the import, because the old
    deployment depends on them (`main.tf:131-137`, `:143-145`). AWS does not document whether an
    overwrite import keeps resource or authorizer ids for the same path and name. If it does, a late
    delete would remove part of the new API, and the stage would only show it on the next deployment.
  - Forgetting is safe either way: the import has already made AWS match the document.
  - It is a one-time plan diff ("will no longer be managed by Terraform"), not a user action
    (research claim C).
- Lost, as on ECS (#978 decision 6): `terraform plan` shows a change to one document instead of one
  diff per route.
- The internal module output `api_gateway_authorizer_id` (`modules/api-gateway/outputs.tf:43-46`) is
  removed: the document has no authorizer resource to read an id from. The root module never reads it.
- Unchanged and out of scope: no CORS, and no binary media types. The serverless Terraform sets
  neither today (no `cors` or `binary_media` in `ak-aws/serverless/**/*.tf`).

### Configuration

- **No new `AKConfig` fields.** Nothing in `ak-py` changes.
- **No new root Terraform variables.** `gateway_endpoints`, `agent_endpoint`, `authorizer`,
  `enable_a2a_server` and `enable_mcp_server` already express everything.
- Module-internal only: the `endpoints` element type gains one optional field (the authorizer
  opt-out), and #989's `proxy_routes` variable is removed in favour of it.

### House patterns

- Patterns 1 (pluggable by default) and 3 (classes, not scripts) are about Python components and do not
  apply: no Python changes.
- Pattern 2 (reuse existing configuration) is met: no new field anywhere a user sets.
- It follows the closest sibling, the ECS REST API, for the document's shape, the deployment trigger
  and `put_rest_api_mode`.

### Verification

- The research claims A–D are checked first, on a real deployment, as an **in-place upgrade** of a
  stack built from the current module.
- Then the acceptance set, each an existing example plus one new route:
  - `examples/aws-serverless/openai` (chat plus two plain routes);
  - `examples/aws-serverless/openai-auth` (authorizer, TTL 0, `examples/.../openai-auth/deploy/main.tf:56`);
  - the same example with `result_ttl_in_seconds` removed, so the module default (300,
    `modules/api-gateway/variables.tf:66`) uses the header-first `identitySource`. A call with the header
    succeeds; a call without it gets 401. No example covers this branch today, yet it is the default;
  - `examples/aws-serverless/schedule-openai` (path parameters on four methods);
  - `examples/aws-serverless/slack-openai` (authorizer with webhook bypass);
  - #989's `examples/aws-serverless/a2a-mcp-openai` (authorizer on chat, none on A2A and MCP: the mixed case);
  - one route with five or more segments, called end to end.
- The weekly integration tests for `aws-serverless` pass (`.github/integration-test-config.yaml:71-100`).

### Documentation

- Remove the three-level statements: `serverless/README.md:10`, `:802`;
  `serverless/modules/api-gateway/README.md:11`, `:73`; `common/modules/authorizer/README.md:85`.
- `serverless/modules/api-gateway/README.md`: drop the `api_gateway_authorizer_id` output row (`:69`)
  and #989's `proxy_routes` rows, and describe the document.
- Surfaces #989 adds, which go stale here: its `.agents/skills/ak-dev-architecture/SKILL.md:698`
  (`authorization = "NONE"`, "add `proxy_routes`") and its `serverless/README.md:801` ("allows three path
  levels and no catch-all"). Line numbers are on #989's branch and move when it merges.
- `docs/docs/deployment/aws-serverless.md`: next to the `gateway_endpoints` example (`:265-271`), say a
  path may have any number of segments.

## Non-goals

- **The WebSocket API** (`modules/websocket-api-gateway`). It is unaffected.
- **Response streaming on the serverless REST API.** The Lambda REST router does not stream
  (`serverless/README.md:466`).
- **A per-route authorizer opt-out on `gateway_endpoints`.** Webhooks already bypass inside the
  authorizer through `WebhookRouteMatcher`. A user-facing opt-out is a separate feature.
- **Adding CORS or binary media types** to the serverless REST API.
- **The ECS, GCP and Azure modules.** They are read as precedent, not edited.
- **Fixing the `api_base_path` description**, which says "Set to null or empty to omit" while its
  validation rejects both outside WebSocket mode (`variables.tf:229-237`). Pre-existing.

## Decisions taken

1. **The body, not a depth check.** It removes the cause and makes serverless match the other targets.
   A depth check would make a limit official that no other target has.
2. **Authorizer and gateway responses go into the document.** Required by `overwrite` (research, claims
   2–3). Rejected: `merge` mode, which would keep deleted routes alive across applies.
3. **The opt-out is module-internal.** A2A/MCP need it; users have not asked for it.
4. **#989 merges first.** This change then replaces #989's `proxy_routes` resources with list entries.
   Doing it the other way round would make #989 discard its Terraform before review.
5. **Old resources are forgotten, not destroyed** (`removed` blocks). Rejected: relying on the deletes
   failing harmlessly with "not found", which nothing documents.
6. **Where the two AWS modules could differ, match ECS.** `operationId`, `put_rest_api_mode`, the
   deployment trigger and the absence of `fail_on_warnings` all follow
   `ak-aws/containerized/api_gateway.tf`. Changing them is raised below for both modules together, not
   for serverless alone.

## Open questions

- **Release type: settled, `fixed` and `breaking`.** Research claim A held: the first deployment updated
  the REST API in place, with the same id. The change still ships a `breaking` fragment next to the
  `fixed` one, because `overwrite` deletes a route, authorizer or gateway response added to the REST API
  outside the module, and `api_gateway_authorizer_id` is removed. To migrate, move anything added outside
  the module into `gateway_endpoints` or the module's other inputs before applying.
- **Order with #989.** This design assumes #989 merges first (decision 4). If the team prefers this
  change first, #989 rebases onto the document and adds its A2A/MCP routes as list entries instead.
  Reviewer's call.
- **`fail_on_warnings`, for both AWS modules?** It defaults to `false`, so an import warning (a field
  AWS ignored) does not fail the apply. That is a quiet failure of the kind this issue is about. ECS
  does not set it. Recommendation: check in the first deployment that the document imports with no
  warnings; if so, turn it on in both modules in one follow-up.
- **A Terraform test suite?** The part that changes most, the rendered document, has no automated test.
  A `*.tftest.hcl` with `mock_provider "aws"` could check it offline. The repo has none today, so adding
  one is a new pattern for the team to decide on, not something to introduce in this change alone.
- **Authorizer name as an OpenAPI key.** The authorizer is named `<prefix>-<authorizer.function_name>`
  and becomes a `securitySchemes` key, which OpenAPI limits to `[a-zA-Z0-9._-]`. Whether `prefix` or
  `function_name` can hold other characters is unchecked. Checked in the first deployment; if they can,
  add a validation on them or use a fixed key.
- **`operationId` collisions, for both AWS modules.** The ECS format maps `GET /a-b` and `GET /a/b` to
  the same id. AWS does not document whether the import rejects that. Checked in the first deployment;
  if it is rejected, it fails the apply loudly, and both modules are fixed together.
