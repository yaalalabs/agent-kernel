---
name: ak-dev-testing-conventions
description: >
  Testing conventions, patterns, and automation for Open Agent Kernel development. Use this skill
  when writing tests for new features, debugging test failures, or understanding the test
  infrastructure.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Testing Conventions

## Running Tests

```bash
cd ak-py
uv run pytest                           # Run all tests with coverage
uv run pytest tests/test_runtime.py     # Run specific test file
uv run pytest -k "test_session"         # Run tests matching pattern
uv run pytest -x                        # Stop on first failure
```

Coverage and HTML reports are auto-generated per `pyproject.toml`:
```toml
[tool.pytest.ini_options]
addopts = "--cov=src --cov-report=term --cov-report=html --html=report.html"
```

## Test File Organization

Tests live in `ak-py/tests/` and follow the naming convention `test_<module>.py`.

Ten subsystems ship a **reusable contract suite** a new backend must be run against, rather than
per-backend assertions written from scratch: `QueueTransportContract` (`pipeline/testing.py`),
`SandboxProviderContract` (`sandbox/testing.py`), `KnowledgeBaseContract` /
`DocumentStoreContract` (`knowledgebase/testing.py`), `IdentityProviderContract` / `RoleMapperContract`
(`identity/provider/testing.py`, #603), `AgentRegistryContract` (`identity/registry/testing.py`, #603),
`AuthorizerContract` (`identity/authz/testing.py`, #603), `CredentialStoreContract`
(`identity/credential/testing.py`, #603), `TraceFetchContract` (`trace/testing.py`, for
tracers that implement `BaseTrace.fetch_spans`), and `RealtimeRunnerContract` (`realtime/testing.py`: the
`RealtimeRunner.connect` / `disconnect` rules over a fake native session; the OpenAI and ADK realtime test
files subclass it), and cost management's `LLMGatewayContract` / `UserKeyStoreContract` /
`BudgetChangeAuthorizerContract` (`cost/testing.py`, #954; the gateway suite also runs against the real gateways in
`test_cost_litellm_live.py` and `test_cost_agentgateway_live.py`).
Each ships next to the ABC it constrains, so a bring-your-own backend author can import and subclass
it out of tree; the one exception is `AgentRegistryContract`, whose ABC lives in `core/registry.py`
(a `Runtime` needs a registry with nothing configured) while the suite sits with the store-backed
backends under `identity/registry/`. Each module imports `pytest` and is therefore kept out of its
package's exports. In every case the contract classes are deliberately not named `Test*`, so pytest
collects them only through the subclasses that supply a fixture.

A test that sets a `ToolContext` itself (a tool-gate suite does, to stand in for a runner) must not hand the token back from a fixture's teardown when the test is `async`: the test body runs in its own task context, so `ToolContext.reset()` there raises `ValueError: ... was created in a different Context`. Set it in the test and clear the variable in teardown (`ToolContext._context.set(None)`), as `running` in `test_tool_gates_openai.py` does; a sync test can reset the token as usual (`test_tool_gate.py`).

Shared fixtures live in `tests/conftest.py`. `static_identity` (#603) installs the real
`StaticIdentityProvider` over one seeded credential (`alice-secret` authenticates `alice`, groups
`ops`; everything else is `AuthenticationError`) as the process-wide provider by monkeypatching
`IdentityProviderFactory.get`, recording every `authenticate` call in `calls`, so a module's own
`AKConfig.get` stub needs neither an `identity` nor a `secret` block; the construction-from-config
path is pinned in `test_identity_providers.py`. `credentials` (#603, iteration 25) returns a function
installing an `identity.credentials` block on the live configuration (with a static provider nothing builds) and
returning the freshly reset `CredentialManager`; it empties the manager and the in-memory store before and after,
and code that authenticates builds `RequestAuthenticator(provider, manager)` itself. A test whose `AKConfig.get`
is a stub (the WebSocket and CLI suites) builds `CredentialManager(InMemoryCredentialStore(None), {}, 300)`
directly instead. `credential_manager` (#603) installs a `CredentialManager` over an empty in-memory store as
`CredentialManager.get` returns it, for a surface test that hands it to `RequestAuthenticator(provider,
credential_manager)` and reads what is left. `descriptor_only_registry` (#603) returns the class of
a registry that knows the descriptors it is built with and hosts no agent, standing in for a process
over a shared registry store: hand an instance to `Runtime(sessions, registry=...)` to test a surface
serving agents another process hosts, and subclass it in a test to count or fail store reads.
`surface_agent` (#603) returns the class of an agent served on the surfaces it is built with
(`surface_agent("internal", ["a2a"])`; every surface when omitted) whose reply, streamed or not, is its
own name, and `kept_off_rest` a `Runtime` of the test's own hosting `internal` (on `a2a` only, registered
first) beside `public`: run a request under it (`with kept_off_rest:`) and the reply says which agent it
reached, so a test of an entry point reads the 404 for the named agent and `public` for the default.
`authorization` (#603) returns a function that installs a static `authorization` block on the live
configuration (`authorization(grants=[...], tools=[...])`) and drops the shared authorizer and access gate
before and after the test, so everything from the gate down runs as in a configured process: the real
factory, the static backend with the lookups it supplies itself, the real gate. Call it after anything
that replaces or resets `AKConfig` (inside a helper that patches `AKConfig.get`, for instance).
A configuration stub that is a bare `Mock()` needs `config.authorization = None` wherever a chat router
is mounted or a run starts: the block is read there, and a `Mock` attribute reads as a configured one
(the `FakeCfg` classes gained the attribute with iteration 17 for the same reason).

The catalogue of test files, one row per file with what it tests, is `test-files.md`, beside this file. It has about 32,000 tokens, so it is searched and never read whole. Before you add or change a test, search it for the source folder or the class under test: `grep -n 'sandbox' .agents/skills/ak-dev-testing-conventions/test-files.md`. A change that adds a test file adds its row.

## Test Patterns

### Dummy Implementations for Unit Testing

Create minimal implementations of abstract classes:

```python
from agentkernel.core.base import Agent, Runner, Session
from agentkernel.core.model import AgentReplyText, AgentRequest, AgentRequestText


class DummyRunner(Runner):
    async def run(self, agent, session, requests):
        prompt = requests[0].prompt if isinstance(requests[0], AgentRequestText) else ""
        return AgentReplyText(response=f"ok:{prompt}")

    async def stream(self, agent, session, requests):
        # Runner.stream() is abstract — implement even in test doubles, and yield `StreamEvent`
        # members (never a bare `str` — `StreamChunk.event` rejects it with a `ValidationError`).
        # Raise NotImplementedError() (with a trailing `yield`) if the test doesn't exercise streaming,
        # or yield MessageStart/TextDelta/MessageEnd (own the message's boundaries yourself) to test
        # Runtime.stream() / AgentService.stream_multi().
        raise NotImplementedError()
        yield


class DummyAgent(Agent):
    def __init__(self, name="test-agent"):
        runner = DummyRunner("DummyRunner")
        super().__init__(name, runner)

    def get_description(self) -> str:
        return "Test agent"

    def override_system_prompt(self, prompt: str) -> None:
        pass

    def attach_tool(self, tool) -> None:
        pass
```

**A double that *does* exercise streaming yields events, not strings.** `Runner.stream()` is typed
`AsyncGenerator[StreamEvent, None]`, and `StreamChunk.event` is a discriminated union — so a bare
`str` raises a `ValidationError` the moment `Runtime.stream()` wraps it. A double owns its own
boundaries:

```python
from agentkernel.core.event import MessageEnd, MessageStart, TextDelta


class StreamingDummyRunner(Runner):
    async def run(self, agent, session, requests):
        return AgentReplyText(response="ok")

    async def stream(self, agent, session, requests):
        yield MessageStart(message_id="m-1")
        for token in ("Hel", "lo"):
            yield TextDelta(message_id="m-1", content=token)
        yield MessageEnd(message_id="m-1")
```

Every event reaches `PostHook.on_stream_event()`, but only `TextDelta` is projected into
`StreamChunk.delta` — so a test that accumulates the reply must filter on `chunk.delta is not None`
rather than slice by position. (`delta` is a model field, so the attribute always exists; it is `None`
on every non-text frame. Key *presence* is the wire-format rule, which applies to the serialised SSE
frames, not to the objects a test sees.)

A test double for a hook implements `on_stream_event`, and a double that returns a **list** ends the
chain for that event — so a two-hook test asserting what the second hook saw is the way to pin that
rule. See `RecordingHook` and `HaltingHook` in `tests/test_runtime_stream_events.py`.

### Async Test Patterns

Use `@pytest.mark.asyncio` for async tests:

```python
import pytest

@pytest.mark.asyncio
async def test_runtime_run():
    runtime = Runtime(InMemorySessionStore())
    agent = DummyAgent()
    runtime.register(agent)
    session = runtime.sessions().new("test-session")

    result = await runtime.run(agent, session, [AgentRequestText(prompt="hello")])
    assert result.response == "ok:hello"
```

### Monkeypatching Config

Use `monkeypatch` to override `AKConfig` for tests:

```python
def test_redis_session_store(monkeypatch):
    class FakeCfg:
        class session:
            type = "redis"
            cache = None
            class redis:
                url = "redis://localhost:6379"
                ttl = 60
                prefix = "ak:test:"

    monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: FakeCfg))
    store = SessionStoreBuilder.build()
    assert isinstance(store, RedisSessionStore)
```

A `Runtime(sessions)` built while such a stub is installed reads `config.registry` to choose its agent
registry (#603). A plain class without the attribute is fine (no block means the in-memory registry),
but a `Mock()` config answers it with another `Mock` and the factory fails on it: set
`config.registry = None`, or pass the registry explicitly with `Runtime(sessions, registry=InMemoryAgentRegistry())`.

Never hand-build the `execution` block (`SimpleNamespace`, a plain class, or a `Mock`'s auto
attributes) when the code under test reads it: call sites read the `_ExecutionConfig` properties
(`is_websocket`, `is_delta`, `is_sse`), which a plain stub lacks
(`AttributeError`) and a `Mock` answers truthily (every test silently takes the SSE path). Build a
real `_ExecutionConfig` and set the nested blocks the test needs on it:

```python
from agentkernel.core.config import _ExecutionConfig, _QueuesConfig, _ResponseStoreConfig

config = Mock()
config.execution = _ExecutionConfig(
    mode=ExecutionMode.WEBSOCKET_STREAMING,
    queues=_QueuesConfig(type="sqs"),
    response_store=_ResponseStoreConfig(type="dynamodb"),
)
```

Stubs that only feed `queues` to a transport test reach no mode branch and can stay as they are.

### Session Context Tests

Test the async context manager pattern:

```python
@pytest.mark.asyncio
async def test_session_context():
    session = Session("test-id")

    async with session:
        current = Session.current()
        assert current is session
        assert current.id == "test-id"

    # Outside context, no current session
    assert Session.current() is None
```

### Testing Volatile vs Non-Volatile Caches

```python
@pytest.mark.asyncio
async def test_volatile_cache_cleared():
    session = Session("test-id")

    async with session:
        session.get_volatile_cache().set("key", "value")
        assert session.get_volatile_cache().get("key") == "value"

    # Volatile cache is cleared after Runtime.run() completes
    # Non-volatile cache persists
```

### Testing Hooks

```python
@pytest.mark.asyncio
async def test_pre_hook_modifies_request():
    class TestPreHook(PreHook):
        async def on_run(self, session, agent, requests):
            for req in requests:
                if isinstance(req, AgentRequestText):
                    req.prompt = req.prompt.upper()
            return requests
        def name(self): return "test_hook"

    agent = DummyAgent()
    agent.pre_hooks.append(TestPreHook())
    # ... run through Runtime and verify modified input


@pytest.mark.asyncio
async def test_pre_hook_halts_execution():
    class BlockingHook(PreHook):
        async def on_run(self, session, agent, requests):
            return AgentReplyText(response="blocked", prompt="")
        def name(self): return "blocking_hook"

    # When a PreHook returns AgentReply, Runtime.run() returns it immediately
    # without calling the agent's runner
```

## Built-in Test Framework

Open Agent Kernel (OAK) provides a `Test` class (`ak-py/src/agentkernel/test/`) for integration testing. This framework is used in examples and can be used for testing deployed agents as well.

```python
from agentkernel.test import Test

# In test files
@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def test_client():
    test = Test("demo.py")       # Path to agent definition file
    await test.start()
    try:
        yield test
    finally:
        await test.stop()

@pytest.mark.order(1)
async def test_agent_response(test_client):
    await test_client.send("Who won the 1996 cricket world cup?")
    await test_client.expect(["Sri Lanka won the 1996 cricket world cup."])
```

### Test Modes

Configured via `test-config.yaml` — a separate, un-nested file resolved from the cwd (or
`AK_TEST_CONFIG_PATH_OVERRIDE`), loaded only when the test harness runs. It is not part of
`config.yaml`; a leftover `test:` section there is ignored:

```yaml
mode: score    # score | llm | fallback (default: fallback)
evaluator: deepeval   # built-in short name ('deepeval', 'opik' or 'jev'), or a dotted path to your own AKEvaluator subclass
llm:
  model: gpt-6-luna
  provider: openai
```

- **score**: Deterministic, offline scoring via the configured `AKEvaluator`'s `evaluate_by_score` — the built-in `DeepevalAKEvaluator` uses `Scorer.quasi_exact_match_score` (normalised whole-string equality, no LLM call); the built-in `OpikAKEvaluator` uses Opik's `LevenshteinRatio` instead (graded fuzzy-similarity, not exact-match); the built-in `JevAKEvaluator` has no score mode (`AKMetricNotSupported`), so `evaluator: jev` needs `mode: llm`
- **llm**: LLM-as-judge scoring via `evaluate_by_llm` — `deepeval` and `opik` use a `GEval` metric against the expected answer(s) (ground truth), while `jev` asks one TypeSafe Noul yes/no question (its probability is the score; comparison text is sent to `api.typesafe.ai`): `DeepevalAKEvaluator` via DeepEval's `GEval` and an `LLMTestCase`, `OpikAKEvaluator` via Opik's `GEval` and a single packed `output` string. Evaluation backends are pluggable (`agentkernel.test.AKEvaluator`, defined in `agentkernel.test.core.evaluator`); see `ak-py/src/agentkernel/test/test.py`
- **fallback**: Tries score first, falls back to llm if score fails

`evaluator` is resolved by `Test._resolve_evaluator` (`agentkernel/test/test.py`), the same
bring-your-own-dotted-path pattern `resolve_dotted`/`require_extra` (`core/util/factory.py`) use
for session stores, sandbox providers, and trace backends — a custom evaluator subclasses
`AKEvaluator` (imported from `agentkernel.test`) and implements `evaluate_by_score`/
`evaluate_by_llm`, each returning an `AKEvaluationResult`. See
`examples/cli/custom-evaluator/` for a full worked example, and
`docs/specs/555-pluggable-test-evaluators/` for the design/spec behind this interface.

`Test.compare`/`Test.expect` also take `return_metrics: bool = False` — when `True`, they return
the `AKEvaluationResult` instead of raising `AssertionError` on a failing comparison (other errors,
e.g. `AKEvaluationError`/`AKMetricNotSupported`, still propagate).

They also take `criteria: str | None = None`, a plain-language rubric handed to the evaluator as
`AKEvaluationCase.criteria` that replaces the judge's default rubric (`llm`/`fallback` modes; `score`
ignores it). Use it, instead of an exact expected string, when an example's agent adds wording the
test cannot predict, such as its own follow-up question: assert the stable part in `expected` and
say what to accept in `criteria`. Never assert a free-form follow-up question word for word.

### Test.compare() for API Tests

For HTTP API tests, use `Test.compare()`:

```python
response = await http_client.send("What is 2+2?")
Test.compare(response, ["4", "The answer is 4"])
```

## HTTP API Integration Tests

Pattern for testing deployed agents:

```python
class APITestClient:
    def __init__(self, url):
        self.url = url
        self.session_id = str(uuid.uuid4())

    async def send(self, prompt, endpoint=""):
        payload = {
            "prompt": prompt,
            "session_id": self.session_id,
            "agent": "triage"
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{self.url}{endpoint}", json=payload)
            resp.raise_for_status()
            return resp.json().get("result", "")

@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def http_client():
    endpoint = os.getenv("AK_TEST_ENDPOINT")
    yield APITestClient(endpoint)
```

## CI/CD Workflows

`ci-workflows.md`, beside this file, describes each workflow that tests or checks a pull request, and the known causes of failure of the nightly and weekly integration runs. Read it when the change touches `.github/workflows/`, an example's `deploy.sh` or the integration test scripts, or when a CI run fails for a reason the code does not explain.

## Best Practices

1. **Use ordered tests** (`@pytest.mark.order(n)`) when testing conversational flows where follow-up questions depend on prior context
2. **Use session-scoped fixtures** for test clients that are expensive to create
3. **Mock external services** (LLM APIs, cloud services) in unit tests — only hit real APIs in integration tests
4. **Test both success and failure paths** — especially for hooks and guardrails
5. **Use `DummyAgent`/`DummyRunner`** to isolate the component under test from framework-specific behavior
6. **Test session persistence** — verify that state survives across multiple `Runtime.run()` calls within the same session
