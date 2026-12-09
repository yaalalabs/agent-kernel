# #1035: Realtime agent that joins Google Meet (and Zoom, Teams) through Attendee

Add an `attendee` realtime voice edge, built the way the LiveKit edge is: `AttendeeEdgeAdapter` and
`AttendeeLifecycleAdapter` in one folder, with a small `_AttendeeClient` (private, in `adapter.py`) for Attendee's REST API (Attendee has no
Python SDK; LiveKit's edge calls LiveKit's). Attendee, a self-hosted meeting-bot service, joins the call
like a person (a browser that opens the meeting link) and streams the call's audio to AK over a websocket; the edge
feeds it to the realtime pool and sends the agent's voice back. AK gives the edge, the lifecycle and the meeting
events as hook points. Whether, when and how the agent speaks is user code.

**Goal:** an agent joins a Google Meet, Zoom or Teams call as a participant that hears the meeting and can speak in
it. That is all AK adds. What the agent does there (answer when called by name, take notes, answer questions in the
chat) is a use case built on the edge's hook points in user code; the example builds one.

## Motivation

- Realtime voice has one edge, LiveKit: two classes in `integration/livekit/` (`LiveKitEdgeAdapter`
  `livekit/adapter.py:25`, `LiveKitLifecycleAdapter` `:663`), hosted by the shared
  `EdgeLifecycleRESTRequestHandler`. A LiveKit room cannot join a Google Meet, Zoom or Teams call.
- Google offers no API for a bot that hears and speaks in a Meet call (`research/meeting-bot-landscape.md` §1):
  - the Meet Media API is receive-only and is turned off on 2027-01-15;
  - the Meet REST and Workspace Events APIs give data after the meeting, not live audio.
- Every product that puts a speaking agent in a call joins as a participant through a browser bot
  (`research/meeting-bot-landscape.md` §2, §5). A bot service keeps browser automation out of AK.
- Attendee fits the edge as it is (`research/meeting-bot-landscape.md` §3):
  - self-hosted (Docker, Postgres, Redis);
  - two-way realtime audio over a websocket, PCM16 mono at 24 kHz, already the edge rate (`realtime/audio.py:12`);
  - HMAC-signed webhooks, set per bot;
  - a chat API, and signed-in bots (`google_meet_settings.use_login`);
  - one API for Google Meet, Zoom and Teams links.
- One gap in the shared seam: Attendee connects **in** to AK's websocket (the LiveKit edge connects out to its
  room), but the shared host mounts only the adapter's one webhook route (`integration/adapter/lifecycle.py:155-158`)
  and `EdgeLifecycleAdapter` has no way to add another (`integration/adapter/base.py:560-579`).
- What the LiveKit edge already does, and this edge copies:
  - the room name is the session id (`livekit/adapter.py:666`, `:704`): one meeting, one session, kept when the
    edge restarts;
  - each reply's text and each error is posted to the room chat (`livekit/adapter.py:460-467`, `:627-629`).
- In-call events need no host change: a live edge is found by session id from any thread
  (`integration/adapter/registry.py:37`).
- Holding the agent's voice cannot use `StreamHalt`, which ends the whole call (`realtime/connection.py:696`).
  The model's automatic reply is already configurable through run options (OpenAI `config`,
  `framework/openai/openai.py:657`; ADK `run_config`, `framework/adk/adk.py:941`), so speak gating needs no AK change.

## Design overview

```mermaid
graph LR
    Call["Meet / Zoom / Teams call"] <--> Bot["Attendee bot<br/>(self-hosted, signed in)"]
    Bot -- "signed webhooks<br/>(joined, ended, chat, participants)" --> Host["EdgeLifecycleRESTRequestHandler<br/>(shared, + extra-routes hook)"]
    Bot <-- "media websocket<br/>(PCM16 in / out)" --> Host
    Host -- "parse / create_edge / routes" --> Life["AttendeeLifecycleAdapter"]
    Life -- "start / stop / events / socket" --> Edge["AttendeeEdgeAdapter<br/>(one per meeting)"]
    Edge <-- "input / output queues" --> Pool["Realtime pool<br/>(unchanged)"]
    Edge -- "send_chat / leave" --> Client["_AttendeeClient<br/>(REST)"]
    Life -- "join (create bot)" --> Client
    Client --> Bot
```

## Requirements

### 1. Shared host: one opt-in hook for extra routes

