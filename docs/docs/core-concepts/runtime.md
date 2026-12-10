---
sidebar_position: 6
---

# Runtime

The **Runtime** is the global orchestrator that manages all agents, sessions, and execution across Open Agent Kernel (OAK). You can skip this section if you are not planning to contribute to OAK.

## Overview

```mermaid
graph TB
    A[Module 1] --> R[Runtime]
    B[Module 2] --> R
    C[Module 3] --> R
    
    R --> D[Agent Registry]
    R --> E[Session Manager]
    R --> F[Configuration]
    
    G[CLI] --> R
    H[REST API] --> R
    I[AWS Lambda] --> R
    J[MCP Server] --> R
    K[A2A Server] --> R
    
    style R fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

## What is the Runtime?

The Runtime:
- **Maintains** global agent registry
- **Manages** sessions across requests
- **Executes** agents through `run()` (single reply) and `stream()` (typed `StreamEvent`s wrapped in `StreamChunk`s)
- **Applies** pre/post hooks around every execution, including system hooks (input/output guardrails, multimodal preprocessing)
- **Coordinates** execution across modes (CLI, API, Lambda, queue consumers)
- **Enables** service integration (MCP, A2A)

## The run() Pipeline

`Runtime.run(agent, session, requests, principal=None)` is the central execution method used by every surface:

1. Acquires the session lock (`async with session`); concurrent requests for the same session are serialized, and `Session.current()` becomes available.
2. Publishes the **principal** the surface authenticated (the anonymous principal when none) with the agent as its `actor`, so `session.get_principal()` and `ToolContext.principal` read it for the run's duration; the first authenticated principal to run here is recorded as the session's owner (`session.get_owner()`). See [Identity and access](../advanced/identity-and-access.md).
3. Runs **pre-hooks**: the agent's hooks first, then system hooks (input guardrails, multimodal). A pre-hook can rewrite the request list, or halt execution by returning an `AgentReply`; the agent never runs in that case.
4. Calls `agent.runner.run(agent, session, requests)` for framework execution.
5. Runs **post-hooks**: system hooks (output guardrails) first, then the agent's hooks. Each must return a valid `AgentReply`.
6. Persists the session via the configured `SessionStore`.
7. Clears the session's volatile cache, the published principal with it, in a `finally` block.

## The stream() Pipeline

`Runtime.stream(agent, session, requests, principal=None)` is the streaming counterpart (used when `execution.message_type: delta`). It shares the same pre-hook pipeline, then:

- Iterates `agent.runner.stream(...)`. Adapters that still yield raw token strings (rather than typed `StreamEvent`s) have those strings normalised into a synthesized `MessageStart`/`TextDelta`/`MessageEnd` sequence.
- Passes **every** event through each post-hook's `on_stream_event()`. A hook may pass it, rewrite it in place, return `None` to drop it, or return a list to emit several events in its place; a returned list is emitted as-is and ends the chain for that event.
- Yields a `StreamChunk(delta=..., event=...)` per surviving event: `delta` is populated only when the event is a `TextDelta`, and is taken from the event finally emitted so the two can never disagree: then a final `StreamChunk(done=True)`.
- If a pre-hook halts, yields a single `StreamChunk(error=..., done=True)`.
- If a post-hook raises `StreamHalt`, emits the closing event for any boundary the stream left open, then a single `StreamChunk(error=..., done=True)`, and does **not** store the session. Any other exception propagates unchanged.
- Stores the session and clears the volatile cache in `finally`, same as `run()`.

```python
async for chunk in runtime.stream(agent, session, requests):
    if chunk.delta:
        print(chunk.delta, end="")
```

## A realtime call

A realtime (voice) call does not go through `run()` or `stream()`: the framework's own live session (OpenAI Realtime, Google ADK Live) owns the conversation. The realtime connection pool still uses the same `Runtime` steps, so a call is one run that lasts as long as the call:

| Step | `run()` / `stream()` | Realtime call |
|---|---|---|
| Current session and agent | `async with session` and the agent's own scoping | The connection sets both itself, around the connect and each hook, without the lock |
| Publish the caller | `Runtime._publish` | `Runtime._publish`, for each input whose caller changed |
| Hooks | `Runtime`'s hook methods | The same methods: typed text, caller audio chunks, every output event |
| Store the session | After each successful run | After each finished turn and when the call ends normally; a failed call stores nothing more |
| End the run | `session._unpublish_run()` and the volatile-cache clear, in `finally` | The same two calls, when the call closes |
| Session lock | Held for the run | Not held: a call lasts minutes and would block every other run of the session |
| Pause and resume (human in the loop) | Supported | Not supported |

See [Realtime internals](../architecture/realtime-internals.md) and [Realtime calls in tracing](../advanced/traceability.md#realtime-calls).

## Singleton Pattern

The Runtime uses a singleton pattern - there's only one instance:

```python
from agentkernel.core import Runtime

# Always returns the same instance
runtime1 = Runtime.current()
runtime2 = Runtime.current()

assert runtime1 is runtime2  # True
```

Alternatively you can use it as the context manager for advanced use cases (see below)

## Accessing Agents

### Get Agent by Name

```python
from agentkernel.core import Runtime

runtime = Runtime.current()
agent = runtime.agents().get("assistant")
```

### Get All Agents

```python
runtime = Runtime.current()
all_agents = runtime.agents()

