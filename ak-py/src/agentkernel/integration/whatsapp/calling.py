"""Direct WhatsApp Business Calling over WebRTC (issue #1009).

Kept apart from ``adapter.py`` so a text-only deployment never imports ``aiortc`` or ``av``: they
ship in the ``whatsapp-calling`` extra.
"""

import asyncio
import base64
import json
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, cast

import av
import httpx
from aiortc import MediaStreamError, RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamTrack
from fastapi import Request

from ...core.config import AKConfig, _IceServerConfig
from ...core.model import AgentReply, AgentRequestText, AgentRequestVoice, ExecutionMode, StreamChunk
from ...realtime.audio import EDGE_SAMPLE_RATE
from ...secret import SecretManager
from ..adapter.base import EdgeLifecycleAdapter, EdgeLifecycleEvent, InboundRequest, Source, StatefulEdgeAdapter
from ..adapter.lifecycle import EdgeLifecycleRESTRequestHandler
from ..adapter.meta import verify_signature
from ..adapter.producer import IntegrationProducer
from ..adapter.webhook import WebhookRESTRequestHandler
from .adapter import NAME, WEBHOOK_PATH, WhatsAppInboundAdapter, _WhatsAppClient


class _WhatsAppCallingClient(_WhatsAppClient):
    """WhatsApp Business Calling API calls, sharing the text client's credentials."""

    API_TIMEOUT_SECONDS = 5.0

    def __init__(self) -> None:
        super().__init__()
        if not self.app_secret:
            secret_key = AKConfig.get().whatsapp.app_secret_key
            setting = SecretManager.current().describe(secret_key, "whatsapp.app_secret") if secret_key else "whatsapp.app_secret"
            raise ValueError(f"Incomplete WhatsApp configuration: set {setting}.")

    async def pre_accept(self, call_id: str, answer_sdp: str) -> None:
        await self._call(
            call_id,
            {
                "messaging_product": "whatsapp",
                "call_id": call_id,
                "action": "pre_accept",
                "session": {"sdp_type": "answer", "sdp": answer_sdp},
            },
        )

    async def accept(self, call_id: str, answer_sdp: str) -> None:
        await self._call(
            call_id,
            {
                "messaging_product": "whatsapp",
                "call_id": call_id,
                "action": "accept",
                "session": {"sdp_type": "answer", "sdp": answer_sdp},
            },
        )

    async def terminate(self, call_id: str) -> None:
        await self._call(call_id, {"messaging_product": "whatsapp", "call_id": call_id, "action": "terminate"})

    async def _call(self, call_id: str, payload: dict[str, Any]) -> None:
        url = f"{self._base_url}/{self._phone_number_id}/calls"
        async with httpx.AsyncClient(timeout=self.API_TIMEOUT_SECONDS) as client:
            response = await client.post(url, json=payload, headers=self._headers())
            response.raise_for_status()
            body = response.json()
            if isinstance(body, dict) and body.get("success") is False:
                raise RuntimeError(f"WhatsApp Calling API rejected action for call {call_id}")


@dataclass
class _PendingCall:
    call_id: str
    offer_sdp: str
    user_id: str | None
    namespace: str | None
    created_at: float


