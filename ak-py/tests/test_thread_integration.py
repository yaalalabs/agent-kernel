import datetime
import decimal
import threading
from unittest.mock import MagicMock

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agentkernel.core.base import Agent, Runner
from agentkernel.core.config import AKConfig, _ThreadStoreConfig
from agentkernel.core.model import (
    AgentReplyAny,
    AgentReplyText,
    AgentRequestText,
    BaseRunRequest,
    ExecutionMode,
    Principal,
    ScheduleSpec,
    StreamChunk,
)
from agentkernel.core.runtime import Runtime
from agentkernel.core.util.error_util import GatewayError
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity import AuthenticationError, IdentityProvider, IdentityProviderFactory, RequestAuthenticator
from agentkernel.integration.thread import (
    AgentThreadRequestHandler,
    ConversationThreadManager,
    ThreadAttachment,
    ThreadMessage,
    ThreadNamingStrategy,
    ThreadRecorder,
)
from agentkernel.integration.thread.model import HITL_MEDIA_TYPE
from agentkernel.integration.thread.store.in_memory import InMemoryThreadStore

MEDIA_TYPE = "application/a2ui+json"


def _principal(subject: str) -> Principal:
    return Principal(subject=subject, provider="static", namespace="static")


U1 = _principal("u1")
ALICE = _principal("alice")
BOB = _principal("bob")
TOKENS = {"alice-token": ALICE, "bob-token": BOB}
AUTH = {"Authorization": "Bearer alice-token"}
BOB_AUTH = {"Authorization": "Bearer bob-token"}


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


def _client(handler: AgentThreadRequestHandler, credentials=None) -> TestClient:
    """The handler's routes behind the identity dependency, as ``RESTAPI`` mounts them, keeping each request's credential
    in ``credentials`` (a ``CredentialManager``) when one is given."""
    app = FastAPI()
    app.include_router(handler.get_router(), dependencies=[Depends(RequestAuthenticator(_Provider(), credentials).dependency())])
    return TestClient(app)


class EchoNaming(ThreadNamingStrategy):
    """Offline test strategy: the first prompt becomes the name, no LLM call."""

    def generate_name(self, prompt: str) -> str:
        return (prompt or "").strip()


class DummyRunner(Runner):
    async def run(self, agent, session, requests):
        prompt = requests[0].prompt if isinstance(requests[0], AgentRequestText) else ""
        return AgentReplyText(response=f"ok:{prompt}")

    async def stream(self, agent, session, requests):
        raise NotImplementedError()
        yield


class DummyAgent(Agent):
    def __init__(self, name="thread-test-agent"):
        super().__init__(name, DummyRunner("DummyRunner"))

    def get_description(self) -> str:
        return "Test agent"

    def override_system_prompt(self, prompt):
        pass

    def attach_tool(self, tool):
        pass


class FakeChatService:
    """Stands in for the ChatService core on the handler's chat routes."""

    def __init__(self, reply=None, chunks=None):
        self.reply = reply if reply is not None else AgentReplyText(response="agent says hi")
        self.chunks = chunks or []
        self.calls = []

    async def execute(self, req, requests=None):
        self.calls.append((req, requests))
        return self.reply, req.session_id

    async def execute_stream(self, req, requests=None):
        self.calls.append((req, requests))

        async def _gen():
            for chunk in self.chunks:
                yield chunk

        return _gen()


@pytest.fixture
def thread_enabled():
    """Enable thread support with the in-memory store for the duration of a test."""
    AKConfig.get().thread = _ThreadStoreConfig(type="in_memory")
    ConversationThreadManager.reset()
    ConversationThreadManager.set_naming_strategy(EchoNaming())
    InMemoryThreadStore._threads.clear()
    InMemoryThreadStore._messages.clear()
    yield ConversationThreadManager.get()
    AKConfig.get().thread = None
    ConversationThreadManager.reset()
    InMemoryThreadStore._threads.clear()
    InMemoryThreadStore._messages.clear()


@pytest.fixture
def registered_agent():
    agent = DummyAgent()
    Runtime.current().register(agent)
    yield agent
    Runtime.current().deregister(agent)


