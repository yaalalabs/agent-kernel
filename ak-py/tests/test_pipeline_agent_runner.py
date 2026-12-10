import json
import signal
from unittest.mock import MagicMock

import pytest

from agentkernel.core.config import _ExecutionConfig
from agentkernel.core.util.factory import AKConfigError
from agentkernel.pipeline.agent_runner import AgentRunner, StreamAgentRunner
from agentkernel.pipeline.envelope import ATTR_INTEGRATION, QueueMessage, QueueName
from agentkernel.pipeline.thread_runner import ThreadRunner
from agentkernel.pipeline.transport.base import QueueTransportFactory
from agentkernel.pipeline.transport.in_memory import InMemoryTransport


@pytest.fixture(autouse=True)
def _reset_state():
    InMemoryTransport.reset()
    ThreadRunner.shutdown_event.clear()
    yield
    InMemoryTransport.reset()
    ThreadRunner.shutdown_event.clear()


def _cfg(mode=None, message_type=None):
    class _Cfg:
        execution = _ExecutionConfig(mode=mode, message_type=message_type)

    return _Cfg


_FakeCfg = _cfg()


def _input_msg(dedup_id="d1", attributes=None, receive_count=1):
    return QueueMessage(
        body=json.dumps({"prompt": "hi", "session_id": "s1", "agent": None}),
        attributes=attributes if attributes is not None else {"request_id": "r1", "user_id": "u1"},
        group_id="s1",
        dedup_id=dedup_id,
        receive_count=receive_count,
        message_id="m1",
    )


def _fetch_output(transport, n=10):
    return transport.create_consumer(QueueName.OUTPUT).fetch(n, 0.5)


