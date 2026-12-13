"""AttendeeLifecycleAdapter: Attendee's signed webhooks as edge lifecycle events, and ``join`` (no network).

Everything Attendee sends is built by the private builders below, with the shapes copied from Attendee v1.105.3.
"""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import threading
import time

import httpx
import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agentkernel.core.config import AKConfig
from agentkernel.core.model import AgentRequestText, AgentRequestVoice, StreamChunk
from agentkernel.integration.adapter import EdgeLifecycleRESTRequestHandler
from agentkernel.integration.adapter.base import EdgeLifecycleEvent
from agentkernel.integration.adapter.registry import StatefulEdgeRegistry
from agentkernel.integration.attendee import AttendeeEdgeAdapter, AttendeeLifecycleAdapter
from agentkernel.integration.attendee import adapter as attendee_module
from agentkernel.integration.attendee.adapter import _AttendeeClient, _MediaTokenLogFilter
from agentkernel.realtime.audio import EDGE_SAMPLE_RATE

SECRET_BYTES = b"attendee-webhook-secret-bytes!!!"
SECRET = base64.b64encode(SECRET_BYTES).decode()
SESSION, NONCE = "abc-defg-hij", "nonce-one"
PUBLIC_URL = "https://ak.example.com"
BOT_ID = "bot_x1y2z3a4b5c6d7e8"
BOT_METADATA = {"ak_session_id": SESSION, "ak_media_nonce": NONCE}
PCM = bytes(range(256)) * 4  # 1024 bytes of PCM16


def sign_payload(payload, secret):
    """Copied from Attendee v1.105.3 ``bots/webhook_utils.py``."""
    payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    signature = hmac.new(secret, payload_json.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(signature).decode("utf-8")


# What Attendee sends, as private builders. The shapes are copied from Attendee v1.105.3 (commit 18c1d679): the webhook envelope
# from bots/tasks/deliver_webhook_task.py, bot.state_change from bots/models.py, chat messages and participant events from
# bots/serializers.py (ChatMessageSerializer, ParticipantEventSerializer), utterances from bots/webhook_payloads.py, and the media
# socket's audio from docs/realtime_audio.md. Ids and names are placeholders.
def _delivery(trigger: str, data: dict, key: str) -> dict:
    return {"idempotency_key": key, "bot_id": BOT_ID, "bot_metadata": dict(BOT_METADATA), "trigger": trigger, "data": data}


def _state_change(
    new_state: str = "joined_recording",
    event_type: str = "recording_permission_granted",
    old_state: str = "joined_not_recording",
    sub_type: str | None = None,
    key: str = "22222222-2222-4222-8222-222222222222",
) -> dict:
    data = {
        "event_type": event_type,
        "event_sub_type": sub_type,
        "event_metadata": None,
        "old_state": old_state,
        "new_state": new_state,
        "created_at": "2026-12-02T10:00:00.123456+00:00",
    }
    return _delivery("bot.state_change", data, key)


def _chat(
    to: str = "everyone",
    text: str = "Hey Max, suggest a name for the project",
    msg_id: str = "msg_aaaaaaaaaaaaaaaa",
    key: str = "77777777-7777-4777-8777-777777777777",
) -> dict:
    data = {
        "id": msg_id,
        "text": text,
        "timestamp_ms": 1796205600000,
        "timestamp": 1796205600,
        "to": to,
        "sender_name": "Dana Guest",
        "sender_uuid": "spaces/abc/devices/1",
        "sender_user_uuid": "users/100",
        "additional_data": {},
    }
    return _delivery("chat_messages.update", data, key)


def _chat_to_the_bot() -> dict:
    return _chat("only_bot", "psst, only for the bot", "msg_bbbbbbbbbbbbbbbb", "88888888-8888-4888-8888-888888888888")


def _participant_event(event_type: str = "join") -> dict:
    data = {
        "id": f"pe_{event_type}",
        "participant_name": "Dana Guest",
        "participant_uuid": "spaces/abc/devices/1",
        "participant_user_uuid": "users/100",
        "participant_is_host": False,
        "event_type": event_type,
        "event_data": {},
        "timestamp_ms": 1796205600000,
    }
    trigger = "participant_events.join_leave" if event_type in ("join", "leave") else "participant_events.speech_start_stop"
    return _delivery(trigger, data, f"key-{event_type}")


def _utterance() -> dict:
    data = {
        "speaker_name": "Dana Guest",
        "speaker_uuid": "spaces/abc/devices/1",
        "speaker_user_uuid": "users/100",
        "speaker_is_host": False,
        "timestamp_ms": 1796205600000,
        "duration_ms": 3200,
        "transcription": {"transcript": "Hey OAK, what did we decide about the launch date?"},
    }
    return _delivery("transcript.update", data, "dddddddd-dddd-4ddd-8ddd-dddddddddddd")


def _mixed_audio(chunk: bytes = PCM, sample_rate: int = 24000, bot_id: str = BOT_ID) -> str:
    """One ``realtime_audio.mixed`` message of the media socket, as the text frame Attendee sends."""
    data = {"chunk": base64.b64encode(chunk).decode(), "timestamp_ms": 1796205600000, "sample_rate": sample_rate}
    return json.dumps({"trigger": "realtime_audio.mixed", "bot_id": bot_id, "data": data})


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the edge")
        time.sleep(0.01)


class _Producer:
    def __init__(self):
        self.calls = []
        self.gate: threading.Event | None = None

    def enqueue(self, adapter_name, request, source=None):
        if self.gate is not None:
            self.gate.wait(10)
        self.calls.append({"adapter_name": adapter_name, "request": request, "source": source})

    @property
    def inbound(self):
        return [call["request"] for call in self.calls]

    def voice(self):
        return [r for r in self.inbound if r.requests and isinstance(r.requests[0], AgentRequestVoice)]

    def text(self):
        return [r for r in self.inbound if r.requests and isinstance(r.requests[0], AgentRequestText)]

    def ends(self):
        return [r for r in self.inbound if r.end_session]


class _Client:
    """Stands in for _AttendeeClient: records posts and leaves, can block or fail."""

    def __init__(self):
        self.chats = []
        self.leaves = []
        self.fail = False
        self.block: threading.Event | None = None

    async def send_chat(self, bot_id, text, to_user_uuid=None):
        if self.block is not None:
            await asyncio.to_thread(self.block.wait, 10)
        if self.fail:
            raise RuntimeError("attendee unreachable")
        self.chats.append((bot_id, text, to_user_uuid))

    async def leave(self, bot_id):
        if self.fail:
            raise RuntimeError("attendee unreachable")
        self.leaves.append(bot_id)


class _Link:
    """Stands in for ``_MediaLink``: the edge only calls its thread-safe send, clear and close."""

    def __init__(self):
        self.sent: list[str] = []
        self.clears = 0
        self.closed = 0

    def send(self, message):
        self.sent.append(message)

    def clear(self):
        self.clears += 1

    def close(self):
        self.closed += 1


class _Run:
    """An edge started on its own thread and loop, as under ``_EdgeRunner``."""

    def __init__(self, edge: AttendeeEdgeAdapter, producer: _Producer):
        self.edge, self.producer = edge, producer
        edge._init_producer = lambda: setattr(edge, "_producer", producer)
        self.loop = asyncio.new_event_loop()
        self.finished = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self.edge.start())
        finally:
            # What asyncio.run does when the edge's start() returns: cancel what is left and close the loop.
            leftover = asyncio.all_tasks(self.loop)
            for task in leftover:
                task.cancel()
            self.loop.run_until_complete(asyncio.gather(*leftover, return_exceptions=True))
            self.loop.close()
            self.finished.set()

    def start(self) -> "_Run":
        self.thread.start()
        _wait_until(lambda: self.edge.ready)
        return self

    def stop(self):
        if not self.thread.is_alive():
            return
        if self.edge._stop_event is not None and not self.finished.is_set():
            try:
                self.loop.call_soon_threadsafe(self.edge._stop_event.set)
            except RuntimeError:
                pass
        self.thread.join(10)

    def attach(self, link=None) -> "_Link":
        link = link or _Link()
        self.edge.attach_media(link)
        _wait_until(lambda: self.edge._link is link)
        return link


class _Request:
    """The two things ``parse`` reads from a FastAPI Request: the JSON body and the signature header."""

    def __init__(self, body, secret: bytes = SECRET_BYTES, signature: str | None = None, signed: bool = True):
        self._body = body
        self.headers = {"X-Webhook-Signature": signature if signature is not None else sign_payload(body, secret)} if signed else {}

    async def json(self):
        if isinstance(self._body, bytes):
            return json.loads(self._body)
        return self._body


