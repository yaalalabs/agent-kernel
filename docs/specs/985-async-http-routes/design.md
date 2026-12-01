# #985: HTTP routes in async (WebSocket) mode on AWS

An `async` AWS deployment gets an API Gateway REST API beside its WebSocket API, so webhooks, A2A, MCP and AG-UI
reach it over HTTP while chat stays on the WebSocket. No new `AKConfig` fields or Terraform variables.

_Evidence at `develop` @ `696fb287`; ECS points marked "(#978)" are at `feature/978-ecs-rest-api-sse` @ `e8fed3ae`.
Paths are relative to `ak-py/src/agentkernel/` unless they start with a top-level folder._

## Motivation

- No HTTP way in exists in `async`.
  - Both APIs are gated off (`serverless/state.tf:41`, `containerized/api_gateway.tf:2`).
  - Both stacks refuse `gateway_endpoints` (`serverless/variables.tf:302-305`, `containerized/variables.tf:65-68`).
- A response store is banned in `async`, though A2A, MCP and AG-UI callers wait in it.
  - Lambda: `serverless/variables.tf:133-136`, `:148-151`, `:159-162`; `serverless/state.tf:48-51`.
  - ECS: `containerized/dynamodb.tf:5`, `containerized/iam.tf:41`.
  - The pipeline expects one in every mode (`pipeline/io_handler.py:244-255`, `pipeline/response_handler.py:73-81`).
- ECS Python already serves HTTP in `async`; only Terraform blocks it
  (`deployment/aws/containerized/core/api/websocket_api.py:531-539`, `pipeline/io_handler.py:103`).
- Lambda Python refuses HTTP in `async`.
  - Router picked from config: a REST event gets a 500 (`deployment/aws/serverless/aklambda.py:34`).
  - `Lambda.register` with a method raises (`deployment/aws/serverless/core/router/ws_lambda.py:514-515`).
  - `LambdaWebhookGuard` refuses `async` (`deployment/aws/serverless/core/webhook_host.py:121-125`).
  - Both APIs already call one request-handler Lambda (`serverless/state.tf:247-248`, `:272-276`).
- Lambda has only messaging webhooks today: A2A/MCP wait on #932; AG-UI and threads have no Lambda routes.
- Already in place: Lambda's CloudWatch account role (`serverless/state.tf:228-229`; ECS via #978) and both startup
  store checks (`pipeline/io_handler.py:244-255`, `integration/agui/queue_handler.py:87-91`).

## Requirements

### The change

Dashed boxes are new or changed.

```mermaid
graph LR
    WSC[Browser chat] -->|wss| WS[WebSocket API]
    HC[Slack, A2A, MCP, AG-UI] -->|https| REST[REST API]
    WS --> BE[Lambda: router per event<br/>ECS: IO service]
    REST --> BE
    BE --> Q[Queue] --> AR[Agent runner] --> RH[Response handler]
    RH -->|chat push| WS
    RH -->|A2A, MCP, AG-UI| RS[(Response store)]
    RH -->|bot replies| P[Platform API]
    classDef changed stroke-dasharray: 5 4,stroke-width:2px
    class REST,BE,RS changed
```

### Dependencies

- ECS builds on #978's REST API (PR #1005, in review); #985 merges after it and ungates that, not today's HTTP API.
- A2A/MCP on Lambda come with #932; #985 only makes the route reachable and the store allowed.

### When the REST API exists in `async`

- Existing config decides; no enable flag.
  - Lambda: `enable_api_gateway` and `length(var.gateway_endpoints) > 0`.
  - ECS: `length(var.gateway_endpoints) > 0` or `var.enable_mcp_server`.
  - Neither declared: plans exactly as today.
