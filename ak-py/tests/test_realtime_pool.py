import asyncio
import json
import threading
import time
import types
from concurrent.futures import CancelledError

import pytest

from agentkernel import Agent, Runner, Session
from agentkernel.core.config import _ExecutionConfig, _GuardrailConfig, _InputQueueConfig, _OutputQueueConfig, _QueuesConfig, _RealtimeConfig
from agentkernel.core.event import TextDelta
from agentkernel.core.model import AgentReplyText, AgentRequestText, AgentRequestVoice, BaseRunRequest, ExecutionMode, Principal, StreamChunk
from agentkernel.core.runtime import Runtime
from agentkernel.core.session.in_memory import InMemorySessionStore
from agentkernel.core.tool import ToolContext
from agentkernel.pipeline.envelope import ATTR_INTEGRATION, ATTR_REALTIME, ATTR_REALTIME_END, QueueName
from agentkernel.pipeline.thread_runner import ThreadRunner
from agentkernel.pipeline.transport.base import QueueTransportFactory
from agentkernel.pipeline.transport.in_memory import InMemoryTransport
from agentkernel.realtime.base import RealtimeRunner
from agentkernel.realtime.connection import RealtimeConnection
from agentkernel.realtime.pool import RealtimeConnectionPool


@pytest.fixture(autouse=True)
def _reset_pipeline_state(monkeypatch):
    async def send_inline(send, *args):
        return send(*args)

    monkeypatch.setattr("agentkernel.realtime.connection.asyncio.to_thread", send_inline)
    InMemoryTransport.reset()
    ThreadRunner.shutdown_event.clear()
    yield
    InMemoryTransport.reset()
    RealtimeConnectionPool.reset()
    ThreadRunner.shutdown_event.clear()


class _Runner(Runner):
    def __init__(self):
        super().__init__("test-runner")

    async def run(self, agent, session, requests):
        return AgentReplyText(response="ok")

    async def stream(self, agent, session, requests):
        raise NotImplementedError()
        yield


class _Adapter(RealtimeRunner):
    """Records every call the pool makes; emits nothing on its own."""

    def __init__(self):
        super().__init__("fake")
        self.connected = 0
        self.audio: list[str] = []
        self.texts: list[str] = []
        self.callback = None

    async def connect(self, session, agent, callback):
        self.connected += 1
        self.callback = callback

    async def append_audio(self, base64_audio):
        self.audio.append(base64_audio)

    async def send_text(self, text):
        self.texts.append(text)

    async def disconnect(self):
        pass


class _Agent(Agent):
    def __init__(self, name="general", realtime_runner_cls=_Adapter):
        super().__init__(name, _Runner(), realtime_runner_cls=realtime_runner_cls)

    def get_description(self):
        return "fake"

    def attach_tool(self, tool):
        pass

    def override_system_prompt(self, prompt):
        pass


def _connection(session_id="s1", agent=None, loop=None):
    return RealtimeConnection(
        session_id,
        agent or _Agent(),
        Runtime(InMemorySessionStore()),
        Session(session_id),
        loop or asyncio.new_event_loop(),
        transport=QueueTransportFactory.create(),
        playback_lead_ms=_RealtimeConfig().playback_lead_ms,
    )


def _drain_output(transport):
    """Every output message, in order. The in-memory queue delivers one message per group until it
    is acked, so this drains with acks."""
    consumer = transport.create_consumer(QueueName.OUTPUT)
    drained = []
    while True:
        messages = consumer.fetch(10, 0.2)
        if not messages:
            return drained
        for message in messages:
            drained.append(message)
            consumer.ack(message)


def _kinds(messages):
    return ["done" if json.loads(m.body).get("done") else json.loads(m.body)["event"]["type"] for m in messages]


class TestRealtimeConnection:
    def test_requires_realtime_runner_cls(self):
        with pytest.raises(ValueError, match="no realtime_runner_cls"):
            _connection(agent=_Agent(realtime_runner_cls=None))

    def test_reads_configured_playback_lead(self, monkeypatch):
        """The pacing lead is config-driven so a higher-latency broker can buffer more audio
        (execution.realtime.playback_lead_ms), instead of the old hard-coded 50 ms."""

        class _Cfg:
            class execution:
                class realtime:
                    playback_lead_ms = 250

        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        # The pool reads the config once and hands the value to each connection it builds.
        pool = RealtimeConnectionPool()
        pool._loop = asyncio.new_event_loop()
        try:
            assert pool._new_connection("s1", _Agent(), Runtime(InMemorySessionStore()), Session("s1"))._playback_lead_ms == 250
        finally:
            pool._loop.close()

    @pytest.mark.asyncio
    async def test_emit_stamps_realtime_and_integration(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        conn = _connection(loop=asyncio.get_running_loop())
        conn.update_delivery_context(request_id="r1", user_id="u1", integration="livekit", reply_context={"session_id": "s1"})
        await conn._emit(StreamChunk(event=TextDelta(message_id="m1", content="QUFB"), delta="QUFB"))

        [message] = transport.create_consumer(QueueName.OUTPUT).fetch(10, 0.5)
        assert message.attributes[ATTR_REALTIME] == "true"
        assert message.attributes[ATTR_INTEGRATION] == "livekit"
        assert message.attributes["request_id"] == "r1"
        assert message.attributes["user_id"] == "u1"
        assert message.attributes["reply_session_id"] == "s1"
        assert message.group_id == "s1"
        body = json.loads(message.body)
        assert body["event"]["type"] == "text_delta"
        assert body["event"]["content"] == "QUFB"
        assert body["delta"] == "QUFB"

    @pytest.mark.asyncio
    async def test_legacy_tool_call_fails_clearly(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))
        conn = _connection(loop=asyncio.get_running_loop())
        await conn.handle_framework_event("tool_call", {"call_id": "c1", "name": "weather", "arguments": "{}"})
        assert conn.closed
        assert "tool_call" in json.loads(_drain_output(transport)[-1].body)["error"]
        await conn.close()


class _ContextAdapter(_Adapter):
    """Starts a task while connecting, as a native session does, and records what the task can see."""

    seen: dict = {}

    async def connect(self, session, agent, callback):
        await super().connect(session, agent, callback)

        async def tool():
            _ContextAdapter.seen = {"tool_context": ToolContext.get(), "session": Session.current(), "agent": Agent.current()}

        await asyncio.create_task(tool())


