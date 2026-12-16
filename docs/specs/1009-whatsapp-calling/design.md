# #1009: Realtime voice on WhatsApp calls (direct, no LiveKit bridge)

- **Issues:** #1009
- **Status:** In review
- **Readers:** the maintainer who approves it, then the agent that writes `spec.md` from it.
- **Length:** over 300 lines: the call flow, media path and Meta setup each need their own rules.

Add a direct WhatsApp Business Calling edge: a WhatsApp user calls the business number, Meta sends
an SDP offer over the `calls` webhook, and AK answers over WebRTC with `aiortc` and feeds the call
to the existing realtime pool. No LiveKit room and no bridge. The edge goes in a new
`integration/whatsapp/calling.py`, beside the text adapters in `adapter.py`, so text deployments
never import `aiortc`. The shared `/whatsapp/webhook` stays on the normal message handler: a small
subclass of `WebhookRESTRequestHandler` sends `calls` deliveries to the edge and passes text
deliveries through the existing message path, except in realtime mode, where text is acknowledged
but not enqueued.

## Motivation

- WhatsApp text is already supported as two one-shot adapters (`integration/whatsapp/adapter.py:134`,
  `:284`), hosted by `WebhookRESTRequestHandler`. A call is a long-lived bidirectional media
  connection, which is the `StatefulEdgeAdapter` shape, not the message shape
  (`integration/adapter/base.py:449`).
- On `develop`, the only realtime edge is LiveKit (`integration/livekit/adapter.py:25`, `:663`).
  It cannot join a WhatsApp call: WhatsApp is not a LiveKit room, and the issue asks for a direct
  path, not a bridge.
- Meta's Calling API is a normal WebRTC endpoint (`research/whatsapp-calling-api.md` §1-3):
  - the Connect webhook carries an SDP offer;
  - the business sends `pre_accept` and then `accept` with the same SDP answer;
  - the accept window is 30–60 seconds;
  - media is WebRTC Opus; Meta's sample SDPs use 48 kHz and SHA-256 DTLS fingerprints. The
    Pipecat reference paces 20 ms frames and filters the answer to SHA-256, which this design
    follows;
  - the Terminate webhook ends the call. When the user hangs up, the business does not call
    `terminate`; when the business ends the call, it does.
- AK's edge contract is already PCM16 mono 24 kHz (`realtime/audio.py:12`); the realtime connection
  converts between that and each model's rate (`realtime/connection.py:535`, `:684`). The edge only
  needs 48k <-> 24k.
- The shared lifecycle host already starts one edge per session on its own thread and registers it
  by session id (`integration/adapter/lifecycle.py:14`, `:58`). The realtime pool is unchanged.
- The one structural collision: Meta delivers `messages` and `calls` to the same callback URL
  (`integration/adapter/routes.py:30`), and FastAPI cannot mount two handlers on one path. A small
  WhatsApp-local dispatcher is required.

## Design overview

```mermaid
graph LR
    User["WhatsApp caller"] -- "Call Connect / Terminate" --> Meta["Meta Cloud API"]
    Meta -- "POST /whatsapp/webhook (field=calls)" --> Handler["WhatsAppWebhookRESTRequestHandler"]
    Handler -- "field=calls" --> Life["WhatsAppCallingLifecycleAdapter"]
    Handler -- "every delivery" --> Text["inherited text path (WhatsAppInboundAdapter)"]
    Life -- "start / stop" --> Edge["WhatsAppCallingEdgeAdapter"]
    Edge -- "pre_accept / accept / terminate" --> Client["_WhatsAppCallingClient"]
    Client --> Meta
    User <-- "WebRTC Opus 48k" --> Media["_CallMedia (aiortc)"]
    Media <-- "PCM16 24k" --> Edge
    Edge <-- "input / output queues" --> Pool["Realtime pool (unchanged)"]
```

**Minimal-code shape**

- One new implementation module: `integration/whatsapp/calling.py`. The text module `adapter.py`
  is unchanged, so a text-only deployment imports neither `aiortc` nor `av`.