class WhatsAppCallingLifecycleAdapter(EdgeLifecycleAdapter):
    """Verify Meta calls deliveries and translate them into per-call edges."""

    name = NAME
    webhook_path = WEBHOOK_PATH
    PENDING_CALL_TTL_SECONDS = 120.0
    _log = logging.getLogger("ak.integration.whatsapp")

    def __init__(self) -> None:
        self._client = _WhatsAppCallingClient()
        self._pending: dict[str, _PendingCall] = {}
        self._terminated: dict[str, float] = {}
        self._lock = threading.Lock()

    async def parse(self, raw: Any) -> EdgeLifecycleEvent | None:
        await verify_signature(raw, self._client.app_secret)
        try:
            body = await raw.json()
        except (TypeError, ValueError):
            self._log.warning("Ignoring malformed WhatsApp calls delivery")
            return None
        if not isinstance(body, dict) or body.get("object") != "whatsapp_business_account":
            return None

        now = time.monotonic()
        with self._lock:
            self._purge_expired(now)

        entries = body.get("entry")
        if not isinstance(entries, list):
            return None
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("changes"), list):
                continue
            for change in entry["changes"]:
                if not isinstance(change, dict) or change.get("field") != "calls":
                    continue
                value = change.get("value")
                if not isinstance(value, dict) or not isinstance(value.get("calls"), list):
                    continue
                contacts = value.get("contacts")
                contact = contacts[0] if isinstance(contacts, list) and contacts and isinstance(contacts[0], dict) else {}
                metadata = value.get("metadata")
                namespace = metadata.get("phone_number_id") if isinstance(metadata, dict) else None
                for call in value["calls"]:
                    if not isinstance(call, dict):
                        continue
                    call_id = call.get("id")
                    if not isinstance(call_id, str) or not call_id:
                        self._log.warning("Ignoring WhatsApp call event without a call id")
                        continue
                    event = call.get("event")
                    if event == "connect":
                        direction = call.get("direction")
                        if direction not in (None, "USER_INITIATED"):
                            self._log.warning("Ignoring unsupported WhatsApp business-initiated call")
                            continue
                        session = call.get("session")
                        if (
                            not isinstance(session, dict)
                            or session.get("sdp_type") != "offer"
                            or not isinstance(session.get("sdp"), str)
                            or not session["sdp"]
                        ):
                            self._log.warning("Ignoring WhatsApp connect without a valid offer SDP")
                            continue
                        user_id = call.get("from") or call.get("from_user_id") or contact.get("user_id") or contact.get("wa_id")
                        if not isinstance(user_id, str) or not user_id:
                            user_id = None
                        resolved_namespace = namespace if isinstance(namespace, str) and namespace else self._client.phone_number_id
                        pending = _PendingCall(call_id, session["sdp"], user_id, resolved_namespace, now)
                        with self._lock:
                            self._pending[call_id] = pending
                        return EdgeLifecycleEvent(session_id=call_id, start=True)
                    if event == "terminate":
                        with self._lock:
                            self._terminated[call_id] = now
                        return EdgeLifecycleEvent(session_id=call_id, start=False)
                    self._log.debug(f"Ignoring unsupported WhatsApp call event: {event}")
        return None

    def _purge_expired(self, now: float) -> None:
        expired_before = now - self.PENDING_CALL_TTL_SECONDS
        self._pending = {call_id: call for call_id, call in self._pending.items() if call.created_at >= expired_before}
        for call_id, timestamp in list(self._terminated.items()):
            if timestamp < expired_before:
                del self._terminated[call_id]

    def create_edge(self, session_id: str) -> "WhatsAppCallingEdgeAdapter":
        with self._lock:
            pending = self._pending.pop(session_id, None)
            terminated_calls = self._terminated
        if pending is None:
            self._log.error(f"No pending WhatsApp call offer for call {session_id}")
            return WhatsAppCallingEdgeAdapter(session_id, "", None, None, self._client, terminated_calls)
        return WhatsAppCallingEdgeAdapter(
            pending.call_id,
            pending.offer_sdp,
            pending.user_id,
            pending.namespace,
            self._client,
            terminated_calls,
        )


