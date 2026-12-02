"""AttendeeClient: Attendee's REST API over ``httpx.MockTransport`` (no network)."""

import asyncio
import json
import threading

import httpx
import pytest

from agentkernel.integration.attendee import client as client_module
from agentkernel.integration.attendee.client import AttendeeClient


class _Attendee:
    """Records each request and answers with the next scripted response."""

    def __init__(self, *responses: httpx.Response):
        self.requests: list[httpx.Request] = []
        self.timeouts: list[object] = []
        self._responses = list(responses) or [httpx.Response(200, json={})]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]


@pytest.fixture
def attendee(monkeypatch):
    """Route every ``httpx.AsyncClient`` the client opens through one recording mock transport."""
    state = _Attendee()
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        state.timeouts.append(kwargs.get("timeout"))
        return real(*args, transport=httpx.MockTransport(state), **kwargs)

    monkeypatch.setattr(client_module.httpx, "AsyncClient", factory)
    return state


def _body(request: httpx.Request):
    return json.loads(request.content)


@pytest.mark.asyncio
async def test_create_bot_posts_the_body_with_the_token_header(attendee):
    attendee._responses = [httpx.Response(201, json={"id": "bot_1", "state": "ready"})]
    client = AttendeeClient("http://attendee:8000/", "key-123")

    created = await client.create_bot({"meeting_url": "https://meet.google.com/abc-defg-hij", "bot_name": "Max"})

    (request,) = attendee.requests
    assert (request.method, str(request.url)) == ("POST", "http://attendee:8000/api/v1/bots")
    assert request.headers["Authorization"] == "Token key-123"
    assert _body(request) == {"meeting_url": "https://meet.google.com/abc-defg-hij", "bot_name": "Max"}
    assert created == {"id": "bot_1", "state": "ready"}


@pytest.mark.asyncio
async def test_send_chat_to_everyone_and_to_one_participant(attendee):
    client = AttendeeClient("http://attendee:8000", "k")

    await client.send_chat("bot_1", "hello")
    await client.send_chat("bot_1", "psst", to_user_uuid="users/100")

    everyone, one = attendee.requests
    assert str(everyone.url) == "http://attendee:8000/api/v1/bots/bot_1/send_chat_message"
    assert _body(everyone) == {"message": "hello", "to": "everyone"}
    assert _body(one) == {"message": "psst", "to": "specific_user", "to_user_uuid": "users/100"}


@pytest.mark.asyncio
async def test_leave_posts_to_the_bot(attendee):
    await AttendeeClient("http://attendee:8000", "k").leave("bot_9")

    (request,) = attendee.requests
    assert (request.method, str(request.url)) == ("POST", "http://attendee:8000/api/v1/bots/bot_9/leave")


@pytest.mark.asyncio
async def test_a_refusal_raises_with_attendees_body_and_never_leaks_the_key(attendee):
    attendee._responses = [httpx.Response(400, json={"error": "A bot with this deduplication key is already in a meeting"})]

    with pytest.raises(httpx.HTTPStatusError) as caught:
        await AttendeeClient("http://attendee:8000", "secret-key").create_bot({"meeting_url": "x"})

    assert "deduplication key" in caught.value.response.text
    assert "secret-key" not in str(caught.value)


@pytest.mark.asyncio
async def test_a_transport_failure_raises_httpx_error(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("no route", request=request)

    real = httpx.AsyncClient
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda *a, **k: real(*a, transport=httpx.MockTransport(refuse), **k))

    with pytest.raises(httpx.HTTPError):
        await AttendeeClient("http://attendee:8000", "k").leave("bot_1")


@pytest.mark.asyncio
async def test_the_request_timeout_is_passed(attendee):
    await AttendeeClient("http://attendee:8000", "k").leave("bot_1")

    assert attendee.timeouts == [AttendeeClient.REQUEST_TIMEOUT_SECONDS]


def test_one_client_is_usable_from_two_event_loops(attendee):
    client = AttendeeClient("http://attendee:8000", "k")
    errors = []

    def run_on_new_loop():
        try:
            asyncio.run(client.send_chat("bot_1", "from another loop"))
        except Exception as e:  # pragma: no cover - the failure is asserted below
            errors.append(e)

    asyncio.run(client.send_chat("bot_1", "from this loop"))
    thread = threading.Thread(target=run_on_new_loop)
    thread.start()
    thread.join(5)

    assert errors == []
    assert [_body(r)["message"] for r in attendee.requests] == ["from this loop", "from another loop"]