- The dispatcher is a small subclass of the normal message handler, not a second pipeline: it
  runs the `calls` branch, then always runs the existing verify/parse/enqueue path, so a mixed
  delivery loses neither half.
- No changes to `integration/adapter/`, `realtime/`, `pipeline/`, `integration/livekit/`, or the
  existing WhatsApp text adapters.
- Reuse `StatefulEdgeAdapter`, `EdgeLifecycleAdapter`, `EdgeLifecycleRESTRequestHandler`,
  `WebhookRESTRequestHandler`, `verify_signature`, `answer_challenge`, and the existing WhatsApp
  config/secrets.
- No new factory: the handler subclass is the only entry point.
- No shared edge base extraction and no generic shared-path webhook hook; both are follow-ups.
- One new optional-dependency extra, `whatsapp-calling`, and no new import shim; one new example
  and one new test file.
- The handler dispatch is small, but the media path is necessarily new: a call is a long-lived
  WebRTC connection, which the one-shot message mode cannot carry. No message-mode-only change can
  avoid the edge, lifecycle and `_CallMedia`.

## Requirements

### 1. Module and classes

- New `ak-py/src/agentkernel/integration/whatsapp/calling.py` holds:
  - `_WhatsAppCallingClient(_WhatsAppClient)`: the Calling API's `pre_accept`, `accept` and
    `terminate`, plus the required `app_secret` check. It inherits the URL, token, phone-number
    id, timeout and secret loading from the existing text client instead of copying them.
  - `WhatsAppCallingEdgeAdapter(StatefulEdgeAdapter)`: one edge per call, with an
    `opening_prompt()` hook and a top-level `_CallMedia` that owns the WebRTC peer connection and
    codec conversion.
  - `WhatsAppCallingLifecycleAdapter(EdgeLifecycleAdapter)`: verifies and maps `connect` /
    `terminate`, then builds the edge.
  - `WhatsAppWebhookRESTRequestHandler(WebhookRESTRequestHandler)`: the normal WhatsApp text
    handler, with `handle` extended to send `calls` deliveries to the lifecycle handler and then
    run the text path for every delivery.
  - One private `_PendingCall` dataclass (call id, offer SDP, caller identity).
- The existing text adapters, their routes and their behavior are unchanged.

### 2. Shared-path webhook dispatch: a small subclass of the normal handler

- `WhatsAppWebhookRESTRequestHandler(WebhookRESTRequestHandler)` is the only new hosting class.
  - `__init__` calls `super().__init__(WhatsAppInboundAdapter())`, so the normal message mode
    (verify, parse, acknowledge, enqueue, challenge) is reused unchanged.
  - It also owns one `EdgeLifecycleRESTRequestHandler(WhatsAppCallingLifecycleAdapter())`, used only
    for its `handle` method; that handler's router is never mounted.
  - The inherited `get_router` mounts the normal `POST` and `GET` `/whatsapp/webhook` routes. The
    inherited `challenge` answers the Meta handshake from the text adapter's verify token.
- The only override is `handle`:
  - read the cached raw body once; parse JSON defensively;
  - if any `entry[].changes[].field == "calls"`, await the lifecycle handler's `handle` first;
  - then `await super().handle(request)`, so a delivery that carries both `messages` and
    `calls` is served by both handlers;
  - in `execution.mode: realtime`, instead of the text path, verify the signature and return the
    success body without enqueuing. Realtime mode would send the text to the realtime pool, which
    opens a billed model session whose reply has no live call to reach (see section 7).
- A failed signature check in the call handler raises before the text path runs; a calls-only
  delivery falls through to the text parser, which ignores it.
- `requires_pipeline` and `authenticates_itself` are inherited (`True`, `True`).
- No shared-seam change and no second route. The raw body is read through Starlette's cached
  `request.body()`, so both the dispatcher and the inner signature check see the same bytes.
- A delivery that is not JSON, or has no `field`, falls back to the normal text path, which ignores
  or rejects it as it does today.
- Existing text deployments change one line: from
  `WebhookRESTRequestHandler(WhatsAppInboundAdapter())` to `WhatsAppWebhookRESTRequestHandler()`.
  Message behavior is unchanged. A deployment that does not need calls keeps the old handler.
