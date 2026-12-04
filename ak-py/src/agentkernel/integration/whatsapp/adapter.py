"""WhatsApp Cloud API inbound/outbound adapter pair (spec #524 §9)."""

import asyncio
import base64
import json
import logging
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
from ...core.model import AgentReply, AgentRequest, AgentRequestFile, AgentRequestImage, AgentRequestText, AgentRequestVoice, StreamChunk
from ...core.multimodal.storage import AttachmentStorageManager
from ...realtime.audio import EDGE_SAMPLE_RATE
from ...secret import SecretManager
from ..adapter.base import (
    ATTACHMENTS_DISABLED_ERROR,
    SESSION_CACHE_ERROR,
    EdgeLifecycleAdapter,
    EdgeLifecycleEvent,
    InboundAdapter,
    InboundParseResult,
    InboundRequest,
    OutboundAdapter,
    Source,
    StatefulEdgeAdapter,
)
from ..adapter.lifecycle import EdgeLifecycleRESTRequestHandler
from ..adapter.meta import answer_challenge, verify_signature
from ..adapter.producer import IntegrationProducer
from ..adapter.routes import BUILTIN_WEBHOOK_ROUTES
from ..adapter.webhook import WebhookRESTRequestHandler

NAME = "whatsapp"
WEBHOOK_PATH = BUILTIN_WEBHOOK_ROUTES[NAME].webhook_path


