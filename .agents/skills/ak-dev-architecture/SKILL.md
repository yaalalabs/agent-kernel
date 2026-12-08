---
name: ak-dev-architecture
description: >
  Open Agent Kernel architectural principles, core abstractions, and design patterns.
  Use this skill when you need to understand the codebase structure, how components
  interact, or before making changes to core functionality. Covers the house patterns
  every new feature follows (pluggable by default, reuse of existing configuration over
  new knobs, classes over script-style functions), Session, Agent,
  Runner, Module, Runtime, AgentService, ChatService (execution core + presentation wrappers,
  and which layer each surface calls), AKConfig, tools, hooks, multimodal, conversation
  threads (the integration/thread package), secret resolution (agentkernel.secret: SecretManager,
  SecretProvider, env/aws_ssm/kubernetes), messaging integrations (the integration/adapter
  seam: InboundAdapter/OutboundAdapter, WebhookRESTRequestHandler, PollerRunner), the adapter pattern, the queue execution pipeline
  (agentkernel.pipeline: QueueMessage/QueueTransport/ConsumerLoop, the in_memory transport,
  AgentRunner/ResponseHandler/RequestHandler/IOHandler, the RESTAPI.run delegation rule, and the
  relocation shims), the WebSocket gateway tier (pipeline/ws: WebSocketGateway, the shared
  WSConnectionStore on the session backend, pod-direct reply pushes), the ak-deployment/ak-k8s
  Helm chart topology, and the AWS ECS containerized deployment on the shared pipeline classes
  (IOHandler, AgentRunner, AWSWebsocketAPI, AWSWebSocketHandler, ECSSQSConsumer, RawQueueConsumer, ThreadRunner).
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Open Agent Kernel Architecture

## Design Principles

