"""AG-UI over the queue pipeline (spec #710).

The four cases that carry the design are the ones that fail against the version of it that went
to review: a response store's chunk-streaming capability says nothing about whether another
process can read it; the marker has to survive the runner hop or the Response Handler never sees
it; the client's forwardedProps and context cannot cross on the session; and the state baseline
has to be taken after the inbound state is applied, not before.
"""

import base64
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from agentkernel.core.base import Session
from agentkernel.core.config import AKConfig
from agentkernel.core.event import MessageEnd, MessageStart, PausedInterruption, RunPaused, TextDelta
from agentkernel.core.model import (
    AgentDescriptor,
    AgentRequestAttachmentRef,
    AgentRequestImage,
    ExecutionMode,
    Principal,
    ReplyMessageType,
    StreamChunk,
)
from agentkernel.core.runtime import Runtime
from agentkernel.core.session.in_memory import InMemorySessionStore
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity import IdentityProvider, IdentityProviderFactory
from agentkernel.integration.agui.queue_handler import AGUIPipelineRequestHandler
from agentkernel.integration.agui.run_input import AGUIRunEnvelope, AGUIRunRequest
from agentkernel.integration.agui.state import AGUIState
from agentkernel.pipeline.agent_runner import AgentRunner, RealtimeAgentRunner, StreamAgentRunner
from agentkernel.pipeline.envelope import ATTR_AGUI, ATTR_REQUEST_ID, ATTR_USER_ID, QueueMessage, QueueName
from agentkernel.pipeline.response_handler import ResponseHandler
from agentkernel.pipeline.response_store.dynamodb import DynamoDBResponseStore
from agentkernel.pipeline.response_store.in_memory import InMemoryResponseStore
from agentkernel.pipeline.transport.in_memory import InMemoryTransport


def _use_mode(monkeypatch, mode, message_type=None):
    """Override the mode pair on the real config, so everything else the code reads stays real."""
    monkeypatch.setattr(AKConfig.get().execution, "mode", mode)
    monkeypatch.setattr(AKConfig.get().execution, "message_type", message_type)


def _use_session_type(monkeypatch, session_type):
    monkeypatch.setattr(AKConfig.get().session, "type", session_type)


def _use_attachment_store(monkeypatch, storage_type, enabled=True):
    monkeypatch.setattr(AKConfig.get().multimodal, "enabled", enabled)
    monkeypatch.setattr(AKConfig.get().multimodal, "storage_type", storage_type)


@pytest.fixture(autouse=True)
def _reset_state():
    InMemoryTransport.reset()
    InMemoryResponseStore._records.clear()
    InMemoryResponseStore._chunks.clear()
    yield
    InMemoryTransport.reset()
    InMemoryResponseStore._records.clear()
    InMemoryResponseStore._chunks.clear()


class _StubRequest:
    """Only `headers` is read once `_resolve_run_inputs` is stubbed out."""

    headers: dict = {}


class _AuthenticatedRunRequest(_StubRequest):
    """A request the identity dependency already authenticated, carrying a minimal RunAgentInput body."""

    def __init__(self):
        self.state = SimpleNamespace(principal=PRINCIPAL)

    async def json(self) -> dict:
        return {
            "threadId": "t-1",
            "runId": "r-1",
            "state": None,
            "messages": [{"id": "m1", "role": "user", "content": "hello"}],
            "tools": [],
            "context": [],
            "forwardedProps": None,
        }


PRINCIPAL = Principal(subject="u1", provider="test", namespace="test")


class _Provider(IdentityProvider):
    name = "test"

    async def authenticate(self, credential, context=None):
        return PRINCIPAL


class _FakeService:
    def __init__(self, session, agent_name="planner"):
        self.session = session

        class _Agent:
            name = agent_name

        self.agent = _Agent()


class _FakeHandler:
    """Stands in for AgentHandler; `during_run` sees the session the agent would see."""

    def __init__(self, session, chunks, during_run=None):
        self.service = _FakeService(session)
        self._chunks = chunks
        self._during_run = during_run

    def run_stream_sync(self, requests, principal=None, request_id=None):
        if self._during_run is not None:
            self._during_run(self.service.session)
        yield from self._chunks


class _FakeChatService:
    def __init__(self, session, chunks, during_run=None):
        self._handler = _FakeHandler(session, chunks, during_run)
        self.prepared = []
        self.surfaces = []
        self.principals = []

    def prepare_agent_handler(self, session_id, agent, surface=None, principal=None):
        self.prepared.append((session_id, agent))
        self.surfaces.append(surface)
        self.principals.append(principal)
        return self._handler


def _text_run():
    return [
        StreamChunk(event=MessageStart(message_id="m1")),
        StreamChunk(delta="Hi", event=TextDelta(message_id="m1", content="Hi")),
        StreamChunk(event=MessageEnd(message_id="m1")),
        StreamChunk(done=True),
    ]


