import json

import pytest

from agentkernel.core.config import _ExecutionConfig
from agentkernel.core.logger import TRACE, TraceStage
from agentkernel.core.model import ExecutionMode
from agentkernel.core.util.factory import AKConfigError
from agentkernel.integration.adapter.base import OutboundAdapter
from agentkernel.pipeline.envelope import ATTR_INTEGRATION, QueueMessage
from agentkernel.pipeline.response_handler import ResponseHandler
from agentkernel.pipeline.response_store.in_memory import InMemoryResponseStore
from agentkernel.pipeline.transport.in_memory import InMemoryTransport
from agentkernel.pipeline.ws.base import WebSocketHandlerABC


@pytest.fixture(autouse=True)
def _reset_state():
    InMemoryTransport.reset()
    InMemoryResponseStore.reset()
    yield
    InMemoryTransport.reset()
    InMemoryResponseStore.reset()


def _use_mode(monkeypatch, mode, output_max_receive_count=3):
    class _Cfg:
        execution = _ExecutionConfig(mode=mode)

    _Cfg.execution.queues.output.max_receive_count = output_max_receive_count
    monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))


class _FakeWSHandler:
    """Records broadcast calls the way PodPushWebSocketHandler would receive them."""

    def __init__(self):
        self.broadcasts = []

    def broadcast(self, endpoint_url=None, message=None, user_id=None, connection_ids=None, message_type=None):
        self.broadcasts.append({"endpoint_url": endpoint_url, "message": message, "user_id": user_id, "message_type": message_type})


def _handler():
    store = InMemoryResponseStore()
    return ResponseHandler(transport=InMemoryTransport(), response_store=store), store


def _ws_handler():
    store = InMemoryResponseStore()
    ws = _FakeWSHandler()
    return ResponseHandler(transport=InMemoryTransport(), response_store=store, ws_handler=ws), store, ws


class _FakeOutboundAdapter(OutboundAdapter):
    """Records what the Response Handler asked it to send."""

    name = "byo_pkg.FakeOutboundAdapter"

    def __init__(self):
        self.delivered = []
        self.errors = []
        self.fail_with = None

    async def deliver(self, reply, reply_context):
        if self.fail_with:
            raise self.fail_with
        self.delivered.append((str(reply), dict(reply_context)))

    async def deliver_error(self, message, reply_context):
        self.errors.append((message, dict(reply_context)))


def _output_msg(body, attributes=None, group_id="s1"):
    return QueueMessage(
        body=json.dumps(body),
        attributes=attributes if attributes is not None else {"request_id": "r1", "status_code": "200"},
        group_id=group_id,
        message_id="m1",
    )


class TestRestDelivery:
    def test_stores_record_with_status_code(self, monkeypatch):
        _use_mode(monkeypatch, None)
        handler, store = _handler()
        handler.process(_output_msg({"error": "bad", "session_id": "s1"}, attributes={"request_id": "r1", "status_code": "400"}))

        record = store.get_record("r1")
        assert record["status_code"] == 400
        assert record["body"] == {"error": "bad", "session_id": "s1"}
        assert record["session_id"] == "s1"

    def test_status_code_defaults_to_200(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.REST)
        handler, store = _handler()
        handler.process(_output_msg({"result": "ok", "session_id": "s1"}, attributes={"request_id": "r1"}))
        assert store.get_record("r1")["status_code"] == 200

    def test_missing_request_id_raises(self, monkeypatch):
        _use_mode(monkeypatch, None)
        handler, _ = _handler()
        with pytest.raises(ValueError, match="request_id"):
            handler.process(_output_msg({"result": "ok"}, attributes={}))

    def test_permanent_failure_stores_error_record(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.REST)
        handler, store = _handler()
        handler.on_permanent_failure(_output_msg({"result": "never"}, attributes={"request_id": "r1"}))

        record = store.get_record("r1")
        assert record["status_code"] == 500
        assert record["body"]["error"] == "Failed to process message after 3 retries"
        assert record["body"]["session_id"] == "s1"


