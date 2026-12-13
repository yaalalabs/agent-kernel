# #1035: Realtime agent that joins Google Meet (and Zoom, Teams) through Attendee — Implementation Spec

Adds the `attendee` realtime voice edge described in `design.md`: `AttendeeLifecycleAdapter` and
`AttendeeEdgeAdapter` in `integration/attendee/`, hosted by the existing `EdgeLifecycleRESTRequestHandler`, with a
small `_AttendeeClient` for Attendee's REST API (the role LiveKit's own SDK plays for the LiveKit edge), plus one
opt-in hook on `EdgeLifecycleAdapter` so an adapter can mount the media websocket Attendee connects to. `design.md`
is the requirements source. External facts come from Attendee's source and docs (`attendee-labs/attendee`, read
2026-12-02): `docs/webhooks.md`, `docs/realtime_audio.md`, `docs/openapi.yml`,
`bots/bot_controller/bot_websocket_client.py`, `bots/bot_controller/bot_websocket_client_manager.py`,
`bots/tasks/deliver_webhook_task.py`, `bots/models.py`, `bots/serializers.py`. Where Attendee's docs and code
disagree, the code wins and is cited. Every Attendee citation is to release **v1.105.3** (commit
`18c1d679cd5040ac9fdab4a32117ba214de0b21f`), the version the edge is built and tested against (design §6).

## Design

### 1. Shared host: `EdgeLifecycleAdapter.extend_router`

`integration/adapter/base.py` (`EdgeLifecycleAdapter`, `:560-579`):

```python
class EdgeLifecycleAdapter(ABC):
    ...
    def extend_router(self, router: "APIRouter") -> None:
        """Add routes the platform needs beyond its webhook (an inbound media websocket, say); none by default.

        The host is mounted outside the identity dependency (``authenticates_itself``), so every route added here
        must authenticate its own callers.
        """
```

`integration/adapter/lifecycle.py` (`EdgeLifecycleRESTRequestHandler.get_router`, `:155-158`):

```python
def get_router(self) -> APIRouter:
    router = APIRouter()
    router.add_api_route(self._adapter.webhook_path, self.handle, methods=["POST"])
    self._adapter.extend_router(router)
    return router
```

Rules:

1. `base.py` keeps no runtime FastAPI import: `APIRouter` is imported under `TYPE_CHECKING` only. `base.py` is loaded
   by paths that ship without FastAPI: the serverless delivery path (`IntegrationDelivery` → the outbound adapter
   factory → `base.py`) and the Gmail poller (the `gmail` extra has no FastAPI; `integration/adapter/__init__.py:7-8`).
   A new isolated-import test pins it (Testing).
2. The hook is called once per `get_router()` call, after the webhook route, so an adapter cannot shadow the webhook
   path by accident (FastAPI matches in order).
3. `bind_host(start_edge: Callable[[str], None])` (no-op by default; `Callable` from `collections.abc`) is called once from
   `EdgeLifecycleRESTRequestHandler.__init__` with `self._start_session`, a new method holding what a start event did
   inline (`if adapter.should_start(session_id): self._start(session_id)`), which `handle` now calls too. Behaviour for an
   adapter that does not override it is unchanged. Added after the live check (§4, `_serve_media`).
4. Nothing else in `integration/adapter/` changes: `EdgeLifecycleEvent`, `_EdgeRunner`, `StatefulEdgeAdapter`,
   `StatefulEdgeRegistry` and `IntegrationProducer` keep their code.

### 2. Package layout

```
ak-py/src/agentkernel/integration/attendee/
├── __init__.py      # exports AttendeeEdgeAdapter, AttendeeLifecycleAdapter
└── adapter.py       # AttendeeLifecycleAdapter, AttendeeEdgeAdapter; private _AttendeeClient, _MediaTokenLogFilter;
                     # NAME, WEBHOOK_PATH, MEDIA_PATH
```

One module with two public classes, as every integration has (LiveKit's edge and lifecycle pair; WhatsApp's
inbound and outbound pair with its private `_WhatsAppClient`). Each class has one job:

| Class | Job | LiveKit counterpart |
|---|---|---|
| `_AttendeeClient` (private) | Calls Attendee's REST API (create a bot, chat, leave) | the `livekit.api` SDK the LiveKit edge calls |
| `AttendeeLifecycleAdapter` | Translates Attendee's webhooks and media socket into edge lifecycle and events; builds the bot request | `LiveKitLifecycleAdapter` |
| `AttendeeEdgeAdapter` | One live meeting: audio and chat both ways | `LiveKitEdgeAdapter` |

No factory, no ABC, no contract suite: the pluggable seam is the existing `EdgeLifecycleAdapter` /
`StatefulEdgeAdapter` pair (design Non-goals). `_AttendeeClient` is a concrete wrapper of one external API, not an
abstraction over bot services. Module constants in `adapter.py`:

```python
NAME = "attendee"
WEBHOOK_PATH = "/attendee/webhook"
MEDIA_PATH = "/attendee/media/{session_id}"
MAX_PENDING_REQUESTS = 64      # same cap and meaning as livekit/adapter.py:22
```

Both modules import `httpx` and `fastapi` directly, as every integration module imports its SDK (LiveKit's `livekit`,
Slack's `slack_bolt`): `require_extra` belongs to the factories that pick a backend by name, and nothing builds the
Attendee edge by name.

### 3. `_AttendeeClient`

```python
class _AttendeeClient:
    """Attendee's REST API: one home for its URL, key, auth header and timeout."""

    REQUEST_TIMEOUT_SECONDS: ClassVar[float] = 10.0

    def __init__(self, url: str, api_key: str): ...
    async def create_bot(self, body: Mapping[str, Any]) -> dict[str, Any]: ...       # POST /api/v1/bots
    async def send_chat(self, bot_id: str, text: str, to_user_uuid: str | None = None) -> None:
        ...  # POST /api/v1/bots/{bot_id}/send_chat_message; {"to": "everyone"} or {"to": "specific_user", "to_user_uuid": ...}
    async def leave(self, bot_id: str) -> None: ...                                  # POST /api/v1/bots/{bot_id}/leave
```

- `Authorization: Token <api_key>`, JSON bodies, `REQUEST_TIMEOUT_SECONDS`.
- A fresh `httpx.AsyncClient` per call, so one instance is safe to use from any thread's event loop (webhooks run on
  the API server's loop, chat posts on the edge's loop, `join` on the caller's). Calls are rare (one per bot, one per
  turn), so the per-call connection cost is accepted.
- A non-2xx answer raises `httpx.HTTPStatusError` carrying Attendee's body; transport errors raise `httpx.HTTPError`.
  The client catches nothing.

### 4. `AttendeeLifecycleAdapter(EdgeLifecycleAdapter)`

```python
class AttendeeLifecycleAdapter(EdgeLifecycleAdapter):
    name = NAME
    webhook_path = WEBHOOK_PATH

    START_STATES: ClassVar[frozenset[str]] = frozenset(
        {"joined_not_recording", "joined_recording", "joined_recording_paused", "joined_recording_permission_denied"})
    STOP_STATES: ClassVar[frozenset[str]] = frozenset({"leaving", "post_processing", "ended", "fatal_error"})
    WEBHOOK_TRIGGERS: ClassVar[tuple[str, ...]] = (
        "bot.state_change", "chat_messages.update", "transcript.update",
        "participant_events.join_leave", "participant_events.speech_start_stop")
    RESERVED_JOIN_OPTIONS: ClassVar[Mapping[str, str]]   # key -> reason; see join()
    METADATA_SESSION_KEY: ClassVar[str] = "ak_session_id"
    METADATA_NONCE_KEY: ClassVar[str] = "ak_media_nonce"
    EARLY_SOCKET_WAIT_SECONDS: ClassVar[float] = 8.0     # below the 10 s open timeout of Attendee's websocket client

    def __init__(self, url: str | None = None, public_url: str | None = None,
                 api_key: str | None = None, webhook_secret: str | None = None,
                 client: _AttendeeClient | None = None): ...

    async def parse(self, raw: Any) -> EdgeLifecycleEvent | None: ...
    def extend_router(self, router: "APIRouter") -> None: ...
    async def join(self, meeting_url: str, bot_name: str, session_id: str | None = None, **options: Any) -> str: ...
    def create_edge(self, session_id: str) -> "AttendeeEdgeAdapter": ...
    @staticmethod
    def session_id_for(meeting_url: str) -> str: ...
    def media_token(self, session_id: str, nonce: str) -> str: ...
```