class TestRealtimeToolContext:
    """The framework runs the tools, so the pool sets the tools' context for the native session once (#810)."""

    @pytest.mark.asyncio
    async def test_a_task_the_adapter_starts_sees_tool_context_session_and_agent(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        _ContextAdapter.seen = {}
        agent = _Agent(realtime_runner_cls=_ContextAdapter)
        conn = RealtimeConnection(
            "s1",
            agent,
            Runtime(InMemorySessionStore()),
            Session("s1"),
            asyncio.get_running_loop(),
            transport=QueueTransportFactory.create(),
            playback_lead_ms=_RealtimeConfig().playback_lead_ms,
        )

        await conn.connect()

        seen = _ContextAdapter.seen
        assert seen["tool_context"].session is conn.session
        assert seen["tool_context"].agent is agent
        assert seen["session"] is conn.session
        assert seen["agent"] is agent
        await conn.close()

    @pytest.mark.asyncio
    async def test_the_context_is_not_left_set_on_the_connecting_task(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = RealtimeConnection(
            "s1",
            _Agent(realtime_runner_cls=_ContextAdapter),
            Runtime(InMemorySessionStore()),
            Session("s1"),
            asyncio.get_running_loop(),
            transport=QueueTransportFactory.create(),
            playback_lead_ms=_RealtimeConfig().playback_lead_ms,
        )

        await conn.connect()

        assert Session.current() is None
        assert Agent.current() is None
        with pytest.raises(RuntimeError):
            ToolContext.get()
        await conn.close()

    @pytest.mark.asyncio
    async def test_a_failed_connect_leaves_no_context_behind(self, monkeypatch):
        class _Failing(_Adapter):
            async def connect(self, session, agent, callback):
                raise RuntimeError("no connection")

        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = RealtimeConnection(
            "s1",
            _Agent(realtime_runner_cls=_Failing),
            Runtime(InMemorySessionStore()),
            Session("s1"),
            asyncio.get_running_loop(),
            transport=QueueTransportFactory.create(),
            playback_lead_ms=_RealtimeConfig().playback_lead_ms,
        )

        with pytest.raises(RuntimeError, match="no connection"):
            await conn.connect()

        assert Session.current() is None
        assert Agent.current() is None


class TestRealtimeCloseDuringConnect:
    """A session ended while its native session is still opening must not leave it open or pacing."""

    @pytest.mark.asyncio
    async def test_a_connection_closed_before_start_does_not_open(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(loop=asyncio.get_running_loop())
        conn.mark_closed()

        await conn.connect()

        assert conn.runner.connected == 0
        assert conn._pacing_task is None

    @pytest.mark.asyncio
    async def test_a_close_during_connect_disconnects_and_starts_no_pacing(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))

        class _Slow(_Adapter):
            def __init__(self):
                super().__init__()
                self.entered = asyncio.Event()
                self.release = asyncio.Event()
                self.disconnects = 0

            async def connect(self, session, agent, callback):
                self.entered.set()
                await self.release.wait()
                await super().connect(session, agent, callback)

            async def disconnect(self):
                self.disconnects += 1

        conn = _connection(agent=_Agent(realtime_runner_cls=_Slow), loop=asyncio.get_running_loop())
        connecting = asyncio.create_task(conn.connect())
        await conn.runner.entered.wait()

        await conn.close()
        with pytest.raises(asyncio.CancelledError):
            await connecting

        assert conn.closed
        assert conn._pacing_task is None
        assert conn.runner.connected == 0
        assert conn.runner.disconnects == 1

    @pytest.mark.asyncio
    async def test_startup_completing_after_end_disconnects_only_once(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))

        class _Slow(_Adapter):
            def __init__(self):
                super().__init__()
                self.entered = asyncio.Event()
                self.release = asyncio.Event()
                self.disconnects = 0

            async def connect(self, session, agent, callback):
                self.entered.set()
                await self.release.wait()

            async def disconnect(self):
                self.disconnects += 1

        conn = _connection(agent=_Agent(realtime_runner_cls=_Slow), loop=asyncio.get_running_loop())
        connecting = asyncio.create_task(conn.connect())
        await conn.runner.entered.wait()
        conn.mark_closed()
        conn.runner.release.set()
        await connecting
        await conn.close()

        assert conn.runner.disconnects == 1
        assert conn._pacing_task is None

    @pytest.mark.parametrize("finish_after_cancel", [True, False])
    def test_end_waits_for_cancelled_startup_before_disconnect(self, monkeypatch, finish_after_cancel):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        entered = threading.Event()
        cancelled = threading.Event()
        disconnected = threading.Event()
        release = asyncio.Event()
        outcome = {}

        class _Slow(_Adapter):
            async def connect(self, session, agent, callback):
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    await release.wait()
                    if not finish_after_cancel:
                        raise
                    await super().connect(session, agent, callback)

            async def disconnect(self):
                disconnected.set()

        pool = RealtimeConnectionPool.initialize()
        pool_thread = threading.Thread(target=pool.start, daemon=True)
        pool_thread.start()

        def connect():
            try:
                pool.get_or_create("s1", _Agent(realtime_runner_cls=_Slow), Runtime(InMemorySessionStore()), Session("s1"))
            except Exception as e:
                outcome["error"] = e

        caller = threading.Thread(target=connect, daemon=True)
        ender = threading.Thread(target=pool.end_session, args=("s1",), daemon=True)
        try:
            caller.start()
            assert entered.wait(5)
            conn = pool.get_connection("s1")
            assert conn is not None
            ender.start()
            assert cancelled.wait(5)
            assert not disconnected.is_set()
            pool._loop.call_soon_threadsafe(release.set)
            ender.join(5)
            caller.join(5)
            assert not ender.is_alive()
            assert not caller.is_alive()
            assert disconnected.is_set()
            assert conn.closed and conn._pacing_task is None
            assert isinstance(outcome.get("error"), RuntimeError if finish_after_cancel else CancelledError)
            assert pool.get_connection("s1") is None
            assert not pool._backing_off("s1")
        finally:
            pool._loop.call_soon_threadsafe(release.set)
            ThreadRunner.shutdown_event.set()
            if ender.ident:
                ender.join(5)
            if caller.ident:
                caller.join(5)
            pool_thread.join(5)


HUMAN = Principal(subject="human", provider="realtime:livekit", namespace="lk-key")


class TestRealtimePrincipal:
    """The native session runs its own tools with no ``Runtime.run`` around a call (#810), so the
    connection publishes the input's principal on the session, where ``ToolContext.principal`` and
    ``session.get_principal()`` read it (spec #603, section 8.4)."""

    @pytest.fixture(autouse=True)
    def _transport(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))

    @pytest.mark.asyncio
    async def test_a_tool_reads_the_inputs_principal_with_the_agent_as_actor(self):
        conn = _connection(loop=asyncio.get_running_loop())

        conn.publish_principal(HUMAN)
        await asyncio.sleep(0)  # published on the connection's loop, ahead of the input it came with

        published = ToolContext(conn.runtime, conn.agent, conn.session, []).principal
        assert (published.subject, published.provider, published.namespace) == ("human", "realtime:livekit", "lk-key")
        assert (published.actor.kind, published.actor.subject) == ("agent", "general")
        assert (conn.session.get_owner().subject, conn.session.get_owner().provider) == ("human", "realtime:livekit")

    @pytest.mark.asyncio
    async def test_an_input_naming_nobody_publishes_the_anonymous_principal(self):
        conn = _connection(loop=asyncio.get_running_loop())

        conn.publish_principal(None)
        await asyncio.sleep(0)

        published = conn.session.get_principal()
        assert published.is_anonymous and published.actor.subject == "general"
        assert conn.session.get_owner() is None

    @pytest.mark.asyncio
    async def test_only_a_changed_principal_is_republished(self, monkeypatch):
        """Every audio chunk is an input, so an unchanged principal is not republished per chunk."""
        conn = _connection(loop=asyncio.get_running_loop())
        published = []
        monkeypatch.setattr(
            conn.runtime, "_publish", lambda agent, session, principal, tool_filter=None, request_id=None: published.append(principal)
        )
        other = Principal(subject="guest", provider="realtime:livekit", namespace="lk-key")

        for principal in (HUMAN, HUMAN, other, other, None):
            conn.publish_principal(principal)
        await asyncio.sleep(0)

        assert published == [HUMAN, other, None]

    @pytest.mark.asyncio
    async def test_the_inputs_request_id_is_published_with_the_principal(self):
        conn = _connection(loop=asyncio.get_running_loop())
        conn.update_delivery_context("rt-1", None, None, {})
        conn.publish_principal(HUMAN)
        await asyncio.sleep(0)

        assert conn.session.get_request_id() == "rt-1"

    @pytest.mark.asyncio
    async def test_closing_unpublishes_the_identity(self):
        conn = _connection(loop=asyncio.get_running_loop())
        conn.publish_principal(HUMAN)
        await asyncio.sleep(0)

        await conn.close()

        assert conn.session.get_principal() is None


class TestDispatchPrincipal:
    class _Conn:
        """Stands in for a live connection: records what dispatch hands it."""

        def __init__(self):
            self.principal = "untouched"
            self.delivery = None
            self.texts = []

        def update_delivery_context(self, **delivery):
            self.delivery = delivery

        def publish_principal(self, principal):
            self.principal = principal

        def append_audio(self, request):
            pass

        def send_text(self, request):
            self.texts.append(request.prompt)

    def _dispatch(self, monkeypatch, principal):
        from unittest.mock import MagicMock

        pool = RealtimeConnectionPool.initialize()
        conn = self._Conn()
        monkeypatch.setattr(pool, "get_connection", lambda session_id: conn)
        body = BaseRunRequest(prompt="", session_id="s1", requests=[AgentRequestText(prompt="hi")], principal=principal)
        pool.dispatch(body, "r1", "human", {"integration": "livekit"}, MagicMock())
        return conn

    def test_the_inputs_principal_is_the_connections_until_the_next_input(self, monkeypatch):
        conn = self._dispatch(monkeypatch, HUMAN)

        assert conn.principal == HUMAN
        assert conn.texts == ["hi"]
        # user_id stays the WebSocket routing marker; the principal rides beside it (#603).
        assert conn.delivery["user_id"] == "human"

    def test_an_input_naming_nobody_clears_the_connections_principal(self, monkeypatch):
        conn = self._dispatch(monkeypatch, None)

        assert conn.principal is None


