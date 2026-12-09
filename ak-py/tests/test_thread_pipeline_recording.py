"""Conversation Thread Support on the queue pipeline.

The agent runs on the far side of the input queue, so the thread bracket (pre_run -> run ->
post_run) is split: ThreadRequestHandler records the
user message and marks the message before enqueueing, and AgentRunner appends the reply. These
tests pin both halves and the marker that joins them.
"""

import json
import threading
from unittest.mock import MagicMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from agentkernel.core.base import Agent, Runner
from agentkernel.core.chat_service import ResponseBuilder
from agentkernel.core.config import AKConfig, _ThreadStoreConfig
from agentkernel.core.event import MessageEnd, MessageStart, TextDelta
from agentkernel.core.model import AgentReplyText, AgentRequestText, Principal, ScheduleSpec
from agentkernel.core.runtime import Runtime
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity import AuthenticationError, IdentityProvider, IdentityProviderFactory, RequestAuthenticator
from agentkernel.integration.thread import ConversationThreadManager, ThreadNamingStrategy, ThreadRequestHandler
from agentkernel.integration.thread.model import HITL_MEDIA_TYPE
from agentkernel.integration.thread.store.in_memory import InMemoryThreadStore
from agentkernel.pipeline.agent_runner import AgentRunner, StreamAgentRunner
from agentkernel.pipeline.consumer import ConsumerLoop
from agentkernel.pipeline.envelope import ATTR_THREAD, QueueMessage, QueueName
from agentkernel.pipeline.request_handler import RequestHandler
from agentkernel.pipeline.response_handler import ResponseHandler
from agentkernel.pipeline.response_store.in_memory import InMemoryResponseStore
from agentkernel.pipeline.rest_gateway import RESTGateway
from agentkernel.pipeline.thread_runner import ThreadRunner
from agentkernel.pipeline.transport.base import QueueTransportFactory
from agentkernel.pipeline.transport.in_memory import InMemoryTransport

AGENT_NAME = "thread-pipeline-agent"
CHAT = RequestHandler.CHAT_PATH
MEDIA_TYPE = "application/a2ui+json"


class EchoNaming(ThreadNamingStrategy):
    """Offline naming: the first prompt becomes the thread name, no LLM call."""

    def generate_name(self, prompt: str) -> str:
        return (prompt or "").strip()


class DummyRunner(Runner):
    async def run(self, agent, session, requests):
        prompt = requests[0].prompt if isinstance(requests[0], AgentRequestText) else ""
        return AgentReplyText(response=f"ok:{prompt}")

    async def stream(self, agent, session, requests):
        yield MessageStart(message_id="m-1")
        for token in ("he", "llo"):
            yield TextDelta(message_id="m-1", content=token)
        yield MessageEnd(message_id="m-1")


class DummyAgent(Agent):
    def __init__(self):
        super().__init__(AGENT_NAME, DummyRunner("DummyRunner"))

    def get_description(self) -> str:
        return "Thread pipeline test agent"

    def override_system_prompt(self, prompt):
        pass

    def attach_tool(self, tool):
        pass


@pytest.fixture(autouse=True)
def _reset_state():
    InMemoryTransport.reset()
    InMemoryResponseStore.reset()
    ThreadRunner.shutdown_event.clear()
    yield
    InMemoryTransport.reset()
    InMemoryResponseStore.reset()
    ThreadRunner.shutdown_event.clear()
    ConversationThreadManager.reset()
    AKConfig._reset()


@pytest.fixture
def dummy_agent():
    agent = DummyAgent()
    Runtime.current().register(agent)
    yield agent
    Runtime.current().deregister(agent)


def _configure(monkeypatch, mode=None, message_type=None):
    """Real defaults (in_memory transport) with a fast response-wait budget, then threads on."""
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    if mode:
        monkeypatch.setenv("AK_EXECUTION__MODE", mode)
    else:
        monkeypatch.delenv("AK_EXECUTION__MODE", raising=False)
    if message_type:
        monkeypatch.setenv("AK_EXECUTION__MESSAGE_TYPE", message_type)
    else:
        monkeypatch.delenv("AK_EXECUTION__MESSAGE_TYPE", raising=False)
    monkeypatch.setenv("AK_EXECUTION__RESPONSE_STORE__RETRY_COUNT", "100")
    monkeypatch.setenv("AK_EXECUTION__RESPONSE_STORE__DELAY", "0.05")
    AKConfig._reset()
    return _enable_threads()