class WhatsAppWebhookRESTRequestHandler(WebhookRESTRequestHandler):
    """Dispatch Meta's shared callback to both WhatsApp text and calling paths.

    In ``execution.mode: realtime`` the process answers calls only. A text there would open a billed
    realtime session whose reply has no live call to reach, so text deliveries are verified and
    acknowledged but not enqueued (#1100 tracks answering both from one process).
    """

    serverless_compatible = False

    def __init__(self, producer: IntegrationProducer | None = None) -> None:
        super().__init__(WhatsAppInboundAdapter(), producer=producer)
        self._calling = EdgeLifecycleRESTRequestHandler(WhatsAppCallingLifecycleAdapter())
        self._answers_text = AKConfig.get().execution.mode != ExecutionMode.REALTIME

    async def handle(self, request: Request) -> Any:
        body = await request.body()
        try:
            payload = json.loads(body)
        except (TypeError, ValueError):
            payload = None
        has_calls = False
        if isinstance(payload, dict) and isinstance(payload.get("entry"), list):
            has_calls = any(
                isinstance(change, dict) and change.get("field") == "calls"
                for entry in payload["entry"]
                if isinstance(entry, dict) and isinstance(entry.get("changes"), list)
                for change in entry["changes"]
            )
        if has_calls:
            await self._calling.handle(request)
        if self._answers_text:
            return await super().handle(request)
        await self.adapter.verify(request)
        self._log.debug("Not enqueuing WhatsApp text: a realtime-mode process answers calls only")
        return self.adapter.success_response()


