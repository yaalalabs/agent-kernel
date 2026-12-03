# WhatsApp Cloud API calling — research notes

Supporting material for `design.md` (#1009). Meta claims were checked against Meta's Calling API
documentation on 2026-12-03; internal claims were verified against `origin/develop` at the time of
writing. Where Meta is silent, the source is named (the Pipecat reference or Meta's sample SDPs),
not attributed to Meta.

## 1. User-initiated call flow

- A WhatsApp user calls the business number.
- Meta delivers a **Call Connect** webhook with `field: "calls"` and
  `calls[0].event: "connect"`.
- The webhook carries the caller's SDP offer at `calls[0].session`
  (`sdp_type: "offer"`, `sdp`).
- The business creates an SDP answer, then `POST /{phone_number_id}/calls` with
  `action: "pre_accept"` and the answer SDP.
- After the WebRTC connection is established on the business side, `POST .../calls` with
  `action: "accept"` and **the same answer SDP**.
  - Meta returns an error if the accept SDP differs from the pre-accept SDP.
  - Media must flow only after the accept returns `200`.
- The business has **30–60 seconds** after the Connect webhook to accept; otherwise the caller
  sees "Not Answered" and a Terminate webhook arrives.
- A **Call Terminate** webhook arrives when either side hangs up, with
  `calls[0].event: "terminate"` and status/duration/errors.
- A business can end a call with `action: "terminate"`; this is required even if an RTCP BYE
  arrives, for accurate pricing.
- When the **WhatsApp user** terminates the call, the business does **not** have to call the
  terminate endpoint; Meta sends the Terminate webhook. The design records that webhook's call id
  and skips the redundant request.
- Sources:
  [user-initiated calls](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/user-initiated-calls),
  [Calling API reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/calling-api).

### 1.1 Enablement and operational limits

- Calling is off by default. Enable it with
  `POST /{phone_number_id}/settings` and `{"calling": {"status": "ENABLED"}}`.
- The number needs a messaging limit of at least **2,000 unique recipients** per day (public test
  numbers are exempt).
- Subscribe the app to the `calls` webhook field; the same callback URL also receives `messages`.
- `call_hours` blocks user-initiated calls outside the configured weekly hours and holidays.
- If **SIP** is enabled, calling endpoints and calling webhooks are unavailable unless explicitly
  configured otherwise.
- Calling settings changes can take **up to 7 days** to appear in WhatsApp clients; the server
  still honors the configured settings.
- Source:
  [Configure call settings](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/call-settings/),
  [Cloud API Calling prerequisites](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/).

## 2. Webhook and identity details

- The same app callback URL delivers both `messages` and `calls`; the app subscribes to the
  `calls` field separately.
- Payload shape:
  `{"object":"whatsapp_business_account","entry":[{"changes":[{"field":"calls","value":{...}}]}]}`.
- `value.calls[]`: `id` (call id), `to`, `from` (may be omitted), `from_user_id` (BSUID),
  `from_parent_user_id`, `event`, `direction`, `timestamp`, `session` (connect only), `status`,
  `start_time`, `end_time`, `duration`, `errors`.
- `value.contacts[]`: `profile.name`, `profile.username` (optional), `wa_id` (may be omitted),
  `user_id` (BSUID).
- The caller's phone number may be omitted when the user has a username; `from_user_id` /
  `contacts[0].user_id` is the stable BSUID.
- Signature: `X-Hub-Signature-256`, HMAC-SHA256 of the raw body with the app secret. The
  repository already implements this in `integration/adapter/meta.py:19`; the WhatsApp text
  adapter uses it in `integration/whatsapp/adapter.py:153-154`.
- Source:
  [user-initiated calls](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/user-initiated-calls).

## 3. Media and WebRTC

- Media is a normal WebRTC peer connection: ICE, DTLS, SRTP (Meta documents this).
- Meta's Calling API page describes Meta as ICE-LITE. That the business side is ICE-FULL, and
  that aiortc satisfies it, is an implementation inference from aiortc and the Pipecat reference;
  Meta does not spell it out.
- Audio is Opus (Meta documents Opus as the default codec). **48 kHz and 20 ms ptime are not
  stated on the Meta pages checked**; they come from Meta's sample SDPs and the Pipecat reference.
  The design follows that reference.
- **Meta does not say only SHA-256 fingerprints are allowed** on the pages checked. Meta's sample
  SDPs show SHA-256, and Pipecat filters the answer to SHA-256 only. The design keeps that filter
  as a compatibility measure, not as a quoted Meta requirement.
- DTMF is supported over RTP (RFC 4733) at 8 kHz, with no webhook; out of scope for the first
  version.
- Sources:
  [user-initiated calls](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/user-initiated-calls)
  (DTMF, sample SDP),
  [Calling API reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/calling-api),
  Pipecat `whatsapp/client.py` for the filter and pacing.

## 4. Pipecat reference implementation

- File: `pipecat/transports/whatsapp/client.py` (commit `ac43a70d`).
- Uses `aiortc` through `SmallWebRTCConnection`.
- One WebRTC connection per `call_id`, kept in `_ongoing_calls_map`.
- On connect:
  1. initialize the connection with the offer, get the answer;
  2. filter the answer SDP to SHA-256 fingerprints only;
  3. `pre_accept` with the answer;
  4. `accept` with the same answer.
- The Pipecat reference accepts immediately; the design waits for the peer connection to report
  `connected` between `pre_accept` and `accept`, following Meta's wording that accept happens once
  the WebRTC connection is made.
- Default ICE server: `stun:stun.l.google.com:19302`.
- On terminate: disconnect the connection and drop it from the map.
- Source:
  https://github.com/pipecat-ai/pipecat/blob/ac43a70d/src/pipecat/transports/whatsapp/client.py

## 5. Agent Kernel mapping

- Every edge speaks PCM16 mono 24 kHz: `EDGE_SAMPLE_RATE = 24000`
  (`realtime/audio.py:12`).
- The realtime connection resamples edge 24k to the model input rate
  (`realtime/connection.py:535`) and model output to edge 24k (`:684`), so the edge never handles
  model rates.
- LiveKit uses the SDK's `rtc.AudioStream(..., sample_rate=24000)` and `rtc.AudioFrame`
  (`integration/livekit/adapter.py:368`, `:443`); it does not resample or encode manually.
- WhatsApp has no SDK; the edge must resample 48k <-> 24k and let aiortc encode/decode Opus.
- The LiveKit edge batches inbound audio by `execution.realtime.input_batch_ms` and sends it
  through a queue drained on a worker thread (`integration/livekit/adapter.py:363`, `:391`,
  `:406`).
- The LiveKit edge schedules outbound media onto the edge's event loop because `deliver_chunk`
  runs on the Response Handler's thread (`integration/livekit/adapter.py:651`).
- The lifecycle host starts one edge per session on its own thread and registers it by session id
  (`integration/adapter/lifecycle.py:14`, `:58`; `integration/adapter/registry.py:13`).

## 6. Deployment constraint

- Direct WebRTC needs a long-running process with reachable UDP (or TURN), so it cannot run on
  Lambda.
- `LambdaWebhookGuard` enforces this for the new handler: `serverless_compatible = False` makes
  the Lambda host refuse it at startup instead of freezing a call edge mid-call.
- The realtime pipeline is already single-replica (#948).
- A container/VM with a public IP or TURN is required; `ice_servers` covers STUN/TURN.