- `serverless_compatible = False`, an attribute declared on `RESTRequestHandler` (default `True`)
  beside `requires_pipeline` and `authenticates_itself`. `LambdaWebhookGuard` refuses a handler that
  sets it to `False`, with
  a clear startup error, because Lambda freezes the process once the request returns and cannot
  host a live call edge. The docs state the same limit.

### 3. Lifecycle: verify, map, build

- `WhatsAppCallingLifecycleAdapter.name = "whatsapp"`, `webhook_path = "/whatsapp/webhook"`.
- `parse(request)`:
  - verifies `X-Hub-Signature-256` with `verify_signature`
    (`integration/adapter/meta.py:19`);
  - requires `whatsapp.app_secret`; construction fails without it, because an unauthenticated
    webhook must not start a call;
  - reads `entry[].changes[].value.calls[]`; accepts a missing `direction` or `USER_INITIATED`, and
    rejects `BUSINESS_INITIATED` (Meta's connect examples omit `direction`);
  - `event == "connect"` with `session.sdp_type == "offer"` and a non-empty `session.sdp` stores a
    `_PendingCall` keyed by the call id and returns `EdgeLifecycleEvent(session_id=call_id,
    start=True)`;
  - `event == "terminate"` records the call id as terminated and returns
    `EdgeLifecycleEvent(session_id=call_id, start=False)`;
  - every other event, a business-initiated call, a missing offer or a malformed payload returns
    `None` after a warning.
- `create_edge(call_id)` pops the pending call under a lock and returns
  `WhatsAppCallingEdgeAdapter(...)`. If no pending call is present, it logs the invariant failure
  and returns an edge with an empty offer whose `start()` returns at once; this avoids an HTTP 500
  and a Meta retry loop.
- The lifecycle keeps a small timestamped `terminated` map. A `terminate` webhook adds the call
  id, and `create_edge` passes the map to the edge, so a user hang-up does not make the edge call
  `terminate` again. Entries are purged with the same TTL as pending calls.
- A terminate for an unknown call is ignored by the existing host; a duplicate connect for a live
  session is already ignored by `EdgeLifecycleRESTRequestHandler` (`lifecycle.py:175`). The edge
  does not override `ending`, because a WhatsApp call id never comes back; holding a restart for
  it would start a new edge for a dead call.
- If a payload carries more than one call, only the first supported event is handled; the rest are
  logged and ignored. Meta sends one call per delivery in the documented flow.

### 4. Edge start, stop and delivery

- `start()`:
  1. initialise the producer and a bounded staging queue; start the drain task that sends on a
     worker thread, as LiveKit does (`integration/livekit/adapter.py:406`);
  2. build `_CallMedia` and negotiate the answer;
  3. `pre_accept` with the answer;
  4. wait up to 10 seconds for the peer connection to reach `connected`;
  5. `accept` with the same answer;
  6. mark the media accepted, start the inbound reader, and stage the opening prompt, if any;
  7. wait for the media's ended event.
- `stop()` can run during any `await` of steps 2 to 5, and it releases the call at once. `start()`
  checks for a stop after each of those steps and returns; when the stop came during `accept`,
  `start()` calls `terminate` again, because Meta may have received `stop()`'s terminate before
  the accept.
- The outbound track starts with the peer connection and sends silence every 20 ms until
  `accept` returns `200`; only then can queued agent audio play.
- `opening_prompt()` matches LiveKit: it returns a short greeting by default, and an edge subclass
  can override it or return `None` for no greeting (`integration/livekit/adapter.py:337`). The
  prompt is staged after `accept`, not before.
- `stop()` closes the peer connection, cancels the media and drain tasks, enqueues the
  end-of-session control once behind any staged input (as LiveKit does, `livekit/adapter.py:260`),
  and best-effort calls `terminate` unless Meta's terminate webhook ended the call; errors are
  logged at debug, never raised.
- Failure of negotiation, `pre_accept`, the connection wait or `accept` closes the media, logs,
  and returns from `start()` without terminating. A failure after `accept` (media start) also
  closes the media and logs, but releases with a best-effort `terminate`; the host unregisters the
  edge either way.
- ICE gathering is bounded to 10 seconds and each Calling API request has a 5-second timeout, so
  the whole accept path stays inside Meta's 30–60 second window.
- `deliver_chunk`:
  - `audio_delta`: decode base64 and hand the PCM to `_CallMedia` without awaiting aiortc;
  - `interrupt`: clear queued outbound audio;
  - `error`: log and ignore (a call has no text surface for the raw provider message);
  - `text_delta` / `agent_changed`: log only;
  - `done`: no-op.
- `deliver` and `deliver_error` are log-only no-ops.
- The outbound queue is bounded at `execution.realtime.playback_lead_ms` of audio plus 1 second of
  headroom, since the pool paces output up to that lead ahead of real time. A full queue keeps the
  remaining audio in the buffer, with a warning, and the next write moves it on; no frame is lost.

### 5. Media: `_CallMedia`

- Top-level class, not nested in the edge, so the media path can be tested on its own.
- Owns one `RTCPeerConnection` built with `RTCConfiguration(iceServers=...)`.
- Negotiation:
  - set the remote offer;
  - add the outbound track, create and set the local answer;
  - wait for ICE gathering to complete;
  - filter the answer SDP to `a=fingerprint:sha-256` only, dropping SHA-384/SHA-512. Meta's
    sample SDPs use SHA-256; the filter follows the Pipecat reference
    (`research/whatsapp-calling-api.md` §3-4).
- Exposes `wait_connected(timeout)` for the edge's accept ordering.
- Inbound:
  - read decoded Opus frames from the remote track at 48 kHz;
  - resample to PCM16 mono 24 kHz with `av.AudioResampler`;
  - batch by `execution.realtime.input_batch_ms` (default 100 ms = 4800 bytes);
  - stage through `_enqueue_audio` and the drain queue.
- Outbound:
  - base64 PCM16 24 kHz from the realtime connection;
  - resample to 48 kHz;
  - emit 20 ms frames (960 samples, 1920 bytes) on a custom outbound track;
  - always return a frame every 20 ms, sending silence when the queue is empty or the call is
    not yet accepted; pace against one monotonic clock started at the first frame, never a
    `sleep(0.02)` after each frame, so silence does not stop the RTP timeline and frames do not
    drift.
- Cross-thread contract: `deliver_chunk` runs on the Response Handler thread, so every media write
  is scheduled with `loop.call_soon_threadsafe`; the edge never awaits aiortc from that thread.
- Interrupt clears queued outbound audio; audio already encoded cannot be recalled.
- The media ends and sets the edge's ended event when the peer connection reaches `failed` or
  `closed`, when it stays `disconnected` for more than 5 seconds, or when the inbound track ends.
- No model-rate conversion here: the pipeline already converts edge 24k to model input and model
  output to edge 24k (`realtime/connection.py:535`, `:684`).

### 6. Session identity and principal

- One live connection = one session = one edge, exactly as LiveKit does it:
  - LiveKit's live connection is a room (many participants); WhatsApp's is a call (one caller).
  - The platform's connection id is the session id: the room name for LiveKit (the edge joins
    `room=self.session_id`, `integration/livekit/adapter.py:163`, built from the lifecycle's
    `session_id` at `:716`), the call id (`calls[0].id`) for WhatsApp.
  - The lifecycle host starts one edge for that session and registers it in
    `StatefulEdgeRegistry` under the same id (`integration/adapter/registry.py:13`); the realtime
    pool and the Response Handler routing are unchanged.