class TestAgentRunner:
    def test_process_forwards_response_with_status(self):
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (200, {"result": "ok:hi", "session_id": "s1"})

        AgentRunner(transport=transport, chat_service=chat_service).process(_input_msg())

        [out] = _fetch_output(transport)
        assert json.loads(out.body) == {"result": "ok:hi", "session_id": "s1"}
        assert out.attributes["request_id"] == "r1"
        assert out.attributes["user_id"] == "u1"
        assert out.attributes["status_code"] == "200"
        assert out.group_id == "s1"
        assert out.dedup_id == "d1"

    def test_a_reply_falls_back_to_the_message_id_without_a_dedup_id(self):
        """Regression (#1015): an SQS FIFO output queue rejects a reply with no dedup id."""
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (200, {"result": "ok:hi", "session_id": "s1"})

        AgentRunner(transport=transport, chat_service=chat_service).process(_input_msg(dedup_id=None))

        [out] = _fetch_output(transport)
        assert out.dedup_id == "m1"

    def test_an_input_with_neither_id_gets_a_reply_with_no_dedup_id(self):
        """No uuid stands in: a random id would stop a redelivered reply from being dropped as a duplicate."""
        assert AgentRunner._reply_dedup_id(QueueMessage(body="{}")) is None
        assert AgentRunner._reply_dedup_id(QueueMessage(body="{}"), "1-0") is None

    def test_error_status_is_forwarded(self):
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (500, {"error": "boom", "session_id": "s1"})

        AgentRunner(transport=transport, chat_service=chat_service).process(_input_msg())

        [out] = _fetch_output(transport)
        assert out.attributes["status_code"] == "500"
        assert json.loads(out.body)["error"] == "boom"

    def test_an_unknown_agent_is_forwarded_as_a_404(self):
        """The queued chat route answers with the status the runner forwards: for an agent the runner does not have,
        the 404 the direct route gives, with the same body."""
        from agentkernel.core.chat_service import ChatService
        from agentkernel.core.runtime import Runtime
        from agentkernel.core.session.in_memory import InMemorySessionStore

        transport = InMemoryTransport()
        message = _input_msg()
        message.body = json.dumps({"prompt": "hi", "session_id": "s1", "agent": "ghost"})

        with Runtime(InMemorySessionStore()):
            AgentRunner(transport=transport, chat_service=ChatService()).process(message)

        [out] = _fetch_output(transport)
        assert out.attributes["status_code"] == "404"
        assert json.loads(out.body) == {"error": "Agent 'ghost' not found", "session_id": "s1"}

    @pytest.mark.parametrize(
        "surface, status, body",
        [
            # A2A and MCP reach the runner through the queue: an agent on `a2a` only still runs for a request from it.
            ("a2a", "200", {"result": "internal", "session_id": "s1"}),
            # The same agent named by a request that entered by the REST API is the unknown agent's 404.
            ("rest", "404", {"error": "Agent 'internal' not found", "session_id": "s1"}),
            # A body with no surface (a messaging integration, a scheduled occurrence) is not governed by surfaces.
            (None, "200", {"result": "internal", "session_id": "s1"}),
        ],
    )
    def test_the_surface_a_queued_body_carries_decides_which_agents_serve_it(self, kept_off_rest, surface, status, body):
        from agentkernel.core.chat_service import ChatService

        transport = InMemoryTransport()
        message = _input_msg()
        queued = {"prompt": "hi", "session_id": "s1", "agent": "internal"}
        message.body = json.dumps(queued if surface is None else {**queued, "surface": surface})

        with kept_off_rest:
            AgentRunner(transport=transport, chat_service=ChatService()).process(message)

        [out] = _fetch_output(transport)
        assert (out.attributes["status_code"], json.loads(out.body)) == (status, body)

    @pytest.mark.parametrize("surface, status", [("mcp", "200"), ("a2a", "404"), ("rest", "404")])
    def test_an_agent_on_mcp_only_runs_for_a_request_from_mcp_alone(self, surface_agent, surface, status):
        from agentkernel.core.chat_service import ChatService
        from agentkernel.core.runtime import Runtime
        from agentkernel.core.session.in_memory import InMemorySessionStore

        runtime = Runtime(InMemorySessionStore())
        runtime.register(surface_agent("tooling", ["mcp"]))
        transport = InMemoryTransport()
        message = _input_msg()
        message.body = json.dumps({"prompt": "hi", "session_id": "s1", "agent": "tooling", "surface": surface})

        with runtime:
            AgentRunner(transport=transport, chat_service=ChatService()).process(message)

        [out] = _fetch_output(transport)
        assert out.attributes["status_code"] == status

    def test_a_queued_rest_request_naming_no_agent_runs_the_first_agent_on_rest(self, kept_off_rest):
        from agentkernel.core.chat_service import ChatService

        transport = InMemoryTransport()
        message = _input_msg()
        message.body = json.dumps({"prompt": "hi", "session_id": "s1", "surface": "rest"})

        with kept_off_rest:
            AgentRunner(transport=transport, chat_service=ChatService()).process(message)

        [out] = _fetch_output(transport)
        assert json.loads(out.body) == {"result": "public", "session_id": "s1"}

    def test_a_labelled_reply_reaches_the_output_queue(self):
        """The riskiest consumer: this is the call site the bare ``json.dumps`` used to raise on.

        A labelled reply puts an object in ``result``, and before the gate the response body went
        to the queue through a plain ``json.dumps`` that a ``datetime`` or ``Decimal`` inside that
        object would have killed — after the agent had already run.
        """
        import datetime
        import decimal

        transport = InMemoryTransport()
        chat_service = MagicMock()
        body = {
            "result": {"version": "v1.0", "at": datetime.datetime(2026, 9, 22, 14, 30), "amount": decimal.Decimal("250.00")},
            "media_type": "application/a2ui+json",
            "session_id": "s1",
        }
        chat_service.process_chat_request.return_value = (200, body)

        AgentRunner(transport=transport, chat_service=chat_service).process(_input_msg())

        [out] = _fetch_output(transport)
        assert json.loads(out.body) == {
            "result": {"version": "v1.0", "at": "2026-09-22T14:30:00", "amount": "250.00"},
            "media_type": "application/a2ui+json",
            "session_id": "s1",
        }

    def test_an_array_payload_reaches_the_output_queue(self):
        """A2UI v0.9.1 is a message sequence, so ``result`` may be a list rather than an object."""
        transport = InMemoryTransport()
        chat_service = MagicMock()
        content = [{"createSurface": {"surfaceId": "s1"}}, {"updateComponents": {}}]
        chat_service.process_chat_request.return_value = (200, {"result": content, "media_type": "application/a2ui+json", "session_id": "s1"})

        AgentRunner(transport=transport, chat_service=chat_service).process(_input_msg())

        [out] = _fetch_output(transport)
        assert json.loads(out.body)["result"] == content

    def test_missing_request_id_raises(self):
        runner = AgentRunner(transport=InMemoryTransport(), chat_service=MagicMock())
        with pytest.raises(ValueError, match="request_id"):
            runner.process(_input_msg(attributes={}))

    def test_permanent_failure_sends_error_body(self, monkeypatch):
        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _FakeCfg))
        transport = InMemoryTransport()

        AgentRunner(transport=transport, chat_service=MagicMock()).on_permanent_failure(_input_msg())

        [out] = _fetch_output(transport)
        assert json.loads(out.body) == {"error": "Failed to process message after 3 retries"}
        assert out.attributes["status_code"] == "500"

    def test_run_rejects_in_memory_transport(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda: "in_memory"))
        with pytest.raises(AKConfigError, match="IOHandler"):
            AgentRunner.run()