def _agui_message(envelope=None, attributes=None, receive_count=1):
    body = AGUIRunRequest(session_id="t-1", agent="planner", requests=[], agui=envelope)
    return QueueMessage(
        body=body.model_dump_json(exclude_none=True),
        attributes=attributes if attributes is not None else {ATTR_AGUI: "1", ATTR_REQUEST_ID: "r1"},
        group_id="t-1",
        dedup_id="d1",
        receive_count=receive_count,
        message_id="m1",
    )


def _drain_output(transport, limit=20):
    """Chunks of one run share a group, and the transport keeps one in flight per group, so
    they come back one ack at a time rather than in a single fetch."""
    consumer = transport.create_consumer(QueueName.OUTPUT)
    messages = []
    for _ in range(limit):
        batch = consumer.fetch(1, 0.2)
        if not batch:
            break
        messages.append(batch[0])
        consumer.ack(batch[0])
    return messages


RUNNER_CLASSES = [AgentRunner, StreamAgentRunner, RealtimeAgentRunner]


def _run_through_runner(session, chunks, envelope=None, during_run=None, attributes=None, runner_cls=AgentRunner):
    transport = InMemoryTransport()
    chat_service = _FakeChatService(session, chunks, during_run)
    runner_cls(transport=transport, chat_service=chat_service).process(_agui_message(envelope, attributes))
    return _drain_output(transport), chat_service


class TestMarkerDispatchIsStructural:
    """The bypass this guards against was invisible because the tests only built AgentRunner.

    ``RUNNER_CLASSES`` is every class IOHandler can pick from ``execution.mode``; an AG-UI message
    must take the same path through all of them, so these cases run once per entry.

    ``process`` is the dispatcher and must stay the base class's for every runner; a subclass with
    different run behaviour overrides ``_process_run``. An override of ``process`` compiles, passes
    every ordinary test, and silently drops the AG-UI branch for whichever execution mode selects
    that class.
    """

    def test_the_matrix_covers_every_runner_class(self):
        """So a new sibling cannot be added without the cases below being run against it."""
        assert set(RUNNER_CLASSES) == {AgentRunner, *AgentRunner.__subclasses__()}

    @pytest.mark.parametrize("runner_cls", RUNNER_CLASSES)
    def test_no_subclass_overrides_the_dispatcher(self, runner_cls):
        assert runner_cls.process is AgentRunner.process, f"{runner_cls.__name__} must override _process_run, not process"

    @pytest.mark.parametrize("runner_cls", RUNNER_CLASSES)
    def test_the_agui_run_is_identical_whichever_class_was_selected(self, runner_cls):
        """Envelope applied, state snapshot emitted, marker on every output — for both classes."""
        envelope = AGUIRunEnvelope(state={"tasks": []}, forwarded_props={"page": "/x"})
        seen = {}

        def during_run(run_session):
            seen["forwarded_props"] = AGUIState.read_forwarded_props(run_session)
            AGUIState.write_state(run_session, {"tasks": [{"title": "buy milk"}]})

        outputs, chat_service = _run_through_runner(Session("t-1"), _text_run(), envelope=envelope, during_run=during_run, runner_cls=runner_cls)
        bodies = [json.loads(out.body) for out in outputs]

        assert chat_service.prepared == [("t-1", "planner")], "the AG-UI branch was not taken"
        assert seen["forwarded_props"] == {"page": "/x"}
        assert all(ATTR_AGUI in out.attributes for out in outputs)
        assert any("agui_state" in body for body in bodies)
        assert bodies[-1].get("done") is True

    @pytest.mark.parametrize("runner_cls", RUNNER_CLASSES)
    def test_a_permanent_failure_terminates_the_stream(self, runner_cls):
        """Without `done` the edge waits out its whole budget and reports a timeout instead.

        This is the runner's own handler, not the Response Handler's: the two are separate
        methods, and only this one runs when the input message exhausts its retries.
        """
        transport = InMemoryTransport()
        runner_cls(transport=transport, chat_service=_FakeChatService(Session("t-1"), [])).on_permanent_failure(_agui_message())

        outputs = _drain_output(transport)
        assert len(outputs) == 1
        body = json.loads(outputs[0].body)
        assert body["done"] is True, "an AG-UI error chunk without `done` never ends the client's stream"
        assert body["error"]
        assert ATTR_AGUI in outputs[0].attributes


class TestTheRunnerAppliesTheSurfaceTheBodyCarries:
    """The runner prepares the handler itself for an AG-UI run, so it hands the body's surface on itself (#603)."""

    @pytest.mark.parametrize("surface", ["agui", None])
    def test_the_agent_is_selected_for_the_surface_the_edge_named(self, surface):
        transport = InMemoryTransport()
        chat_service = _FakeChatService(Session("t-1"), _text_run())
        body = AGUIRunRequest(session_id="t-1", agent="planner", requests=[], surface=surface)
        message = _agui_message()
        message.body = body.model_dump_json(exclude_none=True)

        AgentRunner(transport=transport, chat_service=chat_service).process(message)

        assert (chat_service.prepared, chat_service.surfaces) == ([("t-1", "planner")], [surface])

    @pytest.mark.parametrize("principal", [PRINCIPAL, None], ids=["authenticated", "nobody"])
    def test_the_agent_is_checked_for_the_principal_the_body_carries(self, principal):
        """The access gate is asked at the pre-run check for whoever the run will act as (#603, iteration 18)."""
        transport = InMemoryTransport()
        chat_service = _FakeChatService(Session("t-1"), _text_run())
        body = AGUIRunRequest(session_id="t-1", agent="planner", requests=[], principal=principal)
        message = _agui_message()
        message.body = body.model_dump_json(exclude_none=True)

        AgentRunner(transport=transport, chat_service=chat_service).process(message)

        assert chat_service.principals == [principal]


