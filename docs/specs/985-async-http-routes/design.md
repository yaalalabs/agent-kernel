# #985: Chat over REST and WebSocket in one deployment

Today one setting, `execution.mode`, decides how chat travels for the whole deployment: over REST or over a
WebSocket, never both. That also decides which APIs exist, so a WebSocket deployment on AWS has no HTTP way in, and a
REST deployment can't add a WebSocket route. This design lets one deployment serve chat on both APIs. Each API exists
when it has routes, and each chat reply goes back the way its request came in.

Terms used below:

- **Mode**: `execution.mode`. Today `rest_sync`, `rest_async`, `async` or `realtime`.
- **REST chat / WebSocket chat**: a chat request that came in over the REST API or over the WebSocket.
- **Marker**: a message attribute that says where a request came from. Slack, A2A, MCP and AG-UI messages already
  carry one; chat doesn't, so chat falls back to the mode.
- **Response store**: where the agent runner leaves a reply for a caller waiting on HTTP. Pushed WebSocket replies
  never use it.
- **Queue mode**: requests go through a queue to a separate agent runner.
- **Record a thread**: save a chat message to the conversation thread, so it can be read back later.

_Evidence at `develop` @ `b5d90b93`, which includes #978 (PR #1005). Paths are relative to `ak-py/src/agentkernel/`
unless they start with a top-level folder. Terraform paths are under `ak-deployment/ak-aws/`._

## Motivation

- The mode is one value for the whole process and is never on a request (`core/model.py:316-320`).
- Everything except chat already picks its reply path per message.
  - The response handler checks each message's own marker first: Slack and other platforms, then A2A/MCP, then
    AG-UI (`pipeline/response_handler.py:79-98`).
  - Only chat falls through to the mode (`pipeline/response_handler.py:100-108`; Lambda
    `deployment/aws/serverless/akresponsehandler.py:162`).
