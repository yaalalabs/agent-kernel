# #985: Chat over REST and WebSocket in one deployment

Today `execution.mode` makes a deployment pick REST or WebSocket. It decides which APIs exist and where every chat
reply goes. This design adds `rest_websocket`, a mode with both APIs: chat works on either, the REST API also carries
Slack, AG-UI, A2A and MCP, and each chat reply goes back the way it came.

Terms:

- **Mode**: `execution.mode`. Today `rest_sync`, `rest_async`, `async` or `realtime`. After this change it says
  which APIs the deployment exposes.
- **Marker**: a message attribute saying where a request came from. Slack, A2A, MCP and AG-UI messages have one;
  chat doesn't, so chat falls back to the mode.
- **Response store**: where the runner leaves a reply for a caller waiting on HTTP. Pushed replies never use it.

_Evidence at `develop` @ `b5d90b93` (includes #978). Paths are under `ak-py/src/agentkernel/` unless they start with
a top-level folder; Terraform paths are under `ak-deployment/ak-aws/`._

## Motivation

- The mode is one value per process, never on a request (`core/model.py:316-320`).
- Everything except chat already routes its reply per message: the response handler checks the Slack, A2A/MCP and
  AG-UI markers first (`pipeline/response_handler.py:79-98`). Only chat falls back to the mode (`:100-108`).
- Blocked today:
  - **WebSocket chat + Slack, A2A, MCP or AG-UI.** AWS creates no REST API in `async` and refuses
    `gateway_endpoints` (`serverless/state.tf:41`, `containerized/api_gateway.tf:131`). On Lambda a REST event gets a
    500: the router is picked from the mode (`deployment/aws/serverless/aklambda.py:34`).
  - **REST chat + a WebSocket route** (e.g. live status). AWS refuses `ws_routes` outside `async`
    (`serverless/variables.tf:262-265`); the Kubernetes gateway won't start (`pipeline/ws/gateway.py:85-88`).
  - **Chat on both APIs.** In `async`, REST chat gets a 400 (`pipeline/request_handler.py:665-669`). In a REST mode,
    every chat reply goes to the store, which no socket reads.
- Kubernetes already routes both APIs (`ak-k8s/chart/templates/httproute.yaml`); only the Python checks block it.
- Threads have two rules: REST chat records only with `ThreadRequestHandler` (`core/config.py:1905`); WebSocket chat
  never records (`deployment/aws/containerized/core/api/websocket_api.py:375`).

## Requirements

### The idea

- **Which APIs:** the mode decides, as today. `rest_websocket` gives both.
- **Where replies go:** each chat reply goes back the way it came, using a marker the request already has.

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

- ECS builds on #978's REST API (merged). A2A/MCP on Lambda come with #932.
- REST chat with `delta` (SSE) on Lambda waits on #894. The Python Lambda runtime can't stream, so it needs a
  streaming host: the Lambda Web Adapter or a custom runtime (#894 comment, 2026-12-03, citing AWS docs). Its first
  attempt, PR #1025, was closed unmerged on 2026-12-01.

### Configuration

```yaml
execution:
  mode: rest_websocket   # rest | websocket | rest_websocket | realtime
  rest_reply: wait       # wait (default) | poll
  message_type: complete # complete (default) | delta
```

| Mode             | REST API                                 | WebSocket API       |
|------------------|------------------------------------------|---------------------|
| `rest`           | chat, Slack, AG-UI, A2A, MCP, app routes | —                   |
| `websocket`      | —                                        | chat, custom routes |
| `rest_websocket` | chat, Slack, AG-UI, A2A, MCP, app routes | chat, custom routes |

- `rest_websocket` is new. `realtime` is unchanged.
- `rest_reply`: REST chat waits on the call (JSON or SSE), or polls. Only with `rest` and `rest_websocket`. Unset
  means `wait`.
- `rest_websocket` and `poll` need queue mode, as `rest_async` does today (`containerized/variables.tf:304-305`).
  Direct mode is being removed (`docs/specs/remove-direct-mode/`), so this guard goes with it.
  - Its own field because "which APIs" and "how REST replies" are separate choices; one field would need
    `rest_websocket_sync`, `rest_websocket_async` and so on.
- `message_type` covers both APIs: `delta` is chunks on the WebSocket and SSE on REST. `poll` + `delta` and
  `realtime` + `complete` stay rejected (`core/config.py:968-977`).
- Old names still work, with a deprecation warning: `rest_sync` → `rest`; `rest_async` → `rest` + `poll`;
  `async` → `websocket`.
- Same settings everywhere: `AK_EXECUTION__MODE` / `AK_EXECUTION__REST_REPLY`, Terraform `execution_mode` /
  `rest_reply`, Helm `execution.mode` / `execution.restReply`.
- Names avoided: `sync`/`async` (`async` means WebSocket today), `direct` (no-queue mode, #959), `inline` (a
  Terraform term), `blocking` (sounds like a blocked event loop).
- Everything else is reused as is: `response_store`, `queues`, `session`, `thread`.

### Request and response handlers

- REST chat is served whenever the mode has the REST API. The 400 (`pipeline/request_handler.py:665-669`) stays for
  `websocket` only.
- `websocket` means "no REST API" for Terraform. The Python side still serves the HTTP routes the app mounts, as
  `async` does today, so Kubernetes `async` deployments serving Slack or AG-UI don't break.
- The Kubernetes gateway runs under `websocket` and `rest_websocket`, and still refuses `rest`
  (`pipeline/ws/gateway.py:85-88`).
- No new queue attribute (the runner forwards a fixed list and would drop it, `pipeline/agent_runner.py:34`). The
  marker is the address each platform pushes with, and the WebSocket entry already sets it:
  - Kubernetes: `user_id` (`pipeline/ws/handler.py:278`); pod push finds the socket by user.
  - AWS, ECS and Lambda: `endpoint_url`. API Gateway push needs it
    (`deployment/aws/core/websocket_service.py:232-233`); ECS sets it in `_enqueue_chat`
    (`deployment/aws/containerized/core/api/websocket_api.py:375-389`). `user_id` can't be the marker on AWS: the
    Lambda runner fills it in for REST too (`akagentrunner.py:101-105`).
- Scheduled runs get `user_id` from the runner (`pipeline/agent_runner.py:370-374`) but never `endpoint_url`, so a
  reply is pushed only when the mode has the WebSocket **and** the marker is there:

  | Mode             | Marker                    | No marker                                         |
  |------------------|---------------------------|---------------------------------------------------|
  | `websocket`      | push                      | error, as today (`response_handler.py:296-298`)   |
  | `rest_websocket` | push                      | REST call (store or SSE)                          |
  | `rest`           | REST call (scheduled run) | REST call                                         |

- This changes the response handler's push branch (`pipeline/response_handler.py:100`): it now tests "has the
  WebSocket and marker", and runs before the `is_sse` branch.
- Lambda's response handler does the same (`akresponsehandler.py:162`). Slack, A2A/MCP and AG-UI are unchanged.
- Failed replies follow the same table. Today the permanent-failure path picks by mode
  (`pipeline/response_handler.py:141-158`, `akresponsehandler.py:205`), so under `rest_websocket` a failed REST reply
  would go to the socket and the REST caller would wait until it timed out.
- So only Kubernetes can push scheduled runs (see Decided).

### Agent runner

Three checks decide where a reply goes. None changes how agents run.

- **Check 1, narrow** (`pipeline/agent_runner.py:417`). The stream runner refuses a message with no `user_id`.
  - Exists because a push without `user_id` fails; refusing first saves the model calls.
  - Under `rest_websocket` it would refuse every streamed REST chat.
  - Change: apply it only when the WebSocket is the only chat path.
  - Not deleted: in `websocket` it still catches real mistakes, and deleting it would change `async` + `delta`.
- **Check 2, keep the address** (`akagentrunner.py:99`). The Lambda whole-reply runner drops `endpoint_url` outside
  `async`, so WebSocket chat under `rest_websocket` would lose its return address. Keep it whenever present, as the
  stream runner does (`:292`).
- **Check 3, later** (`akagentrunner.py:302-303`). The Lambda stream runner requires `endpoint_url`. Nothing reaches
  it until #894 (Lambda refuses REST + `delta`, `rest_lambda.py:55`); then it takes check 1's condition. PR #1025
  made the same change.
- Rejected: counting `rest_websocket` as "WebSocket mode" to leave the runner alone. Fixes check 2, not check 1.

### `is_sse` and other mode reads

- About 70 places in about 20 files read the mode. Each changes to ask what it means: "has the WebSocket?", "has
  REST?", "does REST chat poll?" or "is this `realtime`?".
- `is_sse` is "`delta` and not WebSocket" (`core/config.py:1002-1004`), which is false under `rest_websocket`: REST
  chat would get JSON, not SSE. Redefine it as "`delta` and has REST". Its 8 readers keep their code; only the
  response handler's push branch before it changes (see the routing table). Every existing mode gets the same answer.

### Startup checks and the response store

- `IOHandler` picks its checks by mode (`pipeline/io_handler.py:211-256`). They now key on which APIs the mode has:
  - WebSocket: push token and shared connection store.
  - REST: shared response store, chunk-capable for SSE.
  - A2A and MCP: shared store in every mode, as today.
- So in queue mode `rest` and `rest_websocket` need a response store. `websocket` needs one only when A2A, MCP or
  AG-UI is enabled (AG-UI: chunk-capable, `integration/agui/queue_handler.py:87-91`).
  - All three are HTTP-only; no WebSocket code path serves them. Under `websocket` they are reachable only on
    Kubernetes, where the IO service still serves HTTP routes. On AWS, use `rest` or `rest_websocket`.
  - Their store checks read config, not the mode (`pipeline/io_handler.py:245-256`), so on AWS `websocket` they
    still ask for a store nobody can reach. Same as `async` today.
- The user picks the store type in `config.yaml`; Terraform passes connection details only. A wrong type fails at
  startup (e.g. AG-UI with DynamoDB, `integration/agui/queue_handler.py:87-91`).

### Lambda

- Under `rest_websocket` one Lambda serves both APIs and picks the router per event: `httpMethod` → REST,
  `connectionId` → WebSocket. Not `routeKey`, which HTTP API events also have. Routers are built on first use.
- `Lambda.register` with a method is an HTTP route, without one a WebSocket route.
- `LambdaWebhookGuard` accepts `rest` and `rest_websocket`.
- `rest_websocket` + `delta` is refused on Lambda until #894. With it, the REST router would fail every REST event,
  Slack included (`rest_lambda.py:52-56`), while WebSocket events still work. Refused up front: a Terraform
  validation on the serverless stack, and a clear startup error from `Lambda.handler`.
- One Lambda holds for `complete`. With `delta` (after #894) it likely doesn't: in #1025 the REST chat Lambda is a
  streaming web app behind the Lambda Web Adapter, while the WebSocket API needs the normal handler. Unverified
  whether one Web Adapter Lambda can take WebSocket events. Decided with #894.

### AWS Terraform (Lambda and ECS)

- The mode decides which APIs exist, as today:
  - **REST API** with `rest` and `rest_websocket` (today "not `async`", `serverless/state.tf:41`,
    `containerized/api_gateway.tf:131`).
  - **WebSocket API** with `websocket` and `rest_websocket` (today `async`, `serverless/state.tf:40`,
    `containerized/api_gateway_ws.tf:23`), with its connections table and handler (`serverless/state.tf:483`, `:530`).
- Each API gets its chat route; `rest_reply = "poll"` adds the poll `GET` route (`serverless/state.tf:75-79`).
- Validations stay and also allow `rest_websocket`: `gateway_endpoints` and `authorizer` need the REST API;
  `ws_routes` needs the WebSocket API (`serverless/variables.tf:262-265`, `:302-305`, `:323-326`;
  `containerized/variables.tf:85-88`).
  - Caveat: #1025 refused SSE with an `authorizer`. It may not hold for REST + `delta` on Lambda; settled with #894.
  - New on the serverless stack: `rest_websocket` + `message_type = "delta"` is refused until #894 (see Lambda).
  - New on both stacks: `rest_websocket` or `rest_reply = "poll"` with `queue_mode = false` is refused.
- ECS `enable_mcp_server` and `create_dynamodb_thread_table` add routes to the REST API. Under `websocket` there is
  none, so a `check` block warns rather than fails, keeping today's `async` plans valid (the repo already uses
  `check` blocks, e.g. `containerized/state.tf:103`).
  - Thread table warning: "WebSocket chat records threads, but they can't be read without the REST API; use
    `rest_websocket`." Recording works in `websocket`; only reading is missing.
- ECS: #978's REST API resources and the store table follow "has the REST API" instead of "not `async`"
  (`containerized/api_gateway.tf:131-218`, `dynamodb.tf:5`). No new NLB.
- New variable `rest_reply`; `execution_mode` takes old and new names. `agent_invoke_url` is null under `websocket`.

### Helm

- No route change: the chart already routes both APIs, and `wsGateway.enabled` starts the gateway pods.
- Takes the new mode names; new `execution.restReply` becomes `AK_EXECUTION__REST_REPLY`
  (`ak-k8s/chart/templates/configmap-env.yaml:15`).

### Threads: one rule

- A `thread` block turns recording on for chat on both APIs. Passing `ThreadRequestHandler` still works.
- The read routes mount automatically. They are HTTP routes, so on AWS reading threads needs the REST API (`rest` or
  `rest_websocket`). Under `websocket`, WebSocket chat still records threads, but nothing can read them; Terraform
  warns (above). Reading threads over the WebSocket would be a separate feature.
- Recording needs an identity provider (threads are keyed on the caller). A `thread` block without one logs a
  warning and records nothing, so existing deployments still start. Passing `ThreadRequestHandler` keeps today's
  strict check.
- ECS and Kubernetes only. On Lambda the runner doesn't record replies (`akagentrunner.py`) and there are no thread
  read routes (Non-goals).
- WebSocket chat (ECS and Kubernetes, queue mode) records the user message, then queues with the `thread` flag, as
  REST does (`integration/thread/thread_chat.py:337-339`). The recording code moves into a shared helper that raises
  plain errors, so each API turns them into its own error reply. Scheduled requests are skipped.
- Known gap, same as REST today: a client retry records the user message twice (#1032).

### Behaviour changes

- Existing configs: unchanged. Old names map to new ones with a warning.
- `rest_websocket`: both APIs, chat on both. On Lambda both event kinds reach one function; on Kubernetes the gateway
  runs beside the IO service.
- A REST app with a `thread` block but the plain chat handler now records threads. Today the block does nothing
  there, so this should be rare (not checked against real usage).
- WebSocket chat with a `thread` block now records threads (ECS and Kubernetes, queue mode).
- A `thread` block with no identity provider: a startup warning, no recording. Today such a deployment starts with
  the block unused, so it still starts.
- Lambda `rest_websocket` + `delta`: refused until #894.

### Tests, docs and examples

- Config: new values; old values map and warn; bad `rest_reply` and `poll` + `delta` fail.
- Python: each row of the routing table, for replies and for permanent failures; REST chat served under
  `rest_websocket` and refused under `websocket`; check 1 skipped under `rest_websocket`, kept under `websocket`;
  check 2 keeps `endpoint_url`; `is_sse` per mode; `IOHandler` checks under `rest_websocket`; Lambda per-event
  router and `register`; Lambda refuses `rest_websocket` + `delta`; thread helper and recording; a `thread` block
  with no identity provider warns and records nothing.
- Terraform `plan`: old modes match today; `rest_websocket` creates both APIs, accepts both route lists and creates
  the store; `websocket` still refuses `gateway_endpoints` and warns on MCP and the thread table; `poll` adds the
  `GET` route; `poll` and `rest_websocket` fail without a queue; serverless refuses `rest_websocket` + `delta`.
- Helm: `execution.restReply` reaches the config map.
- Examples: ECS `rest_websocket` with WebSocket chat, Slack and AG-UI; Kubernetes `rest_websocket`.
- Docs and the `ak-dev-architecture` skill: the modes, per-request delivery, Lambda routing, threads, AG-UI needing
  Redis or Valkey.

## Non-goals

- GCP and Azure (no WebSocket; GCP keeps the old names). `realtime`.
- Choosing `message_type` per request. REST chat already picks SSE or JSON from config only.
- Removing `poll`: on Lambda it's the only HTTP way past API Gateway's 29 s timeout until #894. (#895 is closed: SSE
  stays.)
- SSE on Lambda (#894), A2A/MCP on Lambda (#932), AG-UI over WebSocket (#1010), safe-to-repeat thread recording
  (#1032).
- Threads on Lambda: no recording in the Lambda runner and no read routes there.
- No store for Slack-only REST traffic: REST chat is always on with the REST API, so the store stays required.
- How scheduled replies reach users. A scheduled run has no return address (`schedule/provider/local.py:228`): its
  reply is pushed only to open sockets or left in the store, and never posted to Slack. That belongs to scheduling.

## Decided

- **The mode says which APIs a deployment has**, not only where chat goes. `rest_websocket` is the "both" mode.
  - Why: it's how people describe a deployment, and Terraform keeps today's "mode decides the APIs" rule.
  - Rejected: mode about chat only, with an API created whenever its route list is set; `websocket` + Slack then had
    both APIs, which read as "WebSocket only".
  - Costs: `rest_websocket` always exposes both chat routes, and needs a response store in queue mode.
- **Routes stay an allowlist.** App routes are listed in `gateway_endpoints` / `ws_routes`, as today. No catch-all
  `/{proxy+}`, which would expose every route the app serves; it can come later as an opt-in. So "routes in app
  code just work" is only partly met. Built-in routes (MCP, threads on ECS) are still added when the REST API exists.
- **Scheduled runs follow the routing table**, which differs by platform because of the marker:
  - Kubernetes: a signed-in user's run carries `user_id`, so it is pushed under `websocket` and `rest_websocket`, as
    `async` does today, and stored under `rest`.
  - ECS and Lambda: never pushed, because scheduled runs carry no `endpoint_url` (`schedule/provider/local.py:228`).
    Stored under `rest` and `rest_websocket`; under `websocket` delivery fails, as I read `async` does today (from
    code, not run).

## Open questions

- None.

## Verified, and what needs a live stack

- Two APIs calling one Lambda (`complete`): checked in code and AWS docs, not deployed. Each API gets its own invoke
  permission (`serverless/modules/api-gateway/main.tf:120-125`); AWS sets no limit on callers.
- Per-request delivery: checked in code, not run.
- Needs a live stack: under `rest_websocket`, a REST chat and a WebSocket chat at once, each answered on its own API,
  on Lambda, ECS and Kubernetes.
