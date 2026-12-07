# #985: Chat over REST and WebSocket in one deployment

Today one setting, `execution.mode`, decides how chat travels for the whole deployment: REST or WebSocket, never
both. It also decides which APIs exist. So a WebSocket deployment on AWS has no HTTP way in, and a REST deployment
can't add a WebSocket route. This design lets one deployment take chat on both APIs: each API exists when it has
routes, and each chat reply goes back the way its request came in.

Terms used below:

- **Mode**: `execution.mode`. Today `rest_sync`, `rest_async`, `async` or `realtime`.
- **REST chat / WebSocket chat**: a chat request that came in on that API.
- **Marker**: a message attribute saying where a request came from. Slack, A2A, MCP and AG-UI messages carry one;
  chat doesn't, so chat falls back to the mode.
- **Response store**: where the agent runner leaves a reply for a caller waiting on HTTP. Pushed WebSocket replies
  never use it.

_Evidence at `develop` @ `b5d90b93` (includes #978). Paths are under `ak-py/src/agentkernel/` unless they start with
a top-level folder; Terraform paths are under `ak-deployment/ak-aws/`._

## Motivation

- The mode is one value per process, never on a request (`core/model.py:316-320`).
- Everything except chat already picks its reply path per message. The response handler checks Slack, A2A/MCP and
  AG-UI markers first (`pipeline/response_handler.py:79-98`); only chat falls through to the mode (`:100-108`).
- So chat is the real limit. Three setups are blocked today:
  - **WebSocket chat plus Slack, A2A, MCP or AG-UI** (the original #985 ask). Both AWS stacks turn the REST API off
    in `async` and refuse `gateway_endpoints` there (`serverless/state.tf:41`, `containerized/api_gateway.tf:131`).
    On Lambda, a REST event gets a 500 because the router is picked from the mode (`deployment/aws/serverless/aklambda.py:34`).
  - **REST chat plus a WebSocket route** (for example, live status). AWS refuses `ws_routes` outside `async`
    (`serverless/variables.tf:262-265`). On Kubernetes the WebSocket gateway won't start (`pipeline/ws/gateway.py:85-88`).
  - **Chat on both APIs.** In `async`, REST chat gets a 400 (`pipeline/request_handler.py:665-669`). In a REST mode,
    every chat reply goes to the response store, which no socket reads.
- Kubernetes already routes both APIs (`ak-k8s/chart/templates/httproute.yaml`); only Python checks block it.
- A REST deployment needs a response store even when only Slack uses it, though Slack never touches one
  (`containerized/dynamodb.tf:5`, `pipeline/io_handler.py:227-236`).
- Threads follow two rules: REST chat records only with `ThreadRequestHandler` (`core/config.py:1905`); WebSocket
  chat never records (`deployment/aws/containerized/core/api/websocket_api.py:375`).

## Requirements

### The idea

- **Infrastructure:** each API exists when it has routes. The mode says which API carries chat; route lists add the
  other API.
- **Delivery:** the response handler sends each chat reply back the way it came, using a marker the request
  already carries.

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

- ECS builds on #978's REST API (merged). A2A/MCP on Lambda arrive with #932; this design only makes their route
  reachable.
- REST chat with `delta` (SSE) on Lambda waits on #894, which is bigger than lifting a startup check. The Python
  Lambda runtime can't stream, so the chat route needs a streaming host: the Lambda Web Adapter or a custom runtime
  (#894 comment of 2026-12-03, citing AWS docs). Its first attempt, PR #1025, was closed unmerged on 2026-12-01.

### Configuration

```yaml
execution:
  mode: rest_websocket   # rest | websocket | rest_websocket | realtime
  rest_reply: wait       # wait (default) | poll
  message_type: complete # complete (default) | delta
```

- `mode` says which API carries chat. `rest_websocket` (both) is new; `realtime` is unchanged.
- `rest_reply` says how REST chat replies: `wait` on the same call (JSON or SSE), or `poll` (submit, then check
  back). Only valid with `rest` and `rest_websocket`. Unset means `wait`, so most users set nothing.
- `message_type` covers both APIs: `delta` means SSE on REST and chunks on the WebSocket. `poll` + `delta` and
  `realtime` + `complete` stay rejected (`core/config.py:968-977`).
- Old names keep working with a deprecation warning: `rest_sync` → `rest`; `rest_async` → `rest` + `poll`;
  `async` → `websocket`. Same for the env var, Terraform `execution_mode` and Helm `execution.mode`.
- One new field, `execution.rest_reply` (`AK_EXECUTION__REST_REPLY`, Terraform `rest_reply`, Helm
  `execution.restReply`).
  - Why a separate field: "which API" and "how REST replies" are two choices. One field would need
    `rest_websocket_sync`, `rest_websocket_async` and so on.
  - Why not `rest` only: `rest_websocket` has REST chat too, and polling should stay possible there.
- Names avoided: `sync`/`async` (`async` already means WebSocket), `direct` (no-queue mode, #959), `inline` (a
  Terraform term), `blocking` (sounds like a blocked event loop).
- Everything else is reused as is: `response_store`, `queues`, `session` (also the WebSocket connection store),
  `thread`.

### Pipeline: request handler, response handler, markers

- REST chat is served whenever the mode includes REST. The 400 (`pipeline/request_handler.py:665-669`) stays only
  for `websocket`.
- No new queue attribute: the runner forwards a fixed list, so a new one would be dropped
  (`pipeline/agent_runner.py:34`). The marker is one that exists:
  - ECS and Kubernetes: `user_id`, set by the WebSocket entry (`pipeline/ws/handler.py:278`).
  - Lambda: `endpoint_url`. Not `user_id`, which the Lambda runner fills in for REST too (`akagentrunner.py:101-105`).
- `user_id` alone isn't enough: the runner also fills it in for scheduled runs (`pipeline/agent_runner.py:370-374`).
  So the response handler pushes only when **WebSocket chat is on and** the marker is there:

  | Mode             | Marker present            | No marker                     |
  |------------------|---------------------------|-------------------------------|
  | `websocket`      | push                      | error, as today (`response_handler.py:296-298`) |
  | `rest_websocket` | push                      | REST path (store or SSE)      |
  | `rest`           | REST path (scheduled run) | REST path                     |

- Lambda's response handler does the same with `endpoint_url` (`akresponsehandler.py:162`). Slack, A2A/MCP and AG-UI
  are unchanged.
- The Kubernetes gateway starts whenever the WebSocket is used, not only in `async` (`pipeline/ws/gateway.py:85-88`).

### Agent runner

Three checks decide where a reply goes. None changes how agents run.

- **Check 1, narrow it** (`pipeline/agent_runner.py:417`). The stream runner refuses a message with no `user_id`.
  - Why it exists: in WebSocket mode every chunk is pushed, and a push without `user_id` fails. The check stops the
    request before the agent runs, so no model calls are wasted.
  - Under `rest_websocket` it would refuse every streamed REST chat. So: keep it only when the WebSocket is the only
    chat path; skip it when REST chat is on.
  - Not deleted: in `websocket` mode it still catches real mistakes (a scheduled run with no signed-in user), and
    deleting it would change today's `async` + `delta` behaviour.
- **Check 2, keep the address** (`akagentrunner.py:99`). The Lambda whole-reply runner drops `endpoint_url` outside
  `async`, so WebSocket chat under `rest_websocket` would lose its return address. Keep it whenever present, as the
  stream runner already does (`:292`).
- **Check 3, later** (`akagentrunner.py:302-303`). The Lambda stream runner requires `endpoint_url`. It blocks
  nothing until #894, since Lambda refuses REST + `delta` (`rest_lambda.py:55`). Then it takes check 1's condition.
  PR #1025 made the same change, which confirms the approach.
- Rejected: making "WebSocket mode" include `rest_websocket` to avoid touching the runner. That fixes check 2 but not
  check 1.

### `is_sse` and other mode reads

- About 70 places in about 20 files read the mode. Each changes to ask what it means: "is WebSocket chat on?", "is
  REST chat on?", "does REST chat poll?" or "is this `realtime`?".
- One concrete case: `is_sse` means "`delta` and not WebSocket" (`core/config.py:1002-1004`). Under
  `rest_websocket` it would be false, so REST chat with `delta` would get JSON instead of SSE.
  - Fix: redefine it as "`delta` and REST chat is on". Its 8 readers stay as they are (request handler, response
    handler, `IOHandler`, direct API, thread chat, Lambda REST router).
  - Every existing mode gets the same answer as today.

### Startup checks and the response store

- `IOHandler` picks its checks by mode (`pipeline/io_handler.py:211-256`). Now they key on which chat path is on:
  - WebSocket chat on: push token and shared connection store.
  - REST chat on: shared response store, chunk-capable for SSE.
  - A2A and MCP: shared store in every mode, as today.
- The store is created and required only when something uses it: REST chat, A2A, MCP or AG-UI. Slack never does, so
  a REST API with only `/slack/events` needs none.
- The user picks the store type in `config.yaml`; Terraform only passes connection details. A wrong type fails at
  startup through existing checks (for example, AG-UI with DynamoDB, `integration/agui/queue_handler.py:87-91`).

### Lambda

- One Lambda serves both APIs and picks the router per event: `httpMethod` → REST router; `connectionId` → WebSocket
  router. Not `routeKey`, which HTTP API events also have. Each router is built on first use.
- `Lambda.register` with a method is an HTTP route, without one a WebSocket route, in every mode.
- With chat not on REST, the REST router serves only app routes, skips the store checks, and answers the chat path
  with a 400.
- `LambdaWebhookGuard` accepts every mode that has a REST API.
- One Lambda holds for `complete`. With `delta` it likely doesn't: in #1025's approach the REST chat Lambda is a
  streaming web app behind the Lambda Web Adapter, while the WebSocket API needs the normal handler. So `delta` on
  Lambda will likely need a separate streaming Lambda for REST. Unverified whether one Web Adapter Lambda can take
  WebSocket events too. Decided with #894.

### AWS Terraform (Lambda and ECS)

- **REST API** exists when chat is on REST, or `gateway_endpoints` is set (ECS also: `enable_mcp_server` or
  `create_dynamodb_thread_table`).
- **WebSocket API** exists when chat is on the WebSocket, or `ws_routes` is set. Its connections table, connection
  handler and settings follow the same condition (`serverless/state.tf:483`, `:530`; `containerized/api_gateway_ws.tf:23`).
- Neither condition met: that API isn't created, as today.
- Chat routes follow the mode: the REST chat route only with REST chat; the poll `GET` route from `rest_reply =
  "poll"` (`serverless/state.tf:75-79`); the WebSocket chat route only with WebSocket chat (`:269`).
- Remove the mode-only validations on `gateway_endpoints`, `ws_routes` and `authorizer`
  (`serverless/variables.tf:262-265`, `:302-305`, `:323-326`; `containerized/variables.tf:85-88`).
  - Caveat: #1025 refused SSE with an `authorizer`, using the app's `identity` block instead. So the authorizer may
    not hold for REST + `delta` on Lambda. Settled with #894.
- ECS: #978's REST API resources and the response store table follow the conditions above instead of "not `async`"
  (`containerized/api_gateway.tf:131-218`, `dynamodb.tf:5`). No new NLB.
- New variable `rest_reply`; `execution_mode` takes old and new names. `agent_invoke_url` is null when chat isn't on
  REST.

### Helm

- No route change: the chart already routes both APIs, and `wsGateway.enabled` already starts the gateway pods.
- `execution.mode` takes the new names; new `execution.restReply` becomes `AK_EXECUTION__REST_REPLY`
  (`ak-k8s/chart/templates/configmap-env.yaml:15`).

### Threads: one rule

- A `thread` block turns recording on for chat on both APIs. Passing `ThreadRequestHandler` still works.
- The read routes mount automatically, so no thread is recorded that nobody can read. On ECS,
  `create_dynamodb_thread_table` adds them to the REST API; a Redis or Valkey thread store needs them listed in
  `gateway_endpoints`, since Terraform can't see it.
- Recording needs an identity provider (threads are keyed on the caller); that check moves to wherever the block
  turns recording on.
- WebSocket chat (queue mode) records the user message first, then queues with the `thread` flag, as REST does
  (`integration/thread/thread_chat.py:337-339`). The recording code moves into one shared helper that raises plain
  errors, so each API can turn them into its own error reply. Scheduled requests and WS direct mode are skipped.
- Known gap, same as REST today: a client retry records the user message twice. That's #1032.

### Behaviour changes

- Existing configs: unchanged. Old names map to new ones with a warning.
- Lambda `websocket`: REST events are routed instead of a 500; webhooks work.
- A REST mode with `ws_routes` or `wsGateway.enabled`: the WebSocket API or gateway now starts.
- Slack-only HTTP traffic: no response store needed.
- A REST app with a `thread` block but the plain chat handler: now records threads. Today the block does nothing
  there, so this should be rare (not checked against real usage).
- WebSocket chat with a `thread` block: now records threads.

### Tests, docs and examples

- Config: new values; old values map and warn; invalid `rest_reply` and `poll` + `delta` fail.
- Python:
  - Response handler: each row of the routing table above.
  - Request handler: REST chat served under `rest_websocket`, refused under `websocket`.
  - Runner: check 1 skipped under `rest_websocket`, still applied under `websocket`; check 2 keeps `endpoint_url`.
  - `is_sse`: true for `rest_websocket` + `delta`, unchanged elsewhere.
  - `IOHandler` under `rest_websocket` needs both the push token and a shared store. Gateway starts in REST modes.
  - Lambda: per-event router; `register` with and without a method; app routes without REST chat.
  - Threads: shared helper errors; WebSocket chat records; read routes mounted once.
- Terraform `plan`: old modes match today; `websocket` + `gateway_endpoints`; `rest` + `ws_routes`;
  `rest_websocket`; `rest_reply = "poll"`; ECS MCP-only and thread-table-only.
- Helm: `execution.restReply` reaches the config map.
- Examples: Lambda `websocket` with a Slack webhook; Kubernetes `rest_websocket`.
- Docs and the `ak-dev-architecture` skill: new modes, per-request delivery, Lambda routing, threads, AG-UI needing
  Redis or Valkey.

## Non-goals

- GCP and Azure (no WebSocket; GCP keeps the old names). `realtime`.
- Choosing `message_type` per request. REST chat already picks SSE or JSON from config only, so nothing is lost.
- Removing `poll`. On Lambda it's the only HTTP way past API Gateway's 29 s timeout until #894 adds a streaming host.
  (#895 is closed: SSE stays, since Streamable HTTP is JSON or SSE on the same call.)
- SSE on Lambda (#894), A2A/MCP on Lambda (#932), AG-UI over WebSocket (#1010), safe-to-repeat thread recording
  (#1032), threads in WS direct mode.

## Open questions

- Routes registered in code: must they also be listed in `gateway_endpoints` / `ws_routes`? A catch-all
  `/{proxy+}` would make them just work, but exposes every route the app serves. Today the list is an allowlist.
- Scheduled runs under `rest_websocket`: a signed-in user's run carries `user_id`, so its reply is pushed to their
  socket, as `async` does today. Wanted, or should scheduled replies always go to the store?

## Verified, and what needs a live stack

- Two APIs calling one Lambda (`complete` replies): checked in code and AWS docs, not deployed. Each API gets its own
  invoke permission (`serverless/modules/api-gateway/main.tf:120-125`); AWS sets no limit on callers.
- Per-request chat delivery: checked in code, not run.
- Needs a live stack: under `rest_websocket`, a REST chat and a WebSocket chat at the same time, each answered on
  its own API, on Lambda, ECS and Kubernetes.