- `session_id` is the Meta call id. One call, one session, one edge; no collision between
  concurrent calls from the same caller.
- This deliberately differs from the text adapter, which uses the sender's phone as the
  conversation (`integration/whatsapp/adapter.py:222`). A text message is not a live connection; a
  call is. Linking the two is an open question.
- `user_id` is `from` (phone) first, matching the text adapter, then `from_user_id` (BSUID),
  then `contacts[0].user_id` (BSUID), then `contacts[0].wa_id`, else `None`.
- `namespace` is the business phone-number id from `value.metadata.phone_number_id`, matching the
  text adapter's scope.
- This yields the principal `realtime:whatsapp` with the caller as subject; tools and policies see
  the same shape as the LiveKit edge.

### 7. Configuration

- Reuse, unchanged: `whatsapp.agent`, `whatsapp.access_token`,
  `whatsapp.access_token_key`, `whatsapp.phone_number_id`, `whatsapp.app_secret`,
  `whatsapp.app_secret_key`, `whatsapp.api_version`, and the existing `SecretManager` resolution
  (`core/config.py:217`).
- `_WhatsAppCallingClient` subclasses `_WhatsAppClient`, so it inherits the token,
  phone-number-id, base URL, headers and secret loading. It adds the Calling API methods and
  requires `app_secret` at construction; a missing value raises `ValueError` naming the field.
  `verify_token` remains required by the inherited constructor and is already required by the
  text adapter.
