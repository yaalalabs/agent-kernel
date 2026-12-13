# Attendee Voice Integration

:::caution Experimental
Works with Google Meet today. Zoom and Teams can be added the same way. Built against **Attendee v1.105.3**. The API may change before it is declared stable.
:::

This integration puts an agent in a Google Meet, Zoom or Teams call as a participant that hears the meeting and can speak in it. It uses [Attendee](https://github.com/attendee-labs/attendee), a self-hosted meeting-bot service: Attendee joins the call like a person (a browser that opens the meeting link) and streams the call's audio to Open Agent Kernel over a websocket. Open Agent Kernel adds the participant and nothing else. Whether, when and how the agent speaks, such as "answer only when called by name", is your code on a few hook points.

:::note Attendee's license
Attendee is under the [Elastic License 2.0](https://github.com/attendee-labs/attendee/blob/main/LICENSE), which is not an OSI open-source license. Open Agent Kernel only calls Attendee's API, so its own license is unaffected. Using Attendee yourself is free; offering Attendee itself as a hosted service is restricted, so check that separately.
:::

## Overview

The edge runs in `realtime` execution mode with OpenAI Agents SDK or Google ADK agents, like every realtime edge. Its webhooks, its media socket and the edge itself must reach one process (the IOHandler), as for LiveKit. The example runs everything in that one process on the `in_memory` transport.

## How It Works

1. Your code calls `AttendeeLifecycleAdapter.join(meeting_url, bot_name)`. It asks Attendee to create a bot that carries the session id, a per-join nonce, Open Agent Kernel's webhook URL and a media websocket URL with a token.
2. The bot joins the meeting. When it is in, Attendee sends a signed `bot.state_change` webhook and the adapter starts an `AttendeeEdgeAdapter` for the meeting. One meeting is one session: the session id is the meeting code (Google Meet) or a hash of the link.
3. Attendee connects to `/attendee/media/<session>` and streams the mixed meeting audio (PCM16 mono, 24 kHz, the edge's own rate). The edge batches it and puts it on the input queue.
4. The Agent Runner hands it to the realtime pool, as for [LiveKit](./livekit.md). The model's audio goes back through the Response Handler to the edge, which sends it to the bot, and the reply's text is also posted to the meeting chat.

For the architecture behind these steps, see [Realtime Voice Internals](../architecture/realtime-internals.md).

## Features

- **Realtime voice in a meeting**: the agent hears the meeting's mixed audio and speaks through the bot.
- **Hook points**: your code decides when the agent speaks (for example only when called by name), from each finished sentence or each utterance with its speaker.
- **Meeting chat**: chat to everyone is typed input to the agent; each reply's text is posted to the chat.
- **Meeting events**: participants joining and leaving, speech starting and stopping, and the end of the meeting.
- **Restart recovery**: a call survives a restart of the server; the bot's next media socket starts the edge again, without opening the call a second time. Before a socket starts an edge, Open Agent Kernel asks Attendee whether the bot it names belongs to that join and has not ended (any state but `leaving`, `post_processing`, `ended`, `fatal_error` and `data_deleted`; a bot still in the waiting room passes). A socket that comes before the joined webhook starts the call as usual, opening included, when `join()` ran in the server process; when another process sent the bot (the example's `join.py`), the server cannot tell that socket from a restart, so the bot joins without the opening. A socket that reconnects as the bot leaves starts nothing.
- **Signed traffic only**: webhooks are checked against Attendee's signature, and each join's media socket against a token bound to that join.

## Configuration Steps

You need a running Attendee, an HTTPS tunnel (Attendee only accepts an `https://` webhook and a `wss://` media URL), and these settings:

```bash
export AK_ATTENDEE__URL="http://localhost:8080"                    # Attendee's API
export AK_ATTENDEE__PUBLIC_URL="https://<your-tunnel>.example.com" # Open Agent Kernel's public https:// address
export AK_ATTENDEE__API_KEY="..."                                  # Attendee: Settings > API Keys
export AK_ATTENDEE__WEBHOOK_SECRET="..."                           # Attendee: Settings > Webhooks (base64)
```

```yaml
# config.yaml
execution:
  mode: realtime
attendee:
  agent: max   # the agent that answers; omitted selects the runner's default agent
```

The API key and the webhook secret can also live in your secret provider instead of the environment, under `AK_ATTENDEE__API_KEY` and `AK_ATTENDEE__WEBHOOK_SECRET`; see [Framework-owned credentials](../advanced/secrets.md#framework-owned-credentials). The adapter refuses to start, naming each place a missing setting can be set, if one of the four values is empty, if `public_url` is not `https://`, or if the webhook secret is not base64.

Install the extra: `pip install "agentkernel[attendee,openai,api]"`.

```python
from agentkernel.integration.adapter import EdgeLifecycleRESTRequestHandler
from agentkernel.integration.attendee import AttendeeLifecycleAdapter
from agentkernel.pipeline import IOHandler

lifecycle = AttendeeLifecycleAdapter()
AttendeeLifecycleAdapter.mask_media_token("uvicorn.error")  # keep the media token out of uvicorn's logs
IOHandler.run(handlers=[EdgeLifecycleRESTRequestHandler(lifecycle)])
```

`EdgeLifecycleRESTRequestHandler` hosts the adapter's webhook and, through `extend_router`, the media websocket. Like a messaging webhook it is mounted outside the identity dependency, because Attendee's webhooks carry their own signature (`X-Webhook-Signature`) and the media socket its own token; both are checked by the adapter.

### Sending the bot into a meeting

```python
session_id = await lifecycle.join("https://meet.google.com/abc-defg-hij", "Max", recording_settings={"format": "none"})
```

`join` takes Attendee's own bot fields as keyword options and passes them through unchanged (`google_meet_settings`, `teams_settings`, `automatic_leave_settings`, `join_at`, `recording_settings` and so on). It refuses the fields Open Agent Kernel sets itself (`meeting_url`, `bot_name`, `metadata`, `deduplication_key`, `webhooks`, `websocket_settings`). A recurring meeting keeps its link, so every occurrence continues one session unless you pass your own `session_id`. A second `join` for a meeting the bot is still in is refused by Attendee.

:::danger Put your join route behind the identity dependency
Never expose `join` on the `EdgeLifecycleRESTRequestHandler`: it is mounted outside the identity dependency, so anyone could send the bot into any meeting. Put it on a handler of your own, mounted like any other, as an application would; the [example](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/attendee-voice/google-meet) sends the bot from a script, `join.py`, instead of a route.
:::

Joining takes about 20 to 50 seconds (Chrome starts, opens the Meet page, waits in the lobby, and Google sometimes makes it retry). A guest bot asks to join and the host admits it. A signed-in bot account skips the lobby in a Trusted Workspace meeting, but needs a paid Google Workspace, a bot user and SAML SSO with Attendee as the identity provider: follow [Attendee's guide](https://github.com/attendee-labs/attendee/blob/v1.105.3/docs/signed_in_bots.md) and pass `google_meet_settings={"use_login": True}`. It is optional.

## What the agent does: hook points

The edge has overridable methods; subclass `AttendeeEdgeAdapter` and return your subclass from `create_edge`:

| Method | When |
|---|---|
| `on_input_transcript(text)` | each finished sentence heard in the meeting (needs the model's input transcription on); fast, no speaker |
| `on_utterance(utterance)` | each finished utterance **with its speaker** (`speaker_name`, `speaker_uuid`, `speaker_is_host`, `timestamp_ms`, `duration_ms`, `transcription.transcript`), from Attendee's `transcript.update` webhook |
| `on_meeting_ended(reason)` | once, when the meeting is over for the bot: `reason` is Attendee's `event_type` (`leave_requested`, `meeting_ended`, `left_meeting`, ...), `leave_requested` for `leave()`, `media_lost` when the watchdog makes the bot leave. Not called when the process shuts down. |
| `prompt(text)` | ask the agent to answer aloud; safe from any thread |
| `send_chat(text, to_user_uuid=None)`, `leave()` | command the bot; reach the edge through `StatefulEdgeRegistry.get(session_id)` |
| `on_participant_joined`, `on_participant_left`, `on_speech_started`, `on_speech_stopped` | meeting events |
| `on_private_chat(message)` | a chat message to the bot alone; the agent does not answer it (its voice reply would be public) |
| `publish_transcript(text)` | posts a reply's text to the meeting chat; override it to post nothing |
| `opening_prompt(identity)` | the hello sent once, when the audio socket first connects; `None` sends nothing |

### Example: answer only when called by name

The agent hears the whole meeting but never answers by itself (`create_response: false`); the edge asks it to speak when its name is said:

```python
class NameCalledAttendeeEdge(AttendeeEdgeAdapter):
    NAME_CALLED = re.compile(r"\bmax\b", re.IGNORECASE)

    async def on_input_transcript(self, text: str) -> None:
        if self.NAME_CALLED.search(text):
            self.prompt(f'You were just addressed in the meeting: "{text}". Answer briefly.')


class NameCalledAttendeeLifecycle(AttendeeLifecycleAdapter):
    def create_edge(self, session_id: str) -> AttendeeEdgeAdapter:
        return NameCalledAttendeeEdge(session_id, **self.edge_args(session_id))


lifecycle = NameCalledAttendeeLifecycle()  # in place of AttendeeLifecycleAdapter() in the setup above

OpenAIModule([max_agent]).run_options(
    max_agent,
    model_config={"initial_model_settings": {
        "turn_detection": {"type": "semantic_vad", "create_response": False},
        "input_audio_transcription": {"model": "gpt-4o-mini-transcribe"},
    }},
)
```

The model still hears everything, so its answer uses the whole conversation. The name check covers speech only: the opening hello still plays (return `None` from `opening_prompt` to join silently), and a chat message to everyone is still answered aloud (drop typed text in a pre-hook to gate chat too). This mode waits for the sentence's transcript, so an answer starts about 1 to 2 seconds after the speaker stops; answering every turn (`create_response: true`, no name check) has no such wait.

### Utterances and the end of the meeting

`on_utterance` gets the platform's caption text. For Google Meet and Teams that is Attendee's default when you pass no `transcription_settings` to `join` (free, no credentials); pass Attendee's own `transcription_settings` for more, for example `meeting_closed_captions.google_meet_language`, and `{"enabled": false}` turns it off. Captions are saved only once final, so an utterance arrives after its sentence is done and usually once. `timestamp_ms` is when Attendee first saw the caption, not when it was spoken. Delivery order is not guaranteed, so sort by `timestamp_ms`, and `(speaker_uuid, timestamp_ms)` identifies an utterance Attendee re-sends updated. A meeting event Attendee re-sends is dropped while it is among the last 256 deliveries the edge has seen (`EVENT_DEDUP_MEMORY`); a re-send after that, or after the edge was replaced (a server restart), reaches your hook again, so make a hook that must run once idempotent.

`on_meeting_ended` runs before the edge releases anything and is bounded (5 s), and an exception in it is logged. The meeting is over, so `send_chat` may fail: decide and hand off in the hook, and run long work (an LLM call, an email) in a thread it starts. At 5 s the hook is cancelled and the edge releases without waiting for it; a hook that catches the cancel and keeps working still holds the edge's thread, and a new join of the same meeting, until it returns. A participant removing the bot is also reported as `meeting_ended`, although the meeting may still be going.

## Smooth speech: `playback_lead_ms`

Attendee v1.105.3 cuts the audio it receives into 100 ms pieces and throws away a leftover shorter than that when the next audio arrives more than 150 ms later. OpenAI sends 250 ms deltas about 250 ms apart, so about a tenth of the speech was lost, which sounds choppy. The edge therefore sends only whole 100 ms pieces and carries the remainder into the next delta (the last remainder is padded with silence at the end of the turn, and dropped on a barge-in or an error). The held remainder delays audio by about one delta interval, so set:

```yaml
execution:
  realtime:
    playback_lead_ms: 500
```

The trade-off: when someone talks over the agent, it stops up to about 0.5 s later. The pool's default of 50 ms is shared with other realtime edges and is not changed.

## Who may call

The meeting's audio is staged as one participant, `meeting`, which becomes a `realtime:attendee` principal scoped by the session id; a chat message is staged as its sender instead. With an `authorization` block, grant `provider:realtime:attendee`. **Every voice in the meeting, guests included, shares that one grant.**

## Example Projects

- [`examples/api/attendee-voice/google-meet`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/attendee-voice/google-meet): one folder with a docker-compose that runs Attendee v1.105.3, a `join.py` script, and an OpenAI agent (`server.py`), with the log filter installed.

## Limitations

- **Logs and the media token.** The token is in the media URL's query string, and uvicorn logs a websocket's path with it. Call `AttendeeLifecycleAdapter.mask_media_token("uvicorn.error")` before the server starts to mask it. The adapter does not do it by itself, because the logger belongs to your server and its logging setup. **Attendee's own worker log prints the full media URL, token included, and Open Agent Kernel cannot filter it**: treat Attendee's logs as secret. The token is bound to one join. While that join's edge runs, a token from an earlier join of the same recurring meeting is refused, and so is the token of a join whose end this process saw. After a server restart that memory is gone, but a socket still starts an edge only while Attendee reports the join's bot in a state that has not ended (the waiting room included): treat the token as a credential all the same.
- **Meeting audio runs on the API server's event loop.** Attendee connects *in* to Open Agent Kernel's websocket, so every meeting's audio passes through the API server's event loop (LiveKit's media stays on the edge's own loop). A route that blocks that loop stalls every call.
- **Restarting the server mid-call.** The bot keeps reconnecting. A media socket with a valid token and no running edge starts the edge itself, from the bot id in its first audio message, so the call continues. A join whose end this process already saw is not revived.
- **A bot that loses its socket leaves.** Attendee retries its media socket 30 times, 10 s apart, then gives it up for good; after 330 s without a socket the edge makes the bot leave rather than sit in the meeting deaf and mute.
- **Errors.** A realtime failure posts only the generic `ERROR_MESSAGE` to the meeting chat (a meeting has guests from outside); the real error is logged at WARNING.
- **Auto-leave.** Attendee's `automatic_leave_settings` default to 15 minutes in the lobby and 60 s alone in the meeting, with no maximum uptime; pass the setting to `join` to change it.
- **One bot per worker.** Bots sharing one Attendee worker container mix their audio (Attendee issue #797). For more than one meeting at a time use one bot per worker, or Attendee's Kubernetes deployment.
- **Google may block repeated quick joins** ("You can't join this video call"). Space attempts out and keep the host in the meeting. In Docker, after repeated blocks a bot can stick in "Joining" and hold the deduplication key; make it leave with `POST /api/v1/bots/<id>/leave`, or use a new meeting link.
- **One process.** The webhooks, the media socket and the edge must reach one process, as for the LiveKit edge.
- **No raise hand, no per-participant audio.** The model gets mixed audio; speaker identity reaches your code as meeting events.
