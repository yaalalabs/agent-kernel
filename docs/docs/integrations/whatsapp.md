# WhatsApp

The WhatsApp integration allows you to deploy Open Agent Kernel agents as WhatsApp bots that can respond to messages via the WhatsApp Business API. This integration uses the WhatsApp Cloud API webhooks to provide real-time conversational AI capabilities.

## Overview

The `WhatsAppInboundAdapter` class handles text conversations via WhatsApp Business API webhooks. Text-only deployments use the WhatsApp Cloud API and HTTP clients (the `whatsapp` extra); the optional realtime calling path also uses `aiortc` and `av` (the `whatsapp-calling` extra).

## How It Works

1. When a message is received from WhatsApp, it's verified and authenticated
2. An optional acknowledgement message is sent to the user
3. The question is extracted and passed to your chosen Agent
4. The Agent response is sent back as a WhatsApp message
5. Long messages are automatically split to respect WhatsApp's character limits

## Features

### Supported Message Types

- **Text Messages**: Standard text messages
- **Interactive Messages**: Button and list replies
- **Media Messages**: Images and documents (PDF files only)

### Multimodal Configuration

For enhanced attachment processing with memory and context, configure these environment variables:

```bash
export AK_MULTIMODAL__ENABLED=true              # Enable multimodal support
export AK_MULTIMODAL__MAX_ATTACHMENTS=5         # Keep last N files in session
```

When `AK_MULTIMODAL__ENABLED=true` is set, the system remembers attachments across the conversation thread, allowing users to ask follow-up questions about files they previously sent.

> **Note:** When multimodal is enabled, the `analyze_attachments` tool is automatically attached to your agents at startup.

### Message Handling

- **Automatic Message Splitting**: Messages longer than 4096 characters are automatically split
- **Session Management**: Uses phone number as session ID to maintain conversation context
- **Reply Threading**: Replies are threaded to original messages
- **Signature Verification**: Validates webhook requests using app secret
- **File Size Validation**: Automatic validation and rejection of oversized files

### Security

- **Webhook Signature Verification**: All incoming webhooks are verified using HMAC-SHA256
- **Token Authentication**: Uses verify token for webhook setup
- **Secure API Calls**: All API calls use Bearer token authentication

## WhatsApp Business API Setup

### Prerequisites

