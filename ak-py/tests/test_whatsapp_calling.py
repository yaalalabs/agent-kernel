"""Direct WhatsApp Business Calling lifecycle, dispatch, and media tests."""

import asyncio
import base64
import hashlib
import hmac
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import agentkernel.integration.whatsapp.calling as whatsapp
from agentkernel.core.config import AKConfig
from agentkernel.core.event import AudioDelta, Interrupt, TextDelta
from agentkernel.core.model import StreamChunk
from agentkernel.core.util.factory import AKConfigError
from agentkernel.deployment.aws.serverless.core.webhook_host import LambdaWebhookGuard
from agentkernel.integration.adapter.base import EdgeLifecycleEvent, InboundAdapter, InboundParseResult, Source, StatefulEdgeAdapter
from agentkernel.integration.adapter.factory import IntegrationAdapterFactory
from agentkernel.integration.adapter.producer import IntegrationProducer
from agentkernel.integration.whatsapp.adapter import WhatsAppInboundAdapter
from agentkernel.pipeline.envelope import QueueName
from agentkernel.pipeline.transport.in_memory import InMemoryTransport

APP_SECRET = "app-secret"


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    monkeypatch.setenv("AK_WHATSAPP__ACCESS_TOKEN", "access-token")
    monkeypatch.setenv("AK_WHATSAPP__PHONE_NUMBER_ID", "phone-1")
    monkeypatch.setenv("AK_WHATSAPP__VERIFY_TOKEN", "verify-token")
    monkeypatch.setenv("AK_WHATSAPP__APP_SECRET", APP_SECRET)
    AKConfig._reset()
    IntegrationAdapterFactory.reset()
    InMemoryTransport.reset()
    yield
    IntegrationAdapterFactory.reset()
    InMemoryTransport.reset()
    AKConfig._reset()


def _call_delivery(event="connect", **call_fields):
    call = {"id": "call-1", "event": event, "from": "15551234567", **call_fields}
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "calls",
                        "value": {
                            "metadata": {"phone_number_id": "phone-1"},
                            "contacts": [{"user_id": "bsuid-1", "wa_id": "15551234567"}],
                            "calls": [call],
                        },
                    }
                ]
            }
        ],
    }


def _request(payload, signature=True):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    request = MagicMock()
    request.body = AsyncMock(return_value=body)
    try:
        decoded = json.loads(body)
    except ValueError as error:
        request.json = AsyncMock(side_effect=error)
    else:
        request.json = AsyncMock(return_value=decoded)
    digest = hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    request.headers = {"x-hub-signature-256": f"sha256={digest}"} if signature else {}
    return request


def _lifecycle():
    lifecycle = object.__new__(whatsapp.WhatsAppCallingLifecycleAdapter)
    lifecycle._client = SimpleNamespace(app_secret=APP_SECRET, phone_number_id="phone-1")
    lifecycle._pending = {}
    lifecycle._terminated = {}
    lifecycle._lock = threading.Lock()
    return lifecycle


