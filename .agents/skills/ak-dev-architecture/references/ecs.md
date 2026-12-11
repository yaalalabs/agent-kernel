# AWS ECS Containerized Deployment

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

The containerized deployment runs on ECS Fargate and uses a two-container architecture for scalable queue-based processing.

### Class Hierarchy

| Class | File | Role |
|---|---|---|
| `RawQueueConsumer` | `deployment/aws/core/raw_queue_consumer.py` | Internal abstract base shared by `ECSSQSConsumer` and `LambdaSQSConsumer`: declares `poll`, `process_message`, `on_permanent_failure`, `delete_message` |
| `ECSSQSConsumer` | `containerized/core/sqs_consumer.py` | Extends `RawQueueConsumer`: SQS long-poll loop, retry/DLQ logic. Since #495 the machinery is the pipeline's `ConsumerLoop` bound to the SQS classmethod surface: public classmethods, raw-record subclass contract, log messages, and patch targets (`…sqs_consumer.time.sleep`) unchanged |
| `ThreadRunner` | `pipeline/thread_runner.py` (shim at `deployment/common/thread_runner.py`) | Runs N callables as peer threads (one `threading.Thread` per `Task`, gated by a `Semaphore`) |
| `ServerlessAgentRunner` | `serverless/akagentrunner.py` | Extends `LambdaSQSConsumer`: runs `ChatService.process_chat_request` and sends the reply to the Output Queue, forwarding its status as the `ATTR_STATUS_CODE` custom attribute (`on_permanent_failure` sends 500). `ResponseHandler._construct_message_for_store` stores it on the record (absent/unparseable → 200), and `rest_lambda.DefaultEndpointsHandler` replays it: `_get_record` polls `get_record_with_retry`, `_record_response` maps the record to `(statusCode, body)`, and every `_handle_request` operation returns its own status instead of a hardcoded 200 (a missing record keeps its 200 + `NOT_FOUND` body). Since #760 it passes the body's prebuilt `requests` list to the chat service and copies the integration return address (`routing_attributes`: `integration` + `reply_*`) onto the output message, including the permanent-failure 500; `ServerlessStreamAgentRunner` hands an integration record (and its permanent failure) to `ServerlessAgentRunner`, since a platform has no streaming consumer. The serverless `ResponseHandler` delivers integration records through `IntegrationDelivery` before its mode branch, and reads the permanent-failure session id from the `MessageGroupId` system attribute |
| `AgentRunner` | `pipeline/agent_runner.py` | The Agent Runner container's entrypoint (`AgentRunner.run`) since #870, which deleted the ECS-only runners with no aliases. `run()` dispatches `REALTIME` to `RealtimeAgentRunner` and the streaming modes to `StreamAgentRunner`; SQS message shapes and attributes are unchanged, so rolling deploys work both ways |
| `IOHandler` | `pipeline/io_handler.py` | Entrypoint for the IO container since #870 (which deleted the ECS-only IO handler, output consumer and REST API classes): REST modes call `IOHandler.run(handlers=[...])`, which serves the pipeline `RequestHandler` and runs `ResponseHandler` as a peer thread. the websocket modes call `AWSWebsocketAPI.run(handlers=...)`, which hands off to `IOHandler.run(handlers=..., ws_handler=<AWSWebSocketHandler>)` so replies are pushed through the API Gateway Management API to each message's `endpoint_url`. `rest_streaming` (SSE) is served in ECS queue mode since #978, where the gateway is a REST API with `responseTransferMode: STREAM`; it needs a chunk-streaming response store, which gate 4 enforces at startup |
| `RestHandler` | `pipeline/request_handler.py` (shim at `deployment/common/rest_handler.py`) | Queue-aware `AgentRESTRequestHandler` subclass, the base of the pipeline `RequestHandler` that `IOHandler` mounts on ECS (Lambda's poll path is the separate `rest_lambda.py` router, which uses a JSON body, not query params): `enqueue_and_wait` (`POST /api/v1/chat`, `REST` waits on the response store / `REST_POLLING` returns a `request_id`) and `poll_response` (`GET /api/v1/chat?request_id=...&session_id=...`, query params only: `session_id` is for logging, not validated against the stored reply) |
| `ECSWebSocketHandlerBase` | `containerized/core/api/websocket_api.py` | Abstract shared base for the two WS handlers: connection store, push-endpoint construction, response envelope, `x-ws-*` headers |
| `ECSWebSocketSystemRequestHandler` | `containerized/core/api/websocket_api.py` | Framework-managed protocol routes `$connect`/`$disconnect`/`$default`; builds `RequestAuthenticator.from_config()` and refuses to construct without an `identity` block; only `$connect` authenticates (the `?token=` query parameter: 401 `Authentication token is required` when missing, `Authentication failed` when refused), storing the whole principal beside the connection. Not an extension point |
| `ECSWebSocketRequestHandler` | `containerized/core/api/websocket_api.py` | Application routes: built-in chat route + custom routes. Framework-managed (not a subclassing extension point) and **not publicly exported**: `AWSWebsocketAPI` constructs it; custom routes are added via `AWSWebsocketAPI.register(route)` and passed in as `custom_routes`. Authenticates nothing itself: the connection's principal is read back from the connection store (`get_principal`), the chat route puts it on the body, and custom routes receive `{"message", "principal"}` |
| `AWSWebsocketAPI` | `containerized/core/api/websocket_api.py` | Extends `RESTAPI`; `run(handlers=None)` **always builds** its own two handlers: the system handler (built lazily over the configured identity provider) plus one `ECSWebSocketRequestHandler` carrying every route registered via the `register(route)` decorator. Any `handlers` passed are appended to those two, never substituted for them. With no queue it serves them directly (direct mode); with a queue it hands off to `IOHandler.run(handlers=..., ws_handler=system_handler.get_websocket_handler())`, so the `ResponseHandler` pushes replies over the DynamoDB connection table `$connect` writes (`AWSWebSocketHandler.broadcast` raises `ValueError` without an `endpoint_url`). Lazy build keeps importing the module safe when WebSocket mode isn't configured |

### Shared WebSocket Transport (Serverless + Containerized)

Containerized (ECS) and serverless (Lambda) WebSocket modes share the same AWS transport class,
not just a similar shape:

- `WebSocketHandlerABC` / `WebSocketConnectionStoreABC` (`deployment/common/websocket_service.py`)
  declare the cloud-agnostic contract: `MessageType` enum (`CHAT_RESPONSE`, `CHAT_QUEUED`,
  `SYSTEM_RESPONSE`, `STREAM_CHUNK`), `on_connect`/`on_disconnect`/`on_default`, `broadcast()`.
- `AWSWebSocketHandler` (`deployment/aws/core/websocket_service.py`, renamed from `WebSocketHandler`)
  implements the AWS-specific half: DynamoDB-backed `WebSocketConnectionStore`, a cached
  `apigatewaymanagementapi` client, `construct_endpoint_url`, and `send()`/`PostToConnection`
  (pruning stale connections on `GoneException`).
- **Containerized** `ECSWebSocketHandlerBase` and **serverless** `LambdaWSHandler`
  (`aws/serverless/core/router/ws_lambda.py`, renamed from `BaseWSHandler`) both build on
  `AWSWebSocketHandler`: the serverless side adds only Lambda-event parsing on top. This is a
  pure reuse refactor: serverless WebSocket runtime behavior is unchanged.

`api/handler.py`'s `AgentRESTRequestHandler` was refactored to expose path constants
(`AGENTS_PATH`, `CHAT_PATH`, `CHAT_MULTIPART_PATH`) and named methods (`list_agents`, `run`,
`run_multipart`) instead of inline route closures, and `RESTAPI.get_default_handlers()`
(`api/http.py`) is a new overridable classmethod `run()` calls when no handlers are passed:
this is what lets `RestHandler`/`AWSWebsocketAPI` reuse the base routes/paths instead of
redefining them.

`agentkernel.api` exports lazily (PEP 562 `_LAZY_EXPORTS`, #760), so importing `api.handler` no
longer imports `api.http` and its module-scope `uvicorn`: the Lambda webhook host imports
`WebhookRESTRequestHandler` → `api.handler` without the server stack. `from agentkernel.api import
RESTAPI` and every `agentkernel.api.http.uvicorn` patch target keep working.

### Two-Container Layout

```
Container 1: IOHandler.run(handlers=[...])
                            (or AWSWebsocketAPI.run() in a websocket mode, which hands off to
                            IOHandler.run with the API Gateway ws_handler)
  Thread 1 (ThreadRunner):  rest-api: FastAPI/uvicorn + pipeline RequestHandler,
                            handles /agents, POST /chat and GET /chat?request_id=...
  Thread 2 (ThreadRunner):  response-handler: ResponseHandler(ws_handler=...).start()
                           : polls Output Queue, writes to DynamoDB / broadcasts via WebSocket

Container 2: AgentRunner.run()
  N threads (ThreadRunner):  agent-runner-*, the shared ConsumerLoop, one per
                             execution.queues.input.no_of_consumers (default 5)
                            : each polls Input Queue, runs agent, sends result to Output Queue
```

### ECSSQSConsumer Contract

- **`get_queue_url(cls) → str`** *(abstract)*: return the SQS queue URL to poll.
- **`process_message(cls, record)`** *(abstract, from `RawQueueConsumer`)*: handle one message; called on every successful receive.
- **`on_permanent_failure(cls, record)`** *(abstract, from `RawQueueConsumer`)*: called when `ApproximateReceiveCount > max_receive_count`; **must catch its own exceptions**: if it raises, the message is not deleted and loops back.
- **`delete_message(cls, msg: dict)`** *(public)*: subclasses may call this directly when manual deletion is needed.
- **`run(cls)`**: blocking poll loop: a custom consumer container's entry-point (the built-in ECS containers run the pipeline `AgentRunner`/`IOHandler` instead).

### ThreadRunner Contract

`ThreadRunner.run(tasks: list[ThreadRunner.Task], max_workers=None, exit_on_shutdown=True) -> dict[Task, Any]` starts one
`threading.Thread` per `Task` (daemon, so a never-ending task can't block interpreter shutdown),
gated by a `Semaphore(max_workers or len(tasks))`, and drains completions off a shared queue until
every task in that call has reported in. It returns a dict keyed by the exact `Task` instance,
populated only for tasks that completed without raising.

Each `ThreadRunner.Task` has:
- `stop_task_on_failure` (default `True`): log and ignore vs. log only, on that task's own exception.
- `stop_all_on_failure` (default `False`): also bring down the whole `run()` call on that task's failure. Requires `stop_task_on_failure=True`.
- `graceful` (default `False`): only meaningful with `stop_all_on_failure=True`. Requires it, or raises `ValueError`.
- `awaited_on_shutdown` (default `True`): whether `run()`'s drain loop waits for this task to report a completion before proceeding. Set `False` for a task that can never observe `shutdown_event` and has no other way to be told to stop (e.g. a blocking call like `uvicorn.run()`): otherwise a `graceful=True` failure elsewhere in the same `run()` call hangs forever waiting for it. Every thread's completion still lands on the shared queue regardless of this flag; `run()` just doesn't count that task toward "everyone's reported in."

On a task raising with `stop_all_on_failure=True`:
- `graceful=False` → logs the exception, `logging.shutdown()` + `os._exit(1)` **immediately**, without waiting on other tasks.
- `graceful=True` → logs the exception, sets a **class-level singleton** `ThreadRunner.shutdown_event` (a `threading.Event`), and keeps draining the *other tasks started by this same `run()` call*. Cooperating tasks (e.g. `ECSSQSConsumer._consumer_loop`) check `ThreadRunner.shutdown_event.is_set()` in their loop condition and return once set. Only after every task from this call has reported completion does it check `shutdown_event` and call `os._exit(1)`: so it never waits on tasks it didn't itself start (e.g. the IO container's `rest-api` thread, which doesn't check the event at all and is simply killed when `os._exit(1)` fires).

#### How to Use ThreadRunner

`ThreadRunner` is internal-only: not part of the public API, never imported by user application
code. Reach for it when adding a new internal component that needs several peer threads with
uniform failure handling (as opposed to a raw `threading.Thread`, which gives you none of the
crash/result/shutdown plumbing below for free).

```python
from agentkernel.deployment.common import ThreadRunner

def poll_forever():
    while not ThreadRunner.shutdown_event.is_set():
        ...  # do one unit of work per iteration, so the shutdown check is actually reached

def compute(item):
    return item * 2  # a task's return value shows up in the results dict, keyed by its Task

results = ThreadRunner.run(
    tasks=[
        ThreadRunner.Task(
            execution_function=poll_forever,
            thread_name="poller",
            stop_all_on_failure=True,
            graceful=True,  # opt in only if this task's execution_function actually checks
                             # shutdown_event in its loop: otherwise "graceful" drain never ends
        ),
        ThreadRunner.Task(execution_function=compute, thread_name="compute-1", item=5),
    ],
)
```

Guidance:
- A task with a `while` loop that should participate in a graceful shutdown **must** check
  `ThreadRunner.shutdown_event.is_set()` (or `.wait(timeout)` for a sleep/backoff) once per
  iteration before setting `graceful=True` on it: `graceful=True` on a task that never checks the
  event just makes that `run()` call hang forever waiting for it to return, *unless* that task is
  also marked `awaited_on_shutdown=False` (see below).
- `stop_all_on_failure=True` always requires `stop_task_on_failure=True` (the default), and
  `graceful=True` always requires `stop_all_on_failure=True`: both raise `ValueError` in
  `Task.__post_init__` if violated.
- Only set `graceful=True` on tasks in a `run()` call where every *other* task in that same call is
  either similarly cooperative, or marked `awaited_on_shutdown=False`: e.g. `IOHandler`
  deliberately marks its `rest-api` task (uvicorn's `server.run`, which never checks `shutdown_event` and
  can only be stopped by an OS signal) as `awaited_on_shutdown=False`, so the drain loop doesn't
  wait on it and it's simply cut off whenever `os._exit(1)` eventually fires.
- The drain-complete exit uses `ThreadRunner.shutdown_exit_code` (default 1). The pipeline
  IOHandler's SIGTERM/SIGINT handler sets it to 0 before setting `shutdown_event`, so an
  orchestrated stop exits cleanly while failure-initiated drains keep exiting 1. Tests that
  touch it must reset it (like the event itself).
- `ThreadRunner.shutdown_event` is a **process-wide singleton**, not scoped to one `run()` call:
  once any call sets it, every other `run()` call in the process sees it set too, and will
  `os._exit(1)` once its own tasks finish draining. This is deliberate (a fatal failure anywhere
  should bring the whole process down), but it also means **tests must reset it between cases**
  (`ThreadRunner.shutdown_event.clear()`), or a graceful-path test will leave every later test in
  the same run silently triggering a real `os._exit(1)`. See the `autouse` fixture in
  `ak-py/tests/test_thread_runner.py`.
- No hard timeout on graceful drain: if a task in the *same batch* as the failure is
  `awaited_on_shutdown=True` (the default) but never checks `shutdown_event` and never naturally
  returns, that `run()` call's drain loop, and therefore its `os._exit(1)`, never fires. Mark such
  a task `awaited_on_shutdown=False` to opt it out of the drain instead.

### Entry Point Pattern

```python
# Container 1: app_rest_service.py
from agentkernel.pipeline import IOHandler  # WebSocket mode: from agentkernel.aws import AWSWebsocketAPI

runner = IOHandler.run

if __name__ == "__main__":
    runner()

# Container 2: app_agent_runner.py
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import AgentRunner

OpenAIModule([...])

if __name__ == "__main__":
    AgentRunner.run()
```

### Public Exports

```python
# agentkernel.deployment.aws
from agentkernel.deployment.aws import (
    AWSWebsocketAPI,          # RESTAPI subclass; builds system + custom-route handlers; register(route) decorator; queue mode hands off to IOHandler
    ECSWebSocketSystemRequestHandler, # Framework $connect/$disconnect/$default handler (injected automatically)
)
from agentkernel.deployment.aws.containerized.core import ECSSQSConsumer
from agentkernel.deployment.common import ThreadRunner
from agentkernel.pipeline import AgentRunner, IOHandler  # the ECS container entry-points
```

`deployment/aws/__init__.py` (and the thin `agentkernel/aws.py` re-export shim above it) resolves
these names **lazily** via a module-level `_LAZY_EXPORTS` map + PEP 562 `__getattr__`/`__dir__`,
not eager `from .containerized import ...` / `from .serverless import ...`. This keeps `from
agentkernel.aws import Lambda` (serverless, `api` extra not required) from pulling in
`containerized`'s `fastapi`/`uvicorn` dependency (the `api` extra), and vice versa. A
`TYPE_CHECKING`-only re-import block mirrors `_LAZY_EXPORTS` so mypy/IDEs still resolve the real
types instead of falling back to `Any`. See `ak-py/tests/test_aws_lazy_exports.py` for the
regression coverage (every name in `__all__` must resolve; importing `agentkernel.aws` and
touching `Lambda` must never import `agentkernel.deployment.aws.containerized`).