Please follow the steps at [WhatsApp Cloud API Get Started Guide](https://developers.facebook.com/docs/whatsapp/cloud-api/get-started)

### Configuration Steps

1. **Create a WhatsApp Business App**
   - Login to WhatsApp developer account
   - Create a new app and select "Business" type
   - Add WhatsApp product to your app

2. **Get Your Credentials**
   - **Phone Number ID**: This is the test number you are given or it could be an actual business phone number you have set up. Test number can be found in WhatsApp > Getting Started
   - **Access Token**: Generate a permanent token in WhatsApp > Getting Started
   - **App Secret**: Used to verify webhook signatures. It is optional for text-only integrations but required for voice calling.
   - **Verify Token**: Create your own secure random string for webhook verification

3. **Configure Webhook**
   - Go to WhatsApp > Configuration
   - Edit webhook
   - Set callback URL: `https://your-domain.com/whatsapp/webhook`
   - Set verify token: Your chosen verify token
   - Subscribe to `messages` webhook field

### Required Environment Variables

```bash
export AK_WHATSAPP__VERIFY_TOKEN="your_verify_token"  # Used when verification of the webhook URL is required
export AK_WHATSAPP__ACCESS_TOKEN="your_permanent_access_token"
export AK_WHATSAPP__APP_SECRET="your_app_secret"  # Optional
export AK_WHATSAPP__PHONE_NUMBER_ID="your test or business whatsapp phone number"
export AK_WHATSAPP__API_VERSION="v24.0"  # Optional, defaults to v24.0
```

> **Secret providers:** these credentials can also live in your configured secret provider (AWS SSM Parameter Store, mounted Kubernetes Secrets) instead of the environment; see [Framework-owned credentials](../advanced/secrets.md#framework-owned-credentials). The keys they are read under are set by `whatsapp.access_token_key`, `verify_token_key` and `app_secret_key` in `config.yaml`, defaulting to the names above.

### Webhook Verification

The handler automatically responds to WhatsApp's webhook verification challenge via `<hosted URL>/whatsapp/webhook` (e.g., `http://localhost:8000/whatsapp/webhook`). When you configure the webhook URL in Meta's developer portal, WhatsApp will send a GET request to verify the endpoint. The handler processes this automatically.

## Implementation

### Basic Integration

Here's a simple example of setting up a WhatsApp integration:

```python
from agents import Agent as OpenAIAgent
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agentkernel.openai import OpenAIModule
from agentkernel.whatsapp import WhatsAppInboundAdapter

# Create your agent
general_agent = OpenAIAgent(
    name="general",
    handoff_description="Agent for general questions",
    instructions="You provide assistance with general queries. Give short and clear answers",
)

# Initialize the OpenAI module with your agent
OpenAIModule([general_agent])

# Create and run the server with WhatsApp handler
if __name__ == "__main__":
    IOHandler.run(handlers=[WebhookRESTRequestHandler(WhatsAppInboundAdapter())])
```


:::note Mounting
Integrations run on the queue execution pipeline, so they are mounted with `IOHandler.run(...)`
rather than `RESTAPI.run(...)`. The webhook answers as soon as the message is queued; the agent
runs behind it, so a slow model call can no longer become a platform delivery timeout.
:::

:::caution Attachments need multimodal storage
Attachment bytes are stored before the request is queued, so a message carrying an image or a file
requires `multimodal.enabled: true` with a shared `storage_type` (`in_memory`, `redis` or
`dynamodb`). `session_cache` is rejected: the agent runs in a different process and would never
see it.
:::

## Configuration Options

### config.yaml

```yaml
whatsapp:
  agent: "general"  # Name of the agent to handle WhatsApp messages
  agent_acknowledgement: "Processing your request..."  # Optional acknowledgement message before answering the query
  api_version: "v21.0"  # Optional
```

It is strongly recommended not to keep secrets and keys in the config file. Set them as environment variables.

## Testing

### Local Development

The `WhatsAppInboundAdapter` listens on `/whatsapp/webhook`, hence you need to set up the webhook URL as `https://<your-domain-or-ip>:<port>/whatsapp/webhook`

During URL registration, WhatsApp sends a challenge to the URL before enabling. The `WhatsAppInboundAdapter` handles this, hence you don't need any separate code to activate.

You can use https://pinggy.io/ or similar for local testing (e.g., `ssh -p 443 -R0:localhost:8000 a.pinggy.io`). [How to use pinggy to test Slack](https://pinggy.io/blog/how_to_get_slack_webhook/)

**Using ngrok:**
```bash
ngrok http 8000
```

**Using pinggy:**
```bash
ssh -p443 -R0:localhost:8000 a.pinggy.io
```

A detailed example is provided in the examples section.

### Testing Steps

1. Start your local server
2. Set up the tunnel
3. Configure WhatsApp webhook with tunnel URL
4. Send a test message to your WhatsApp Business number
5. Check logs for request/response flow

## Advanced Usage

### Custom Message Handling

You can extend the handler for custom behavior:

```python
from agentkernel.whatsapp import WhatsAppInboundAdapter

class CustomWhatsAppHandler(WhatsAppInboundAdapter):
    async def _handle_message(self, message: dict, value: dict):
        # Add custom preprocessing
        message_text = message.get("text", {}).get("body", "")

        # Custom logic here
        if message_text.startswith("/help"):
            await self._send_message(
                message["from"],
                "Available commands: ...",
                message["id"]
            )
            return

        # Call parent handler
        await super()._handle_message(message, value)
```

## Voice calls

Open Agent Kernel can answer user-initiated WhatsApp Business calls directly over WebRTC and send
their audio through the existing realtime execution pipeline. Calls use the same
`/whatsapp/webhook` callback as messages, but the voice handler is
`WhatsAppWebhookRESTRequestHandler`; existing text deployments can keep using
`WebhookRESTRequestHandler(WhatsAppInboundAdapter())`.

The calling handler requires `whatsapp.app_secret` so it can authenticate call webhooks. Install
the `whatsapp-calling` extra, which adds the WebRTC dependencies (`aiortc` and `av`) to the
WhatsApp ones. A text-only deployment keeps the lighter `whatsapp` extra:

```bash
uv add "agentkernel[api,openai,whatsapp-calling]"
```

Configure a realtime agent and a long-running process:

```yaml
execution:
  mode: realtime
  realtime:
    playback_lead_ms: 250  # audio held ahead of playback; a late chunk otherwise plays as a gap
whatsapp:
  agent: general
  calling:
    ice_servers:
      - urls: ["stun:stun.l.google.com:19302"]
      # For TURN, set username and credential, or use credential_key with SecretManager.
```

The runnable [WhatsApp voice example](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/whatsapp-voice)
shows the `RealtimeAgent`, handler, and `IOHandler.run(...)` setup. A container or VM with a
publicly reachable UDP candidate is required; configure a TURN server when direct UDP connectivity
is unavailable. AWS Lambda is not supported because it cannot keep the WebRTC edge alive after a
webhook request returns.

### Voice only: text is not answered in realtime mode

The calling handler needs `execution.mode: realtime`, and a process in realtime mode answers
calls only. A text message that reaches it is checked against the app secret and acknowledged to
Meta, but it is not sent to the agent: the realtime pipeline would open a billed model session
whose reply has no live call to reach. The sender gets no reply, and the server logs the skipped
delivery at debug level. Serve WhatsApp text from a separate process that runs
in a non-realtime mode with `WebhookRESTRequestHandler(WhatsAppInboundAdapter())`. Meta delivers
both `messages` and `calls` to one callback URL, so that split needs a proxy that forwards each
delivery by its `field`. Serving both from one process is tracked in
[#1100](https://github.com/open-agent-kernel/agent-kernel/issues/1100).

### Audio quality

- Keep `execution.realtime.playback_lead_ms` at 250 or more. The default of 50 ms is too small for
  this edge: any chunk that arrives late plays as a short gap, which sounds like choppy speech.
- Run the server on a host whose only network interfaces are ones that can reach the internet,
  such as a container or VM. On a laptop with Docker or Multipass bridges, WebRTC can pick a bridge
  address that is down, and the call then sounds choppy and drops with
  `Consent to send expired` in the log.

### Meta setup and calling limitations

1. In Meta's WhatsApp Business settings, enable calling with
   `POST /{phone_number_id}/settings` and `{"calling":{"status":"ENABLED"}}`.
2. Subscribe the app to the `calls` webhook field. Keep the existing `messages` subscription and
   configure both to the same `/whatsapp/webhook` callback URL.
3. Make sure the app is subscribed to the WhatsApp Business Account, or no webhook reaches your
   server: `GET /{waba_id}/subscribed_apps` must list your app, and
   `POST /{waba_id}/subscribed_apps` adds it.
4. Meta requires the business account to have a messaging limit of at least 2,000 unique
   recipients. This does not apply to the public test number from the app dashboard, which is
   enough to test calls; the caller's phone must be on that number's recipient list. Calls outside
   configured `call_hours` are blocked. Enabling SIP disables calling webhooks.
5. Meta changes to calling client settings can take up to seven days to reach WhatsApp clients.
6. Call from the WhatsApp mobile app. WhatsApp Web and Desktop cannot call a business.

Set `AK_WHATSAPP__APP_SECRET` alongside the existing WhatsApp access token, phone-number ID, and
verify token. The app secret remains optional for a text-only handler, but is mandatory when
constructing `WhatsAppWebhookRESTRequestHandler`.

See the runnable [WhatsApp voice example](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/whatsapp-voice)
for complete credentials, startup, and Meta configuration instructions.

## Troubleshooting

### Common Issues

**Webhook verification fails:**
- Ensure verify token in config matches what you set in Meta developer portal
- Check that your endpoint is accessible via HTTPS
- Verify the callback URL is correct

**Messages not being received:**
- Check webhook subscription is active
- Verify phone number is added to WhatsApp Business
- Check app secret and access token are correct
- Review server logs for errors

**Authentication errors:**
- Ensure access token is a permanent token, not temporary
- Verify phone number ID is correct
- Check token hasn't expired

**Messages not sending:**
- Verify access token has correct permissions
- Check phone number is verified and active
- Ensure recipient number is in correct format (no + or spaces)
- Review Meta Business Suite for any restrictions

### Debug Logging

## Example Projects

Complete working examples are available in the **examples/api/whatsapp** and
**examples/api/whatsapp-voice** directories.

## References

- [WhatsApp Cloud API Documentation](https://developers.facebook.com/docs/whatsapp/cloud-api)
- [Getting Started Guide](https://developers.facebook.com/docs/whatsapp/cloud-api/get-started)
- [Webhook Reference](https://developers.facebook.com/docs/whatsapp/cloud-api/webhooks)
- [Message Templates](https://developers.facebook.com/docs/whatsapp/message-templates)
- [Meta for Developers](https://developers.facebook.com/)