class TestRealtimeConnectionPool:
    def test_get_or_create_reuses_one_connection_per_session(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        try:
            runtime = Runtime(InMemorySessionStore())
            agent = _Agent()
            first = pool.get_or_create("s1", agent, runtime, Session("s1"))
            second = pool.get_or_create("s1", agent, runtime, Session("s1"))
            other = pool.get_or_create("s2", agent, runtime, Session("s2"))

            assert first is second
            assert other is not first
            assert first.runner.connected == 1
            assert other.runner.connected == 1
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(timeout=5)


class TestRealtimeFailedConnect:
    """A connect that fails is dropped from the registry and the adapter is closed, so the next input opens a new one."""

    def test_a_failed_connect_removes_the_entry_and_closes_the_adapter(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))
        closed = threading.Event()

        class _Failing(_Adapter):
            async def connect(self, session, agent, callback):
                raise RuntimeError("invalid API key")

            async def disconnect(self):
                closed.set()

        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        try:
            with pytest.raises(RuntimeError, match="invalid API key"):
                pool.get_or_create("s1", _Agent(realtime_runner_cls=_Failing), Runtime(InMemorySessionStore()), Session("s1"))

            assert closed.wait(5)
            assert pool.get_connection("s1") is None
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(timeout=5)

    def test_an_error_reported_while_connecting_reaches_the_edge_once(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        class _ReportsError(_Adapter):
            async def connect(self, session, agent, callback):
                await callback("error", {"message": "invalid API key"})  # the runner reports it, then returns

        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        try:
            with pytest.raises(RuntimeError, match="ended during startup"):
                pool.get_or_create("s1", _Agent(realtime_runner_cls=_ReportsError), Runtime(InMemorySessionStore()), Session("s1"))
            errors = [json.loads(m.body).get("error") for m in _drain_output(transport) if json.loads(m.body).get("error")]

            assert errors == ["invalid API key"]  # the runner's own error, not a second "could not start" after it
            assert pool._backing_off("s1")  # still a failed start for the reconnect back-off
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(timeout=5)


class TestRealtimePoolShutdown:
    """Shutdown closes every connection once, opens none, and never leaves a caller waiting on a dead loop."""

    class _HangingAdapter(_Adapter):
        """Never finishes connecting, like a socket handshake still in flight at shutdown."""

        entered = threading.Event()

        async def connect(self, session, agent, callback):
            type(self).entered.set()
            await asyncio.Event().wait()

    class _CountingAdapter(_Adapter):
        def __init__(self):
            super().__init__()
            self.disconnects = 0

        async def disconnect(self):
            self.disconnects += 1
            await asyncio.sleep(0)

    def test_no_connection_is_opened_once_shutdown_starts(self):
        pool = RealtimeConnectionPool.initialize()
        pool._loop_ready.set()
        ThreadRunner.shutdown_event.set()

        with pytest.raises(RuntimeError, match="shutting down"):
            pool.get_or_create("s1", _Agent(), Runtime(InMemorySessionStore()), Session("s1"))

    def test_a_connect_in_flight_at_shutdown_fails_fast(self, monkeypatch):
        """A consumer waiting on a connect gets an error when the loop stops, not the 15 s timeout."""
        import concurrent.futures

        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        monkeypatch.setattr("agentkernel.realtime.pool.RealtimeConnectionPool.SHUTDOWN_GRACE_SECONDS", 0.1)
        self._HangingAdapter.entered.clear()

        pool = RealtimeConnectionPool.initialize()
        pool_thread = threading.Thread(target=pool.start, daemon=True)
        pool_thread.start()

        outcome = {}

        def connect():
            try:
                pool.get_or_create("s1", _Agent(realtime_runner_cls=self._HangingAdapter), Runtime(InMemorySessionStore()), Session("s1"))
            except BaseException as e:
                outcome["error"] = e

        caller = threading.Thread(target=connect, daemon=True)
        caller.start()
        assert self._HangingAdapter.entered.wait(timeout=5)

        ThreadRunner.shutdown_event.set()
        caller.join(timeout=5)
        pool_thread.join(timeout=5)

        assert not caller.is_alive()
        assert not pool_thread.is_alive()
        assert isinstance(outcome.get("error"), concurrent.futures.CancelledError)

    @pytest.mark.asyncio
    async def test_closing_twice_disconnects_once(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(agent=_Agent(realtime_runner_cls=self._CountingAdapter), loop=asyncio.get_running_loop())

        await asyncio.gather(conn.close(), conn.close())

        assert conn.runner.disconnects == 1

    @pytest.mark.asyncio
    async def test_a_failed_session_is_closed_by_a_task_that_is_kept_until_done(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(agent=_Agent(realtime_runner_cls=self._CountingAdapter), loop=asyncio.get_running_loop())

        await conn._fail("model failed")

        assert len(RealtimeConnection._close_tasks) == 1
        await asyncio.gather(*RealtimeConnection._close_tasks)
        await asyncio.sleep(0)
        assert conn.runner.disconnects == 1
        assert not RealtimeConnection._close_tasks

    @pytest.mark.asyncio
    async def test_a_failure_whose_chunk_was_not_sent_is_not_marked_reported(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(agent=_Agent(realtime_runner_cls=self._CountingAdapter), loop=asyncio.get_running_loop())

        async def broken_emit(chunk):
            raise RuntimeError("queue down")

        conn._emit = broken_emit
        with pytest.raises(RuntimeError):
            await conn._fail("model failed")

        assert not conn.failure_reported  # so a failed connect can still send the edge its error
        await asyncio.gather(*RealtimeConnection._close_tasks)

    @pytest.mark.asyncio
    async def test_a_background_close_that_raises_is_logged_with_the_session(self, monkeypatch, caplog):
        class _Failing(self._CountingAdapter):
            async def disconnect(self):
                raise RuntimeError("socket gone")

        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection("s9", agent=_Agent(realtime_runner_cls=_Failing), loop=asyncio.get_running_loop())

        with caplog.at_level("ERROR"):
            conn.close_in_background(asyncio.get_running_loop())
            await asyncio.gather(*RealtimeConnection._close_tasks, return_exceptions=True)
            await asyncio.sleep(0)

        assert "Realtime session s9: failed to close: socket gone" in caplog.text
        assert not RealtimeConnection._close_tasks

    def test_the_runner_drops_input_during_shutdown(self, monkeypatch):
        from unittest.mock import MagicMock

        from agentkernel.pipeline.agent_runner import RealtimeAgentRunner
        from agentkernel.pipeline.envelope import QueueMessage

        transport = InMemoryTransport()
        chat_service = MagicMock()
        runner = RealtimeAgentRunner(transport=transport, chat_service=chat_service)
        ThreadRunner.shutdown_event.set()

        body = json.dumps({"prompt": "", "session_id": "s1", "requests": [{"type": "text", "prompt": "hi"}]})
        runner.process(QueueMessage(body=body, attributes={"request_id": "r1", "integration": "livekit"}, group_id="s1", dedup_id="d1"))

        chat_service.prepare_agent_handler.assert_not_called()
        assert RealtimeConnectionPool.get()._connections == {}


class TestRealtimeRunnerBase:
    def test_a_custom_runner_without_its_own_logger_can_report_a_failed_listen(self, caplog):
        """``_Adapter`` sets no ``_log``: the base class default keeps ``_report_listen_failed`` working."""
        adapter = _Adapter()
        events = []

        async def callback(event, data):
            events.append((event, data))

        adapter._callback = callback

        with caplog.at_level("ERROR", logger="ak.realtime.runner"):
            asyncio.run(adapter._report_listen_failed("native session broke"))

        assert events == [(RealtimeRunner.Event.ERROR, {"message": "native session broke"})]
        assert "native session broke" in caplog.text


class TestRealtimeRunnerReuse:
    def test_audio_chunks_reuse_connection_without_re_resolving(self, monkeypatch):
        from unittest.mock import MagicMock

        from agentkernel.pipeline.agent_runner import RealtimeAgentRunner
        from agentkernel.pipeline.envelope import QueueMessage

        class _Cfg:
            guardrail = _GuardrailConfig()
            execution = _ExecutionConfig(mode=ExecutionMode.REALTIME, queues=None, realtime=_RealtimeConfig(playback_lead_ms=50))

        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))

        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        handler = types.SimpleNamespace(service=types.SimpleNamespace(agent=_Agent(), runtime=Runtime(InMemorySessionStore()), session=Session("s1")))
        chat_service = MagicMock()
        chat_service.prepare_agent_handler.return_value = handler
        chat_service.process_chat_request.return_value = (200, {})

        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        try:
            runner = RealtimeAgentRunner(transport=transport, chat_service=chat_service)
            body = json.dumps({"prompt": "", "session_id": "s1", "requests": [{"type": "text", "prompt": "hi"}]})
            for i in range(3):
                runner.process(QueueMessage(body=body, attributes={"request_id": f"r{i}", "integration": "livekit"}, group_id="s1", dedup_id=f"d{i}"))

            # Three chunks, one connection: the agent/session is resolved once, not per chunk.
            assert chat_service.prepare_agent_handler.call_count == 1
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(timeout=5)


class TestRealtimeResampling:
    @pytest.mark.asyncio
    async def test_append_audio_resamples_edge_rate_to_model_rate(self, monkeypatch):
        import base64

        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))
        conn = _connection(loop=asyncio.get_running_loop())
        conn.runner.input_sample_rate = 16000  # e.g. Gemini's input rate

        # 100 ms of edge-rate (24 kHz) audio; the pool must hand the adapter 16 kHz audio.
        conn.append_audio(AgentRequestVoice(audio_data=base64.b64encode(b"\x00\x00" * 2400).decode(), name="clip"))
        for _ in range(50):  # the append is scheduled on the loop; let it run
            if conn.runner.audio:
                break
            await asyncio.sleep(0.01)

        [converted] = conn.runner.audio
        assert len(base64.b64decode(converted)) == 1600 * 2  # 100 ms at 16 kHz