class TestConfiguration:
    def test_calling_config_defaults_to_public_google_stun(self):
        config = AKConfig.get()
        assert [server.urls for server in config.whatsapp.calling.ice_servers] == [["stun:stun.l.google.com:19302"]]

    def test_calling_ice_servers_parse_from_environment(self, monkeypatch):
        monkeypatch.setenv(
            "AK_WHATSAPP__CALLING__ICE_SERVERS",
            json.dumps([{"urls": ["turn:turn.example.com:3478"], "username": "user", "credential": "secret"}]),
        )
        AKConfig._reset()

        [server] = AKConfig.get().whatsapp.calling.ice_servers

        assert server.urls == ["turn:turn.example.com:3478"]
        assert (server.username, server.credential) == ("user", "secret")

    def test_inline_credential_wins_over_the_secret_key(self, monkeypatch):
        monkeypatch.setenv(
            "AK_WHATSAPP__CALLING__ICE_SERVERS",
            json.dumps([{"urls": ["turn:turn.example.com:3478"], "username": "user", "credential": "inline", "credential_key": "TURN_CRED"}]),
        )
        monkeypatch.setenv("TURN_CRED", "from-secret")
        AKConfig._reset()

        edge = object.__new__(whatsapp.WhatsAppCallingEdgeAdapter)
        [server] = edge._make_ice_servers(AKConfig.get().whatsapp.calling.ice_servers)

        assert server.credential == "inline"

    def test_credential_key_resolves_through_the_secret_manager(self, monkeypatch):
        monkeypatch.setenv(
            "AK_WHATSAPP__CALLING__ICE_SERVERS",
            json.dumps([{"urls": ["turn:turn.example.com:3478"], "username": "user", "credential_key": "TURN_CRED"}]),
        )
        monkeypatch.setenv("TURN_CRED", "from-secret")
        AKConfig._reset()

        edge = object.__new__(whatsapp.WhatsAppCallingEdgeAdapter)
        [server] = edge._make_ice_servers(AKConfig.get().whatsapp.calling.ice_servers)

        assert server.credential == "from-secret"


class TestLifecycle:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("direction", [None, "USER_INITIATED"])
    async def test_user_call_connect_creates_a_pending_edge_event(self, direction):
        lifecycle = _lifecycle()
        call = {
            "id": "call-1",
            "event": "connect",
            "session": {"sdp_type": "offer", "sdp": "offer-sdp"},
        }
        if direction is not None:
            call["direction"] = direction

        event = await lifecycle.parse(_request(_call_delivery(**{k: v for k, v in call.items() if k != "id" and k != "event"})))

        assert event == EdgeLifecycleEvent(session_id="call-1", start=True)
        assert lifecycle._pending["call-1"] == whatsapp._PendingCall(
            call_id="call-1",
            offer_sdp="offer-sdp",
            user_id="15551234567",
            namespace="phone-1",
            created_at=lifecycle._pending["call-1"].created_at,
        )

    @pytest.mark.asyncio
    async def test_business_initiated_and_malformed_connects_are_ignored(self):
        lifecycle = _lifecycle()

        business = await lifecycle.parse(_request(_call_delivery(direction="BUSINESS_INITIATED", session={"sdp_type": "offer", "sdp": "offer"})))
        no_offer = await lifecycle.parse(_request(_call_delivery(session={"sdp_type": "answer", "sdp": ""})))
        malformed = await lifecycle.parse(_request(b"{"))

        assert business is no_offer is malformed is None
        assert lifecycle._pending == {}

    @pytest.mark.asyncio
    async def test_a_terminate_event_is_recorded_for_the_edge(self):
        lifecycle = _lifecycle()

        event = await lifecycle.parse(_request(_call_delivery(event="terminate")))

        assert event == EdgeLifecycleEvent(session_id="call-1", start=False)
        assert "call-1" in lifecycle._terminated

    @pytest.mark.asyncio
    async def test_invalid_signature_is_rejected(self):
        with pytest.raises(HTTPException) as error:
            await _lifecycle().parse(_request(_call_delivery(), signature=False))
        assert error.value.status_code == 403

    def test_pending_and_terminated_entries_are_purged_after_the_ttl(self):
        lifecycle = _lifecycle()
        now = time.monotonic()
        expired = now - lifecycle.PENDING_CALL_TTL_SECONDS - 1
        lifecycle._pending["old"] = whatsapp._PendingCall("old", "offer", None, None, expired)
        lifecycle._pending["new"] = whatsapp._PendingCall("new", "offer", None, None, now)
        lifecycle._terminated["old"] = expired
        lifecycle._terminated["new"] = now

        with lifecycle._lock:
            lifecycle._purge_expired(now)

        assert set(lifecycle._pending) == {"new"}
        assert set(lifecycle._terminated) == {"new"}

    def test_create_edge_consumes_pending_call_and_shares_terminated_map(self):
        lifecycle = _lifecycle()
        lifecycle._pending["call-1"] = whatsapp._PendingCall("call-1", "offer", "user", "phone-1", 0)
        lifecycle._terminated["old-call"] = 1.0
        with patch.object(whatsapp, "WhatsAppCallingEdgeAdapter") as edge_type:
            result = lifecycle.create_edge("call-1")

        assert result is edge_type.return_value
        args = edge_type.call_args.args
        assert args[:5] == ("call-1", "offer", "user", "phone-1", lifecycle._client)
        assert args[5] is lifecycle._terminated
        assert "call-1" not in lifecycle._pending

    def test_missing_pending_call_creates_an_edge_that_exits_without_negotiation(self):
        edge = _lifecycle().create_edge("missing")
        assert edge._offer_sdp == ""


