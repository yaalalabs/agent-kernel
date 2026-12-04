# WhatsApp Voice Example

This example answers WhatsApp Business calls directly over WebRTC using an OpenAI realtime agent
and Open Agent Kernel's realtime pipeline. It uses the same `/whatsapp/webhook` callback as the
text integration.

## Run locally

1. Install Python 3.12+, `uv`, and a copy of this repository.
2. From this directory, run `./build.sh`.
3. Set the WhatsApp credentials and the OpenAI API key:

   ```bash
   export OPENAI_API_KEY="..."
   export AK_WHATSAPP__VERIFY_TOKEN="..."
   export AK_WHATSAPP__ACCESS_TOKEN="..."
   export AK_WHATSAPP__APP_SECRET="..."
   export AK_WHATSAPP__PHONE_NUMBER_ID="..."
   ```

4. Configure Meta's webhook callback to `https://<public-host>/whatsapp/webhook` and use the same
   verify token. Subscribe the app to both `messages` and `calls`.
5. Run `uv run python server.py` and call the connected WhatsApp Business number.

## Meta calling setup

- Enable calling for the phone number with `POST /{phone_number_id}/settings` and
  `{"calling":{"status":"ENABLED"}}`.
- The business account must meet Meta's minimum messaging limit of 2,000 unique recipients.
- Calls outside the configured `call_hours` are blocked. Enabling SIP disables calling webhooks.
- Changes to calling client settings can take up to seven days to propagate to WhatsApp clients.
- Keep both the `messages` and `calls` subscriptions on the same webhook callback.

## Network and hosting

Run this example in a long-lived process. The WebRTC edge needs publicly reachable UDP
connectivity; configure `whatsapp.calling.ice_servers` with STUN/TURN details for the deployment.
Store TURN credentials through `credential_key` and SecretManager rather than committing them to
`config.yaml`. AWS Lambda is not supported because a call needs a process that stays alive beyond
the webhook response.

See the [WhatsApp integration guide](https://kernel.yaala.ai/docs/integrations/whatsapp#voice-calls)
for the handler behavior and configuration reference.