class TestRunSignalHandlers:
    @pytest.fixture(autouse=True)
    def _restore_signal_state(self):
        previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        yield
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        ThreadRunner.shutdown_exit_code = 1

    def test_run_installs_graceful_drain_handlers(self, monkeypatch):
        """A standalone runner container is PID 1: run() must install the SIGTERM/SIGINT drain
        handlers itself (IOHandler is not there to do it in the two-process topology)."""

        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _FakeCfg))
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda: "sqs"))
        monkeypatch.setattr(QueueTransportFactory, "create", classmethod(lambda cls: MagicMock()))
        started = []
        monkeypatch.setattr(AgentRunner, "start", lambda self, exit_on_shutdown=True: started.append(exit_on_shutdown))

        AgentRunner.run()

        assert started == [True], "a standalone main keeps the drain-then-exit default"
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        assert signal.getsignal(signal.SIGINT) is handler

        handler(signal.SIGTERM, None)
        assert ThreadRunner.shutdown_event.is_set()
        assert ThreadRunner.shutdown_exit_code == 0


class TestStreamAgentRunner:
    def test_fans_out_chunks_with_dedup_suffix(self, monkeypatch):
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda: "in_memory"))
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_stream_chat_sync.return_value = iter(
            [json.dumps({"delta": "he", "session_id": "s1"}), json.dumps({"done": True, "session_id": "s1"})]
        )

        StreamAgentRunner(transport=transport, chat_service=chat_service).process(_input_msg())

        # Chunks of one session share a group: fetch them one ack at a time (FIFO per group).
        consumer = transport.create_consumer(QueueName.OUTPUT)
        [first] = consumer.fetch(10, 0.5)
        consumer.ack(first)
        [second] = consumer.fetch(10, 0.5)
        assert json.loads(first.body) == {"delta": "he", "session_id": "s1"}
        assert json.loads(second.body) == {"done": True, "session_id": "s1"}
        assert first.dedup_id == "d1-1-0"
        assert second.dedup_id == "d1-1-1"
        assert "status_code" not in first.attributes

    def test_chunks_fall_back_to_the_message_id_without_a_dedup_id(self, monkeypatch):
        """Regression (#1015): every SSE chunk was rejected by the SQS FIFO output queue."""
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda: "in_memory"))
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_stream_chat_sync.return_value = iter(
            [json.dumps({"delta": "he", "session_id": "s1"}), json.dumps({"done": True, "session_id": "s1"})]
        )

        StreamAgentRunner(transport=transport, chat_service=chat_service).process(_input_msg(dedup_id=None))

        consumer = transport.create_consumer(QueueName.OUTPUT)
        [first] = consumer.fetch(10, 0.5)
        consumer.ack(first)
        [second] = consumer.fetch(10, 0.5)
        assert first.dedup_id == "m1-1-0"
        assert second.dedup_id == "m1-1-1"

    def test_user_id_required_on_broker_transport(self, monkeypatch):
        """async + delta chunks over a broker are WebSocket-delivered, so the WS-entered marker
        (the authenticated USER_ID attribute) must be present."""
        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _cfg("async", "delta")))
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda: "kafka"))
        runner = StreamAgentRunner(transport=InMemoryTransport(), chat_service=MagicMock())
        with pytest.raises(ValueError, match="user_id"):
            runner.process(_input_msg(attributes={"request_id": "r1"}))

    def test_rest_sync_delta_needs_no_user_id_on_broker_transport(self, monkeypatch):
        """rest_sync + delta chunks go to the response store for SSE: a REST-entered message
        carries no USER_ID and is valid."""
        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _cfg("rest_sync", "delta")))
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda: "kafka"))
        chat_service = MagicMock()
        chat_service.process_stream_chat_sync.return_value = iter([json.dumps({"delta": "hi"})])
        transport = InMemoryTransport()

        StreamAgentRunner(transport=transport, chat_service=chat_service).process(_input_msg(attributes={"request_id": "r1"}))

        [chunk] = _fetch_output(transport)
        assert json.loads(chunk.body) == {"delta": "hi"}

    def test_permanent_failure_sends_error_chunk(self, monkeypatch):
        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _FakeCfg))
        transport = InMemoryTransport()

        StreamAgentRunner(transport=transport, chat_service=MagicMock()).on_permanent_failure(_input_msg(receive_count=4))

        [out] = _fetch_output(transport)
        chunk = json.loads(out.body)
        assert chunk["done"] is True
        assert "after 3 retries" in chunk["error"]
        assert chunk["session_id"] == "s1"
        assert out.dedup_id == "d1-4-error"