class _TextAdapter(InboundAdapter):
    name = "whatsapp"
    source = Source.WEBHOOK
    webhook_path = "/whatsapp/webhook"

    async def verify(self, raw):
        return None

    async def parse(self, raw):
        return InboundParseResult()


class TestWebhookDispatch:
    @pytest.mark.asyncio
    async def test_calls_delivery_runs_call_and_text_paths(self):
        handler = object.__new__(whatsapp.WhatsAppWebhookRESTRequestHandler)
        handler._adapter = _TextAdapter()
        handler._producer = MagicMock()
        handler._unverified_settings = []
        handler._answers_text = True
        handler._calling = SimpleNamespace(handle=AsyncMock(return_value={"status": "ok"}))

        result = await handler.handle(_request(_call_delivery()))

        handler._calling.handle.assert_awaited_once()
        assert result == {"status": "ok"}

    @pytest.mark.asyncio
    async def test_text_delivery_skips_call_path(self):
        handler = object.__new__(whatsapp.WhatsAppWebhookRESTRequestHandler)
        handler._adapter = _TextAdapter()
        handler._producer = MagicMock()
        handler._unverified_settings = []
        handler._answers_text = True
        handler._calling = SimpleNamespace(handle=AsyncMock())

        await handler.handle(_request({"object": "whatsapp_business_account", "entry": []}))

        handler._calling.handle.assert_not_awaited()

    def test_a_mixed_delivery_runs_both_paths_and_enqueues_its_message(self):
        transport = InMemoryTransport()
        handler = object.__new__(whatsapp.WhatsAppWebhookRESTRequestHandler)
        handler._adapter = WhatsAppInboundAdapter()
        handler._producer = IntegrationProducer(transport)
        handler._unverified_settings = []
        handler._answers_text = True
        handler._calling = SimpleNamespace(handle=AsyncMock())
        app = FastAPI()
        app.include_router(handler.get_router())

        delivery = _call_delivery()
        delivery["entry"][0]["changes"].append(
            {"field": "messages", "value": {"messages": [{"id": "wamid.1", "from": "15551234567", "type": "text", "text": {"body": "hello"}}]}}
        )
        body = json.dumps(delivery).encode()
        signature = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()

        response = TestClient(app).post("/whatsapp/webhook", content=body, headers={"x-hub-signature-256": signature})

        assert response.status_code == 200
        handler._calling.handle.assert_awaited_once()
        [message] = transport.create_consumer(QueueName.INPUT).fetch(1, 1.0)
        assert message.attributes["integration"] == "whatsapp"
        assert message.attributes["reply_to"] == "15551234567"

    def test_realtime_mode_acknowledges_text_without_enqueuing_it(self):
        transport = InMemoryTransport()
        handler = object.__new__(whatsapp.WhatsAppWebhookRESTRequestHandler)
        handler._adapter = WhatsAppInboundAdapter()
        handler._producer = IntegrationProducer(transport)
        handler._unverified_settings = []
        handler._answers_text = False
        handler._calling = SimpleNamespace(handle=AsyncMock())
        app = FastAPI()
        app.include_router(handler.get_router())

        delivery = _call_delivery()
        delivery["entry"][0]["changes"].append(
            {"field": "messages", "value": {"messages": [{"id": "wamid.1", "from": "15551234567", "type": "text", "text": {"body": "hello"}}]}}
        )
        body = json.dumps(delivery).encode()
        signature = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        client = TestClient(app)

        assert client.post("/whatsapp/webhook", content=body, headers={"x-hub-signature-256": signature}).status_code == 200
        handler._calling.handle.assert_awaited_once()
        assert transport.create_consumer(QueueName.INPUT).fetch(1, 0.1) == []
        assert client.post("/whatsapp/webhook", content=body, headers={"x-hub-signature-256": "sha256=bad"}).status_code == 403

    @pytest.mark.parametrize(("mode", "answers_text"), [("realtime", False), ("rest_polling", True)])
    def test_only_a_realtime_mode_handler_stops_answering_text(self, monkeypatch, mode, answers_text):
        monkeypatch.setenv("AK_EXECUTION__MODE", mode)
        AKConfig._reset()

        assert whatsapp.WhatsAppWebhookRESTRequestHandler()._answers_text is answers_text

    def test_lambda_refuses_the_long_lived_call_handler(self):
        handler = object.__new__(whatsapp.WhatsAppWebhookRESTRequestHandler)
        with pytest.raises(AKConfigError, match="long-running process"):
            LambdaWebhookGuard().check(handler)