class TestRealtimePacing:
    """The connection paces a turn's audio and emits its terminal ``done`` behind it."""

    @pytest.mark.asyncio
    async def test_done_follows_its_audio(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        conn = _connection(loop=asyncio.get_running_loop())
        await conn.connect()  # starts the connection's shared pacing loop

        delta = "QUFB"  # 4 bytes -> 2 samples -> a tiny duration, so pacing does not sleep
        for _ in range(3):
            await conn.handle_framework_event("audio_delta", {"delta": delta, "message_id": "m1"})
        await conn.handle_framework_event("done", {"status": "completed"})
        await asyncio.sleep(0.2)
        conn._pacing_task.cancel()

        kinds = _kinds(_drain_output(transport))

        # All three audio deltas are emitted, and the terminal event is always the done chunk
        # (it never overtakes its audio).
        assert kinds.count("audio_delta") == 3
        assert kinds[-1] == "done"


class TestRealtimeBargeIn:
    """Barge-in against the pool's paced audio: ``speech_started`` interrupts only while audio is queued."""

    @staticmethod
    def _queued(conn):
        return [item[0] for item in list(conn._output_queue._queue)]

    @pytest.mark.asyncio
    async def test_speech_started_with_no_queued_audio_is_ignored(self, monkeypatch):
        """The ordinary start of a user's turn must not reach the edge as an interrupt, or it would
        clear playback and drop the transcript of the response that follows."""
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(loop=asyncio.get_running_loop())

        await conn.handle_framework_event("speech_started", {})

        assert self._queued(conn) == []

    @pytest.mark.asyncio
    async def test_speech_started_over_queued_audio_interrupts_and_keeps_done(self, monkeypatch):
        """The model finished generating but its paced audio is still queued: talking over it is a
        barge-in, and the turn's done still follows so the edge resets its interrupted state."""
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(loop=asyncio.get_running_loop())

        await conn.handle_framework_event("audio_delta", {"delta": "QUFB"})
        await conn.handle_framework_event("audio_delta", {"delta": "QUFB"})
        await conn.handle_framework_event("done", {"status": "completed"})
        await conn.handle_framework_event("speech_started", {})

        assert self._queued(conn) == ["interrupt", "done"]
        assert conn._queued_audio == 0

    @pytest.mark.asyncio
    async def test_interrupt_keeps_a_queued_done_behind_it(self, monkeypatch):
        """Regression: the drain used to drop a queued done too, leaving the edge's interrupted state
        set into the next turn, which then lost its transcript."""
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(loop=asyncio.get_running_loop())

        await conn.handle_framework_event("audio_delta", {"delta": "QUFB"})
        await conn.handle_framework_event("done", {"status": "completed"})
        await conn.handle_framework_event("audio_delta", {"delta": "QUFB"})
        await conn.handle_framework_event("interrupt", {})

        assert self._queued(conn) == ["interrupt", "done"]

    @pytest.mark.asyncio
    async def test_emitted_audio_no_longer_counts_as_queued(self, monkeypatch):
        """Once the pacing loop has emitted a turn's audio, a later speech_started is a new turn."""
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))
        conn = _connection(loop=asyncio.get_running_loop())
        await conn.connect()

        await conn.handle_framework_event("audio_delta", {"delta": "QUFB"})
        await conn.handle_framework_event("done", {"status": "completed"})
        await asyncio.sleep(0.1)
        await conn.handle_framework_event("speech_started", {})
        await asyncio.sleep(0.1)
        conn._pacing_task.cancel()

        assert _kinds(_drain_output(transport)) == ["agent_changed", "audio_delta", "message_end", "done"]


class TestRealtimeAgentChanged:
    """The agent speaking is announced in order with the output it divides, so an edge never credits
    one agent's words to another."""

    @staticmethod
    def _queued(conn):
        return [item[0] for item in list(conn._output_queue._queue)]

    @pytest.mark.asyncio
    async def test_the_starting_agent_is_announced_before_any_output(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))
        conn = _connection(agent=_Agent(name="supervisor"), loop=asyncio.get_running_loop())
        await conn.connect()

        await conn.handle_framework_event("audio_delta", {"delta": "QUFB", "message_id": "m1"})
        await conn.handle_framework_event("done", {"status": "completed"})
        await asyncio.sleep(0.1)
        conn._pacing_task.cancel()

        messages = _drain_output(transport)
        assert _kinds(messages) == ["agent_changed", "audio_delta", "message_end", "done"]
        assert json.loads(messages[0].body)["event"] == {"type": "agent_changed", "agent": "supervisor", "agents": ["supervisor"]}

    @pytest.mark.asyncio
    async def test_the_transcript_and_a_handoff_stay_in_order_with_the_audio(self, monkeypatch):
        """Regression: the transcript used to bypass the paced queue, so the new agent's words could
        reach the edge while the previous agent's audio was still queued, ahead of the handoff."""
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(loop=asyncio.get_running_loop())

        await conn.handle_framework_event("audio_delta", {"delta": "QUFB", "message_id": "m1"})
        await conn.handle_framework_event("transcript_delta", {"delta": "Transferring you.", "message_id": "m1"})
        await conn.handle_framework_event("done", {"status": "completed"})
        await conn.handle_framework_event("agent_changed", {"agent": "billing", "previous_agent": "supervisor"})
        await conn.handle_framework_event("transcript_delta", {"delta": "Billing here.", "message_id": "m2"})
        await conn.handle_framework_event("audio_delta", {"delta": "QUFB", "message_id": "m2"})

        assert self._queued(conn) == ["audio_delta", "transcript_delta", "done", "agent_changed", "transcript_delta", "audio_delta"]

    @pytest.mark.asyncio
    async def test_a_handoff_is_emitted_between_the_agents_output(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))
        conn = _connection(agent=_Agent(name="supervisor"), loop=asyncio.get_running_loop())
        await conn.connect()

        await conn.handle_framework_event("audio_delta", {"delta": "QUFB", "message_id": "m1"})
        await conn.handle_framework_event("done", {"status": "completed"})
        await conn.handle_framework_event("agent_changed", {"agent": "billing", "previous_agent": "supervisor"})
        await conn.handle_framework_event("transcript_delta", {"delta": "Billing here.", "message_id": "m2"})
        await conn.handle_framework_event("audio_delta", {"delta": "QUFB", "message_id": "m2"})
        await conn.handle_framework_event("done", {"status": "completed"})
        await asyncio.sleep(0.1)
        conn._pacing_task.cancel()

        messages = _drain_output(transport)
        assert _kinds(messages) == [
            "agent_changed",
            "audio_delta",
            "message_end",
            "done",
            "agent_changed",
            "text_delta",
            "audio_delta",
            "message_end",
            "done",
        ]
        handoff, transcript = json.loads(messages[4].body), json.loads(messages[5].body)
        assert handoff["event"] == {"type": "agent_changed", "agent": "billing", "previous_agent": "supervisor"}
        assert transcript["delta"] == "Billing here."

    @pytest.mark.asyncio
    async def test_an_interrupt_drops_the_unheard_transcript_but_keeps_the_handoff(self, monkeypatch):
        """The user will not hear the dropped audio, so its words are dropped with it; talking over
        an agent does not undo the handoff that made it the speaker."""
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(loop=asyncio.get_running_loop())

        await conn.handle_framework_event("agent_changed", {"agent": "billing", "previous_agent": "supervisor"})
        await conn.handle_framework_event("transcript_delta", {"delta": "Your invoice", "message_id": "m2"})
        await conn.handle_framework_event("audio_delta", {"delta": "QUFB", "message_id": "m2"})
        await conn.handle_framework_event("interrupt", {})

        assert self._queued(conn) == ["interrupt", "agent_changed"]

    def test_a_new_connection_is_routed_before_it_connects(self, monkeypatch):
        """Its first output (the starting agent) is emitted as soon as it connects, before the caller
        could set a delivery context afterwards, so get_or_create must apply one first."""
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        try:
            pool.get_or_create(
                "s1",
                _Agent(),
                Runtime(InMemorySessionStore()),
                Session("s1"),
                request_id="r1",
                integration="livekit",
                reply_context={"session_id": "s1"},
            )
            [message] = _drain_output(transport)
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(timeout=5)

        assert json.loads(message.body)["event"] == {"type": "agent_changed", "agent": "general", "agents": ["general"]}
        assert message.attributes[ATTR_INTEGRATION] == "livekit"
        assert message.attributes["request_id"] == "r1"
        assert message.attributes["reply_session_id"] == "s1"