class TestThreadRecorder:
    @pytest.mark.parametrize("principal", [None, Principal.anonymous()])
    def test_an_anonymous_request_is_refused_with_exact_message(self, principal):
        manager = MagicMock()
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=principal)
        with pytest.raises(PermissionError, match="thread support requires an authenticated principal"):
            recorder.pre_run(req, [AgentRequestText(prompt="hi")])
        manager.get_or_create_thread.assert_not_called()

    def test_a_foreign_thread_is_refused_before_any_attachment_is_written(self):
        """Spec 8.10: refused before any write, so another user's session_id never receives this request's bytes (#603 review)."""
        manager = MagicMock()
        manager.get_thread.side_effect = PermissionError("Thread s1 is not owned by user u1")
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=U1)

        with pytest.raises(PermissionError, match="not owned"):
            recorder.pre_run(req, [AgentRequestText(prompt="hi")])

        manager.get_thread.assert_called_once_with("s1", user_id="u1")
        manager.store_attachments.assert_not_called()
        manager.get_or_create_thread.assert_not_called()

    def test_a_thread_another_user_created_first_keeps_none_of_this_turn(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A create lost to a concurrent first request by another user: its files are deleted, nothing is appended."""
        manager = MagicMock()
        attachments = [ThreadAttachment(attachment_id="att-1", name="a.png", mime_type="image/png")]
        manager.store_attachments.return_value = ([AgentRequestText(prompt="hi")], attachments)
        manager.get_or_create_thread.side_effect = PermissionError("Thread s1 is not owned by user u1")
        storage = MagicMock()
        monkeypatch.setattr("agentkernel.integration.thread.recorder.AttachmentStorageManager", storage)

        with pytest.raises(PermissionError, match="not owned"):
            ThreadRecorder(manager).pre_run(BaseRunRequest(prompt="hi", session_id="s1", principal=U1), [AgentRequestText(prompt="hi")])

        storage.assert_called_once_with("s1")
        storage.return_value.delete_attachments.assert_called_once_with(["att-1"])
        manager.append_message.assert_not_called()

    def test_store_attachments_rejection_fires_before_thread_creation(self):
        manager = MagicMock()
        manager.store_attachments.side_effect = ValueError("attachments need multimodal")
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=U1)

        with pytest.raises(ValueError, match="multimodal"):
            recorder.pre_run(req, [AgentRequestText(prompt="hi")])

        manager.get_or_create_thread.assert_not_called()
        manager.append_message.assert_not_called()

    def test_pre_run_appends_user_message_and_returns_rebuilt_requests(self):
        manager = MagicMock()
        rebuilt, attachments = [AgentRequestText(prompt="hi")], ["att-ref"]
        manager.store_attachments.return_value = (rebuilt, attachments)
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=U1, group_id="g1", thread_name="Chat")

        out_requests, out_attachments = recorder.pre_run(req, [AgentRequestText(prompt="hi")])

        assert out_requests is rebuilt
        assert out_attachments is attachments
        manager.get_or_create_thread.assert_called_once_with(session_id="s1", user_id="u1", group_id="g1", name="Chat", first_prompt="hi")
        manager.append_message.assert_called_once_with("s1", "user", "hi", attachments=attachments, media_type=None)

    def test_post_run_appends_assistant_message(self):
        manager = MagicMock()
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=U1)

        recorder.post_run(req, AgentReplyText(response="agent says hi"))

        manager.append_message.assert_called_once_with("s1", "assistant", "agent says hi", media_type=None)


class TestAgentThreadRequestHandler:
    def test_construction_fails_fast_without_thread_config(self):
        AKConfig.get().thread = None
        ConversationThreadManager.reset()
        with pytest.raises(ValueError, match="thread"):
            AgentThreadRequestHandler()

    def test_construction_fails_without_an_identity_block(self, thread_enabled, monkeypatch):
        """Threads are keyed on the caller, so with nobody able to authenticate the handler is a configuration error (#603)."""
        monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: None))

        with pytest.raises(AKConfigError, match="requires an identity block"):
            AgentThreadRequestHandler()

    def test_router_serves_chat_and_read_routes(self, thread_enabled):
        handler = AgentThreadRequestHandler()
        app = FastAPI()
        app.include_router(handler.get_router())
        paths = set(TestClient(app).get("/openapi.json").json()["paths"].keys())
        assert {"/api/v1/agents", "/api/v1/chat", "/api/v1/chat-multipart", "/api/v1/threads", "/api/v1/threads/{session_id}"} <= paths

    @pytest.mark.asyncio
    async def test_chat_records_user_and_assistant_messages(self, thread_enabled, registered_agent):
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()

        body = await handler._run_with_recording(BaseRunRequest(prompt="hi there", session_id="s1", principal=U1, agent=registered_agent.name))

        assert body == {"result": "agent says hi", "session_id": "s1"}
        messages = thread_enabled.get_messages("s1").messages
        assert [(m.role, m.content) for m in messages] == [("user", "hi there"), ("assistant", "agent says hi")]

    @pytest.mark.asyncio
    async def test_pre_run_runs_off_the_event_loop(
        self, thread_enabled: ConversationThreadManager, registered_agent: DummyAgent, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # pre_run names the thread with a blocking LLM call (and, with cost on, key provisioning and a retry sleep).
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()
        original, threads = handler._recorder.pre_run, []
        monkeypatch.setattr(handler._recorder, "pre_run", lambda *a: threads.append(threading.get_ident()) or original(*a))

        await handler._run_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1, agent=registered_agent.name))

        assert threads and threads[0] != threading.get_ident()

    @pytest.mark.asyncio
    async def test_a_gateway_refusal_keeps_its_status_and_records_no_assistant_message(self, thread_enabled, registered_agent):
        """#954: the gateway's status and message reach the caller; nothing the agent never said is recorded."""

        class RefusingChatService(FakeChatService):
            async def execute(self, req, requests=None):
                raise GatewayError(429, "Budget exceeded for this key")

        handler = AgentThreadRequestHandler()
        handler.chat_service = RefusingChatService()

        with pytest.raises(HTTPException) as exc:
            await handler._run_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1, agent=registered_agent.name))

        assert exc.value.status_code == 429
        assert exc.value.detail["error"] == "Budget exceeded for this key"
        assert [m.role for m in thread_enabled.get_messages("s1").messages] == ["user"]

    @pytest.mark.asyncio
    async def test_another_users_thread_is_refused_with_403_and_left_untouched(self, thread_enabled, registered_agent):
        """A thread is one caller's conversation: a second principal neither appends to it nor runs the agent in it (#603)."""
        thread_enabled.get_or_create_thread("s1", "bob", first_prompt="bob's chat")
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()

        with pytest.raises(HTTPException) as exc:
            await handler._run_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1, agent=registered_agent.name))

        assert exc.value.status_code == 403
        assert "Thread s1 is not owned by user u1" in exc.value.detail["error"]
        assert thread_enabled.get_messages("s1").messages == []
        assert handler.chat_service.calls == []

    @pytest.mark.asyncio
    async def test_no_agent_precheck_leaves_no_phantom_thread(self, thread_enabled):
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()

        with pytest.raises(HTTPException) as exc:
            await handler._run_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1, agent="no-such-agent"))

        assert exc.value.status_code == 404
        assert exc.value.detail == {"error": "Agent 'no-such-agent' not found", "session_id": "s1"}
        assert thread_enabled.get_thread("s1") is None
        assert handler.chat_service.calls == []

    @pytest.mark.asyncio
    async def test_a_request_naming_no_agent_while_none_is_hosted_stays_a_400(self, thread_enabled):
        from agentkernel.core.session.in_memory import InMemorySessionStore

        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()

        with Runtime(InMemorySessionStore()):
            with pytest.raises(HTTPException) as exc:
                await handler._run_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1))

        assert exc.value.status_code == 400
        assert exc.value.detail["error"] == "No agent available"
        assert thread_enabled.get_thread("s1") is None

    @pytest.mark.asyncio
    async def test_an_agent_another_process_hosts_is_refused_before_any_thread_write(self, thread_enabled, descriptor_only_registry):
        """This handler runs the agent itself: one a shared registry only knows could never be selected here, so
        its user message must not be recorded first (#603)."""
        from agentkernel.core.model import AgentDescriptor
        from agentkernel.core.runtime import Runtime
        from agentkernel.core.session.in_memory import InMemorySessionStore

        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()
        registry = descriptor_only_registry([AgentDescriptor(id="billing", name="billing")])

        with Runtime(InMemorySessionStore(), registry=registry):
            with pytest.raises(HTTPException) as exc:
                await handler._run_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1, agent="billing"))

        # The answer an unknown agent gets: this process cannot serve the name, and says no more about it.
        assert exc.value.status_code == 404
        assert exc.value.detail["error"] == "Agent 'billing' not found"
        assert thread_enabled.get_thread("s1") is None
        assert handler.chat_service.calls == []

    @pytest.mark.asyncio
    async def test_stream_accumulates_deltas_into_assistant_message(self, thread_enabled, registered_agent):
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(chunks=[StreamChunk(delta="Hel"), StreamChunk(delta="lo!"), StreamChunk(done=True)])

        gen = await handler._stream_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1, agent=registered_agent.name))
        frames = [frame async for frame in gen]

        assert all(frame.startswith("data: ") for frame in frames)
        messages = thread_enabled.get_messages("s1").messages
        assert [(m.role, m.content) for m in messages] == [("user", "hi"), ("assistant", "Hello!")]

    @pytest.mark.asyncio
    async def test_stream_error_chunk_records_no_assistant_message(self, thread_enabled, registered_agent):
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(chunks=[StreamChunk(error="blocked by guardrail", done=True)])

        gen = await handler._stream_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1, agent=registered_agent.name))
        _ = [frame async for frame in gen]

        messages = thread_enabled.get_messages("s1").messages
        assert [(m.role,) for m in messages] == [("user",)]

    @pytest.mark.asyncio
    async def test_a_streamed_run_that_pauses_records_the_pause(self, thread_enabled, registered_agent):
        """astream carries no reply, so the pause is rebuilt from the terminal RunPaused event."""
        from agentkernel.core.event import PausedInterruption, RunPaused

        event = RunPaused(
            run_id="run-1",
            agent=registered_agent.name,
            interruptions=[PausedInterruption(id="i1", kind="input_required", payload={"question": "which card?"})],
        )
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(chunks=[StreamChunk(event=event), StreamChunk(done=True)])

        gen = await handler._stream_with_recording(BaseRunRequest(prompt="refund it", session_id="s1", principal=U1, agent=registered_agent.name))
        _ = [frame async for frame in gen]

        pause = thread_enabled.get_messages("s1").messages[1]
        assert (pause.role, pause.media_type) == ("assistant", HITL_MEDIA_TYPE)
        assert pause.content == {
            "run_id": "run-1",
            "session_id": "s1",
            "agent": registered_agent.name,
            "interruptions": [
                {"id": "i1", "kind": "input_required", "tool_name": None, "arguments": None, "message": None, "payload": {"question": "which card?"}}
            ],
            "answer_together": False,
        }

    @pytest.mark.asyncio
    async def test_a_stream_that_errors_after_pausing_records_nothing(self, thread_enabled, registered_agent):
        """The pause the client saw was never persisted, so recording it would be unanswerable.

        `ChatService.execute_stream` yields a failure raised after the pause as an error chunk rather
        than letting it propagate — the session store in `Runtime.stream`'s tail is the realistic one
        — so the recorder sees a pause and an error in the same stream.
        """
        from agentkernel.core.event import PausedInterruption, RunPaused

        event = RunPaused(run_id="run-1", agent=registered_agent.name, interruptions=[PausedInterruption(id="i1", kind="tool_call")])
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(chunks=[StreamChunk(event=event), StreamChunk(error="session store unavailable", done=True)])

        gen = await handler._stream_with_recording(BaseRunRequest(prompt="refund it", session_id="s1", principal=U1, agent=registered_agent.name))
        _ = [frame async for frame in gen]

        assert [m.role for m in thread_enabled.get_messages("s1").messages] == ["user"]

    @pytest.mark.asyncio
    async def test_text_streamed_before_a_pause_is_not_recorded_beside_it(self, thread_enabled, registered_agent):
        """Parity: the non-streaming path returns the pause, never the partial message before it."""
        from agentkernel.core.event import PausedInterruption, RunPaused

        event = RunPaused(run_id="run-1", agent=registered_agent.name, interruptions=[PausedInterruption(id="i1", kind="tool_call")])
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(chunks=[StreamChunk(delta="Let me check"), StreamChunk(event=event), StreamChunk(done=True)])

        gen = await handler._stream_with_recording(BaseRunRequest(prompt="refund it", session_id="s1", principal=U1, agent=registered_agent.name))
        _ = [frame async for frame in gen]

        messages = thread_enabled.get_messages("s1").messages
        assert [m.role for m in messages] == ["user", "assistant"]
        assert messages[1].media_type == HITL_MEDIA_TYPE
        assert "Let me check" not in str(messages[1].content)

    @pytest.mark.asyncio
    async def test_scheduled_request_is_acknowledged_without_recording(self, thread_enabled, registered_agent):
        # A deferred request is not a conversation turn: the thread and its messages belong to the
        # occurrence that eventually runs, so nothing is recorded at creation time.
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(reply=AgentReplyAny(content={"status": "SCHEDULED", "scheduled_task_id": "t1", "session_id": "s1"}))
        req = BaseRunRequest(
            prompt="send the weekly report",
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            schedule=ScheduleSpec(at="2030-06-01T09:00:00"),
        )

        response = await handler._run_with_recording(req)

        assert isinstance(response, JSONResponse)
        assert response.status_code == 202
        assert thread_enabled.get_thread("s1") is None
        # Called without prebuilt requests: the recorder's pre_run never ran.
        assert handler.chat_service.calls[0][1] is None

    @pytest.mark.asyncio
    async def test_scheduled_stream_frames_the_acknowledgement_without_recording(self, thread_enabled, registered_agent):
        handler = AgentThreadRequestHandler()
        ack = AgentReplyAny(content={"status": "SCHEDULED", "scheduled_task_id": "t1", "session_id": "s1"})
        handler.chat_service = FakeChatService(chunks=[StreamChunk(delta=str(ack), done=True)])
        req = BaseRunRequest(
            prompt="send the weekly report",
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            schedule=ScheduleSpec(at="2030-06-01T09:00:00"),
        )

        frames = [frame async for frame in await handler._stream_with_recording(req)]

        assert len(frames) == 1
        assert "SCHEDULED" in frames[0]
        assert thread_enabled.get_thread("s1") is None

    @pytest.mark.asyncio
    async def test_empty_stream_records_no_assistant_message(self, thread_enabled, registered_agent):
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(chunks=[StreamChunk(done=True)])

        gen = await handler._stream_with_recording(BaseRunRequest(prompt="hi", session_id="s1", principal=U1, agent=registered_agent.name))
        _ = [frame async for frame in gen]

        messages = thread_enabled.get_messages("s1").messages
        assert [(m.role,) for m in messages] == [("user",)]