def _adapter(**kwargs) -> AttendeeLifecycleAdapter:
    values = {"url": "http://attendee:8000", "public_url": PUBLIC_URL, "api_key": "api-key", "webhook_secret": SECRET}
    values.update(kwargs)
    return AttendeeLifecycleAdapter(**values)


def _parse(request, adapter: AttendeeLifecycleAdapter | None = None):
    return asyncio.run((adapter or _adapter()).parse(request))


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    # AKConfig also reads a .env in the working directory: run where there is none.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    # A broker exported in the shell must not receive the frames of the edges these tests start.
    monkeypatch.setenv("AK_EXECUTION__QUEUES__TYPE", "in_memory")
    for name in ("URL", "PUBLIC_URL", "API_KEY", "WEBHOOK_SECRET", "AGENT"):
        monkeypatch.delenv(f"AK_ATTENDEE__{name}", raising=False)
    AKConfig._reset()
    StatefulEdgeRegistry.reset()
    yield
    StatefulEdgeRegistry.reset()
    AKConfig._reset()


class TestConstruction:
    @pytest.mark.parametrize(
        ("field", "named"),
        [
            ("url", "attendee.url"),
            ("public_url", "attendee.public_url"),
            ("api_key", "AK_ATTENDEE__API_KEY"),
            ("webhook_secret", "AK_ATTENDEE__WEBHOOK_SECRET"),
        ],
    )
    def test_each_missing_setting_is_named(self, field, named):
        with pytest.raises(ValueError, match=named):
            _adapter(**{field: ""})

    def test_the_settings_fall_back_to_the_config_block(self, monkeypatch):
        monkeypatch.setenv("AK_ATTENDEE__URL", "http://from-config:8000")
        monkeypatch.setenv("AK_ATTENDEE__PUBLIC_URL", "https://from-config.example.com/")
        monkeypatch.setenv("AK_ATTENDEE__API_KEY", "config-key")
        monkeypatch.setenv("AK_ATTENDEE__WEBHOOK_SECRET", SECRET)
        AKConfig._reset()

        adapter = AttendeeLifecycleAdapter()

        assert (adapter._url, adapter._public_url, adapter._api_key) == ("http://from-config:8000", "https://from-config.example.com", "config-key")
        assert adapter._webhook_key == SECRET_BYTES

    def test_the_credentials_fall_back_to_the_secret_provider(self, monkeypatch):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Provider(SecretProvider):
            def get_secret(self, key):
                return {"AK_ATTENDEE__API_KEY": "provider-key", "AK_ATTENDEE__WEBHOOK_SECRET": SECRET}.get(key)

            @classmethod
            def create(cls, config):
                return cls()

        monkeypatch.setattr(SecretManager, "_instance", SecretManager(_Provider(), cache_ttl=0))

        adapter = AttendeeLifecycleAdapter(url="http://attendee:8000", public_url=PUBLIC_URL)

        assert adapter._api_key == "provider-key"
        assert adapter._webhook_key == SECRET_BYTES

    def test_an_http_public_url_is_refused(self):
        with pytest.raises(ValueError, match="https://"):
            _adapter(public_url="http://ak.example.com")

    def test_a_secret_that_is_not_base64_is_refused_without_quoting_it(self):
        with pytest.raises(ValueError) as raised:
            _adapter(webhook_secret="not base64 !!")

        assert "not base64 !!" not in str(raised.value)

    def test_a_secret_copied_with_surrounding_whitespace_is_accepted(self):
        assert _adapter(webhook_secret=f"  {SECRET}\n")._webhook_key == SECRET_BYTES

    def test_the_media_key_differs_from_the_webhook_key(self):
        adapter = _adapter()

        assert adapter._media_key != adapter._webhook_key
        assert len(adapter._media_key) == 32

    def test_the_client_defaults_to_one_built_from_the_url_and_key(self):
        assert isinstance(_adapter()._client, _AttendeeClient)
        client = _AttendeeClient("http://x", "k")
        assert _adapter(client=client)._client is client


class TestSignature:
    def test_a_body_signed_with_attendees_own_function_is_accepted(self):
        assert _parse(_Request(_state_change())) == EdgeLifecycleEvent(SESSION, start=True)

    def test_key_order_does_not_matter(self):
        body = _state_change()
        shuffled = dict(reversed(list(body.items())))

        assert _parse(_Request(shuffled, signature=sign_payload(body, SECRET_BYTES))) == EdgeLifecycleEvent(SESSION, start=True)

    def test_a_changed_body_is_a_401(self):
        body = _state_change()
        signature = sign_payload(body, SECRET_BYTES)
        body["bot_id"] = "bot_other"

        with pytest.raises(HTTPException) as raised:
            _parse(_Request(body, signature=signature))

        assert raised.value.status_code == 401

    def test_a_wrong_secret_is_a_401(self):
        with pytest.raises(HTTPException) as raised:
            _parse(_Request(_state_change(), secret=b"some-other-secret"))

        assert raised.value.status_code == 401

    def test_a_missing_header_is_a_401(self):
        with pytest.raises(HTTPException) as raised:
            _parse(_Request(_state_change(), signed=False))

        assert raised.value.status_code == 401

    def test_a_body_that_is_not_a_json_object_is_a_400(self):
        with pytest.raises(HTTPException) as raised:
            _parse(_Request([1, 2]))
        assert raised.value.status_code == 400

        class _Garbled(_Request):
            async def json(self):
                raise json.JSONDecodeError("bad", "x", 0)

        with pytest.raises(HTTPException) as raised:
            _parse(_Garbled({}))
        assert raised.value.status_code == 400

    def test_a_rejection_logs_neither_the_signature_nor_the_secret(self, caplog):
        with caplog.at_level("DEBUG", logger="ak.integration.attendee"):
            with pytest.raises(HTTPException):
                _parse(_Request(_state_change(), signature="sig-must-not-be-logged"))

        assert "sig-must-not-be-logged" not in caplog.text
        assert SECRET not in caplog.text


class TestStateMapping:
    @pytest.mark.parametrize("state", sorted(AttendeeLifecycleAdapter.START_STATES))
    def test_every_joined_state_starts_the_edge_and_records_the_bot_and_nonce(self, state):
        adapter = _adapter()
        body = _state_change()
        body["data"]["new_state"] = state

        assert _parse(_Request(body), adapter) == EdgeLifecycleEvent(SESSION, start=True)
        assert adapter.edge_args(SESSION) == {"client": adapter._client, "bot_id": body["bot_id"], "media_nonce": NONCE, "recovered": False}

    @pytest.mark.parametrize("state", sorted(AttendeeLifecycleAdapter.STOP_STATES))
    def test_every_leaving_state_stops_the_edge_and_forgets_the_join(self, state):
        adapter = _adapter()
        _parse(_Request(_state_change()), adapter)
        body = _state_change("post_processing", "meeting_ended", old_state="joined_recording")
        body["data"]["new_state"] = state

        assert _parse(_Request(body), adapter) == EdgeLifecycleEvent(SESSION, start=False)
        assert adapter.edge_args(SESSION) == {"client": adapter._client, "bot_id": None, "media_nonce": None, "recovered": False}

    def test_other_states_start_and_stop_nothing(self):
        assert _parse(_Request(_state_change("waiting_room", "put_in_waiting_room", old_state="joining"))) is None

    @pytest.mark.parametrize("state", ["joining", "waiting_room", "joining_breakout_room", "leaving_breakout_room", "ready"])
    def test_every_state_outside_both_sets_is_ignored(self, state):
        body = _state_change("waiting_room", "put_in_waiting_room", old_state="joining")
        body["data"]["new_state"] = state

        assert _parse(_Request(body)) is None

    def test_a_meeting_ended_and_a_fatal_error_fixture_stop_the_edge(self):
        assert _parse(_Request(_state_change("post_processing", "meeting_ended", old_state="joined_recording"))) == EdgeLifecycleEvent(
            SESSION, start=False
        )
        assert _parse(
            _Request(_state_change("fatal_error", "could_not_join_meeting", old_state="joining", sub_type="request_to_join_denied"))
        ) == EdgeLifecycleEvent(SESSION, start=False)

    def test_a_signed_webhook_without_the_session_metadata_does_nothing(self):
        body = {**_state_change(), "bot_metadata": {}}
        adapter = _adapter()

        assert _parse(_Request(body), adapter) is None
        assert _parse(_Request({**_state_change(), "bot_metadata": None}), adapter) is None
        assert adapter._live == {}

    def test_a_joined_webhook_without_a_nonce_starts_nothing(self, caplog):
        body = {**_state_change(), "bot_metadata": {"ak_session_id": SESSION}}
        adapter = _adapter()

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            assert _parse(_Request(body), adapter) is None

        assert "no media nonce" in caplog.text
        assert adapter._live == {}

    def test_an_unknown_trigger_is_ignored_even_with_a_live_edge(self):
        edge = _Edge()
        edge._media_nonce = NONCE
        StatefulEdgeRegistry.register(edge, SESSION)

        assert _parse(_Request({**_state_change(), "trigger": "participant_events.screenshare_start_stop"})) is None
        assert edge.events == []