- So the real limit is chat: a deployment serves it one way only. Three setups people want are blocked today.
- **WebSocket chat plus Slack, A2A, MCP or AG-UI over HTTP** (the original #985 problem):
  - Both AWS stacks switch their REST API off in `async` (`serverless/state.tf:41`,
    `containerized/api_gateway.tf:131-132`), and refuse `gateway_endpoints` there (`serverless/variables.tf:302-305`,
    `containerized/variables.tf:85-88`).
  - Lambda's Python side refuses HTTP in `async` too.
    - The router is chosen from the mode, not the event, so a REST event gets a 500
      (`deployment/aws/serverless/aklambda.py:34`).
    - `Lambda.register` with an HTTP method raises (`deployment/aws/serverless/core/router/ws_lambda.py:541-542`).
    - `LambdaWebhookGuard` rejects `async` (`deployment/aws/serverless/core/webhook_host.py:121-125`).
- **REST chat plus a WebSocket route for something else** (for example, live status):
  - Lambda refuses `ws_routes` outside `async` (`serverless/variables.tf:262-265`), and only creates the WebSocket
    API in `async` (`serverless/state.tf:40`). ECS does the same (`containerized/api_gateway_ws.tf:23`).
  - In a REST mode, `Lambda.register` without a method raises
    (`deployment/aws/serverless/core/router/rest_lambda.py:451`).
  - Kubernetes: the WebSocket gateway refuses to start unless the mode is `async` (`pipeline/ws/gateway.py:85-88`).
- **Chat on both APIs at once:**
  - In `async`, REST chat is refused with a 400 (`pipeline/request_handler.py:665-669`).
  - In a REST mode, every chat reply goes to the response store, which no WebSocket reads
    (`pipeline/response_handler.py:100-108`).
  - Two agent runner checks assume one chat path (see "Agent runner" below).
- Kubernetes infrastructure already handles both: the chart routes `/` to the IO service and the WebSocket path to the
  gateway pods (`ak-k8s/chart/templates/httproute.yaml`). Only the Python checks above block it.
- A REST deployment needs a response store even when only Slack uses it, though Slack never reads or writes one
  (`pipeline/response_handler.py:84-88`).
  - ECS creates one in every REST queue deployment (`containerized/dynamodb.tf:5`).
  - The Lambda REST router and `IOHandler` refuse to start without one (`rest_lambda.py:65-67`,
    `pipeline/io_handler.py:227-236`).
- Threads follow two rules.
  - REST chat records only when the app swaps in `ThreadRequestHandler`; the `thread` block only picks the store
    (`core/config.py:513`, `:1905`).
  - ECS WebSocket chat never records (`deployment/aws/containerized/core/api/websocket_api.py:375`), and the
    Kubernetes gateway has no recording either (`pipeline/ws/handler.py`).

## Requirements

### The idea

Two rules replace "the mode decides everything":

- **Infrastructure:** each API exists when it has routes. The mode says which API carries chat; route lists add the
  other API for everything else.
- **Delivery:** the response handler sends each chat reply back the way its request came in, read from the marker
  the request already carries.

Dashed boxes are new or changed.

```mermaid
graph LR
    WSC[Browser chat] -->|wss| WS[WebSocket API]
    RC[REST chat, Slack, A2A, MCP, AG-UI] -->|https| REST[REST API]
    WS --> RQ[Request handler]
    REST --> RQ
    RQ --> Q[Input queue] --> AR[Agent runner] --> OQ[Output queue] --> RH[Response handler]
    RH -->|WebSocket chat| WS
    RH -->|REST chat, A2A, MCP, AG-UI| RS[(Response store)]
    RH -->|bot replies| P[Platform API]
    classDef changed stroke-dasharray: 5 4,stroke-width:2px
    class WS,REST,RQ,RH,RS changed
```

### Dependencies

- ECS builds on the REST API from #978 (PR #1005, merged to `develop`).
- A2A/MCP on Lambda arrive with #932. This design only makes their route reachable.
- REST chat with `delta` (SSE) on Lambda waits on #894 (see "Lambda routing").

### Configuration

- Three settings say how chat works. Most users set only `mode`.

  ```yaml
  execution:
    mode: rest_websocket   # rest | websocket | rest_websocket | realtime
    rest_reply: wait       # wait (default) | poll
    message_type: complete # complete (default) | delta
  ```

- `mode` says which API carries chat.
  - `rest`: REST only. `websocket`: WebSocket only. `rest_websocket`: both. `realtime`: unchanged.
- `rest_reply` says how REST chat replies.
  - `wait`: the client waits on the same call, for one JSON body or SSE chunks.
  - `poll`: the client submits, gets a request id, then polls.
  - Applies with `rest` and `rest_websocket`. Setting it with any other mode fails at startup.
  - Unset means `wait`, today's `rest_sync`, so most users set nothing.
- `message_type` is one setting for both APIs.
  - `delta` means SSE on REST and chunks on the WebSocket.
  - `poll` with `delta` is still rejected, as `rest_async` with `delta` is today (`core/config.py:968-972`).
  - `realtime` with `complete` is still rejected (`core/config.py:973-977`).
- Old values keep working, with a deprecation warning, and go in a later major version.
  - `rest_sync` → `rest`. `rest_async` → `rest` with `rest_reply: poll`. `async` → `websocket`.
  - The same mapping applies to `AK_EXECUTION__MODE`, Terraform's `execution_mode` and Helm's `execution.mode`.
- One new field, `execution.rest_reply`, with env var `AK_EXECUTION__REST_REPLY`, Terraform `rest_reply` and Helm
  `execution.restReply`.
  - Why it can't be derived: "which API carries chat" and "how REST chat replies" are two separate choices. Folding
    both into `mode` would need `rest_websocket_sync`, `rest_websocket_async` and so on.
  - Why not limit it to `rest`: `rest_websocket` has REST chat too, and polling should stay possible there.
- Names avoided:
  - `sync` / `async`: `async` already means the WebSocket.
  - `direct`: already means "no queue" (direct mode, #959).
  - `inline`: Terraform uses it for running the agent in the ingress service.
  - `blocking`: suggests blocking a thread or event loop.
- Reused as they are: `execution.response_store` (`_ResponseStoreConfig`), `execution.queues`, `session` (which also
  provides the WebSocket connection store), and `thread`.

### Request handler and input queue

- REST chat is served whenever the mode includes REST. The `async` 400 (`pipeline/request_handler.py:665-669`) stays
  only for `websocket`.
- SSE or JSON is still chosen from config, as today (`pipeline/request_handler.py:537`, `api/handler.py:169`).
- No new queue attribute. The WebSocket entry already marks its requests.
  - Pipeline (ECS, Kubernetes): `user_id` (`pipeline/ws/handler.py:278`). REST chat doesn't set it.
  - Lambda: `endpoint_url`. Not `user_id`, because the Lambda runner fills that in for REST requests too
    (`deployment/aws/serverless/akagentrunner.py:101-105`).
  - Why no new attribute: the runner forwards a fixed list of attributes to the output queue
    (`pipeline/agent_runner.py:34`). A new one would be dropped.
- The Kubernetes WebSocket gateway starts whenever WebSocket chat or custom WebSocket routes are in use, not only in
  `async` (`pipeline/ws/gateway.py:85-88`).

### Response handler and output queue

- The output queue carries what it carries today.
- Chat picks its path from the marker, not the mode (`pipeline/response_handler.py:100-108`;
  `akresponsehandler.py:162`).
  - Marker present: push over the WebSocket, as `async` does today.
  - No marker: the REST path. SSE chunks or one reply into the response store, as the REST modes do today.
- Slack, A2A/MCP and AG-UI are unchanged: they are handled before chat (`pipeline/response_handler.py:79-98`).

### Agent runner

- Two checks decide where a reply goes, not how the agent runs. Both change. Nothing else in the runner does.
- Check 1, delete: the stream runner refuses a message with no `user_id` in `async` over a broker
  (`pipeline/agent_runner.py:417`).
  - Under `rest_websocket` it would refuse every streamed REST chat, which has no `user_id` by design.
  - The WebSocket entry always sets `user_id` (`pipeline/ws/handler.py:278`), so the guarantee already sits where the
    message is created.
- Check 2, keep the address: the whole-reply Lambda runner keeps `endpoint_url` only in `async`
  (`deployment/aws/serverless/akagentrunner.py:99`).
  - Under `rest_websocket`, WebSocket chat would lose its return address.
  - Keep it whenever the message has one, as the Lambda stream runner already does (`akagentrunner.py:292`).
- Rejected: leaving runner files alone and making "WebSocket mode" include `rest_websocket`. That fixes check 2 but
  not check 1, which would still refuse REST messages.

### Startup checks

- `IOHandler` picks its checks by mode today (`pipeline/io_handler.py:211-256`). Both sets can now apply at once, so
  each keys on which chat path is on.
  - WebSocket chat on: the push token and the shared connection store (`pipeline/io_handler.py:85`, `:217-226`).
  - REST chat on: a shared response store, and a chunk-capable one for SSE (`pipeline/io_handler.py:227-244`).
  - A2A and MCP keep their check in every mode (`pipeline/io_handler.py:245-256`).
- The Lambda REST router checks the store and credential store only when REST chat is on
  (`rest_lambda.py:65-70`).

### Response store follows what uses it

- Uses it: REST chat over a queue (`wait` and `poll`), A2A, MCP and AG-UI.
- Never uses it: Slack and the other messaging platforms. Their replies go straight to the platform
  (`pipeline/response_handler.py:84-88`, `akresponsehandler.py:150-159`).
- New rule: the store is created and required only when one of its users exists.
  - Example: a REST API with only `/slack/events` needs no store.
- The user picks the store type in `config.yaml`. Terraform creates the resources and passes connection details,
  never the type.
- A wrong store type fails at startup, through checks that exist today (`pipeline/io_handler.py:245-256`,
  `integration/agui/queue_handler.py:87-91`). For example, AG-UI with a DynamoDB store refuses to start with an
  `AKConfigError` that names Redis or Valkey.

### Lambda routing

- `Lambda` chooses the router for each event, from the event's shape.
  - A top-level `httpMethod` means a REST event: `RESTLambdaRouter`.
  - A `requestContext.connectionId` means a WebSocket event: `WSLambdaRouter`.
  - Anything else gets today's error.
  - Not `routeKey`: HTTP API (v2) events carry one too.
  - Each router is built the first time it is needed.
- `Lambda.register(route, method=...)`: with a method it registers an HTTP route, without one a WebSocket route, in
  every mode.
- When chat is not on REST, `RESTLambdaRouter` serves only the routes the app registered.
  - No chat or poll routes, so it skips the store and credential-store checks (`rest_lambda.py:65-70`, `:86`).
  - A request to the chat path gets a 400 with the pipeline's message.
- `LambdaWebhookGuard` accepts every mode that has a REST API, with either message type. Its other checks are
  unchanged.
  - Streaming runners already send platform replies as one message (`akagentrunner.py:365-367`).
- REST chat with `delta` on Lambda stays refused at startup until #894: the REST router can't stream
  (`rest_lambda.py:55`). So Lambda `rest_websocket` with `delta` waits on #894.
- Both APIs already invoke the same request-handler Lambda (`serverless/state.tf:247-248`, `:272-276`).

### AWS Terraform (both stacks)

- The REST API exists when chat is on REST, or something else needs it.
  - Lambda: `gateway_endpoints` is not empty.
  - ECS: `gateway_endpoints` is not empty, `enable_mcp_server` is set, or `create_dynamodb_thread_table` is set.
- The WebSocket API exists when chat is on the WebSocket, or `ws_routes` is not empty.
- Neither condition met for an API: that API is not created, as today.
- Remove the validations that tie route lists to one mode.
  - `gateway_endpoints` in `async` (`serverless/variables.tf:302-305`, `containerized/variables.tf:85-88`).
  - `ws_routes` outside `async` (`serverless/variables.tf:262-265`).
  - `authorizer` in `async` (`serverless/variables.tf:323-326`). The WebSocket `$connect` still authenticates in
    Python, and webhooks skip the authorizer through `WebhookRouteMatcher`.
- Chat routes follow the mode.
  - The REST chat route only when chat is on REST. Otherwise Lambda builds the routes from `gateway_endpoints` alone,
    not `complete_gateway_endpoints` (`serverless/state.tf:75-79`), and ECS leaves `default_gateway_map` out
    (`containerized/state.tf:41`, `:75`).
  - The poll `GET` route comes from `rest_reply = "poll"`, not `rest_async` (`serverless/state.tf:77`).
  - The WebSocket chat route only when chat is on the WebSocket (`chat_route`, `serverless/state.tf:269`).
- These follow the WebSocket API's own condition instead of "mode is `async`":
  - Lambda: the connections table (`serverless/state.tf:483-484`), the connection-handler Lambda (`:530-531`), the
    WebSocket settings passed to the Lambdas (`:547`, `:628`, `:637`, `:762-767`), and the `package_path`
    requirement (`serverless/variables.tf:344`).
  - ECS: the WebSocket API and its resources (`containerized/api_gateway_ws.tf:23`).
- ECS: #978's REST API resources switch from "not `async`" to the REST API condition above: VPC link, REST API, log
  group, deployment, stage and throttling (`containerized/api_gateway.tf:131-132`, `:139-140`, `:164-165`,
  `:171-172`, `:184-185`, `:217-218`).
  - No new NLB: the WebSocket path keeps its own VPC link and NLB (`containerized/api_gateway_ws.tf:32-35`).
- ECS: the response store table, its IAM and its env settings follow the store rule above
  (`containerized/dynamodb.tf:5`, `iam.tf:41`, `:117`, `rest_service.tf:56`,
  `modules/rest-service/main.tf:40-52`).
- `execution_mode` accepts the new and the old names. New variable `rest_reply`, passed as `AK_EXECUTION__REST_REPLY`
  beside `AK_EXECUTION__MODE` (`serverless/state.tf:635`).
- Outputs:
  - `agent_invoke_url` is null when chat is not on REST. Lambda prints it whenever the REST API exists today
    (`serverless/modules/api-gateway/outputs.tf:23-26`).
  - The REST API log group and `response_store_table_name` outputs follow their resources
    (`containerized/outputs.tf:31`, `:36`, `:81`).

### Helm (Kubernetes)

- No route change: the chart already routes both APIs, and `wsGateway.enabled` already switches the gateway pods on.
- `execution.mode` accepts the new names. New value `execution.restReply`, passed as `AK_EXECUTION__REST_REPLY`
  beside `AK_EXECUTION__MODE` (`ak-k8s/chart/templates/configmap-env.yaml:15`).

### Threads: one rule for both APIs

- A `thread` block turns recording on for chat on both APIs. No new parameter.
  - This follows the house rule that a block's presence is its own on-switch.
  - Passing `ThreadRequestHandler` still works.
- The thread read routes mount automatically when a `thread` block is configured, so no thread is recorded that
  nobody can read.
  - Python: `IOHandler`, `RESTAPI` and `AWSWebsocketAPI` mount `ThreadRESTRequestHandler`, unless the app already
    passes one (`integration/thread/thread_chat.py:390`).
  - Terraform (ECS): `create_dynamodb_thread_table` adds `GET threads` and `GET threads/{session_id}`
    (`thread_chat.py:418`, `:439`), the same way `enable_mcp_server` adds `/mcp` (`containerized/state.tf:68`).
  - Terraform cannot see a thread store it did not create (a Redis or Valkey `thread.type`). Then the user lists the
    `threads` routes in `gateway_endpoints`, and the docs say so.
- Recording needs an identity provider, because threads are keyed on the caller (`thread_chat.py:283-293`). The check
  runs wherever the block turns recording on, for both APIs.
- WebSocket chat (ECS and Kubernetes, queue mode) records the user message before queueing the request.
  - Move the core of `ThreadRequestHandler._record_user_message` (`thread_chat.py:355-381`) into one shared helper.
    It raises plain errors (`ValueError`, `PermissionError`) instead of `HTTPException`. REST turns them into 400/403
    as today; WebSocket chat turns them into its own error response.
  - Add the `thread` attribute to the queued message. The runner already records the reply when it is set
    (`pipeline/agent_runner.py:302-329`).
  - Skip deferred (`schedule`) requests, as REST does (`thread_chat.py:309`, `:337`).
  - Not in WS direct mode (`_process_chat_direct`, `websocket_api.py:395`), which is being removed.
- Record first, queue second, as REST does (`thread_chat.py:337-339`).
  - Queueing first could let the runner record the reply before the user message, out of order.
  - On failure, same as REST today: a client retry records the user message again
    (`integration/thread/recorder.py:64`). Fixing that is #1032.

### Other mode reads

- About 70 places in about 20 files read the mode (a search for `is_websocket`, `is_sse`, `execution.mode` and the
  `ExecutionMode` members). Each one changes to ask the question it actually means:
  - "Is WebSocket chat on?"
  - "Is REST chat on?"
  - "Does REST chat poll?"
  - "Is this `realtime`?"

### Behavioural changes

- Existing configs: no change in behaviour. The old mode names map to the new ones, with a deprecation warning.
- Lambda in `websocket` mode: a REST event is routed instead of getting a 500; `register` with a method works;
  `LambdaWebhookHost` builds.
- A REST mode with `ws_routes` (AWS) or `wsGateway.enabled` (Kubernetes): the WebSocket API or gateway now starts,
  where today the plan fails or the pod exits.
- A deployment whose only HTTP traffic is Slack or another messaging platform: no response store is created or
  required.
- A REST app with a `thread` block and the plain chat handler: REST chat now records threads. Today that block does
  nothing, so this case should be rare; real usage was not checked.
- WebSocket chat with a `thread` block, in queue mode: now records threads.

### Tests, docs and examples

- Config: each new value; each old value maps correctly and warns; `rest_reply` with `websocket` or `realtime` fails;
  `poll` with `delta` fails.
- Python:
  - Response handler: chat with a marker is pushed, chat without one goes to the store, in every mode that allows it.
  - Request handler: REST chat served under `rest_websocket`, refused under `websocket`.
  - Runner: streamed REST chat with no `user_id` runs over a broker; the Lambda whole-reply runner keeps
    `endpoint_url` whenever present.
  - `IOHandler` startup checks under `rest_websocket`: both the push token and a shared store are required.
  - Kubernetes gateway starts under `rest` and `rest_websocket`.
  - Lambda: router chosen by event shape; `register` with and without a method in every mode; `RESTLambdaRouter`
    without REST chat (registered route served, chat gets 400); `LambdaWebhookGuard` in `websocket`.
  - Threads: the shared helper raises plain errors; WebSocket chat records and sets the `thread` attribute; skipped for
    `schedule`; read routes mounted once.
- Terraform `plan`, on both stacks unless one is named:
  - Each old mode with no new variables: the plan matches today's.
  - `websocket` with `gateway_endpoints`: a REST API with only those routes, no chat route, no store.
  - `rest` with `ws_routes` (Lambda): a WebSocket API with only those routes, no chat route.
  - `rest_websocket`: both APIs with chat routes, and a store.
  - `rest_reply = "poll"`: the `GET` poll route.
  - ECS `websocket` with only `enable_mcp_server`, or only `create_dynamodb_thread_table`: a REST API with that route.
- Helm: `execution.restReply` reaches the config map.
- Examples: a Lambda `websocket` deployment with a Slack webhook; a Kubernetes `rest_websocket` deployment.
- Docs and the `ak-dev-architecture` skill: the new modes and `rest_reply`, per-request chat delivery, Lambda router
  selection, threads on both APIs, and that AG-UI needs a Redis or Valkey store.

## Non-goals

- GCP and Azure: they have no WebSocket. GCP serverless keeps `rest_sync` and `rest_async`
  (`ak-gcp/serverless/variables.tf:307-308`), which still work as old names.
- `realtime`: unchanged.
- A per-request choice of `message_type` (for example, through the `Accept` header). Leaving it out adds no new
  limitation: REST chat already picks SSE or JSON from config only.
- Removing `poll`. On Lambda it is the only HTTP way to run a turn longer than API Gateway's 29 s timeout, because the
  REST router can't stream. That waits on #894 (and #895).
- SSE on Lambda (#894); A2A/MCP on Lambda (#932); AG-UI over the WebSocket (#1010).
- Making thread recording safe to repeat (#1032).
- Thread recording in WS direct mode.

## Open questions

- Routes registered in code: must the user also list each one in `gateway_endpoints` or `ws_routes`?
  - Today `gateway_endpoints` is an allowlist: only listed routes reach the app.
  - A catch-all `/{proxy+}` route would make every registered route just work, but exposes every route the app
    serves. The WebSocket API already has `$default`.
- Issue #985's title and description still describe the narrower goal, and need updating to match this design.

## Verified, and what needs a live stack

- Two APIs calling one Lambda: checked in code and AWS docs, not deployed.
  - Each API adds its own invoke permission with a generated id, scoped by `source_arn`
    (`serverless/modules/api-gateway/main.tf:120-125`, `serverless/modules/websocket-api-gateway/main.tf:85-90`).
  - AWS sets no limit on how many APIs can call one function; the 20 KB policy size limit is far off.
- Per-request chat delivery: checked in code, not run. The markers are set at `pipeline/ws/handler.py:278` and
  forwarded by the runner (`pipeline/agent_runner.py:34`).
- Needs a live stack: under `rest_websocket`, a REST chat and a WebSocket chat at the same time, each answered on its
  own API, on Lambda, ECS and Kubernetes.
