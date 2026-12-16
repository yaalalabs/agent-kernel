# #1009: Realtime voice on WhatsApp calls (direct, no LiveKit bridge) — Implementation Plan

- **Issues:** #1009
- **Follows:** `design.md` and `spec.md`
- **Readers:** the agent that implements it, then a maintainer tracking progress.

## Iteration 1: Configuration and packaging

- **Goal:** The new configuration parses and the optional dependency extra resolves without changing
  the text integration.
- **Files:**
  - `ak-py/src/agentkernel/core/config.py`
  - `ak-py/pyproject.toml`
  - `ak-py/uv.lock`
- **Steps:**
  1. Add `_IceServerConfig` and `_WhatsAppCallingConfig`; add `calling` to `_WhatsAppConfig`
     (spec: Config changes).
  2. Add `aiortc` and `av` to the existing `whatsapp` extra (which already has `httpx` and
     `fastapi`); do not add a separate `whatsapp-calling` extra. (Replaced in Iteration 6: the
     calling packages moved to a new `whatsapp-calling` extra.)
  3. Refresh `ak-py/uv.lock` with `uv lock` (or `uv sync --all-extras --no-extra crewai`).
- **Verify:** `cd ak-py && uv run python -c "from agentkernel.core.config import AKConfig; print(AKConfig.get().whatsapp.calling.ice_servers)"` and `make lint-check`.

## Iteration 2: Calling client, lifecycle and shared-path dispatcher

- **Goal:** A signed `calls` webhook starts or stops a call edge, while text webhooks keep their
  existing behavior.
- **Files:**
  - `ak-py/src/agentkernel/integration/whatsapp/adapter.py`
  - `ak-py/src/agentkernel/integration/whatsapp/__init__.py`
  - `ak-py/src/agentkernel/deployment/aws/serverless/core/webhook_host.py`
  - `ak-py/tests/test_whatsapp_calling.py`
- **Steps:**
  1. Implement `_WhatsAppCallingClient(_WhatsAppClient)` with `pre_accept`, `accept`,
     `terminate`, the required `app_secret` check and the 5 s timeout (spec:
     `_WhatsAppCallingClient`).
  2. Implement `_PendingCall` and `WhatsAppCallingLifecycleAdapter`: signature verification,
     `calls` parsing, phone-first identity resolution, pending/terminated TTLs,
     `connect`/`terminate` mapping, and a safe `create_edge` (spec: `_PendingCall`,
     `WhatsAppCallingLifecycleAdapter`).
  3. Implement `WhatsAppWebhookRESTRequestHandler` as the `WebhookRESTRequestHandler` subclass
     that reads the cached body once, routes `field: "calls"` through the lifecycle handler, then
     always runs the text path; declare `serverless_compatible = False`
     (spec: `WhatsAppWebhookRESTRequestHandler`).
  4. Re-export the three public calling classes from `integration/whatsapp/__init__.py`.
  5. Add the `LambdaWebhookGuard` check for `serverless_compatible` and its test.
  6. Add lifecycle/dispatch tests for signed and unsigned deliveries, connect/terminate,
     business-initiated and malformed payloads, duplicate connects, missing configuration,
     text/mixed delivery routing, safe `create_edge`, and the Lambda refusal.
- **Verify:** `cd ak-py && uv run pytest tests/test_whatsapp_calling.py tests/test_whatsapp_integration.py tests/test_lambda_webhook_host.py -q`.

## Iteration 3: Call edge, WebRTC media and audio conversion

- **Goal:** An accepted call carries PCM16 audio both ways between WhatsApp and the realtime
  pool, and releases cleanly when the call ends.
- **Files:**
  - `ak-py/src/agentkernel/integration/whatsapp/adapter.py`
  - `ak-py/tests/test_whatsapp_calling.py`
- **Steps:**
  1. Implement `WhatsAppCallingEdgeAdapter`: staging queue, drain task, `start` order
     (`negotiate` → `pre_accept` → `wait_connected` → `accept` → `mark_accepted` →
     `media.start` → greeting), `opening_prompt`, `stop`, `_release`, end-of-session control,
     terminate-skip after a user hang-up, and no `ending` override (spec:
     `WhatsAppCallingEdgeAdapter`).
  2. Implement `_CallMedia`: peer connection, answer negotiation, connection wait, ICE gathering
     bound, SHA-256 SDP filter, inbound 48k→24k batching, outbound 24k→48k clock-paced frames
     with silence, interrupt clearing, and end detection (spec: `_CallMedia`).
  3. Implement `_OutboundAudioTrack` and `_filter_sdp_fingerprints`.
  4. Add edge/media tests for negotiation order, `pre_accept`/connection-wait failures, greeting
     override, delivery scheduling, batching, resampling, silence pacing, queue drops, SDP
     filtering, terminate skip, and the three end conditions.
- **Verify:** `cd ak-py && uv run pytest tests/test_whatsapp_calling.py -q` and
  `cd ak-py && uv run pytest tests/test_integration_webhook_handler.py tests/test_integration_edge_lifecycle.py tests/test_livekit_edge_adapter.py tests/test_livekit_lifecycle_adapter.py -q`.

## Iteration 4: Full test pass and regression

- **Goal:** The new and existing suites pass together, and the text integration is provably
  unchanged.
- **Files:**
  - `ak-py/tests/test_whatsapp_calling.py` (complete)
- **Steps:**
  1. Fill any gaps from spec: Testing (client bodies, config defaults, credential resolution,
     TTL purge, end-of-session control, disconnect grace).
  2. Run the new suite with the existing WhatsApp, webhook-host and lifecycle suites.
  3. Run `make lint-check-all` and fix formatting/import/type-annotation issues.
