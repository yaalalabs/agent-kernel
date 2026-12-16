---
name: ak-add-integration
description: >
  Add a messaging platform integration to an existing Open Agent Kernel project.
  This skill guides you through adding Slack, WhatsApp, Messenger, Instagram,
  Telegram, Teams, or Gmail integration by generating configuration, updating dependencies,
  and setting up webhook handlers. Designed for users extending their agents.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: user
---

# Add a Messaging Integration

Use this skill to add a messaging platform integration to your Open Agent Kernel project.

## Instructions for the Agent

When the user wants to add a messaging integration, follow this workflow:

### Step 1: Identify the Project

Check the user's current project for:
- An existing `pyproject.toml` with `agentkernel` dependency
- An agent definition file (e.g., `app.py`, `server.py`, `demo.py`)
- An existing `config.yaml`

If not found, suggest using the `ak-init` skill first.

### Step 2: Ask Which Integration

Which messaging platform would you like to integrate?

1. **Slack** — Bot that responds in Slack channels and threads
2. **WhatsApp** — Bot via WhatsApp Business API (Meta), for text or realtime voice calls
3. **Facebook Messenger** — Bot via Messenger Platform (Meta)
4. **Instagram** — Bot via Instagram Messaging API (Meta)
5. **Telegram** — Bot via Telegram Bot API
6. **Teams** — Bot via Microsoft Teams (Azure Bot Framework)
7. **Gmail** — Email-based agent via Gmail API (polling)

### Step 3: Generate Changes

The snippets below mount each integration with `IOHandler.run(...)`, the local/containerized
pipeline. **If the project deploys on AWS Lambda** (the `ak-serverless` Terraform module), host the
same handler in the request-handler Lambda instead, and add the platform extra to both the
request-handler and the response-handler packages (`agentkernel[aws,<platform>]`, not the `api` extra):

```python
# lambda_request_handler.py
from agentkernel.aws import Lambda, LambdaWebhookHost
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.slack import SlackInboundAdapter  # or the platform's inbound adapter

slack = LambdaWebhookHost(WebhookRESTRequestHandler(SlackInboundAdapter()))


@Lambda.register("/slack/events", method="POST")  # the adapter's webhook_path
def slack_events(event, context):
    return slack.handle(event, context)


handler = Lambda.handler
```

- WhatsApp, Messenger and Instagram also register the handshake:
  `Lambda.register("/<platform>/webhook", method="GET")(host.challenge)`.

- It needs `queue_mode = true` and `execution_mode = "rest"` or `"rest_polling"`
  (`LambdaWebhookHost` refuses the streaming modes), `execution.queues.type: sqs` in
  `config.yaml`, and a response store (`create_dynamodb_response_store = true`).
- Declare the webhook route in Terraform: `gateway_endpoints = [{ path = "/slack/events", method = "POST" }]`
  (WhatsApp, Messenger and Instagram also need `GET` on their path for the handshake).
- Put the platform credentials in both `request_handler.environment_variables` and
  `response_handler.environment_variables`. WhatsApp, Messenger and Instagram need their `app_secret`
  and Telegram its `webhook_secret`: `LambdaWebhookHost` refuses to start without them.
  Alternatively keep them out of the environment: an empty credential field is resolved through
  `SecretManager` (environment, then the configured secret provider such as `aws_ssm`) under the key its
  `<field>_key` config names (`slack.bot_token_key`, `whatsapp.access_token_key`, ...); with
  `ssm_enabled = true` the response handler gets SSM access too.
- Behind an API Gateway authorizer, pass
  `bypass=WebhookRouteMatcher.for_integrations("<platform>")` to `APIGatewayAuthorizer` and set
  `result_ttl_in_seconds = 0` (see the `ak-cloud-deploy` skill, AWS Serverless). The authorizer
  itself takes no validator: the `identity` block in the `config.yaml` packaged with it names the
  provider that authenticates every non-webhook request.
- Platform senders reach the agent as a `Principal` built at the edge (`provider:
  messaging:<platform>`, the platform user id as `subject`, the workspace or tenant as `namespace`),
  so tools reading `ToolContext.get().principal` work on every channel; no bearer token is
  involved on webhook routes.
- Gmail (polling) is not supported on Lambda.

#### For Slack

**1. Update pyproject.toml dependencies:**

Add `slack` to the extras:
```toml
dependencies = [
    "agentkernel[openai,api,slack]>=0.10.2",
]
```

**2. Update config.yaml:**

```yaml
slack:
  agent_acknowledgement: "I'm processing your request"
  # agent: general  # Optional: specify which agent handles Slack messages
```

**3. Update the server file:**

