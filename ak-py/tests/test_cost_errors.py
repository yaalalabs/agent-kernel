"""
The gateway error seam (#954, spec.md "GatewayError, GatewayAdminError and the error seam").

A model call the gateway refuses reaches every surface with the gateway's status and its own message, and a failed
admin call reaches it as 500 "Internal server error" with the detail kept out of every body. Nothing in core raises
either error: the adapters' shared formatter re-raises one it finds in the chain. Here a fake adapter calls
user_facing_error_message the way the 14 adapter catch sites do; the per-framework matrix waits for the bindings.
"""

from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from agentkernel.api.handler import AgentRESTRequestHandler
from agentkernel.core.chat_service import ChatService
from agentkernel.core.model import AgentReplyText, BaseRunRequest, StreamChunk
from agentkernel.core.util.error_util import ErrorUtil, GatewayAdminError, GatewayError, user_facing_error_message

REFUSAL = GatewayError(429, "Budget exceeded for this key")


def _admin_error() -> GatewayAdminError:
    return GatewayAdminError("create_user_key", 503, "upstream said: sk-ak-secret is invalid")


def _wrapped(error: BaseException) -> RuntimeError:
    """What a framework does: its own exception, printing its cause, raised from the gateway's."""
    try:
        raise RuntimeError(f"model call failed: {error!r} {getattr(error, 'detail', '')}") from error
    except RuntimeError as wrapper:
        return wrapper


def _adapter_run(error: BaseException):
    """An adapter's run: catch everything and reply through the shared formatter (e.g. framework/openai/openai.py:280)."""

    def run(requests, principal=None, request_id=None):
        try:
            raise _wrapped(error)
        except Exception as e:
            return AgentReplyText(response=user_facing_error_message(e))

    return run


def _handler(run=None, stream=None) -> MagicMock:
    handler = MagicMock()
    handler.get_response_session_id.side_effect = lambda sid: sid
    if run is not None:
        handler.run_sync.side_effect = run
    if stream is not None:
        handler.run_stream_sync.side_effect = stream
    return handler


class TestTheErrors:
    def test_a_gateway_error_is_its_message(self):
        assert (str(REFUSAL), REFUSAL.status_code, REFUSAL.message) == ("Budget exceeded for this key", 429, "Budget exceeded for this key")

    @pytest.mark.parametrize("status, expected", [(429, 429), (400, 400), (599, 599), (200, 502), (302, 502), (600, 502)])
    def test_the_answered_status_is_an_http_error_status(self, status, expected):
        assert GatewayError(status, "x").http_status == expected

    def test_an_admin_error_never_shows_its_detail(self):
        error = _admin_error()
        assert str(error) == "Internal server error"
        assert error.args == ("Internal server error",)
        assert "sk-ak-secret" not in repr(error)
        assert (error.operation, error.status_code, error.detail) == ("create_user_key", 503, "upstream said: sk-ak-secret is invalid")


class TestTheChainWalk:
    def test_it_finds_a_gateway_error_through_cause_and_context(self):
        assert ErrorUtil.gateway_error(_wrapped(REFUSAL)) is REFUSAL
        try:
            try:
                raise REFUSAL
            except GatewayError:
                raise ValueError("while handling")
        except ValueError as by_context:
            assert ErrorUtil.gateway_error(by_context) is REFUSAL

    def test_it_finds_nothing_in_an_ordinary_error(self):
        assert ErrorUtil.gateway_error(RuntimeError("plain")) is None

    def test_a_cycle_ends_the_walk(self):
        a, b = RuntimeError("a"), RuntimeError("b")
        a.__cause__, b.__cause__ = b, a
        assert ErrorUtil.gateway_error(a) is None

    def test_the_walk_stops_after_twenty_links(self):
        head = current = RuntimeError("0")
        for i in range(1, 25):
            current.__cause__ = RuntimeError(str(i))
            current = current.__cause__
        current.__cause__ = REFUSAL
        assert ErrorUtil.gateway_error(head) is None

    def test_error_text_is_the_gateway_text_never_the_wrapper(self):
        assert ErrorUtil.error_text(_wrapped(REFUSAL)) == "Budget exceeded for this key"
        assert ErrorUtil.error_text(_wrapped(_admin_error())) == "Internal server error"
        assert ErrorUtil.error_text(RuntimeError("plain")) == "plain"


class TestTheFormatterReRaises:
    def test_a_wrapped_gateway_error_is_raised_from_the_wrapper(self):
        wrapper = _wrapped(REFUSAL)
        with pytest.raises(GatewayError) as raised:
            user_facing_error_message(wrapper)
        assert raised.value is REFUSAL and REFUSAL.__cause__ is wrapper

    def test_the_gateway_error_itself_is_raised_without_becoming_its_own_cause(self):
        error = GatewayError(402, "pay up")
        with pytest.raises(GatewayError):
            user_facing_error_message(error)
        assert error.__cause__ is not error

    def test_an_ordinary_error_is_still_formatted(self):
        assert user_facing_error_message(RuntimeError("model exploded")) == "Error: model exploded"


class TestTheChatSurfaces:
    def test_a_refusal_answers_with_the_gateway_status_and_message(self):
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=_handler(run=_adapter_run(REFUSAL))):
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert (status, body) == (429, {"error": "Budget exceeded for this key", "session_id": "s1"})

    def test_a_refusal_on_the_rest_surface_is_an_http_error_with_the_gateway_status(self):
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=_handler(run=_adapter_run(REFUSAL))):
            with pytest.raises(HTTPException) as raised:
                ChatService(rest_api_mode=True).process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert (raised.value.status_code, raised.value.detail["error"]) == (429, "Budget exceeded for this key")

    def test_an_admin_failure_answers_500_without_its_detail(self):
        with patch("agentkernel.core.chat_service.AgentHandler", return_value=_handler(run=_adapter_run(_admin_error()))):
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1"))
        assert (status, body) == (500, {"error": "Internal server error", "session_id": "s1"})

    @pytest.mark.parametrize("error, expected", [(REFUSAL, "Budget exceeded for this key"), (_admin_error(), "Internal server error")])
    def test_a_stream_ends_with_the_gateway_text_only(self, error, expected):
        def stream(requests, principal=None, request_id=None):
            yield StreamChunk(delta="partial")
            raise _wrapped(error)

        with patch("agentkernel.core.chat_service.AgentHandler", return_value=_handler(stream=stream)):
            frames = list(ChatService().process_stream_chat_sync(BaseRunRequest(prompt="hi", session_id="s1")))
        assert expected in frames[-1]
        assert not any("sk-ak-secret" in frame or "model call failed" in frame for frame in frames)

    @pytest.mark.asyncio
    async def test_a_refusal_before_the_stream_opens_is_the_gateway_status(self):
        async def start():
            raise REFUSAL

        with pytest.raises(HTTPException) as raised:
            await AgentRESTRequestHandler._stream_reply(BaseRunRequest(prompt="hi", session_id="s1"), start)
        assert (raised.value.status_code, raised.value.detail) == (429, "Budget exceeded for this key")

    @pytest.mark.asyncio
    async def test_an_admin_failure_before_the_stream_opens_is_a_500_without_detail(self):
        async def start():
            raise _wrapped(_admin_error())

        with pytest.raises(HTTPException) as raised:
            await AgentRESTRequestHandler._stream_reply(BaseRunRequest(prompt="hi", session_id="s1"), start)
        assert (raised.value.status_code, raised.value.detail) == (500, "Streaming failed: Internal server error")