**Construction.** Each argument falls back to the `attendee` config block; `api_key` and `webhook_secret` then fall
back to `SecretManager` under `AK_ATTENDEE__API_KEY` / `AK_ATTENDEE__WEBHOOK_SECRET`, the way
`LiveKitLifecycleAdapter.__init__` does (`livekit/adapter.py:676-689`). Raises `ValueError` when any of the four is
empty, naming every place each can be set through `SecretManager.describe` (as
`LiveKitEdgeAdapter._missing_credentials_message` does), and when `public_url` does not start with `https://`
(Attendee refuses a non-HTTPS webhook and a non-`wss://` media URL, `openapi.yml` `CreateBotRequest`). The webhook
secret is base64 as Attendee issues it; it is decoded once, and a value that is not base64 is a `ValueError` that does
not quote it. Two keys are derived from it once: the webhook key (the decoded secret, as Attendee signs with it) and
the media key `HMAC-SHA256(decoded_secret, b"ak-attendee-media-token")`, so the media token never uses the webhook
key directly. `client` defaults to `_AttendeeClient(url, api_key)`.

**`parse(raw)`** (the FastAPI `Request`, on the API server's loop):

1. Read the body as JSON; a body that is not a JSON object → `HTTPException(400)`.
2. Verify: `base64(HMAC-SHA256(webhook_key, json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))))`
   compared with `X-Webhook-Signature` by `hmac.compare_digest`. This is Attendee's own canonical form
   (`docs/webhooks.md`, `sign_payload`), not the raw bytes. Missing or different → `HTTPException(401)`, logged at
   WARNING without the header value.
3. Session id: `body["bot_metadata"][METADATA_SESSION_KEY]`. A webhook without it → `None` (debug log). There is no
   fallback to `bot_id`: Attendee has one webhook secret per project (`docs/webhooks.md`), so a project-level webhook
   pointed at AK would otherwise let any bot of the project start an edge. Only bots `join()` created carry the key.
4. Map by `trigger`:
   - `bot.state_change`: `data.new_state` in `START_STATES` → record the session's bot id and media nonce
     (`self._live[session_id] = (bot_id, metadata[METADATA_NONCE_KEY])`, under a `threading.Lock`) and return
     `EdgeLifecycleEvent(session_id, start=True)`; a start whose metadata has no nonce → `None` with a WARNING (no
     media socket could ever be accepted for it); in `STOP_STATES` → drop the record and return
     `EdgeLifecycleEvent(session_id, start=False)`; any other state (`joining`, `waiting_room`, breakout states) →
     `None`.
   - `chat_messages.update`, `transcript.update`, `participant_events.join_leave`, `participant_events.speech_start_stop`: look up
     `StatefulEdgeRegistry.get(session_id)`; when it is an `AttendeeEdgeAdapter`, call
     `edge.on_meeting_event(trigger, data, body["idempotency_key"])` (thread-safe, returns at once); return `None`. No
     live edge → debug log. The `isinstance` check matters: the registry is keyed by session id alone
     (`registry.py:37`).
   - any other trigger → `None`.
5. The host already de-duplicates repeated starts and holds a start that arrives while an edge is ending
   (`lifecycle.py:181-184`), so a `joined_recording` → `joined_recording_paused` → `joined_recording` sequence starts
   one edge.

**`extend_router(router)`** adds `router.add_api_websocket_route(MEDIA_PATH, self._serve_media)`.

**`_serve_media(websocket)`** (on the API server's loop):

1. Read `session_id` from the path and `nonce`, `token` from the query.
2. Stateless check: `hmac.compare_digest(token, self.media_token(session_id, nonce))`, where `media_token` is the hex
   `HMAC-SHA256(media_key, f"{session_id}:{nonce}")`. Wrong or missing → `websocket.close(code=1008)` before
   `accept()`, WARNING log without the token.
3. Find the running edge: `StatefulEdgeRegistry.get(session_id)` that is an `AttendeeEdgeAdapter`, `ready` and not
   `ending`. When there is none (a restart lost it, or the socket beat the joined webhook: Attendee opens it when it
   has its first audio, `BotWebsocketClientManager._ensure_started`), `accept()` and **recover** it (`_recover_edge`):
   - no host bound (`bind_host` not called) → `close(1008)`;
   - read the first message, waiting up to `EARLY_SOCKET_WAIT_SECONDS` (below Attendee's 10 s connect timeout): nothing,
     or no string `bot_id` in it → `close(1008)`;
   - a nonce in `_ended` (a join whose end this process saw; a bounded `deque(maxlen=64)`, filled by the stop branch of
     `_state_change`, and when a socket detaches from an edge whose `meeting_over` is set: the edge closed it as the bot
     leaves, and Attendee reconnects before its stop webhook arrives) → `close(1008)`;
   - `self._live[session_id] = (bot_id, nonce)`. A nonce in `_issued` (each `join` adds its nonce) and not in `_built`
     (`edge_args` adds the nonce of each edge it builds) is a new call whose socket beat the joined webhook: the edge is
     built with `recovered=False` and opens the call. Any other nonce goes into `_recovered` (a restart, or the join's
     edge stopped while the bot stayed): the edge takes over the call without opening it again. Log INFO, call the bound
     start function (the host starts the edge on its own thread, as for a webhook; `create_edge` reads `_live`), then
     wait up to `EARLY_SOCKET_WAIT_SECONDS` for the running edge; none → `close(1008)`. The first message is kept and
     handed to the edge after the link attaches.
   The token proves AK issued the join, not that it is still live: after a restart, a holder of a logged token (Attendee's own
   worker log prints the full media URL) could start an edge for that join, and name any bot in its first message. So before the start the adapter reads the named bot (`GET /api/v1/bots/{id}`) and requires its `metadata` to carry this session id and nonce and its `state` not to be an ended one (`ENDED_BOT_STATES`); `_ended` alone is in memory, and a restart empties it.
4. Bind to the current join: `hmac.compare_digest(nonce, edge.media_nonce)`. A different nonce (a token from an
   earlier `join` of the same recurring meeting) → `close(code=1008)`, WARNING.
5. `accept()` (unless already accepted by the recovery), build the edge's `_MediaLink` on this loop, `edge.attach_media(link)`.
6. Run the reader (`receive_text()` → `edge.on_media_message(text)`) and the writer (drains the link's outbox with
   `send_text`) until the reader ends (`WebSocketDisconnect`) or the link is closed by a replacement (§5, Media link).
7. `finally`: cancel the writer, `edge.detach_media(link)`. Closing the socket never stops the edge by itself.

**`join(meeting_url, bot_name, session_id=None, **options)`** builds the bot request from what this adapter owns (its
routes, its token, its webhook triggers) and hands it to the client; the HTTP call is `_AttendeeClient.create_bot`.

- `session_id` defaults to `session_id_for(meeting_url)` (a recurring meeting keeps its link, so its occurrences
  share one session unless the caller passes its own `session_id`):
  - `meet.google.com/<code>` → the meeting code, lowercased (`abc-defg-hij`);
  - any other URL → `"attendee-" + sha256(scheme://host/path)[:16]` (query and fragment dropped, so a Zoom
    `?pwd=` change keeps the session).
- Refuses `options` keys AK owns (`RESERVED_JOIN_OPTIONS`): `meeting_url`, `bot_name`, `metadata`,
  `deduplication_key`, `webhooks`, `websocket_settings`. `ValueError` naming every reserved key present and why, as
  `Agent.validate_run_options` does for run options; nothing is sent.
- A fresh `nonce = secrets.token_urlsafe(16)` per call.
- Body:

  ```json
  {
    "meeting_url": "<meeting_url>",
    "bot_name": "<bot_name>",
    "metadata": {"ak_session_id": "<session_id>", "ak_media_nonce": "<nonce>"},
    "deduplication_key": "<session_id>",
    "webhooks": [{"url": "<public_url>/attendee/webhook", "triggers": [<WEBHOOK_TRIGGERS>]}],
    "websocket_settings": {"audio": {"url": "wss://<public host>/attendee/media/<session_id>?nonce=<nonce>&token=<token>",
                                     "sample_rate": 24000}},
    ...options
  }
  ```

  - `sample_rate` is `EDGE_SAMPLE_RATE` (`realtime/audio.py:12`), so no resampling anywhere.
  - `options` pass through unchanged (`google_meet_settings`, `teams_settings`, `zoom_settings`,
    `automatic_leave_settings`, `join_at`, `calendar_event_id`, ...). Never renamed or defaulted by AK.
  - The session id is URL-quoted in the path.
- Returns the session id. Errors are the client's (`httpx.HTTPStatusError` with Attendee's body, including its
  deduplication refusal).

**`create_edge(session_id)`** returns
`AttendeeEdgeAdapter(session_id, **self.edge_args(session_id))`, where the public
`edge_args(session_id) -> dict[str, Any]` reads `bot_id`, `media_nonce` and `recovered` from the adapter's records under
its lock. An application that overrides `create_edge` to build its own `AttendeeEdgeAdapter` subclass (the example does)
calls the same helper. `should_start` is inherited (every session).

### 5. `AttendeeEdgeAdapter(StatefulEdgeAdapter)`

```python
class AttendeeEdgeAdapter(StatefulEdgeAdapter):
    name = NAME
    MEETING_SPEAKER: str = "meeting"               # the user_id the meeting's audio and greeting run as
    MEDIA_RECONNECT_GRACE_SECONDS: float = 330.0   # Attendee: 30 tries x 10 s (bot_websocket_client.py:39-40), + 30 s
    SESSION_END_TIMEOUT_SECONDS: float = 2.0       # same meaning as LiveKitEdgeAdapter's
    OUTBOX_MAX_MESSAGES: int = 256                 # outbound audio messages waiting for the socket writer
    OWN_CHAT_MEMORY: int = 16                      # texts this edge posted, to skip if Attendee echoes them

    class _MediaLink:
        """One attached media socket: its loop, a bounded outbox the socket's writer drains, and close/clear.
        Like LiveKitEdgeAdapter._AgentParticipant, a private helper of the edge, not a component of its own."""
        def send(self, message: str) -> None: ...   # thread-safe: loop.call_soon_threadsafe(put_nowait)
        def clear(self) -> None: ...                # thread-safe: empties the outbox on its loop
        def close(self) -> None: ...                # thread-safe: closes the socket (code 1000) on its loop

    def __init__(self, session_id: str, client: _AttendeeClient, bot_id: str | None = None,
                 media_nonce: str | None = None, agent_name: str | None = None): ...

    # lifecycle (StatefulEdgeAdapter)
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    @property
    def ending(self) -> bool: ...
    @property
    def media_nonce(self) -> str | None: ...

    # called by AttendeeLifecycleAdapter, from the API server's loop
    def attach_media(self, link: "_MediaLink") -> None: ...
    def detach_media(self, link: "_MediaLink") -> None: ...
    def on_media_message(self, text: str) -> None: ...
    def on_meeting_event(self, trigger: str, data: dict[str, Any], delivery_id: str) -> None: ...

    # outbound (StatefulEdgeAdapter), called on the Response Handler's thread
    async def deliver_chunk(self, chunk: StreamChunk, reply_context: dict[str, str]) -> None: ...
    async def deliver(self, reply: AgentReply, reply_context: dict[str, str]) -> None: ...
    async def deliver_error(self, message: str, reply_context: dict[str, str]) -> None: ...

    # user-code surface
    def opening_prompt(self, participant_identity: str) -> str | None: ...
    async def publish_transcript(self, text: str) -> None: ...
    async def on_participant_joined(self, participant: dict[str, Any]) -> None: ...
    async def on_participant_left(self, participant: dict[str, Any]) -> None: ...
    async def on_speech_started(self, participant: dict[str, Any]) -> None: ...
    async def on_speech_stopped(self, participant: dict[str, Any]) -> None: ...
    async def on_private_chat(self, message: dict[str, Any]) -> None: ...
    async def on_input_transcript(self, text: str) -> None: ...      # each finished sentence heard; no-op
    def prompt(self, text: str) -> None: ...                          # thread-safe: the agent answers aloud
    async def send_chat(self, text: str, to_user_uuid: str | None = None) -> None: ...
    async def leave(self) -> None: ...
```

**Construction** reads `attendee.agent` and `execution.realtime.input_batch_ms`, as `LiveKitEdgeAdapter.__init__`
does (`livekit/adapter.py:91-138`); `agent_name or config.attendee.agent or None` selects the agent.

**Copied plumbing, same signatures.** Copied from `LiveKitEdgeAdapter` with the same names, signatures, constants and
log lines, so the later lift into a shared base is a move (design §3, the declared departure):

| Member | LiveKit source | Difference |
|---|---|---|
| `_stage_request(request, participant_identity=None)` | `livekit/adapter.py:391-404` | `namespace=self.session_id` where LiveKit has `self._api_key` (the one expression a lift turns into a property); one added keyword, `request_id: str \| None = None`, after LiveKit's parameters, which sets the staged `InboundRequest.request_id` when given |
| `_drain_requests`, `_pending` (`MAX_PENDING_REQUESTS`), `_sender_task` | `:406-416`, `:182-183` | sends through `_send` (`asyncio.to_thread`, as LiveKit; see End) |
| input batching (`_input_batch_ms`, `_input_batch_bytes`, tail flush) | `:105-107`, `:363-389` | fed by media messages, not an `rtc.AudioStream` |
| `_send_session_end`, `_end_sent`, `_connected` | `:260-287` | the control goes through `_send`, behind any frame still being sent |
| `_stop_event`, `ending`, `_release` | `:179`, `:228-258` | `_release` closes the media link instead of leaving rooms, and is one shared task (see End) |
| `_in_background`, `_background_tasks` | `:587-591` | none |
| `opening_prompt(participant_identity)` | `:337-342` | called with `MEETING_SPEAKER`; see Opening |

**Thread ownership.** Three threads touch an edge; each piece of state has one owner:

| State | Owner | Reached from other threads through |
|---|---|---|
| staging, batching, the current `_MediaLink`, the watchdog, hooks, `_stop_event`, the own-chat memory | the edge's loop (`_EdgeRunner` thread) | `self._loop.call_soon_threadsafe` only |
| the outbox, the socket, the outbox-full warning state | the API server's loop | `_MediaLink.send` / `clear` / `close` only |
| the turn transcript, `_interrupted` | the Response Handler thread (sole caller of `deliver_chunk`, as on LiveKit) | not shared |

`deliver_chunk` reads the current link through the reference the edge's loop publishes with a single attribute
assignment (`self._link`); it only calls the link's thread-safe methods, so a link replaced meanwhile is at worst sent
one message that its own `close()` then discards.

**`start()`** (the edge's own loop): set `_loop` and `_stop_event`, `_init_producer()`, create `_pending` and
`_sender_task`, set `_connected`, start the watchdog, wait on `_stop_event`, then `_release()`. No greeting here.

**Opening.** On the **first** `attach_media` of this edge (on the edge's loop), stage
`opening_prompt(MEETING_SPEAKER)` when it returns text, through
`_stage_request(..., participant_identity=MEETING_SPEAKER)`. Sent once the audio path exists, so the model's hello is
heard, not dropped; and as the meeting principal, so an `authorization` block's first-input check
(`realtime/pool.py:427-433`) decides for the same principal as the rest of the call (LiveKit greets as the joining
participant, `livekit/adapter.py:335`). Default: `"You just joined the meeting. Say a very short hello."`; `None` sends
nothing. Once per edge, not per participant (a meeting has no single caller).

**Audio in.** `on_media_message(text)` hands the text to the edge's loop. There: parse JSON;
`trigger == "realtime_audio.mixed"` → base64-decode `data.chunk`; a `data.sample_rate` other than `EDGE_SAMPLE_RATE` is
logged once at WARNING and the chunk dropped; batch to `_input_batch_bytes` and stage `self._enqueue_audio(batch)` with
`participant_identity=MEETING_SPEAKER`. With `namespace=self.session_id`, `IntegrationProducer` makes it a
`realtime:attendee` principal. It is not anonymous: the static authorizer matches an anonymous principal only through
`*` or `provider:anonymous` (`identity/authz/static.py:57-70`), either of which grants much more than this edge, while
`provider:realtime:attendee` grants exactly this edge. Malformed messages: DEBUG, skipped. The tail is flushed when the
link detaches.

**Chat in.** `on_meeting_event("chat_messages.update", data, delivery_id)`, on the edge's loop:

- empty `data.text` → skipped;
- the text is one of the last `OWN_CHAT_MEMORY` texts this edge posted → skipped (Attendee's docs do not say whether
  the bot's own messages come back; live test);
- `data.to == "only_bot"` → `on_private_chat(data)` and **not** staged: the agent answers by voice, which everyone
  hears, so staging it would answer a private message in public. The default hook does nothing. Attendee sends the
  label of `ChatMessageToOptions`, `only_bot` or `everyone` (`bots/models.py:3499-3501`, serialized by
  `ChatMessageSerializer.get_to`, `bots/serializers.py:2282-2283`); any other value is treated as private, the safe
  side;
- otherwise stage `AgentRequestText(prompt=text)` with `participant_identity=data.sender_uuid` and
  `request_id=f"attendee-chat-{data.id}"`. The producer's dedup id is `f"{adapter}:{request_id}"`
  (`producer.py:98`), so Attendee re-sending the same message (it retries failed deliveries,
  `deliver_webhook_task.py`) is dropped by transports that de-duplicate, as messaging integrations rely on
  (`base.py` `InboundRequest` docstring). Without `data.id`, `delivery_id` (Attendee's `idempotency_key`) is used.

**Meeting events.** `participant_events.*` with `event_type` `join` / `leave` / `speech_start` / `speech_stop` →
`on_participant_joined` / `on_participant_left` / `on_speech_started` / `on_speech_stopped(data)` through
`_in_background` on the edge's loop. Defaults are no-ops; an exception is logged with the session id and never ends
the edge. Events that arrive before `start()` set the loop are dropped at DEBUG.

**Media link.** `attach_media(link)` (scheduled onto the edge's loop): a current link, if any, is `close()`d (one
socket per call: Attendee reconnects only after its socket dropped, so a second live socket is not Attendee's) and
replaced; the watchdog's countdown is cancelled; on the first attach the opening is staged. `detach_media(link)`
(scheduled onto the edge's loop): flushes the batch tail; clears `_link` only if it is still `link`, which is safe
because the check and the clear both run on the edge's loop; restarts the countdown.

**Audio out.** `deliver_chunk` keeps LiveKit's turn shape (`livekit/adapter.py:420-467`):

- `chunk.error` → clear transcript, carry and outbox; log a WARNING with the session id, never the error text; `deliver_error(self.ERROR_MESSAGE)`.
  The raw text is never posted: `RealtimeConnection.fail_to_connect` (`realtime/connection.py`) puts the exception's text in
  the error chunk, and a meeting has guests from outside. (The LiveKit edge posts the raw text to its room chat.)
- `audio_delta` → aligned to Attendee's pieces, then `link.send(json.dumps({"trigger": "realtime_audio.bot_output",
  "data": {"chunk": <b64>, "sample_rate": 24000}}))` per send. No link → dropped (DEBUG). Alignment, with the class
  constants `ATTENDEE_PIECE_MS = 100` and `ATTENDEE_LEFTOVER_DISCARD_MS = 150`: Attendee v1.105.3
  (`RealtimeAudioOutputManager.add_chunk`) cuts the audio it receives into `ATTENDEE_PIECE_MS` pieces and throws away a
  leftover shorter than a piece when the next audio arrives more than `ATTENDEE_LEFTOVER_DISCARD_MS` later. OpenAI sends 250 ms
  deltas about 250 ms apart, so 50 ms of each was lost (measured ~450 ms of 4350 ms), heard as choppy speech. So the edge keeps
  `_audio_carry` (a `bytearray`, the Response Handler thread's, like the turn transcript): `data = carry + delta`, send
  `data[:whole]` where `whole` is the largest multiple of the piece size (4800 bytes at 24 kHz), keep the rest. At
  `chunk.done` of an uninterrupted turn the remainder is padded with silence to one piece and sent. An `interrupt` and an error
  drop the carry. Verified live with a prototype: 0 ms lost of 6900 ms and of 8400 ms. The held remainder delays audio by one
  delta interval (~250 ms), so the example needs `execution.realtime.playback_lead_ms: 500`; the pool's pacing and its 50 ms
  default are shared with LiveKit and are not changed.
- `text_delta` → appended to the turn transcript.
- `interrupt` → `_interrupted = True`, carry dropped, `link.clear()`. Only what is still in the outbox is dropped; audio already
  written to the socket plays out (Attendee has no flush command), bounded by the pool's pacing
  (`execution.realtime.playback_lead_ms`, default 50 ms ahead).
- `agent_changed` → logged only (one bot, one voice).
- `input_transcript` → handed to the edge's loop (`call_soon_threadsafe(self._in_background,
  self._safe_hook(self.on_input_transcript(event.content)))`) and not otherwise used; LiveKit ignores it
  (`livekit/adapter.py:423-424`), this edge offers it as a hook (see What was said).
- `chunk.done` → transcript joined; when not interrupted and non-empty, `self._post_in_background(text)`; reset.

The outbox is bounded (`OUTBOX_MAX_MESSAGES`). A full outbox can only be seen where the `put_nowait` runs, on the API
server's loop, so `_MediaLink` itself drops the newest message and logs one WARNING per stall: the first drop warns,
later drops are counted silently, and the count is logged and reset when the outbox next drains below half. The
Response Handler thread never reads the outbox.

**What was said: `on_input_transcript(text)`.** Called on the edge's loop, once per `InputTranscript` event the pool
emits: one finished, non-empty sentence heard in the meeting (`core/event.py:170-184`). It comes from the model's own
input transcription, so it is sent only when the run options turn that on (OpenAI `input_audio_transcription`; the
pool maps `input_audio_transcription_completed`, see `ak-dev-architecture` Realtime Voice). Default: does nothing.
Like the other hook methods, it runs through `_in_background` with its exception logged against the session id and
never ending the edge (`_safe_hook`, shared with the meeting-event hooks). It may arrive after the reply to the same
sentence has started (the `InputTranscript` docstring); with automatic replies off, which is what a gated use case
sets, there is no such reply.

**Ask the agent to speak: `prompt(text)`.** Public and safe from any thread (user code may call it from a hook, a REST
route or another task): `self._loop.call_soon_threadsafe(self._stage_request, AgentRequestText(prompt=text),
MEETING_SPEAKER)`. Staged as the meeting principal, so it runs under the same grant as the meeting's audio. The pool
sends it to the native session as typed input (`RealtimeConnection.send_text`), and both runners answer typed input:
OpenAI's `send_text` calls `RealtimeSession.send_message` (`framework/openai/openai.py:837-839`), which creates a
response in the SDK (`agents/realtime/openai_realtime.py` `_send_user_input`, `_start_response_create`), even with
`turn_detection.create_response: false`; ADK's `send_text` sends a user `Content` (`framework/adk/adk.py:1095-1097`).
It runs through the input pre-hooks like any typed text, so the input guardrail sees it. Before `start()` set the
loop, or once the edge is ending, it is dropped with a WARNING (nothing to send it to). Empty text is ignored. It does
not wait for the reply: the reply arrives as audio through `deliver_chunk` like any other turn.

**The name-called pattern on these two hooks** (design §6; it lives in the docs page, as user code, not AK):

```python
class NameCalledAttendeeEdge(AttendeeEdgeAdapter):
    NAME_CALLED = re.compile(r"\bmax\b", re.IGNORECASE)

    async def on_input_transcript(self, text: str) -> None:
        if self.NAME_CALLED.search(text):
            self.prompt(f'You were just addressed in the meeting: "{text}". Answer briefly.')


class NameCalledAttendeeLifecycle(AttendeeLifecycleAdapter):
    def create_edge(self, session_id: str) -> AttendeeEdgeAdapter:
        return NameCalledAttendeeEdge(session_id, **self.edge_args(session_id))
```

with run options on the OpenAI `RealtimeAgent` that keep the model listening but silent until prompted:
`model_config={"initial_model_settings": {"turn_detection": {"type": "semantic_vad", "create_response": False},
"input_audio_transcription": {"model": "gpt-4o-transcribe"}}}`. `edge_args(session_id)` is the lifecycle
adapter's public helper returning the `bot_id` / `media_nonce` / `recovered` keywords `create_edge` itself passes, so an
overriding `create_edge` does not reach into `_live`.

**Chat out, off the Response Handler thread.** `deliver_chunk` runs on the Response Handler's consumer thread through
`loop.run_until_complete` (`pipeline/response_handler.py:228-233`), so it never awaits an HTTP call.
`_post_in_background(text)` schedules `publish_transcript(text)` onto the edge's loop
(`call_soon_threadsafe(self._in_background, ...)`) and returns. `publish_transcript` calls `send_chat(text)` and logs a
failure. `deliver` and `deliver_error` post the same way. A subclass overrides `publish_transcript` to stop posting
replies.

**`send_chat(text, to_user_uuid=None)` / `leave()`.** Through `self._client` with `self._bot_id`; awaitable from any
thread's loop, since the client holds no shared connection. Without a `bot_id` → `RuntimeError`. `send_chat` records
the text for the own-chat filter (scheduled onto the edge's loop) and raises the client's errors. `leave()` calls
`client.leave(bot_id)`, logs a failure, and sets the stop event through `self._loop.call_soon_threadsafe` (never
directly: the event belongs to the edge's loop), so the edge ends even when Attendee is unreachable.

**End.** The edge stops on: the host's stop (a `STOP_STATES` webhook, process shutdown), `leave()`, or the media
watchdog. The watchdog is one background task: while no link is attached for `MEDIA_RECONNECT_GRACE_SECONDS`
(counted from `start()` and from each detach), it calls `leave()` with an INFO log. That window outlasts Attendee's
own: its client tries 30 times, 10 s apart (`bot_websocket_client.py:39-40`, `:88-119`), then marks the socket
`FAILED` and never reconnects (`:127`, `:130-133`). Leaving at that point takes a bot that can no longer hear or speak out of
the meeting instead of leaving it there silent. `_release()` sends the end-of-session control once behind the staged
input, cancels the sender and background tasks, and closes the link.
It is one task that `start()` and `stop()` both await (as `_notify_meeting_ended` is), so a second caller cannot cancel the
sender while the first waits on it. Every queue send goes through `asyncio.to_thread` (`_send`), as on the LiveKit edge. `asyncio.run` waits for that
worker thread, so a send stuck in the broker holds the edge's thread until it finishes; that is what keeps a late
end-of-session control from closing the connection a new join of the same session is using (review of #1077). The LiveKit
edge still uses a release per caller; a lift into a shared base takes the shared release with it.

### 6. Consumer changes

- **`EdgeLifecycleRESTRequestHandler`** (`lifecycle.py:155-158`): one added call; the router of an adapter that does
  not override `extend_router` is route-for-route what it is today.
- **`LiveKitEdgeAdapter` / `LiveKitLifecycleAdapter`**: no change. Verified by `test_livekit_*` passing unchanged.
- **Response Handler**: no change. Realtime output is routed by the message's group id (the session id) through
  `StatefulEdgeRegistry` (`response_handler.py:189-198`), so the registered Attendee edge receives its own replies.
- **`IntegrationProducer`**: no change. It builds `realtime:<name>` principals from `user_id`/`namespace` and the dedup
  id from the request id (`producer.py:95-98`).

### 7. Config changes

New model in `core/config.py`, after `_LiveKitConfig` (`:413`), and a field on `AKConfig` beside `livekit` (`:1895`):

```python
class _AttendeeConfig(BaseModel):
    """Attendee realtime voice edge settings (a bot in Google Meet, Zoom or Teams calls).

    Bound from YAML or ``AK_ATTENDEE__<FIELD>`` env vars (e.g. ``AK_ATTENDEE__URL``, ``AK_ATTENDEE__API_KEY``).
    """
    agent: str = Field(default="", description="Default agent to use for Attendee calls")
    url: str = Field(default="", description="Attendee API base URL, e.g. http://attendee:8000 for a self-hosted service")
    public_url: str = Field(default="", description="AK's public https:// base URL that Attendee calls back: its webhooks and the wss:// media socket")
    api_key: str = Field(default="", description="Attendee API key. When empty, resolved through SecretManager as AK_ATTENDEE__API_KEY (the environment, then the configured secret provider)")
    webhook_secret: str = Field(default="", description="Attendee webhook secret (base64, from Attendee's Settings > Webhooks); a separate key derived from it signs the media socket token. When empty, resolved through SecretManager as AK_ATTENDEE__WEBHOOK_SECRET")

# AKConfig
attendee: _AttendeeConfig = Field(description="Attendee related configurations", default_factory=_AttendeeConfig)
```

- Reuse checked (`grep "class _" core/config.py`): no existing model carries an outside service's URL, a callback
  base URL and a webhook secret together; `_LiveKitConfig` is the sibling shape, not a reusable base. No `enabled`
  flag and no `type`: mounting `EdgeLifecycleRESTRequestHandler(AttendeeLifecycleAdapter())` is the opt-in.
- Readers: `agent` → `AttendeeEdgeAdapter.__init__`; `url`, `public_url`, `api_key`, `webhook_secret` →
  `AttendeeLifecycleAdapter.__init__` (which builds the `_AttendeeClient`).
- Existing YAML and `AK_*` env vars are unaffected: the block defaults to empty strings and nothing reads it unless an
  Attendee adapter is built.
- New extra in `ak-py/pyproject.toml`: `attendee = ["httpx>=0.27.0,<0.29.0", "fastapi>=0.118.0,<0.142.0"]`, the same
  pair as `whatsapp` (`:166-169`).

### 8. Behavioural changes

1. **New:** `EdgeLifecycleAdapter.extend_router(router)`, a no-op, called by `EdgeLifecycleRESTRequestHandler.get_router`
   after the webhook route. Intentional: the one seam a "calls in" platform needs (design §1).
2. **New:** the `attendee` integration, config block, extra, example and docs.

**Non-changes:** `EdgeLifecycleEvent`, `_EdgeRunner`, `StatefulEdgeAdapter`, `StatefulEdgeRegistry`,
`IntegrationProducer`, the LiveKit edge and its tests, the realtime pool, every public export outside
`agentkernel.integration.attendee`, and every stored data layout (nothing new is persisted, so data written before the
change reads back identically).

### 9. Hook points for use cases: utterances and meeting end (added after the live check; design §7)

Two overridable no-op hooks on `AttendeeEdgeAdapter`, nothing else new. Every Attendee citation is to v1.105.3.

**What Attendee sends (verified in source).**

- `transcript.update` is a bot trigger (`docs/webhooks.md`, "Available Webhook Triggers"; `WebhookTriggerTypes.TRANSCRIPT_UPDATE`
  → `"transcript.update"`, `bots/models.py:3404`, `:3421`). Its `data` is `utterance_webhook_payload` (`bots/webhook_payloads.py:8-17`):
  `speaker_name`, `speaker_uuid`, `speaker_user_uuid`, `speaker_is_host`, `timestamp_ms`, `duration_ms`, and `transcription`
  (`{"transcript": <text>}`, or `null` without one).
- For Google Meet and Teams the default transcription provider is the platform's closed captions: with no
  `transcription_settings` (or one that names no provider), `transcription_provider_from_bot_creation_data` returns
  `CLOSED_CAPTION_FROM_PLATFORM` (`bots/utils.py:582-616`; only Zoom's default is Deepgram). `{"enabled": false}` wins over any
  provider (`:589-590`). So `join()` passes nothing for Meet, and the caller passes Attendee's own `transcription_settings` for
  anything else (`meeting_closed_captions.google_meet_language`, `merge_consecutive_captions`:
  `bots/models.py:943`, `:955`; `docs/openapi.yml` `meeting_closed_captions`).
- A caption becomes an utterance only when final: `CaptionEntry.only_save_final_captions = True`, so `should_upsert_to_db` is false
  until `isFinal` (`bots/bot_controller/closed_caption_manager.py`, `CaptionEntry`). The utterance is saved by `update_or_create` on
  `source_uuid` (`bots/bot_controller/bot_controller.py:1655-1668`) and the webhook fires after each save (`:1669-1672`), so a
  caption modified after it was saved arrives again, updated. `timestamp_ms` is `entry.created_at` (Attendee's wall clock when it
  first saw the caption) and `duration_ms` runs to its last modification (`closed_caption_manager.py:83-84`, `process_captions`).
- Each webhook is its own Celery task (`bots/webhook_utils.py:61-63`, `deliver_webhook.delay`), so order is not guaranteed; a failed
  delivery is retried with the same `idempotency_key` (`bots/tasks/deliver_webhook_task.py`).
- The states that end a bot and the events that cause them (`bots/models.py:1796-1870`): `leave_requested` → `leaving`;
  `meeting_ended` (also a participant removing the bot) and `left_meeting` → `post_processing`; `post_processing_completed` →
  `ended`; `fatal_error` / `could_not_join_meeting` → `fatal_error`. The webhook's `data.event_type` is the API code
  (`BotEventTypes.type_to_api_code`, `bots/models.py:1551-1572`). One end therefore sends several stop-state webhooks in a row
  (`leaving`, `post_processing`, `ended`).

**Lifecycle adapter changes.**

1. `WEBHOOK_TRIGGERS` gains `"transcript.update"` (§4); `join()` subscribes every bot to it (Attendee allows several triggers per
   webhook). A bot whose `transcription_settings` disable transcription simply sends none.
2. `parse` forwards `transcript.update` like the other in-call events (§4, step 4): `edge.on_meeting_event(trigger, data, delivery_id)`.
3. **Telling the edge before the stop event.** In `_state_change`, the `STOP_STATES` branch (`attendee/adapter.py:873`), before it
   returns `EdgeLifecycleEvent(session_id, start=False)`: look up `StatefulEdgeRegistry.get(session_id)`; when it is an
   `AttendeeEdgeAdapter`, call `edge.mark_meeting_over(str(data.get("event_type") or new_state))`. The existing bookkeeping
   (`_live` pop, `_ended` nonce) is unchanged. Later stop-state webhooks of the same end find the reason already set (or no edge)
   and do nothing.

**Edge changes.**

```python
MEETING_ENDED_HOOK_TIMEOUT_SECONDS: float = 5.0   # below the host's 10 s stop bound (lifecycle.py:22, :93)
EVENT_DEDUP_MEMORY: int = 256                     # delivery ids remembered, to drop a meeting event Attendee re-sends

def mark_meeting_over(self, reason: str) -> None: ...            # thread-safe; first call wins
async def on_utterance(self, utterance: dict[str, Any]) -> None: ...   # no-op
async def on_meeting_ended(self, reason: str) -> None: ...             # no-op
```

- **`on_utterance`.** `_dispatch_meeting_event` handles `transcript.update` on the edge's loop: a `delivery_id` already in the
  edge's `_seen_deliveries` (a `deque(maxlen=EVENT_DEDUP_MEMORY)`, shared by utterances, participant and speech events, the edge loop's) is dropped at DEBUG; otherwise the
  delivery id is remembered and `self._run_hook(self.on_utterance, data)` runs (exception logged against the session, never ends the
  edge, the existing `_safe_hook`). `data` is passed as Attendee sent it; the edge does not filter, merge or rename. No transcript
  text (`transcription` null or empty) still calls the hook: the use case decides.
- **`on_meeting_ended`.** `mark_meeting_over(reason)` (callable from any thread, as the lifecycle adapter calls it on the API
  server's loop) schedules `_set_meeting_over(reason)` onto the edge's loop with `call_soon_threadsafe`, where the first reason
  sticks (`self._meeting_over_reason`, the edge loop's). Because the edge's loop is the loop the host's `_EdgeRunner` wakes its stop
  on (both run inside the same `run_async_sync`, `lifecycle.py:60`, `:65-76`), and `call_soon_threadsafe` callbacks run in order,
  the reason is set before the host's `stop()` runs. `leave()` calls `_leave("leave_requested")` and the media watchdog
  `_leave("media_lost")`: `_leave(reason)` is `leave()`'s body, setting the reason on the edge's loop before it sets the stop event.
  `leave()`'s public signature and behaviour are unchanged.
- **Where the hook runs.** `_notify_meeting_ended()` is awaited first in `stop()` and first after `start()`'s `await
  self._stop_event.wait()`, before `_release()` in both. It does nothing without a reason. With one it creates a single task
  (`self._ended_task`) running `on_meeting_ended(reason)` under `asyncio.wait({hook}, timeout=MEETING_ENDED_HOOK_TIMEOUT_SECONDS)`.
  An exception is logged by its type (ERROR, the session id in the message) with its stack frames (`file:line in function`) at DEBUG,
  never its message, and swallowed. At the timeout the hook is cancelled, a WARNING is logged, and the task returns without waiting
  for the cancel to finish; a done-callback logs a later exception the same way. Every caller awaits that one task through
  `asyncio.shield`, so the hook runs once and `_release()` starts only after it returned or timed out, whichever of `stop()` and
  `start()` gets there first. A hook that catches the cancel and keeps working runs on beside the release, and `asyncio.run` waits for
  it before the edge's thread ends. A process shutdown reaches `stop()` with no reason, so the hook does not run.
- The hook is for deciding and handing off. The meeting is over, so `send_chat` may fail; long work (an LLM call, an email) runs in a
  thread the hook starts. The timeout cancels only the hook's own coroutine.

**Behavioural changes (added).**

9. **New:** `AttendeeEdgeAdapter.on_utterance(utterance)` and `on_meeting_ended(reason)`, no-ops by default, and
   `mark_meeting_over(reason)`. Intentional: the two hook points a speaker-aware or end-of-meeting use case needs.
10. **Changed:** every bot `join()` creates now also subscribes to `transcript.update`. Intentional: without it no utterance can
    reach the hook. Effect: one more webhook per final caption for Meet and Teams bots. A deployment that does not override `on_utterance` receives them and drops
    them at DEBUG.

**Non-changes.** No new `AKConfig` field, no change to `EdgeLifecycleRESTRequestHandler`, `_EdgeRunner`, the pool, the LiveKit
edge or the wire format AK sends. `leave()` and `stop()` keep their signatures.

## Error handling

| Failure | Where it surfaces |
|---|---|
| Missing `url` / `public_url` / `api_key` / `webhook_secret`, non-https `public_url`, non-base64 secret | `ValueError` from `AttendeeLifecycleAdapter.__init__`, so the server fails at mount, naming where to set each |
| `attendee` extra missing | the raw `ImportError` of `httpx` or `fastapi`, as for LiveKit |
| Bad or missing webhook signature | `HTTPException(401)`; WARNING without the header value |
| Webhook body not a JSON object | `HTTPException(400)` |
| Webhook without `ak_session_id` (a bot `join()` did not create) | ignored, DEBUG |
| Media socket with a wrong token, or a nonce from an earlier join | closed 1008 before accept; WARNING without the token |
| Media socket with no running edge | accepted; the edge is started from the bot id in its first message (restart recovery). Closed 1008 when the first message is missing or names no bot, the join already ended, no host is bound, or no edge starts within `EARLY_SOCKET_WAIT_SECONDS`; INFO |
| A realtime error chunk (`chunk.error`) | the generic `ERROR_MESSAGE` is posted to the meeting chat; a WARNING with the session id is logged, never the error text |
| A second media socket for a live call | the older one is closed (1000) and replaced |
| Attendee refuses `join` (bad URL, duplicate bot, auth) | `httpx.HTTPStatusError` to the caller with Attendee's body |
| Reserved key in `join(**options)` | `ValueError` naming each key and its reason; nothing sent |
| `send_chat` / `leave` HTTP failure | raised to user code from `send_chat`; logged for background posts; `leave()` logs and stops the edge regardless |
| Broker slow: staging queue full | frame dropped, WARNING (copied LiveKit behaviour) |
| Socket writer stalled: outbox full | newest message dropped by `_MediaLink`; one WARNING per stall, the drop count logged when it drains |
| `on_utterance` raises, or a `transcript.update` is re-sent | logged and the edge keeps running; a re-sent delivery is dropped at DEBUG |
| `on_meeting_ended` raises or runs past `MEETING_ENDED_HOOK_TIMEOUT_SECONDS` | logged (exception, or WARNING for the timeout); the release continues |
| Process shutdown while a meeting runs | `stop()` without a reason: `on_meeting_ended` is not called |
| Joined webhook whose metadata has no `ak_media_nonce` | ignored, WARNING; no edge starts |
| A user hook raises (`on_input_transcript`, `on_participant_joined`, ...) | logged with the session id; the edge keeps running |
| `prompt()` before the edge started, or while it is ending | dropped, WARNING |
| No media socket for `MEDIA_RECONNECT_GRACE_SECONDS` | `leave()`, then the edge stops; end-of-session control sent once |
| A duplicate chat webhook | dropped by the transport's dedup on `attendee:attendee-chat-<id>` where the transport de-duplicates |

**Logging of the media token.** The token rides in the media URL's query string, and uvicorn logs the path with its
query string on every websocket accept and refusal (`uvicorn/protocols/websockets/websockets_impl.py:280-310`, through
the `uvicorn.error` logger). The design limits what a logged token is worth: it is bound to one `join` (the nonce),
refused once this process saw that join end (its stop webhook, or its edge closing the socket as the bot leaves) and while an
edge of another join runs, and a takeover attempt closes the older socket, which shows in the logs. It is not limited to its
edge's lifetime: with no edge running, a valid token starts one through recovery (`_recover_edge`) when Attendee reports the bot
it names as this join's (the metadata's session id and nonce) and in a state that has not ended (`_bot_serves_join`), the
waiting room included. After a restart the end records are gone and that Attendee check is the only one.
AK ships `AttendeeLifecycleAdapter.mask_media_token(logger)`, which installs the private `_MediaTokenLogFilter` once (tested
in `tests/test_attendee_lifecycle_adapter.py`), a `logging.Filter` that masks `token=` and `nonce=` on the media path while keeping `record.args` a tuple (uvicorn's formatters
unpack it). The adapter does not install it: it changes a logger the server owns, AK installs no filter anywhere else, and
`extend_router` can run more than once. An application calls it for `uvicorn.error` (one line, in the example's `server.py`).

**Concurrency contract.** See §5, Thread ownership. `AttendeeLifecycleAdapter._live` is guarded by a
`threading.Lock`. `_AttendeeClient` holds no shared connection. Every hand-off between threads is a
`call_soon_threadsafe` onto the owning loop.

**Per-operation cost.** Each outbound audio delta: one `call_soon_threadsafe` and one `send_text`. Each inbound media
message: one `call_soon_threadsafe`. Each finished turn: one HTTPS request to Attendee, on the edge's loop, never on
the Response Handler thread. Each webhook: one re-serialization of the body. Every meeting's audio passes through the
API server's event loop (a connect-in platform cannot avoid it; LiveKit's media stays on the edge's loop), so a REST
route that blocks that loop stalls every call; the docs say so.

**Open items for the live test** (not design questions):

- Whether Attendee echoes the bot's own chat messages, and under which `sender_uuid`; the text filter becomes a uuid
  check if the bot has a stable one.
- Whether the `realtime_audio.mixed` stream leaves out the bot's own voice. If not, the model hears itself; the fix is
  Attendee-side, not in the edge.

## Testing

New files (pytest, `pytest-asyncio`, no network; Attendee's REST API through `httpx.MockTransport`, webhooks and the
socket through FastAPI's `TestClient` over a router from
`EdgeLifecycleRESTRequestHandler(AttendeeLifecycleAdapter(...)).get_router()`):

- **No fixtures folder and no shared harness.** Each test file builds the messages it feeds with private helpers
  (`_delivery`, `_state_change`, `_chat`, `_participant_event`, `_utterance`, `_mixed_audio`), shaped after Attendee
  v1.105.3's own payload builders (`bots/serializers.py`, `bots/webhook_payloads.py`, `docs/realtime_audio.md`) with one
  comment citing the version and commit, as `tests/test_whatsapp_integration.py` (`_message`) and
  `tests/test_livekit_edge_adapter.py` (`_edge`) do. Only `conftest.py` is shared.

- **`tests/test_attendee_lifecycle_adapter.py`, the REST client**: the three requests (path, `Token` header, body, `specific_user` with
  `to_user_uuid`), a 4xx raised with Attendee's body, the timeout passed, and one client used from two event loops.
- **`tests/test_attendee_lifecycle_adapter.py`**
  - Construction: each missing field named; config and `SecretManager` fallbacks; `http://` public URL and a
    non-base64 secret refused; the media key differs from the webhook key.
  - Signature: a body signed with Attendee's own `sign_payload` (copied from `docs/webhooks.md` into the test) is
    accepted; a changed body, a wrong secret and a missing header are 401; key order does not matter.
  - State mapping: every `START_STATES` member starts and records bot id and nonce, every `STOP_STATES` member stops,
    other states do nothing; a webhook without `ak_session_id` does nothing even when correctly signed.
  - In-call events: delivered to a registered `AttendeeEdgeAdapter`, dropped with no edge, ignored for a
    non-Attendee edge under the same session id.
  - Media socket: the route exists only through `extend_router`; a good token attaches and routes both ways; a wrong
    token and a nonce from an earlier join close 1008 before accept; **restart mid-call**: a socket with a valid token and no
    edge starts the edge from the `bot_id` in its first message (also when it beats the joined webhook), the first message is
    heard, and it is refused when the first message names no bot, nothing arrives, the join's end was seen, or no host is bound;
    a second socket closes the first; a disconnect detaches without stopping the edge.
  - `join`: the exact body (metadata with session id and nonce, deduplication key, webhook URL and triggers, `wss://`
    media URL with nonce and token, `sample_rate` 24000, options untouched), a fresh nonce per call, reserved keys
    refused with nothing sent; `session_id_for` for Meet, Zoom (query dropped) and Teams links.
- **`tests/test_attendee_edge_adapter.py`** (an `_edge()` helper like `test_livekit_edge_adapter.py:117`, a recording
  producer like its `_Producer`):
  - Inbound: batching and pass-through at 0, tail flushed on detach, a wrong sample rate dropped with one warning;
    audio staged as `meeting` with the session namespace, and through the real `IntegrationProducer` a
    `realtime:attendee` principal a `provider:realtime:attendee` grant matches; chat staged with `sender_uuid` and
    `request_id` `attendee-chat-<id>`, own texts skipped, an `only_bot` message (and an unknown `to` value) sent to
    `on_private_chat` and not staged; the full staging queue dropping with a warning; a full outbox dropping on the
    link's loop with one warning per stall.
  - Audio alignment: 250 ms deltas are sent as messages that are each a multiple of 4800 bytes with nothing lost; a
    remainder is carried into the next delta in order; the last remainder is padded with silence at the end of the turn; an
    interrupt and an error drop the carry. An error chunk posts only `ERROR_MESSAGE` and logs a WARNING without the error text.
  - Outbound: an `audio_delta` of one piece becomes one `realtime_audio.bot_output` message; `interrupt` clears the outbox and
    suppresses the turn's chat post; `done` schedules the chat post on the edge's loop and returns without awaiting
    it (a client that blocks does not block `deliver_chunk`); an overridden `publish_transcript` posts nothing;
    `deliver_error` posts; no link drops audio.
  - What was said / prompt: an `input_transcript` chunk delivered on another thread reaches `on_input_transcript`
    on the edge's loop and `deliver_chunk` does not wait for it; a raising override is logged; `prompt()` from
    another thread stages one `AgentRequestText` as `meeting` with the session namespace, and is dropped with a
    warning before `start()` and while ending; a name-called subclass (the docs pattern) prompts on "hey Max" and not on a
    sentence without the name.
  - Lifecycle: the opening staged once, on the first attach, as `meeting`, and not at all for `None`; meeting events
    reach the hook methods on the edge's loop and a raising hook is logged; the watchdog calls `leave()` after the
    grace (set the constant small, as `test_integration_edge_lifecycle.py:356` sets `GRACEFUL_STOP_TIMEOUT_SECONDS`)
    and a reattach in time keeps the call; `leave()` from another thread stops the edge, also when the request fails;
    the end-of-session control is sent once.
- **`tests/test_integration_edge_lifecycle.py`** (existing): the `_Lifecycle` fake's router has only the webhook
  route; a subclass overriding `extend_router` gets its route mounted once, after the webhook; the host binds a start
  function (`bind_host`) that starts an edge like a start event and honours `should_start`.
- **`tests/test_integration_adapter_base_imports.py`** (new): in a subprocess,
  `import agentkernel.integration.adapter.base` leaves `fastapi` out of `sys.modules` (the `test_aws_lazy_exports.py`
  pattern).
- **`tests/test_secret_consumers.py`** (existing): rows for `attendee.api_key` and `attendee.webhook_secret`, beside
  the LiveKit rows (`:179-191`).
- **`tests/test_packaging_extras.py`** (existing): the `attendee` extra ships `httpx` and `fastapi`.
- **`tests/test_config.py`** (existing): the `attendee` block's defaults, YAML and `AK_ATTENDEE__*` env binding.

- **Part A hooks (§9)**, with a `transcript.update` builder (shaped after `utterance_webhook_payload` and the `docs/webhooks.md`
  payload) and a `leaving` state builder (`leave_requested`, sub type `user_requested`), in the existing files:
  - `tests/test_attendee_lifecycle_adapter.py`: `transcript.update` is in the `join()` triggers; it reaches the live edge with its
    delivery id and starts nothing; every `STOP_STATES` webhook calls `mark_meeting_over` on a live edge with `data.event_type` (and
    `new_state` when absent) before returning the stop event; a stop webhook with no edge, or for another platform's edge, calls
    nothing.
  - `tests/test_attendee_edge_adapter.py`: `on_utterance` receives the payload on the edge's loop; a raising override is logged and the
    edge keeps running; a re-sent delivery id is dropped; a null transcription still calls the hook. `on_meeting_ended`: called once
    for a stop webhook (reason = event_type), for `leave()` (`leave_requested`) and for the watchdog (`media_lost`, constant set
    small); not called by a plain `stop()` (shutdown); several stop-state webhooks in a row call it once; it runs before the link
    closes and before the end-of-session control; a raising hook and a hook past the timeout (constant set small) still release; both
    `stop()` and `start()` reaching it at once run it once; the hook cannot be re-entered by a second `mark_meeting_over`.
  - Through the real host: an end webhook via `EdgeLifecycleRESTRequestHandler` calls the hook with the reason; `_stop_all` (process
    shutdown) does not.

Unchanged and expected to pass as-is: `test_livekit_edge_adapter.py`, `test_livekit_lifecycle_adapter.py`,
`test_realtime_edge_path.py`, `test_principal_messaging.py`, `test_aws_lazy_exports.py`.

Run: `cd ak-py && uv run pytest tests/test_attendee_lifecycle_adapter.py
tests/test_attendee_edge_adapter.py tests/test_integration_edge_lifecycle.py tests/test_integration_adapter_base_imports.py
tests/test_secret_consumers.py tests/test_packaging_extras.py tests/test_config.py`, then the full `uv run pytest`.

**Live check (manual, before the docs say "supported"):** the `examples/api/attendee-voice/google-meet/` stack (and the notes use case's stack) against a real
Google Meet with a signed-in bot account on the invite: lobby skipped, greeting heard, silent while not addressed,
answers aloud when called by name, barge-in, chat in
and out, a private chat not answered aloud, a dropped socket reconnecting, `leave()`, meeting end. Record the open
items' answers in `research/meeting-bot-landscape.md`. The run uses Attendee v1.105.3. The integration ships
experimental; Zoom and Teams stay "not tested" in the docs until the same run passes on each.