class _WhatsAppClient:
    """The Cloud API calls both halves make."""

    _log = logging.getLogger("ak.integration.whatsapp")

    def __init__(self):
        config = AKConfig.get().whatsapp
        # An empty field falls back to the secret provider, under the key its *_key field names.
        secrets = SecretManager.current()
        self._access_token = config.access_token or secrets.get(config.access_token_key, default="")
        self._phone_number_id = config.phone_number_id
        self._verify_token = config.verify_token or secrets.get(config.verify_token_key, default="")
        self._app_secret = config.app_secret or secrets.get(config.app_secret_key, default="")
        self._base_url = f"https://graph.facebook.com/{config.api_version or 'v24.0'}"
        missing = [
            secrets.describe(key, field) if key else field
            for field, key, value in (
                ("whatsapp.access_token", config.access_token_key, self._access_token),
                ("whatsapp.phone_number_id", None, self._phone_number_id),
                ("whatsapp.verify_token", config.verify_token_key, self._verify_token),
            )
            if not value
        ]
        if missing:
            message = f"Incomplete WhatsApp configuration: set {'; '.join(missing)}."
            self._log.error(message)
            raise ValueError(message)

    @property
    def app_secret(self) -> str:
        return self._app_secret

    @property
    def phone_number_id(self) -> str:
        return self._phone_number_id

    @property
    def verify_token(self) -> str:
        return self._verify_token

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token}", "Content-Type": "application/json"}

    async def send_message(self, to_number: str, chunks: list[str], reply_to_message_id: str | None = None) -> None:
        """Send a (possibly split) message, replying to the original on the first chunk only."""
        url = f"{self._base_url}/{self._phone_number_id}/messages"
        async with httpx.AsyncClient() as client:
            for index, chunk in enumerate(chunks):
                payload = {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": to_number,
                    "type": "text",
                    "text": {"body": chunk},
                }
                if index == 0 and reply_to_message_id:
                    payload["context"] = {"message_id": reply_to_message_id}
                response = await client.post(url, json=payload, headers=self._headers())
                response.raise_for_status()
                self._log.debug(f"Message sent successfully: {response.json()}")

    async def media_info(self, media_id: str) -> tuple[int | None, str | None]:
        """Get a media file's size and MIME type, so an oversized file is refused before download."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(f"{self._base_url}/{media_id}", headers={"Authorization": f"Bearer {self._access_token}"})
                response.raise_for_status()
                info = response.json()
            file_size = info.get("file_size")
            if file_size is None:
                self._log.error(f"No file size found for media ID {media_id}")
                return None, None
            return int(file_size), info.get("mime_type")
        except Exception as e:
            self._log.error(f"Error getting media info {media_id}: {e}")
            return None, None

    async def download_media(self, media_id: str, max_file_size: int) -> str | None:
        """Stream a media file and return it base64-encoded, aborting past ``max_file_size``.

        ``media_info`` has already refused anything Meta *declares* as oversized; this second
        ceiling is what keeps a body that turns out larger than its declaration from filling this
        process before the transfer ends.

        :param media_id: The platform's media id.
        :param max_file_size: The ``api.max_file_size`` ceiling, in bytes.
        :return: The base64-encoded file, or None when it could not be taken.
        """
        try:
            headers = {"Authorization": f"Bearer {self._access_token}"}
            async with httpx.AsyncClient() as client:
                response = await client.get(f"{self._base_url}/{media_id}", headers=headers)
                response.raise_for_status()
                media_url = response.json().get("url")
                if not media_url:
                    self._log.error(f"No URL found for media ID {media_id}")
                    return None

                buffer = bytearray()
                async with client.stream("GET", media_url, headers=headers) as media:
                    media.raise_for_status()
                    async for chunk in media.aiter_bytes():
                        buffer.extend(chunk)
                        if len(buffer) > max_file_size:
                            self._log.error(f"Media {media_id} exceeded {max_file_size} bytes mid-transfer; download aborted")
                            return None
            return base64.b64encode(bytes(buffer)).decode("utf-8")
        except Exception as e:
            self._log.error(f"Error downloading media {media_id}: {e}")
            return None


class WhatsAppInboundAdapter(InboundAdapter):
    """WhatsApp webhook events -> normalized requests."""

    name = NAME
    webhook_path = WEBHOOK_PATH
    challenge_path = BUILTIN_WEBHOOK_ROUTES[NAME].challenge_path

    _log = logging.getLogger("ak.integration.whatsapp")

    def __init__(self):
        config = AKConfig.get()
        self._agent = config.whatsapp.agent or None
        self._max_file_size = config.api.max_file_size
        self._client = _WhatsAppClient()

    def missing_verification_settings(self) -> list[str]:
        """Without an app secret the delivery signature is never checked (``verify_signature``)."""
        return [] if self._client.app_secret else ["whatsapp.app_secret"]

    async def verify(self, raw: Request) -> None:
        await verify_signature(raw, self._client.app_secret)

    async def challenge(self, raw: Request) -> Any:
        return await answer_challenge(raw, self._client.verify_token)

    async def parse(self, raw: Request) -> InboundParseResult:
        """Normalize every message in the delivery; one webhook can carry several."""
        body = await raw.json()
        self._log.debug(f"Received WhatsApp webhook: {body}")
        if body.get("object") != "whatsapp_business_account":
            return InboundParseResult()

        requests: list[InboundRequest] = []
        for entry in body.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                for status in value.get("statuses", []):
                    self._log.debug(f"Message status update: {status}")
                for message in value.get("messages", []):
                    parsed = await self._to_request(message)
                    if parsed is not None:
                        requests.append(parsed)
        return InboundParseResult(requests=requests)

    async def _to_request(self, message: dict) -> InboundRequest | None:
        """Normalize one WhatsApp message, or None when it carries nothing runnable."""
        message_id = message.get("id")
        from_number = message.get("from")
        message_type = message.get("type")
        if not from_number or not message_id:
            self._log.warning("Message missing required fields (from/id)")
            return None

        self._log.debug(f"Processing message {message_id} from {from_number} of type {message_type}")

        requests: list[AgentRequest] = []
        text: str | None = None

        if message_type == "text":
            text = message.get("text", {}).get("body")
        elif message_type == "interactive":
            interactive = message.get("interactive", {})
            if interactive.get("type") == "button_reply":
                text = interactive.get("button_reply", {}).get("title")
            elif interactive.get("type") == "list_reply":
                text = interactive.get("list_reply", {}).get("title")
        elif message_type in ("image", "document"):
            text = await self._add_media(message, message_type, message_id, from_number, requests)
            if text is None:
                return None
        elif message_type in ("video", "audio"):
            await self._say(from_number, "Sorry, audio and video messages are not supported yet.", message_id)
            return None

        if not text:
            self._log.warning(f"Unsupported message type: {message_type}")
            return None

        requests.insert(0, AgentRequestText(prompt=text))
        requests, _ = AttachmentStorageManager.offload(
            from_number,
            requests,
            attachments_disabled_error=ATTACHMENTS_DISABLED_ERROR,
            session_cache_error=SESSION_CACHE_ERROR,
        )

        return InboundRequest(
            # The sender's number is the conversation: WhatsApp has no thread of its own.
            session_id=from_number,
            request_id=message_id,
            requests=requests,
            prompt=text,
            agent=self._agent,
            user_id=from_number,
            # The business number the message was sent to is the scope the sender is seen under (#603).
            namespace=self._client.phone_number_id,
            reply_context={"to": from_number, "reply_to_message_id": message_id},
        )

    async def _add_media(self, message: dict, message_type: str, message_id: str, from_number: str, requests: list[AgentRequest]) -> str | None:
        """Download an image or document onto ``requests``.

        :return: The caption to use as the prompt, or None when the media could not be taken.
        """
        info = message.get(message_type, {})
        caption = info.get("caption", "")
        filename = info.get("filename", "document")
        label = "[Image received]" if message_type == "image" else f"[Document received: {filename}]"
        media_id = info.get("id")
        if not media_id:
            return caption or label

        noun = "image" if message_type == "image" else f"document '{filename}'"
        media_size, media_mime_type = await self._client.media_info(media_id)
        if media_size is None:
            await self._say(from_number, f"Sorry, I could not retrieve the {noun} information. Please try again.", message_id)
            return None
        if media_size > self._max_file_size:
            await self._say(
                from_number,
                f"Sorry, the {noun} file size ({media_size / (1024 * 1024):.2f} MB) exceeds the maximum allowed size of "
                f"{self._max_file_size / (1024 * 1024):.2f} MB.",
                message_id,
            )
            return None

        data = await self._client.download_media(media_id, self._max_file_size)
        if data is None:
            await self._say(from_number, f"Sorry, I could not download the {noun}. Please try again.", message_id)
            return None

        if message_type == "image":
            requests.append(
                AgentRequestImage(
                    image_data=data, name=f"whatsapp_image_{message_id}", mime_type=media_mime_type or info.get("mime_type", "image/jpeg")
                )
            )
        else:
            requests.append(AgentRequestFile(file_data=data, name=filename, mime_type=media_mime_type or info.get("mime_type")))
        self._log.info(f"{noun} downloaded and added to request")
        return caption or label

    async def _say(self, to_number: str, text: str, reply_to_message_id: str | None) -> None:
        """Tell the sender why their message is not being run."""
        try:
            await self._client.send_message(to_number, [text], reply_to_message_id)
        except Exception as e:
            self._log.error(f"Could not send a WhatsApp message: {e}")


class WhatsAppOutboundAdapter(OutboundAdapter):
    """Agent replies -> WhatsApp messages."""

    name = NAME
    MESSAGE_LIMIT = 4096

    _log = logging.getLogger("ak.integration.whatsapp")

    def __init__(self):
        self._acknowledgement = AKConfig.get().whatsapp.agent_acknowledgement or None
        self._client = _WhatsAppClient()

    async def acknowledge(self, reply_context: dict[str, str]) -> dict[str, str]:
        if self._acknowledgement:
            try:
                await self._client.send_message(reply_context["to"], [self._acknowledgement], reply_context.get("reply_to_message_id"))
            except Exception as e:
                self._log.warning(f"Could not send the WhatsApp acknowledgement: {e}")
        return {}

    async def deliver(self, reply: AgentReply, reply_context: dict[str, str]) -> None:
        await self._client.send_message(reply_context["to"], self.split_reply(str(reply)), reply_context.get("reply_to_message_id"))

    async def deliver_error(self, message: str, reply_context: dict[str, str]) -> None:
        try:
            await self._client.send_message(reply_context["to"], [message], reply_context.get("reply_to_message_id"))
        except Exception as e:
            self._log.error(f"Could not deliver the WhatsApp error message: {e}")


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
    """Dispatch Meta's shared callback to both WhatsApp text and calling paths."""

    serverless_compatible = False

    def __init__(self, producer: IntegrationProducer | None = None) -> None:
        super().__init__(WhatsAppInboundAdapter(), producer=producer)
        self._calling = EdgeLifecycleRESTRequestHandler(WhatsAppCallingLifecycleAdapter())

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
        return await super().handle(request)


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
        )
        self._media = media
        try:
            answer = await media.negotiate()
            await self._client.pre_accept(self.session_id, answer)
            await media.wait_connected(timeout=10.0)
            await self._client.accept(self.session_id, answer)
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
            self._media._end("edge stopped")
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
        if terminate and self.session_id not in self._terminated_calls:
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
    ) -> None:
        self._offer_sdp = offer_sdp
        self._ice_servers = ice_servers
        self._on_audio = on_audio
        self._input_batch_bytes = input_batch_bytes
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
                self._end(f"connection {state}")
            elif state == "disconnected" and self._disconnect_task is None:
                self._disconnect_task = asyncio.create_task(self._end_after_disconnect())

        @pc.on("icegatheringstatechange")
        def on_ice_gathering_state_change() -> None:
            if pc.iceGatheringState == "complete":
                assert self._ice_gathered is not None
                self._ice_gathered.set()

        await pc.setRemoteDescription(RTCSessionDescription(sdp=self._offer_sdp, type="offer"))
        self._outbound_track = _OutboundAudioTrack()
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
            self._end("inbound track ended")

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
        while len(self._outbound_buffer) >= self.FRAME_BYTES:
            pcm = bytes(self._outbound_buffer[: self.FRAME_BYTES])
            del self._outbound_buffer[: self.FRAME_BYTES]
            try:
                self._outbound_track.queue.put_nowait(pcm)
            except asyncio.QueueFull:
                self._log.warning("WhatsApp call audio queue is full; dropping an audio frame")
                break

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

    def _end(self, reason: str) -> None:
        if self.ended is not None and not self.ended.is_set():
            self._log.info(f"WhatsApp call ended: {reason}")
            self.ended.set()

    async def _end_after_disconnect(self) -> None:
        try:
            await asyncio.sleep(self.DISCONNECTED_GRACE_SECONDS)
            pc = self._pc
            if pc is not None and pc.connectionState == "disconnected":
                self._end("disconnected")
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

    def __init__(self) -> None:
        super().__init__()
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=_CallMedia.MAX_PENDING_OUTBOUND_FRAMES)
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
    "WhatsAppInboundAdapter",
    "WhatsAppOutboundAdapter",
    "WhatsAppCallingEdgeAdapter",
    "WhatsAppCallingLifecycleAdapter",
    "WhatsAppWebhookRESTRequestHandler",
]