def _request(principal: Principal | None = U1) -> Request:
    """A request for calling a route method directly, carrying what the identity dependency puts on its state."""
    return Request({"type": "http", "headers": [], "state": {"principal": principal}})


class TestEndToEnd:
    def test_an_unknown_agent_is_404_on_the_chat_route_with_no_thread_written(self, thread_enabled):
        client = _client(AgentThreadRequestHandler())

        resp = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-ghost", "agent": "ghost"}, headers=AUTH)

        assert resp.status_code == 404
        assert resp.json()["detail"] == {"error": "Agent 'ghost' not found", "session_id": "s-ghost"}
        assert client.get("/api/v1/threads/s-ghost", headers=AUTH).status_code == 404

    @pytest.mark.parametrize("route", ["json", "multipart"])
    def test_an_unknown_agent_is_404_before_the_stream_opens(self, thread_enabled, monkeypatch, route):
        from agentkernel.core.config import _ExecutionConfig
        from agentkernel.core.model import ExecutionMode

        monkeypatch.setattr(AKConfig.get(), "execution", _ExecutionConfig(mode=ExecutionMode.REST_STREAMING))
        client = _client(AgentThreadRequestHandler())
        fields = {"prompt": "hello", "session_id": "s-ghost", "agent": "ghost"}

        if route == "json":
            resp = client.post("/api/v1/chat", json=fields, headers=AUTH)
        else:
            resp = client.post("/api/v1/chat-multipart", data=fields, headers=AUTH)

        assert resp.status_code == 404
        assert resp.json()["detail"] == "Agent 'ghost' not found"
        assert client.get("/api/v1/threads/s-ghost", headers=AUTH).status_code == 404

    @pytest.mark.parametrize("mode", [ExecutionMode.REST, ExecutionMode.REST_STREAMING])
    def test_an_unknown_agent_keeps_no_credential(self, thread_enabled, monkeypatch, credential_manager, mode):
        """The agent never ran, so nothing but the route would release what the identity dependency kept (#603)."""
        from agentkernel.core.config import _ExecutionConfig

        monkeypatch.setattr(AKConfig.get(), "execution", _ExecutionConfig(mode=mode))
        client = _client(AgentThreadRequestHandler(), credentials=credential_manager)

        resp = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-ghost", "agent": "ghost"}, headers=AUTH)

        assert resp.status_code == 404
        assert credential_manager.store._entries == {}

    def test_an_agent_kept_off_rest_is_404_with_no_thread_written(self, thread_enabled, kept_off_rest):
        """`surfaces` governs the thread chat route too (#603, design refinement 13): the unknown agent's answer,
        refused before the user message is recorded."""
        with kept_off_rest:
            client = _client(AgentThreadRequestHandler())
            resp = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-off", "agent": "internal"}, headers=AUTH)

        assert resp.status_code == 404
        assert resp.json()["detail"] == {"error": "Agent 'internal' not found", "session_id": "s-off"}
        assert client.get("/api/v1/threads/s-off", headers=AUTH).status_code == 404

    @pytest.mark.parametrize("route", ["json", "multipart"])
    def test_an_agent_kept_off_rest_is_404_before_the_stream_opens(self, thread_enabled, kept_off_rest, monkeypatch, route):
        from agentkernel.core.config import _ExecutionConfig
        from agentkernel.core.model import ExecutionMode

        monkeypatch.setattr(AKConfig.get(), "execution", _ExecutionConfig(mode=ExecutionMode.REST_STREAMING))
        fields = {"prompt": "hello", "session_id": "s-off", "agent": "internal"}

        with kept_off_rest:
            client = _client(AgentThreadRequestHandler())
            if route == "json":
                resp = client.post("/api/v1/chat", json=fields, headers=AUTH)
            else:
                resp = client.post("/api/v1/chat-multipart", data=fields, headers=AUTH)

        assert resp.status_code == 404
        assert resp.json()["detail"] == "Agent 'internal' not found"
        assert client.get("/api/v1/threads/s-off", headers=AUTH).status_code == 404

    @pytest.mark.parametrize("route", ["json", "multipart"])
    def test_a_thread_chat_naming_no_agent_runs_the_first_agent_on_rest(self, thread_enabled, kept_off_rest, route):
        fields = {"prompt": "hello", "session_id": "s-default"}

        with kept_off_rest:
            client = _client(AgentThreadRequestHandler())
            if route == "json":
                resp = client.post("/api/v1/chat", json=fields, headers=AUTH)
            else:
                resp = client.post("/api/v1/chat-multipart", data=fields, headers=AUTH)

        assert resp.json() == {"result": "public", "session_id": "s-default"}
        recorded = client.get("/api/v1/threads/s-default", headers=AUTH).json()["messages"]
        assert [(message["role"], message["content"]) for message in recorded] == [("user", "hello"), ("assistant", "public")]

    @staticmethod
    def _gated_runtime(surface_agent) -> Runtime:
        """`assistant` is private and granted to alice; `status` is public and granted to nobody."""
        from agentkernel.core.session.in_memory import InMemorySessionStore

        runtime = Runtime(InMemorySessionStore())
        runtime.register(surface_agent("assistant"))
        status = surface_agent("status")
        status._set_descriptor(status.descriptor.model_copy(update={"visibility": "public"}))
        runtime.register(status)
        return runtime

    def test_with_authorization_the_chat_is_decided_for_its_caller_before_any_thread_write(self, thread_enabled, authorization, surface_agent):
        """The pre-check is handed the caller's principal (#603, iteration 18): alice runs and is recorded; bob gets
        the unknown agent's 404 for an agent he may not see, a 403 for one he sees, and no thread either way."""
        authorization(grants=[{"subjects": ["user:alice"], "agents": ["assistant"], "level": "read"}])

        with self._gated_runtime(surface_agent):
            client = _client(AgentThreadRequestHandler())
            served = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-alice", "agent": "assistant"}, headers=AUTH)
            hidden = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-hidden", "agent": "assistant"}, headers=BOB_AUTH)
            forbidden = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-forbidden", "agent": "status"}, headers=BOB_AUTH)

        assert served.json() == {"result": "assistant", "session_id": "s-alice"}
        assert (hidden.status_code, hidden.json()["detail"]) == (404, {"error": "Agent 'assistant' not found", "session_id": "s-hidden"})
        assert (forbidden.status_code, forbidden.json()["detail"]) == (
            403,
            {"error": "Principal 'bob' holds no level on agent 'status'", "session_id": "s-forbidden"},
        )
        assert [client.get(f"/api/v1/threads/{session}", headers=BOB_AUTH).status_code for session in ("s-hidden", "s-forbidden")] == [404, 404]
        assert len(client.get("/api/v1/threads/s-alice", headers=AUTH).json()["messages"]) == 2

    def test_with_authorization_a_refused_stream_never_opens(self, thread_enabled, authorization, surface_agent, monkeypatch):
        from agentkernel.core.config import _ExecutionConfig
        from agentkernel.core.model import ExecutionMode

        monkeypatch.setattr(AKConfig.get(), "execution", _ExecutionConfig(mode=ExecutionMode.REST_STREAMING))
        authorization(grants=[{"subjects": ["user:alice"], "agents": ["assistant"], "level": "read"}])

        with self._gated_runtime(surface_agent):
            client = _client(AgentThreadRequestHandler())
            hidden = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-hidden", "agent": "assistant"}, headers=BOB_AUTH)
            forbidden = client.post(
                "/api/v1/chat-multipart", data={"prompt": "hello", "session_id": "s-forbidden", "agent": "status"}, headers=BOB_AUTH
            )

        assert (hidden.status_code, hidden.json()["detail"]) == (404, "Agent 'assistant' not found")
        assert (forbidden.status_code, forbidden.json()["detail"]) == (403, "Principal 'bob' holds no level on agent 'status'")
        assert client.get("/api/v1/threads/s-hidden", headers=BOB_AUTH).status_code == 404

    def test_an_anonymous_chat_is_401_before_any_thread_write(self, thread_enabled, registered_agent):
        """The chat route refuses a request nothing authenticated before the recorder runs (#603)."""
        client = _client(AgentThreadRequestHandler())

        resp = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-anon", "agent": registered_agent.name})

        assert resp.status_code == 401
        assert resp.json()["detail"] == "Authentication required"
        assert client.get("/api/v1/threads/s-anon", headers=AUTH).status_code == 404

    def test_a_principal_sent_by_the_client_is_not_honoured(self, thread_enabled, registered_agent):
        """The surface establishes the caller, whatever the body claims (#603)."""
        client = _client(AgentThreadRequestHandler())

        resp = client.post(
            "/api/v1/chat",
            json={"prompt": "hello", "session_id": "s-forged", "agent": registered_agent.name, "principal": ALICE.model_dump(mode="json")},
        )

        assert resp.status_code == 401
        assert client.get("/api/v1/threads/s-forged", headers=AUTH).status_code == 404

    def test_a_user_id_in_the_body_is_refused_before_any_thread_write(self, thread_enabled, registered_agent):
        """The refusal has to run before the recorder: a 400 after it would leave an unanswered user turn."""
        client = _client(AgentThreadRequestHandler())

        resp = client.post(
            "/api/v1/chat", json={"prompt": "hello", "session_id": "s-uid", "agent": registered_agent.name, "user_id": "u-1"}, headers=AUTH
        )

        assert resp.status_code == 400
        assert "user_id is not a request field" in resp.json()["detail"]["error"]
        assert client.get("/api/v1/threads/s-uid", headers=AUTH).status_code == 404

    def test_a_user_id_form_field_is_refused_before_any_thread_write(self, thread_enabled, registered_agent):
        """FastAPI drops a form field the route does not declare; the route reads the raw form so the refusal still fires."""
        client = _client(AgentThreadRequestHandler())

        resp = client.post(
            "/api/v1/chat-multipart",
            data={"prompt": "hello", "session_id": "s-uid-form", "agent": registered_agent.name, "user_id": "u-1"},
            headers=AUTH,
        )

        assert resp.status_code == 400
        assert "user_id is not a request field" in resp.json()["detail"]
        assert client.get("/api/v1/threads/s-uid-form", headers=AUTH).status_code == 404

    def test_chat_records_and_reads_back_through_the_api(self, thread_enabled, registered_agent):
        client = _client(AgentThreadRequestHandler())

        resp = client.post("/api/v1/chat", json={"prompt": "hello", "session_id": "s-e2e", "agent": registered_agent.name}, headers=AUTH)
        assert resp.status_code == 200
        assert resp.json() == {"result": "ok:hello", "session_id": "s-e2e"}

        read = client.get("/api/v1/threads/s-e2e", headers=AUTH)
        assert read.status_code == 200
        body = read.json()
        assert body["user_id"] == "alice"
        assert [(m["role"], m["content"]) for m in body["messages"]] == [("user", "hello"), ("assistant", "ok:hello")]

        listing = client.get("/api/v1/threads", headers=AUTH)
        assert listing.status_code == 200
        assert [t["session_id"] for t in listing.json()["threads"]] == ["s-e2e"]

    def test_another_user_cannot_continue_or_read_the_thread(self, thread_enabled, registered_agent):
        """Ownership holds on the chat route as on the read routes: a thread is one caller's conversation (#603)."""
        client = _client(AgentThreadRequestHandler())
        chat = {"session_id": "s-own", "agent": registered_agent.name}
        assert client.post("/api/v1/chat", json={**chat, "prompt": "hello"}, headers=AUTH).status_code == 200

        resp = client.post("/api/v1/chat", json={**chat, "prompt": "let me in"}, headers=BOB_AUTH)

        assert resp.status_code == 403
        assert "Thread s-own is not owned by user bob" in resp.json()["detail"]["error"]
        assert client.get("/api/v1/threads/s-own", headers=BOB_AUTH).status_code == 403
        assert client.get("/api/v1/threads", headers=BOB_AUTH).json()["threads"] == []
        messages = client.get("/api/v1/threads/s-own", headers=AUTH).json()["messages"]
        assert [(m["role"], m["content"]) for m in messages] == [("user", "hello"), ("assistant", "ok:hello")]

    def test_a_labelled_reply_replays_as_an_object_with_its_label(self, thread_enabled, registered_agent):
        """The whole point of #763: what rendered live must render again on reload.

        Both messages go into one thread deliberately — the unlabelled one is the guarantee that an
        application which never opted into A2UI reads exactly what it read before.
        """
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(reply=AgentReplyAny(content={"version": "v1.0"}, media_type=MEDIA_TYPE))
        client = _client(handler)
        chat = {"session_id": "s-label", "agent": registered_agent.name}

        assert client.post("/api/v1/chat", json={**chat, "prompt": "show me the form"}, headers=AUTH).status_code == 200
        handler.chat_service = FakeChatService(reply=AgentReplyText(response="plain words"))
        assert client.post("/api/v1/chat", json={**chat, "prompt": "and in words"}, headers=AUTH).status_code == 200

        messages = client.get("/api/v1/threads/s-label", headers=AUTH).json()["messages"]
        labelled, unlabelled = messages[1], messages[3]

        assert labelled["content"] == {"version": "v1.0"}
        assert labelled["media_type"] == MEDIA_TYPE
        assert unlabelled["content"] == "plain words"
        assert "media_type" not in unlabelled


