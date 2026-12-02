# Open Agent Kernel Realtime Voice in Google Meet (Attendee, OpenAI)

> **Experimental.** Google Meet is tested. Zoom and Microsoft Teams go through the same code and are not tested.

This example puts an Agent Kernel voice agent into a Google Meet call as a participant, powered by the **OpenAI Realtime API**. The
agent hears the meeting and speaks into it, and its reply text is posted to the meeting chat. It uses the `in_memory` queue transport,
so the Attendee edge (the Front Door) and the Agent Runner (the Brain) run as threads inside one Python process.

[Attendee](https://github.com/attendee-labs/attendee) is a separate, self-hosted meeting-bot service (Elastic License 2.0, not an
OSI open-source license: using it is free, but offering Attendee itself as a hosted service is restricted). It joins the call like a
person, a browser that opens the meeting link, and streams the call's audio to Agent Kernel over a websocket it opens itself. Agent
Kernel only calls Attendee's API, so its own license is unaffected.

```
Google Meet  <-->  Attendee bot (Docker)  --webhooks + media websocket-->  Agent Kernel (server.py)  <-->  OpenAI Realtime
```

## What you need

- Docker, `uv`, a Google Meet link and an OpenAI API key with Realtime access.
- An HTTPS tunnel to this machine, for example [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/)
  or [ngrok](https://ngrok.com): Attendee calls Agent Kernel's webhook (`https://`) and opens its media websocket (`wss://`), and it
  accepts nothing else.
- A second person, or a second device, to talk to the bot from.

## 1. Start Attendee

Attendee's API is published on host port **8080**, so it does not clash with Agent Kernel on 8000. [`docker-compose.yaml`](docker-compose.yaml)
builds Attendee v1.105.3 (the version this was tested against) from its git tag, which takes about 5 minutes the first time.

```bash
docker compose build        # first: the build log must not end up in attendee.env
touch attendee.env
docker compose run --rm -T attendee-app python init_env.py \
  | sed -E "s/^(DJANGO_SECRET_KEY)=(.*)\$/\1='\2'/" > attendee.env    # once: Attendee's own keys (git-ignored)
docker compose up
```

In a second terminal, once the services are up: `docker compose exec attendee-app python manage.py migrate` (once).

Open <http://localhost:8080> and sign up. The confirmation link is printed in the `attendee-app` logs and says `:8000`: change it to
`:8080`. Then in the dashboard:

- **Settings > API Keys**: create a key. This is `AK_ATTENDEE__API_KEY`.
- **Settings > Webhooks**: copy the project's **webhook secret** (base64). This is `AK_ATTENDEE__WEBHOOK_SECRET`.

## 2. Start the tunnel

```bash
cloudflared tunnel --url http://localhost:8000     # or: ngrok http 8000
```

The `https://...` address it prints is `AK_ATTENDEE__PUBLIC_URL`. A quick tunnel gets a new address on every run, so export it again.

## 3. Start the server

```bash
./build.sh                          # or ./build.sh local, to use your checkout's wheel (cd ak-py && ./build.sh first)

export OPENAI_API_KEY="sk-..."
export AK_ATTENDEE__URL="http://localhost:8080"
export AK_ATTENDEE__PUBLIC_URL="https://<your-tunnel>"
export AK_ATTENDEE__API_KEY="..."
export AK_ATTENDEE__WEBHOOK_SECRET="..."

uv run server.py
```

It fails at start-up, naming the setting, if an `AK_ATTENDEE__*` value is missing, if the public URL is not `https://`, or if the
webhook secret is not base64. The `IOHandler` spins up the `AgentRunner` in the background to process the audio.

## 4. Send the bot into the meeting

Start a Google Meet (or open one you have a link to), then, with the same environment variables exported:

```bash
uv run python join.py https://meet.google.com/abc-defg-hij "Agent"
```

The bot joins as a **guest**: it shows up as **Agent** asking to join, and you click **Admit**. Joining takes **20-50 s**. The session
id is the meeting code, so one meeting is one session.

| You do | You should see and hear |
|---|---|
| Admit the bot | `Starting the Attendee edge for session abc-defg-hij`, then `Attendee media socket attached`, then a short hello |
| Say "What's the weather in Paris?" | The bot answers aloud; its words also appear in the meeting chat |
| Talk over the bot while it speaks | It stops (barge-in), up to ~0.5 s later (`playback_lead_ms: 500`, see the docs page) |
| Type a message to everyone in the meeting chat | It is read as typed text and answered aloud |
| Let everyone leave | Attendee ends the bot after 60 s alone; the edge stops |

## Notes

- Agent Kernel's media token is masked in its own logs by `AttendeeLifecycleAdapter.mask_media_token` (one line in `server.py`). **Attendee's worker log prints
  the full media URL, token included, and nothing here can filter that**: treat Attendee's logs as secret.
- To answer only when called by name, take notes, or change what the bot does with what it hears, see the **What the agent does** section of the
  [Attendee docs page](../../../docs/docs/integrations/attendee.md): Agent Kernel gives hook points; the behaviour is your code.
- Bots that share one Attendee worker container mix their audio (Attendee issue #797): run one bot per worker, or Attendee's Kubernetes
  deployment, for more than one meeting at a time.
