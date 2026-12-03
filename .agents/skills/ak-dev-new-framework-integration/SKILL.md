---
name: ak-dev-new-framework-integration
description: >
  Step-by-step guide for adding a new agent framework adapter to Open Agent Kernel (OAK).
  Use this skill when you need to integrate a new agent framework (beyond OpenAI,
    CrewAI, LangGraph, Google ADK, Smolagents, Pydantic AI, Microsoft Agent Framework, Claude Agent SDK). Covers creating the adapter module, implementing
  Agent/Runner/Module subclasses, adding optional dependencies, exports, and tests.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Adding a New Framework Integration

This guide walks through adding support for a new agent framework to Open Agent Kernel (OAK). Use the existing OpenAI adapter (`ak-py/src/agentkernel/framework/openai/`) as the canonical reference implementation.

## Prerequisites

- Understand the architecture skill (`.agents/skills/ak-dev-architecture/SKILL.md`)
- Familiarity with the target framework's API
- The target framework must support async execution (or provide an async wrapper)

## Step-by-Step

### 1. Create the Framework Adapter Directory

```
ak-py/src/agentkernel/framework/<name>/
├── __init__.py
└── <name>.py
```

Replace `<name>` with the framework's lowercase identifier (e.g., `openai`, `langgraph`).

### 2. Implement the Session State Class (if needed)

If the framework requires per-session state (e.g., conversation history), create a session data class:

```python
class <Name>Session:
    """Stores framework-specific session data."""
    def __init__(self):
        self._history = []  # or whatever state the framework needs

    def get_history(self):
        return self._history

    def add_to_history(self, item):
        self._history.append(item)

    def clear_session(self):
        self._history.clear()
```

The session data is stored in the OAK `Session` via `session.set("<name>", <Name>Session())` and retrieved via `session.get("<name>")`. This key **must** be the same string passed as your Runner's `name` (see Step 3) — hook authors reach it via `Session.get_framework_session()`, which resolves `Agent.current().runner.name` under the hood.

### 3. Implement the Runner

Subclass `Runner` from `agentkernel.core.base`:

```python
from agentkernel.core.base import Runner, Session
from agentkernel.core.model import AgentReply, AgentReplyText, AgentRequest, AgentRequestText
from agentkernel.core.tool import ToolContext

FRAMEWORK = "<name>"

class <Name>Runner(Runner):
    def __init__(self):
        # must match the session key below — Session.get_framework_session() resolves it
        # via Agent.current().runner.name
        super().__init__(FRAMEWORK)

    def _session(self, session: Session) -> <Name>Session:
        """Get or create framework-specific session data."""
        data = session.get(FRAMEWORK)
        if data is None:
            data = <Name>Session()
            session.set(FRAMEWORK, data)
        return data

    async def run(self, agent, session: Session, requests: list[AgentRequest]) -> AgentReply:
        # 1. Create ToolContext for tool functions to access
        tool_context = ToolContext(
            runtime=Runtime.current(),
            agent=agent,
            session=session,
            requests=requests
        )

        with tool_context:
            tool_context.set()
            try:
                # 2. Get framework-specific session state
                fw_session = self._session(session)

                # 3. Convert AgentRequest models to framework-native format
                # e.g., extract text from AgentRequestText
                prompt = ""
                for req in requests:
                    if isinstance(req, AgentRequestText):
                        prompt = req.prompt

                # 4. Call the framework's execution API
                result = await self._execute(agent, fw_session, prompt)  # framework-specific

                # 5. Update session state
                fw_session.add_to_history({"input": prompt, "output": result})

                # 6. Return as AgentReply
                return AgentReplyText(response=str(result), prompt=prompt)
            finally:
                tool_context.reset()
```

