"""Regression tests for the multipart chat endpoint's form fields.

FastAPI silently discards multipart fields that are absent from the endpoint signature, so a
field dropped from ``run_multipart_chat`` fails invisibly: the request still succeeds, the value just
never reaches the agent. ``group_id`` and ``thread_name`` feed thread auto-creation. The acting
user is not a form field: it comes from the credential the surface authenticated (#603).
"""

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from agentkernel.core.config import AKConfig
from agentkernel.core.model import ChatRunRequest
from agentkernel.pipeline.request_handler import RequestHandler

# Every form field the endpoint must accept and forward, beyond the file/image uploads.
EXPECTED_FORM_FIELDS = ("prompt", "agent", "session_id", "group_id", "thread_name")


class _CapturingHandler(RequestHandler):
    """The pipeline handler with ``run_chat`` replaced: records the request the multipart route builds."""

    def __init__(self, captured: list):
        super().__init__()
        self._captured = captured

    async def run_chat(self, body: ChatRunRequest, request: Request):
        self._captured.append(body)
        return {"reply": "ok"}


@pytest.fixture
def captured_requests(monkeypatch):
    """Mount the handler's router on a TestClient, capturing each request the multipart route hands to ``run_chat``."""
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    AKConfig._reset()
    captured: list = []
    app = FastAPI()
    app.include_router(_CapturingHandler(captured).get_router())
    yield TestClient(app), captured
    AKConfig._reset()


def test_multipart_forwards_every_form_field(captured_requests):
    """All five form fields must land on the request model, not just prompt/agent/session_id."""
    client, captured = captured_requests

    response = client.post(
        RequestHandler.CHAT_MULTIPART_PATH,
        data={
            "prompt": "hello",
            "agent": "triage",
            "session_id": "s-1",
            "group_id": "g-1",
            "thread_name": "my thread",
        },
    )

    assert response.status_code == 200
    assert len(captured) == 1
    req = captured[0]
    assert (req.prompt, req.agent, req.session_id) == ("hello", "triage", "s-1")
    assert (req.group_id, req.thread_name) == ("g-1", "my thread")


@pytest.mark.parametrize("field", EXPECTED_FORM_FIELDS)
def test_multipart_declares_field_in_openapi_schema(captured_requests, field):
    """Each field must be declared in the signature, or FastAPI drops it without an error."""
    client, _ = captured_requests

    schema = client.app.openapi()
    body = schema["paths"][RequestHandler.CHAT_MULTIPART_PATH]["post"]["requestBody"]
    multipart = body["content"]["multipart/form-data"]["schema"]
    properties = client.app.openapi()["components"]["schemas"][multipart["$ref"].rsplit("/", 1)[-1]]["properties"]

    assert field in properties


def test_multipart_optional_fields_default_to_none(captured_requests):
    """Omitting the optional fields must not fail the request; they arrive as None."""
    client, captured = captured_requests

    response = client.post(RequestHandler.CHAT_MULTIPART_PATH, data={"prompt": "hello"})

    assert response.status_code == 200
    req = captured[0]
    assert (req.group_id, req.thread_name) == (None, None)


def test_a_user_id_form_field_is_refused(captured_requests):
    """``user_id`` is not a form field either: FastAPI would drop an undeclared field silently, so the
    route reads the raw form and refuses it with the same 400 a JSON body gets."""
    client, captured = captured_requests

    response = client.post(RequestHandler.CHAT_MULTIPART_PATH, data={"prompt": "hello", "user_id": "u-1"})

    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "user_id is not a request field; the acting user comes from the credential"
    assert captured == []