class WhatsAppCallingEdgeAdapter(StatefulEdgeAdapter):
    """One direct WebRTC connection between a WhatsApp caller and the realtime pool."""

    name = NAME
    MAX_PENDING_REQUESTS = 64
    SESSION_END_TIMEOUT_SECONDS = 2.0
    _log = logging.getLogger("ak.integration.whatsapp")

    def __init__(
        self,
        session_id: str,
        offer_sdp: str,
        user_id: str | None,
        namespace: str | None,
        client: _WhatsAppCallingClient,
        terminated_calls: dict[str, float] | None = None,
    ) -> None:
        super().__init__()
        config = AKConfig.get()
        self.session_id = session_id
        self.agent = config.whatsapp.agent or None
        self._offer_sdp = offer_sdp
        self._user_id = user_id
        self._namespace = namespace
        self._client = client
        self._terminated_calls = terminated_calls if terminated_calls is not None else {}
        self._input_batch_ms = config.execution.realtime.input_batch_ms
        self._input_batch_bytes = int(EDGE_SAMPLE_RATE * 2 * (self._input_batch_ms / 1000))
        self._playback_lead_ms = config.execution.realtime.playback_lead_ms
        self._ice_servers = self._make_ice_servers(config.whatsapp.calling.ice_servers)
        self._stop_requested = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._pending: asyncio.Queue[InboundRequest] | None = None
        self._drain_task: asyncio.Task[None] | None = None
        self._media: _CallMedia | None = None
        self._accepted = False
        self._released = False
        self._end_sent = False

    @staticmethod
    def _make_ice_servers(configured: list[_IceServerConfig]) -> list[RTCIceServer]:
        servers: list[RTCIceServer] = []
        secrets = SecretManager.current()
        for server in configured:
            credential = server.credential
            if not credential and server.credential_key:
                credential = secrets.get(server.credential_key, default="") or ""
            if server.username and not credential:
                logging.getLogger("ak.integration.whatsapp").warning("WhatsApp TURN server has a username but no resolvable credential")
            servers.append(
                RTCIceServer(
                    urls=server.urls,
                    username=server.username,
                    credential=credential,
                )
            )
        return servers

    def opening_prompt(self, user_id: str | None) -> str | None:
        """Return the default greeting prompt; subclasses may suppress or replace it."""
        if user_id:
            return f"A user named {user_id} just connected. Say a very short hello to them and confirm you are connected!"
        return "A user just connected. Say a very short hello and confirm you are connected!"

    async def start(self) -> None:
        if not self._offer_sdp:
            self._log.error(f"Cannot start WhatsApp call {self.session_id}: the offer SDP is missing")
            return
        if self._stop_requested.is_set():
            return
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._init_producer()
        self._pending = asyncio.Queue(maxsize=self.MAX_PENDING_REQUESTS)
        self._drain_task = asyncio.create_task(self._drain_requests())
        media = _CallMedia(
            self._offer_sdp,
            self._ice_servers,
            on_audio=self._stage_audio,
            input_batch_bytes=self._input_batch_bytes,
            playback_lead_ms=self._playback_lead_ms,
        )
        self._media = media
        try:
            # stop() may run during any await below; it has already released the call, so stop here.
            answer = await media.negotiate()
            if self._stop_requested.is_set():
                return
            await self._client.pre_accept(self.session_id, answer)
            await media.wait_connected(timeout=10.0)
            if self._stop_requested.is_set():
                return
            await self._client.accept(self.session_id, answer)
            if self._stop_requested.is_set():
                # stop()'s terminate may have reached Meta before this accept did: end the call again.
                await self._terminate()
                return
            self._accepted = True
            media.mark_accepted()
            media.start()
            prompt = self.opening_prompt(self._user_id)
            if prompt:
                self._stage_request(AgentRequestText(prompt=prompt))
            assert media.ended is not None
            await media.ended.wait()
        except asyncio.CancelledError:
            raise
        except Exception:
            self._log.exception(f"WhatsApp call {self.session_id} failed to start or run")
            await self._release(terminate=self._accepted)
            return
        await self._release(terminate=True)

    async def stop(self) -> None:
        self._stop_requested.set()
        if self._media is not None and self._media.ended is not None:
            self._media.end("edge stopped")
        await self._release(terminate=True)

    def _stage_audio(self, raw_pcm: bytes) -> None:
        self._stage_request(self._enqueue_audio(raw_pcm))

    def _stage_request(self, request: AgentRequestText | AgentRequestVoice) -> None:
        if self._producer is None or self._pending is None or not self._accepted or self._end_sent:
            return
        try:
            self._pending.put_nowait(self._enqueue(request, user_id=self._user_id, namespace=self._namespace))
        except asyncio.QueueFull:
            self._log.warning(f"Realtime input queue is full for WhatsApp call {self.session_id}; dropping audio")

    async def _drain_requests(self) -> None:
        assert self._pending is not None
        while True:
            inbound = await self._pending.get()
            try:
                assert self._producer is not None
                await asyncio.to_thread(self._producer.enqueue, self.name, inbound, Source.REALTIME)
            except Exception:
                self._log.exception(f"Failed to enqueue realtime input for WhatsApp call {self.session_id}")
            finally:
                self._pending.task_done()

    async def _release(self, terminate: bool) -> None:
        if self._released:
            return
        self._released = True
        if self._accepted and self._producer is not None and not self._end_sent:
            self._end_sent = True
            if self._pending is not None and self._drain_task is not None:
                try:
                    await asyncio.wait_for(self._pending.join(), timeout=self.SESSION_END_TIMEOUT_SECONDS)
                except asyncio.TimeoutError:
                    self._log.warning(
                        f"Staged input for WhatsApp call {self.session_id} was not all sent within "
                        f"{self.SESSION_END_TIMEOUT_SECONDS}s; skipping the end-of-session control"
                    )
                else:
                    try:
                        await asyncio.wait_for(
                            asyncio.to_thread(self._producer.enqueue, self.name, self._enqueue_end(), Source.REALTIME),
                            timeout=self.SESSION_END_TIMEOUT_SECONDS,
                        )
                    except asyncio.TimeoutError:
                        self._log.warning(f"End-of-session control for WhatsApp call {self.session_id} timed out")
                    except Exception:
                        self._log.exception(f"Could not send end-of-session control for WhatsApp call {self.session_id}")
        if self._drain_task is not None:
            self._drain_task.cancel()
            try:
                await self._drain_task
            except asyncio.CancelledError:
                pass
            self._drain_task = None
        if self._media is not None:
            await self._media.close()
        if terminate:
            await self._terminate()

    async def _terminate(self) -> None:
        if self.session_id in self._terminated_calls:
            return
        try:
            await self._client.terminate(self.session_id)
        except Exception:
            self._log.debug(f"Could not terminate WhatsApp call {self.session_id}", exc_info=True)

    async def deliver_chunk(self, chunk: StreamChunk, reply_context: dict[str, str]) -> None:
        if chunk.error:
            self._log.error(f"Realtime response failed for WhatsApp call {self.session_id}: {chunk.error}")
            return
        event = chunk.event
        if event is None or self._media is None or self._loop is None:
            return
        if self._loop.is_closed():
            self._log.debug(f"Dropping realtime output for closed WhatsApp call {self.session_id}")
            return
        if event.type == "audio_delta":
            try:
                pcm = base64.b64decode(event.content, validate=True)
            except (ValueError, TypeError):
                self._log.warning(f"Ignoring malformed audio output for WhatsApp call {self.session_id}")
                return
            if pcm:
                self._loop.call_soon_threadsafe(self._media.write_pcm, pcm)
        elif event.type == "interrupt":
            self._loop.call_soon_threadsafe(self._media.clear_playback)
        elif event.type in ("text_delta", "agent_changed", "input_transcript"):
            self._log.debug(f"Realtime event {event.type} received for WhatsApp call {self.session_id}")

    async def deliver(self, reply: AgentReply, reply_context: dict[str, str]) -> None:
        self._log.debug(f"Ignoring non-streaming reply for WhatsApp voice call {self.session_id}")

    async def deliver_error(self, message: str, reply_context: dict[str, str]) -> None:
        self._log.error(f"Realtime response error for WhatsApp call {self.session_id}: {message}")


