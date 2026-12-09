import json
from unittest.mock import MagicMock, patch

import pytest

from agentkernel.core.config import _ExecutionConfig, _InputQueueConfig, _QueuesConfig
from agentkernel.core.model import Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.deployment.aws.serverless.core.router.ws_lambda import LambdaWSHandler, SystemRoutesHandler

USER_1 = Principal(subject="user-1", provider="static", namespace="static")


def _make_ws_event(session_id="s1", request_id="req-1"):
    return {
        "requestContext": {
            "connectionId": "conn-1",
            "domainName": "example.execute-api.us-east-1.amazonaws.com",
            "stage": "prod",
        },
        "body": json.dumps(
            {
                "request_id": request_id,
                "body": {
                    "prompt": "Hello",
                    "session_id": session_id,
                },
            }
        ),
    }


INPUT_QUEUE = _QueuesConfig(type="sqs", input=_InputQueueConfig(url="https://sqs.us-east-1.amazonaws.com/123/input"))


def _make_system_routes_handler(queues=INPUT_QUEUE):
    with (
        patch("agentkernel.deployment.aws.serverless.core.router.ws_lambda.AKConfig") as mock_config_cls,
        patch("agentkernel.deployment.aws.serverless.core.router.ws_lambda.WebSocketConnectionStore"),
    ):
        mock_config = MagicMock()
        mock_config.websocket_api.connection_table.table_name = "connections"
        mock_config.websocket_api.connection_table.ttl = 86400
        mock_config.websocket_api.chat_route = "/chat"
        mock_config.execution = _ExecutionConfig(queues=queues)
        mock_config_cls.get.return_value = mock_config
        handler = SystemRoutesHandler()
        handler._config = mock_config
    return handler


def _set_execution(handler, mode, message_type=None):
    """Swap in a real execution config (the predicates are properties, so a MagicMock would answer truthy)."""
    handler._config.execution = _ExecutionConfig(mode=mode, message_type=message_type, queues=INPUT_QUEUE)


def test_message_type_includes_stream_chunk():
    assert hasattr(LambdaWSHandler.MessageType, "STREAM_CHUNK")
    assert LambdaWSHandler.MessageType.STREAM_CHUNK.value == "STREAM_CHUNK"


def test_handle_chat_sends_to_sqs_and_returns_200():
    from agentkernel.core.model import ExecutionMode

    handler = _make_system_routes_handler()
    _set_execution(handler, ExecutionMode.ASYNC, "delta")

    event = _make_ws_event()

    handler.get_principal = MagicMock(return_value=USER_1)

    with (
        patch("agentkernel.deployment.aws.serverless.core.router.ws_lambda.AWSWebSocketHandler") as mock_ws_cls,
        patch("agentkernel.deployment.aws.serverless.core.router.ws_lambda.SQSHandler") as mock_sqs,
    ):
        mock_ws_cls.construct_endpoint_url.return_value = "https://example.execute-api.us-east-1.amazonaws.com/prod"
        mock_sqs.send_message_to_input_queue.return_value = {"MessageId": "msg-1"}
        mock_sqs.CustomAttribute = MagicMock(side_effect=lambda **kwargs: kwargs)
        mock_sqs.AttributeDataType.STRING = "String"

        status, body = handler._handle_chat(event)

    assert status == 200
    assert body["request_id"] == "req-1"
    mock_sqs.send_message_to_input_queue.assert_called_once()


def test_handle_chat_returns_500_on_error():
    handler = _make_system_routes_handler()

    event = _make_ws_event()
    handler.get_principal = MagicMock(side_effect=RuntimeError("connection error"))

    status, body = handler._handle_chat(event)

    assert status == 500
    assert body["status"] == "FAILED"


@pytest.mark.parametrize("message_type", ["complete", "delta"])
def test_the_chat_route_enqueues_in_both_message_types(message_type):
    from agentkernel.core.model import ExecutionMode

    handler = _make_system_routes_handler()
    _set_execution(handler, ExecutionMode.ASYNC, message_type)

    assert handler.get_routes()[handler.CHAT_ROUTE] == handler._handle_chat


def test_the_router_refuses_to_start_without_an_input_queue():
    """Every chat frame goes through the queue (#959): there is no in-process route to fall back to."""
    with pytest.raises(AKConfigError, match="needs execution.queues"):
        _make_system_routes_handler(queues=_QueuesConfig(type="sqs"))