def _enable_threads():
    AKConfig.get().thread = _ThreadStoreConfig(type="in_memory")
    ConversationThreadManager.reset()
    ConversationThreadManager.set_naming_strategy(EchoNaming())
    InMemoryThreadStore._threads.clear()
    InMemoryThreadStore._messages.clear()
    return ConversationThreadManager.get()


PRINCIPAL = Principal(subject="u1", provider="static", namespace="static")
OTHER = Principal(subject="u2", provider="static", namespace="static")
TOKENS = {"u1-token": PRINCIPAL, "u2-token": OTHER}


class _Provider(IdentityProvider):
    """One token per test user: the surface, never the client, establishes the principal a thread is keyed on."""

    name = "static"

    async def authenticate(self, credential, context=None):
        principal = TOKENS.get(credential)
        if principal is None:
            raise AuthenticationError("unknown token")
        return principal


@pytest.fixture(autouse=True)
def identity(monkeypatch):
    """Stand the configured identity provider in: the thread handlers require one at construction."""
    provider = _Provider()
    monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: provider))
    return provider


def _client(handler: ThreadRequestHandler | None = None, token: str | None = "u1-token", credentials=None) -> TestClient:
    """The handler's routes behind the identity dependency, as ``RESTAPI`` mounts them; the client sends ``token`` on every request.

    ``credentials`` is the ``CredentialManager`` the dependency keeps each request's credential in (none by default).
    """
    app = FastAPI()
    app.include_router(
        (handler or ThreadRequestHandler()).get_router(), dependencies=[Depends(RequestAuthenticator(_Provider(), credentials).dependency())]
    )
    return TestClient(app, headers={"Authorization": f"Bearer {token}"} if token else {})


def _enqueued(transport=None) -> QueueMessage:
    """The single message the handler put on the input queue."""
    [message] = (transport or InMemoryTransport()).create_consumer(QueueName.INPUT).fetch(10, 0.5)
    return message


def _chat(session_id="s1", prompt="hello", **extra) -> dict:
    return {"prompt": prompt, "session_id": session_id, "agent": AGENT_NAME, **extra}