class TestRealtimeInputTranscript:
    """The caller's finished line rides the paced queue, so it reaches the edge in the order the framework reported it."""

    @pytest.mark.asyncio
    async def test_it_is_emitted_in_order_behind_queued_audio(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))
        conn = _connection(agent=_Agent(name="supervisor"), loop=asyncio.get_running_loop())
        await conn.connect()

        await conn.handle_framework_event("audio_delta", {"delta": "QUFB", "message_id": "m1"})
        await conn.handle_framework_event("input_transcript", {"text": "yes please", "message_id": "i1"})
        await conn.handle_framework_event("transcript_delta", {"delta": "Great.", "message_id": "m2"})
        await asyncio.sleep(0.2)
        conn._pacing_task.cancel()

        messages = _drain_output(transport)
        assert _kinds(messages) == ["agent_changed", "audio_delta", "input_transcript", "text_delta"]
        assert json.loads(messages[2].body)["event"] == {"type": "input_transcript", "message_id": "i1", "content": "yes please"}

    @pytest.mark.asyncio
    async def test_a_barge_in_keeps_a_queued_input_transcript(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(loop=asyncio.get_running_loop())

        await conn.handle_framework_event("audio_delta", {"delta": "QUFB"})
        await conn.handle_framework_event("input_transcript", {"text": "wait", "message_id": "i1"})
        await conn.handle_framework_event("audio_delta", {"delta": "QUFB"})
        await conn.handle_framework_event("interrupt", {})

        assert [item[0] for item in list(conn._output_queue._queue)] == ["interrupt", "input_transcript"]
        assert conn._queued_audio == 0

    @pytest.mark.asyncio
    async def test_it_does_not_count_as_queued_audio(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        conn = _connection(loop=asyncio.get_running_loop())

        await conn.handle_framework_event("input_transcript", {"text": "hi", "message_id": "i1"})
        await conn.handle_framework_event("speech_started", {})

        assert conn._queued_audio == 0
        assert [item[0] for item in list(conn._output_queue._queue)] == ["input_transcript"]


class TestRealtimeEndSession:
    """An edge that ended closes its native session at once, and late input for it is dropped for a while."""

    @staticmethod
    def _input(session_id="s1", text="hi"):
        return BaseRunRequest(prompt="", session_id=session_id, requests=[AgentRequestText(prompt=text)])

    @staticmethod
    def _chat_service(session_id="s1"):
        from unittest.mock import MagicMock

        handler = types.SimpleNamespace(
            service=types.SimpleNamespace(agent=_Agent(), runtime=Runtime(InMemorySessionStore()), session=Session(session_id))
        )
        chat_service = MagicMock()
        chat_service.prepare_agent_handler.return_value = handler
        return chat_service

    @pytest.fixture
    def pool(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        yield pool
        ThreadRunner.shutdown_event.set()
        thread.join(timeout=5)

    def test_the_control_closes_the_connection_without_creating_one(self, pool):
        chat_service = self._chat_service()
        pool.dispatch(self._input(), "r1", None, {}, chat_service)
        conn = pool.get_connection("s1")
        assert conn is not None

        pool.dispatch(BaseRunRequest(prompt="", session_id="s1", requests=[]), "r2", None, {ATTR_REALTIME_END: "true"}, chat_service)

        assert conn.closed
        assert pool.get_connection("s1") is None
        assert chat_service.prepare_agent_handler.call_count == 1

    def test_the_agent_check_of_a_new_connection_is_made_for_the_inputs_principal(self, pool):
        """With an authorization block the access gate decides for the caller of the first input, not for nobody
        (#603, iteration 18)."""
        chat_service = self._chat_service()
        caller = Principal(subject="caller-1", provider="realtime:livekit", namespace="lk-project")
        body = BaseRunRequest(prompt="", session_id="s1", requests=[AgentRequestText(prompt="hi")], principal=caller)

        pool.dispatch(body, "r1", None, {}, chat_service)

        chat_service.prepare_agent_handler.assert_called_once_with("s1", None, principal=caller)

    def test_the_control_for_a_session_with_no_connection_creates_none(self, pool):
        chat_service = self._chat_service()

        pool.dispatch(BaseRunRequest(prompt="", session_id="s1", requests=[]), "r1", None, {ATTR_REALTIME_END: "true"}, chat_service)

        chat_service.prepare_agent_handler.assert_not_called()
        assert pool.get_connection("s1") is None

    def test_input_after_the_end_opens_a_new_connection(self, pool):
        """Ending closes the native session; it does not block the session id, so a later call can reuse it."""
        chat_service = self._chat_service()
        pool.dispatch(BaseRunRequest(prompt="", session_id="s1", requests=[]), "r1", None, {ATTR_REALTIME_END: "true"}, chat_service)

        pool.dispatch(self._input(), "r2", None, {}, chat_service)

        assert pool.get_connection("s1") is not None

    def test_other_sessions_are_not_affected(self, pool):
        chat_service = self._chat_service("s2")
        pool.dispatch(BaseRunRequest(prompt="", session_id="s1", requests=[]), "r1", None, {ATTR_REALTIME_END: "true"}, chat_service)

        pool.dispatch(self._input("s2"), "r2", None, {}, chat_service)

        assert pool.get_connection("s2") is not None


class TestRealtimeFailedStart:
    """A native session that cannot open is reported to the room, once, although its input is then dropped by the back-off."""

    def test_a_failed_connect_sends_one_error_chunk_and_the_redelivery_is_dropped(self, monkeypatch):
        from unittest.mock import MagicMock

        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        class _Failing(_Adapter):
            async def connect(self, session, agent, callback):
                raise RuntimeError("invalid API key")

        handler = types.SimpleNamespace(
            service=types.SimpleNamespace(agent=_Agent(realtime_runner_cls=_Failing), runtime=Runtime(InMemorySessionStore()), session=Session("s1"))
        )
        chat_service = MagicMock()
        chat_service.prepare_agent_handler.return_value = handler
        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        attributes = {ATTR_INTEGRATION: "livekit", "reply_session_id": "s1"}
        try:
            with pytest.raises(RuntimeError, match="invalid API key"):
                pool.dispatch(TestRealtimeEndSession._input(), "r1", None, attributes, chat_service)
            pool.dispatch(TestRealtimeEndSession._input(), "r1", None, attributes, chat_service)  # the redelivery, in the back-off

            bodies = []
            deadline = time.time() + 3
            while time.time() < deadline and not bodies:
                bodies = [json.loads(m.body) for m in _drain_output(transport)]
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(timeout=5)

        errors = [body for body in bodies if body.get("error")]
        assert len(errors) == 1
        assert "invalid API key" in errors[0]["error"] and errors[0]["done"] is True
        assert chat_service.prepare_agent_handler.call_count == 1


class TestRealtimeRefusedCaller:
    """A call whose caller the access gate refuses the agent never opens a native session (#603, plan iteration
    20). The room is told once, with a terminal error chunk, the input is not handed back to the queue to be
    retried, and what the caller says next is dropped for a while instead of being asked about frame by frame."""

    # No request id among them: the runner resolves it (from the body, for some producers) and hands it to dispatch.
    ATTRIBUTES = {ATTR_INTEGRATION: "livekit", "reply_session_id": "s1"}
    CALLER = Principal(subject="caller-1", provider="realtime:livekit", namespace="lk-project")

    @pytest.fixture
    def clock(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr("agentkernel.realtime.pool.time", types.SimpleNamespace(time=lambda: now[0]))
        return now

    @pytest.fixture
    def served(self, monkeypatch, clock):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))
        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        yield pool, transport
        ThreadRunner.shutdown_event.set()
        thread.join(timeout=5)

    @staticmethod
    def _refusing(error):
        from unittest.mock import MagicMock

        chat_service = MagicMock()
        chat_service.prepare_agent_handler.side_effect = error
        return chat_service

    def _input(self, session_id="s1"):
        return BaseRunRequest(prompt="", session_id=session_id, agent="concierge", requests=[AgentRequestText(prompt="hi")], principal=self.CALLER)

    def test_a_refusal_reaches_the_room_as_one_terminal_error_chunk_and_is_not_raised(self, served):
        from agentkernel.core.registry import AgentNotFoundError

        pool, transport = served
        chat_service = self._refusing(AgentNotFoundError("concierge"))

        pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)  # raised, the queue would redeliver it

        [message] = _drain_output(transport)
        chunk = json.loads(message.body)
        assert (chunk["done"], chunk["error"]) == (True, "Realtime session could not start: Agent 'concierge' not found")
        # Marked and addressed like any realtime output, so the response handler finds the room it belongs to.
        assert message.attributes[ATTR_REALTIME] == "true" and message.attributes[ATTR_INTEGRATION] == "livekit"
        assert (message.attributes["reply_session_id"], message.attributes["request_id"], message.group_id) == ("s1", "r1", "s1")
        assert pool.get_connection("s1") is None

    def test_a_caller_with_no_level_is_told_the_same_way(self, served):
        pool, transport = served
        chat_service = self._refusing(PermissionError("Principal 'caller-1' holds no level on agent 'concierge'"))

        pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)

        [message] = _drain_output(transport)
        assert json.loads(message.body)["error"] == "Realtime session could not start: Principal 'caller-1' holds no level on agent 'concierge'"

    def test_what_the_caller_says_next_is_dropped_without_asking_again(self, served):
        from agentkernel.core.registry import AgentNotFoundError

        pool, transport = served
        chat_service = self._refusing(AgentNotFoundError("concierge"))

        for _ in range(5):  # every audio frame is an input
            pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)

        assert chat_service.prepare_agent_handler.call_count == 1
        assert len(_drain_output(transport)) == 1

    def test_the_caller_is_asked_about_again_after_a_delay_that_doubles(self, served, clock):
        from agentkernel.core.registry import AgentNotFoundError

        pool, _ = served
        chat_service = self._refusing(AgentNotFoundError("concierge"))
        asked = lambda: chat_service.prepare_agent_handler.call_count

        for attempt, delay in enumerate([1.0, 2.0, 4.0], start=1):
            pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)
            assert asked() == attempt
            assert pool._failures["s1"] == (attempt, clock[0] + delay)
            clock[0] += delay - 0.1
            pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)  # still held back
            assert asked() == attempt
            clock[0] += 0.1

    def test_each_refusal_of_a_redelivered_input_is_a_message_of_its_own(self, served, clock):
        from agentkernel.core.registry import AgentNotFoundError

        pool, transport = served
        chat_service = self._refusing(AgentNotFoundError("concierge"))

        pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)
        clock[0] += 1.0
        pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)

        # A FIFO queue drops a message whose deduplication id it has seen: the second telling must not be one.
        first, second = _drain_output(transport)
        assert first.dedup_id and second.dedup_id and first.dedup_id != second.dedup_id

    def test_a_grant_given_meanwhile_opens_the_call_at_the_next_attempt(self, served, clock):
        from agentkernel.core.registry import AgentNotFoundError

        pool, _ = served
        chat_service = self._refusing(AgentNotFoundError("concierge"))
        pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)
        granted = TestRealtimeEndSession._chat_service()

        clock[0] += 1.0
        pool.dispatch(self._input(), "r2", None, self.ATTRIBUTES, granted)

        assert pool.get_connection("s1") is not None

    def test_the_end_of_the_call_forgets_the_refusal(self, served):
        from agentkernel.core.registry import AgentNotFoundError

        pool, _ = served
        chat_service = self._refusing(AgentNotFoundError("concierge"))
        pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, chat_service)

        pool.dispatch(BaseRunRequest(prompt="", session_id="s1", requests=[]), "r2", None, {ATTR_REALTIME_END: "true"}, chat_service)

        assert "s1" not in pool._failures

    def test_another_call_is_not_held_back(self, served):
        from agentkernel.core.registry import AgentNotFoundError

        pool, _ = served
        pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, self._refusing(AgentNotFoundError("concierge")))

        pool.dispatch(TestRealtimeEndSession._input("s2"), "r2", None, {}, TestRealtimeEndSession._chat_service("s2"))

        assert pool.get_connection("s2") is not None

    @pytest.mark.parametrize("error", [ValueError("No agent available"), RuntimeError("the session store is down")], ids=["no-agent", "failure"])
    def test_anything_but_a_refusal_is_still_raised_for_the_queue_to_retry(self, served, error):
        pool, transport = served

        with pytest.raises(type(error), match=str(error)):
            pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, self._refusing(error))

        assert "s1" not in pool._failures
        assert _drain_output(transport) == []

    def test_a_chunk_that_cannot_be_sent_does_not_turn_the_refusal_into_a_retry(self, served, monkeypatch):
        from agentkernel.core.registry import AgentNotFoundError

        pool, transport = served
        monkeypatch.setattr(transport, "send", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("the output queue is down")))

        pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, self._refusing(AgentNotFoundError("concierge")))

        assert pool._failures["s1"][0] == 1

    def test_the_real_gate_refuses_a_caller_the_policy_does_not_name(self, served, authorization, monkeypatch):
        """Nothing mocked below the pool: the chat service, the runtime hosting a realtime agent, the access gate."""
        from agentkernel.core.chat_service import ChatService
        from agentkernel.core.config import AKConfig

        pool, transport = served
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()
        authorization(grants=[{"subjects": ["user:someone-else"], "agents": ["concierge"], "level": "read"}])
        runtime = Runtime(InMemorySessionStore())
        runtime.register(_Agent("concierge"))
        try:
            with runtime:
                pool.dispatch(self._input(), "r1", None, self.ATTRIBUTES, ChatService())
        finally:
            AKConfig._reset()

        [message] = _drain_output(transport)
        assert json.loads(message.body)["error"] == "Realtime session could not start: Agent 'concierge' not found"
        assert pool.get_connection("s1") is None