class _Edge(AttendeeEdgeAdapter):
    """Records the in-call events parse hands it."""

    def __init__(self, session_id=SESSION):
        super().__init__(session_id, client=_AttendeeClient("http://x", "k"))
        self.events: list[tuple] = []

    def on_meeting_event(self, trigger, data, delivery_id):
        self.events.append((trigger, data, delivery_id))


class TestInCallEvents:
    @pytest.mark.parametrize(
        "build",
        [
            _chat,
            _chat_to_the_bot,
            lambda: _participant_event("join"),
            lambda: _participant_event("leave"),
            lambda: _participant_event("speech_start"),
            lambda: _participant_event("speech_stop"),
            _utterance,
        ],
        ids=["chat", "chat-to-the-bot", "join", "leave", "speech-start", "speech-stop", "utterance"],
    )
    def test_events_reach_the_live_edge_and_start_nothing(self, build):
        edge = _Edge()
        StatefulEdgeRegistry.register(edge, SESSION)
        body = build()

        assert _parse(_Request(body)) is None
        assert edge.events == [(body["trigger"], body["data"], body["idempotency_key"])]

    def test_an_event_with_no_live_edge_is_dropped(self, caplog):
        with caplog.at_level("DEBUG", logger="ak.integration.attendee"):
            assert _parse(_Request(_chat())) is None

        assert "no live edge" in caplog.text

    def test_an_edge_of_another_platform_under_the_same_session_id_is_not_touched(self):
        class _Other:
            name = "livekit"
            calls = 0

            def on_meeting_event(self, *args):
                _Other.calls += 1

        StatefulEdgeRegistry.register(_Other(), SESSION)

        assert _parse(_Request(_chat())) is None
        assert _Other.calls == 0


class _EndingEdge(_Edge):
    """Records what the lifecycle adapter tells it about the end of the meeting."""

    def __init__(self, session_id=SESSION):
        super().__init__(session_id)
        self.over: list[str] = []

    def mark_meeting_over(self, reason):
        self.over.append(reason)


class TestTellingTheEdgeTheMeetingIsOver:
    @pytest.mark.parametrize("state", sorted(AttendeeLifecycleAdapter.STOP_STATES))
    def test_every_stop_state_tells_the_live_edge_with_the_event_type(self, state):
        edge = _EndingEdge()
        StatefulEdgeRegistry.register(edge, SESSION)
        body = _state_change("post_processing", "meeting_ended", old_state="joined_recording")
        body["data"]["new_state"] = state

        event = _parse(_Request(body))

        assert event == EdgeLifecycleEvent(SESSION, start=False)
        assert edge.over == ["meeting_ended"]  # Attendee's event_type, set before the stop event is returned

    def test_the_leave_fixture_is_leave_requested(self):
        edge = _EndingEdge()
        StatefulEdgeRegistry.register(edge, SESSION)

        assert _parse(
            _Request(_state_change("leaving", "leave_requested", old_state="joined_recording", sub_type="user_requested"))
        ) == EdgeLifecycleEvent(SESSION, start=False)
        assert edge.over == ["leave_requested"]

    def test_without_an_event_type_the_new_state_is_the_reason(self):
        edge = _EndingEdge()
        StatefulEdgeRegistry.register(edge, SESSION)
        body = _state_change("post_processing", "meeting_ended", old_state="joined_recording")
        del body["data"]["event_type"]

        _parse(_Request(body))

        assert edge.over == ["post_processing"]

    def test_a_stop_webhook_with_no_edge_or_another_platforms_edge_tells_nobody(self):
        class _Other:
            name = "livekit"
            over = []

            def mark_meeting_over(self, reason):
                _Other.over.append(reason)

        assert _parse(_Request(_state_change("post_processing", "meeting_ended", old_state="joined_recording"))) == EdgeLifecycleEvent(
            SESSION, start=False
        )
        StatefulEdgeRegistry.register(_Other(), SESSION)
        assert _parse(_Request(_state_change("post_processing", "meeting_ended", old_state="joined_recording"))) == EdgeLifecycleEvent(
            SESSION, start=False
        )
        assert _Other.over == []

    def test_a_start_webhook_tells_nobody(self):
        edge = _EndingEdge()
        StatefulEdgeRegistry.register(edge, SESSION)

        _parse(_Request(_state_change()))

        assert edge.over == []


def _of_join(body: dict, nonce: str) -> dict:
    """``body`` as sent for another join of the same meeting: the same session id, another nonce."""
    return {**body, "bot_metadata": {**body["bot_metadata"], "ak_media_nonce": nonce}}


class TestRecurringMeetingJoins:
    """Two joins of one meeting share the session id; webhooks of the earlier one must not act on the later one."""

    def _later_join(self, adapter, edge=None):
        _parse(_Request(_of_join(_state_change(), "nonce-two")), adapter)
        if edge is not None:
            edge._media_nonce = "nonce-two"
            StatefulEdgeRegistry.register(edge, SESSION)

    def test_a_late_stop_of_the_earlier_join_leaves_the_later_join_and_its_edge(self):
        adapter, edge = _adapter(), _EndingEdge()
        self._later_join(adapter, edge)

        stop = _state_change("ended", "post_processing_completed", old_state="post_processing")
        assert _parse(_Request(stop), adapter) is None  # the earlier join's nonce (NONCE)

        assert edge.over == []
        assert adapter.edge_args(SESSION)["media_nonce"] == "nonce-two"
        assert NONCE in adapter._ended

    def test_a_late_stop_of_the_earlier_join_with_no_edge_running_keeps_the_later_join(self):
        adapter = _adapter()
        self._later_join(adapter)

        assert _parse(_Request(_state_change("ended", "post_processing_completed", old_state="post_processing")), adapter) is None
        assert adapter.edge_args(SESSION)["media_nonce"] == "nonce-two"

    def test_a_stop_of_the_later_join_still_stops_its_edge(self):
        adapter, edge = _adapter(), _EndingEdge()
        self._later_join(adapter, edge)
        stop = _of_join(_state_change("post_processing", "meeting_ended", old_state="joined_recording"), "nonce-two")

        assert _parse(_Request(stop), adapter) == EdgeLifecycleEvent(SESSION, start=False)
        assert edge.over == ["meeting_ended"]
        assert adapter.edge_args(SESSION)["media_nonce"] is None

    def test_a_stop_for_an_edge_already_ending_tells_it_but_sends_no_second_stop(self):
        """``leaving`` then ``ended``: a second stop event would also drop the start the host holds for a later join."""
        edge = _EndingEdge()
        edge._media_nonce = NONCE
        edge._stop_event = asyncio.Event()
        edge._stop_event.set()
        StatefulEdgeRegistry.register(edge, SESSION)

        assert _parse(_Request(_state_change("ended", "post_processing_completed", old_state="post_processing"))) is None
        assert edge.over == ["post_processing_completed"]

    def test_a_later_join_that_ends_while_the_earlier_edge_is_ending_drops_the_start_the_host_holds(self):
        """The host holds the later join's start until the earlier edge ends; if that join ends first, no edge may start for it."""
        adapter, edge = _adapter(), _EndingEdge()
        edge._media_nonce = NONCE
        edge._stop_event = asyncio.Event()
        edge._stop_event.set()
        StatefulEdgeRegistry.register(edge, SESSION)
        assert _parse(_Request(_of_join(_state_change(), "nonce-two")), adapter) == EdgeLifecycleEvent(SESSION, start=True)

        stop = _of_join(_state_change("post_processing", "meeting_ended", old_state="joined_recording"), "nonce-two")
        assert _parse(_Request(stop), adapter) == EdgeLifecycleEvent(SESSION, start=False)
        assert edge.over == []  # the earlier edge is not this join's
        assert adapter.edge_args(SESSION)["media_nonce"] is None

    def test_a_joined_webhook_of_a_join_that_ended_starts_nothing(self):
        """A joined delivery late or re-sent after its stop: the bot has left."""
        adapter = _adapter()
        _parse(_Request(_state_change("post_processing", "meeting_ended", old_state="joined_recording")), adapter)

        assert _parse(_Request(_state_change()), adapter) is None
        assert adapter.edge_args(SESSION)["media_nonce"] is None

    def test_in_call_events_of_the_earlier_join_do_not_reach_the_later_edge(self):
        edge = _Edge()
        edge._media_nonce = "nonce-two"
        StatefulEdgeRegistry.register(edge, SESSION)

        assert _parse(_Request(_chat())) is None
        assert _parse(_Request(_utterance())) is None
        assert edge.events == []