- **Verify:**
  ```bash
  cd ak-py && uv run pytest tests/test_whatsapp_calling.py tests/test_whatsapp_integration.py \
    tests/test_integration_webhook_handler.py tests/test_integration_edge_lifecycle.py \
    tests/test_livekit_edge_adapter.py tests/test_livekit_lifecycle_adapter.py \
    tests/test_lambda_webhook_host.py -q
  make lint-check-all
  ```

## Iteration 5: Example, docs, skills and changelog

- **Goal:** Users can find, run and configure WhatsApp calling; repository guidance reflects the
  new realtime edge.
- **Files:**
  - `examples/api/whatsapp-voice/server.py`
  - `examples/api/whatsapp-voice/config.yaml`
  - `examples/api/whatsapp-voice/pyproject.toml`
  - `examples/api/whatsapp-voice/README.md`
  - `examples/api/whatsapp-voice/build.sh`
  - `docs/docs/integrations/whatsapp.md`
  - `docs/docs/core-concepts/configuration.md`
  - `docs/docs/whats-new.md`
  - `changelog.d/1009.added.md`
  - `.agents/skills/ak-dev-architecture/SKILL.md`
  - `.agents/skills/ak-dev-new-messaging-integration/SKILL.md` (if its WhatsApp notes describe
    text only)
  - `ak-py/src/agentkernel/integration/whatsapp/README.md` (if it documents hosting)
  - `ak-py/src/agentkernel/skills/ak-add-integration/SKILL.md` and
    `ak-py/src/agentkernel/skills/ak-add-capabilities/SKILL.md` (check the user-facing
    integration/capability lists)
- **Steps:**
  1. Add the runnable example: `WhatsAppWebhookRESTRequestHandler`, a `RealtimeAgent`, realtime
     mode, the `whatsapp` extra, and a README covering the Meta setup
     (`calling.status: "ENABLED"` via `POST /{phone_number_id}/settings`, the 2,000-recipient
     messaging limit, `calls` subscription, shared callback URL, `call_hours` blocking, SIP
     disabling calling webhooks, up to 7 days for client settings, the `subscribed_apps` check,
     the test number's exemption from the 2,000 limit, calling from the mobile app), public
     UDP/TURN, the Lambda limitation, the voice-only process (#1100), and audio quality
     (`execution.realtime.playback_lead_ms: 250`, hosts with down bridge interfaces).
  2. Add the WhatsApp "Voice calls" docs section, the `whatsapp.calling` configuration block, and
     the `whats-new.md` entry.
  3. Check the landing/features inventories (`docs/src/components/HomeSections/`,
     `docs/src/pages/features.tsx`); WhatsApp is already listed, so update only if the voice
     capability is called out there.
  4. Update the dev skills that describe realtime edges / messaging integrations, and the
     bundled user skills if they enumerate WhatsApp capabilities.
  5. Write `changelog.d/1009.added.md` with `ak-dev-sync-changelog-from-branch`; confirm the
     docs/skills sync with `ak-dev-sync-docs-from-branch` and
     `ak-dev-sync-skills-from-branch`.
- **Verify:** `make lint-check-all`, the Iteration 4 pytest command, and the docs checks touched
  by the change (`cd docs && npm test` when the llms-txt plugin or its inputs change).

## Iteration 6: Review fixes

- **Goal:** Text deployments stop loading the WebRTC packages, a realtime-mode process stops paying
  for text it cannot answer, and the call edge loses no audio and leaves no call open on a stop.
- **Files:**
  - `ak-py/src/agentkernel/integration/whatsapp/adapter.py` (back to the text-only module)
  - `ak-py/src/agentkernel/integration/whatsapp/calling.py` (new)
  - `ak-py/src/agentkernel/integration/whatsapp/__init__.py`
  - `ak-py/src/agentkernel/whatsapp.py`
  - `ak-py/src/agentkernel/api/handler.py`
  - `ak-py/src/agentkernel/deployment/aws/serverless/core/webhook_host.py`
  - `ak-py/pyproject.toml`, `ak-py/uv.lock`
  - `ak-py/tests/test_whatsapp_calling.py`
  - the docs, skills, example and changelog files of Iteration 5
- **Steps:**
  1. Move the calling code to `calling.py`; export it lazily from `__init__.py` behind
     `require_extra("whatsapp-calling", ...)`; make `agentkernel/whatsapp.py` delegate instead of
     star-importing (spec: Module and public surface).
  2. Add the `whatsapp-calling` extra and return `whatsapp` to `httpx` and `fastapi`; refresh
     `ak-py/uv.lock` and the example's `uv.lock`.
  3. In realtime mode, verify and acknowledge text deliveries without enqueuing them
     (spec: `WhatsAppWebhookRESTRequestHandler`).
  4. Declare `serverless_compatible: bool = True` on `RESTRequestHandler`; read it directly in
     `LambdaWebhookGuard`.
  5. Size the outbound queue from `playback_lead_ms` and keep audio in the buffer when the queue
     is full (spec: `_CallMedia`).
  6. Return from `start()` when a stop arrives during negotiation, and terminate again when it
     arrived during `accept`; make `_CallMedia.end` public.
  7. Add tests for each, and update the docs, skills, example and changelog to the new extra and
     the text acknowledgement.
- **Verify:** `cd ak-py && uv run pytest tests/test_whatsapp_calling.py tests/test_whatsapp_integration.py tests/test_lambda_webhook_host.py -q`;
  `python -c "import sys, agentkernel.whatsapp; assert 'av' not in sys.modules"`; `make lint-check-all`.
