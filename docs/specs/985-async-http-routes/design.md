# #985: HTTP routes in async (WebSocket) mode on AWS

In `async` mode, an AWS deployment serves chat over a WebSocket and has no HTTP way in, so webhooks, A2A, MCP and
AG-UI cannot reach it. This design adds an API Gateway REST API beside the WebSocket API, on both Lambda and ECS.
Browser chat stays on the WebSocket; everything else comes in over HTTP. On ECS, WebSocket chat also starts
recording conversation threads. No new `AKConfig` fields or Terraform variables.

Terms used below:

- **`async` mode**: `execution.mode: async`. Chat runs over an API Gateway WebSocket API.
- **REST API**: an API Gateway REST API (v1). #978 moved ECS to it from the HTTP API (v2) because it can stream.
- **Response store**: where the agent runner leaves a reply for a caller waiting on HTTP (A2A, MCP, AG-UI).
  WebSocket chat never uses it; its replies are pushed.
- **Queue mode**: requests go through a queue to a separate agent runner.
- **Record a thread**: save a chat message to the conversation thread, so it can be read back later.

_Evidence at `develop` @ `b5d90b93`, which includes #978 (PR #1005). Paths are relative to `ak-py/src/agentkernel/`
unless they start with a top-level folder._

## Motivation

- An `async` deployment has no HTTP way in.
  - Both stacks switch their HTTP-side API off in `async` (`serverless/state.tf:41`,
    `containerized/api_gateway.tf:132`).
  - Both refuse `gateway_endpoints` in `async` (`serverless/variables.tf:302-305`, `containerized/variables.tf:85-88`).
- `async` bans the response store, yet A2A, MCP and AG-UI callers wait for their reply there.
  - Lambda: `serverless/variables.tf:133-136`, `:148-151`, `:159-162`; `serverless/state.tf:48-51`.
  - ECS: `containerized/dynamodb.tf:5`, `containerized/iam.tf:41`.
  - The pipeline expects a store in every mode (`pipeline/io_handler.py:245-256`, `pipeline/response_handler.py:89-98`).
- On ECS, only Terraform is in the way: the Python service already serves HTTP routes in `async`
  (`deployment/aws/containerized/core/api/websocket_api.py:559-567`, `pipeline/io_handler.py:103`).
- On Lambda, the Python side refuses HTTP in `async` too.
  - The router is chosen from config, not from the event, so a REST event gets a 500
    (`deployment/aws/serverless/aklambda.py:34`).
  - `Lambda.register` with an HTTP method raises (`deployment/aws/serverless/core/router/ws_lambda.py:541-542`).
  - `LambdaWebhookGuard` rejects `async` (`deployment/aws/serverless/core/webhook_host.py:121-125`).
  - Both APIs already invoke the same request-handler Lambda (`serverless/state.tf:247-248`, `:272-276`).
- On Lambda, only messaging webhooks would use it today: A2A/MCP wait on #932, and AG-UI and threads have no Lambda
  routes.