class TestEdgeRecording:
    def test_user_message_is_recorded_and_the_message_is_marked(self, monkeypatch, dummy_agent):
        manager = _configure(monkeypatch, mode="rest_async")

        response = _client().post(CHAT, json=_chat())

        assert response.status_code == 200
        message = _enqueued()
        # The marker is what tells the runner on the other side that a user message is already
        # recorded and a reply is owed to this thread.
        assert message.attributes[ATTR_THREAD] == "1"
        [recorded] = manager.get_messages("s1").messages
        assert (recorded.role, recorded.content) == ("user", "hello")
        assert manager.get_thread("s1").name == "hello"

    def test_the_plain_request_handler_marks_nothing(self, monkeypatch, dummy_agent):
        _configure(monkeypatch, mode="rest_async")
        app = FastAPI()
        app.include_router(RequestHandler().get_router())

        TestClient(app).post(CHAT, json=_chat())

        # A thread block is configured, but this producer did not record: the runner must not
        # grow a thread nobody opened.
        assert ATTR_THREAD not in _enqueued().attributes
        assert ConversationThreadManager.get().get_thread("s1") is None

    def test_attachments_are_offloaded_before_the_queue(self, monkeypatch, dummy_agent):
        _configure(monkeypatch, mode="rest_async")
        AKConfig.get().multimodal.enabled = True
        AKConfig.get().multimodal.storage_type = "in_memory"

        payload = _chat(images=[{"image_data": "aGVsbG8=", "name": "a.png", "mime_type": "image/png"}])
        assert _client().post(CHAT, json=payload).status_code == 200

        message = _enqueued()
        # The bytes were stored at the edge and replaced by a reference: an attachment must never
        # ride the queue, where a real broker's message-size limit is waiting.
        assert "aGVsbG8=" not in message.body
        body = json.loads(message.body)
        assert body.get("images") is None
        assert [req["type"] for req in body["requests"]] == ["text", "attachment_ref"]

    def test_a_file_a_broker_cannot_carry_leaves_no_thread_behind(self, monkeypatch, dummy_agent):
        """#871: the broker check runs before the recording, so a refused upload opens no thread."""
        manager = _configure(monkeypatch, mode="rest_async")  # multimodal off
        monkeypatch.setattr(QueueTransportFactory, "resolve_type", staticmethod(lambda: "kafka"))
        handler = ThreadRequestHandler()
        handler._transport = InMemoryTransport()
        handler._response_store = InMemoryResponseStore()

        payload = _chat(images=[{"image_data": "aGVsbG8=", "name": "a.png", "mime_type": "image/png"}])
        response = _client(handler).post(CHAT, json=payload)

        assert response.status_code == 400
        assert "multimodal support is disabled" in response.json()["detail"]["error"]
        assert manager.get_thread("s1") is None
        assert InMemoryTransport().create_consumer(QueueName.INPUT).fetch(1, 0.05) == []

    def test_construction_fails_without_an_identity_block(self, monkeypatch):
        """Threads are keyed on the caller, so with nobody able to authenticate the handler is a configuration error (#603)."""
        _configure(monkeypatch, mode="rest_async")
        monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: None))

        with pytest.raises(AKConfigError, match="requires an identity block"):
            ThreadRequestHandler()

    def test_an_anonymous_request_is_rejected_before_any_thread_write(self, monkeypatch, dummy_agent):
        manager = _configure(monkeypatch, mode="rest_async")

        response = _client(token=None).post(CHAT, json={"prompt": "hello", "session_id": "s1", "agent": AGENT_NAME})

        assert response.status_code == 401
        assert response.json()["detail"] == "Authentication required"
        assert manager.get_thread("s1") is None
        assert not InMemoryTransport().create_consumer(QueueName.INPUT).fetch(10, 0.1)

    def test_a_principal_sent_by_the_client_is_rejected_like_an_anonymous_one(self, monkeypatch, dummy_agent):
        """The route overwrites whatever principal the body carries before the recorder reads it (#603)."""
        manager = _configure(monkeypatch, mode="rest_async")
        payload = {"prompt": "hello", "session_id": "s1", "agent": AGENT_NAME, "principal": PRINCIPAL.model_dump(mode="json")}

        response = _client(token=None).post(CHAT, json=payload)

        assert response.status_code == 401
        assert manager.get_thread("s1") is None
        assert not InMemoryTransport().create_consumer(QueueName.INPUT).fetch(10, 0.1)

    def test_a_request_refused_before_any_write_keeps_no_credential(self, monkeypatch, dummy_agent, credential_manager):
        """Nothing was enqueued, so no runner would release the credential the identity dependency kept (#603)."""
        _configure(monkeypatch, mode="rest_async")

        response = _client(credentials=credential_manager).post(CHAT, json=_chat(agent="nobody"))

        assert response.status_code == 404
        assert credential_manager.store._entries == {}

    def test_another_users_thread_is_refused_before_any_write(self, monkeypatch, dummy_agent):
        """A thread is one caller's conversation: a second principal neither appends to it nor enqueues under it (#603)."""
        manager = _configure(monkeypatch, mode="rest_async")
        manager.get_or_create_thread(session_id="s1", user_id="u2", first_prompt="theirs")
        manager.append_message("s1", "user", "theirs")

        response = _client().post(CHAT, json=_chat())

        assert response.status_code == 403
        assert "Thread s1 is not owned by user u1" in response.json()["detail"]["error"]
        assert [m.content for m in manager.get_messages("s1").messages] == ["theirs"]
        assert not InMemoryTransport().create_consumer(QueueName.INPUT).fetch(10, 0.1)

    def test_a_user_id_is_refused_before_any_thread_write(self, monkeypatch, dummy_agent):
        """The runner would refuse it with a stored 400; by then the user message would already be in the thread."""
        manager = _configure(monkeypatch, mode="rest_async")

        response = _client().post(CHAT, json={"prompt": "hello", "session_id": "s1", "agent": AGENT_NAME, "user_id": "u-1"})

        assert response.status_code == 400
        assert "user_id is not a request field" in response.json()["detail"]["error"]
        assert manager.get_thread("s1") is None
        assert not InMemoryTransport().create_consumer(QueueName.INPUT).fetch(10, 0.1)

    def test_an_unavailable_agent_leaves_no_phantom_thread(self, monkeypatch, dummy_agent):
        manager = _configure(monkeypatch, mode="rest_async")

        response = _client().post(CHAT, json=_chat(agent="nope"))

        assert response.status_code == 404
        assert response.json()["detail"] == {"error": "Agent 'nope' not found", "session_id": "s1"}
        assert manager.get_thread("s1") is None
        assert not InMemoryTransport().create_consumer(QueueName.INPUT).fetch(10, 0.1)

    def test_an_agent_kept_off_rest_leaves_no_phantom_thread(self, monkeypatch, kept_off_rest):
        """The edge knows the request entered by the REST API, so an agent the registry knows on another surface is
        refused here like an unknown one, before the user message is recorded or anything is enqueued (#603)."""
        manager = _configure(monkeypatch, mode="rest_async")

        with kept_off_rest:
            response = _client().post(CHAT, json=_chat(agent="internal"))

        assert response.status_code == 404
        assert response.json()["detail"] == {"error": "Agent 'internal' not found", "session_id": "s1"}
        assert manager.get_thread("s1") is None
        assert not InMemoryTransport().create_consumer(QueueName.INPUT).fetch(10, 0.1)

    def test_an_agent_another_process_hosts_off_rest_is_refused_at_the_edge_too(self, monkeypatch, descriptor_only_registry):
        from agentkernel.core.model import AgentDescriptor
        from agentkernel.core.session.in_memory import InMemorySessionStore

        manager = _configure(monkeypatch, mode="rest_async")
        registry = descriptor_only_registry(
            [AgentDescriptor(id="internal", name="internal", surfaces=["a2a"]), AgentDescriptor(id="public", name="public")]
        )

        with Runtime(InMemorySessionStore(), registry=registry):
            client = _client()
            kept_off = client.post(CHAT, json=_chat(agent="internal"))
            served = client.post(CHAT, json=_chat(session_id="s2", agent="public"))

        assert (kept_off.status_code, kept_off.json()["detail"]["error"]) == (404, "Agent 'internal' not found")
        assert manager.get_thread("s1") is None
        # The agent on `rest` is recorded and enqueued, marked as a request that entered by it.
        assert served.status_code == 200
        assert json.loads(_enqueued().body)["surface"] == "rest"

    def test_with_authorization_the_edge_decides_for_the_caller_before_recording(self, monkeypatch, authorization, descriptor_only_registry):
        """The edge hands the caller's principal to the check (#603, iteration 18): u1, granted the agent, is recorded
        and enqueued; u2 gets the unknown agent's 404 for an agent it may not see and a 403 for one it sees."""
        from agentkernel.core.model import AgentDescriptor
        from agentkernel.core.session.in_memory import InMemorySessionStore

        manager = _configure(monkeypatch, mode="rest_async")
        authorization(grants=[{"subjects": ["user:u1"], "agents": ["assistant"], "level": "read"}])
        registry = descriptor_only_registry(
            [AgentDescriptor(id="assistant", name="assistant"), AgentDescriptor(id="status", name="status", visibility="public")]
        )

        with Runtime(InMemorySessionStore(), registry=registry):
            served = _client().post(CHAT, json=_chat(session_id="s-u1", agent="assistant"))
            other = _client(token="u2-token")
            hidden = other.post(CHAT, json=_chat(session_id="s-hidden", agent="assistant"))
            forbidden = other.post(CHAT, json=_chat(session_id="s-forbidden", agent="status"))

        assert served.status_code == 200
        assert (hidden.status_code, hidden.json()["detail"]) == (404, {"error": "Agent 'assistant' not found", "session_id": "s-hidden"})
        assert (forbidden.status_code, forbidden.json()["detail"]) == (
            403,
            {"error": "Principal 'u2' holds no level on agent 'status'", "session_id": "s-forbidden"},
        )
        assert (manager.get_thread("s-hidden"), manager.get_thread("s-forbidden")) == (None, None)
        assert json.loads(_enqueued().body)["session_id"] == "s-u1"

    def test_the_registry_is_asked_once_for_a_request_that_is_recorded(self, monkeypatch, descriptor_only_registry):
        """The pipeline handler this one extends asks before it enqueues (#603, iteration 19). The thread handler has
        already asked, before its first write, so an agent another process hosts costs one store read, not two."""
        from agentkernel.core.model import AgentDescriptor
        from agentkernel.core.session.in_memory import InMemorySessionStore

        _configure(monkeypatch, mode="rest_async")
        reads = []

        class _Counting(descriptor_only_registry):
            def descriptor(self, id):
                reads.append(id)
                return super().descriptor(id)

        with Runtime(InMemorySessionStore(), registry=_Counting([AgentDescriptor(id="assistant", name="assistant")])):
            response = _client().post(CHAT, json=_chat(agent="assistant"))

        assert response.status_code == 200
        assert reads == ["assistant"]

    def test_a_deferred_request_is_asked_about_before_the_queue(self, monkeypatch, descriptor_only_registry):
        # Nothing is recorded for a deferred request, so the recording step asked nothing: the inherited check does.
        from agentkernel.core.model import AgentDescriptor
        from agentkernel.core.session.in_memory import InMemorySessionStore

        manager = _configure(monkeypatch, mode="rest_async")
        schedule = ScheduleSpec(at="2999-01-01T00:00:00Z").model_dump(exclude_none=True)

        with Runtime(InMemorySessionStore(), registry=descriptor_only_registry([AgentDescriptor(id="assistant", name="assistant")])):
            refused = _client().post(CHAT, json=_chat(agent="ghost", schedule=schedule))
            accepted = _client().post(CHAT, json=_chat(session_id="s2", agent="assistant", schedule=schedule))

        assert (refused.status_code, refused.json()["detail"]) == (404, {"error": "Agent 'ghost' not found", "session_id": "s1"})
        assert accepted.status_code == 200
        assert manager.get_thread("s1") is None
        assert json.loads(_enqueued().body)["session_id"] == "s2"

    def test_async_mode_is_rejected_before_any_thread_write(self, monkeypatch, dummy_agent):
        """The route cannot answer in ASYNC mode, so it must refuse before opening the thread."""
        manager = _configure(monkeypatch, mode="async")

        response = _client().post(CHAT, json=_chat())

        assert response.status_code == 400
        assert "/ws" in response.json()["detail"]["error"]
        assert manager.get_thread("s1") is None
        assert not InMemoryTransport().create_consumer(QueueName.INPUT).fetch(10, 0.1)

    def test_async_delta_mode_is_rejected_before_any_thread_write(self, monkeypatch, dummy_agent):
        """Same for async + delta: its chunks go over WebSocket, so this route has nothing to serve."""
        manager = _configure(monkeypatch, mode="async", message_type="delta")

        response = _client().post(CHAT, json=_chat())

        assert response.status_code == 400
        assert "/ws" in response.json()["detail"]["error"]
        assert manager.get_thread("s1") is None
        assert not InMemoryTransport().create_consumer(QueueName.INPUT).fetch(10, 0.1)

    def test_a_deferred_request_records_nothing_and_is_unmarked(self, monkeypatch, dummy_agent):
        manager = _configure(monkeypatch, mode="rest_async")

        payload = _chat(schedule=ScheduleSpec(at="2999-01-01T00:00:00Z").model_dump(exclude_none=True))
        _client().post(CHAT, json=payload)

        # The 202 acknowledgement is not something the agent said, so it is never appended.
        assert ATTR_THREAD not in _enqueued().attributes
        assert manager.get_thread("s1") is None

    def test_a_resume_without_a_prompt_reaches_the_queue(self, monkeypatch, dummy_agent):
        """Unmocked through the inherited route: both guards must let a human-in-the-loop decision through."""
        _configure(monkeypatch, mode="rest_async")
        resume = {"decisions": [{"id": "call_1", "status": "approved"}]}

        response = _client().post(CHAT, json={"session_id": "s1", "agent": AGENT_NAME, "resume": resume})

        assert response.status_code == 200
        message = _enqueued()
        assert message.attributes[ATTR_THREAD] == "1"
        assert json.loads(message.body)["requests"] == [{"type": "resume", **resume}]

    def test_missing_prompt_keeps_the_pipeline_error_shape(self, monkeypatch, dummy_agent):
        _configure(monkeypatch, mode="rest_async")

        response = _client().post(CHAT, json={"prompt": "", "session_id": "s1"})

        assert response.status_code == 400
        assert response.json()["detail"] == {"error": "No prompt provided in the request", "session_id": "s1"}