- `EdgeLifecycleAdapter` gains `extend_router(router)`, a no-op by default.
  - `EdgeLifecycleRESTRequestHandler.get_router` calls it after mounting the webhook route.
  - An adapter that does not override it gets the same router as today, so the LiveKit edge is unchanged.
  - The host is already mounted as self-authenticating (`lifecycle.py:131`), so an adapter authenticates every
    route it adds; the docstring says so.
  - `base.py` imports FastAPI for type checking only: the serverless delivery path and the Gmail poller load it
    without FastAPI.
- `EdgeLifecycleAdapter` also gains `bind_host(start_edge)`, a no-op by default, which the host calls once from its
  constructor with a function that starts the edge for a session as a start event does (`should_start` applies). An
  adapter that can reveal a live connection without a lifecycle event keeps it: the Attendee edge starts itself from a
  media socket after a restart (below). The host's start path is refactored into one method both use.
- No other change to `integration/adapter/`, the LiveKit edge, the realtime pool, the API server or any other
  integration. Their tests pass unchanged.

### 2. `_AttendeeClient`

- Attendee's REST API and nothing else: `create_bot`, `send_chat` (to everyone, or to one participant), `leave`.
- One home for the URL, the API key, the `Token` header and the timeout; both adapters hold the same instance.
- A concrete wrapper of one API, the role the LiveKit SDK plays for the LiveKit edge; not an abstraction over bot
  services.
- Safe from any thread's event loop (no shared connection).

### 3. `AttendeeLifecycleAdapter(EdgeLifecycleAdapter)`

- `name = "attendee"`, `webhook_path = "/attendee/webhook"`, a fixed path as on LiveKit.
  - The session id rides in the bot's `metadata`, which every webhook carries back (`bot_metadata`) and the
    signature covers, so the session is never looked up from the bot id. The adapter keeps only each live
    session's bot id and media nonce, which the edge needs.
  - A webhook without that metadata is ignored, even when signed: Attendee has one webhook secret per project, so
    a project-level webhook must not let every bot of the project start an edge.
- `parse` verifies `X-Webhook-Signature` (HMAC-SHA256 over the canonical JSON body, base64, under the webhook
  secret):
  - a bad signature raises `HTTPException(401)`;
  - `bot.state_change` to joined → start event; to ended (meeting ended, bot removed, failed to join) → stop event;
  - `chat_messages.update`, `participant_events.join_leave`, `participant_events.speech_start_stop`, `transcript.update` (§7) → handed to the
    live edge (`StatefulEdgeRegistry.get(session_id)`), and `parse` returns `None`;
  - an event for a session with no live edge, or any other trigger, is dropped with a debug log.
