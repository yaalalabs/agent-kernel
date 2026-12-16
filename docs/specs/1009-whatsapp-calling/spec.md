# #1009: Realtime voice on WhatsApp calls (direct, no LiveKit bridge) — Implementation Spec

- **Issues:** #1009
- **Follows:** `design.md`, in review
- **Readers:** the agent that implements it, then a maintainer spot-checking.

This spec implements `design.md` for #1009: a WhatsApp Business Calling edge that answers a
user-initiated call over WebRTC with `aiortc`, feeds the caller's audio to the existing realtime
pool, and plays the agent's audio back. It adds the calling classes in a new
`integration/whatsapp/calling.py`, adds a `whatsapp-calling` optional dependency extra, and adds an
example, docs and tests. No LiveKit room and no bridge are involved.

The design's proposed choices are carried forward:

- one live call = one session = one edge, keyed by the WhatsApp call id;
- `opening_prompt()` matches LiveKit: a short greeting by default, overridable or disabled by
  returning `None`, and staged only after `accept`;
- a `calls` delivery runs the call handler and then still runs the text path, so a mixed
  `messages` + `calls` delivery loses neither half;
- `_WhatsAppCallingClient` subclasses the existing text client instead of copying it;
- TURN credentials may be inline or resolved through `SecretManager` via `credential_key`;
- no new call-ended user hook; the existing session-end path is enough;
- `WhatsAppWebhookRESTRequestHandler` declares `serverless_compatible = False`, and the Lambda
  host refuses it at startup;
- in `execution.mode: realtime` the handler acknowledges text deliveries without enqueuing them.

## Design

### Module and public surface

```text
ak-py/src/agentkernel/
  whatsapp.py               delegates to integration/whatsapp's lazy __getattr__ (as aws.py does)
  api/handler.py            RESTRequestHandler declares serverless_compatible = True
  integration/whatsapp/
    adapter.py              unchanged: text adapters and _WhatsAppClient
    calling.py              new: all call code below
    __init__.py             exports the text adapters, and the calling classes lazily
ak-py/tests/
  test_whatsapp_calling.py  new
examples/api/whatsapp-voice/
  server.py, config.yaml, pyproject.toml, README.md, build.sh   new
```

`calling.py` holds:

- `_WhatsAppCallingClient(_WhatsAppClient)` — the Calling API HTTP calls, on the text client's
  inherited configuration;
- `_PendingCall` — the connect payload held between `parse` and `create_edge`;
- `WhatsAppCallingEdgeAdapter(StatefulEdgeAdapter)` — one call's queue/media bridge and
  `opening_prompt()` hook;
- `_CallMedia` — top-level: one `RTCPeerConnection`, its tracks and its resampling;
- `_OutboundAudioTrack(MediaStreamTrack)` — the 48 kHz track aiortc sends;
- `WhatsAppCallingLifecycleAdapter(EdgeLifecycleAdapter)` — verify and map `connect`/`terminate`;
- `WhatsAppWebhookRESTRequestHandler(WebhookRESTRequestHandler)` — the shared-path dispatcher.

It also gains one module-level function, `_filter_sdp_fingerprints(sdp: str) -> str`.
It is a pure, stateless string transform, kept module-level so the SDP rule has one home and can be
tested without constructing a peer connection.

`__all__` is `["WhatsAppCallingEdgeAdapter", "WhatsAppCallingLifecycleAdapter", "WhatsAppWebhookRESTRequestHandler"]`.

`integration/whatsapp/__init__.py` imports the text adapters from `adapter.py` directly and the
three calling classes lazily: a `_LAZY_EXPORTS` map and a module `__getattr__` that imports
`.calling` inside `require_extra("whatsapp-calling", "WhatsApp calling")`, the pattern of
`realtime/__init__.py`. `__all__` lists all five names. `agentkernel/whatsapp.py` sets `__all__`
from it and delegates `__getattr__` to it, as `agentkernel/aws.py` does; a star import would load
every lazy name.

`calling.py` imports `aiortc` and `av` at module level: `_OutboundAudioTrack` subclasses
`MediaStreamTrack`, so the import cannot be deferred past class definition. `adapter.py` does not
import them, so a text-only deployment (the `whatsapp` extra: `httpx`, `fastapi`) never loads them.
The `whatsapp-calling` extra adds `aiortc` and `av`; without them, reading a calling class raises
the `require_extra` `ImportError` that names the extra.

### `_WhatsAppCallingClient`

Subclasses `_WhatsAppClient` (`integration/whatsapp/adapter.py:22`) instead of copying its
configuration and secret loading:

```python
class _WhatsAppCallingClient(_WhatsAppClient):
    API_TIMEOUT_SECONDS = 5.0

    def __init__(self) -> None: ...
    async def pre_accept(self, call_id: str, answer_sdp: str) -> None: ...
    async def accept(self, call_id: str, answer_sdp: str) -> None: ...
    async def terminate(self, call_id: str) -> None: ...
```

- `super().__init__()` resolves `access_token`, `phone_number_id`, `verify_token`, `app_secret`,
  `_base_url` and `_headers` exactly as the text client does. The calling client adds only the
  Calling API methods and the requirement that `app_secret` is non-empty.
- A missing `app_secret` raises `ValueError` naming `whatsapp.app_secret` through
  `SecretManager.describe`, in the same shape as `_WhatsAppClient`'s
  `Incomplete WhatsApp configuration` error. `access_token`, `phone_number_id` and `verify_token`
  are validated by the inherited constructor.