def _marked_message(session_id="s1", marked=True) -> QueueMessage:
    return QueueMessage(
        body=json.dumps({"prompt": "hello", "session_id": session_id, "agent": AGENT_NAME}),
        attributes={"request_id": "r1", **({ATTR_THREAD: "1"} if marked else {})},
        group_id=session_id,
        dedup_id="d1",
        message_id="m1",
    )


def _open_thread(manager, session_id="s1"):
    manager.get_or_create_thread(session_id=session_id, user_id="u1", group_id=None, name=None, first_prompt="hello")
    manager.append_message(session_id, "user", "hello")


class TestRunnerRecording:
    def _runner(self, status_code=200, result="ok:hello", media_type=None):
        chat_service = MagicMock()
        body = {"result": result, "session_id": "s1"}
        if media_type:
            body["media_type"] = media_type
        chat_service.process_chat_request.return_value = (status_code, body)
        return AgentRunner(transport=InMemoryTransport(), chat_service=chat_service)

    def test_reply_is_appended_for_a_marked_message(self, monkeypatch):
        manager = _configure(monkeypatch)
        _open_thread(manager)

        self._runner().process(_marked_message())

        assert [(m.role, m.content) for m in manager.get_messages("s1").messages] == [("user", "hello"), ("assistant", "ok:hello")]

    def test_an_unlabelled_dict_is_recorded_as_json_not_a_python_repr(self, monkeypatch):
        """A dict reaching the runner without a label is still text, and must not be a Python repr.

        ``str()`` on a dict gives single quotes and ``None`` for null, which is not what a reply
        object records.
        """
        manager = _configure(monkeypatch)
        _open_thread(manager)
        content = {"version": "v1.0", "createSurface": {"surfaceId": "s1", "title": None}}

        self._runner(result=content).process(_marked_message())

        recorded = manager.get_messages("s1").messages[-1]
        assert json.loads(recorded.content) == content
        assert "'" not in recorded.content
        assert recorded.media_type is None

    def test_a_labelled_reply_is_recorded_as_an_object_with_its_label(self, monkeypatch):
        """The label rides in a sibling key of the response body, not on the ``result`` the runner holds.

        Dropping it here is what left replayed history unlabelled while the live reply carried a
        payload (#763), so this is the assertion that pins the queue half of the fix.
        """
        manager = _configure(monkeypatch)
        _open_thread(manager)
        content = {"version": "v1.0", "createSurface": {"surfaceId": "s1", "title": None}}

        self._runner(result=content, media_type=MEDIA_TYPE).process(_marked_message())

        recorded = manager.get_messages("s1").messages[-1]
        assert recorded.content == content
        assert recorded.media_type == MEDIA_TYPE

    def test_a_paused_body_is_recorded_as_the_pause(self, monkeypatch):
        """The runner holds the response body, not the reply — but the body carries the pause keys."""
        manager = _configure(monkeypatch)
        _open_thread(manager)
        body = {
            "result": '{"run_id": "run-1"}',
            "status": "PAUSED",
            "run_id": "run-1",
            "agent": AGENT_NAME,
            "interruptions": [{"id": "i1", "kind": "tool_call", "tool_name": "issue_refund", "arguments": None, "message": None, "payload": None}],
            "session_id": "s1",
        }
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (202, body)

        AgentRunner(transport=InMemoryTransport(), chat_service=chat_service).process(_marked_message())

        pause = manager.get_messages("s1").messages[-1]
        assert (pause.role, pause.media_type) == ("assistant", HITL_MEDIA_TYPE)
        assert pause.content["run_id"] == "run-1"
        assert pause.content["interruptions"][0]["tool_name"] == "issue_refund"

    def test_a_paused_body_records_the_same_bytes_as_the_reply_object(self, monkeypatch):
        """Same pause, two forms: the content comes from the reply model whether the recorder holds the reply or its body."""
        from agentkernel.core.event import PausedInterruption
        from agentkernel.core.model import AgentPausedReplyAny
        from agentkernel.integration.thread.recorder import ThreadRecorder

        manager = _configure(monkeypatch)
        _open_thread(manager)
        reply = AgentPausedReplyAny(
            run_id="run-1", session_id="s1", agent=AGENT_NAME, interruptions=[PausedInterruption(id="i1", kind="tool_call", tool_name="issue_refund")]
        )
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (202, ResponseBuilder.build_response(202, "s1", result=reply)[1])

        AgentRunner(transport=InMemoryTransport(), chat_service=chat_service).process(_marked_message())

        queued = manager.get_messages("s1").messages[-1]
        assert (queued.content, queued.media_type) == ThreadRecorder._as_thread_message(reply)

    def test_an_unmarked_message_records_nothing(self, monkeypatch):
        manager = _configure(monkeypatch)
        _open_thread(manager)

        self._runner().process(_marked_message(marked=False))

        assert [m.role for m in manager.get_messages("s1").messages] == ["user"]

    def test_a_failed_run_records_nothing(self, monkeypatch):
        manager = _configure(monkeypatch)
        _open_thread(manager)

        self._runner(status_code=500, result=None).process(_marked_message())

        assert [m.role for m in manager.get_messages("s1").messages] == ["user"]

    def test_a_thread_store_failure_never_retries_the_run(self, monkeypatch, caplog):
        manager = _configure(monkeypatch)
        _open_thread(manager)
        monkeypatch.setattr(manager, "append_message", MagicMock(side_effect=RuntimeError("store down")))

        with caplog.at_level("ERROR"):
            # Must not raise: the reply is already on the output queue, so a redelivery would run
            # the agent a second time to fix a bookkeeping problem.
            self._runner().process(_marked_message())

        assert "Failed to record the assistant message" in caplog.text

    def test_recording_happens_after_the_reply_is_on_the_output_queue(self, monkeypatch):
        manager = _configure(monkeypatch)
        _open_thread(manager)
        transport = InMemoryTransport()
        order = []
        monkeypatch.setattr(transport, "send", MagicMock(side_effect=lambda *a, **k: order.append("send")))
        monkeypatch.setattr(manager, "append_message", MagicMock(side_effect=lambda *a, **k: order.append("record")))
        chat_service = MagicMock()
        chat_service.process_chat_request.return_value = (200, {"result": "ok:hello", "session_id": "s1"})

        AgentRunner(transport=transport, chat_service=chat_service).process(_marked_message())

        assert order == ["send", "record"]

    def test_a_runner_without_thread_config_warns_instead_of_failing(self, monkeypatch, caplog):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()
        ConversationThreadManager.reset()

        with caplog.at_level("WARNING"):
            self._runner().process(_marked_message())

        assert "no 'thread' config block" in caplog.text


