# #985: HTTP routes in async (WebSocket) mode on AWS

An `async` AWS deployment gets an API Gateway REST API beside its WebSocket API, so webhooks, A2A, MCP, AG-UI and
thread reads reach it over HTTP while chat stays on the WebSocket. On ECS, WebSocket chat also records threads. No
new `AKConfig` fields or Terraform variables.

_Evidence at `develop` @ `696fb287`; ECS points marked "(#978)" are at `feature/978-ecs-rest-api-sse` @ `e8fed3ae`;
thread points marked "(dev)" are at `develop` @ `d54e8ba3`. Paths are relative to `ak-py/src/agentkernel/` unless
they start with a top-level folder._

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
- ECS WebSocket chat never records a thread (moved here from #967, closed: #962 delivered REST-mode threads).
  - `_enqueue_chat` sends to SQS with no user-message record and no `thread` attribute
    (`deployment/aws/containerized/core/api/websocket_api.py:375` (dev)).
  - So the runner skips the reply too (`pipeline/agent_runner.py:329` (dev)).
  - REST records through `ThreadRequestHandler` (`integration/thread/thread_chat.py:312-337` (dev)); the WebSocket
    API has no `request_handler` to swap in.
- Already in place: Lambda's CloudWatch account role (`serverless/state.tf:228-229`; ECS via #978) and both startup
  store checks (`pipeline/io_handler.py:244-255`, `integration/agui/queue_handler.py:87-91`).

## Requirements

### The change

Dashed boxes are new or changed.

```mermaid
graph LR
    WSC[Browser chat] -->|wss| WS[WebSocket API]
    HC[Slack, A2A, MCP, AG-UI, threads] -->|https| REST[REST API]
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
  - ECS: `length(var.gateway_endpoints) > 0`, `var.enable_mcp_server` or `var.create_dynamodb_thread_table`.
  - None declared: plans exactly as today.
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
  - ECS: create the DynamoDB table and IAM only when `gateway_endpoints` or `enable_mcp_server` creates the REST
    API in `async`; thread routes alone need no response store
    (`containerized/dynamodb.tf:5`, `iam.tf:41`, `:117`, `rest_service.tf:55`).
  - ECS: widen #978's store env block from `queue_mode && !websocket_mode` to also cover `async` with the REST API.
    It injects the DynamoDB table name and the Redis/Valkey URL (`containerized/modules/rest-service/main.tf:40-52`
    (#978)); today it is off in `async`.
  - Writer and reader both run in the ECS REST service (`pipeline/io_handler.py:126-133`), which already reaches
    Redis for sessions (`containerized/modules/rest-service/main.tf:4-9`).
- A mismatched store fails at startup through existing checks (`pipeline/io_handler.py:244-255`,
  `integration/agui/queue_handler.py:87-91`, which tests `supports_chunk_streaming()`, not the type name).
  - AG-UI with a DynamoDB store: the service refuses to start with an `AKConfigError` naming redis or valkey
    (`integration/agui/queue_handler.py:67`, `:87-91`).
  - `terraform plan` cannot catch it: whether the app mounts AG-UI lives in app code. The ECS deployment docs
    state that AG-UI in `async` needs a Redis or Valkey response store.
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
- HTTP routes need no Python change: `AWSWebsocketAPI.run(handlers=[...])` already serves HTTP handlers.
- Thread reads are exposed without the user listing them, so recording never runs with no read route.
  - Python: `AWSWebsocketAPI.run` mounts `ThreadRESTRequestHandler` when a `thread` block is configured
    (`core/config.py:1701`), unless the app already passes one (`integration/thread/thread_chat.py:390` (dev)).
  - Terraform: in `async`, `create_dynamodb_thread_table` adds the two read routes, `GET threads` and
    `GET threads/{session_id}` (`thread_chat.py:418`, `:439` (dev)), the way `enable_mcp_server` adds `/mcp`
    (`containerized/state.tf:59`). That creates the REST API (rule above).
  - A thread store Terraform does not create (Redis/Valkey `thread.type`) is invisible to it: the user lists the
    `threads` routes in `gateway_endpoints`, and the ECS docs say so.

### Threads on ECS WebSocket chat

- Reads and writes land together, so no thread is recorded that nobody can read (reads: ECS section above).
- The WebSocket chat route records the user message before enqueueing, in queue mode only.
  - Not in WS direct mode (`_process_chat_direct`, `websocket_api.py:395` (dev)), which is being removed.
  - Skip deferred (`schedule`) requests, as REST does (`thread_chat.py:309`, `:337` (dev)).
- Pull the core of `ThreadRequestHandler._record_user_message` (`thread_chat.py:355-381` (dev)) into one shared
  helper that raises plain errors (`ValueError`, `PermissionError`), not `HTTPException`.
  - The REST route maps them to 400/403 as today; the WebSocket route maps them to its own error response.
  - The principal is already on the body before enqueue (`websocket_api.py:459` (dev)).
- Add a `thread` custom attribute to the SQS message.
  - It reaches the runner as `QueueMessage.attributes` (`pipeline/transport/sqs.py:248`), so the runner needs no
    change (`pipeline/agent_runner.py:302-329` (dev)).
- Recording turns on when a `thread` block is configured; no new parameter.
  - Follows the house rule that a `thread` block's presence is its own enablement.
  - Differs from REST, where the app opts in by passing `request_handler=ThreadRequestHandler()`;
    `AWSWebsocketAPI.run` has no such parameter.
- Record first, enqueue second, as REST does (`thread_chat.py:337-339` (dev)).
  - Enqueueing first could let the runner record the reply before the user message lands, out of order.
  - Failure behaviour, same as REST today: if the enqueue fails after recording, the thread keeps a user message
    with no reply, and a client retry records it again. Thread stores append with no `request_id` key
    (`integration/thread/recorder.py:64`).
  - Making recording idempotent is #1032, for REST and WebSocket together (Non-goals).

### Outputs

- REST API id, stage and log group outputs follow the rule above, not "not `async`".
  - ECS log group: `containerized/outputs.tf:31`, `:36` (#978); id and stage already use `try()`.
- `agent_invoke_url` is null in `async`: chat is not on the REST API.
  - Lambda today prints the chat URL whenever the REST API exists (`serverless/modules/api-gateway/outputs.tf:23-26`).
  - ECS already nulls it (`containerized/outputs.tf:41` (#978)).
- `response_store_table_name` follows the store rule (`containerized/outputs.tf:81` (#978)).

### Configuration

- No new `AKConfig` fields. Existing blocks reused as they are:
  - `execution.response_store` (`_ResponseStoreConfig`, `core/config.py:673`, `:941`): its `type` picks the store,
    as in the REST modes. Nothing enables it implicitly; Terraform only injects connection detail.
  - `execution.mode` and `execution.message_type`: unchanged; `async` still means WebSocket chat.
  - `thread` (`_ThreadStoreConfig`, `core/config.py:1701`): selects the thread store, and its presence turns on
    WebSocket thread recording on ECS.
- No new Terraform variables; `gateway_endpoints`, `enable_mcp_server` (ECS), `authorizer` and
  `create_*_response_store` (Lambda) now apply in `async`.
  - `gateway_endpoints` (and on ECS, `enable_mcp_server` or `create_dynamodb_thread_table`) implicitly creates the
    REST API in `async`.

### Behavioural changes

- Lambda `async`: a REST event is routed, not a 500; `register` with a method works; `LambdaWebhookHost` builds.
- `async` stacks with no `gateway_endpoints`, no MCP and (ECS) no `create_dynamodb_thread_table`: unchanged.
  - Exception, Lambda: `create_*_response_store` set without endpoints now creates its store, where today the plan
    fails validation (`serverless/variables.tf:133-136`). Stacks that plan today are unaffected.
- Lambda `async`: `create_*_response_store` creates a store, unused until #932.
- ECS `async` queue mode with a `thread` block: WebSocket chat now records threads.
- ECS `async` with a `thread` block: the thread read routes are mounted; with `create_dynamodb_thread_table`, a
  REST API carrying them is created.

### Tests, docs and skills

- Terraform `plan`, one case per configuration, both stacks unless named:
  - `async`, no `gateway_endpoints`, no MCP, (ECS) no `create_dynamodb_thread_table`, (Lambda) no
    `create_*_response_store`: no REST API, no response store, no authorizer; plan matches today's.
  - Lambda `async` with a `create_*_response_store` only: the store, no REST API.
  - `async` with `gateway_endpoints`: REST API with only the declared routes; no chat or poll route.
    - Lambda: authorizer only when `authorizer` is set; store only when a `create_*_response_store` is set.
    - ECS: response store table, IAM and env present.
  - ECS `async` with `enable_mcp_server` only: REST API with the MCP route; store present.
  - ECS `async` with `create_dynamodb_thread_table` only: REST API with the two thread read routes; no response
    store.
- Python:
  - Lambda: router by event shape, `register` with a method, `RESTLambdaRouter` in `async` (route served,
    chat 400), `LambdaWebhookGuard` in `async`.
  - Shared recording helper: plain errors; the REST route still answers 400/403.
  - ECS WebSocket chat: user message recorded and `thread` attribute set; skipped for `schedule`; nothing recorded
    when the helper rejects.
  - `AWSWebsocketAPI.run`: thread read routes mounted with a `thread` block, once even if the app passes them too.
- Example: `async` Lambda with a Slack webhook beside WebSocket chat.
- Docs and `ak-dev-architecture`: Lambda router selection, `LambdaWebhookGuard` modes, threads in ECS `async`.
- ECS deployment docs: AG-UI in `async` needs a Redis or Valkey response store; DynamoDB fails at startup.

## Non-goals

- A2A/MCP (#932), AG-UI and threads on Lambda.
- AG-UI over WebSocket (#1010).
- SSE on Lambda (#894) or ECS (#978).
- Kubernetes (already serves both), GCP, Azure.
- Outbound-connecting platforms (Slack Socket Mode) and pollers: no inbound HTTP.
- Thread recording in WS direct mode.
- Idempotent thread recording (#1032), since REST has the same gap.

## Open questions

- None. Settled: one Lambda for both APIs; ECS store only with the REST API; Lambda store ban lifted now;
  WebSocket thread recording turns on with the `thread` block.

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
