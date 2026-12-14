---
name: ak-dev-architecture
description: >
  Open Agent Kernel architecture: the design principles and house patterns that every change
  follows, and where each area of the codebase is described. Use this skill before changing core
  functionality, when designing or reviewing a feature, or to understand how the codebase is
  structured and how components interact.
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
6. **Minimal coupling**: Integrations (Slack, WhatsApp, etc.), deployment adapters (AWS Lambda, Azure Functions, Google Cloud Run), and API layers (REST, MCP, A2A) depend on the core, and the core has no module-level import of them (one in-method import: `core/tool.py` imports `integration.agui.state` when the AG-UI state tools are enabled). At module level the queue pipeline (`pipeline/`) imports only `core`, `api`, `identity` and the core-only `secret` package, and it reaches `integration/` through in-method imports; `deployment/` imports `pipeline`; modules relocated into `pipeline/` leave re-export shims at their old paths that must preserve existing patch targets (see `references/pipeline.md`).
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
- **Existing configuration implicitly enables the feature where it applies.** When a feature is meaningful exactly when some already-configured component is present, the feature keys off that configuration instead of adding an `enabled` flag or a duplicate `type` field. The WebSocket connection store is provided by whichever session backend `session.type` already selects (`SessionStore.get_connection_store()`), so WebSocket modes need no second store `type`; a `schedule` block's presence is its own enablement, and a `thread` block needs no flag because mounting a thread handler enables threads. Add an explicit `enabled` flag only when the feature has a real cost or behavior change that a user must opt into deliberately (`sandbox.enabled`, `trace.enabled`, `guardrail.enabled`, `multimodal.enabled`) and nothing already configured can stand in for that decision.
- **Every new field must earn its place.** Before adding one, check: is it already expressed elsewhere in `AKConfig`; would the native backend's own default do; does the factory or store that owns the section already derive it. A field that exists "for flexibility" with no caller that reads it is a defect. Every field that survives gets a real `description` (they surface in generated docs) and a default that keeps existing YAML and `AK_*` env vars working unchanged.
- Config reading stays in the stores and factories that own a section; drivers, transports, and adapters take explicit constructor parameters and never call `AKConfig.get()` in methods (the shared DB driver and transport rules).

### 3. Classes, not scripts

Behavior lives in classes with a single responsibility. Do not write feature logic as procedural, script-style module-level functions that pass state around as arguments.

- A new component is a class: an ABC for the contract, concrete subclasses for the backends, a `*Factory` class for selection, a `*Manager`/`*Handler`/`*Runner` class for orchestration, a Pydantic `BaseModel` for data. Mutable state belongs to instances (or explicitly class-level state where the design calls for process-wide sharing, as in `InMemoryTransport`), never to module globals.
- Module-level functions are the exception, reserved for small, stateless, genuinely shared utilities that belong to no single concept (`resolve_dotted`, `require_extra`, `pod_endpoint_url`) and for the agent-facing tool functions the framework tool builders bind. If a helper only makes sense next to one class, it is a method (static or class method when it needs no instance) of that class.
- No `main()`-style orchestration inside the package: entry points (`RESTAPI.run()`, `IOHandler.run()`, `WebSocketGateway.run()`, `QueueBrokerWorker`) are classes with a `run` method, so deployments subclass or compose them rather than copying a script.
- Prefer extending an existing class hierarchy over introducing a sibling that duplicates part of it; when two classes start sharing logic, lift it into a base class or a shared component (the `_RedisLikeDriver`, `BrokerWorkerCore`, and `ConsumerLoop` extractions are the pattern).

## Decision Records

The reasons behind these rules, and the other decisions that later changes follow, are the architecture decision records in `docs/adr/`. A design reads them as `ak-dev-write-spec` says. A change without a design reads the index in `docs/adr/README.md`, then only the records that apply to it.

## Reference Files

The rest of this skill is in `references/`, beside this file, one file per area. Read a file when its row matches the change, and only then: together the files have about 75,000 tokens. Paths are under `ak-py/src/agentkernel/` unless a row says otherwise.

| File | Holds | Read it when the change touches |
|---|---|---|
| `core-abstractions.md` | *Core Abstractions*: `Session`, `Agent`, `Runner`, `Module`, `Runtime`, `AgentService`, `ChatService` (with the chat execution layering) and `AKConfig` | `core/`, a framework adapter under `framework/`, an API surface under `api/`, or a config section |
| `core-model-tools-hooks.md` | *Request/Reply Model*, *Tools*, *Hooks* | `core/model.py`, `core/tool.py`, `core/hooks.py`, or a request, reply, tool or hook type |
| `multimodal.md` | *Multimodal*: image and file attachments | `core/multimodal/`, or attachments on any surface |
| `threads.md` | *Conversation Threads* | `integration/thread/` |
| `agui.md` | *AG-UI Integration* | `integration/agui/`, the AG-UI system tools in `core/tool.py`, or the `agui` configuration |
| `messaging.md` | *Messaging Integrations*: the inbound and outbound adapter seam | `integration/adapter/` or a platform package under `integration/` |
| `realtime.md` | *Realtime Voice* | `realtime/` or `integration/livekit/` |
| `scheduling.md` | *Scheduling* | `schedule/` |
| `secrets.md` | *Secret Resolution* | `secret/` |
| `cost.md` | *Cost Management*: the LLM gateway seam, per-user keys and budgets, the gateway client and the framework bindings | `cost/`, a `framework/<fw>/cost.py` binding, or an LLM call OAK makes itself |
| `identity.md` | *Identity and Access*: identity providers, the access gate, authorization, tool gates, credentials, the agent registry | `identity/`, or authentication or authorization on any surface |
| `knowledge-bases.md` | *Knowledge Bases* | `knowledgebase/` |
| `sandbox.md` | *Sandbox* | `sandbox/` |
| `pipeline.md` | *Queue Execution Pipeline*: queue transports, the runner and handler classes, the WebSocket gateway, the `ak-deployment/ak-k8s` Helm chart | `pipeline/`, a queue transport, or the Helm chart |
| `database-drivers.md` | *Shared Database Drivers* | `core/util/driver/`, or a store that opens a database connection |
| `directory-structure.md` | *Directory Structure*: the source tree, package by package | a source file or package (not a test) that is added, moved or removed |
| `ecs.md` | *AWS ECS Containerized Deployment* | the ECS containerized deployment, in `deployment/aws/` or `ak-deployment/` |
| `execution-flow.md` | *Execution Flow*: how a request reaches a run, also for streaming and multimodal input | the path from an API surface or a deployment adapter to the runner |

Keeping this skill:

- A fact about one area goes into that area's file. This file holds only what every change follows: the principles, the house patterns and this table.
- A new area gets a new file in `references/` and a row in the table.