class TestRealtimeReconnectBackoff:
    """A session whose native connection fails is not reopened by every audio frame: input is dropped for 1, 2, 4... s."""

    @pytest.fixture
    def clock(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr("agentkernel.realtime.pool.time", types.SimpleNamespace(time=lambda: now[0]))
        return now

    @pytest.fixture
    def pool(self, monkeypatch, clock):
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        yield pool
        ThreadRunner.shutdown_event.set()
        thread.join(timeout=5)

    @staticmethod
    def _send(pool, chat_service):
        pool.dispatch(TestRealtimeEndSession._input(), "r", None, {}, chat_service)

    def test_repeated_immediate_failures_drop_input_between_attempts_with_doubling_delays(self, pool, clock):
        chat_service = TestRealtimeEndSession._chat_service()
        opened = lambda: chat_service.prepare_agent_handler.call_count

        expected_delays = [1.0, 2.0, 4.0, 8.0]
        for attempt, delay in enumerate(expected_delays, start=1):
            self._send(pool, chat_service)  # opens a connection
            assert opened() == attempt
            pool._connections["s1"].mark_closed()  # the native session failed as soon as it opened
            self._send(pool, chat_service)  # evicts it, records the failure and drops this frame
            assert opened() == attempt and pool.get_connection("s1") is None
            assert pool._failures["s1"] == (attempt, clock[0] + delay)

            clock[0] += delay - 0.1
            self._send(pool, chat_service)  # still backing off
            assert opened() == attempt
            clock[0] += 0.1  # the retry time

    def test_the_delay_is_capped(self, pool, clock):
        chat_service = TestRealtimeEndSession._chat_service()
        pool._failures["s1"] = (9, clock[0] - 1)
        self._send(pool, chat_service)
        pool._connections["s1"].mark_closed()
        self._send(pool, chat_service)

        assert pool._failures["s1"] == (10, clock[0] + 30.0)

    def test_a_connection_that_produced_output_restarts_the_count(self, pool, clock):
        chat_service = TestRealtimeEndSession._chat_service()
        pool._failures["s1"] = (3, clock[0] - 1)
        self._send(pool, chat_service)
        conn = pool._connections["s1"]
        asyncio.run_coroutine_threadsafe(conn.handle_framework_event("transcript_delta", {"delta": "hi", "message_id": "m"}), pool._loop).result(5)
        assert conn.produced_output
        conn.mark_closed()

        self._send(pool, chat_service)

        assert pool._failures["s1"] == (1, clock[0] + 1.0)

    def test_a_connection_that_never_produced_output_adds_one(self, pool, clock):
        chat_service = TestRealtimeEndSession._chat_service()
        pool._failures["s1"] = (2, clock[0] - 1)
        self._send(pool, chat_service)
        pool._connections["s1"].mark_closed()

        self._send(pool, chat_service)

        assert pool._failures["s1"][0] == 3

    def test_a_connect_that_fails_is_a_failure_too(self, pool, clock, monkeypatch):
        chat_service = TestRealtimeEndSession._chat_service()

        class _Refusing(_Adapter):
            async def connect(self, session, agent, callback):
                raise RuntimeError("quota")

        chat_service.prepare_agent_handler.return_value.service.agent = _Agent(realtime_runner_cls=_Refusing)
        with pytest.raises(RuntimeError, match="quota"):
            self._send(pool, chat_service)
        assert pool._failures["s1"] == (1, clock[0] + 1.0)

        self._send(pool, chat_service)  # dropped, no second attempt
        assert chat_service.prepare_agent_handler.call_count == 1

    def test_end_session_clears_the_count(self, pool, clock):
        chat_service = TestRealtimeEndSession._chat_service()
        pool._failures["s1"] = (4, clock[0] + 99)

        pool.dispatch(BaseRunRequest(prompt="", session_id="s1", requests=[]), "r", None, {ATTR_REALTIME_END: "true"}, chat_service)

        assert "s1" not in pool._failures

    def test_an_idle_evicted_or_ended_connection_is_not_a_failure(self, pool, clock):
        chat_service = TestRealtimeEndSession._chat_service()
        self._send(pool, chat_service)
        pool.end_session("s1")

        assert "s1" not in pool._failures

    def test_the_sweep_forgets_a_finished_close_so_an_ended_session_is_not_kept_forever(self, pool, clock):
        chat_service = TestRealtimeEndSession._chat_service()
        self._send(pool, chat_service)
        conn = pool.get_connection("s1")
        pool.end_session("s1")
        assert pool._closing.get("s1") is conn  # kept while its close may still be running

        conn.close_done.set()
        pool._sweep(clock[0])

        assert "s1" not in pool._closing

    def test_other_sessions_are_not_held_back(self, pool, clock):
        chat_service = TestRealtimeEndSession._chat_service("s2")
        pool._failures["s1"] = (1, clock[0] + 50)

        pool.dispatch(TestRealtimeEndSession._input("s2"), "r", None, {}, chat_service)

        assert pool.get_connection("s2") is not None


class TestRealtimeFailureHandling:
    """A dead model socket must be surfaced to the edge and evicted, not written to forever."""

    @pytest.mark.asyncio
    async def test_error_event_marks_closed_and_emits_terminal_error_chunk(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        conn = _connection(loop=asyncio.get_running_loop())
        await conn.connect()
        await conn.handle_framework_event("error", {"message": "socket boom"})

        assert conn.closed is True
        # The starting agent may or may not have been announced before the failure; the error is last.
        body = json.loads(_drain_output(transport)[-1].body)
        assert body["error"] == "socket boom"
        assert body["done"] is True

    def test_get_connection_evicts_a_closed_connection(self, monkeypatch):
        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        try:
            runtime = Runtime(InMemorySessionStore())
            agent = _Agent()
            conn = pool.get_or_create("s1", agent, runtime, Session("s1"))
            conn.mark_closed()

            assert pool.get_connection("s1") is None
            # The next chunk reconnects rather than reusing the dead socket.
            fresh = pool.get_or_create("s1", agent, runtime, Session("s1"))
            assert fresh is not conn
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(timeout=5)


class TestLiveKitEdgeErrorChunk:
    @pytest.mark.asyncio
    async def test_error_chunk_is_surfaced_and_clears_partial_transcript(self):
        from agentkernel.integration.livekit.adapter import LiveKitEdgeAdapter

        edge = object.__new__(LiveKitEdgeAdapter)
        edge._transcript = ["half a sentence"]
        edge._caption = None
        edge._speaking_agent = None
        edge.agent = None
        edge.session_id = "s1"
        edge.name = "livekit"
        edge._interrupted = False
        edge.audio_source = None
        edge._loop = None
        edge.room = None

        delivered = []

        async def fake_deliver_error(message, reply_context):
            delivered.append(message)

        edge.deliver_error = fake_deliver_error

        await edge.deliver_chunk(StreamChunk(error="model failed", done=True), {})
        assert delivered == ["model failed"]
        assert edge._transcript == []


class TestRealtimePermanentFailure:
    def test_permanent_failure_reaches_the_live_edge_as_an_error_chunk(self, monkeypatch):
        """End to end: an input that exhausts its retries must be delivered by the registered edge's
        ``deliver_chunk`` error path, not routed to a webhook outbound adapter (which a stateful
        edge has none of), so the room is told instead of left silent."""
        from unittest.mock import MagicMock

        from agentkernel.integration.adapter.registry import StatefulEdgeRegistry
        from agentkernel.pipeline.agent_runner import RealtimeAgentRunner
        from agentkernel.pipeline.envelope import QueueMessage
        from agentkernel.pipeline.response_handler import ResponseHandler

        class _Cfg:
            guardrail = _GuardrailConfig()
            execution = _ExecutionConfig(
                mode=ExecutionMode.REALTIME,
                queues=_QueuesConfig(type="in_memory", input=_InputQueueConfig(max_receive_count=3)),
                realtime=_RealtimeConfig(playback_lead_ms=50),
            )

        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))

        class _Edge:
            ERROR_MESSAGE = "sorry"

            def __init__(self):
                self.chunks = []

            async def deliver_chunk(self, chunk, reply_context):
                self.chunks.append((chunk, reply_context))

        edge = _Edge()
        monkeypatch.setattr(StatefulEdgeRegistry, "get", classmethod(lambda cls, session_id: edge if session_id == "s1" else None))

        transport = InMemoryTransport()
        runner = RealtimeAgentRunner(transport=transport, chat_service=MagicMock())
        message = QueueMessage(
            body="{}", attributes={"request_id": "r0", "integration": "livekit", "reply_session_id": "s1"}, group_id="s1", dedup_id="d0"
        )

        runner.on_permanent_failure(message)

        [out] = transport.create_consumer(QueueName.OUTPUT).fetch(10, 0.5)
        assert out.attributes[ATTR_REALTIME] == "true"
        assert out.attributes[ATTR_INTEGRATION] == "livekit"
        assert out.group_id == "s1"

        ResponseHandler(transport=transport).process(out)

        [(chunk, reply_context)] = edge.chunks
        assert chunk.error == "Failed to process message after 3 retries"
        assert chunk.done is True
        assert reply_context == {"session_id": "s1"}


