# Research: how a realtime agent can join a Google Meet call

Status: done, 2026-12-02. Supports `../design.md`. External claims are marked **verified** (read in a primary
source on that date) or **not verified**.

## Takeaways

- Google has no official API for a bot that both hears and speaks in a Meet call. Every working path joins
  the call the way a person does: a browser that opens the meeting link.
- A meeting-bot service that runs that browser and streams audio over a websocket is the only path that is
  usable now, keeps speaker names, and keeps browser automation out of Agent Kernel.
- Attendee is the best first backend: self-hostable, two-way realtime audio, PCM16 mono at 24 kHz (the edge's
  own rate), signed webhooks, a chat API.
- No backend checked can raise the bot's hand or report a raised hand.

## 1. Google's own APIs

| API | Live audio | Can speak | Status | Source |
|---|---|---|---|---|
| Meet Media API | Receive only (3 virtual audio streams) | No | Deprecated 2026-10-28, endpoints off **2027-01-15** | [Meet release notes](https://developers.google.com/workspace/meet/release-notes) (verified) |
| Meet REST API (`conferenceRecords`, `spaces`) | No | No | GA | [REST reference](https://developers.google.com/meet/api/reference/rest/v2/spaces) (verified) |
| Workspace Events API | No (lifecycle events only) | No | GA | [Meet events](https://developers.google.com/workspace/events/guides/events-meet) (verified) |
| Meet Add-ons SDK | No documented audio access | No | GA | (verified: no audio access in the docs) |

- The REST API is data after the meeting (transcripts, participants, recordings). Commercial "Google Meet
  connectors" (StackOne, Truto) wrap exactly this; none of them joins a call (verified on their pages).
- `spaces.phoneAccess` / `gatewaySipAccess` (GA 2026-04-16) give a dial-in number and PIN (verified).

## 2. Ways to join as a participant

| Path | Hears | Speaks | Speaker names | Main risk |
|---|---|---|---|---|
| Meeting-bot service (Attendee, Recall.ai, MeetingBaaS, Telnyx) | Yes | Yes (see section 3) | Yes | Lobby admit; orgs that block guests; Google bot screening |
| Phone dial-in (SIP dials the Meet number + PIN as DTMF) | Mixed, 8 kHz | Yes | No | Needs dial-in enabled on the Workspace plan |
| Own headless Chrome (Playwright) | Yes | Yes | From the page | Breaks on UI changes; Google bot screening; Google ToS grey area |
| Meet Media API | Yes | **No** | Yes | Shut down 2027-01-15 |

- Google added stricter screening of suspicious bots in the lobby in Feb 2026
  ([Workspace update](https://workspaceupdates.googleblog.com/2026/02/safeguarded-guest-admit-flow-in-google-meet.html), verified).
- Recall.ai's FAQ lists the known failure modes: manual admit, sign-in required by org policy, auto-decline of
  uninvited guests, `google_meet_bot_blocked` (verified, docs.recall.ai/docs/google-meet-faq.md).
- Claude Meetings (beta, Nov 2026) joins Meet "as a visible participant", answers when called by name, in the
  chat by default; Anthropic does not say how it joins (verified,
  [launch article](https://claude.com/resources/articles/claude-meetings),
  [help center](https://support.claude.com/en/articles/18325154-use-claude-meetings)). It confirms the
  participant model is viable in production; it reveals no official API.

## 3. Meeting-bot backends

| Backend | Self-host | Bot speaks in realtime | Audio in | License | Notes |
|---|---|---|---|---|---|
| **Attendee** | Yes (one Docker image, Postgres + Redis; Kubernetes for production) | Yes: `realtime_audio.bot_output` over the websocket | Mixed or per participant, PCM16 mono 8/16/24 kHz | Elastic License 2.0 | Verified in repo docs |
| Recall.ai | No (hosted) | Yes, but by rendering a web page the bot plays; `output_audio` takes whole mp3 clips only | PCM16 16 kHz websocket | Commercial (~$0.50/h) | Verified, docs.recall.ai |
| MeetingBaaS | Hosted | Yes: `streaming.output_url` | 16/24 kHz | Commercial | Verified, docs.meetingbaas.com |
| Telnyx Meeting Sessions | Hosted | Yes: two-way stream websocket | Not checked | Commercial | Verified endpoint exists |
| Vexa | Yes (Apache-2.0) | **No** today: `/speak` returns 404 in the open stack (v0.12 README) | Yes | Apache-2.0 | Verified in repo |

### Attendee details (verified in `attendee-labs/attendee`, `docs/realtime_audio.md`, `docs/webhooks.md`, `docs/openapi.yml`)

- **Direction:** Attendee connects **to our websocket server**. The bot is created with
  `websocket_settings.audio.url` (`wss://...`) and `sample_rate` (8000, 16000 or 24000).
- **Audio in:** `{"bot_id", "trigger": "realtime_audio.mixed", "data": {"chunk": <base64 PCM16 mono>, "sample_rate", "timestamp_ms"}}`.
  Per-participant audio is a separate setting (`websocket_settings.per_participant_audio`, whose messages carry the
  trigger `realtime_audio.per_participant`; 8 or 16 kHz only).
- **Audio out:** send `{"trigger": "realtime_audio.bot_output", "data": {"chunk", "sample_rate"}}` on the same socket.
- **No flush command** for audio already sent, and no error feedback on bad messages.
- **Reconnect:** Attendee's docs say 30 retries, 2 s apart, but its code says 10 s: `bots/bot_controller/bot_websocket_client.py`
  `_max_retries = 30`, `_retry_delay_s = 10` (`:39-40`); after the last try the socket is `FAILED` and never
  reconnects (`:127`, `:130-133`). Verified in code 2026-12-02.
- **Connect timing:** the socket is opened only when the bot has its first audio to send
  (`bot_websocket_client_manager.py` `_ensure_started`), with `websockets.sync.client.connect` (default
  `open_timeout` 10 s).
- **Webhook retries:** a failed delivery is retried (`bots/tasks/deliver_webhook_task.py`), with the same
  `idempotency_key`.
- **Chat recipients:** `send_chat_message` takes `to` = `everyone`, `specific_user` (with `to_user_uuid`) or
  `everyone_but_host` (`openapi.yml` `ToEnum`).
- **Incoming chat `to`:** the `chat_messages.update` webhook carries `only_bot` (a private message to the bot) or
  `everyone`: `ChatMessageToOptions` (`bots/models.py:3499-3501`), sent as its label by
  `ChatMessageSerializer.get_to` (`bots/serializers.py:2282-2283`). Verified in code 2026-12-02.
- **Version checked:** release v1.105.3, commit `18c1d679cd5040ac9fdab4a32117ba214de0b21f` (2026-12-02). Every code
  citation in this file is to that commit.
- **License:** Elastic License 2.0 (the repo's `LICENSE`; GitHub reports it as `NOASSERTION`). Not an OSI license:
  using Attendee is free, but offering it as a hosted service is restricted.
- **Webhooks:** signed with HMAC-SHA256 over the JSON body, base64, in `X-Webhook-Signature`. Can be set per bot.
  Triggers: `bot.state_change`, `chat_messages.update`, `participant_events.join_leave`,
  `participant_events.speech_start_stop`, `participant_events.screenshare_start_stop`, `transcript.update`, others.
- **`bot.state_change`:** carries `old_state`, `new_state`, `event_type` (e.g. `meeting_ended`; also sent when a
  participant removes the bot).
- **REST API** (`Authorization: Token <key>`): `POST /api/v1/bots` (create, with `meeting_url`, `bot_name`,
  `websocket_settings`, webhooks), `POST /bots/{id}/send_chat_message`, `POST /bots/{id}/leave`,
  `GET /bots/{id}/participants`, plus calendar endpoints for scheduled bots.
- The bot itself does not appear in participant events.

### Raise hand (verified: searched repos and doc dumps)

- Attendee, Recall.ai, Vexa, MeetingBaaS: no command for the bot to raise its hand, and no event for a person
  raising theirs. Recall's `participant_events.update` payload does not document a raised hand.

## 4. Agent Kernel facts the design leans on (verified on `develop` at 5b7f1f5fa)

- The edge carries PCM16 mono at 24 kHz both ways (`ak-py/src/agentkernel/realtime/audio.py:12`), Attendee's
  highest rate, so no resampling at the edge.
- About a third of `LiveKitEdgeAdapter` is platform-neutral plumbing: the bounded staging queue and sender task
  (`integration/livekit/adapter.py:22`, `:182-183`, `:391-416`), input batching (`:105-107`, `:363-389`), the
  end-of-session control (`:43`, `:246-287`), the stop event / `ending` (`:179`, `:228-236`) and the cross-thread
  hand-off (`:587-591`, `:651-660`).
- `EdgeLifecycleEvent` carries only `session_id` and `start` (`integration/adapter/base.py:553-557`); the
  lifecycle host either starts or stops an edge (`integration/adapter/lifecycle.py:160-173`) and mounts one POST
  route (`:155-158`).
- `StreamHalt` from a post-hook ends the whole call (`realtime/connection.py:696`), so it cannot hold one reply.
  A post-hook returning `None` drops an event (`core/hooks.py:145`).
- Both realtime runners pass native session settings through run options: OpenAI `config` / `model_config`
  (`framework/openai/openai.py:657`), ADK `run_config` (`framework/adk/adk.py:941`). Turning off the model's
  automatic reply is therefore user configuration, not AK code.

## 5. How products in production get into a Meet call (searched 2026-12-02)

| Method | Who uses it | Hears | Speaks as its own participant | Notes |
|---|---|---|---|---|
| Bot participant (a browser that opens the link) | Otter (OtterPilot), Fireflies, tl;dv, Fathom bot mode; Recall.ai says 3000+ companies build on it | Yes | Yes (Attendee, MeetingBaaS, joinly, AgentCall) | Vendor pages describe the visible bot; the headless-browser build is stated only by third parties and Recall's own build guide (not verified per vendor) |
| Chrome extension / desktop app on the user's machine | Otter, Fathom, tl;dv "bot-free" modes | Yes (the user's own device) | No: it can only speak as the user | Not an agent participant |
| Meet Media API ("botless") | Read AI (Mar 2026), Fireflies "Google Meet SDK", Recall botless | Yes | **No** | Needs Developer Preview enrolment of all participants (per a Google forum thread, not verified); shut down 2027-01-15 (verified) |
| Google's own Gemini in Meet | Google | Yes | Built in | Not open to third parties |
| Bots on Demand API | Allowlisted vendors only | n/a | n/a | Load testing: "automated participants that play looping video" (verified, developers.google.com/bots-on-demand) |

- Every product that puts an agent in the call *as its own speaking participant* uses the bot-participant method.
- Recall.ai has a guide that connects meeting bots to a LiveKit agent (recall.ai/blog/how-to-build-a-livekit-agent-for-meetings-with-recall-ai); not read in detail.
- Skipping the lobby (Google help, support.google.com/a/users/answer/12172260, verified 2026-12-02; not re-checked
  against the Feb 2026 bot screening): in a Workspace meeting set to *Trusted* (the default), a guest **invited on
  the Calendar event and signed in to that Google Account** joins without knocking. So a signed-in bot account
  (Attendee `google_meet_settings.use_login`) that is added to the invite skips the lobby. Consumer (free Gmail)
  meetings have no Trusted/Restricted setting.
- AgentCall (pattern-ai-labs/agentcall, MIT): a hosted bot service (agentcall.dev, billed per minute) with an
  agent skill on top; speaks by text-to-speech, not realtime speech-to-speech. Same bot-participant method.

## 6. Live check, Google Meet (2026-12-02, Attendee v1.105.3, local Docker, OpenAI gpt-realtime)

- **Worked:** join, admit, joined webhook, edge start, media socket accepted, greeting, realtime call, the agent speaks. Name mode
  answered when addressed and the reply text appeared in the Meet chat. Barge-in fired. The bot's muted mic icon is normal:
  Attendee unmutes only while audio plays (`ensureMicOn` in `playPCMAudio`). AK logged the media URL as `?nonce=***&token=***`.
- **Choppy speech, root cause (fixed in the edge).** OpenAI sends 250 ms audio deltas about 250 ms apart. Attendee's
  `RealtimeAudioOutputManager.add_chunk` cuts what it receives into 100 ms pieces and throws away a leftover shorter than 100 ms
  when the next audio arrives more than 150 ms later. Measured: ~450 ms lost of 4350 ms. Sending only whole 100 ms pieces (the
  remainder carried to the next delta, the last one padded with silence) lost 0 ms of 6900 ms and of 8400 ms, and the speech was
  smooth. The carried remainder delays audio by about one delta interval, so the example uses `playback_lead_ms: 500`.
- **An AK restart mid-call orphaned the bot**: it kept reconnecting, the new process had no edge (403 on every socket), and the bot sat
  in the meeting deaf and mute. Fixed: a socket with a valid token and no edge starts the edge from the `bot_id` in its first message.
- **Raw error text** (`realtime/connection.py`, `fail_to_connect`) is in the error chunks; the edge now posts only the generic
  message to the chat (a meeting has guests from outside).
- **Attendee's own worker log prints the full media URL** with nonce and token; it cannot be filtered from AK.
- **Operational facts:** joining takes ~20-50 s (Chrome start, Meet page, lobby, Google retries). Google blocks repeated quick joins
  ("You can't join this video call", Attendee issue #758). In Docker, after 5 blocks Attendee tries to recreate a Kubernetes pod,
  fails (no kube-config) and leaves the bot in "Joining", holding the deduplication key. Bots sharing one worker container mix audio
  (Attendee issue #797): one bot per worker, or Attendee's Kubernetes / ephemeral deployment. Automatic leave defaults
  (`automatic_leave_settings`): lobby 15 min, alone 60 s, no maximum uptime.
- **The open items of the design** (the bot's own voice in the mix, the bot's own chat echo) were not answered by this run.