- New `whatsapp.calling` block with one field:
  - `ice_servers: list[_IceServerConfig]`, default
    `[{"urls": ["stun:stun.l.google.com:19302"]}]`.
  - `_IceServerConfig` fields: `urls: list[str]` (required), `username: str = ""`,
    `credential: str = ""`, `credential_key: str = ""`.
  - Reason for the new block: no existing `AKConfig` model expresses ICE servers or TURN
    credentials; STUN/TURN cannot be derived from the WhatsApp message settings.
  - `credential_key` is resolved through `SecretManager` when `credential` is empty, matching the
    other WhatsApp secrets.
- No `enabled` flag: mounting `WhatsAppWebhookRESTRequestHandler` is the enable switch, as hosting
  an adapter is for every other integration.
- No `agent` field in `calling`: the existing `whatsapp.agent` names the realtime agent that
  answers calls.
- A process that mounts the calling handler runs in `execution.mode: realtime` and is voice only.
  Realtime mode sends every run to the realtime pool, so a text that reached it would open a billed
  model session with no live edge to reply on, and a `RealtimeAgent` cannot answer text in any
  case. The handler therefore acknowledges text in realtime mode without enqueuing it (section 2).
  WhatsApp text is served by a separate non-realtime process; one process for both is #1100.
- Existing YAML and `AK_*` environment variables stay valid; a deployment that does not mount the
  new handler behaves exactly as today.
- `AK_WHATSAPP__CALLING__ICE_SERVERS` accepts the usual JSON list form.

### 8. Dependencies and packaging

- New `whatsapp-calling` extra in `ak-py/pyproject.toml`: `aiortc`, `av`, `httpx` and `fastapi`.
  The `whatsapp` extra stays text-only (`httpx`, `fastapi`), so a text deployment, a Lambda one
  included, does not install the WebRTC and codec packages.
- `calling.py` imports aiortc and av at module level (`_OutboundAudioTrack` subclasses
  `MediaStreamTrack`). `adapter.py` does not, and `integration/whatsapp/__init__.py` imports the
  text adapters directly and the three calling classes lazily, through a module `__getattr__`, as
  `realtime/__init__.py` does. A missing package raises the `require_extra` `ImportError` that names
  the `whatsapp-calling` extra.
- The top-level `agentkernel/whatsapp.py` shim delegates to that `__getattr__`, as
  `agentkernel/aws.py` does, instead of `from .integration.whatsapp import *`, which would load
  every lazy name.

### 9. Example, docs and changelog