class TestStreamRunnerRecording:
    def _stream_runner(self, chunks):
        chat_service = MagicMock()
        chat_service.process_stream_chat_sync.return_value = [json.dumps(chunk) for chunk in chunks]
        return StreamAgentRunner(transport=InMemoryTransport(), chat_service=chat_service)

    def test_deltas_are_accumulated_into_one_assistant_message(self, monkeypatch):
        manager = _configure(monkeypatch, mode="rest_sync", message_type="delta")
        _open_thread(manager)

        self._stream_runner([{"delta": "he"}, {"delta": "llo"}, {"done": True}]).process(_marked_message())

        # The chunks fan out as separate output messages, so this is the only place the reply
        # exists as one thing.
        assert [(m.role, m.content) for m in manager.get_messages("s1").messages][-1] == ("assistant", "hello")

    def test_a_streamed_pause_is_recorded(self, monkeypatch):
        manager = _configure(monkeypatch, mode="rest_sync", message_type="delta")
        _open_thread(manager)
        event = {"type": "run_paused", "run_id": "run-1", "agent": AGENT_NAME, "interruptions": [{"id": "i1", "kind": "input_required"}]}

        self._stream_runner([{"delta": "Let me check"}, {"event": event}, {"done": True}]).process(_marked_message())

        messages = manager.get_messages("s1").messages
        assert [m.role for m in messages] == ["user", "assistant"]
        assert messages[-1].media_type == HITL_MEDIA_TYPE
        assert messages[-1].content["run_id"] == "run-1"
        assert "Let me check" not in str(messages[-1].content)

    def test_a_stream_that_errors_after_pausing_records_nothing(self, monkeypatch):
        """Same rule on the queue: the pause reported by a run that then failed is not recorded."""
        manager = _configure(monkeypatch, mode="rest_sync", message_type="delta")
        _open_thread(manager)
        event = {"type": "run_paused", "run_id": "run-1", "agent": AGENT_NAME, "interruptions": [{"id": "i1", "kind": "input_required"}]}

        self._stream_runner([{"event": event}, {"error": "session store unavailable", "done": True}]).process(_marked_message())

        assert [m.role for m in manager.get_messages("s1").messages] == ["user"]

    def test_a_halted_stream_records_nothing(self, monkeypatch):
        manager = _configure(monkeypatch, mode="rest_sync", message_type="delta")
        _open_thread(manager)

        self._stream_runner([{"delta": "he"}, {"error": "boom", "done": True}]).process(_marked_message())

        assert [m.role for m in manager.get_messages("s1").messages] == ["user"]

    def test_an_empty_stream_records_no_blank_message(self, monkeypatch):
        manager = _configure(monkeypatch, mode="rest_sync", message_type="delta")
        _open_thread(manager)

        self._stream_runner([{"done": True}]).process(_marked_message())

        assert [m.role for m in manager.get_messages("s1").messages] == ["user"]