class TestThreadMessageShape:
    """What ``ThreadMessage`` accepts, refuses, and puts on the wire (#763).

    The union is the part worth pinning rather than trusting: ``Union[str, JSONPayload]`` leans on
    pydantic's smart union to keep a string a string, and a reply whose text happens to look like
    JSON is exactly the value that would be wrong to promote to an object.
    """

    def test_text_content_stays_text(self):
        assert ThreadMessage(role="assistant", content="hello").content == "hello"

    def test_a_json_looking_string_is_not_promoted_to_an_object(self):
        message = ThreadMessage(role="assistant", content='{"a": 1}')

        assert message.content == '{"a": 1}'
        assert message.media_type is None

    def test_object_content_is_normalised_like_a_reply(self):
        """The same normalisation ``AgentReplyAny.content`` runs, so neither store holds a datetime."""
        raw = {"submittedAt": datetime.datetime(2026, 9, 22, 14, 30), "amount": decimal.Decimal("250.00")}

        message = ThreadMessage(role="assistant", content=raw, media_type=MEDIA_TYPE)

        assert message.content == AgentReplyAny(content=raw).content
        assert message.content == {"submittedAt": "2026-09-22T14:30:00", "amount": "250.00"}

    def test_a_scalar_is_refused(self):
        with pytest.raises(ValidationError):
            ThreadMessage(role="assistant", content=42)

    def test_an_object_without_a_label_is_refused(self):
        with pytest.raises(ValidationError, match="media_type is unset"):
            ThreadMessage(role="assistant", content={"a": 1})

    def test_a_label_over_text_is_refused(self):
        with pytest.raises(ValidationError, match="content is text"):
            ThreadMessage(role="assistant", content="hello", media_type=MEDIA_TYPE)

    def test_a_blank_label_over_text_is_no_label(self):
        """Every other layer reads a blank label as unlabelled; the wire form must not disagree."""
        message = ThreadMessage(role="assistant", content="plain text", media_type="")

        assert message.media_type is None
        assert "media_type" not in message.to_wire()

    def test_a_whitespace_only_label_is_no_label(self):
        assert ThreadMessage(role="assistant", content="plain text", media_type="   ").media_type is None

    def test_an_object_with_a_blank_label_is_refused(self):
        with pytest.raises(ValidationError, match="media_type is unset"):
            ThreadMessage(role="assistant", content={"a": 1}, media_type="")

    def test_a_row_written_before_the_field_existed_still_reads(self):
        message = ThreadMessage.model_validate_json('{"message_id": "m1", "role": "assistant", "content": "hi"}')

        assert (message.content, message.media_type) == ("hi", None)

    def test_the_wire_form_omits_an_unset_label(self):
        wire = ThreadMessage(role="assistant", content="hello").to_wire()

        assert "media_type" not in wire
        assert wire["content"] == "hello"

    def test_the_wire_form_carries_a_set_label(self):
        wire = ThreadMessage(role="assistant", content={"a": 1}, media_type=MEDIA_TYPE).to_wire()

        assert wire["media_type"] == MEDIA_TYPE
        assert wire["content"] == {"a": 1}

    def test_the_wire_form_keeps_an_attachments_unset_fields(self):
        """The regression guard for excluding a named field rather than ``exclude_none``, which recurses."""
        attachment = ThreadAttachment(attachment_id="a1")

        wire = ThreadMessage(role="assistant", content="hello", attachments=[attachment]).to_wire()

        assert wire["attachments"] == [{"attachment_id": "a1", "name": None, "mime_type": None}]


