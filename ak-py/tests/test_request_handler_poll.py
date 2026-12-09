"""Tests for RequestHandler.poll_response: request_id and session_id travel as query
parameters. request_id is the sole lookup key; session_id is optional and used only
for logging/error messages, never validated against the stored response.

The handler polls full records (``get_record``) rather than bodies, so a stored status_code
reaches ``_build_sync_response`` on every queue-backed surface.
"""

from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentkernel.core.config import _ExecutionConfig, _InputQueueConfig, _QueuesConfig, _ResponseStoreConfig
from agentkernel.core.model import ExecutionMode
from agentkernel.pipeline.request_handler import RequestHandler


class _FakeRequestHandler(RequestHandler):
    def __init__(self, response_store):
        super().__init__()
        self._store = response_store

    def get_response_store(self):
        return self._store

    def get_transport(self):
        raise NotImplementedError


@pytest.fixture
def client_and_store():
    config = Mock()
    config.execution = _ExecutionConfig(
        mode=ExecutionMode.REST_ASYNC,
        queues=_QueuesConfig(type="sqs", input=_InputQueueConfig(url="https://sqs.example/input")),
        response_store=_ResponseStoreConfig(type="dynamodb", retry_count=1, delay=0),
    )
    config.api.max_file_size = 10_000_000
    config.multimodal.enabled = False  # RequestHandler checks the attachment store at construction
    config.authorization = None  # read as the routes are mounted (#603): a Mock attribute would read as a configured block

    store = Mock()
    store.get_record = Mock(return_value=None)

    with (
        patch("agentkernel.pipeline.client.AKConfig.get", return_value=config),
        patch("agentkernel.api.handler.Config.get", return_value=config),
    ):
        app = FastAPI()
        app.include_router(_FakeRequestHandler(store).get_router())
        yield TestClient(app), store, config


def test_poll_succeeds_with_request_id_in_query_string(client_and_store):
    client, store, _ = client_and_store
    store.get_record.return_value = {"request_id": "req-1", "body": {"reply": "hi"}}

    response = client.request("GET", RequestHandler.CHAT_POLL_PATH, params={"request_id": "req-1"})

    assert response.status_code == 200
    assert response.json() == {"reply": "hi"}
    store.get_record.assert_called_once_with("req-1", True)


def test_poll_accepts_optional_session_id_for_logging_only(client_and_store):
    """session_id, if sent, is not used as part of the lookup — request_id alone decides the result."""
    client, store, _ = client_and_store
    store.get_record.return_value = {"request_id": "req-1", "body": {"reply": "hi"}}

    response = client.request("GET", RequestHandler.CHAT_POLL_PATH, params={"request_id": "req-1", "session_id": "s-1"})

    assert response.status_code == 200
    store.get_record.assert_called_once_with("req-1", True)


def test_poll_missing_request_id_returns_400(client_and_store):
    client, store, _ = client_and_store

    response = client.request("GET", RequestHandler.CHAT_POLL_PATH)

    assert response.status_code == 400
    store.get_record.assert_not_called()


def test_poll_not_found_returns_404_with_session_id_in_detail(client_and_store):
    client, store, _ = client_and_store
    store.get_record.return_value = None

    response = client.request("GET", RequestHandler.CHAT_POLL_PATH, params={"request_id": "missing", "session_id": "s-1"})

    assert response.status_code == 404
    assert response.json()["detail"]["session_id"] == "s-1"


def test_poll_rejected_outside_rest_async_mode(client_and_store):
    """The handler reads self._config bound at construction, so mutate the same mock in place."""
    client, store, config = client_and_store
    config.execution.mode = ExecutionMode.REST_SYNC

    response = client.request("GET", RequestHandler.CHAT_POLL_PATH, params={"request_id": "req-1"})

    assert response.status_code == 404
    store.get_record.assert_not_called()