**Key requirements:**
- Always create a `ToolContext` and set it so tool functions can access `ToolContext.get()`
- Always reset `ToolContext` in a `finally` block
- Handle all `AgentRequest` subtypes (`AgentRequestText`, `AgentRequestImage`, `AgentRequestFile`)
- Return an `AgentReply` (`AgentReplyText` or `AgentReplyImage`)
- Resolve the run options once per `run()` and once per `stream()` with `options = await agent.resolve_run_options(session, requests)` (#758), after the request-shape early returns and before the framework-context load, then build the native call's keyword arguments with `self._native_kwargs(options, <ak_owned>=...)` (#754), never a fixed keyword set: the resolved per-agent run options (the static declaration with a per-run factory's result merged over it) are copied first and the keys your adapter populates (the session, the framework context, the input) are written last. Pass the same mapping to any helper of yours that reads options; never read `agent.run_options` at a call site. If the framework's options object and yours are one object (LangGraph's `config`) or must be adjusted per mode (ADK's `RunConfig` in stream mode), merge or copy it before passing it as an OAK-owned key, and do the same in `stream()`

### 3b. Implement `stream()` with OAK Stream Events

`Runner` declares `stream()` as `@abstractmethod`, returning `AsyncGenerator[StreamEvent, None]` —
**every** adapter must implement it, even if the framework doesn't support token streaming, and it
must yield `StreamEvent` members (`core/event.py`: `MessageStart`/`TextDelta`/`MessageEnd`,
`ReasoningStart`/`ReasoningDelta`/`ReasoningEnd`, `ToolCallStart`/`ToolCallArgs`/`ToolCallEnd`/
`ToolCallResult`, `StepStart`/`StepEnd`) — never a bare `str`. A runner that yields a bare `str` is
rejected by `StreamChunk.event` with a `pydantic.ValidationError`; there is no string-normalisation
fallback in `Runtime.stream()`.

**If the framework's SDK exposes a token-delta stream**, map its native events onto OAK events —
bracket assistant text with `MessageStart`/`MessageEnd` (deferred until text actually arrives, so a
tool-only turn doesn't emit an empty message), and map tool-call/tool-result events onto
`ToolCallStart`/`ToolCallArgs`/`ToolCallEnd`/`ToolCallResult` correlated by the framework's own call
id where one exists (never generate an id when the framework supplies one — a generated id cannot
correlate a result to the call that produced it):

```python
from collections.abc import AsyncGenerator

from ...core.event import MessageEnd, MessageStart, StreamEvent, TextDelta

async def stream(self, agent, session: Session, requests: list[AgentRequest]) -> AsyncGenerator[StreamEvent, None]:
    tool_context = ToolContext(Runtime.current(), agent, session, requests)
    try:
        tool_context.set()
        fw_session = self._session(session)
        prompt = "".join(req.prompt for req in requests if isinstance(req, AgentRequestText))

        # Anything remembered mid-stream is a local — see the rule below.
        message_id: str | None = None

        result = await self._execute_streamed(agent, fw_session, prompt)  # framework-specific
        message_id: str | None = None  # local — the runner is shared across sessions
        async for event in result:
            delta = self._extract_text_delta(event)  # framework-specific
            if delta:
                if message_id is None:
                    message_id = uuid4().hex
                    yield MessageStart(message_id=message_id)
                yield TextDelta(message_id=message_id, content=delta)
        if message_id is not None:
            yield MessageEnd(message_id=message_id)
    finally:
        tool_context.reset()
```

**If the framework has no native token streaming** (e.g. CrewAI, smolagents), override `supports_streaming` to `False` and implement `stream()` as a generator that always raises, so a caller can check the property before invoking `stream()` instead of provoking the raise, while `stream()` itself still satisfies the abstract method contract and fails fast with a clear message:

```python
async def stream(self, agent: Any, session: Session, requests: list[AgentRequest]) -> AsyncGenerator[StreamEvent, None]:
    """
    :return: False — this adapter does not implement streaming, so stream() always raises.
    """
    return False

async def stream(self, agent: Any, session: Session, requests: list[AgentRequest]) -> AsyncGenerator[StreamEvent, None]:
    """
    <Name> streaming is not implemented in this adapter yet.
    :raises NotImplementedError: Always raised — use rest_sync mode instead.
    """
    raise NotImplementedError(
        "<Name> streaming is not implemented in the Agent Kernel adapter yet. Use rest_sync mode."
    )
    yield  # make this an async generator to satisfy the type contract

@property
def supports_streaming(self) -> bool:
    """Declared False so a caller can reject a streamed request instead of provoking the raise."""
    return False
```

`Runtime.stream()` runs every yielded event through `PostHook.on_stream_event()` (#670), wraps what
survives in a `StreamChunk` (`delta` is populated only for `TextDelta`, so a plain-text consumer that
only reads `StreamChunk.delta` keeps working unchanged), and forwards it to the caller (REST SSE
endpoint or AWS Lambda WebSocket/SQS pipeline). No other core changes are needed to support a new
framework's streaming — just implement `Runner.stream()`. See `docs/specs/523-ag-ui-support/spec.md`
for the full event-mapping rules and per-adapter correlation-id/boundary-derivation decisions, and
`docs/specs/670-streaming-post-hooks/` for the hook contract your events pass through.

Two consequences for a new adapter, both from #670: a hook may now drop or rewrite **any** event you
emit, including boundaries, so do not assume what you yield is what the client receives; and a hook
raising `StreamHalt` abandons your generator mid-iteration, so anything your `stream()` does after the
loop (writing back framework context, for instance) will not run on a halted run.

### 3c. Wire up the per-run framework context

The base `Runner` provides two helpers so a caller-supplied, framework-agnostic context/state dict
(seeded by a hook via `session.set_framework_context(...)`) rides across turns. **Your `run()` and
`stream()` must call them and map the one OAK-level dict onto your framework's native
context/state mechanism** (or decline it explicitly, as CrewAI does):

- `incoming = self._load_framework_context(session)` — call **before** the native invocation.
  Returns a **deep copy** of the stored dict, or `None` when the key is absent. When `None`, inject
  nothing (framework default) — this keeps the no-context path unchanged for existing apps.
- Inject `incoming` (when not `None`) via the framework's native mechanism (a run `context=`, an
  input state channel, a session-state delta, `additional_args=`, …).
- After a **successful** native call, extract the framework's post-run state as `produced` and call
  `self._store_framework_context(session, incoming, produced)`. This shallow-merges `produced` over
  `incoming` (framework-touched top-level keys win; untouched caller keys preserved) and fail-fast
  checks picklability before writing back.

```python
# In run(), inside the existing try, around the native call:
incoming = self._load_framework_context(session)
result = await self._execute(agent, fw_session, prompt, context=incoming)  # inject natively
produced = self._extract_state(result, incoming)  # framework-specific; may be a subset of keys
self._store_framework_context(session, incoming, produced)  # only after a successful call
```

**Placement matters (atomicity):** put the write-back **inside the `try`, after the native call,
before the `except`** — and for `stream()`, **after the `async for` loop but still inside the
`try`**, never in `finally`. A framework error or a client disconnect (`GeneratorExit`) then unwinds
before it, leaving the previously stored context intact rather than persisting partial state.

**Seed OAK-internal keys last.** If you inject the caller's dict by merging it into a native state
dict that also carries OAK-internal entries, assign the internal ones **after** the caller's keys so a
caller key can never displace them (`ak_tool_context` in ADK, `messages` in LangGraph). The failures
this prevents are silent and confusing — a broken tool-context lookup, or a replaced message list.

**Watch for injection side effects.** A framework's "context" slot is not always private: smolagents'
`additional_args` is merged into the agent state *and* appended to the task prompt, so the caller's
dict reaches the model. If your framework does something similar, document it on the framework's page
so callers know not to put secrets in `framework_context`.

**Declare your round-trip fidelity honestly** in the framework's docs and the fidelity table in
`docs/docs/core-concepts/runner.md` — how much of a caller dict actually survives depends on the
framework (full round-trip, filtered to seeded keys, declared-channels-only, or unsupported). Name the
**native handle a tool uses** to reach the context (`RunContextWrapper.context` on OpenAI,
`RunContext.deps` on Pydantic AI, `tool_context.state` on ADK, …) — tools use that, never the `Session`
accessors. If the framework has no safe caller-state slot, do **not** inject; instead log a single
warning per runner instance and skip both load and write-back (see the CrewAI adapter for the pattern).

### 4. Implement the Agent Wrapper

Subclass `Agent` from `agentkernel.core.base`:

```python
from agentkernel.core.base import Agent, Runner, Session

class <Name>Agent(Agent):
    def __init__(self, name: str, runner: Runner, native_agent):
        super().__init__(name, runner)
        self._native_agent = native_agent

    def get_description(self) -> str:
        # Optional: the native agent's own description or instructions, for applications that call it.
        # Agent Kernel does not read it (the base returns ""); what a surface publishes is the descriptor.
        return self._native_agent.instructions  # framework-specific

    def _native_description(self) -> str:
        # Only if the framework keeps a description apart from the instructions (text written to tell other
        # agents and people what the agent does). It seeds the descriptor's description, which is published.
        return self._native_agent.description or ""

    def get_tool_names(self) -> list[str]:
        """The tools declared on the native agent and on every agent a run of it can reach (a handoff
        target, an agent used as a tool, a sub-agent), by the name the model calls them. Not reported:
        <what this adapter leaves out, e.g. tools of a remote MCP server, a toolset resolved per run>."""
        return [tool.name for tool in self._reachable_tools()]  # framework-specific walk, deduplicated by name

    def _tool_descriptions(self) -> dict[str, str]:
        # Tool name -> the native tool's description, over the same walk as get_tool_names, so a reachable
        # agent's tool carries its description too; the descriptor's skills carry it
        return {tool.name: tool.description or "" for tool in self._reachable_tools()}
```

**Key requirements:**
- `get_description()` is optional since #603: nothing in OAK reads it, and the base returns `""`. Implement it when the native agent has a description worth handing to application code; never rely on it reaching a card, a tool or the catalog
- `_native_description()` seeds the descriptor's `description`, which the agent catalog, an A2A card and an MCP tool publish (#603). Implement it **only** when the framework has a field that is a description by its own definition, separate from the instructions (OpenAI `handoff_description`, ADK and Pydantic AI `description`), and return that field as it is. Never fall back to the instructions, a system prompt, a goal or a backstory: leave the base's `""` and the application declares the text with `Module.describe`. If your adapter appends OAK's system-tool guidance to that same native field, strip it here (the ADK adapter does)
- `get_tool_names()` and `_tool_descriptions()` report the native agent's tools (#603). The base class builds the agent's descriptor from them, once, on first read, so read the native agent in these methods rather than caching anything in `__init__` (system tools are attached after the base constructor returns). The contract is **statically declared tools only**: report what the native agent object, and every agent a run of it can reach, holds when it is loaded, under the name the application declared each tool by, and do no I/O to find more. "Can reach" means handoff targets, agents used as tools, sub-agents and workflow nodes, managed agents, compiled subgraphs and delegation coworkers: a run keeps the filter of the agent it started with, and a gate refuses a tool the filter does not list, so a reachable agent's tool left out here can never be allowed (spec refinement 20). A prefix or rename the application puts on a toolset is part of that name; a prefix your adapter adds itself to serve a tool is not (the Claude adapter serves `lookup` as `mcp__ak__lookup` and reports `lookup`, mapping between the two where it gates the call). Tools that only exist at run time (a remote MCP server's, a toolset resolved per run, an agent built inside a tool) are not reported; say in the method's docstring what your adapter leaves out, since an authorization policy can only name a tool the descriptor lists. Do not build an A2A card: `get_a2a_card()` was removed, and the A2A surface builds every card from the registry's descriptor (`A2ACardBuilder.build(descriptor)`); MCP agent tools and the catalog route read the same record. Add the descriptor cases to `tests/test_tool_<name>.py` (tool names in order, one skill per tool with its description)
- Store the native agent in `self._native_agent` for access in the Runner
- Declare `RESERVED_RUN_OPTIONS: ClassVar[Mapping[str, str]]` (#754): every keyword your runner passes itself, plus any that changes the result shape your reply mapping reads, each mapped to a one-line reason. `Module.run_options` rejects them at declaration with that reason. Override `validate_run_options` only for a nested key (LangGraph's `config.configurable.thread_id`)

### 4b. Gate the Agent's Tools

With an `authorization` block, `Runtime` publishes one `ToolFilter` per run: the tools the run's principal is
offered and why each other one is refused (#603, spec section 9). **Only the adapter enforces it.** No core
code stops a tool call, and the base class reports no ungated tools, so an adapter that skips this step loads
under the block and silently enforces nothing. Read the eight existing gates before writing yours; the shape
is the same everywhere, the mechanism is the framework's own:

| Mechanism | Adapters | What the gate is |
|---|---|---|
| A per-run hook passed on the native call | Pydantic AI, Claude | `AKToolGateCapability` (`capabilities=`), `_native_options` (`allowed_tools` / `disallowed_tools` plus the `PreToolUse` hook) |
| A hook set on the native agent at wrap time | OpenAI, MAF, ADK, smolagents | `OpenAIToolGate` (`is_enabled` and an input guardrail), `AKToolGateMiddleware` and `AKToolOfferMiddleware` (first in the agent's `middleware`), `GoogleADKToolGate` (`before_tool_callback`), `SmolagentsToolGate` (`forward` wrapped) |
| A process-wide hook list | CrewAI | `CrewAIToolGate` (before and after tool-call hooks) |
| Inside the tools the `ToolBuilder` makes | LangGraph | `LangGraphToolGate` (a compiled graph cannot be changed) |

The rules every gate follows:

- **Read the decision, never make it.** Ask `ToolGate.refusal(name, session=None)` from `agentkernel.core.tool`:
  the reason, or `None` when the run is not gated or the tool is allowed. Without a session it reads the
  current `ToolContext`'s, which your runner sets around the native call and which a native hook inherits.
  It fails closed (a filter it cannot read refuses the tool); if your hook finds the session another way
  (ADK reads an id from the native state), make that lookup fail closed too. A tool the framework runs on
  a thread it starts itself without copying the context sees no `ToolContext` and is let through: carry
  the context onto that thread (smolagents' local executor runs code under a `timeout` thread, which the
  gate replaces with one that runs it in a copy of the caller's context), and test a call that goes that
  way end to end.
- **Call time is required, list time where the framework allows.** Answer a refused call with the reason
  as the tool's result, never an exception into the framework, so the model reads it and the run carries
  on. Hide refused tools from the model too when the framework has a hook for what a turn offers.
- **Nothing changes without the block.** A gate that changes a native object or a process-wide list is put
  in place only when `Runtime.access_gate()` is not None, at wrap time and again in `attach_tool`, and is
  idempotent (mark what you wrapped). A per-run hook is added only when `ToolGate.current(session)` returns
  a filter. The native call stays keyword-for-keyword what it is without the block. Put the gate first and
  keep the application's own hooks, callbacks or middleware behind it, so they never see a call the gate
  refuses. Where the framework combines the hooks' decisions instead of running them in turn (the Claude
  Agent SDK runs every matching `PreToolUse` hook and keeps `deny` over any other answer), the position
  changes nothing and the gate stays where the adapter already puts its own hook.
- **What you declare is what you gate.** `ToolFilter.allows` is false for a name the agent never declared,
  so a gate refuses every tool `get_tool_names()` leaves out. Declare every tool the gate can see, under the
  name the model calls it by (a toolset's prefix or rename included), and the tools of every agent a run can
  reach: a run keeps the filter of the agent it started with whichever agent calls the tool (handoff
  targets, agents used as tools, sub-agents and workflow nodes, managed agents, delegating coworkers,
  compiled subgraphs). Walk them with one helper the gate and the declaration share.
- **Leave the framework's control-flow tools alone.** A tool the framework adds to move or end a run
  (ADK's transfer and structured response, CrewAI's delegation tools, smolagents' `final_answer`) is
  neither declared nor gated; recognise it by type or by the framework's own key. A policy cannot deny a
  move between agents; the tools reached afterwards are gated.
- **Report what you cannot gate.** `ungated_tool_names()` names what the application bound that your gate
  cannot reach (a tool built outside your `ToolBuilder`, an MCP server listed only inside a run, a tool run
  in a remote sandbox); under the block such an agent does not load (design Q12).
  `provider_tool_names()` names what the model provider runs on its side (hosted and built-in tools); it
  is logged once at startup, not refused. A tool type the framework runs in this process, on the
  application's code, is not the provider's even when it is not a function tool (the OpenAI SDK's local
  `ShellTool`, `ApplyPatchTool`, `ComputerTool`, `CustomTool`): if your gate cannot reach it, it is ungated.
  Classify by allowlist: list what is known to be the provider's and treat any other tool type as ungated,
  so a type a later SDK adds is refused rather than trusted, and add a test that compares the SDK's own
  list of tool types with your classification, so the dependency bump that adds one fails until it is
  classified (`test_every_tool_type_the_sdk_defines_is_classified` in the OpenAI suite).
- **A paused call is asked again.** When the framework pauses for approval, the resume must be decided by
  the resume's filter: a policy or a level can change in between (Pydantic AI turns such an approval into a
  denial; LangGraph and Claude re-check in the gate itself).
- **Realtime too.** If the framework has a native realtime session, make sure it calls the same gate. The
  `RealtimeConnection` sets the `ToolContext` at connect and publishes the call's filter (the room's).

### 5. Implement the ToolBuilder

Subclass `ToolBuilder` from `agentkernel.core.tool`:

```python
from agentkernel.core.tool import ToolBuilder

class <Name>ToolBuilder(ToolBuilder):
    @classmethod
    def bind(cls, funcs: list) -> list:
        """Wrap plain Python functions into framework-native tool objects."""
        tools = []
        for func in funcs:
            # Convert func to framework-specific tool format
            tool = framework_specific_tool_wrapper(func)
            tools.append(tool)
        return tools
```

Add `**options` and forward them when the framework's own tool wrapper takes per-tool arguments that
change what the tool *is*. Three adapters do — OpenAI (`function_tool`), Google ADK (`FunctionTool`)
and Pydantic AI (`Tool`) — and in each the framework's human-in-the-loop gate (`needs_approval`,
`require_confirmation`, `requires_approval`) is exactly such an argument: without forwarding, a gated
tool could only be declared natively, giving up the framework-free function the builder exists to
allow. Options apply to every function in the call, so tools wanting different ones are bound in
separate calls. Do not add the parameter when the framework has no such arguments — smolagents'
`tool()` takes only the function.

### 6. Implement the Module

Subclass `Module` from `agentkernel.core.module`:

```python
from agentkernel.core.module import Module
from agentkernel.trace.trace import Trace

class <Name>Module(Module):
    def __init__(self, agents: list):
        super().__init__()
        # Check if tracing is enabled, use traced runner if so
        trace_runner = Trace.get().<name>()  # returns Runner or None
        self.runner = trace_runner if trace_runner else <Name>Runner()
        self.load(agents)

    def _wrap(self, agent, agents) -> <Name>Agent:
        return <Name>Agent(agent.name, self.runner, agent)

    def load(self, agents: list) -> "Module":
        return super().load(agents)

    # pre_hook / post_hook / run_options are inherited from Module: they resolve the wrapped agent
    # through _native_agent_name(agent), which defaults to agent.name. Override that hook only when
    # your framework registers agents under something else (CrewAI: role).
```

**Key requirements:**
- Constructor takes native framework agents, creates a Runner, calls `self.load(agents)`
- `_wrap()` creates the Agent wrapper — the agent `name` must come from the native agent
- Support trace runners via `Trace.get().<name>()`
- `pre_hook`, `post_hook` and `run_options` are inherited and concrete (they share `Module._wrapped`, which raises `ValueError` for an agent not loaded in the module); override `_native_agent_name(agent)` only when the native agent is not registered under `agent.name` (CrewAI uses `role`, smolagents a fallback name)

### 7. Create the `__init__.py`

```python
# ak-py/src/agentkernel/framework/<name>/__init__.py
from .<name> import <Name>Module, <Name>ToolBuilder
```

### 8. Create the Public API Alias

Create `ak-py/src/agentkernel/<name>.py`:

```python
from .framework.<name> import <Name>Module, <Name>ToolBuilder
```

This allows users to import as `from agentkernel.<name> import <Name>Module`.

### 9. Update Package Exports

Add the framework to `ak-py/src/agentkernel/__init__.py` if appropriate (following the existing pattern).

### 10. Add Optional Dependencies

In `ak-py/pyproject.toml`, add an optional dependency group:

```toml
[project.optional-dependencies]
<name> = [
    "framework-package>=x.y.z",
    # Add any instrumentation packages for tracing support
]
```

### 11. Add Tracing Support

There are **four** built-in tracing backends, each with per-framework traced runners. A new framework needs a traced runner under **each** of `ak-py/src/agentkernel/trace/langfuse/<name>.py`, `trace/openllmetry/<name>.py`, `trace/logfire/<name>.py`, and `trace/cloudwatch/<name>.py` (the CloudWatch runner takes the `CloudWatch` tracer and wraps `super().run()` in `self._tracer.span(...)`):

```python
from ...framework.<name>.<name> import <Name>Runner

class LangFuse<Name>Runner(<Name>Runner):
    def __init__(self, langfuse_client):
        super().__init__()
        self._client = langfuse_client

    async def run(self, agent, session, requests):
        with self._client.start_as_current_span(name=agent.name):
            return await super().run(agent, session, requests)
```

Also add a framework method in `ak-py/src/agentkernel/trace/base.py` and the corresponding `Trace.<name>()` method in `ak-py/src/agentkernel/trace/trace.py`. Make the `BaseTrace` method **non-abstract**, raising `NotImplementedError` naming the tracer (as `claude()` does): a new `@abstractmethod` would stop every bring-your-own dotted-path tracer written before your adapter from instantiating. Then implement it in all four built-in tracers, including CloudWatch.

### 11b. Add a Cost Gateway Binding

With a `cost` block, a model call is billed and counts against budgets only if it reaches the LLM gateway with the run's attribution headers (#954, `docs/docs/advanced/cost.md`, *The Coverage Rule*). Give the framework a way to make that happen.

**If the framework has a LiteLLM model or client**, subclass it in `ak-py/src/agentkernel/framework/<name>/cost.py`, as `framework/openai/cost.py` does with `GatewayLitellmModel`:

```python
from <framework>.models import LiteLLMModel

from ...cost.client import GatewayLiteLLM


class Gateway<Name>Model(LiteLLMModel):
    """``LiteLLMModel`` sent to the cost gateway, with the running call's attribution headers on every request."""

    def __init__(self, model: str, **kwargs) -> None:
        call = GatewayLiteLLM().call_kwargs(model, {})  # raises AKConfigError without a cost block
        super().__init__(model, api_base=call["api_base"], api_key=call["api_key"], **kwargs)

    # Override the one seam every request passes through and merge the headers there:
    # GatewayLiteLLM().headers(extra_headers=<the caller's headers>), so AK's keys win.
```

- Read the headers **and the key on every call**: the headers come from the running call's context, and a rotated secret has to be picked up. Build a `GatewayLiteLLM` per call rather than holding one on the instance, so a copied or pickled model never carries the gateway's client. The exception is a framework whose own `client` attribute is the seam: smolagents and LangChain set it to a `GatewayLiteLLM`.
- If the framework's client can be replaced by the caller, refuse a caller-supplied one (`ValueError`) rather than letting it route around the gateway.
- `cost.py` imports LiteLLM at module scope, so never import it from the package. Resolve the name lazily in `framework/<name>/__init__.py`, as `framework/openai/__init__.py` does:

  ```python
  def __getattr__(name: str):
      # The cost binding loads LiteLLM, so it is imported on first use, not with the package.
      if name == "Gateway<Name>Model":
          from .cost import Gateway<Name>Model

          return Gateway<Name>Model
      raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
  ```

  Then re-export that `__getattr__` from the public alias, `agentkernel/<name>.py`: `from .framework.<name> import __getattr__`.

**If the framework has no LiteLLM seam**, use one of the other two routes:
- **A native client already pointed at the gateway.** Add the runner to `CostRunOptions` (`cost/run_options.py`, `_SUPPORTED`): it merges the attribution headers into the framework's native run-options field. Pydantic AI uses this route.
- **A CLI or subprocess.** Wire the gateway in through the runner's environment, as `ClaudeRunner` does (`framework/claude/claude.py`: the Anthropic base URL and `ANTHROPIC_CUSTOM_HEADERS`; it refuses providers that would bypass the gateway).

Tests: a class for the framework in `tests/test_cost_bindings.py`. It checks that the binding is built only with a `cost` block, that it imports from `agentkernel.<name>`, and that the headers reach the native call from context, including inside `asyncio.to_thread` if the framework runs there. Docs: a row in the coverage table of `docs/docs/advanced/cost.md`, and the class name in the *Cost management coverage* gotcha of the bundled `ak-build` skill.

### 12. Add Tests

Create tests in `ak-py/tests/`:

```python
# ak-py/tests/test_<name>_runner.py
# ak-py/tests/test_tool_<name>.py
```

Follow the existing test patterns (e.g. `test_openai_runner.py`, `test_smolagents_runner.py`, `test_pydanticai_runner.py`, `test_tool_adk.py`) — use `DummyRunner`, `DummyAgent` for unit tests, `monkeypatch` for config overrides, `@pytest.mark.asyncio` for async tests.

`tests/test_tool_gates_<name>.py` holds the tool gate (#603), on real SDK objects driven by a scripted model so
no network is called (see `test_tool_gates_pydanticai.py` and `test_tool_gates_maf.py`): a denied tool is not
run and the model receives the reason, an allowed one runs beside it, a tool the filter never listed is
refused, a run that is not gated runs every tool, a streamed run is gated the same, a call approved while
paused is refused when the resume's filter denies it, the gate runs ahead of an application hook that is
kept, nothing native changes without the block (and the native call's keywords are the same), the declared
names are the names a real run serves, `ungated_tool_names` and `provider_tool_names` report what they should,
and a run through `Runtime` under the `authorization` fixture is decided by the principal's level. Then break
each rule once and confirm a test fails.

`tests/test_tool_<name>.py` also carries the tool-reporting cases (#603), on real SDK objects: `get_tool_names()` in declaration order, `_tool_descriptions()` for a described and an undescribed tool, the descriptor that results (one skill per tool carrying its description), and the description case: the native description field seeds `descriptor.description`, and an agent with instructions and no description gets an empty one.

### 13. Add Examples

Create at minimum:
- `examples/cli/<name>/` — CLI demo with `demo.py`, `pyproject.toml`, `demo_test.py`
- `examples/api/<name>/` — API demo (optional but recommended)

### 14. Add Documentation

- Add a page under `docs/docs/frameworks/<name>.md` — note the page slug may differ from the adapter directory name (e.g. the `adk` adapter's page is `docs/docs/frameworks/google-adk.md`, referenced as `'frameworks/google-adk'` in `docs/sidebars.js`)
- Update `docs/sidebars.js` to include the new framework
- Landing page (`docs/src/components/`): add an item to the **Agent frameworks & dev tools** row of `INTEGRATION_ROWS` in `HomeSections/integrations.data.tsx` (role `Framework`, `href` to the new page, logo or `react-icons/si` glyph); add `pick("<item name>")` to the **Agent frameworks** card in `ArchitectureOverview/data.tsx`; raise the count in the Build stage's "Adapters for eight agent frameworks" point in `HomeSections/index.tsx` (`STAGES`). Logo sourcing and the build check are in `ak-dev-sync-docs-from-branch`, *Docs-Site Landing and Features Pages*
- Features page (`docs/src/pages/features.tsx`): the **Framework adapters** capability under Build: the count in its `summary` and a `more` link to the new page. Grep `docs/src/pages/*.tsx`, `docs/src/components/FAQ/index.tsx`, the root `README.md` and `docs/docs/intro.md` for the framework roll call and add the new name wherever the others are listed
- Add the framework's row to the **Where a denied tool is stopped** table in `docs/docs/advanced/identity-and-access.md`, saying whether a denied tool is hidden from the model, how a refused call is answered, and what the gate cannot reach
- The framework's own page carries the same sections as the other framework pages: Tool Binding, Structured Output, Per-run context/state, Native run options, Human in the loop (say so when `supports_pause` stays `False`), Features and Example
- Every other roll call. Grep the whole repo for the most recently added framework's name and compare its hits with the new framework's, e.g. `grep -rIl -i 'pydantic.\?ai' docs/docs docs/src ak-py/src/agentkernel/skills .agents/skills README.md ak-py/README.md`. Typical surfaces: `installation.md` (the framework's section and the `all` extras line), `quick-start.md` (a tab), `examples/overview.md`, the streaming-capable lists (`api/rest-api.md`, `core-concepts/configuration.md`, `core-concepts/overview.md`, the Azure/GCP deployment pages), the AG-UI tables (`api/agui-server.md`, `integrations/agui.md`), `advanced/human-in-the-loop.md`, the traceability depth tables, the native-handle list in `core-concepts/session.md`, `docs/src/components/FrameworkSelector`, `FRAMEWORKS` in `docs/src/components/AccessFlowDiagram` (the tool gate node), the marketing pages under `docs/src/pages/`, the bundled user skills (`ak-build`, `ak-init`, `ak-test`, `ak-add-capabilities`), and the framework lists in the developer skills

## Checklist

- [ ] `ak-py/src/agentkernel/framework/<name>/` directory with `__init__.py` and `<name>.py`
- [ ] `<Name>Session` (if needed), `<Name>Runner`, `<Name>Agent`, `<Name>Module`, `<Name>ToolBuilder`
- [ ] `<Name>Runner.stream()` implemented — either real event streaming or a `NotImplementedError` stub
- [ ] `<Name>Runner.supports_streaming` declared — `False` when `stream()` only raises, so callers reject instead of provoking it
- [ ] `<Name>Runner.supports_pause` declared (#606) — leave it at the inherited `False` unless the framework has a **durable, programmatic** pause. Unlike `supports_streaming` it defaults to False, so a framework without one needs no declaration and `resume()`/`resume_stream()` keep their raising defaults
- [ ] When it does pause: detection placed **before** the existing reply mapping (a paused run still fills the answer field with the text produced on the way to stopping), the record written with `PausedRunState.add` inside the `try` after a successful call, and any framework-specific rejection raised **above** the `try` — the adapter's `except Exception` would otherwise flatten it into a generic reply
- [ ] When it does pause: **you** clear the record with `PausedRunState.clear` on the success path, inside the `try`. `Runtime` deliberately does not tidy up after you — it cannot tell a failed resume from an ordinary reply, so a fallback there would destroy the pause on a transient error. A record still present after a resume means that resume failed and the decision can be sent again
- [ ] When it does pause and your framework holds **one conversation per session**, replace with `PausedRunState.clear_for_runner(session, self.name)` rather than clearing the list — another framework's agent may hold an independent, still-answerable pause on the same session. Only OpenAI appends, because its `RunState` is a self-contained snapshot
- [ ] When it does pause: `resume()` and `resume_stream()` produce the **same shapes `run()` and `stream()` do** — the structured-reply mapping, the event envelope, the reasoning events. Three of ADK's review findings were a resumed turn quietly differing from an ordinary one; share a helper between the pair rather than writing the second copy
- [ ] `<Name>Runner`'s `name` (passed to `super().__init__()`) matches the session key used in `session.get/set(...)` — required for `Session.get_framework_session()` to resolve it
- [ ] Public alias at `ak-py/src/agentkernel/<name>.py`
- [ ] Optional dependency group in `ak-py/pyproject.toml`
- [ ] Trace runners in `ak-py/src/agentkernel/trace/{langfuse,openllmetry,logfire,cloudwatch}/<name>.py` (optional)
- [ ] Updates to `trace/base.py` and `trace/trace.py` (if adding tracing)
- [ ] A cost gateway binding (Step 11b): `framework/<name>/cost.py`, loaded lazily by the package `__getattr__` and re-exported from `agentkernel/<name>.py`. Without a LiteLLM seam, a `CostRunOptions` branch or env wiring instead. Plus a `tests/test_cost_bindings.py` class, a coverage-table row in `advanced/cost.md` and the `ak-build` gotcha
- [ ] `<Name>Agent.RESERVED_RUN_OPTIONS` declared; `run()` and `stream()` each resolve once with `await agent.resolve_run_options(session, requests)` after the early returns and pass the mapping to `_native_kwargs` and your helpers (#754, #758)
- [ ] `_native_agent_name` overridden if the registered name is not `agent.name`
- [ ] `<Name>Agent.get_tool_names()` and `_tool_descriptions()` report the tools declared on the native agent (#603), their docstring says what is left out, no `get_a2a_card()` is defined, and `tests/test_tool_<name>.py` covers the names, the descriptions and the resulting descriptor skills
- [ ] A tool gate (Step 4b) that refuses a call through `ToolGate.refusal` with the reason as the tool's result, hides refused tools where the framework has a list-time hook, changes nothing without the `authorization` block, and re-checks a call approved while paused
- [ ] `get_tool_names()` covers every tool the gate can see, under the name the model calls, including the tools of every agent a run can reach; the framework's own control-flow tools are neither declared nor gated
- [ ] `ungated_tool_names()` and `provider_tool_names()` report what the gate cannot reach and what the provider runs; `tests/test_tool_gates_<name>.py` covers the gate, and the framework has a row in the identity page's tool table
- [ ] `<Name>Agent._native_description()` returns the framework's own description field if it has one apart from the instructions, and is left at the default otherwise; `tests/test_tool_<name>.py` asserts both that the field seeds `descriptor.description` and that instructions alone seed nothing
- [ ] Unit tests in `ak-py/tests/`, including: declared run options reach the native call, an OAK-owned key wins over a bypassed declaration, the declared dict is not mutated across runs, and the reserved keys are rejected through the module; a factory-merged mapping (a mock whose `resolve_run_options` returns it) wins over the static key at the native call, and `resolve_run_options` is awaited exactly once per `run` and per `stream` (#758)
- [ ] CLI example in `examples/cli/<name>/`
- [ ] Documentation in `docs/docs/frameworks/<name>.md`
- [ ] Landing page inventories: integration item (`HomeSections/integrations.data.tsx`), `pick()` chip on the Agent frameworks card (`ArchitectureOverview/data.tsx`), the framework count in the Build stage's points (`HomeSections/index.tsx`)
- [ ] The Framework adapters capability on `docs/src/pages/features.tsx` (count and `more` link), the FAQ answers, and `docs/docs/intro.md`
- [ ] Every other framework roll call updated (Step 14: installation, quick start, examples overview, streaming lists, AG-UI and tracing tables, session handles, FrameworkSelector, marketing pages, bundled and developer skills)
- [ ] Changelog fragment `changelog.d/<issue>.added.md` (`+<short-slug>.added.md` when the PR has no issue; `.breaking.md` only when existing code, config or deployments stop working), written for users with `ak-dev-sync-changelog-from-branch`
