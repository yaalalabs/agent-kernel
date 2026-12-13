"""A request the AWS WebSocket entry points refuse is the caller's mistake (#925).

The WebSocket Lambda router and the ECS WebSocket API follow the REST Lambda router: a ``ValueError``
(a body that is not JSON, a ``user_id``, an internal field, a required field missing) is a 400 with its
reason and one WARNING; any other failure stays a 500 with an ERROR traceback.
"""

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agentkernel.core.config import _ExecutionConfig
from agentkernel.core.model import ExecutionMode, Principal
from agentkernel.deployment.aws.containerized.core.api.websocket_api import ECSWebSocketRequestHandler
from agentkernel.deployment.aws.serverless.core.router.rest_lambda import DefaultEndpointsHandler
from agentkernel.deployment.aws.serverless.core.router.ws_lambda import SystemRoutesHandler

ALICE = Principal(subject="alice", provider="static", namespace="static", groups=["ops"])
ENDPOINT = "https://abc.execute-api.us-east-1.amazonaws.com/prod"
WS_LAMBDA_MODULE = "agentkernel.deployment.aws.serverless.core.router.ws_lambda"
REST_LAMBDA_MODULE = "agentkernel.deployment.aws.serverless.core.router.rest_lambda"
ECS_MODULE = "agentkernel.deployment.aws.containerized.core.api.websocket_api"
# Short, so it survives the truncation pydantic applies to the input it echoes.
PROMPT = "p925"
GOOD_BODY = json.dumps({"request_id": "r1", "body": {"prompt": "hi", "session_id": "s1"}})

# Each is refused by the parse step with a ValueError (JSONDecodeError and ValidationError are ValueErrors).
BAD_BODIES = [
    pytest.param("hello", id="not-json"),
    pytest.param(json.dumps({"request_id": "r1", "body": {"prompt": PROMPT, "session_id": "s1", "requests": []}}), id="internal-field"),
    pytest.param(json.dumps({"request_id": "r1", "body": {"prompt": PROMPT, "session_id": "s1", "user_id": "u"}}), id="user-id"),
]


@pytest.fixture(autouse=True)
def config(monkeypatch):
    """What the deployment handlers read from configuration: a connection table, a chat route, an execution mode."""
    cfg = SimpleNamespace(
        websocket_api=SimpleNamespace(
            endpoint_url=ENDPOINT, connection_table=SimpleNamespace(table_name="ak-connections", ttl=3600), chat_route="chat"
        ),
        execution=_ExecutionConfig(mode=ExecutionMode.WEBSOCKET),
        identity=None,
    )
    monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: cfg))
    return cfg


def _assert_rejected_once(caplog) -> None:
    """One WARNING ``Rejected request: <exception type>``, no ERROR record (no traceback), and no prompt in the log."""
    assert [r.levelno for r in caplog.records if "Rejected request" in r.getMessage()] == [logging.WARNING]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert not [r for r in caplog.records if PROMPT in r.getMessage()]


# -- REST Lambda: the pattern the WebSocket entry points follow, pinned here for parity --------


def _rest_event(raw_body: str) -> dict:
    return {"httpMethod": "POST", "path": "/api/v1/chat", "body": raw_body}


def _endpoints_handler() -> DefaultEndpointsHandler:
    with patch(f"{REST_LAMBDA_MODULE}.ChatService"):
        return DefaultEndpointsHandler()


class TestRESTLambda:
    @pytest.mark.parametrize("raw_body", BAD_BODIES)
    def test_the_direct_chat_route_answers_400(self, raw_body, caplog):
        handler = _endpoints_handler()

        with caplog.at_level(logging.WARNING):
            response = handler._handle_agent_chat(_rest_event(raw_body), None)

        assert response["statusCode"] == 400
        handler._chat_service.process_chat_request.assert_not_called()
        _assert_rejected_once(caplog)

    @pytest.mark.parametrize("raw_body", BAD_BODIES)
    def test_a_queued_route_answers_400(self, raw_body, caplog):
        handler = _endpoints_handler()

        with patch(f"{REST_LAMBDA_MODULE}.SQSHandler") as sqs, caplog.at_level(logging.WARNING):
            status, _ = handler._handle_async_submit(_rest_event(raw_body), None)

        assert status == 400
        sqs.send_message_to_input_queue.assert_not_called()
        _assert_rejected_once(caplog)


# -- WebSocket Lambda ----------------------------------------------------------------------------


def _ws_event(raw_body: str) -> dict:
    return {
        "requestContext": {"connectionId": "conn-1", "domainName": "example.execute-api.us-east-1.amazonaws.com", "stage": "prod"},
        "body": raw_body,
    }


def _system_routes_handler(principal: Principal | None = ALICE) -> SystemRoutesHandler:
    with patch(f"{WS_LAMBDA_MODULE}.WebSocketConnectionStore"), patch(f"{WS_LAMBDA_MODULE}.ChatService"):
        handler = SystemRoutesHandler()
    handler.get_principal = MagicMock(return_value=principal)
    handler.broadcast = MagicMock()
    return handler


WS_HANDLERS = ["_handle_default", "_handle_direct_chat", "_handle_stream_direct", "_handle_queue_mode"]