class TestTheMarkerSurvivesTheRunnerHop:
    """Without the allowlist entry the Response Handler never sees the marker (#710 §1-2)."""

    def test_every_output_message_carries_the_marker(self):
        outputs, _ = _run_through_runner(Session("t-1"), _text_run())

        assert outputs, "the runner produced no output messages"
        assert all(ATTR_AGUI in out.attributes for out in outputs)

    def test_the_marker_routes_the_runner_to_the_streaming_path_under_rest_sync(self, monkeypatch):
        """IOHandler picks the runner class from execution.mode; the marker has to beat it."""
        _use_mode(monkeypatch, ExecutionMode.REST_SYNC)
        outputs, _ = _run_through_runner(Session("t-1"), _text_run())

        # One message per event rather than a single assembled reply.
        assert len(outputs) == 4
        assert json.loads(outputs[0].body)["event"]["type"] == "message_start"


class TestTheEnvelopeCrossesTheQueue:
    """forwardedProps and context live in the volatile cache, which no session store persists."""

    def test_the_inbound_values_reach_the_running_session(self):
        seen = {}
        session = Session("t-1")
        envelope = AGUIRunEnvelope(
            state={"tasks": [{"title": "existing"}]},
            forwarded_props={"page": "/dashboard"},
            context=[{"description": "locale", "value": "en-GB"}],
        )

        def during_run(run_session):
            seen["state"] = AGUIState.read_state(run_session)
            seen["forwarded_props"] = AGUIState.read_forwarded_props(run_session)
            seen["context"] = AGUIState.read_context(run_session)

        _run_through_runner(session, _text_run(), envelope=envelope, during_run=during_run)

        assert seen["state"] == {"tasks": [{"title": "existing"}]}
        assert seen["forwarded_props"] == {"page": "/dashboard"}, "forwardedProps did not reach the agent"
        assert seen["context"] == [{"description": "locale", "value": "en-GB"}]

    def test_the_per_run_values_stay_volatile(self):
        """They must not become durable, or the previous turn's context leaks into the next one."""
        session = Session("t-1")
        envelope = AGUIRunEnvelope(state={"a": 1}, forwarded_props={"page": "/x"}, context=[{"description": "d", "value": "v"}])

        _run_through_runner(session, _text_run(), envelope=envelope)

        durable = dict(session.get_all(volatile=False))
        non_volatile = durable["nv_cache"].model_dump() if hasattr(durable.get("nv_cache"), "model_dump") else {}
        assert "agui_state" in json.dumps(non_volatile), "state should be durable"
        assert "agui_forwarded_props" not in json.dumps(non_volatile), "forwardedProps must not be persisted"
        assert "agui_context" not in json.dumps(non_volatile), "context must not be persisted"

    def test_a_run_without_an_envelope_is_unaffected(self):
        outputs, _ = _run_through_runner(Session("t-1"), _text_run(), envelope=None)
        assert len(outputs) == 4


class TestTheStateSnapshot:
    def test_no_snapshot_when_the_agent_changes_nothing(self):
        """The baseline is taken after the envelope is applied, so inbound state is not a change."""
        envelope = AGUIRunEnvelope(state={"tasks": [{"title": "existing"}]})
        outputs, _ = _run_through_runner(Session("t-1"), _text_run(), envelope=envelope)

        assert not any("agui_state" in json.loads(out.body) for out in outputs)

    def test_a_snapshot_is_emitted_when_the_agent_writes_state(self):
        def during_run(session):
            AGUIState.write_state(session, {"tasks": [{"title": "buy milk"}]})

        outputs, _ = _run_through_runner(Session("t-1"), _text_run(), during_run=during_run)
        bodies = [json.loads(out.body) for out in outputs]

        assert any("agui_state" in body for body in bodies)

    def test_the_snapshot_precedes_the_terminal_chunk(self):
        """stream() returns at the first `done`, so a snapshot sent after it is never read."""

        def during_run(session):
            AGUIState.write_state(session, {"tasks": [{"title": "buy milk"}]})

        outputs, _ = _run_through_runner(Session("t-1"), _text_run(), during_run=during_run)
        bodies = [json.loads(out.body) for out in outputs]

        snapshot_at = next(i for i, body in enumerate(bodies) if "agui_state" in body)
        terminal_at = next(i for i, body in enumerate(bodies) if body.get("done"))
        assert snapshot_at < terminal_at