class TestIntegrationTraffic:
    """What the runner does with a messaging-integration message (spec #524 §5)."""

    INTEGRATION_ATTRS = {
        "request_id": "r1",
        "user_id": "u1",
        ATTR_INTEGRATION: "slack",
        "reply_channel": "C9",
        "reply_thread_ts": "111.222",
    }

    def test_the_routing_attribute_and_reply_context_survive_the_hop(self):
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (200, {"result": "hi", "session_id": "s1"})

        AgentRunner(transport=transport, chat_service=chat_service).process(_input_msg(attributes=dict(self.INTEGRATION_ATTRS)))

        [out] = _fetch_output(transport)
        assert out.attributes[ATTR_INTEGRATION] == "slack"
        assert out.attributes["reply_channel"] == "C9"
        assert out.attributes["reply_thread_ts"] == "111.222"
        # The three that were forwarded before still are.
        assert out.attributes["request_id"] == "r1"
        assert out.attributes["user_id"] == "u1"

    def test_unknown_attributes_are_still_dropped(self):
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (200, {"result": "hi", "session_id": "s1"})

        attributes = {**self.INTEGRATION_ATTRS, "internal_note": "not for the output side"}
        AgentRunner(transport=transport, chat_service=chat_service).process(_input_msg(attributes=attributes))

        assert "internal_note" not in _fetch_output(transport)[0].attributes

    def test_a_prebuilt_request_list_reaches_the_chat_service(self):
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (200, {"result": "hi", "session_id": "s1"})
        body = {
            "prompt": "hi",
            "session_id": "s1",
            "requests": [{"type": "text", "prompt": "hi"}, {"type": "attachment_ref", "attachment_id": "att-1"}],
        }
        message = QueueMessage(body=json.dumps(body), attributes=dict(self.INTEGRATION_ATTRS), group_id="s1", dedup_id="d1", message_id="m1")

        AgentRunner(transport=InMemoryTransport(), chat_service=chat_service).process(message)

        requests = chat_service.process_chat_request.call_args.kwargs["requests"]
        assert [type(r).__name__ for r in requests] == ["AgentRequestText", "AgentRequestAttachmentRef"]

    def test_stream_mode_does_not_apply_to_integration_traffic(self, monkeypatch):
        """A messaging platform has no streaming consumer: fanning a reply out per token would
        send one platform message per chunk."""
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda: "in_memory"))
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (200, {"result": "hello", "session_id": "s1"})

        StreamAgentRunner(transport=transport, chat_service=chat_service).process(_input_msg(attributes=dict(self.INTEGRATION_ATTRS)))

        chat_service.process_stream_chat_sync.assert_not_called()
        [out] = _fetch_output(transport)
        assert json.loads(out.body) == {"result": "hello", "session_id": "s1"}
        assert out.attributes["status_code"] == "200"

    def test_stream_permanent_failure_is_shaped_as_an_error_body(self, monkeypatch):
        """The Response Handler's integration branch reads a status and an error body, not a
        StreamChunk, so the failure must take the non-streaming shape too."""
        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _FakeCfg))
        transport = InMemoryTransport()

        StreamAgentRunner(transport=transport, chat_service=MagicMock()).on_permanent_failure(_input_msg(attributes=dict(self.INTEGRATION_ATTRS)))

        [out] = _fetch_output(transport)
        assert json.loads(out.body) == {"error": "Failed to process message after 3 retries"}
        assert out.attributes["status_code"] == "500"
        assert out.attributes[ATTR_INTEGRATION] == "slack"