class TestResponseHandlerRealtimeRouting:
    """Realtime output goes to the live edge registered in this process, never to IntegrationDelivery's
    webhook adapters, which a stateful edge has none of."""

    class _Edge:
        ERROR_MESSAGE = "sorry"

        def __init__(self):
            self.errors = []

        async def deliver_error(self, message, reply_context):
            self.errors.append((message, reply_context))

    @staticmethod
    def _message():
        from agentkernel.pipeline.envelope import QueueMessage

        body = json.dumps(StreamChunk(done=True).model_dump(exclude_none=True))
        attributes = {"request_id": "r1", ATTR_INTEGRATION: "livekit", ATTR_REALTIME: "true", "reply_session_id": "s1"}
        return QueueMessage(body=body, attributes=attributes, group_id="s1", dedup_id="d1")

    def test_a_chunk_for_an_edge_that_is_gone_raises_for_retry(self, monkeypatch):
        from agentkernel.integration.adapter.registry import StatefulEdgeRegistry
        from agentkernel.pipeline.response_handler import ResponseHandler

        monkeypatch.setattr(StatefulEdgeRegistry, "get", classmethod(lambda cls, session_id: None))
        handler = ResponseHandler(transport=InMemoryTransport())
        handler._integration_delivery = None  # the webhook path must not be reached

        with pytest.raises(ValueError, match="No active realtime edge"):
            handler.process(self._message())

    def test_a_permanent_failure_tells_the_live_edge(self, monkeypatch):
        from agentkernel.integration.adapter.registry import StatefulEdgeRegistry
        from agentkernel.pipeline.response_handler import ResponseHandler

        class _Cfg:
            guardrail = _GuardrailConfig()
            execution = _ExecutionConfig(
                mode=ExecutionMode.REALTIME,
                queues=_QueuesConfig(type="in_memory", output=_OutputQueueConfig(max_receive_count=3)),
            )

        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))
        edge = self._Edge()
        monkeypatch.setattr(StatefulEdgeRegistry, "get", classmethod(lambda cls, session_id: edge if session_id == "s1" else None))
        handler = ResponseHandler(transport=InMemoryTransport())
        handler._integration_delivery = None  # the webhook path must not be reached

        handler.on_permanent_failure(self._message())

        assert edge.errors == [("sorry", {"session_id": "s1"})]