class TestResponseHandlerDispatch:
    """The marker branch runs ahead of the execution.mode branch, so AG-UI never depends on it."""

    @pytest.mark.parametrize(
        "mode, message_type",
        [
            (ExecutionMode.REST_SYNC, None),
            (ExecutionMode.REST_SYNC, ReplyMessageType.DELTA),
            (ExecutionMode.REST_ASYNC, None),
            (ExecutionMode.ASYNC, None),
            (ExecutionMode.ASYNC, ReplyMessageType.DELTA),
        ],
    )
    @pytest.mark.parametrize("user_id_present", [False, True])
    def test_chunks_reach_the_store_whatever_the_mode_or_user_id(self, monkeypatch, mode, message_type, user_id_present):
        _use_mode(monkeypatch, mode, message_type)

        attributes = {ATTR_AGUI: "1", ATTR_REQUEST_ID: "r1"}
        if user_id_present:
            # The runner injects this from the body on the scheduled-trigger path; it must not
            # divert an AG-UI chunk to the WebSocket push.
            attributes[ATTR_USER_ID] = "u1"

        store = InMemoryResponseStore()
        handler = ResponseHandler(transport=InMemoryTransport(), response_store=store)
        handler.process(QueueMessage(body=json.dumps({"delta": "Hi", "done": True}), attributes=attributes, message_id="m1"))

        assert [chunk for chunk in store.stream("r1", chunk_timeout=2)] == [{"delta": "Hi", "done": True}]

    def test_permanent_failure_writes_one_terminal_chunk(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.REST_SYNC)
        store = InMemoryResponseStore()
        handler = ResponseHandler(transport=InMemoryTransport(), response_store=store)

        handler.on_permanent_failure(QueueMessage(body="{}", attributes={ATTR_AGUI: "1", ATTR_REQUEST_ID: "r1"}, message_id="m1"))

        chunks = [chunk for chunk in store.stream("r1", chunk_timeout=2)]
        assert len(chunks) == 1 and chunks[0]["done"] is True and chunks[0]["error"]

    def test_an_unmarked_message_is_untouched(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.REST_SYNC)
        store = InMemoryResponseStore()
        handler = ResponseHandler(transport=InMemoryTransport(), response_store=store)

        handler.process(QueueMessage(body=json.dumps({"result": "hi"}), attributes={ATTR_REQUEST_ID: "r1", "status_code": "200"}, message_id="m1"))

        assert store.get_record("r1")["body"] == {"result": "hi"}


class TestTheEnvelopeBudget:
    """The budget belongs to the queue hop, not to the protocol (PR #755 review).

    ``build`` is shared with the direct handler, which puts the envelope on nothing, so charging
    the budget there would start rejecting large-state requests that work today.
    """

    class _Input:
        """The three fields `build` reads off a RunAgentInput."""

        def __init__(self, state):
            self.state = state
            self.forwarded_props = None
            self.context = []

    def _oversized(self):
        return AGUIRunEnvelope.build(self._Input({"blob": "x" * (AGUIRunEnvelope.BUDGET_BYTES + 1)}))

    def test_building_an_oversized_envelope_is_not_an_error(self):
        assert self._oversized().state is not None

    def test_the_enqueueing_handler_rejects_it_with_a_400_naming_the_budget(self):
        with pytest.raises(HTTPException) as excinfo:
            self._oversized().reject_if_oversized()

        assert excinfo.value.status_code == 400
        assert str(AGUIRunEnvelope.BUDGET_BYTES) in excinfo.value.detail

    def test_an_envelope_within_budget_passes(self):
        AGUIRunEnvelope.build(self._Input({"tasks": []})).reject_if_oversized()


class _RecordingProducer:
    """Stands in for RequestProducer, keeping what was enqueued and which thread sent it."""

    def __init__(self):
        self.threads = []
        self.requests = []

    def enqueue(self, request, **kwargs):
        self.threads.append(threading.current_thread())
        self.requests.append(request)
        return {}


class _RunInputStub:
    """The handful of RunAgentInput fields `_run` and `_events_from_store` read."""

    thread_id = "t-1"
    run_id = "r-1"
    parent_run_id = None
    state = None
    forwarded_props = None
    context = []


def _edge_handler(monkeypatch, requests=None, store=None):
    """A handler with the edge half stubbed back to what the caller under test supplies.

    `_resolve_run_inputs` is the direct handler's verbatim and has its own tests, so these cases
    skip it and hand `_run` the agent and requests it would have produced.
    """
    handler = TestPreconditions._construct(store or InMemoryResponseStore(), "in_memory")
    agent = AgentDescriptor(id="planner", name="Planner")  # what the edge resolves: the registry's record, by id

    async def _resolved(agent_name, request):
        return PRINCIPAL, agent, _RunInputStub(), list(requests or [])

    monkeypatch.setattr(handler, "_resolve_run_inputs", _resolved)
    monkeypatch.setattr(handler, "_warn_if_unreadable", lambda *a, **k: None)
    handler._producer = _RecordingProducer()
    return handler