- `extend_router` adds the media websocket at `/attendee/media/{session_id}`:
  - accepts only a token in the URL bound to this session **and this join**: HMAC-SHA256 of the session id and a
    fresh per-join nonce, under a key derived from the webhook secret, compared in constant time;
  - the nonce rides in the signed metadata too, so the live edge knows it and refuses a token from an earlier join
    of the same recurring meeting;
  - a socket with a valid token and no running edge **starts the edge itself**: it is accepted, the bot id is read from
    its first `realtime_audio.mixed` message (every one carries `bot_id`), and the host is asked to start the edge.
    This is what lets a call survive a restart of the AK process, which loses its edges while the bot stays in the
    meeting and keeps reconnecting; that edge takes over a call under way and does not open it again. It also covers a
    socket that arrives before the joined webhook (Attendee opens it when it has its first audio): for a join this
    process sent and built no edge for, the call is new and the edge opens it. A join whose end this process saw (its
    stop webhook, or its edge closing the socket because the meeting is over) is not revived by a late reconnect;
  - the token proves AK issued the join, not that it is still live, so after a restart anyone holding a logged token
    (Attendee's own worker log prints the full media URL) can start an edge for that join until it ends;
  - a second socket for a live call replaces and closes the first;
  - the socket stays on the server's loop; the edge passes audio to it across loops;
  - uvicorn logs the media URL with its query string; AK ships `AttendeeLifecycleAdapter.mask_media_token` (an application calls it for `uvicorn.error`; the adapter does not install it, since the logger is the server's), and the
    nonce limits a logged token to one live join.
- `async join(meeting_url, bot_name, session_id=None, **options) -> str`:
  - builds the bot request (session id and nonce in `metadata`, AK's webhook URL, AK's media URL with the token)
    and sends it through `_AttendeeClient.create_bot`; the adapter owns the routes and the token, the client owns
    the HTTP call;
  - the session id is also the bot's `deduplication_key`, so a second `join` for a meeting the bot is still in is
    refused by Attendee instead of sending a second bot;
  - Attendee accepts only `https://` webhooks and a `wss://` media URL, so `public_url` must be `https://`;
  - `session_id` defaults to one derived from the meeting URL, so one meeting is one session, as one LiveKit room is;
    - a recurring meeting keeps its link, so by default every occurrence continues the same session (as a reused
      LiveKit room name does); user code passes its own `session_id` (for example the code plus the date) for a
      fresh session per occurrence;
  - `**options` are Attendee's own bot fields passed through as-is (for example `google_meet_settings`,
    `teams_settings`), never renamed;
  - returns the session id.
- `create_edge(session_id)` builds an `AttendeeEdgeAdapter` with the shared client, the bot id and the nonce. `should_start` and
  `create_edge` stay overridable, as on LiveKit.

### 4. `AttendeeEdgeAdapter(StatefulEdgeAdapter)`, one per meeting

- **Audio in:** each `realtime_audio.mixed` message is decoded and staged as voice input, batched per
  `execution.realtime.input_batch_ms`.
  - It is mixed audio with no single speaker, so it runs as the meeting: `user_id` `meeting`, namespace the session
    id, which the producer turns into a `realtime:attendee` principal.
  - Not anonymous: with an `authorization` block an anonymous principal is matched only by `*` or
    `provider:anonymous` (`identity/authz/static.py:57-70`), both much wider than this edge. A grant on
    `provider:realtime:attendee` covers it exactly.
  - Every voice in the meeting, guests included, shares that one grant; the docs say so.
- **One voice:** the bot is one participant, so a handoff speaks through the same bot (LiveKit's one participant
  per agent has no Attendee mapping).
- **Audio out:**
  - each `AudioDelta` is sent as `realtime_audio.bot_output`, **aligned to Attendee's 100 ms pieces**: Attendee v1.105.3
    cuts the audio it receives into 100 ms pieces and throws away a leftover shorter than that when the next audio
    arrives more than 150 ms later (`RealtimeAudioOutputManager.add_chunk`). OpenAI sends 250 ms deltas about 250 ms
    apart, so ~10% of the speech was lost (measured ~450 ms of 4350 ms), heard as choppiness. The edge sends only whole
    pieces, carries the remainder into the next delta, pads the last remainder with silence at the end of the turn, and
    drops the carry on an interrupt or an error. The held remainder delays audio by one delta interval, so the example
    sets `execution.realtime.playback_lead_ms: 500` (the pool's pacing and its default are shared with LiveKit and not
    changed); the cost is that talking over the bot stops it up to ~0.5 s later;
  - an `interrupt` drops what has not been sent yet;
  - audio already sent cannot be recalled, because Attendee has no flush command.
- **Chat in:** a chat message to everyone is staged as typed text with `user_id` set to the participant id.
  - Its request id is Attendee's chat message id, so a webhook Attendee re-sends does not run the agent twice.
  - Messages the bot posted itself are ignored.
  - A private message to the bot (Attendee's `to` is `only_bot`; a public one is `everyone`) is not staged: the agent
    answers by voice, which everyone hears. It goes to an overridable `on_private_chat` hook (no-op by default).
- **Chat out, same as LiveKit:**
  - each reply's text is posted to the meeting chat once, when the turn is done; an interrupted turn posts nothing;
  - an error is posted too, as the generic `ERROR_MESSAGE` only: the pool puts the raw exception text in error chunks
    and a meeting has guests from outside, so the real error goes to the log at WARNING;
  - `publish_transcript(text)` is the overridable method that posts it, so user code can turn it off;
  - the post runs in the background on the edge's own loop: it is an HTTPS call, and the Response Handler thread
    that delivers replies must never wait on it.
- **Opening:** `opening_prompt(participant_identity)` is overridable, as on LiveKit; `None` sends nothing.
  - Sent once, when the audio socket first connects (before that the hello could not be heard), not per
    participant as on LiveKit (a meeting has no single caller).
  - Sent as the meeting principal, like the audio, so an `authorization` block decides the call for one principal.
- **Meeting events:** overridable no-op methods `on_participant_joined`, `on_participant_left`,
  `on_speech_started`, `on_speech_stopped`.
- **What was said:** overridable `on_input_transcript(text)`, a no-op by default, called on the edge's loop with each
  finished sentence heard in the meeting (the pool's `input_transcript` event; the model's input transcription must be
  turned on in run options). This is what lets user code react to words, such as the agent's name.
  - It may arrive after the reply to that sentence has started (`core/event.py:170-176`); with automatic replies off
    there is no such reply.
- **Ask the agent to speak:** `prompt(text)`, safe from any thread, sends `text` to the agent as typed input from the
  meeting principal; the agent answers aloud with everything it has heard so far. It is the one way user code makes
  the agent speak, so no user code reaches the edge's private staging.
- **User-code commands:** `send_chat(text, to_user_uuid=None)` and `leave()`, through `_AttendeeClient`, safe to
  call from any thread, reached through `StatefulEdgeRegistry.get(session_id)`.
- **End:** a stop event or `leave()` stops the edge and sends the end-of-session control once.
  - A media socket that closes does not end the call: Attendee reconnects, and the new socket takes its place.
  - Attendee retries 30 times, 10 s apart (its code; its docs say 2 s), then gives the socket up for good. So after
    `MEDIA_RECONNECT_GRACE_SECONDS` (330 s) with no socket the edge calls `leave()`: a bot that can no longer hear or
    speak must not stay in the meeting.
- **Plumbing copied from `LiveKitEdgeAdapter`** with the same names and signatures: staging queue and sender
  task, input batching, end-of-session control, stop event and `ending`, cross-thread hand-off.
  - Where Attendee needs more, it adds a trailing keyword (`request_id`) rather than changing a signature.
  - Explicit departure from the house rule "lift shared logic into a base class", to leave LiveKit untouched.
  - Follow-up: lift it into a shared base in its own PR when the next realtime edge (WhatsApp call) lands.
- Hooks, guardrails, the session store, tracing and the tool gate apply unchanged, because the edge only feeds the
  existing realtime pool.

### 5. Configuration

- New `attendee` block (`_AttendeeConfig`), shaped like `livekit` (`core/config.py:413`):

  ```yaml
  attendee:
    agent: ""            # default agent for Attendee calls, like livekit.agent
    url: ""              # the Attendee API base URL (self-hosted or hosted)
    public_url: ""       # AK's public base URL Attendee calls back (webhooks + media socket)
    api_key: ""          # empty: SecretManager, AK_ATTENDEE__API_KEY
    webhook_secret: ""   # empty: SecretManager, AK_ATTENDEE__WEBHOOK_SECRET
  ```

- Why each field exists:
  - `url`: a self-hosted service has no fixed address;
  - `public_url`: AK cannot derive the address an outside service reaches it on, as `mcp.url` already shows;
  - `api_key`, `webhook_secret`: Attendee's own credentials, with the existing empty-field fallback to
    `SecretManager`.
- No `enabled` flag: mounting `EdgeLifecycleRESTRequestHandler(AttendeeLifecycleAdapter())` turns the edge on, as
  with LiveKit.
- New `attendee` extra: `httpx` and `fastapi`, the same pair as the `whatsapp` extra.
- Numbers (timeouts, queue caps) are class constants, as on the LiveKit edge.

### 6. Example, docs, skills

- An example in one folder, `examples/api/attendee-voice/`, flat like the single-variant messaging examples
  (`examples/api/slack/`, `whatsapp/`, `telegram/`, `teams/`; LiveKit nests `openai/in_memory/` only because it has many
  variants):
  - `README.md`, a `docker-compose.yaml` for a local Attendee, a `join.py` script (the counterpart of LiveKit's
    `get_token.py`) that sends the bot into a Google Meet link through `join(...)`, and the same files as LiveKit's
    `in_memory` example (`server.py`, `config.yaml`, `build.sh`, `pyproject.toml`);
  - the same `general` agent as the LiveKit example: it hears, speaks and posts its words to the chat;
  - no join route and no identity block: the script holds the Attendee key; an application that wants a route puts it
    behind the identity dependency, never on the self-authenticating host (the docs page says so).
- **Answer when called by name** is a pattern in the docs page, not an example: the agent listens all the time and speaks only when
  someone says its name ("Hey Max, suggest a name for the project" → "How about Nova? What do you think?").
  - Automatic replies off: OpenAI realtime `turn_detection.create_response: false` in the run options, with
    `input_audio_transcription` on. The model still hears the whole meeting; it just does not answer by itself.
  - An `AttendeeEdgeAdapter` subclass overrides `on_input_transcript`: when the sentence contains the agent's name,
    it calls `prompt(...)` ("You were just addressed in the meeting; answer briefly").
  - The model then answers aloud with the whole conversation as context.
  - All of it is user code on the two hook points; the name, the wording and the rule are the pattern's, not AK
    behaviour.
  - Not a post-hook that drops audio: the model would still answer every sentence, and its history would hold
    replies nobody heard.
  - Shown on OpenAI; whether Google ADK can turn automatic replies off is not checked, so the docs do not claim
    it.
- Docs page titled "Attendee Voice Integration" (the LiveKit page's sections), including `mask_media_token` and the fact
  that every meeting's audio passes through the API server's event loop; the realtime and messaging dev skills; a
  changelog fragment.
- Released as **experimental**: the docs page, the changelog fragment and the module docstring say so, with
  "Google Meet: tested. Zoom and Teams: not tested." until the live test passes on each.
- Pinned to the Attendee version it was checked against: **v1.105.3** (commit `18c1d679`, 2026-12-02).
  - The example's docker-compose runs that version; the docs name it as the tested one.
  - The tests build webhook and websocket messages with private builders in each test file, shaped after that version's own
    payload builders (`bots/serializers.py`, `bots/webhook_payloads.py`, `docs/realtime_audio.md`) and citing the commit, like
    the other integrations' tests; bumping the pinned version means re-checking those builders.
- The docs say Attendee is under the Elastic License 2.0 (not an OSI open-source license): AK only calls its API,
  so AK's own license is unaffected, but offering Attendee itself as a hosted service needs its own check.

### 7. Hook points for use cases built on the edge (added after the live check)

A meeting use case (a note-taker, say) needs two things the edge does not yet expose. Both are generic overridable hooks, like
the existing ones; nothing about notes, email or any use case goes into AK.

- **`on_utterance(utterance: dict)`: a finished utterance with its speaker.**
  - Why: the model gets mixed audio, so `on_input_transcript(text)` has no speaker. Attendee's `transcript.update` webhook
    carries one (`bots/webhook_payloads.py:8-17`): `speaker_name`, `speaker_uuid`, `speaker_user_uuid`, `speaker_is_host`,
    `timestamp_ms`, `duration_ms` and `transcription.transcript`.
  - `transcript.update` joins `WEBHOOK_TRIGGERS`, so `join()` subscribes the bot to it; the lifecycle adapter forwards it to
    the live edge like the participant events (§3), and the edge calls the overridable no-op `on_utterance` on its own loop;
    an exception is logged and never ends the edge.
  - AK sets **no** transcription default. Attendee already transcribes a Google Meet or Teams bot from the platform's
    closed captions when `transcription_settings` is absent (`bots/utils.py:613-616`; free, no credentials, the "Waiting for
    captions button" in the live logs), so the caller passes nothing for Meet. A caller who wants more passes Attendee's own
    `transcription_settings` through `join(**options)` (for Meet: `meeting_closed_captions.google_meet_language`,
    `merge_consecutive_captions`; `enabled: false` turns it off, and then no utterance arrives).
  - What an utterance is, from Attendee's code, so the docs and hook say it truthfully:
    - captions are saved only when final (`CaptionEntry.only_save_final_captions = True`,
      `bots/bot_controller/closed_caption_manager.py`), so each utterance normally arrives once;
    - `timestamp_ms` is when Attendee first saw the caption (server wall clock), not when it was spoken; `(speaker_uuid,
      timestamp_ms)` identifies an utterance if it is ever re-sent updated;
    - delivery is one task per webhook (`bots/webhook_utils.py:61-63`), so order is not guaranteed: sort by `timestamp_ms`;
    - a webhook Attendee re-sends (same `idempotency_key`) is dropped by the edge, as a re-sent chat message is.
  - It is the platform's caption text, not the model's transcription, so the two can differ. Captions are final-only, so an
    utterance arrives after the sentence is done. It carries the speaker; `on_input_transcript` has none.
- **`on_meeting_ended(reason: str)`: the meeting is over for the bot.**
  - Called **once**, on the edge's loop, before the edge releases anything, when:
    - a `STOP_STATES` webhook arrives (`reason` is Attendee's `event_type`: `leave_requested`, `meeting_ended`,
      `left_meeting`, `fatal_error`, `post_processing_completed`; a participant removing the bot is also `meeting_ended`);
    - `leave()` is called (`reason` `leave_requested`, Attendee's own name for it);
    - the media watchdog gives up and makes the bot leave (`reason` `media_lost`).
  - **Not** when the process shuts down: the meeting may still be going, and the edge cannot tell a shutdown from an end by
    `stop()` alone (the host calls it for both, `integration/adapter/lifecycle.py:93`, `:217-226`). So the lifecycle adapter
    tells the live edge first: it hands the state change to the edge before it returns the stop event, and the edge only runs
    the hook when it was told the meeting is over.
  - Bounded by a timeout constant (below the host's 10 s stop bound, `lifecycle.py:22`); an exception is logged and never
    blocks the release. Long work (an LLM summary, an email) belongs in a thread the hook starts, not in the hook.
- No new configuration, no new class, no change to the shared host, the pool or any other integration.

## Non-goals

- **No browser automation in AK.** AK does not run Chrome, a virtual microphone, or a lobby or sign-in flow.
- **No provider abstraction over bot services.** Like LiveKit, the integration is named after the service it talks
  to. Another service (Recall.ai, MeetingBaaS) would be its own folder. `_AttendeeClient` wraps one API; it is not
  that abstraction.
- **No speak-gating policy in AK.** A wake word, "answer only when asked", consent notices and guest rules are user
  code on `on_input_transcript`, `prompt`, existing hooks and run options.
- **No raise hand.** No checked backend supports it (`research/meeting-bot-landscape.md` §3).
- **No per-participant audio to the model.** The model gets mixed audio; speaker identity reaches user code as
  events.
- **No Meet REST API data tools**, no Meet dial-in, no Meet Media API.
- **No calendar scheduling in AK.** When a bot joins is user code.
- **No multi-replica routing.** The webhooks, the media socket and the edge must reach one process, as the LiveKit
  edge's webhooks already must; #948 covers this.

## To confirm in the live test

- Whether the mixed audio Attendee sends leaves out the bot's own voice (meeting clients do not play a participant's
  own audio back to it; if Attendee's mix includes it, the model hears itself).
- Whether the bot's own chat messages come back through `chat_messages.update`.

## Decided in review

- **Release status:** experimental, Google Meet only, pinned to Attendee v1.105.3.
- **Use cases:** AK adds the participant; behaviour such as answering only when called by name is user code on
  `on_input_transcript` and `prompt`, shown in the example.

- **Shape:** `AttendeeEdgeAdapter` and `AttendeeLifecycleAdapter` in `integration/attendee/`, like
  `integration/livekit/`, plus `_AttendeeClient` for the REST API; one opt-in hook in the shared host.
- **Copied plumbing:** kept as a copy with LiveKit's signatures now; lifted into a shared base when WhatsApp call
  lands.
- **Private chat:** not answered (the voice reply would be public); an overridable hook gets it.
- **What starts the edge:** the joined webhook, or a media socket with a valid token and no running edge (a restart
  mid-call; decided after the live check showed the bot orphaned, deaf and mute, after an AK restart).
- **Chat out:** as LiveKit: reply text and errors are posted to the chat, overridable.
- **Session:** one session per meeting.
- **Hook points for use cases (§7):** `on_utterance` and `on_meeting_ended`, generic and no-op by default; a use case lives
  in its own repository on top of the edge.
- **Zoom and Teams:** no extra classes; Attendee takes their links the same way. Verified for Google Meet only;
  Zoom and Teams need a live test before the docs call them supported.

## Open questions (§7)

- `on_meeting_ended(reason)` carries only Attendee's `event_type`. A participant removing the bot is also `meeting_ended`
  (the meeting may still be going; Attendee puts the remover in `event_metadata`, `docs/webhooks.md`), and a caption failure
  makes Attendee leave by itself (`leave_requested` with sub type `auto_leave_could_not_enable_closed_captions`,
  `bots/models.py:1684`). Decision wanted: keep the one-string signature (proposed), or add a trailing `details: dict`.
- Does the bot's own speech come back as an utterance? The payload has no `is_the_bot` (`webhook_payloads.py:8-17`), so a use
  case could only filter by name. Confirm in the live test; no AK change until it is seen.
