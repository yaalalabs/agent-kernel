"""#959: file bytes never ride the queue. Every edge that enqueues a client's chat body saves its files to the attachment
store first and queues only their ids: the REST chat routes (covered in test_pipeline_request_handler.py), the AWS
Lambda REST and WebSocket routers, and the ECS WebSocket chat route. The same AWS routers queue a HITL resume that
carries no prompt."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agentkernel.core.config import _APIConfig, _ExecutionConfig, _MultimodalConfig
from agentkernel.core.model import ChatRunRequest, ExecutionMode, Principal
from agentkernel.core.multimodal.storage import AttachmentStorageManager
from agentkernel.core.multimodal.storage.in_memory import InMemoryAttachmentStore
from agentkernel.deployment.aws.containerized.core.api.websocket_api import ECSWebSocketRequestHandler
from agentkernel.deployment.aws.core.sqs_handler import SQSHandler
from agentkernel.deployment.aws.serverless.core.router.rest_lambda import DefaultEndpointsHandler
from agentkernel.deployment.aws.serverless.core.router.ws_lambda import SystemRoutesHandler
from agentkernel.pipeline.attachments import AttachmentOffloader

REST_LAMBDA_MODULE = "agentkernel.deployment.aws.serverless.core.router.rest_lambda"
WS_LAMBDA_MODULE = "agentkernel.deployment.aws.serverless.core.router.ws_lambda"
ECS_MODULE = "agentkernel.deployment.aws.containerized.core.api.websocket_api"

ALICE = Principal(subject="alice", provider="static", namespace="static")
BASE64_HELLO = "aGVsbG8="  # "hello"
FILE = {"file_data": BASE64_HELLO, "name": "a.txt", "mime_type": "text/plain"}
FILE_BODY = {"prompt": "hi", "session_id": "s1", "files": [FILE]}
RESUME_BODY = {"session_id": "s1", "resume": {"decisions": [{"id": "t1", "status": "approved"}]}}


@pytest.fixture(autouse=True)
def config(monkeypatch):
    """What the offloader and the AWS chat routes read: multimodal on over a store the agent runner can read."""
    cfg = SimpleNamespace(
        websocket_api=SimpleNamespace(
            endpoint_url="https://example.execute-api.us-east-1.amazonaws.com/prod",
            connection_table=SimpleNamespace(table_name="ak-connections", ttl=3600),
            chat_route="chat",
        ),
        execution=_ExecutionConfig(mode=ExecutionMode.REST_SYNC),
        identity=None,
        registry=None,
        authorization=None,
        api=_APIConfig(),
        multimodal=_MultimodalConfig(enabled=True, storage_type="in_memory"),
    )
    cfg.execution.queues.input.url = "https://sqs.test/input"
    monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: cfg))
    # The in-memory store stands in for redis or dynamodb: shared, as the agent runner needs it to be.
    monkeypatch.setattr(AttachmentStorageManager, "store_is_shared", classmethod(lambda cls: True))
    InMemoryAttachmentStore._attachments.clear()
    InMemoryAttachmentStore._index.clear()
    yield cfg
    InMemoryAttachmentStore._attachments.clear()
    InMemoryAttachmentStore._index.clear()


def _stored(session_id: str, queued_body: dict) -> list[str]:
    """The data of each attachment the queued body references, read back from the store as the runner would."""
    ids = [req["attachment_id"] for req in queued_body["requests"] if req["type"] == "attachment_ref"]
    return [attachment.data for attachment in AttachmentStorageManager(session_id).get_attachment_data(ids)]


def _assert_the_resume_is_queued(queued_body: dict) -> None:
    """A HITL decision with no prompt passes the SQS message check (direct mode used to resume it in place)."""
    message = SQSHandler.QueueMessageBody.model_validate(queued_body)
    decision = message.model_dump()["resume"]["decisions"][0]
    assert (decision["id"], decision["status"]) == ("t1", "approved")


def _assert_only_ids_were_queued(queued_body: dict) -> None:
    assert not queued_body.get("files") and not queued_body.get("images")
    assert [req["type"] for req in queued_body["requests"]] == ["text", "attachment_ref"]
    assert _stored("s1", queued_body) == [BASE64_HELLO]


class TestAttachmentOffloader:
    def test_file_bytes_are_saved_and_the_body_carries_their_id(self):
        body = ChatRunRequest(**FILE_BODY)

        AttachmentOffloader(transport_type="sqs").offload(body)

        _assert_only_ids_were_queued(json.loads(body.model_dump_json(exclude_none=True)))

    def test_an_image_is_saved_too(self):
        body = ChatRunRequest(prompt="hi", session_id="s1", images=[{"image_data": f"data:image/png;base64,{BASE64_HELLO}", "name": "a.png"}])

        AttachmentOffloader(transport_type="sqs").offload(body)

        assert body.images is None
        assert [req.type for req in body.requests] == ["text", "attachment_ref"]

    def test_a_link_travels_untouched(self):
        body = ChatRunRequest(prompt="hi", session_id="s1", files=[{**FILE, "file_data": "https://example.com/a.txt"}])

        AttachmentOffloader(transport_type="sqs").offload(body)

        assert body.requests[1].file_data == "https://example.com/a.txt"

    def test_a_link_needs_no_multimodal(self, config):
        config.multimodal = _MultimodalConfig()
        body = ChatRunRequest(prompt="hi", session_id="s1", files=[{**FILE, "file_data": "https://example.com/a.txt"}])

        AttachmentOffloader(transport_type="sqs").offload(body)

        assert body.files[0].file_data == "https://example.com/a.txt" and body.requests is None

    def test_a_text_chat_is_left_alone(self):
        body = ChatRunRequest(prompt="hi", session_id="s1")

        AttachmentOffloader(transport_type="sqs").offload(body)

        assert body.requests is None

    def test_the_in_memory_transport_keeps_the_bytes_in_the_body(self, config):
        config.multimodal = _MultimodalConfig()  # refused on a broker, fine in-process
        body = ChatRunRequest(**FILE_BODY)

        AttachmentOffloader(transport_type="in_memory").offload(body)

        assert body.files[0].file_data == BASE64_HELLO and body.requests is None

    def test_a_deferred_request_saves_and_keeps_no_file(self):
        body = ChatRunRequest(**FILE_BODY, schedule={"at": "2099-01-01T00:00:00"})

        AttachmentOffloader(transport_type="sqs").offload(body)

        assert body.files is None and body.requests is None
        assert InMemoryAttachmentStore._attachments == {}

    @pytest.mark.parametrize(
        "change, fragment",
        [
            (lambda cfg, mp: setattr(cfg, "multimodal", _MultimodalConfig()), "multimodal support is disabled"),
            (
                lambda cfg, mp: mp.setattr(AttachmentStorageManager, "store_is_shared", classmethod(lambda cls: False)),
                "keeps files in the process that saved them, but on the 'sqs' transport",
            ),
            (lambda cfg, mp: setattr(cfg, "api", _APIConfig(max_file_size=4)), "File a.txt exceeds maximum size"),
        ],
    )
    def test_files_that_cannot_be_saved_where_the_runner_reads_them_are_refused(self, config, monkeypatch, change, fragment):
        change(config, monkeypatch)
        body = ChatRunRequest(**FILE_BODY)
        offloader = AttachmentOffloader(transport_type="sqs")

        assert fragment in offloader.refusal(body)
        with pytest.raises(ValueError, match="."):
            offloader.offload(body)
        assert InMemoryAttachmentStore._attachments == {}

    def test_startup_warns_when_uploads_would_be_refused(self, monkeypatch, caplog):
        monkeypatch.setattr(AttachmentStorageManager, "store_is_shared", classmethod(lambda cls: False))
        log = MagicMock()

        AttachmentOffloader(transport_type="sqs").warn_if_uploads_refused(log)

        assert "File uploads will be refused: multimodal.storage_type 'in_memory'" in log.warning.call_args.args[0]


class TestTheLambdaRESTRouter:
    def _event(self, body: dict) -> dict:
        return {"httpMethod": "POST", "path": "/api/v1/chat", "body": json.dumps({**body, "request_id": "r1"})}

    def test_only_the_attachment_ids_are_queued(self):
        handler = DefaultEndpointsHandler()
        event = self._event(FILE_BODY)

        with patch(f"{REST_LAMBDA_MODULE}.SQSHandler.send_message_to_input_queue", return_value={}) as send:
            handler._send_to_queue(handler._parse_body(event), event)

        _assert_only_ids_were_queued(send.call_args.kwargs["message_body"])

    def test_a_resume_without_a_prompt_is_queued(self):
        handler = DefaultEndpointsHandler()
        event = self._event(RESUME_BODY)

        with patch(f"{REST_LAMBDA_MODULE}.SQSHandler.send_message_to_input_queue", return_value={}) as send:
            handler._send_to_queue(handler._parse_body(event), event)

        _assert_the_resume_is_queued(send.call_args.kwargs["message_body"])

    def test_a_file_that_cannot_be_queued_is_a_400_and_nothing_is_sent(self, config):
        config.multimodal = _MultimodalConfig()
        handler = DefaultEndpointsHandler()

        with patch(f"{REST_LAMBDA_MODULE}.SQSHandler.send_message_to_input_queue") as send:
            status, body = handler._handle_rest_sync(self._event(FILE_BODY), None)

        assert status == 400
        assert "multimodal support is disabled" in body["error"]
        send.assert_not_called()


class TestTheLambdaWebSocketRouter:
    def _handler(self) -> SystemRoutesHandler:
        with patch(f"{WS_LAMBDA_MODULE}.WebSocketConnectionStore"):
            handler = SystemRoutesHandler()
        handler.get_principal = MagicMock(return_value=ALICE)
        return handler

    def _event(self, body: dict) -> dict:
        return {
            "requestContext": {"connectionId": "conn-1", "domainName": "example.execute-api.us-east-1.amazonaws.com", "stage": "prod"},
            "body": json.dumps({"request_id": "r1", "body": body}),
        }

    def test_only_the_attachment_ids_are_queued(self):
        with patch(f"{WS_LAMBDA_MODULE}.SQSHandler") as sqs:
            sqs.CustomAttribute = MagicMock(side_effect=lambda **kwargs: kwargs)
            status, _ = self._handler()._handle_chat(self._event(FILE_BODY))

        assert status == 200
        _assert_only_ids_were_queued(sqs.send_message_to_input_queue.call_args.kwargs["message_body"])

    def test_a_resume_without_a_prompt_is_queued(self):
        with patch(f"{WS_LAMBDA_MODULE}.SQSHandler") as sqs:
            sqs.CustomAttribute = MagicMock(side_effect=lambda **kwargs: kwargs)
            status, _ = self._handler()._handle_chat(self._event(RESUME_BODY))

        assert status == 200
        _assert_the_resume_is_queued(sqs.send_message_to_input_queue.call_args.kwargs["message_body"])

    def test_a_file_that_cannot_be_queued_is_a_400_naming_the_reason(self, config):
        config.multimodal = _MultimodalConfig()

        with patch(f"{WS_LAMBDA_MODULE}.SQSHandler") as sqs:
            status, body = self._handler()._handle_chat(self._event(FILE_BODY))

        assert status == 400
        assert "multimodal support is disabled" in body["message"]
        sqs.send_message_to_input_queue.assert_not_called()


class TestTheECSWebSocketChatRoute:
    def _handler(self) -> ECSWebSocketRequestHandler:
        handler = ECSWebSocketRequestHandler()
        ws = MagicMock()
        ws.get_principal.return_value = ALICE
        handler.get_websocket_handler = lambda: ws
        return handler

    def _request(self, body: dict) -> MagicMock:
        request = MagicMock()
        request.headers = {ECSWebSocketRequestHandler.CONNECTION_ID_HEADER: "c1"}
        request.body = AsyncMock(return_value=json.dumps({"request_id": "r1", "body": body}).encode())
        return request

    @pytest.mark.asyncio
    async def test_only_the_attachment_ids_are_queued(self):
        with patch(f"{ECS_MODULE}.SQSHandler") as sqs:
            response = await self._handler()._handle_chat(self._request(FILE_BODY))

        assert response.status_code == 200
        _assert_only_ids_were_queued(sqs.send_message_to_input_queue.call_args.kwargs["message_body"])

    @pytest.mark.asyncio
    async def test_a_resume_without_a_prompt_is_queued(self):
        with patch(f"{ECS_MODULE}.SQSHandler") as sqs:
            response = await self._handler()._handle_chat(self._request(RESUME_BODY))

        assert response.status_code == 200
        _assert_the_resume_is_queued(sqs.send_message_to_input_queue.call_args.kwargs["message_body"])

    @pytest.mark.asyncio
    async def test_a_file_that_cannot_be_queued_is_a_400_naming_the_reason(self, config):
        config.multimodal = _MultimodalConfig()

        with patch(f"{ECS_MODULE}.SQSHandler") as sqs:
            response = await self._handler()._handle_chat(self._request(FILE_BODY))

        assert response.status_code == 400
        assert "multimodal support is disabled" in json.loads(response.body)["message"]
        sqs.send_message_to_input_queue.assert_not_called()