async def _drain_events(response):
    """Parse the SSE payloads a StreamingResponse yields into AG-UI event dicts."""
    events = []
    async for part in response.body_iterator:
        events += [json.loads(line[len("data: ") :]) for line in part.splitlines() if line.startswith("data: ")]
    return events


class TestTheEdgeServesAgentsItDoesNotHost:
    """The edge enqueues a run for the process that hosts the agent, so what it lists and resolves is everything
    the registry knows, where the direct handler lists and resolves only its own agents."""

    @pytest.fixture
    def registry(self, descriptor_only_registry):
        return descriptor_only_registry(
            [
                AgentDescriptor(id="remote", name="remote", runner="openai", supports_streaming=True),
                AgentDescriptor(id="remote-batch", name="remote-batch", runner="crewai", supports_streaming=False),
                AgentDescriptor(id="remote-hidden", name="remote-hidden", runner="openai", supports_streaming=True, surfaces=["rest"]),
            ]
        )

    def test_discovery_lists_the_streaming_agents_another_process_hosts(self, registry):
        async def _authenticated(request: Request) -> None:
            request.state.principal = PRINCIPAL

        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        app = FastAPI()
        app.include_router(handler.get_router(), dependencies=[Depends(_authenticated)])

        with Runtime(InMemorySessionStore(), registry=registry):
            listing = TestClient(app).get("/agui/agents")

        assert listing.json() == {"agents": ["remote"]}

    @pytest.mark.asyncio
    async def test_a_non_streaming_agent_known_only_through_the_registry_is_400_naming_its_framework(self, registry):
        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")

        with Runtime(InMemorySessionStore(), registry=registry):
            with pytest.raises(HTTPException) as refused:
                await handler._resolve_run_inputs("remote-batch", _AuthenticatedRunRequest())

        assert refused.value.status_code == 400
        assert "crewai" in refused.value.detail

    @pytest.mark.asyncio
    async def test_an_agent_kept_off_agui_is_404_whichever_process_hosts_it(self, registry):
        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")

        with Runtime(InMemorySessionStore(), registry=registry):
            with pytest.raises(HTTPException) as refused:
                await handler._resolve_run_inputs("remote-hidden", _AuthenticatedRunRequest())

        assert refused.value.status_code == 404