class TestThreadContentEncoding:
    """Both recording paths must store the same content and label for the same reply.

    ``ThreadRecorder.post_run`` is called with three different types — an ``AgentReply`` from the
    direct handler, the accumulated text from the streaming one, and the response body's ``result``
    value from the queue runner, which for a labelled reply is a dict.
    """

    def test_a_labelled_reply_records_the_object_and_its_label(self):
        """The direct handler's shape: the reply carries its own label."""
        reply = AgentReplyAny(content={"a": 1}, media_type=MEDIA_TYPE)

        assert ThreadRecorder._as_thread_message(reply) == ({"a": 1}, MEDIA_TYPE)

    def test_a_labelled_queue_body_records_the_object_and_its_label(self):
        """The queue runner's shape: the label arrives beside the result, not on it."""
        assert ThreadRecorder._as_thread_message({"a": 1}, MEDIA_TYPE) == ({"a": 1}, MEDIA_TYPE)

    def test_an_unlabelled_agent_reply_records_json(self):
        """The label is the switch: without one, a structured reply is still text."""
        assert ThreadRecorder._as_thread_message(AgentReplyAny(content={"a": 1})) == ('{"a": 1}', None)

    def test_text_reply_records_its_text(self):
        assert ThreadRecorder._as_thread_message(AgentReplyText(response="hello")) == ("hello", None)

    def test_accumulated_stream_text_passes_through(self):
        assert ThreadRecorder._as_thread_message("hel" + "lo") == ("hello", None)

    def test_an_unlabelled_dict_records_json_not_a_python_repr(self):
        content, label = ThreadRecorder._as_thread_message({"root": None, "ok": True})

        assert (content, label) == ('{"root": null, "ok": true}', None)
        assert "'" not in content
        assert "None" not in content

    def test_both_paths_record_the_same_pair(self):
        """The queue path and the direct path hold different types for the same reply."""
        content = {"version": "v1.0", "createSurface": {"surfaceId": "s1"}}
        reply = AgentReplyAny(content=content, media_type=MEDIA_TYPE)

        assert ThreadRecorder._as_thread_message(reply) == ThreadRecorder._as_thread_message(content, MEDIA_TYPE) == (content, MEDIA_TYPE)


