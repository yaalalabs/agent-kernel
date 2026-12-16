# WhatsApp Integration

WhatsApp Business API integration for Open Agent Kernel using webhooks.

The `WhatsAppInboundAdapter` class handles text conversations via WhatsApp Business API webhooks. The optional realtime calling path uses `WhatsAppWebhookRESTRequestHandler` and the realtime execution pipeline over direct WebRTC. Text-only deployments use HTTP clients (the `whatsapp` extra); voice calling also requires `aiortc` and `av` (the `whatsapp-calling` extra).

## How It Works

1. When a message is received from WhatsApp, it's verified and authenticated
2. An optional acknowledgement message is sent to the user
3. The question is extracted and passed to your chosen Agent
4. The Agent response is sent back as a WhatsApp message
5. Long messages are automatically split to respect WhatsApp's character limits

## WhatsApp Business API Setup

### Prerequisites
Please follow the steps in here ( https://developers.facebook.com/docs/whatsapp/cloud-api/get-started)

### Configuration Steps

1. **Create a WhatsApp Business App**
   - Login to whats app developer account
   - Create a new app and select "Business" type
   - Add WhatsApp product to your app

2. **Get Your Credentials**
   - **Phone Number ID**: This is the test number you are given or it could be an actual business phone number you have setup. Test number can be found in WhatsApp > Getting Started
   - **Access Token**: Generate a permanent token in WhatsApp > Getting Started
   - **App Secret**: A token is an optional validation to verify that the webhook is called from WhatsApp. This is recommended, but the handler will work without setting this
   - **Verify Token**: Create your own secure random string for webhook verification

3. **Configure Webhook**
   - Go to WhatsApp > Configuration
   - Edit webhook
   - Set callback URL: `https://your-domain.com/whatsapp/webhook`
   - Set verify token: Your chosen verify token
   - Subscribe to `messages` webhook field

### Required Environment Variables

```bash
export AK_WHATSAPP__VERIFY_TOKEN="your_verify_token" # Used when verification of the webhook URL is required
export AK_WHATSAPP__ACCESS_TOKEN="your_permanent_access_token"
export AK_WHATSAPP__APP_SECRET="your_app_secret"  # Optional.
export AK_WHATSAPP__PHONE_NUMBER_ID="your test or business whats app phone number"
export AK_WHATSAPP__API_VERSION="v24.0"  # Optional, defaults to v24.0
```

### Webhook Verification
The handler automatically responds to WhatsApp's webhook verification challenge via  <hosted URL>/whatsapp/webhook. (E.g. http://localhost:8000/whatsapp/webhook). When you configure the webhook URL in Meta's developer portal, WhatsApp will send a GET request to verify the endpoint. The handler processes this automatically.

## Simple WhatsApp Integration Code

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

# Initialize module with agent
OpenAIModule([general_agent])

if __name__ == "__main__":
    IOHandler.run(handlers=[WebhookRESTRequestHandler(WhatsAppInboundAdapter())])
```

For realtime voice calls, use `RealtimeAgent`, set `execution.mode: realtime`, and mount
`WhatsAppWebhookRESTRequestHandler()` instead. See the runnable
[WhatsApp voice example](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/whatsapp-voice)
and [voice calling guide](https://openagentkernel.ai/docs/integrations/whatsapp#voice-calls). The
calling handler requires the app secret and the `whatsapp-calling` extra, and cannot run on AWS
Lambda. A realtime-mode process answers calls only: text sent to it is acknowledged but not sent
to the agent, so serve text from a separate non-realtime process.

## Configuration Options

### config.yaml

```yaml
whatsapp:
  agent: "general"  # Name of the agent to handle WhatsApp messages
  agent_acknowledgement: "Processing your request..."  # Optional acknowledgement message before answering the query
  api_version: "v21.0"  # Optional
```
It is strongly recommended not to keep secrets and keys in the config file. Set them as env variables

## Features

### Supported Message Types

- **Text Messages**: Standard text messages
- **Interactive Messages**: Button and list replies
- **Media Messages**: Images and documents (PDF files only)

### Message Handling

- **Automatic Message Splitting**: Messages longer than 4096 characters are automatically split
- **Session Management**: Uses phone number as session ID to maintain conversation context
- **Reply Threading**: Replies are threaded to original messages
- **Signature Verification**: Validates webhook requests using app secret

### Security

- **Webhook Signature Verification**: All incoming webhooks are verified using HMAC-SHA256
- **Token Authentication**: Uses verify token for webhook setup
- **Secure API Calls**: All API calls use Bearer token authentication

## Testing

### Local Development
The WhatsAppInboundAdapter listens on /whatsapp/webhook, hence you need to setup the webhook URL as `https://<your-domain-or-ip>:<port>/whatsapp/webhook`

During URL registration, WhatsApp sends a challenge to the URL before enabling. The WhatsAppInboundAdapter handles this, hence you don't need any separate code to activate.

You can use https://pinggy.io/ or similar for local testing (e.g. ssh -p 443 -R0:localhost:8000 a.pinggy.io). [How to use pinggy to test Slack](https://pinggy.io/blog/how_to_get_slack_webhook/)

**Using ngrok:**
```bash
ngrok http 8000
```

**Using pinggy:**
```bash
ssh -p443 -R0:localhost:8000 a.pinggy.io
```

A detailed example is provided in the examples section.

### Multimodal Features

The integration supports full file and image analysis, allowing agents to retain files in memory across the conversation thread if multimodal support is enabled.

**File Size Limits:**
- Default: 20 MB per file (configurable via `api.max_file_size`)
- Base64 encoding overhead applies automatically

**Multimodal Configuration:**
To enable your agent to remember files across messages, configure these environment variables:
```bash
export AK_MULTIMODAL__ENABLED=true              # Enable multimodal memory
export AK_MULTIMODAL__MAX_ATTACHMENTS=5         # Keep last N files in session
```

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

Agent Kernel auto-configures logging on import. To enable debug logging, use environment variables or configuration files:

**Using environment variables:**
```bash
export AK_LOGGING__AK__LEVEL=DEBUG  # Agent Kernel logger level
export AK_LOGGING__SYSTEM__LEVEL=DEBUG  # System/root logger level
```

**Using config.yaml:**
```yaml
logging:
  ak:
    level: DEBUG
  system:
    level: DEBUG
```

For more information, see the [Configuration documentation](../../../../../docs/docs/core-concepts/configuration.md).

## API Rate Limits

WhatsApp Cloud API has rate limits:
- **Messaging**: Based on your business tier (80-250 messages/second)
- **Business Initiated Conversations**: Limited per 24-hour window
- **Webhooks**: No specific limit but must respond within 20 seconds

## References

- [WhatsApp Cloud API Documentation](https://developers.facebook.com/docs/whatsapp/cloud-api)
- [Webhook Reference](https://developers.facebook.com/docs/whatsapp/cloud-api/webhooks)
- [Message Templates](https://developers.facebook.com/docs/whatsapp/message-templates)