class TestTheEdgeAnswersForTheCaller:
    """With an `authorization` block the edge decides for the caller before it enqueues (#603, plan iteration 20),
    for agents another process hosts: the registry says what exists, the access gate what this caller may have.
    `planner` is private and granted to u1; `status` is public and granted to nobody; `vault` is private."""

    GRANTS = [{"subjects": ["user:u1"], "agents": ["planner"], "level": "read"}]

    @pytest.fixture
    def registry(self, descriptor_only_registry):
        return descriptor_only_registry(
            [
                AgentDescriptor(id="planner", name="planner", runner="openai", supports_streaming=True),
                AgentDescriptor(id="status", name="status", runner="openai", supports_streaming=True, visibility="public"),
                AgentDescriptor(id="vault", name="vault", runner="openai", supports_streaming=True),
            ]
        )

    @staticmethod
    def _as(subject: str):
        request = _AuthenticatedRunRequest()
        request.state = SimpleNamespace(principal=Principal(subject=subject, provider="test", namespace="test"))
        return request

    def test_discovery_lists_what_the_caller_may_see_of_the_registry(self, registry, authorization):
        def _listing_for(subject: str) -> dict:
            async def _authenticated(request: Request) -> None:
                request.state.principal = Principal(subject=subject, provider="test", namespace="test")

            app = FastAPI()
            app.include_router(handler.get_router(), dependencies=[Depends(_authenticated)])
            return TestClient(app).get("/agui/agents").json()

        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        authorization(grants=self.GRANTS)

        with Runtime(InMemorySessionStore(), registry=registry):
            assert _listing_for("u1") == {"agents": ["planner", "status"]}
            assert _listing_for("u2") == {"agents": ["status"]}

    @pytest.mark.asyncio
    async def test_a_hidden_agent_is_the_unknown_agents_404_and_nothing_is_enqueued(self, registry, authorization):
        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        handler._producer = _RecordingProducer()
        authorization(grants=self.GRANTS)

        with Runtime(InMemorySessionStore(), registry=registry):
            with pytest.raises(HTTPException) as hidden:
                await handler._run("vault", self._as("u2"))
            with pytest.raises(HTTPException) as unknown:
                await handler._run("ghost", self._as("u2"))

        assert (hidden.value.status_code, hidden.value.detail) == (404, "Agent 'vault' not found")
        assert (unknown.value.status_code, unknown.value.detail) == (404, "Agent 'ghost' not found")
        assert handler._producer.requests == []

    @pytest.mark.asyncio
    async def test_a_run_refused_at_the_edge_keeps_no_credential(self, registry, credential_manager):
        # Nothing was enqueued, so no runner will release what the identity dependency kept (#603).
        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        handler._producer = _RecordingProducer()
        request = self._as("u1")
        request.state.principal = await credential_manager.retain(request.state.principal, "u1-token")

        with Runtime(InMemorySessionStore(), registry=registry):
            with pytest.raises(HTTPException):
                await handler._run("ghost", request)

        assert credential_manager.store._entries == {}

    @pytest.mark.asyncio
    async def test_an_agent_the_caller_sees_and_may_not_use_is_a_403_and_nothing_is_enqueued(self, registry, authorization):
        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        handler._producer = _RecordingProducer()
        authorization(grants=self.GRANTS)

        with Runtime(InMemorySessionStore(), registry=registry):
            with pytest.raises(HTTPException) as refused:
                await handler._run("status", self._as("u2"))

        assert (refused.value.status_code, refused.value.detail) == (403, "Principal 'u2' holds no level on agent 'status'")
        assert handler._producer.requests == []

    @pytest.mark.asyncio
    async def test_a_hidden_agent_that_cannot_stream_is_still_the_unknown_agents_404(self, descriptor_only_registry, authorization):
        # The 400 names the agent's framework: answered first, it would say the name exists. Decided here from
        # the registry's descriptor, where the direct handler decides from the agent it hosts.
        registry = descriptor_only_registry([AgentDescriptor(id="crew", name="crew", runner="crewai", supports_streaming=False)])
        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        handler._producer = _RecordingProducer()
        authorization(grants=[{"subjects": ["user:u1"], "agents": ["crew"], "level": "read"}])

        with Runtime(InMemorySessionStore(), registry=registry):
            with pytest.raises(HTTPException) as hidden:
                await handler._run("crew", self._as("u2"))
            with pytest.raises(HTTPException) as seen:
                await handler._run("crew", self._as("u1"))

        assert (hidden.value.status_code, hidden.value.detail) == (404, "Agent 'crew' not found")
        assert (seen.value.status_code, "crewai" in str(seen.value.detail)) == (400, True)
        assert handler._producer.requests == []

    @pytest.mark.asyncio
    async def test_a_caller_with_a_level_is_enqueued_as_itself(self, registry, authorization):
        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        handler._producer = _RecordingProducer()
        authorization(grants=self.GRANTS)

        with Runtime(InMemorySessionStore(), registry=registry):
            await handler._run("planner", self._as("u1"))

        [queued] = handler._producer.requests
        assert (queued.agent, queued.principal.subject) == ("planner", "u1")

    @pytest.mark.asyncio
    async def test_the_agent_is_decided_from_the_one_descriptor_read(self, authorization, descriptor_only_registry):
        reads = []

        class _Counting(descriptor_only_registry):
            def descriptor(self, id):
                reads.append(id)
                return super().descriptor(id)

        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        handler._producer = _RecordingProducer()
        authorization(grants=self.GRANTS)
        registry = _Counting([AgentDescriptor(id="planner", name="planner", runner="openai", supports_streaming=True)])

        with Runtime(InMemorySessionStore(), registry=registry):
            await handler._run("planner", self._as("u1"))

        assert reads == ["planner"]


class TestTheEdgeNeverBlocksTheEventLoop:
    """The edge holds the caller's SSE socket, so a blocking call there stalls every request.

    Both calls reach a network service with no async client: the broker send and, on a redis-like
    store, close_stream's round trips. The shared driver retries a dead connection three times with
    two-second gaps, so an outage is tens of seconds of a frozen uvicorn worker rather than one slow
    request. `pipeline/request_handler.py` offloads the identical send and says why.
    """

    @pytest.mark.asyncio
    async def test_the_enqueue_runs_off_the_event_loop(self, monkeypatch):
        handler = _edge_handler(monkeypatch)

        await handler._run("planner", _StubRequest())

        assert handler._producer.threads, "the producer was never called"
        assert handler._producer.threads[0] is not threading.current_thread(), "the broker send ran on the event loop"

    @pytest.mark.asyncio
    async def test_close_stream_runs_off_the_event_loop(self, monkeypatch):
        """Including on the disconnect path, which is the only reason close_stream exists."""
        threads = []

        class _Store(InMemoryResponseStore):
            def stream(self, request_id, chunk_timeout=None):
                yield {"done": True}

            def close_stream(self, request_id):
                threads.append(threading.current_thread())

        handler = _edge_handler(monkeypatch, store=_Store())
        response = await handler._run("planner", _StubRequest())
        async for _ in response.body_iterator:
            pass

        assert threads, "close_stream was never called"
        assert threads[0] is not threading.current_thread(), "close_stream ran on the event loop"

    @pytest.mark.asyncio
    async def test_the_agent_is_read_from_the_registry_once_and_off_the_event_loop(self, descriptor_only_registry):
        """The edge hosts no agent, so resolving one reads the shared registry's store on every run."""
        reads = []

        class _SharedRegistry(descriptor_only_registry):
            def descriptor(self, id):
                reads.append(threading.current_thread())
                return super().descriptor(id)

        handler = TestPreconditions._construct(InMemoryResponseStore(), "in_memory")
        registry = _SharedRegistry([AgentDescriptor(id="planner", name="Planner", runner="openai", supports_streaming=True)])

        with Runtime(InMemorySessionStore(), registry=registry):
            _, agent, _, _ = await handler._resolve_run_inputs("planner", _AuthenticatedRunRequest())

        assert agent.id == "planner"
        assert len(reads) == 1, "existence and exposure were checked with separate store reads"
        assert reads[0] is not threading.current_thread(), "the registry's store was read on the event loop"