class TestCallingClient:
    @pytest.mark.parametrize("field", ["ACCESS_TOKEN", "PHONE_NUMBER_ID", "VERIFY_TOKEN", "APP_SECRET"])
    def test_missing_configuration_names_the_field(self, monkeypatch, field):
        monkeypatch.delenv(f"AK_WHATSAPP__{field}", raising=False)
        AKConfig._reset()

        with pytest.raises(ValueError, match=field.lower()):
            whatsapp._WhatsAppCallingClient()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method", "action", "with_sdp"),
        [("pre_accept", "pre_accept", True), ("accept", "accept", True), ("terminate", "terminate", False)],
    )
    async def test_calls_api_body_and_authentication(self, method, action, with_sdp):
        client = object.__new__(whatsapp._WhatsAppCallingClient)
        client._base_url = "https://graph.facebook.com/v24.0"
        client._phone_number_id = "phone-1"
        client._headers = MagicMock(return_value={"Authorization": "Bearer token"})
        response = MagicMock()
        response.json.return_value = {"success": True}
        http_client = MagicMock()
        http_client.post = AsyncMock(return_value=response)
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=http_client)
        context.__aexit__ = AsyncMock(return_value=None)

        with patch.object(whatsapp.httpx, "AsyncClient", return_value=context) as factory:
            await getattr(client, method)("call-1", "answer-sdp") if with_sdp else await getattr(client, method)("call-1")

        factory.assert_called_once_with(timeout=5.0)
        (url,) = http_client.post.await_args.args
        assert url == "https://graph.facebook.com/v24.0/phone-1/calls"
        payload = http_client.post.await_args.kwargs["json"]
        assert payload["action"] == action
        assert payload["call_id"] == "call-1"
        if with_sdp:
            assert payload["session"] == {"sdp_type": "answer", "sdp": "answer-sdp"}
        response.raise_for_status.assert_called_once()

    @pytest.mark.asyncio
    async def test_api_false_success_is_an_error(self):
        client = object.__new__(whatsapp._WhatsAppCallingClient)
        client._base_url = "https://graph.facebook.com/v24.0"
        client._phone_number_id = "phone-1"
        client._headers = lambda: {}
        response = MagicMock()
        response.json.return_value = {"success": False}
        http_client = MagicMock()
        http_client.post = AsyncMock(return_value=response)
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=http_client)
        context.__aexit__ = AsyncMock(return_value=None)
        with patch.object(whatsapp.httpx, "AsyncClient", return_value=context):
            with pytest.raises(RuntimeError, match="rejected action"):
                await client.terminate("call-1")


