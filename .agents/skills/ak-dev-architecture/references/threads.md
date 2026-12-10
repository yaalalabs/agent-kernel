# Conversation Threads (`ak-py/src/agentkernel/integration/thread/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Persistent, named conversation threads keyed by `session_id`, independent of session persistence
(`session:`). Threads are packaged as an **integration** (like Slack): the whole capability: handler,
recording logic, manager, models, naming, and store backends: lives under `integration/thread/`
(public alias `agentkernel.thread`), and **mounting a thread chat handler is what enables it**: one
per execution topology — `AgentThreadRequestHandler` (direct) or `ThreadRequestHandler` (the queue
pipeline). The `thread` config block only parameterizes the store backend and naming. `core/` and
`api/` contain no thread code, and `ChatService` has no thread knowledge. Threads are the history
mechanism for clients that connect to the agent directly; messaging integrations never record
threads (their platforms own the history), and neither do scheduled occurrences.

### Key Components

- **`AgentThreadRequestHandler`** (`thread_chat.py`): extends `AgentRESTRequestHandler`, serving the same chat routes with thread recording wrapped around the ChatService execution core (build requests via `RequestBuilder` → `ThreadRecorder.pre_run` → `execute`/`execute_stream` with the prebuilt list → `ThreadRecorder.post_run`), plus the read routes. Fails fast in `__init__` when no `thread` config block exists; prechecks agent availability before any thread write (no phantom threads; the shared `AgentService.ensure_agent_available` with the request's `rest` surface, whose `AgentNotFoundError`, for an unknown agent or one kept off `rest`, is answered 404 `Agent '<name>' not found` and whose unnamed `ValueError` 400, on the JSON and SSE branches alike); requires an `identity` block (`AKConfigError` in `__init__` otherwise) and answers 401 `Authentication required` to an anonymous caller before any thread write, since a thread belongs to the principal (namespace + subject); a `principal` sent in a client body is not honoured. Streaming accumulates deltas and skips recording on an error chunk or empty stream, except a run that **pauses**, which records the pause alone (#607), discarding any text streamed before it so the history matches the non-streaming surfaces, and nothing at all when the stream also errored, since `execute_stream` reports a post-pause failure as an error chunk and the pause it announced was never persisted
- **`ThreadRequestHandler`** (`thread_chat.py`): the queue-mode counterpart, extending the pipeline's
  `RequestHandler`, mounted as `IOHandler.run(request_handler=ThreadRequestHandler())` — it
  **replaces** the pipeline's chat route rather than joining it, because both own `POST
  /api/v1/chat` and FastAPI would otherwise serve whichever registered first, silently unrecorded.
  The recorder's bracket is split across the queue because the run is: `run_chat` validates, runs
  the inherited `_reject_unroutable` (`async` mode, either message type —
  every rejection the route can raise happens **before** the recording, so none leaves a phantom
  thread), prechecks agent availability, builds the requests and runs `pre_run` (attachment bytes
  offloaded and the user message committed **before** anything is enqueued), rewrites the body (`requests` =
  the rebuilt list, `files`/`images` cleared so no attachment rides the broker twice), and stamps
  the `thread` message attribute; `AgentRunner._record_thread_reply` appends the assistant message
  on the other side. A deferred request (`schedule` block) is left unmarked and unrecorded — the 202
  acknowledgement is not something the agent said. Both processes need the same `thread` block; a
  runner without one warns and drops the reply. Serves the read routes too, and inherits
  `requires_pipeline = True`
- **`ThreadRecorder`** (`recorder.py`): the recording logic as a reusable class over `ConversationThreadManager`: `pre_run` (require an authenticated principal, store attachment bytes and rewrite to `AgentRequestAttachmentRef`, get-or-create thread, append user message; `store_attachments` runs first so config rejections leave no phantom thread) and `post_run` (append assistant message). `post_run` takes an optional `media_type` because the two callers hold the label differently: the direct handler passes an `AgentReply` carrying its own, while the queue runner has only the response body, where the label sits in a sibling key of `result`. `_as_thread_message` resolves both into the `(content, media_type)` pair the store holds: the object for a labelled reply, and otherwise every encoding it produced before, byte for byte (#763). Since #607 both sides also carry human-in-the-loop turns: `_as_user_message` records a `resume` block as `{"prompt"?, "resume": <ResumeSpec>}` instead of the empty `req.prompt` a decision-only request carries, and `_as_thread_message` checks `AgentPausedReplyAny` first (a subclass carrying no label of its own), storing its `content` under `HITL_MEDIA_TYPE`. Neither reads `ResumeDecision.status`: what is stored never depends on what a decision meant
- **`ConversationThreadManager`** (`manager.py`): Service façade owning thread lifecycle (create/load/append/history) and, when multimodal is enabled, saving attachment bytes into the shared `AttachmentStore` before the agent runs. A single process-wide instance (`ConversationThreadManager.get()` / class-level singleton, guarded by an `RLock`) is used by `ThreadRecorder` and `ThreadRESTRequestHandler`: `None` when no `thread` config block is present
- **`ThreadStore`** (`store/base.py`): Abstract base with backend persistence methods (create/get/append/list); pluggable per backend
- **`ThreadStoreBuilder`** (`store/base.py`): Factory that constructs the configured `ThreadStore` from `AKConfig`'s `thread.type`
- **`Thread` / `ThreadMessage` / `ThreadAttachment` / `ThreadPage` / `MessagePage`** (`model.py`): Pydantic models for thread metadata, individual messages, attachment references, and cursor-paginated listings, using the shared `core/util/pagination.py` cursor helpers (`encode_cursor`/`decode_cursor`/`clamp_limit`, `MAX_PAGE_SIZE`). `ThreadMessage.content` is `str | JSONPayload` with a `media_type` beside it (#763): the object form **only** when the reply was labelled, the two tied together by a model validator, so replayed history has the shape the live reply had (`result` on the REST surface, #706). `to_wire()` is what the read routes serialise through — it omits an unset `media_type` rather than sending `null`, and names that one field rather than using `exclude_none`, which would also drop an attachment's unset `name`/`mime_type`. No store backend is affected: all six serialise the whole model and none reads `content`. `role` stays `Literal["user", "assistant"]`: a human's decision is a `user` message because a person sent it (#607)
- **`ThreadNamingStrategy`** (`naming.py`): Overridable strategy that names auto-created threads: default implementation makes a single LiteLLM call (`thread.naming.model`, requires the `thread` extra) to derive a concise title from the first prompt, falling back to a truncated prompt prefix when `litellm`/an API key is unavailable. Explicit `thread_name` on a chat request always wins and locks the thread against further automatic naming
- **Authentication** is the identity dependency `RESTAPI.build_app` installs on every router (`RequestAuthenticator.dependency()`, see Identity and Access), not a handler argument: `ThreadRESTRequestHandler` extends `AuthorisedRESTRequestHandler` (`api/handler.py`), whose `_resolve_user(request)` reads `request.state.principal` back and answers 401 `Authentication required` to the anonymous principal, and `AgentThreadRequestHandler` and `ThreadRequestHandler` apply the same rule in their own `__init__`; all three refuse to construct without an `identity` block (`AKConfigError`). The removed `agentkernel.auth` (`Authoriser`, `AuthValidator`, `AuthValidatorAuthoriser`) has no replacement hook: a custom check is a bring-your-own `IdentityProvider` or `RoleMapper` by dotted path
- **`ThreadRESTRequestHandler`** (`thread_chat.py`): Serves `GET /api/v1/threads` (the caller's own threads, filterable by `group_id`, cursor-paginated) and `GET /api/v1/threads/{session_id}` (thread + paginated message history); raises 404 when thread support is disabled and 403 when the caller's principal does not own the requested thread. Composed into `AgentThreadRequestHandler`'s router; also mountable standalone for read-only access

### Store Backends

| Backend | Class | Module | Key traits |
|---------|-------|--------|------------|
| In-memory | `InMemoryThreadStore` | `store/in_memory.py` | `ClassVar` dict, ephemeral, zero setup |
| Redis | `RedisThreadStore` | `store/redis.py` | Persistent, TTL, index-key expiry/refresh for listings |
| Valkey | `ValkeyThreadStore` | `store/valkey.py` | Redis-protocol twin of the above; shares the body via `_RedisLikeThreadStore` (`store/redis_like.py`), requires the `valkey` extra |
| DynamoDB | `DynamoDBThreadStore` | `store/dynamodb.py` | Serverless/AWS, partition key `session_id` + sort key `sk`, optional TTL |
| Firestore | `FirestoreThreadStore` | `store/firestore.py` | Serverless/GCP, one document per `session_id` |
| Cosmos DB | `CosmosDBThreadStore` | `store/cosmosdb.py` | Azure Table API, partitioned by `session_id`, no TTL support |

### Configuration (`_ThreadStoreConfig` in `config.py`)

```yaml
thread:
  type: in_memory    # in_memory | redis | valkey | dynamodb | firestore | cosmosdb
  naming:
    model: gpt-6-luna
    max_length: 80
  redis:
    url: "redis://localhost:6379"
    ttl: 2592000
    prefix: "ak:thread:"
  valkey:
    url: "valkey://localhost:6379"
    ttl: 2592000
    prefix: "ak:thread:"
  dynamodb:
    table_name: "ak-agent-threads"
    ttl: 0
```

Deployment splits the same way session does: the **application** mounts `AgentThreadRequestHandler`
and declares `thread.type` in its committed `config.yaml`, and **Terraform** provisions the backend
and injects only the connection detail: `create_dynamodb_thread_table` (AWS serverless +
containerized) injects `AK_THREAD__DYNAMODB__TABLE_NAME`; `create_firestore_thread_collection` (GCP)
injects the `AK_THREAD__FIRESTORE__*` vars. Terraform never sets `AK_THREAD__TYPE`. Note the failure
mode this leaves: because `AKConfig.thread` is `Optional` and any `AK_THREAD__*` var materialises it
while `type` defaults to `in_memory`, a mounted handler plus a flag but *without* a declared
`thread.type` runs against the non-durable in-memory backend, with no error.

Attachments in thread mode additionally require `multimodal.enabled: true` with a shared attachment store (`in_memory`, `redis`, or `dynamodb`: `session_cache` is rejected, since threads need durable, cross-request-scoped attachment storage that a session-local cache can't provide).