class TestTheAttachmentsAreOffloadedBeforeTheEnqueue:
    """Bytes must not ride the queue: a broker caps a message far below `api.max_file_size`.

    The edge stores them and enqueues a reference; `MultimodalPreHook` resolves it in the runner.
    This is why `_validate_topology` refuses a process-local attachment store on a broker — the
    reference would reach a process that cannot look it up.
    """

    @pytest.mark.asyncio
    async def test_the_enqueued_body_carries_a_reference_and_no_bytes(self, monkeypatch):
        _use_attachment_store(monkeypatch, "in_memory")
        image = AgentRequestImage(
            prompt="what is this?", name="shot.png", image_data=base64.b64encode(b"not-really-a-png").decode(), mime_type="image/png"
        )

        handler = _edge_handler(monkeypatch, requests=[image])
        await handler._run("planner", _StubRequest())

        enqueued = handler._producer.requests[0].requests
        assert [type(request) for request in enqueued] == [AgentRequestAttachmentRef]
        assert enqueued[0].attachment_id
        assert "not-really-a-png" not in json.dumps(handler._producer.requests[0].model_dump(mode="json"))


class TestAPauseIsTheRunsTerminalOutcome:
    """#606's third terminal shape, carried over the queue (spec #710 §7).

    `AGUIMapper.to_agui` returns None for `RunPaused` on purpose: in this protocol a pause is the
    run's *outcome*, not an event during it. So an edge that only maps events drops it and ends the
    run as though the agent had answered — the approval-gated tool in `examples/api/agui` would
    finish silently with nothing for the client to resume. `_events_from_store` therefore mirrors
    the direct handler's `_events`.
    """

    PAUSED = RunPaused(
        run_id="p-1",
        agent="planner",
        interruptions=[PausedInterruption(id="i1", kind="tool_call", tool_name="refund", arguments='{"amount": 100}')],
    )

    @staticmethod
    def _store_yielding(*chunks):
        class _Store(InMemoryResponseStore):
            def stream(self, request_id, chunk_timeout=None):
                yield from chunks

        return _Store()

    @staticmethod
    def _chunk(event):
        return json.loads(StreamChunk(event=event).model_dump_json())

    @pytest.mark.asyncio
    async def test_the_terminal_event_carries_the_interrupt_outcome(self, monkeypatch):
        store = self._store_yielding(self._chunk(self.PAUSED), {"done": True})
        handler = _edge_handler(monkeypatch, store=store)

        finished = (await _drain_events(await handler._run("planner", _StubRequest())))[-1]

        assert finished["type"] == "RUN_FINISHED"
        assert finished["outcome"]["type"] == "interrupt"
        assert [interrupt["id"] for interrupt in finished["outcome"]["interrupts"]] == ["i1"]

    @pytest.mark.asyncio
    async def test_the_pause_is_not_also_emitted_mid_stream(self, monkeypatch):
        store = self._store_yielding(self._chunk(TextDelta(message_id="m1", content="hi")), self._chunk(self.PAUSED), {"done": True})
        handler = _edge_handler(monkeypatch, store=store)

        types = [event["type"] for event in await _drain_events(await handler._run("planner", _StubRequest()))]

        assert types == ["RUN_STARTED", "TEXT_MESSAGE_CONTENT", "RUN_FINISHED"]

    @pytest.mark.asyncio
    async def test_the_principal_rides_the_queued_request(self, monkeypatch):
        """The runner publishes it for the run, as the REST route's body does (#603)."""
        store = self._store_yielding(self._chunk(TextDelta(message_id="m1", content="hi")), {"done": True})
        handler = _edge_handler(monkeypatch, store=store)

        await _drain_events(await handler._run("planner", _StubRequest()))

        [request] = handler._producer.requests
        assert request.principal == PRINCIPAL

    @pytest.mark.asyncio
    async def test_the_queued_request_says_it_entered_by_agui(self, monkeypatch):
        """The edge resolved the agent as one on `agui`; the body carries that surface to the runner, which applies
        it, and never `rest`, when it selects the agent (#603, design refinement 13)."""
        handler = _edge_handler(monkeypatch)

        # The enqueue happens before the response begins: the stream is not read, since nothing answers it here.
        await handler._run("planner", _StubRequest())

        [request] = handler._producer.requests
        assert request.surface == "agui"

    @pytest.mark.asyncio
    async def test_the_queued_request_names_the_agent_by_its_id(self, monkeypatch):
        """The runner selects by id: the display name (`Planner`) would enqueue a run no runner can select."""
        handler = _edge_handler(monkeypatch)

        await handler._run("planner", _StubRequest())

        [request] = handler._producer.requests
        assert request.agent == "planner"

    @pytest.mark.asyncio
    async def test_a_run_that_did_not_pause_still_finishes_without_an_outcome(self, monkeypatch):
        store = self._store_yielding(self._chunk(TextDelta(message_id="m1", content="hi")), {"done": True})
        handler = _edge_handler(monkeypatch, store=store)

        finished = (await _drain_events(await handler._run("planner", _StubRequest())))[-1]

        assert finished["type"] == "RUN_FINISHED"
        assert finished.get("outcome") is None