```python
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agentkernel.slack import SlackInboundAdapter
# ... existing agent imports and definitions ...

if __name__ == "__main__":
    IOHandler.run(handlers=[WebhookRESTRequestHandler(SlackInboundAdapter())])
```

**4. Environment variables needed:**

```bash
export SLACK_BOT_TOKEN="xoxb-..."          # Bot User OAuth Token
export SLACK_SIGNING_SECRET="..."          # App signing secret
```

**5. Setup instructions:**
- Create a Slack App at https://api.slack.com/apps
- Enable **Event Subscriptions** → set Request URL to `https://<your-domain>/slack/events`
- Subscribe to bot events: `message.channels`, `message.groups`, `message.im`, `message.mpim`
- Install the app to your workspace
- Copy Bot Token and Signing Secret to environment variables

---

#### For WhatsApp

**1. Update pyproject.toml:**

```toml
dependencies = [
    "agentkernel[openai,api,whatsapp]>=0.10.2",
]
```

**2. Update config.yaml:**

```yaml
whatsapp:
  verify_token: "your-verify-token"
  # agent: general
  # access_token and phone_number_id set via env vars
```

**3. Update the server file:**

```python
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agentkernel.whatsapp import WhatsAppInboundAdapter
# ... existing agent imports and definitions ...

if __name__ == "__main__":
    IOHandler.run(handlers=[WebhookRESTRequestHandler(WhatsAppInboundAdapter())])
```

**4. Environment variables:**

```bash
export AK_WHATSAPP__ACCESS_TOKEN="..."         # WhatsApp Business API access token
export AK_WHATSAPP__PHONE_NUMBER_ID="..."      # Phone number ID from Meta
export AK_WHATSAPP__APP_SECRET="..."           # App secret for signature verification
```

**5. Setup instructions:**
- Create a Meta App at https://developers.facebook.com
- Set up WhatsApp Business API
- Configure webhook URL: `https://<your-domain>/whatsapp/webhook`
- Set verify token to match your `config.yaml`

**Optional: realtime voice calling**

If the user wants to answer WhatsApp Business calls rather than only text messages, use a
`RealtimeAgent`, set `execution.mode: realtime`, and mount the calling handler on the existing
callback:

```python
from agentkernel.integration.whatsapp import WhatsAppWebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler

if __name__ == "__main__":
    IOHandler.run(handlers=[WhatsAppWebhookRESTRequestHandler()])
```