- ECS WebSocket chat never records a thread (moved here from #967, closed: #962 delivered threads for REST chat).
  - `_enqueue_chat` queues the request without recording the user message or setting the `thread` attribute
    (`deployment/aws/containerized/core/api/websocket_api.py:375`).
  - Without that attribute, the runner does not record the reply either (`pipeline/agent_runner.py:329`).
  - REST chat records through `ThreadRequestHandler` (`integration/thread/thread_chat.py:312-337`). The WebSocket
    API has no `request_handler` parameter to plug it into.
- Already in place:
  - The CloudWatch account role (Lambda `serverless/state.tf:228-229`, ECS `containerized/api_gateway_ws.tf:73-99`).
  - Both startup checks on the store (`pipeline/io_handler.py:245-256`, `integration/agui/queue_handler.py:87-91`).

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

- ECS builds on the REST API from #978 (PR #1005, merged to `develop`). This design turns that REST API on in
  `async` too.
- A2A/MCP on Lambda arrive with #932. This design only makes their route reachable and allows the store.

### When the REST API is created in `async`

- No new switch: settings the user already sets decide.
  - Lambda: `enable_api_gateway` is true and `gateway_endpoints` is not empty.
  - ECS: `gateway_endpoints` is not empty, `enable_mcp_server` is set, or `create_dynamodb_thread_table` is set.
  - None of these: the plan is exactly today's.
- Remove the validation that refuses `gateway_endpoints` in `async` (`serverless/variables.tf:302-305`;
  `containerized/variables.tf:85-88`).
- The chat endpoint never goes on the REST API in `async`; chat stays on the WebSocket.
  - Lambda: build the routes from `var.gateway_endpoints` alone, not `complete_gateway_endpoints`, which adds the
    chat endpoint (`serverless/state.tf:75-79`).
  - ECS: leave `default_gateway_map` (the chat route) out of `gateway_endpoints_map` (`containerized/state.tf:41`,
    `:75`).
  - A chat POST that still reaches the backend gets a 400 (`pipeline/request_handler.py:665-669`; Lambda does the
    same).

### Response store

- The user picks the store type in `config.yaml`. Terraform creates the resources and passes connection details,
  never the type.
  - Lambda: remove the three `async` validations and the `!local.is_websocket_mode` condition
    (`serverless/variables.tf:133-136`, `:148-151`, `:159-162`; `serverless/state.tf:48-51`).
  - ECS: create the DynamoDB table and its IAM only when `gateway_endpoints` or `enable_mcp_server` creates the REST
    API. Thread routes alone need no response store (`containerized/dynamodb.tf:5`, `iam.tf:41`, `:117`,
    `rest_service.tf:56`).
  - ECS: #978's block that injects the store's DynamoDB table name and Redis/Valkey URL runs only for
    `queue_mode && !websocket_mode`, so today it is off in `async`. Widen it to also cover `async` when the REST API
    exists (`containerized/modules/rest-service/main.tf:40-52`).
  - The store's writer and reader both run in the ECS REST service (`pipeline/io_handler.py:126-133`), which already
    reaches Redis for sessions (`containerized/modules/rest-service/main.tf:4-9`).
- A wrong store fails at startup, through checks that exist today (`pipeline/io_handler.py:245-256`,
  `integration/agui/queue_handler.py:87-91`). The AG-UI check tests `supports_chunk_streaming()`, not the type name.
  - Example: AG-UI with a DynamoDB store. The service refuses to start with an `AKConfigError` that names Redis or
    Valkey (`integration/agui/queue_handler.py:67`, `:87-91`).
  - `terraform plan` cannot catch this, because the app code decides whether AG-UI is mounted. The ECS deployment
    docs say that AG-UI in `async` needs a Redis or Valkey response store.
- Chat replies are still pushed over the WebSocket, never stored (`pipeline/response_handler.py:100-103`,
  `deployment/aws/serverless/akresponsehandler.py:162-166`).

### Lambda routing

- `Lambda` chooses the router for each event, from the event's shape.
  - A top-level `httpMethod` means a REST event: `RESTLambdaRouter`.
  - A `requestContext.connectionId` means a WebSocket event: `WSLambdaRouter`.
  - Anything else gets today's error.
  - Not `routeKey`: HTTP API (v2) events carry one too.
  - Each router is built the first time it is needed, so a deployment never builds a router it does not use.
- `Lambda.register(route, method=...)` in `async`: with a method it registers an HTTP route; without one, a
  WebSocket route.
- In `async`, `RESTLambdaRouter` serves only the routes the app registered.
  - It has no chat or poll routes, so it skips the store and credential-store checks and the mode error
    (`deployment/aws/serverless/core/router/rest_lambda.py:65-70`, `:86`).
  - A request to the chat path gets a 400 with the pipeline's message.
- `LambdaWebhookGuard` accepts `async` with either message type. Its other checks are unchanged.
  - Streaming runners already send platform replies as one message
    (`deployment/aws/serverless/akagentrunner.py:365-367`).
- The REST API keeps its Lambda authorizer in `async`.
  - Remove the validation that refuses `authorizer` in `async` (`serverless/variables.tf:323-326`). The WebSocket
    `$connect` still authenticates in Python, and webhooks skip the authorizer through `WebhookRouteMatcher`.

### ECS

- #978's REST API resources switch from "not `async`" (`!local.is_websocket_mode`) to the rule above: VPC link,
  REST API, log group, deployment, stage and throttling (`containerized/api_gateway.tf:131-132`, `:139-140`,
  `:164-165`, `:171-172`, `:184-185`, `:217-218`).
  - No new NLB: the WebSocket path keeps its own V1 VPC link and NLB (`containerized/api_gateway_ws.tf:32-35`).
  - The CloudWatch account role is already created in every mode (`containerized/api_gateway_ws.tf:73-99`).
- HTTP routes need no Python change: `AWSWebsocketAPI.run(handlers=[...])` already serves HTTP handlers.
- The thread read routes are exposed without the user listing them, so threads are never recorded with no way to
  read them.
  - Python: when a `thread` block is configured, `AWSWebsocketAPI.run` mounts `ThreadRESTRequestHandler`
    (`core/config.py:1903`), unless the app already passes one (`integration/thread/thread_chat.py:390`).
  - Terraform: in `async`, `create_dynamodb_thread_table` adds the two read routes, `GET threads` and
    `GET threads/{session_id}` (`thread_chat.py:418`, `:439`), the same way `enable_mcp_server` adds `/mcp`
    (`containerized/state.tf:68`). That creates the REST API (rule above).
  - Terraform cannot see a thread store it did not create (a Redis or Valkey `thread.type`). In that case the user
    lists the `threads` routes in `gateway_endpoints`, and the ECS docs say so.

### Threads on ECS WebSocket chat

- Recording and reading arrive together, so no thread is recorded that nobody can read (reading: ECS section above).
- In queue mode, the WebSocket chat route records the user message before queueing the request.
  - Not in WS direct mode (`_process_chat_direct`, `websocket_api.py:395`), which is being removed.
  - Skip deferred (`schedule`) requests, as REST does (`thread_chat.py:309`, `:337`).
- Move the core of `ThreadRequestHandler._record_user_message` (`thread_chat.py:355-381`) into one shared helper. It
  raises plain errors (`ValueError`, `PermissionError`) instead of `HTTPException`.
  - REST chat turns them into 400/403, as today; WebSocket chat turns them into its own error response.
  - The caller's principal is already on the request body before it is queued (`websocket_api.py:459`).
- Add a `thread` attribute to the SQS message.
  - The runner receives it in `QueueMessage.attributes` (`pipeline/transport/sqs.py:248`), so the runner needs no
    change (`pipeline/agent_runner.py:302-329`).
- Recording turns on when a `thread` block is configured; there is no new parameter.
  - This follows the house rule that a `thread` block's presence is its own on-switch.
  - REST differs: there the app opts in by passing `request_handler=ThreadRequestHandler()`.
    `AWSWebsocketAPI.run` has no such parameter.
- Record first, queue second, as REST does (`thread_chat.py:337-339`).
  - Queueing first could let the runner record the reply before the user message, out of order.
  - On failure, same as REST today: if queueing fails after recording, the thread holds a user message with no
    reply, and a client retry records it again. Thread stores append with no `request_id` key to spot the repeat
    (`integration/thread/recorder.py:64`).
  - Making recording safe to repeat is #1032, for REST and WebSocket together (Non-goals).

### Outputs

- The REST API id, stage and log group outputs follow the rule above instead of "not `async`".
  - ECS log group: `containerized/outputs.tf:31`, `:36`. The id and stage outputs already use `try()`.
- `agent_invoke_url` is null in `async`, because chat is not on the REST API.
  - Lambda today prints the chat URL whenever the REST API exists (`serverless/modules/api-gateway/outputs.tf:23-26`).
  - ECS already sets it to null (`containerized/outputs.tf:41`).
- `response_store_table_name` follows the store rule (`containerized/outputs.tf:81`).

### Configuration

- No new `AKConfig` fields. These existing blocks are reused as they are:
  - `execution.response_store` (`_ResponseStoreConfig`, `core/config.py:674`, `:942`): its `type` picks the store,
    as in the REST modes. Nothing turns it on implicitly; Terraform only passes connection details.
  - `execution.mode` and `execution.message_type`: unchanged; `async` still means chat over the WebSocket.
  - `thread` (`_ThreadStoreConfig`, `core/config.py:1903`): picks the thread store, and its presence turns on
    WebSocket thread recording on ECS.
- No new Terraform variables. `gateway_endpoints`, `enable_mcp_server` (ECS), `authorizer` and
  `create_*_response_store` (Lambda) now also apply in `async`.
  - In `async`, `gateway_endpoints` creates the REST API; on ECS, so do `enable_mcp_server` and
    `create_dynamodb_thread_table`.

### Behavioural changes

- Lambda `async`: a REST event is routed instead of getting a 500; `register` with a method works;
  `LambdaWebhookHost` builds.
- `async` stacks with no `gateway_endpoints`, no MCP and (ECS) no `create_dynamodb_thread_table`: no change.
  - Exception, Lambda: setting `create_*_response_store` without endpoints now creates the store, where today the
    plan fails validation (`serverless/variables.tf:133-136`). Any stack that plans today is unaffected.
- Lambda `async`: `create_*_response_store` creates a store, unused until #932.
- ECS `async` in queue mode with a `thread` block: WebSocket chat now records threads.
- ECS `async` with a `thread` block: the thread read routes are mounted; with `create_dynamodb_thread_table`, a REST
  API serving them is created.

### Tests, docs and skills

- Terraform `plan`, one case per configuration, on both stacks unless one is named:
  - `async` with no `gateway_endpoints`, no MCP, (ECS) no `create_dynamodb_thread_table` and (Lambda) no
    `create_*_response_store`: no REST API, no response store, no authorizer; the plan matches today's.
  - Lambda `async` with only a `create_*_response_store`: the store, and no REST API.
  - `async` with `gateway_endpoints`: a REST API with only the declared routes; no chat or poll route.
    - Lambda: an authorizer only when `authorizer` is set; a store only when a `create_*_response_store` is set.
    - ECS: the response store table, its IAM and its env settings are present.
  - ECS `async` with only `enable_mcp_server`: a REST API with the MCP route, and a store.
  - ECS `async` with only `create_dynamodb_thread_table`: a REST API with the two thread read routes, and no response
    store.
- Python:
  - Lambda: router chosen by event shape; `register` with a method; `RESTLambdaRouter` in `async` (registered route
    served, chat gets 400); `LambdaWebhookGuard` in `async`.
  - Shared recording helper: raises plain errors; the REST route still answers 400/403.
  - ECS WebSocket chat: the user message is recorded and the `thread` attribute set; skipped for `schedule`; nothing
    recorded when the helper rejects the request.
  - `AWSWebsocketAPI.run`: the thread read routes are mounted when a `thread` block is configured, and only once
    even if the app passes them too.
- Example: an `async` Lambda with a Slack webhook beside WebSocket chat.
- Docs and the `ak-dev-architecture` skill: Lambda router selection, `LambdaWebhookGuard` modes, threads in ECS
  `async`.
- ECS deployment docs: AG-UI in `async` needs a Redis or Valkey response store; DynamoDB fails at startup.

## Non-goals

- A2A/MCP on Lambda (#932); AG-UI and threads on Lambda.
- AG-UI over WebSocket (#1010).
- SSE on Lambda (#894) or ECS (#978).
- Kubernetes (already serves both), GCP, Azure.
- Platforms that connect outward (Slack Socket Mode) and pollers: they receive no inbound HTTP.
- Thread recording in WS direct mode.
- Making thread recording safe to repeat (#1032), since REST has the same gap.

## Open questions

- None. Settled: one Lambda for both APIs; on ECS, a response store only with the REST API; the Lambda store ban
  lifted now; WebSocket thread recording turns on with the `thread` block.

## Verified, and what needs a live stack

- Two APIs calling one Lambda: checked in code and AWS docs, not deployed.
  - Each API adds its own invoke permission with a generated id, scoped by `source_arn`
    (`serverless/modules/api-gateway/main.tf:120-125`, `serverless/modules/websocket-api-gateway/main.tf:85-90`).
  - AWS sets no limit on how many APIs can call one function; the 20 KB policy size limit is far off.
- Redis store in ECS `async`: checked in code, not deployed.
  - The startup checks accept Redis in any mode (`pipeline/io_handler.py:245-256`,
    `integration/agui/queue_handler.py:87-112`).
  - AG-UI is handled before any mode check (`pipeline/agent_runner.py:72-73`, `pipeline/response_handler.py:95-98`).
  - Needs #978's store settings widened to `async` (Response store above).
- Needs a live stack: a Slack webhook answered on the REST API while chat streams on the WebSocket, on both stacks.
