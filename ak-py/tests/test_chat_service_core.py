import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agentkernel.core.base import Agent, Runner
from agentkernel.core.chat_service import ChatService
from agentkernel.core.config import AKConfig
from agentkernel.core.event import MessageEnd, MessageStart, TextDelta
from agentkernel.core.model import (
    AgentReplyAny,
    AgentReplyText,
    AgentRequestAny,
    AgentRequestImage,
    AgentRequestText,
    BaseChatRequest,
    BaseRunRequest,
    Principal,
    StreamChunk,
)
from agentkernel.core.registry import AgentNotFoundError
from agentkernel.core.runtime import Runtime

ACTING_USER_AGENT = "acting-user-agent"
INCREMENTAL_AGENT = "incremental-stream-agent"


def _mock_handler(reply=None):
    """Build a mocked AgentHandler whose run methods return a fixed reply."""
    handler = MagicMock()
    handler.get_response_session_id.side_effect = lambda sid: sid
    if reply is not None:
        handler.run_async = AsyncMock(return_value=reply)
        handler.run_sync.return_value = reply
    return handler


def _stream_handler(chunks):
    """Build a mocked AgentHandler that streams the given chunks."""
    handler = MagicMock()
    handler.get_response_session_id.side_effect = lambda sid: sid

    async def _achunks(requests, principal=None, request_id=None):
        for chunk in chunks:
            yield chunk

    def _chunks(requests, principal=None, request_id=None):
        # A generator, not a list: run_stream_sync hands back an iterator now (#741), and the
        # wrapper closes it, so a double that returns a list no longer matches the interface.
        yield from chunks

    handler.run_stream_async.side_effect = _achunks
    handler.run_stream_sync.side_effect = _chunks
    return handler