class TestThreadMessageModel:
    """The payload-or-text pair on ThreadMessage (issue #607).

    The label is the switch everywhere else in the codebase — `build_response` puts a payload in
    `result` as an object only when one is set — so the model enforces the pair rather than
    documenting it, and the wire rendering keeps an unlabelled message byte-identical to what it
    was before the field existed.
    """

    def test_text_needs_no_label(self):
        message = ThreadMessage(role="user", content="hello")

        assert message.content == "hello"
        assert message.media_type is None

    def test_a_payload_is_stored_as_an_object(self):
        message = ThreadMessage(role="assistant", content={"interruptions": []}, media_type=HITL_MEDIA_TYPE)

        assert message.content == {"interruptions": []}
        assert message.media_type == "application/json"

    def test_a_label_over_text_is_refused(self):
        with pytest.raises(ValidationError, match="carries its payload as an object"):
            ThreadMessage(role="user", content="hello", media_type=HITL_MEDIA_TYPE)

    def test_an_object_without_a_label_is_refused(self):
        with pytest.raises(ValidationError, match="an unlabelled message carries text"):
            ThreadMessage(role="user", content={"decisions": []})

    def test_a_payload_is_normalised_on_construction(self):
        """The same JSONPayload annotation AgentReplyAny.content uses, so both normalise once."""
        import datetime

        when = datetime.datetime(2026, 10, 20, 9, 30, tzinfo=datetime.timezone.utc)
        message = ThreadMessage(role="user", content={"at": when}, media_type=HITL_MEDIA_TYPE)

        assert message.content == {"at": "2026-10-20T09:30:00Z"}

    def test_a_payload_with_no_json_form_is_refused(self):
        with pytest.raises(ValidationError, match="NaN"):
            ThreadMessage(role="user", content={"ratio": float("nan")}, media_type=HITL_MEDIA_TYPE)

    def test_to_wire_omits_an_unset_label(self):
        """A message written before this field existed reads back exactly as it did."""
        wire = ThreadMessage(role="user", content="hello").to_wire()

        assert "media_type" not in wire
        assert list(wire) == ["message_id", "role", "content", "timestamp", "attachments"]

    def test_to_wire_keeps_a_set_label_beside_its_payload(self):
        wire = ThreadMessage(role="assistant", content={"a": 1}, media_type=HITL_MEDIA_TYPE).to_wire()

        assert wire["content"] == {"a": 1}
        assert wire["media_type"] == "application/json"

    def test_to_wire_keeps_an_attachment_s_unset_fields(self):
        """exclude_none would recurse and drop these; the exclusion names one field instead."""
        message = ThreadMessage(role="user", content="see this", attachments=[ThreadAttachment(attachment_id="a1")])

        assert message.to_wire()["attachments"] == [{"attachment_id": "a1", "name": None, "mime_type": None}]

    def test_the_label_sits_between_content_and_timestamp(self):
        """Field order is key order in model_dump_json, and all four recording paths must agree."""
        message = ThreadMessage(role="assistant", content={"a": 1}, media_type=HITL_MEDIA_TYPE)

        assert list(message.model_dump()) == ["message_id", "role", "content", "media_type", "timestamp", "attachments"]

    def test_a_pre_change_message_round_trips(self):
        """Stored JSON written before this change still loads: the new key is simply absent."""
        stored = '{"message_id": "m1", "role": "user", "content": "hi", "timestamp": "2026-01-01T00:00:00Z", "attachments": []}'

        message = ThreadMessage.model_validate_json(stored)

        assert (message.content, message.media_type) == ("hi", None)