1. **Framework-agnostic core**: All core abstractions (`Session`, `Agent`, `Tool`, `Runner`, `Module`, `Runtime`) are framework-independent. Framework-specific logic lives exclusively in adapter modules under `ak-py/src/agentkernel/framework/`.
2. **Adapter pattern**: Each supported agent framework (OpenAI Agents SDK, CrewAI, LangGraph, Google ADK, Smolagents, Pydantic AI, Microsoft Agent Framework, and Claude Agent SDK) implements `Agent`, `Runner`, and `Module` subclasses that wrap native framework objects, plus a `*ToolBuilder` that binds plain Python functions to the framework's native tool type (for Claude, `ClaudeToolBuilder` produces SDK MCP tools). The Claude Agent SDK has no named agent object, so its adapter wraps a thin `ClaudeAgentSpec` (name, description, native `ClaudeAgentOptions`, tools) instead.
3. **Config-driven behavior**: All runtime behavior is governed by `AKConfig` (Pydantic-based), loaded from YAML/JSON files and environment variables (`AK_` prefix, `__` for nesting).
4. **Session lifecycle**: Sessions are async context managers providing concurrency-safe state management. Session stores are pluggable (in-memory, Redis, Valkey, DynamoDB, Cosmos DB, Firestore). Session stores also provide the WebSocket gateway's `WSConnectionStore` on their backend via `SessionStore.get_connection_store()` (spec #495 §9): the ABC lives beside `SessionStore` in `core/session/base.py`, and each store file carries (or explicitly declines) its implementation, encapsulating its database operations over the shared drivers: `InMemoryWSConnectionStore` (`in_memory.py`, process-wide class-level state), `RedisLikeWSConnectionStore` (`core/session/redis_like.py`, client-library-agnostic; constructed by the redis/valkey stores with their own drivers), `DynamoDBWSConnectionStore` (`dynamodb.py`, over an existing table named by `session.connection_store.table_name`, same schema as the AWS adapters' connections table); cosmosdb/firestore raise actionably, as does the base default (so pre-method BYO stores keep working until a WS mode is enabled). The Kafka and Pub/Sub transports' retry/dedup bookkeeping keeps its own factory in `pipeline/transport/bookkeeping.py`: a Redis/Valkey session store (Q5), else a Redis/Valkey `execution.response_store` (#886, since GCP sessions usually live in Firestore), else process-local with a warning. It also remembers acknowledged messages (`mark_acked`/`was_acked`), which Pub/Sub can redeliver.
5. **Plugin architecture**: Tools, hooks, guardrails, tracing providers, session stores, knowledge base backends, sandbox providers, identity providers and role mappers, authorizers, credential stores, and messaging integrations are all pluggable via well-defined interfaces. Backend-selection factories (guardrail, trace, session/thread/multimodal stores, sandbox provider, identity provider and role mapper, authorizer, integration outbound adapter) share one shape via `core/util/factory.py` (`resolve_dotted`, `require_extra`, `AKConfigError`): built-ins resolved by `if/elif` + real imports, with a dotted-path "bring your own" branch on every surface.
6. **Minimal coupling**: Integrations (Slack, WhatsApp, etc.), deployment adapters (AWS Lambda, Azure Functions, Google Cloud Run), and API layers (REST, MCP, A2A) depend on the core but the core never depends on them. The queue pipeline (`pipeline/`) imports only `core`, `api` and the core-only `secret` package; `deployment/` imports `pipeline`; modules relocated into `pipeline/` leave re-export shims at their old paths that must preserve existing patch targets (see the Queue Execution Pipeline section).
7. **Queue-pipeline execution** (#495): chat execution on server surfaces runs through one five-component pipeline: Request Handler → Input Queue → Agent Runner → Output Queue → Response Handler: with the queue transport (`execution.queues.type`: `in_memory` default, `sqs`, `kafka`, `nats`, `pubsub`, `servicebus`) and process topology selected by configuration.

## House Patterns for New Features

The design principles above describe what exists. These rules describe how every *new* feature is shaped so it fits alongside them. `ak-dev-write-spec` designs against them and `ak-dev-review-pr` reviews against them; a design or PR that departs from one must say so explicitly and justify it.

### 1. Pluggable by default: adapter architecture is the first principle

Every new capability that touches an external system, backend, or provider is designed as a **stable core interface plus thin adapters**, even when only one backend ships in the first PR.

- Define the contract as an ABC in the owning package (`SessionStore`, `QueueTransport`, `SandboxProvider`, `BaseTrace`, `KnowledgeBase`, `AttachmentStore`, `ThreadStore`, `ScheduleProvider`, guardrail hooks are the existing ones). Concrete backends subclass it; the core consumes only the ABC.
- Selection goes through a factory in the `core/util/factory.py` shape: a `type` field resolved by `if/elif` real-import branches for the built-ins, `require_extra` around optional SDK imports, and a dotted-path bring-your-own branch (`resolve_dotted`) on every surface. Never special-case a backend with `if/else` chains in core, and never make the first backend the only possible one.
- Adapters wrap the native object or API as-is and translate at the boundary. No feature-forcing (raise `NotImplementedError` where the backend has no native mapping), no hidden defaults that differ from the native tool's own, and no invented intermediate abstraction "for consistency" across adapters. Consistent *shape* with the siblings in the same category (file location, factory branch, config block, contract test, example) is required; consistent *behavior* across backends is not.
- Ship a reusable contract test suite next to the ABC when the interface has semantics worth conformance-testing (`QueueTransportContract`, `SandboxProviderContract`); every backend, including the first, subclasses it.
- Lifecycle and cross-cutting behavior (retries, health checks, TTLs) belong in one shared place the adapters reuse (the shared DB drivers, `ConsumerLoop`, `BrokerWorkerCore`), not re-implemented per backend.

### 2. Reuse existing configuration; do not add knobs the feature does not need

`AKConfig` is the single configuration surface, and its shape is part of the product. A new feature first asks what existing config already describes it, and only then adds fields.

- **Reuse whole config models where the shape already exists.** `_QueuesConfig` is the transport block for `execution.queues` *and* `sandbox.broker.queue`; `_ResponseStoreConfig` backs `execution.response_store` *and* `sandbox.broker.response_store`. A feature that needs a queue, a response store, a Redis/Valkey/DynamoDB/Cosmos/Firestore connection, or a store `type` selector reuses those models rather than defining a parallel one. The factories accept an explicit config block for exactly this purpose (`QueueTransportFactory.create(queues_config=...)`, `ResponseStoreFactory.create(response_store_config=...)`).
- **Extend by subclassing when only defaults differ.** `_ThreadRedisConfig(_RedisConfig)`, `_MultimodalStorageRedisConfig(_RedisConfig)`, and `_ScheduleStoreDynamoDBConfig(_DynamoDBConfig)` override `ttl`/`prefix`/`table_name` defaults and nothing else. Do not copy the fields of an existing model into a new class.
- **Existing configuration implicitly enables the feature where it applies.** When a feature is meaningful exactly when some already-configured component is present, the feature keys off that configuration instead of adding an `enabled` flag or a duplicate `type` field. The WebSocket connection store is provided by whichever session backend `session.type` already selects (`SessionStore.get_connection_store()`), so WebSocket modes need no second store `type`; a `thread` or `schedule` block's presence is its own enablement. Add an explicit `enabled` flag only when the feature has a real cost or behavior change that a user must opt into deliberately (`sandbox.enabled`, `trace.enabled`, `guardrail.enabled`, `multimodal.enabled`) and nothing already configured can stand in for that decision.
- **Every new field must earn its place.** Before adding one, check: is it already expressed elsewhere in `AKConfig`; would the native backend's own default do; does the factory or store that owns the section already derive it. A field that exists "for flexibility" with no caller that reads it is a defect. Every field that survives gets a real `description` (they surface in generated docs) and a default that keeps existing YAML and `AK_*` env vars working unchanged.
- Config reading stays in the stores and factories that own a section; drivers, transports, and adapters take explicit constructor parameters and never call `AKConfig.get()` in methods (the shared DB driver and transport rules).

### 3. Classes, not scripts

Behavior lives in classes with a single responsibility. Do not write feature logic as procedural, script-style module-level functions that pass state around as arguments.

- A new component is a class: an ABC for the contract, concrete subclasses for the backends, a `*Factory` class for selection, a `*Manager`/`*Handler`/`*Runner` class for orchestration, a Pydantic `BaseModel` for data. Mutable state belongs to instances (or explicitly class-level state where the design calls for process-wide sharing, as in `InMemoryTransport`), never to module globals.
- Module-level functions are the exception, reserved for small, stateless, genuinely shared utilities that belong to no single concept (`resolve_dotted`, `require_extra`, `pod_endpoint_url`) and for the agent-facing tool functions the framework tool builders bind. If a helper only makes sense next to one class, it is a method (static or class method when it needs no instance) of that class.
- No `main()`-style orchestration inside the package: entry points (`RESTAPI.run()`, `IOHandler.run()`, `WebSocketGateway.run()`, `QueueBrokerWorker`) are classes with a `run` method, so deployments subclass or compose them rather than copying a script.
- Prefer extending an existing class hierarchy over introducing a sibling that duplicates part of it; when two classes start sharing logic, lift it into a base class or a shared component (the `_RedisLikeDriver`, `BrokerWorkerCore`, and `ConsumerLoop` extractions are the pattern).

## Core Abstractions

### Session (`ak-py/src/agentkernel/core/base.py`)

Tracks state across related interactions. Key properties:

- **`id`**: Unique session identifier
- **Framework-specific data**: Stored via `get(key)` / `set(key, value)`: each framework stores its own state under a unique key (e.g., `"openai"`, `"langgraph"`). `session.get_framework_session()` is a convenience accessor that resolves that key for you via `Agent.current().runner.name`: returns the **live** stored object (mutate it in place, no `set()` needed) or `None` if nothing's stored yet; raises `RuntimeError` if called with no agent currently running (`Agent.current()` is `None`), so it only works from inside a hook or a tool
- **Volatile cache** (`v_cache`): Cleared after every `Runtime.run()` invocation: use for transient per-request data
- **Non-volatile cache** (`nv_cache`): Persisted across requests within the session: use for data that should survive multiple interactions. Human-in-the-loop (#606) stores its paused runs here under **`ak.paused_runs`** — a list of `PausedRun`, reached only through `PausedRunState` (`core/paused_run.py`), which is accessors rather than a pluggable `*Store` because there is nothing to select between and nothing to configure. `Runtime` reads a record to validate a resume and the adapters write one, which is why it lives in `core/`: `framework/` may import `core/`, never the reverse. The `ak.` prefix marks the key framework-owned, since the cache is otherwise application space — an application clearing it discards pending decisions. AG-UI shared state is **not** a `Session.Keys` member: the AG-UI integration stashes it here under `"agui_state"` (`integration/agui/state.py`), gated by `agui.state`, and exposes it to agents as `get_agui_state` / `update_agui_state` tools — deliberately outside `framework_context`, which is per-run and adapter-owned and would overwrite it (see the AG-UI docs page)
- **Reserved keys** (`Session.Keys` enum): `VOLATILE_CACHE`/`NON_VOLATILE_CACHE` back the two caches; `FRAMEWORK_CONTEXT` (`"framework_context"`) holds a per-run, framework-agnostic caller context/state **dict** (must be picklable) that runners inject into the native framework call and write back on success. Unlike the caches it is **not** pre-initialized: an unset key reads back as `None` (absent ⇒ no injection, no behaviour change). The key is fronted by dedicated accessors: `session.get_framework_context()` (live dict, never auto-creates), `set_framework_context(dict)` (rejects non-dicts), `clear_framework_context()`: the way `get_volatile_cache()` fronts `v_cache`; nothing outside `Session` (runners included) spells the raw key. Scope is **pre-hooks and post-hooks**; tools use their framework-native handle (`RunContextWrapper.context`, `RunContext.deps`, ADK `tool_context.state`, …) instead
- **Identity publication** (#603; `base.py`'s `PRINCIPAL_CACHE_KEY = "ak.principal"`, `TOOL_FILTER_CACHE_KEY = "ak.tool_filter"` and `Session.Keys.OWNER`): `Runtime.run`/`Runtime.stream` take `principal: Principal | None` and publish it through `Session._publish_run` for the pre-hook/runner/post-hook span (`_unpublish_run` in the same `finally`), with the agent attached as the principal's `actor` (`Principal(kind="agent", subject=agent.name, provider=AGENT_PRINCIPAL_PROVIDER)`, `runtime.py`); a `None` principal is published as `Principal.anonymous()`. The first non-anonymous run records `SessionOwner(subject, provider, namespace)` under `Session.Keys.OWNER`. The accessors are the only spellings: `session.get_principal()`, `session.get_owner()`, `session.get_tool_filter()` (the access gate's decision for the run, `None` without an `authorization` block) and `ToolContext.principal`. The `ak.` prefix (`KeyValueCache.RESERVED_PREFIX`, `core/util/key_value_cache.py`) makes those keys unwritable from application code (`set`/`delete`/`clear` raise `ValueError`), which is what keeps the published principal unforgeable and pending HITL decisions safe from a `clear()`. The owner record is `Session.Keys.OWNER = "ak.owner"` in the session's own data, and `Session.set`/`delete` refuse every `ak.` key and the two cache keys (`v_cache`, `nv_cache`) with `ValueError`, so no application or framework key can collide with it or replace a cache; a store's `load` (and the realtime connection's per-turn copy, `RealtimeConnection._rebuild`) rebuilds through `Session.from_stored(session_id, entries)`, a constructor and the one unchecked writer (so nothing public restores over a session in use): it takes the stored entries whole, is public because a bring-your-own `SessionStore` rebuilds the same way, and puts every entry back as stored. Nothing migrates the `owner` key 0.10.x kept the record under: there it is ordinary data, and such a session has no owner. `Session.get` and `get_all` hand out the owner record as a copy. An owner record that exists and cannot be read (a stored null included; presence is `Session.has_owner_record()`, never the value) makes `AccessGate.authorize_session` refuse everyone (fail closed). Threaded down from `ChatService.execute*` (`req.principal`, set by the surface's identity dependency and never honoured from a client body) → `AgentHandler.run*` → `AgentService.run_multi`/`stream_multi`, so hooks and tools read who a request acts as without it being threaded through every call signature. See Identity and Access
- **Async context manager**: `async with session:` acquires a lock and sets the session as the current context via `contextvars`
- **`Session.current()`**: Class method to retrieve the active session from any code running within the session context

### Agent (`ak-py/src/agentkernel/core/base.py`)

Wraps a framework-specific agent. Key properties:

- **`name`**: Derived from the native agent (e.g., OpenAI `agent.name`, CrewAI `agent.role`)
- **`runner`**: The `Runner` instance that executes this agent
- **`pre_hooks` / `post_hooks`**: Lists of `PreHook` / `PostHook` instances applied during execution
- **`run_options`**: a live dict of framework-native per-run options declared through `Module.run_options` (#754), merged by the adapter into every native run call with the keys it owns written last; never persisted. **`RESERVED_RUN_OPTIONS`** (`ClassVar[Mapping[str, str]]`, key to reason) names the keys the adapter populates itself or depends on for reply mapping, and **`validate_run_options(options)`** raises `ValueError` naming the runner, the agent and every reserved key present (LangGraph overrides it to add the nested `config.configurable.thread_id`). **`run_options_factory`** (#758): the per-run `RunOptionsFactory` (`(agent, session, requests) -> Mapping | Awaitable[Mapping]`, exported from `agentkernel.core`) declared through `Module.run_options`, or `None`; a settable property with the same bypass caveat as the dict. **`resolve_run_options(session, requests)`** (async) is what every adapter awaits once per `run` / `stream`: a copy of `run_options`, the factory called once (awaited when its result is awaitable), the result required to be a `Mapping` (`TypeError` naming the agent otherwise), passed through `validate_run_options`, and `dict.update`d over the copy (top-level, factory wins). With no factory it returns the copy, so the static path is unchanged. Nothing is caught: a raising factory, a non-mapping result or a reserved key propagate to the adapter, which surfaces them like a framework error
- **`get_description()`**: returns the native agent's description or instructions. Concrete on the base (default `""`) and read by nothing in OAK since #603: what a surface publishes is the descriptor's description, which is seeded by `_native_description()`, never by this. The eight built-in adapters keep their implementations; a new adapter need not write one
- **`descriptor`**: the agent's `AgentDescriptor` (#603), its catalog entry: `id`, `name`, `version`, `description`, `owner`, `tags`, `visibility`, `surfaces`, `skills`, `tools`, `runner`, `supports_streaming`, `identity`. Built once, on first read (not in `__init__`: an adapter assigns its native agent and attaches system tools after the base constructor returns), by `_build_descriptor()` from **`get_tool_names()`** and **`_tool_descriptions()`**, which each adapter implements from its native tools (base: `[]` and `{}`), and from **`_native_description()`** (base `""`): the description the framework keeps for the agent apart from its instructions (OpenAI `handoff_description`; the `description` of an ADK, Pydantic AI, MAF, Claude or smolagents agent; none for CrewAI and LangGraph), never a fallback to instructions, a system prompt, a goal or a backstory. ADK strips the system-tool guidance this adapter appends to the native `description`. `Module.describe(agent, **fields)` then declares what only the application knows and registers the agent again so the registry holds the result; the `registry.agents.<id>` config overlay is applied last. The description is catalog text: the native description by default, replaced by a declared one (an empty declared one withholds it), and never `get_description()`. `get_tool_names()` reports the tools **declared** on the native agent, and on every agent a run of it can reach (handoff targets it holds, agents used as tools, sub-agents and workflow nodes, managed agents, compiled subgraphs, delegating coworkers), when it is loaded, under the names the application declared them by (a prefix the adapter adds itself to serve a tool, such as Claude's `mcp__ak__`, is not part of the name), with no I/O: tools that only exist at run time (a remote MCP server's, a toolset resolved per run, those of a handoff that does not hold its agent) are not reported, and each adapter's docstring names what it leaves out. There is no `get_a2a_card()` any more: the A2A surface builds each card from the registry's descriptor (`A2ACardBuilder.build(descriptor)`, which gives an agent or skill with no description a neutral sentence, since A2A requires the field and an empty one is dropped from the served JSON), and MCP registers agent tools from the same record. An adapter class that still defines `get_a2a_card` gets one warning from `_build_descriptor` saying nothing calls it
- **`Agent.current()`**: Class method returning whichever `Agent` is currently executing in this async context (or `None`). Backed by a `contextvars.ContextVar` (`current_agent`) set via the private `_activate()` context manager, which `Runtime.run()`/`Runtime.stream()` wrap the whole hook+runner+hook span in (token-based set/reset, so nested activations: e.g. a future agent-as-tool/handoff calling back into the Runtime: restore rather than clobber). This is how `Session.get_framework_session()` resolves which runner key to read

### Runner (`ak-py/src/agentkernel/core/base.py`)

Encapsulates framework-specific execution logic:

- **`run(agent, session, requests) -> AgentReply`**: Async method that executes the agent with the given requests within a session context
- **`stream(agent, session, requests) -> AsyncGenerator[StreamEvent, None]`**: Abstract async generator that yields OAK stream events (`core/event.py`: `MessageStart`/`TextDelta`/`MessageEnd`, `ReasoningStart`/`ReasoningDelta`/`ReasoningEnd`, `ToolCallStart`/`ToolCallArgs`/`ToolCallEnd`/`ToolCallResult`, `StepStart`/`StepEnd`, `DataMessage`) for streaming execution (a streaming `execution.mode`) — never a bare `str`; `StreamChunk.event` is a discriminated union and rejects one with a `ValidationError`. Frameworks without native token streaming implement it by raising `NotImplementedError`
- **Human in the loop** (#606): **`supports_pause`** is a `Runner` property defaulting to **`False`** — unlike `supports_streaming`, which defaults True, because `stream()` is abstract while `resume()` is a non-abstract raising default, and a True default would have a bring-your-own runner advertise a capability it lacks. **`resume(agent, session, requests, decisions, record)`** and **`resume_stream(...)`** continue a paused run; both raise by default. **`Runner._rejection_text(decision)`** composes what a refused call reports back, from **`CANCELLED_DECISION_MESSAGE`**, **`DENIED_DECISION_MESSAGE`** and **`DENIED_DECISION_REASON`** (all overridable per runner). On OpenAI and Pydantic AI that text **becomes the tool call's output**, so all three are framings rather than bare words: left to the SDK a denial reads as "not approved" and the model asks for approval again, and left to the human's own reason it reads as what the tool returned and the model reports the action as done. A reason is quoted inside the refusal, never substituted for it. Only LangGraph carries three-valued decisions natively — and there the raw answer *is* correct, because `interrupt()` returns it to the node, which interprets it.
  - Each adapter's `resume()` mirrors its own `run()` envelope — same `ToolContext`, same framework-context load/store, same resolved run options — and writes/clears the record **inside the `try` after a successful call**, never in a `finally`. Framework-specific rejections go **above the `try`**, because the adapter's blanket `except Exception` would otherwise flatten them into a generic reply.
  - **Clearing is the adapter's alone — `Runtime` does not tidy up afterwards.** It cannot tell a failure from an ordinary reply, since an adapter reports framework failures as `AgentReplyText`, so a fallback there would delete the record on a transient error and leave the human's decision unappliable. The record surviving *is* the retry signal. An adapter that forgets to clear leaves a phantom pause; one that clears too early loses a retry.
  - **A replacing adapter supersedes only its own framework's records**, via `PausedRunState.clear_for_runner(session, self.name)`. One session can be shared by agents on different frameworks — the client sends the session id and names the agent per request — and a framework session is keyed by runner name, so those pauses are independent. `PausedRun.runner` is what makes that possible; `add` derives it from `Agent.current()` when the caller omits it, so the scoping cannot be lost by forgetting to pass it. It is **stored** rather than resolved from `agent` through the registry because the record outlives the agent: a redeploy that rebinds a name to another framework would otherwise resolve to the wrong adapter, which `Runtime` now refuses as its sixth failure mode.
  - **Deciding from a messaging platform** (#609) adds no new seam: a button press parses into the same `AgentResumeRequestAny` a REST caller sends, so it rides the ordinary `InboundRequest.requests` list and the pipeline cannot tell the two apart. The platform half is `OutboundAdapter.deliver_paused` and the per-platform parsing in the Messaging Integrations section below. OAK ships **no approver policy** (anyone who can see the message can press), but the presser reaches the run as its principal (`provider: messaging:<platform>`, the platform user as `subject`; `session.get_principal()`), so an application enforces policy in a `PreHook`, or with an `authorization` grant to `provider:messaging:<platform>`.
  - What each framework can carry back differs and is not smoothed over: OpenAI appends a second paused run (its `RunState` is a self-contained snapshot) and refuses both a structured answer and a prompt; LangGraph, Pydantic AI, ADK, MAF and Claude replace; LangGraph and Pydantic AI accept a prompt beside a decision; OpenAI, ADK, MAF and Claude reject it (Claude also rejects an image or file, since Claude Code answers any new input sent with a resume and drops the deferred call).
- Each framework implements its own Runner (e.g., `OpenAIRunner`, `LangGraphRunner`, `CrewAIRunner`, `GoogleADKRunner`, `SmolagentsRunner`, `PydanticAIRunner`, `MAFRunner`, `ClaudeRunner`)
- Runners handle: creating `ToolContext`, converting request models to framework-native formats, invoking the framework's execution API, converting responses back to `AgentReply`
- **Per-run framework context**: the base `Runner` provides `_load_framework_context(session)` (returns a **deep copy** of the reserved `framework_context` key, or `None` when absent) and `_store_framework_context(session, incoming, produced)` (shallow-merges `produced` over `incoming`: framework-touched top-level keys win, untouched caller keys preserved: with a fail-fast picklability check). Each adapter's `run`/`stream` calls load before the native call, injects `incoming` via its native mechanism, and calls store **only after a successful native call** (inside the `try`, before the `except`; after the `async for` loop for streams, never in `finally`) so a crash/disconnect leaves the stored context intact. Both helpers go through the `Session` accessors, so the raw key name stays inside `Session`. Round-trip fidelity is per-framework (OpenAI, Pydantic AI and MAF full: injected as `context=` / `deps=` / native `session.state["ak_context"]`, mutated in place by tools; ADK all-but-internal-and-scope-prefixed keys, accumulate-only; smolagents pre-seeded keys only, and the context is also appended to the task prompt; LangGraph declared channels only; CrewAI unsupported: warns once per runner and skips). When an adapter seeds caller keys into a native state dict, write OAK-internal keys **last** so a caller key cannot displace them (`ak_tool_context` in ADK, `messages` in LangGraph)
- **Per-agent native run options** (#754): the base `Runner` provides the static `_native_kwargs(options, **ak_owned)`: a shallow copy of the agent's declared `run_options` (or an adapter's filtered view of it) with the OAK-owned keys written last. Every native call site in all eight adapters builds its keyword arguments through it, so with `{}` options the call is keyword-for-keyword what it was. Two adapters merge deeper because they share an object with the caller: `LangGraphRunner._merge_run_config` deep-merges the caller's `config` under the runner-built one (dict-valued keys merge with OAK entries winning, list-valued keys such as `callbacks` concatenate OAK-first so the Langfuse handler survives), and `GoogleADKRunner._stream_run_config` copies a caller `RunConfig` with `streaming_mode=SSE` in `stream()` (one warning per runner). ADK splits options by destination (`RUNNER_CONSTRUCTOR_OPTIONS` to the per-run `Runner(...)`, the rest to `run_async`; `get_response` gained a trailing optional `run_options`); Pydantic AI's `_stream_run_options` drops `event_stream_handler` in `stream()` (one warning per runner); CrewAI feeds `{"verbose": False, **run_options}` to the per-run `Crew(...)`; smolagents merges into its `run_kwargs`. Unknown keys are forwarded unvalidated: OpenAI, ADK, Pydantic AI, MAF and smolagents raise `TypeError` on the first run (a `user_facing_error_message` reply in `run`, propagated in `stream`), while LangGraph and CrewAI drop an unknown keyword silently; `LangGraphAgent.validate_run_options` therefore also rejects the known `RunnableConfig` keys (`RUNNABLE_CONFIG_KEYS`) at the top level, pointing to `config={...}`. OpenAI additionally reserves `conversation_id` / `previous_response_id` / `auto_previous_response_id`, which the SDK rejects alongside the `session=` the runner always passes. Direct mutation of `agent.run_options` skips the reservation check: keys the runner writes are overwritten, positional ones raise the SDK's duplicate-argument error, reply-mapping-only ones are forwarded. Trace runners need nothing: they delegate to `super().run`. Since #758 every adapter resolves the options once per `run` / `stream` with `options = await agent.resolve_run_options(session, requests)`, placed after the request-shape early returns (an empty request never invokes a factory) and before the framework-context load and any session or memory mutation, and passes that mapping to `_native_kwargs` and its helpers (`GoogleADKRunner._split_run_options(options)`, `_setup_session_context(..., injected, options)`, `PydanticAIRunner._stream_run_options(options)`) instead of reading `agent.run_options` at a call site. On ADK the factory runs before `_setup_session_context` creates the tool context, so `ToolContext.get()` raises `RuntimeError` inside it there

### Module (`ak-py/src/agentkernel/core/module.py`)

Container that wraps framework agents and registers them with Runtime:

- **`load(agents)`**: Takes a list of native framework agents, wraps each via `_wrap()`, registers with `Runtime.current()`. With an `authorization` block it then asks the access gate whether the policy fits the agents it loaded (`AccessGate.validate_configuration(agents, registry_wide=False)`: a tool policy naming a tool an agent does not have, or an agent with tools that cannot be gated, is an `AKConfigError`); a failed check deregisters what the load registered, like a failed registration
- **`_wrap(agent, agents) -> Agent`**: Abstract method: framework adapters implement this to create their `Agent` subclass
- **`pre_hook(agent, hooks)` / `post_hook(agent, hooks)`**: Attach hooks to a specific agent. Concrete on the base class since #754's follow-up: both resolve the wrapped agent through `Module._wrapped(agent)` (`_native_agent_name` + `get_agent`, `ValueError` when the agent is not loaded), so no adapter implements them any more
- **`run_options(agent, *factory, **options)`** (#754; the factory in #758): concrete on the base class; resolves the wrapped agent through `_wrapped(agent)` and the overridable `_native_agent_name(agent)` (default `agent.name`; `CrewAIModule` returns `agent.role`, `SmolagentsModule` `getattr(agent, "name", "smolagent")`), runs `validate_run_options`, then `dict.update`s (later call wins per key). All three fluent methods return `Self`. A bring-your-own `Module` subclass now implements only `_wrap` and `load`. At most one positional `factory` after the agent (`TypeError` for more; the agent keeps its keyword form like `pre_hook` / `post_hook`, and a keyword named `factory` lands in `**options`) is checked with `callable` (`TypeError`), the keywords are validated, and only then are both stored: `run_options_factory` replaced (one per agent), the dict updated; on either error nothing is stored, and a call with neither is a no-op returning the module
- **`describe(agent, **fields)`** (#603): declares catalog fields on a loaded agent's descriptor and registers the agent again; repeated calls merge, the later winning per field. `ValueError`, with nothing stored, for an unloaded agent, a field `AgentDescriptor` does not declare, `id`, the fields the adapter, the runner and the registry report (`_REPORTED_DESCRIPTOR_FIELDS`: `tools`, `runner`, `supports_streaming`, `updated_at`; `name` and `skills` stay declarable), or an invalid value. The registry is written first and the agent takes the new descriptor only once that returns (`runtime.registry.register(described, wrapped)`), so the agent never acts as described before a reader can see it, and a registration that raises leaves the agent as it was; after such an error a store holds the old record or the new one, and describing again settles both. **`load`** rolls a failed load back agent by agent (`_roll_back`): a cleanup failure is logged, never raised over the load's own error, and an agent that could not be deregistered stays in the module so `unload()` can finish
- **`unload()`**: Deregisters all agents from the Runtime
- Constructed with native framework agents: e.g., `OpenAIModule([triage_agent, math_agent])`

### Runtime (`ak-py/src/agentkernel/core/runtime.py`)

Global orchestrator and agent registry:

- **Singleton**: `Runtime.current()` returns the global `GlobalRuntime` instance (or the active context-managed runtime)
- **Agent registry**: `register(agent)`, `deregister(agent)`, `agents()` (returns `dict[str, Agent]`) delegate to `Runtime.registry`, an `AgentRegistry` (`core/registry.py`, #603) holding each hosted agent and its descriptor. `AgentRegistryFactory.build()` picks the backend from the `registry` config block: `InMemoryAgentRegistry` by default, or the store-backed `RedisAgentRegistry` / `ValkeyAgentRegistry` / `DynamoDBAgentRegistry` (`identity/registry/`, over `StoreBackedAgentRegistry`), which persist descriptors only, so a process lists agents another process hosts (`get`/`agents()` answer for this process, `descriptor`/`descriptors`/`list` for every known agent). A different agent under an id this process already hosts raises `AgentRegistrationError`; the same agent again replaces its descriptor. The rule is per process (`AgentRegistry._ensure_free`): replicas of one agent register the same id, so a store cannot refuse a different agent another process put under it, and the later registration replaces the record. When `registry.agents` sets any field the factory wraps the backend in `_OverlaidAgentRegistry`, which applies the overlay at `register` **and on every read** (`descriptor`, `descriptors`, `list`): a process over a shared store never registers the agents it serves, so its own `surfaces` restriction would otherwise restrict nothing. An overlay key matches an id exactly, else one differing only in case (an environment variable lowercases it), and `identity` is overlaid field by field, so an entry naming only its `subject` keeps a code-declared `client_id`. A registry passed as `Runtime(sessions, registry=...)` gets no overlay. `is_empty()` (concrete; for the redis-likes the index members checked with `EXISTS` until one has a document, so a member left without one does not count; `Scan(Limit=1)` on DynamoDB) answers "is any agent known" without a listing. Store rules: records never expire (a `ttl` under a registry store block is an `AKConfigError`, because nothing registers a running agent again; nothing deregisters on exit either, so a retired agent's record is deleted from the store by id); the redis-likes write and remove the document and its index membership in one MULTI/EXEC; DynamoDB listings scan with `ConsistentRead`; `deregister` removes the store record before the local entry so a failed delete can be retried. An unknown key under `registry` or under an agent is refused at load. A new backend subclasses `AgentRegistryContract` (`identity/registry/testing.py`) in its tests
- **Session store**: `sessions()` returns the configured `SessionStore`
- **`run(agent, session, requests, principal=None) -> AgentReply`**: The central execution method:
  1. Acquires session lock (`async with session`)
  2. Admits the run (`_admit`): with an `authorization` block it asks the access gate (`Runtime.access_gate()`, the enabled-check that keeps `identity/` unimported without the block), in this order and before anything is published or any pre-hook runs: the level on the agent (`authorize_agent_async`, handed `agent.descriptor`, so the run does not depend on the agent being registered in the current runtime), the session's ownership (`authorize_session`) and the run's tool filter (`tool_filter_async`, handed the level just resolved, which it passes to `Authorizer.check_tools`, so a run asks its authorizer for the level once). Then it publishes the run's principal (`_publish`: the one the surface authenticated, else `Principal.anonymous()`, with the agent attached as `actor`) and the filter through `Session._publish_run`, and records the session's owner on the first authenticated run. `run` lets the gate's `PermissionError` (no level on a visible agent, a session that is another principal's) and `AgentNotFoundError` (an agent the principal may not see) propagate; `stream` yields one `StreamChunk(error, done=True)` for either and stores nothing. A resume is still checked against the principal that paused (`PermissionError`) inside the run (see Session's Identity publication, and Identity and Access for the gate)
  3. Runs pre-hooks (agent hooks + system hooks like input guardrails)
  4. Calls `agent.runner.run(agent, session, requests)`
  5. Runs post-hooks (system hooks + agent hooks)
  6. Stores session via `SessionStore.store()`
  7. Unpublishes the principal and clears the volatile cache in the `finally` block
- **`stream(agent, session, requests, principal=None) -> AsyncGenerator[StreamChunk, None]`**: Streaming counterpart of `run()`, sharing the same pre-hook pipeline via `_prepare_requests()`:
  1. Runs pre-hooks; if halted, yields a `StreamChunk(error=..., done=True)` and returns
  2. Iterates `agent.runner.stream(agent, session, requests)`; a legacy `str` (TRANSITIONAL) is wrapped into a synthesised `TextDelta` before anything else runs, and its first occurrence allocates a `uuid4().hex` `message_id` shared by a synthesised `MessageStart`/`MessageEnd` pair bracketing the run
  3. **Every** event passes through `PostHook.on_stream_event()` (return the event to pass it, a modified event of the same `type` to rewrite it, `None` to drop the whole chunk, or a `list[StreamEvent]` to emit several in its place — a list is emitted as-is and ends the chain for that event). A post-hook raising `StreamHalt` ends the run: `StreamBoundaryTracker` (`core/runtime.py`, not a module of its own, unexported) supplies the closes for any boundary still open, then one `StreamChunk(error=..., done=True)` is yielded and the session is **not** stored; any other exception propagates unchanged
  4. Yields a `StreamChunk(delta=..., event=...)` per event — `delta` is populated only for `TextDelta` (every other event type carries `event` alone) — then a final `StreamChunk(done=True)`
  5. Stores session and clears volatile cache in `finally`, same as `run()`
- **System hooks**: Automatically includes `InputGuardrailFactory`, `MultimodalPreHookFactory` and `SandboxPreHookFactory` as system pre-hooks, and `OutputGuardrailFactory` then `A2UIPostHookFactory` as system post-hooks. Both lists are built once per process and cached on the class (`_get_system_pre_hooks` / `_get_system_post_hooks`), so a hook factory reads the config at first use, not at import. Order is load-bearing on the post-hook side: the output guardrail inspects the reply before the A2UI hook can relabel it as a structured payload
- **Context manager**: `with Runtime(sessions):` sets an isolated runtime as current

### AgentService (`ak-py/src/agentkernel/core/service.py`)

High-level utility encapsulating a conversation:

- Combines a `Runtime`, a selected `Agent`, and a `Session`
- **`select(name, session_id)`**: Selects an agent and loads/creates a session
- **`ensure_agent_available(name, principal=None, *, hosted=False, surface=None)`**: the shared availability precheck, a `@staticmethod` asking `Runtime.current().registry` (the agents this process hosts first, then `descriptor(name)`, so a process over a shared registry answers for agents hosted elsewhere), since it interrogates the registry and touches neither the held agent nor the session, so off-conversation callers use `AgentService.ensure_agent_available(...)` instead of constructing a throwaway service. Kept next to `select()`, whose rule it mirrors against the registry (a named agent must be known to the registry; an unnamed request needs the registry to know at least one), while `select()` itself still needs the agent hosted in this process. Its two failures are different errors: a request naming an agent it cannot have raises `AgentNotFoundError` (`core/registry.py`, exported from `agentkernel.core`; a `LookupError` whose text is `Agent '<name>' not found`, the error the access gate will raise for an agent the caller may not see, so a 404 never says whether a name exists), in the `hosted` form as well, and a request naming none while there is none to default to raises `ValueError("No agent available")` (a 400). Used by surfaces that commit state *before* the agent runs (a thread write, a scheduled task), so an unanswerable request fails while the caller is still listening, and by `AgentHandler.initialize`, which calls it before selecting so no session is created for a request that cannot be served. A caller that runs the agent in its own process passes `hosted=True`: `AgentHandler.initialize` (the execution point of every surface), `AgentThreadRequestHandler`, and `ScheduleManager.create` on the in-memory transport, where this process fires the occurrences. Only the agents hosted here count and the store is never read, so an agent a shared registry knows from another process is refused before a user message is recorded, a stream is opened or a task is armed for it. An unnamed request asks `registry.is_empty()`, never a listing. For an agent hosted elsewhere the check reads the registry's store, so an `async` caller over a shared registry offloads it (`ThreadRequestHandler` uses `asyncio.to_thread`). Unlike `select()`, which only warns and leaves the agent unselected, this raises. **The request's surface** (#603, iteration 17b): a chat request carries the agent surface it entered by (`BaseChatRequest.surface`: `rest`, `a2a`, `mcp`, `agui`, or `None`), and the check and `select(session_id, name, surface=)` serve it only the agents whose descriptor is on that surface (`descriptor.exposed_on`): a named agent kept off it raises the unknown agent's `AgentNotFoundError`, an unnamed request defaults to the first hosted agent that is on it, and `ValueError("No agent available")` when none is. A hosted agent is judged by the descriptor it carries (no store read). With no surface the descriptor's `surfaces` are not consulted, and an unnamed request in the registry-wide form still asks only `is_empty()`, whatever the surface: the default is the running process's to pick. So an agent kept off `rest` is not served over the REST API by a caller who knows its name, and the surfaces that are not one of the four (messaging, the CLI, a scheduled occurrence) are served as before. **The access gate** (#603, iteration 18): with an `authorization` block the check asks the gate last, for `principal`, with the descriptor it already resolved: an agent the principal may see and not use is a `PermissionError` (403), one it may not see is the unknown agent's `AgentNotFoundError`. A caller that passes no principal is asked about as the anonymous one (what `Runtime` would run it as), so a new caller that forgets it refuses instead of letting through: pass the request's principal. For a request naming no agent the gate is asked only in the `hosted` form, for the default agent (`_default_agent`, which `select` uses too): a default the principal may not see is `ValueError("No agent available")`, never a 404 naming an agent the request did not
- **`run(prompt) -> str`**: Wraps prompt in `AgentRequestText`, calls `runtime.run()`, returns text
- **`run_multi(requests, principal=None) -> AgentReply`**: For multi-modal requests; forwards `principal` to `runtime.run()` (see Runtime and Session's Identity publication)
- **`stream_multi(requests, principal=None) -> AsyncGenerator[StreamChunk, None]`**: Calls `runtime.stream()`, yielding `StreamChunk` objects for event-level streaming; forwards `principal` the same way
- Used directly by stateful clients that own agent/session lifecycle: the CLI. Chat surfaces go through `ChatService`, which sits on top of it. A2A and MCP no longer use it (#780): their executors enqueue through `RestHandler.request` and the agent runs on the pipeline's Agent Runner

### ChatService (`ak-py/src/agentkernel/core/chat_service.py`)

The chat request layer on top of `AgentService`, split into two sub-layers. `ChatService` has no
knowledge of conversation threads (that lives in `integration/thread/`).

- **Execution core**: transport-neutral, typed results, exceptions propagate:
  - `execute(req, requests=None) -> tuple[AgentReply, session_id]` (async) and `execute_sync(...)`; both pass `req.principal` (set by the surface's identity dependency, never honoured from a client body) to `AgentHandler.run_async`/`run_sync` as `principal=` (see Runtime and Session's Identity publication)
  - `execute_stream(req, requests=None) -> AsyncGenerator[StreamChunk, None]` (raw chunks, no framing) and `execute_stream_sync(...)`
  - **The sync streaming path is incremental** (#741): `AgentHandler.run_stream_sync` returns an *iterator*, not a
    list, built by `iterate_async_sync` (`core/util/async_bridge.py`) — it pumps the async generator one `__anext__`
    per item on the calling thread, holding one event loop for the whole run (reusing this thread's open loop, else
    owning one via `asyncio.Runner`). A coroutine hands the loop exactly one value, which is why the old
    `_collect()` wrapper could only ever deliver the whole run at once. Two behavioural consequences: a chunk
    reaches a sync consumer as the run produces it, and a mid-run exception arrives as an error chunk **after** the
    chunks already yielded — the same shape the async path always had. All four sync consumers
    (`pipeline/agent_runner.py`'s `StreamAgentRunner`, the serverless `akagentrunner.py`,
    `serverless/core/router/ws_lambda.py`) already iterate, so none needed changing. **The pump pins one
    `contextvars.copy_context()` across every step, and that is load-bearing, not tidiness**: each step is its own
    task and a task otherwise runs in a fresh copy, so `Runtime.stream`'s current-session/current-agent tokens
    would be reset from a context they never belonged to and every sync stream would end on a spurious
    `"Token ... was created in a different Context"` error chunk after the real terminal one. `run_async_sync`
    (the coroutine half) is untouched — still a fresh `asyncio.run` loop per call on a consumer thread
  - `requests=None`: `RequestBuilder` builds the list from the pydantic request (prompt **or** a `resume` block — since #606 `BaseChatRequest.prompt` is `str = ""`, so a decision can stand alone; `_add_resume` runs in **both** the sync and async builders, and the async one is what every REST, streaming and thread request uses).
    `requests` supplied: the caller-built list is used as-is (prompt optional, list must be non-empty): this
    is how messaging integrations pass platform-downloaded attachments and extra `AgentRequestAny` context.
    A supplied list that omits the request's `resume` block is rejected by `_validate` rather than run with the decision dropped (#884)
  - Each call selects the agent/session via `prepare_agent_handler(session_id, agent, surface=None, principal=None) -> AgentHandler`, which
    wraps `AgentService.ensure_agent_available(name, principal, hosted=True, surface=surface)` (raises `AgentNotFoundError` for a named
    agent this process does not host, one kept off the request's surface or one the access gate hides from the principal,
    `PermissionError` for one the principal sees and holds no level on, `ValueError` for a request naming none while
    none is hosted on it, *before* selecting or loading a session, so a request that could never be answered fails before
    any state commits) followed by `AgentService.select(session_id, agent, surface=surface)`. `execute`/`execute_stream` call it
    internally with `req.surface` and `req.principal`; surfaces that need the session object *between* load and run (AG-UI writes state and
    client context onto it before the runner starts) call `ChatService.prepare_agent_handler` directly
    instead, since `execute_stream` hides the handler, and pass the surface and the principal themselves (AG-UI passes `"agui"`
    and the caller, the queue runner's AG-UI branch and the realtime pool the queued body's)
  - **Who names the surface** (#603, iteration 17b): the entry point, on the line where it assigns `principal`. `rest`:
    the chat and multipart routes, the queue-mode chat routes (`RestHandler.enqueue_and_wait`, `RequestHandler.run_chat`),
    both thread handlers, the WebSocket gateway's chat frames, the REST Lambda router's `_parse_body`, the Lambda WebSocket
    frames and the ECS WebSocket API. `a2a` / `mcp` / `agui`: the A2A and MCP executors and the AG-UI handlers, whose routes
    already serve only their own agents. None: `IntegrationProducer`, the CLI, a scheduled occurrence's trigger body and the
    schedule tools. A new entry point that assigns a principal to a chat body assigns the surface beside it, or its requests
    are not governed by `surfaces`. `surface` is one of `ChatRunRequest.INTERNAL_FIELDS`, so a client that sends one is
    refused and the published schema leaves it out; it rides the queued body (`BaseRunRequest`) to the runner, where the
    check runs against the descriptor the runner holds, and `RequestBuilder` keeps it out of the agent's additional context
  - Two scheduling checks run at the top of each entry point, before validation and agent selection:
    `_maybe_schedule` defers a request carrying a `schedule` block (returning the 202 acknowledgement
    instead of running it) and `_record_trigger` records the occurrence of a scheduled trigger. Both reach
    `schedule/` through a lazy import inside the enabled-check (see the Scheduling section).
    `_record_trigger` also decides whether the occurrence may run (#603, iteration 19): it asks the
    run's own question first (`ensure_agent_available(req.agent, req.principal, hosted=True,
    surface=req.surface)`), records the occurrence with the reason when the named agent is refused
    (`PermissionError` or `AgentNotFoundError`, with or without an `authorization` block), and returns
    a `SkippedOccurrenceReply`, which each `execute*` returns as it returns an acknowledgement: the
    run never starts, `success_status` answers 403 for that reply type (a reply body, not an error
    body), and the streaming paths yield one error chunk and never raise, since the queue's streaming
    runner would have the refusal redelivered and recorded each time. A task naming no agent with
    none to default to is not a skip: the reason is recorded and the run raises its `ValueError` (400)
    as before
- **Presentation wrappers**: `process_chat_request`, `process_async_chat_request`,
  `process_stream_chat_async`, `process_stream_chat_sync`: thin shells over the core adding the HTTP shapes
  (`ResponseBuilder` JSON dicts / `HTTPException` per `rest_api_mode`, SSE frames). Used by the REST handler
  and every deployment adapter. The two non-streaming ones map the core's errors to a status: `ValueError`
  400, `PermissionError` 403, `AgentNotFoundError` 404, anything else 500. The streaming ones raise those
  eagerly, before the stream opens, and the route maps them the same way (the SSE branches of the REST and
  thread chat routes). **Map `AgentNotFoundError` by its own class, never `LookupError`**: these handlers
  catch around the whole run, and a `KeyError` or `IndexError` from a session store, a thread store or a hook
  is a `LookupError` too and has to stay a 500. A surface that calls `execute*` itself adds the same branch
- Companion classes in the same module: `RequestBuilder` (pydantic request → `AgentRequest` list, extra
  fields → `AgentRequestAny`), `AgentHandler` (AgentService lifecycle + sync/async bridging),
  `ResponseBuilder` (response dicts, SSE frames)

#### Chat execution layering: which layer does a surface call?

```mermaid
graph TD
    subgraph Entry["Entry surfaces"]
        REST["REST API handler +<br/>deployment adapters<br/>(Lambda, ECS, Azure)"]
        TH["Thread handlers<br/>(AgentThreadRequestHandler direct;<br/>ThreadRequestHandler via the queue)"]
        MSG["Messaging integrations<br/>(Slack, WhatsApp, Messenger,<br/>Instagram, Telegram, Teams, Gmail)<br/>via the pipeline queue"]
        CLI["CLI"]
        PROTO["A2A / MCP executors<br/>(RestHandler.request, #780)"]
    end

    subgraph CS["ChatService"]
        PRES["Presentation wrappers<br/>process_*: JSON, SSE, HTTPException"]
        CORE["Execution core<br/>execute / execute_stream:<br/>typed AgentReply, raw StreamChunks"]
    end

    REC["ThreadRecorder"]
    CTM["ConversationThreadManager<br/>+ ThreadStore"]
    AS["AgentService<br/>(agent selection, session)"]
    RT["Runtime<br/>pre-hooks, Runner,<br/>post-hooks, session store"]

    REST --> PRES --> CORE
    TH --> REC --> CTM
    TH --> CORE
    MSG -->|"InboundAdapter -> input queue<br/>-> AgentRunner"| PRES
    PROTO -->|"input queue (protocol tag)<br/>-> AgentRunner"| PRES
    CORE --> AS
    CLI --> AS
    AS --> RT
```

Rubric for new code:

- A new HTTP-shaped surface that returns JSON/SSE with the standard error shapes calls the presentation
  wrappers (`process_*`).
- A new channel or integration that owns its own transport, reply formatting, and error UX calls the core
  (`execute`/`execute_stream`), passing a prebuilt request list when it builds its own attachments.
- An interactive or stateful client that manages agent and session lifecycle itself (REPL-like) uses
  `AgentService`.
- A server-side protocol surface whose caller waits for one whole reply (A2A, MCP) enqueues through
  `pipeline.request_handler.RestHandler.request` with its own `protocol` value, so the agent runs on the
  Agent Runner like every other server surface; it never runs the agent in the IO process.
  MCP is served by FastMCP 4, which agrees MCP 2026-07-28 or 2025-11-25 per connection; conversation
  state follows the tools' `session_id` argument, never `Mcp-Session-Id`.
- Cross-cutting behavior that must apply to every run regardless of surface goes in a `Runtime` pre/post
  hook, not in a service layer.
- Entry surfaces never call `Runtime` directly.

#### ChatService vs AgentService: when to use which

The rubric above routes by surface type; the underlying distinction is **statefulness**:

- **`AgentService` is a stateful conversation object**: it holds one selected agent and one session
  across calls (`select()`/`new()`/`clear()`/`load()`), takes caller-prepared inputs (prompt string or
  `AgentRequest` list), returns typed replies/chunks, and lets exceptions propagate; the caller owns
  validation and error handling. Use it for clients that own a *running conversation* (the CLI's
  `!select`/`!new`/`!clear` is the canonical example).
- **`ChatService` is a stateless chat-request processor**: every call carries a `BaseChatRequest`
  envelope and resolves the agent/session fresh per request (via a new `AgentHandler`). It validates the
  envelope, builds the request list (or accepts a prebuilt one), and offers two output contracts: the
  execution core returns typed results with exceptions propagating; the presentation wrappers add HTTP
  shapes and the `ValueError` → 400 / `Exception` → 500 mapping. Use it for chat traffic where each
  request arrives self-contained with its `session_id`.
- **They are layers, not alternatives**: the ChatService core drives `AgentService` internally, so going
  through `ChatService` never bypasses `AgentService` semantics. Do not re-implement one in terms of
  `Runtime` to avoid the other.

### AKConfig (`ak-py/src/agentkernel/core/config.py`)

Pydantic-based configuration:

- **Auto-initialized** at import time via `AKConfig._set()`
- **Config sources** (priority order): environment variables (`AK_` prefix) → config file (YAML/JSON, default `config.yaml`) → defaults
- **Override path**: Set `AK_CONFIG_PATH_OVERRIDE` env var
- **Key sections**: `session`, `api`, `websocket_api`, `a2a`, `mcp`, `a2ui`, `slack`, `whatsapp`, `messenger`, `instagram`, `telegram`, `teams`, `gmail`, `multimodal`, `thread`, `schedule`, `okf`, `trace`, `guardrail`, `sandbox`, `secret`, `identity`, `authorization`, `registry`, `execution`, `logging`. Every messaging block carries an `outbound_adapter` dotted-path override (#524)
- **`execution` mode** (#641, one name per reply mode since #1045): `execution.mode` names both the invocation and the reply granularity — `rest` | `rest_streaming` | `rest_polling` | `websocket` | `websocket_streaming` | `realtime`; unset runs as `rest`. `execution.message_type` and `ReplyMessageType` are deleted: the pairs no transport can deliver (polling a stream, a realtime call that does not stream) have no name, so they cannot be configured. The `before` validator `_reject_removed_settings` fails every removed spelling with `AKConfigError` naming its replacement — each key of `REMOVED_MODES` (`stream`, `rest_sync`, `rest_async`, `async`) and the removed `message_type` key, which it sees because the model does not forbid extra keys and env vars arrive the same way (Pydantic re-raises a non-`ValueError` unchanged, so `AKConfig.get()` raises `AKConfigError` itself). Call sites read only three properties, never the mode value to mean WebSocket: `is_websocket` (either `websocket*` name); `is_delta` (either `*_streaming` name — realtime streams but has its own runner and delivery, so a voice turn never reaches `StreamAgentRunner`); `is_sse` (`rest_streaming`). Comparisons that mean one specific mode (`REST`/`REST_POLLING` routes, `REALTIME` runner selection) stay as they are. Rules that depend on the transport, store or host are startup checks in the entry point that owns them, not config validation
- **Optional (capability-gating) sections**: `thread`, `schedule`, `okf`, `identity`, `authorization` and `registry` are `Optional`: the presence of the block is the enabled-check, so they have no default value (`IdentityProviderFactory.get()` is `None` without an `identity` block, which every surface reads as "everyone is anonymous", and `AuthorizerFactory.get()` is `None` without an `authorization` block; see Identity and Access)

## Request/Reply Model (`ak-py/src/agentkernel/core/model.py`)

- **Request types**: `AgentRequestText`, `AgentRequestFile`, `AgentRequestImage`, `AgentRequestAny`, `AgentResumeRequestAny` (#606: a human's decisions travelling to the runner; a union member rather than a subclass of `AgentRequestAny`, whose handling is *skip* — exactly wrong for a decision that must reach the runner)
- **Chat request bodies** (#884): `BaseRunRequest` is both a client's chat body and the queue message format, so it carries three fields only internal producers set — `requests` (messaging integrations, thread recording), `scheduled_task_id` and `scheduled_time` (schedule providers). Every public chat route parses `ChatRunRequest` instead: its `before` validator rejects a non-null value for those keys (`INTERNAL_FIELDS`; `null` means "not set" and passes, since generated clients may send it) and its `json_schema_extra` drops them from the API docs. That covers the `run`/`run_chat`/`enqueue_and_wait` body annotations on `AgentRESTRequestHandler`, `RestHandler`, `RequestHandler` and both thread handlers (FastAPI answers 422), and `BaseRequest.from_payload`, whose callers are all client-facing (pipeline `/ws`, the Lambda REST and WebSocket routers, the ECS WebSocket API), and the Azure Functions handler (`deployment/azure/akfunction.py`, which answers 400). Runners and producers keep `BaseRunRequest`. The Lambda routers and the ECS WebSocket API still answer any body that fails to parse, these fields included, with their generic 500. A custom route parsing `BaseRunRequest` still accepts the fields
- **Reply types**: 
  - `AgentReplyText`, 
  - `AgentReplyImage`
  - `AgentPausedReplyAny` (#606): a **subclass of `AgentReplyAny`**, not a new union member, so the `AgentReply` union and every `isinstance` tuple over it are untouched. Carries `run_id`, `session_id`, `agent`, `interruptions: list[PausedInterruption]`; `content` is derived from those by a validator and never set independently. The opaque per-framework resume state is **never** on it — a reply crosses the queue transport and reaches clients
  - `AgentReplyAny`: `content: dict | list` + `media_type: str | None`: returned when the agent is configured for structured output (OpenAI `output_type`, LangGraph `response_format`, ADK `output_schema`, CrewAI module-level `output_pydantic`/`output_json`, Smolagents dict/Pydantic `final_answer`, Pydantic AI `output_type`, MAF `response_format`, Claude Agent SDK `output_format`); `str(reply)` returns the JSON-serialized content. Non-streaming only. `content` is a `JSONPayload` (`core/util/payload.py`), so it is normalised to plain JSON types on validation and a value with no JSON form — including `NaN` — raises at construction; `from_output` still returns `None` for a bare list, so no adapter's behaviour changed. `media_type` is unset by default and never set by an adapter: a post-hook applies it, and `ResponseBuilder.build_response` puts `content` in `result` as an object only when it is set. Without it every surface serialises exactly as it did before the field existed.
  - `StreamChunk`: `delta: str | None`, `event: StreamEvent | None`, `done: bool`, `error: str | None`, `session_id: str | None`: yielded by `Runtime.stream()` / `AgentService.stream_multi()` for streaming; `delta` is populated only for `TextDelta` events (back-compat for plain-text consumers), `event` carries the full `StreamEvent` (including tool calls and reasoning)
- Type aliases (`type` statements over `|` unions): `type AgentRequest = AgentRequestText | ...`, `type AgentReply = AgentReplyText | ...`

## Tools (`ak-py/src/agentkernel/core/tool.py`)

- **`ToolContext`**: Execution context available inside tool functions via `ToolContext.get()`. Provides access to `runtime`, `agent`, `session`, `requests`, and `principal` (the run's principal as `Runtime` published it, read through `session.get_principal()`: the authenticated caller with the agent as `actor`, or the anonymous principal when the surface authenticated nobody), and `credentials` (#603: the run's `CredentialBroker`; `await ToolContext.get().credentials.token_for(audience)`, `CredentialError` as the tool's result).
- **`ToolGate`** (#603, iteration 21): what a framework adapter asks before it offers or runs a tool. It decides nothing: with an `authorization` block `Runtime` publishes one `ToolFilter` per run, and the gate reads it. `current(session=None)` returns the run's filter (the session handed in, else the one of the current `ToolContext`; `None` when the run is not gated or no run is in progress), `deny_result(name, filter)` the reason string, and `refusal(name, session=None)` is the one question every hook asks: the reason, or `None` when the run is not gated or the tool is allowed. `refusal` never raises (a native hook has no place for an exception) and fails closed: a filter that cannot be read or asked refuses the tool with `tool gate failed: <type>`. An adapter adds its hook, or lets it act, only when `current()` returns a filter, which is what keeps the native call keyword-for-keyword unchanged without the block. The filter is over `Agent.get_tool_names()` and `allows(name)` is false for a name it never listed, so **what an adapter declares must be what its gate matches**: the name the model calls, and every tool the gate can see.
- **`ToolBuilder`**: Base class for framework-specific tool builders. Each framework implements `bind(funcs)` to wrap plain Python functions into framework-native tool objects. An adapter may accept more than `funcs`: OpenAI, Google ADK, Pydantic AI and MAF each take `**options` and forward them to the native wrapper (`function_tool`, `FunctionTool`, `Tool`, `tool()`), which is how a gated tool is declared without the native decorator — `needs_approval`, `require_confirmation` and `requires_approval` are each that framework's human-in-the-loop flag. Options apply to every function in the call, so tools wanting different ones are bound separately. LangGraph's `bind` takes `agent_name` instead; smolagents' native wrapper takes nothing but the function, so it has nothing to forward.
- Write plain Python functions → bind via the framework's ToolBuilder → tools work across frameworks
- **Gotcha: every `ToolBuilder.bind()` derives the bound tool's name from `func.__name__`, not from `SystemTool.name`.** A `SystemTool` whose `func` has a different `__name__` than `SystemTool.name` binds under the function's name, silently: the model schema advertises the mismatched name while any injected prompt text (and the tool's own `description`) may still reference the `SystemTool.name` spelling, so the model can't find the tool it was told to call. This bit `AnalyzeAttachmentsTool` for every multimodal deployment until `tools.py`'s `_analyze_attachments` was renamed to `analyze_attachments` (#657) — when adding a new `SystemTool`, keep `func.__name__` and `SystemTool.name` identical.

## Hooks (`ak-py/src/agentkernel/core/hooks.py`)

- **`PreHook`**: `on_run(session, agent, requests) -> list[AgentRequest] | AgentReply`: return modified requests to continue, or an `AgentReply` to halt execution
- **`PostHook`**: `on_run(session, requests, agent, agent_reply) -> AgentReply`: return modified or unmodified reply
- **`PostHook.on_stream_event(session, requests, agent, event) -> StreamEvent | list[StreamEvent] | None`**: Optional override called for **every** event a streamed run produces, boundaries and tool calls included (#670 — it replaced the text-only `on_stream_chunk`, which is deleted). Default passes the event through unchanged. A single returned event must keep the incoming `type` or `Runtime` raises `TypeError` naming the hook; a returned list may emit any types and ends the chain for that event. Raising `StreamHalt` (also `core/hooks.py`) ends the run. Open Agent Kernel accumulates nothing: a hook that needs a whole unit holds fragments by returning `None` and buffering in `session.get_volatile_cache()`, then releases `[rewritten, closing_event]` at the boundary
- **`PreHook.on_stream_input(session, agent, request: AgentRequestVoice) -> AgentRequestVoice | list | None`** (#927): optional, default passes the chunk on; called per caller audio chunk of a realtime call, with the `on_stream_event` return rules (`None` drops, a list ends the chain, any other single type raises `TypeError`; a list's `AgentRequestText` items are handled as typed text). `Runtime.run_pre_hooks` (the renamed `_prepare_requests`), `run_stream_input_hooks` and `run_stream_event_hooks` expose the hook loops publicly; none takes the session lock or clears the cache
- Use cases: RAG injection, input/output guardrails, logging, disclaimers, prompt modification, multimodal preprocessing, streaming token filtering/redaction

## Multimodal (`ak-py/src/agentkernel/core/multimodal/`)

Provides image and file attachment support via a pluggable storage and PreHook architecture. When enabled, attachments are automatically processed, described via a vision LLM, and stored outside the session to prevent memory bloat.

### Key Components

- **`MultimodalPreHook`** (`hooks.py`): System `PreHook` that intercepts `AgentRequestImage` / `AgentRequestFile` entries, calls a vision LLM (via LiteLLM) for a brief description, saves binary data to a storage backend, strips consumed attachments from the request list, and injects attachment metadata (IDs + descriptions) into the last `AgentRequestText`. Source-form classification lives in `AttachmentSource` (`core/multimodal/source.py`, spec #523 §8, extended to the thread path by #669) and is shared by **both** paths, so a form one handles and the other mishandles is structurally impossible: bare base64 and base64 `data:` URIs are described and stored; `http://`/`https://`/`s3://` references and non-base64 `data:` URIs are **not** fetched or stored (no network I/O/SSRF exposure in a system pre-hook) and are left on the request list so the adapter resolves them itself. Thread mode adds one thing on top of the same verdict: `ConversationThreadManager.store_attachments` gives every attachment a store record and an `attachment_id` so a thread's history is uniform — base64 as bytes, a remote reference as a `url` with no bytes and its request passed through unreplaced (a ref would be stripped before the agent runs)
- **`MultimodalPreHookFactory`** (`factory.py`): Returns `MultimodalPreHook` when `config.multimodal.enabled` is `True`, otherwise a `NoOpPreHook`
- **`AnalyzeAttachmentsTool`** (`tools.py`): A `SystemTool` auto-registered on all agents when multimodal is enabled. Lets the agent retrieve and analyze stored attachments (images and PDFs) on demand via the `analyze_attachments(attachment_ids, prompt)` function
- **`AttachmentStorageManager`** (`storage/storage_manager.py`): High-level API that delegates to the configured `AttachmentStore` backend. Generates UUIDs for attachment IDs and serializes `AttachmentData` dicts
- **`AttachmentStore`** (`storage/base.py`): Abstract base with `save()`, `get()`, `delete()` methods
- **`AttachmentData`** (`storage/base.py`): Dataclass: `id`, `type`, `data` (base64; empty when `url` is set), `name`, `mime_type`, `description`, `timestamp`, `url` (a remote reference recorded without its bytes — a reader wanting bytes checks `url` first rather than trusting `data`)

### Storage Backends

| Backend | Class | Module | Key traits |
|---------|-------|--------|------------|
| In-memory | `InMemoryAttachmentStore` | `storage/in_memory.py` | `ClassVar` dict, ephemeral, zero setup |
| Redis | `RedisAttachmentStore` | `storage/redis.py` | Persistent, TTL, shared `RedisDriver` (lazy connect, retry, ping/reconnect) |
| DynamoDB | `DynamoDBAttachmentStore` | `storage/dynamodb.py` | Serverless/AWS, TTL via `expiry_time`; `_put` refuses an item over `MAX_ITEM_BYTES` (400 KB) with a `ValueError` before writing |
| Session cache | `SessionNonVolatileCacheAttachmentStore` | `storage/session_cache.py` | Legacy, stores in `nv_cache` (not recommended) |

### Execution Flow

```
User sends {text + image/file}
  → MultimodalPreHook.on_run()
    → AttachmentSource.extract()                  # classify source form (shared with the thread path)
    → is_base64 (bare base64 or data:<mime>;base64,<payload>):
        → _describe_attachment_briefly()          # Vision LLM via LiteLLM
        → AttachmentStorageManager.save_attachment()  # store binary
        → Strip AgentRequestImage/AgentRequestFile from requests
    → not is_base64 (http(s):// / s3:// / non-base64 data: URI):
        → Leave the request on the list undescribed; adapter resolves it
    → Inject "[Attached Images/Files:]\n- <id>: <description>" into last AgentRequestText
  → Agent sees text with attachment metadata (+ any undescribed remote/data URIs)
  → Agent calls analyze_attachments(ids, prompt) when detailed analysis is needed
    → AttachmentStorageManager.get_attachment_data()
    → LiteLLM vision call with binary + user prompt
    → Returns analysis text (clean for conversation history)
```

### Configuration (`_MultimodalConfig` in `config.py`)

```yaml
multimodal:
  enabled: true
  storage_type: in_memory        # in_memory | redis | dynamodb | session_cache
  max_attachments: 20
  description_max_length: 200
  description_model: gpt-6-luna  # LiteLLM model for brief descriptions (PreHook)
  analysis_model: gpt-6-luna     # LiteLLM model for detailed analysis (tool)
  redis:
    url: "redis://localhost:6379"
    ttl: 604800
    prefix: "ak:attachments:"
  dynamodb:
    table_name: "ak-attachments"
    ttl: 604800
```

## Conversation Threads (`ak-py/src/agentkernel/integration/thread/`)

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
  the inherited `_reject_unroutable` (a websocket mode —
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

## AG-UI Integration (`ak-py/src/agentkernel/integration/agui/`)

The [AG-UI protocol](https://github.com/ag-ui-protocol/ag-ui) surface for streaming an agent run to a
compliant frontend (public alias `agentkernel.agui`, requires the `agui` extra —
`ag-ui-protocol>=0.1.16`). Packaged as an **integration** the same way conversation threads are:
**mounting a handler is what enables it** — `AGUIRequestHandler` (direct) or
`AGUIPipelineRequestHandler` (queue), one per execution topology, the pair conversation threads
already has — the `agui` config block only parameterizes it, and `core/`/`api/` contain no AG-UI code. It exists because OAK's runner streaming contract was widened
from plain text deltas to typed `StreamEvent`s (`core/event.py`, carried on `StreamChunk.event`,
`core/model.py:187`) specifically so tool-call, step and reasoning information the framework adapters
already receive survives to a frontend instead of being discarded at the text-only boundary.

- **`AGUIRequestHandler`** (`handler.py`): extends `AuthorisedRESTRequestHandler`. Refuses to
  construct without an `identity` block (the `AuthorisedRESTRequestHandler` rule: AG-UI runs agents on a caller's behalf and has
  no anonymous mode, so a request nothing authenticated is a 401) or without the `ag_ui.core` import (raises `ValueError` naming the `agui` extra).
  Routes: `GET {agui.prefix}/agents` (names only — never `get_description()`, which would leak a
  system prompt), `POST {agui.prefix}/{agent_name}`, and `POST {agui.prefix}` when
  `agui.default_agent` is set. `serves_hosted_agents_only` (a class attribute, `True` here) says the
  handler lists, resolves and accepts as default only the agents its own process hosts, since it
  runs them in process; the queue-mode handler clears it and serves everything the registry knows.
  `_resolve_agent` returns the agent's `AgentDescriptor`, read once through `_descriptor`: the
  hosted agent's own, else (queue-mode only) the registry's record, a store read, which is why
  `_resolve_run_inputs` runs it through `asyncio.to_thread`. It 404s indistinguishably for an
  unknown, unserved or unexposed agent name and 400s when the descriptor's `supports_streaming` is
  `False`. `_run` does everything that can
  still become an HTTP status (auth, agent resolution, body parse, `AGUIRunInput.to_requests`) before
  the session is written, then hands off to `_events`, an `AsyncGenerator` that always yields
  `RunStartedEvent` first and **one of three terminal shapes** last — every failure
  after the stream starts is reported as `RunErrorEvent` since the HTTP status is already sent
- **`AGUIPipelineRequestHandler`** (`queue_handler.py`, #710): the queue-mode counterpart, mounted as
  `IOHandler.run(handlers=[AGUIPipelineRequestHandler(...)])` — AG-UI owns `agui.prefix`, so unlike
  `ThreadRequestHandler` it joins the pipeline's routes rather than replacing one, and `IOHandler`
  needs no change. It subclasses the direct handler and shares its edge half verbatim
  (`_resolve_run_inputs`: authorise, resolve agent, parse, `to_requests`), then offloads attachments
  (`AttachmentStorageManager.offload` — bytes must not ride the queue), enqueues with the `agui`
  marker and `group_id = thread_id`, and drains `store.stream(request_id)` back onto the socket it
  never let go of. `requires_pipeline = True`. **It creates no session**: the client's `state`,
  `forwardedProps` and `context` travel in a typed `AGUIRunEnvelope` on the body, because
  `forwardedProps`/`context` are volatile and no session store persists them, and a cached session
  store would hand the edge back its own copy anyway. The runner applies the envelope, owns the
  before/after state comparison, and emits the snapshot as one extra chunk *before* the terminal one
  (`stream()` returns at the first `done`). `__init__` raises `AKConfigError` on four counts: when the
  response store cannot stream chunks, when it is process-local on a broker transport, when
  `session.type` is the literal `in_memory` there, and when `multimodal.enabled` is set with an
  attachment store that is not shared there (the reference the edge enqueues would be unresolvable in
  the runner).
- **A pause is the third terminal shape** (#606): `RunFinishedEvent(outcome=RunFinishedInterruptOutcome(interrupts=[...]))`,
  with any `StateSnapshot` emitted **before** it so a client resuming from the snapshot has it in
  hand. It is an *outcome* of the run, not an event during it — so `to_agui` still returns `None`
  for `RunPaused` and nothing is dropped. **Both handlers carry it**, and a queue-mode handler that
  only mapped events would finish the run silently: `_events` holds the pause back from the live
  stream, `_events_from_store` from the chunk the runner wrote, and both end on the shared
  `_interrupt_outcome`. `PausedInterruption.kind` passes through as `Interrupt.reason`
  **untranslated**, because `reason` is a free-form `str`; what the protocol has no field for
  (`tool_name`, `arguments`, the question payload) rides in `Interrupt.metadata` rather than being
  forced into `response_schema`, which means a JSON Schema
- **`AGUIMapper.to_agui`** (`mapping.py`): translates one OAK `StreamEvent` to its AG-UI event
  (`message_start`/`text_delta`/`message_end` → `TextMessage*`, `tool_call_*` → `ToolCall*`,
  `step_start`/`step_end` → `Step*`, `reasoning_*` → `ReasoningMessage*`); returns `None` for event
  types AG-UI has no equivalent for, so unmapped OAK event types are silently dropped rather than
  breaking the stream
- **Resuming over AG-UI** (#606): `RunAgentInput.resume` is a list of `ResumeEntry`
  (`interrupt_id`, `status`, `payload`) with **no run id** — the run is resolved from the interruption
  ids, which is why `AgentResumeRequestAny.run_id` is optional and why those ids must be unique across
  a session's records. The **agent comes from the route** (`POST {prefix}/{agent_name}`), not the body.
  Two protocol limits are accepted rather than papered over: `status` carries two values where OAK
  carries three (so approve/deny is a boolean `payload`, and a bare boolean is consumed as the verdict
  rather than forwarded as an answer), and there is **no field for a refusal's wording or for a prompt
  sent beside a decision** — on a resume the replayed `messages` are history and no prompt is derived
  from them. Where the protocol cannot express something, OAK does not invent a private encoding; the
  REST surface carries both
- **`AGUIRunInput`** (`run_input.py`): parses the `RunAgentInput` request body, maps its messages to
  `AgentRequest`s (`threadId` is OAK's `session_id`; only the final `user` message is read since history
  is rebuilt from the session store), rejects audio/video content with 400 (no OAK request type covers
  them), and writes `state`/`forwardedProps`/`context` onto the session
- **`AGUIState`** (`state.py`): reads/snapshots/diffs the AG-UI shared state stored under a reserved
  session key in the **non-volatile** cache (survives beyond one run, unlike `forwardedProps`/`context`
  which live in the volatile cache); a `StateSnapshotEvent` is emitted only when the state actually
  changed during the run
- **System tools** (`core/tool.py`, `SystemToolFactory`): `get_agui_state`/`update_agui_state` (gated by
  `agui.state.enabled`) and the read-only `get_forwarded_props`/`get_agui_context` (gated by
  `agui.client_context.enabled`) are attached per-agent via the same `agents` allow-list pattern as
  other system tools (`_agent_allowed`). When a request carries a field but its gating block is
  disabled for that agent, `AGUIRequestHandler._warn_if_unreadable` logs a warning naming the config
  key to set — the value is still stored on the session, just unreachable by any tool

### Configuration (`_AGUIConfig` in `config.py`)

```yaml
agui:
  prefix: "/agui"
  default_agent: "planner"   # must be registered and exposed on agui when the handler is built
  state:
    enabled: true
    agents: ["planner"]      # omitted = every agent
  client_context:
    enabled: true
    agents: ["planner"]      # omitted = every agent
```

All built-in runners declare `supports_streaming = True`; an adapter that has no native streaming
surface overrides it to `False` and raises `NotImplementedError` from `stream()`, so its agents 400
rather than appearing at `GET /agui/agents`. See
`examples/api/agui` for a full demo (OpenAI Agents SDK agent + React/Vite frontend against
`@ag-ui/core`).

## Messaging Integrations (`ak-py/src/agentkernel/integration/adapter/` + `integration/<platform>/`)

Seven platforms — Slack, WhatsApp, Messenger, Instagram, Telegram, Teams, Gmail — behind one seam
(#524). **A platform integration is two pure translation functions with a queue between them**: the
agent never runs inside a webhook turn, so a slow LLM call can no longer become a platform delivery
timeout and a redelivered event.

```
Platform --webhook--> WebhookRESTRequestHandler --> InboundAdapter.verify/parse --> IntegrationProducer
Platform --poll-----> PollerRunner ---------------> (same adapter surface) ------> input queue
                                                                                       |
                                    AgentRunner (platform-agnostic, ChatService) <------+
                                                     |
                    output queue --> ResponseHandler --dispatch on `integration`--> OutboundAdapter.deliver
                                                                       (paused run --> OutboundAdapter.deliver_paused)
```

- **`InboundAdapter`** (`adapter/base.py`): `name`, `source`, `webhook_path`, optional
  `challenge_path`; `verify(raw)` (concrete no-op by default — Slack and Teams verify inside their
  SDK's dispatch), `parse(raw) -> InboundParseResult`, `challenge(raw)`, `success_response()`.
  `InboundParseResult` carries a **list** of `InboundRequest` (one Meta delivery can hold several
  messages; an empty list means "legitimately ignored", never an exception) plus the SDK-owned HTTP
  response when the platform produced one (Bolt's `handle`, the Bot Framework's invoke response).
  An adapter never imports ChatService/AgentService/Runtime.
- **`InboundRequest`**: `session_id` (the platform's conversation key, and the queue `group_id`),
  `request_id` (the platform's own message id, and the `dedup_id` — this is what makes a webhook
  retry safe), the prebuilt `requests` list, a flat string-valued `reply_context`, and the sender's
  identity (#603): `user_id` (the platform's sender id, which becomes `Principal.subject`), `namespace`
  (the scope that id is unique within: a Slack team id, a Teams tenant id, a WhatsApp
  `phone_number_id`, a Meta page id, a Telegram bot id, the Gmail inbox address; it becomes
  `Principal.namespace`, so the same sender id under two scopes is two principals) and `claims`
  (platform facts about the sender, such as Gmail's `Authentication-Results`). Gmail's `user_id` is
  the bare lowercased address parsed from `From` (`Alice <A@X.com>` is `a@x.com`), while the reply
  still goes to the header as written.
- **`OutboundAdapter`**: `deliver(reply, reply_context)`, `deliver_error(message, reply_context)`,
  `deliver_paused(reply, reply_context)`, `acknowledge(reply_context) -> dict` (edge-side
  typing/read/"thinking" feedback, whose return value is merged into the reply context), and the
  shared `split_reply` chunker and `format_pause` renderer driven by
  `MESSAGE_LIMIT`/`MAX_CHUNKS` and `DECISIONS`/`DECIDABLE_KINDS`/`DENY_COLLECTS_REASON`. `deliver_paused` is
  concrete, not abstract: the default renders `format_pause(reply)` through `deliver`, and
  overriding it is how Slack and Telegram declare they can draw a pause with real controls
  (#609). Both overrides put each question's controls **against that question** rather than
  gathering the rows under the whole text, by the only means their platform allows: Slack emits a
  section plus an actions block per interruption, Telegram sends one message per interruption
  (its keyboard is attached to a message and always renders at its foot). `_pause_template(reply)`
  hands back the chosen wording's two halves so either can place the opening and closing lines
  itself, and `_decidable(interruption)` is the shared rule that an `input_required` question gets
  no controls. Instances are factory-cached and shared across consumer threads, and
  each call runs on its own event loop: no per-message state on `self`, loop-bound clients per call.
- **`IntegrationAdapterFactory`** resolves only the **outbound** half, by the `integration`
  attribute: a built-in short name (overridable per platform via `<platform>.outbound_adapter`), or
  a dotted path. The inbound half is constructed by the application, so bring-your-own inbound is
  just passing a different instance.
- **`IntegrationProducer`** stamps `ATTR_INTEGRATION` and the `reply_`-prefixed context (8 KB
  serialized budget, `ValueError` naming the adapter) and delegates to `pipeline.RequestProducer`.
  It deliberately does **not** stamp `USER_ID`: that attribute is the WebSocket-entered marker.
  It does build the run's principal (`_principal`, #603): `provider` `messaging:<adapter name>`
  (`realtime:<name>` for a `Source.REALTIME` adapter), `subject` the sender id, `namespace` and
  `claims` from the `InboundRequest`; a delivery naming no sender runs anonymous. The runner stays
  platform-agnostic and reads it like any other principal.
- **Attachments never ride the queue.** Each adapter downloads at the edge (where the platform token
  is) and calls `AttachmentStorageManager.offload` (`core/multimodal/storage/storage_manager.py`),
  which stores the bytes and substitutes `AgentRequestAttachmentRef`. Consequence: an
  attachment-bearing message requires `multimodal.enabled: true` and rejects
  `storage_type: session_cache`; a message with no attachments is never rejected. Shared with the
  thread path, which supplies its own two error messages.
- **Hosting**: `WebhookRESTRequestHandler(adapter)` mounts the adapter's routes and sets
  `requires_pipeline = True`; its read-only `adapter` property exposes the hosted adapter. When the
  adapter's `missing_verification_settings()` is non-empty (say `whatsapp.app_secret` unset), it
  logs a WARNING at construction and enqueues every delivery with `user_id` cleared, so it runs as
  the anonymous principal: a sender id the poster chose never becomes a `messaging:` principal the
  schedule tools or the sandbox act as. On AWS
  Lambda the same handler is served by `deployment/aws/serverless/core/webhook_host.py::LambdaWebhookHost`
  (#760): the application builds `LambdaWebhookHost(handler)` at module scope and registers its
  `(event, context)` endpoints with `Lambda.register` on the existing `RESTLambdaRouter` — `handle` on
  `POST webhook_path`, `challenge` on `GET challenge_path`. The host drives the handler on one event
  loop per execution environment, while `core/event_translator.py::LambdaEventTranslator` turns the
  API Gateway v1 event into a real Starlette `Request` and the result or `HTTPException` back into the
  proxy response FastAPI would send. Both modules import FastAPI, so `agentkernel.aws` exports
  `LambdaWebhookHost` lazily and `Lambda` never imports them. The host's constructor runs
  `LambdaWebhookGuard`, which fails the cold start on a non-webhook handler, a non-REST mode, a streaming mode (platform adapters deliver whole messages), a non-`sqs`
  transport, missing `API_BASE_PATH`/`API_VERSION`/`AGENT_ENDPOINT`, or an adapter whose
  `missing_verification_settings()` is non-empty (default `[]`; WhatsApp, Messenger, Instagram and
  Telegram override it — Slack and Teams refuse to construct without their secrets). The built-in
  paths have one definition, `adapter/routes.py::BUILTIN_WEBHOOK_ROUTES` (`WebhookRoute`), read by the
  six adapters and by `adapter/route_matcher.py::WebhookRouteMatcher`, the fastapi-free
  `APIGatewayAuthorizer(bypass=...)` callable that lets those routes past the Lambda authorizer by
  method and path only (never headers; authorizer TTL must be 0); `PollerRunner(adapter)` hosts a `PollingInboundAdapter` in its own
  process at one replica (its `mark_handled` state is per process), waiting on
  `ThreadRunner.shutdown_event` between iterations so a long interval still drains promptly.
- **Testing**: `adapter/testing.py::IntegrationAdapterContract` is the reusable conformance suite
  (the `QueueTransportContract` pattern), subclassed once per built-in in
  `tests/test_integration_adapter_contract.py`; `tests/test_integration_roundtrip.py` drives a
  platform event through the whole `in_memory` topology to a recording outbound adapter.

## Realtime Voice (`realtime/`, `integration/livekit/`)

`execution.mode: realtime` runs a native live session per OAK session (OpenAI `RealtimeSession` or ADK `Runner.run_live()`); OAK carries audio and text between it and an edge, and runs no tools (the SDK does). Specs: `docs/specs/810-native-realtime-agents/`. The pool sets `ToolContext`, `Session.current()` and `Agent.current()` once in `RealtimeConnection.connect()` before the native session starts, so the SDK's own tool tasks inherit them (the session lock is not held); OAK system tools attach as in every other mode (an ADK `Workflow` root holds no tools, so `GoogleADKAgent._attach_workflow_system_tools` attaches them to its speaking nodes, each looked up by its own name for the `agents` allow-lists). OAK hooks run on a call as in a delta mode (#927, specs `docs/specs/927-realtime-hooks/`): typed text through `PreHook.on_run`, each caller audio chunk through the optional `PreHook.on_stream_input`, every output event through `PostHook.on_stream_event`. `RealtimeConnection` calls `Runtime.run_pre_hooks` / `run_stream_input_hooks` / `run_stream_event_hooks` (the one owner of hook order, shared with `run()`/`stream()`), sets `Session.current()` and `Agent.current()` around each hook call and the connect (`_hook_context`, no session lock), sends a `MessageEnd` before every `done`, and stores a copy of the session after each finished turn (`_save_turn`: copied on the pool loop, written by `_write_session` on a worker thread in turn order, because the pool loop is shared) and at close stores the live session once more (a normal end stores, a failed call stores nothing more, so a call loses at most the turn in progress) and then ends the run (unpublishes the principal, clears the volatile cache); a `StreamHalt` or a raising post-hook ends the call through `_fail`. With `trace.enabled` each `Module` picks the tracer's traced realtime runner (`BaseTrace.openai_realtime()` / `adk_realtime()`, optional, `TracedRealtimeRunner` in `trace/base.py`): one span per call opened around `connect` and ended in `disconnect`, tagged with the session id; ADK's native spans nest under it, while the OpenAI SDK's realtime session creates no spans. The input guardrail checks typed text only (a startup warning says so) and the output guardrail runs on no streamed reply. A realtime session does not carry `framework_context` (native tools get no context object; they reach the OAK session through `ToolContext`). A schedule created in a call acts as the caller, but an occurrence is not run or recorded by a realtime deployment (documented limit). Besides the native adapters the change adds framework-neutral edge support for realtime calls: caller transcript, immediate session end, an opening prompt and a reconnect back-off.

- **`RealtimeRunner`** (`realtime/base.py`): the adapter contract. Abstract `connect(session, agent, callback)`, `append_audio`, `send_text`, `disconnect`, plus `initial_speaker`/`team` (`initial_speaker` returns `None` when the root does not speak, an ADK `Workflow`: the adapter then reports the first speaking node in its own `agent_changed` event). Both ADK paths build their `App`/`Runner` through `GoogleADKRunner._native_runner`. The callback event names are a closed list, `RealtimeRunner.Event` (a `StrEnum`: `audio_delta`, `transcript_delta`, `input_transcript`, `agent_changed`, `interrupt`, `speech_started`, `done`, `error`; the framework adapters pass members, a custom runner may pass the same strings); the pool fails the connection on any other. `input_transcript` is one finished, non-empty caller utterance (C1): ADK maps a finished `input_transcription` on a `user`-authored event, OpenAI maps `input_audio_transcription_completed` (needs `input_audio_transcription` in the model settings; no OAK default).
- **`RealtimeConnection` / `RealtimeConnectionPool`** (`realtime/connection.py` and `realtime/pool.py`): one connection per session id, on one shared asyncio loop thread. Output (audio, `transcript_delta`, `done`, `agent_changed`, `input_transcript`) rides one paced `_output_queue` so control events cannot overtake the audio they belong to; a barge-in drops audio and transcript deltas but keeps control events and `input_transcript`. `dispatch()` is the one path both realtime runners (pipeline and ECS) take; it hands each input's principal to `RealtimeConnection.publish_principal`, which publishes it on the session through `Runtime._publish` on the connection's loop, ahead of that input (only a changed principal is republished, since every audio chunk is an input; `close()` unpublishes), so a native tool reads the caller through `ToolContext.principal` with the agent as actor (#603). The numbers are class constants on the pool (`IDLE_TIMEOUT_SECONDS`, `FAILURE_RECORD_TTL_SECONDS`, `SWEEP_INTERVAL_SECONDS`, `RECONNECT_BASE_SECONDS`/`RECONNECT_MAX_SECONDS`, `CONNECT_TIMEOUT_SECONDS`, ...), and the pool builds the transport and playback lead once and passes them to each connection. A connection has one lifecycle state (`CONNECTING`/`OPEN`/`CLOSING`/`CLOSED`): `mark_closed()` moves it to `CLOSING` (dead to the pool, native session still open), `close()` claims it (`CLOSED`) and logs `[REALTIME CALL END]`; `closed` is a read-only property. `end_session()` (C4) closes a connection at once on an input message carrying `ATTR_REALTIME_END`; it does not block the session id, so later input opens a new connection. `_failures` (C6) backs off reconnects per session after a failed native session (1, 2, 4... s, at most 30 s); `RealtimeConnection.produced_output` restarts the count. A failed connect sends the edge one terminal error chunk (`RealtimeConnection.fail_to_connect`), because the back-off drops the redelivered input before it can reach `on_permanent_failure`.
- **`StatefulEdgeAdapter`** (`integration/adapter/base.py`): a long-lived edge, one per connection. `_enqueue_end()` builds the empty end-of-session control request (`InboundRequest.end_session=True`, which `IntegrationProducer` stamps as `ATTR_REALTIME_END`; no edge imports `pipeline.envelope`).
- **`_EdgeRunner` and `StatefulEdgeRegistry`** (`integration/adapter/lifecycle.py`, `registry.py`): `_EdgeRunner` is the private per-edge half of `EdgeLifecycleRESTRequestHandler`, in the same module (there is no `gateway.py` and `IOHandler.run` has no `gateways=` parameter): `start()` registers the edge and runs it on the calling thread until it ends or `stop()` is called from any thread (it wakes the edge's loop at once through `call_soon_threadsafe`; nothing polls); a stop before start returns without calling the adapter's `start()`. The registry's `unregister(session_id, adapter=None)` removes only that adapter when given one, so a stopped edge cannot remove a newer one for the same session id.
- **`LiveKitEdgeAdapter`** (`integration/livekit/adapter.py`): one participant per agent, the speaking one unmuted and marked `ak.active`. `deliver_chunk` publishes the turn-end `lk-chat` message and ignores `input_transcript` (a subclass can show it), and sends the end-of-session control once in `_release()` behind the staged frames (skipped when staged input is still unsent after `SESSION_END_TIMEOUT_SECONDS`, and bounded by the same time). Every staged request carries the participant it came from (`_stage_request(request, participant_identity)`), which `IntegrationProducer` turns into a `realtime:livekit` principal scoped by the API key id (#603). A participant joining the room opens the conversation (`_on_participant_connected`); a caller already in the room when the edge joins is greeted from `start()`, since LiveKit raises `participant_connected` only for later joins. `_greeted` keeps that join/snapshot race from greeting twice and is cleared on disconnect so a rejoin is greeted again. `_show_team` binds the first participant to the starting agent only, so an agent a later `agent_changed` roster names first joins as its own participant. `opening_prompt(identity)` (C5) replaces the fixed hello; `None` sends nothing. On LiveKit's `participant_disconnected`, when no caller is left, the edge stops itself (sending the end-of-session control) rather than waiting for `room_finished`, which with several IOHandler replicas may reach a process that never hosted the room.
- **`EdgeLifecycleRESTRequestHandler` + `EdgeLifecycleAdapter`** (`integration/adapter/lifecycle.py`, `base.py`): stateful edges started and ended at runtime, split like a messaging integration. `EdgeLifecycleAdapter` is translation only, the per-process counterpart of the per-connection `StatefulEdgeAdapter` (two classes per platform, as messaging has Inbound/Outbound): abstract `parse(raw) -> EdgeLifecycleEvent | None` (`session_id`, `start: bool`; it verifies too, raising `HTTPException`), abstract `create_edge(session_id)`, hook `should_start(session_id)`. No `verify`/`success_response`: nothing needs them. `EdgeLifecycleRESTRequestHandler` is the generic host, the sibling of `WebhookRESTRequestHandler`, one module like `webhook.py` and `poller.py`: a `RESTRequestHandler` (`requires_pipeline`) mounted with `IOHandler.run(handlers=[EdgeLifecycleRESTRequestHandler(adapter)])`, one `_EdgeRunner` per session on a thread of its own (a repeated start is ignored, unless the edge is `ending` (`StatefulEdgeAdapter.ending`, LiveKit: its stop event is set): then a new edge starts once it has ended), `stop()` on END. At shutdown it starts no new edge; one watcher thread per handler blocks on `ThreadRunner.shutdown_event` (as the sandbox queue worker does) and calls `stop()` on every live edge, and the process does not wait for them. Not C3: C3 (an app-code API to start an edge in the background and wait for it) was dropped; C7 is driven by the platform's own lifecycle webhooks, like messaging. `LiveKitLifecycleAdapter` (`integration/livekit/adapter.py`) maps LiveKit's signed `room_started`/`room_finished` webhooks, verified with the SDK's `WebhookReceiver` over the existing `livekit.api_key`/`api_secret` (no new config; `HTTPException` imported lazily so the `livekit` extra needs no FastAPI), and builds `LiveKitEdgeAdapter(session_id=room, ...)` with the same keys; the answering agent is `livekit.agent`, as `slack.agent` is for Slack. This is the only way LiveKit is hosted: every example mounts it. Tests: `tests/test_integration_edge_lifecycle.py` (fake platform, plus the runner's own tests), `tests/test_livekit_lifecycle_adapter.py` (real signed webhooks, the real pieces composed).
- **No new `AKConfig` fields**: the new numbers are class constants (`LiveKitEdgeAdapter.SESSION_END_TIMEOUT_SECONDS`).
- **Tests**: a runner's rules are checked by `RealtimeRunnerContract` (`realtime/testing.py`); `tests/test_realtime_pool.py`, `test_adk_realtime.py`, `test_openai_realtime.py`, `test_livekit_edge_adapter.py` (its `_edge()` helper builds an edge without the constructor, so a new instance attribute must be set there), `test_realtime_edge_path.py` (caller line, handoff, reply and end-of-session through the real pool and edge). `test_openai_realtime.py`'s `ScriptedModel` emits events from a listener task created while connecting, as the real websocket transport does: that is the task whose context the SDK's tool tasks inherit.

## Scheduling (`ak-py/src/agentkernel/schedule/`)

Deferred and recurring chat execution: a chat request carrying a `schedule` block is not run — it is
registered as a scheduled task and acknowledged with **HTTP 202**. When an occurrence is due, the
configured provider delivers a plain chat request into the **input queue**, where the normal execution
path picks it up. A `schedule` block in `config.yaml` enables the capability; its absence disables it
(`ScheduleManager.get()` returning `None` is the enabled-check, the thread pattern).

Coupling rules: `core/` reaches `schedule/` only lazily, inside enabled-checks (the sandbox precedent);
`schedule/manager.py`, `model.py`, `provider/` and `store/` import only `core` and `pipeline`; nothing in
`core/` imports the FastAPI-dependent handler.

### Key Components

- **`ScheduleSpec`** (`core/model.py`, not `schedule/`): the chat-envelope block (`at` | `cron`, `timezone`, `session_mode`). It lives in core beside `BaseChatRequest` so core never imports the capability; structural validation only (exactly one of at/cron) — cron syntax, timezone and "at is in the future" are semantic checks the manager runs
- **`ResumeSpec`** (`core/model.py`, #606): the sibling block, `BaseChatRequest.resume`, carrying `run_id: str | None` and `decisions: list[ResumeDecision]`. `run_id` is optional because AG-UI has no field for one; the run is then resolved from the decisions' interruption ids. **`schedule` + `resume` is rejected** (`ChatService._reject_ambiguous`, the first statement of all four entry points — a guard inside `_validate` would never fire, because `_maybe_schedule` has already returned its 202)
- **Interception point** (`ChatService._maybe_schedule`): all four execution-core entry points check `req.schedule` **before** validation and agent selection, and return an `AgentReplyAny` acknowledgement (`{"status": "SCHEDULED", "scheduled_task_id", "session_id"}`) instead of running. Streaming surfaces yield that acknowledgement as a single terminal `StreamChunk` (not an error chunk). `_record_trigger` (same class, also at the top) records the occurrence of a request that carries `scheduled_task_id`, then lets it run normally; it never raises into the run. It forwards `req.principal`, and `ScheduleManager.record_trigger(task_id, principal, ...)` records nothing unless that principal owns the task (an anonymous run is a mismatch): the public chat routes reject the metadata (`ChatRunRequest`, #884), but a custom route parsing `BaseRunRequest` still accepts it, so a caller there can name any task id, and a forged one would otherwise complete someone else's one-time task. The 202 travels through `ChatService._success_status` and, in `rest_api_mode`, a `JSONResponse`; `AgentThreadRequestHandler` checks `req.schedule` before `ThreadRecorder.pre_run`, so a deferred request creates no thread and records no messages
- **`ScheduleManager`** (`manager.py`): process-wide singleton (`ScheduleManager.get()`, `RLock`-guarded, `reset()` for tests) owning semantic validation, ownership (`PermissionError`), the store-then-provider write order with rollback, the frozen trigger body, and occurrence recording. At construction it fails fast (`AKConfigError`) three times: `_validate_transport_compatibility` when the provider cannot deliver to the transport `QueueTransportFactory.resolve_type()` reports, `_validate_local_provider_topology` when `provider.type` is `local` and either that transport or `store.type` is not `in_memory` — the local heap and the in-memory store are reachable only from their own process's threads, so on a broker transport the management routes (IOHandler process) would amend timers the agent-runner process actually owns — and `_validate_store_topology` when `store.type` is `in_memory` on a broker transport, which splits the records themselves across the runner and IOHandler processes even under a durable provider that manages fine. Three methods, not one, because each constrains a different thing: `local` + `sqs` fires correctly and is only unmanageable, and `eventbridge` + `in_memory` manages correctly but only within one process. `update` is PUT semantics down to the manager: the occurrence rule is replaced **as a unit**, so an amendment naming any of at/cron/timezone/session_mode rebuilds the whole spec from what it carries (omitted fields fall back to their defaults, never to the stored values), while an amendment naming none of them leaves the rule untouched. That last branch is reachable only by code calling the manager directly: `ScheduleAmendment` defaults `timezone` and `session_mode` and the PUT route passes `model_dump()` (not `exclude_unset=True`), and `update_schedule` builds all six keys unconditionally, so both of those surfaces always carry occurrence fields and a body naming neither `at` nor `cron` is a `ValueError` -> 400. Prompt-only and pause/resume amendments over the route must resend the occurrence rule, which is what PUT semantics mean here — do not describe the untouched-rule branch as the routes' contract. `create` covers all three creation paths (chat block, `create_schedule` tool, BYO caller), so its validation is where a bad task is stopped: owner, prompt and session present, occurrence rule resolvable, and — via `AgentService.ensure_agent_available` — a **named** agent that is actually registered and, when the creating request carries a surface, served on it (`create(..., surface=)`, filled by `create_from_request` from `req.surface`: a REST request cannot schedule an agent kept off `rest`; a schedule tool passes none). The task does not keep the surface, since an occurrence enters by none. An unnamed agent is deliberately *not* prechecked: the default is resolved by whichever process fires the occurrence, which need not be this one
- **`ScheduledTask` / `ScheduledTaskPage` / `ScheduleStatus`** (`model.py`): the stored record (all JSON primitives, ISO-8601 UTC timestamp strings) and cursor-paginated listings, using the shared `core/util/pagination.py` helpers (`encode_cursor`/`decode_cursor`/`clamp_limit`/`paginate` plus `MAX_PAGE_SIZE` and `DEFAULT_PAGE_SIZE`, the one default the manager and the store signatures beneath it both read). Statuses: `active`, `paused`, `completed`, `cancelled`
- **`OccurrenceCalculator`** (`timing.py`): shared interpretation of a spec's occurrence rule — `validate()` for the manager, `next_fire_time()` for the local provider. `croniter` (the `cron` extra) is imported on demand, so `at`-only schedules work without it
- **`ScheduleProvider`** (`provider/base.py`): ABC (`create`/`update`/`delete`/`get`) plus `ScheduleProviderFactory`. `supported_transports` (a `ClassVar`, `None` = transport-agnostic) is what the manager's fail-fast reads; `message_group_id(task)` is the shared FIFO-grouping rule (reused session → that session, per-occurrence session → the task)
- **`EventBridgeScheduleProvider`** (`provider/eventbridge.py`, `aws` extra): the durable built-in. One AWS EventBridge Scheduler schedule per task, named `ak-<task_id>` in the configured group, with the frozen trigger body as the SQS target's static `Input` and the occurrence tokens replaced at registration by the context attributes AWS resolves per firing (`<aws.scheduler.execution-id>`, `<aws.scheduler.scheduled-time>` — the second is load-bearing, since a FIFO target Scheduler sends to must use content-based deduplication). It translates the spec itself instead of using `OccurrenceCalculator`: `at(...)` for one-time, and 5-field cron → the 6-field AWS flavor (trailing year `*`, exactly one day field wildcarded to `?`, both constrained → `ValueError`). `ActionAfterCompletion: DELETE` retires a fired one-time schedule (the store record is the audit trail, so `delete` tolerates `ResourceNotFoundException`), `State` carries pause/resume, and `update` re-sends the whole registration because Scheduler has no partial update. Group and name come from the stored `provider_ref` ARN, so renaming the configured group cannot orphan live schedules; every other `ClientError` becomes a `ScheduleError`. `supported_transports = {"sqs"}` — delivery is baked into the registration
- **`LocalScheduleProvider`** (`provider/local.py`): the default. One daemon thread per process over a min-heap of armed occurrences guarded by a `threading.Condition`; substitutes the occurrence tokens at fire time and sends into `QueueName.INPUT`. Delivery failures skip the occurrence and leave the next one armed. Armed occurrences do not survive a process restart (documented boundary), and the heap is reachable only from this process's threads, which is what pins the provider to the single-process topology (the manager's second fail-fast)
- **`ScheduleStore`** (`store/base.py`): ABC (`create`/`get`/`update` full-record/`delete` rollback-only/`list`/`record_trigger`/`clear`) plus `ScheduleStoreBuilder`, the `ThreadStoreBuilder` shape (built-in short names `in_memory`, `redis`, `valkey`, `dynamodb`, else a dotted path, else `AKConfigError`). A task is one document, so every write is a whole-record write and no backend needs field-level merging; `record_trigger` is a read-modify-write whose occurrence fields are advisory, so concurrent occurrences are last-writer-wins by design. `record_trigger(..., error=None)` (#603, iteration 19) hands the reason an occurrence was not run to `ScheduledTask.apply_trigger`, which holds the whole rule: `last_error` describes the most recent occurrence, so one that runs clears it, and a skipped occurrence is otherwise counted like any other (it closes a one-time task). `ScheduleManager.record_trigger` passes the keyword only when there is a reason, so a bring-your-own store written before it keeps recording every occurrence that runs. A task also keeps the `surface` its creating request entered by (`ScheduledTask.surface`, `None` for a schedule tool's task), and `_build_trigger_body` carries it when set, so an occurrence is served the agents that request would have been
- **Store backends**: `in_memory` (a `ClassVar` dict, single-process, the manager's third fail-fast); `redis`/`valkey` over the shared `_RedisLikeScheduleStore` body (`{prefix}task:{task_id}` documents plus `{prefix}index:user:{user_id}` and `{prefix}index:all` sets, re-`sadd`ed on every write so a TTL-expired index cannot hide a live task, `srem`ed on delete so a rolled-back creation leaves nothing dangling; TTL defaults to **0**, unlike threads, because a task that silently expired would stop firing with no audit trail); `dynamodb` over `DynamoDBDriver` (one item per task, partition key `task_id`, no sort key, the JSON document plus denormalized `user_id`/`updated_at` so a listing can filter and sort without deserializing — listings scan with a filter expression, acceptable at schedule cardinalities)
- **`ScheduleRESTRequestHandler`** (`handler.py`): the read-and-manage surface over tasks, extending the shared `AuthorisedRESTRequestHandler` (`api/handler.py`) so the anonymous-principal refusal lives in one place. Serves `GET /api/v1/schedules` (cursor-paginated list) and `GET`/`PUT`/`DELETE /api/v1/schedules/{task_id}` (read, amend, cancel). **No POST**: creation is the chat API's `schedule` block or the `create_schedule` tool, so callers and agents share one creation path. The manager is resolved per request (`None` → 404 `"Scheduling is not configured"`, the `ThreadRESTRequestHandler` convention), and every route maps manager errors through one `_as_http_error` helper: `PermissionError` → 403 (checked before the `None` → 404), `KeyError` → 404, `ValueError` → 400, anything else (including `ScheduleError`) → 500. Every request is authenticated by the identity dependency `RESTAPI` installs; the inherited `_resolve_user` answers 401 `Authentication required` to the anonymous principal, listings are the caller's own tasks and the single-task routes enforce ownership on the principal's subject. `PUT` takes a `ScheduleAmendment` body carrying the **full** amendable state (prompt, `at`/`cron`/`timezone`/`session_mode`, `status` limited to `active`/`paused`); an omitted occurrence field clears it. This is the only module in `schedule/` that imports FastAPI, so it is exported lazily from `schedule/__init__.py` (the `agentkernel.pipeline` `__getattr__` pattern) and runner processes never load it
- **Mounting**: always the application's, on every surface, exactly like the Slack and thread handlers: `RESTAPI.run(handlers=[AgentRESTRequestHandler(), ScheduleRESTRequestHandler()])`, or `IOHandler.run(handlers=[ScheduleRESTRequestHandler()])` in the pipeline single-process topology, where the passed handlers are mounted **alongside** the pipeline's own `RequestHandler()` (the queue producer is not a replaceable default). Nothing is mounted from config: a `schedule` block enables deferring and the agent tools, not routes. Mounting is also where the backends are validated: `get_router()` calls `ScheduleManager.validate_configuration()` (a no-op when the capability is off), so an unusable provider/transport pairing or incomplete provider config fails the app build instead of the first request. No layer outside the capability knows the scheduling backends exist: an agent-tools-only app, mounting no routes, builds them on first use. `RESTAPI.run()`'s delegation rule is untouched (no-explicit-handlers only), so an app wanting the routes in this topology calls `IOHandler.run(handlers=[...])` directly
- **Agent surface** (`tools.py`): five system tools attached by `SystemToolFactory` when the block is present, optionally scoped to `schedule.agents`: `create_schedule`, `list_schedules`, `get_schedule`, `update_schedule`, `delete_schedule`. Sandbox conventions throughout: all `async`, JSON-string returns, `{"error": ...}` on failure, nothing raised into the framework; the capability's whole system-prompt section rides `create_schedule.description` while the other four are `""` (the `if tool.description` filter in `get_system_prompt_suffix`). Every tool acts as the run's **principal** (`Session.current().get_principal()`, published by `Runtime` for the duration of the run), so an agent can never reach another user's schedules, and an anonymous run gets an error result rather than an anonymous create. `create_schedule` uses `Session.current().id` as the originating session; `update_schedule` is full-replacement, matching the `PUT` route

### Trigger contract

The manager freezes one JSON body per task at create/amend time; the provider substitutes the
occurrence placeholders (`TOKEN_REQUEST_ID`, `TOKEN_OCCURRENCE_TIME` in `model.py`) when it fires:

```json
{"prompt": "...", "agent": null,
 "principal": {"subject": "u1", "provider": "...", "namespace": "...", ...},   // the owner, actor and credential_ref stripped; the occurrence runs as it
 "session_id": "s1",                          // or "ak-sched-<task_id>-{ak.schedule.occurrence_time}"
 "scheduled_task_id": "<task_id>",
 "request_id": "{ak.schedule.request_id}",
 "scheduled_time": "{ak.schedule.occurrence_time}"}
```

- **No `schedule` key**: an occurrence executes as a plain chat request, otherwise firing a schedule
  would register another one.
- **Metadata travels in the body, never in message attributes**: EventBridge Scheduler cannot set queue
  message attributes, and the local provider deliberately matches that, so both providers exercise the
  runners' body-fallback path (`pipeline/agent_runner.py`, the ECS/serverless `_get_record_attributes`).
- `schedule`, `scheduled_task_id` and `scheduled_time` are all in `RequestBuilder`'s `known_fields`, so no
  scheduling field ever reaches an agent as `AgentRequestAny` context.

### Configuration (`_ScheduleConfig` in `config.py`)

```yaml
schedule:                 # presence enables the capability; a bare block works for local dev
  provider:
    type: local           # local | eventbridge, or a dotted path to a ScheduleProvider
  store:
    type: in_memory       # in_memory | redis | valkey | dynamodb, or a dotted path to a ScheduleStore
  agents: [planner]       # agents the schedule tools attach to; omitted = all agents
```

Any short name outside those lists raises `AKConfigError`. `eventbridge` additionally requires the
`schedule.provider.eventbridge` block (`group_name`, `role_arn`, `queue_arn` — all three, injected by
the AWS Terraform stack as `AK_SCHEDULE__PROVIDER__EVENTBRIDGE__*`); an incomplete block fails at
factory time. Terraform never sets a `type`, so the application's own `config.yaml` is what selects
`eventbridge` and `dynamodb`. Store backends default to `ttl: 0` (unlike threads: a schedule must not
silently expire) and the redis/valkey prefix to `ak:schedule:`. Note the same env-var failure mode threads have: any
`AK_SCHEDULE__*` variable materializes the block and enables the capability with default backends.

Terraform side (`ak-deployment/ak-aws/{containerized,serverless}/`): two flags, both `false` by
default and every resource `count`-gated. `enable_scheduling` creates the
`aws_scheduler_schedule_group` and the `scheduler.amazonaws.com` execution role (with an
`aws:SourceAccount` condition and `sqs:SendMessage` on the input queue), grants both the REST/request
role and the agent-runner role `scheduler:{Create,Update,Delete,Get}Schedule` scoped to
`schedule/${group}/*` plus `iam:PassRole` on that role, and injects the three
`AK_SCHEDULE__PROVIDER__EVENTBRIDGE__*` vars. It also flips the **input queue** (only) to
`content_based_deduplication` — Scheduler cannot set a `MessageDeduplicationId`, and app senders
always send an explicit one, which takes precedence. `create_dynamodb_schedule_table` creates the
`task_id`-keyed table (no sort key, no GSI, TTL on `expiry_time`) and injects
`AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME`. A root `check` block asserts `enable_scheduling` implies
`queue_mode`. The serverless request-handler gets the schedule wiring **unconditionally** under the
flag, unlike the thread wiring which is nulled in queue mode: an app can mount
`ScheduleRESTRequestHandler` on that Lambda.

## Secret Resolution (`ak-py/src/agentkernel/secret/`)

Resolves an environment-variable-style key (`^[A-Z][A-Z0-9_]*$`, the names SDKs already read) to a
secret value in a **fixed** order: process environment → process cache → configured provider. A set,
non-empty env var always wins (`""` is a miss, never cached, re-read every call). Always available,
no `enabled` flag: selecting a provider other than `env` is the only opt-in. Nothing in the package
ever writes `os.environ` — callers hand the value to the SDK explicitly
(`set_default_openai_key(SecretManager.current().get("OPENAI_API_KEY"))`).

**Every credential the framework reads itself goes through it (#858)** — not those an SDK reads from the
environment on its own (OpenAI guardrails, Langfuse/Logfire/OpenLLMetry sending, the evaluators' LiteLLM
judge), which `docs/docs/advanced/secrets.md` lists under "Environment only" — and `tests/test_secret_consumers.py`
enforces it two ways: an AST scan fails on any `os.environ`/`os.getenv` read under `src/agentkernel/`
(outside `secret/`) whose literal key looks like a credential (`KEY|TOKEN|SECRET|PASSWORD|...`) or whose key
is computed, short of a reviewed allow-list; and a table of consumers asserts the three behaviours each must
have (env wins without asking the provider, provider used when the env is unset, provider failure raises
`SecretError`). Two shapes:
- **Direct reads** keep their env name: `SecretManager.current().get("WALLED_API_KEY", default=None)` —
  Walled AI, Neo4j/Starburst passwords (Starburst's no longer at import time), the E2B/Daytona
  `api_key_env` key, and the OpenAI realtime runner (`model_config["api_key"]` for the SDK's
  `RealtimeRunner.run`, off the loop; a configured `model_config` key wins, `None` keeps the SDK's own
  lookup). The ADK realtime runner stays environment-only: ADK builds its own Gemini client.
- **Secret-valued `AKConfig` fields** fall back only when empty, under the key their `*_key` field names, at
  the point of use: `config.access_token or SecretManager.current().get(config.access_token_key, default="")`.
  Slack (bot token and signing secret, passed to Bolt explicitly since `AsyncApp` would read only the env)
  and Gmail (client id/secret) follow the same shape.
  Never inside `AKConfig` or a validator — `SecretManager` is built from `AKConfig`, so that would recurse.
  Covered: whatsapp/messenger/instagram `verify_token`/`access_token`/`app_secret`, telegram
  `bot_token`/`webhook_secret`, teams `app_password`, livekit `api_key`/`api_secret`, and
  `websocket_api.push_auth_token` through `pipeline/ws/push.py::push_auth_token(config)` (one resolver for
  its four readers). A new secret field gets the same fallback and a row in the consumer table.

`tests/conftest.py` installs an env-only `SecretManager` per test (autouse), so consumers never build one
from a mocked `AKConfig`; tests of the manager itself reset it in their own fixture.

- **`SecretManager`** (`manager.py`): process-wide singleton (`current()`, `RLock` guards construction
  only, `reset()` for tests). Unlike `ScheduleManager.get()` it never returns `None`. `get(key,
  default=_UNSET)` raises `ValueError` on a malformed key, `SecretNotFoundError` on a miss without
  `default`, and propagates `SecretError` from the provider (never masked by `default`).
  `invalidate(key)` / `clear()` drop cache entries. Resolution takes no manager lock; the provider is
  called outside any lock.
- **`SecretProvider`** (`base.py`): the ABC — `get_secret(key) -> str | None` (`None` = miss;
  raise `SecretError` only on backend failure) plus a `create(_SecretConfig)` classmethod that
  receives the **whole** `secret` block (so `secret.prefix` is shared across backends). Providers own
  their addressing, never cache, never fall back, and must tolerate concurrent calls. `describe(key)`
  (non-abstract, no I/O) names where the backend looks — `SSM parameter /ak/<prefix>/<key>` — and
  `SecretManager.describe(key, field=None)` joins field → env var → that location into the "set ..."
  phrase `SecretNotFoundError` and every consumer's missing-credential error use (#858 follow-up), so a
  user on `aws_ssm` is told the exact parameter to create.
- **`SecretCache`** (`cache.py`): TTL'd dict of provider hits only; lock-free reads of immutable
  `(value, expires_at)` tuples, write lock for set/evict/clear. `cache_ttl: 0` disables it.
- **`SecretProviderFactory`** (`factory.py`): `get(config)` maps `env` / `kubernetes` / `aws_ssm`
  (the last behind `require_extra("aws", ...)`; `kubernetes` is stdlib-only and needs no extra) or a dotted path via `resolve_dotted(..., base=SecretProvider)`;
  anything else is `AKConfigError`.
- **Providers** (`providers/`): `EnvSecretProvider` (reads `os.environ` verbatim),
  `KubernetesSecretProvider` (Kubernetes Secrets mounted into the pod as files,
  `<mount_path>/<secret-name>/<KEY>`; stdlib only, exported from `agentkernel.secret`; lists the mount
  on every call, so rotation and new Secrets need no memo; the same key in two Secrets, a missing
  `mount_path`, a candidate whose realpath leaves `mount_path` (symlinks are followed, but never out of the
  mount) or any other `OSError` on the mount or a Secret directory → `SecretError`, empty file → miss; no I/O at construction; never calls the API
  server) and `AWSSMSecretProvider` (`GetParameter(WithDecryption=True)` on `/ak/{prefix}/{key.lower()}`;
  `ParameterNotFound` → `None`, other `ClientError`/`BotoCoreError` → `SecretError`; lazy boto3
  client; empty or nested prefix → `AKConfigError`). The provider is the only layer that transforms
  the key.
- **`testing.py`**: `SecretProviderContract` pytest suite (override the `provider` fixture and
  `seed`; `reads_environment` flag). Not re-exported from `agentkernel.secret` so the package stays
  pytest-free.

### Configuration (`_SecretConfig` in `config.py`)

```yaml
secret:
  prefix: myproduct-dev-agents  # deployment scope; required by aws_ssm, ignored by env and kubernetes
  provider:
    type: env                   # env | aws_ssm | kubernetes, or a dotted path to a SecretProvider
    kubernetes:
      mount_path: /var/run/secrets/agentkernel  # read only by the kubernetes provider
  cache_ttl: 300                # seconds; 0 disables caching (rotation-pickup window)
```

Terraform side (`ak-deployment/ak-aws/{serverless,containerized}/`): `ssm_enabled` (default `false`,
`count`-gated) grants `ssm:GetParameter` only, on
`arn:aws:ssm:<region>:<account>:parameter/ak/<prefix>/*`, and injects `AK_SECRET__PREFIX = var.prefix`,
to every tier that resolves framework credentials: the request handler Lambda (serverless) / REST service
(containerized) always — in queue mode it still verifies messaging-integration webhooks, and the ECS REST
service also delivers their replies — plus, in queue mode, the agent runner and (serverless) the response
handler, which delivers integration replies (#858 widened this from "the agent tier only"). The WS
connection handler never gets it. Terraform never sets
`secret.provider.type` (the app's `config.yaml` does, like `thread.type`) and never creates the
parameters — not even placeholders: an `aws_ssm_parameter` refreshes the decrypted value into state
whatever `ignore_changes` says, and a placeholder value is a real-looking credential the adapters would
cache for the life of the process. The weekly CI seeds the parameters before the deploy
(`run_single_test.py --action seed-secrets`) and deletes them after a successful destroy
(`--action delete-secrets`). To add a provider, use the `ak-dev-new-secret-provider` skill.

## Identity and Access (`ak-py/src/agentkernel/identity/`)

Who a request acts as (#603, spec set `docs/specs/603-identity-rbac-registry/`). Phases A to D
are in the tree: the identity contract, the providers, every surface establishing the
principal, the agent registry (`core/registry.py`, `identity/registry/`; see Runtime), and
authorization: the authorizer contract, the static backend, its factory and the
**access gate** in `identity/authz/` (the Authorization and Access gate bullets below). An
`authorization` block gates every run (`Runtime._admit`), the pre-run check
(`AgentService.ensure_agent_available`), the queue pipeline's precheck before anything is enqueued,
a scheduled occurrence at fire time, the REST catalog (iteration 19) and the MCP, A2A, AG-UI and
realtime surfaces (iteration 20, the Protocol surfaces bullet below). Phase E gates tools from the published tool filter (the Tool gates bullet below): the OpenAI,
Pydantic AI, MAF and Claude adapters since iteration 21, ADK and CrewAI since iteration 22,
LangGraph, smolagents and realtime calls since iteration 23. Phase F adds credentials (the Credentials bullet below): iteration 24 the encrypted credential store, iteration 25 retention, release, exchange and the broker, so `Principal.credential_ref` names the request's retained credential; iteration 25b the AWS adapters and per-frame renewal. Authentication is
configuration: one identity provider per deployment, named by the `identity` block, and no
handler or entry point takes a validator or authoriser argument any more (`agentkernel.auth` is
deleted).

- **`Principal`** (`core/model.py`): `subject`, `kind` (`user` | `agent` | `service`), `provider`
  (the provider's short name, or `messaging:<platform>` / `realtime:<gateway>` for the shared
  channels, `Principal.SHARED_CHANNEL_PREFIXES`), `namespace` (the scope the subject is unique
  within: an OIDC issuer, `static`, a Slack team id), `groups`, `roles`, `claims`, `actor` (the
  agent principal `Runtime` attaches: `kind="agent"`, `subject=agent.name`,
  `provider=AGENT_PRINCIPAL_PROVIDER`, that is `"agentkernel"`) and `credential_ref` (the reference of the
  request's retained credential, never the token; see Credentials).
  Frozen; `Principal.anonymous()`, `is_anonymous`, `is_shared_channel`, `with_actor(actor)`,
  `Principal.subject_of(principal)`. `SessionOwner` (`subject`, `provider`, `namespace`) is the
  principal a session was first used by. Every `BaseChatRequest` carries `principal`, set by the
  surface that authenticated it and overwritten when a client sends one.
- **Where it is read**: `session.get_principal()` (published for the run), `session.get_owner()`,
  `ToolContext.get().principal` in tools and `Session.get_principal()` in hooks; the Session
  section's Identity publication bullet covers the `ak.`-prefixed reserved keys that make it
  unforgeable.
- **`IdentityProvider`** (`identity/provider/base.py`): the ABC a backend implements. `name` (a
  class attribute: the factory's short name and `Principal.provider`), `async
  authenticate(credential, context=None) -> Principal` (raise `AuthenticationError`,
  `identity/errors.py`, to refuse: the reason goes to the log and the client sees only
  `public_detail`, `Unauthorized` unless the credential's shape itself is wrong),
  `security_scheme() -> (name, settings)` (`bearer` with no settings unless a provider says
  otherwise; `openIdConnect` with the discovery URL for the OIDC family) and `async close()`.
  Providers never write `roles` (the role mapper is the one producer; `static` alone sets the
  roles an operator listed, which a mapper replaces) and read no configuration in their methods:
  the factory hands every setting to the constructor, which raises `AKConfigError` on an unusable
  one. `RequestContext`
  (`path`, `http_method`, `headers`) says where the credential was presented.
  `ClaimPath.read(payload, path)` tries the whole path as one claim name first (Auth0
  namespaces custom claims as URLs, which contain dots but are single keys) and only then walks
  dotted segments (`realm_access.roles`).
- **Built-ins and the factory** (`identity/provider/factory.py`, `IdentityProviderFactory`): the
  `core/util/factory.py` shape. `create(identity_config)` resolves `identity.provider.type` by
  `if/elif`: `oidc`, `cognito`, `entra`, `firebase` (each behind `require_extra("auth", ...)`;
  the `auth` extra is PyJWT, cryptography and httpx), `static` (no extra), else a dotted path to
  an `IdentityProvider` subclass that receives the whole `identity.provider` block
  (`resolve_dotted`; `_IdentityProviderConfig` is `extra="allow"`, so the class reads settings of
  its own, such as a `keys_table`, from `config.model_extra`), else `AKConfigError`; with an
  `identity.role_mapper` block the provider is
  wrapped in a `MappedIdentityProvider`. `get()` is the process-wide, lock-guarded instance built
  on first use, and `None` without an `identity` block: that `None` is the enabled-check every
  surface reads. `reset()` for tests.
- **`StaticIdentityProvider`** (`static.py`): the development, test and CLI provider. Each key of
  `identity.provider.static.principals` names a secret resolved through the secret capability
  (`SecretManager`, environment layer first) at construction, so a credential value is never in
  YAML; an empty `principals` map (a typo such as `static: {principal: ...}` leaves it empty), a
  missing secret, a malformed key or two keys resolving to one value is an `AKConfigError` at
  startup. `authenticate` compares the presented credential against every
  entry in constant time (`hmac.compare_digest`, no early exit) and yields the entry's principal
  in the `static` namespace.
- **The OIDC family** (`oidc.py`, `cognito.py`, `entra.py`, `firebase.py`): one validation path.
  `OIDCIdentityProvider` decodes a bearer JWT with PyJWT against the issuer's JWK set, checking
  the signature, `iss`, `aud` (`_verifies_audience`), `exp`/`nbf` within `leeway`,
  `required_claims` and the subject claim, then reads the principal through the claim paths
  (`claims.subject`, `claims.groups`; a string group is one group, a missing claim none) with
  `namespace` the validated issuer; every claim but the subject stays in `claims`, the groups claim
  included, so `role_mapper.pass_through` can lift it. `algorithms` is checked at construction
  (`_check_algorithms`): an empty list, `none`, a name PyJWT does not know and any `HS*` entry are
  `AKConfigError`.
  `JWKSCache` fetches discovery (`<issuer>/.well-known/openid-configuration`, skipped when
  `jwks_uri` is given) and the key set, and is loop-agnostic, because one provider serves every
  caller in the process and a sync host (Azure's thread-pooled functions) runs each call on a
  fresh loop: a cached key is selected with no lock (the key dict is swapped whole); a load runs
  on a worker thread (`asyncio.to_thread`) through a short-lived `httpx.Client` with an injectable
  transport (tests hand in `httpx.MockTransport`), serialized by a `threading.Lock`, and a caller
  that waited re-checks a load generation instead of fetching again. A failed first load is
  retried only after `failure_cooldown` (5 s), an unknown `kid` forces at most one refresh per
  `refresh_cooldown` (30 s), a failed refresh keeps the previous keys, and any fetch failure is an
  `AuthenticationError` (401), never a 500. The subclasses
  derive the issuer from their sub-block and add one check each (`_check`, `_groups`): Cognito
  (`region`, `user_pool_id`, `token_use`, a `Literal["access", "id"]` in config that the
  constructor checks too; an access token is checked on `client_id` instead of `aud`), Entra
  (`tenant_id`: v2.0 tokens only, issuer `https://login.microsoftonline.com/<tenant>/v2.0`, `tid`
  must match; a groups overage marker naming the configured groups claim in `_claim_names` yields
  no groups with one warning, so `claims.groups: roles` for app roles is unaffected), Firebase
  (`project_id`: Google's issuer and key set). Auth0, Keycloak and Okta are
  `oidc` configurations, not subclasses: a new OIDC issuer is a configuration before it is a class
  (`ak-dev-new-identity-provider`).
- **Roles** (`roles.py`): `RoleMapper.map(principal) -> list[str]` is the one producer of
  `Principal.roles`. `MappingRoleMapper` (`type: mapping`) looks up `principal.groups` in
  `mapping`, plus the string or list values of the claim paths listed in `role_mapper.claims`
  (default `[]`), and appends a `pass_through` claim path verbatim. Only groups by default: a user
  sets many of their own claims (a display name, a sign-up username, an email), and matching
  every claim value would let one of them grant a role. Boolean flags and nested claim objects are not
  mapped (bring a `RoleMapper` by dotted path, which receives the whole `identity.role_mapper`
  block through `RoleMapperFactory`; `_RoleMapperConfig` is `extra="allow"`, so its own settings
  arrive in `config.model_extra`). `MappedIdentityProvider` wraps any provider and replaces, never
  merges, the roles it set. Nothing enforces roles yet (authorization is a later phase).
- **`RequestAuthenticator`** (`request.py`): the one place a surface turns a credential into the
  request's principal, so header parsing, the anonymous rules and the 401 details exist once.
  `from_config()` builds it over `IdentityProviderFactory.get()`. `authenticate_bearer(header,
  context)`: no header, or no provider, is `Principal.anonymous()` without parsing the header; a
  header that is not `Bearer <token>` raises `AuthenticationError` with public detail
  `Invalid authorization header`; otherwise
  `authenticate_token(token, context)`, which is anonymous when there is no provider or no token
  and the provider's answer otherwise. `dependency()` is the FastAPI dependency
  `RESTAPI.build_app` puts on every router (`_get_router_dependencies`, `api/http.py`; `/health`
  stays outside, and so does the router of a handler declaring `authenticates_itself`:
  `WebhookRESTRequestHandler`, because a platform token such as Teams' arrives in `Authorization`
  and the adapter's `verify` is the delivery's check; `PipelineWebSocketHandler`, whose handshake
  authenticates its own `?token=`; and `PushEndpointHandler`, which checks the shared push token, so
  a single-process websocket mode co-hosts `/ws` and `/internal/push` without the HTTP dependency). It
  takes Starlette's `HTTPConnection`, so it serves WebSocket routes on a guarded router too: it sets
  `connection.state.principal` and a request-scoped contextvar read back by `current()` (the A2A
  executor's fallback), and answers an `AuthenticationError` with the public detail only, logging
  the reason with the path: over HTTP a 401 carrying `WWW-Authenticate: Bearer`
  (`BEARER_CHALLENGE`, RFC 6750 section 3), on a WebSocket a `WebSocketException` closing with 1008
  (`WS_POLICY_VIOLATION`). FastAPI is imported inside
  `dependency()`: the Lambda authorizer and the WebSocket connection handler authenticate through
  this class too and their packages carry no FastAPI. Authenticating keeps nothing; with
  `identity.credentials` the dependency then retains the credential of an HTTP request that can start a
  run (`CredentialManager.retain`, the constructor's `credentials` argument, which `from_config` fills
  with `CredentialManager.get()`), so `state.principal` carries a `credential_ref`. It retains nothing
  for `READ_ONLY_METHODS` (`GET`, `HEAD`, `OPTIONS`: a listing or a poll, which no run would release)
  and nothing on a WebSocket handshake (a run's reference would die with the first frame's run).
  `from_config(retains=False)` builds no manager, for a surface that never starts a run (the Lambda
  authorizer). `bearer_token(header)` is the one bearer parser (public, never raises), which the Lambda
  REST router uses too, and `authorization_header(headers)` the one rule for finding the header in an
  event that keeps the client's name case (the authorizer and the router; two names that disagree are
  None, so the authorizer denies). `release(principal)` deletes it through the manager, off the loop.
- **Which routes refuse the anonymous principal** is the handlers' decision, not the
  authenticator's. `AuthorisedRESTRequestHandler` (`api/handler.py`) reads
  `request.state.principal` back in `_resolve_user` and answers 401 `Authentication required`
  (with `WWW-Authenticate: Bearer`) to the anonymous principal, and refuses to construct without an
  `identity` block (`AKConfigError`):
  it is the base of `ThreadRESTRequestHandler`, `ScheduleRESTRequestHandler` and
  `AGUIRequestHandler`, and `AgentThreadRequestHandler` and `ThreadRequestHandler` apply the same
  rule in their own `__init__`. The chat routes run an anonymous caller as the anonymous
  principal. A `user_id` in a request body is a 400 (`user_id is not a request field; the acting
  user comes from the credential`).
- **The other surfaces**: WebSocket handshakes (`pipeline/ws/handler.py`, the ECS
  `ECSWebSocketSystemRequestHandler`, the Lambda `WebsocketConnectionHandler`) authenticate the
  `?token=` query parameter through `authenticate_token`, key the connection by the principal's
  subject and keep the whole principal for the frames that follow; a WebSocket mode without an
  `identity` block is an `AKConfigError`. The pipeline gateway accepts the socket and then closes it
  with 1008 (`Authentication token is required` / `Authentication failed`); the ECS and Lambda
  `$connect` handlers answer HTTP 401 with the same reasons. MCP (`api/mcp/auth.py`): `AKMCPAuthProvider.from_config()`
  hands FastMCP an `AKTokenVerifier` whose `AKAccessToken` carries the principal, so FastMCP's own
  HTTP layer answers 401 to a missing or refused token and the executor reads the principal off
  the access token onto the queued body; without an `identity` block `auth` is `None` and MCP
  stays open. For a provider whose `security_scheme()` is `openIdConnect` the verifier is wrapped
  in a `RemoteAuthProvider` built from `mcp.url` (the public MCP URL, default
  `http://localhost:8000/mcp`, never the bind address): the 401's `resource_metadata` points at
  `<origin>/.well-known/oauth-protected-resource/mcp/`, and `RESTAPI.build_app` mounts that RFC 9728
  route at the app root (`auth.get_well_known_routes(mcp_path="/")`; inside the `/mcp` mount no
  client would look it up), naming `<mcp.url>/` as the resource and the issuer as the authorization
  server. A2A (`api/a2a/handler.py`): the routers are included by `RESTAPI`, so the dependency
  has already run; `AKCallContextBuilder` copies `request.state.principal` into the SDK call
  context's state and the executor reads it from there, then `RequestAuthenticator.current()`,
  then anonymous. The CLI (`cli/cli.py`) authenticates `--token` (or `AK_CLI_TOKEN`) once at start
  and the principal rides every prompt; a refused token exits, a token without an `identity`
  block is ignored with a warning. Messaging and realtime principals are built at the edge by
  `IntegrationProducer` (see Messaging Integrations); the sandbox's default
  `AgentPrincipalResolver` runs an authenticated run as the user under a `user`-mode profile, while
  an anonymous or shared-channel (`messaging:` / `realtime:`) run stays in agent mode (see Sandbox).
- **Deployment adapters** (`deployment/`): `APIGatewayAuthorizer(bypass=None).handle` (AWS
  Lambda, `serverless/akauthorizer.py`) finds the `Authorization` header whatever its case (REST
  v1 events keep the client's casing), logs only the method, path, effect and `principalId` (never
  the event, the token or the policy context; a validation failure names the field locations
  only), authenticates the bearer header and answers an Allow
  policy whose `principalId` is the subject and whose `context.principal` is the principal as
  JSON; an `AuthenticationError` (a refused, expired or malformed token) raises
  `Exception("Unauthorized")`, which API Gateway answers with 401 so an OAuth client refreshes,
  and anything else it cannot evaluate (no header, a malformed event, an unexpected failure) is a
  Deny (403); a webhook bypass (`WebhookRouteMatcher.for_integrations("slack")`) lets a
  platform route through by method and path with `principalId` `integration:<name>`; no
  `identity` block is an `AKConfigError`. The REST Lambda router rebuilds the principal onto the
  body (`DefaultEndpointsHandler.principal_from_event`) and `Lambda.principal(event)` gives a
  `Lambda.register` route the same. `WebsocketConnectionHandler.handler` is the `$connect` /
  `$disconnect` entry point; in WebSocket mode `WSLambdaRouter` injects the connection's principal
  into `requestContext.authorizer.principal` before calling a custom `Lambda.register` route, so
  `Lambda.principal(event)` works there too; the wrapper resolves only that principal
  (`LambdaWSHandler._connection_principal`) and hands the frame over unparsed, since a custom
  frame is not a chat request (the ECS and gateway custom routes behave the same). `AWSWebsocketAPI.run()` refuses to start without an
  `identity` block and `AWSWebsocketAPI` custom routes receive `{"message", "principal"}` (a
  `Principal` model: a route returning it must dump it to JSON). `AzureFunctions.handler`
  authenticates the header before parsing the body (a 401 JSON body on refusal) and passes and
  logs only the URL path, never the query string (`?code=` carries the function key). The GCP
  `GCPAuthorizer` is deleted: the GCP examples authenticate at the API Gateway.
  Sync handlers reach the async authenticator through `run_async_sync`
  (`core/util/async_bridge.py`).
- **Authorization** (`identity/authz/`, #603 phase D).
  `Authorizer` (`base.py`) is the ABC: `async agent_level(principal, agent_id) -> AccessLevel |
  None` and `async check_tool(principal, agent_id, tool) -> Decision` (`allowed`, `reason`) are
  abstract; `filter_tools` and `visible_agents` default to asking those per tool and per candidate,
  and `capabilities` (`AuthorizerCapabilities.lists_resources`) says a backend lists agents
  natively (no built-in does). `check_tools(principal, agent_id, tools, level=None) -> dict[str,
  Decision]` decides every tool of a list with its reason, which is what a run's tool filter is
  built from; its default is `filter_tools` and then `check_tool` for the reason of each tool left
  out, and a backend that decides tools from the level overrides it to use the `level` it is
  handed. `TieredAuthorizer` and `EngineAuthorizer` take that one-call path only while
  `check_tools` is the most derived of the three (`_decides_lists()` reads the class's order of
  resolution): a subclass that overrides `check_tool` or `filter_tools` alone is asked through the
  base composition, so its override decides a run's tools. An authorizer decides from the
  principal it is handed and stores nothing about it.
  Three pieces every built-in backend shares (spec 10.2): `TieredAuthorizer` (`tiered.py`)
  implements `check_tool`, `filter_tools`, `check_tools` (one level for the whole list, the
  caller's when it holds one) and the tool half of `validate` from the section's
  `tools` policy applied to the level its subclass's `agent_level` answers, so an engine decides
  levels only (an engine cannot express the tier defaults); `AgentTags` (`tags.py`) reads an
  agent's tags for a `tag:` grant; `SubjectMatcher` (`subjects.py`, re-exported from `static.py`)
  is the subject grammar, and `SubjectMatcher.forms(principal)` lists exactly the forms that
  match a principal, which an engine is asked about. The section's config model subclasses
  `_TieredAuthorizerConfig` (`tools`).
  `EngineAuthorizer(TieredAuthorizer)` (`engine.py`, spec 10.2a) is what the policy engines share
  and what a policy system of an application's own subclasses by dotted path: a subclass sets
  `name` and answers one question, `_allowed(EngineQuestion)` (may any of these `subjects` do
  this `action` on this `resource`; the question carries the `principal` too, for attributes),
  with `_allowed_many` for a batch API. The names are the section's `mapping`
  (`AuthorizerMapping`, `mapping.py`, from `_AuthorizerMappingConfig` on
  `_EngineAuthorizerConfig(_TieredAuthorizerConfig)`): a template per subject form, for an agent
  and for a tag, a name per level, each with a fixed set of placeholders checked at construction
  and rendered in one pass with no `str.format`. The defaults are OAK's own names; null leaves a
  form, the tags or a level out. `agent_level` and `visible_agents` are one batch each (every
  mapped level over the agent and its tags, the highest yes). Tools stay `TieredAuthorizer`'s
  unless the mapping has a `tool` block: then the level is asked first, a system tool keeps its
  declared tier and any other tool is one question to the engine (`tools` beside `mapping.tool`
  is an `AKConfigError`, raised by `_AuthorizationConfig` so it names the section). An engine that
  takes a name apart requires a type and an id (`require_typed`), and reads a name that takes no
  placeholder with `AuthorizerMapping.literal(setting)` to check it when built. Only an answer that is `True` approves, and an engine that cannot
  answer raises `AuthorizerError` (`identity/errors.py`), which names the engine and the kind of
  failure and never carries the engine's own exception; the gate does not catch it.
  `CasbinAuthorizer(EngineAuthorizer)` (`casbin.py`, spec 10.3, the `casbin` extra) is the first
  engine: `authorization.casbin` names a `policy` file and optionally a `model`
  (`_CasbinAuthorizerConfig`), read once into a `casbin.SyncedEnforcer` at construction. The
  packaged model (`casbin_model.conf`, shipped in the wheel) takes `p, <subject>, <resource>,
  <action>` rules and `g` rules that give one subject what another holds; it orders no levels,
  since the highest yes is the level. The one question is `enforce(subject, resource, action)`
  per subject until one is allowed, run for a whole batch in one `asyncio.to_thread` hop because
  Casbin scans its policy on every call. Construction refuses, naming the setting, what Casbin
  would drop or only report when asked: a line of an unknown rule type, a policy or grouping rule
  of the wrong length, and (by one probe question) a request of another shape or a matcher that does not
  evaluate.
  `OpenFGAAuthorizer(EngineAuthorizer)` (`openfga.py`, spec 10.4, the `openfga` extra) asks an
  OpenFGA store through the SDK's synchronous client, on a worker thread: `authorization.openfga`
  names `api_url` and `store_id`, and optionally `authorization_model_id`, `api_token_key` (a
  secret name), `timeout` and `membership_relation` (`_OpenFGAAuthorizerConfig`). The questions of
  one decision are one batch check, each matched to its answer by correlation id. The caller's
  user is the user of each check and everything else it is travels as contextual tuples (`user`,
  `member`, `group:<name>`), never written to the store, at most the 100 a request carries. A
  caller with no user (anonymous, a messaging sender) is asked as a reserved placeholder user of
  the same type (`<type>:%no-user`), which a public tuple still reaches. An id is percent-encoded
  where OpenFGA cannot take it (`OpenFGAAuthorizer.encode`: `%`, `:`, `#`, `*`, whitespace,
  control characters), so a store names `provider:messaging:slack` as
  `provider:messaging%3Aslack`. Its mapping model (`_OpenFGAMappingConfig`, set as
  `MAPPING_MODEL`) changes two defaults: `everyone` is null and `authenticated` is
  `access:authenticated`. A check OpenFGA will not evaluate (a type or relation its model lacks)
  is an `AuthorizerError`, never a no, and the error carries the HTTP status and OpenFGA's code
  but none of its text. A listing is the base class's batch of checks, not `list_objects`, which
  stops at a server-side maximum without saying so. A request is made once
  (`RetryParams(max_retry=0)`, and `retries = 0` on the configuration so urllib3 does not try a
  connection again): the SDK's own retries wait out a `Retry-After` on the worker thread, far past
  `timeout`. `timeout` bounds a request; the SDK splits a decision into 50-check requests, ten at a
  time. Construction refuses an `api_url` that carries credentials, a mapped
  level or fixed tool action OpenFGA could not hold as a relation, and an empty token secret. The
  reference model ships as `openfga_model.fga` and `openfga_model.json`.
  `AuthZENAuthorizer` (`authzen.py`, the `auth` extra for `httpx`) asks a policy decision point over
  the OpenID Authorization API 1.0, whatever its product (`authorization.authzen.pdp_url`, the API's
  default paths under it). A question is an access evaluation and the questions of one decision one
  batch (`/access/v1/evaluations`), sent in requests of `batch_size` (50) since a decision point
  limits a request in its own way; one that answers the batch with 404, 405 or 501 is asked one
  evaluation at a time from then on. The subject is the caller's user (the type and id of the `user`
  template), and what else the caller is travels as the subject's properties under the names
  `subject_properties` gives (`subjects`, every name it goes by; `groups`; `roles`; `provider`;
  `namespace`; `anonymous`; null leaves one out, and Cerbos reads roles from `cerbos.roles`). A
  caller with no user is asked as the same reserved placeholder (`<type>:%no-user`) and its own
  subject is never sent. Only a 200 with a boolean `decision` is an answer; anything else is an
  `AuthorizerError` with the status and none of the body. One synchronous `httpx.Client` is kept
  and asked on a worker thread; the decision point's metadata and a decision's `context` are not
  read.
  `ServiceHttp` (`identity/http.py`) is what the components that send a credential to a service
  share: `no_cookies()`, the jar a kept client is built with so nothing one answer set travels with
  the next caller's request (`authzen`, `rfc8693`), `quoted(address)`, which an address error repeats
  the address through and which leaves out one with an `@` in it, and `is_plain_to_another_host(address)`, on which
  `authzen`, `rfc8693` and `openfga` (when it sends a token) warn at construction about plain `http`
  to a host other than this machine. A warning and not a refusal: a mesh or a tunnel may encrypt
  the hop.
  `StaticAuthorizer(TieredAuthorizer)` (`static.py`) evaluates the policy in its own section of the block,
  `authorization.static` (`grants` and `tools`; the shape `identity.provider.static` has, so a
  later engine adds a sibling section and no key of the block belongs to one backend). A grant is
  `subjects`, `agents`, `level`, applying to every pair it names (`GrantTable`, which raises
  `AKConfigError` naming `authorization.static.grants[<index>]` for an entry it cannot use); the level held is the
  highest over the matching grants, and there are no negative grants. `SubjectMatcher` is the
  subject grammar: `*`, `authenticated`, `user:<subject>` (never a `messaging:` / `realtime:`
  sender, never the anonymous principal), `group:<name>`, `role:<name>`, `provider:<name>` (a
  name ending in `:` matches by prefix). An agent entry is an id, `*`, or `tag:<name>`, resolved
  **when the question is asked** and only for a principal one of whose grants selects by tag.
  An agent the process hosts answers with the tags of its own descriptor (the
  `hosted_descriptor` lookup), so no run reads the registry for a tag: over a shared registry
  the listing is a blocking store read, and the gate's synchronous form holds the event loop
  for its answer on the direct chat path. Only an agent hosted elsewhere is looked up in the
  registry's listing, at most once per question or listing and through `asyncio.to_thread`
  (`AgentTags`). Tools (`TieredAuthorizer`): `ToolPolicyTable`, built with the section it names in its errors,
  holds one policy per agent (`tiers`, `allow`, `deny`; a second policy for an agent is an
  `AKConfigError`); a tool is offered when it is not denied, is in the allow-list when there is
  one, and its tier is at or below the level; the tier is the policy's entry, else the tier the
  `SystemTool` of that name on that agent declares, else `read`. The deny list and the allow-list
  are decided before the level, so their reason is the same whoever asks. The static backend's
  constructor takes its lookups and reads no configuration: `descriptor_lookup` (every descriptor
  the registry knows), `hosted_descriptor` (agent id to the descriptor of an agent hosted here,
  else None) and `system_tiers` (agent id to tool name to tier).
  `StaticAuthorizer.from_config(block, descriptor_lookup=None, system_tiers=None,
  roles_mapped=None, hosted_descriptor=None)` reads the `static` section and supplies each lookup
  that is omitted: the current runtime's registry (resolved when asked, so it follows a
  context-managed runtime), its hosted agents for `hosted_descriptor` and its listing for
  `descriptor_lookup`, and `SystemToolFactory.get_all(agent_id)` for the declared tiers. The two
  registry lookups default together: a caller that hands in its own `descriptor_lookup` and no
  `hosted_descriptor` is answered from that lookup alone. `AuthorizerFactory` (`factory.py`)
  is the `core/util/factory.py` shape and builds **every backend from the block alone**:
  `create(authorization_config)` resolves `static`, `casbin`, `openfga` and `authzen` (the last
  three behind `require_extra`) through their `from_config`, refuses the reserved engine name
  (`cedar`: "not shipped yet; use a dotted path"),
  and hands a dotted-path `Authorizer` subclass the whole block (its own settings in
  `model_extra`). A new built-in backend follows the static one: a section named after it on
  `_AuthorizationConfig`, a `from_config` that reads it and finds whatever else it needs itself,
  and no backend-specific parameter on the factory (`ak-dev-new-authorizer` walks through it).
  `get()` is the process-wide, lock-guarded
  instance, `None` without the block; `reset()` for tests. The config models refuse a key they do
  not take (`_GrantConfig`, `_ToolPolicyConfig` and `_StaticAuthorizerConfig` always,
  `_AuthorizationConfig` unless the type is a dotted path), because a misspelt `deny` or `tools`
  would leave a tool more reachable than the configuration reads; and the static type is refused
  without its section (`authorization.type static requires the authorization.static block`), the
  identity provider block's rule, while an empty section is a policy with no grants (every agent
  denied, one warning). `Authorizer.validate(agents, descriptors=None) -> list[str]` is the hook
  the gate calls as agents load, a no-op by default: a backend that holds its policy raises
  `AKConfigError` for what cannot work for a hosted agent and returns findings worth a warning.
  The static backend refuses a tool policy naming a tool its agent does not report
  (`get_tool_names()`, which includes attached system tools), and finds a `role:` subject while no
  role mapper is configured (a third lookup, `roles_mapped`, filled from the `identity` block by
  `from_config`) and, when handed every descriptor, a grant naming an agent id or a `tag:` none
  carries. An authorizer may be awaited on more than one event loop (the gate's synchronous forms),
  so a backend does not bind a connection to the first.
- **Access gate** (`identity/authz/gate.py`, #603 iteration 18): `AccessGate` is the one consumer
  of the registry and the authorizer. `AccessGate.get()` is the enabled-check (`None` without the
  block; one lock-guarded instance over `AuthorizerFactory.get()`, rebuilt when that is; `reset()`
  for tests); `core` reaches it only through `Runtime.access_gate()`, which reads the
  configuration first, and everything outside `core` may import it directly. Questions:
  `authorize_agent(principal, agent_id, descriptor=None) -> AccessLevel` (`AgentNotFoundError` for
  an agent the registry does not know or the principal may not see, one text for both;
  `PermissionError` for one it sees and holds no level on; hand over the descriptor when you hold
  it, otherwise the hosted agent's own answers and only an agent hosted elsewhere reads the store);
  `visible(principal, descriptor)` and `visible_agents(principal, descriptors=None)` (a level, or
  `public`, or `internal` when signed in; visibility never confers a level; one authorizer listing
  for the whole registry, or among the candidates a surface that serves a fixed set hands in, in
  which case the registry is not read); `tool_filter(principal, agent, level=None) -> ToolFilter` (allowed names over
  `agent.get_tool_names()`, a reason per denied tool, the level; no level, no filter);
  `authorize_session(principal, session)` (no owner: open; a direct-channel owner: namespace and
  subject; a `messaging:` / `realtime:` owner: provider and namespace alone);
  `validate_configuration(agents, *, registry_wide=True)` (an agent reporting
  `ungated_tool_names()` is an `AKConfigError`, then `Authorizer.validate`, whose findings are
  logged once each; `Module.load` calls it with `registry_wide=False` and rolls the load back on
  an error, since a module loaded later has not registered yet; the registry-wide call is
  `RESTRequestHandler._validate_access()`, the first statement of the routers that run agents (the
  three that serve the chat and catalog routes, and AG-UI's), so a handler that builds a router of
  its own calls it too);
  `narrow(principal, descriptors) -> list[AgentDescriptor]` (iteration 19: each descriptor as the
  principal is shown it, `tools` kept to what `filter_tools` allows of the tools the descriptor
  records and `skills` following, a skill that names no tool staying; what any listing of agents
  publishes goes through it, after `visible_agents` and after the page is cut). The questions that
  reach the
  authorizer have `_async` forms, which coroutines await (`Runtime`); the plain forms are for
  synchronous callers and, called from inside a coroutine (`AgentHandler.initialize` under
  `ChatService.execute`), run the question on a thread of their own. A new surface asks the gate
  before it commits anything and maps `PermissionError` to 403 and `AgentNotFoundError` to 404;
  it never asks the authorizer directly.
- **Tool gates** (phase E, iterations 21 to 23; spec section 9 and refinements 20 to 22). Shape is consistent,
  behaviour is not: each adapter applies the run's filter through `ToolGate` at list time where its
  framework has a hook and at call time through a hook, AK's check first and the application's own
  hook, guardrail, middleware or capability kept behind it. A refused call is answered with the
  reason as the tool's result, never with an exception into the framework. A call approved while
  its run was paused is decided again by the filter of the resume.
  **OpenAI** (`OpenAIToolGate`): `is_enabled` becomes the gate AND the application's value, and an
  `ak_tool_gate` input guardrail goes first on every `FunctionTool`. Installed at wrap and in
  `attach_tool`, and only when the block is configured (`Runtime.access_gate()`), so no native
  object changes without it. A run keeps the filter of the agent it started with, so
  `reachable(root)` walks the agents it hands off to (`handoffs`, `handoff(agent)` through its
  `_agent_ref`) and uses as tools (`_agent_instance`): their tools are declared under the first
  agent and gated. `ungated_tool_names()` names an `mcp_servers` entry and a handoff that does not
  hold its agent, and a tool the SDK runs in this process without asking the gate (a local
  `ShellTool`, `LocalShellTool`, `ApplyPatchTool`, `ComputerTool`, `CustomTool`), which the access
  gate refuses at load. `OpenAIToolGate.provider_run(tool)` is what the provider runs (`HOSTED_TOOLS`,
  and a `ShellTool` whose environment is in `HOSTED_ENVIRONMENTS`): declared and not gated. Both are
  allowlists, so a type or environment a later SDK adds is ungated until classified, and
  `test_every_tool_type_the_sdk_defines_is_classified` fails on that upgrade. `tool_name(tool)` falls
  back to the type's name for a tool with no `name`.
  **Pydantic AI** (`AKToolGateCapability`): a per-run capability added by `PydanticAIRunner._gated`
  at all four native calls, ahead of the run options' `capabilities`; `prepare_tools` drops what
  the filter refuses and `wrap_tool_execute` returns the reason without running the handler.
  `_served_tools` reports each tool under the name its toolset serves it by (`<prefix>_<name>`,
  a renamed name). `_deferred_results` hands an approval of a tool denied by the resume to the
  SDK as `ToolDenied(reason)`. A toolset listed only inside a run is left out of a gated run.
  **MAF** (`AKToolGateMiddleware`, `AKToolOfferMiddleware`): both put first on the native agent's
  `middleware` by `MAFAgent._gate_tools` at wrap time, under the block only, so the application's
  own agent middleware never sees a refused call. The function middleware sets `context.result` to
  the reason and returns without `call_next()`; the chat middleware hands each model request a copy
  of the options without the refused tools (a denied `approval_mode="always_require"` tool would
  otherwise pause before any function middleware runs). The function loop keeps the full list, so a
  stray call to a hidden tool still gets the reason. `_prepare_session` adds no middleware.
  **Claude**: in `_native_options(..., session=)` a refused `mcp__ak__<name>` leaves
  `allowed_tools` (the application's own entry included), joins `disallowed_tools` once, and the
  one `PreToolUse` hook denies it with the reason ahead of its approval and resume branches. Only
  the tools the adapter serves are gated.
  **Three rules every gate follows.** (1) What a run can reach is declared under the agent it
  started with, because the run's filter is that agent's: handoff targets and agents used as
  tools (OpenAI), sub-agents, workflow nodes and agent tools (ADK), the coworkers of a delegating
  agent (CrewAI). (2) A framework's own control-flow tools are not gated: no agent declares
  them, and refusing them would stop a run from moving (ADK's `TransferToAgentTool` and
  `SetModelResponseTool` and, where the SDK has it, `FinishTaskTool`, CrewAI's `BaseAgentTool` delegation tools; an OpenAI handoff is not a
  function tool at all). (3) A gate that changes a native object or a process-wide list is put
  in place only when an `authorization` block is configured (`Runtime.access_gate()`).
  **ADK** (`GoogleADKToolGate`): `before_tool` is a `before_tool_callback` put first on every
  `LlmAgent` that `agents(root)` reaches (the walk `get_tool_names` shares: agents used as tools,
  the nodes of a workflow and of one nested in it, each level of `sub_agents`; a workflow keeps
  copies of its agents, so inspect `agents(workflow)`, not the objects handed to it). It returns
  `{"error": reason}`, which ADK gives the model as the call's result. The run is found through
  `tool_context.state["ak_tool_context"]`, which an `AgentTool`'s nested run inherits; no id
  means no run of ours (not gated), an id that cannot be fetched refuses the call. A bare
  callable is declared under the name of the `FunctionTool` ADK wraps it in. ADK's live flow
  calls the same callbacks.
  **CrewAI** (`CrewAIToolGate`): two hooks in CrewAI's process-wide lists, registered once from
  `CrewAIModule.load`. `before_tool_call` returns `False` to block; `after_tool_call` returns the
  reason, which replaces CrewAI's own blocked-by-hook line because CrewAI runs after hooks for a
  blocked call. A hook gets the sanitized name a tool is served under (`sanitize_tool_name`), so
  the call is decided by the declared name of the tool on the context (`context.tool.name`), and only
  without one matched to the declared name that sanitizes to it (more than one: refused as
  ambiguous). The before hook is inserted first in CrewAI's global list, the after hook appended
  last. The hooks never raise: CrewAI lets a call through when a hook fails, so a failure refuses
  the call.
  **LangGraph** (`LangGraphToolGate`): a compiled graph cannot be changed, so the gate is inside
  the tools `LangGraphToolBuilder.bind` makes: each function is wrapped (`functools.wraps`, so the
  schema is unchanged) and the tool marked `metadata={"ak_gated": True}`; the wrapper returns the
  reason. `tool_nodes(graph)` covers compiled subgraphs (`get_subgraphs(recurse=True)`), for
  `get_tool_names` and for `ungated_tool_names`, which names every unmarked tool instance in every
  node (a native tool sharing a bound tool's name is still named); under the block
  such an agent does not load (Q12). An interrupted tool runs again on resume, so it is asked again.
  **smolagents** (`SmolagentsToolGate`): `forward` wrapped on each tool instance (marked
  `__ak_gated__`) under the block, at wrap and in `attach_tool`; managed agents are walked
  (`agents`), `final_answer` and managed-agent calls left alone; a code agent whose
  `python_executor` is not a `LocalPythonExecutor` is not wrapped and is ungated as a whole. The
  local executor runs the model's code on a `timeout` worker thread that drops context variables,
  so `carry_the_run_into_code()` replaces `local_python_executor.timeout`, once for the process and
  under the block, with one that runs the code in a copy of the caller's context.
  **Realtime**: no pool-side check. `RealtimeConnection.publish_principal` publishes the room's
  filter (`_room_tool_filter`: the intersection of every participant who has spoken, the lowest
  level, no tool while one holds no level; a participant the authorizer raises for is kept in
  `_unanswered` with a `tool gate failed: <type>` reason, the room is offered nothing while any is
  unanswered, whoever speaks, and that participant's next input asks again once
  `RETRY_PAUSE_SECONDS` (1 s) have passed, since every audio chunk is an input), and the gates on the
  native agents act on it (ADK's live
  flow calls `before_tool_callback`; OpenAI's realtime session asks `is_enabled` per call and answers
  a denied tool `Tool <name> not found`). **Provider-run tools**: `Agent.provider_tool_names()`
  (OpenAI hosted tools, ADK tools with no function declaration, Claude Code built-ins and
  other MCP servers) is logged once per agent by `validate_configuration`, never refused.
- **Protocol surfaces** (iteration 20). Each answers for the caller in its own protocol's terms,
  and a hidden agent is never told apart from one the surface does not serve.
  **MCP** (`api/mcp/akmcp.py`): every agent tool is registered with
  `auth=MCP._visible_to_the_caller(descriptor)`, an `async` FastMCP `AuthCheck` that reads the
  request's token and asks `gate.visible_async` at each request; FastMCP leaves a tool whose
  check fails out of `tools/list` and answers a call to it `Unknown tool`. A reply with a
  refusal status (`Executor.REFUSED_STATUSES`, 403 and 404, from the precheck or the runner) is
  `ToolError("Agent not available")`.
  **A2A** (`api/a2a/`): `A2A._descriptors` keeps the descriptor each card was mounted with and
  everything is decided from it, with no registry read per request. The cards and their
  descriptors are one record: `A2A.reset()` (for tests) drops them together with the executors
  and the client, and a fixture never clears one of them alone. `get_cards(principal)` and
  `card_for(principal, name)` are the caller's catalog and card (`gate.visible_agents` among
  the mounted descriptors, then `gate.narrow`; a narrowed card is a copy without the skills the
  caller is not offered). The card route is the SDK's with a `card_modifier`, so the SDK's own
  `ETag` is over the card as served; the wrapper adds the bare 404 for a hidden agent and
  `Vary: Authorization`. Each protocol route carries `_usable_by_the_caller(agent)`, a
  dependency that asks `authorize_agent_async` before the SDK runs: 404 with the body of an
  unmounted path, or 403 (the a2a-sdk has no permission error, so the executor could not
  answer it). A2A is the one surface whose routes are mounted per agent, so the router itself
  answers a mounted name differently before any check runs (405 for a wrong method, 401 for a
  refused credential, a redirect for a trailing slash). `get_agent_routers()` therefore ends
  with a fallback router: `UnservedA2ARoute`, at `/a2a/{agent_name}/{rest:path}`, claims
  whatever no A2A route served, whatever the method, and answers the bare 404 behind the
  identity dependency; it stands aside without an `authorization` block and for a path with
  nothing after the name. Include that router last, and give any new surface that mounts routes
  per agent the same fallback. **AG-UI** (`integration/agui/handler.py`): `_resolve_agent(agent_name,
  principal)` asks the gate with the descriptor it read, before the streaming check; `/agents`
  is `gate.visible_agents(principal, self._descriptors())`; the bare route does not name a
  default the caller cannot have; both handlers share it. **Realtime** (`realtime/pool.py`):
  `dispatch` catches the refusal of the agent check and calls `_refuse`, which sends the edge
  one terminal error chunk and holds the session back with the reconnect back-off; it is never
  raised, since every audio frame is an input and the queue would retry each. A new surface
  follows the same three rules: ask the gate before committing anything, answer a hidden agent
  exactly as an agent it does not serve, and decide among the agents it serves
  (`visible_agents(principal, descriptors)`) when that set is fixed.
- **The precheck before the queue** (`pipeline/request_handler.py`, iteration 19):
  `RestHandler._availability_refusal(body)` asks `ensure_agent_available(body.agent,
  body.principal, surface=body.surface)` in the registry-wide form, off the event loop, and
  returns the status and message the runner would have answered; `_reject_unavailable` raises it
  as `HTTPException(status, detail={"error", "session_id"})`, and `RestHandler.request` (the A2A
  and MCP path) returns it as a `QueuedReply`. It runs once per request, before a file is
  offloaded or anything is enqueued (`RequestHandler.run_chat`, and `_enqueue_and_wait` unless
  its caller asked: `admitted=True`). Two requests are left to the runner, which asks in any
  case: one naming no agent, and a named agent when this process's registry knows no agent at
  all, so a split deployment whose accepting process loads no agent module and shares no registry
  keeps enqueueing. A handler that asks earlier itself overrides `_reject_unavailable` so the
  registry is not read twice (`ThreadRequestHandler` asks before its first thread write).
- **Declared tiers**: `SystemTool.tier` is what the static backend applies when a policy's `tiers`
  names no other. Every sandbox tool and all five schedule tools are `write`, as are `write_kb` and
  `update_agui_state`; everything else keeps the `read` default. A new system tool that changes
  anything outside the conversation declares `tier=AccessLevel.WRITE`.
- **Credentials** (`identity/credential/`, #603 phase F, iteration 24; spec section 5 and
  refinement 23). `CredentialStore` (`store.py`) keeps one value per key until it expires, and the
  **store encrypts**: `put(key, value, expires_at)` refuses an `expires_at` that has passed
  (`ValueError`) and seals the value with its `CredentialCipher` (AES-GCM, a fresh 12-byte nonce
  prefixed, the store key as associated data), `get` opens it (`CredentialError`,
  `identity/errors.py`, for a value under another key or reference, or changed), and `delete` /
  `clear` remove; `touch(key, expires_at)` extends a live entry without reading it and never revives
  one that expired or was deleted. A backend implements only `_write` / `_read` (None for missing or
  expired) / `_touch` (one step: a class-level lock in memory, `EXPIRE` on Redis and Valkey, a
  conditional `update_item` on DynamoDB) / `_remove` / `_clear` over ciphertext, so no caller handles
  ciphertext. `shared` (class attribute,
  default `True`) makes the base constructor refuse a store without a cipher (`AKConfigError` naming
  `identity.credentials.encryption_key`), a bring-your-own one included; `InMemoryCredentialStore`
  (`shared = False`, a class-level dict, expiry checked on read) is the one that may run keyless,
  keeping plaintext in memory with one warning. `RedisCredentialStore` / `ValkeyCredentialStore`
  over `_RedisLikeCredentialStore` write value and expiry in one `SET ... PX`
  (`_RedisLikeDriver.set_with_expiry`, new beside `rpush_with_expiry`), under `ak:cred:`;
  `DynamoDBCredentialStore` keeps `credential_key`, `value`, `expires_at` (checked on read, since
  DynamoDB's TTL removes items late) and `expiry_time` (rounded up, for that TTL), and reads with
  `DynamoDBDriver.get(..., consistent=True)`, since another process wrote it a moment earlier. Neither driver has
  a store-wide TTL, and the config blocks refuse one. `CredentialCipher.from_config` reads the key
  named by `encryption_key` through `SecretManager`, decodes base64url strictly and requires 32
  bytes, never quoting the value; None without a key. `CredentialStoreFactory.create(credentials)`
  builds the cipher, then `in_memory` / `redis` / `valkey` / `dynamodb` from explicit settings (a
  shared type without its block is an `AKConfigError`, the registry's rule), else a dotted path
  through `CredentialStore.from_config(store_config, cipher)`. `CredentialStoreFactory.is_shared(store)`
  answers without building: False for `in_memory` (short name or dotted path), a dotted class's `shared`.
  **Retention, exchange and the broker** (iteration 25, refinement 24). `CredentialManager`
  (`manager.py`) is the process's store and exchangers, built once (`get()` None without the block,
  `reset()`), and owns the lifecycle. `retain(principal, credential, connection=False)` keeps the token
  under a fresh `uuid4().hex` reference until `min(exp, now + inbound_ttl)` (a connection's under
  `conn:<hex>` until `exp`, else `now + inbound_ttl`, not renewed), returns the principal with
  `credential_ref`, keeps nothing for the anonymous principal or an expired token, and on a store failure
  logs (no token) and returns the principal unchanged. `release` deletes a run's reference, `forget` a
  `conn:` one (a failed delete logs the error's type only), `release_for` is the never-raising
  classmethod, and `release_unclaimed` (async) and `released_on_error` (an async context manager) are
  what a surface uses for a request it answers without a run: the pipeline router wraps everything
  before the send to the queue, the direct REST and thread routes release once the in-process reply is
  in (`AgentRESTRequestHandler._reply`) or the stream never starts (`_stream_reply`), and AG-UI's
  `_run` (direct and queued) before its hand-off. Only a `422` (FastAPI refuses the body after the
  dependency ran) or a request that changes a record without a run leaves an entry to its TTL. **Retention is explicit at each surface**, never inside authentication: the identity
  dependency (HTTP requests that can start a run: REST, A2A, AG-UI, threads), the MCP
  executor (each tool call, from the verified access token's token, deleted once the reply is in and
  left to the runner on a timeout; never `AKTokenVerifier`, which FastMCP asks on every HTTP request of
  a session), the pipeline WebSocket gateway and the CLI (both for the connection, forgotten
  when it ends). On AWS (iteration 25b, refinement 25): the Lambda REST router retains where a run
  starts (`_send_to_queue`, `_handle_agent_chat`) from the event's own `Authorization` header, never in
  `_parse_body` (a poll) and never in the authorizer, whose result is cached per token, and the direct
  route releases in a `finally` (a request refused before its run keeps nothing); the Lambda and ECS
  `$connect` handlers retain for the connection (forgetting it again when the connection row cannot be
  written), and `AWSWebSocketHandler.on_disconnect` forgets for both. `renew(principal)` keeps a `conn:` credential whose principal has no `exp` another `inbound_ttl`
  through `CredentialStore.touch` (so an expired or forgotten one stays gone, even when a disconnect in
  another process races the frame; never raising), so any process renews it: the pipeline gateway's
  `_dispatch`, the Lambda frame's `_connection_principal` and the ECS `build_route_context` (via
  `renew_for`) call it on every frame, and the CLI before each prompt's run. `forget_for` and
  `renew_for` are the never-raising classmethods. The serverless runners release in `process_message`'s
  `finally`. `CredentialManager.require_shared_store(config, where)` refuses a store that is not shared
  (`CredentialStoreFactory.is_shared`) wherever one process keeps and another reads: a broker transport,
  the queued Lambda router, the Lambda connection routes, the ECS WebSocket API.
  **Release**: `Runtime.run` / `Runtime.stream` call `release_for` off the loop in their `finally`
  (after a gate refusal too); `AgentRunner.process` in its `finally`, reading the body principal only
  when it names a `credential_ref`, so a redelivered message finds none. `AgentRunner._validate_credential_store`
  (from `AgentRunner.run` and `IOHandler._validate_topology`) refuses an `in_memory` store on a broker,
  through `require_shared_store`. `AgentRunner._build_credentials()` then builds the capability
  (`CredentialManager.get()`) before the worker takes a message, so a missing encryption key or
  default client secret stops it at startup; the GCP agent runner calls both too.
  `TokenExchanger(config)` (`exchange.py`) keeps `audience` and `scopes`, and `cacheable` (class
  attribute, True) says whether the broker may cache what it issues. Its one method is
  `exchange(inbound, audience, scopes, actor, agent)`: `agent` is the `AgentIdentitySpec` of the run's
  agent (its subject always set, and the client it exchanges as when its descriptor declares one), so
  an exchange can be made as the agent. `issued_to(agent)` says which client a token is issued to
  (the agent's `client_id` by default), and `issued_by()` where and how (empty by default; for
  `rfc8693` the endpoint and the token types); the broker keys its cache by both.
  `PassthroughTokenExchanger` (warns
  at construction, `cacheable = False`) forwards the inbound token, expiring at `min(exp, now + inbound_ttl)`.
  `RFC8693TokenExchanger` (`rfc8693.py`, spec 10.7, the `auth` extra for `httpx`) is OAuth 2.0 Token
  Exchange at the entry's `rfc8693.token_endpoint`: a form with the inbound credential as
  `subject_token`, the audience and the scopes asked for, and no `actor_token`. It asks as the agent's
  own client (`identity.client_id`, the secret named by `identity.client_secret_key`), else the
  entry's default client; an agent that declares half a client, or none where the entry names no
  default, is refused with `CredentialError` and nothing is sent (read by presence: an empty id
  or secret key is a declared client, never the default). Secrets are read through
  `SecretManager` per exchange (the default client's once more at startup). `basic` client auth
  form-encodes the id and the secret before Base64 (RFC 6749 section 2.3.1, which Keycloak decodes),
  `post` puts them in the form. The token expires by a finite `expires_in`, else its own `exp`, else
  now (never cached). The answer is held to what was asked: an `issued_token_type` other than the
  one requested, or a token presented as anything but `Bearer` (`N_A` only when something else than
  an access token was asked for), is a `CredentialError`. A refusal carries the endpoint's `error`
  code only when it looks like a code and shares nothing with what was sent (no credential inside it,
  it inside none, no run of 8 characters in common), else the HTTP status; the description goes to the debug log with the token and the secret
  struck out in every form they travelled in. One synchronous `httpx.Client` is kept, with no
  cookies, and asked on a worker thread; no redirect is followed.
  `_ExchangerConfig` requires the `rfc8693` block for that type and refuses it under any other (the
  default type forwards the user's token).
  `TokenExchangerFactory.create(config, inbound_ttl)` builds `passthrough` and `rfc8693` (the second
  behind `require_extra("auth", ...)`), refuses the reserved `entra_obo` and
  `id_jag`, builds a dotted path with its entry, and `create_all` keys by audience (duplicates refused);
  `IssuedToken` hides its token from `repr`. `CredentialBroker` (`broker.py`, no cipher):
  `token_for(audience, scopes=None)` raises `CredentialError` for no store ("not configured", or
  "unavailable" when `for_run` could not build the manager), a run without `credential_ref`, no
  exchanger, an inbound entry that is gone (read before the cache, so a released or expired run is
  served nothing), a failed exchange (type only, never the token) or an unreachable store; when the
  exchanger is `cacheable` it caches issued tokens under `cred:issued:<sha256 of [subject, provider,
  namespace, agent_id, the exchanger's `issued_to` and `issued_by`, audience, sorted scopes, sha256 of the inbound credential]>` until 30 s before
  expiry. It hands every exchange the agent's identity, a copy whose `subject` falls back to the agent
  id (`for_run` and `CredentialManager.broker` take `identity`). `ToolContext.credentials`
  is `CredentialBroker.for_run(principal, descriptor.id, descriptor.identity)` and never raises.
- **Contract suites** (imported from test code only): `identity/provider/testing.py` has
  `IdentityProviderContract` (fixtures `provider`, `valid_credential` as `(credential, expected
  fields)`, `invalid_credentials`) and `RoleMapperContract` (`mapper`, `cases`);
  `identity/authz/testing.py` has `AuthorizerContract`, which states one policy (`GRANTS`, `TOOLS`,
  over `DESCRIPTORS`) and a set of principals and asserts what each may do, so a new backend
  overrides the `authorizer` fixture with one holding that policy; `identity/credential/testing.py`
  has `CredentialStoreContract` (override `make_store`, a function from a cipher to a store over one
  shared backend) and `TokenExchangerContract` (override `exchanger` and `inbound`, and `agent` for an
  exchanger that reads the agent's client). The `static_identity` fixture
  in `tests/conftest.py` installs a recording static provider on `IdentityProviderFactory.get`.
- **Exports**: `agentkernel.identity` resolves lazily (PEP 562): `IdentityProvider`,
  `RequestContext`, `AuthenticationError`, `IdentityProviderFactory`, `RequestAuthenticator`,
  `StaticIdentityProvider`, `OIDCIdentityProvider`, `JWKSCache`, `CognitoIdentityProvider`,
  `EntraIdentityProvider`, `FirebaseIdentityProvider`, `RoleMapper`, `MappingRoleMapper`,
  `MappedIdentityProvider`, `RoleMapperFactory`, `Authorizer`, `AuthorizerCapabilities`,
  `Decision`, `AuthorizerFactory`, `StaticAuthorizer`, `CredentialError`, `CredentialCipher`,
  `CredentialStore`, `CredentialStoreFactory`, `InMemoryCredentialStore`, `CredentialManager`, `CredentialBroker`,
  `TokenExchanger`, `IssuedToken`, `PassthroughTokenExchanger`, `TokenExchangerFactory`.

### Configuration (`_IdentityConfig` in `config.py`)

```yaml
identity:                      # optional: absent means every request is anonymous and headers are ignored
  provider:
    type: oidc                 # oidc | cognito | entra | firebase | static | a dotted path to an IdentityProvider
    issuer: https://<tenant>.<region>.auth0.com/   # required by oidc; derived by cognito, entra and firebase
    audience: <the API identifier of your API>     # required by oidc
    jwks_uri: null             # discovered from the issuer when omitted
    algorithms: [RS256, ES256] # empty, none, unknown or symmetric (HS*) is an AKConfigError
    leeway: 30                 # seconds of clock skew on exp and nbf
    required_claims: []
    claims:
      subject: sub
      groups: https://<your namespace>/roles       # a claim name, or dotted segments (realm_access.roles)
    cognito: {region: eu-west-1, user_pool_id: ..., token_use: access}
    entra: {tenant_id: ...}
    firebase: {project_id: ...}
    static:
      principals:
        ALICE_TOKEN:           # a secret key resolved through the secret capability, never a value
          subject: alice
          kind: user
          groups: [ops]
          claims: {}
  role_mapper:                 # optional; absent leaves only a static entry's own roles
    type: mapping              # or a dotted path to a RoleMapper
    pass_through: null
    mapping: {ops: [admin]}    # group name, or a value of a listed claim -> roles
    claims: []                 # claim paths looked up beside the groups; only groups by default
authorization:                 # optional: absent means nothing is restricted
  type: static                 # static, or a dotted path to an Authorizer
  static:                      # the static authorizer's policy; required by type static
    grants:                    # subjects and agents take one entry or a list
      - {subjects: role:admin, agents: "*", level: admin}
      - {subjects: [group:support, authenticated], agents: [support-triage, tag:frontline], level: read}
    tools:                     # one entry per agent
      - agent: support-triage
        tiers: {create_ticket: write, refund: admin}   # unlisted: the system tool's own tier, else read
        allow: null            # when set, the only tools offered
        deny: [delete_ticket]  # refused at every level
```

Auth0, Keycloak and Okta are `oidc` blocks (the one above is an Auth0 tenant: the issuer with its
trailing slash, the API identifier as the audience, the namespaced roles claim an Action sets).
The example tests seed the static credentials through the environment (`ALICE_TOKEN`/`BOB_TOKEN`,
`DEMO_TOKEN`, `DEMO_AUTH_TOKEN`); see `examples/aws-serverless/openai-auth` for the static and
Auth0 configurations side by side.
Each provider, authorizer and the downstream credentials have an example of their own:
`examples/api/identity/*` and `examples/api/authorization/*` run in the e2e tier
(`.github/test-config.yaml`, the container ones skipping without docker), and the cloud providers'
(`aws-serverless/openai-cognito`, `azure-containerized/openai-entra`,
`gcp-containerized/openai-firebase`) in the weekly tier. Behind GCP API Gateway the caller arrives in
`X-Forwarded-Authorization`, which `examples/gcp-*/openai-auth` verify with a dotted-path
`OIDCIdentityProvider` subclass.

## Knowledge Bases (`ak-py/src/agentkernel/knowledgebase/`)

Pluggable storage backends agents retrieve from and persist to as tools. Each backend declares what
it honestly supports, and both the ABC and the agent's tool set route on that declaration. To add a
backend, use the `ak-dev-new-knowledgebase-integration` skill.

- **`KnowledgeBase`** (`base.py`): the ABC. Only three members are abstract: `backend_name`,
  `connect()`, `get_description()`. Five operations are optional and each raises
  `KnowledgeCapabilityError` unless the backend declares it: `search(query, limit)`,
  `query(statement, limit)`, `fetch(ids)`, `browse(path, limit)`, `write(records)`. There is **no
  `read()`**: every member is a declared capability, never a router over the others, and the rule that
  lets one agent tool serve every backend lives in `KnowledgeBuilder.read_kb`. `schema()`,
  `add_schema()`, `_derived_schema()`,
  `format_results()`, `close()` and the static `validate_capabilities()` come from the base;
  `schema()` writes `capabilities` last and unoverridably.
- **`KnowledgeCapabilities`** (`model.py`): the per-instance declaration — `kinds` (open taxonomy),
  `search`/`search_mode`, `query`/`query_language`, `fetch`, `browse`, `writable`, `derives_schema`.
  `__init__` rejects a declaration that reaches nothing, or `query` without a `query_language` (and the
  reverse). `KnowledgeMetadata`/`KnowledgeRecord` document the record shape and are never validated —
  `Record = Mapping[str, Any]` stays the annotation.
- **Errors** (`errors.py`): `KnowledgeError` base; `KnowledgeCapabilityError` (an undeclared operation,
  deliberately *not* a `NotImplementedError`); `KnowledgePathError` (a path escaping a store namespace).
- **`KnowledgeBuilder`** (`knowledgebuilder.py`): wraps one or more `KnowledgeBase` instances and
  `build(writable=True)`s plain-function tools for binding via a framework's `ToolBuilder`. Three are
  always emitted (`get_schemas`, `read_kb`, `get_all_kb_descriptions`), `write_kb` joins them at index 2
  unless `writable=False`, and up to three more are appended on their gates: `fetch_kb` (any backend
  declares `fetch`), `browse_kb` (any declares `browse`), `search_kb` (any declares `search`).
  `write_kb` is the exception to *capability* gating: the original four are a compatibility promise, so
  a registered backend declaring `writable=False` is refused per call rather than hiding the tool —
  `writable=False` answers the different question of whether this agent may write at all. `read_kb`
  owns the routing rule (`query()` when `query` is declared, `search()` otherwise). It also resolves
  `semantic_map` placeholders in queries, browse paths and each comma-separated `fetch` id segment.
- **Config-driven OKF** (`okf/roles.py`, `okf/capability.py`, `okf/prompts.py`, `okf/tools.py`): an
  optional `okf` block names bundles and, per bundle, the agents that `consumer`/`producer`/`curator`
  them. `OKFCapabilityManager` (`get()`/`reset()` singleton, None when the block is absent) is the
  **only** reader of that block and resolves it to stores, one shared `OKFManager` per database, and a
  per-agent `KnowledgeBuilder` holding only that agent's databases — which makes read scoping
  structural rather than checked. `OKFToolFactory.get_tools(agent_name)` is reached from one branch in
  `SystemToolFactory.get_all`, deliberately **not** through `_agent_allowed` (OKF's scoping is per
  `(agent, database)`, and the block has no `agents` field). Write permission is the one thing checked
  at call time, in a `write_kb` wrapper. The role vocabulary never leaves `okf/`: this introduces no
  generic role or permission framework. Construction is lazy — `get_tools` walks no store.
- **Storage axis** (`store/`): `DocumentStore` (`store/base.py`) is bytes at paths, owning path
  containment for every caller; `LocalDocumentStore` (`local.py`, probes writability) and
  `S3DocumentStore` (`s3.py`, declares it, needs `boto3`). `DocumentStore.from_uri()` resolves a bare
  path, `file://`, `s3://bucket/prefix`, or `python:pkg.mod.Class`.
- **`DocumentKnowledgeBase`** (`document.py`): the abstract middle tier for backends addressed by
  document path. Holds the store, folds `store.writable` into the declaration with `and` so the more
  restrictive side wins, and maps a missing document to `None` rather than an exception.
- **Backends**: `ChromaManager` (vector, `chroma.py`, declares `search`+`writable`), `Neo4jManager`
  (graph, `neo4j.py`, declares `query`/`cypher`+`writable`), `StarburstManager` (read-only SQL via
  Trino, `starburst.py`, declares `query`/`sql` and `writable=False`; its Trino schema attribute is
  `db_schema`, not `schema`, which would shadow the method) — each behind an optional extra
  (`chromadb`, `neo4j`, `trino`) and deliberately **not** exported from `knowledgebase/__init__.py`,
  because each imports its SDK at module import. `OKFManager` (`okf/`) is the document backend: an Open
  Knowledge Format bundle over any `DocumentStore`, declaring `search` (lexical), `fetch`, `browse`,
  `writable` and `derives_schema`, with `OKFParserUtil`/`OKFConcept` in `okf/parser.py`/`okf/model.py`.
  It needs no extra — `pyyaml` is core.
- **Exports** (`__init__.py`): PEP 562 `_LAZY_EXPORTS` with a `TYPE_CHECKING` mirror, so importing the
  package pulls no optional SDK. The reusable `KnowledgeBaseContract` / `DocumentStoreContract` live in
  `knowledgebase/testing.py` — next to the ABC they constrain, like `sandbox/testing.py` and
  `pipeline/testing.py`, and kept out of the lazy export map because they import `pytest`.

## Sandbox (`ak-py/src/agentkernel/sandbox/`)

Config-driven, pluggable code execution: agents run code, shell commands, and file operations in
an isolated, permission-bounded environment. Enabled via a `sandbox` block in `config.yaml`;
inert when disabled. To add a provider, use the `ak-dev-new-sandbox-provider` skill.

- **`SandboxProvider` / `Sandbox`** (`base.py`): the public ABCs a backend implements. `Sandbox`
  has two abstract methods, `execute_code` (`language="python"`) and `close`;
  `execute_command`/`upload_file`/`download_file`/`install_packages` are optional and raise
  `SandboxCapabilityError` unless the provider declares them.
  `install_packages(packages, ecosystem="python", timeout=None)` raises
  `SandboxCapabilityError(<handle>, "package_ecosystem:<e>")` for an ecosystem the instance does
  not declare. The built-in installing providers delegate validation and argv building to
  `PackageInstaller` (`packages.py`). `SandboxProvider` implements
  `create`/`destroy` (and `attach` when `capabilities.attach` is declared) and declares a
  `capabilities` class attribute.
- **`SandboxCapabilities`** (`model.py`): the honest per-provider declaration (isolation tier,
  shell, languages, files, package_ecosystems, stateful, attach, principal_user, policy_*).
  `package_ecosystems` is the source of truth for installs; a validator derives `package_install`
  from it. Instance overrides go through `capabilities.derive(**update)`, never `model_copy`
  (which skips that validator). On `docker` and `kubernetes`, `languages` is instance-declared
  too: the keys of the provider block's `language_runtimes` (`_SandboxProviderRuntimeConfig`, default
  `{python: [python, -c]}`, `python` required), set in the same single `derive()`; their
  `execute_code` execs `[*language_runtimes[language], code]`. `ec2_ssm` instead feeds the code on stdin via a
  collision-safe heredoc (default `{python: [python3, -]}`, each argv reads its program from stdin) so code never
  appears in the shared instance's process list. `daytona` keeps `python` on native `code_run`, always declared
  (`runtime_languages()`; its map defaults to `{}` and needs no `python` key), exec'ing only the other keys,
  `shlex.join`ed. `e2b` declares `languages` (kernels).
  The manager/worker consult it before routing; the worker enforces
  principal and policy **fail-closed** against it (unenforceable + `strict` → `SandboxPolicyError`).
- **`SandboxPermissionGuard`** (`permission.py`): decides what a profile **permits**, from the
  request's own `SandboxPolicy` (`languages` for `execute_code`, `package_install` for
  `install_packages`), never from `AKConfig` or capabilities. A denial raises
  `SandboxPermissionDeniedError` after exactly one audit `WARNING` on `ak.sandbox.broker`. It runs
  authoritatively in `BrokerWorkerCore` and, as defence in depth, in `ExecutionManager` before
  session resolution (with package-spec validation), so a denied request has no side effects.
  Not permitted (`SandboxPermissionDeniedError`) and not supported (`SandboxCapabilityError`)
  stay separate.
- **`ExecutionManager`** (`manager.py`): process-wide singleton (like `ConversationThreadManager`).
  Resolves the workload **profile** → provider, owns sandbox **sessions** (nv_cache registry,
  namespace-isolated per OAK session; `per_call`/`per_session`/`per_runtime` scopes), and records
  promoted tasks. `ExecutionManager.get()` returns `None` when disabled.
- **`SandboxProviderFactory` / `ExecutionBrokerFactory`** (`factory.py`): the #541 house pattern:
  built-in short names are `if/elif` real-import branches listed in `_BUILTIN_PROVIDER_NAMES`; a
  dotted-path `type` resolves via `resolve_dotted` (bring-your-own). Providers: `local_subprocess`
  (no isolation), `docker` (container), `kubernetes` (pod per sandbox; RBAC impersonation for
  user identity), `e2b` (micro-VM), `daytona` (cloud container), `ec2_ssm` (attach-only), `boxd` (micro-VM machine per sandbox). Broker
  flavors: `thread` (default, dedicated loop thread), `embedded` (inline/synchronous), and
  `queue` (#503, transport-backed, below); `BrokerWorkerCore` is the shared engine.
- **The `queue` broker flavor** (#503: `broker/queue.py`, `broker/queue_worker.py`,
  `broker/wire.py`): `QueueExecutionBroker` (client) sends `BrokerWireCodec`-encoded requests
  over the `sandbox.broker.queue` block's INPUT queue (`group_id = sandbox_session_id` carries
  the per-session serialization across a worker fleet) and bounded-polls the shared
  `sandbox.broker.response_store` (`wait=None` is bounded by `wait_timeout` on this flavor;
  destroys are fire-and-forget). `QueueBrokerWorker` (public export) hosts two `ConsumerLoop`s:
  the request loop executes via `BrokerWorkerCore`, truncates oversized results at
  `inline_payload_max_bytes`, and queues the ready-to-store record on the OUTPUT queue; the
  output loop persists it verbatim and maintains the idle-sweep inventory (a third task sweeps
  idle managed sandboxes via the response-store key-scan capability). Recovery is
  wait-then-`check_sandbox_task`, which returns the bounded outcome captured on
  `SandboxTask.result_summary`; there are no completion events and no agent re-invocation.
  **Coupling amendment**: these three modules may import
  `pipeline.envelope`/`transport`/`consumer`/`thread_runner`/`response_store` (all core-only
  imports); the rest of `sandbox/` keeps the #494 core-only rule.
- **Agent surface**: `tools.py` provides eight system tools, plus `install_packages` when any
  profile's policy sets `package_install` (attached via `SystemToolFactory` when enabled, optionally
  scoped to `sandbox.agents`); `hooks.py`'s `SandboxPreHook` ingests
  task-completion events (the third system pre-hook). `principal.py` maps the run to a
  `SandboxPrincipal`: the default `AgentPrincipalResolver` resolves an authenticated run
  (`session.get_principal()`) to `user` mode with the caller's subject and groups, and an anonymous
  or shared-channel run (`Principal.is_shared_channel`: a `messaging:` or `realtime:` sender, whose
  subject is a platform id) to `agent` mode, so a `user`-mode profile fails closed for messaging and
  realtime runs and a profile with `identity.mode: user` needs no custom resolver for an authenticated caller;
  `principal_resolver` (dotted path) overrides it. `ExecutionManager._resolve_principal` holds
  whatever a resolver returns to the profile: a `user` principal under an `agent`-mode profile
  becomes the agent's own, so `ec2_ssm` keeps its default chain and `kubernetes` never
  impersonates the caller; a sessionless operation passes `session=None` to the resolver. `testing.py` ships
  `FakeSandboxProvider` and the reusable `SandboxProviderContract`.

## Queue Execution Pipeline (`ak-py/src/agentkernel/pipeline/`)

The #495 pipeline: every chat request on a server surface travels Request Handler → Input Queue →
Agent Runner → Output Queue → Response Handler. Spec set: `docs/specs/495-onprem-kubernetes/`.
Each stage emits a `TraceStage` line at the `TRACE` level with the request's `request_id` (#911, `core/logger.py`), so a
new request handler, runner or response handler (pipeline, Lambda or ECS) adds the trace calls for the stages it owns.
Phase A (shipped): the package, the `in_memory` transport, and the single-process topology.
Phase B (shipped): the `sqs`, `kafka`, and `nats` transports, the two-process topology, and the
public-interface cleanup that makes `pipeline.transport` the only public queue API.
Phase C (shipped): the `nats` (JetStream) transport, with client-side partitioned
subjects/consumers and a runnable two-process example at `examples/transport/nats`;
gateway-tier WebSocket delivery (`ws/`, below); the `ak-deployment/ak-k8s` Helm chart
(io-handler + agent-runner + optional ws-gateway Deployments; dev/baremetal/EKS flavors as
values files over one set of templates; NACK/Strimzi CRs for declarative broker objects; KEDA
queue-depth autoscaling) with its end-to-end example at `examples/k8s/openai-queue-mode`; and
the cross-cutting CI: the live-broker `QueueTransportContract` job in `test-reusable.yaml`
(`tests/test_transport_contract_live.py`, env-gated) and the per-flavor kind chart smoke in
`chart-test.yaml`.
#886 (shipped): the `pubsub` (Google Cloud Pub/Sub) transport (`transport/pubsub.py`): ordering keys
for per-session order, the envelope in the message data (attributes are capped at 100 x 1024 bytes),
receive counts, dedup and an acked-message memory in the bookkeeping store (`_DeliveryLedger`, shared
by both receive paths), a pull consumer with held batches and a `_LeaseKeeper` thread, and
`PubSubPushReceiver` for push subscriptions (`PubSubTransport.create_push_receiver`). On GCP the
`ak-gcp` modules default to queue mode: `CloudRun.run()` is the edge, and the agent runner is a
private Cloud Run service Pub/Sub pushes to (`CloudRunAgentRunner.run()`); spec set
`docs/specs/886-gcp-queue-mode/`.

Azure (#887, shipped): the `servicebus` transport (session queues, managed identity, `azure` extra) and
`queue_mode` in `ak-azure/containerized` (edge + KEDA-scaled agent runner Container Apps). Its live contract
runs weekly from `examples/azure-containerized/openai-queue-mode/servicebus_contract_test.py`, not in
`test_transport_contract_live.py`. No Helm wiring.

| Module | Contents |
|---|---|
| `envelope.py` | `QueueMessage` (`body`, `attributes`, `group_id`, `dedup_id`, `receive_count`, `message_id`, `native` excluded from serialization) + attribute constants `ATTR_REQUEST_ID`/`ATTR_USER_ID`/`ATTR_ENDPOINT_URL`/`ATTR_STATUS_CODE`/`ATTR_PROTOCOL`; `QueueMessage.protocol_of(attributes)` (non-empty `str` only, the `integration_of` rule) is the single reader of `ATTR_PROTOCOL`, so the runner side never imports the REST layer that stamps it (#780); `QueueName` (INPUT/OUTPUT) |
| `transport/base.py` | `QueueTransport` (`send`, `create_consumer` hook, `check_consumer_capacity` startup warning hook), `TransportConsumer` (`fetch`/`ack`/`nack`/`dead_letter`/`close` plus `fetch_wait_slice_seconds`: **one instance per consumer thread**), `QueueTransportFactory` (#541 house pattern; `resolve_type()`: returns the declared `execution.queues.type` — mandatory inside a declared block, since per-component queue coordinates made URL sniffing resolve differently in each process — and `in_memory` when no block is declared; all six built-ins (`in_memory`/`sqs`/`kafka`/`nats`/`pubsub`/`servicebus`) wired; dotted-path BYO supported). `resolve_type`/`create`/`create_consumer` accept an optional explicit `queues_config` block (#503 seam): the sandbox queue broker passes its own `sandbox.broker.queue` block, while `None` keeps the `execution.queues` path byte-for-byte |
| `transport/in_memory.py` | `InMemoryTransport`: process-wide class-level queues; per-group FIFO with at most one in-flight message per group (groupless messages get synthetic groups); `ack_wait` redelivery with exact `receive_count`; `dedup_window`; blocking fetch; `reset()` for test isolation |
| `consumer.py` | `ConsumerLoop`: the generic batch/retry/permanent-failure machinery extracted from `ECSSQSConsumer` (exact log-message parity; `logger` param keeps legacy `ak.ecs.*` logger names) |
| `producer.py` | `RequestProducer`: the public input-queue enqueue seam (`enqueue(body, request_id, attributes, group_id, dedup_id)`) shared by `RestHandler._enqueue_request`, `RestHandler.request` (#780) and `IntegrationProducer` (#524); defaults reproduce the REST envelope exactly |
| `agent_runner.py` | `AgentRunner`/`StreamAgentRunner`: run via `ChatService.process_chat_request`/`process_stream_chat_sync`, passing the body's prebuilt `requests` list through; forward replies with a `STATUS_CODE` attribute, plus the integration return address (`INTEGRATION` and every `reply_`-prefixed attribute, the rule `IntegrationDelivery.is_routing_attribute` owns, #524/#760); `_record_thread_reply` appends the assistant message to a conversation thread when the input message carries the `THREAD` marker, **after** `_send_to_output` (recording first would duplicate the message on a redelivered send) and never raising (the reply is already delivered, so a failing thread store must not re-run the agent), with the thread package imported lazily inside the method as `IntegrationDelivery._outbound_adapter` does; `process` reads **both** `result` and `media_type` off the response body and passes them on, since the label travels beside the result rather than on it and dropping it is what left replayed history unlabelled (#763); `StreamAgentRunner` accumulates the chunk deltas so the reply exists as one thing exactly once, recording nothing for a halted or empty stream; `StreamAgentRunner` delegates a message carrying `INTEGRATION` or `PROTOCOL` (`_wants_single_reply`) to the non-streaming path, since a messaging platform has no streaming consumer and an A2A/MCP caller waits for one whole reply; `RealtimeAgentRunner` sends a `PROTOCOL` message (and its permanent failure) down the base single-reply path instead of the connection pool (#780); `PROTOCOL` is in `_FORWARDED_ATTRIBUTES`, so the reply carries it to the Response Handler; `_resolve_request_metadata` reads `request_id` from the attributes, else from the body (the scheduled-trigger contract), injecting the resolved `request_id`, and the body principal's subject as `USER_ID` (`Principal.subject_of(body.principal)`), back into the attributes; per-chunk dedup suffixes `{dedup}-{receive_count}-{i}`; `StreamAgentRunner` requires `USER_ID` only for `websocket_streaming` on a broker transport (missing → `ValueError`, retried); `run()` dispatches `REALTIME` first, then `is_delta` → `StreamAgentRunner`, and rejects `in_memory` (single-process runs via `IOHandler`) |
| `integration_delivery.py` | `IntegrationDelivery(logger)` (#760): the one definition of integration delivery, shared by the pipeline `ResponseHandler`/`AgentRunner` and the serverless consumers (their copies had drifted). Speaks plain attribute mappings, not `QueueMessage`, because Lambda hands raw SQS records. Return address: `integration_of` (only a non-empty `str` counts), `is_routing_attribute`, `routing_attributes`, `reply_context`. Delivery: `deliver(integration, attributes, body, status_code, session_id)` (status >= 400 → `deliver_error(ERROR_MESSAGE)`, never the internal error; raises on failure so the host retries) and `deliver_permanent_failure`. Callers parse the status (pipeline strict, serverless tolerant). No per-message state; not exported from `agentkernel.pipeline` |
| `response_handler.py` | `ResponseHandler`: a message carrying the `AGUI` attribute is dispatched **before** the mode branch to `_store_chunk`, so an AG-UI run's chunks reach the response store whatever `execution.mode` says (#710 §5); a message carrying the `INTEGRATION` attribute is likewise dispatched before that branch through `IntegrationDelivery` (`deliver`, or `deliver_error` with the adapter's generic `ERROR_MESSAGE` on status >= 400 and on permanent failure), so a platform reply goes to the platform whatever the app's execution mode is (#524); a message carrying `PROTOCOL` is checked next, also before the mode, and always stored as a full record (a permanent failure stores a 500 record through the shared `_store_failure_record`), because an A2A/MCP caller is polling the store whatever `execution.mode` is (#780); otherwise the config pair alone decides (`USER_ID` is not read for routing): `is_websocket` -> WebSocket push, `STREAM_CHUNK` when `is_delta` else `CHAT_RESPONSE` (via `PodPushWebSocketHandler`, targets resolved from the shared connection store); `is_sse` -> chunks to the store's `add_chunk` for SSE; REST modes write records `{session_id, request_id, status_code, body}`; permanent failures deliver error frames/records so clients never hang |
| `request_handler.py` | `RestHandler` (relocated; shim at `deployment/common/rest_handler.py` keeps the `AKConfig` patch target) with three default-preserving seams (`_effective_mode`, `_await_response_record`, `_build_sync_response`); `_response_retry_config` (60 × 1 s without an `execution.response_store` block) and `_await_response_record` (first read straight away, `get_and_delete=True`) are the one wait budget and loop; `request(body, protocol)` (#780) is the chat route's "enqueue, then wait" without the HTTP, for A2A and MCP: it validates (empty `session_id`/`prompt`/`protocol` → `ValueError`, nothing sent; the messages match `ChatService._validate`), enqueues through `RequestProducer` with `ATTR_PROTOCOL` stamped, always waits whatever `execution.mode` is, and returns a `QueuedReply` (`status_code` with missing → 200, `body` kept as the runner built it; `is_error`/`result`/`media_type`/`error`) or raises `ReplyTimeoutError(request_id, retry_count, delay)`; an error status is returned, not raised; the REST routes never stamp `PROTOCOL`; the base polls full records (`get_record`) and honors the stored status for every queue-backed surface, ECS included: `>= 400` → `HTTPException`, `200 < status < 400` → `JSONResponse` (the 202 of a deferred chat), missing → 200; pipeline `RequestHandler`: always queue mode, unset mode → `REST`, SSE bridging from `store.stream` when `is_sse` (`_reject_unroutable` answers 400 unless `_store_can_serve_sse`: chunk-capable, and `shared` or on the `in_memory` transport), multipart route on every transport; on a broker (#871) `run_chat` first runs `_reject_unqueueable_attachments` (a plain-text `data:` URI, multimodal off, a store that is not `store_is_shared`, or a file over `api.max_file_size` → 400 before any side effect; `ThreadRequestHandler.run_chat` calls it before recording) and then `_offload_attachments` (`RequestBuilder` then `AttachmentStorageManager.offload` in `asyncio.to_thread`; the body carries `requests` with `files`/`images` cleared; skipped on `in_memory`, with multimodal off, or with a `schedule`), while an unshared store only warns at startup, and `requires_pipeline` (a queue producer on a bare `RESTAPI.run` app enqueues into a queue no runner drains), inherited by `ThreadRequestHandler` |
| `response_store/` | Relocated family (`base`/`factory`/`redis`/`valkey`/`dynamodb`; shims left at `deployment/common/response_store.py` and `deployment/aws/core/response_store/`) plus `InMemoryResponseStore` (`get_record` exposes `status_code`). **Chunk streaming** (`supports_chunk_streaming`/`add_chunk`/`stream`/`close_stream`) is an optional capability on `in_memory`, `redis` and `valkey` — the redis-likes over one blocking-pop driver method (`blpop`, issued as consecutive 1-second BLPOP slices against a monotonic deadline so a long wait never outlives the client's socket read timeout, #1016), `close_stream` pushing a reserved sentinel because a reader parked in BLPOP is released only by something arriving on the list; `dynamodb` has no blocking read and keeps the base default (#710 §3). **`shared`** is a separate predicate (default `True`, `in_memory` overrides `False`): chunk streaming says the store *can* carry a stream, `shared` says another process can *read* it, and a queue topology needs both — capability alone would pass a process-local store (#710 §2). `ResponseStoreContract` (`response_store/testing.py`) is the reusable conformance suite every chunk-streaming backend subclasses; it deliberately requires no idempotency of `add_chunk` (#710 §8). Optional key-scan capability (`supports_key_scan`/`scan_records`, #503 idle sweep) on all four built-ins, and `ResponseStoreFactory.create` accepts explicit `response_store_config`/`transport_type`/`ttl` (#503 seam; `None` keeps today's `execution.response_store` path) |
| `io_handler.py` | `IOHandler.run(handlers=None, pollers=None, request_handler=None)` (`handlers`: app-mounted REST handlers served alongside the pipeline's own `RequestHandler()`; `request_handler`: **replaces** that one rather than joining it: the seam for a capability that must act on a chat request before it is enqueued, which is how `ThreadRequestHandler` mounts, and refused with `AKConfigError` when it is not a `RequestHandler`, since a direct-execution handler there would answer on the chat route while the agent runner idles beside it; `pollers`: integration `PollerRunner`s, co-hosted as peer threads on `in_memory` only, warned about and not started on a broker transport where they are their own containers): single-process topology (`in_memory`: rest-api + response-handler + agent-runner threads via `ThreadRunner`, co-hosting the gateway handlers in the websocket modes, which requires an `identity` block since the connection is keyed by the subject the provider authenticates; `rest_streaming` serves SSE only; runner selection `REALTIME` -> `RealtimeAgentRunner`, `is_delta` -> `StreamAgentRunner`) vs multi-process (broker: plain-REST rest-api + response-handler; `AgentRunner.run()` and `WebSocketGateway.run()` are their own containers); startup fail-fasts (a `request_handler` that is not a `RequestHandler`, a websocket mode on in_memory without an `identity` block, a broker websocket mode without `websocket_api.push_auth_token` or a shared connection store, broker transport + in_memory/absent response store, `rest_streaming` (SSE) on a broker whose store cannot stream chunks (`supports_chunk_streaming()`) -> `AKConfigError`; since #780 the store check also covers **every** mode, not only REST ones, when `RESTAPI.agent_protocol_surfaces()` is non-empty, because A2A/MCP replies wait in the store), plus `_warn_if_no_agents`: a warning (not an error) when A2A or agent MCP is on but this process registered no agents, since cards and agent tools are built from this process's registry. Carries no scheduling knowledge: the capability validates itself where its routes are mounted. Serves via its own `uvicorn.Server` (`RESTAPI.build_app()` seam) and installs SIGTERM/SIGINT handlers on the main thread: set `shutdown_event`, `server.should_exit`, and `ThreadRunner.shutdown_exit_code = 0` (uvicorn only installs handlers on the main thread, and a container PID 1 with no handler never receives SIGTERM: the containerized e2e hang). `ConsumerLoop` slices fetch waits to <=1 s so drains are prompt |
| `ws/` | The WebSocket Gateway tier (spec §9). `base.py`: relocated `WebSocketConnectionStoreABC`/`WebSocketHandlerABC` (shim at `deployment/common/websocket_service.py`). `registry.py`: `LocalConnectionRegistry`, the gateway pod's own sockets (no TTL; `deliver_to_connection` writes one socket from worker threads via `run_coroutine_threadsafe`). `handler.py`: `PipelineWebSocketHandler`, the native `/ws` route (the `?token=` query parameter authenticated through `RequestAuthenticator.authenticate_token`, a 1008 close for a missing, refused or anonymous result, the connection registered under the principal's subject, dual registry+store registration, chat frames enqueued directly to the transport with `REQUEST_ID`+`USER_ID` only, `CHAT_QUEUED` acks, custom routes via `PipelineWebSocketHandler.register(route)` receiving `{"message", "principal"}`). `endpoint.py`: `PushEndpointHandler`, `POST /internal/push` (the `PostToConnection` analogue; `x-ak-push-token` shared secret, per-connection targeting, 404 = GoneException analogue). `gateway.py`: `WebSocketGateway.run()`, the standalone gateway container main (broker-only: rejects the in_memory transport, naming the co-hosted `IOHandler` topology for local testing, and rejects REST modes; requires an `identity` block, the push token and a shared store). The shared connection store itself is `WSConnectionStore` (`core/session/base.py`), provided per backend by `SessionStore.get_connection_store()` and resolved via `default_connection_store()` in `push.py`. `push.py`: `PodPushWebSocketHandler` (store-lookup delivery: one POST per connection to the owning pod; stale mappings cleaned on 404, all-gone raises for retry) and `pod_endpoint_url()` (`AK_POD_IP` -> resolved host -> loopback; `local` on `in_memory`). Lazy `__init__` keeps fastapi out of Lambda imports |
| `thread_runner.py` | Relocated `ThreadRunner` (shim at `deployment/common/thread_runner.py` keeps `import os` for the `os._exit` patch target) |
| `envelope.py` | `QueueMessage` plus the attribute constants: `REQUEST_ID`, `USER_ID`, `ENDPOINT_URL`, `STATUS_CODE`, (#524) `INTEGRATION` — whose presence marks integration traffic and whose value resolves the outbound adapter — `REPLY_CONTEXT_PREFIX` (`reply_`), `THREAD`, whose presence says the producer already recorded a user message and a reply is owed to that thread, and (#780) `PROTOCOL` (`a2a`/`mcp`), whose presence says a caller is waiting for one whole reply in the response store, whatever `execution.mode` is; deliberately not `reply_`-prefixed, since that prefix means integration reply context |
| `testing.py` | `QueueTransportContract`: reusable transport conformance suite (the `SandboxProviderContract` pattern); subclass it per transport |

Rules that govern the package:

1. **Activation**: `RESTAPI.run()` delegates to `IOHandler` only when **all three** hold: `cls is
   RESTAPI` exactly, no explicit `handlers`, and `resolve_type() == "in_memory"`. Subclasses
   (`AWSWebsocketAPI`) and explicit-handler surfaces (thread handler, custom
   handlers) never delegate; the CLI uses `AgentService` directly. After that branch (and
   outside its `cls is RESTAPI` guard, so subclasses are covered) `RESTAPI.run` raises
   `AKConfigError` for any handler declaring `RESTRequestHandler.requires_pipeline` — the
   messaging-integration webhook host and the pipeline `RequestHandler` family do, because a queue
   producer on a bare FastAPI app would enqueue into a queue no runner drains and the caller would
   still get its 200 (#524). It then calls `RESTAPI.reject_unqueued_protocols()` (#780): A2A
   (`a2a.enabled`) or agent MCP (`mcp.enabled` **and** `mcp.expose_agents`, per
   `RESTAPI.agent_protocol_surfaces()`) on any entry point that starts no runner —
   `RESTAPI.run(handlers=[...])`, `RESTAPI.run()` on a broker, `AWSWebsocketAPI` with no queue — is
   an `AKConfigError`, because their executors only enqueue. With a queue, `AWSWebsocketAPI.run`
   hands off to `IOHandler.run` (#870), which does not refuse them, like any broker IO process. MCP
   serving only the app's own tools runs no agent and is not refused. `build_app` still mounts A2A
   and MCP, since `IOHandler` serves its app; `WebSocketGateway` never mounts them.
2. **Coupling**: `pipeline` imports `core`, `api` and `secret` only (`secret` itself imports only `core`;
   `ws/push.py` resolves the push token through it; api's pipeline imports are lazy: inside
   `run()`, and inside `A2A.get_client`/`MCP.get_client` and the executors for `request_handler`);
   `deployment` imports `pipeline`; `integration/adapter` imports `pipeline`; nothing in
   `pipeline` imports `deployment` at runtime (typing-only imports allowed under `TYPE_CHECKING`,
   which is how `IOHandler` types its `pollers` parameter). **`pipeline` reaches `integration`
   only through lazy in-method imports**, never at module scope: `integration` capabilities carry
   SDKs and optional extras every pipeline process would otherwise pay for. Three sites:
   `IntegrationDelivery._outbound_adapter` (`IntegrationAdapterFactory`; shared with the serverless
   consumers, so a Lambda without integration traffic never imports `agentkernel.integration`),
   `AgentRunner._record_thread_reply` (`ConversationThreadManager`, `ThreadRecorder` — §14.9), and
   `AgentRunner._process_agui` (`AGUIRunEnvelope`, `AGUIState` — #710 §4).
   Same shape as `core/tool.py` reaching the AG-UI state helpers. Neither runner holds the reply
   a paused run produced, so both rebuild it (`AgentRunner._paused_reply`) from the pause keys
   their source carries — the `status: "PAUSED"` response body, or a `run_paused` stream chunk —
   which keeps the recorded content coming from `AgentPausedReplyAny`'s own validator (#607).
3. **Shims preserve patch targets, not just names**: tests patch through old module paths
   (`…thread_runner.os._exit`, `…sqs_consumer.time.sleep`, `…rest_handler.AKConfig.get`): a shim
   must keep those names resolvable (shared module/class objects make the patch reach the moved
   implementation).
4. **Transports never read `AKConfig` in methods**: the factory reads config once and passes
   explicit constructor parameters (same rule as the shared DB drivers).
5. **In-memory parity, honestly**: the `in_memory` transport reproduces queue *semantics*
   (per-session FIFO, bounded retry + permanent-failure hook, dedup, batch fetch) but not
   durability; multi-process REST modes require a shared response store (enforced at `IOHandler`
   startup).

## Shared Database Drivers (`ak-py/src/agentkernel/core/util/driver/`)

The Session, Multimodal attachment, Response Store, and Thread backends share one set of
connection drivers: `RedisDriver`, `ValkeyDriver` (both subclassing `_RedisLikeDriver`),
`DynamoDBDriver`, `CosmosDBDriver`, `FirestoreDriver`, and `S3Driver` (object storage, backing
`S3DocumentStore`; unlike `DynamoDBDriver` it runs no probe on connect, because a bucket-level
probe would demand permissions a read-only bundle prefix does not need). Three rules govern the
package:

1. **Drivers never read `AKConfig`**: all connection parameters are explicit constructor
   arguments; config reading and validation stay in the stores and factories
2. **Drivers own the connection lifecycle** (lazy connect, 3-retry/2s back-off, Redis/Valkey
   ping health-check with reconnect, `socket_connect_timeout=5`, TTL plumbing) plus a generic
   command surface; key schemas, serialization, and data layouts stay in the store classes
3. **Drivers expose their native handle** (`client` / `table` / `table_client` / `collection`)
   for consumers whose data operations exceed the generic surface (e.g. the DynamoDB/Cosmos/
   Firestore thread stores)

`driver/__init__.py` has no eager imports: `redis`, `valkey`, `azure`, and `gcp` extras stay
optional; consumers import the concrete module (`from agentkernel.core.util.driver.redis import
RedisDriver`). Connect/reconnect is serialized by a per-instance `threading.Lock`, so drivers
are safe to share across threads (e.g. response stores under `ResponseHandler`).

## Directory Structure

```
ak-py/src/agentkernel/
├── core/                    # Framework-agnostic abstractions
│   ├── base.py              # Session, Agent, Runner
│   ├── module.py            # Module
│   ├── runtime.py           # Runtime, GlobalRuntime
│   ├── service.py           # AgentService
│   ├── config.py            # AKConfig
│   ├── model.py             # Request/Reply models
│   ├── tool.py              # ToolContext, ToolBuilder
│   ├── hooks.py             # PreHook, PostHook
│   ├── builder.py           # SessionStoreBuilder, A2ACardBuilder
│   ├── registry.py          # AgentRegistry ABC, InMemoryAgentRegistry, AgentRegistryFactory, the registry.agents overlay, AgentDescriptorPage
│   ├── chat_service.py      # ChatService, RequestBuilder, AgentHandler, ResponseBuilder
│   ├── logger.py            # Logging setup
│   ├── util/                # Shared utilities
│   │   ├── factory.py       # resolve_dotted/require_extra/AKConfigError for pluggable-backend factories
│   │   ├── pagination.py    # encode_cursor/decode_cursor/clamp_limit + MAX_PAGE_SIZE: shared cursor pagination for resource listings (threads, scheduled tasks)
│   │   └── driver/          # Shared DB connection drivers (Redis, Valkey, DynamoDB, Cosmos DB, Firestore)
│   └── session/             # Session store implementations
│       ├── base.py           # SessionStore, SessionCache
│       ├── serde.py          # Session (de)serialization helpers
│       ├── in_memory.py
│       ├── redis.py
│       ├── valkey.py          # ValkeySessionStore (requires the `valkey` extra)
│       ├── dynamodb.py
│       ├── cosmosdb.py
│       └── firestore.py
├── framework/               # Framework adapters
│   ├── openai/              # OpenAI Agents SDK adapter
│   ├── crewai/              # CrewAI adapter
│   ├── langgraph/           # LangGraph adapter
│   ├── adk/                 # Google ADK adapter
│   ├── smolagents/          # Smolagents adapter
│   ├── pydanticai/          # Pydantic AI adapter
│   ├── maf/                 # Microsoft Agent Framework adapter
│   └── claude/              # Claude Agent SDK adapter (drives the Claude Code CLI; transcript kept on the AK session via the SDK SessionStore)
├── a2ui/                    # A2UI labelling capability: A2UIPostHook (labels a parsed JSON reply
│   │                        #   `application/a2ui+json`), NoOpA2UIPostHook, A2UIPostHookFactory.
│   │                        #   A capability, not an integration — it adds no surface of its own,
│   │                        #   and it is the only place in src/ that names A2UI. Also answers by
│   │                        #   agent name for surfaces that describe it (#762): A2UIPostHook.scopes
│   │                        #   (the one scoping rule), A2UIPostHookFactory.labels (enabled + in
│   │                        #   scope), EXTENSION_URI (the v0.9.1 A2A extension id) and a2a_data
│   │                        #   (an A2UI object as the binding's one-item list)
│   └── hook.py
├── api/                     # API layers
│   ├── handler.py           # REST API handler
│   ├── http.py              # RESTAPI class (run() delegates to pipeline IOHandler: see activation rule)
│   ├── a2a/                 # Agent-to-Agent server on a2a-sdk 1.2.3, A2A 1.0 only (#762): the SDK's
│   │                        #   create_rest_routes + create_agent_card_routes per agent (no /v1, no
│   │                        #   /{tenant}); executor enqueues via RestHandler.request (#780), sends a
│   │                        #   labelled reply as a data part (media_type + metadata.mimeType), raises
│   │                        #   InternalError on failure; one card per registry descriptor exposed on a2a,
│   │                        #   built by A2ACardBuilder, whichever process hosts the agent
│   └── mcp/                 # MCP server (agent tools enqueue via RestHandler.request, #780)
├── pipeline/                # Queue execution pipeline (#495): see its section
│   ├── envelope.py           # QueueMessage + attribute constants, QueueName
│   ├── consumer.py           # ConsumerLoop: generic batch/retry/permanent-failure machinery
│   ├── agent_runner.py       # AgentRunner, StreamAgentRunner
│   ├── response_handler.py   # ResponseHandler
│   ├── request_handler.py    # RestHandler (relocated; request() is enqueue + wait for A2A/MCP, #780) + pipeline RequestHandler
│   ├── io_handler.py         # IOHandler: single-/two-process topologies + fail-fasts
│   ├── thread_runner.py      # ThreadRunner (relocated)
│   ├── testing.py            # QueueTransportContract (BYO/conformance test suite)
│   ├── transport/            # base.py (ABCs + factory), in_memory.py, sqs.py, kafka.py, nats.py, pubsub.py, servicebus.py, bookkeeping.py
│   ├── response_store/       # base, factory (ResponseStoreFactory), in_memory, redis, valkey, dynamodb
│   └── ws/                   # gateway tier: base.py (WS ABCs), registry.py, handler.py (/ws), endpoint.py (/internal/push), push.py, gateway.py (entry point)
├── deployment/              # Cloud deployment adapters
│   ├── common/              # Shared across Lambda + ECS
│   │   ├── thread_runner.py     # SHIM → pipeline/thread_runner.py (keeps os._exit patch target)
│   │   ├── response_store.py    # SHIM → pipeline/response_store/base.py
│   │   ├── rest_handler.py      # SHIM → pipeline/request_handler.py (keeps AKConfig patch target)
│   │   └── websocket_service.py # SHIM → pipeline/ws/base.py
│   ├── aws/
│   │   ├── serverless/      # Lambda handlers: Lambda, ResponseHandler, ServerlessAgentRunner, etc.
│   │   │   └── core/router/ws_lambda.py  # LambdaWSHandler (renamed from BaseWSHandler): subclasses AWSWebSocketHandler, adds Lambda-event parsing only
│   │   ├── containerized/   # ECS Fargate WebSocket API (queue mode runs the shared pipeline IOHandler/AgentRunner)
│   │   │   ├── core/
│   │   │   │   ├── sqs_consumer.py      # ECSSQSConsumer: extends RawQueueConsumer: SQS poll loop
│   │   │   │   └── api/
│   │   │   │       └── websocket_api.py # ECSWebSocketHandlerBase, ECSWebSocketSystemRequestHandler, ECSWebSocketRequestHandler, AWSWebsocketAPI (extends RESTAPI; queue mode hands off to IOHandler)
│   │   └── core/            # Shared AWS-only: SQSHandler, ResponseStore, websocket_service.py (WebSocketConnectionStore, DynamoDB, AWSWebSocketHandler, API Gateway Management API push, extends WebSocketHandlerABC)
│   ├── azure/               # Azure Functions handler
│   └── gcp/                 # Cloud Run: CloudRun (akcloudrun.py: run() always starts IOHandler, so the edge in queue mode),
│                            #   CloudRunAgentRunner (akagentrunner.py: serves Pub/Sub push deliveries on POST /pubsub/push
│                            #   through PubSubPushReceiver), GCPAuthorizer (akauthorizer.py)
├── integration/             # Integrations (messaging platforms + conversation threads + AG-UI)
│   ├── thread/              # Conversation Thread Support: AgentThreadRequestHandler (direct) and
│   │                        #   ThreadRequestHandler (queue pipeline), ThreadRecorder,
│   │                        #   ConversationThreadManager, models, naming, store/ backends (alias: agentkernel.thread)
│   ├── agui/                # AG-UI protocol surface: AGUIRequestHandler (routes), queue_handler.py
│   │                        #   (AGUIPipelineRequestHandler, queue mode), mapping.py
│   │                        #   (StreamEvent -> AG-UI events), run_input.py (RunAgentInput parsing),
│   │                        #   state.py (shared-state accessors + the state/client-context tools)
│   │                        #   (alias: agentkernel.agui)
│   ├── adapter/             # Messaging-integration seam (#524): base.py (InboundAdapter,
│   │                        #   PollingInboundAdapter, OutboundAdapter, InboundRequest,
│   │                        #   InboundParseResult), factory.py (IntegrationAdapterFactory),
│   │                        #   producer.py (IntegrationProducer), webhook.py
│   │                        #   (WebhookRESTRequestHandler), poller.py (PollerRunner),
│   │                        #   meta.py (shared Meta webhook auth + Send API), testing.py
│   │                        #   (IntegrationAdapterContract). Lazy exports.
│   ├── slack/               # each platform: adapter.py holding its Inbound/Outbound pair
│   ├── whatsapp/
│   ├── messenger/
│   ├── instagram/
│   ├── telegram/
│   ├── teams/
│   └── gmail/               # the only PollingInboundAdapter
├── knowledgebase/           # Knowledge base backends
│   ├── base.py              # KnowledgeBase ABC (3 abstract members, 5 gated operations)
│   ├── model.py             # KnowledgeCapabilities + record TypedDicts
│   ├── errors.py            # KnowledgeError / KnowledgeCapabilityError / KnowledgePathError
│   ├── knowledgebuilder.py  # KnowledgeBuilder (exposes capability-gated KB tools to agents)
│   ├── document.py          # DocumentKnowledgeBase (store composition, writability folding)
│   ├── store/               # Storage axis: bytes at paths
│   │   ├── base.py          # DocumentStore ABC + from_uri()
│   │   ├── local.py         # LocalDocumentStore
│   │   └── s3.py            # S3DocumentStore (boto3)
│   ├── okf/                 # Representation axis: Open Knowledge Format
│   │   ├── manager.py       # OKFManager (search/fetch/browse/write over a store)
│   │   ├── model.py         # OKFConcept / OKFBundle / TrustTier / DiagnosticCode
│   │   ├── parser.py        # OKFParserUtil (pure text -> concepts)
│   │   ├── roles.py         # OKFRole / OKFAssignment / OKFRoleRegistry (config -> permissions)
│   │   ├── capability.py    # OKFCapabilityManager (the only reader of the `okf` config block)
│   │   ├── prompts.py       # OKFPromptComposer (per-role mandates + the navigation protocol)
│   │   └── tools.py         # OKFToolFactory (the per-agent SystemTool closures)
│   ├── chroma.py            # ChromaDB (vector)
│   ├── neo4j.py             # Neo4j (graph)
│   └── starburst.py         # Starburst/Trino (read-only SQL)
├── guardrail/               # Guardrail providers
│   ├── guardrail.py         # Factory + base
│   ├── openai.py            # OpenAI guardrails
│   ├── bedrock.py           # AWS Bedrock guardrails
│   └── walledai.py          # Walled AI guardrails (safety + PII redaction)
├── trace/                   # Observability
│   ├── base.py              # BaseTrace (+ optional, non-abstract fetch_spans(query))
│   ├── trace.py             # Trace factory (+ Trace.fetch_spans + fetch_traces facade: TraceQuery or keyword filters)
│   ├── fetch.py             # SpanKind, SpanStatus, TraceQuery, SpanUsage, FetchedSpan, FetchedTrace, OTelSpanClassifier (provider-neutral read model); TraceFetcher (internal base of the built-in fetchers)
│   ├── testing.py           # TraceFetchContract conformance suite (imports pytest; test code only)
│   ├── langfuse/            # Langfuse adapter (+ fetch.py: v2 observations API; runners flush on AWS Lambda)
│   ├── openllmetry/         # OpenLLMetry adapter (+ fetch.py: Traceloop warehouse REST API)
│   ├── logfire/             # Pydantic Logfire adapter (+ fetch.py: SQL Query API, needs LOGFIRE_READ_TOKEN)
│   └── cloudwatch/          # AWS CloudWatch adapter (OpenTelemetry → X-Ray OTLP, SigV4-signed; + fetch.py: Logs Insights on aws/spans)
├── sandbox/                 # Sandbox capability (execute code/commands in an isolated env)
│   ├── base.py              # Sandbox, SandboxProvider ABCs
│   ├── model.py             # SandboxCapabilities, SandboxResult, SandboxSession, policy/principal
│   ├── errors.py            # SandboxError hierarchy
│   ├── manager.py           # ExecutionManager (profile routing, sessions, fail-closed enforcement)
│   ├── factory.py           # SandboxProviderFactory + ExecutionBrokerFactory
│   ├── principal.py         # PrincipalResolver, AgentPrincipalResolver
│   ├── tools.py             # Eight agent-facing system tools (+ conditional install_packages)
│   ├── permission.py        # SandboxPermissionGuard, PermissionAuditContext (languages / package installs)
│   ├── packages.py          # PackageSpecRule ABC, python/node rules, PackageSpecRuleFactory, PackageInstaller
│   ├── hooks.py             # SandboxPreHook (task-completion ingestion)
│   ├── testing.py           # FakeSandboxProvider + SandboxProviderContract (BYO test suite)
│   ├── providers/           # local_subprocess, docker, kubernetes, e2b, daytona, ec2_ssm, boxd;
│   │                        #   process.py: ProcessKiller (env-marker kill for docker/kubernetes)
│   └── broker/              # embedded, thread, queue flavors + BrokerWorkerCore + QueueBrokerWorker
├── schedule/                # Scheduling capability (deferred + recurring chat execution)
│   ├── model.py             # ScheduledTask, ScheduledTaskPage, ScheduleStatus, occurrence tokens
│   ├── errors.py            # ScheduleError
│   ├── manager.py           # ScheduleManager (validation, ownership, trigger bodies, recording)
│   ├── timing.py            # OccurrenceCalculator (at/cron/timezone interpretation)
│   ├── handler.py           # ScheduleRESTRequestHandler (management routes; lazily exported)
│   ├── tools.py             # The five agent-facing system tools
│   ├── provider/            # ScheduleProvider ABC + factory; local, eventbridge
│   └── store/               # ScheduleStore ABC + builder; in_memory, redis, valkey, dynamodb
├── secret/                  # Secret resolution (env -> cache -> provider)
│   ├── base.py              # SecretProvider ABC
│   ├── manager.py           # SecretManager (current(), get/invalidate/clear)
│   ├── cache.py             # SecretCache (TTL'd provider hits)
│   ├── factory.py           # SecretProviderFactory
│   ├── errors.py            # SecretError, SecretNotFoundError
│   ├── testing.py           # SecretProviderContract (BYO test suite)
│   └── providers/           # env, aws_ssm, kubernetes
├── cli/                     # CLI interface
│   └── cli.py               # Interactive CLI
├── identity/                # Identity (#603): who a request acts as, and what it may do
│   ├── errors.py            # AuthenticationError
│   ├── authz/               # Authorizer ABC + Decision (base.py), AuthorizerFactory, StaticAuthorizer with
│   │                        #   GrantTable/ToolPolicyTable/SubjectMatcher (static.py), AccessGate (gate.py),
│   │                        #   testing.py (AuthorizerContract)
│   ├── credential/          # Credentials: store.py (CredentialStore, CredentialCipher, CredentialStoreFactory),
│   │                        #   in_memory.py, redis_like.py, redis.py, valkey.py, dynamodb.py, testing.py (CredentialStoreContract)
│   ├── registry/            # Store-backed agent registries: base.py (StoreBackedAgentRegistry), redis_like.py,
│   │                        #   redis.py, valkey.py, dynamodb.py, testing.py (AgentRegistryContract)
│   └── provider/            # IdentityProvider ABC + RequestContext (base.py), RequestAuthenticator (request.py),
│                            #   IdentityProviderFactory, static/oidc/cognito/entra/firebase, roles.py, testing.py (contract suites)
├── skills/                  # Bundled end-user skills (ak-init, ak-build, ak-test, ...)
├── test/                    # Test automation
└── core/multimodal/         # Multimodal support
    ├── factory.py            # MultimodalPreHookFactory (NoOp when disabled)
    ├── hooks.py              # MultimodalPreHook (describe + save + inject)
    ├── tools.py              # AnalyzeAttachmentsTool (SystemTool)
    └── storage/              # Pluggable attachment stores
        ├── base.py            # AttachmentStore ABC, AttachmentData
        ├── storage_manager.py # AttachmentStorageManager (high-level API)
        ├── in_memory.py       # InMemoryAttachmentStore
        ├── redis.py           # RedisAttachmentStore
        ├── dynamodb.py        # DynamoDBAttachmentStore
        └── session_cache.py   # SessionNonVolatileCacheAttachmentStore (legacy)
```

## AWS ECS Containerized Deployment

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

## Execution Flow

Chat surfaces enter through their layer first (see the chat execution layering diagram above): REST and
deployment adapters via the ChatService presentation wrappers, the thread handler via the ChatService
execution core with a prebuilt request list, messaging integrations via the pipeline queue (their
adapter builds the request list at the edge and the Agent Runner executes it), A2A and MCP via the
pipeline queue too (their executors enqueue through `RestHandler.request` with a `protocol` tag and
poll the response store for the one whole reply, #780), and the CLI via AgentService directly. From
AgentService down, the pipeline is identical everywhere:

```
User Input
    → AgentService.run(prompt) / run_multi(requests)
        → AgentRequestText(prompt=prompt)
        → Runtime.run(agent, session, requests)
            → async with session:                    # acquire lock, set context
            → PreHooks (agent hooks, then system)    # guardrails, multimodal, RAG, etc.
            → agent.runner.run(agent, session, requests)  # framework execution
            → PostHooks (system, then agent hooks)   # output guardrails
            → session_store.store(session)           # persist state
            → clear volatile cache                   # cleanup
        → AgentReply
    → response text
```

### Streaming Execution Flow

```
User Input
    → AgentService.stream_multi(requests)
        → Runtime.stream(agent, session, requests)
            → async with session:                    # acquire lock, set context
            → PreHooks (agent hooks, then system)    # halt → yield StreamChunk(error, done=True)
            → agent.runner.stream(agent, session, requests)  # async generator of StreamEvents
                → for every event: PostHook.on_stream_event()  # pass, rewrite, drop, or emit a list
                → yield StreamChunk(delta=..., event=...)  # delta set only for TextDelta, taken from the emitted event
                → on StreamHalt: closes for open boundaries, then StreamChunk(error=..., done=True), session NOT stored
            → session_store.store(session)           # persist state
            → yield StreamChunk(done=True)
            → clear volatile cache                   # cleanup
    → REST: SSE (`text/event-stream`) when execution.mode=rest_streaming (`is_sse`)
    → AWS Lambda serverless (websocket_streaming; the REST router refuses rest_streaming at init): each StreamChunk sent as a separate SQS/WebSocket `STREAM_CHUNK` message
    → AWS ECS containerized (websocket_streaming): queue mode: `StreamAgentRunner` fans out one SQS output message per
      chunk, `ResponseHandler` broadcasts each as `STREAM_CHUNK`; direct mode: `ECSWebSocketRequestHandler`
      broadcasts chunks inline via `ChatService.process_stream_chat_async`
```

Every consumer above sees chunks **as the run produces them**, async and sync alike: the sync surfaces
drive the same async generator through `iterate_async_sync` (see the ChatService section, #741).

### Multimodal Execution Flow

When multimodal is enabled and the request contains images/files:

```
User Input (text + image/file)
    → Runtime.run(agent, session, requests)
        → MultimodalPreHook.on_run()
            → Describe attachments via vision LLM (LiteLLM)
            → Save binary data to storage backend
            → Replace requests: drop images/files, inject metadata into text
        → agent.runner.run(agent, session, modified_requests)
            → Agent sees text with attachment IDs + descriptions
            → Agent may call analyze_attachments(ids, prompt) for details
                → Retrieves binary from storage, calls LLM, returns analysis text
        → PostHooks
    → AgentReply (no binary data in conversation history)
```
