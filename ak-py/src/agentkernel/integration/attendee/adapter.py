"""Attendee realtime voice edge (EXPERIMENTAL): an agent joins a Google Meet call as a participant that hears and speaks.

Google Meet is supported today. Zoom and Teams can be added the same way. Built against Attendee v1.105.3.

Attendee is a self-hosted meeting-bot service (Elastic License 2.0). It joins the call like a person, a browser that opens the
meeting link, and streams the call's audio to Agent Kernel over a websocket it opens itself. AK adds only the participant:
``AttendeeLifecycleAdapter`` turns Attendee's signed webhooks and that media socket into an edge per meeting, and
``AttendeeEdgeAdapter`` feeds the meeting's audio to the realtime pool and sends the agent's voice back. What the agent does in the
meeting (answer only when called by name, take notes) is user code on the edge's hook methods.
"""

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
import threading
import time
import traceback
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from secrets import token_urlsafe
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, WebSocket

from ...core.config import AKConfig
from ...core.model import AgentReply, AgentRequestText, AgentRequestVoice, StreamChunk
from ...realtime.audio import EDGE_SAMPLE_RATE
from ...secret import SecretManager
from ..adapter.base import EdgeLifecycleAdapter, EdgeLifecycleEvent, StatefulEdgeAdapter
from ..adapter.registry import StatefulEdgeRegistry

_log = logging.getLogger("ak.integration.attendee")

NAME = "attendee"
WEBHOOK_PATH = "/attendee/webhook"
MEDIA_PATH = "/attendee/media/{session_id}"
# Cap on inbound requests staged for the sender task (~6 s of audio); only reached when the broker is slow or down.
MAX_PENDING_REQUESTS = 64


def _describe(error: BaseException) -> str:
    """An exception for a log line: its type, and Attendee's status code for a refusal; never its message, which may carry a provider's text."""
    if isinstance(error, httpx.HTTPStatusError):
        return f"{type(error).__name__} {error.response.status_code}"
    return type(error).__name__


