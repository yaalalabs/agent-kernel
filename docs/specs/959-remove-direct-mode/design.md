# #959: Remove direct mode; queue mode is the only mode

Agent Kernel stops running agents inside the web process. Every chat request goes through a queue to an
agent runner, on every deployment target. The `queue_mode` Terraform variable is removed from every
module, so every cloud deployment runs a web tier and an agent runner over a managed queue. The web-tier
entry point becomes one class, `RESTGateway`, so apps start with `RESTGateway.run()` everywhere. Local
development keeps working in a single process, because the in-memory queue counts as queue mode and
stays.

_Evidence at `develop` @ `9c4eb4a6`. The issue's line references were taken at `cca1d5f2`. This document
uses the current ones. Paths are relative to `ak-py/src/agentkernel/` unless they start with a top-level
folder._

## At a glance

| | Today | After this change |
|---|---|---|
| Who runs the agent | Sometimes the web process (direct), sometimes an agent runner (queue) | Always an agent runner behind a queue |
| Python entry point | `RESTAPI.run()`, `IOHandler.run()` or a subclass | `RESTGateway.run()` (subclasses delegate to it) |
| Gateway class | `IOHandler` in `pipeline/io_handler.py` | `RESTGateway` in `pipeline/rest_gateway.py` |
| AWS Lambda (`ak-aws/serverless`) | `queue_mode` defaults to `false`: one Lambda runs the agent | No `queue_mode` variable: always SQS, an agent runner and a response handler |
| AWS ECS (`ak-aws/containerized`) | `queue_mode` defaults to `false` | No `queue_mode` variable: always SQS, an agent runner service and a response store |
| Azure Container Apps (`ak-azure/containerized`) | `queue_mode` defaults to `false` | No `queue_mode` variable: always Service Bus, an agent runner app and Redis |
| GCP Cloud Run (`ak-gcp/serverless`, `ak-gcp/containerized`) | `queue_mode` defaults to `true`; `false` is one service | No `queue_mode` variable: always Pub/Sub, an agent runner and Memorystore |
| Helm chart (`ak-k8s`) | `ioHandler` values key, `app_io_handler.py` | `restGateway` values key, `app_rest_gateway.py` |

- No new configuration fields. The change deletes one code path, one Terraform variable from every
  module, renames one class, and splits one small client class out of `RestHandler` (decision 10).

## Terms

- **Direct mode:** the web process runs the agent itself, by calling `ChatService` inline.
- **Queue mode:** every request goes on a queue and an agent runner answers it. This includes the
  single-process **in-memory** queue (`IOHandler.run()` on `in_memory`), which stays (epic decision D1).
- **Terraform `queue_mode`:** the switch every cloud module has today. On the containerized modules,
  `false` means "one container, in-memory queue", which is not direct mode. This change removes the
  variable, so that single-container option goes away on the cloud modules (this reverses epic
  decision D2).

## Why

- Two ways to run an agent means two code paths on every surface (REST, WebSocket, Lambda, ECS, threads,
  AG-UI), and the queue path gets the new features first.
  - The same "is there a queue?" check is copied three times: `pipeline/request_handler.py:139`,
    `deployment/aws/serverless/core/router/ws_lambda.py:294` and
    `deployment/aws/containerized/core/api/websocket_api.py:272`.
  - A2A and MCP already refuse a web process that has no agent runner
    (`RESTAPI.reject_unqueued_protocols`, `api/http.py:156`).
- Most AWS users are on `queue_mode = false` without having chosen it, because both AWS modules
  default to it. On Lambda that is direct mode. On ECS it is one container, where WebSocket chats and
  apps that pass their own handlers still run direct.
  - `ak-deployment/ak-aws/serverless/variables.tf:34` and `ak-aws/containerized/variables.tf:289`.
  - The `request-handler` submodule defaults it to `true`
    (`ak-aws/serverless/modules/request-handler/variables.tf:62`), the opposite of its root module.