class TestBrokerRealtimeUserGate:
    def test_realtime_chunk_without_user_id_is_not_rejected_on_a_broker(self, monkeypatch):
        """Realtime delivers through the integration adapter, not WebSocket, so the broker
        user_id requirement that guards the async + delta path must not apply to it."""
        from unittest.mock import MagicMock

        from agentkernel.pipeline.agent_runner import RealtimeAgentRunner
        from agentkernel.pipeline.envelope import QueueMessage

        class _Cfg:
            guardrail = _GuardrailConfig()
            execution = _ExecutionConfig(mode=ExecutionMode.REALTIME, queues=None, realtime=_RealtimeConfig(playback_lead_ms=50))

        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda *a, **k: "kafka"))

        transport = InMemoryTransport()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: transport))

        handler = types.SimpleNamespace(service=types.SimpleNamespace(agent=_Agent(), runtime=Runtime(InMemorySessionStore()), session=Session("s1")))
        chat_service = MagicMock()
        chat_service.prepare_agent_handler.return_value = handler
        chat_service.process_chat_request.return_value = (200, {})

        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        try:
            runner = RealtimeAgentRunner(transport=transport, chat_service=chat_service)
            body = json.dumps({"prompt": "", "session_id": "s1", "requests": [{"type": "text", "prompt": "hi"}]})
            # No user_id: on a broker transport this used to raise for realtime and drop every chunk.
            runner.process(QueueMessage(body=body, attributes={"request_id": "r0", "integration": "livekit"}, group_id="s1", dedup_id="d0"))
            assert chat_service.prepare_agent_handler.call_count == 1
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(timeout=5)


class TestPoolLoop:
    def test_shutdown_wakes_the_pool_at_once(self, monkeypatch):
        monkeypatch.setattr("agentkernel.realtime.pool.RealtimeConnectionPool.SWEEP_INTERVAL_SECONDS", 30)
        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        assert pool._loop_ready.wait(5)

        ThreadRunner.shutdown_event.set()
        thread.join(5)  # far below the 30 s sweep interval: the shutdown woke the loop

        assert not thread.is_alive()

    def test_the_loop_sweeps_on_its_interval(self, monkeypatch):
        monkeypatch.setattr("agentkernel.realtime.pool.RealtimeConnectionPool.SWEEP_INTERVAL_SECONDS", 0.02)
        pool = RealtimeConnectionPool.initialize()
        swept = threading.Event()
        monkeypatch.setattr(pool, "_sweep", lambda now: swept.set())
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        try:
            assert swept.wait(5)
        finally:
            ThreadRunner.shutdown_event.set()
            thread.join(5)


class _SlowCloseAdapter(_Adapter):
    """An adapter whose disconnect waits for a gate, so a close can be held open."""

    gate = threading.Event()
    disconnecting = threading.Event()

    async def disconnect(self):
        _SlowCloseAdapter.disconnecting.set()
        while not _SlowCloseAdapter.gate.is_set():
            await asyncio.sleep(0.01)


class TestCloseBarrier:
    """CodeRabbit on #947: a call for a session must not load or publish while that session's old close is still running."""

    @pytest.fixture
    def pool(self, monkeypatch):
        _SlowCloseAdapter.gate = threading.Event()
        _SlowCloseAdapter.disconnecting = threading.Event()
        monkeypatch.setattr(QueueTransportFactory, "create", staticmethod(lambda *a, **k: InMemoryTransport()))
        pool = RealtimeConnectionPool.initialize()
        thread = threading.Thread(target=pool.start, daemon=True)
        thread.start()
        yield pool
        _SlowCloseAdapter.gate.set()
        ThreadRunner.shutdown_event.set()
        thread.join(timeout=5)

    @staticmethod
    def _chat_service():
        from unittest.mock import MagicMock

        def prepare(session_id, agent, principal=None):
            return types.SimpleNamespace(
                service=types.SimpleNamespace(
                    agent=_Agent(realtime_runner_cls=_SlowCloseAdapter), runtime=Runtime(InMemorySessionStore()), session=Session(session_id)
                )
            )

        chat_service = MagicMock()
        chat_service.prepare_agent_handler.side_effect = prepare
        return chat_service

    @staticmethod
    def _input():
        return BaseRunRequest(prompt="", session_id="s1", requests=[AgentRequestText(prompt="hi")])

    def test_a_new_call_loads_only_after_the_old_close_finished(self, pool):
        chat_service = self._chat_service()
        pool.dispatch(self._input(), "r1", None, {}, chat_service)
        ender = threading.Thread(
            target=pool.dispatch,
            args=(BaseRunRequest(prompt="", session_id="s1", requests=[]), "r2", None, {ATTR_REALTIME_END: "true"}, chat_service),
        )
        ender.start()
        assert _SlowCloseAdapter.disconnecting.wait(3)

        caller = threading.Thread(target=pool.dispatch, args=(self._input(), "r3", None, {}, chat_service))
        caller.start()
        time.sleep(0.3)
        loaded_while_closing = chat_service.prepare_agent_handler.call_count

        _SlowCloseAdapter.gate.set()
        caller.join(5)
        ender.join(12)

        assert loaded_while_closing == 1  # only the first call: the new one is waiting for the old close
        assert chat_service.prepare_agent_handler.call_count == 2
        assert pool.get_connection("s1") is not None