class _AttendeeClient:
    """Calls Attendee's REST API: create a bot, read one, post to its meeting chat, make it leave.

    Private to this module, like ``_WhatsAppClient``: the role the LiveKit SDK plays for the LiveKit edge. Each call opens its
    own connection, so one instance is safe to use from any thread's event loop: the lifecycle adapter's webhooks run on the
    API server's loop, the edge's chat posts on the edge's loop, and ``join`` on the caller's.

    A non-2xx answer raises ``httpx.HTTPStatusError`` (Attendee's body is ``error.response.text``); a transport failure raises
    ``httpx.HTTPError``. Nothing is caught here.
    """

    REQUEST_TIMEOUT_SECONDS: float = 10.0

    def __init__(self, url: str, api_key: str):
        """
        :param url: Attendee's API base URL, such as ``http://attendee:8000``.
        :param api_key: Attendee's API key; sent as ``Authorization: Token <key>`` and never logged.
        """
        self._url = url.rstrip("/")
        self._api_key = api_key

    async def create_bot(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Create a bot: ``POST /api/v1/bots``. Returns Attendee's description of it."""
        return await self._post("/api/v1/bots", body)

    async def send_chat(self, bot_id: str, text: str, to_user_uuid: str | None = None) -> None:
        """Post ``text`` to the meeting chat, to everyone (``to_user_uuid`` None) or to one participant.

        :raises ValueError: If ``to_user_uuid`` is given but blank: a message meant for one person is never sent to everyone.
        """
        if to_user_uuid is not None and not to_user_uuid.strip():
            raise ValueError("to_user_uuid is blank: pass None to post to everyone, or the participant's uuid")
        body: dict[str, Any] = {"message": text, "to": "everyone"}
        if to_user_uuid is not None:
            body.update({"to": "specific_user", "to_user_uuid": to_user_uuid})
        await self._post(f"/api/v1/bots/{quote(bot_id, safe='')}/send_chat_message", body)

    async def leave(self, bot_id: str) -> None:
        """Make the bot leave its meeting: ``POST /api/v1/bots/{bot_id}/leave``."""
        await self._post(f"/api/v1/bots/{quote(bot_id, safe='')}/leave", {})

    async def get_bot(self, bot_id: str) -> dict[str, Any]:
        """Attendee's description of one bot (``metadata``, ``state`` and so on): ``GET /api/v1/bots/{bot_id}``."""
        return await self._request("GET", f"/api/v1/bots/{quote(bot_id, safe='')}")

    async def _post(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return await self._request("POST", path, dict(body))

    async def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        # A bot id is one path segment, quoted by the caller: one taken from a media socket's first message must not reach another path.
        async with httpx.AsyncClient(timeout=self.REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.request(method, f"{self._url}{path}", json=body, headers={"Authorization": f"Token {self._api_key}"})
        response.raise_for_status()
        try:
            answer = response.json()
        except ValueError:
            return {}
        return answer if isinstance(answer, dict) else {}


class _MediaTokenLogFilter(logging.Filter):
    """Masks the ``token`` and ``nonce`` of Attendee's media websocket URL in a log record.

    Installed by :meth:`AttendeeLifecycleAdapter.mask_media_token`. uvicorn logs a websocket's path with its query string when it
    accepts or refuses it, and the token is a credential for that socket.
    """

    MEDIA_PREFIX = MEDIA_PATH.split("{", 1)[0]
    SECRET_PARAMETERS = re.compile(r"\b(token|nonce)=[^&\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn's formatters unpack ``record.args``, so a tuple keeps its shape and only its strings are masked.
        if isinstance(record.args, tuple) and record.args:
            masked = tuple(self._mask(arg) if isinstance(arg, str) else arg for arg in record.args)
            if masked != record.args:
                record.args = masked
            if isinstance(record.msg, str):
                record.msg = self._mask(record.msg)
            return True
        message = record.getMessage()
        if self.MEDIA_PREFIX in message:
            masked_message = self._mask(message)
            if masked_message != message:
                record.msg, record.args = masked_message, ()
        return True

    def _mask(self, text: str) -> str:
        if self.MEDIA_PREFIX not in text:
            return text
        return self.SECRET_PARAMETERS.sub(r"\1=***", text)


class AttendeeEdgeAdapter(StatefulEdgeAdapter):
    """One live meeting: its audio and chat, both ways. Built by ``AttendeeLifecycleAdapter.create_edge`` (EXPERIMENTAL).

    The meeting's mixed audio is staged as voice input from the meeting principal (``realtime:attendee``, subject ``meeting``, scoped by
    the session id); every voice in the meeting, guests included, shares that one principal. The agent's voice goes back through the one
    bot, so a handoff speaks through the same participant. Each reply's text is also posted to the meeting chat, as the LiveKit edge
    posts it to the room chat; override :meth:`publish_transcript` to stop that.

    What the agent does in the meeting is user code on the hook methods: :meth:`on_input_transcript` (each finished sentence heard)
    with :meth:`prompt` (ask the agent to answer aloud) is how an agent answers only when called by name, and :meth:`send_chat` and
    :meth:`leave` command the bot. The meeting-event hooks are :meth:`on_participant_joined`, :meth:`on_participant_left`,
    :meth:`on_speech_started`, :meth:`on_speech_stopped` and :meth:`on_private_chat`. Override :meth:`opening_prompt` to change how
    the call opens.

    Threads: three threads touch an edge, and every hand-off between them is ``call_soon_threadsafe`` onto the owning loop. The edge's own
    loop (the ``_EdgeRunner`` thread) owns staging, batching, the current media link, the watchdog, the hooks and the stop event. The
    API server's loop owns the media socket and its outbox (:class:`_MediaLink`). The Response Handler thread, the only caller of
    :meth:`deliver_chunk`, owns the turn transcript and ``_interrupted``; it never awaits an HTTP call.
    """

    name = NAME
    # The user_id the meeting's audio and greeting run as: one principal for every voice in the meeting.
    MEETING_SPEAKER: str = "meeting"
    # Attendee tries its media socket 30 times, 10 s apart (bot_websocket_client.py), then gives it up; this outlasts that.
    MEDIA_RECONNECT_GRACE_SECONDS: float = 330.0
    # How long a stopping edge waits for staged frames to reach the queue before the end-of-session control.
    SESSION_END_TIMEOUT_SECONDS: float = 2.0
    # Outbound audio messages waiting for the socket writer.
    OUTBOX_MAX_MESSAGES: int = 256
    # How many texts this edge posted to the chat it remembers, to skip them if Attendee echoes them back.
    OWN_CHAT_MEMORY: int = 16
    # ``on_meeting_ended`` may run this long before the release goes on; below the host's own bound on ``stop()``
    # (``_EdgeRunner.GRACEFUL_STOP_TIMEOUT_SECONDS``, 10 s), which would otherwise cancel the edge.
    MEETING_ENDED_HOOK_TIMEOUT_SECONDS: float = 5.0
    # How many webhook delivery ids of meeting events (utterances, participants, speech) are remembered, to drop one Attendee
    # re-sends (same ``idempotency_key``), so a hook does not run twice for one event. Chat is deduplicated by its request id.
    EVENT_DEDUP_MEMORY: int = 256
    # Attendee v1.105.3 (``RealtimeAudioOutputManager.add_chunk``) cuts the audio it receives into pieces of this length, and throws away
    # a leftover shorter than a piece when the next audio arrives more than ``ATTENDEE_LEFTOVER_DISCARD_MS`` later. A model that sends
    # 250 ms deltas about 250 ms apart (OpenAI) would lose ~10% of its speech, which is heard as choppiness. So ``deliver_chunk`` sends
    # only whole pieces and carries the remainder into the next delta.
    ATTENDEE_PIECE_MS: int = 100
    ATTENDEE_LEFTOVER_DISCARD_MS: int = 150

    class _MediaLink:
        """One attached media socket: its loop (the API server's), a bounded outbox its writer drains, and close and clear.

        Like ``LiveKitEdgeAdapter._AgentParticipant``, a private helper of the edge, not a component of its own. ``send``, ``clear``
        and ``close`` are safe from any thread; everything else runs on the loop the link was built on.
        """

        def __init__(self, websocket: WebSocket, max_messages: int):
            self._websocket = websocket
            self._max_messages = max_messages
            self._loop = asyncio.get_running_loop()
            self._outbox: asyncio.Queue[str] = asyncio.Queue(maxsize=max_messages)
            self._closed = asyncio.Event()
            # Messages dropped since the outbox last had room: the first drop of a stall warns, the rest are counted.
            self._stalled = False
            self._dropped = 0

        def send(self, message: str) -> None:
            """Queue one message for the socket's writer; a full outbox drops it."""
            self._call_on_loop(self._put, message)

        def clear(self) -> None:
            """Drop what is still waiting for the socket; audio already written to it cannot be recalled."""
            self._call_on_loop(self._empty)

        def close(self) -> None:
            """Close the socket (code 1000) once the writer and reader have stopped."""
            self._call_on_loop(self._closed.set)

        def _call_on_loop(self, callback: Callable[..., None], *args: Any) -> None:
            try:
                self._loop.call_soon_threadsafe(callback, *args)
            except RuntimeError:
                pass  # the loop has closed: the socket is gone with it

        def _put(self, message: str) -> None:
            try:
                self._outbox.put_nowait(message)
            except asyncio.QueueFull:
                if self._stalled:
                    self._dropped += 1
                else:
                    self._stalled = True
                    self._dropped = 1
                    _log.warning(f"The Attendee media socket is not keeping up: its outbox of {self._max_messages} messages is full; dropping audio")

        def _empty(self) -> None:
            while not self._outbox.empty():
                self._outbox.get_nowait()

        def _note_drained(self) -> None:
            if self._stalled and self._outbox.qsize() < self._max_messages // 2:
                _log.warning(f"The Attendee media socket caught up after dropping {self._dropped} audio messages")
                self._stalled = False
                self._dropped = 0

        async def pump(self, on_message: Callable[[str], None]) -> None:
            """Serve the socket until it disconnects or the link is closed: read to ``on_message``, write the outbox."""
            reader = asyncio.ensure_future(self._read(on_message))
            writer = asyncio.ensure_future(self._write())
            closed = asyncio.ensure_future(self._closed.wait())
            try:
                await asyncio.wait({reader, writer, closed}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                tasks = (reader, writer, closed)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                try:
                    await self._websocket.close(code=1000)
                except Exception:
                    pass  # already closed by the other side

        async def _read(self, on_message: Callable[[str], None]) -> None:
            while True:
                message = await self._websocket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                text = message.get("text")
                if text:
                    on_message(text)

        async def _write(self) -> None:
            while True:
                message = await self._outbox.get()
                await self._websocket.send_text(message)
                self._note_drained()

    def __init__(
        self,
        session_id: str,
        client: _AttendeeClient,
        bot_id: str | None = None,
        media_nonce: str | None = None,
        agent_name: str | None = None,
        recovered: bool = False,
    ):
        """
        :param session_id: The meeting's session id; the one meeting, one session rule.
        :param client: The shared Attendee REST client.
        :param bot_id: The bot Attendee created for this join, from its webhooks.
        :param media_nonce: The nonce of this join, which the media socket's token is bound to.
        :param agent_name: The agent to answer in the meeting; defaults to ``attendee.agent``, then the runner's default.
        :param recovered: Whether the edge takes over a call already under way, started from a media socket after this process lost
            the call's edge (a restart, or the join's edge stopped while the bot stayed): the opening prompt is not sent again.
        """
        super().__init__()
        config = AKConfig.get()
        # None leaves agent selection to the runner's default agent.
        self.agent = agent_name or config.attendee.agent or None
        self.session_id = session_id
        self._client = client
        self._bot_id = bot_id
        self._media_nonce = media_nonce
        # Mic audio per input-queue message; 0 sends every chunk as it arrives.
        self._input_batch_ms = config.execution.realtime.input_batch_ms
        self._input_batch_bytes = int(EDGE_SAMPLE_RATE * 2 * (self._input_batch_ms / 1000))

        self._loop: asyncio.AbstractEventLoop | None = None
        # Created by start(), on the edge's own event loop.
        self._stop_event: asyncio.Event | None = None
        self._connected = False
        self._pending: "asyncio.Queue | None" = None
        self._sender_task: asyncio.Task | None = None
        # The one release ``start()`` and ``stop()`` both await, so only it decides whether the staged frames were sent.
        self._release_task: asyncio.Task | None = None
        self._background_tasks: set[asyncio.Task] = set()
        self._watchdog: asyncio.Task | None = None
        # The current media socket. Assigned only on the edge's loop; read by the Response Handler thread, which calls only its
        # thread-safe methods, so a link replaced meanwhile is at worst sent one message that its own close() then discards.
        self._link: "AttendeeEdgeAdapter._MediaLink | None" = None
        # A recovered edge joins a call already under way: it does not open it again.
        self._opened = recovered
        self._batch = bytearray()
        self._warned_rate = False
        self._own_chat: deque[str] = deque(maxlen=self.OWN_CHAT_MEMORY)
        self._seen_deliveries: deque[str] = deque(maxlen=self.EVENT_DEDUP_MEMORY)
        # Why the meeting is over for the bot, once the lifecycle adapter (a stop-state webhook), ``leave()`` or the watchdog said so;
        # None while it is not, and after a process shutdown. The task runs ``on_meeting_ended`` once.
        self._meeting_over_reason: str | None = None
        self._ended_task: asyncio.Task | None = None
        # The Response Handler thread's: the turn being spoken, and the audio of it not yet sent (less than one piece).
        self._transcript: list[str] = []
        self._audio_carry = bytearray()
        self._interrupted = False
        # Set once the end-of-session control is under way: no input is staged after it.
        self._end_sent = False
        # Set the moment ``stop()`` begins, before it awaits the hook and the drain, so ``ending`` is true for the whole teardown: the
        # host then holds a start for a later join of the meeting instead of dropping it, and a socket for that join is not attached here.
        self._stopping = False

    @property
    def media_nonce(self) -> str | None:
        """The nonce of the join this edge serves; a media socket must present a token bound to it."""
        return self._media_nonce

    @property
    def ready(self) -> bool:
        """Whether ``start()`` has begun: the edge's loop exists, so a media socket can be attached."""
        return self._loop is not None and self._connected

    @property
    def meeting_over(self) -> bool:
        """Whether the meeting is over for the bot: a stop-state webhook, ``leave()`` or the media watchdog said so."""
        return self._meeting_over_reason is not None

    # -- lifecycle -------------------------------------------------------------------------------

    async def start(self) -> None:
        """Run the meeting's edge until it ends: the bot left or the meeting ended, ``leave()`` was called, or the process shuts down."""
        if self._media_nonce is None:
            # No join is recorded for the session: its stop webhook came while the host was starting this edge. With no nonce no media
            # socket can attach, and a running edge would make the host drop the next join's start, so it ends at once.
            _log.info(f"Not starting the Attendee edge for session {self.session_id}: no join is recorded for it")
            return
        _log.info(f"Starting the Attendee edge for session {self.session_id}")

        self._stop_event = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._init_producer()
        self._pending = asyncio.Queue(maxsize=MAX_PENDING_REQUESTS)
        self._sender_task = asyncio.create_task(self._drain_requests())
        self._connected = True
        self._arm_watchdog()

        await self._stop_event.wait()
        await self._notify_meeting_ended()
        await self._release()

    @property
    def ending(self) -> bool:
        """Set once the edge has begun to stop: the bot left, the edge was told to stop, or ``leave()`` was called."""
        return self._stopping or (self._stop_event is not None and self._stop_event.is_set())

    async def stop(self) -> None:
        """Gracefully release resources and make ``start()`` return."""
        _log.info("AttendeeEdgeAdapter shutting down")
        self._stopping = True
        await self._notify_meeting_ended()
        await self._release()
        if self._stop_event is not None:
            self._stop_event.set()
        _log.info("AttendeeEdgeAdapter stopped successfully")

    def mark_meeting_over(self, reason: str) -> None:
        """Tell the edge the meeting is over for the bot, so ``stop()`` runs :meth:`on_meeting_ended`; safe from any thread, first reason wins.

        The lifecycle adapter calls it for a stop-state webhook before it returns the stop event, because ``stop()`` alone cannot tell
        an end from a process shutdown (the host calls it for both). Callbacks scheduled onto the edge's loop run in order, so the reason
        is set before the host's ``stop()`` runs.

        :param reason: Attendee's ``event_type`` (``leave_requested``, ``meeting_ended``, ``left_meeting``, ...).
        """
        self._call_on_loop(self._set_meeting_over, reason)

    def _set_meeting_over(self, reason: str) -> None:
        if self._meeting_over_reason is None:
            self._meeting_over_reason = reason

    async def _notify_meeting_ended(self) -> None:
        """Run :meth:`on_meeting_ended` once, bounded, before anything is released; nothing when no one said the meeting is over.

        ``stop()`` and ``start()`` both reach it; whichever comes first creates the one task, and both await it, so the release never
        starts while the hook runs.
        """
        if self._meeting_over_reason is None:
            return
        if self._ended_task is None:
            self._ended_task = asyncio.ensure_future(self._run_meeting_ended_hook(self._meeting_over_reason))
        await asyncio.shield(self._ended_task)

    async def _run_meeting_ended_hook(self, reason: str) -> None:
        # Waited for at most the bound: a hook that does more work as it is cancelled is cancelled and left to finish on its own,
        # since ``asyncio.wait_for`` would wait for that work too and hold the release back.
        hook = asyncio.ensure_future(self.on_meeting_ended(reason))
        done, _ = await asyncio.wait({hook}, timeout=self.MEETING_ENDED_HOOK_TIMEOUT_SECONDS)
        if not done:
            hook.add_done_callback(self._consume_hook_result)
            hook.cancel()
            _log.warning(f"on_meeting_ended took longer than {self.MEETING_ENDED_HOOK_TIMEOUT_SECONDS}s in session {self.session_id}; continuing")
            return
        self._consume_hook_result(hook)

    def _consume_hook_result(self, hook: "asyncio.Future[Any]") -> None:
        if hook.cancelled():
            return
        error = hook.exception()
        if error is not None:
            self._log_hook_failure("on_meeting_ended", error)

    def _log_hook_failure(self, name: str, error: BaseException) -> None:
        """Log a failed hook: its type, and its stack at DEBUG without the message, which may carry a secret."""
        _log.error(f"The Attendee hook {name} failed in session {self.session_id}: {type(error).__name__}")
        # File, line and function of each frame only: a frame's source line can hold a literal as well.
        frames = "\n".join(f"  {frame.filename}:{frame.lineno} in {frame.name}" for frame in traceback.extract_tb(error.__traceback__))
        _log.debug(f"{name} stack ({type(error).__name__}):\n{frames}")

    async def _release(self) -> None:
        """Send the end-of-session control, stop the background work, and close the media socket; once.

        ``start()`` (the stop event) and ``stop()`` (the host) can both get here, one while the other waits for the staged frames:
        whichever comes first creates the one release and both await it, so the sender is never stopped while the release waits on it.
        """
        if self._release_task is None:
            self._release_task = asyncio.ensure_future(self._release_once())
        await asyncio.shield(self._release_task)

    async def _release_once(self) -> None:
        self._flush_tail()
        await self._send_session_end()
        if self._sender_task:
            self._sender_task.cancel()
            self._sender_task = None
        for task in list(self._background_tasks):
            task.cancel()
        link, self._link = self._link, None
        if link is not None:
            link.close()

    async def _send(self, message: Any) -> None:
        """Hand one message to the queue on a worker thread, as the LiveKit edge does.

        ``asyncio.run`` waits for that thread when the edge's loop ends, so a send still in a slow broker keeps this edge's runner, and
        with it a new edge for the same session, until it finishes: an end-of-session control that lands late can then never close the
        connection a new join of the meeting is already using (the pool knows a connection only by its session id).
        """
        await asyncio.to_thread(self._producer.enqueue, self.name, message, self.source)

    async def _send_session_end(self) -> None:
        """Send the end-of-session control once, behind the frames already staged, so the pool closes the session now.

        Skipped when staged input is still unsent after the wait (the control would overtake it, and the pool would act on the end first)
        or the broker does not answer in time. Later input for the session id opens a new connection; the pool's idle eviction closes
        the old one.
        """
        if self._end_sent or self._producer is None or not self._connected:
            return
        self._end_sent = True
        if self._pending is not None and self._sender_task is not None:
            try:
                await asyncio.wait_for(self._pending.join(), timeout=self.SESSION_END_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                _log.warning(
                    f"Staged input for session {self.session_id} was not all sent within {self.SESSION_END_TIMEOUT_SECONDS}s; "
                    "not sending the end-of-session control, which would pass it"
                )
                return
        try:
            # On the send thread too, so it can never pass a frame still being sent.
            await asyncio.wait_for(self._send(self._enqueue_end()), timeout=self.SESSION_END_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            _log.warning(f"The end-of-session control for session {self.session_id} was not accepted within {self.SESSION_END_TIMEOUT_SECONDS}s")
        except Exception as e:
            _log.warning(f"Could not send the end-of-session control for session {self.session_id}: {_describe(e)}")

    # -- the media socket, called by AttendeeLifecycleAdapter on the API server's loop -------------

    def attach_media(self, link: "AttendeeEdgeAdapter._MediaLink") -> None:
        """Make ``link`` the meeting's audio path, replacing and closing the one before it."""
        if not self._call_on_loop(self._on_attach, link):
            link.close()

    def detach_media(self, link: "AttendeeEdgeAdapter._MediaLink") -> None:
        """``link``'s socket is gone: flush the audio batched from it and, when no other link is attached, start the countdown to leaving."""
        self._call_on_loop(self._on_detach, link)

    def on_media_message(self, text: str, link: "AttendeeEdgeAdapter._MediaLink | None" = None) -> None:
        """Hand one text message from Attendee's media socket to the edge's loop.

        :param link: The socket it came from; a message from a socket the edge refused or replaced is dropped. None accepts it.
        """
        self._call_on_loop(self._handle_media_message, text, link)

    def on_meeting_event(self, trigger: str, data: dict[str, Any], delivery_id: str) -> None:
        """Hand one webhook event (chat, participants, speech) to the edge's loop; returns at once.

        :param trigger: Attendee's webhook trigger.
        :param data: The webhook's ``data``.
        :param delivery_id: Attendee's ``idempotency_key`` for the delivery, a fallback request id for a chat message with no id.
        """
        if not self._call_on_loop(self._dispatch_meeting_event, trigger, data, delivery_id):
            _log.debug(f"Dropped an Attendee {trigger} event for session {self.session_id}: the edge has not started")

    def _call_on_loop(self, callback: Callable[..., None], *args: Any) -> bool:
        """Run ``callback`` on the edge's loop from any thread; False when the loop is not running or has closed."""
        loop = self._loop
        if loop is None:
            return False
        try:
            loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            return False
        return True

    def _on_attach(self, link: "AttendeeEdgeAdapter._MediaLink") -> None:
        if self._end_sent or self.ending:
            link.close()
            return
        previous, self._link = self._link, link
        if previous is not None and previous is not link:
            # One socket per call: Attendee reconnects only after its socket dropped, so a second live one is not Attendee's.
            previous.close()
        self._cancel_watchdog()
        if not self._opened:
            self._opened = True
            prompt = self.opening_prompt(self.MEETING_SPEAKER)
            if prompt:
                _log.info(f"Opening the meeting for session {self.session_id}")
                self._stage_request(AgentRequestText(prompt=prompt), self.MEETING_SPEAKER)

    def _on_detach(self, link: "AttendeeEdgeAdapter._MediaLink") -> None:
        self._flush_tail()
        if self._link is link:
            self._link = None
        if self._link is None and not self.ending:
            self._arm_watchdog()

    def _arm_watchdog(self) -> None:
        """(Re)start the countdown after which a bot with no media socket leaves the meeting."""
        self._cancel_watchdog()
        self._watchdog = self._in_background(self._watch_media())

    def _cancel_watchdog(self) -> None:
        watchdog, self._watchdog = self._watchdog, None
        if watchdog is not None:
            watchdog.cancel()

    async def _watch_media(self) -> None:
        """Leave once no media socket has been attached for ``MEDIA_RECONNECT_GRACE_SECONDS``.

        Attendee tries its socket 30 times, 10 s apart (its code; its docs say 2 s), then gives it up for good: a bot that can no
        longer hear or speak must not stay in the meeting.
        """
        await asyncio.sleep(self.MEDIA_RECONNECT_GRACE_SECONDS)
        if self._watchdog is asyncio.current_task():
            # The leave is committed: a socket attaching now must not cancel it halfway, which would end the edge with the bot still in.
            self._watchdog = None
        _log.info(f"No media socket for {self.MEDIA_RECONNECT_GRACE_SECONDS}s in session {self.session_id}; the bot leaves the meeting")
        try:
            await self._leave("media_lost")
        except RuntimeError as e:
            _log.warning(f"Could not make the bot leave session {self.session_id}: {_describe(e)}")
            self._set_meeting_over("media_lost")
            if self._stop_event is not None:
                self._stop_event.set()

    # -- inbound: meeting -> queue -----------------------------------------------------------------

    def _handle_media_message(self, text: str, link: "AttendeeEdgeAdapter._MediaLink | None" = None) -> None:
        """Stage one mixed-audio message, batched per ``execution.realtime.input_batch_ms``, as the meeting."""
        if link is not None and link is not self._link:
            # Read before the edge refused or replaced its socket: only the attached socket speaks for the meeting.
            return
        try:
            message = json.loads(text)
        except ValueError:
            _log.debug("Skipped a media message that is not JSON")
            return
        data = message.get("data") if isinstance(message, dict) and message.get("trigger") == "realtime_audio.mixed" else None
        if not isinstance(data, dict):
            return
        if data.get("sample_rate") != EDGE_SAMPLE_RATE:
            if not self._warned_rate:
                self._warned_rate = True
                _log.warning(
                    f"Dropping Attendee audio at {data.get('sample_rate')} Hz: the edge carries {EDGE_SAMPLE_RATE} Hz (set in the bot request)"
                )
            return
        try:
            raw_bytes = base64.b64decode(data.get("chunk") or "", validate=True)
        except (binascii.Error, ValueError, TypeError):
            _log.debug("Skipped a media message with undecodable audio")
            return
        if not raw_bytes:
            return
        if self._input_batch_bytes == 0:
            self._stage_request(self._enqueue_audio(raw_bytes), self.MEETING_SPEAKER)
            return
        self._batch.extend(raw_bytes)
        if len(self._batch) >= self._input_batch_bytes:
            self._stage_request(self._enqueue_audio(self._batch), self.MEETING_SPEAKER)
            self._batch.clear()

    def _flush_tail(self) -> None:
        if self._batch:
            self._stage_request(self._enqueue_audio(self._batch), self.MEETING_SPEAKER)
            self._batch.clear()

    def _dispatch_meeting_event(self, trigger: str, data: dict[str, Any], delivery_id: str) -> None:
        if trigger == "chat_messages.update":
            self._handle_chat(data, delivery_id)
            return
        if delivery_id and delivery_id in self._seen_deliveries:
            _log.debug(f"Dropped a re-sent {trigger} delivery in session {self.session_id}")
            return
        if delivery_id:
            self._seen_deliveries.append(delivery_id)
        if trigger == "transcript.update":
            self._run_hook(self.on_utterance, data)
            return
        hooks = {
            "join": self.on_participant_joined,
            "leave": self.on_participant_left,
            "speech_start": self.on_speech_started,
            "speech_stop": self.on_speech_stopped,
        }
        hook = hooks.get(data.get("event_type")) if trigger in ("participant_events.join_leave", "participant_events.speech_start_stop") else None
        if hook is not None:
            self._run_hook(hook, data)

    def _handle_chat(self, data: dict[str, Any], delivery_id: str) -> None:
        """Stage a chat message to everyone as typed text; hand a private one to :meth:`on_private_chat`, which the agent does not answer aloud."""
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            return
        if text in self._own_chat:
            # Attendee's payload does not say whether the bot sent it: an echo is skipped once, so a participant who later types
            # the same text is still heard.
            self._own_chat.remove(text)
            return
        # Attendee labels a message to the bot only `only_bot` and one to the room `everyone`; anything else is treated as private,
        # because the agent answers by voice and everyone hears the answer.
        if data.get("to") != "everyone":
            self._run_hook(self.on_private_chat, data)
            return
        sender = data.get("sender_uuid")
        _log.info(f"Text chat received from {sender or 'a participant'} in session {self.session_id}")
        # With neither id, a fixed request id would make the transport drop every such message after the first.
        message_id = data.get("id") or delivery_id
        self._stage_request(
            AgentRequestText(prompt=text),
            sender if isinstance(sender, str) and sender else None,
            request_id=f"attendee-chat-{message_id}" if message_id else None,
        )

    def _stage_request(
        self, request: AgentRequestText | AgentRequestVoice, participant_identity: str | None = None, request_id: str | None = None
    ) -> None:
        """Stage one request for the sender task; a full queue drops it with a warning.

        :param participant_identity: The meeting participant it came from (``meeting`` for the mixed audio), which becomes the
            ``realtime:attendee`` principal's subject with the session id as its scope; None stages it anonymous.
        :param request_id: Overrides the generated request id, so Attendee re-sending the same chat message deduplicates.
        """
        if self._producer is None or self._pending is None or self._end_sent:
            return

        inbound = self._enqueue(request, user_id=participant_identity, namespace=self.session_id)
        if request_id:
            inbound.request_id = request_id
        try:
            self._pending.put_nowait(inbound)
        except asyncio.QueueFull:
            _log.warning(f"Realtime input queue is full for session {self.session_id}; dropping a frame (broker slow or unreachable?)")

    async def _drain_requests(self) -> None:
        """Send staged requests to the input queue in order, on a worker thread so the edge's loop never blocks."""
        assert self._pending is not None
        while True:
            inbound = await self._pending.get()
            try:
                await self._send(inbound)
            except Exception as e:
                _log.error(f"Failed to enqueue request for session {self.session_id}: {_describe(e)}")
            finally:
                self._pending.task_done()

    def opening_prompt(self, participant_identity: str) -> str | None:
        """The prompt sent once, when the audio socket first connects; override it to open the call differently, or return ``None`` to send nothing.

        :param participant_identity: ``MEETING_SPEAKER``: a meeting has no single caller.
        """
        return "You just joined the meeting. Say a very short hello."

    # -- outbound: queue -> meeting ----------------------------------------------------------------

    @property
    def _piece_bytes(self) -> int:
        """One of Attendee's pieces of audio, in bytes (PCM16 mono at the edge's rate)."""
        return int(EDGE_SAMPLE_RATE * 2 * self.ATTENDEE_PIECE_MS / 1000)

    async def deliver_chunk(self, chunk: StreamChunk, reply_context: dict[str, str]) -> None:
        """Send one streamed chunk to the meeting: audio through the bot, the turn's text to the chat when the turn is done.

        Runs on the Response Handler's thread, so it never awaits an HTTP call: the chat post is scheduled onto the edge's loop.
        """
        if chunk.error:
            self._transcript.clear()
            self._interrupted = False
            self._audio_carry.clear()
            self._clear_playback()
            # The error can carry a provider's raw message: the realtime connection logs it where it happened, and neither this log nor
            # the chat (a meeting has guests from outside) repeats it.
            _log.warning(f"Realtime error in session {self.session_id}; the meeting chat gets the generic message")
            await self.deliver_error(self.ERROR_MESSAGE, reply_context)
            return

        event = chunk.event
        if event is not None:
            if event.type == "audio_delta":
                self._send_aligned_audio(event.content)
            elif event.type == "text_delta":
                self._transcript.append(event.content)
            elif event.type == "interrupt":
                _log.info("Barge-in detected: clearing buffered AI audio")
                self._interrupted = True
                self._audio_carry.clear()
                self._clear_playback()
            elif event.type == "agent_changed":
                # One bot, one voice: a handoff speaks through the same participant.
                _log.info(f"Agent speaking: {event.agent}")
            elif event.type == "input_transcript":
                self._call_on_loop(self._run_hook, self.on_input_transcript, event.content)

        if chunk.done:
            transcript = "".join(self._transcript).strip()
            self._transcript.clear()
            interrupted, self._interrupted = self._interrupted, False
            if interrupted:
                self._audio_carry.clear()
                self._clear_playback()
            else:
                self._flush_audio_carry()
            if not interrupted and transcript:
                _log.info(f"AI response: {transcript}")
                self._post_in_background(transcript)

    def _send_aligned_audio(self, content: str) -> None:
        """Send the whole pieces of ``carry + content`` to the bot and keep the remainder for the next delta (spec #1035 §5, Audio out)."""
        data = self._audio_carry + base64.b64decode(content)
        whole = len(data) - len(data) % self._piece_bytes
        self._audio_carry = bytearray(data[whole:])
        if whole:
            self._send_audio(bytes(data[:whole]))

    def _flush_audio_carry(self) -> None:
        """At the end of a turn, send the last remainder padded with silence to one whole piece, so Attendee never holds a leftover."""
        if not self._audio_carry:
            return
        padded = bytes(self._audio_carry) + b"\x00" * (self._piece_bytes - len(self._audio_carry))
        self._audio_carry.clear()
        self._send_audio(padded)

    def _send_audio(self, pcm: bytes) -> None:
        link = self._link
        if link is None:
            _log.debug(f"No media socket for session {self.session_id}; dropping audio")
            return
        encoded = base64.b64encode(pcm).decode()
        link.send(json.dumps({"trigger": "realtime_audio.bot_output", "data": {"chunk": encoded, "sample_rate": EDGE_SAMPLE_RATE}}))

    async def deliver(self, reply: AgentReply, reply_context: dict[str, str]) -> None:
        """Post a completed reply to the meeting chat."""
        text = getattr(reply, "response", "") or str(reply)
        if text:
            self._post_in_background(text)

    async def deliver_error(self, message: str, reply_context: dict[str, str]) -> None:
        """Post a failure to the meeting chat."""
        self._post_in_background(message)

    def _post_in_background(self, text: str) -> None:
        """Post ``text`` to the chat from the edge's loop; the caller is the Response Handler thread, which must not wait on HTTP."""
        self._call_on_loop(self._run_hook, self.publish_transcript, text)

    def _clear_playback(self) -> None:
        """Drop the audio still waiting for the socket; what Attendee has already received plays out, since it has no flush command."""
        link = self._link
        if link is not None:
            link.clear()

    # -- user-code surface -------------------------------------------------------------------------

    def _run_hook(self, hook: Callable[..., Awaitable[Any]], *args: Any) -> None:
        """Run an overridable hook on the edge's loop, in the background; cancelled on release."""
        self._in_background(self._safe_hook(hook, *args))

    async def _safe_hook(self, hook: Callable[..., Awaitable[Any]], *args: Any) -> None:
        """Await ``hook``; its exception is logged against the session and never ends the edge."""
        try:
            await hook(*args)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._log_hook_failure(getattr(hook, "__name__", "hook"), e)

    def _in_background(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
        """Run ``coro`` on the edge's loop; cancelled on release."""
        task = asyncio.ensure_future(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def publish_transcript(self, text: str) -> None:
        """Post a reply's text (or an error) to the meeting chat, to everyone. Override it to post nothing.

        A failure is logged and never raised: the post runs in the background.
        """
        try:
            await self.send_chat(text)
        except Exception as e:
            _log.warning(f"Could not post to the meeting chat of session {self.session_id}: {_describe(e)}")

    async def on_participant_joined(self, participant: dict[str, Any]) -> None:
        """A participant joined the meeting. ``participant`` is Attendee's participant event; does nothing by default."""

    async def on_participant_left(self, participant: dict[str, Any]) -> None:
        """A participant left the meeting. Does nothing by default."""

    async def on_speech_started(self, participant: dict[str, Any]) -> None:
        """A participant started speaking. Does nothing by default."""

    async def on_speech_stopped(self, participant: dict[str, Any]) -> None:
        """A participant stopped speaking. Does nothing by default."""

    async def on_private_chat(self, message: dict[str, Any]) -> None:
        """A participant wrote to the bot alone. The agent does not answer it (its voice reply would be public); does nothing by default.

        :param message: Attendee's chat message: ``text``, ``sender_uuid``, ``sender_name`` and so on.
        """

    async def on_utterance(self, utterance: dict[str, Any]) -> None:
        """One finished utterance with its speaker, from Attendee's ``transcript.update`` webhook; does nothing by default. Runs on the edge's loop.

        ``utterance`` is Attendee's payload as sent: ``speaker_name``, ``speaker_uuid``, ``speaker_user_uuid``, ``speaker_is_host``,
        ``timestamp_ms``, ``duration_ms`` and ``transcription`` (``{"transcript": text}``, or None). It is the platform's caption text for
        Google Meet and Teams (Attendee's default when no ``transcription_settings`` are passed to ``join``), saved only once final, so
        it arrives after the sentence is done. ``timestamp_ms`` is when Attendee first saw the caption, and delivery order is not
        guaranteed: sort by it. ``(speaker_uuid, timestamp_ms)`` identifies an utterance Attendee re-sends updated. For the words alone,
        faster and with no speaker, see :meth:`on_input_transcript`.
        """

    async def on_meeting_ended(self, reason: str) -> None:
        """The meeting is over for the bot; called once, on the edge's loop, before the edge releases anything. Does nothing by default.

        Called when a stop-state webhook arrives (``reason`` is Attendee's ``event_type``: ``leave_requested``, ``meeting_ended`` (a
        participant removing the bot is also this), ``left_meeting``, ``fatal_error``, ...), when :meth:`leave` is called
        (``leave_requested``) and when the media watchdog makes the bot leave (``media_lost``). **Not** called when the process shuts
        down, because the meeting may still be going. It is bounded by ``MEETING_ENDED_HOOK_TIMEOUT_SECONDS`` and an exception is
        logged: decide and hand off here, and run long work (an LLM call, an email) in a thread the hook starts. At the bound the hook
        is cancelled and the release goes on; a hook that keeps working after the cancel (catching ``CancelledError``) still holds the
        edge's thread until it returns, and with it a new edge for the same session.
        """

    async def on_input_transcript(self, text: str) -> None:
        """One finished sentence heard in the meeting; does nothing by default. Runs on the edge's loop.

        It comes from the model's own input transcription, so it is sent only when the run options turn that on (OpenAI
        ``input_audio_transcription``). It may arrive after the reply to the same sentence has started; with automatic replies off,
        as a use case that gates speech sets, there is no such reply. React to words here and call :meth:`prompt`.
        """

    def prompt(self, text: str) -> None:
        """Ask the agent to speak: send ``text`` to it as typed input from the meeting; it answers aloud with everything it has heard.

        Safe from any thread. It runs under the meeting principal, through the input pre-hooks like any typed text. Dropped with a
        warning before the edge started or while it is ending; empty text is ignored. It does not wait for the reply, which arrives
        as audio like any other turn.
        """
        if not text or not text.strip():
            return
        if self.ending or not self._call_on_loop(self._stage_request, AgentRequestText(prompt=text), self.MEETING_SPEAKER):
            _log.warning(f"Dropped a prompt for session {self.session_id}: the edge is not running")

    async def send_chat(self, text: str, to_user_uuid: str | None = None) -> None:
        """Post ``text`` to the meeting chat, to everyone or (with ``to_user_uuid``) to one participant. Awaitable from any thread's loop.

        :raises RuntimeError: Before the bot's joined webhook arrived, so there is no bot id.
        :raises httpx.HTTPError: If Attendee refuses or is unreachable.
        """
        bot_id = self._require_bot_id()
        # Remembered before the post, so a webhook echoing it back can never overtake it.
        if not self._call_on_loop(self._own_chat.append, text):
            self._own_chat.append(text)
        try:
            await self._client.send_chat(bot_id, text, to_user_uuid)
        except (httpx.HTTPStatusError, ValueError):
            # Attendee refused it, or it was never sent (a blank recipient), so no echo comes: a participant who types the same text must still be heard. A transport
            # failure keeps the marker, since the post may have gone through.
            if not self._call_on_loop(self._forget_own_chat, text):
                self._forget_own_chat(text)
            raise

    def _forget_own_chat(self, text: str) -> None:
        if text in self._own_chat:
            self._own_chat.remove(text)

    async def leave(self) -> None:
        """Make the bot leave the meeting, then end the edge; awaitable from any thread's loop.

        The edge ends even when Attendee is unreachable (the failure is logged).

        :raises RuntimeError: Before the bot's joined webhook arrived, so there is no bot id.
        """
        await self._leave("leave_requested")

    async def _leave(self, reason: str) -> None:
        """``leave()``'s body: the reason is set on the edge's loop before the stop event, so ``on_meeting_ended`` gets it."""
        bot_id = self._require_bot_id()
        try:
            await self._client.leave(bot_id)
        except Exception as e:
            _log.warning(f"Could not make the Attendee bot leave session {self.session_id}: {_describe(e)}")
        finally:
            self._call_on_loop(self._set_meeting_over, reason)
            if self._stop_event is not None:
                self._call_on_loop(self._stop_event.set)

    def _require_bot_id(self) -> str:
        if not self._bot_id:
            raise RuntimeError(f"No Attendee bot id for session {self.session_id}: its joined webhook has not arrived")
        return self._bot_id


class AttendeeLifecycleAdapter(EdgeLifecycleAdapter):
    """Attendee's webhooks and media socket as edge lifecycle, so every meeting gets its own edge and session (EXPERIMENTAL).

    The session id rides in the bot's ``metadata``, which every webhook carries back and the signature covers, so it is never
    looked up from the bot id. A webhook without that metadata is ignored even when signed: Attendee has one webhook secret per
    project, so a project-level webhook must not let every bot of the project start an edge. ``join`` creates the bot. Override
    :meth:`should_start` to choose meetings, or :meth:`create_edge` to build your own edge (call :meth:`edge_args`).
    Hosted by ``EdgeLifecycleRESTRequestHandler``; the media websocket is added through :meth:`extend_router`.

    Attendee connects **in** to AK's websocket, so every meeting's audio passes through the API server's event loop: keep it free
    of blocking work.
    """

    name = NAME
    webhook_path = WEBHOOK_PATH

    # The bot is in the meeting: start the edge. ``joined_recording_permission_denied`` is still a joined bot.
    START_STATES: ClassVar[frozenset[str]] = frozenset(
        {"joined_not_recording", "joined_recording", "joined_recording_paused", "joined_recording_permission_denied"}
    )
    # The bot is leaving or gone (meeting ended, removed, or failed to join): stop the edge.
    STOP_STATES: ClassVar[frozenset[str]] = frozenset({"leaving", "post_processing", "ended", "fatal_error"})
    # A bot in one of these is out of the meeting for good: a media socket naming it starts no edge.
    ENDED_BOT_STATES: ClassVar[frozenset[str]] = STOP_STATES | {"data_deleted"}
    WEBHOOK_TRIGGERS: ClassVar[tuple[str, ...]] = (
        "bot.state_change",
        "chat_messages.update",
        "transcript.update",
        "participant_events.join_leave",
        "participant_events.speech_start_stop",
    )
    # Bot fields AK sets itself, with why; ``join`` refuses them in ``**options``.
    RESERVED_JOIN_OPTIONS: ClassVar[Mapping[str, str]] = {
        "meeting_url": "it is the meeting_url argument",
        "bot_name": "it is the bot_name argument",
        "metadata": "it carries the session id and the media nonce the edge is found by",
        "deduplication_key": "it is the session id, so a second bot is never sent to a meeting one is still in",
        "webhooks": "they point at this adapter's webhook route",
        "websocket_settings": "it points at this adapter's media websocket",
    }
    METADATA_SESSION_KEY: str = "ak_session_id"
    METADATA_NONCE_KEY: str = "ak_media_nonce"
    # How long a media socket waits for its edge to start, and for its first message; below the 10 s open timeout of Attendee's websocket client.
    EARLY_SOCKET_WAIT_SECONDS: float = 8.0

    def __init__(
        self,
        url: str | None = None,
        public_url: str | None = None,
        api_key: str | None = None,
        webhook_secret: str | None = None,
        client: _AttendeeClient | None = None,
    ):
        """
        :param url: Attendee's API base URL; defaults to ``attendee.url``.
        :param public_url: AK's public ``https://`` base URL that Attendee calls back; defaults to ``attendee.public_url``.
        :param api_key: Attendee's API key; defaults to ``attendee.api_key``, then the secret provider.
        :param webhook_secret: Attendee's webhook secret (base64); defaults to ``attendee.webhook_secret``, then the secret provider.
        :param client: The REST client both adapters share; defaults to one built from ``url`` and ``api_key``.
        :raises ValueError: If a setting is missing, ``public_url`` is not ``https://``, or the secret is not base64.
        """
        config = AKConfig.get().attendee
        self._url = url or config.url
        self._public_url = (public_url or config.public_url).rstrip("/")
        # An empty field falls back to the secret provider, keyed by the field's own AK_* name.
        self._api_key = api_key or config.api_key or self._provider_credential("AK_ATTENDEE__API_KEY")
        secret = webhook_secret or config.webhook_secret or self._provider_credential("AK_ATTENDEE__WEBHOOK_SECRET")
        self._check_settings(secret)
        self._webhook_key = self._decode_secret(secret)
        # A separate key, so the media token never uses the key Attendee signs webhooks with.
        self._media_key = hmac.new(self._webhook_key, b"ak-attendee-media-token", hashlib.sha256).digest()
        self._client = client or _AttendeeClient(self._url, self._api_key)
        # session id -> (bot id, media nonce) of each live join; written on the API server's loop, read by create_edge.
        self._live: dict[str, tuple[str | None, str | None]] = {}
        self._live_lock = threading.Lock()
        # Nonces of joins whose end this process saw: a socket reconnecting late must not start an edge for a meeting that is over.
        self._ended: deque[str] = deque(maxlen=64)
        # Nonces of joins whose edge was started from a media socket (:meth:`_recover_edge`): their call is already under way.
        self._recovered: deque[str] = deque(maxlen=64)
        # Nonces of the joins this process sent (``join``), and of those it built an edge for (``edge_args``): a socket for a join
        # sent here with no edge built yet came before its joined webhook, so its call is new, not one under way.
        self._issued: deque[str] = deque(maxlen=64)
        self._built: deque[str] = deque(maxlen=64)
        # The host's start function, bound by ``bind_host``; None until the adapter is hosted.
        self._start_edge: Callable[[str], None] | None = None

    @staticmethod
    def _provider_credential(key: str) -> str:
        """``key`` from the secret provider, or "" when it has none.

        :raises SecretError: If the provider failed.
        """
        return SecretManager.current().get(key, default="")

    def _check_settings(self, webhook_secret: str) -> None:
        """Name every place a missing setting can be set; refuse a ``public_url`` Attendee would refuse."""
        secrets = SecretManager.current()
        missing = []
        if not self._url:
            missing.append("set attendee.url or the AK_ATTENDEE__URL environment variable")
        if not self._public_url:
            missing.append("set attendee.public_url or the AK_ATTENDEE__PUBLIC_URL environment variable")
        if not self._api_key:
            missing.append(f"set {secrets.describe('AK_ATTENDEE__API_KEY', 'attendee.api_key')}")
        if not webhook_secret:
            missing.append(f"set {secrets.describe('AK_ATTENDEE__WEBHOOK_SECRET', 'attendee.webhook_secret')}")
        if missing:
            raise ValueError(
                f"AttendeeLifecycleAdapter needs the Attendee URL, AK's public URL, the API key and the webhook secret: {'; '.join(missing)}"
            )
        if not self._public_url.startswith("https://"):
            raise ValueError("attendee.public_url must start with https://: Attendee accepts only an https:// webhook and a wss:// media URL")

    @staticmethod
    def _decode_secret(secret: str) -> bytes:
        try:
            decoded = base64.b64decode(secret.strip(), validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("The Attendee webhook secret must be base64, as Attendee's Settings > Webhooks shows it") from None
        if not decoded:
            raise ValueError("The Attendee webhook secret must not be empty")
        return decoded

    # -- webhooks --------------------------------------------------------------------------------

    async def parse(self, raw: Any) -> EdgeLifecycleEvent | None:
        """Verify one Attendee webhook and map it: a joined bot starts the edge, a bot that left stops it, in-call events go to it.

        :raises HTTPException: 400 when the body is not a JSON object, 401 when the signature does not verify.
        """
        try:
            body = await raw.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="The webhook body is not valid JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="The webhook body is not a JSON object")
        self._verify(body, raw.headers.get("X-Webhook-Signature", ""))

        metadata = body.get("bot_metadata")
        session_id = metadata.get(self.METADATA_SESSION_KEY) if isinstance(metadata, dict) else None
        if not isinstance(session_id, str) or not session_id:
            _log.debug("Ignored an Attendee webhook for a bot this adapter did not create")
            return None
        trigger = body.get("trigger")
        data = body.get("data") if isinstance(body.get("data"), dict) else {}

        if trigger == "bot.state_change":
            return self._state_change(session_id, str(body.get("bot_id") or "") or None, metadata, data)
        if trigger in self.WEBHOOK_TRIGGERS:
            edge = StatefulEdgeRegistry.get(session_id)
            if isinstance(edge, AttendeeEdgeAdapter) and self._from_other_join(edge, metadata):
                _log.debug(f"Dropped an Attendee {trigger} event for session {session_id}: it is from another join of the meeting")
            elif isinstance(edge, AttendeeEdgeAdapter):
                edge.on_meeting_event(trigger, data, str(body.get("idempotency_key") or ""))
            else:
                _log.debug(f"Dropped an Attendee {trigger} event: no live edge for session {session_id}")
            return None
        _log.debug(f"Ignored an Attendee webhook with trigger {trigger}")
        return None

    def _verify(self, body: dict[str, Any], signature: str) -> None:
        """Attendee signs the canonical JSON of the body (sorted keys, compact), not the raw bytes (``sign_payload``)."""
        canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        expected = base64.b64encode(hmac.new(self._webhook_key, canonical.encode("utf-8"), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, signature.encode("utf-8")):
            _log.warning("Rejected an Attendee webhook: the signature does not verify")
            raise HTTPException(status_code=401, detail="Invalid Attendee webhook signature")

    def _state_change(self, session_id: str, bot_id: str | None, metadata: dict[str, Any], data: dict[str, Any]) -> EdgeLifecycleEvent | None:
        new_state = data.get("new_state")
        if new_state in self.START_STATES:
            nonce = metadata.get(self.METADATA_NONCE_KEY)
            if not isinstance(nonce, str) or not nonce:
                _log.warning(
                    f"Ignored the joined webhook of session {session_id}: its metadata has no media nonce, so no media socket could be accepted"
                )
                return None
            with self._live_lock:
                if nonce in self._ended:
                    # A delivery late or re-sent after the join's stop: the bot has left, so no edge starts for it.
                    _log.info(f"Ignored the joined webhook of session {session_id}: that join has ended")
                    return None
                self._live[session_id] = (bot_id, nonce)
            return EdgeLifecycleEvent(session_id, start=True)
        if new_state in self.STOP_STATES:
            ended_nonce = self._nonce_of(metadata)
            with self._live_lock:
                if ended_nonce:
                    self._ended.append(ended_nonce)
                live = self._live.get(session_id)
                # A later join of the same meeting is recorded: this stop is the earlier bot's, and must not drop the later one.
                later_join = ended_nonce is not None and live is not None and live[1] is not None and live[1] != ended_nonce
                # This stop ends the join recorded as live: one the host may hold a start for, behind an edge still ending.
                ends_live_join = ended_nonce is not None and live is not None and live[1] == ended_nonce
                if not later_join:
                    self._live.pop(session_id, None)
            edge = StatefulEdgeRegistry.get(session_id)
            if isinstance(edge, AttendeeEdgeAdapter):
                if self._from_other_join(edge, metadata):
                    if ends_live_join and edge.ending:
                        # Its start waits for the earlier join's edge to end; it ended first, so the stop event drops that start
                        # (the earlier edge is already stopping).
                        _log.info(f"A later join of session {session_id} ended before its edge started; dropping its start")
                        return EdgeLifecycleEvent(session_id, start=False)
                    _log.info(f"Ignored a stop webhook of session {session_id}: it is from another join of the meeting")
                    return None
                # Tell the edge the meeting is over before the stop event goes to the host: stop() cannot tell an end from a shutdown.
                edge.mark_meeting_over(str(data.get("event_type") or new_state))
                if edge.ending:
                    # Already stopping (an earlier stop state): another stop event would also drop a start the host holds for a
                    # later join of the meeting.
                    return None
                return EdgeLifecycleEvent(session_id, start=False)
            return None if later_join else EdgeLifecycleEvent(session_id, start=False)
        return None

    @classmethod
    def _nonce_of(cls, metadata: dict[str, Any]) -> str | None:
        nonce = metadata.get(cls.METADATA_NONCE_KEY)
        return nonce if isinstance(nonce, str) and nonce else None

    @classmethod
    def _from_other_join(cls, edge: AttendeeEdgeAdapter, metadata: dict[str, Any]) -> bool:
        """Whether a webhook is from another join of the meeting than the one ``edge`` serves; unknown nonces count as the same join."""
        nonce = cls._nonce_of(metadata)
        return nonce is not None and edge.media_nonce is not None and nonce != edge.media_nonce

    # -- edges -----------------------------------------------------------------------------------

    def create_edge(self, session_id: str) -> AttendeeEdgeAdapter:
        """An edge for the meeting, with the shared client and the bot id and nonce its joined webhook recorded."""
        return AttendeeEdgeAdapter(session_id, **self.edge_args(session_id))

    def edge_args(self, session_id: str) -> dict[str, Any]:
        """The ``client``, ``bot_id``, ``media_nonce`` and ``recovered`` keywords an edge for this meeting is built with.

        For a ``create_edge`` override: ``MyEdge(session_id, **self.edge_args(session_id))``.
        """
        with self._live_lock:
            bot_id, nonce = self._live.get(session_id, (None, None))
            recovered = nonce is not None and nonce in self._recovered
            if nonce is not None and nonce not in self._built:
                self._built.append(nonce)
        return {"client": self._client, "bot_id": bot_id, "media_nonce": nonce, "recovered": recovered}

    @staticmethod
    def mask_media_token(logger: logging.Logger | str = "uvicorn.error") -> None:
        """Keep the media socket's token and nonce out of ``logger``'s records; call it once before the server starts.

        Attendee connects to ``/attendee/media/<session>?nonce=...&token=...``, and uvicorn logs a websocket's path with its query
        string. The token is bound to one join, but it is still a credential for that socket. Explicit, not done by the adapter:
        the logger belongs to the application. Attendee's own worker log prints the full URL too, and nothing here can filter it.

        :param logger: The logger, or its name; uvicorn's is ``uvicorn.error``. Calling it again for the same logger does nothing.
        """
        target = logging.getLogger(logger) if isinstance(logger, str) else logger
        if not any(isinstance(existing, _MediaTokenLogFilter) for existing in target.filters):
            target.addFilter(_MediaTokenLogFilter())

    # -- joining ---------------------------------------------------------------------------------

    def media_token(self, session_id: str, nonce: str) -> str:
        """The token the media websocket URL carries: bound to this session and this join, derived from the webhook secret."""
        return hmac.new(self._media_key, f"{session_id}:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()

    @staticmethod
    def session_id_for(meeting_url: str) -> str:
        """The session id of a meeting, so one meeting is one session: a Meet code, or a hash of the link without query or fragment."""
        parts = urlsplit(meeting_url.strip())
        host = parts.netloc.lower()
        first = parts.path.strip("/").split("/", 1)[0].lower()
        if host == "meet.google.com" and len(first) == 12 and first[3] == "-" and first[8] == "-" and first.replace("-", "").isalpha():
            return first
        stable = f"{parts.scheme.lower()}://{host}{parts.path}"
        return "attendee-" + hashlib.sha256(stable.encode("utf-8")).hexdigest()[:16]

    async def join(self, meeting_url: str, bot_name: str, session_id: str | None = None, **options: Any) -> str:
        """Send a bot into a meeting; its joined webhook then starts the edge.

        ``options`` are Attendee's own bot fields, passed through as-is (``google_meet_settings``, ``teams_settings``,
        ``automatic_leave_settings``, ``join_at`` and so on), never renamed or defaulted.

        :param meeting_url: The Google Meet, Zoom or Teams link.
        :param bot_name: The name the bot shows in the meeting.
        :param session_id: The session to continue; defaults to one derived from the link, so every occurrence of a recurring
            meeting continues one session. Pass your own (the code plus the date, say) for a fresh session per occurrence.
        :return: The session id.
        :raises ValueError: If ``options`` names a field AK sets itself, or ``session_id`` contains ``/`` (the media route takes one
            path segment); nothing is sent.
        :raises httpx.HTTPStatusError: If Attendee refuses the bot (a bad link, a bot already in the meeting, a bad key).
        """
        reserved = [key for key in options if key in self.RESERVED_JOIN_OPTIONS]
        if reserved:
            reasons = "; ".join(f"{key} ({self.RESERVED_JOIN_OPTIONS[key]})" for key in reserved)
            raise ValueError(f"join() cannot take {', '.join(reserved)}: AK sets them itself: {reasons}")
        session = session_id or self.session_id_for(meeting_url)
        if "/" in session:
            raise ValueError(f"session_id {session!r} cannot contain '/': it is one path segment of the media websocket URL")
        nonce = token_urlsafe(16)
        with self._live_lock:
            self._issued.append(nonce)  # before the bot exists: its media socket may come before its joined webhook
        media_url = f"wss://{self._public_url[len('https://'):]}{MEDIA_PATH.format(session_id=quote(session, safe=''))}"
        body = {
            "meeting_url": meeting_url,
            "bot_name": bot_name,
            "metadata": {self.METADATA_SESSION_KEY: session, self.METADATA_NONCE_KEY: nonce},
            "deduplication_key": session,
            "webhooks": [{"url": f"{self._public_url}{WEBHOOK_PATH}", "triggers": list(self.WEBHOOK_TRIGGERS)}],
            "websocket_settings": {
                "audio": {"url": f"{media_url}?nonce={nonce}&token={self.media_token(session, nonce)}", "sample_rate": EDGE_SAMPLE_RATE}
            },
            **options,
        }
        await self._client.create_bot(body)
        _log.info(f"Sent an Attendee bot to the meeting of session {session}")
        return session

    # -- the media websocket -----------------------------------------------------------------------

    def extend_router(self, router: APIRouter) -> None:
        """Mount the media websocket Attendee connects to; it authenticates itself with the token in its URL."""
        router.add_api_websocket_route(MEDIA_PATH, self._serve_media)

    async def _serve_media(self, websocket: WebSocket, session_id: str, nonce: str = "", token: str = "") -> None:
        """Serve one Attendee media socket, on the API server's loop; the edge's loop does the work, called across threads.

        The token is checked before anything is accepted and never logged. A socket with a valid token and no running edge starts
        the edge itself (:meth:`_recover_edge`): that is how a call survives a restart of this process, which loses its edges while the
        bot stays in the meeting and keeps reconnecting, and how a call starts when Attendee opens the socket before it sends the joined
        webhook.
        """
        if not nonce or not token or not hmac.compare_digest(token.encode("utf-8"), self.media_token(session_id, nonce).encode("utf-8")):
            _log.warning(f"Refused an Attendee media socket for session {session_id!r}: bad token")
            await self._refuse(websocket)
            return
        edge = self._running_edge(session_id)
        first: str | None = None
        if edge is None:
            await websocket.accept()
            edge, first = await self._recover_edge(websocket, session_id, nonce)
            if edge is None:
                await self._refuse(websocket)
                return
        # A token from an earlier join of the same recurring meeting must not attach to this join's edge.
        if edge.media_nonce is None or not hmac.compare_digest(nonce.encode("utf-8"), edge.media_nonce.encode("utf-8")):
            _log.warning(f"Refused an Attendee media socket for session {session_id}: its token is from another join")
            await self._refuse(websocket)
            return
        if first is None:
            await websocket.accept()
        link = edge._MediaLink(websocket, edge.OUTBOX_MAX_MESSAGES)
        edge.attach_media(link)
        if first is not None:
            edge.on_media_message(first, link)
        _log.info(f"Attendee media socket attached for session {session_id}")
        try:
            await link.pump(lambda text: edge.on_media_message(text, link))
        finally:
            edge.detach_media(link)
            if edge.meeting_over:
                # The edge closed the socket as the bot leaves: Attendee reconnects at once, before its stop webhook, and that socket
                # must not start an edge for a meeting that is over.
                with self._live_lock:
                    self._ended.append(nonce)
            _log.info(f"Attendee media socket detached for session {session_id}")

    @staticmethod
    async def _refuse(websocket: WebSocket) -> None:
        """Close a refused socket with 1008; one that already disconnected is left alone."""
        try:
            await websocket.close(code=1008)
        except Exception:
            pass  # the socket disconnected first: there is nothing to close

    @staticmethod
    def _running_edge(session_id: str) -> AttendeeEdgeAdapter | None:
        edge = StatefulEdgeRegistry.get(session_id)
        return edge if isinstance(edge, AttendeeEdgeAdapter) and edge.ready and not edge.ending else None

    async def _recover_edge(self, websocket: WebSocket, session_id: str, nonce: str) -> tuple[AttendeeEdgeAdapter | None, str | None]:
        """Start the edge for a socket that arrived with none running, from the bot id in its first audio message.

        The socket's token proves this process issued the join, but not that the join is still live, and the socket names its bot
        itself: so Attendee is asked whether that bot is this join's and still in the meeting (:meth:`_bot_serves_join`), and a join
        whose end this process saw (``_ended``) is not revived. A join this process sent and built no edge for is a new call: the socket came before the joined
        webhook, and the edge opens the call. Any other is a call under way (a restart, or the join's edge stopped while the bot stayed),
        which the edge takes over without opening it again. The first message is returned so the edge still hears it.
        """
        if self._start_edge is None:
            _log.info(f"Refused an Attendee media socket for session {session_id}: no live edge and no host to start one")
            return None, None
        if not self.should_start(session_id):
            # Asked before anything is recorded: the host would decline the start and leave this join marked recovered.
            _log.info(f"Refused an Attendee media socket for session {session_id}: should_start declined it")
            return None, None
        try:
            message = await asyncio.wait_for(websocket.receive(), timeout=self.EARLY_SOCKET_WAIT_SECONDS)
        except asyncio.TimeoutError:
            _log.info(f"Refused an Attendee media socket for session {session_id}: it sent nothing")
            return None, None
        text = message.get("text") if message.get("type") != "websocket.disconnect" else None
        bot_id = self._bot_id_of(text)
        if not bot_id:
            _log.info(f"Refused an Attendee media socket for session {session_id}: its first message names no bot")
            return None, None
        with self._live_lock:
            before = self._live.get(session_id)
        if not await self._bot_serves_join(bot_id, session_id, nonce):
            return None, None
        # Asked again here, where nothing awaits between it and the host's own check, so the two cannot disagree.
        if not self.should_start(session_id):
            _log.info(f"Refused an Attendee media socket for session {session_id}: should_start declined it")
            return None, None
        with self._live_lock:
            if nonce in self._ended:
                _log.info(f"Refused an Attendee media socket for session {session_id}: that join has ended")
                return None, None
            current = self._live.get(session_id)
            if current != before and current is not None and current[1] != nonce:
                # Another join of the meeting was recorded while Attendee was asked: it is newer than what this socket proved.
                _log.info(f"Refused an Attendee media socket for session {session_id}: another join started meanwhile")
                return None, None
            # The socket just proved this join; a record of an earlier join whose stop was never seen must not win over it.
            self._live[session_id] = (bot_id, nonce)
            early = nonce in self._issued and nonce not in self._built
            if not early:
                self._recovered.append(nonce)
        if early:
            _log.info(f"Starting the edge of session {session_id} from its media socket, which came before the joined webhook")
        else:
            _log.info(f"Starting the edge of session {session_id} from its media socket: no live edge (the process restarted?)")
        self._start_edge(session_id)
        return await self._await_edge(session_id), text

    async def _bot_serves_join(self, bot_id: str, session_id: str, nonce: str) -> bool:
        """Whether Attendee's bot ``bot_id`` is this join's and has not ended, asked before a socket may start an edge.

        The socket names its bot itself, and its token outlives the process's memory of ended joins: without this, a leaked token
        could start an edge on another meeting's bot, posting to that meeting's chat and making that bot leave.
        """
        try:
            bot = await self._client.get_bot(bot_id)
        except httpx.HTTPError as e:
            _log.warning(f"Refused an Attendee media socket for session {session_id}: could not read its bot ({type(e).__name__})")
            return False
        metadata = bot.get("metadata")
        if not (
            isinstance(metadata, dict) and metadata.get(self.METADATA_SESSION_KEY) == session_id and metadata.get(self.METADATA_NONCE_KEY) == nonce
        ):
            _log.warning(f"Refused an Attendee media socket for session {session_id}: the bot it names is not this join's")
            return False
        if bot.get("state") in self.ENDED_BOT_STATES:
            with self._live_lock:
                self._ended.append(nonce)
            _log.info(f"Refused an Attendee media socket for session {session_id}: its bot has left the meeting")
            return False
        return True

    @staticmethod
    def _bot_id_of(text: str | None) -> str | None:
        try:
            bot_id = json.loads(text or "").get("bot_id")
        except (ValueError, AttributeError):
            return None
        return bot_id if isinstance(bot_id, str) and bot_id else None

    def bind_host(self, start_edge: Callable[[str], None]) -> None:
        """Keep the host's start function, which :meth:`_recover_edge` calls."""
        self._start_edge = start_edge

    async def _await_edge(self, session_id: str) -> AttendeeEdgeAdapter | None:
        """The running edge of the session, waiting up to ``EARLY_SOCKET_WAIT_SECONDS`` for it to start."""
        deadline = time.monotonic() + self.EARLY_SOCKET_WAIT_SECONDS
        while True:
            edge = self._running_edge(session_id)
            if edge is not None or time.monotonic() >= deadline:
                return edge
            await asyncio.sleep(0.1)