class TestSSEDelivery:
    """rest_streaming: every chunk goes to the chunk store for the SSE generator."""

    @pytest.mark.parametrize("attributes", [{"request_id": "r1"}, {"request_id": "r1", "user_id": "u1"}])
    def test_chunks_reach_the_store_stream_with_or_without_user_id(self, monkeypatch, attributes):
        _use_mode(monkeypatch, ExecutionMode.REST_STREAMING)
        handler, store, ws = _ws_handler()
        handler.process(_output_msg({"delta": "he", "session_id": "s1"}, attributes=attributes))
        handler.process(_output_msg({"done": True, "session_id": "s1"}, attributes=attributes))

        chunks = list(store.stream("r1", chunk_timeout=0.5))
        assert chunks == [{"delta": "he", "session_id": "s1"}, {"done": True, "session_id": "s1"}]
        assert ws.broadcasts == []

    @pytest.mark.parametrize("attributes", [{"request_id": "r1"}, {"request_id": "r1", "user_id": "u1"}])
    def test_permanent_failure_emits_error_chunk(self, monkeypatch, attributes):
        _use_mode(monkeypatch, ExecutionMode.REST_STREAMING)
        handler, store, ws = _ws_handler()
        handler.on_permanent_failure(_output_msg({"delta": "x"}, attributes=attributes))

        [chunk] = list(store.stream("r1", chunk_timeout=0.5))
        assert chunk["done"] is True
        assert "after 3 retries" in chunk["error"]
        assert chunk["session_id"] == "s1"
        assert ws.broadcasts == []


class TestWebSocketDeltaDelivery:
    """websocket_streaming: every chunk is pushed as STREAM_CHUNK, never routed into the chunk store."""

    def test_chunks_broadcast_over_websocket(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET_STREAMING)
        handler, store, ws = _ws_handler()
        handler.process(_output_msg({"delta": "x", "session_id": "s1"}, attributes={"request_id": "r1", "user_id": "u1"}))

        [call] = ws.broadcasts
        assert call["user_id"] == "u1"
        assert call["message"] == {"delta": "x", "session_id": "s1"}
        assert call["message_type"] == WebSocketHandlerABC.MessageType.STREAM_CHUNK
        with pytest.raises(TimeoutError):  # nothing was routed into the SSE chunk store
            next(store.stream("r1", chunk_timeout=0.1))

    def test_only_the_last_chunk_is_traced(self, monkeypatch, caplog):
        """#911 L2: one trace line per stage per request, however many chunks it has."""
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET_STREAMING)
        handler, _, ws = _ws_handler()
        attributes = {"request_id": "r1", "user_id": "u1"}
        sent_at = []  # the trace stages already written when each chunk is sent
        send = ws.broadcast
        ws.broadcast = lambda **kwargs: sent_at.append([r.args[0] for r in caplog.records if r.levelno == TRACE]) or send(**kwargs)
        with caplog.at_level(TRACE, logger="ak"):
            handler.process(_output_msg({"delta": "x", "done": False, "session_id": "s1"}, attributes=attributes))
            handler.process(_output_msg({"done": True, "session_id": "s1"}, attributes=attributes))

        assert len(ws.broadcasts) == 2
        assert [record.args for record in caplog.records if record.levelno == TRACE] == [
            (TraceStage.OUTPUT_RECEIVED, "r1"),
            (TraceStage.RESPONSE_DELIVERED, "r1"),
        ]
        assert sent_at[-1] == [TraceStage.OUTPUT_RECEIVED, TraceStage.RESPONSE_DELIVERED]  # written before the WebSocket send

    def test_a_chunk_without_user_id_raises_for_retry_instead_of_reaching_the_store(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET_STREAMING)
        handler, store, ws = _ws_handler()
        with pytest.raises(ValueError, match="user_id"):
            handler.process(_output_msg({"delta": "x", "session_id": "s1"}, attributes={"request_id": "r1"}))

        assert ws.broadcasts == []
        with pytest.raises(TimeoutError):
            next(store.stream("r1", chunk_timeout=0.1))

    def test_permanent_failure_broadcasts_the_error_chunk(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET_STREAMING)
        handler, _, ws = _ws_handler()
        handler.on_permanent_failure(_output_msg({"delta": "x"}, attributes={"request_id": "r1", "user_id": "u1"}))

        [call] = ws.broadcasts
        assert call["message_type"] == WebSocketHandlerABC.MessageType.STREAM_CHUNK
        assert call["message"]["done"] is True
        assert "after 3 retries" in call["message"]["error"]
        assert call["message"]["session_id"] == "s1"

    def test_permanent_failure_without_user_id_never_raises_or_stores(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET_STREAMING)
        handler, store, ws = _ws_handler()
        handler.on_permanent_failure(_output_msg({"delta": "x"}, attributes={"request_id": "r1"}))

        assert ws.broadcasts == []
        with pytest.raises(TimeoutError):
            next(store.stream("r1", chunk_timeout=0.1))


