"""PipelineClient (#959): one chat request sent through the queue pipeline, and its reply waited for.

The cases A2A, MCP and the REST chat route share: the envelope, the checks made before anything is sent,
the wait budget and its loop, the reply as a ``QueuedReply``, and the seams a subclass injects through.
"""

import json
import subprocess
import sys

import pytest

import agentkernel.pipeline.client as pipeline_client
from agentkernel.core.config import AKConfig
from agentkernel.core.model import AgentDescriptor, BaseRunRequest
from agentkernel.core.runtime import Runtime
from agentkernel.core.session.in_memory import InMemorySessionStore
from agentkernel.pipeline.client import PipelineClient, QueuedReply, ReplyTimeoutError
from agentkernel.pipeline.envelope import ATTR_PROTOCOL, QueueName
from agentkernel.pipeline.request_handler import RequestHandler
from agentkernel.pipeline.response_store.factory import ResponseStoreFactory
from agentkernel.pipeline.response_store.in_memory import InMemoryResponseStore
from agentkernel.pipeline.transport.base import QueueTransportFactory
from agentkernel.pipeline.transport.in_memory import InMemoryTransport


@pytest.fixture(autouse=True)
def _reset_state():
    """The in-memory transport and store keep class-level state: an unacknowledged message holds its session's group."""
    InMemoryTransport.reset()
    InMemoryResponseStore.reset()
    yield
    InMemoryTransport.reset()
    InMemoryResponseStore.reset()
    AKConfig._reset()


def _configure(monkeypatch, mode=None):
    """Point AKConfig at real defaults (in_memory transport) with a fast response-wait budget."""
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    if mode:
        monkeypatch.setenv("AK_EXECUTION__MODE", mode)
    else:
        monkeypatch.delenv("AK_EXECUTION__MODE", raising=False)
    monkeypatch.setenv("AK_EXECUTION__RESPONSE_STORE__RETRY_COUNT", "100")
    monkeypatch.setenv("AK_EXECUTION__RESPONSE_STORE__DELAY", "0.05")
    AKConfig._reset()


class TestTheClientHasNoHTTP:
    """A2A and MCP create the client directly, so it stays off the route-handler class and FastAPI (#959)."""

    def test_importing_the_module_loads_no_fastapi(self):
        code = "import sys, agentkernel.pipeline.client; sys.exit('fastapi' in sys.modules)"
        assert subprocess.run([sys.executable, "-c", code]).returncode == 0

    def test_it_serves_no_routes(self):
        assert not hasattr(PipelineClient, "get_router")

    def test_the_rest_chat_surface_is_one(self, monkeypatch):
        """``RequestHandler`` extends the client, so REST waits by the same code A2A and MCP do."""
        _configure(monkeypatch)

        assert isinstance(RequestHandler(), PipelineClient)
        assert RequestHandler._await_response_record is PipelineClient._await_response_record

    def test_it_logs_as_the_pipeline_client(self, monkeypatch):
        _configure(monkeypatch)

        assert PipelineClient()._log.name == "ak.pipeline.client"
        assert RequestHandler()._log.name == "ak.pipeline.request_handler"