class TestMounting:
    def test_a_web_tier_that_knows_no_agent_is_warned_at_startup(self, monkeypatch, caplog):
        """#959: the user message is recorded only for an agent the registry knows, so without them every chat is refused."""
        from agentkernel.core.session.in_memory import InMemorySessionStore

        _configure(monkeypatch)

        # A fresh runtime: agents other tests leave in the global one would hide the warning.
        with Runtime(InMemorySessionStore()), caplog.at_level("WARNING", logger="ak.integration.thread.pipeline"):
            ThreadRequestHandler()

        assert "Conversation thread support is mounted but the agent registry knows no agents" in caplog.text

    def test_a_web_tier_that_knows_its_agents_is_not_warned(self, monkeypatch, caplog, dummy_agent):
        _configure(monkeypatch)

        with caplog.at_level("WARNING", logger="ak.integration.thread.pipeline"):
            ThreadRequestHandler()

        assert "knows no agents" not in caplog.text

    def test_the_thread_handler_replaces_the_pipeline_chat_route(self, monkeypatch):
        """One chat route, not two: a second registration of POST /api/v1/chat would be shadowed."""
        captured = {}
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()
        _enable_threads()
        monkeypatch.setattr(
            "agentkernel.api.http.RESTAPI.build_app",
            classmethod(lambda cls, handlers=None: captured.update(handlers=handlers) or MagicMock()),
        )
        monkeypatch.setattr("agentkernel.pipeline.rest_gateway.uvicorn.Server", MagicMock())
        monkeypatch.setattr(RESTGateway, "_install_signal_handlers", classmethod(lambda cls, server: None))
        monkeypatch.setattr(ThreadRunner, "run", staticmethod(lambda tasks, max_workers=None, exit_on_shutdown=True: None))

        RESTGateway.run(request_handler=ThreadRequestHandler())

        [handler] = captured["handlers"]
        assert isinstance(handler, ThreadRequestHandler)

    def test_a_handler_that_does_not_enqueue_is_refused(self, monkeypatch):
        """A chat-route handler that does not enqueue would answer every request while the runner idles."""
        from fastapi import APIRouter

        from agentkernel.api.handler import RESTRequestHandler

        class _NotAProducer(RESTRequestHandler):
            def get_router(self) -> APIRouter:
                return APIRouter()

        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()
        _enable_threads()
        # Stubbed so a regression fails the raises check instead of booting a server and hanging.
        monkeypatch.setattr("agentkernel.api.http.RESTAPI.build_app", classmethod(lambda cls, handlers=None: MagicMock()))
        monkeypatch.setattr("agentkernel.pipeline.rest_gateway.uvicorn.Server", MagicMock())
        monkeypatch.setattr(RESTGateway, "_install_signal_handlers", classmethod(lambda cls, server: None))
        monkeypatch.setattr(ThreadRunner, "run", staticmethod(lambda tasks, max_workers=None, exit_on_shutdown=True: None))

        with pytest.raises(AKConfigError, match="not a pipeline RequestHandler"):
            RESTGateway.run(request_handler=_NotAProducer())