class _Attendee:
    def __init__(self):
        self.created: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.created.append(json.loads(request.content))
        return httpx.Response(201, json={"id": "bot_1"})


@pytest.fixture
def attendee(monkeypatch):
    state = _Attendee()
    real = httpx.AsyncClient
    monkeypatch.setattr(attendee_module.httpx, "AsyncClient", lambda *a, **k: real(*a, transport=httpx.MockTransport(state.handler), **k))
    return state


class TestJoin:
    def test_the_bot_request_is_exactly_what_the_spec_lists(self, attendee):
        adapter = _adapter()

        session = asyncio.run(adapter.join("https://meet.google.com/abc-defg-hij", "Max", google_meet_settings={"use_login": True}))

        (body,) = attendee.created
        nonce = body["metadata"]["ak_media_nonce"]
        assert session == SESSION
        assert body == {
            "meeting_url": "https://meet.google.com/abc-defg-hij",
            "bot_name": "Max",
            "metadata": {"ak_session_id": SESSION, "ak_media_nonce": nonce},
            "deduplication_key": SESSION,
            "webhooks": [
                {
                    "url": "https://ak.example.com/attendee/webhook",
                    "triggers": [
                        "bot.state_change",
                        "chat_messages.update",
                        "transcript.update",
                        "participant_events.join_leave",
                        "participant_events.speech_start_stop",
                    ],
                }
            ],
            "websocket_settings": {
                "audio": {
                    "url": f"wss://ak.example.com/attendee/media/{SESSION}?nonce={nonce}&token={adapter.media_token(SESSION, nonce)}",
                    "sample_rate": EDGE_SAMPLE_RATE,
                }
            },
            "google_meet_settings": {"use_login": True},
        }
        assert EDGE_SAMPLE_RATE == 24000

    def test_a_join_is_remembered_so_its_socket_may_come_before_its_joined_webhook(self, attendee):
        adapter = _adapter()

        asyncio.run(adapter.join("https://meet.google.com/abc-defg-hij", "Max"))

        (body,) = attendee.created
        assert body["metadata"]["ak_media_nonce"] in adapter._issued

    def test_each_join_has_a_fresh_nonce_and_so_a_fresh_token(self, attendee):
        adapter = _adapter()

        asyncio.run(adapter.join("https://meet.google.com/abc-defg-hij", "Max"))
        asyncio.run(adapter.join("https://meet.google.com/abc-defg-hij", "Max"))

        first, second = attendee.created
        assert first["metadata"]["ak_media_nonce"] != second["metadata"]["ak_media_nonce"]
        assert first["websocket_settings"]["audio"]["url"] != second["websocket_settings"]["audio"]["url"]

    def test_a_caller_session_id_is_used_and_url_quoted_in_the_path(self, attendee):
        asyncio.run(_adapter().join("https://meet.google.com/abc-defg-hij", "Max", session_id="abc-defg-hij 2026-12"))

        (body,) = attendee.created
        assert body["deduplication_key"] == "abc-defg-hij 2026-12"
        assert "/attendee/media/abc-defg-hij%202026-12?" in body["websocket_settings"]["audio"]["url"]

    def test_a_session_id_with_a_slash_is_refused_with_nothing_sent(self, attendee):
        # The media route takes one path segment: Starlette matches on the decoded path, so %2F would not reach it.
        with pytest.raises(ValueError, match="cannot contain '/'"):
            asyncio.run(_adapter().join("https://meet.google.com/abc-defg-hij", "Max", session_id="team/2026-12-02"))

        assert attendee.created == []

    def test_the_media_url_is_wss_whatever_path_the_public_url_has(self, attendee):
        asyncio.run(_adapter(public_url="https://ak.example.com/prefix/").join("https://meet.google.com/abc-defg-hij", "Max"))

        (body,) = attendee.created
        assert body["websocket_settings"]["audio"]["url"].startswith("wss://ak.example.com/prefix/attendee/media/")
        assert body["webhooks"][0]["url"] == "https://ak.example.com/prefix/attendee/webhook"

    def test_reserved_options_are_refused_naming_each_with_nothing_sent(self, attendee):
        with pytest.raises(ValueError) as raised:
            asyncio.run(_adapter().join("https://meet.google.com/abc-defg-hij", "Max", metadata={"a": 1}, webhooks=[], websocket_settings={}))

        message = str(raised.value)
        assert all(key in message for key in ("metadata", "webhooks", "websocket_settings"))
        assert attendee.created == []

    def test_attendees_refusal_reaches_the_caller_with_its_body(self, monkeypatch):
        real = httpx.AsyncClient
        refuse = httpx.MockTransport(lambda request: httpx.Response(400, json={"error": "bot already in meeting"}))
        monkeypatch.setattr(attendee_module.httpx, "AsyncClient", lambda *a, **k: real(*a, transport=refuse, **k))

        with pytest.raises(httpx.HTTPStatusError) as raised:
            asyncio.run(_adapter().join("https://meet.google.com/abc-defg-hij", "Max"))

        assert "already in meeting" in raised.value.response.text


class TestSessionId:
    def test_a_meet_link_is_its_lowercased_code_whatever_follows(self):
        for url in (
            "https://meet.google.com/abc-defg-hij",
            "https://meet.google.com/ABC-defg-hij?authuser=1",
            "https://meet.google.com/abc-defg-hij#x",
        ):
            assert AttendeeLifecycleAdapter.session_id_for(url) == SESSION

    def test_a_zoom_link_drops_its_query_so_a_changed_password_keeps_the_session(self):
        first = AttendeeLifecycleAdapter.session_id_for("https://us05web.zoom.us/j/123456789?pwd=aaa")
        second = AttendeeLifecycleAdapter.session_id_for("https://us05web.zoom.us/j/123456789?pwd=bbb")

        assert first == second
        assert first.startswith("attendee-") and len(first) == len("attendee-") + 16

    def test_a_teams_link_and_another_meeting_differ(self):
        teams = AttendeeLifecycleAdapter.session_id_for("https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=%7b%7d")

        assert teams.startswith("attendee-")
        assert teams != AttendeeLifecycleAdapter.session_id_for("https://teams.microsoft.com/l/meetup-join/19%3ameeting_xyz%40thread.v2/0")

    def test_a_meet_url_that_is_not_a_meeting_code_is_hashed(self):
        assert AttendeeLifecycleAdapter.session_id_for("https://meet.google.com/lookup/abc").startswith("attendee-")


class TestMediaToken:
    def test_the_token_is_bound_to_the_session_and_the_join(self):
        adapter = _adapter()

        token = adapter.media_token(SESSION, NONCE)

        assert token == adapter.media_token(SESSION, NONCE)
        assert token != adapter.media_token("other-session", NONCE)
        assert token != adapter.media_token(SESSION, "nonce-two")
        assert token != _adapter(webhook_secret=base64.b64encode(b"another-secret-entirely-here!!").decode()).media_token(SESSION, NONCE)


class TestCreateEdge:
    def test_the_edge_gets_the_shared_client_and_the_recorded_bot_and_nonce(self):
        adapter = _adapter()
        _parse(_Request(_state_change()), adapter)

        edge = adapter.create_edge(SESSION)

        assert isinstance(edge, AttendeeEdgeAdapter)
        assert (edge.session_id, edge._bot_id, edge.media_nonce) == (SESSION, "bot_x1y2z3a4b5c6d7e8", NONCE)
        assert edge._client is adapter._client

    def test_a_session_with_no_recorded_join_gets_an_edge_with_neither(self):
        edge = _adapter().create_edge("unknown")

        assert (edge._bot_id, edge.media_nonce) == (None, None)

    def test_an_application_subclass_builds_its_own_edge_through_the_helper(self):
        class _Mine(AttendeeEdgeAdapter):
            pass

        class _Lifecycle(AttendeeLifecycleAdapter):
            def create_edge(self, session_id):
                return _Mine(session_id, **self.edge_args(session_id))

        adapter = _Lifecycle(url="http://attendee:8000", public_url=PUBLIC_URL, api_key="k", webhook_secret=SECRET)
        asyncio.run(adapter.parse(_Request(_state_change())))

        assert isinstance(adapter.create_edge(SESSION), _Mine)
        assert adapter.should_start(SESSION) is True