class TestResponseWaitSeam:
    """The wait budget and loop REST, A2A and MCP share (#780)."""

    def test_no_response_store_block_waits_sixty_reads_one_second_apart(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.delenv("AK_EXECUTION__RESPONSE_STORE__RETRY_COUNT", raising=False)
        monkeypatch.delenv("AK_EXECUTION__RESPONSE_STORE__DELAY", raising=False)
        AKConfig._reset()

        assert PipelineClient()._response_retry_config() == (60, 1.0)

    def test_a_response_store_block_supplies_the_budget(self, monkeypatch):
        _configure(monkeypatch)

        assert PipelineClient()._response_retry_config() == (100, 0.05)

    @pytest.mark.asyncio
    async def test_the_wait_uses_the_handlers_own_store_and_budget(self, monkeypatch, sleeps):
        _configure(monkeypatch)
        store = FakeStore()

        assert await _protocol_client(store, budget=(2, 0.3))._await_response_record("r1") is None
        assert store.reads == [("r1", True), ("r1", True)]
        assert sleeps == [0.3]


class FakeStore:
    """Answers ``get_record`` with None until read ``ready_after`` times, then with ``record``."""

    def __init__(self, record=None, ready_after: int = 0, events: list | None = None):
        self.record = record
        self.ready_after = ready_after
        self.reads: list[tuple[str, bool]] = []
        self.events = events if events is not None else []

    def get_record(self, request_id, get_and_delete=False):
        self.reads.append((request_id, get_and_delete))
        self.events.append("read")
        if self.record is not None and len(self.reads) > self.ready_after:
            return {"request_id": request_id, **self.record}
        return None


class _InjectedClient(PipelineClient):
    """A PipelineClient on a given transport, store and budget, through the override seams subclasses use."""

    def __init__(self, store, transport, budget):
        super().__init__()
        self._injected = (store, transport, budget)

    def get_response_store(self):
        return self._injected[0]

    def get_transport(self):
        return self._injected[1]

    def _response_retry_config(self):
        return self._injected[2]


@pytest.fixture
def sleeps(monkeypatch):
    """Record every sleep instead of sleeping."""
    recorded: list[float] = []

    async def _sleep(delay):
        recorded.append(delay)

    monkeypatch.setattr(pipeline_client.asyncio, "sleep", _sleep)
    return recorded


def _protocol_body(**overrides) -> BaseRunRequest:
    return BaseRunRequest(**{"prompt": "hi", "session_id": "s1", "agent": "triage", **overrides})


def _protocol_client(store, transport=None, budget=(3, 0.5)) -> PipelineClient:
    return _InjectedClient(store, transport or InMemoryTransport(), budget)


@pytest.fixture
def knows_triage(descriptor_only_registry):
    """A runtime of the test's own whose registry knows `triage`, the agent the protocol bodies name.

    `request` asks whether the agent is available before it enqueues (#603). Under the shared global runtime the
    answer would depend on what an earlier test module left registered there.
    """
    with Runtime(InMemorySessionStore(), registry=descriptor_only_registry([AgentDescriptor(id="triage", name="triage")])):
        yield


class TestProtocolRequest:
    """``PipelineClient.request`` (#780): the "enqueue, then wait for the whole reply" A2A and MCP share with REST."""

    @pytest.fixture(autouse=True)
    def _defaults(self, monkeypatch, knows_triage):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()

    @pytest.mark.asyncio
    async def test_the_message_is_the_rest_envelope_plus_the_protocol(self):
        transport = InMemoryTransport()
        store = FakeStore(record={"status_code": 200, "body": {"result": "ok"}})

        reply = await _protocol_client(store, transport).request(_protocol_body(), protocol="a2a")

        [message] = transport.create_consumer(QueueName.INPUT).fetch(1, 0.5)
        assert json.loads(message.body) == {"prompt": "hi", "session_id": "s1", "agent": "triage"}
        assert message.attributes == {"request_id": reply.request_id, ATTR_PROTOCOL: "a2a"}
        assert message.group_id == "s1"
        assert message.dedup_id == reply.request_id

    @pytest.mark.asyncio
    async def test_each_request_gets_a_fresh_request_id(self):
        store = FakeStore(record={"body": {"result": "ok"}})
        handler = _protocol_client(store)

        first = await handler.request(_protocol_body(), protocol="mcp")
        second = await handler.request(_protocol_body(), protocol="mcp")

        assert first.request_id != second.request_id
        assert [request_id for request_id, _ in store.reads] == [first.request_id, second.request_id]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides, protocol, message",
        [
            ({"session_id": None}, "a2a", "No session_id is provided in the request"),
            ({"session_id": ""}, "a2a", "No session_id is provided in the request"),
            ({"prompt": ""}, "a2a", "No prompt provided in the request"),
            ({}, "", "protocol is required"),
        ],
    )
    async def test_rejects_before_anything_is_sent(self, overrides, protocol, message):
        transport = InMemoryTransport()
        store = FakeStore(record={"body": {}})

        with pytest.raises(ValueError, match=message):
            await _protocol_client(store, transport).request(_protocol_body(**overrides), protocol=protocol)

        assert transport.create_consumer(QueueName.INPUT).fetch(1, 0.05) == []
        assert store.reads == []

    @pytest.mark.asyncio
    async def test_the_first_read_comes_before_any_sleep(self, sleeps):
        store = FakeStore(record={"body": {"result": "ok"}})

        await _protocol_client(store).request(_protocol_body(), protocol="a2a")

        assert len(store.reads) == 1
        assert sleeps == []

    @pytest.mark.asyncio
    async def test_reads_until_the_record_is_there(self, sleeps):
        store = FakeStore(record={"body": {"result": "ok"}}, ready_after=2)

        reply = await _protocol_client(store, budget=(5, 0.25)).request(_protocol_body(), protocol="a2a")

        assert reply.result == "ok"
        assert len(store.reads) == 3
        assert sleeps == [0.25, 0.25]

    @pytest.mark.asyncio
    async def test_a_spent_budget_is_retry_count_reads_and_one_sleep_fewer(self, monkeypatch):
        events: list = []
        store = FakeStore(events=events)

        async def _sleep(delay):
            events.append(("sleep", delay))

        monkeypatch.setattr(pipeline_client.asyncio, "sleep", _sleep)

        with pytest.raises(ReplyTimeoutError) as excinfo:
            await _protocol_client(store, budget=(3, 0.5)).request(_protocol_body(), protocol="mcp")

        assert events == ["read", ("sleep", 0.5), "read", ("sleep", 0.5), "read"]
        assert excinfo.value.request_id == store.reads[0][0]
        assert (excinfo.value.retry_count, excinfo.value.delay) == (3, 0.5)
        assert isinstance(excinfo.value, TimeoutError)

    @pytest.mark.asyncio
    async def test_every_read_deletes_the_record_it_returns(self, sleeps):
        store = FakeStore(record={"body": {}}, ready_after=1)

        await _protocol_client(store).request(_protocol_body(), protocol="a2a")

        assert all(get_and_delete is True for _, get_and_delete in store.reads)

    @pytest.mark.asyncio
    async def test_an_error_status_is_returned_not_raised(self):
        store = FakeStore(record={"status_code": 500, "body": {"error": "agent exploded"}})

        reply = await _protocol_client(store).request(_protocol_body(), protocol="a2a")

        assert reply.is_error
        assert reply.error == "agent exploded"

    @pytest.mark.asyncio
    async def test_transport_and_store_errors_reach_the_caller_unchanged(self):
        class BrokenStore:
            def get_record(self, request_id, get_and_delete=False):
                raise ConnectionError("store down")

        with pytest.raises(ConnectionError, match="store down"):
            await _protocol_client(BrokenStore()).request(_protocol_body(), protocol="a2a")

    @pytest.mark.asyncio
    async def test_execution_mode_never_skips_the_wait(self, monkeypatch):
        """REST_ASYNC answers the REST route with a request id; a protocol caller still gets the reply."""
        _configure(monkeypatch, mode="rest_async")
        store = FakeStore(record={"body": {"result": "ok"}})

        reply = await _protocol_client(store).request(_protocol_body(), protocol="a2a")

        assert reply.result == "ok"

    @pytest.mark.asyncio
    async def test_the_default_budget_is_read_from_config(self, monkeypatch, sleeps):
        monkeypatch.setenv("AK_EXECUTION__RESPONSE_STORE__RETRY_COUNT", "2")
        monkeypatch.setenv("AK_EXECUTION__RESPONSE_STORE__DELAY", "0.125")
        AKConfig._reset()
        store = FakeStore()
        transport = InMemoryTransport()

        class _StoreOnly(PipelineClient):
            def get_response_store(self):
                return store

            def get_transport(self):
                return transport

        with pytest.raises(ReplyTimeoutError):
            await _StoreOnly().request(_protocol_body(), protocol="a2a")

        assert len(store.reads) == 2
        assert sleeps == [0.125]

    @pytest.mark.asyncio
    async def test_the_factories_build_the_transport_and_store_once(self, monkeypatch):
        transport = InMemoryTransport()
        store = FakeStore(record={"body": {"result": "ok"}})
        built = []

        def _build(made):
            def _create(*args, **kwargs):
                built.append(made)
                return made

            return _create

        monkeypatch.setattr(QueueTransportFactory, "create", _build(transport))
        monkeypatch.setattr(ResponseStoreFactory, "create", _build(store))
        handler = PipelineClient()

        await handler.request(_protocol_body(session_id="s1"), protocol="a2a")
        await handler.request(_protocol_body(session_id="s2"), protocol="a2a")

        # Built once on first use, then reused.
        assert built == [transport, store]
        assert len(transport.create_consumer(QueueName.INPUT).fetch(10, 0.5)) == 2
        assert len(store.reads) == 2


class TestQueuedReply:
    def test_a_missing_status_counts_as_200(self):
        assert QueuedReply.from_record({"request_id": "r1", "body": {}}).status_code == 200
        assert QueuedReply.from_record({"request_id": "r1", "status_code": None, "body": {}}).status_code == 200

    @pytest.mark.parametrize("status_code, is_error", [(200, False), (202, False), (399, False), (400, True), (500, True)])
    def test_is_error_from_400(self, status_code, is_error):
        assert QueuedReply(request_id="r1", status_code=status_code).is_error is is_error

    def test_a_dict_body_exposes_its_fields(self):
        reply = QueuedReply.from_record(
            {"request_id": "r1", "status_code": "200", "body": {"result": {"a": 1}, "media_type": "application/json", "error": "e"}}
        )

        assert reply.request_id == "r1"
        assert reply.status_code == 200
        assert (reply.result, reply.media_type, reply.error) == ({"a": 1}, "application/json", "e")

    @pytest.mark.parametrize("body", [None, "text", ["a"]])
    def test_a_non_dict_body_exposes_nothing(self, body):
        reply = QueuedReply(request_id="r1", body=body)

        assert (reply.result, reply.media_type, reply.error) == (None, None, None)
        assert reply.body == body