class TestAsyncDelivery:
    def test_response_broadcast_as_chat_response(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET)
        handler, _, ws = _ws_handler()
        handler.process(_output_msg({"result": "ok", "session_id": "s1"}, attributes={"request_id": "r1", "user_id": "u1"}))

        [call] = ws.broadcasts
        assert call["user_id"] == "u1"
        assert call["message"] == {"result": "ok", "session_id": "s1"}
        assert call["message_type"] == WebSocketHandlerABC.MessageType.CHAT_RESPONSE

    def test_missing_user_id_raises_for_retry(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET)
        handler, _, _ = _ws_handler()
        with pytest.raises(ValueError, match="user_id"):
            handler.process(_output_msg({"result": "ok"}, attributes={"request_id": "r1"}))

    def test_permanent_failure_broadcasts_system_response(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET)
        handler, _, ws = _ws_handler()
        handler.on_permanent_failure(_output_msg({"result": "never"}, attributes={"request_id": "r1", "user_id": "u1"}))

        [call] = ws.broadcasts
        assert call["message_type"] == WebSocketHandlerABC.MessageType.SYSTEM_RESPONSE
        assert call["message"]["error"] == "Failed to process message after 3 retries"
        assert call["message"]["request_id"] == "r1"
        assert call["message"]["session_id"] == "s1"

    def test_permanent_failure_without_attributes_never_raises(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET)
        handler, _, ws = _ws_handler()
        handler.on_permanent_failure(_output_msg({"result": "never"}, attributes={"request_id": "r1"}))
        assert ws.broadcasts == []

    @pytest.mark.parametrize("deliver", ["process", "on_permanent_failure"])
    def test_the_messages_endpoint_url_is_passed_to_the_ws_handler(self, monkeypatch, deliver):
        """ECS's API Gateway handler posts to the return address the message carries (#870)."""
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET)
        handler, _, ws = _ws_handler()
        attributes = {"request_id": "r1", "user_id": "u1", "endpoint_url": "https://gw.example/prod"}
        getattr(handler, deliver)(_output_msg({"result": "ok"}, attributes=attributes))

        [call] = ws.broadcasts
        assert call["endpoint_url"] == "https://gw.example/prod"

    def test_no_endpoint_url_passes_none(self, monkeypatch):
        """Pod push ignores the value, so a message without one still broadcasts."""
        _use_mode(monkeypatch, ExecutionMode.WEBSOCKET)
        handler, _, ws = _ws_handler()
        handler.process(_output_msg({"result": "ok"}, attributes={"request_id": "r1", "user_id": "u1"}))

        [call] = ws.broadcasts
        assert call["endpoint_url"] is None