class TestCallMedia:
    def test_fingerprint_filter_preserves_other_lines_and_line_endings(self):
        sdp = "v=0\r\na=fingerprint:sha-256 aa\r\na=fingerprint:sha-384 bb\r\na=fingerprint:sha-512 cc\r\n"

        assert whatsapp._filter_sdp_fingerprints(sdp) == "v=0\r\na=fingerprint:sha-256 aa\r\n"

    @pytest.mark.asyncio
    async def test_outbound_track_sends_silence_until_accepted(self):
        track = whatsapp._OutboundAudioTrack()

        frame = await track.recv()

        assert frame.sample_rate == 48000
        assert frame.samples == 960
        assert bytes(frame.planes[0])[:1920] == bytes(1920)

    @pytest.mark.asyncio
    async def test_disconnected_peer_ends_after_grace_period(self):
        media = object.__new__(whatsapp._CallMedia)
        media.ended = asyncio.Event()
        media._pc = SimpleNamespace(connectionState="disconnected")
        media.DISCONNECTED_GRACE_SECONDS = 0

        await media._end_after_disconnect()

        assert media.ended.is_set()

    def test_outbound_pcm_is_resampled_and_split_into_rtp_frames(self):
        media = object.__new__(whatsapp._CallMedia)
        media._closed = False
        media._outbound_resampler = None
        media._outbound_buffer = bytearray()
        media._outbound_track = whatsapp._OutboundAudioTrack()

        media.write_pcm(bytes(960))
        media.write_pcm(bytes(960))

        assert media._outbound_track.queue.qsize() == 1
        assert media._outbound_track.queue.get_nowait() == bytes(1920)

    def test_outbound_queue_holds_the_playback_lead_plus_headroom(self):
        media = whatsapp._CallMedia("offer", [], on_audio=lambda _: None, input_batch_bytes=0, playback_lead_ms=1500)

        assert media._max_outbound_frames == whatsapp._CallMedia.MAX_PENDING_OUTBOUND_FRAMES + 75

    def test_a_full_outbound_queue_keeps_the_audio_for_the_next_write(self):
        frame_bytes = whatsapp._CallMedia.FRAME_BYTES
        media = object.__new__(whatsapp._CallMedia)
        media._closed = False
        media._outbound_resampler = None
        media._outbound_buffer = bytearray(frame_bytes * 3)
        media._outbound_track = whatsapp._OutboundAudioTrack(max_frames=1)

        media.write_pcm(bytes(2))

        assert media._outbound_track.queue.qsize() == 1
        held = len(media._outbound_buffer)
        assert held >= frame_bytes * 2

        media._outbound_track.queue.get_nowait()
        media.write_pcm(bytes(2))

        assert media._outbound_track.queue.qsize() == 1
        assert len(media._outbound_buffer) < held

    @pytest.mark.asyncio
    async def test_inbound_pcm_is_resampled_and_batched(self):
        frames = []
        for _ in range(2):
            frame = whatsapp.av.AudioFrame(format="s16", layout="mono", samples=960)
            frame.sample_rate = 48000
            frame.planes[0].update(bytes(1920))
            frames.append(frame)

        class Track:
            def __init__(self):
                self.frames = iter(frames)

            async def recv(self):
                try:
                    return next(self.frames)
                except StopIteration:
                    raise whatsapp.MediaStreamError

        audio = []
        media = object.__new__(whatsapp._CallMedia)
        media._inbound_track = Track()
        media._inbound_resampler = None
        media._input_batch_bytes = 1920
        media._on_audio = audio.append
        media.ended = asyncio.Event()

        await media._read_inbound()

        assert audio == [bytes(1920)]
        assert media.ended.is_set()