for name, agent in all_agents.items():
    print(f"Agent: {name}")
```

### Check Agent Existence

```python
runtime = Runtime.current()

if "assistant" in runtime.agents():
    agent = runtime.agents()["assistant"]
else:
    print("Agent not found")
```

## Session Management

The Runtime manages sessions through a SessionStore:

```python
from agentkernel.core import Runtime

runtime = Runtime.current()

# Get existing session or create new one
session = runtime.sessions().get("user-123")
if session is None:
    session = runtime.sessions().new("user-123")

# Session is automatically persisted based on configuration
```

**Note**: For detailed information about session management, storage backends, and configuration, see the [Session Management](/docs/core-concepts/session) documentation.

## Configuration

Configuration is accessed through the AKConfig singleton:

```python
from agentkernel.core.config import AKConfig

config = AKConfig.get()

print(config.log_level)
print(config.session.type)  # 'in_memory', 'redis', or 'dynamodb'
```

## Execution Modes

The Runtime supports multiple execution modes:

### CLI Mode

```python
from agentkernel.cli import CLI

# CLI uses Runtime to discover and execute agents
CLI.main()
```

### REST API Mode

```python
from agentkernel.pipeline import RESTGateway

# API server queues each request; the agent runner uses Runtime to execute it
RESTGateway.run()
```

### AWS Lambda Mode

```python
from agentkernel.aws import Lambda

# Lambda handler uses Runtime to process events
handler = Lambda.handler
```

### MCP Server Mode

```python
from agentkernel.mcp import MCP

# MCP server exposes agents via Runtime
server = MCP.get()  
```

## Runtime Lifecycle

```mermaid
sequenceDiagram
    participant App as Application
    participant M as Module
    participant R as Runtime
    participant Exec as Execution Mode
    
    App->>M: Create Module
    M->>R: Register agents
    R->>R: Store in registry
    App->>Exec: Start execution (CLI/API/Lambda)
    Exec->>R: Get agent
    R-->>Exec: Return agent
    Exec->>Agent: Execute
```

## Advanced Usage

### Custom Runtime Context

For advanced use cases, you can create a custom runtime instance with specific configuration and use it as a context manager:

```python
from agentkernel.core import Runtime
from agentkernel.core.builder import SessionStoreBuilder

# Create a custom runtime instance
custom_runtime = Runtime(SessionStoreBuilder.build())

# Use it within a context
with custom_runtime:
    # Within this context, Runtime.current() returns custom_runtime
    agent = MyAgent("custom-agent")
    custom_runtime.register(agent)
    session = custom_runtime.sessions().new("session-1")
    
    # Execute agent with this runtime
    from agentkernel.core.model import AgentRequestText
    requests = [AgentRequestText(prompt="Hello")]
    result = await custom_runtime.run(agent, session, requests)
```

### Accessing the Current Runtime

The `Runtime.current()` static method returns the currently active runtime instance. If called within a runtime context manager, it returns that specific runtime; otherwise, it returns the global singleton:

```python
from agentkernel.core import Runtime
from agentkernel.core.runtime import GlobalRuntime

# Outside any context, returns GlobalRuntime
current = Runtime.current()
assert current == GlobalRuntime.instance()

# Inside a context, returns that runtime
with custom_runtime:
    current = Runtime.current()
    assert current == custom_runtime
```

This pattern is particularly useful when:
- Writing framework integrations that need access to the active runtime
- Building utilities that work with whichever runtime is currently active
- Testing with isolated runtime instances

### Custom Agent Registration

Manually register agents (advanced):

```python
from agentkernel.core import Runtime

runtime = Runtime.current()

# Manually register an agent
runtime.register(custom_agent)
```

## Integration Points

### MCP Integration

```python
# when MCP server is enabled
# AK_MCP__ENABLED=true
```

### A2A Integration

```python
# for all registered agents
# AK_A2A__ENABLED=true
```

### REST API Integration

```python
# GET /api/v1/agents - list all agents
# POST /api/v1/chat - execute agent
```

## Best Practices

### Single Runtime Instance

Always use `Runtime.current()` for generic usecases:

```python
# Correct
runtime = Runtime.current()

# Don't instantiate directly unless you have a specific need
# runtime = Runtime(sessions)  # Only for advanced use cases
```

### Configuration Before Execution

Set environment variables before the configuration is first loaded:

```python
import os
os.environ["AK_SESSION__TYPE"] = "redis"
os.environ["AK_SESSION__REDIS__URL"] = "redis://localhost:6379"

# Now import and use
from agentkernel.core import Runtime
runtime = Runtime.current()
```

## Summary

- Runtime is the global orchestrator
- Maintains agent registry
- Manages sessions
- `run()` executes with the full hook pipeline; `stream()` yields `StreamChunk`s carrying typed `StreamEvent`s
- Provides centralized configuration
- Supports multiple execution modes
- Use `Runtime.current()` to access the active runtime instance
- Can be used as a context manager for isolated runtime contexts
- Thread-safe runtime state management with internal locking

## Next Steps

- [Session Management](./session) - Detailed session configuration and lifecycle
- [Deployment Overview](../deployment/overview)
- [REST API](../api/rest-api)
- [Configuration](./configuration)