class TestIntegrationDispatch:
    """Messaging-integration replies are routed to their adapter (spec #524 §6)."""

    NAME = "byo_pkg.FakeOutboundAdapter"

    @pytest.fixture(autouse=True)
    def _adapter(self, monkeypatch):
        from agentkernel.integration.adapter.factory import IntegrationAdapterFactory

        adapter = _FakeOutboundAdapter()
        IntegrationAdapterFactory.reset()
        IntegrationAdapterFactory._cache[self.NAME] = adapter
        yield adapter
        IntegrationAdapterFactory.reset()

    def _message(self, body, status_code="200"):
        return _output_msg(
            body,
            attributes={
                "request_id": "r1",
                "status_code": status_code,
                ATTR_INTEGRATION: self.NAME,
                "reply_channel": "C9",
                "reply_thread_ts": "111.222",
            },
        )

    @pytest.mark.parametrize(
        "mode",
        [None, ExecutionMode.REST, ExecutionMode.REST_STREAMING, ExecutionMode.WEBSOCKET, ExecutionMode.WEBSOCKET_STREAMING],
    )
    def test_the_integration_branch_precedes_the_mode_branch(self, monkeypatch, _adapter, mode):
        # A platform reply goes to the platform whatever the app's execution mode is; without
        # this ordering a websocket-mode app would try to push a Slack reply over a WebSocket.
        _use_mode(monkeypatch, mode)
        handler, _ = _handler()
        handler.process(self._message({"result": "agent says hi", "session_id": "s1"}))
        assert _adapter.delivered == [("agent says hi", {"channel": "C9", "thread_ts": "111.222"})]

    def test_nothing_is_written_to_the_response_store(self, monkeypatch, _adapter):
        _use_mode(monkeypatch, ExecutionMode.REST)
        handler, store = _handler()
        handler.process(self._message({"result": "hi", "session_id": "s1"}))
        assert store.get_record("r1") is None

    def test_a_failed_run_delivers_an_error_not_the_raw_exception(self, monkeypatch, _adapter, caplog):
        _use_mode(monkeypatch, ExecutionMode.REST)
        handler, _ = _handler()
        with caplog.at_level("ERROR"):
            handler.process(self._message({"error": "KeyError: 'openai_api_key'", "session_id": "s1"}, status_code="500"))
        assert _adapter.delivered == []
        [(message, context)] = _adapter.errors
        assert message == _FakeOutboundAdapter.ERROR_MESSAGE
        assert context == {"channel": "C9", "thread_ts": "111.222"}
        assert "openai_api_key" in caplog.text, "the raw error belongs in the log, not in the reply"

    def test_a_delivery_failure_propagates_for_retry(self, monkeypatch, _adapter):
        _use_mode(monkeypatch, ExecutionMode.REST)
        _adapter.fail_with = RuntimeError("slack unreachable")
        handler, _ = _handler()
        # Raising is what buys the ConsumerLoop's retries and, eventually, on_permanent_failure.
        with pytest.raises(RuntimeError):
            handler.process(self._message({"result": "hi", "session_id": "s1"}))

    def test_an_unresolvable_adapter_does_not_silently_drop_the_reply(self, monkeypatch):
        _use_mode(monkeypatch, ExecutionMode.REST)
        handler, _ = _handler()
        message = _output_msg({"result": "hi"}, attributes={"request_id": "r1", ATTR_INTEGRATION: "carrier-pigeon"})
        with pytest.raises(AKConfigError):
            handler.process(message)

    def test_permanent_failure_tells_the_user_instead_of_going_silent(self, monkeypatch, _adapter):
        _use_mode(monkeypatch, ExecutionMode.REST)
        handler, _ = _handler()
        handler.on_permanent_failure(self._message({"result": "hi", "session_id": "s1"}))
        assert _adapter.errors == [(_FakeOutboundAdapter.ERROR_MESSAGE, {"channel": "C9", "thread_ts": "111.222"})]

    def test_a_message_without_the_attribute_takes_the_old_path(self, monkeypatch, _adapter):
        _use_mode(monkeypatch, ExecutionMode.REST)
        handler, store = _handler()
        handler.process(_output_msg({"result": "hi", "session_id": "s1"}))
        assert _adapter.delivered == []
        assert store.get_record("r1")["body"] == {"result": "hi", "session_id": "s1"}


class TestRealtimeTrailingOutput:
    """Chunks still on their way to an edge that has just ended are acked and dropped, not retried."""

    @staticmethod
    def _message(session_id="s1"):
        from agentkernel.core.model import StreamChunk
        from agentkernel.pipeline.envelope import ATTR_REALTIME

        body = json.dumps(StreamChunk(done=True).model_dump(exclude_none=True))
        attributes = {"request_id": "r1", ATTR_INTEGRATION: "livekit", ATTR_REALTIME: "true", "reply_session_id": session_id}
        return QueueMessage(body=body, attributes=attributes, group_id=session_id, dedup_id="d1")

    class _Edge:
        ERROR_MESSAGE = "sorry"

        def __init__(self):
            self.chunks = []
            self.errors = []

        async def deliver_chunk(self, chunk, reply_context):
            self.chunks.append(chunk)

        async def deliver_error(self, message, reply_context):
            self.errors.append(message)

    def _handler(self):
        handler = ResponseHandler(transport=InMemoryTransport())
        handler._integration_delivery = None  # the webhook path must not be reached
        return handler

    def test_a_chunk_for_an_edge_that_never_existed_still_raises_for_retry(self):
        from agentkernel.integration.adapter.registry import StatefulEdgeRegistry

        StatefulEdgeRegistry.reset()

        with pytest.raises(ValueError, match="No active realtime edge"):
            self._handler().process(self._message())

    def test_a_live_edge_still_receives_its_chunks(self, monkeypatch):
        from agentkernel.integration.adapter.registry import StatefulEdgeRegistry

        edge = self._Edge()
        monkeypatch.setattr(StatefulEdgeRegistry, "get", classmethod(lambda cls, session_id: edge))

        self._handler().process(self._message())

        assert len(edge.chunks) == 1