class TestEdgeStartup:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("already_terminated", [False, True])
    async def test_negotiates_accepts_and_closes_in_order(self, already_terminated):
        order = []

        class Producer:
            def enqueue(self, name, request, source):
                order.append(("enqueue", request.end_session, source))

        class Media:
            def __init__(self, offer_sdp, ice_servers, on_audio, input_batch_bytes, playback_lead_ms):
                self.ended = asyncio.Event()

            async def negotiate(self):
                order.append("negotiate")
                return "answer-sdp"

            async def wait_connected(self, timeout):
                order.append("connected")

            def mark_accepted(self):
                order.append("mark_accepted")

            def start(self):
                order.append("media_start")
                self.ended.set()

            async def close(self):
                order.append("close")

        class Client:
            async def pre_accept(self, call_id, answer):
                order.append(("pre_accept", answer))

            async def accept(self, call_id, answer):
                order.append(("accept", answer))

            async def terminate(self, call_id):
                order.append("terminate")

        edge = object.__new__(whatsapp.WhatsAppCallingEdgeAdapter)
        StatefulEdgeAdapter.__init__(edge)
        edge.session_id = "call-1"
        edge.agent = "general"
        edge._offer_sdp = "offer-sdp"
        edge._user_id = "15551234567"
        edge._namespace = "phone-1"
        edge._client = Client()
        edge._terminated_calls = {"call-1": 1.0} if already_terminated else {}
        edge._input_batch_bytes = 4800
        edge._ice_servers = []
        edge._playback_lead_ms = 0
        edge._stop_requested = threading.Event()
        edge._loop = None
        edge._stop_event = None
        edge._pending = None
        edge._drain_task = None
        edge._media = None
        edge._accepted = False
        edge._released = False
        edge._end_sent = False
        edge._init_producer = lambda: setattr(edge, "_producer", Producer())

        with patch.object(whatsapp, "_CallMedia", Media):
            await edge.start()

        assert order[:6] == ["negotiate", ("pre_accept", "answer-sdp"), "connected", ("accept", "answer-sdp"), "mark_accepted", "media_start"]
        assert ("enqueue", False, Source.REALTIME) in order
        assert ("enqueue", True, Source.REALTIME) in order
        assert "close" in order
        assert ("terminate" in order) is (not already_terminated)

    @pytest.mark.asyncio
    async def test_connection_wait_failure_does_not_accept_or_terminate(self):
        order = []

        class Media:
            def __init__(self, *args, **kwargs):
                self.ended = asyncio.Event()

            async def negotiate(self):
                return "answer-sdp"

            async def wait_connected(self, timeout):
                raise TimeoutError("not connected")

            async def close(self):
                order.append("close")

        class Client:
            async def pre_accept(self, call_id, answer):
                order.append("pre_accept")

            async def accept(self, call_id, answer):
                order.append("accept")

            async def terminate(self, call_id):
                order.append("terminate")

        edge = object.__new__(whatsapp.WhatsAppCallingEdgeAdapter)
        StatefulEdgeAdapter.__init__(edge)
        edge.session_id = "call-1"
        edge.agent = None
        edge._offer_sdp = "offer-sdp"
        edge._user_id = None
        edge._namespace = None
        edge._client = Client()
        edge._terminated_calls = {}
        edge._input_batch_bytes = 0
        edge._ice_servers = []
        edge._playback_lead_ms = 0
        edge._stop_requested = threading.Event()
        edge._loop = None
        edge._stop_event = None
        edge._pending = None
        edge._drain_task = None
        edge._media = None
        edge._accepted = False
        edge._released = False
        edge._end_sent = False
        edge._init_producer = lambda: None

        with patch.object(whatsapp, "_CallMedia", Media):
            await edge.start()

        assert order == ["pre_accept", "close"]

    @staticmethod
    def _stoppable_edge(order, stop_during):
        """An edge whose ``stop()`` runs while the named negotiation step is awaited."""
        edge = object.__new__(whatsapp.WhatsAppCallingEdgeAdapter)

        class Media:
            def __init__(self, *args, **kwargs):
                self.ended = asyncio.Event()

            async def negotiate(self):
                return "answer-sdp"

            async def wait_connected(self, timeout):
                if stop_during == "connect":
                    await edge.stop()

            def end(self, reason):
                self.ended.set()

            def mark_accepted(self):
                order.append("mark_accepted")

            def start(self):
                order.append("media_start")

            async def close(self):
                order.append("close")

        class Client:
            async def pre_accept(self, call_id, answer):
                order.append("pre_accept")

            async def accept(self, call_id, answer):
                order.append("accept")
                if stop_during == "accept":
                    await edge.stop()

            async def terminate(self, call_id):
                order.append("terminate")

        StatefulEdgeAdapter.__init__(edge)
        edge.session_id = "call-1"
        edge.agent = None
        edge._offer_sdp = "offer-sdp"
        edge._user_id = None
        edge._namespace = None
        edge._client = Client()
        edge._terminated_calls = {}
        edge._input_batch_bytes = 0
        edge._playback_lead_ms = 0
        edge._ice_servers = []
        edge._stop_requested = threading.Event()
        edge._loop = None
        edge._stop_event = None
        edge._pending = None
        edge._drain_task = None
        edge._media = None
        edge._accepted = False
        edge._released = False
        edge._end_sent = False
        edge._init_producer = lambda: None
        return edge, Media

    @pytest.mark.asyncio
    async def test_a_stop_during_the_connection_wait_never_accepts(self):
        order = []
        edge, Media = self._stoppable_edge(order, "connect")

        with patch.object(whatsapp, "_CallMedia", Media):
            await edge.start()

        assert order == ["pre_accept", "close", "terminate"]

    @pytest.mark.asyncio
    async def test_a_stop_during_accept_ends_the_call_after_meta_accepts_it(self):
        order = []
        edge, Media = self._stoppable_edge(order, "accept")

        with patch.object(whatsapp, "_CallMedia", Media):
            await edge.start()

        # stop() terminates while accept is in flight; start() terminates again once accept returns.
        assert order == ["pre_accept", "accept", "close", "terminate", "terminate"]
        assert edge._accepted is False