- New `examples/api/whatsapp-voice/`:
  - `server.py` uses `IOHandler.run(handlers=[WhatsAppWebhookRESTRequestHandler()])`.
  - `pyproject.toml` depends on `agentkernel[api,openai,whatsapp-calling]`.
  - `README.md` covers the full Meta setup: enable calling with
    `POST /{phone_number_id}/settings` and `calling.status: "ENABLED"`; a messaging limit of at
    least 2,000 unique recipients; subscribe the app to the `calls` field; the shared callback
    URL; calls blocked outside configured `call_hours`; no calling webhooks while SIP is enabled;
    settings can take up to 7 days to reach WhatsApp clients; public UDP/TURN; and the Lambda
    limitation.
  - The README also covers: the app must be subscribed to the WhatsApp Business Account
    (`/{waba_id}/subscribed_apps`) or no webhook arrives; the public test number is exempt from the
    2,000-recipient limit and is enough to test calls; calls come from the WhatsApp mobile app;
    the process is voice only; and audio quality (below).
  - `config.yaml` sets `execution.realtime.playback_lead_ms: 250`. With the 50 ms default a late
    output chunk plays as silence on this edge, which sounds like choppy speech; 250 ms matches
    the LiveKit SQS examples.
  - Audio quality also needs a host whose network interfaces can all reach the internet: on a
    host with down Docker or Multipass bridges, WebRTC can nominate a bridge address and the call
    drops with `Consent to send expired`. `aiortc` offers no host-candidate filter, so this is
    documented, not handled in code.
- `docs/docs/integrations/whatsapp.md`: a "Voice calls" section with the same setup and limits,
  the voice-only note and the audio-quality guidance.
- `docs/docs/core-concepts/configuration.md`: the `whatsapp.calling` block.
- `docs/docs/whats-new.md`: one entry.
- `changelog.d/1009.added.md`: the user-visible change.

### 10. Tests

- New `ak-py/tests/test_whatsapp_calling.py`:
  - connect payload becomes a start event for the call id; terminate becomes a stop event;
  - a non-`calls` payload and a business-initiated connect return `None`;
  - a bad or missing signature is rejected;
  - construction without `whatsapp.app_secret`, `access_token` or `phone_number_id` fails;
  - `_WhatsAppCallingClient` sends the documented `pre_accept`, `accept` and `terminate` bodies;
  - the handler subclass sends `calls` to the lifecycle handler and still runs the text path;
    a mixed delivery is served by both, not dropped;
  - in realtime mode the handler acknowledges a signed text delivery without enqueuing it, still
    rejects a bad signature, and reads the mode from `execution.mode`;
  - `LambdaWebhookHost` refuses the handler with a clear error;
  - the SDP filter keeps SHA-256 and drops SHA-384/SHA-512;
  - the edge negotiates, calls `pre_accept`, waits for `connected`, then calls `accept` with the
    same answer, and only then starts inbound media and the greeting;
  - the outbound track sends silence before accept and every 20 ms while the queue is empty;
  - the outbound queue holds the playback lead plus headroom, and a full queue keeps the audio
    for the next write;
  - a stop during the connection wait never accepts; a stop during `accept` terminates again
    once `accept` returns;
  - `deliver_chunk` schedules audio and clears on interrupt;
  - `stop()` closes the connection, sends the end-of-session control, and skips `terminate` after
    Meta's terminate webhook;
  - config defaults and `AK_WHATSAPP__CALLING__ICE_SERVERS` parse.
- Existing `ak-py/tests/test_whatsapp_integration.py` passes unchanged.

## Non-goals

- Business-initiated calls (the outbound calling flow).
- Video, DTMF/IVR, recording, transcription and call transfer.
- Linking the voice session to the existing text conversation.
- A shared realtime edge base extracted from LiveKit, and a generic shared-path webhook hook;
  both wait for a second consumer.
- `ak-deployment/` Terraform changes; the example and docs state the container/UDP requirement.
  The one exception is the Lambda guard that refuses this handler; it prevents a silent broken
  deployment and adds no infrastructure.
- Multi-replica realtime; the realtime pipeline remains single-replica (#948).
- Answering text and calls from one process (two modes, two agents); tracked in #1100.
- Changing the text adapters, the messages route, or the existing WhatsApp configuration fields.

## Open questions

- Session identity: ship with the call id (proposed, unique and simple), or derive the session from
  the caller's phone/BSUID so the call continues the text conversation (at the cost of concurrent
  call collisions)?
- TURN credentials: use `credential_key` through `SecretManager` (proposed), or allow only an
  inline `credential` in the first version?
- Call-ended hook: is a user-code hook needed now, or is the existing session-end event enough for
  the first version?