class TestMediaSocket:
    """The websocket Attendee connects to, mounted through ``extend_router`` on the shared host's router."""

    class _HandlerTracker:
        """ASGI wrapper recording, per websocket connection, when the server's handler has returned."""

        def __init__(self, app):
            self.app = app
            self.done: list[threading.Event] = []

        async def __call__(self, scope, receive, send):
            if scope["type"] != "websocket":
                return await self.app(scope, receive, send)
            done = threading.Event()
            self.done.append(done)
            try:
                await self.app(scope, receive, send)
            finally:
                done.set()

    class _SettlingClient(TestClient):
        """A TestClient whose websocket sessions wait for the server's handler to return before they end.

        Starlette's TestClient cancels the server task as the ``with`` block exits (testclient.py, ``portal.call(cs.cancel)``),
        so a handler still finishing its cleanup at that moment is cancelled and the test fails with ``CancelledError`` (about
        one run in five here). Closing first and waiting for the handler to return leaves nothing to cancel. Never sleeps."""

        def __init__(self, tracker: "TestMediaSocket._HandlerTracker"):
            super().__init__(tracker)
            self._tracker = tracker

        @contextlib.contextmanager
        def websocket_connect(self, url, *args, **kwargs):
            before = len(self._tracker.done)
            try:
                with super().websocket_connect(url, *args, **kwargs) as websocket:
                    try:
                        yield websocket
                    finally:
                        websocket.close(1000)
                        self._settle(before)
            except WebSocketDisconnect:
                self._settle(before)  # refused at the handshake: the handler is returning too
                raise

        def _settle(self, index: int) -> None:
            if len(self._tracker.done) > index:
                assert self._tracker.done[index].wait(5), "the websocket handler did not return"

    @pytest.fixture
    def served(self, monkeypatch):
        monkeypatch.setattr(AttendeeLifecycleAdapter, "EARLY_SOCKET_WAIT_SECONDS", 0.5)
        adapter = _adapter()
        # Attendee's answer to GET /api/v1/bots/{id} before a socket starts an edge: by default the bot of the join in the URL, live.
        adapter.bots = {}

        async def get_bot(bot_id):
            if bot_id in adapter.bots:
                return adapter.bots[bot_id]
            return {"id": bot_id, "metadata": {"ak_session_id": SESSION, "ak_media_nonce": NONCE}, "state": "joined_recording"}

        monkeypatch.setattr(adapter._client, "get_bot", get_bot)
        app = FastAPI()
        app.include_router(EdgeLifecycleRESTRequestHandler(adapter).get_router())
        runs: list[_Run] = []

        def edge(nonce=NONCE, register=True, started=True):
            edge = AttendeeEdgeAdapter(SESSION, client=_Client(), bot_id="bot_1", media_nonce=nonce)
            edge._input_batch_bytes = 0
            run = _Run(edge, _Producer())
            runs.append(run)
            if register:
                StatefulEdgeRegistry.register(edge, SESSION)
            return run.start() if started else run

        def url(session=SESSION, nonce=NONCE, token=None):
            token = adapter.media_token(session, nonce) if token is None else token
            return f"/attendee/media/{session}?nonce={nonce}&token={token}"

        yield adapter, self._SettlingClient(self._HandlerTracker(app)), edge, url
        for run in runs:
            run.stop()
        # An edge the host started from a socket is stopped here too, so a test that fails before stopping it leaves none running.
        from agentkernel.pipeline.transport.in_memory import InMemoryTransport

        started = StatefulEdgeRegistry.get(SESSION)
        if isinstance(started, AttendeeEdgeAdapter) and started._loop is not None and not started.ending:
            try:
                asyncio.run_coroutine_threadsafe(started.stop(), started._loop).result(5)
            except Exception:
                pass  # its loop has already closed
        InMemoryTransport.reset()

    @staticmethod
    def _refused(client, url) -> int:
        with pytest.raises(WebSocketDisconnect) as raised:
            with client.websocket_connect(url):
                pass
        return raised.value.code

    def test_the_route_exists_beside_the_webhook(self, served):
        adapter, _, _, _ = served

        paths = [route.path for route in EdgeLifecycleRESTRequestHandler(adapter).get_router().routes]

        assert paths == ["/attendee/webhook", "/attendee/media/{session_id}"]

    def test_a_good_token_attaches_and_audio_flows_both_ways(self, served):
        _, client, edge, url = served
        run = edge()

        with client.websocket_connect(url()) as websocket:
            _wait_until(lambda: run.edge._link is not None)
            websocket.send_text(_mixed_audio())
            _wait_until(lambda: len(run.producer.voice()) == 1)
            encoded = base64.b64encode(b"\x01" * 4800).decode()  # one whole 100 ms piece: a shorter delta is carried, not sent
            asyncio.run(run.edge.deliver_chunk(StreamChunk(event={"type": "audio_delta", "message_id": "m", "content": encoded}), {}))

            assert json.loads(websocket.receive_text()) == {"trigger": "realtime_audio.bot_output", "data": {"chunk": encoded, "sample_rate": 24000}}
        assert run.producer.voice()[0].user_id == "meeting"

    @pytest.mark.parametrize("token", ["wrong", ""])
    def test_a_wrong_or_missing_token_is_closed_before_accept(self, served, token):
        _, client, edge, url = served
        run = edge()

        assert self._refused(client, url(token=token)) == 1008
        assert run.edge._link is None

    def test_a_missing_nonce_is_closed_before_accept(self, served):
        _, client, edge, _ = served
        edge()

        assert self._refused(client, f"/attendee/media/{SESSION}?token=abc") == 1008

    def test_a_token_from_an_earlier_join_of_the_same_meeting_is_closed(self, served, caplog):
        _, client, edge, url = served
        run = edge(nonce="nonce-two")  # this join's edge; the socket presents the earlier join's valid token

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            assert self._refused(client, url(nonce="nonce-one")) == 1008

        assert run.edge._link is None
        assert "from another join" in caplog.text

    def test_a_token_for_another_session_is_closed(self, served):
        adapter, client, edge, _ = served
        edge()
        token = adapter.media_token("another-session", NONCE)

        assert self._refused(client, f"/attendee/media/{SESSION}?nonce={NONCE}&token={token}") == 1008

    @staticmethod
    def _closed_after_accept(client, url, first_message=None) -> int:
        """A socket that is accepted (so the edge can be recovered from its first message) and then closed by the server."""
        with client.websocket_connect(url) as websocket:
            if first_message is not None:
                websocket.send_text(first_message)
            with pytest.raises(WebSocketDisconnect) as raised:
                websocket.receive_text()
        return raised.value.code

    @pytest.mark.parametrize(
        ("bot", "ended"),
        [
            ({"metadata": {"ak_session_id": "other-meet", "ak_media_nonce": NONCE}, "state": "joined_recording"}, False),
            ({"metadata": {"ak_session_id": SESSION, "ak_media_nonce": "nonce-other"}, "state": "joined_recording"}, False),
            ({"metadata": {}, "state": "joined_recording"}, False),
            ({"metadata": {"ak_session_id": SESSION, "ak_media_nonce": NONCE}, "state": "ended"}, True),
            ({"metadata": {"ak_session_id": SESSION, "ak_media_nonce": NONCE}, "state": "data_deleted"}, True),
        ],
    )
    def test_a_socket_naming_a_bot_that_is_not_this_live_join_starts_no_edge(self, served, bot, ended):
        """A leaked token outlives the process's memory: the bot the socket names must be this join's, and still in the meeting."""
        adapter, client, _, url = served
        adapter.bots["bot_other"] = {"id": "bot_other", **bot}

        assert self._closed_after_accept(client, url(), _mixed_audio(bot_id="bot_other")) == 1008
        assert StatefulEdgeRegistry.get(SESSION) is None
        assert SESSION not in adapter._live
        assert (NONCE in adapter._ended) is ended

    def test_a_socket_whose_bot_attendee_cannot_describe_starts_no_edge(self, served, monkeypatch):
        adapter, client, _, url = served

        async def unreachable(bot_id):
            raise httpx.ConnectError("attendee down")

        monkeypatch.setattr(adapter._client, "get_bot", unreachable)

        assert self._closed_after_accept(client, url(), _mixed_audio(bot_id="bot_survivor")) == 1008
        assert StatefulEdgeRegistry.get(SESSION) is None

    def test_a_join_recorded_while_attendee_was_asked_is_not_overwritten(self, served, monkeypatch):
        """Another join's joined webhook lands during the bot lookup: it is newer than what this socket proved."""
        adapter, client, _, url = served

        async def get_bot(bot_id):
            with adapter._live_lock:
                adapter._live[SESSION] = ("bot_b", "nonce-b")
            return {"id": bot_id, "metadata": {"ak_session_id": SESSION, "ak_media_nonce": NONCE}, "state": "joined_recording"}

        monkeypatch.setattr(adapter._client, "get_bot", get_bot)

        assert self._closed_after_accept(client, url(), _mixed_audio(bot_id="bot_survivor")) == 1008
        assert adapter._live[SESSION] == ("bot_b", "nonce-b")
        assert NONCE not in adapter._recovered

    def test_should_start_declining_after_the_lookup_records_nothing(self, served, monkeypatch):
        adapter, client, _, url = served
        answers = iter([True, False])
        monkeypatch.setattr(adapter, "should_start", lambda session_id: next(answers, False))

        assert self._closed_after_accept(client, url(), _mixed_audio(bot_id="bot_survivor")) == 1008
        assert SESSION not in adapter._live
        assert NONCE not in adapter._recovered

    def test_a_socket_should_start_declines_is_refused_and_records_nothing(self, served, monkeypatch):
        adapter, client, _, url = served
        monkeypatch.setattr(adapter, "should_start", lambda session_id: False)

        assert self._closed_after_accept(client, url(), _mixed_audio(bot_id="bot_survivor")) == 1008
        assert StatefulEdgeRegistry.get(SESSION) is None
        assert SESSION not in adapter._live
        assert NONCE not in adapter._recovered

    def test_a_silent_socket_with_no_live_edge_is_closed_after_the_wait(self, served):
        _, client, _, url = served
        started = time.monotonic()

        assert self._closed_after_accept(client, url()) == 1008
        assert time.monotonic() - started >= 0.4

    def test_a_first_message_that_names_no_bot_is_closed(self, served):
        _, client, _, url = served

        assert self._closed_after_accept(client, url(), json.dumps({"trigger": "realtime_audio.mixed", "data": {}})) == 1008
        assert StatefulEdgeRegistry.get(SESSION) is None

    def test_an_adapter_with_no_host_refuses_a_socket_with_no_live_edge(self, served):
        adapter, _, _, url = served
        app = FastAPI()
        router = APIRouter()
        adapter.extend_router(router)
        app.include_router(router)
        adapter._start_edge = None

        assert self._closed_after_accept(TestClient(app), url(), _mixed_audio()) == 1008

    def test_an_ending_edge_is_not_attached_to(self, served):
        _, client, edge, url = served
        run = edge()
        run.loop.call_soon_threadsafe(run.edge._stop_event.set)
        _wait_until(lambda: run.edge.ending)

        assert self._closed_after_accept(client, url()) == 1008

    def test_after_a_restart_mid_call_the_socket_starts_the_edge_from_the_bot_id_in_its_first_message(self, served):
        """The bot stays in the meeting and reconnects; the new process has no edge. A valid token and the first audio revive it."""
        from agentkernel.pipeline.transport.in_memory import InMemoryTransport

        InMemoryTransport.reset()
        _, client, _, url = served
        assert StatefulEdgeRegistry.get(SESSION) is None

        with client.websocket_connect(url()) as websocket:
            websocket.send_text(_mixed_audio(bot_id="bot_survivor"))
            _wait_until(lambda: getattr(StatefulEdgeRegistry.get(SESSION), "_link", None) is not None)
            edge = StatefulEdgeRegistry.get(SESSION)
            assert isinstance(edge, AttendeeEdgeAdapter)
            assert (edge._bot_id, edge.media_nonce) == ("bot_survivor", NONCE)
        asyncio.run_coroutine_threadsafe(edge.stop(), edge._loop).result(5)
        InMemoryTransport.reset()

    def test_a_stale_record_of_an_earlier_join_does_not_win_over_the_socket_and_the_call_is_not_opened_again(self, served):
        """A join whose stop this process never saw left its record; the socket that just proved its own join replaces it."""
        from agentkernel.pipeline.transport.in_memory import InMemoryTransport

        InMemoryTransport.reset()
        adapter, client, _, url = served
        adapter._live[SESSION] = ("bot_old", "nonce-old")

        with client.websocket_connect(url()) as websocket:
            websocket.send_text(_mixed_audio(bot_id="bot_survivor"))
            _wait_until(lambda: getattr(StatefulEdgeRegistry.get(SESSION), "_link", None) is not None)
            edge = StatefulEdgeRegistry.get(SESSION)
            assert (edge._bot_id, edge.media_nonce) == ("bot_survivor", NONCE)
            assert edge._opened  # recovered: the bot already greeted the meeting
        asyncio.run_coroutine_threadsafe(edge.stop(), edge._loop).result(5)
        InMemoryTransport.reset()

    def test_a_join_this_process_saw_end_is_not_revived_by_a_late_reconnect(self, served):
        adapter, client, _, url = served
        adapter._ended.append(NONCE)

        assert self._closed_after_accept(client, url(), _mixed_audio()) == 1008
        assert StatefulEdgeRegistry.get(SESSION) is None

    def test_the_stop_webhook_remembers_the_join(self):
        adapter = _adapter()
        _parse(_Request(_state_change()), adapter)
        _parse(_Request(_state_change("post_processing", "meeting_ended", old_state="joined_recording")), adapter)

        assert NONCE in adapter._ended

    @pytest.mark.parametrize(
        ("sent_here", "edge_built", "opens_the_call"),
        [
            (True, False, True),  # Attendee opened the socket before it sent the joined webhook: the call is new
            (False, False, False),  # a restart: the call is under way
            (True, True, False),  # the join's edge stopped while the bot stayed: the call is under way
        ],
    )
    def test_a_socket_with_no_edge_opens_the_call_only_when_it_came_before_the_joined_webhook(
        self, served, caplog, sent_here, edge_built, opens_the_call
    ):
        from agentkernel.pipeline.transport.in_memory import InMemoryTransport

        InMemoryTransport.reset()
        adapter, client, _, url = served
        if sent_here:
            adapter._issued.append(NONCE)
        if edge_built:
            adapter._built.append(NONCE)
        will_open = []

        def create_edge(session_id):
            edge = AttendeeLifecycleAdapter.create_edge(adapter, session_id)
            will_open.append(not edge._opened)  # before any socket attaches: an edge that is not yet opened sends the opening
            return edge

        adapter.create_edge = create_edge

        with caplog.at_level("INFO", logger="ak.integration.attendee"):
            with client.websocket_connect(url()) as websocket:
                websocket.send_text(_mixed_audio(bot_id="bot_1"))
                _wait_until(lambda: getattr(StatefulEdgeRegistry.get(SESSION), "_link", None) is not None)
                edge = StatefulEdgeRegistry.get(SESSION)
        asyncio.run_coroutine_threadsafe(edge.stop(), edge._loop).result(5)
        InMemoryTransport.reset()

        assert will_open == [opens_the_call]
        assert ("which came before the joined webhook" in caplog.text) is opens_the_call
        assert ("the process restarted?" in caplog.text) is not opens_the_call

    def test_a_socket_reconnecting_as_the_bot_leaves_starts_no_edge(self, served, caplog):
        """The edge closes its socket as the bot leaves, and Attendee reconnects at once, before its stop webhook arrives."""
        adapter, client, edge, url = served
        run = edge()
        starts: list[str] = []
        adapter.bind_host(starts.append)

        with client.websocket_connect(url()) as websocket:
            _wait_until(lambda: run.edge._link is not None)
            asyncio.run(run.edge.leave())
            with pytest.raises(WebSocketDisconnect):
                websocket.receive_text()  # the edge closed it as it ended

        with caplog.at_level("INFO", logger="ak.integration.attendee"):
            assert self._closed_after_accept(client, url(), _mixed_audio()) == 1008

        assert starts == []
        assert "that join has ended" in caplog.text

    def test_a_socket_that_drops_mid_call_leaves_the_join_open_for_the_next_socket(self, served):
        adapter, client, edge, url = served
        run = edge()

        with client.websocket_connect(url()):
            _wait_until(lambda: run.edge._link is not None)
        _wait_until(lambda: run.edge._link is None)

        assert NONCE not in adapter._ended

    def test_a_second_socket_replaces_and_closes_the_first(self, served):
        _, client, edge, url = served
        run = edge()

        with client.websocket_connect(url()) as first:
            _wait_until(lambda: run.edge._link is not None)
            original = run.edge._link
            with client.websocket_connect(url()):
                _wait_until(lambda: run.edge._link is not original)
                with pytest.raises(WebSocketDisconnect) as raised:
                    first.receive_text()

        assert raised.value.code == 1000

    def test_a_disconnect_detaches_without_stopping_the_edge(self, served):
        _, client, edge, url = served
        run = edge()

        with client.websocket_connect(url()):
            _wait_until(lambda: run.edge._link is not None)
        _wait_until(lambda: run.edge._link is None)

        assert not run.edge.ending
        assert not run.finished.is_set()

    def test_refusing_a_socket_that_already_disconnected_raises_nothing(self):
        class _Gone:
            async def close(self, code):
                raise RuntimeError("Unexpected ASGI message 'websocket.close', after sending 'websocket.close'")

        asyncio.run(AttendeeLifecycleAdapter._refuse(_Gone()))

    def test_a_refusal_logs_no_token(self, served, caplog):
        _, client, _, url = served

        with caplog.at_level("DEBUG", logger="ak.integration.attendee"):
            self._refused(client, url(token="secret-looking-token"))

        assert "secret-looking-token" not in caplog.text