class TestThreadPauseAndResume:
    """
    The thread routes carry a pause like every other surface (issue #606).

    Both defects here came from the same widening: `prompt` became optional so a decision can stand
    alone, and this file held a second promptless guard and a hard-coded 200 that no one revisited.
    """

    @pytest.mark.asyncio
    async def test_a_paused_reply_is_acknowledged_with_202(self, thread_enabled, registered_agent):
        from agentkernel.core.event import PausedInterruption
        from agentkernel.core.model import AgentPausedReplyAny

        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(
            reply=AgentPausedReplyAny(
                run_id="run-1",
                session_id="s1",
                agent=registered_agent.name,
                interruptions=[PausedInterruption(id="i1", kind="tool_call", tool_name="refund")],
            )
        )
        req = BaseRunRequest(prompt="refund it", session_id="s1", principal=U1, agent=registered_agent.name)

        response = await handler._run_with_recording(req)

        assert isinstance(response, JSONResponse)
        assert response.status_code == 202

    @pytest.mark.asyncio
    async def test_a_resume_only_request_is_not_rejected_for_having_no_prompt(self, thread_enabled, registered_agent):
        from agentkernel.core.model import ResumeDecision, ResumeSpec

        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()
        req = BaseRunRequest(
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            resume=ResumeSpec(decisions=[ResumeDecision(id="i1", status="approved")]),
        )

        body = await handler._run_with_recording(req)

        assert body["result"] == "agent says hi"

    @pytest.mark.asyncio
    async def test_a_decision_is_recorded_as_its_payload_not_an_empty_message(self, thread_enabled, registered_agent):
        """`prompt` is "" on a resume-only request, which is what used to reach the store."""
        from agentkernel.core.model import ResumeDecision, ResumeSpec

        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()
        req = BaseRunRequest(
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            resume=ResumeSpec(run_id="run-1", decisions=[ResumeDecision(id="i1", status="approved")]),
        )

        await handler._run_with_recording(req)

        decision = thread_enabled.get_messages("s1").messages[0]
        assert decision.role == "user"
        assert decision.media_type == HITL_MEDIA_TYPE
        assert decision.content == {
            "resume": {"run_id": "run-1", "decisions": [{"id": "i1", "status": "approved", "message": None, "payload": None}]}
        }

    @pytest.mark.asyncio
    async def test_a_decision_sent_with_words_is_one_message_carrying_both(self, thread_enabled, registered_agent):
        """The words belong to the decision, so they ride in the same message — prompt first."""
        from agentkernel.core.model import ResumeDecision, ResumeSpec

        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()
        req = BaseRunRequest(
            prompt="Use the card ending 4242 if store credit fails.",
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            resume=ResumeSpec(decisions=[ResumeDecision(id="i1", payload="Store credit")]),
        )

        await handler._run_with_recording(req)

        messages = thread_enabled.get_messages("s1").messages
        assert len([m for m in messages if m.role == "user"]) == 1
        assert list(messages[0].content) == ["prompt", "resume"]
        assert messages[0].content["prompt"] == "Use the card ending 4242 if store credit fails."

    @pytest.mark.asyncio
    async def test_the_three_statuses_are_recorded_identically(self, thread_enabled, registered_agent):
        """The recorder never branches on what a decision meant; rendering that is the client's job."""
        from agentkernel.core.model import ResumeDecision, ResumeSpec

        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService()
        for index, status in enumerate(("approved", "denied", "cancelled")):
            req = BaseRunRequest(
                session_id=f"s{index}",
                principal=U1,
                agent=registered_agent.name,
                resume=ResumeSpec(decisions=[ResumeDecision(id="i1", status=status)]),
            )
            await handler._run_with_recording(req)

        shapes = [
            (message.role, message.media_type, list(message.content), list(message.content["resume"]))
            for index in range(3)
            for message in [thread_enabled.get_messages(f"s{index}").messages[0]]
        ]
        assert len(set(map(str, shapes))) == 1

    @pytest.mark.asyncio
    async def test_a_paused_reply_is_recorded_as_its_own_content(self, thread_enabled, registered_agent):
        from agentkernel.core.event import PausedInterruption
        from agentkernel.core.model import AgentPausedReplyAny

        reply = AgentPausedReplyAny(
            run_id="run-1",
            session_id="s1",
            agent=registered_agent.name,
            interruptions=[PausedInterruption(id="i1", kind="tool_call", tool_name="issue_refund", arguments='{"order_id": "ORD-1001"}')],
        )
        handler = AgentThreadRequestHandler()
        handler.chat_service = FakeChatService(reply=reply)
        req = BaseRunRequest(prompt="refund ORD-1001", session_id="s1", principal=U1, agent=registered_agent.name)

        await handler._run_with_recording(req)

        pause = thread_enabled.get_messages("s1").messages[1]
        assert pause.role == "assistant"
        assert pause.media_type == HITL_MEDIA_TYPE
        assert pause.content == reply.content
        assert pause.content["interruptions"][0]["tool_name"] == "issue_refund"

    @pytest.mark.asyncio
    async def test_a_rejected_decision_leaves_its_message_and_no_reply(self, thread_enabled, registered_agent):
        """Recording happens before the run, so the outcome is not knowable at write time."""
        from agentkernel.core.model import ResumeDecision, ResumeSpec

        class RejectingChatService(FakeChatService):
            async def execute(self, req, requests=None):
                raise ValueError("No paused run in session 's1' matches this resume")

        handler = AgentThreadRequestHandler()
        handler.chat_service = RejectingChatService()
        req = BaseRunRequest(
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            resume=ResumeSpec(decisions=[ResumeDecision(id="stale-id", status="approved")]),
        )

        with pytest.raises(HTTPException) as exc:
            await handler._run_with_recording(req)

        assert exc.value.status_code == 400
        assert "No paused run" in exc.value.detail["error"]
        messages = thread_enabled.get_messages("s1").messages
        assert [m.role for m in messages] == ["user"]

    @pytest.mark.asyncio
    async def test_the_queue_route_accepts_a_resume_without_a_prompt(self, thread_enabled, registered_agent):
        """The second guard, in the queue-mode handler — the one the first fix missed."""
        from unittest.mock import AsyncMock, patch

        from agentkernel.core.model import ResumeDecision, ResumeSpec
        from agentkernel.integration.thread.thread_chat import ThreadRequestHandler
        from agentkernel.pipeline.request_handler import RequestHandler

        handler = ThreadRequestHandler()
        req = BaseRunRequest(
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            resume=ResumeSpec(decisions=[ResumeDecision(id="i1", status="approved")]),
        )

        with (
            patch.object(ThreadRequestHandler, "_reject_unroutable"),
            patch.object(ThreadRequestHandler, "_record_user_message", AsyncMock()),
            patch.object(RequestHandler, "run_chat", AsyncMock(return_value={"accepted": True})),
        ):
            assert await handler.run_chat(req, _request()) == {"accepted": True}

    @pytest.mark.asyncio
    async def test_the_queue_route_still_rejects_a_request_carrying_neither(self, thread_enabled, registered_agent):
        from agentkernel.integration.thread.thread_chat import ThreadRequestHandler

        handler = ThreadRequestHandler()

        with pytest.raises(HTTPException) as exc:
            await handler.run_chat(BaseRunRequest(session_id="s1", principal=U1, agent=registered_agent.name, prompt=""), _request())

        assert exc.value.status_code == 400
        assert "No prompt provided" in exc.value.detail["error"]