- The epic's blockers are listed in `docs/specs/remove-direct-mode/research/blockers.md`. Most are
  resolved (see [Before this can start](#before-this-can-start)).
- One topology per cloud target means one set of Terraform, docs and CI to maintain.
  - Today 29 `.tf` files across the five cloud modules mention `queue_mode`, and each module carries
    validations that exist only to reject combinations the `false` side can't serve.
- Once direct mode is gone, `RESTAPI.run` would only forward to `IOHandler.run`, so callers should use
  the gateway directly. Renaming it `RESTGateway` pairs it with `WebSocketGateway`. This takes over #956.

## Where direct mode still lives today

A plain `RESTAPI.run()` already starts the in-memory pipeline. With no `execution.queues` block the
transport resolves to `in_memory` (`pipeline/transport/base.py:118-119`), and `RESTAPI.run` then hands
off to `IOHandler.run()` (`api/http.py:103-110`). Direct mode is reached only through these paths:

- **REST with explicit handlers:** `RESTAPI.run(handlers=[...])` builds a plain FastAPI app whose
  `AgentRESTRequestHandler` (`api/handler.py:102`) runs `ChatService` inline.
- **Lambda REST:** with no input queue URL, the router serves `_handle_agent_chat`
  (`deployment/aws/serverless/core/router/rest_lambda.py:61-63`, `:358`).
- **Lambda WebSocket:** `_handle_direct_chat` and `_handle_stream_direct` (`ws_lambda.py:323-324`,
  `:346`, `:368`).
- **ECS WebSocket:** `_process_chat_direct` and `_process_chat_direct_stream`
  (`websocket_api.py:395`, `:412`, chosen at `:462-466`). `AWSWebsocketAPI.run` on `in_memory` calls the
  bare `RESTAPI.run` (`:561`).
- **Threads:** `AgentThreadRequestHandler` (`integration/thread/thread_chat.py:37`).
- **AG-UI:** `AGUIRequestHandler._run` and `_events` (`integration/agui/handler.py:287`, `:323`).

```mermaid
flowchart LR
    Client --> Edge["Web tier<br/>RESTGateway / Lambda / ECS"]
    Edge -- enqueue --> Q[("Input queue<br/>in_memory, SQS, Kafka, NATS,<br/>Pub/Sub, Service Bus")]
    Q --> Runner[Agent runner]
    Runner -- reply --> Store[("Response store")]
    Store --> Edge
    Edge -. "removed: run the agent inline" .-> Chat[ChatService]
```

## What users will notice

- **AWS Lambda deployments** now always create the SQS input and output queues, an agent runner
  Lambda, a response handler Lambda and a response store (DynamoDB, Redis or Valkey).
  - The request Lambda (REST and WebSocket router) fails at cold start if the input queue URL or the
    response store is missing.
  - There are more resources, so cost goes up. The migration guide states by how much.
- **AWS ECS deployments** always run two services (web tier and agent runner) over SQS, with a
  response store.
- **Azure Container Apps deployments** always create a Service Bus namespace, an agent runner app and
  Redis (the response store).
- **GCP deployments** keep today's default split. The single-service option (`queue_mode = false`) is
  gone.
- **Terraform callers that still pass `queue_mode`**, or `create_redis_cluster` on Azure and GCP, get
  Terraform's "unexpected argument" error, so they must delete the line. The migration guide says so
  first.
- **SSE streaming over REST** needs a Redis or Valkey response store. DynamoDB can't stream chunks
  (blocker B5).
- **Python imports that break:**
  - `IOHandler` (`agentkernel.pipeline`) becomes `RESTGateway`. There is no alias.
  - `RESTAPI.run` and `RESTAPI.get_default_handlers` are gone. `RESTAPI` itself stays, as the app builder.
  - `AgentRESTRequestHandler` (`agentkernel.api`), `RestHandler` (`agentkernel.pipeline`),
    `AgentThreadRequestHandler` and `AGUIRequestHandler` are gone.
  - The #495 relocation shims under `agentkernel.deployment.common` and
    `agentkernel.deployment.aws.core.response_store` are gone.
- **Helm chart:** the `ioHandler` values key becomes `restGateway`, and the resources named `io-handler`
  are renamed.
- **Unchanged for local development:** `RESTGateway.run()` on `in_memory` still runs everything in one
  process. The CLI REPL, `AgentService` and the `Test` framework are unchanged (epic decision D4). The
  Helm chart keeps its single-process profile (`agentRunner.enabled: false` with
  `transport.type: in_memory`, `chart/values.yaml:49-51`).
- A migration guide and a breaking-change release note explain all of the above.

## What changes

### 1. Python package: delete the direct path

- **REST app builder (`api/http.py`)**
  - Delete `RESTAPI.run` (`:94`) and `RESTAPI.get_default_handlers` (`:23`).
  - Keep the `RESTAPI` class. The gateway uses `build_app` (`:175`) and `agent_protocol_surfaces`
    (`:139`).
  - `build_app(handlers)` requires its handlers. Today it falls back to `get_default_handlers()`.
  - Delete `_reject_pipeline_only_handlers` (`:122`) and `reject_unqueued_protocols` (`:156`). They
    guarded the bare app `RESTAPI.run` built, which no entry point builds any more.
  - Delete the `requires_pipeline` flag (`api/handler.py:22`) and the four handlers that set it
    (`RequestHandler`, `WebhookRESTRequestHandler`, `EdgeLifecycleRESTRequestHandler`,
    `AGUIPipelineRequestHandler`). It marked handlers that must not be served without the queue, and
    every handler is now served with the queue. Its one other reader, the Lambda webhook guard,
    already checks the handler's type first (`webhook_host.py:114`), so it loses nothing.
- **REST chat handlers**
  - Delete `AgentRESTRequestHandler` (`api/handler.py:102`), with its inline run and multipart routes.
  - Split `RestHandler` (`pipeline/request_handler.py:96`) in two, then delete it:
    - **Route code moves into `RequestHandler`** (`:450`): the paths, `list_agents`, the poll route and
      the multipart form parsing it inherits today.
    - **The "send and wait for the reply" part becomes its own class**, which is not a route handler.
      It checks the caller may use the agent (`_availability_refusal`, `:232`), puts the request on
      the queue (`RequestProducer`), and waits for the reply in the response store
      (`_await_response_record`, `:154`). It keeps today's `request()` (`:171`).
    - `RequestHandler` extends the new class and adds the routes. (Refined in spec.md: a held
      object would break the `get_transport()` / `get_response_store()` overrides that tests and
      subclasses inject through.)
  - A2A and MCP use the new client directly. Today they create a whole `RestHandler` just to call
    `request()` (`get_client`, `api/a2a/a2a.py:146` and `api/mcp/akmcp.py:177`).
    - The access check then lives in one class for all three surfaces (REST, A2A, MCP).
    - A2A and MCP no longer run `RequestHandler`'s startup checks, so its "uploads will be refused"
      warning is logged once, not up to three times.
  - Delete all three `_is_queue_mode` copies (listed under [Why](#why)).
- **Lambda**
  - Delete `_handle_agent_chat` and the "Queues not configured" branch (`rest_lambda.py:61-63`, `:358`).
  - Delete `_handle_direct_chat` and `_handle_stream_direct` (`ws_lambda.py:346`, `:368`).
  - Rename `_handle_queue_mode` (`ws_lambda.py:408`). With one mode left, the name says nothing.
  - Fix the error message that tells users to "Set queue_mode = true"
    (`deployment/aws/serverless/core/webhook_host.py:142`).
  - The request Lambda requires an input queue URL and a response store. A missing one is an error
    at cold start, not on the first request.
- **ECS WebSocket**
  - Delete `_process_chat_direct`, `_process_chat_direct_stream` and `get_chat_service`
    (`websocket_api.py:395`, `:412`, `:276`).
- **Threads and AG-UI**
  - Delete `AgentThreadRequestHandler` (`thread_chat.py:37`). `ThreadRequestHandler` (`:263`) is the
    only thread chat handler.
  - Fold `AGUIRequestHandler` (`integration/agui/handler.py:23`) into `AGUIPipelineRequestHandler`
    (`integration/agui/queue_handler.py:38`), which subclasses it today. Keep the shared routing and
    agent resolution, and delete the inline `_run` and `_events`.
  - Update the docstrings that offer the direct handler as an option:
    `integration/thread/thread_chat.py:7`, `integration/thread/__init__.py:9`, `schedule/handler.py:10`.
- **`core/chat_service.py`:** delete what only the direct callers use.
  - `ChatService.process_async_chat_request` (`:841`) and `process_stream_chat_async` (`:865`).
    Their only callers are `api/handler.py` and `websocket_api.py`, which are deleted above.
  - `ChatService.execute` (`:496`) and `execute_stream` (`:546`).
  - `AgentHandler.run_async` (`:311`) and `run_stream_async` (`:332`).
  - The `rest_api_mode` flag (`:462`) and its branch in `ResponseBuilder.build_response` (`:355`).
  - Keep what the runners use: `process_chat_request`, the sync `execute_*` variants and
    `prepare_agent_handler`.
- **Relocation shims from #495:** delete `deployment/common/{rest_handler,response_store,thread_runner,websocket_service}.py`
  and `deployment/aws/core/response_store/`, and remove their lazy exports from
  `deployment/aws/__init__.py`.
- **Kept:** `AgentService`, the CLI REPL and the `Test` framework (epic decision D4).

### 2. Python package: one entry point, `RESTGateway.run()`

- Rename `IOHandler` to `RESTGateway`, and `pipeline/io_handler.py` to `pipeline/rest_gateway.py`.
  - Update the lazy export (`pipeline/__init__.py:25`, `:47`) and the logger name (`ak.pipeline.io_handler`).
  - No alias for the old name: this release is already breaking.
- `AWSWebsocketAPI.run` (`websocket_api.py:549`) stays, because the WebSocket examples start from it.
  Delete its `in_memory` branch (`:561`) and always hand off to `RESTGateway.run`.
  - It refuses to start on a transport other than `sqs`: its chat route sends straight to SQS
    (`_enqueue_chat`), so on any other transport every frame would be lost.
- `CloudRun.run` (`deployment/gcp/akcloudrun.py:94-99`) already delegates. Only the name it calls changes.
- Fix every code comment and error message that names `RESTAPI.run` or `IOHandler`. Find them with
  `grep -rn "RESTAPI\.run\|IOHandler" ak-py/src`.
- Port the apps that pass explicit handlers (from #956):
  - Custom routes become a plain `RESTRequestHandler` served beside the chat route:
    `RESTGateway.run(handlers=[CustomHandler()])`. Example: `examples/aws-containerized/crewai/app.py:66`.
  - Thread examples pass `request_handler=ThreadRequestHandler()`.
  - `examples/api/claude-hitl/app.py` drops `handlers=RESTAPI.get_default_handlers()`.
- Every other `RESTAPI.run()` call becomes `RESTGateway.run()`, in `examples/`, `ak-py/tests`, `e2e/`,
  `agent/` and `use-cases/`.
- Importing a removed name (`IOHandler`, `RestHandler`, `AgentRESTRequestHandler`,
  `AgentThreadRequestHandler`, `AGUIRequestHandler`) fails with an `ImportError` that names what to
  use instead. The class no longer exists, so the app fails at the import, before it can pass the
  class to `RESTGateway.run`. This is not an alias: nothing resolves.

### 3. Tests

- Delete the tests that cover only direct paths, or move them onto the runner path. The issue lists
  them: Lambda and ECS direct legs, `RESTAPI.run` and `ChatService` async tests, the direct thread and
  AG-UI tests, and the direct legs of `test_cross_surface_parity.py`.
- Keep the guards that refuse direct handlers inside the pipeline.
- Rename `test_pipeline_io_handler.py` to `test_pipeline_rest_gateway.py`, and update the other 13 test
  files that use `IOHandler`.
- Add a test that importing each removed name fails with its replacement in the message.
- Add tests for the new client: it refuses an agent the caller can't use without enqueuing, returns
  the stored reply, and raises `ReplyTimeoutError` when the wait runs out. A2A and MCP still answer
  through it.

### 4. Terraform and Helm

- **Every cloud module:** delete the `queue_mode` variable. What it switched on is always created.
  - Every `count = var.queue_mode ? 1 : 0` and `var.queue_mode ? x : null` becomes unconditional.
  - Every check that exists only to reject a `false` combination is deleted. Every `!var.queue_mode ||`
    guard is dropped from the checks that stay.
  - Descriptions that mention `queue_mode` are rewritten.
  - The files named `queue_mode.tf` (AWS containerized, Azure, both GCP modules) are renamed, so no
    file is named after the removed variable.
- **AWS serverless (`ak-aws/serverless`):**
  - Every `count = var.queue_mode ? 1 : 0` becomes unconditional (`state.tf:454`, `:644`, `:715`,
    plus the S3/ECR package resources at `:179`, `:300`).
  - Delete the direct-only wiring (`state.tf:600-615`) and the `var.queue_mode ? x : null` ternaries
    (`state.tf:68-73`, `outputs.tf`).
  - Delete the checks that exist only because of the variable:
    - the `enable_api_gateway` check (`variables.tf:44-47`)
    - the `execution_mode` check (`variables.tf:64-67`)
    - the `scheduling_requires_queue_mode` check (`state.tf:398-401`)
  - Drop the `!var.queue_mode ||` guard from the remaining checks (`variables.tf:405-446`, `:508`).
  - Remove the variable from the `request-handler` submodule (`modules/request-handler/variables.tf:62`,
    `main.tf:191-212`).
- **AWS containerized (`ak-aws/containerized`):**
  - Delete the variable (`variables.tf:289`) and remove it from the `rest-service` submodule
    (`modules/rest-service/variables.tf`, `main.tf`).
  - The queues (`queue_mode.tf:7`, `:24`) and the DynamoDB response store (`dynamodb.tf:5`, still
    skipped for WebSocket mode) are always created.
  - Delete the `execution_mode` check (`variables.tf:304-305`) and the `scaling_config` check
    (`variables.tf:459-461`). Rewrite the `execution_mode`, `enable_scheduling` and secrets
    descriptions (`variables.tf:159`, `:165`, `:297`), which still say `false` runs "the agent inline".
  - The rest is in `state.tf`, `rest_service.tf`, `iam.tf`, `eventbridge.tf` and `outputs.tf`.
- **Azure (`ak-azure/containerized`):**
  - Delete the variable (`variables.tf:231-239`). The Service Bus namespace, the agent runner app and
    the KEDA scaler are always created (`queue_mode.tf`, `container_app.tf`, `outputs.tf`).
  - Redis is the response store, so it is always created (`state.tf:39-41`, `:69`,
    `container_app.tf:99`). Delete `create_redis_cluster` (`variables.tf:132`) and the check that
    requires it (`:237`).
  - Rename `IOHandler` in the `queue_mode.tf` comment.
- **GCP (`ak-gcp/serverless` and `ak-gcp/containerized`):**
  - Delete the variable (`variables.tf:295` in serverless, `:291` in containerized). Pub/Sub, the agent
    runner and its IAM bindings are always created (`queue_mode.tf`).
  - Drop the `!var.queue_mode ||` guard from the agent runner check (`variables.tf:360` and `:356`).
  - Memorystore is the response store, so it is always created:
    `create_redis = var.create_redis_cluster || var.queue_mode` (`state.tf:13`) goes away. Delete
    `create_redis_cluster` (`variables.tf:158` in serverless, `:152` in containerized).
  - The web service always keeps its CPU allocated for the reply threads: `cpu_idle` stops depending
    on the variable (`containerized/cloud_run.tf:129`, `serverless/cloud_function.tf:129`).
- **Helm chart (`ak-k8s`):** a breaking rename.
  - `ioHandler` → `restGateway` (`chart/values.yaml:140`), `app_io_handler.py` → `app_rest_gateway.py`
    (`:149`), and `io-handler` → `rest-gateway` in names, labels and comments.
  - A values file that still sets `ioHandler` fails the render with a message naming `restGateway`,
    rather than being ignored silently.
  - Rename the templates `deployment-io.yaml` and `hpa-io.yaml`, and update the templates that refer
    to them.
  - Update `chart/ci/kind-smoke-values.yaml`, `chart/values-dev.yaml` and
    `.github/workflows/chart-test.yaml`. (`values-eks.yaml` and `values-baremetal.yaml` don't use the key.)
  - No separate chart version bump. The chart ships in the next minor release with everything else
    (see decision 7).

### 5. Examples, e2e, `agent/` and use cases

- **AWS serverless examples that run direct today (10).** These leave `queue_mode` unset:
  - `examples/aws-serverless/{adk,crewai,langgraph,openai-auth,openai-cognito}`
  - `examples/memory/{redis,valkey,dynamodb}`
  - `examples/api/multimodal/{dynamodb,redis}`
  - `openai-cognito` was added after the issue was written (#1054).
- **AWS containerized examples that run direct today (7):**
  - `adk`, `crewai`, `crewai-auth`, `mcp/multi` and `openai-dynamodb` leave `queue_mode` unset. Convert them.
  - `openai-stream` and `openai-websocket` set `queue_mode = false`. Delete them: their queue twins
    (`openai-stream-queue-mode`, `openai-websocket-scalable`) already exist. Update
    `docs/docs/examples/overview.md`.
- **Azure examples that run one container today (2):** `azure-containerized/openai-cosmos` and
  `openai-entra` leave `queue_mode` unset. Convert them to the split, the same way as
  `openai-queue-mode`: Service Bus, an agent runner, and Redis as the response store.
  - Both set `create_redis_cluster = false` today, which the split can't run with.
- **To convert an example:**
  - Add `execution.queues` and a response store to `config.yaml`. Set `execution.mode` only for
    streaming or async: unset already runs as `rest_sync` (#872).
  - Add an agent runner entry point, plus a response handler on Lambda.
- **Every example, e2e app, `agent/` deployment and use case** deletes its `queue_mode = ...` line,
  including the ones that set `true`. A leftover line fails `terraform plan`.
  - GCP examples need no other change: the GCP default was already the split.
- **Azure and GCP callers** also delete `create_redis_cluster`:
  - `examples/azure-containerized/{openai-cosmos,openai-entra,openai-queue-mode}/deploy/main.tf`
  - `examples/gcp-serverless/{openai,openai-auth}/deploy/main.tf`
  - `examples/gcp-containerized/{openai,openai-auth,openai-firebase}/deploy/main.tf`
  - the READMEs of those examples that mention it
- **Other deployments to move to queue mode:**
  - `e2e/app/deploy/main.tf` and `agent/deploy/main.tf`: ECS with `queue_mode` unset.
  - `use-cases/waste-sorting-assistant`: calls `Lambda.handler` inline.
  - PR #924 (`use-cases/volunteer-matching-platform`): port it to `RESTGateway.run` before it merges.
- **Entry points named after `IOHandler`:** rename `app_io_handler.py` to `app_rest_gateway.py` in
  `examples/k8s/openai-queue-mode`, `examples/azure-containerized/openai-queue-mode` and
  `examples/sandbox/broker-nats`. Update the Dockerfiles, Terraform commands and READMEs that name them.

### 6. CI

- `.github/integration-test-config.yaml`: the converted examples keep their entries. The deleted
  `openai-stream` and `openai-websocket` have no entries there.
- `.github/workflows/integration-test-weekly.yaml:371-377`: always pass the agent runner and response
  handler security groups. Remove the comment that says every other serverless example is
  `queue_mode = false`.
- `.github/scripts/get_base_outputs.py:83`, `:93`: reword the comments that say the base deployment
  "runs queue_mode".
- The two Azure examples now create Service Bus and Redis in the weekly run.
- Converted examples create more resources. Check that the weekly cleanup removes them all.

### 7. Docs, skills and release note

- **Migration guide:** new page `docs/docs/deployment/migrate-to-queue-mode.md`. It covers:
  - the new resources on each cloud (AWS, Azure, GCP), their cost and their IAM permissions
  - deleting `queue_mode` (and `create_redis_cluster` on Azure and GCP) from Terraform callers, and
    what replaces the single-container option
  - the `config.yaml` changes
  - the renames: `RESTAPI.run()` → `RESTGateway.run()`, `IOHandler` → `RESTGateway`, and the Helm key
    `ioHandler` → `restGateway`
  - what a single-Lambda setup gains and loses
  - how to roll out without dropping requests that are in flight
  - the known limitation: a redelivered message runs the agent again (#440), what triggers it, and
    how to lower the chance (a queue visibility timeout longer than the longest agent run)
- **Deployment docs:** remove direct mode and the `queue_mode` variable from `aws-serverless.md`,
  `aws-containerized.md`, `azure-containerized.md`, `gcp-serverless.md`, `gcp-containerized.md` and
  `overview.md`, and link the migration guide from each cloud page. Remove `create_redis_cluster`
  from the Azure and GCP pages.
- **Other docs:** every page that names `RESTAPI.run` or `IOHandler` switches to `RESTGateway.run`.
  Find them with `grep -rln 'RESTAPI\.run\|IOHandler' --include='*.md' docs/docs ak-deployment ak-py examples`.
- **READMEs:** `ak-py/README.md`, `ak-k8s/README.md`, and the AWS, Azure and GCP module READMEs drop
  direct mode, `queue_mode` and `RESTAPI.run`. The Azure and GCP module READMEs (including
  `ak-gcp/*/run.md` and the `common` READMEs) also drop `create_redis_cluster`.
- **Left alone:** versioned docs (0.9.x) get a deprecation note, not edits. Blog posts and
  `docs/specs/` describe the past. Only `docs/blog/2026-08-17-aws-queue-mode-scalability.md` gets an
  editor's note.
- **Skills:**
  - Bundled `ak-cloud-deploy` (`SKILL.md` and `evals/evals.json`) and `ak-add-integration`: no direct
    mode, no `queue_mode`, and no `create_redis_cluster` on Azure and GCP.
  - Dev skills: drop the "`RESTAPI.run` delegation rule" from `ak-dev-architecture`, and rename
    `IOHandler` to `RESTGateway` in every dev skill (`.agents/skills/`) and bundled skill
    (`ak-py/src/agentkernel/skills/`).
- **Release note:** a `changelog.d/959.breaking.md` fragment that lists the removed names, names the
  duplicate-run limitation (#440), and links the migration guide.

## Configuration

- No new configuration fields.
- Removed: the `queue_mode` variable from all five cloud modules (`ak-aws/serverless`,
  `ak-aws/containerized`, `ak-azure/containerized`, `ak-gcp/serverless`, `ak-gcp/containerized`) and
  from the `request-handler` and `rest-service` submodules.
- Removed: `create_redis_cluster` from `ak-azure/containerized`, `ak-gcp/serverless` and
  `ak-gcp/containerized`. Redis is always created there, as the response store.
- Lambda now requires `execution.queues` and `execution.response_store`, which already exist. It no
  longer treats them as optional.

## Not changing

- `AgentService`, the CLI REPL and the `Test` framework (epic decision D4).
- The in-memory queue for local runs, tests and the Helm chart's single-process profile (epic
  decision D1).
- `create_redis_cluster` on the AWS modules. There it chooses Redis for agent memory
  (`ak-aws/serverless/variables.tf:110`, `ak-aws/containerized/variables.tf:127`), and the AWS
  response store is DynamoDB, so it still switches something.
- Moving Lambda onto the shared pipeline classes (draft 07, a follow-up).
- Azure WebSocket (#887 G6).
- Example names ending in `-queue-mode` or `-scalable`. Every example is queue mode now, so the suffix
  says nothing, but renaming them is left to #510 (example name sanity).
- Version pins in the examples. The release workflow bumps them.

## Before this can start

| Prerequisite | Status at `9c4eb4a6` |
|---|---|
| Resume-only (HITL) request on the SQS paths (draft 02, blocker B3) | **Open.** `SQSHandler.QueueMessageBody.prompt` is still required (`deployment/aws/core/sqs_handler.py:57`) |
| Handler decoupling (draft 04) | **Open.** `RequestHandler` still inherits `AgentRESTRequestHandler` through `RestHandler`, and `AGUIPipelineRequestHandler` still inherits `AGUIRequestHandler` |
| Agent runner fault tolerance (#440) | **Open. Not a blocker:** the risk is accepted and documented (decision 9) |
| ECS on the shared pipeline (#870), file uploads on brokers (#871), `execution.mode` default (#872), Azure Functions retired (#957), GCP queue mode (PR #923), Azure queue mode (PR #955) | Done |

- Open PRs that overlap:
  - #905 edits the direct AG-UI handler. Move its thread recording to the pipeline AG-UI path first.
  - #989 edits the serverless `state.tf`, `variables.tf` and the CI test config. Expect merge conflicts.
  - #924 must use `RESTGateway.run` before it merges.

## Rollout

The work lands as a series of PRs. The code deletion goes last, after nothing depends on it.

1. **Examples, e2e, `agent/`, use cases and CI move to the split.** Each sets `queue_mode = true`
   explicitly for now. This step changes config and Terraform callers only, not Python entry points.
2. **Remove `queue_mode` from every module, and `create_redis_cluster` from Azure and GCP, with docs
   and the migration guide.** The same PR deletes those lines from every caller, because CI plans the
   examples against the local modules.
3. **The `RESTGateway` rename, with every caller in the same PR.** CI builds the examples against the
   local package (`build.sh local`), and there is no alias, so the class and its callers must change
   together.
4. **Delete the direct path.**

## Done when

- `grep -rn "_is_queue_mode\|AgentRESTRequestHandler\|AGUIRequestHandler\|AgentThreadRequestHandler\|_handle_direct\|_handle_stream_direct\|_handle_agent_chat\|_process_chat_direct\|get_default_handlers\|rest_api_mode\|requires_pipeline" ak-py/src`
  returns only `AWSWebsocketAPI.get_default_handlers`, which builds the WebSocket handlers and stays.
- `RESTAPI` has no `run` method, and
  `grep -rn "RESTAPI\.run\|IOHandler\|io_handler\|ioHandler" --exclude-dir=versioned_docs --exclude-dir=specs --exclude-dir=blog .`
  matches only the changelog and the migration guide.
  - The issue's grep doesn't exclude `docs/specs/` (65 files) and `docs/blog/` (5 files), which keep
    their history.
- `RESTGateway.run()` starts the whole pipeline on `in_memory`, and only the web tier on `sqs`,
  `kafka`, `nats`, `pubsub` and `servicebus`. It never runs the agent inline.
- Custom routes and thread routes work in the ported examples, and their `*_test.py` files pass.
- The Helm chart smoke test (`chart-test.yaml`) passes with the `restGateway` values.
- `grep -rn "queue_mode" --exclude-dir=versioned_docs --exclude-dir=specs --exclude-dir=blog .`
  matches only the changelog (`CHANGELOG.md`, `changelog.d/`) and the migration guide.
- `grep -rn "create_redis_cluster" ak-deployment/ak-azure/containerized ak-deployment/ak-gcp examples/azure-* examples/gcp-*`
  returns nothing.
- Every cloud module plans the split topology with no extra variables, and passing `queue_mode` fails.
- No example, e2e app, `agent/` deployment or use case runs direct.
- `make lint` and the full test suite pass. The weekly and nightly integration runs pass on AWS, Azure
  and GCP.
- No doc or skill describes direct mode or `queue_mode` as an option. The migration guide and release
  note are published, and every cloud deployment page links to the guide.

## Decisions

1. **The in-memory queue stays and counts as queue mode** (epic D1). Local development is unchanged.
2. **`queue_mode` is removed from every module and every caller.** Queue mode is the only mode,
   so there is nothing left to switch. This reverses epic D2: the cloud modules no longer offer a
   single container running the in-memory queue.
3. **The Azure examples `openai-cosmos` and `openai-entra` convert to the split.** They can't keep a
   single container once the variable is gone.
4. **No alias for `IOHandler` or `RESTAPI.run`.** The release is breaking already, and a clean break is
   easier to explain in one migration guide.
5. **`AgentService`, the CLI REPL and `Test` stay** as dev tools (D4).
6. **Delete `openai-stream` and `openai-websocket`** instead of converting them. Their queue twins exist.
7. **The Helm chart follows the release version.** #959 does not bump it by hand.
   - The chart's `version` and `appVersion` are copied from each Agent Kernel release
     (`ak-deployment/ak-k8s/chart/Chart.yaml:17-22`, set by `scripts/update_chart_versions.py` and
     `publish-chart.yaml`). A manual bump would be overwritten.
   - The release check already forces a minor bump while a breaking changelog entry is pending
     (`changelog_fragments.py check-bump`, `.github/workflows/publish.yaml:97-104`). The
     `959.breaking.md` entry therefore lands in `0.11.0` or later.
   - The migration guide names the release that renames `ioHandler`. Moving to `1.0.0` is a
     project-wide decision, outside this issue.
8. **`create_redis_cluster` is removed from Azure and GCP.** Redis is their response store, so it is
   always created and the variable would switch nothing. The AWS modules keep theirs (see
   [Not changing](#not-changing)).
9. **#959 ships without waiting for #440. The duplicate-run risk is accepted.**
   - The risk: the runner removes a message from the queue only after sending the reply. If it dies in
     between, the queue redelivers the message and the agent runs again. The chat history gets a
     duplicate turn and tools with side effects run twice. Direct mode never had this; after #959
     every deployment can hit it.
   - The runner already keeps redelivered output chunks apart (`pipeline/agent_runner.py:194`) and
     records thread replies after the send (`:328`), but it never skips a request it has already run.
   - The migration guide and the release note name it as a known limitation, with #440 as the fix.
10. **A2A and MCP get their own queue client class instead of a route handler.**
    - The "send and wait for the reply" logic leaves `RestHandler` as one small class with no HTTP,
      `PipelineClient`. A2A and MCP create it; `RequestHandler` extends it and adds the routes.
    - Rejected: A2A and MCP creating a `RequestHandler`, which builds a route handler to call one
      method. Also rejected: A2A and MCP using `RequestProducer` and the response store directly,
      which copies the access check into more places.
    - Spec refinement: `RequestHandler` extends the client rather than holding one, so the
      transport and store overrides that tests and subclasses use keep working.

## Open questions

- None. Every question raised in review is settled under [Decisions](#decisions).