class _Hooked(AttendeeEdgeAdapter):
    ended: list[str] = []

    async def on_meeting_ended(self, reason):
        _Hooked.ended.append(reason)


class TestMeetingEndThroughTheHost:
    """The real host and edge runner: an end webhook reaches ``on_meeting_ended``; a process shutdown does not."""

    @pytest.fixture
    def hosted(self, monkeypatch):
        from agentkernel.pipeline.thread_runner import ThreadRunner
        from agentkernel.pipeline.transport.in_memory import InMemoryTransport

        InMemoryTransport.reset()
        ThreadRunner.shutdown_event.clear()
        _Hooked.ended = []

        class _Lifecycle(AttendeeLifecycleAdapter):
            def create_edge(self, session_id):
                return _Hooked(session_id, **self.edge_args(session_id))

        adapter = _Lifecycle(url="http://attendee:8000", public_url=PUBLIC_URL, api_key="k", webhook_secret=SECRET)
        handler = EdgeLifecycleRESTRequestHandler(adapter)
        app = FastAPI()
        app.include_router(handler.get_router())
        client = TestClient(app)

        def send(body):
            return client.post("/attendee/webhook", json=body, headers={"X-Webhook-Signature": sign_payload(body, SECRET_BYTES)})

        yield handler, send
        for runner in list(handler._runners.values()):
            runner.stop()
        _wait_until(lambda: not handler._runners, timeout=10)
        InMemoryTransport.reset()
        ThreadRunner.shutdown_event.clear()

    def test_an_end_webhook_calls_the_hook_with_attendees_event_type(self, hosted):
        handler, send = hosted
        assert send(_state_change()).status_code == 200
        _wait_until(lambda: getattr(StatefulEdgeRegistry.get(SESSION), "ready", False))

        assert send(_state_change("leaving", "leave_requested", old_state="joined_recording", sub_type="user_requested")).status_code == 200
        _wait_until(lambda: _Hooked.ended)

        assert _Hooked.ended == ["leave_requested"]
        send(_state_change("post_processing", "meeting_ended", old_state="joined_recording"))  # the later stop-state webhooks of the same end
        _wait_until(lambda: not handler._runners, timeout=10)
        assert _Hooked.ended == ["leave_requested"]

    def test_a_process_shutdown_does_not(self, hosted):
        handler, send = hosted
        send(_state_change())
        _wait_until(lambda: getattr(StatefulEdgeRegistry.get(SESSION), "ready", False))

        handler._stop_all()
        _wait_until(lambda: not handler._runners, timeout=10)

        assert _Hooked.ended == []