- Drop the `gateway_endpoints` `async` validation (`serverless/variables.tf:302-305`;
  `containerized/variables.tf:85-88` (#978)).
- Never expose the chat endpoint in `async`; chat stays on the WebSocket.
  - Lambda: use `var.gateway_endpoints` alone, not `complete_gateway_endpoints` (`serverless/state.tf:75-79`).
  - ECS: leave `default_gateway_map` out of `gateway_endpoints_map` in `async` (`containerized/state.tf:41`, `:75`
    (#978)).
  - A chat POST that reaches the backend gets 400 (`pipeline/request_handler.py:556-560`; Lambda matches).

### Response store

- The user picks the store; Terraform provisions it and injects connection detail, never the store type.
  - Lambda: drop the three `async` validations and the `!local.is_websocket_mode` term
    (`serverless/variables.tf:133-136`, `:148-151`, `:159-162`; `serverless/state.tf:48-51`).
  - ECS: create the DynamoDB table and IAM only when the REST API exists in `async`
    (`containerized/dynamodb.tf:5`, `iam.tf:41`, `:117`, `rest_service.tf:55`).
  - ECS: widen #978's store env block from `queue_mode && !websocket_mode` to also cover `async` with the REST API.
    It injects the DynamoDB table name and the Redis/Valkey URL (`containerized/modules/rest-service/main.tf:40-52`
    (#978)); today it is off in `async`.
  - Writer and reader both run in the ECS REST service (`pipeline/io_handler.py:126-133`), which already reaches
    Redis for sessions (`containerized/modules/rest-service/main.tf:4-9`).
- A mismatched store fails at startup through existing checks (`pipeline/io_handler.py:244-255`,
  `integration/agui/queue_handler.py:87-91`, which tests `supports_chunk_streaming()`, not the type name).
- Chat replies are still pushed, never stored (`pipeline/response_handler.py:83-87`,
  `deployment/aws/serverless/akresponsehandler.py:155-157`).

### Lambda routing

- `Lambda` picks the router per event.
  - Top-level `httpMethod` → `RESTLambdaRouter`; `requestContext.connectionId` → `WSLambdaRouter`; else today's
    error. Not `routeKey`: HTTP API (v2) events carry one too.
  - Each router is built on first use, so a mode never builds the router it doesn't need.
- `Lambda.register(route, method=...)` in `async` registers an HTTP route; without a method, a WebSocket route.
- `RESTLambdaRouter` in `async` serves registered routes only.
  - No chat or poll routes, so it skips the store check and mode error
    (`deployment/aws/serverless/core/router/rest_lambda.py:62-65`, `:81`).
  - The chat path answers 400 with the pipeline's message.
- `LambdaWebhookGuard` accepts `async`, either message type; other checks unchanged.
  - Stream runners already send platform replies whole (`deployment/aws/serverless/akagentrunner.py:338-340`).
- The REST API keeps its Lambda authorizer in `async`.
  - Drop the `authorizer` `async` validation (`serverless/variables.tf:323-326`); `$connect` still authenticates in
    Python, and webhooks use the `WebhookRouteMatcher` bypass.

### ECS

- #978's REST API resources switch from `!local.is_websocket_mode` to the rule above: VPC link, REST API, log group,
  deployment, stage, throttling (`containerized/api_gateway.tf:131-132`, `:139-140`, `:164-165`, `:171-172`,
  `:184-185`, `:217-218` (#978)).
  - No NLB; the WebSocket path keeps its V1 link and NLB (`containerized/api_gateway_ws.tf:32-35`).
  - The CloudWatch account role is already mode-free in #978 (`containerized/api_gateway_ws.tf:73-99` (#978)).
- No Python change: `AWSWebsocketAPI.run(handlers=[...])` already serves HTTP handlers.

### Outputs

- REST API id, stage and log group outputs follow the rule above, not "not `async`".
  - ECS log group: `containerized/outputs.tf:31`, `:36` (#978); id and stage already use `try()`.
- `agent_invoke_url` is null in `async`: chat is not on the REST API.
  - Lambda today prints the chat URL whenever the REST API exists (`serverless/modules/api-gateway/outputs.tf:23-26`).
  - ECS already nulls it (`containerized/outputs.tf:41` (#978)).
- `response_store_table_name` follows the store rule (`containerized/outputs.tf:81` (#978)).

### Configuration

- No new `AKConfig` fields; `config.yaml` selects `execution.response_store.type`.
- No new Terraform variables; `gateway_endpoints`, `enable_mcp_server` (ECS), `authorizer` and
  `create_*_response_store` (Lambda) now apply in `async`.

### Behavioural changes

- Lambda `async`: a REST event is routed, not a 500; `register` with a method works; `LambdaWebhookHost` builds.
- `async` stacks with no `gateway_endpoints` and no MCP: unchanged.
- Lambda `async`: `create_*_response_store` creates a store, unused until #932.

### Tests, docs and skills

- Terraform: `plan` cases for `async` with and without `gateway_endpoints`, both stacks: REST API, store and
  authorizer present, chat route absent.
- Python: router by event shape, `register` with a method, `RESTLambdaRouter` in `async` (route served, chat 400),
  `LambdaWebhookGuard` in `async`.
- Example: `async` Lambda with a Slack webhook beside WebSocket chat.
- Docs and `ak-dev-architecture`: Lambda router selection, `LambdaWebhookGuard` modes.

## Non-goals

- A2A/MCP (#932), AG-UI and threads on Lambda.
- AG-UI over WebSocket (#1010).
- SSE on Lambda (#894) or ECS (#978).
- Kubernetes (already serves both), GCP, Azure.
- Outbound-connecting platforms (Slack Socket Mode) and pollers: no inbound HTTP.
- Threads on ECS (#967).

## Open questions

- None. Settled: one Lambda for both APIs; ECS store only with the REST API; Lambda store ban lifted now.

## Verified, and what needs a live stack

- Two APIs, one Lambda: checked in code and AWS docs, not deployed.
  - Each API adds its own invoke permission with a generated id, scoped by `source_arn`
    (`serverless/modules/api-gateway/main.tf:120-125`, `serverless/modules/websocket-api-gateway/main.tf:85-90`).
  - AWS sets no limit on APIs per function; the 20 KB policy cap is far off.
- Redis store in ECS `async`: checked in code, not deployed.
  - Startup checks accept Redis in any mode (`pipeline/io_handler.py:244-255`,
    `integration/agui/queue_handler.py:87-112`).
  - AG-UI is handled before any mode branch (`pipeline/agent_runner.py:65-66`, `pipeline/response_handler.py:77-81`).
  - Needs #978's URL injection widened to `async` (Response store above).
- Needs a live stack: a Slack webhook answered on the REST API while chat streams on the WebSocket, both stacks.