class TestWebSocketLambda:
    @pytest.mark.parametrize("method", WS_HANDLERS)
    @pytest.mark.parametrize("raw_body", BAD_BODIES)
    def test_a_malformed_body_is_a_400_with_its_reason(self, method, raw_body, caplog):
        handler = _system_routes_handler()

        with patch(f"{WS_LAMBDA_MODULE}.SQSHandler") as sqs, caplog.at_level(logging.WARNING):
            status, body = getattr(handler, method)(_ws_event(raw_body))

        assert status == 400
        assert body["status"] == "FAILED"
        assert body["message"] not in ("Request processing failed", "Stream request processing failed")
        handler.get_principal.assert_not_called()  # refused before the principal lookup
        handler._chat_service.process_chat_request.assert_not_called()
        handler._chat_service.process_stream_chat_sync.assert_not_called()
        sqs.send_message_to_input_queue.assert_not_called()
        _assert_rejected_once(caplog)

    @pytest.mark.parametrize(
        ("frame", "reason"),
        [
            pytest.param({"request_id": "r1"}, "body is required", id="no-body"),
            pytest.param({"request_id": "r1", "body": {"prompt": "hi"}}, "session_id is required", id="no-session-id"),
        ],
    )
    def test_a_queued_frame_missing_a_required_field_is_a_400(self, frame, reason):
        handler = _system_routes_handler()

        with patch(f"{WS_LAMBDA_MODULE}.SQSHandler") as sqs:
            status, body = handler._handle_queue_mode(_ws_event(json.dumps(frame)))

        assert (status, body["message"]) == (400, reason)
        sqs.send_message_to_input_queue.assert_not_called()

    def test_a_refused_stream_still_pushes_its_error_chunk(self):
        handler = _system_routes_handler()
        handler._chat_service.process_stream_chat_sync.side_effect = ValueError("session_id is required")

        status, body = handler._handle_stream_direct(_ws_event(GOOD_BODY))

        assert (status, body["message"]) == (400, "session_id is required")
        chunk = handler.broadcast.call_args.kwargs["message"]
        assert (chunk["error"], chunk["done"], chunk["session_id"]) == ("session_id is required", True, "s1")

    @pytest.mark.parametrize("url", [None, ""])
    def test_an_unset_input_queue_url_is_direct_mode_not_a_400(self, config, url):
        config.execution.queues.input.url = url

        assert _system_routes_handler()._get_chat_handler_by_mode().__name__ == "_handle_direct_chat"

    @pytest.mark.parametrize("method", WS_HANDLERS)
    def test_a_server_fault_is_still_a_500(self, method):
        handler = _system_routes_handler()
        handler.get_principal.side_effect = RuntimeError("connection store unreachable")

        with patch(f"{WS_LAMBDA_MODULE}.SQSHandler"):
            status, _ = getattr(handler, method)(_ws_event(GOOD_BODY))

        assert status == 500


# -- ECS WebSocket -------------------------------------------------------------------------------


def _ecs_request(raw_body: str) -> MagicMock:
    request = MagicMock()
    request.headers = {ECSWebSocketRequestHandler.CONNECTION_ID_HEADER: "c1"}
    request.body = AsyncMock(return_value=raw_body.encode())
    return request


def _app_handler(principal: Principal | None = ALICE) -> tuple[ECSWebSocketRequestHandler, MagicMock]:
    handler = ECSWebSocketRequestHandler()
    ws = MagicMock()
    ws.get_principal.return_value = principal
    handler.get_websocket_handler = lambda: ws
    return handler, ws


class TestECSWebSocket:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw_body", BAD_BODIES)
    async def test_the_chat_route_answers_a_malformed_body_with_400(self, raw_body, caplog):
        handler, ws = _app_handler()
        chat = MagicMock()
        chat.process_async_chat_request = AsyncMock()
        handler.get_chat_service = lambda: chat

        with patch(f"{ECS_MODULE}.SQSHandler") as sqs, caplog.at_level(logging.WARNING):
            response = await handler._handle_chat(_ecs_request(raw_body))

        assert response.status_code == 400
        assert json.loads(response.body)["status"] == "FAILED"
        ws.get_principal.assert_not_called()
        chat.process_async_chat_request.assert_not_called()
        sqs.send_message_to_input_queue.assert_not_called()
        _assert_rejected_once(caplog)

    @pytest.mark.asyncio
    async def test_a_custom_route_answers_a_body_that_is_not_json_with_400(self, caplog):
        handler, ws = _app_handler()
        route = MagicMock()

        with caplog.at_level(logging.WARNING):
            response = await handler._wrap_custom_route(route)(request=_ecs_request("hello"))

        assert response.status_code == 400
        route.assert_not_called()
        ws.broadcast.assert_not_called()
        _assert_rejected_once(caplog)

    @pytest.mark.asyncio
    async def test_a_custom_route_still_receives_any_json_value(self):
        handler, _ = _app_handler()
        received = {}

        def route(ctx):
            received.update(ctx)

        response = await handler._wrap_custom_route(route)(request=_ecs_request("[1, 2]"))

        assert response.status_code == 200
        assert received["message"] == [1, 2]

    @pytest.mark.asyncio
    async def test_a_connection_without_a_principal_is_still_a_401(self):
        handler, _ = _app_handler(principal=None)

        response = await handler._handle_chat(_ecs_request(GOOD_BODY))

        assert response.status_code == 401