# -- the REST client (no network) ---------------------------------------------------------------


class _ScriptedAttendee:
    """Records each request and answers with the next scripted response."""

    def __init__(self, *responses: httpx.Response):
        self.requests: list[httpx.Request] = []
        self.timeouts: list[object] = []
        self._responses = list(responses) or [httpx.Response(200, json={})]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]


@pytest.fixture
def attendee_api(monkeypatch):
    """Route every ``httpx.AsyncClient`` the client opens through one recording mock transport."""
    state = _ScriptedAttendee()
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        state.timeouts.append(kwargs.get("timeout"))
        return real(*args, transport=httpx.MockTransport(state), **kwargs)

    monkeypatch.setattr(attendee_module.httpx, "AsyncClient", factory)
    return state


def _sent(request: httpx.Request):
    return json.loads(request.content)


@pytest.mark.asyncio
async def test_create_bot_posts_the_body_with_the_token_header(attendee_api):
    attendee_api._responses = [httpx.Response(201, json={"id": "bot_1", "state": "ready"})]
    client = _AttendeeClient("http://attendee:8000/", "key-123")

    created = await client.create_bot({"meeting_url": "https://meet.google.com/abc-defg-hij", "bot_name": "Max"})

    (request,) = attendee_api.requests
    assert (request.method, str(request.url)) == ("POST", "http://attendee:8000/api/v1/bots")
    assert request.headers["Authorization"] == "Token key-123"
    assert _sent(request) == {"meeting_url": "https://meet.google.com/abc-defg-hij", "bot_name": "Max"}
    assert created == {"id": "bot_1", "state": "ready"}


@pytest.mark.asyncio
async def test_send_chat_to_everyone_and_to_one_participant(attendee_api):
    client = _AttendeeClient("http://attendee:8000", "k")

    await client.send_chat("bot_1", "hello")
    await client.send_chat("bot_1", "psst", to_user_uuid="users/100")

    everyone, one = attendee_api.requests
    assert str(everyone.url) == "http://attendee:8000/api/v1/bots/bot_1/send_chat_message"
    assert _sent(everyone) == {"message": "hello", "to": "everyone"}
    assert _sent(one) == {"message": "psst", "to": "specific_user", "to_user_uuid": "users/100"}


@pytest.mark.asyncio
async def test_leave_posts_to_the_bot(attendee_api):
    await _AttendeeClient("http://attendee:8000", "k").leave("bot_9")

    (request,) = attendee_api.requests
    assert (request.method, str(request.url)) == ("POST", "http://attendee:8000/api/v1/bots/bot_9/leave")


@pytest.mark.asyncio
async def test_get_bot_reads_the_bot(attendee_api):
    attendee_api._responses = [httpx.Response(200, json={"id": "bot_9", "metadata": {"k": "v"}, "state": "joined_recording"})]

    bot = await _AttendeeClient("http://attendee:8000", "k").get_bot("bot_9")

    (request,) = attendee_api.requests
    assert (request.method, str(request.url), request.content) == ("GET", "http://attendee:8000/api/v1/bots/bot_9", b"")
    assert bot["state"] == "joined_recording"


@pytest.mark.asyncio
async def test_a_blank_recipient_is_refused_and_nothing_is_sent(attendee_api):
    """A message meant for one participant must never fall back to everyone."""
    with pytest.raises(ValueError, match="blank"):
        await _AttendeeClient("http://attendee:8000", "k").send_chat("bot_9", "private", to_user_uuid=" ")

    assert attendee_api.requests == []


@pytest.mark.asyncio
async def test_a_bot_id_stays_one_path_segment(attendee_api):
    """A recovered edge's bot id comes from its media socket: a crafted one must not reach another Attendee path."""
    client = _AttendeeClient("http://attendee:8000", "k")
    await client.leave("x/../../projects/p?y#")
    await client.send_chat("x/../p", "hi")

    assert [request.url.raw_path.decode() for request in attendee_api.requests] == [
        "/api/v1/bots/x%2F..%2F..%2Fprojects%2Fp%3Fy%23/leave",
        "/api/v1/bots/x%2F..%2Fp/send_chat_message",
    ]


@pytest.mark.asyncio
async def test_a_refusal_raises_with_attendees_body_and_never_leaks_the_key(attendee_api):
    attendee_api._responses = [httpx.Response(400, json={"error": "A bot with this deduplication key is already in a meeting"})]

    with pytest.raises(httpx.HTTPStatusError) as caught:
        await _AttendeeClient("http://attendee:8000", "secret-key").create_bot({"meeting_url": "x"})

    assert "deduplication key" in caught.value.response.text
    assert "secret-key" not in str(caught.value)