class TestPreconditions:
    """Capability alone is not enough: the in-memory store streams chunks and is process-local."""

    @staticmethod
    def _construct(store, transport):
        class _Factory:
            @staticmethod
            def create(*a, **k):
                return store

        class _Transport:
            @staticmethod
            def resolve_type():
                return transport

        with (
            patch.multiple("agentkernel.integration.agui.queue_handler", ResponseStoreFactory=_Factory, QueueTransportFactory=_Transport),
            patch.object(IdentityProviderFactory, "get", classmethod(lambda cls: _Provider())),
        ):
            return AGUIPipelineRequestHandler()

    def test_a_default_agent_another_process_hosts_is_accepted(self, monkeypatch, descriptor_only_registry):
        """Unlike the direct handler, which serves only what it hosts: the edge enqueues the run for the runner."""
        monkeypatch.setattr(AKConfig.get().agui, "default_agent", "planner")
        registry = descriptor_only_registry([AgentDescriptor(id="planner", name="Planner", runner="openai", supports_streaming=True)])

        with Runtime(InMemorySessionStore(), registry=registry):
            handler = self._construct(InMemoryResponseStore(), "in_memory")

        assert isinstance(handler, AGUIPipelineRequestHandler)

    def test_a_store_that_cannot_stream_chunks_is_refused(self):
        store = DynamoDBResponseStore.__new__(DynamoDBResponseStore)
        with pytest.raises(AKConfigError, match="cannot stream"):
            self._construct(store, "sqs")

    def test_a_process_local_store_is_refused_on_a_broker(self):
        """The decisive case: capability is True, sharedness is False, and only the second catches it."""
        store = InMemoryResponseStore()
        assert store.supports_chunk_streaming() is True, "capability alone would have let this through"
        assert store.shared is False

        with pytest.raises(AKConfigError, match="process-local"):
            self._construct(store, "sqs")

    def test_the_same_store_is_accepted_on_the_single_process_transport(self):
        handler = self._construct(InMemoryResponseStore(), "in_memory")
        assert handler.requires_pipeline is True

    def test_an_in_memory_session_store_is_refused_on_a_broker(self, monkeypatch):
        class _Shared(InMemoryResponseStore):
            @property
            def shared(self):
                return True

        _use_session_type(monkeypatch, "in_memory")
        with pytest.raises(AKConfigError, match="single-process only"):
            self._construct(_Shared(), "sqs")

    def test_a_process_local_attachment_store_is_refused_on_a_broker(self, monkeypatch):
        """The edge offloads the bytes and the runner resolves the id, so both need the store.

        Nothing fails at startup without this check: the mismatch only surfaces as a per-request
        error, on the requests that carry an attachment.
        """

        class _Shared(InMemoryResponseStore):
            @property
            def shared(self):
                return True

        _use_session_type(monkeypatch, "redis")
        _use_attachment_store(monkeypatch, "in_memory")
        with pytest.raises(AKConfigError, match="keeps attachments in the process"):
            self._construct(_Shared(), "sqs")

    def test_a_shared_attachment_store_is_accepted_on_a_broker(self, monkeypatch):
        class _Shared(InMemoryResponseStore):
            @property
            def shared(self):
                return True

        _use_session_type(monkeypatch, "redis")
        _use_attachment_store(monkeypatch, "dynamodb")
        assert self._construct(_Shared(), "sqs") is not None

    def test_the_attachment_store_is_not_checked_when_multimodal_is_off(self, monkeypatch):
        """Attachments are refused outright before they reach a store, so the store is moot."""

        class _Shared(InMemoryResponseStore):
            @property
            def shared(self):
                return True

        _use_session_type(monkeypatch, "redis")
        _use_attachment_store(monkeypatch, "in_memory", enabled=False)
        assert self._construct(_Shared(), "sqs") is not None

    def test_a_dotted_path_session_store_is_left_alone(self, monkeypatch):
        """The accepted blind spot (#710 §6): the check proves the literal name, nothing more."""

        class _Shared(InMemoryResponseStore):
            @property
            def shared(self):
                return True

        _use_session_type(monkeypatch, "mycompany.stores.CustomSessionStore")
        assert self._construct(_Shared(), "sqs") is not None