- `verify_token` is inherited because the text client requires it; the text adapter still owns the
  GET handshake.

Each method posts to `{_base_url}/{_phone_number_id}/calls` with the inherited `_headers()`
(`Authorization: Bearer <access_token>` and `Content-Type: application/json`), using a fresh
`httpx.AsyncClient(timeout=API_TIMEOUT_SECONDS)` per call:

```json
// pre_accept and accept
{
  "messaging_product": "whatsapp",
  "call_id": "<call id>",
  "action": "pre_accept" | "accept",
  "session": {"sdp_type": "answer", "sdp": "<answer SDP>"}
}

// terminate
{
  "messaging_product": "whatsapp",
  "call_id": "<call id>",
  "action": "terminate"
}
```

`pre_accept` and `accept` receive the same answer string from the edge; the client never edits or
re-negotiates it. `raise_for_status()` is called on every response; a 2xx body with
`"success": false` is treated as a failure. Errors propagate to the edge, which logs and releases.

### `_PendingCall`

```python
@dataclass
class _PendingCall:
    call_id: str
    offer_sdp: str
    user_id: str | None
    namespace: str | None
    created_at: float
```

`created_at` is `time.monotonic()` and lets `parse` discard entries older than
`PENDING_CALL_TTL_SECONDS = 120.0`. This matters because a duplicate `connect` for a live call is
ignored by `EdgeLifecycleRESTRequestHandler._start` (`integration/adapter/lifecycle.py:175`) and
would otherwise leave an unused pending entry forever.

### `WhatsAppCallingLifecycleAdapter`

```python
class WhatsAppCallingLifecycleAdapter(EdgeLifecycleAdapter):
    name = "whatsapp"
    webhook_path = BUILTIN_WEBHOOK_ROUTES["whatsapp"].webhook_path  # /whatsapp/webhook
    PENDING_CALL_TTL_SECONDS = 120.0

    def __init__(self) -> None: ...
    async def parse(self, raw: Any) -> EdgeLifecycleEvent | None: ...
    def create_edge(self, session_id: str) -> WhatsAppCallingEdgeAdapter: ...
```

- `__init__` constructs one `_WhatsAppCallingClient`, so missing `access_token`,
  `phone_number_id`, `verify_token` or `app_secret` fails at handler construction. It keeps a
  `threading.Lock` around the pending map and a timestamped `_terminated` map used to skip a
  redundant `terminate` call after a user hang-up.
- `parse` first calls `verify_signature(raw, self._client.app_secret)`
  (`integration/adapter/meta.py:19`). Because `app_secret` is required at construction, the
  signature is always checked; a bad or missing signature raises the existing 403.
- It reads `await raw.json()` and ignores a body whose `object` is not
  `whatsapp_business_account`.
- It walks `entry[].changes[]` and only considers `change["field"] == "calls"`. For each change it
  reads `value.calls[]`; `value.contacts[0]` and `value.metadata.phone_number_id` are optional.
- It purges pending entries older than `PENDING_CALL_TTL_SECONDS` on every parse, and purges
  `_terminated` entries on the same TTL.