Install `agentkernel[api,openai,whatsapp-calling]` (text-only keeps `whatsapp`), set `AK_WHATSAPP__APP_SECRET`, and add
`whatsapp.calling.ice_servers` when a TURN server is needed. In Meta, enable calling, subscribe to
both `messages` and `calls` on the same callback, and check its recipient-limit and `call_hours`
requirements. This needs a long-running host with public UDP/TURN connectivity; AWS Lambda is not
supported. See the [WhatsApp voice guide](https://openagentkernel.ai/docs/integrations/whatsapp#voice-calls)
and `examples/api/whatsapp-voice/`.

---

#### For Facebook Messenger

**1. Update pyproject.toml:**

```toml
dependencies = [
    "agentkernel[openai,api,messenger]>=0.10.2",
]
```

**2. Update config.yaml:**

```yaml
messenger:
  verify_token: "your-verify-token"
  # agent: general
```

**3. Update the server file:**

```python
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agentkernel.messenger import MessengerInboundAdapter
# ... existing agent imports and definitions ...

if __name__ == "__main__":
    IOHandler.run(handlers=[WebhookRESTRequestHandler(MessengerInboundAdapter())])
```

**4. Environment variables:**

```bash
export AK_MESSENGER__ACCESS_TOKEN="..."
export AK_MESSENGER__APP_SECRET="..."
```

**5. Setup instructions:**
- Create a Meta App and add Messenger product
- Configure webhook: `https://<your-domain>/messenger/webhook`
- Subscribe to `messages` events

---

#### For Instagram

**1. Update pyproject.toml:**

```toml
dependencies = [
    "agentkernel[openai,api,instagram]>=0.10.2",
]
```

**2. Update config.yaml:**

```yaml
instagram:
  verify_token: "your-verify-token"
  # agent: general
```

**3. Update the server file:**

```python
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agentkernel.instagram import InstagramInboundAdapter

if __name__ == "__main__":
    IOHandler.run(handlers=[WebhookRESTRequestHandler(InstagramInboundAdapter())])
```

**4. Environment variables:**

```bash
export AK_INSTAGRAM__ACCESS_TOKEN="..."
export AK_INSTAGRAM__INSTAGRAM_ACCOUNT_ID="..."
```

---

#### For Telegram

**1. Update pyproject.toml:**

```toml
dependencies = [
    "agentkernel[openai,api,telegram]>=0.10.2",
]
```

**2. Update config.yaml:**

```yaml
telegram:
  # agent: general
  # bot_token set via env var
```

**3. Update the server file:**

```python
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agentkernel.telegram import TelegramInboundAdapter

if __name__ == "__main__":
    IOHandler.run(handlers=[WebhookRESTRequestHandler(TelegramInboundAdapter())])
```

**4. Environment variables:**

```bash
export AK_TELEGRAM__BOT_TOKEN="..."            # From @BotFather
export AK_TELEGRAM__WEBHOOK_SECRET="..."       # Your webhook secret
```

**5. Setup instructions:**
- Create a bot via Telegram @BotFather
- Set webhook: `https://api.telegram.org/bot<token>/setWebhook?url=https://<your-domain>/telegram/webhook`

---

#### For Gmail

**1. Update pyproject.toml:**

```toml
dependencies = [
    "agentkernel[openai,api,gmail]>=0.10.2",
]
```

**2. Update config.yaml:**

```yaml
gmail:
  poll_interval: 30        # seconds between email checks
  label_filter: "INBOX"    # Gmail label to monitor
  token_file: "token.json" # OAuth token file path
  # agent: general
```

**3. Update the server file:**

```python
from agentkernel.gmail import GmailInboundAdapter
from agentkernel.integration.adapter import PollerRunner
from agentkernel.pipeline import IOHandler

if __name__ == "__main__":
    IOHandler.run(pollers=[PollerRunner(GmailInboundAdapter())])
```

**4. Setup instructions:**
- Create a Google Cloud project
- Enable Gmail API
- Create OAuth 2.0 credentials
- Download `credentials.json` and run the OAuth flow to generate `token.json`

---

#### For Teams

**1. Update `pyproject.toml`:**

```toml
dependencies = [
    "agentkernel[openai,api,teams]>=0.10.2",
]
```

**2. Update `config.yaml`:**

```yaml
teams:
  agent_acknowledgement: "I'm processing your request"
  # agent: general
  # app_id, app_password, tenant_id can be set via env vars
```

**3. Update the server file:**

```python
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agentkernel.teams import TeamsInboundAdapter

if __name__ == "__main__":
    IOHandler.run(handlers=[WebhookRESTRequestHandler(TeamsInboundAdapter())])
```

**4. Environment variables:**

```bash
export AK_TEAMS__APP_ID="<azure-app-client-id>"
export AK_TEAMS__APP_PASSWORD="<azure-app-client-secret>"
export AK_TEAMS__TENANT_ID="<tenant-id>"   # Leave empty for a multi-tenant bot
```

**5. Setup instructions:**
- Create a bot registration in Azure Bot Service
- Set messaging endpoint to `https://<your-domain>/teams/messages`
- Add Microsoft Teams channel in Azure Bot configuration
- Install or publish the Teams app in your tenant via Developer Portal
- Attachments whose download URL is not pre-authenticated need `tenant_id` set plus the
  `Sites.Read.All` **Office 365 SharePoint Online** application permission (admin consent)

---

### Step 4: Multiple Integrations

Multiple integrations can run simultaneously:

```python
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agentkernel.slack import SlackInboundAdapter
from agentkernel.whatsapp import WhatsAppInboundAdapter
from agentkernel.telegram import TelegramInboundAdapter

if __name__ == "__main__":
    IOHandler.run(
        handlers=[
            WebhookRESTRequestHandler(SlackInboundAdapter()),
            WebhookRESTRequestHandler(WhatsAppInboundAdapter()),
            WebhookRESTRequestHandler(TelegramInboundAdapter()),
        ]
    )
```

Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,slack,whatsapp,telegram]>=0.10.2",
]
```

### Step 5: Verify

After making changes:
1. Run `uv sync` to install new dependencies
2. Set environment variables for the integration
3. Start the server: `python server.py`
4. Check health: `curl http://localhost:8000/health`
5. Configure the platform webhook to point to your server URL

---

### What to Do Next

Your messaging integration is connected. Here's what you might do next:

- **Add more tools & agents** → Use the `ak-build` skill to add new tools and agents that handle platform-specific interactions.
- **Add guardrails** → Use the `ak-add-capabilities` skill to add input/output guardrails — especially important for public-facing messaging channels.
- **Deploy to cloud** → Use the `ak-cloud-deploy` skill to deploy your agent to AWS or Azure so your webhook endpoints are publicly accessible.
- **Set up testing** → Use the `ak-test` skill to test your agent's responses before going live.