class TestAPoisonBodyIsRejectedNotAcked:
    """
    `process` rejecting a malformed body is what drives retry -> max_receive_count -> dead-letter.

    Making `prompt` optional for resume-only requests briefly removed the only structural check that
    told a run request from arbitrary JSON: the body validated, failed later on a missing session_id,
    came back as a 400 reply, and the message was acked — so a poison message was swallowed instead
    of dead-lettered. The transport e2e caught it; this pins it where it is cheap to run.
    """

    @staticmethod
    def _msg(body):
        return QueueMessage(
            body=json.dumps(body),
            attributes={"request_id": "r1", "user_id": "u1"},
            group_id="s1",
            dedup_id="d1",
            receive_count=1,
            message_id="m1",
        )

    def test_a_body_that_is_not_a_run_request_raises(self):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentRunner(transport=InMemoryTransport()).process(self._msg({"not_a": "run request"}))

    def test_an_explicitly_empty_prompt_still_validates(self):
        """`{"prompt": ""}` is a run request and must behave exactly as it did before the widening."""
        from agentkernel.core.model import BaseRunRequest

        assert BaseRunRequest.model_validate({"prompt": "", "session_id": "s1"}).prompt == ""

    def test_a_resume_only_body_still_validates(self):
        """The widening's whole purpose: a decision can arrive with no prompt at all."""
        from agentkernel.core.model import BaseRunRequest

        body = {"session_id": "s1", "resume": {"decisions": [{"id": "i1", "status": "approved"}]}}

        assert BaseRunRequest.model_validate(body).resume is not None


class TestAPausedReplyThroughTheQueue:
    """
    A pause must survive the broker with its 202 intact, and stay distinguishable from a deferral.

    `202` means two things since #606 — a scheduled acknowledgement and a paused run — and the only
    thing telling them apart is the `status` key in the body. A client branching on the status code
    alone would treat a question for a human as a booking confirmation, so this is asserted rather
    than assumed.
    """

    @staticmethod
    def _run(reply_body, status, dedup_id="d1"):
        # The transport's queues are process-wide and per-group FIFO, so a previous run's unacked
        # output would block this one. Reset rather than work around it.
        InMemoryTransport.reset()
        transport = InMemoryTransport()
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (status, reply_body)

        AgentRunner(transport=transport, chat_service=chat_service).process(_input_msg(dedup_id=dedup_id))

        [out] = _fetch_output(transport)
        return out

    def test_the_202_survives_the_round_trip(self):
        paused = {"status": "PAUSED", "run_id": "9f2c", "agent": "support", "interruptions": [], "session_id": "s1"}

        out = self._run(paused, 202)

        assert out.attributes["status_code"] == "202"
        assert json.loads(out.body) == paused

    def test_the_interruptions_reach_the_other_side(self):
        """The record stays server-side, but what the human must decide has to travel."""
        paused = {
            "status": "PAUSED",
            "run_id": "9f2c",
            "agent": "support",
            "interruptions": [{"id": "call_abc123", "kind": "tool_call", "tool_name": "issue_refund"}],
            "session_id": "s1",
        }

        out = self._run(paused, 202)

        assert json.loads(out.body)["interruptions"][0]["id"] == "call_abc123"

    def test_a_pause_and_a_deferral_share_the_code_but_not_the_status(self):
        scheduled = {"status": "SCHEDULED", "scheduled_task_id": "74ca19a5", "session_id": "s1"}
        paused = {"status": "PAUSED", "run_id": "9f2c", "agent": "support", "interruptions": [], "session_id": "s1"}

        deferred_out = self._run(scheduled, 202, dedup_id="d-sched")
        paused_out = self._run(paused, 202, dedup_id="d-paused")

        assert deferred_out.attributes["status_code"] == paused_out.attributes["status_code"] == "202"
        assert json.loads(deferred_out.body)["status"] == "SCHEDULED"
        assert json.loads(paused_out.body)["status"] == "PAUSED"