class TestExecute:
    @pytest.mark.asyncio
    async def test_returns_typed_reply_and_session_id(self):
        reply = AgentReplyText(response="agent says hi")
        handler = _mock_handler(reply)
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            result, session_id = await service.execute(BaseRunRequest(prompt="hi", session_id="s1", agent="a1"))
        assert result is reply
        assert session_id == "s1"
        handler.initialize.assert_called_once_with("s1", "a1", surface=None, principal=None)
        built = handler.run_async.call_args.args[0]
        assert isinstance(built[0], AgentRequestText)
        assert built[0].prompt == "hi"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("request_id", ["req-9", None])
    async def test_the_body_request_id_reaches_the_run(self, request_id):
        """#954: the run publishes the id the request carried; None lets Runtime mint one."""
        body = {"prompt": "hi", "session_id": "s1"} | ({"request_id": request_id} if request_id else {})
        handler = _mock_handler(AgentReplyText(response="ok"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            await ChatService().execute(BaseRunRequest(**body))
            ChatService().execute_sync(BaseRunRequest(**body))
        assert handler.run_async.call_args.kwargs["request_id"] == request_id
        assert handler.run_sync.call_args.kwargs["request_id"] == request_id

    @pytest.mark.asyncio
    async def test_prebuilt_requests_skip_request_builder(self):
        prebuilt = [AgentRequestImage(image_data="aW1n", name="pic.png", mime_type="image/png"), AgentRequestAny(name="body", content={"k": "v"})]
        handler = _mock_handler(AgentReplyText(response="ok"))

        async def _fail(req):
            raise AssertionError("RequestBuilder must not run on the prebuilt path")

        with patch("agentkernel.core.chat_service.RequestBuilder.from_base_request_async", _fail):
            with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
                service = ChatService()
                # prompt is optional on the prebuilt path (attachment-only message)
                result, _ = await service.execute(BaseChatRequest(prompt="", session_id="s1"), requests=prebuilt)
        assert str(result) == "ok"
        assert handler.run_async.call_args.args[0] is prebuilt

    @pytest.mark.asyncio
    async def test_missing_session_id_raises(self):
        service = ChatService()
        with pytest.raises(ValueError, match="session_id"):
            await service.execute(BaseChatRequest(prompt="hi", session_id=None))

    @pytest.mark.asyncio
    async def test_built_path_requires_prompt(self):
        service = ChatService()
        with pytest.raises(ValueError, match="prompt"):
            await service.execute(BaseChatRequest(prompt="", session_id="s1"))

    @pytest.mark.asyncio
    async def test_empty_prebuilt_list_raises(self):
        service = ChatService()
        with pytest.raises(ValueError, match="requests"):
            await service.execute(BaseChatRequest(prompt="hi", session_id="s1"), requests=[])

    @pytest.mark.asyncio
    async def test_no_agent_value_error_propagates(self):
        handler = _mock_handler()
        handler.initialize.side_effect = ValueError("No agent available")
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            with pytest.raises(ValueError, match="No agent available"):
                await service.execute(BaseRunRequest(prompt="hi", session_id="s1"))

    @pytest.mark.asyncio
    async def test_an_unknown_agent_propagates_as_not_found(self):
        handler = _mock_handler()
        handler.initialize.side_effect = AgentNotFoundError("ghost")
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            with pytest.raises(AgentNotFoundError, match="Agent 'ghost' not found"):
                await ChatService().execute(BaseRunRequest(prompt="hi", session_id="s1", agent="ghost"))

    @pytest.mark.asyncio
    async def test_handler_exceptions_propagate_unmodified(self):
        handler = _mock_handler()
        handler.run_async = AsyncMock(side_effect=RuntimeError("agent blew up"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            with pytest.raises(RuntimeError, match="agent blew up"):
                await service.execute(BaseRunRequest(prompt="hi", session_id="s1"))


class TestExecuteSync:
    def test_returns_typed_reply_and_session_id(self):
        reply = AgentReplyText(response="agent says hi")
        handler = _mock_handler(reply)
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            result, session_id = service.execute_sync(BaseRunRequest(prompt="hi", session_id="s1"))
        assert result is reply
        assert session_id == "s1"

    def test_prebuilt_requests_skip_request_builder(self):
        prebuilt = [AgentRequestText(prompt="from the platform")]
        handler = _mock_handler(AgentReplyText(response="ok"))

        def _fail(req):
            raise AssertionError("RequestBuilder must not run on the prebuilt path")

        with patch("agentkernel.core.chat_service.RequestBuilder.from_base_request_sync", _fail):
            with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
                service = ChatService()
                service.execute_sync(BaseRunRequest(prompt="", session_id="s1"), requests=prebuilt)
        assert handler.run_sync.call_args.args[0] is prebuilt

    def test_process_chat_request_forwards_a_prebuilt_list(self):
        """#524: the Agent Runner hands the queue body's request list straight through."""
        prebuilt = [AgentRequestText(prompt="from the platform")]
        handler = _mock_handler(AgentReplyText(response="ok"))

        def _fail(req):
            raise AssertionError("RequestBuilder must not run on the prebuilt path")

        with patch("agentkernel.core.chat_service.RequestBuilder.from_base_request_sync", _fail):
            with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
                status_code, body = ChatService().process_chat_request(BaseRunRequest(prompt="", session_id="s1"), requests=prebuilt)

        assert (status_code, body["result"]) == (200, "ok")
        assert handler.run_sync.call_args.args[0] is prebuilt


class TestExecuteStream:
    @pytest.mark.asyncio
    async def test_yields_raw_stream_chunks(self):
        chunks = [StreamChunk(delta="Hel"), StreamChunk(delta="lo"), StreamChunk(done=True)]
        handler = _stream_handler(chunks)
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            gen = await service.execute_stream(BaseRunRequest(prompt="hi", session_id="s1"))
            collected = [chunk async for chunk in gen]
        assert collected == chunks
        assert all(isinstance(chunk, StreamChunk) for chunk in collected)

    @pytest.mark.asyncio
    async def test_invalid_input_raises_at_call_time(self):
        service = ChatService()
        with pytest.raises(ValueError, match="session_id"):
            await service.execute_stream(BaseRunRequest(prompt="hi", session_id=None))

    @pytest.mark.asyncio
    async def test_in_stream_exception_becomes_error_chunk(self):
        async def _failing(requests, principal=None, request_id=None):
            yield StreamChunk(delta="par")
            raise RuntimeError("stream blew up")

        handler = MagicMock()
        handler.get_response_session_id.side_effect = lambda sid: sid
        handler.run_stream_async.side_effect = _failing
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            gen = await service.execute_stream(BaseRunRequest(prompt="hi", session_id="s1"))
            collected = [chunk async for chunk in gen]
        assert collected[0].delta == "par"
        assert collected[-1].error == "stream blew up"
        assert collected[-1].done is True


class TestExecuteStreamSync:
    def test_yields_raw_stream_chunks(self):
        chunks = [StreamChunk(delta="ok"), StreamChunk(done=True)]
        handler = _stream_handler(chunks)
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            collected = list(service.execute_stream_sync(BaseRunRequest(prompt="hi", session_id="s1")))
        assert collected == chunks

    def test_in_stream_exception_becomes_error_chunk(self):
        def _failing(requests, principal=None, request_id=None):
            yield StreamChunk(delta="par")
            raise RuntimeError("stream blew up")

        handler = MagicMock()
        handler.get_response_session_id.side_effect = lambda sid: sid
        handler.run_stream_sync.side_effect = _failing
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            collected = list(service.execute_stream_sync(BaseRunRequest(prompt="hi", session_id="s1")))
        assert collected[-1].error == "stream blew up"
        assert collected[-1].done is True


class TestProcessWrappers:
    """The process_* wrappers keep their wire behavior on top of the core."""

    def test_process_chat_request_success_tuple(self):
        handler = _mock_handler(AgentReplyText(response="agent says hi"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            status, body = service.process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert status == 200
        assert body == {"result": "agent says hi", "session_id": "s1"}

    def test_process_chat_request_labelled_reply_carries_the_object(self):
        """The gate reaches the wrappers, not just ResponseBuilder: REST, WebSocket, async and
        threads all build their body here."""
        content = {"version": "v1.0", "createSurface": {"surfaceId": "s1"}}
        handler = _mock_handler(AgentReplyAny(content=content, media_type="application/a2ui+json"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            status, body = service.process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert status == 200
        assert body == {"result": content, "media_type": "application/a2ui+json", "session_id": "s1"}

    def test_process_chat_request_unlabelled_structured_reply_is_a_string(self):
        handler = _mock_handler(AgentReplyAny(content={"a": 1}))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            status, body = service.process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert status == 200
        assert body == {"result": '{"a": 1}', "session_id": "s1"}

    def test_process_chat_request_validation_maps_to_400(self):
        service = ChatService()
        status, body = service.process_chat_request(BaseRunRequest(prompt="", session_id="s1"))
        assert status == 400
        assert "prompt" in body["error"]
        assert body["session_id"] == "s1"

    def test_process_chat_request_failure_maps_to_500_with_session_id(self):
        handler = _mock_handler()
        handler.run_sync.side_effect = RuntimeError("agent blew up")
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            status, body = service.process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert status == 500
        assert body["error"] == "agent blew up"
        assert body["session_id"] == "s1"

    @pytest.mark.asyncio
    async def test_process_async_chat_request_success_tuple(self):
        handler = _mock_handler(AgentReplyText(response="agent says hi"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            status, body = await service.process_async_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert status == 200
        assert body == {"result": "agent says hi", "session_id": "s1"}

    @pytest.mark.asyncio
    async def test_process_async_chat_request_no_agent_maps_to_400(self):
        handler = _mock_handler()
        handler.initialize.side_effect = ValueError("No agent available")
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            status, body = await service.process_async_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert status == 400
        assert body["error"] == "No agent available"

    @pytest.mark.asyncio
    async def test_process_async_chat_request_unknown_agent_maps_to_404(self):
        handler = _mock_handler()
        handler.initialize.side_effect = AgentNotFoundError("ghost")
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            status, body = await ChatService().process_async_chat_request(BaseRunRequest(prompt="hi", session_id="s1", agent="ghost"))
        assert status == 404
        assert body == {"error": "Agent 'ghost' not found", "session_id": "s1"}

    def test_process_chat_request_unknown_agent_maps_to_404(self):
        handler = _mock_handler()
        handler.initialize.side_effect = AgentNotFoundError("ghost")
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", agent="ghost"))
        assert status == 404
        assert body == {"error": "Agent 'ghost' not found", "session_id": "s1"}

    @pytest.mark.asyncio
    async def test_the_rest_form_of_an_unknown_agent_is_an_http_404(self):
        from fastapi import HTTPException

        handler = _mock_handler()
        handler.initialize.side_effect = AgentNotFoundError("ghost")
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            with pytest.raises(HTTPException) as exc:
                await ChatService(rest_api_mode=True).process_async_chat_request(BaseRunRequest(prompt="hi", session_id="s1", agent="ghost"))
        assert exc.value.status_code == 404
        assert exc.value.detail == {"error": "Agent 'ghost' not found", "session_id": "s1"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", [KeyError("customer_id"), IndexError("list index out of range")], ids=["key", "index"])
    async def test_a_lookup_failure_inside_the_run_stays_a_500(self, failure):
        """A KeyError or IndexError a hook or a session store raises is a failure of the run. Both are LookupErrors,
        and reported as 404 they would read as an agent that does not exist."""
        handler = _mock_handler()
        handler.run_async = AsyncMock(side_effect=failure)
        handler.run_sync.side_effect = failure
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            service = ChatService()
            async_status, _ = await service.process_async_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
            sync_status, _ = service.process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert (async_status, sync_status) == (500, 500)


class TestUnknownAgentThroughTheService:
    """Nothing mocked: a request naming an agent the runtime does not have, answered by the service itself."""

    def test_a_named_unknown_agent_is_404_and_loads_no_session(self):
        from agentkernel.core.session.in_memory import InMemorySessionStore

        store = InMemorySessionStore()
        with Runtime(store):
            with patch.object(store, "load", wraps=store.load) as load:
                status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", agent="ghost"))
            load.assert_not_called()
        assert (status, body) == (404, {"error": "Agent 'ghost' not found", "session_id": "s1"})

    @pytest.mark.asyncio
    async def test_the_async_wrapper_answers_the_same(self):
        from agentkernel.core.session.in_memory import InMemorySessionStore

        with Runtime(InMemorySessionStore()):
            status, body = await ChatService().process_async_chat_request(BaseRunRequest(prompt="hi", session_id="s1", agent="ghost"))
        assert (status, body) == (404, {"error": "Agent 'ghost' not found", "session_id": "s1"})

    def test_a_request_naming_no_agent_while_none_exists_stays_a_400(self):
        from agentkernel.core.session.in_memory import InMemorySessionStore

        with Runtime(InMemorySessionStore()):
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert (status, body) == (400, {"error": "No agent available", "session_id": "s1"})

    @pytest.mark.asyncio
    async def test_a_stream_for_an_unknown_agent_raises_before_it_opens(self):
        from agentkernel.core.session.in_memory import InMemorySessionStore

        with Runtime(InMemorySessionStore()):
            with pytest.raises(AgentNotFoundError, match="Agent 'ghost' not found"):
                await ChatService().process_stream_chat_async(BaseRunRequest(prompt="hi", session_id="s1", agent="ghost"), sse_format=True)
            with pytest.raises(AgentNotFoundError, match="Agent 'ghost' not found"):
                ChatService().process_stream_chat_sync(BaseRunRequest(prompt="hi", session_id="s1", agent="ghost"))


class _WhoRanRunner(Runner):
    """Replies with the name of the agent that ran, so a test reads which agent a request reached."""

    def __init__(self):
        super().__init__("WhoRanRunner")

    async def run(self, agent, session, requests):
        return AgentReplyText(response=agent.name)

    async def stream(self, agent, session, requests):
        yield MessageStart(message_id="who-1")
        yield TextDelta(message_id="who-1", content=agent.name)
        yield MessageEnd(message_id="who-1")


class _WhoRanAgent(Agent):
    """An agent served on the given surfaces: every surface when None."""

    def __init__(self, name: str, surfaces: list[str] | None = None):
        super().__init__(name, _WhoRanRunner())
        self._set_descriptor(self.descriptor.model_copy(update={"surfaces": surfaces}))

    def get_description(self) -> str:
        return "Surface test agent"

    def override_system_prompt(self, prompt):
        pass

    def attach_tool(self, tool):
        pass


class TestSurfaceThroughTheService:
    """An agent kept off the surface a request entered by is not served to it (#603, design refinement 13). Nothing
    mocked: a runtime hosting an agent that is on `a2a` only, registered first, beside one on every surface."""

    @staticmethod
    def _runtime(store=None) -> Runtime:
        from agentkernel.core.session.in_memory import InMemorySessionStore

        runtime = Runtime(store or InMemorySessionStore())
        runtime.register(_WhoRanAgent("internal", ["a2a"]))
        runtime.register(_WhoRanAgent("public"))
        return runtime

    @staticmethod
    def _request(agent=None, surface=None) -> BaseRunRequest:
        return BaseRunRequest(prompt="hi", session_id="s1", agent=agent, surface=surface)

    def test_a_rest_request_naming_it_is_answered_like_one_for_an_unknown_agent(self):
        with self._runtime():
            kept_off = ChatService().process_chat_request(self._request("internal", "rest"))
            unknown = ChatService().process_chat_request(self._request("ghost", "rest"))

        assert kept_off == (404, {"error": "Agent 'internal' not found", "session_id": "s1"})
        assert unknown == (404, {"error": "Agent 'ghost' not found", "session_id": "s1"})

    @pytest.mark.asyncio
    async def test_the_async_wrapper_answers_the_same(self):
        with self._runtime():
            status, body = await ChatService().process_async_chat_request(self._request("internal", "rest"))

        assert (status, body) == (404, {"error": "Agent 'internal' not found", "session_id": "s1"})

    def test_no_session_is_loaded_for_it(self):
        from agentkernel.core.session.in_memory import InMemorySessionStore

        store = InMemorySessionStore()
        with self._runtime(store):
            with patch.object(store, "load", wraps=store.load) as load:
                ChatService().process_chat_request(self._request("internal", "rest"))
            load.assert_not_called()

    def test_a_rest_request_naming_no_agent_runs_the_first_agent_on_rest(self):
        with self._runtime():
            status, body = ChatService().process_chat_request(self._request(surface="rest"))

        assert (status, body) == (200, {"result": "public", "session_id": "s1"})

    def test_a_request_from_a_surface_it_is_on_runs_it(self):
        with self._runtime():
            named = ChatService().process_chat_request(self._request("internal", "a2a"))
            default = ChatService().process_chat_request(self._request(surface="a2a"))

        assert named == default == (200, {"result": "internal", "session_id": "s1"})

    def test_a_request_with_no_surface_is_served_as_before(self):
        # Messaging, the CLI and a scheduled occurrence: named or not, the descriptor's surfaces do not apply.
        with self._runtime():
            named = ChatService().process_chat_request(self._request("internal"))
            default = ChatService().process_chat_request(self._request())

        assert named == default == (200, {"result": "internal", "session_id": "s1"})

    @pytest.mark.asyncio
    async def test_the_async_core_and_stream_refuse_it_before_anything_runs(self):
        with self._runtime():
            service = ChatService()
            with pytest.raises(AgentNotFoundError, match="Agent 'internal' not found"):
                await service.execute(self._request("internal", "rest"))
            with pytest.raises(AgentNotFoundError, match="Agent 'internal' not found"):
                await service.execute_stream(self._request("internal", "rest"))

    def test_the_sync_stream_refuses_it_before_it_opens(self):
        with self._runtime():
            with pytest.raises(AgentNotFoundError, match="Agent 'internal' not found"):
                ChatService().execute_stream_sync(self._request("internal", "rest"))

    @pytest.mark.asyncio
    async def test_the_async_core_and_stream_default_to_the_first_agent_on_the_surface(self):
        with self._runtime():
            service = ChatService()
            reply, _ = await service.execute(self._request(surface="rest"))
            streamed = [chunk.delta async for chunk in await service.execute_stream(self._request(surface="rest")) if chunk.delta]

        assert (str(reply), streamed) == ("public", ["public"])

    def test_the_sync_stream_defaults_to_the_first_agent_on_the_surface(self):
        with self._runtime():
            streamed = [chunk.delta for chunk in ChatService().execute_stream_sync(self._request(surface="rest")) if chunk.delta]

        assert streamed == ["public"]

    def test_a_request_naming_no_agent_while_none_is_on_its_surface_stays_a_400(self):
        with self._runtime():
            status, body = ChatService().process_chat_request(self._request(surface="mcp"))
            Runtime.current().deregister(Runtime.current().agents()["public"])
            emptied = ChatService().process_chat_request(self._request(surface="mcp"))

        assert (status, body) == (200, {"result": "public", "session_id": "s1"})
        assert emptied == (400, {"error": "No agent available", "session_id": "s1"})

    def test_prepare_agent_handler_takes_the_surface(self):
        # AG-UI and the queue runner prepare the handler themselves, between loading the session and running.
        with self._runtime():
            with pytest.raises(AgentNotFoundError, match="Agent 'internal' not found"):
                ChatService().prepare_agent_handler("s1", "internal", surface="rest")
            assert ChatService().prepare_agent_handler("s1", None, surface="rest").service.agent.name == "public"
            assert ChatService().prepare_agent_handler("s1", "internal").service.agent.name == "internal"


class TestTheGateThroughTheService:
    """With an `authorization` block the service refuses a request its principal may not make before a session
    is loaded, with the status the surfaces answer: 403 for an agent the caller sees and may not use, and the
    unknown agent's 404 for one it may not see (#603, iteration 18). Nothing mocked: `assistant` is private and
    granted to alice, `status` is public and granted to nobody."""

    ALICE = Principal(subject="alice", provider="static", namespace="static")
    BOB = Principal(subject="bob", provider="static", namespace="static")

    @pytest.fixture
    def gated(self, authorization, surface_agent):
        from agentkernel.core.session.in_memory import InMemorySessionStore

        authorization(grants=[{"subjects": ["user:alice"], "agents": ["assistant"], "level": "read"}])
        runtime = Runtime(InMemorySessionStore())
        runtime.register(surface_agent("assistant"))
        status = surface_agent("status")
        status._set_descriptor(status.descriptor.model_copy(update={"visibility": "public"}))
        runtime.register(status)
        return runtime

    @staticmethod
    def _request(agent, principal=None) -> BaseRunRequest:
        return BaseRunRequest(prompt="hi", session_id="s1", agent=agent, principal=principal)

    def test_a_principal_with_a_level_is_served(self, gated):
        with gated:
            assert ChatService().process_chat_request(self._request("assistant", self.ALICE)) == (200, {"result": "assistant", "session_id": "s1"})

    @pytest.mark.asyncio
    async def test_it_is_served_on_the_async_path_too(self, gated):
        # The check is synchronous and is reached here from inside the event loop.
        with gated:
            status, body = await ChatService().process_async_chat_request(self._request("assistant", self.ALICE))

        assert (status, body) == (200, {"result": "assistant", "session_id": "s1"})

    def test_an_agent_the_caller_may_not_see_is_the_unknown_agents_404_and_loads_no_session(self, gated):
        store = gated.sessions()
        with gated:
            with patch.object(store, "load", wraps=store.load) as load:
                hidden = ChatService().process_chat_request(self._request("assistant", self.BOB))
                unknown = ChatService().process_chat_request(self._request("ghost", self.BOB))
            load.assert_not_called()

        assert hidden == (404, {"error": "Agent 'assistant' not found", "session_id": "s1"})
        assert unknown == (404, {"error": "Agent 'ghost' not found", "session_id": "s1"})

    def test_an_agent_the_caller_sees_and_may_not_use_is_a_403(self, gated):
        store = gated.sessions()
        with gated:
            with patch.object(store, "load", wraps=store.load) as load:
                status, body = ChatService().process_chat_request(self._request("status", self.BOB))
            load.assert_not_called()

        assert (status, body) == (403, {"error": "Principal 'bob' holds no level on agent 'status'", "session_id": "s1"})

    @pytest.mark.asyncio
    async def test_the_async_wrapper_answers_the_same_two_statuses(self, gated):
        with gated:
            hidden, _ = await ChatService().process_async_chat_request(self._request("assistant", self.BOB))
            forbidden, _ = await ChatService().process_async_chat_request(self._request("status", self.BOB))

        assert (hidden, forbidden) == (404, 403)

    def test_a_request_nobody_authenticated_is_the_anonymous_principal(self, gated):
        with gated:
            status, body = ChatService().process_chat_request(self._request("assistant"))

        assert (status, body) == (404, {"error": "Agent 'assistant' not found", "session_id": "s1"})

    @pytest.mark.asyncio
    async def test_a_stream_is_refused_before_it_opens(self, gated):
        with gated:
            with pytest.raises(AgentNotFoundError, match="Agent 'assistant' not found"):
                await ChatService().execute_stream(self._request("assistant", self.BOB))
            with pytest.raises(PermissionError, match="holds no level on agent 'status'"):
                await ChatService().execute_stream(self._request("status", self.BOB))

    def test_the_sync_stream_is_refused_before_it_opens(self, gated):
        with gated:
            with pytest.raises(AgentNotFoundError, match="Agent 'assistant' not found"):
                ChatService().execute_stream_sync(self._request("assistant", self.BOB))

    @pytest.mark.asyncio
    async def test_a_stream_opens_for_a_principal_with_a_level(self, gated):
        # Checked as nobody, alice would be refused the agent only she is granted.
        with gated:
            chunks = [chunk async for chunk in await ChatService().execute_stream(self._request("assistant", self.ALICE))]

        assert ([chunk.error for chunk in chunks if chunk.error], [chunk.delta for chunk in chunks if chunk.delta]) == ([], ["assistant"])

    def test_the_sync_stream_opens_for_a_principal_with_a_level(self, gated):
        with gated:
            chunks = list(ChatService().execute_stream_sync(self._request("assistant", self.ALICE)))

        assert ([chunk.error for chunk in chunks if chunk.error], [chunk.delta for chunk in chunks if chunk.delta]) == ([], ["assistant"])

    def test_a_request_naming_no_agent_is_decided_for_the_default_agent(self, gated):
        # `assistant` is the default. Alice runs it; to Bob, who may not see it, there is no agent to default to.
        with gated:
            alice = ChatService().process_chat_request(self._request(None, self.ALICE))
            bob = ChatService().process_chat_request(self._request(None, self.BOB))

        assert alice == (200, {"result": "assistant", "session_id": "s1"})
        assert bob == (400, {"error": "No agent available", "session_id": "s1"})

    def test_a_session_another_principal_owns_is_a_403(self, authorization, surface_agent):
        # Carol may use the agent, but the session is Alice's: the ownership check refuses her run (#603).
        from agentkernel.core.session.in_memory import InMemorySessionStore

        authorization(grants=[{"subjects": ["user:alice", "user:carol"], "agents": ["assistant"], "level": "read"}])
        runtime = Runtime(InMemorySessionStore())
        runtime.register(surface_agent("assistant"))
        carol = Principal(subject="carol", provider="static", namespace="static")

        with runtime:
            owner = ChatService().process_chat_request(self._request("assistant", self.ALICE))
            intruder = ChatService().process_chat_request(self._request("assistant", carol))

        assert owner[0] == 200
        assert intruder == (403, {"error": "Session 's1' belongs to another principal", "session_id": "s1"})
        assert runtime.sessions().load("s1").get_owner().subject == "alice"

    def test_prepare_agent_handler_takes_the_principal(self, gated):
        with gated:
            assert ChatService().prepare_agent_handler("s1", "assistant", principal=self.ALICE).service.agent.name == "assistant"
            with pytest.raises(AgentNotFoundError):
                ChatService().prepare_agent_handler("s1", "assistant", principal=self.BOB)
            with pytest.raises(AgentNotFoundError):
                ChatService().prepare_agent_handler("s1", "assistant")


class _ActingUserRunner(Runner):
    """Records the run principal's subject visible from inside the run, the way a hook or tool would
    read it; None for an anonymous run."""

    def __init__(self):
        super().__init__("ActingUserRunner")
        self.seen: list = []

    @staticmethod
    def _subject(session):
        principal = session.get_principal()
        return None if principal is None or principal.is_anonymous else principal.subject

    async def run(self, agent, session, requests):
        self.seen.append(self._subject(session))
        return AgentReplyText(response="ok")

    async def stream(self, agent, session, requests):
        # A runner owns its own boundaries. Worth knowing why the tests below also assert on errors:
        # ChatService.execute_stream converts a mid-stream raise into an error chunk, so asserting
        # `seen` alone could not tell a working stream from a broken one.
        self.seen.append(self._subject(session))
        yield MessageStart(message_id="acting-1")
        yield TextDelta(message_id="acting-1", content="ok")
        yield MessageEnd(message_id="acting-1")


class _ActingUserAgent(Agent):
    def __init__(self, runner: _ActingUserRunner):
        super().__init__(ACTING_USER_AGENT, runner)

    def get_description(self) -> str:
        return "Acting-user propagation test agent"

    def override_system_prompt(self, prompt):
        pass

    def attach_tool(self, tool):
        pass


class TestPrincipalPropagation:
    """A run whose request carries a principal exposes it through Session.get_principal(), so hooks
    and tools can attribute work to the caller (#603 iteration 2)."""

    @pytest.fixture
    def runner(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()
        capturing_runner = _ActingUserRunner()
        agent = _ActingUserAgent(capturing_runner)
        Runtime.current().register(agent)
        yield capturing_runner
        Runtime.current().deregister(agent)
        AKConfig._reset()

    def _request(self, session_id: str, subject=None) -> BaseRunRequest:
        principal = Principal(subject=subject, provider="static", namespace="static") if subject else None
        return BaseRunRequest(prompt="hi", session_id=session_id, agent=ACTING_USER_AGENT, principal=principal)

    @pytest.mark.asyncio
    async def test_execute_exposes_the_principal(self, runner):
        await ChatService().execute(self._request("s-acting-1", subject="u-1"))
        assert runner.seen == ["u-1"]

    def test_execute_sync_exposes_the_principal(self, runner):
        ChatService().execute_sync(self._request("s-acting-2", subject="u-2"))
        assert runner.seen == ["u-2"]

    @pytest.mark.asyncio
    async def test_execute_stream_exposes_the_principal(self, runner):
        chunks = await ChatService().execute_stream(self._request("s-acting-3", subject="u-3"))
        collected = [chunk async for chunk in chunks]
        assert runner.seen == ["u-3"]
        # execute_stream turns a mid-stream raise into an error chunk, so asserting `seen` alone
        # cannot tell a working stream from a broken one.
        assert [chunk.error for chunk in collected if chunk.error] == []

    def test_execute_stream_sync_exposes_the_principal(self, runner):
        list(ChatService().execute_stream_sync(self._request("s-acting-4", subject="u-4")))
        assert runner.seen == ["u-4"]

    @pytest.mark.asyncio
    async def test_request_without_a_principal_runs_anonymous(self, runner):
        await ChatService().execute(self._request("s-acting-5"))
        assert runner.seen == [None]

    @pytest.mark.asyncio
    async def test_the_principal_does_not_survive_into_the_next_run_of_the_same_session(self, runner):
        """Runtime unpublishes the principal when a run ends, so it is per-run and never attributed
        to a later, unauthenticated request on the same session."""
        service = ChatService()
        await service.execute(self._request("s-acting-6", subject="u-6"))
        await service.execute(self._request("s-acting-6"))
        assert runner.seen == ["u-6", None]


class TestPrepareAgentHandler:
    def test_returns_the_initialized_handler(self):
        handler = _mock_handler()
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            prepared = ChatService().prepare_agent_handler("s1", "a1")
        assert prepared is handler
        handler.initialize.assert_called_once_with("s1", "a1", surface=None, principal=None)

    def test_the_surface_of_the_request_reaches_the_handler(self):
        handler = _mock_handler(AgentReplyText(response="ok"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            ChatService().execute_sync(BaseRunRequest(prompt="hi", session_id="s1", agent="a1", surface="rest"))
        handler.initialize.assert_called_once_with("s1", "a1", surface="rest", principal=None)

    def test_the_principal_of_the_request_reaches_the_handler(self):
        alice = Principal(subject="alice", provider="static", namespace="static")
        handler = _mock_handler(AgentReplyText(response="ok"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            ChatService().execute_sync(BaseRunRequest(prompt="hi", session_id="s1", agent="a1", principal=alice))
        handler.initialize.assert_called_once_with("s1", "a1", surface=None, principal=alice)

    def test_unknown_agent_raises(self):
        handler = _mock_handler()
        handler.initialize.side_effect = AgentNotFoundError("missing")
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            with pytest.raises(AgentNotFoundError, match="Agent 'missing' not found"):
                ChatService().prepare_agent_handler("s1", "missing")


class TestEnsureAgentAvailable:
    def test_named_miss_raises(self):
        from agentkernel.core.service import AgentService
        from agentkernel.core.session.in_memory import InMemorySessionStore

        runtime = Runtime(InMemorySessionStore())
        with runtime:
            with pytest.raises(AgentNotFoundError, match="Agent 'missing' not found"):
                AgentService().ensure_agent_available("missing")

    def test_unnamed_with_empty_registry_raises(self):
        from agentkernel.core.service import AgentService
        from agentkernel.core.session.in_memory import InMemorySessionStore

        runtime = Runtime(InMemorySessionStore())
        with runtime:
            with pytest.raises(ValueError, match="No agent available"):
                AgentService().ensure_agent_available(None)

    def test_named_hit_does_not_select_or_load(self):
        from agentkernel.core.service import AgentService
        from agentkernel.core.session.in_memory import InMemorySessionStore

        capturing_runner = _ActingUserRunner()
        agent = _ActingUserAgent(capturing_runner)
        runtime = Runtime(InMemorySessionStore())
        runtime.register(agent)
        with runtime:
            service = AgentService()
            service.ensure_agent_available(ACTING_USER_AGENT)
            assert service.agent is None
            assert service.session is None

    def test_initialize_refuses_an_agent_only_the_registry_knows_before_selecting(self, descriptor_only_registry):
        """`initialize` is where the agent runs. One a shared registry knows from another process cannot be selected
        here, so the request fails before a session is loaded rather than opening a stream that can only carry an
        error: as the unknown agent it is to this process when it is named, as `No agent available` when none is."""
        from agentkernel.core.chat_service import AgentHandler
        from agentkernel.core.model import AgentDescriptor
        from agentkernel.core.session.in_memory import InMemorySessionStore

        store = InMemorySessionStore()
        registry = descriptor_only_registry([AgentDescriptor(id="billing", name="billing")])
        with Runtime(store, registry=registry):
            with patch.object(store, "load", wraps=store.load) as load:
                with pytest.raises(AgentNotFoundError, match="Agent 'billing' not found"):
                    AgentHandler().initialize("s1", "billing")
                with pytest.raises(ValueError, match="No agent available"):
                    AgentHandler().initialize("s1", None)
                load.assert_not_called()

    def test_initialize_does_not_load_a_session_for_an_unknown_agent(self):
        from agentkernel.core.chat_service import AgentHandler
        from agentkernel.core.session.in_memory import InMemorySessionStore

        store = InMemorySessionStore()
        runtime = Runtime(store)
        with runtime:
            with patch.object(store, "load", wraps=store.load) as load:
                with pytest.raises(AgentNotFoundError, match="Agent 'missing' not found"):
                    AgentHandler().initialize("s1", "missing")
                load.assert_not_called()


class _IncrementalRunner(Runner):
    """Streams like a framework SDK does: awaits between events, with a background task running.

    Both halves matter to #741. The awaits are what a buffering bridge hid — every event was
    produced before the caller saw any. The background task is the shape's standing risk: a
    heartbeat or prefetch the SDK started must keep getting loop time while the pump is between
    items.
    """

    def __init__(self):
        super().__init__("IncrementalRunner")
        self.timeline: list = []
        self.heartbeats = 0
        self.torn_down = False

    async def run(self, agent, session, requests):
        return AgentReplyText(response="ok")

    async def stream(self, agent, session, requests):
        async def _heartbeat():
            while True:
                await asyncio.sleep(0.005)
                self.heartbeats += 1

        beat = asyncio.get_running_loop().create_task(_heartbeat())
        try:
            yield MessageStart(message_id="incr-1")
            for index in range(3):
                await asyncio.sleep(0.05)
                self.timeline.append(f"produced-{index}")
                yield TextDelta(message_id="incr-1", content=str(index))
            yield MessageEnd(message_id="incr-1")
        finally:
            beat.cancel()
            self.torn_down = True


class _IncrementalAgent(Agent):
    def __init__(self, runner: _IncrementalRunner):
        super().__init__(INCREMENTAL_AGENT, runner)

    def get_description(self) -> str:
        return "Incremental sync streaming test agent"

    def override_system_prompt(self, prompt):
        pass

    def attach_tool(self, tool):
        pass


class TestSyncStreamIsIncremental:
    """The sync streaming surfaces deliver chunks mid-run, not as one burst at the end (#741).

    Driven through the real Runtime rather than a mocked handler, because what is being asserted
    is the event loop's behaviour across the sync/async bridge.
    """

    @pytest.fixture
    def runner(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()
        streaming_runner = _IncrementalRunner()
        agent = _IncrementalAgent(streaming_runner)
        Runtime.current().register(agent)
        yield streaming_runner
        Runtime.current().deregister(agent)
        AKConfig._reset()

    def _request(self, session_id: str) -> BaseRunRequest:
        return BaseRunRequest(prompt="hi", session_id=session_id, agent=INCREMENTAL_AGENT)

    def test_execute_stream_sync_hands_over_each_chunk_before_the_next_is_produced(self, runner):
        for chunk in ChatService().execute_stream_sync(self._request("s-incr-1")):
            if chunk.delta:
                runner.timeline.append(f"consumed-{chunk.delta}")

        assert runner.timeline == ["produced-0", "consumed-0", "produced-1", "consumed-1", "produced-2", "consumed-2"]

    def test_runner_background_work_keeps_running_across_chunks(self, runner):
        beats = []
        for chunk in ChatService().execute_stream_sync(self._request("s-incr-2")):
            if chunk.delta:
                beats.append(runner.heartbeats)

        assert beats[0] > 0, "the runner's background task got no loop time before the first chunk"
        assert beats[-1] > beats[0], "the runner's background task stopped advancing once chunks started arriving"

    def test_the_run_ends_on_one_clean_done_chunk(self, runner):
        """Pumping the run step by step must not disturb the contextvars it sets on entry and
        resets on exit (the current session, the current agent): getting that wrong ends every
        sync stream on a spurious error chunk after the real terminal one.
        """
        chunks = list(ChatService().execute_stream_sync(self._request("s-incr-4")))

        assert [chunk.error for chunk in chunks if chunk.error] == []
        assert [chunk.done for chunk in chunks].count(True) == 1
        assert chunks[-1].done is True

    def test_a_second_run_on_the_same_session_is_unaffected(self, runner):
        """The first run's context must be fully unwound: a session left mid-context would fail
        the next request on it, which is the durable half of the same defect."""
        service = ChatService()
        list(service.execute_stream_sync(self._request("s-incr-5")))
        chunks = list(service.execute_stream_sync(self._request("s-incr-5")))

        assert [chunk.error for chunk in chunks if chunk.error] == []

    def test_abandoning_the_stream_tears_the_run_down_there_and_then(self, runner):
        """A consumer that stops reading must still end the run: the runner's own cleanup, and
        Runtime.stream's (releasing the session lock, clearing the volatile cache), have to happen
        at close, not whenever the abandoned generator is eventually garbage collected."""
        stream = ChatService().execute_stream_sync(self._request("s-incr-3"))
        next(stream)
        stream.close()

        assert runner.torn_down is True


class TestUserIdIsRefused:
    """``user_id`` left the request models (#603): a body still carrying one is refused before anything runs."""

    @pytest.mark.asyncio
    async def test_a_request_carrying_user_id_is_rejected_before_anything_runs(self):
        handler = _mock_handler(AgentReplyText(response="never"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            with pytest.raises(ValueError, match="user_id is not a request field"):
                await ChatService().execute(BaseRunRequest(prompt="hi", session_id="s1", user_id="u-1"))
        handler.run_async.assert_not_called()

    def test_the_sync_path_refuses_it_too(self):
        handler = _mock_handler(AgentReplyText(response="never"))
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=handler):
            with pytest.raises(ValueError, match="user_id is not a request field"):
                ChatService().execute_sync(BaseRunRequest(prompt="hi", session_id="s1", user_id="u-1"))
        handler.run_sync.assert_not_called()