@pytest.mark.asyncio
async def test_a_transport_failure_raises_httpx_error(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("no route", request=request)

    real = httpx.AsyncClient
    monkeypatch.setattr(attendee_module.httpx, "AsyncClient", lambda *a, **k: real(*a, transport=httpx.MockTransport(refuse), **k))

    with pytest.raises(httpx.HTTPError):
        await _AttendeeClient("http://attendee:8000", "k").leave("bot_1")


@pytest.mark.asyncio
async def test_the_request_timeout_is_passed(attendee_api):
    await _AttendeeClient("http://attendee:8000", "k").leave("bot_1")

    assert attendee_api.timeouts == [_AttendeeClient.REQUEST_TIMEOUT_SECONDS]


def test_one_client_is_usable_from_two_event_loops(attendee_api):
    client = _AttendeeClient("http://attendee:8000", "k")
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
    assert [_sent(r)["message"] for r in attendee_api.requests] == ["from this loop", "from another loop"]


# -- keeping the media token out of the logs -------------------------------------------------------


MEDIA_URL = "/attendee/media/abc-defg-hij?nonce=n0nce&token=deadbeef"


def _log_record(message, *args):
    return logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, message, args or None, None)


def test_the_token_and_the_nonce_are_masked_in_a_record_with_arguments():
    # What uvicorn logs when it accepts a websocket: '%s - "WebSocket %s" [accepted]' with (client address, path with query).
    record = _log_record('%s - "WebSocket %s" [accepted]', "127.0.0.1:1", MEDIA_URL)

    assert _MediaTokenLogFilter().filter(record) is True
    assert record.getMessage() == '127.0.0.1:1 - "WebSocket /attendee/media/abc-defg-hij?nonce=***&token=***" [accepted]'


def test_a_refused_socket_is_masked_too():
    record = _log_record('%s - "WebSocket %s" 403', "127.0.0.1:1", MEDIA_URL)

    _MediaTokenLogFilter().filter(record)

    assert "deadbeef" not in record.getMessage() and "n0nce" not in record.getMessage()


def test_a_record_with_no_tuple_arguments_is_masked():
    record = _log_record(f'"WebSocket {MEDIA_URL}" [accepted]')

    _MediaTokenLogFilter().filter(record)

    assert record.getMessage() == '"WebSocket /attendee/media/abc-defg-hij?nonce=***&token=***" [accepted]'


def test_the_argument_tuple_keeps_its_shape_so_uvicorns_formatter_still_works():
    from uvicorn.logging import AccessFormatter

    record = _log_record('%s - "%s %s HTTP/%s" %d', "10.0.0.1:5", "GET", MEDIA_URL, "1.1", 200)

    _MediaTokenLogFilter().filter(record)
    line = AccessFormatter(fmt='%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False).format(record)

    assert len(record.args) == 5 and "deadbeef" not in line and "token=***" in line


def test_other_records_are_untouched_arguments_included():
    record = _log_record("connection rejected (%d %s)", 403, "Forbidden")

    _MediaTokenLogFilter().filter(record)

    assert (record.getMessage(), record.args) == ("connection rejected (403 Forbidden)", (403, "Forbidden"))


def test_a_token_on_another_path_is_left_alone():
    record = _log_record('"GET /other?token=keep-me HTTP/1.1" 200')

    _MediaTokenLogFilter().filter(record)

    assert "keep-me" in record.getMessage()


def test_mask_media_token_installs_the_filter_once_on_a_logger_named_or_given():
    logger = logging.getLogger("test.attendee.mask")
    logger.filters.clear()

    AttendeeLifecycleAdapter.mask_media_token("test.attendee.mask")
    AttendeeLifecycleAdapter.mask_media_token(logger)

    assert [type(f) for f in logger.filters] == [_MediaTokenLogFilter]
    logger.filters.clear()


class TestSeveralMeetingsAtOnce:
    """One server, several meetings at the same time: each its own edge, session, media socket and principal, as LiveKit rooms are."""

    MEETINGS = [("aaa-bbbb-ccc", "nonce-a", "bot_a"), ("ddd-eeee-fff", "nonce-d", "bot_d"), ("ggg-hhhh-iii", "nonce-g", "bot_g")]

    @staticmethod
    def _of(body: dict, session: str, nonce: str, bot: str) -> dict:
        return {**body, "bot_id": bot, "bot_metadata": {"ak_session_id": session, "ak_media_nonce": nonce}}

    @pytest.fixture
    def hosted(self, monkeypatch):
        from agentkernel.pipeline.thread_runner import ThreadRunner
        from agentkernel.pipeline.transport.in_memory import InMemoryTransport

        # 100 ms batches, whatever the shell exports: each socket's sample below is more than one batch.
        monkeypatch.setenv("AK_EXECUTION__REALTIME__INPUT_BATCH_MS", "100")
        AKConfig._reset()
        InMemoryTransport.reset()
        ThreadRunner.shutdown_event.clear()
        adapter = AttendeeLifecycleAdapter(url="http://attendee:8000", public_url=PUBLIC_URL, api_key="k", webhook_secret=SECRET)
        handler = EdgeLifecycleRESTRequestHandler(adapter)
        app = FastAPI()
        app.include_router(handler.get_router())
        # The media tests' client: it waits for each socket's handler to return, so TestClient does not cancel it on exit.
        client = TestMediaSocket._SettlingClient(TestMediaSocket._HandlerTracker(app))

        def send(body):
            return client.post("/attendee/webhook", json=body, headers={"X-Webhook-Signature": sign_payload(body, SECRET_BYTES)})

        yield adapter, handler, client, send
        for runner in list(handler._runners.values()):
            runner.stop()
        _wait_until(lambda: not handler._runners, timeout=10)
        InMemoryTransport.reset()
        ThreadRunner.shutdown_event.clear()

    def test_each_meeting_gets_its_own_edge_socket_and_session_and_one_ending_leaves_the_others(self, hosted):
        from agentkernel.pipeline.envelope import QueueName
        from agentkernel.pipeline.transport.in_memory import InMemoryTransport

        adapter, handler, client, send = hosted
        for session, nonce, bot in self.MEETINGS:
            assert send(self._of(_state_change(), session, nonce, bot)).status_code == 200
        _wait_until(lambda: all(getattr(StatefulEdgeRegistry.get(s), "ready", False) for s, _, _ in self.MEETINGS))

        edges = {session: StatefulEdgeRegistry.get(session) for session, _, _ in self.MEETINGS}
        assert len({id(edge) for edge in edges.values()}) == 3
        assert {(s, e.media_nonce, e._bot_id) for s, e in edges.items()} == set(self.MEETINGS)
        assert len({e._loop for e in edges.values()}) == 3  # each edge on its own thread and loop

        urls = {s: f"/attendee/media/{s}?nonce={n}&token={adapter.media_token(s, n)}" for s, n, _ in self.MEETINGS}
        with client.websocket_connect(urls["aaa-bbbb-ccc"]) as a, client.websocket_connect(urls["ddd-eeee-fff"]) as d:
            with client.websocket_connect(urls["ggg-hhhh-iii"]) as g:
                _wait_until(lambda: all(e._link is not None for e in edges.values()))
                # A sample of its own per meeting (one input batch each), so audio routed to the wrong edge shows.
                samples = {session: bytes([n]) * len(PCM) * 5 for n, (session, _, _) in enumerate(self.MEETINGS, start=1)}
                for socket, (session, _, bot) in zip((a, d, g), self.MEETINGS):
                    socket.send_text(_mixed_audio(chunk=samples[session], bot_id=bot))

                consumer = InMemoryTransport().create_consumer(QueueName.INPUT)
                heard: dict[str, set] = {}

                def collect():
                    # Voice requests only: each edge's opening is a text request with the same principal.
                    for message in consumer.fetch(10, 0.1):
                        consumer.ack(message)  # a session's next message is held until this one is acked
                        body = json.loads(message.body)
                        principal = body.get("principal") or {}
                        for request in body.get("requests") or []:
                            if request.get("type") == "voice" and principal.get("subject") == "meeting":
                                audio = base64.b64decode(request["audio_data"])
                                heard.setdefault(body["session_id"], set()).add((principal.get("namespace"), audio))
                    return len(heard) == 3

                _wait_until(collect)
                # Each meeting's own audio is its own session, under a principal scoped by that session.
                assert heard == {s: {(s, samples[s])} for s, _, _ in self.MEETINGS}

                # The first meeting ends; the other two keep their edges and sockets.
                stop = self._of(_state_change("post_processing", "meeting_ended", old_state="joined_recording"), *self.MEETINGS[0])
                assert send(stop).status_code == 200
                _wait_until(lambda: "aaa-bbbb-ccc" not in handler._runners, timeout=10)

                assert StatefulEdgeRegistry.get("aaa-bbbb-ccc") is None
                for session in ("ddd-eeee-fff", "ggg-hhhh-iii"):
                    edge = StatefulEdgeRegistry.get(session)
                    assert edge is edges[session] and edge.ready and not edge.ending and edge._link is not None