- For each call, in order, it handles the first supported event and logs/ignores the rest:
  - `event == "connect"`:
    - accept `direction` absent or `"USER_INITIATED"`; reject `"BUSINESS_INITIATED"` with a
      warning (Meta's connect examples omit `direction`);
    - require `session.sdp_type == "offer"` and a non-empty `session.sdp`; otherwise log and
      ignore;
    - resolve `user_id` as `call.from` (phone), then `call.from_user_id` (BSUID), then
      `contacts[0].user_id` (BSUID), then `contacts[0].wa_id`, else `None`. Phone first matches
      the text adapter, so a policy keyed on the phone works in both surfaces;
    - resolve `namespace` as `value.metadata.phone_number_id`, else the client's
      `phone_number_id`;
    - store `_PendingCall` under `call.id` and return
      `EdgeLifecycleEvent(session_id=call.id, start=True)`.
  - `event == "terminate"`: store `call.id` in `_terminated` and return
    `EdgeLifecycleEvent(session_id=call.id, start=False)`. Meta says a user hang-up needs no
    `terminate` call from the business.
  - any other event: log at debug and return `None`.
- A malformed payload, a missing call id, a missing offer or an unsupported event returns `None`;
  it never raises for a delivery that is merely irrelevant.
- `create_edge(call_id)` pops the pending call under the lock. If none is present, it logs an
  error and returns a `WhatsAppCallingEdgeAdapter` with `offer_sdp=""`; that edge's `start()`
  returns at once. This is an invariant failure, not a normal path: it must not become an HTTP
  500 that Meta retries. Otherwise it returns
  `WhatsAppCallingEdgeAdapter(session_id=call_id, offer_sdp=..., user_id=..., namespace=..., client=self._client, terminated_calls=self._terminated)`.
- The edge reads `terminated_calls` when it releases; a call id in that map means the user hung up
  and `terminate` is skipped.
- `should_start` stays inherited (every call gets an edge). `ending` stays the base default
  (`False`): a WhatsApp call id never comes back, so a duplicate start during teardown must not
  schedule a new edge for a dead call.

### `WhatsAppWebhookRESTRequestHandler`

```python
class WhatsAppWebhookRESTRequestHandler(WebhookRESTRequestHandler):
    serverless_compatible = False

    def __init__(self, producer: IntegrationProducer | None = None) -> None: ...
    async def handle(self, request: Request) -> Any: ...
```

- `__init__` calls `super().__init__(WhatsAppInboundAdapter(), producer=producer)`, so the normal
  text path (verify, parse, acknowledge, enqueue, challenge) is reused unchanged.
- It also owns `self._calling = EdgeLifecycleRESTRequestHandler(WhatsAppCallingLifecycleAdapter())`.
  Only `self._calling.handle` is used; its router is never mounted.
- `get_router` and `challenge` are inherited from `WebhookRESTRequestHandler`
  (`integration/adapter/webhook.py:15`). The mounted routes are still the existing POST and GET
  `/whatsapp/webhook` routes.
- `handle` reads `await request.body()` once, parses JSON defensively, and checks every
  `entry[].changes[].field` for `"calls"`:
  - if found, `await self._calling.handle(request)` first; a signature failure propagates before
    the text path runs;
  - then, when `self._answers_text`, `return await super().handle(request)`, so a mixed
    `messages` + `calls` delivery is served by both handlers. The text parser ignores `calls`
    changes; the call parser ignores everything else;
  - otherwise `await self.adapter.verify(request)`, log at debug, and return
    `self.adapter.success_response()`: nothing is enqueued.
- `__init__` sets `self._answers_text = AKConfig.get().execution.mode != ExecutionMode.REALTIME`.
  In realtime mode a text run would go to the realtime pool, open a billed model session and
  reply with audio that no live edge can carry, so the text is acknowledged but not run.
- A non-JSON body, a non-list `entry`, or a change without `field` falls through to the text path,
  which ignores or rejects it exactly as today.
- Reading the body through Starlette's cached `request.body()` means the inner text
  `verify`/`parse` and the lifecycle `verify_signature` all see the same bytes.
- The class inherits `requires_pipeline = True` and `authenticates_itself = True`.
- `serverless_compatible` is declared on `RESTRequestHandler` (`api/handler.py`) as `True`,
  beside `requires_pipeline` and `authenticates_itself`; this handler sets it to `False`, and
  `LambdaWebhookGuard` reads it. The guard adds one check after the type check:
  ```python
  if not webhook_handler.serverless_compatible:
      raise AKConfigError(
          f"{type(webhook_handler).__name__} needs a long-running process and cannot run on Lambda"
      )
  ```
  It fails at startup, because Lambda freezes the process once the request returns and cannot keep
  a call edge alive. This is the one shared deployment change; it prevents a silently broken
  Lambda deployment.

### `WhatsAppCallingEdgeAdapter`

```python
class WhatsAppCallingEdgeAdapter(StatefulEdgeAdapter):
    name = "whatsapp"
    MAX_PENDING_REQUESTS = 64
    SESSION_END_TIMEOUT_SECONDS = 2.0

    def __init__(self, session_id: str, offer_sdp: str, user_id: str | None,
                 namespace: str | None, client: _WhatsAppCallingClient,
                 terminated_calls: dict[str, float] | None = None) -> None: ...
    def opening_prompt(self, user_id: str | None) -> str | None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def deliver_chunk(self, chunk: StreamChunk, reply_context: dict[str, str]) -> None: ...
    async def deliver(self, reply: AgentReply, reply_context: dict[str, str]) -> None: ...
    async def deliver_error(self, message: str, reply_context: dict[str, str]) -> None: ...
```

- `__init__` stores the call id as `session_id`, the offer, caller identity, client and the
  shared `_terminated` map (`self._terminated_calls = terminated_calls or {}`). It reads
  `whatsapp.agent` into `self.agent` (None means the runner's
  default) and `execution.realtime.input_batch_ms` into `_input_batch_ms` and `playback_lead_ms` into
  `_playback_lead_ms`; `_input_batch_bytes`
  is `int(EDGE_SAMPLE_RATE * 2 * (_input_batch_ms / 1000))`, so 100 ms is 4800 bytes. It builds
  the `RTCIceServer` list from `whatsapp.calling.ice_servers` (see Config changes).
- `start` runs on the edge's own thread and loop:
  1. if `offer_sdp` is empty (the no-pending-call guard), log an error and return;
  2. set `_loop = asyncio.get_running_loop()`, create the stop event, call `_init_producer()`,
     and create a bounded `asyncio.Queue(maxsize=MAX_PENDING_REQUESTS)` plus the
     `_drain_requests` task;
  3. create `_CallMedia(offer_sdp, ice_servers, on_audio=self._stage_audio,
     input_batch_bytes=self._input_batch_bytes, playback_lead_ms=self._playback_lead_ms)`;
  4. `answer = await self._media.negotiate()`; return if `_stop_requested` is set;
  5. `await self._client.pre_accept(self.session_id, answer)`;
  6. `await self._media.wait_connected(timeout=10.0)`; return if `_stop_requested` is set;
  7. `await self._client.accept(self.session_id, answer)`; if `_stop_requested` is set, call
     `_terminate()` and return, because `stop()`'s terminate may have reached Meta before the
     accept;
  8. mark `_accepted = True` and call `self._media.mark_accepted()`, then
     `self._media.start()` to start reading; the outbound track is already sending silence;
  9. stage `opening_prompt(self._user_id)` if it returns a non-empty string;
  10. `await self._media.ended.wait()`;
  11. `await self._release(terminate=True)`.
  If steps 3–7 raise (before `accept`), log the failure, `await self._release(terminate=False)`,
  and return. If step 8 raises after `accept`, log, `await self._release(terminate=True)`, and
  return; the host unregisters the edge. If `_stop_requested` is already set before step 2,
  return without starting. `stop()` runs on the edge loop, so it can only interleave at an
  `await`; it has already released the call when steps 4, 6 or 7 see it.
- `opening_prompt` returns the same short hello shape as LiveKit
  (`integration/livekit/adapter.py:337`), using the caller identity when present; an edge
  subclass can override it or return `None` for no greeting. The prompt is staged only after
  `accept`, so it cannot be clipped by the pre-accept window.
- `_stage_audio(raw_pcm)` is the media callback. It batches only in `_CallMedia`; the edge simply
  calls `_stage_request(self._enqueue_audio(raw_pcm))`.
- `_stage_request` is the same shape as LiveKit's (`integration/livekit/adapter.py:391`): if the
  producer, queue or accepted state is missing, or `_end_sent` is set, drop; otherwise
  `put_nowait(self._enqueue(request, user_id=self._user_id, namespace=self._namespace))`. A full
  queue logs one warning and drops the frame.
- `_drain_requests` awaits the staging queue and calls
  `await asyncio.to_thread(self._producer.enqueue, self.name, inbound, Source.REALTIME)`, logging
  and continuing on failure, exactly as LiveKit does.
- `stop` is idempotent: set `_stop_requested`, set the media's ended event if present, then
  `await self._release(terminate=True)`.
- `_release(terminate: bool)` is guarded by a `_released` flag:
  - if `_accepted` and `_producer` is set and the end control has not been sent, wait up to
    `SESSION_END_TIMEOUT_SECONDS` for `_pending.join()`; if it times out, skip the end control so
    it cannot overtake staged input. Otherwise enqueue `_enqueue_end()` through
    `asyncio.to_thread` with the same timeout, logging a warning on failure. This mirrors
    `LiveKitEdgeAdapter._send_session_end` (`integration/livekit/adapter.py:260`).
  - cancel `_drain_task` and close `_media` (idempotent).
  - if `terminate`, `await self._terminate()`: unless `self.session_id` is in
    `self._terminated_calls`, best-effort `await self._client.terminate(self.session_id)`. A user hang-up already recorded by the
    lifecycle skips the call; a failure is logged at debug and never raised.
- `ending` is not overridden. The base returns `False`, so a duplicate `connect` during teardown
  is ignored rather than queued as a restart for a call id that will never return.
- `deliver_chunk` runs on the Response Handler thread
  (`pipeline/response_handler.py:201`):
  - `chunk.error`: log the error; do not write text into a voice call.
  - `event.type == "audio_delta"`: base64-decode `event.content`; if non-empty and the loop and
    media exist, `self._loop.call_soon_threadsafe(self._media.write_pcm, pcm)`.
  - `event.type == "interrupt"`: log and
    `self._loop.call_soon_threadsafe(self._media.clear_playback)`.
  - `event.type in ("text_delta", "agent_changed", "input_transcript")`: log only.
  - `chunk.done`: no-op.
  - a closed or missing loop logs at debug and drops the write.
- `deliver` and `deliver_error` are async log-only no-ops; a call has no text surface for them.
  `deliver_error` logs at error level.

### `_CallMedia`

```python
class _CallMedia:
    INBOUND_SAMPLE_RATE = 48000
    OUTBOUND_SAMPLE_RATE = 48000
    FRAME_SECONDS = 0.02
    FRAME_SAMPLES = 960
    FRAME_BYTES = 1920
    MAX_PENDING_OUTBOUND_FRAMES = 50
    ICE_GATHER_TIMEOUT_SECONDS = 10.0
    DISCONNECTED_GRACE_SECONDS = 5.0

    def __init__(self, offer_sdp: str, ice_servers: list[RTCIceServer],
                 on_audio: Callable[[bytes], None], input_batch_bytes: int,
                 playback_lead_ms: int = 0) -> None: ...
    async def negotiate(self) -> str: ...
    async def wait_connected(self, timeout: float = 10.0) -> None: ...
    def mark_accepted(self) -> None: ...
    def start(self) -> None: ...
    def write_pcm(self, pcm16_24k: bytes) -> None: ...
    def clear_playback(self) -> None: ...
    def end(self, reason: str) -> None: ...
    async def close(self) -> None: ...
```

All loop-bound primitives (`RTCPeerConnection`, `asyncio.Event`, queues) are created in
`negotiate`/`start`, which run on the edge loop; `__init__` only stores plain values. This avoids
binding a queue or event to the FastAPI loop that built the edge.

- `negotiate`:
  - build `RTCPeerConnection(RTCConfiguration(iceServers=...))`;
  - register `track`, `connectionstatechange` and `icegatheringstatechange` handlers;
  - `await pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))`;
  - create the outbound track and `pc.addTrack(self._outbound_track)` before creating the
    answer, so the answer is `sendrecv`;
  - `answer = await pc.createAnswer()`, `await pc.setLocalDescription(answer)`;
  - wait for `iceGatheringState == "complete"`, checking the current state first, with a 10 s
    timeout. On timeout, log a warning; if `localDescription` has at least one `a=candidate`, use
    it, otherwise raise `RuntimeError("ICE gathering produced no candidates")`;
  - return `_filter_sdp_fingerprints(pc.localDescription.sdp)`.
- `wait_connected(timeout)` waits on a `connected` event set by `connectionstatechange` when the
  state reaches `connected`; it raises `TimeoutError` after `timeout` seconds. The edge calls it
  after `pre_accept` and before `accept`, matching Meta's "once the WebRTC connection is made,
  accept" rule.
- `mark_accepted()` sets the flag the outbound track reads. Before it is set, `recv` returns
  silence even if agent audio is queued.
- `_filter_sdp_fingerprints` keeps every line except those starting with
  `a=fingerprint:sha-384` or `a=fingerprint:sha-512`; it preserves line order and CRLF endings.
  SHA-256 lines are untouched. Meta's sample SDPs use SHA-256; the filter follows the Pipecat
  reference, not a quoted Meta rule (`research/whatsapp-calling-api.md` §3-4).
- `_CallMedia` only crosses 48 kHz ↔ 24 kHz. It never converts model rates: the realtime
  connection resamples edge 24k to the model input rate and model output to edge 24k
  (`realtime/connection.py:535`, `:684`).
- `start` marks `_started`; if the remote track already arrived, create `_read_inbound`. A track
  that arrives later is started by the `track` handler. A non-audio track is stopped and ignored.
- `_read_inbound`:
  - `while True: frame = await track.recv()`;
  - resample 48 kHz to `EDGE_SAMPLE_RATE` with
    `av.AudioResampler(format="s16", layout="mono", rate=EDGE_SAMPLE_RATE)`;
  - append each resampled frame's `to_bytes()` to a buffer;
  - if `input_batch_bytes == 0`, call `on_audio` per frame; otherwise call it whenever the buffer
    reaches `input_batch_bytes` and clear the buffer;
  - on track end, flush the remaining buffer and call `end("inbound track ended")`;
  - re-raise `asyncio.CancelledError`; log other exceptions and `end`.
- `write_pcm` (called on the edge loop):
  - create a 24 kHz `av.AudioFrame(format="s16", layout="mono", samples=len(pcm)//2)`, set
    `sample_rate = EDGE_SAMPLE_RATE`, copy `pcm` into `planes[0]`;
  - resample to 48 kHz with
    `av.AudioResampler(format="s16", layout="mono", rate=OUTBOUND_SAMPLE_RATE)`;
  - append the resampled bytes to `_outbound_buffer` and emit 1920-byte frames into the outbound
    track's queue while at least one full frame is buffered;
  - the outbound queue's size is `MAX_PENDING_OUTBOUND_FRAMES` (1 s) plus
    `ceil(playback_lead_ms / 20)` frames, because the pool paces output up to the lead ahead of
    real time;
  - if the queue is full, stop and keep the remaining bytes in `_outbound_buffer` with a warning;
    the next write moves them on, so no frame is dropped.
- `_OutboundAudioTrack.recv` always returns a 1920-byte frame every 20 ms. It dequeues a queued
  frame when one is available and the call is accepted; otherwise it builds a silent frame. It
  paces against one monotonic deadline initialized on the first `recv`, sleeps only until that
  deadline, and advances the deadline by `FRAME_SECONDS`; it never sleeps 20 ms after producing a
  frame, so silence keeps the RTP timeline moving and frames do not drift. It sets `pts` and
  `time_base = Fraction(1, OUTBOUND_SAMPLE_RATE)`. A closed track raises `MediaStreamError`;
  cancellation propagates.
- `clear_playback` drains the outbound queue, clears `_outbound_buffer`, and recreates the
  outbound resampler so buffered resampler state cannot replay after a barge-in. Audio already
  handed to aiortc cannot be recalled.
- `end(reason)` is idempotent: log the reason and set `ended`.
- `connectionstatechange`:
  - `connected` → set the `connected` event;
  - `failed` or `closed` → `end("connection failed/closed")`;
  - `disconnected` → start a 5 s timer task; if the state becomes `connected` first, cancel it;
    when the timer fires, `end("disconnected")`.
- `close` is idempotent: set `_closed`, cancel the read and disconnect-timer tasks, stop the
  outbound track, clear queues, and call `pc.close()`. It never raises for an already-closed
  connection.

## Consumer changes

- `integration/whatsapp/adapter.py` is not modified. `WhatsAppInboundAdapter`,
  `WhatsAppOutboundAdapter` and `_WhatsAppClient` keep their behavior and signatures.
- Existing text deployments keep working unchanged with
  `WebhookRESTRequestHandler(WhatsAppInboundAdapter())`. A deployment that wants calls changes
  only the hosting line to `WhatsAppWebhookRESTRequestHandler()`.
- The existing POST and GET `/whatsapp/webhook` routes are unchanged; the dispatcher adds no
  route.
- `integration/adapter/`, `realtime/`, `pipeline/`, `integration/livekit/` and
  `StatefulEdgeRegistry` are not modified. The realtime pool and Response Handler routing are
  unchanged.
- `integration/whatsapp/calling.py` is new and `__init__.py` exports its classes lazily, so
  importing the WhatsApp text adapters does not load `aiortc`/`av`. `ak-py/pyproject.toml` adds the
  `whatsapp-calling` extra (`aiortc`, `av`, `httpx`, `fastapi`); the `whatsapp` extra is unchanged.
- `api/handler.py` declares `serverless_compatible: bool = True` on `RESTRequestHandler`.
- `deployment/aws/serverless/core/webhook_host.py` gains one guard: `LambdaWebhookGuard` refuses
  a handler with `serverless_compatible = False`. No other deployment path changes.

### Example, docs and changelog

- New `examples/api/whatsapp-voice/`: `server.py` mounts
  `WhatsAppWebhookRESTRequestHandler` with a `RealtimeAgent`; `config.yaml` sets
  `execution.mode: realtime` and `whatsapp.agent`; `pyproject.toml` depends on
  `agentkernel[api,openai,whatsapp-calling]`; `README.md` covers the full Meta setup:
  `POST /{phone_number_id}/settings` with `calling.status: "ENABLED"`, the 2,000-recipient
  messaging limit, the `calls` field subscription, the shared callback URL, `call_hours` blocking
  calls outside configured hours, no calling webhooks while SIP is enabled, settings taking up
  to 7 days to reach WhatsApp clients, public UDP/TURN, and the Lambda limitation. It also covers
  the `/{waba_id}/subscribed_apps` check, the test number's exemption from the 2,000-recipient
  limit, calling from the mobile app, the voice-only process, and audio quality
  (`execution.realtime.playback_lead_ms: 250` in `config.yaml`, and hosts with down bridge
  interfaces).
- `docs/docs/integrations/whatsapp.md` gains a "Voice calls" section with the same setup and
  limits; `docs/docs/core-concepts/configuration.md` documents `whatsapp.calling`;
  `docs/docs/whats-new.md` gets one entry.
- `changelog.d/1009.added.md` records the user-visible change.
- The docs/skills sync pass checks the hard-coded integration inventories and the WhatsApp
  package README; WhatsApp is already listed, so no new integration name is expected.

## Config changes

In `ak-py/src/agentkernel/core/config.py`:

```python
class _IceServerConfig(BaseModel):
    urls: list[str] = Field(description="STUN/TURN URLs for the WhatsApp call peer connection")
    username: str = Field(default="", description="TURN username, when the server needs one")
    credential: str = Field(default="", description="TURN credential, when it is safe to keep inline")
    credential_key: str = Field(
        default="",
        description="Secret key holding the TURN credential when credential is empty, resolved through SecretManager",
    )


class _WhatsAppCallingConfig(BaseModel):
    ice_servers: list[_IceServerConfig] = Field(
        default_factory=lambda: [_IceServerConfig(urls=["stun:stun.l.google.com:19302"])],
        description="ICE servers for the WhatsApp WebRTC call edge; defaults to Google STUN",
    )
```

`_WhatsAppConfig` gains one field:

```python
calling: _WhatsAppCallingConfig = Field(
    default_factory=_WhatsAppCallingConfig,
    description="WhatsApp Business Calling (realtime voice) settings",
)
```

- The existing fields `whatsapp.agent`, `access_token`, `access_token_key`,
  `phone_number_id`, `app_secret`, `app_secret_key` and `api_version` are reused unchanged
  (`core/config.py:217`). `whatsapp.agent` names the realtime agent that answers calls. A process
  that mounts the calling handler runs in realtime mode and is voice only: it acknowledges text
  without enqueuing it, and text is served by a separate non-realtime process (#1100).
- `ice_servers` is the only new setting because no existing `AKConfig` model expresses ICE servers
  or TURN credentials. STUN/TURN cannot be derived from the WhatsApp message settings.
- The default is Google STUN, matching the Pipecat reference and the research note.
- `credential_key` is read through `SecretManager.current().get(key, default="")` only when
  `credential` is empty. A username with no resolvable credential logs a warning and is passed
  without a credential; the TURN server will reject it.
- An empty `ice_servers` list is accepted and disables STUN/TURN; this is only useful when the host
  has a directly reachable candidate.
- There is no `enabled` flag. Mounting `WhatsAppWebhookRESTRequestHandler` is the enable switch,
  as hosting an adapter is for every other integration.
- Existing YAML and `AK_*` environment variables stay valid. A deployment that does not add the
  `calling` block gets the STUN default. `AK_WHATSAPP__CALLING__ICE_SERVERS` accepts the usual JSON
  list form.
- A deployment that does not need calls keeps the old handler and never constructs the calling
  client. A deployment that mounts the new handler must set `whatsapp.app_secret`, because the
  lifecycle adapter refuses to start calls whose webhooks it cannot verify.

## Behavioural changes

1. **New hosting path for calls.** `WhatsAppWebhookRESTRequestHandler` routes a delivery whose
   changes include `field: "calls"` through the call lifecycle handler, then always runs the
   existing text path. This is intentional and is the only way to share Meta's single callback
   URL.
2. **Mixed deliveries are served by both paths.** If one delivery contains both `messages` and
   `calls`, the call handler runs first and the text handler still runs; neither half is dropped.
   Each parser ignores the other's changes.
3. **Call sessions use the call id.** A call's `session_id` is `calls[0].id`, not the caller's
   phone number. Concurrent calls from the same caller therefore do not collide. Text sessions
   still use the sender's phone number (`integration/whatsapp/adapter.py:222`).
4. **Call principal is `realtime:whatsapp`.** The producer receives `Source.REALTIME` and the
   caller's phone first (then BSUID) as `user_id`, with the business phone-number id as
   `namespace`, matching the text adapter's phone-first identity and the LiveKit edge's principal
   shape.
5. **Default opening greeting.** The edge sends a short `opening_prompt()` after `accept`, like
   LiveKit; a subclass can override it or return `None` for no greeting.
6. **Call end closes the realtime session.** `_release` enqueues the existing end-of-session
   control once, behind staged input, so the pool closes the session immediately rather than
   waiting for idle eviction. This mirrors `LiveKitEdgeAdapter._send_session_end`.
7. **New `whatsapp.calling` configuration block.** It has only `ice_servers`; it does not add an
   enable switch or a second agent selector.
8. **New optional dependency surface.** The existing `whatsapp` extra now also installs `aiortc`
   and `av` alongside `httpx` and `fastapi`; there is no separate `whatsapp-calling` extra.
9. **New handler requires `app_secret`.** A text-only deployment that keeps the old handler is
   unaffected; one that mounts the new handler fails at startup if `app_secret` is missing,
   because unsigned call webhooks must not start a call.
10. **Lambda refuses the handler.** `WhatsAppWebhookRESTRequestHandler.serverless_compatible` is
    `False`; `LambdaWebhookGuard` raises at startup instead of starting an edge in a frozen
    Lambda. Container/ECS/VM hosting is required.
11. **No redundant terminate after a user hang-up.** A `terminate` webhook records the call id;
    the edge skips the business `terminate` call, as Meta documents.
12. **No call-ended user hook.** The edge ends the session through the existing session-end path;
    no new hook or callback is added.

**Non-changes:** existing text adapters and their tests, the `/whatsapp/webhook` route paths,
`WebhookRESTRequestHandler`, `EdgeLifecycleRESTRequestHandler`, `StatefulEdgeAdapter`,
`StatefulEdgeRegistry`, the realtime pool, the Response Handler, LiveKit, and all Terraform. The
one shared exception is the `LambdaWebhookGuard` check for `serverless_compatible`; it is a
deployment guard, not a pipeline change.

## Error handling

| Failure | Behaviour |
| --- | --- |
| Missing `whatsapp.access_token`, `phone_number_id`, `verify_token` or `app_secret` | `_WhatsAppCallingClient.__init__` (inherited plus the app-secret check) raises `ValueError` naming the field(s); handler construction fails at startup. |
| Bad or missing `X-Hub-Signature-256` | `verify_signature` raises `HTTPException(403)`; no edge is started and nothing is enqueued. |
| Malformed / non-`calls` / business-initiated payload | Logged and ignored; `parse` returns `None`; the platform gets `{"status": "ok"}`. |
| `connect` without an offer SDP or call id | Logged and ignored; no pending call is stored. |
| Duplicate `connect` while the edge is live | The lifecycle host ignores the start; the pending entry is bounded by the 120 s TTL. `ending` stays `False`, so a duplicate during teardown does not restart a dead call. |
| `terminate` for an unknown call | The lifecycle host finds no runner and ignores it; no edge is stopped. |
| `create_edge` with no pending call | Logs an invariant error and returns an edge with an empty offer whose `start()` returns at once; no media starts and no HTTP 500 is returned to Meta. |
| ICE gathering timeout | Logs a warning and uses the gathered candidates if any; otherwise raises and the edge releases without accepting. |
| Peer connection never reaches `connected` within 10 s | Logs a timeout, closes the media, releases without terminate, and returns; no `accept` is sent. |
| `pre_accept` / `accept` HTTP failure | Logs the exception, closes the media, releases without terminate, and returns; the host unregisters the edge. |
| Media start failure after `accept` | Logs, closes the media, and releases with a best-effort `terminate`; the call is already accepted. |
| `terminate` after a user hang-up | Skipped when the call id is in the lifecycle's `_terminated` map; otherwise a failure is logged at debug and never raised. |
| Peer connection `failed` / `closed` | Media ends; the edge releases and best-effort terminates unless the terminate webhook already recorded the call. |
| `disconnected` longer than 5 s | Media ends; the edge releases and best-effort terminates unless the terminate webhook already recorded the call. |
| Inbound track ends | Remaining audio is flushed, media ends, and the edge releases. |
| Lambda host receives the handler | `LambdaWebhookGuard` raises `AKConfigError` at startup; the handler is not served. |
| Outbound audio queue full | Keeps the remaining audio in the buffer with a warning; the next write moves it on and the call continues. |
| Text delivery in realtime mode | Signature verified (403 when bad); acknowledged with the success body and not enqueued; logged at debug. |
| `stop()` during negotiation | `start()` returns after the step in flight; after `accept` it terminates again. |
| Inbound staging queue full | Drops the frame with one warning; the call continues. |
| Response Handler delivers after the edge is gone | Existing Response Handler behavior retries then reports a permanent failure; the edge is already unregistered. |
| Missing `whatsapp` extra | Importing `agentkernel.whatsapp` raises `ModuleNotFoundError` for `httpx`/`fastapi`; no silent fallback. |
| Missing `whatsapp-calling` extra | The text adapters import; reading a calling class raises an `ImportError` naming the `whatsapp-calling` extra. |

## Testing

### New `ak-py/tests/test_whatsapp_calling.py`

Use the existing WhatsApp test fixture shape (`AK_CONFIG_PATH_OVERRIDE`, `AK_WHATSAPP__*` env,
`AKConfig._reset()`, `IntegrationAdapterFactory.reset()`, `InMemoryTransport.reset()`). Patch
targets stay inside `agentkernel.integration.whatsapp.calling` so the tests do not need a real
WhatsApp account.

**Lifecycle and dispatch**

- A documented `connect` payload (with and without `direction`) becomes a start event for the
  call id; `_PendingCall` carries the offer and caller identity.
- A `terminate` payload becomes a stop event for the call id.
- A `BUSINESS_INITIATED` connect, a non-`calls` change, a missing offer and a malformed body return
  `None`.
- A valid signature passes; a bad or missing signature is a 403.
- Construction without `app_secret`, `access_token`, `phone_number_id` or `verify_token` raises
  `ValueError` naming the field.
- `create_edge` pops the pending call and builds the edge with the same offer/identity; a second
  call without a pending entry returns an edge whose `start()` is a no-op and does not raise.
- A duplicate `connect` while an edge is live does not start a second edge; the pending entry is
  purged after the TTL. A duplicate during teardown does not restart the call because `ending`
  stays `False`.
- `WhatsAppWebhookRESTRequestHandler` sends a `calls` delivery to `self._calling.handle` and then
  still runs the text path; a text delivery still enqueues through the existing path; a mixed
  delivery runs both and enqueues its message.
- In realtime mode the handler acknowledges a signed text delivery with 200 and enqueues nothing,
  still answers 403 to a bad signature, and `_answers_text` follows `execution.mode`.
- `LambdaWebhookHost(WhatsAppWebhookRESTRequestHandler())` raises `AKConfigError` at construction.
- The GET challenge still echoes `hub.challenge` through the inherited text adapter.

**Client**

- `pre_accept` and `accept` POST the documented body to
  `https://graph.facebook.com/{api_version}/{phone_number_id}/calls` with the bearer header, and
  send the same SDP string.
- `terminate` POSTs the documented body without a `session`.
- A non-2xx response raises; a `success: false` body raises.

**SDP and config**

- `_filter_sdp_fingerprints` keeps `a=fingerprint:sha-256`, drops sha-384/sha-512, preserves
  other lines and CRLF.
- `whatsapp.calling.ice_servers` defaults to Google STUN.
- `AK_WHATSAPP__CALLING__ICE_SERVERS` parses a JSON list.
- `credential_key` resolves through `SecretManager` when `credential` is empty; inline
  `credential` wins when set.

**Edge and media**

- With `_CallMedia` and `_WhatsAppCallingClient` replaced by fakes, `start` negotiates, calls
  `pre_accept`, waits for `wait_connected`, calls `accept` with the same answer, marks the media
  accepted, starts the reader, stages the default greeting, then waits for media end.
  `accept` is never called before the connection wait succeeds, and `media.start` plus the
  greeting are never called before `accept` returns.
- A `pre_accept` failure or a connection-wait timeout closes the media, does not call `accept` or
  `terminate`, and returns. A media-start failure after `accept` releases with `terminate`.
- `opening_prompt` returns a non-empty default; overriding it to return `None` stages no greeting.
- `deliver_chunk` schedules `write_pcm` for `audio_delta`, schedules `clear_playback` for
  `interrupt`, and ignores `text_delta`, `agent_changed`, `input_transcript` and `done`.
- `stop` closes the media, sends the end-of-session control once, cancels the drain task, and
  best-effort terminates; a second `stop` is a no-op. After a terminate webhook, `terminate` is
  not called; a failure is logged at debug.
- A `stop` during the connection wait never calls `accept`; a `stop` during `accept` calls
  `terminate` again once `accept` returns, and the edge is never marked accepted.
- Inbound batching sends 4800-byte requests at the default 100 ms, passes each frame when
  `input_batch_ms` is 0, and flushes the remainder on track end.
- Outbound `write_pcm` resamples 24 kHz to 48 kHz and emits 1920-byte frames; the queue holds
  `playback_lead_ms` plus 1 s, and a full queue keeps the remaining audio for the next write.
- `_OutboundAudioTrack.recv` returns a silence frame every 20 ms when the queue is empty and
  before `mark_accepted`; its deadline advances by 20 ms rather than sleeping after each frame.
- Media ends on `failed`/`closed`, on `disconnected` after 5 s, and on inbound track end.

### Existing tests

- `ak-py/tests/test_whatsapp_integration.py` must pass unchanged; it proves the text adapters and
  their route still behave as before.
- `ak-py/tests/test_integration_webhook_handler.py` and
  `ak-py/tests/test_integration_edge_lifecycle.py` must pass unchanged; the new classes reuse
  their hosts and do not alter them.
- `ak-py/tests/test_livekit_edge_adapter.py` and `test_livekit_lifecycle_adapter.py` must pass
  unchanged; LiveKit is untouched.
- `ak-py/tests/test_lambda_webhook_host.py` must pass, with one new case proving the
  `serverless_compatible = False` refusal.

### Commands

```bash
cd ak-py && uv run pytest tests/test_whatsapp_calling.py tests/test_whatsapp_integration.py tests/test_lambda_webhook_host.py -q
cd ak-py && uv run pytest tests/test_integration_webhook_handler.py tests/test_integration_edge_lifecycle.py tests/test_livekit_edge_adapter.py tests/test_livekit_lifecycle_adapter.py -q
make lint-check-all
```

The test environment must include the new extra; CI's `build.sh` already installs
`--all-extras --no-extra crewai`.
