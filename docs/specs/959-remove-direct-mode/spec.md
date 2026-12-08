# #959: Remove direct mode; queue mode is the only mode — Implementation Spec

This spec says how to build what [design.md](design.md) asks for. Agent Kernel deletes every code path
that runs an agent inside the web process. It renames `IOHandler` to `RESTGateway`, moves the "send and
wait for the reply" logic into a new `PipelineClient` class, and removes the `queue_mode` switch (and, on
Azure and GCP, `create_redis_cluster`) from every Terraform module. One idea runs through all of it:
**the only way into an agent is the queue**, so every branch that asks "is there a queue?" goes away.

_Evidence at `develop` @ `9c4eb4a6`. Paths are relative to `ak-py/src/agentkernel/` unless they start
with a top-level folder. Line numbers are where things are today, before the change._

## Design

### 1. What happens to each file

| File | Change |
|---|---|
| `pipeline/client.py` | **New.** `PipelineClient`, plus `QueuedReply` and `ReplyTimeoutError` moved here unchanged |
| `pipeline/io_handler.py` | **Renamed** to `pipeline/rest_gateway.py`, class `IOHandler` → `RESTGateway` |
| `pipeline/request_handler.py` | `RestHandler` deleted; its HTTP code moves into `RequestHandler` |
| `pipeline/__init__.py` | Exports updated (section 7) |
| `api/handler.py` | `AgentRESTRequestHandler` and `RESTRequestHandler.requires_pipeline` deleted; `RESTRequestHandler` and `AuthorisedRESTRequestHandler` stay |
| `api/http.py` | `RESTAPI.run`, `get_default_handlers`, `_reject_pipeline_only_handlers`, `reject_unqueued_protocols` deleted |
| `api/__init__.py` | `AgentRESTRequestHandler` export removed |
| `integration/agui/handler.py` | **Deleted.** Its shared code moves into `queue_handler.py` |
| `integration/agui/queue_handler.py` | `AGUIPipelineRequestHandler` becomes the only AG-UI handler |
| `integration/thread/thread_chat.py` | `AgentThreadRequestHandler` deleted |
| `core/chat_service.py` | The async direct-only methods and `rest_api_mode` deleted (section 9) |
| `core/util/removed.py` | **New.** `RemovedNames`, for clear errors on removed imports (section 8) |
| `deployment/common/` | **Deleted** (the whole package: four #495 shims and an `__init__`) |
| `deployment/aws/core/response_store/` | **Deleted** (#495 shim package) |
| `deployment/aws/serverless/core/router/rest_lambda.py`, `ws_lambda.py` | Direct handlers deleted; queue required (section 10) |
| `deployment/aws/containerized/core/api/websocket_api.py` | Direct handlers deleted; `sqs` required (section 10) |
| `deployment/gcp/akcloudrun.py` | Calls `RESTGateway.run` |
| `api/a2a/a2a.py`, `api/mcp/akmcp.py` | Use `PipelineClient` instead of `RestHandler` |
| `integration/adapter/webhook.py`, `integration/adapter/lifecycle.py` | `requires_pipeline = True` deleted (section 5) |
| `deployment/aws/serverless/core/webhook_host.py` | The `requires_pipeline` early return and the `queue_mode` advice deleted (section 10) |

### 2. `PipelineClient` (new, `pipeline/client.py`)

The "send a chat request and wait for its reply" logic, with no HTTP. Today it lives in `RestHandler`,
a route handler that A2A and MCP create only to call `request()` (`api/a2a/a2a.py:146-157`,
`api/mcp/akmcp.py:177-188`). It becomes its own class. `RequestHandler` extends it, and A2A and MCP
create it directly.

```python
# pipeline/client.py — imports core, and pipeline's producer, transport and response_store only. No FastAPI.

class QueuedReply(BaseModel): ...            # moved unchanged from request_handler.py:32
class ReplyTimeoutError(TimeoutError): ...   # moved unchanged from request_handler.py:81

class PipelineClient:
    """Sends one chat request through the pipeline and waits for its reply in the response store."""

    def __init__(self, logger_name: str = "ak.pipeline.client") -> None: ...
    def get_response_store(self) -> ResponseStore: ...      # injection seam, from RestHandler:110
    def get_transport(self) -> QueueTransport: ...          # injection seam, from RestHandler:120
    def _enqueue_request(self, body: BaseRunRequest, request_id: str) -> dict[str, Any]: ...   # :131
    def _response_retry_config(self) -> tuple[int, float]: ...                                # :147
    async def _await_response_record(self, request_id: str) -> dict | None: ...              # :154
    async def _availability_refusal(self, body: BaseRunRequest) -> tuple[int, str] | None: ... # :232
    @staticmethod
    def _validate_protocol_request(body: BaseRunRequest, protocol: str) -> None: ...          # :218
    async def request(self, body: BaseRunRequest, protocol: str) -> QueuedReply: ...          # :171
```

Rules:

1. **The bodies move unchanged.** Every method above keeps its code, docstring and behaviour; only the
   class it lives on changes. The constructor keeps `RestHandler.__init__`'s state (`_log`, `_config`,
   `_transport`, `_response_store`) and gains nothing.
2. **No HTTP.** `client.py` imports neither FastAPI nor `api/`. It raises plain exceptions (`ValueError`,
   `ReplyTimeoutError`) and returns refusals as values. This keeps A2A and MCP off the route-handler
   class, and leaves the class usable from a Lambda later (draft 07). Checked: the modules it needs
   load no `fastapi` today.
3. **`RequestHandler` extends it, rather than holding one.** Tests and subclasses inject a transport or
   store by overriding `get_transport()` / `get_response_store()` or by setting `_transport` /
   `_response_store` (`tests/test_pipeline_request_handler.py:662-663`, `:978`, `:1050-1057`). A held
   object would break every one of those seams. This refines design decision 10 (see the note in
   design.md).

### 3. `RequestHandler` (`pipeline/request_handler.py`)

```python
class RequestHandler(PipelineClient, RESTRequestHandler):
    AGENTS_PATH = "/api/v1/agents"                 # from AgentRESTRequestHandler
    CHAT_PATH = "/api/v1/chat"                     # from AgentRESTRequestHandler
    CHAT_MULTIPART_PATH = "/api/v1/chat-multipart" # from AgentRESTRequestHandler
    CHAT_POLL_PATH = CHAT_PATH                     # from RestHandler

    def __init__(self) -> None: ...                # unchanged body; super() is now PipelineClient
    def list_agents(self, request, cursor=None, limit=None, tags=None) -> dict: ...   # from api/handler.py:128
    @staticmethod
    async def _reject_user_id_form(request: Request) -> None: ...                    # from api/handler.py:220
    # From RestHandler, unchanged: _effective_mode, _reject_unavailable, _build_sync_response,
    # _receive_request, _enqueue_and_wait, poll_response.
    # Already here, unchanged: get_router, run_chat, run_multipart_chat, _read_upload,
    # _reject_unroutable, _reject_unqueueable_attachments, _offload_attachments, the SSE helpers.
```

- **Deleted from what `RestHandler` had:** `enqueue_and_wait` (`:304`), its route existed only on
  `RestHandler.get_router`'s queue branch (`:445`), which `RequestHandler` always overrode; the direct
  branch of `RestHandler.get_router` (`:437-447`); both `_is_queue_mode` copies (`:139`, `:496`).
- **Deleted from what `AgentRESTRequestHandler` had:** `run`, `run_multipart`, `_reply`, `_stream_reply`,
  `chat_service`, `BaseMultimodalRunRequest` (`api/handler.py:102-276`). `RequestHandler` already had
  its own `run_chat` and `run_multipart_chat`.
- The class docstring loses the `RESTAPI.run([...])` sentence (`:455`) and names `RESTGateway.run`.

`ThreadRequestHandler(RequestHandler)` (`integration/thread/thread_chat.py:263`) needs no code change.
It already overrides only `run_chat`, `_reject_unavailable`, `_enqueue_request` and `get_router`.

### 4. `RESTGateway` (`pipeline/rest_gateway.py`, was `pipeline/io_handler.py`)

- A rename: file, class (`IOHandler` → `RESTGateway`) and logger (`ak.pipeline.io_handler` →
  `ak.pipeline.rest_gateway`). The `run` signature and the topology it starts do not change.
- The class docstring at `:28-29` ("this is what a plain `RESTAPI.run()` boots") becomes "this is what
  `RESTGateway.run()` boots on a laptop".
- The `_validate_request_handler` docstring (`:184-188`) stops naming `AgentRESTRequestHandler` and
  `RESTAPI._reject_pipeline_only_handlers`. The check stays: a `request_handler` must be a
  `RequestHandler`.
- The three local imports of `RESTAPI` (`:101`, `:246`, `:274`) stay. They use `build_app` and
  `agent_protocol_surfaces`, and their "RESTAPI.run() lazily imports this module" comments are reworded.
- **No alias** for the old module or class name (design decision 4).

### 5. `RESTAPI` (`api/http.py`): the app builder only

- Deleted: `run` (`:94-119`), `get_default_handlers` (`:23`), `_reject_pipeline_only_handlers`
  (`:122-137`), `reject_unqueued_protocols` (`:156-172`).
  - `_reject_pipeline_only_handlers` existed only to stop a queue producer from being served on a bare
    app with no runner, and `reject_unqueued_protocols` only to stop A2A/MCP there. With `RESTAPI.run`
    gone, no entry point builds such an app, so neither check can fire.
  - **`requires_pipeline` is deleted** from `RESTRequestHandler` (`api/handler.py:22`) and from the
    four handlers that set it to `True`: `RequestHandler` (`pipeline/request_handler.py:460`),
    `WebhookRESTRequestHandler` (`integration/adapter/webhook.py:27`), `EdgeLifecycleRESTRequestHandler`
    (`integration/adapter/lifecycle.py:128`) and `AGUIPipelineRequestHandler`
    (`integration/agui/queue_handler.py:52`). It said "do not serve me without the queue", and nothing
    is served without the queue any more. The docstrings that explain it go too
    (`request_handler.py:454-457`, `queue_handler.py:47-49`).
  - Its one other reader is `LambdaWebhookGuard._check_transport`
    (`deployment/aws/serverless/core/webhook_host.py:134-136`), which returns early for a handler
    without the flag. `check()` has already refused any handler that is not a `WebhookRESTRequestHandler`
    (`:114`), and every one of those sets the flag, so the early return never fires. It is deleted, and
    the `sqs` check runs unconditionally, as it does today.
- `build_app(handlers)` takes a required `handlers: list[RESTRequestHandler]`. The `None` fallback to
  `get_default_handlers()` (`:184-185`) is deleted. Its only callers are `RESTGateway.run` and
  `AWSWebsocketAPI` (through `RESTGateway.run`), and both pass handlers.
- Kept unchanged: `add`, `agent_protocol_surfaces`, the identity dependency wiring, the A2A/MCP mounts.
- The module-level `import uvicorn` and the `AgentRESTRequestHandler` import (`:10`) go, since nothing
  left uses them.

### 6. AG-UI: one handler (`integration/agui/`)

- `AGUIPipelineRequestHandler` (`queue_handler.py:38`) stops subclassing `AGUIRequestHandler` and
  subclasses `AuthorisedRESTRequestHandler` directly.
- It takes from `handler.py`, unchanged: `__init__` (the extra check and the default-agent check),
  `_descriptor`, `_descriptors`, `_is_exposed`, `_warn_if_unreadable`, `_resolve_agent`, `get_router`,
  `_caller`, `_resolve_run_inputs`, `_interrupt_outcome`.
- Deleted: the inline `_run` (`handler.py:287`) and `_events` (`:323`), `self._chat_service`
  (`:57`), and the `serves_hosted_agents_only` class attribute with every branch that reads it. The
  surviving handler always serves every agent the registry knows (today's `False` branch).
- `handler.py` is deleted, and `integration/agui/__init__.py:14` drops its import.
- The class docstring loses "the direct `AGUIRequestHandler` is unchanged and remains supported"
  (`queue_handler.py:41-49`) and the `RESTAPI.run` sentence (`:47-49`).

### 7. Public exports

| Package | Removed | Added or changed |
|---|---|---|
| `agentkernel.pipeline` | `IOHandler`, `RestHandler` | `RESTGateway` (`.rest_gateway`), `PipelineClient` (`.client`); `QueuedReply` and `ReplyTimeoutError` now from `.client` |
| `agentkernel.api` | `AgentRESTRequestHandler` | none |
| `agentkernel.thread`, `agentkernel.integration.thread` | `AgentThreadRequestHandler` | none |
| `agentkernel.agui`, `agentkernel.integration.agui` | `AGUIRequestHandler` | none |
| `agentkernel.deployment.common` | the whole package (`ThreadRunner` and the shims) | `ThreadRunner` stays at `agentkernel.pipeline` |

`RESTGateway` has one public import path, `from agentkernel.pipeline import RESTGateway`, the path
`IOHandler` has today. `agentkernel.api` does not re-export it.

### 8. Clear errors for removed names (`core/util/removed.py`, new)

The classes are deleted, so an app that still names one cannot even pass it to `RESTGateway.run`: the
import fails first. The design asks that this failure tell the user what to use instead. So the
packages that exported a removed name raise an `ImportError` that says so.

```python
class RemovedNames:
    """Public names a package no longer exports, each with what replaces it.

    A package's module-level __getattr__ calls check() before raising its own AttributeError,
    so `from <package> import <removed name>` fails with the replacement in the message.
    """

    GUIDE = "https://<docs site>/docs/deployment/migrate-to-queue-mode"

    def __init__(self, package: str, replacements: Mapping[str, str]) -> None: ...
    def check(self, name: str) -> None:
        """Raise ImportError("<package>.<name> was removed with direct mode: <replacement>. See <GUIDE>") for a removed name."""
```

| Name | Replacement text |
|---|---|
| `IOHandler` | `it is now RESTGateway: from agentkernel.pipeline import RESTGateway` |
| `RestHandler` | `its routes are RequestHandler's, and request() is PipelineClient.request()` |
| `AgentRESTRequestHandler` | `RESTGateway.run() serves the chat routes; mount your own routes with RESTGateway.run(handlers=[...])` |
| `AgentThreadRequestHandler` | `mount ThreadRequestHandler with RESTGateway.run(request_handler=ThreadRequestHandler())` |
| `AGUIRequestHandler` | `mount AGUIPipelineRequestHandler with RESTGateway.run(handlers=[AGUIPipelineRequestHandler()])` |

- Wired into the lazy `__getattr__` of `agentkernel.api` and `agentkernel.pipeline`, and into a new
  module `__getattr__` in `integration/thread/__init__.py` and `integration/agui/__init__.py`. The two
  aliases, `agentkernel/thread.py` and `agentkernel/agui.py`, star-import their package, and a star
  import skips `__getattr__`, so each also imports it explicitly
  (`from .integration.thread import __getattr__`).
- This is not an alias: nothing resolves, every lookup raises. A deep import of a deleted module
  (`agentkernel.pipeline.io_handler`) still fails with Python's own `ModuleNotFoundError`, and the
  migration guide lists those paths.
- `RESTAPI.run` gets no such message: the acceptance criteria require `RESTAPI` to have no `run`. Python's
  `AttributeError` names the attribute, and the migration guide covers it.
- `GUIDE` holds the docs site URL as a literal, set when the migration guide page exists (plan,
  iteration 5).

### 9. `ChatService` (`core/chat_service.py`)

Deleted, each with its only callers (all deleted above):

| Member | Line | Only callers |
|---|---|---|
| `ChatService.process_async_chat_request` | `:841` | `AgentRESTRequestHandler`, ECS `_process_chat_direct` |
| `ChatService.process_stream_chat_async` | `:865` | `AgentRESTRequestHandler`, ECS `_process_chat_direct_stream` |
| `ChatService.execute` | `:496` | `AgentThreadRequestHandler`, `process_async_chat_request` |
| `ChatService.execute_stream` | `:546` | `AgentThreadRequestHandler`, `process_stream_chat_async` |
| `ChatService._prepare_async`, `_acknowledgement_stream`, `_skipped_stream` | `:793`, `:708`, `:729` | `execute`, `execute_stream` |
| `AgentHandler.run_async` | `:311` | `execute` |
| `AgentHandler.run_stream_async` | `:332` | `execute_stream`, the direct AG-UI `_events` (`integration/agui/handler.py:365`) |
| `RequestBuilder._add_multipart_files`, `_add_multipart_images`, `_max_file_size`, and the non-`BaseRunRequest` branch of `from_base_request_async` | `:186`, `:209`, `:40`, `:77-81` | `BaseMultimodalRunRequest`, built only by the two deleted multipart routes |
| `ChatService.__init__(rest_api_mode=...)` and `ChatService.rest_api_mode` | `:462-469` | `ChatService(rest_api_mode=True)` in `api/handler.py:126` |
| The `rest_api_mode` parameter of `ResponseBuilder.build_response` and its two branches | `:355`, `:414-426` | the five calls in `process_*` and `AgentThreadRequestHandler` |

- `ResponseBuilder.build_response(status_code, session_id, result=None, error=None)` always returns
  `(status_code, response_dict)`, today's `rest_api_mode=False` behaviour. Every caller left
  (`process_chat_request`) already passes `False`.
- `RequestBuilder.from_base_request_async(req: BaseRunRequest)` keeps only its `BaseRunRequest` branch.
  Its callers (`pipeline/request_handler.py:605`, `integration/thread/thread_chat.py:374`) pass a
  `BaseRunRequest`.
- Kept: `execute_sync`, `execute_stream_sync`, `process_chat_request`, `process_stream_chat_sync`,
  `prepare_agent_handler`, `reject_unprocessable`, `success_status`, `AgentHandler.run_sync`,
  `run_stream_sync`. These are what the runners and the Lambda runners use.
- Comments that mention `rest_api_mode` (`pipeline/agent_runner.py:137`,
  `deployment/aws/serverless/akagentrunner.py:198`) are reworded.

### 10. Deployment adapters

**Lambda REST router** (`deployment/aws/serverless/core/router/rest_lambda.py`)

- `DefaultEndpointsHandler.__init__` builds the response store unconditionally and drops
  `self._chat_service` (`:31-32`).
- `get_routes()` raises `AKConfigError` when `SQSHandler.get_input_queue_url()` is empty, in place of
  the "Queues not configured" branch (`:61-63`). It raises `AKConfigError` rather than today's
  `ValueError` when `execution.response_store` is missing (`:65-68`). Message: "the Lambda REST router
  needs execution.queues (an input queue URL) and execution.response_store: Agent Kernel runs every
  request through the queue. See <migration guide>".
- `_handle_agent_chat` (`:358`) is deleted.
- **When it fails:** `RESTLambdaRouter.__init__` calls `get_routes()` (`:422-428`), and `Lambda` builds
  the router on first use (`aklambda.py:32-34`): at import, when the app calls `Lambda.register`, else on
  the first invocation of a cold container. Either way, before any request is served.

**Lambda WebSocket router** (`ws_lambda.py`)

- `SystemRoutesHandler.__init__` raises `AKConfigError` when the input queue URL is empty, and drops
  `self._chat_service` (`:292`).
- Deleted: `_is_queue_mode` (`:294`), `_handle_direct_chat` (`:346`), `_handle_stream_direct` (`:368`).
- `_get_chat_handler_by_mode` (`:316-324`) is deleted, and `get_routes` maps the chat route to the
  queue handler, renamed from `_handle_queue_mode` (`:408`) to `_handle_chat`.

**ECS WebSocket API** (`deployment/aws/containerized/core/api/websocket_api.py`)

- Deleted: `_is_queue_mode` (`:272`), `get_chat_service` (`:276`), `self._chat_service` (`:269`),
  `_process_chat_direct` (`:395`), `_process_chat_direct_stream` (`:412`), and the direct branch of
  `_handle_chat` (`:462-466`), which now always calls `_enqueue_chat`. The `ChatService` import goes.
- `AWSWebsocketAPI.run` (`:549`) always hands off to `RESTGateway.run(handlers=..., ws_handler=...)`, and
  its `in_memory` branch (`:561-562`) is deleted.
- **New check:** `AWSWebsocketAPI.run` raises `AKConfigError` before anything starts when
  `QueueTransportFactory.resolve_type()` is not `sqs`. The reason: a chat frame is enqueued through
  `SQSHandler.send_message_to_input_queue` (`_enqueue_chat`, `:375-390`), so on any other transport the
  frame would be sent nowhere. Message: "AWSWebsocketAPI serves API Gateway WebSocket on ECS and needs
  execution.queues.type sqs; for WebSocket on one machine use RESTGateway.run() with execution.mode
  async".
- `AWSWebsocketAPI.get_default_handlers` (`:544`) keeps its name. It is no longer an override, since
  `RESTAPI.get_default_handlers` is gone, but it still builds the WebSocket handlers, and the acceptance
  grep allows it.

**Lambda webhook host** (`deployment/aws/serverless/core/webhook_host.py`): `_check_transport` loses its
`requires_pipeline` early return (section 5). Its error message stops telling users to "Set queue_mode
= true in the ak-serverless Terraform module" (`:142`) and says only "set execution.queues.type: sqs in
config.yaml".

**Cloud Run** (`deployment/gcp/akcloudrun.py:93-99`): `IOHandler` → `RESTGateway`, and the docstring
at `:74` stops naming `RESTAPI.run()`. `RESTAPI.add(cls._router)` stays.

**A2A and MCP** (`api/a2a/a2a.py`, `api/mcp/akmcp.py`)

- `_client: Optional["PipelineClient"]`, and `get_client()` builds `PipelineClient()`. The lazy import
  inside `get_client` stays lazy, now `from ...pipeline.client import PipelineClient`.
- `ReplyTimeoutError` is imported from `...pipeline.client` (`a2a.py:80`, `akmcp.py:114`).
- The `request(body, protocol=...)` calls do not change.

### 11. Relocation shims

- Delete `deployment/common/` whole: `__init__.py` (it only re-exports `ThreadRunner`), `rest_handler.py`,
  `response_store.py`, `thread_runner.py`, `websocket_service.py`.
- Delete `deployment/aws/core/response_store/` whole.
- `deployment/aws/__init__.py` exports none of these names (checked), so nothing is pruned there.
- Nothing in `ak-py/src`, `examples/`, `e2e/`, `agent/` or `use-cases/` imports a shim path. Four test
  files do and move to the pipeline paths (see Testing).

### 12. Terraform

The same rules apply to every module:

1. Delete `variable "queue_mode"`.
2. `count = var.queue_mode ? 1 : 0` → no `count`, and every `[0]` index on that resource or module
   goes too. A `count` that also tests something else keeps that part
   (`count = !local.is_websocket_mode ? 1 : 0`).
3. `var.queue_mode ? X : null` → `X`; `var.queue_mode ? X : Y` → `X`; `!var.queue_mode ? X : Y` → `Y`.
4. Delete a check that only rejects a `false` combination. Drop the `!var.queue_mode ||` guard from a
   check that also says something else.
5. Rewrite every description that mentions `queue_mode`.
6. Rename `queue_mode.tf` to `queues.tf` in the modules that have one.

Removing `count` changes resource addresses (`module.queues[0]` → `module.queues`). **Each module adds
`moved` blocks** for every address that changes, so an existing queue-mode deployment plans no destroy
and recreate. The modules require Terraform 1.9.5 or later (`main.tf` of each), and
`ak-aws/containerized/api_gateway.tf` already uses `moved`. A deployment that ran without the queue has
nothing at the old address, so its plan simply creates the new resources.

| Module | Files | Notes |
|---|---|---|
| `ak-aws/serverless` | `variables.tf` (`:34`, `:44-47`, `:64-67`, `:405-446`, `:508`), `state.tf` (`:68-73`, `:91`, `:179`, `:300`, `:398-401`, `:454`, `:469`, `:577`, `:600-615`, `:644`, `:715`), `outputs.tf` (21 lines), `modules/request-handler/variables.tf:62`, `main.tf:191-212` | The request handler's session and thread wiring is nulled under `queue_mode` today (`state.tf:600-615`); that nulled value is what stays |
| `ak-aws/containerized` | `variables.tf` (`:159`, `:165`, `:289-305`, `:459-461`), `queue_mode.tf` (`:7`, `:24`), `rest_service.tf` (`:52-56`), `iam.tf` (`:4`, `:41`, `:111`, `:117`), `eventbridge.tf` (`:6-10`, the check), `outputs.tf` (`:66-86`), `state.tf` (`:46` false-only branch deleted, `:86`, `:105`, `:142`), `dynamodb.tf:5`, `modules/rest-service/variables.tf:164`, `main.tf` (`:32`, `:40`) | The `is_websocket_mode` conditions stay: WebSocket mode still has no response store |
| `ak-azure/containerized` | `variables.tf` (`:132` `create_redis_cluster`, `:231-239`, `:244`), `queue_mode.tf` (11 lines), `container_app.tf` (`:47`, `:63`, `:73`, `:99`, `:117`, `:137`), `outputs.tf` (`:98-119`), `state.tf` (`:39-41`, `:69`) | `AK_SESSION__REDIS__URL` keeps today's queue-mode value `""` (`container_app.tf:47`); `termination_grace_period_seconds` becomes `60` (`:137`); Redis is always created |
| `ak-gcp/serverless` | `variables.tf` (`:158` `create_redis_cluster`, `:295`, `:360`), `queue_mode.tf` (7 lines), `cloud_function.tf:129`, `outputs.tf` (`:38-48`), `state.tf` (`:13`, `:18`, `:105`, `:170`) | `local.create_redis` is deleted; Memorystore always created; `cpu_idle = false` |
| `ak-gcp/containerized` | `variables.tf` (`:152` `create_redis_cluster`, `:291`, `:356`), `queue_mode.tf` (7 lines), `cloud_run.tf:129`, `outputs.tf` (`:38-48`), `state.tf` (`:13`, `:18`, `:107`, `:176`) | As GCP serverless |

`ak-aws/*` keeps `create_redis_cluster`: there it chooses Redis for agent memory, and the AWS response
store is DynamoDB (design decision 8).

### 13. Helm chart (`ak-deployment/ak-k8s/chart`)

- `values.yaml`: `ioHandler:` (`:140`) → `restGateway:`, the default command `app_io_handler.py`
  (`:149`) → `app_rest_gateway.py`, and every comment that says `ioHandler`, `io-handler` or "IO
  handler".
- `templates/deployment-io.yaml` → `deployment-rest-gateway.yaml`, and `hpa-io.yaml` →
  `hpa-rest-gateway.yaml`.
- Names: the Deployment, Service and ServiceMonitor `<fullname>-io` → `<fullname>-rest-gateway`
  (`deployment-io.yaml:13`, `service.yaml:9`, `servicemonitor.yaml:10`), the load-balancer Service
  `<fullname>-io-lb` → `<fullname>-rest-gateway-lb` (`service-lb.yaml:10`), and the `component` label
  and container name `io-handler` → `rest-gateway`. The templates that refer to them follow:
  `httproute.yaml:26` (the backend), `configmap-env.yaml:25`, `scaledobject.yaml:6`, `NOTES.txt`, and
  `_helpers.tpl` (`.Values.ioHandler` reads at `:176` and `:184`; the secret-store tier name `io` at
  `:176` becomes `rest-gateway`). Find them with `grep -rnE "io-handler|ioHandler|-io\b" templates`.
- **The old key fails the render.** A values file that still sets `ioHandler` would otherwise be
  ignored, and the gateway would start with default settings (image, command, replicas). So
  `_helpers.tpl` gains a check in the chart's existing `fail` style (`_helpers.tpl:184-192`):
  `ioHandler was renamed restGateway: rename the key in your values file`.
- `values-dev.yaml` and `ci/kind-smoke-values.yaml` (2 matches each) and `.github/workflows/chart-test.yaml`
  (8) are updated. `values-eks.yaml` and `values-baremetal.yaml` have no match.
- `Chart.yaml`'s description sentence "Deploys an io-handler Deployment" is reworded. Its `version` is
  not touched (design decision 7).

### Consumer changes

**Python entry points** (examples, e2e, `agent/`, use cases, tests)

- `from agentkernel.api import RESTAPI` + `RESTAPI.run()` → `from agentkernel.pipeline import RESTGateway`
  + `RESTGateway.run()`. Find them with `grep -rln "RESTAPI\.run" --include=*.py .` (33 call sites in
  `examples/`, plus comments; 3 test files).
- `IOHandler` → `RESTGateway` in 35 example and use-case files (`grep -rl IOHandler --include=*.py examples e2e agent use-cases`).
- Apps that pass handlers:

| App | Today | After |
|---|---|---|
| `examples/aws-containerized/crewai/app.py:45-66` | `CustomHandler(AgentRESTRequestHandler)` adds `/whoami` to `super().get_router()`; `RESTAPI.run([CustomHandler()])` | `CustomHandler(RESTRequestHandler)` builds its own router with `/whoami` only; `RESTGateway.run(handlers=[CustomHandler()])`. The comments about "Option 1/2/3" are rewritten, since extending the chat handler is no longer an option |
| `examples/api/thread-openai/app.py:39`, `examples/api/multimodal/thread-openai/app.py:25` | `RESTAPI.run(handlers=[AgentThreadRequestHandler()])` | `RESTGateway.run(request_handler=ThreadRequestHandler())` |
| `examples/api/claude-hitl/app.py:43` | `RESTAPI.run(handlers=RESTAPI.get_default_handlers())` | `RESTGateway.run()` |

- Entry files named after `IOHandler`: `app_io_handler.py` → `app_rest_gateway.py` in
  `examples/k8s/openai-queue-mode`, `examples/azure-containerized/openai-queue-mode` and
  `examples/sandbox/broker-nats`, with `deploy/package.sh`, `deploy/Dockerfile` and `deploy/deploy.sh`
  where they name it.

**Deployments that convert to the split setup.** Each gains an `execution.queues` block and a response
store in `config.yaml`, an agent runner entry point (and a response handler on Lambda), and the
module's agent-runner settings in `deploy/main.tf`.

| Target | Examples and deployments |
|---|---|
| AWS serverless (10) | `examples/aws-serverless/{adk,crewai,langgraph,openai-auth,openai-cognito}`, `examples/memory/{redis,valkey,dynamodb}`, `examples/api/multimodal/{dynamodb,redis}` |
| AWS containerized (5) | `examples/aws-containerized/{adk,crewai,crewai-auth,mcp/multi,openai-dynamodb}` |
| AWS, outside `examples/` (3) | `e2e/app/deploy`, `agent/deploy`, `use-cases/waste-sorting-assistant` |
| Azure (2) | `examples/azure-containerized/{openai-cosmos,openai-entra}` |
| Deleted (2) | `examples/aws-containerized/{openai-stream,openai-websocket}` |

Every caller then deletes its `queue_mode` line, and its `create_redis_cluster` line on Azure and GCP
(7 files, listed in design.md).

### Config changes

- **No `AKConfig` change.** No field is added, removed or re-defaulted. `execution.queues` and
  `execution.response_store` already exist. The Lambda routers now refuse to start without them,
  where they used to fall back to direct mode.
- **Terraform:** `queue_mode` is removed from all five cloud modules and the `request-handler` and
  `rest-service` submodules; `create_redis_cluster` from `ak-azure/containerized` and both
  `ak-gcp` modules. A caller that still passes either gets Terraform's "An argument named ... is not
  expected here" at `plan`.
- **Helm:** the `ioHandler` values key becomes `restGateway`. A values file that still sets
  `ioHandler` fails the render with a message naming the new key (section 13).

### Behavioural changes

All intentional; the reason is the change itself unless stated.

1. **No surface runs an agent in the web process.** REST with custom handlers, Lambda REST and
   WebSocket, ECS WebSocket, threads and AG-UI all enqueue.
2. **The Lambda request router refuses to start without an input queue URL and a response store**
   (`AKConfigError`), where it fell back to direct mode. The WebSocket router refuses to start
   without an input queue URL.
3. **`AWSWebsocketAPI.run` refuses any transport other than `sqs`.** It used to serve direct on
   `in_memory`. Its chat route can only send to SQS, so serving it on another transport would drop
   every frame.
4. **Every AWS, Azure and GCP Terraform deployment creates the split setup.** There is no
   single-container option on the cloud modules any more (design decision 2, reversing epic D2).
5. **Azure and GCP always create Redis or Memorystore.**
6. **On Azure, the edge's `termination_grace_period_seconds` is 60** (today's queue-mode value) for
   every deployment.
7. **A2A and MCP log as `ak.pipeline.client`**, not `ak.pipeline.rest_handler`.
8. **The gateway logs as `ak.pipeline.rest_gateway`**, not `ak.pipeline.io_handler`.
9. **`RESTAPI.build_app()` with no handlers raises `TypeError`.** It used to serve the direct chat
   handler.
10. **The Helm Service and Deployment are renamed** (`<fullname>-io` → `<fullname>-rest-gateway`).
    A `helm upgrade` deletes the old ones and creates the new ones (the selector labels change too,
    so they could not be updated in place), and the gateway is briefly unavailable while the new pods
    start. Its address inside the cluster changes, so anything that names the old Service must
    follow. The migration guide says both.
11. **Importing a removed name raises an `ImportError` naming its replacement** (section 8).
    `requires_pipeline` gets no such message: it is a class attribute, not an import. An application
    handler that still sets it keeps a harmless, unread attribute; one that reads it from an
    Agent Kernel handler gets an `AttributeError`.
12. **Every deployment can now run an agent twice on a redelivered message** (#440, design decision
    9). This is accepted and documented, not fixed here.

**Non-changes:**

- The wire format of every queue message, response record and stream chunk. A rolling deploy mixes
  old and new processes safely.
- `AKConfig`: every field, default and description.
- `RequestHandler`'s routes, status codes and bodies; `ThreadRequestHandler`'s and
  `AGUIPipelineRequestHandler`'s routes; the `/ws` gateway.
- `PipelineClient.request()` behaves exactly as `RestHandler.request()` did.
- `AgentService`, the CLI REPL and the `Test` framework.
- `ResponseBuilder.build_response`'s JSON body, for every caller left.
- Session, thread, schedule and response-store data layouts.

## Error handling

| Situation | What happens | Where |
|---|---|---|
| Lambda REST router with no input queue URL or no response store | `AKConfigError` naming both settings and the migration guide, before any request | `DefaultEndpointsHandler.get_routes` |
| Lambda WebSocket router with no input queue URL | `AKConfigError`, before any request | `SystemRoutesHandler.__init__` |
| `AWSWebsocketAPI.run` on a transport other than `sqs` | `AKConfigError`, before any thread starts | `AWSWebsocketAPI.run` |
| An app imports a removed name | `ImportError` naming the replacement and the guide | `RemovedNames.check` |
| An app imports a removed module path | Python's `ModuleNotFoundError` | — |
| An app calls `RESTAPI.run()` | Python's `AttributeError` | — |
| A Terraform caller passes `queue_mode` or (Azure, GCP) `create_redis_cluster` | Terraform's unexpected-argument error at `plan` | Terraform |
| A2A or MCP reply times out | `ReplyTimeoutError`, unchanged | `PipelineClient.request` |
| `RESTGateway.run` topology checks | Unchanged (`AKConfigError` as today) | `RESTGateway._validate_topology` |

Nothing new is caught or retried. No new thread-shared state: `PipelineClient` keeps
`RestHandler`'s lazy `_transport` and `_response_store`, built on first use per instance, as today.

## Testing

**New tests**

| File | What it asserts |
|---|---|
| `tests/test_pipeline_client.py` | `PipelineClient.request` (moved from `test_pipeline_request_handler.py`'s `RestHandler.request` cases: envelope, validation with nothing sent, wait budget and loop, `ReplyTimeoutError` fields, `QueuedReply`, the precheck refusal as a `QueuedReply`); the injection seams (`get_transport`, `get_response_store`, `_response_retry_config`) overridable on a subclass; importing `agentkernel.pipeline.client` in a fresh interpreter loads no `fastapi` |
| `tests/test_removed_names.py` | Each removed name, imported from each package that exported it (`agentkernel.api`, `agentkernel.pipeline`, `agentkernel.thread`, `agentkernel.integration.thread`, `agentkernel.agui`, `agentkernel.integration.agui`), raises `ImportError` with its replacement text and the guide; an unknown name still raises `AttributeError`; the surviving names still import |
| `tests/test_lambda_router.py` (added cases) | The REST router refusing to build without an input queue URL, and without a response store; the WebSocket router refusing without an input queue URL; the chat route mapped to `_handle_chat` in both message types |
| `tests/test_ecs_websocket_routes.py` (added cases) | `AWSWebsocketAPI.run` refusing `in_memory` and `kafka` before anything starts, and handing off to `RESTGateway.run` with the API Gateway `ws_handler` on `sqs` |
| `tests/test_api_a2a.py`, `tests/test_api_mcp.py` (changed cases) | `get_client()` returns one `PipelineClient`, built once |

**Renamed and moved tests**

| File | Change |
|---|---|
| `test_pipeline_io_handler.py` | → `test_pipeline_rest_gateway.py`; `IOHandler` → `RESTGateway`; patch targets `agentkernel.pipeline.io_handler.*` → `agentkernel.pipeline.rest_gateway.*` (`uvicorn.Server`, `uvicorn.Config`, `ResponseHandler`, `ResponseStoreFactory.create`) |
| `test_gcp_cloudrun.py`, `test_thread_pipeline_recording.py`, `test_ecs_shared_pipeline.py`, `test_agui_queue_handler.py`, `test_api_a2a_surface.py`, `test_deployment_identity.py`, `test_identity_credentials.py`, `test_integration_poller_runner.py`, `test_integration_webhook_handler.py`, `test_pipeline_agent_runner.py`, `test_pipeline_ws.py` | `IOHandler` → `RESTGateway`, including the patch target `agentkernel.pipeline.io_handler.IOHandler.run` |
| `test_thread_runner.py` | Imports and patches `agentkernel.pipeline.thread_runner` (`…thread_runner.os._exit`) instead of the shim |
| `test_rest_handler_poll.py` | → `test_request_handler_poll.py`; tests `RequestHandler.poll_response` through `agentkernel.pipeline.request_handler`; the patch target becomes `agentkernel.pipeline.request_handler.AKConfig.get` |
| `test_websocket_service_broadcast.py` | Imports `agentkernel.pipeline.ws.base` |
| `test_response_store_valkey.py` | Imports `agentkernel.pipeline.response_store.factory` / `.valkey` |
| `test_deployment_queue_contracts.py` | `agentkernel.deployment.common` itself now raises `ModuleNotFoundError`; the assertions that its removed members fail still hold |
| `test_pipeline_request_handler.py` | `RestHandler` → `RequestHandler` or `PipelineClient`; the `RestHandler.request` cases move to `test_pipeline_client.py`; the base queue-route cases (`enqueue_and_wait`) are deleted |
| `test_api_catalog.py` | The catalog through `RequestHandler` only; the `AgentRESTRequestHandler` and `RestHandler` legs are deleted |
| `test_chat_internal_fields.py` | Covers `RequestHandler` and `ThreadRequestHandler` only |
| `test_api_multipart_fields.py` | The multipart form fields asserted on `RequestHandler.run_multipart_chat` |

**Deleted tests** (they cover only direct paths; the queue path has its own coverage)

- `test_api_http.py`: every `RESTAPI.run` test (the class `TestUnqueuedProtocolRefusal`, the
  pipeline-only refusal, the `in_memory` hand-off) and the direct chat-route classes
  (`TestUnknownAgentOnTheChatRoute`, `TestAnAgentKeptOffRestOnTheChatRoute`,
  `TestTheAccessGateOnTheChatRoute`). The `build_app` tests stay, with handlers passed explicitly. The
  identity-dependency tests stay. **Before deleting** the chat-route classes, check each assertion has a
  twin in `test_pipeline_request_handler.py` (`TestAnAgentKeptOffRest`, `TestThePrecheckBeforeTheQueue`),
  and add any that is missing there.
- `test_ws_lambda_stream.py`: the direct-stream cases.
- `test_serverless_status_propagation.py`, `test_deployment_identity.py`, `test_ecs_websocket_routes.py`:
  the direct legs only.
- `test_chat_service_core.py`, `test_chat_service_streaming.py`, `test_chat_service_schedule.py`,
  `test_hitl_chat_service.py`, `test_payload.py`: the cases for `execute`, `execute_stream`,
  `process_async_chat_request`, `process_stream_chat_async` and `rest_api_mode=True`. Their sync twins
  stay, and a case whose rule only the async path covered (for example `TestSurfaceThroughTheService`'s
  async leg) is ported to the sync path rather than dropped.
- `test_thread_integration.py`: the `AgentThreadRequestHandler` cases. The `ThreadRecorder`,
  `ThreadMessage` and read-route cases stay.
- `test_agui_handler.py`: the direct-run cases (`:181-617`). Discovery, the 401s, agent resolution and
  `TestAgentAccessOverAGUI` move to `test_agui_queue_handler.py` against `AGUIPipelineRequestHandler`.
- `test_agui_resume.py`: the direct-stream leg (`:117`).
- `test_cross_surface_parity.py`: the direct REST, direct WebSocket and direct thread legs.
- `test_a2ui_hook.py`, `test_api_a2a_auth.py`, `test_api_mcp_auth.py`, `test_websocket_service_broadcast.py`:
  `ResponseBuilder.build_response(..., rest_api_mode=...)` calls lose the argument.

**Deleted with the flag:** the four assertions that a handler sets `requires_pipeline`
(`test_thread_pipeline_recording.py:703`, `test_integration_webhook_handler.py:228`,
`test_agui_queue_handler.py:902`, and `test_api_http.py:464-501`, which goes with the `RESTAPI.run`
tests). `test_lambda_webhook_host.py`'s guard cases stay unchanged: they prove the `sqs` check still
runs for a webhook handler.

**Kept as is:** the guards that refuse a non-`RequestHandler` `request_handler`
(`test_pipeline_io_handler.py:246`, `test_thread_pipeline_recording.py:560`).

**The riskiest consumer** is the ECS WebSocket API: its chat route loses a branch, and its `run` gains a
check. Both are covered by the added `test_ecs_websocket_routes.py` cases. The rolling-deploy cases in
`test_ecs_shared_pipeline.py` stay unchanged, and are what prove the wire format did not move.

**Run:**

```bash
cd ak-py && uv run pytest
make lint-check-all
helm template ak-deployment/ak-k8s/chart -f ak-deployment/ak-k8s/chart/values-dev.yaml >/dev/null
terraform -chdir=<module> init -backend=false && terraform -chdir=<module> validate   # each of the five modules
```