class TestEdgeBehavior:
    def test_default_opening_prompt_uses_the_caller_and_a_subclass_can_silence_it(self):
        edge = object.__new__(whatsapp.WhatsAppCallingEdgeAdapter)
        assert "15551234567" in edge.opening_prompt("15551234567")
        assert edge.opening_prompt(None)

        class Silent(whatsapp.WhatsAppCallingEdgeAdapter):
            def opening_prompt(self, user_id):
                return None

        assert Silent.__new__(Silent).opening_prompt("15551234567") is None

    @pytest.mark.asyncio
    async def test_deliver_chunk_schedules_only_audio_and_interrupts(self):
        edge = object.__new__(whatsapp.WhatsAppCallingEdgeAdapter)
        edge.session_id = "call-1"
        edge._loop = MagicMock()
        edge._loop.is_closed.return_value = False
        edge._media = MagicMock()

        await edge.deliver_chunk(StreamChunk(event=AudioDelta(message_id="m", content=base64.b64encode(b"\x00\x01").decode())), {})
        edge._loop.call_soon_threadsafe.assert_called_once_with(edge._media.write_pcm, b"\x00\x01")

        edge._loop.call_soon_threadsafe.reset_mock()
        await edge.deliver_chunk(StreamChunk(event=Interrupt()), {})
        edge._loop.call_soon_threadsafe.assert_called_once_with(edge._media.clear_playback)

        edge._loop.call_soon_threadsafe.reset_mock()
        await edge.deliver_chunk(StreamChunk(event=TextDelta(message_id="m", content="hi")), {})
        edge._loop.call_soon_threadsafe.assert_not_called()