class TestEndToEnd:
    @pytest.fixture
    def workers(self):
        threads = []
        transport = InMemoryTransport()
        for component, queue in ((AgentRunner(transport=transport), QueueName.INPUT), (ResponseHandler(transport=transport), QueueName.OUTPUT)):
            loop = ConsumerLoop(
                process=component.process,
                on_permanent_failure=component.on_permanent_failure,
                max_receive_count=3,
                num_consumers=1,
                batch_size=10,
                consumer_factory=lambda q=queue: transport.create_consumer(q),
                thread_name_prefix="thread-e2e",
                wait_seconds=0.05,
            )
            thread = threading.Thread(target=loop._consumer_loop, daemon=True)
            thread.start()
            threads.append(thread)
        yield
        ThreadRunner.shutdown_event.set()
        for thread in threads:
            thread.join(timeout=2)

    def test_both_sides_of_the_exchange_are_readable_from_the_thread_routes(self, monkeypatch, dummy_agent, workers):
        _configure(monkeypatch, mode="rest_sync")
        client = _client()

        response = client.post(CHAT, json=_chat())

        assert response.json() == {"result": "ok:hello", "session_id": "s1"}
        thread = client.get("/api/v1/threads/s1").json()
        assert [(m["role"], m["content"]) for m in thread["messages"]] == [("user", "hello"), ("assistant", "ok:hello")]