class _CallMedia:
    """WebRTC negotiation and PCM conversion for one WhatsApp call."""

    INBOUND_SAMPLE_RATE = 48000
    OUTBOUND_SAMPLE_RATE = 48000
    FRAME_SECONDS = 0.02
    FRAME_SAMPLES = 960
    FRAME_BYTES = FRAME_SAMPLES * 2
    # Outbound queue room beyond the playback lead (1 s of audio), for pacing jitter.
    MAX_PENDING_OUTBOUND_FRAMES = 50
    ICE_GATHER_TIMEOUT_SECONDS = 10.0
    DISCONNECTED_GRACE_SECONDS = 5.0
    _log = logging.getLogger("ak.integration.whatsapp")

    def __init__(
        self,
        offer_sdp: str,
        ice_servers: list[RTCIceServer],
        on_audio: Callable[[bytes], None],
        input_batch_bytes: int,
        playback_lead_ms: int = 0,
    ) -> None:
        self._offer_sdp = offer_sdp
        self._ice_servers = ice_servers
        self._on_audio = on_audio
        self._input_batch_bytes = input_batch_bytes
        # The pool keeps up to playback_lead_ms of audio ahead of real time, so the queue holds that much plus headroom.
        self._max_outbound_frames = self.MAX_PENDING_OUTBOUND_FRAMES + math.ceil(playback_lead_ms / (self.FRAME_SECONDS * 1000))
        self._pc: RTCPeerConnection | None = None
        self._outbound_track: _OutboundAudioTrack | None = None
        self._inbound_track: MediaStreamTrack | None = None
        self._connected: asyncio.Event | None = None
        self.ended: asyncio.Event | None = None
        self._ice_gathered: asyncio.Event | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._disconnect_task: asyncio.Task[None] | None = None
        self._started = False
        self._accepted = False
        self._closed = False
        self._inbound_resampler: av.AudioResampler | None = None
        self._outbound_resampler: av.AudioResampler | None = None
        self._outbound_buffer = bytearray()

    async def negotiate(self) -> str:
        pc = RTCPeerConnection(RTCConfiguration(iceServers=self._ice_servers))
        self._pc = pc
        self._connected = asyncio.Event()
        self.ended = asyncio.Event()
        self._ice_gathered = asyncio.Event()

        @pc.on("track")
        def on_track(track: MediaStreamTrack) -> None:
            if track.kind != "audio":
                track.stop()
                return
            self._inbound_track = track
            if self._started:
                self._start_reading()

        @pc.on("connectionstatechange")
        async def on_connection_state_change() -> None:
            state = pc.connectionState
            if state == "connected":
                assert self._connected is not None
                self._connected.set()
                if self._disconnect_task is not None:
                    self._disconnect_task.cancel()
                    self._disconnect_task = None
            elif state in ("failed", "closed"):
                self.end(f"connection {state}")
            elif state == "disconnected" and self._disconnect_task is None:
                self._disconnect_task = asyncio.create_task(self._end_after_disconnect())

        @pc.on("icegatheringstatechange")
        def on_ice_gathering_state_change() -> None:
            if pc.iceGatheringState == "complete":
                assert self._ice_gathered is not None
                self._ice_gathered.set()

        await pc.setRemoteDescription(RTCSessionDescription(sdp=self._offer_sdp, type="offer"))
        self._outbound_track = _OutboundAudioTrack(self._max_outbound_frames)
        pc.addTrack(self._outbound_track)
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        if pc.iceGatheringState != "complete":
            assert self._ice_gathered is not None
            try:
                await asyncio.wait_for(self._ice_gathered.wait(), timeout=self.ICE_GATHER_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                description = pc.localDescription
                if description is None or "a=candidate:" not in description.sdp:
                    raise RuntimeError("ICE gathering produced no candidates")
                self._log.warning("WhatsApp call ICE gathering timed out; using gathered candidates")
        description = pc.localDescription
        if description is None:
            raise RuntimeError("WebRTC produced no local SDP answer")
        return _filter_sdp_fingerprints(description.sdp)

    async def wait_connected(self, timeout: float = 10.0) -> None:
        connected = self._connected
        if connected is None:
            raise RuntimeError("WebRTC negotiation has not started")
        await asyncio.wait_for(connected.wait(), timeout=timeout)

    def mark_accepted(self) -> None:
        self._accepted = True
        if self._outbound_track is not None:
            self._outbound_track.mark_accepted()

    def start(self) -> None:
        self._started = True
        if self._inbound_track is not None:
            self._start_reading()

    def _start_reading(self) -> None:
        if self._read_task is None and self._inbound_track is not None:
            self._read_task = asyncio.create_task(self._read_inbound())

    async def _read_inbound(self) -> None:
        track = self._inbound_track
        if track is None:
            return
        resampler = av.AudioResampler(format="s16", layout="mono", rate=EDGE_SAMPLE_RATE)
        self._inbound_resampler = resampler
        buffer = bytearray()
        try:
            while True:
                frame = cast(av.AudioFrame, await track.recv())
                for converted in resampler.resample(frame):
                    raw = self._pcm_bytes(converted)
                    self._stage_inbound_pcm(raw, buffer)
        except asyncio.CancelledError:
            raise
        except Exception:
            try:
                for converted in resampler.resample(None):
                    self._stage_inbound_pcm(self._pcm_bytes(converted), buffer)
            except Exception:
                self._log.exception("Could not flush WhatsApp inbound audio resampler")
            if buffer:
                self._on_audio(bytes(buffer))
            self.end("inbound track ended")

    def _stage_inbound_pcm(self, raw: bytes, buffer: bytearray) -> None:
        if not raw:
            return
        if self._input_batch_bytes <= 0:
            self._on_audio(raw)
            return
        buffer.extend(raw)
        if len(buffer) >= self._input_batch_bytes:
            self._on_audio(bytes(buffer))
            buffer.clear()

    def write_pcm(self, pcm16_24k: bytes) -> None:
        if self._closed or len(pcm16_24k) < 2:
            return
        samples = len(pcm16_24k) // 2
        frame = av.AudioFrame(format="s16", layout="mono", samples=samples)
        frame.sample_rate = EDGE_SAMPLE_RATE
        frame.planes[0].update(pcm16_24k[: samples * 2])
        if self._outbound_resampler is None:
            self._outbound_resampler = av.AudioResampler(format="s16", layout="mono", rate=self.OUTBOUND_SAMPLE_RATE)
        for converted in self._outbound_resampler.resample(frame):
            self._outbound_buffer.extend(self._pcm_bytes(converted))
        if self._outbound_track is None:
            return
        queue = self._outbound_track.queue
        while len(self._outbound_buffer) >= self.FRAME_BYTES:
            if queue.full():
                # Keep the rest in the buffer: the next write moves it on, so no audio is lost.
                self._log.warning("WhatsApp call audio queue is full; holding audio until it drains")
                break
            queue.put_nowait(bytes(self._outbound_buffer[: self.FRAME_BYTES]))
            del self._outbound_buffer[: self.FRAME_BYTES]

    def clear_playback(self) -> None:
        if self._outbound_track is not None:
            while not self._outbound_track.queue.empty():
                try:
                    self._outbound_track.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
        self._outbound_buffer.clear()
        self._outbound_resampler = av.AudioResampler(format="s16", layout="mono", rate=self.OUTBOUND_SAMPLE_RATE)

    @staticmethod
    def _pcm_bytes(frame: av.AudioFrame) -> bytes:
        return bytes(frame.planes[0])[: frame.samples * 2]

    def end(self, reason: str) -> None:
        if self.ended is not None and not self.ended.is_set():
            self._log.info(f"WhatsApp call ended: {reason}")
            self.ended.set()

    async def _end_after_disconnect(self) -> None:
        try:
            await asyncio.sleep(self.DISCONNECTED_GRACE_SECONDS)
            pc = self._pc
            if pc is not None and pc.connectionState == "disconnected":
                self.end("disconnected")
        except asyncio.CancelledError:
            raise

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for task in (self._read_task, self._disconnect_task):
            if task is not None:
                task.cancel()
        for task in (self._read_task, self._disconnect_task):
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        if self._outbound_track is not None:
            self._outbound_track.stop()
            while not self._outbound_track.queue.empty():
                try:
                    self._outbound_track.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
        if self._pc is not None:
            await self._pc.close()


class _OutboundAudioTrack(MediaStreamTrack):
    """Pace 20 ms, 48 kHz mono PCM frames, sending silence while the agent is idle."""

    kind = "audio"

    def __init__(self, max_frames: int = _CallMedia.MAX_PENDING_OUTBOUND_FRAMES) -> None:
        super().__init__()
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=max_frames)
        self._accepted = False
        self._timestamp = 0
        self._next_deadline: float | None = None

    def mark_accepted(self) -> None:
        self._accepted = True

    async def recv(self) -> av.AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        now = time.monotonic()
        if self._next_deadline is None:
            self._next_deadline = now
        delay = self._next_deadline - now
        if delay > 0:
            await asyncio.sleep(delay)
        self._next_deadline += _CallMedia.FRAME_SECONDS
        pcm = bytes(_CallMedia.FRAME_BYTES)
        if self._accepted:
            try:
                pcm = self.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        frame = av.AudioFrame(format="s16", layout="mono", samples=_CallMedia.FRAME_SAMPLES)
        frame.planes[0].update(pcm)
        frame.sample_rate = _CallMedia.OUTBOUND_SAMPLE_RATE
        frame.pts = self._timestamp
        frame.time_base = Fraction(1, _CallMedia.OUTBOUND_SAMPLE_RATE)
        self._timestamp += _CallMedia.FRAME_SAMPLES
        return frame


def _filter_sdp_fingerprints(sdp: str) -> str:
    """Remove unsupported SHA-384/512 fingerprint lines without changing SDP line endings."""
    return "".join(line for line in sdp.splitlines(keepends=True) if not line.startswith(("a=fingerprint:sha-384", "a=fingerprint:sha-512")))


__all__ = [
    "WhatsAppCallingEdgeAdapter",
    "WhatsAppCallingLifecycleAdapter",
    "WhatsAppWebhookRESTRequestHandler",
]
